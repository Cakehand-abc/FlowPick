"""Two-step AI natural language command parser and safe executor."""

from __future__ import annotations

import base64
import json
import uuid
from datetime import date, datetime, timedelta
from typing import Any

import httpx
from fastapi import HTTPException, status
from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.constants import MAX_AMOUNT_CENTS, SHANGHAI_TZ
from app.core.logging_config import log_event
from app.models.account import Account
from app.models.category import Category
from app.models.invest import (
    InvestDcaSchedule,
    InvestFund,
    InvestGroup,
    InvestLot,
    InvestStrategyRule,
)
from app.models.pending_transaction import PendingTransaction
from app.models.transaction import Transaction
from app.schemas.ai_actions import (
    AiExecuteItemResult,
    AiExecuteResponse,
    AiParseResponse,
    AiTranscribeResponse,
    ParsedAiAction,
)
from app.schemas.budget import BudgetAlertOut
from app.schemas.invest import ReconcileCommitItem
from app.schemas.transaction import OffsetReimbursementRequest, TransactionCreate
from app.services import transaction_service
from app.services.invest.calendar import next_qdii_us_trading_day, next_trading_day
from app.services.invest.dca_sync import _is_us_qdii_fund
from app.services.invest.reconcile import commit_reconcile, resolve_or_create_fund
from app.services.invest.seed import seed_default_invest_portfolio

_DANGER_ACTIONS = {
    "delete_fund",
    "delete_dca_schedule",
    "delete_strategy_rule",
    "delete_transaction",
    "clear_transactions",
}
_VALID_ACTIONS = {
    "create_transaction",
    "delete_transaction",
    "clear_transactions",
    "delete_fund",
    "update_fund",
    "adjust_fund_holding",
    "upsert_dca_schedule",
    "delete_dca_schedule",
    "upsert_strategy_rule",
    "delete_strategy_rule",
    "offset_reimbursement",
    "create_manual_fund_trade",
}


async def _resolve_action_fund(
    db: AsyncSession,
    user_id: int,
    p: dict[str, Any],
    *,
    auto_create: bool = False,
) -> InvestFund | None:
    fund_id_raw = p.get("fund_id")
    if fund_id_raw is not None:
        fund = await db.scalar(
            select(InvestFund).where(
                InvestFund.id == int(fund_id_raw),
                InvestFund.user_id == user_id,
            )
        )
        if fund is not None:
            return fund
    fname_hint = str(p.get("fund_name") or p.get("match_keyword") or "").strip()
    fcode_hint = str(p.get("fund_code") or "").strip() or None
    if fname_hint or fcode_hint:
        fund, _ = await resolve_or_create_fund(
            db,
            user_id,
            fund_code=fcode_hint,
            fund_name=fname_hint or fcode_hint,
            auto_create=auto_create,
        )
        return fund
    return None


async def parse_natural_language_actions(
    db: AsyncSession,
    user_id: int,
    text: str,
) -> AiParseResponse:
    """Use configured text LLM to convert Chinese natural language into previewable actions."""
    if not (settings.LLM_API_KEY and settings.LLM_API_BASE_URL and settings.LLM_MODEL):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="未配置文本大模型（LLM_API_KEY / LLM_API_BASE_URL / LLM_MODEL）",
        )

    await seed_default_invest_portfolio(db, user_id)
    await db.commit()

    accounts = (
        await db.scalars(
            select(Account)
            .where(Account.user_id == user_id, Account.is_archived.is_(False))
            .order_by(Account.sort_order.asc(), Account.id.asc())
        )
    ).all()
    categories = (
        await db.scalars(
            select(Category)
            .where(
                or_(Category.user_id.is_(None), Category.user_id == user_id),
                Category.is_archived.is_(False),
            )
            .order_by(Category.sort_order.asc(), Category.id.asc())
        )
    ).all()
    funds = (
        await db.scalars(
            select(InvestFund)
            .where(InvestFund.user_id == user_id)
            .order_by(InvestFund.id.asc())
        )
    ).all()
    schedules = (
        await db.scalars(
            select(InvestDcaSchedule)
            .where(InvestDcaSchedule.user_id == user_id)
            .order_by(InvestDcaSchedule.id.asc())
        )
    ).all()
    rules = (
        await db.scalars(
            select(InvestStrategyRule)
            .where(InvestStrategyRule.user_id == user_id)
            .order_by(InvestStrategyRule.id.asc())
        )
    ).all()
    recent_txs = (
        await db.execute(
            select(Transaction, Account.name.label("acc_name"))
            .join(Account, Transaction.account_id == Account.id)
            .where(
                Transaction.user_id == user_id,
                Transaction.is_deleted.is_(False),
                Transaction.type.in_(("expense", "income")),
            )
            .order_by(Transaction.occurred_at.desc(), Transaction.id.desc())
            .limit(30)
        )
    ).all()

    now_sh = datetime.now(SHANGHAI_TZ)
    ctx_snapshot = {
        "now_shanghai": now_sh.isoformat(timespec="seconds"),
        "accounts": [
            {"id": a.id, "name": a.name, "type": a.type, "card_last4": a.card_last4}
            for a in accounts
        ],
        "categories": [{"id": c.id, "type": c.type, "name": c.name} for c in categories],
        "recent_transactions": [
            {
                "id": tx.id,
                "type": tx.type,
                "amount_cents": tx.amount_cents,
                "occurred_at": tx.occurred_at.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M"),
                "account": acc_name,
                "note": tx.note,
            }
            for tx, acc_name in recent_txs
        ],
        "funds": [
            {
                "id": f.id,
                "code": f.fund_code,
                "name": f.fund_name,
                "status": f.status,
                "daily_limit_cents": f.daily_purchase_limit_cents,
            }
            for f in funds
        ],
        "dca_schedules": [
            {
                "id": s.id,
                "fund_id": s.fund_id,
                "amount_cents": s.amount_cents,
                "frequency": s.frequency,
                "schedule_days": s.schedule_days,
                "is_active": s.is_active,
            }
            for s in schedules
        ],
        "strategy_rules": [
            {
                "id": r.id,
                "fund_id": r.fund_id,
                "rule_type": r.rule_type,
                "trigger_return_bp": r.trigger_return_bp,
                "action_mode": r.action_mode,
                "action_value": r.action_value,
            }
            for r in rules
        ],
    }

    prompt = (
        "你是个人记账与资产配置助手 FlowPick 的操作解析器。\n"
        "请结合用户的真实账户/分类/基金/定投/策略规则上下文，"
        "把用户自然语言指令解析成可执行 JSON。\n"
        "严格返回 JSON 对象，格式：\n"
        '{"reply":"给用户的简短中文确认说明","actions":[{"action_type":"...",'
        '"summary":"单条操作中文摘要","risk_level":"normal"|"danger","params":{...}}]}\n\n'
        "支持的 action_type 及 params 字段说明：\n"
        '1. "create_transaction": {"type":"expense"|"income"|"transfer",'
        '"amount_cents":正整数分,"account_id":整数,"target_account_id":整数或null,'
        '"category_id":整数或null,"occurred_at":"ISO8601时间或null","note":"商户或备注"}\n'
        '2. "delete_fund": {"fund_id":整数} (risk_level 必须为 danger)\n'
        '3. "update_fund": {"fund_id":整数或null,"fund_name":"基金名称(可替代fund_id)",'
        '"status":"ACTIVE"|"LEGACY_HOLD"|null,'
        '"daily_purchase_limit_cents":正整数分或null,"clear_limit":布尔值,'
        '"buy_fee_bp":申购费率基点(如0.12%填12, 0.10%填10)或null,'
        '"annual_fee_bp":年管理费+托管费基点(如0.50%填50)或null,'
        '"free_redemption_days":免赎回费持有天数或null,"settle_days":确认天数或null}\n'
        '4. "adjust_fund_holding": {"fund_id":整数或null,"fund_name":"基金名称",'
        '"actual_shares_1e2":份额乘100整数或null,'
        '"actual_value_cents":金额乘100整数或null,"actual_cost_cents":成本乘100整数或null}\n'
        '5. "upsert_dca_schedule": {"fund_id":整数或null,'
        '"fund_name":"基金名称(若funds里没有也可填，将自动建档)",'
        '"fund_code":"6位代码或null","amount_cents":每期正整数分,'
        '"frequency":"TRADING_DAILY"|"BIWEEKLY"|"MONTHLY_DAYS","schedule_days":[整数列表],'
        '"anchor_date":"YYYY-MM-DD或null","match_keyword":"匹配词"} '
        "(支持一次批量输出多条 upsert_dca_schedule)\n"
        '6. "delete_dca_schedule": {"schedule_id":整数} '
        "(或 {\"fund_id\":整数}, risk_level=danger)\n"
        '7. "upsert_strategy_rule": {"fund_id":整数,"rule_type":"TAKE_PROFIT"|"BUY_DIP",'
        '"trigger_return_bp":百分比乘100整数(如15%为1500),'
        '"action_mode":"PERCENT"|"FIXED_CENTS",'
        '"action_value":整数(PERCENT填50代表50%, FIXED_CENTS填分),"note":"备注"}\n'
        '8. "delete_strategy_rule": {"rule_id":整数} (risk_level=danger)\n'
        '9. "offset_reimbursement": {"expense_tx_id":支出流水id,"income_tx_id":收入流水id,'
        '"amount_cents":抵消分或null(省略表示按两笔较小值抵消)} '
        "(用于跨平台报销/AA收款抵消支出，从 recent_transactions 找对应记录)\n"
        '10. "delete_transaction": {"tx_id":整数} '
        "(删除单笔收支流水，从 recent_transactions 找 id，risk_level 必须为 danger)\n"
        '11. "clear_transactions": {"year_month":"YYYY-MM"或null,'
        '"include_pending":true} '
        "(批量清空指定月份或全部收支记录并同步恢复/归零余额；year_month=null "
        "表示清空全部，include_pending 始终为 true，risk_level 必须为 danger)\n"
        '12. "create_manual_fund_trade": {"fund_id":整数或null,"fund_name":"基金名称",'
        '"action":"BUY"|"SELL","amount_cents":正整数分,"order_time":"ISO8601时间或null"} '
        "(记录临时手动买入或赎回基金，系统自动按15:00前后与休市日历推算净值确认日)\n\n"
        "注意：\n"
        "- 金额在 params 中一律换算成整数分（例如 18.5 元 -> 1850，100 元 -> 10000）。\n"
        "- 但在给用户看的 reply 和 summary 中严禁出现数据库 ID（如 ID 51、#51）"
        "或“分”（如 5900分）！"
        "请一律写成可读描述，如“删除 12-06 微信零钱 · 退款提醒 ¥59.00”。\n"
        "- 份额一律乘 100 取整（例如 100 份 -> 10000）。\n"
        "- 若无法确定或信息不足，actions 返回空数组 []，在 reply 里友好追问缺少的信息。\n"
        f"当前上下文：{json.dumps(ctx_snapshot, ensure_ascii=False)}\n"
        f"用户指令：{text.strip()}"
    )

    try:
        async with httpx.AsyncClient(timeout=settings.LLM_CLASSIFY_TIMEOUT_SECONDS) as client:
            resp = await client.post(
                f"{settings.LLM_API_BASE_URL.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {settings.LLM_API_KEY}"},
                json={
                    "model": settings.LLM_MODEL,
                    "messages": [{"role": "user", "content": prompt}],
                    "response_format": {"type": "json_object"},
                    "temperature": 0,
                },
            )
            resp.raise_for_status()
            raw = resp.json()["choices"][0]["message"]["content"].strip()
            if raw.startswith("```"):
                raw = raw.strip("`")
                if raw.startswith("json"):
                    raw = raw[4:].strip()
            data = json.loads(raw)
    except Exception as exc:
        log_event("ai_actions", "parse_error", user_id=user_id, error=str(exc)[:200])
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="AI 指令解析服务暂时不可用，请稍后重试",
        ) from exc

    reply = str(data.get("reply") or "").strip() or "已解析如下操作，请确认后执行："
    parsed_actions: list[ParsedAiAction] = []
    for item in data.get("actions") or []:
        if not isinstance(item, dict):
            continue
        atype = item.get("action_type")
        if atype not in _VALID_ACTIONS:
            continue
        risk = "danger" if atype in _DANGER_ACTIONS else "normal"
        summary = str(item.get("summary") or atype).strip()[:255]
        params = item.get("params")
        parsed_actions.append(
            ParsedAiAction(
                action_type=atype,
                summary=summary,
                risk_level=risk,
                params=params if isinstance(params, dict) else {},
            )
        )

    log_event(
        "ai_actions",
        "parse",
        user_id=user_id,
        text=text[:200],
        action_count=len(parsed_actions),
        action_types=[a.action_type for a in parsed_actions],
    )
    return AiParseResponse(reply=reply, actions=parsed_actions)


async def _exec_create_transaction(
    db: AsyncSession,
    user_id: int,
    params: dict[str, Any],
    alerts_out: list[BudgetAlertOut],
) -> tuple[bool, str]:
    tx_type = str(params.get("type") or "expense")
    if tx_type not in {"expense", "income", "transfer"}:
        return False, "交易类型无效"
    try:
        amount_cents = int(params.get("amount_cents") or 0)
    except (TypeError, ValueError):
        return False, "金额无效"
    if amount_cents <= 0 or amount_cents > MAX_AMOUNT_CENTS:
        return False, "金额超出允许范围"

    account_id = params.get("account_id")
    if account_id is not None:
        owned_acc = await db.scalar(
            select(Account.id).where(
                Account.id == int(account_id),
                Account.user_id == user_id,
                Account.is_archived.is_(False),
            )
        )
        account_id = owned_acc
    if account_id is None:
        account_id = await db.scalar(
            select(Account.id)
            .where(Account.user_id == user_id, Account.is_archived.is_(False))
            .order_by(Account.sort_order.asc(), Account.id.asc())
            .limit(1)
        )
    if account_id is None:
        return False, "未找到可用账户"

    target_account_id = params.get("target_account_id")
    category_id = params.get("category_id")
    if tx_type != "transfer":
        target_account_id = None
        if category_id is not None:
            valid_cat = await db.scalar(
                select(Category.id).where(
                    Category.id == int(category_id),
                    Category.type == tx_type,
                    Category.is_archived.is_(False),
                    or_(Category.user_id.is_(None), Category.user_id == user_id),
                )
            )
            category_id = valid_cat
        if category_id is None:
            category_id = await db.scalar(
                select(Category.id)
                .where(
                    Category.type == tx_type,
                    Category.is_archived.is_(False),
                    or_(Category.user_id.is_(None), Category.user_id == user_id),
                )
                .order_by(Category.sort_order.asc(), Category.id.asc())
                .limit(1)
            )
        if category_id is None:
            return False, "未找到可用分类"
    else:
        category_id = None
        if target_account_id is None or int(target_account_id) == int(account_id):
            return False, "转账缺少有效的转入账户"
        target_account_id = int(target_account_id)

    occurred_at = None
    if params.get("occurred_at"):
        try:
            occurred_at = datetime.fromisoformat(str(params["occurred_at"]))
        except ValueError:
            occurred_at = None

    tx_out, _ = await transaction_service.create_transaction(
        db,
        user_id,
        TransactionCreate(
            client_tx_id=uuid.uuid4(),
            type=tx_type,  # type: ignore[arg-type]
            amount_cents=amount_cents,
            account_id=int(account_id),
            target_account_id=target_account_id,
            category_id=int(category_id) if category_id is not None else None,
            occurred_at=occurred_at,
            note=str(params.get("note") or "")[:255],
        ),
    )
    alerts_out.extend(tx_out.budget_alerts)
    return True, f"已记入 {tx_out.type} ¥{amount_cents / 100:.2f}"


async def execute_ai_actions(
    db: AsyncSession,
    user_id: int,
    actions: list[ParsedAiAction],
) -> AiExecuteResponse:
    """Execute confirmed AI-parsed actions safely under strict user ownership checks."""
    results: list[AiExecuteItemResult] = []
    budget_alerts: list[BudgetAlertOut] = []
    executed = 0

    for action in actions:
        ok = False
        detail = ""
        p = action.params
        try:
            if action.action_type == "create_transaction":
                ok, detail = await _exec_create_transaction(db, user_id, p, budget_alerts)

            elif action.action_type == "delete_fund":
                fund_id = int(p.get("fund_id") or 0)
                fund = await db.scalar(
                    select(InvestFund).where(
                        InvestFund.id == fund_id,
                        InvestFund.user_id == user_id,
                    )
                )
                if fund is None:
                    detail = "未找到该基金"
                else:
                    name = fund.fund_name
                    await db.delete(fund)
                    await db.commit()
                    ok, detail = True, f"已删除基金「{name}」"

            elif action.action_type == "update_fund":
                fund = await _resolve_action_fund(db, user_id, p, auto_create=False)
                if fund is None:
                    detail = "未找到该基金"
                else:
                    if p.get("status") in {"ACTIVE", "LEGACY_HOLD"}:
                        fund.status = p["status"]
                    if p.get("clear_limit") is True:
                        fund.daily_purchase_limit_cents = None
                    elif p.get("daily_purchase_limit_cents") is not None:
                        fund.daily_purchase_limit_cents = max(
                            100, int(p["daily_purchase_limit_cents"])
                        )
                    if p.get("buy_fee_bp") is not None:
                        fund.buy_fee_bp = max(0, min(500, int(p["buy_fee_bp"])))
                    if p.get("annual_fee_bp") is not None:
                        fund.annual_fee_bp = max(0, min(500, int(p["annual_fee_bp"])))
                    if p.get("free_redemption_days") is not None:
                        fund.free_redemption_days = max(0, int(p["free_redemption_days"]))
                    if p.get("settle_days") is not None:
                        fund.settle_days = max(0, int(p["settle_days"]))
                    await db.commit()
                    ok, detail = True, f"已更新「{fund.fund_name}」参数"

            elif action.action_type == "adjust_fund_holding":
                fund = await _resolve_action_fund(db, user_id, p, auto_create=True)
                if fund is None:
                    detail = "未找到对应基金"
                else:
                    shares_1e2 = (
                        max(0, int(p["actual_shares_1e2"]))
                        if p.get("actual_shares_1e2") is not None
                        else None
                    )
                    val_cents = (
                        max(0, int(p["actual_value_cents"]))
                        if p.get("actual_value_cents") is not None
                        else None
                    )
                    cost_cents = (
                        max(0, int(p["actual_cost_cents"]))
                        if p.get("actual_cost_cents") is not None
                        else None
                    )
                    adj = await commit_reconcile(
                        db,
                        user_id,
                        [
                            ReconcileCommitItem(
                                fund_id=fund.id,
                                actual_shares_1e2=shares_1e2,
                                actual_value_cents=val_cents,
                                actual_cost_cents=cost_cents,
                            )
                        ],
                    )
                    ok, detail = True, f"「{fund.fund_name}」持仓校准已写入（变更 {adj} 项）"

            elif action.action_type == "create_manual_fund_trade":
                fund = await _resolve_action_fund(db, user_id, p, auto_create=True)
                if fund is None:
                    detail = "未找到对应基金"
                else:
                    act = "SELL" if str(p.get("action") or "").upper() == "SELL" else "BUY"
                    amt_cents = max(100, min(MAX_AMOUNT_CENTS, int(p.get("amount_cents") or 10000)))
                    raw_ot = p.get("order_time")
                    if raw_ot:
                        dt_parsed = datetime.fromisoformat(str(raw_ot))
                        order_dt = (
                            dt_parsed.replace(tzinfo=SHANGHAI_TZ)
                            if dt_parsed.tzinfo is None
                            else dt_parsed.astimezone(SHANGHAI_TZ)
                        )
                    else:
                        order_dt = datetime.now(SHANGHAI_TZ)
                    after_cutoff = (order_dt.hour, order_dt.minute) >= (15, 0)
                    base_d = (
                        order_dt.date() + timedelta(days=1) if after_cutoff else order_dt.date()
                    )
                    group_code = None
                    if fund.group_id is not None:
                        group_code = await db.scalar(
                            select(InvestGroup.code).where(InvestGroup.id == fund.group_id)
                        )
                    is_us = _is_us_qdii_fund(fund, group_code)
                    trade_d = (
                        next_qdii_us_trading_day(base_d) if is_us else next_trading_day(base_d)
                    )
                    confirm_est = trade_d + timedelta(days=fund.settle_days)
                    db.add(
                        InvestLot(
                            user_id=user_id,
                            fund_id=fund.id,
                            source="MANUAL",
                            trade_date=trade_d,
                            amount_cents=amt_cents,
                            shares_1e2=0,
                            remaining_shares_1e2=0,
                            nav_1e4=None,
                            status="PENDING_BUY" if act == "BUY" else "PENDING_SELL",
                        )
                    )
                    await db.commit()
                    cutoff_label = "15:00后顺延" if after_cutoff else "15:00前当日"
                    act_label = "买入" if act == "BUY" else "赎回"
                    ok = True
                    detail = (
                        f"已记入「{fund.fund_name}」{act_label} ¥{amt_cents / 100:.2f}"
                        f"（{cutoff_label}，按 {trade_d.isoformat()} 净值确认，"
                        f"预计 {confirm_est.isoformat()} 确认份额）"
                    )

            elif action.action_type == "upsert_dca_schedule":
                fund = await _resolve_action_fund(db, user_id, p, auto_create=True)
                if fund is None:
                    detail = "未找到对应定投基金"
                else:
                    freq = str(p.get("frequency") or "TRADING_DAILY")
                    if freq not in {"TRADING_DAILY", "BIWEEKLY", "MONTHLY_DAYS"}:
                        freq = "TRADING_DAILY"
                    amt_cents = max(100, int(p.get("amount_cents") or 1000))
                    days = [
                        int(d) for d in (p.get("schedule_days") or []) if 1 <= int(d) <= 31
                    ]
                    if freq == "MONTHLY_DAYS" and not days:
                        days = [1]
                    anchor = None
                    if freq == "BIWEEKLY":
                        try:
                            anchor = (
                                date.fromisoformat(str(p["anchor_date"]))
                                if p.get("anchor_date")
                                else datetime.now(SHANGHAI_TZ).date()
                            )
                        except ValueError:
                            anchor = datetime.now(SHANGHAI_TZ).date()
                    kw = str(p.get("match_keyword") or fund.fund_name[:6])[:128]
                    existing_sched = await db.scalar(
                        select(InvestDcaSchedule).where(
                            InvestDcaSchedule.user_id == user_id,
                            InvestDcaSchedule.fund_id == fund.id,
                            InvestDcaSchedule.is_active.is_(True),
                        )
                    )
                    if existing_sched is not None:
                        existing_sched.amount_cents = amt_cents
                        existing_sched.frequency = freq
                        existing_sched.schedule_days = days
                        existing_sched.anchor_date = anchor
                        existing_sched.match_keyword = kw
                    else:
                        db.add(
                            InvestDcaSchedule(
                                user_id=user_id,
                                fund_id=fund.id,
                                amount_cents=amt_cents,
                                frequency=freq,
                                schedule_days=days,
                                anchor_date=anchor,
                                match_keyword=kw,
                            )
                        )
                    await db.commit()
                    ok, detail = True, f"已保存「{fund.fund_name}」定投计划 ¥{amt_cents / 100:.2f}"

            elif action.action_type == "delete_dca_schedule":
                sched_id = p.get("schedule_id")
                fund_id = p.get("fund_id")
                sched = None
                if sched_id is not None:
                    sched = await db.scalar(
                        select(InvestDcaSchedule).where(
                            InvestDcaSchedule.id == int(sched_id),
                            InvestDcaSchedule.user_id == user_id,
                        )
                    )
                elif fund_id is not None:
                    sched = await db.scalar(
                        select(InvestDcaSchedule).where(
                            InvestDcaSchedule.fund_id == int(fund_id),
                            InvestDcaSchedule.user_id == user_id,
                        )
                    )
                if sched is None:
                    detail = "未找到该定投计划"
                else:
                    await db.delete(sched)
                    await db.commit()
                    ok, detail = True, "已删除定投计划"

            elif action.action_type == "upsert_strategy_rule":
                fund_id = int(p.get("fund_id") or 0)
                fund = await db.scalar(
                    select(InvestFund).where(
                        InvestFund.id == fund_id,
                        InvestFund.user_id == user_id,
                    )
                )
                if fund is None:
                    detail = "未找到对应策略基金"
                else:
                    rtype = str(p.get("rule_type") or "TAKE_PROFIT")
                    if rtype not in {"TAKE_PROFIT", "BUY_DIP"}:
                        rtype = "TAKE_PROFIT"
                    amode = str(p.get("action_mode") or "PERCENT")
                    if amode not in {"PERCENT", "FIXED_CENTS"}:
                        amode = "PERCENT"
                    trig_bp = max(100, int(p.get("trigger_return_bp") or 1500))
                    aval = max(1, int(p.get("action_value") or 50))
                    note = str(p.get("note") or "")[:200]
                    existing_rule = await db.scalar(
                        select(InvestStrategyRule).where(
                            InvestStrategyRule.user_id == user_id,
                            InvestStrategyRule.fund_id == fund.id,
                            InvestStrategyRule.rule_type == rtype,
                        )
                    )
                    if existing_rule is not None:
                        existing_rule.trigger_return_bp = trig_bp
                        existing_rule.action_mode = amode
                        existing_rule.action_value = aval
                        existing_rule.note = note
                        existing_rule.is_active = True
                    else:
                        db.add(
                            InvestStrategyRule(
                                user_id=user_id,
                                fund_id=fund.id,
                                rule_type=rtype,
                                trigger_return_bp=trig_bp,
                                action_mode=amode,
                                action_value=aval,
                                note=note,
                            )
                        )
                    await db.commit()
                    ok, detail = True, f"已保存「{fund.fund_name}」策略规则"

            elif action.action_type == "delete_strategy_rule":
                rule_id = int(p.get("rule_id") or 0)
                rule = await db.scalar(
                    select(InvestStrategyRule).where(
                        InvestStrategyRule.id == rule_id,
                        InvestStrategyRule.user_id == user_id,
                    )
                )
                if rule is None:
                    detail = "未找到该策略规则"
                else:
                    await db.delete(rule)
                    await db.commit()
                    ok, detail = True, "已删除策略规则"

            elif action.action_type == "offset_reimbursement":
                exp_id = int(p.get("expense_tx_id") or 0)
                inc_id = int(p.get("income_tx_id") or 0)
                amt_raw = p.get("amount_cents")
                amt_cents = int(amt_raw) if amt_raw is not None else None
                res_off = await transaction_service.offset_reimbursement(
                    db,
                    user_id,
                    OffsetReimbursementRequest(
                        expense_tx_id=exp_id,
                        income_tx_id=inc_id,
                        amount_cents=amt_cents,
                    ),
                )
                ok = True
                detail = f"已核销报销/AA 抵消 ¥{res_off.offset_amount_cents / 100:.2f}"

            elif action.action_type == "delete_transaction":
                tx_id = int(p.get("tx_id") or 0)
                tx_row = (
                    await db.execute(
                        select(Transaction, Account.name)
                        .join(Account, Transaction.account_id == Account.id)
                        .where(Transaction.id == tx_id, Transaction.user_id == user_id)
                    )
                ).first()
                await transaction_service.delete_transaction(db, user_id, tx_id)
                if tx_row is not None:
                    tx_obj, acc_name = tx_row
                    dt_str = tx_obj.occurred_at.astimezone(SHANGHAI_TZ).strftime("%m-%d")
                    note_str = (tx_obj.note or "收支").strip()[:16]
                    ok = True
                    detail = (
                        f"已删除 {dt_str} {acc_name} · {note_str} "
                        f"¥{tx_obj.amount_cents / 100:.2f}"
                    )
                else:
                    ok, detail = True, "已删除该笔收支流水"

            elif action.action_type == "clear_transactions":
                ym = p.get("year_month")
                include_pending = bool(p.get("include_pending", True))
                if ym:
                    resolved_ym, start_utc, end_utc = transaction_service.resolve_month_range(
                        str(ym)
                    )
                    txs = (
                        await db.scalars(
                            select(Transaction)
                            .where(
                                Transaction.user_id == user_id,
                                Transaction.is_deleted.is_(False),
                                Transaction.occurred_at >= start_utc,
                                Transaction.occurred_at < end_utc,
                            )
                            .with_for_update()
                        )
                    ).all()
                    acc_ids = {t.account_id for t in txs} | {
                        t.target_account_id for t in txs if t.target_account_id is not None
                    }
                    acc_map = await transaction_service._lock_accounts(db, user_id, acc_ids)
                    for t in txs:
                        transaction_service._apply_delta(
                            acc_map,
                            t.type,
                            t.amount_cents,
                            t.account_id,
                            t.target_account_id,
                            reverse=True,
                        )
                        t.is_deleted = True
                    if include_pending:
                        await db.execute(
                            update(PendingTransaction)
                            .where(
                                PendingTransaction.user_id == user_id,
                                PendingTransaction.occurred_at >= start_utc,
                                PendingTransaction.occurred_at < end_utc,
                            )
                            .values(merged_into_id=None)
                        )
                        await db.execute(
                            delete(PendingTransaction).where(
                                PendingTransaction.user_id == user_id,
                                PendingTransaction.occurred_at >= start_utc,
                                PendingTransaction.occurred_at < end_utc,
                            )
                        )
                    await db.commit()
                    ok = True
                    detail = f"已清空 {resolved_ym} 共 {len(txs)} 笔收支记录"
                else:
                    txs = (
                        await db.scalars(
                            select(Transaction)
                            .where(
                                Transaction.user_id == user_id,
                                Transaction.is_deleted.is_(False),
                            )
                            .with_for_update()
                        )
                    ).all()
                    if include_pending:
                        await db.execute(
                            update(PendingTransaction)
                            .where(PendingTransaction.user_id == user_id)
                            .values(merged_into_id=None)
                        )
                        await db.execute(
                            delete(PendingTransaction).where(PendingTransaction.user_id == user_id)
                        )
                    else:
                        await db.execute(
                            update(PendingTransaction)
                            .where(PendingTransaction.user_id == user_id)
                            .values(confirmed_tx_id=None)
                        )
                    await db.execute(
                        delete(Transaction).where(Transaction.user_id == user_id)
                    )
                    await db.execute(
                        update(Account)
                        .where(Account.user_id == user_id)
                        .values(balance_cents=0)
                    )
                    await db.commit()
                    ok = True
                    detail = f"已清空全部 {len(txs)} 笔收支记录并归零账户余额"
        except HTTPException as exc:
            await db.rollback()
            detail = str(exc.detail)
        except Exception as exc:
            await db.rollback()
            detail = str(exc)[:200]

        if ok:
            executed += 1
        results.append(
            AiExecuteItemResult(
                action_type=action.action_type,
                summary=action.summary,
                ok=ok,
                detail=detail,
            )
        )

    log_event(
        "ai_actions",
        "execute",
        user_id=user_id,
        requested=len(actions),
        executed_count=executed,
        results=[{"type": r.action_type, "ok": r.ok, "detail": r.detail} for r in results],
    )
    return AiExecuteResponse(
        executed_count=executed,
        results=results,
        budget_alerts=budget_alerts,
    )


_AUDIO_MIME_MAP: dict[str, tuple[str, str]] = {
    "wav": ("wav", "audio/wav"),
    "mp3": ("mp3", "audio/mpeg"),
    "m4a": ("mp4", "audio/mp4"),
    "mp4": ("mp4", "audio/mp4"),
    "ogg": ("ogg", "audio/ogg"),
    "webm": ("webm", "audio/webm"),
}
MAX_AUDIO_BYTES = 10 * 1024 * 1024


async def transcribe_voice_audio(
    audio_bytes: bytes,
    filename: str,
    user_id: int,
) -> AiTranscribeResponse:
    """Transcribe uploaded Chinese voice audio to text using DashScope omni/ASR model."""
    if not audio_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="录音文件为空，请重新录制",
        )
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="录音文件超过 10 MB 上限",
        )
    if not (settings.LLM_API_KEY and settings.LLM_API_BASE_URL):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="未配置语音转写大模型（LLM_API_KEY / LLM_API_BASE_URL）",
        )

    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "wav"
    fmt, mime = _AUDIO_MIME_MAP.get(ext, ("wav", "audio/wav"))
    b64 = base64.b64encode(audio_bytes).decode("ascii")
    model_name = settings.ASR_MODEL.strip() or "qwen3.5-omni-flash"

    try:
        timeout_sec = max(settings.LLM_CLASSIFY_TIMEOUT_SECONDS, 25.0)
        async with httpx.AsyncClient(timeout=timeout_sec) as client:
            resp = await client.post(
                f"{settings.LLM_API_BASE_URL.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {settings.LLM_API_KEY}"},
                json={
                    "model": model_name,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "input_audio",
                                    "input_audio": {
                                        "data": f"data:{mime};base64,{b64}",
                                        "format": fmt,
                                    },
                                },
                                {
                                    "type": "text",
                                    "text": (
                                        "请把这段中文语音准确转写为纯文本，只输出用户说的话，"
                                        "不要添加任何解释或前缀。语境为个人记账与基金理财，"
                                        "常见词汇包括：收支、流水、记账、报销、抵消、定投、"
                                        "持仓、份额、止盈、净值、支付宝、微信、招行。"
                                    ),
                                },
                            ],
                        }
                    ],
                    "temperature": 0,
                },
            )
            resp.raise_for_status()
            text = str(resp.json()["choices"][0]["message"].get("content") or "").strip()
            text = text.strip('"“”')
    except Exception as exc:
        log_event("ai_actions", "transcribe_error", user_id=user_id, error=str(exc)[:200])
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="语音转文字服务暂时不可用，请稍后重试",
        ) from exc

    if not text:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="未识别到有效语音，请靠近麦克风重试",
        )

    log_event(
        "ai_actions",
        "transcribe",
        user_id=user_id,
        audio_bytes=len(audio_bytes),
        format=fmt,
        model=model_name,
        text_len=len(text),
    )
    return AiTranscribeResponse(text=text)
