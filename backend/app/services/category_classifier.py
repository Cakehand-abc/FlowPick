import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.category import Category
from app.models.merchant_rule import MerchantCategoryRule
from app.services.email_parser import is_generic_merchant, normalize_merchant, suggest_category_name

logger = logging.getLogger(__name__)

VALID_ICON_KEYS = frozenset(
    {
        "food",
        "coffee",
        "snack",
        "transport",
        "express",
        "shopping",
        "daily",
        "housing",
        "entertainment",
        "medical",
        "telecom",
        "education",
        "cloud",
        "digital",
        "pet",
        "social",
        "beauty",
        "sport",
        "travel",
        "subscription",
        "other-expense",
        "salary",
        "bonus",
        "investment",
        "transfer",
        "other-income",
        "category",
    }
)

_ICON_KEYWORD_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("快递", "物流", "邮寄", "驿站", "寄件"), "express"),
    (("零食", "水果", "奶茶", "甜品", "雪糕", "茶饮"), "snack"),
    (("云", "服务器", "软件", "工具", "域名"), "cloud"),
    (("数码", "电子", "电脑", "手机", "配件"), "digital"),
    (("宠物", "猫", "狗", "宠"), "pet"),
    (("人情", "礼金", "红包", "聚会", "随礼"), "social"),
    (("美妆", "护肤", "理发", "美容", "造型"), "beauty"),
    (("运动", "健身", "球", "跑步", "瑜伽"), "sport"),
    (("旅游", "酒店", "机票", "门票", "景区"), "travel"),
    (("会员", "订阅", "影音", "视频", "音乐"), "subscription"),
    (("转账", "收款"), "transfer"),
    (("咖啡", "拿铁", "美式"), "coffee"),
    (("餐饮", "外卖", "美食", "火锅", "饭"), "food"),
    (("交通", "打车", "地铁", "公交", "停车", "高速"), "transport"),
    (("购物", "服饰", "鞋", "衣", "百货"), "shopping"),
    (("日用", "超市", "生活"), "daily"),
    (("住房", "房租", "水电", "物业"), "housing"),
    (("医疗", "药", "医院", "体检"), "medical"),
    (("通讯", "话费", "宽带", "流量"), "telecom"),
    (("学习", "教育", "书", "课程"), "education"),
)


def infer_icon_key_for_category(name: str, suggested_icon: str | None = None) -> str:
    """Resolve a concrete semantic icon key from LLM suggestion or category name."""
    cleaned = (suggested_icon or "").strip()
    if cleaned in VALID_ICON_KEYS and cleaned not in {"other-expense", "other-income", "category"}:
        return cleaned
    lowered = (name or "").strip().lower()
    for kws, icon_key in _ICON_KEYWORD_RULES:
        if any(kw in lowered for kw in kws):
            return icon_key
    if cleaned in VALID_ICON_KEYS:
        return cleaned
    return "category"


@dataclass
class ClassificationResult:
    category_id: int | None
    source: str
    confidence: int
    reason: str
    suggested_new_category_name: str | None = None
    suggested_new_category_icon: str | None = None
    is_advertisement: bool = False


async def _load_active_categories(
    db: AsyncSession,
    user_id: int,
    tx_type: str,
) -> list[Category]:
    rows = (
        await db.scalars(
            select(Category)
            .where(
                or_(Category.user_id.is_(None), Category.user_id == user_id),
                Category.type == tx_type,
                Category.is_archived.is_(False),
            )
            .order_by(Category.sort_order.asc(), Category.id.asc())
        )
    ).all()
    return list(rows)


async def _match_user_rule(
    db: AsyncSession,
    user_id: int,
    tx_type: str,
    norm_merchant: str,
    active_cats: dict[int, Category],
) -> ClassificationResult | None:
    if not norm_merchant:
        return None
    rules = (
        await db.scalars(
            select(MerchantCategoryRule)
            .where(
                MerchantCategoryRule.user_id == user_id,
                MerchantCategoryRule.tx_type == tx_type,
            )
            .order_by(MerchantCategoryRule.hit_count.desc(), MerchantCategoryRule.id.desc())
        )
    ).all()

    matched_rule: MerchantCategoryRule | None = None
    for rule in rules:
        if (
            rule.match_type == "exact"
            and rule.pattern == norm_merchant
            and rule.category_id in active_cats
        ):
            matched_rule = rule
            break
    if matched_rule is None:
        for rule in rules:
            if (
                rule.match_type == "contains"
                and rule.pattern in norm_merchant
                and rule.category_id in active_cats
            ):
                matched_rule = rule
                break
    if matched_rule is None:
        return None

    matched_rule.hit_count += 1
    matched_rule.last_used_at = datetime.now(UTC)
    return ClassificationResult(
        category_id=matched_rule.category_id,
        source="user_rule",
        confidence=10000,
        reason=f"命中个人规则：{matched_rule.pattern}",
    )


def _match_builtin_keyword(
    tx_type: str,
    text: str,
    cats_by_name: dict[str, Category],
) -> ClassificationResult | None:
    cat_name = suggest_category_name(tx_type, text)
    if cat_name in {"其他支出", "其他收入"}:
        return None
    cat = cats_by_name.get(cat_name)
    if cat is None:
        if cat_name == "投资分红":
            return ClassificationResult(
                category_id=None,
                source="builtin_keyword",
                confidence=9000,
                reason=f"命中内置关键词并自动建分类：{cat_name}",
                suggested_new_category_name=cat_name,
                suggested_new_category_icon=infer_icon_key_for_category(cat_name),
            )
        return None
    return ClassificationResult(
        category_id=cat.id,
        source="builtin_keyword",
        confidence=8500,
        reason=f"命中内置关键词：{cat_name}",
    )


async def _call_llm_tool(
    prompt: str,
    tool_name: str,
    tool_description: str,
    parameters: dict,
) -> dict | None:
    if not (settings.LLM_API_KEY and settings.LLM_API_BASE_URL and settings.LLM_MODEL):
        return None
    try:
        async with httpx.AsyncClient(timeout=settings.LLM_CLASSIFY_TIMEOUT_SECONDS) as client:
            resp = await client.post(
                f"{settings.LLM_API_BASE_URL.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {settings.LLM_API_KEY}"},
                json={
                    "model": settings.LLM_MODEL,
                    "messages": [{"role": "user", "content": prompt}],
                    "tools": [
                        {
                            "type": "function",
                            "function": {
                                "name": tool_name,
                                "description": tool_description,
                                "parameters": parameters,
                            },
                        }
                    ],
                    "tool_choice": {"type": "function", "function": {"name": tool_name}},
                    "temperature": 0,
                    "enable_thinking": settings.LLM_ENABLE_THINKING,
                },
            )
            resp.raise_for_status()
            msg = resp.json()["choices"][0]["message"]
            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                return None
            args_str = tool_calls[0]["function"]["arguments"]
            parsed = json.loads(args_str)
            return parsed if isinstance(parsed, dict) else None
    except Exception as exc:
        logger.warning("LLM tool call %s failed: %s", tool_name, exc)
        return None


def _safe_confidence(value: object, default: float = 0.0) -> float:
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if num < 0.0:
        return 0.0
    if num > 1.0:
        return 1.0
    return num


async def _classify_with_llm(
    tx_type: str,
    norm_merchant: str,
    raw_subject: str,
    raw_text: str,
    amount_cents: int,
    cats_by_name: dict[str, Category],
) -> ClassificationResult | None:
    if not (settings.LLM_API_KEY and settings.LLM_API_BASE_URL and settings.LLM_MODEL):
        return None

    try:
        return await _classify_with_llm_inner(
            tx_type, norm_merchant, raw_subject, raw_text, amount_cents, cats_by_name
        )
    except Exception as exc:
        logger.warning("LLM classification failed unexpectedly: %s", exc)
        return None


async def _classify_with_llm_inner(
    tx_type: str,
    norm_merchant: str,
    raw_subject: str,
    raw_text: str,
    amount_cents: int,
    cats_by_name: dict[str, Category],
) -> ClassificationResult | None:

    candidate_names = [n for n in cats_by_name if n not in {"其他支出", "其他收入"}]
    masked_subject = re.sub(r"\d{10,}", "***", raw_subject[:150])
    masked_body = re.sub(r"\d{10,}", "***", raw_text[:400])
    context_text = (
        f"交易类型: {tx_type}\n"
        f"金额(元): {amount_cents / 100:.2f}\n"
        f"归一化商户: {norm_merchant or '未知'}\n"
        f"标题: {masked_subject}\n"
        f"摘要: {masked_body}"
    )

    tier3_args = await _call_llm_tool(
        prompt=(
            f"请为以下个人账单选择最匹配的分类。可选分类: {candidate_names}。\n"
            "注意：\n"
            "1. 如果文本明显是广告推广、活动营销、领券/立减红包弹窗、购车/会员权益宣传、抽奖推送，"
            "而非真实已经发生的资金收付，请返回 AD_DROP；"
            "注意像‘现金分红/分红资金已划入/利息到账/工资奖金到账’是真实资金入账，"
            "严禁判为 AD_DROP。\n"
            "2. 若是真实账单但现有分类中缺少贴切类别，请返回 OTHER_OR_NEW"
            "（下一步将直接自动新建分类）。\n\n"
            f"{context_text}"
        ),
        tool_name="classify_transaction",
        tool_description=(
            "Classify a bookkeeping transaction into an existing category, OTHER_OR_NEW, or AD_DROP"
        ),
        parameters={
            "type": "object",
            "properties": {
                "category_name": {
                    "type": "string",
                    "enum": [*candidate_names, "OTHER_OR_NEW", "AD_DROP"],
                },
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "reason": {"type": "string"},
            },
            "required": ["category_name", "confidence", "reason"],
        },
    )
    if tier3_args is None:
        return None

    chosen = str(tier3_args.get("category_name", ""))
    conf = _safe_confidence(tier3_args.get("confidence"), 0.0)
    reason = str(tier3_args.get("reason", ""))[:255]

    if chosen == "AD_DROP" and conf >= 0.55:
        return ClassificationResult(
            category_id=None,
            source="ai_ad_dropped",
            confidence=max(0, min(10000, round(conf * 10000))),
            reason=reason or "AI识别为营销广告，已自动丢弃",
            is_advertisement=True,
        )

    if chosen not in {"OTHER_OR_NEW", "AD_DROP", "其他支出", "其他收入"} and conf >= 0.65:
        cat = cats_by_name.get(chosen)
        if cat is not None:
            return ClassificationResult(
                category_id=cat.id,
                source="llm_tool",
                confidence=max(0, min(10000, round(conf * 10000))),
                reason=reason,
            )

    tier4_args = await _call_llm_tool(
        prompt=(
            "该记录未能高置信归入常规分类，请做最终决策：\n"
            "1. 若内容为纯广告推广、权益领取弹窗、优惠券营销而非真实资金收付，"
            "action 选 drop_advertisement；\n"
            "2. 严禁因懒惰而勉强塞入「其他支出」或「其他收入」！"
            f"若已有分类 {list(cats_by_name.keys())} 中没有精准匹配项，"
            "请优先选 propose_new_category 直接新建一个 2~6 字简洁中文分类"
            "（如“投资理财”“宠物医疗”“家政维修”）并给出高置信度（>=0.85），"
            "系统已全权授权直接自动创建该分类并入账。\n\n"
            f"{context_text}"
        ),
        tool_name="resolve_unmatched_category",
        tool_description=(
            "Drop non-transaction advertisement, map to existing category, or create a new category"
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["map_existing", "propose_new_category", "drop_advertisement"],
                },
                "category_name": {"type": "string"},
                "icon_key": {"type": "string", "enum": sorted(VALID_ICON_KEYS)},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "reason": {"type": "string"},
            },
            "required": ["action", "category_name", "icon_key", "confidence", "reason"],
        },
    )
    if tier4_args is None:
        return None

    action = tier4_args.get("action")
    t4_name = str(tier4_args.get("category_name", "")).strip()[:32]
    t4_icon = infer_icon_key_for_category(t4_name, str(tier4_args.get("icon_key", "category")))
    t4_conf = max(
        0, min(10000, round(_safe_confidence(tier4_args.get("confidence"), 0.5) * 10000))
    )
    t4_reason = str(tier4_args.get("reason", ""))[:255]

    if action == "drop_advertisement":
        return ClassificationResult(
            category_id=None,
            source="ai_ad_dropped",
            confidence=t4_conf,
            reason=t4_reason or "AI识别为营销广告，已自动丢弃",
            is_advertisement=True,
        )
    if action == "map_existing":
        cat = cats_by_name.get(t4_name)
        if cat is not None:
            return ClassificationResult(
                category_id=cat.id,
                source="llm_escalated",
                confidence=t4_conf,
                reason=t4_reason,
            )
    elif action == "propose_new_category" and t4_name:
        fallback_name = "其他收入" if tx_type == "income" else "其他支出"
        fallback_cat = cats_by_name.get(fallback_name)
        return ClassificationResult(
            category_id=fallback_cat.id if fallback_cat else None,
            source="llm_escalated",
            confidence=t4_conf,
            reason=t4_reason,
            suggested_new_category_name=t4_name,
            suggested_new_category_icon=t4_icon,
        )

    return None


async def upsert_learned_merchant_rule(
    db: AsyncSession,
    user_id: int,
    tx_type: str,
    merchant: str,
    category_id: int,
) -> None:
    """Persist an exact merchant -> category rule so future matches bypass the LLM."""
    if tx_type not in {"expense", "income"}:
        return
    norm = normalize_merchant(merchant)
    if not norm or is_generic_merchant(norm):
        return
    existing = await db.scalar(
        select(MerchantCategoryRule).where(
            MerchantCategoryRule.user_id == user_id,
            MerchantCategoryRule.tx_type == tx_type,
            MerchantCategoryRule.pattern == norm,
        )
    )
    if existing is not None:
        existing.category_id = category_id
        existing.hit_count += 1
        existing.last_used_at = datetime.now(UTC)
    else:
        db.add(
            MerchantCategoryRule(
                user_id=user_id,
                tx_type=tx_type,
                pattern=norm,
                match_type="exact",
                category_id=category_id,
                source="user_confirmed",
            )
        )
    await db.flush()


async def classify_transaction(
    db: AsyncSession,
    user_id: int,
    tx_type: str,
    merchant: str,
    raw_subject: str,
    raw_text: str,
    amount_cents: int,
) -> ClassificationResult:
    if tx_type not in {"expense", "income"}:
        return ClassificationResult(category_id=None, source="fallback", confidence=0, reason="")

    cats = await _load_active_categories(db, user_id, tx_type)
    active_by_id = {c.id: c for c in cats}
    cats_by_name = {c.name: c for c in cats}
    norm_merchant = normalize_merchant(merchant)
    combined_text = f"{norm_merchant}\n{raw_subject}\n{raw_text}"

    tier1 = await _match_user_rule(db, user_id, tx_type, norm_merchant, active_by_id)
    if tier1 is not None:
        return tier1

    if settings.CLASSIFIER_MODE == "llm_first":
        llm_res = await _classify_with_llm(
            tx_type, norm_merchant, raw_subject, raw_text, amount_cents, cats_by_name
        )
        if llm_res is not None:
            if (
                llm_res.category_id is not None
                and not llm_res.suggested_new_category_name
                and active_by_id.get(llm_res.category_id) is not None
                and active_by_id[llm_res.category_id].name not in {"其他支出", "其他收入"}
            ):
                await upsert_learned_merchant_rule(
                    db, user_id, tx_type, norm_merchant, llm_res.category_id
                )
            return llm_res
        tier2 = _match_builtin_keyword(tx_type, combined_text, cats_by_name)
        if tier2 is not None:
            return tier2
    else:
        tier2 = _match_builtin_keyword(tx_type, combined_text, cats_by_name)
        if tier2 is not None:
            return tier2
        llm_res = await _classify_with_llm(
            tx_type, norm_merchant, raw_subject, raw_text, amount_cents, cats_by_name
        )
        if llm_res is not None:
            if (
                llm_res.category_id is not None
                and not llm_res.suggested_new_category_name
                and active_by_id.get(llm_res.category_id) is not None
                and active_by_id[llm_res.category_id].name not in {"其他支出", "其他收入"}
            ):
                await upsert_learned_merchant_rule(
                    db, user_id, tx_type, norm_merchant, llm_res.category_id
                )
            return llm_res

    fallback_name = "其他收入" if tx_type == "income" else "其他支出"
    fallback_cat = cats_by_name.get(fallback_name) or (cats[0] if cats else None)
    return ClassificationResult(
        category_id=fallback_cat.id if fallback_cat else None,
        source="fallback",
        confidence=0,
        reason="使用默认兜底分类",
    )
