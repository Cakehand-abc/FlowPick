"""CMB holdings screenshot VLM reconciliation & integer-exact share calibration."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.constants import SHANGHAI_TZ
from app.core.logging_config import log_event
from app.models.invest import (
    InvestDcaSchedule,
    InvestFund,
    InvestGroup,
    InvestLot,
    InvestNavHistory,
)
from app.schemas.invest import (
    DcaImportCommitItem,
    DcaScreenshotItemOut,
    ReconcileCommitItem,
    ReconcileDiffItem,
)
from app.services.invest.nav_sync import sync_single_fund_nav

_NOISE_RE = re.compile(
    r"(?:[(（]QDII[)）]|[(（]LOF[)）]|[(（]ETF联接[)）]|人民币|发起式|联接|指数|证券投资基金|ETF|LOF|[\s()（）\-·])",
    re.IGNORECASE,
)
_SHARE_CLASS_RE = re.compile(r"([ACEI])$", re.IGNORECASE)

_COMMON_FUND_CODES: tuple[tuple[str, str], ...] = (
    ("华夏沪深300", "000051"),
    ("大成标普500等权重", "096001"),
    ("广发中债1-3年农发债", "009504"),
    ("华夏黄金", "008701"),
    ("易方达红利低波", "020602"),
    ("易方达中证红利低波", "020602"),
    ("摩根标普500", "017641"),
    ("摩根纳斯达克100", "019172"),
    ("南方纳斯达克100", "016452"),
    ("景顺长城沪深300", "000311"),
    ("博时黄金", "002610"),
    ("华安黄金", "000216"),
)


def _normalize_fund_name(name: str) -> tuple[str, str]:
    """Strip platform noise tokens and return (core_name, share_class)."""
    stripped = _NOISE_RE.sub("", name.strip())
    stripped = stripped.replace("中证", "").replace("低波动", "低波")
    m = _SHARE_CLASS_RE.search(stripped)
    share_class = m.group(1).upper() if m else ""
    core = stripped[: -len(share_class)] if share_class else stripped
    return core, share_class


def _fuzzy_match_fund(fname: str, funds: list[InvestFund]) -> InvestFund | None:
    """Match screenshot fund name against user's funds ignoring platform suffix differences."""
    target_core, target_cls = _normalize_fund_name(fname)
    if not target_core:
        return None

    for f in funds:
        f_core, f_cls = _normalize_fund_name(f.fund_name)
        if f_core == target_core and (not target_cls or not f_cls or target_cls == f_cls):
            return f

    for f in funds:
        f_core, f_cls = _normalize_fund_name(f.fund_name)
        if not f_core or (target_cls and f_cls and target_cls != f_cls):
            continue
        if (
            min(len(f_core), len(target_core)) >= 4
            and (f_core in target_core or target_core in f_core)
        ):
            return f

    best_fund: InvestFund | None = None
    best_score = 0.0
    t_chars = set(target_core)
    for f in funds:
        f_core, f_cls = _normalize_fund_name(f.fund_name)
        if not f_core or (target_cls and f_cls and target_cls != f_cls):
            continue
        f_chars = set(f_core)
        inter = len(t_chars & f_chars)
        union = len(t_chars | f_chars)
        jaccard = inter / union if union else 0.0
        overlap = inter / min(len(t_chars), len(f_chars))
        same_brand = len(f_core) >= 2 and len(target_core) >= 2 and f_core[:2] == target_core[:2]
        if (same_brand and overlap >= 0.72 and jaccard >= 0.50) or jaccard >= 0.80:
            if jaccard > best_score:
                best_score = jaccard
                best_fund = f
    return best_fund


async def _lookup_fund_code(
    fund_name: str,
    hint_code: Any,
    used_codes: set[str],
) -> str:
    """Resolve 6-digit fund code via VLM hint, built-in table, Eastmoney search, or synthetic."""
    if hint_code is not None:
        cleaned = str(hint_code).strip()
        if re.fullmatch(r"\d{6}", cleaned):
            return cleaned

    target_core, _ = _normalize_fund_name(fund_name)
    for key, code in _COMMON_FUND_CODES:
        key_core, _ = _normalize_fund_name(key)
        if key_core and (key_core in target_core or target_core in key_core):
            return code

    if settings.APP_ENV != "test" and fund_name:
        try:
            url = (
                "https://fundsuggest.eastmoney.com/FundSearch/api/FundSearchAPI.ashx"
                f"?m=1&key={quote(fund_name[:40])}"
            )
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(url)
                if resp.status_code == 200:
                    datas = resp.json().get("Datas") or []
                    for row in datas:
                        code = str(row.get("CODE") or "").strip()
                        cat = str(row.get("CATEGORYDESC") or "")
                        if re.fullmatch(r"\d{6}", code) and (not cat or "基金" in cat):
                            return code
        except Exception:
            pass

    seed_num = int(hashlib.sha256(fund_name.encode("utf-8")).hexdigest()[:6], 16) % 100000
    while True:
        candidate = f"9{seed_num:05d}"
        if candidate not in used_codes:
            return candidate
        seed_num = (seed_num + 1) % 100000


def _infer_group_id(
    fname: str,
    hint_group_code: Any,
    groups: list[InvestGroup],
) -> int | None:
    """Map fund name or VLM group hint to the best matching user InvestGroup id."""
    if not groups:
        return None
    by_code = {g.code: g.id for g in groups}
    if isinstance(hint_group_code, str) and hint_group_code.strip() in by_code:
        return by_code[hint_group_code.strip()]

    lowered = fname.upper()
    rules: tuple[tuple[tuple[str, ...], str], ...] = (
        (("标普", "S&P", "500"), "US_SP500"),
        (("纳斯达克", "纳指", "NDX", "NASDAQ"), "US_NDX100"),
        (("沪深300", "CSI300", "300"), "CN_CSI300"),
        (("红利", "低波", "DIVIDEND"), "CN_DIVIDEND"),
        (("黄金", "GOLD"), "GOLD"),
        (("债", "BOND"), "BOND"),
    )
    for kws, g_code in rules:
        if any(kw in lowered for kw in kws) and g_code in by_code:
            return by_code[g_code]
    return groups[0].id


def _build_vlm_hints_block(
    existing_funds: list[InvestFund] | None,
    existing_groups: list[InvestGroup] | None,
) -> str:
    hints_block = ""
    if existing_funds:
        fund_lines = "\n".join(
            f"- {f.fund_code}: {f.fund_name}" for f in existing_funds[:30]
        )
        hints_block += (
            "\n用户系统已有基金库（注意：只有当【基金公司品牌】和【追踪标的】都完全一致，"
            "仅差“人民币/发起式/(QDII)”等后缀时才能填下方 code；若基金公司不同——"
            "例如“华夏沪深300”与“景顺长城沪深300”属于不同公司产品——"
            "必须把 fund_code 设为 null，并一字不差抄写截图原名称）：\n"
            f"{fund_lines}\n"
        )
    if existing_groups:
        grp_lines = ", ".join(f"{g.code}({g.name})" for g in existing_groups)
        hints_block += f"可选配置分组 group_code：{grp_lines}\n"
    return hints_block


async def _call_vlm_json_list(
    image_bytes: bytes,
    content_type: str,
    prompt: str,
    log_scope: str,
) -> list[dict[str, Any]]:
    vlm_key = (settings.VLM_API_KEY or settings.LLM_API_KEY).strip()
    vlm_base = (settings.VLM_API_BASE_URL or settings.LLM_API_BASE_URL).strip()
    vlm_model = (settings.VLM_MODEL or settings.LLM_MODEL).strip()
    if not vlm_key or not vlm_base or not vlm_model:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="未配置 VLM 视觉模型（VLM_API_KEY / VLM_API_BASE_URL / VLM_MODEL），请手动录入",
        )

    b64 = base64.b64encode(image_bytes).decode("ascii")
    data_url = f"data:{content_type};base64,{b64}"
    base_url = vlm_base.rstrip("/")
    payload = {
        "model": vlm_model,
        "temperature": 0,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
    }
    headers = {
        "Authorization": f"Bearer {vlm_key}",
        "Content-Type": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(f"{base_url}/chat/completions", json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPStatusError as exc:
        snippet = exc.response.text[:160]
        log_event(
            log_scope,
            "error",
            model=vlm_model,
            image_bytes=len(image_bytes),
            status_code=exc.response.status_code,
            error=snippet,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"VLM 视觉模型请求失败（HTTP {exc.response.status_code}）：{snippet}",
        ) from exc
    except httpx.HTTPError as exc:
        log_event(
            log_scope,
            "error",
            model=vlm_model,
            image_bytes=len(image_bytes),
            error=str(exc)[:200],
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"VLM 视觉模型请求失败：{exc}",
        ) from exc

    try:
        content = data["choices"][0]["message"]["content"].strip()
        if content.startswith("```"):
            content = content.strip("`")
            if content.startswith("json"):
                content = content[4:].strip()
        parsed = json.loads(content)
        if not isinstance(parsed, list):
            raise ValueError("VLM response is not a JSON list")
        log_event(
            log_scope,
            "parsed",
            model=vlm_model,
            image_bytes=len(image_bytes),
            extracted_count=len(parsed),
        )
        return parsed
    except (json.JSONDecodeError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="VLM 截图识别结果格式异常，请重试或手动录入",
        ) from exc


async def resolve_or_create_fund(
    db: AsyncSession,
    user_id: int,
    *,
    fund_code: str | None,
    fund_name: str | None,
    group_code: str | None = None,
    funds: list[InvestFund] | None = None,
    groups: list[InvestGroup] | None = None,
    auto_create: bool = True,
) -> tuple[InvestFund | None, bool]:
    """Match a fund by code/fuzzy name, optionally auto-creating it if missing."""
    if funds is None:
        funds = list(
            (await db.scalars(select(InvestFund).where(InvestFund.user_id == user_id))).all()
        )
    if groups is None:
        groups = list(
            (await db.scalars(select(InvestGroup).where(InvestGroup.user_id == user_id))).all()
        )

    by_code = {f.fund_code: f for f in funds}
    cleaned_code = str(fund_code).strip() if fund_code else ""
    cleaned_name = (fund_name or "").strip()

    matched = by_code.get(cleaned_code) if cleaned_code else None
    if matched is not None and cleaned_name:
        req_core, _ = _normalize_fund_name(cleaned_name)
        mat_core, _ = _normalize_fund_name(matched.fund_name)
        if len(req_core) >= 2 and len(mat_core) >= 2 and req_core[:2] != mat_core[:2]:
            matched = None
            cleaned_code = ""
    if matched is None and cleaned_name:
        matched = _fuzzy_match_fund(cleaned_name, funds)
    if matched is not None or not auto_create or not cleaned_name:
        return matched, False

    resolved_code = await _lookup_fund_code(cleaned_name, cleaned_code or None, set(by_code.keys()))
    if resolved_code in by_code:
        return by_code[resolved_code], False

    group_id = _infer_group_id(cleaned_name, group_code, groups)
    new_fund = InvestFund(
        user_id=user_id,
        group_id=group_id,
        fund_code=resolved_code,
        fund_name=cleaned_name[:128],
        status="ACTIVE",
        settle_days=1,
    )
    db.add(new_fund)
    await db.commit()
    await db.refresh(new_fund)
    funds.append(new_fund)
    log_event(
        "invest_reconcile",
        "auto_create_fund",
        user_id=user_id,
        fund_id=new_fund.id,
        fund_code=resolved_code,
        fund_name=new_fund.fund_name,
        group_id=group_id,
    )
    if settings.APP_ENV != "test" and not resolved_code.startswith("9"):
        try:
            await sync_single_fund_nav(db, resolved_code)
        except Exception:
            pass
    return new_fund, True


async def parse_holdings_screenshot(
    image_bytes: bytes,
    content_type: str,
    existing_funds: list[InvestFund] | None = None,
    existing_groups: list[InvestGroup] | None = None,
) -> list[dict[str, Any]]:
    """Call VLM to extract holdings [{fund_code, fund_name, group_code, actual_shares_1e2, ...}]."""
    hints_block = _build_vlm_hints_block(existing_funds, existing_groups)
    prompt = (
        "请从这张基金持仓截图中提取每只基金的持仓信息（支持招行、支付宝、天天基金、且慢等任意平台）。"
        "严格返回 JSON 数组，不要输出任何额外文字。格式："
        '[{"fund_code": "017641"或null, "fund_name": "基金名称", '
        '"group_code": "可选配置分组code或null", '
        '"actual_shares_1e2": 整数(份额乘100取整，无份额填null), '
        '"actual_value_cents": 整数(当前持仓金额乘100取整，无填null), '
        '"holding_profit_cents": 整数(持仓收益乘100取整，可为负数，无填null)}]'
        f"{hints_block}"
    )
    return await _call_vlm_json_list(image_bytes, content_type, prompt, "invest_vlm")


async def parse_dca_screenshot(
    image_bytes: bytes,
    content_type: str,
    existing_funds: list[InvestFund] | None = None,
    existing_groups: list[InvestGroup] | None = None,
) -> list[dict[str, Any]]:
    """Call VLM to extract recurring DCA plans from CMB/Alipay/Tiantian Fund screenshots."""
    hints_block = _build_vlm_hints_block(existing_funds, existing_groups)
    prompt = (
        "请从这张基金定投计划截图中【严格按从上到下每个独立白色卡片】逐一提取全部定投计划"
        "（每张卡片包含顶部黑色加粗基金全称、中间周期与每期金额、底部灰色‘预计YYYY-MM-DD扣款’提示）。\n"
        "严格要求：\n"
        "1. 每张卡片单独生成 1 条 JSON，切勿遗漏卡片或把相邻两张卡片的名称/日期串位；\n"
        "2. fund_name 必须一字不差抄写该卡片顶部的基金全称，不同基金公司绝不混用代码；\n"
        "3. anchor_date 必须严格提取该卡片底部自己的‘预计YYYY-MM-DD...’日期，"
        "切勿臆测或沿用上一张。\n"
        "严格返回 JSON 数组，不要输出任何额外文字。格式：\n"
        '[{"fund_code": "6位代码或null", "fund_name": "该卡片顶部的基金全称", '
        '"group_code": "可选配置分组code或null", '
        '"amount_cents": 整数(每期定投金额乘100取整，例如100.00元填10000), '
        '"frequency": "TRADING_DAILY"|"BIWEEKLY"|"MONTHLY_DAYS", '
        '"anchor_date": "YYYY-MM-DD或null'
        '(直接填写该卡片底部‘预计YYYY-MM-DD扣款’的日期)", '
        '"schedule_days": [整数日列表(仅MONTHLY_DAYS如每月7日定投填[7]，否则[])], '
        '"weekday": 整数或null(1=周一..7=周日，每周/每两周周四填4), '
        '"raw_freq_text": "该卡片原始周期文案(如每2周周四定投/每天定投/每月7日定投)", '
        '"is_paused": 布尔值(若明显标注已暂停则true，进行中则false)}]\n'
        "周期映射规则：\n"
        "- 每天/每交易日/每日定投 -> TRADING_DAILY\n"
        "- 每两周/每2周/双周/每周定投 -> BIWEEKLY\n"
        "- 每月X日/每月X号定投 -> MONTHLY_DAYS，同时把 X 放入 schedule_days\n"
        f"{hints_block}"
    )
    return await _call_vlm_json_list(image_bytes, content_type, prompt, "invest_dca_vlm")


def _parse_opt_int(raw: Any, *, allow_negative: bool = False) -> int | None:
    """Safely convert numeric/string JSON fields to integer fixed-point values."""
    if raw is None or raw == "":
        return None
    try:
        cleaned = str(raw).replace(",", "").strip()
        val = int(Decimal(cleaned))
        return val if allow_negative else max(0, val)
    except (InvalidOperation, ValueError, TypeError):
        return None


async def build_reconcile_diffs(
    db: AsyncSession,
    user_id: int,
    extracted: list[dict[str, Any]],
    *,
    auto_create: bool = False,
) -> list[ReconcileDiffItem]:
    """Compare extracted VLM holdings against user's funds, optionally auto-creating missing."""
    funds = list(
        (await db.scalars(select(InvestFund).where(InvestFund.user_id == user_id))).all()
    )
    groups = list(
        (await db.scalars(select(InvestGroup).where(InvestGroup.user_id == user_id))).all()
    )
    lots = (
        await db.scalars(
            select(InvestLot).where(
                InvestLot.user_id == user_id,
                InvestLot.status == "CONFIRMED",
            )
        )
    ).all()

    latest_nav_by_code: dict[str, int] = {}
    fund_codes = [f.fund_code for f in funds]
    if fund_codes:
        nav_rows = (
            await db.execute(
                select(InvestNavHistory.fund_code, InvestNavHistory.nav_1e4)
                .where(InvestNavHistory.fund_code.in_(fund_codes))
                .order_by(InvestNavHistory.fund_code.asc(), InvestNavHistory.nav_date.desc())
            )
        ).all()
        for code, nav_1e4 in nav_rows:
            if code not in latest_nav_by_code and nav_1e4 and nav_1e4 > 0:
                latest_nav_by_code[code] = int(nav_1e4)

    book_by_fund: dict[int, int] = {}
    for lt in lots:
        book_by_fund[lt.fund_id] = book_by_fund.get(lt.fund_id, 0) + lt.remaining_shares_1e2

    diffs: list[ReconcileDiffItem] = []

    for item in extracted:
        fcode = item.get("fund_code")
        fname = str(item.get("fund_name") or "").strip()
        hint_group = item.get("group_code")
        parsed_shares = _parse_opt_int(item.get("actual_shares_1e2"), allow_negative=False)
        val_cents = _parse_opt_int(item.get("actual_value_cents"), allow_negative=False)
        profit_cents = _parse_opt_int(item.get("holding_profit_cents"), allow_negative=True)
        actual_cost_cents = (
            max(0, val_cents - profit_cents)
            if val_cents is not None and profit_cents is not None
            else None
        )

        matched_fund, auto_created = await resolve_or_create_fund(
            db,
            user_id,
            fund_code=str(fcode) if fcode else None,
            fund_name=fname,
            group_code=str(hint_group) if hint_group else None,
            funds=funds,
            groups=groups,
            auto_create=auto_create,
        )
        if (
            auto_created
            and matched_fund is not None
            and matched_fund.fund_code not in latest_nav_by_code
        ):
            nav_val = await db.scalar(
                select(InvestNavHistory.nav_1e4)
                .where(InvestNavHistory.fund_code == matched_fund.fund_code)
                .order_by(InvestNavHistory.nav_date.desc())
                .limit(1)
            )
            if nav_val and nav_val > 0:
                latest_nav_by_code[matched_fund.fund_code] = int(nav_val)

        actual_1e2 = parsed_shares or 0
        if actual_1e2 == 0 and val_cents and val_cents > 0 and matched_fund is not None:
            nav_1e4 = latest_nav_by_code.get(matched_fund.fund_code, 0)
            if nav_1e4 > 0:
                actual_1e2 = (val_cents * 10000 + nav_1e4 // 2) // nav_1e4

        if matched_fund is not None:
            book_1e2 = book_by_fund.get(matched_fund.id, 0)
            diffs.append(
                ReconcileDiffItem(
                    fund_id=matched_fund.id,
                    fund_code=matched_fund.fund_code,
                    fund_name=matched_fund.fund_name,
                    book_shares_1e2=book_1e2,
                    actual_shares_1e2=actual_1e2,
                    diff_shares_1e2=actual_1e2 - book_1e2,
                    actual_value_cents=val_cents,
                    actual_cost_cents=actual_cost_cents,
                    matched=True,
                    auto_created=auto_created,
                )
            )
        else:
            diffs.append(
                ReconcileDiffItem(
                    fund_id=None,
                    fund_code=str(fcode) if fcode else None,
                    fund_name=fname or "未知基金",
                    book_shares_1e2=0,
                    actual_shares_1e2=actual_1e2,
                    diff_shares_1e2=actual_1e2,
                    actual_value_cents=val_cents,
                    actual_cost_cents=actual_cost_cents,
                    matched=False,
                    auto_created=False,
                )
            )
    return diffs


async def commit_reconcile(
    db: AsyncSession,
    user_id: int,
    items: list[ReconcileCommitItem],
) -> int:
    """Apply confirmed share calibrations (positive -> CALIBRATION lot; negative -> FIFO)."""
    today_sh = datetime.now(SHANGHAI_TZ).date()
    adjusted = 0

    for item in items:
        fund = await db.scalar(
            select(InvestFund).where(
                InvestFund.id == item.fund_id,
                InvestFund.user_id == user_id,
            )
        )
        if fund is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Fund {item.fund_id} not found",
            )

        confirmed_lots = (
            await db.scalars(
                select(InvestLot)
                .where(
                    InvestLot.user_id == user_id,
                    InvestLot.fund_id == fund.id,
                    InvestLot.status == "CONFIRMED",
                    InvestLot.remaining_shares_1e2 > 0,
                )
                .order_by(InvestLot.trade_date.asc(), InvestLot.id.asc())
                .with_for_update()
            )
        ).all()

        latest_nav = await db.scalar(
            select(InvestNavHistory.nav_1e4)
            .where(InvestNavHistory.fund_code == fund.fund_code)
            .order_by(InvestNavHistory.nav_date.desc())
            .limit(1)
        )
        nav_used = int(latest_nav) if latest_nav is not None and latest_nav > 0 else 10000

        if item.actual_shares_1e2 is not None:
            target_shares_1e2 = item.actual_shares_1e2
        elif item.actual_value_cents is not None:
            target_shares_1e2 = (item.actual_value_cents * 10000 + nav_used // 2) // nav_used
        else:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="actual_shares_1e2 或 actual_value_cents 至少填一项",
            )

        book_1e2 = sum(lt.remaining_shares_1e2 for lt in confirmed_lots)
        diff = target_shares_1e2 - book_1e2
        if diff == 0:
            continue

        if diff > 0:
            lot_cost_cents = (
                item.actual_cost_cents
                if item.actual_cost_cents is not None
                else (diff * nav_used) // 10000
            )
            calib_date = today_sh - timedelta(days=fund.free_redemption_days)
            db.add(
                InvestLot(
                    user_id=user_id,
                    fund_id=fund.id,
                    source="CALIBRATION",
                    trade_date=calib_date,
                    confirm_date=calib_date,
                    amount_cents=lot_cost_cents,
                    shares_1e2=diff,
                    remaining_shares_1e2=diff,
                    nav_1e4=nav_used,
                    status="CONFIRMED",
                )
            )
        else:
            rem_to_deduct = -diff
            for lt in confirmed_lots:
                if rem_to_deduct <= 0:
                    break
                take = min(lt.remaining_shares_1e2, rem_to_deduct)
                lt.remaining_shares_1e2 -= take
                rem_to_deduct -= take
            db.add(
                InvestLot(
                    user_id=user_id,
                    fund_id=fund.id,
                    source="CALIBRATION",
                    trade_date=today_sh,
                    amount_cents=0,
                    shares_1e2=diff,
                    remaining_shares_1e2=0,
                    nav_1e4=None,
                    status="CONFIRMED",
                )
            )
        adjusted += 1

    if adjusted > 0:
        await db.commit()
    log_event("invest_reconcile", "commit", user_id=user_id, adjusted_count=adjusted)
    return adjusted


def _next_date_for_weekday(weekday_1_to_7: Any, today: date) -> date:
    """Resolve the next calendar date >= today for ISO weekday 1..7."""
    try:
        iso_wd = int(weekday_1_to_7)
    except (TypeError, ValueError):
        return today
    if not 1 <= iso_wd <= 7:
        return today
    target_py_wd = iso_wd - 1
    delta = (target_py_wd - today.weekday()) % 7
    return today + timedelta(days=delta)


async def build_dca_import_preview(
    db: AsyncSession,
    user_id: int,
    extracted: list[dict[str, Any]],
    *,
    auto_create: bool = True,
) -> tuple[list[DcaScreenshotItemOut], list[str]]:
    """Resolve VLM-extracted DCA plans against user's funds & active schedules."""
    funds = list(
        (await db.scalars(select(InvestFund).where(InvestFund.user_id == user_id))).all()
    )
    groups = list(
        (await db.scalars(select(InvestGroup).where(InvestGroup.user_id == user_id))).all()
    )
    existing_scheds = list(
        (
            await db.scalars(
                select(InvestDcaSchedule).where(
                    InvestDcaSchedule.user_id == user_id,
                    InvestDcaSchedule.is_active.is_(True),
                )
            )
        ).all()
    )
    sched_by_fund_id = {s.fund_id: s.id for s in existing_scheds}
    today_sh = datetime.now(SHANGHAI_TZ).date()

    items: list[DcaScreenshotItemOut] = []
    unmatched: list[str] = []

    for row in extracted:
        if bool(row.get("is_paused")):
            continue
        fname = str(row.get("fund_name") or "").strip()
        if not fname:
            continue
        amt_cents = _parse_opt_int(row.get("amount_cents"), allow_negative=False)
        if not amt_cents or amt_cents <= 0:
            continue

        fcode = row.get("fund_code")
        hint_group = row.get("group_code")
        fund, auto_created = await resolve_or_create_fund(
            db,
            user_id,
            fund_code=str(fcode) if fcode else None,
            fund_name=fname,
            group_code=str(hint_group) if hint_group else None,
            funds=funds,
            groups=groups,
            auto_create=auto_create,
        )
        if fund is None:
            unmatched.append(fname)
            continue

        freq = str(row.get("frequency") or "TRADING_DAILY").strip()
        if freq not in {"TRADING_DAILY", "BIWEEKLY", "MONTHLY_DAYS"}:
            freq = "TRADING_DAILY"

        parsed_anchor: date | None = None
        if freq == "BIWEEKLY":
            raw_anchor = row.get("anchor_date")
            if raw_anchor:
                try:
                    parsed_anchor = date.fromisoformat(str(raw_anchor).strip())
                except ValueError:
                    parsed_anchor = None
            if parsed_anchor is None:
                parsed_anchor = _next_date_for_weekday(row.get("weekday"), today_sh)

        days: list[int] = []
        if freq == "MONTHLY_DAYS":
            for d in row.get("schedule_days") or []:
                try:
                    di = int(d)
                except (TypeError, ValueError):
                    continue
                if 1 <= di <= 31 and di not in days:
                    days.append(di)
            if not days:
                days = [today_sh.day]

        norm_core, _ = _normalize_fund_name(fund.fund_name)
        match_kw = (norm_core or fund.fund_name)[:12]
        raw_freq = str(row.get("raw_freq_text") or "").strip()[:64]

        items.append(
            DcaScreenshotItemOut(
                fund_id=fund.id,
                fund_code=fund.fund_code,
                fund_name=fund.fund_name,
                auto_created=auto_created,
                amount_cents=amt_cents,
                frequency=freq,  # type: ignore[arg-type]
                anchor_date=parsed_anchor,
                schedule_days=days,
                match_keyword=match_kw,
                existing_schedule_id=sched_by_fund_id.get(fund.id),
                raw_freq_text=raw_freq,
            )
        )
    return items, unmatched


async def commit_dca_import(
    db: AsyncSession,
    user_id: int,
    items: list[DcaImportCommitItem],
) -> tuple[int, int]:
    """Upsert reviewed DCA schedules into InvestDcaSchedule in one transaction."""
    created = 0
    updated = 0
    today_sh = datetime.now(SHANGHAI_TZ).date()

    for item in items:
        fund = await db.scalar(
            select(InvestFund).where(
                InvestFund.id == item.fund_id,
                InvestFund.user_id == user_id,
            )
        )
        if fund is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Fund {item.fund_id} not found",
            )
        anchor = item.anchor_date
        if item.frequency == "BIWEEKLY" and anchor is None:
            anchor = today_sh
        days = sorted({d for d in item.schedule_days if 1 <= d <= 31})
        if item.frequency == "MONTHLY_DAYS" and not days:
            days = [today_sh.day]

        existing = await db.scalar(
            select(InvestDcaSchedule).where(
                InvestDcaSchedule.user_id == user_id,
                InvestDcaSchedule.fund_id == fund.id,
                InvestDcaSchedule.is_active.is_(True),
            )
        )
        if existing is not None:
            existing.amount_cents = item.amount_cents
            existing.frequency = item.frequency
            existing.anchor_date = anchor if item.frequency == "BIWEEKLY" else None
            existing.schedule_days = days if item.frequency == "MONTHLY_DAYS" else []
            existing.match_keyword = item.match_keyword.strip()
            updated += 1
        else:
            db.add(
                InvestDcaSchedule(
                    user_id=user_id,
                    fund_id=fund.id,
                    amount_cents=item.amount_cents,
                    frequency=item.frequency,
                    anchor_date=anchor if item.frequency == "BIWEEKLY" else None,
                    schedule_days=days if item.frequency == "MONTHLY_DAYS" else [],
                    match_keyword=item.match_keyword.strip(),
                    is_active=True,
                )
            )
            created += 1

    await db.commit()
    log_event("invest_dca_import", "commit", user_id=user_id, created=created, updated=updated)
    return created, updated
