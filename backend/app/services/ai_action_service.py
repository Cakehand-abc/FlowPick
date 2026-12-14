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
    InvestConfig,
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
from app.schemas.pending import PendingConfirmRequest
from app.schemas.transaction import (
    OffsetReimbursementRequest,
    TransactionCreate,
    TransactionUpdate,
)
from app.services import pending_service, transaction_service
from app.services.category_classifier import infer_icon_key_for_category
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
    "update_transaction",
    "delete_transaction",
    "clear_transactions",
    "create_category",
    "calibrate_account_balance",
    "set_default_account",
    "manage_pending",
    "delete_fund",
    "update_fund",
    "adjust_fund_holding",
    "upsert_dca_schedule",
    "delete_dca_schedule",
    "upsert_strategy_rule",
    "delete_strategy_rule",
    "update_invest_config",
    "update_group_weights",
    "offset_reimbursement",
    "create_manual_fund_trade",
}


async def _get_or_create_category(
    db: AsyncSession,
    user_id: int,
    tx_type: str,
    name: str,
    icon_hint: str | None = None,
) -> Category:
    cleaned = name.strip()[:32]
    existing = await db.scalar(
        select(Category).where(
            or_(Category.user_id.is_(None), Category.user_id == user_id),
            Category.type == tx_type,
            Category.name == cleaned,
            Category.is_archived.is_(False),
        )
    )
    if existing is not None:
        return existing
    cat = Category(
        user_id=user_id,
        type=tx_type,
        name=cleaned,
        icon=infer_icon_key_for_category(cleaned, icon_hint),
        sort_order=99,
    )
    db.add(cat)
    await db.flush()
    return cat


async def _resolve_default_account_id(db: AsyncSession, user_id: int) -> int | None:
    return await db.scalar(
        select(Account.id)
        .where(Account.user_id == user_id, Account.is_archived.is_(False))
        .order_by(Account.sort_order.asc(), Account.id.asc())
        .limit(1)
    )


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
            select(Transaction, Account.name.label("acc_name"), Category.name.label("cat_name"))
            .join(Account, Transaction.account_id == Account.id)
            .outerjoin(Category, Transaction.category_id == Category.id)
            .where(
                Transaction.user_id == user_id,
                Transaction.is_deleted.is_(False),
            )
            .order_by(Transaction.occurred_at.desc(), Transaction.id.desc())
            .limit(50)
        )
    ).all()
    pending_rows = (
        await db.scalars(
            select(PendingTransaction)
            .where(
                PendingTransaction.user_id == user_id,
                PendingTransaction.status == "pending",
            )
            .order_by(PendingTransaction.id.desc())
            .limit(20)
        )
    ).all()
    invest_cfg = await db.scalar(
        select(InvestConfig).where(InvestConfig.user_id == user_id)
    )
    invest_groups = (
        await db.scalars(
            select(InvestGroup)
            .where(InvestGroup.user_id == user_id)
            .order_by(InvestGroup.sort_order.asc(), InvestGroup.id.asc())
        )
    ).all()
    fund_name_by_id = {f.id: f.fund_name for f in funds}

    now_sh = datetime.now(SHANGHAI_TZ)
    ctx_snapshot = {
        "now_shanghai": now_sh.isoformat(timespec="seconds"),
        "accounts": [
            {
                "id": a.id,
                "name": a.name,
                "type": a.type,
                "card_last4": a.card_last4,
                "balance_cents": a.balance_cents,
                "is_default": idx == 0,
            }
            for idx, a in enumerate(accounts)
        ],
        "categories": [{"id": c.id, "type": c.type, "name": c.name} for c in categories],
        "recent_transactions": [
            {
                "id": tx.id,
                "type": tx.type,
                "amount_cents": tx.amount_cents,
                "occurred_at": tx.occurred_at.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M"),
                "account_id": tx.account_id,
                "account": acc_name,
                "category_id": tx.category_id,
                "category": cat_name,
                "note": tx.note,
            }
            for tx, acc_name, cat_name in recent_txs
        ],
        "pending_transactions": [
            {
                "id": pt.id,
                "type": pt.type,
                "amount_cents": pt.amount_cents,
                "merchant": pt.merchant,
                "occurred_at": pt.occurred_at.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M"),
                "raw_subject": pt.raw_subject[:80],
            }
            for pt in pending_rows
        ],
        "invest_config": (
            {
                "cold_start_min_aum_cents": invest_cfg.cold_start_min_aum_cents,
                "rebalance_min_aum_cents": invest_cfg.rebalance_min_aum_cents,
                "min_trade_amount_cents": invest_cfg.min_trade_amount_cents,
                "min_sell_amount_cents": invest_cfg.min_sell_amount_cents,
                "qdii_sell_buffer_bp": invest_cfg.qdii_sell_buffer_bp,
                "weight_deviation_bp": invest_cfg.weight_deviation_bp,
            }
            if invest_cfg is not None
            else None
        ),
        "invest_groups": [
            {
                "id": g.id,
                "code": g.code,
                "name": g.name,
                "target_weight_bp": g.target_weight_bp,
                "is_qdii": g.is_qdii,
                "upper_threshold_bp": g.upper_threshold_bp,
                "lower_threshold_bp": g.lower_threshold_bp,
            }
            for g in invest_groups
        ],
        "funds": [
            {
                "id": f.id,
                "group_id": f.group_id,
                "account_id": f.account_id,
                "code": f.fund_code,
                "name": f.fund_name,
                "status": f.status,
                "buy_priority": f.buy_priority,
                "sell_priority": f.sell_priority,
                "daily_limit_cents": f.daily_purchase_limit_cents,
                "buy_fee_bp": f.buy_fee_bp,
                "annual_fee_bp": f.annual_fee_bp,
            }
            for f in funds
        ],
        "dca_schedules": [
            {
                "id": s.id,
                "fund_id": s.fund_id,
                "fund_name": fund_name_by_id.get(s.fund_id, ""),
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
                "fund_name": fund_name_by_id.get(r.fund_id, ""),
                "rule_type": r.rule_type,
                "trigger_return_bp": r.trigger_return_bp,
                "action_mode": r.action_mode,
                "action_value": r.action_value,
                "note": r.note,
                "is_active": r.is_active,
            }
            for r in rules
        ],
    }

    prompt = (
        "你是拥有最高执行权限的个人记账与资产配置管家 FlowPick。\n"
        "请结合用户的真实账户/分类/流水/待确认账单/基金/定投/策略规则上下文，"
        "直接把用户自然语言指令解析成可执行 JSON。\n"
        "严格返回 JSON 对象，格式：\n"
        '{"reply":"给用户的简短中文说明(如果是查账/统计问题可直接在这里汇总回答)","actions":[...]}\n'
        '其中 actions 数组每项格式：{"action_type":"...","summary":"单条中文摘要",'
        '"risk_level":"normal"|"danger","params":{...}}\n\n'
        "权限说明：\n"
        "- 若用户在【查账/统计/询问余额或规则】，直接基于上下文计算精准数值"
        "在 reply 中回答，actions 可为空 []。\n"
        "- 默认付款账户：若用户未指明付款方式，优先选用上下文中 is_default=true "
        "的账户（如工行卡），严禁擅自默认招商银行。\n"
        "- 允许直接新建分类：若现有 categories 不合适，可在 create_transaction/"
        'update_transaction 中填 new_category_name（如"宠物医疗"）或用 create_category。\n'
        "- 除删除/清空类操作（risk_level=danger）外，其余新增/修改记账、止盈加仓规则、"
        "定投计划、持仓、再平衡权重等均设 risk_level=normal。\n\n"
        "支持的 action_type 及 params 字段说明：\n"
        '1. "create_transaction": {"type":"expense"|"income"|"transfer",'
        '"amount_cents":正整数分,"account_id":整数或null,"target_account_id":整数或null,'
        '"category_id":整数或null,"new_category_name":"需要自动新建的2~6字分类名或null",'
        '"new_category_icon":"图标key或null","occurred_at":"ISO8601时间或null","note":"商户或备注"}\n'
        '2. "update_transaction": {"tx_id":整数,"type":"expense"|"income"|"transfer"|null,'
        '"amount_cents":正整数分或null,"account_id":整数或null,"target_account_id":整数或null,'
        '"category_id":整数或null,"new_category_name":"新分类名或null","occurred_at":"ISO8601或null",'
        '"note":"新备注或null"} (修改已有记账流水，从 recent_transactions 找 tx_id)\n'
        '3. "delete_transaction": {"tx_id":整数} (risk_level=danger)\n'
        '4. "clear_transactions": {"year_month":"YYYY-MM"或null,"include_pending":true} '
        "(risk_level=danger)\n"
        '5. "create_category": {"type":"expense"|"income","name":"分类名","icon":"图标key或null"}\n'
        '6. "calibrate_account_balance": {"account_id":整数,"balance_cents":整数分} '
        "(校准账户实际余额)\n"
        '7. "set_default_account": {"account_id":整数} (设为首选默认账户)\n'
        '8. "manage_pending": {"pending_id":整数,"decision":"confirm"|"ignore",'
        '"account_id":整数或null,"category_id":整数或null,"new_category_name":"新分类名或null"}\n'
        '9. "delete_fund": {"fund_id":整数} (risk_level=danger)\n'
        '10. "update_fund": {"fund_id":整数或null,"fund_name":"基金名(可替代fund_id)",'
        '"fund_code":"6位代码或null","group_id":整数或null,"account_id":"平台如CMB/南方基金或null",'
        '"status":"ACTIVE"|"LEGACY_HOLD"|null,"dividend_mode":"REINVEST"|"CASH"|null,'
        '"buy_priority":整数或null,"sell_priority":整数或null,'
        '"daily_purchase_limit_cents":正整数分或null,"clear_limit":布尔值,'
        '"buy_fee_bp":整数或null,"annual_fee_bp":整数或null,'
        '"free_redemption_days":整数或null,"settle_days":整数或null}\n'
        '11. "adjust_fund_holding": {"fund_id":整数或null,"fund_name":"基金名称",'
        '"actual_shares_1e2":份额乘100整数或null,'
        '"actual_value_cents":金额乘100整数或null,"actual_cost_cents":成本乘100整数或null}\n'
        '12. "upsert_dca_schedule": {"fund_id":整数或null,'
        '"fund_name":"基金名称(若funds里没有也可填，将自动建档)",'
        '"fund_code":"6位代码或null","amount_cents":每期正整数分,'
        '"frequency":"TRADING_DAILY"|"BIWEEKLY"|"MONTHLY_DAYS","schedule_days":[整数列表],'
        '"anchor_date":"YYYY-MM-DD或null","match_keyword":"匹配词"}\n'
        '13. "delete_dca_schedule": {"schedule_id":整数} (或 {"fund_id":整数}, risk_level=danger)\n'
        '14. "upsert_strategy_rule": {"rule_id":整数或null,"fund_id":整数或null,'
        '"fund_name":"基金名(可替代fund_id)","fund_code":"6位代码或null",'
        '"rule_type":"TAKE_PROFIT"|"BUY_DIP","trigger_return_bp":百分比乘100正整数(如15%为1500),'
        '"action_mode":"PERCENT"|"FIXED_CENTS","action_value":整数,'
        '"is_active":布尔值,"note":"备注"}\n'
        '15. "delete_strategy_rule": {"rule_id":整数} (risk_level=danger)\n'
        '16. "update_invest_config": {"cold_start_min_aum_cents":整数或null,'
        '"rebalance_min_aum_cents":整数或null,"min_sell_amount_cents":整数或null,'
        '"min_trade_amount_cents":整数或null,"qdii_sell_buffer_bp":整数或null,'
        '"weight_deviation_bp":整数或null}\n'
        '17. "update_group_weights": {"groups":[{"group_id":整数,"target_weight_bp":整数或null,'
        '"is_qdii":布尔或null,"upper_threshold_bp":整数或null,"lower_threshold_bp":负整数或null}]}\n'
        '18. "offset_reimbursement": {"expense_tx_id":整数,"income_tx_id":整数,'
        '"amount_cents":抵消分或null}\n'
        '19. "create_manual_fund_trade": {"fund_id":整数或null,"fund_name":"基金名称",'
        '"action":"BUY"|"SELL","amount_cents":正整数分,"order_time":"ISO8601时间或null"}\n\n'
        "注意：\n"
        "- 金额在 params 中一律换算成整数分（18.5 元 -> 1850）。\n"
        "- 给用户看的 reply 和 summary 中严禁出现数据库 ID（如 ID 51、#51）或“分”（如 5900分）！\n"
        "- 份额一律乘 100 取整（100 份 -> 10000）。\n"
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
        account_id = await _resolve_default_account_id(db, user_id)
    if account_id is None:
        return False, "未找到可用账户"

    target_account_id = params.get("target_account_id")
    category_id = params.get("category_id")
    if tx_type != "transfer":
        target_account_id = None
        new_cat_name = str(params.get("new_category_name") or "").strip()
        if category_id is None and new_cat_name:
            created_cat = await _get_or_create_category(
                db, user_id, tx_type, new_cat_name, params.get("new_category_icon")
            )
            category_id = created_cat.id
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


async def _exec_update_transaction(
    db: AsyncSession,
    user_id: int,
    params: dict[str, Any],
    alerts_out: list[BudgetAlertOut],
) -> tuple[bool, str]:
    tx_id = int(params.get("tx_id") or 0)
    if tx_id <= 0:
        return False, "缺少有效流水标识"
    existing_tx = await db.scalar(
        select(Transaction).where(
            Transaction.id == tx_id,
            Transaction.user_id == user_id,
            Transaction.is_deleted.is_(False),
        )
    )
    if existing_tx is None:
        return False, "未找到要修改的收支流水"

    patch: dict[str, Any] = {}
    new_type = params.get("type")
    if new_type in {"expense", "income", "transfer"}:
        patch["type"] = new_type
    eff_type = str(patch.get("type") or existing_tx.type)
    if params.get("amount_cents") is not None:
        amt = int(params["amount_cents"])
        if amt <= 0 or amt > MAX_AMOUNT_CENTS:
            return False, "金额超出允许范围"
        patch["amount_cents"] = amt
    if params.get("account_id") is not None:
        patch["account_id"] = int(params["account_id"])
    if "target_account_id" in params and params.get("target_account_id") is not None:
        patch["target_account_id"] = int(params["target_account_id"])
    new_cat_name = str(params.get("new_category_name") or "").strip()
    if eff_type != "transfer":
        if new_cat_name:
            cat = await _get_or_create_category(
                db, user_id, eff_type, new_cat_name, params.get("new_category_icon")
            )
            patch["category_id"] = cat.id
        elif params.get("category_id") is not None:
            patch["category_id"] = int(params["category_id"])
    if params.get("occurred_at"):
        try:
            patch["occurred_at"] = datetime.fromisoformat(str(params["occurred_at"]))
        except ValueError:
            pass
    if params.get("note") is not None:
        patch["note"] = str(params["note"])[:255]

    tx_out = await transaction_service.update_transaction(
        db, user_id, tx_id, TransactionUpdate(**patch)
    )
    alerts_out.extend(tx_out.budget_alerts)
    label = tx_out.note or tx_out.category_name or "收支"
    return True, f"已修改流水「{label}」¥{tx_out.amount_cents / 100:.2f}"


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

            elif action.action_type == "update_transaction":
                ok, detail = await _exec_update_transaction(db, user_id, p, budget_alerts)

            elif action.action_type == "create_category":
                cat_type = "income" if p.get("type") == "income" else "expense"
                cat_name = str(p.get("name") or "").strip()
                if not cat_name:
                    detail = "分类名称不能为空"
                else:
                    cat = await _get_or_create_category(
                        db, user_id, cat_type, cat_name, p.get("icon")
                    )
                    await db.commit()
                    ok, detail = True, f"已就绪分类「{cat.name}」"

            elif action.action_type == "calibrate_account_balance":
                acc_id = int(p.get("account_id") or 0)
                acc = await db.scalar(
                    select(Account)
                    .where(Account.id == acc_id, Account.user_id == user_id)
                    .with_for_update()
                )
                if acc is None:
                    detail = "未找到对应账户"
                else:
                    new_bal = int(p.get("balance_cents") or 0)
                    acc.balance_cents = new_bal
                    await db.commit()
                    ok, detail = True, f"已将「{acc.name}」余额校准为 ¥{new_bal / 100:.2f}"

            elif action.action_type == "set_default_account":
                acc_id = int(p.get("account_id") or 0)
                accs = (
                    await db.scalars(
                        select(Account)
                        .where(Account.user_id == user_id, Account.is_archived.is_(False))
                        .order_by(Account.sort_order.asc(), Account.id.asc())
                    )
                ).all()
                target_acc = next((a for a in accs if a.id == acc_id), None)
                if target_acc is None:
                    detail = "未找到对应账户"
                else:
                    order = 1
                    for a in accs:
                        if a.id == target_acc.id:
                            a.sort_order = 0
                        else:
                            a.sort_order = order
                            order += 1
                    await db.commit()
                    ok, detail = True, f"已将「{target_acc.name}」设为默认账户"

            elif action.action_type == "manage_pending":
                pid = int(p.get("pending_id") or 0)
                decision = str(p.get("decision") or "confirm").lower()
                pending_obj = await db.scalar(
                    select(PendingTransaction).where(
                        PendingTransaction.id == pid,
                        PendingTransaction.user_id == user_id,
                    )
                )
                if pending_obj is None:
                    detail = "未找到该待确认记录"
                elif decision == "ignore":
                    await pending_service.ignore_pending(db, user_id, pid)
                    ok, detail = True, f"已丢弃待确认「{pending_obj.merchant}」"
                else:
                    acc_id = p.get("account_id") or pending_obj.matched_account_id
                    if acc_id is None:
                        acc_id = await _resolve_default_account_id(db, user_id)
                    if acc_id is None:
                        detail = "未找到可用账户"
                    else:
                        new_cat = str(p.get("new_category_name") or "").strip()
                        confirm_req = PendingConfirmRequest(
                            account_id=int(acc_id),
                            category_id=int(p["category_id"]) if p.get("category_id") else None,
                            create_new_category=bool(new_cat),
                            new_category_name=new_cat or None,
                        )
                        tx_out = await pending_service.confirm_pending(
                            db, user_id, pid, confirm_req
                        )
                        budget_alerts.extend(tx_out.budget_alerts)
                        ok = True
                        detail = (
                            f"已入账「{pending_obj.merchant}」"
                            f"¥{tx_out.amount_cents / 100:.2f}"
                        )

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
                    if p.get("group_id") is not None:
                        grp = await db.scalar(
                            select(InvestGroup).where(
                                InvestGroup.id == int(p["group_id"]),
                                InvestGroup.user_id == user_id,
                            )
                        )
                        if grp is not None:
                            fund.group_id = grp.id
                    if p.get("account_id"):
                        fund.account_id = str(p["account_id"]).strip()[:32]
                    if p.get("status") in {"ACTIVE", "LEGACY_HOLD"}:
                        fund.status = p["status"]
                    if p.get("dividend_mode") in {"REINVEST", "CASH"}:
                        fund.dividend_mode = p["dividend_mode"]
                    if p.get("buy_priority") is not None:
                        fund.buy_priority = max(1, int(p["buy_priority"]))
                    if p.get("sell_priority") is not None:
                        fund.sell_priority = max(1, int(p["sell_priority"]))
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
                rule_id_raw = p.get("rule_id")
                existing_by_id = None
                if rule_id_raw is not None:
                    existing_by_id = await db.scalar(
                        select(InvestStrategyRule).where(
                            InvestStrategyRule.id == int(rule_id_raw),
                            InvestStrategyRule.user_id == user_id,
                        )
                    )
                fund = (
                    await db.scalar(
                        select(InvestFund).where(InvestFund.id == existing_by_id.fund_id)
                    )
                    if existing_by_id is not None
                    else await _resolve_action_fund(db, user_id, p, auto_create=False)
                )
                if fund is None:
                    detail = "未找到对应策略基金"
                else:
                    rtype = str(
                        p.get("rule_type")
                        or (existing_by_id.rule_type if existing_by_id else "TAKE_PROFIT")
                    )
                    if rtype not in {"TAKE_PROFIT", "BUY_DIP"}:
                        rtype = "TAKE_PROFIT"
                    amode = str(
                        p.get("action_mode")
                        or (existing_by_id.action_mode if existing_by_id else "PERCENT")
                    )
                    if amode not in {"PERCENT", "FIXED_CENTS"}:
                        amode = "PERCENT"
                    trig_bp = max(
                        100,
                        int(
                            p.get("trigger_return_bp")
                            or (existing_by_id.trigger_return_bp if existing_by_id else 1500)
                        ),
                    )
                    aval = max(
                        1,
                        int(
                            p.get("action_value")
                            or (existing_by_id.action_value if existing_by_id else 50)
                        ),
                    )
                    note = str(
                        p.get("note")
                        if p.get("note") is not None
                        else (existing_by_id.note if existing_by_id else "")
                    )[:200]
                    is_active = bool(p.get("is_active", True))
                    target_rule = existing_by_id
                    if target_rule is None:
                        target_rule = await db.scalar(
                            select(InvestStrategyRule).where(
                                InvestStrategyRule.user_id == user_id,
                                InvestStrategyRule.fund_id == fund.id,
                                InvestStrategyRule.rule_type == rtype,
                            )
                        )
                    if target_rule is not None:
                        target_rule.rule_type = rtype
                        target_rule.trigger_return_bp = trig_bp
                        target_rule.action_mode = amode
                        target_rule.action_value = aval
                        target_rule.note = note
                        target_rule.is_active = is_active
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
                                is_active=is_active,
                            )
                        )
                    await db.commit()
                    ok, detail = True, f"已保存「{fund.fund_name}」策略规则"

            elif action.action_type == "update_invest_config":
                await seed_default_invest_portfolio(db, user_id)
                cfg = await db.scalar(
                    select(InvestConfig).where(InvestConfig.user_id == user_id)
                )
                assert cfg is not None
                for field in (
                    "cold_start_min_aum_cents",
                    "rebalance_min_aum_cents",
                    "weight_deviation_bp",
                    "min_trade_amount_cents",
                    "min_sell_amount_cents",
                    "qdii_sell_buffer_bp",
                    "monthly_trading_days",
                ):
                    if p.get(field) is not None:
                        setattr(cfg, field, max(0, int(p[field])))
                await db.commit()
                ok, detail = True, "已更新再平衡风控参数"

            elif action.action_type == "update_group_weights":
                groups = (
                    await db.scalars(
                        select(InvestGroup).where(InvestGroup.user_id == user_id)
                    )
                ).all()
                by_id = {g.id: g for g in groups}
                updates = p.get("groups") or []
                if not isinstance(updates, list) or not updates:
                    detail = "未提供资产桶参数"
                else:
                    weight_updated = any(
                        isinstance(item, dict) and item.get("target_weight_bp") is not None
                        for item in updates
                    )
                    new_weights = {g.id: g.target_weight_bp for g in groups}
                    for item in updates:
                        if not isinstance(item, dict):
                            continue
                        gid = int(item.get("group_id") or 0)
                        grp = by_id.get(gid)
                        if grp is None:
                            continue
                        if item.get("target_weight_bp") is not None:
                            new_weights[gid] = max(0, min(10000, int(item["target_weight_bp"])))
                        if item.get("is_qdii") is not None:
                            grp.is_qdii = bool(item["is_qdii"])
                        if item.get("upper_threshold_bp") is not None:
                            grp.upper_threshold_bp = max(
                                100, min(5000, int(item["upper_threshold_bp"]))
                            )
                        if item.get("lower_threshold_bp") is not None:
                            grp.lower_threshold_bp = -max(
                                100, min(5000, abs(int(item["lower_threshold_bp"])))
                            )
                    if weight_updated and sum(new_weights.values()) != 10000:
                        await db.rollback()
                        detail = "目标权重总和必须等于 100% (10000 bp)"
                    else:
                        for gid, w in new_weights.items():
                            by_id[gid].target_weight_bp = w
                        await db.commit()
                        ok, detail = True, "已更新资产桶配置与阈值"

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
