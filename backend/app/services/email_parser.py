import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from app.core.config import settings
from app.core.constants import MAX_AMOUNT_CENTS, SHANGHAI_TZ
from app.core.logging_config import log_event

logger = logging.getLogger(__name__)

_BALANCE_RE = re.compile(
    r"余额[：:]?\s*(?:人民币|RMB|CNY|¥|￥)?\s*[+-]?[\d,]+(?:\.\d{1,2})?\s*元?",
    re.IGNORECASE,
)
_AMOUNT_RE = re.compile(
    r"(?:人民币|RMB|CNY|¥|￥)\s*[+-]?\s*"
    r"([0-9]{1,3}(?:,[0-9]{3})*(?:\.[0-9]{1,2})?|[0-9]+(?:\.[0-9]{1,2})?)"
    r"|[+-]?\s*([0-9]{1,3}(?:,[0-9]{3})*(?:\.[0-9]{1,2})?|[0-9]+(?:\.[0-9]{1,2})?)\s*元",
    re.IGNORECASE,
)
_CARD_LAST4_RE = re.compile(
    r"(?:尾号(?:为)?|\*{2,}|卡号[^\d]{0,6}|账户[^\d]{0,4}|(?:储蓄卡|信用卡|借记卡|一卡通))(\d{4})"
)
_DATETIME_RE = re.compile(
    r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})[日\sT]*(\d{1,2})[:时](\d{2})(?:[:分](\d{2})秒?|分)?"
)
_YEARLESS_DATETIME_RE = re.compile(
    r"(\d{1,2})[-/月](\d{1,2})[日\s]*(\d{1,2})[:时](\d{2})(?:[:分](\d{2})秒?|分)?"
)
_MERCHANT_RE = re.compile(
    r"(?:商户|交易地点|对方户名|消费商户|摘要)[：:\s]+([^\s，,。；;\n]{2,40})"
)
_QUICK_PAY_MERCHANT_RE = re.compile(r"在([^\s，,。；;\n]{2,60}?)快捷支付")
_BRACKET_MERCHANT_RE = re.compile(r"[（(]([^()（）]{2,80})[）)]")
_CHANNEL_PREFIXES = (
    "银联在线支付，",
    "银联在线支付,",
    "银联在线支付-",
    "财付通-",
    "微信支付-",
    "支付宝-",
    "网联-",
)
GENERIC_MERCHANT_TITLES = frozenset(
    {
        "动账提醒",
        "交易提醒",
        "账户变动通知",
        "一卡通账户变动通知",
        "消费提醒",
        "入账通知",
        "余额变动提醒",
        "银行短信提醒",
        "微信支付",
        "支付宝",
        "服务通知",
        "微信支付已付款",
        "支付宝已付款",
        "微信支付成功页",
        "支付宝付款成功页",
    }
)

_REFUND_KEYWORDS = ("退款", "返现", "退货")
_STRONG_INCOME_KEYWORDS = (
    "退款",
    "返现",
    "退货",
    "鼓励金",
    "红包提现",
    "现金红包",
    "现金分红",
    "分红资金",
    "分红到账",
    "红利发放",
    "成功入账",
    "代发工资",
    "工资存入",
)
_INCOME_KEYWORDS = ("存入", "入账", "收入", "转入", "划入", "工资", "奖金", "代发")
_EXPENSE_KEYWORDS = ("消费", "支出", "扣款", "付款", "支付", "转出", "取现", "快捷支付")
_INTERNAL_TRANSFER_EXCLUDE_KEYWORDS = (
    "小荷包",
    "余额宝转入",
    "余额宝转出",
    "零钱通转入",
    "零钱通转出",
    "微信零钱提现",
    "零钱提现",
    "余额提现",
    "支付宝提现",
    "提现到银行卡",
    "个人结汇",
    "个人购汇",
    "结售汇",
    "结汇",
    "购汇",
    "数字人民币存入银行卡",
    "数字人民币转入",
    "数字人民币转出",
)
_SELF_TRANSFER_MARKERS = (
    "实时转至他行",
    "他行实时转入",
    "他行汇入",
    "本行转入",
    "本行转出",
    "转账汇款",
    "跨行转出",
    "跨行转入",
    "转账成功",
    "收款账户",
    "对方户名",
    "转给",
    "银行卡转账",
    "建行转账成功页",
)
_TREASURY_TRANSFER_KEYWORDS = (
    "朝朝宝转入",
    "朝朝宝转出",
    "朝朝宝赎回",
    "朝朝宝快速赎回",
    "周周宝转入",
    "周周宝转出",
    "周周宝申购",
    "周周宝赎回",
    "周周宝到期",
    "多月宝转入",
    "多月宝转出",
    "多月宝申购",
    "多月宝赎回",
    "多月宝到期",
    "基金赎回",
    "理财赎回",
    "理财到期",
)
_TREASURY_PRODUCTS = ("朝朝宝", "多月宝", "周周宝")
_TREASURY_IN_VERBS = ("转入", "申购")
_TREASURY_OUT_VERBS = ("转出", "快速赎回", "赎回", "到期")


def detect_treasury_transfer(raw_subject: str, raw_text: str) -> tuple[str, str] | None:
    """Return (product_name, 'in' | 'out') when text describes a CMB treasury transfer."""
    combined = f"{raw_subject}\n{raw_text}"
    for product in _TREASURY_PRODUCTS:
        if product not in combined:
            continue
        for verb in _TREASURY_IN_VERBS:
            if f"{product}{verb}" in combined:
                return product, "in"
        for verb in _TREASURY_OUT_VERBS:
            if f"{product}{verb}" in combined:
                return product, "out"
    return None
_FUND_PURCHASE_KEYWORDS = (
    "南方基金",
    "南方现金通",
    "现金通货币",
    "货币E",
    "现金宝",
    "活钱宝",
    "天天基金",
    "基金销售",
)
_INVEST_EXCLUDE_KEYWORDS = (
    "基金申购",
    "基金定投",
    "定投扣款",
    "基金买入",
    *_FUND_PURCHASE_KEYWORDS,
    *_TREASURY_TRANSFER_KEYWORDS,
    "理财产品认购",
    "理财申购",
    "申购确认",
    "定投成功",
    "定投失败",
)
_RECAP_EXCLUDE_KEYWORDS = (
    "昨日",
    "昨天",
    "上周",
    "上月",
    "账单汇总",
    "消费汇总",
    "支出汇总",
    "周报",
    "月报",
    "年报",
    "累计消费",
    "共计消费",
    "共消费",
    "共支出",
)
_PROMO_EXCLUDE_KEYWORDS = (
    "年终福利",
    "福利限时",
    "限时享",
    "微信立减金",
    "立减金",
    "至高抽",
    "最高抽",
    "至高领",
    "最高领",
    "至高减",
    "最高减",
    "抽奖",
    "速戳",
    "领券",
    "优惠券",
    "满减券",
    "红包雨",
    "限时福利",
    "限时特惠",
    "免息分期",
    "邀您参加",
    "点击领取福利",
    "支付宝卡包",
    "无门槛",
    "今晚失效",
    "即将失效",
    "即将过期",
    "红包过期",
    "优惠过期",
    "碰一下红包",
    "支付立减",
    "赶快去抢",
    "数量有限",
    "周末到店",
    "1分钱",
    "一分钱",
    "乘车券",
    "折乘车",
    "五折",
    "5折",
)
_PROMO_COUPON_RE = re.compile(r"领\d+张.{0,12}券")
_PROMO_HIGH_AMT_RE = re.compile(r"(?:至高|最高)(?:领|减|返|送|享)?\s*\d+(?:\.\d+)?\s*元")
_PROMO_EXTRA_KEYWORDS = (
    "随机立减",
    "即可参与",
    "参与活动",
    "连续30天",
    "天天立减",
    "权益专区",
    "购车权益",
    "领完即止",
    "限量领",
    "本月上新",
    "专享权益",
    "惊喜福利",
)
_ACCOUNT_EVIDENCE_KEYWORDS = ("尾号", "账户", "余额", "卡号", "交易流水")


def _is_bracket_title_promo(raw_subject: str, combined: str) -> bool:
    """Bank-app pushes titled like 【xxx】 without any account evidence are marketing."""
    subj = raw_subject.strip()
    if not (subj.startswith("【") and subj.endswith("】")):
        return False
    return not any(kw in combined for kw in _ACCOUNT_EVIDENCE_KEYWORDS)

_CATEGORY_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        (
            "瑞幸",
            "星巴克",
            "库迪",
            "manner",
            "喜茶",
            "霸王茶姬",
            "茶百道",
            "蜜雪冰城",
            "古茗",
            "一点点",
            "沪上阿姨",
            "咖啡",
            "奶茶",
        ),
        "咖啡",
    ),
    (
        (
            "零食",
            "甜品",
            "蛋糕",
            "面包",
            "好利来",
            "良品铺子",
            "三只松鼠",
            "零食很忙",
        ),
        "零食",
    ),
    (
        ("美团", "饿了么", "肯德基", "麦当劳", "餐饮", "饭店", "面馆"),
        "餐饮",
    ),
    (
        (
            "滴滴",
            "高德",
            "地铁",
            "公交",
            "12306",
            "铁路",
            "中石化",
            "加油",
            "打车",
            "出行",
            "天府通",
            "乘车",
        ),
        "交通",
    ),
    (("京东", "淘宝", "天猫", "拼多多", "山姆", "盒马", "超市", "百货", "商城"), "购物"),
    (("电费", "水费", "燃气", "物业", "房租", "宽带"), "住房"),
    (("移动", "联通", "电信", "话费", "流量"), "通讯"),
    (("医院", "药房", "药店", "诊所", "体检"), "医疗"),
    (("电影", "网易云", "腾讯视频", "爱奇艺", "游戏", "ktv"), "娱乐"),
)


@dataclass
class ParsedCandidate:
    type: str
    amount_cents: int
    occurred_at: datetime
    card_last4: str | None
    merchant: str
    suggested_category_name: str


def _parse_amount_to_cents(raw: str) -> int | None:
    cleaned = raw.replace(",", "").strip()
    if not re.match(r"^\d+(\.\d{1,2})?$", cleaned):
        return None
    parts = cleaned.split(".")
    yuan = int(parts[0])
    fen = int(parts[1].ljust(2, "0")) if len(parts) > 1 else 0
    cents = yuan * 100 + fen
    if cents <= 0 or cents > MAX_AMOUNT_CENTS:
        return None
    return cents


def suggest_category_name(tx_type: str, text: str) -> str:
    if tx_type == "income":
        if any(kw in text for kw in ("工资", "代发", "薪资", "发薪")):
            return "工资"
        if any(kw in text for kw in ("现金分红", "分红资金", "分红到账", "红利发放")):
            return "投资分红"
        if any(
            kw in text
            for kw in (
                "奖金",
                "年终奖",
                "绩效",
                "分红",
                "鼓励金",
                "红包提现",
                "现金红包",
                "返现",
                "活动红包",
            )
        ):
            return "奖金"
        if any(kw in text for kw in ("理财", "收益", "利息", "余额宝", "零钱通", "基金")):
            return "理财"
        if any(kw in text for kw in ("转账", "红包", "群收款", "亲属卡", "收款")):
            return "转账收款"
        return "其他收入"
    for keywords, cat_name in _CATEGORY_KEYWORDS:
        if any(kw.lower() in text.lower() for kw in keywords):
            return cat_name
    return "其他支出"


def normalize_merchant(raw: str) -> str:
    cleaned = raw.strip()
    changed = True
    while changed:
        changed = False
        for prefix in _CHANNEL_PREFIXES:
            if cleaned.startswith(prefix):
                cleaned = cleaned[len(prefix) :].strip()
                changed = True
                break
    return cleaned[:128]


def _is_self_transfer(
    combined: str,
    owned_card_last4s: set[str] | None = None,
) -> bool:
    if not any(marker in combined for marker in _SELF_TRANSFER_MARKERS):
        return False
    owner_name = settings.OWNER_REAL_NAME.strip()
    if owner_name and re.search(
        rf"(?:收款人|收款账户|付方|付款人|对方户名|户名|转给|财付通-)[：:\s]*{re.escape(owner_name)}",
        combined,
    ):
        return True
    if owned_card_last4s:
        m = re.search(
            r"(?:收款账户[\s\S]{0,40}?\*{2,}|对方账户尾号[：:\s]*)(\d{4})",
            combined,
        )
        if m and m.group(1) in owned_card_last4s:
            return True
    return False


def extract_internal_transfer_signal(
    raw_subject: str,
    raw_text: str,
    fallback_occurred_at: datetime | None = None,
    *,
    owned_card_last4s: set[str] | None = None,
) -> ParsedCandidate | None:
    """Detect CMB treasury/fund/self-card internal transfers and return a transfer anchor."""
    combined = f"{raw_subject}\n{raw_text}"
    is_internal = (
        any(kw in combined for kw in _TREASURY_TRANSFER_KEYWORDS)
        or any(kw in combined for kw in _FUND_PURCHASE_KEYWORDS)
        or any(kw in combined for kw in _INTERNAL_TRANSFER_EXCLUDE_KEYWORDS)
        or _is_self_transfer(combined, owned_card_last4s)
    )
    if not is_internal:
        return None
    parsed = parse_by_regex(raw_subject, raw_text, fallback_occurred_at)
    if parsed is None:
        return None
    return ParsedCandidate(
        type="transfer",
        amount_cents=parsed.amount_cents,
        occurred_at=parsed.occurred_at,
        card_last4=parsed.card_last4,
        merchant=parsed.merchant,
        suggested_category_name="",
    )


def is_generic_merchant(name: str) -> bool:
    norm = normalize_merchant(name)
    return len(norm) < 2 or norm in GENERIC_MERCHANT_TITLES


def parse_by_regex(
    raw_subject: str,
    raw_text: str,
    fallback_occurred_at: datetime | None = None,
) -> ParsedCandidate | None:
    combined = f"{raw_subject}\n{raw_text}"
    amt_source = _BALANCE_RE.sub(" ", combined)
    amt_match = _AMOUNT_RE.search(amt_source)
    if not amt_match:
        return None
    raw_amt = amt_match.group(1) or amt_match.group(2)
    amount_cents = _parse_amount_to_cents(raw_amt)
    if amount_cents is None:
        return None

    tx_type = "expense"
    if any(k in combined for k in _STRONG_INCOME_KEYWORDS) or (
        any(k in combined for k in _INCOME_KEYWORDS)
        and not any(k in combined for k in _EXPENSE_KEYWORDS)
    ):
        tx_type = "income"

    card_match = _CARD_LAST4_RE.search(combined)
    card_last4 = card_match.group(1) if card_match else None

    ref_dt = (fallback_occurred_at or datetime.now(UTC)).astimezone(SHANGHAI_TZ)
    occurred_at = fallback_occurred_at or datetime.now(UTC)
    dt_match = _DATETIME_RE.search(combined)
    if dt_match:
        try:
            y, m, d, hh, mm = (int(dt_match.group(i)) for i in range(1, 6))
            ss = int(dt_match.group(6) or 0)
            occurred_at = datetime(y, m, d, hh, mm, ss, tzinfo=SHANGHAI_TZ).astimezone(UTC)
        except ValueError:
            pass
    else:
        yl_match = _YEARLESS_DATETIME_RE.search(combined)
        if yl_match:
            try:
                m, d, hh, mm = (int(yl_match.group(i)) for i in range(1, 5))
                ss = int(yl_match.group(5) or 0)
                candidate_dt = datetime(ref_dt.year, m, d, hh, mm, ss, tzinfo=SHANGHAI_TZ)
                if candidate_dt - ref_dt > timedelta(days=1):
                    candidate_dt = candidate_dt.replace(year=ref_dt.year - 1)
                occurred_at = candidate_dt.astimezone(UTC)
            except ValueError:
                pass

    merchant = ""
    m_match = _MERCHANT_RE.search(combined)
    qp_match = _QUICK_PAY_MERCHANT_RE.search(combined) if not m_match else None
    if m_match:
        merchant = normalize_merchant(m_match.group(1))
    elif qp_match:
        merchant = normalize_merchant(qp_match.group(1))
    else:
        brackets = _BRACKET_MERCHANT_RE.findall(combined)
        if brackets:
            merchant = normalize_merchant(brackets[-1])
        elif raw_subject.strip():
            merchant = normalize_merchant(raw_subject)[:64]

    return ParsedCandidate(
        type=tx_type,
        amount_cents=amount_cents,
        occurred_at=occurred_at,
        card_last4=card_last4,
        merchant=merchant,
        suggested_category_name=suggest_category_name(tx_type, f"{merchant}\n{combined}"),
    )


async def parse_by_llm_fallback(
    raw_subject: str,
    raw_text: str,
    fallback_occurred_at: datetime | None = None,
) -> ParsedCandidate | None:
    if not (settings.LLM_API_KEY and settings.LLM_API_BASE_URL and settings.LLM_MODEL):
        return None

    masked_subject = re.sub(r"\d{10,}", "***", raw_subject[:200])
    masked_body = re.sub(r"\d{10,}", "***", raw_text[:800])
    prompt = (
        "Extract bank/payment transaction JSON. If it is marketing/ad/promo/coupon push "
        'rather than a completed transaction, set "is_transaction":false. Schema: '
        '{"is_transaction":bool,"type":"expense|income","amount_cents":int,'
        '"card_last4":str|null,"merchant":str}. '
        f"Subject: {masked_subject}\nBody: {masked_body}"
    )
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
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
            content = resp.json()["choices"][0]["message"]["content"]
            data = json.loads(content)
            if data.get("is_transaction") is False:
                return None
            tx_type = data.get("type")
            amount_cents = int(data.get("amount_cents", 0))
            if (
                tx_type not in {"expense", "income"}
                or amount_cents <= 0
                or amount_cents > MAX_AMOUNT_CENTS
            ):
                return None
            card_last4 = data.get("card_last4")
            if card_last4 is not None and not re.match(r"^\d{4}$", str(card_last4)):
                card_last4 = None
            merchant = str(data.get("merchant") or "")[:128]
            return ParsedCandidate(
                type=tx_type,
                amount_cents=amount_cents,
                occurred_at=fallback_occurred_at or datetime.now(UTC),
                card_last4=card_last4,
                merchant=merchant,
                suggested_category_name=suggest_category_name(tx_type, f"{raw_subject} {merchant}"),
            )
    except Exception as exc:
        logger.warning("LLM email parse fallback failed: %s", exc)
        return None


async def parse_accessibility_receipt_by_llm(
    raw_subject: str,
    raw_text: str,
    fallback_occurred_at: datetime | None = None,
) -> tuple[ParsedCandidate | None, bool]:
    """Parse full receipt screen text via LLM first; returns (candidate, explicitly_rejected)."""
    if not (settings.LLM_API_KEY and settings.LLM_API_BASE_URL and settings.LLM_MODEL):
        return None, False

    masked_subject = re.sub(r"\d{10,}", "***", raw_subject[:200])
    masked_body = re.sub(r"\d{10,}", "***", raw_text[:1200])
    prompt = (
        "你是个人记账助手。下面是从微信或支付宝页面提取的只读屏幕文本。\n"
        "请判断是否为一笔已完成的真实支付/收款结果页，并严格返回 JSON：\n"
        '{"is_payment_receipt":true|false,"type":"expense"|"income",'
        '"amount_cents":整数(分),"merchant":"真实商户/收款方名称",'
        '"card_last4":"4位卡号或null"}\n'
        "规则：\n"
        "1. 若不是已完成的交易结果页（如账单汇总、待支付、余额页、基金定投/申购），"
        "is_payment_receipt 设为 false。\n"
        "2. amount_cents 必须取实际付款/收款金额（实付金额），不要取原价或优惠额。\n"
        "3. merchant 提取具体店铺或收款方名称，不要只写“微信支付”或“支付宝”。\n"
        "4. 若页面显示付款银行卡后4位，填入 card_last4，否则 null。\n"
        f"标题: {masked_subject}\n正文:\n{masked_body}"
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
            content = resp.json()["choices"][0]["message"]["content"]
            data = json.loads(content)
            log_event(
                "parser",
                "llm_a11y_response",
                raw_subject=raw_subject[:120],
                raw_text=raw_text[:500],
                is_payment_receipt=data.get("is_payment_receipt"),
                type=data.get("type"),
                amount_cents=data.get("amount_cents"),
                merchant=data.get("merchant"),
                card_last4=data.get("card_last4"),
            )
            if data.get("is_payment_receipt") is False:
                return None, True
            if data.get("is_payment_receipt") is not True:
                return None, False
            tx_type = data.get("type")
            amount_cents = int(data.get("amount_cents", 0))
            if (
                tx_type not in {"expense", "income"}
                or amount_cents <= 0
                or amount_cents > MAX_AMOUNT_CENTS
            ):
                return None, False
            card_last4 = data.get("card_last4")
            if card_last4 is not None and not re.match(r"^\d{4}$", str(card_last4)):
                card_last4 = None
            raw_merchant = str(data.get("merchant") or "")[:128]
            merchant = normalize_merchant(raw_merchant) or normalize_merchant(raw_subject)[:64]
            return (
                ParsedCandidate(
                    type=tx_type,
                    amount_cents=amount_cents,
                    occurred_at=fallback_occurred_at or datetime.now(UTC),
                    card_last4=str(card_last4) if card_last4 else None,
                    merchant=merchant,
                    suggested_category_name=suggest_category_name(
                        tx_type, f"{merchant}\n{masked_body}"
                    ),
                ),
                False,
            )
    except Exception as exc:
        logger.warning("LLM accessibility receipt parse failed: %s", exc)
        log_event("parser", "llm_a11y_error", raw_subject=raw_subject[:120], error=str(exc)[:200])
        return None, False


async def parse_candidate(
    raw_subject: str,
    raw_text: str,
    fallback_occurred_at: datetime | None = None,
    *,
    prefer_llm: bool = False,
    owned_card_last4s: set[str] | None = None,
) -> ParsedCandidate | None:
    combined = f"{raw_subject} {raw_text}"
    if (
        any(kw in combined for kw in _RECAP_EXCLUDE_KEYWORDS)
        or any(kw in combined for kw in _PROMO_EXCLUDE_KEYWORDS)
        or bool(_PROMO_COUPON_RE.search(combined))
        or bool(_PROMO_HIGH_AMT_RE.search(combined))
        or any(kw in combined for kw in _PROMO_EXTRA_KEYWORDS)
        or _is_bracket_title_promo(raw_subject, combined)
        or any(kw in combined for kw in _INVEST_EXCLUDE_KEYWORDS)
        or any(kw in combined for kw in _INTERNAL_TRANSFER_EXCLUDE_KEYWORDS)
        or _is_self_transfer(combined, owned_card_last4s)
    ):
        log_event(
            "parser",
            "candidate",
            path="excluded",
            prefer_llm=prefer_llm,
            raw_subject=raw_subject[:120],
            raw_text=raw_text[:300],
        )
        return None
    if prefer_llm:
        llm_parsed, explicitly_rejected = await parse_accessibility_receipt_by_llm(
            raw_subject, raw_text, fallback_occurred_at
        )
        if explicitly_rejected:
            log_event(
                "parser",
                "candidate",
                path="llm_a11y_rejected",
                prefer_llm=True,
                raw_subject=raw_subject[:120],
            )
            return None
        if llm_parsed is not None:
            log_event(
                "parser",
                "candidate",
                path="llm_a11y",
                prefer_llm=True,
                type=llm_parsed.type,
                amount_cents=llm_parsed.amount_cents,
                merchant=llm_parsed.merchant,
                card_last4=llm_parsed.card_last4,
                suggested_category=llm_parsed.suggested_category_name,
            )
            return llm_parsed
    parsed = parse_by_regex(raw_subject, raw_text, fallback_occurred_at)
    if parsed is not None:
        log_event(
            "parser",
            "candidate",
            path="regex",
            prefer_llm=prefer_llm,
            type=parsed.type,
            amount_cents=parsed.amount_cents,
            merchant=parsed.merchant,
            card_last4=parsed.card_last4,
            suggested_category=parsed.suggested_category_name,
            raw_subject=raw_subject[:120],
            raw_text=raw_text[:400],
        )
        return parsed
    fallback_parsed = await parse_by_llm_fallback(raw_subject, raw_text, fallback_occurred_at)
    log_event(
        "parser",
        "candidate",
        path="llm_fallback" if fallback_parsed is not None else "unparsed",
        prefer_llm=prefer_llm,
        raw_subject=raw_subject[:120],
        raw_text=raw_text[:400],
        amount_cents=fallback_parsed.amount_cents if fallback_parsed else None,
        merchant=fallback_parsed.merchant if fallback_parsed else None,
    )
    return fallback_parsed


async def parse_payment_screenshot_by_vlm(
    image_base64: str,
    mime_type: str,
    source_app: str,
) -> dict[str, Any] | None:
    """Use VLM to extract payment receipt details from a screenshot."""
    vlm_key = (settings.VLM_API_KEY or settings.LLM_API_KEY).strip()
    vlm_base = (settings.VLM_API_BASE_URL or settings.LLM_API_BASE_URL).strip()
    vlm_model = (settings.VLM_MODEL or settings.LLM_MODEL).strip()
    if not vlm_key or not vlm_base or not vlm_model:
        return None

    prompt = (
        f"你是个人记账视觉解析助手。请识别这张来自「{source_app}」的手机截图，"
        "严格返回一个 JSON 对象（不要输出任何 markdown 之外的多余解释）：\n"
        '{"is_payment_receipt": true/false, "reject_reason": "", '
        '"type": "expense"或"income", "amount_yuan": 数字, '
        '"merchant": "商户名称", "goods": "商品说明或空串", '
        '"payment_method": "付款方式如微信零钱/建设银行储蓄卡/工商银行信用卡/支付宝余额等", '
        '"card_last4": "4位卡号或null", '
        '"occurred_at": "YYYY-MM-DD HH:MM:SS 或 null"}\n\n'
        "判定规则：\n"
        "1. 仅当截图是【已完成支付的收据/支付成功页/账单详情页/微信支付聊天中最新一笔消费卡片】"
        "时，is_payment_receipt 设为 true；\n"
        "2. 若截图只是普通聊天、输入支付密码、付款码/收款码、广告弹窗、"
        "仅有「记账日报/昨日支出/月度汇总」"
        "而无单笔支付卡片，或为「小荷包/零钱通/余额宝/朝朝宝/转账给自己」等内部资金流转，"
        "一律设 is_payment_receipt=false 并说明 reject_reason；\n"
        "3. 若「微信支付」聊天列表上方有「记账日报」、下方有最新单笔消费卡片，"
        "请忽略日报，只提取最下方最新一笔单笔消费卡片。"
    )
    data_url = f"data:{mime_type};base64,{image_base64}"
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
        async with httpx.AsyncClient(timeout=35.0) as client:
            resp = await client.post(
                f"{vlm_base.rstrip('/')}/chat/completions",
                json=payload,
                headers=headers,
            )
            resp.raise_for_status()
            data = resp.json()
        raw_content = data["choices"][0]["message"]["content"]
        if isinstance(raw_content, list):
            raw_content = "".join(
                str(part.get("text", "")) for part in raw_content if isinstance(part, dict)
            )
        text = str(raw_content).strip()
        if "```" in text:
            m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
            if m:
                text = m.group(1)
        else:
            m = re.search(r"\{.*\}", text, re.S)
            if m:
                text = m.group(0)
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            return None
        log_event(
            "parser",
            "vlm_screenshot",
            source_app=source_app,
            is_receipt=bool(parsed.get("is_payment_receipt")),
            amount=parsed.get("amount_yuan"),
            merchant=str(parsed.get("merchant") or "")[:40],
        )
        return parsed
    except Exception as exc:
        logger.warning("VLM screenshot parse failed: %s", exc)
        log_event("parser", "vlm_screenshot_error", source_app=source_app, error=str(exc)[:200])
        return None
