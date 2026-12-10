import csv
import hashlib
import io
import json
import logging
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

import httpx
from fastapi import HTTPException, status
from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.constants import MAX_AMOUNT_CENTS, SHANGHAI_TZ
from app.core.logging_config import log_event
from app.models.account import Account
from app.models.category import Category
from app.models.pending_transaction import PendingTransaction
from app.models.transaction import Transaction
from app.schemas.bill_import import (
    BillImportCommitRequest,
    BillImportCommitResponse,
    BillImportItem,
    BillImportPreviewResponse,
    BillSkippedSample,
)
from app.schemas.transaction import TransactionCreate
from app.services import transaction_service
from app.services.category_classifier import (
    VALID_ICON_KEYS,
    ClassificationResult,
    _load_active_categories,
    _match_builtin_keyword,
    _match_user_rule,
    infer_icon_key_for_category,
    upsert_learned_merchant_rule,
)
from app.services.email_parser import normalize_merchant

logger = logging.getLogger(__name__)

MAX_BILL_FILE_BYTES = 15 * 1024 * 1024
_EXCEL_EPOCH = datetime(1899, 12, 30, tzinfo=SHANGHAI_TZ)
_CARD_LAST4_IN_METHOD_RE = re.compile(r"[（(](\d{4})[)）]")
_PARTIAL_REFUND_STATUS_RE = re.compile(
    r"(?:已退款|已部分退款)\s*[（(]?\s*[¥￥]?\s*([0-9]+(?:\.[0-9]{1,2})?)\s*[)）]?"
)

_CANCELLED_STATUS_KEYWORDS = (
    "已全额退款",
    "对方已退还",
    "已退回",
    "已过期退还",
    "已撤销",
    "支付失败",
    "未支付",
    "已关闭",
    "交易关闭",
    "退款成功",
    "失败",
)
_REFUND_ROW_KEYWORDS = ("退款", "退还", "退回")
_DATETIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
)


@dataclass
class _BillRow:
    row_index: int
    platform: Literal["wechat", "alipay"]
    occurred_at: datetime
    tx_type_col: str
    counterparty: str
    goods: str
    direction: str
    amount_cents: int
    refund_col_cents: int
    payment_method: str
    status_text: str
    trade_no: str
    merchant_order_no: str
    note: str


@dataclass
class _CandidateExpense:
    row: _BillRow
    row_type: Literal["expense", "income"]
    net_cents: int
    partial_refund_cents: int = 0
    netted_from_status: bool = False
    cancelled: bool = False


@dataclass
class _FilteredBillResult:
    candidates: list[_CandidateExpense] = field(default_factory=list)
    skipped_neutral_count: int = 0
    skipped_refund_count: int = 0
    skipped_samples: list[BillSkippedSample] = field(default_factory=list)


def _clean_cell(val: object) -> str:
    if val is None:
        return ""
    s = str(val).replace("\ufeff", "").strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1]
    return s.strip("\t ").strip()


def _clean_order_no(val: str) -> str:
    cleaned = _clean_cell(val)
    if cleaned in {"/", "-", "--", "无"}:
        return ""
    return cleaned


def _parse_cents(raw: str) -> int:
    cleaned = re.sub(r"[¥￥,\s元人民币CNY]", "", _clean_cell(raw), flags=re.IGNORECASE)
    if not cleaned:
        return 0
    if cleaned.startswith(("+", "-")):
        cleaned = cleaned[1:]
    if not re.match(r"^\d+(\.\d+)?$", cleaned):
        return 0
    parts = cleaned.split(".", 1)
    yuan = int(parts[0])
    fen_str = parts[1][:2].ljust(2, "0") if len(parts) > 1 else "00"
    cents = yuan * 100 + int(fen_str)
    if cents <= 0 or cents > MAX_AMOUNT_CENTS:
        return 0
    return cents


def _parse_bill_datetime(raw: str) -> datetime | None:
    cleaned = _clean_cell(raw)
    if not cleaned:
        return None
    if re.match(r"^\d{5}(?:\.\d+)?$", cleaned):
        try:
            serial = float(cleaned)
            if 30000 <= serial <= 80000:
                dt_local = _EXCEL_EPOCH + timedelta(days=serial)
                return dt_local.astimezone(UTC)
        except ValueError:
            pass
    for fmt in _DATETIME_FORMATS:
        try:
            dt_naive = datetime.strptime(cleaned, fmt)
            return dt_naive.replace(tzinfo=SHANGHAI_TZ).astimezone(UTC)
        except ValueError:
            continue
    return None


def _col_ref_to_idx(ref: str) -> int:
    letters = "".join(ch for ch in ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _read_xlsx_rows(data: bytes) -> list[list[str]]:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="无法解析 XLSX 文件，请确认文件未损坏",
        ) from exc

    with zf:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root:
                if not si.tag.endswith("}si") and si.tag != "si":
                    continue
                parts = [
                    elem.text or ""
                    for elem in si.iter()
                    if elem.tag.endswith("}t") or elem.tag == "t"
                ]
                shared_strings.append("".join(parts))

        sheet_names = sorted(
            name
            for name in zf.namelist()
            if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")
        )
        if not sheet_names:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="XLSX 文件中未找到工作表",
            )
        target_sheet = (
            "xl/worksheets/sheet1.xml"
            if "xl/worksheets/sheet1.xml" in sheet_names
            else sheet_names[0]
        )
        sheet_root = ET.fromstring(zf.read(target_sheet))

        rows: list[list[str]] = []
        for row_elem in sheet_root.iter():
            if not (row_elem.tag.endswith("}row") or row_elem.tag == "row"):
                continue
            row_map: dict[int, str] = {}
            max_col = -1
            for cell in row_elem:
                if not (cell.tag.endswith("}c") or cell.tag == "c"):
                    continue
                ref = cell.attrib.get("r", "")
                col_idx = _col_ref_to_idx(ref) if ref else (max_col + 1)
                max_col = max(max_col, col_idx)
                cell_type = cell.attrib.get("t", "")
                val_text = ""
                if cell_type == "inlineStr":
                    val_text = "".join(
                        el.text or ""
                        for el in cell.iter()
                        if el.tag.endswith("}t") or el.tag == "t"
                    )
                else:
                    v_elem = next(
                        (el for el in cell if el.tag.endswith("}v") or el.tag == "v"),
                        None,
                    )
                    if v_elem is not None and v_elem.text is not None:
                        raw_v = v_elem.text
                        if cell_type == "s":
                            try:
                                val_text = shared_strings[int(raw_v)]
                            except (ValueError, IndexError):
                                val_text = raw_v
                        else:
                            val_text = raw_v
                row_map[col_idx] = _clean_cell(val_text)
            if max_col >= 0:
                rows.append([row_map.get(i, "") for i in range(max_col + 1)])
        return rows


def _read_csv_rows(data: bytes) -> list[list[str]]:
    text: str | None = None
    for enc in ("utf-8-sig", "gb18030", "gbk"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = data.decode("utf-8", errors="replace")
    reader = csv.reader(io.StringIO(text))
    return [[_clean_cell(c) for c in row] for row in reader if any(_clean_cell(c) for c in row)]


def _extract_table_from_upload(
    filename: str,
    raw_bytes: bytes,
    password: str | None,
) -> tuple[str, list[list[str]]]:
    if not raw_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="上传的文件为空",
        )
    if len(raw_bytes) > MAX_BILL_FILE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="账单文件不能超过 15 MB",
        )

    lower_name = filename.lower()
    if lower_name.endswith(".zip"):
        try:
            zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
        except zipfile.BadZipFile as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="无法读取 ZIP 压缩包，请确认文件完整",
            ) from exc

        with zf:
            members = sorted(
                (
                    info
                    for info in zf.infolist()
                    if not info.is_dir()
                    and not info.filename.startswith("__MACOSX/")
                    and info.filename.lower().endswith((".csv", ".xlsx"))
                ),
                key=lambda i: (0 if i.filename.lower().endswith(".csv") else 1, i.filename),
            )
            if not members:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="ZIP 压缩包内未找到 .csv 或 .xlsx 账单文件",
                )
            target = members[0]
            pwd_bytes = password.encode("utf-8") if password else None
            try:
                inner_bytes = zf.read(target, pwd=pwd_bytes)
            except RuntimeError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="ZIP 解压密码错误或需要密码，请填写微信/支付宝导出账单时的 6 位解压密码",
                ) from exc
            except NotImplementedError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="该 ZIP 采用了不支持的加密算法，请先解压后再选择内部的 CSV/XLSX 导入",
                ) from exc
            inner_name = target.filename.rsplit("/", 1)[-1]
            if inner_name.lower().endswith(".xlsx"):
                return inner_name, _read_xlsx_rows(inner_bytes)
            return inner_name, _read_csv_rows(inner_bytes)

    if lower_name.endswith(".xlsx"):
        return filename, _read_xlsx_rows(raw_bytes)
    if lower_name.endswith(".csv"):
        return filename, _read_csv_rows(raw_bytes)

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="仅支持 .csv、.xlsx 或 .zip 格式的微信/支付宝官方账单",
    )


def _locate_header_and_platform(
    rows: list[list[str]],
) -> tuple[Literal["wechat", "alipay"], int, dict[str, int]]:
    prefix_text = "\n".join(" ".join(r) for r in rows[:30])
    for idx, row in enumerate(rows[:50]):
        col_map = {_clean_cell(cell): c_idx for c_idx, cell in enumerate(row) if _clean_cell(cell)}
        if "交易时间" in col_map or "交易创建时间" in col_map:
            if "当前状态" in col_map or "交易单号" in col_map or "微信支付" in prefix_text:
                return "wechat", idx, col_map
            if (
                "交易分类" in col_map
                or "交易订单号" in col_map
                or "商品说明" in col_map
                or "交易创建时间" in col_map
                or "支付宝" in prefix_text
            ):
                return "alipay", idx, col_map
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="未识别到微信或支付宝账单表头，请上传从微信或支付宝官方导出的对账单文件",
    )


def _cell_at(row: list[str], col_map: dict[str, int], *keys: str) -> str:
    for k in keys:
        idx = col_map.get(k)
        if idx is not None and idx < len(row):
            return _clean_cell(row[idx])
    return ""


def _parse_rows(
    platform: Literal["wechat", "alipay"],
    rows: list[list[str]],
    header_idx: int,
    col_map: dict[str, int],
) -> list[_BillRow]:
    parsed: list[_BillRow] = []
    for row_idx in range(header_idx + 1, len(rows)):
        row = rows[row_idx]
        if not any(row):
            continue
        dt_str = _cell_at(row, col_map, "交易时间", "交易创建时间")
        occurred_at = _parse_bill_datetime(dt_str)
        if occurred_at is None:
            continue

        amount_cents = _parse_cents(_cell_at(row, col_map, "金额(元)", "金额（元）", "金额"))
        if amount_cents <= 0:
            continue

        refund_col_cents = _parse_cents(_cell_at(row, col_map, "成功退款（元）", "成功退款(元)"))
        parsed.append(
            _BillRow(
                row_index=row_idx,
                platform=platform,
                occurred_at=occurred_at,
                tx_type_col=_cell_at(row, col_map, "交易类型", "交易分类"),
                counterparty=_cell_at(row, col_map, "交易对方"),
                goods=_cell_at(row, col_map, "商品", "商品说明", "商品名称"),
                direction=_cell_at(row, col_map, "收/支"),
                amount_cents=amount_cents,
                refund_col_cents=refund_col_cents,
                payment_method=_cell_at(row, col_map, "支付方式", "收/付款方式"),
                status_text=_cell_at(row, col_map, "当前状态", "交易状态"),
                trade_no=_clean_order_no(
                    _cell_at(row, col_map, "交易单号", "交易订单号", "交易号")
                ),
                merchant_order_no=_clean_order_no(
                    _cell_at(row, col_map, "商户单号", "商家订单号")
                ),
                note=_clean_order_no(_cell_at(row, col_map, "备注")),
            )
        )
    return parsed


def _filter_and_net_expenses(rows: list[_BillRow]) -> _FilteredBillResult:
    result = _FilteredBillResult()
    refund_rows: list[_BillRow] = []
    cancelled_trade_nos: set[str] = set()
    cancelled_merchant_nos: set[str] = set()

    def _add_sample(r: _BillRow, amount_cents: int, reason: str) -> None:
        result.skipped_samples.append(
            BillSkippedSample(
                occurred_at=r.occurred_at.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M"),
                merchant=r.counterparty or r.tx_type_col or "未知商户",
                goods=r.goods[:60],
                amount_cents=amount_cents,
                reason=reason,
            )
        )

    for r in rows:
        combined_hint = f"{r.tx_type_col} {r.status_text} {r.goods}"
        if r.direction == "收入":
            if "小荷包" in r.counterparty or "小荷包" in r.goods or r.tx_type_col == "账户存取":
                result.skipped_neutral_count += 1
                _add_sample(r, r.amount_cents, "中性/内部流转，不计入收支")
                continue
            if any(kw in combined_hint for kw in _REFUND_ROW_KEYWORDS):
                result.skipped_refund_count += 1
                refund_rows.append(r)
                _add_sample(r, r.amount_cents, "退款/退还入账，用于抵消对应支出")
                continue
            if any(kw in r.status_text for kw in _CANCELLED_STATUS_KEYWORDS) or (
                "已退款" in r.status_text and "已部分退款" not in r.status_text
            ):
                result.skipped_refund_count += 1
                _add_sample(r, r.amount_cents, f"状态为「{r.status_text}」，不计入")
                continue
            result.candidates.append(
                _CandidateExpense(row=r, row_type="income", net_cents=r.amount_cents)
            )
            continue

        if r.direction != "支出":
            if any(kw in combined_hint for kw in _REFUND_ROW_KEYWORDS):
                result.skipped_refund_count += 1
                refund_rows.append(r)
                _add_sample(r, r.amount_cents, "退款/退还入账，用于抵消对应支出")
                continue
            is_xhh_expense = (
                "小荷包" in r.payment_method
                and r.tx_type_col not in ("投资理财", "账户存取", "信用借还", "转账红包", "退款")
                and "小荷包" not in r.counterparty
                and "转入" not in r.goods
                and "转出" not in r.goods
            )
            if not is_xhh_expense:
                result.skipped_neutral_count += 1
                _add_sample(r, r.amount_cents, "中性/内部流转，不计入收支")
                continue

        # Check partial refund encoded directly on the expense row first
        partial_match = _PARTIAL_REFUND_STATUS_RE.search(r.status_text)
        partial_cents = (
            _parse_cents(partial_match.group(1)) if partial_match else r.refund_col_cents
        )
        if partial_cents > 0:
            if partial_cents >= r.amount_cents:
                result.skipped_refund_count += 1
                if r.trade_no:
                    cancelled_trade_nos.add(r.trade_no)
                if r.merchant_order_no:
                    cancelled_merchant_nos.add(r.merchant_order_no)
                _add_sample(r, r.amount_cents, "已全额退款，不计入")
                continue
            result.candidates.append(
                _CandidateExpense(
                    row=r,
                    row_type="expense",
                    net_cents=r.amount_cents - partial_cents,
                    partial_refund_cents=partial_cents,
                    netted_from_status=True,
                )
            )
            continue

        if any(kw in r.status_text for kw in _CANCELLED_STATUS_KEYWORDS) or (
            "已退款" in r.status_text and "已部分退款" not in r.status_text
        ):
            result.skipped_refund_count += 1
            if r.trade_no:
                cancelled_trade_nos.add(r.trade_no)
            if r.merchant_order_no:
                cancelled_merchant_nos.add(r.merchant_order_no)
            _add_sample(r, r.amount_cents, f"状态为「{r.status_text}」，不计入")
            continue

        result.candidates.append(
            _CandidateExpense(row=r, row_type="expense", net_cents=r.amount_cents)
        )

    # Match standalone refund / returned-transfer rows against open candidate expenses
    for ref in refund_rows:
        already_cancelled_by_status = bool(
            (ref.trade_no and any(ref.trade_no.startswith(t) for t in cancelled_trade_nos))
            or (ref.merchant_order_no and ref.merchant_order_no in cancelled_merchant_nos)
        )
        if already_cancelled_by_status:
            continue

        matched: _CandidateExpense | None = None
        # 1. Order-ID match
        for cand in result.candidates:
            if cand.row_type != "expense" or cand.cancelled or cand.netted_from_status:
                continue
            exp = cand.row
            if (exp.trade_no and ref.trade_no and ref.trade_no.startswith(exp.trade_no)) or (
                exp.merchant_order_no
                and ref.merchant_order_no
                and exp.merchant_order_no == ref.merchant_order_no
            ):
                matched = cand
                break

        # 2. Counterparty + time window fallback
        if matched is None:
            ref_merchant = normalize_merchant(ref.counterparty)
            if ref_merchant:
                eligible: list[_CandidateExpense] = []
                for cand in result.candidates:
                    if cand.row_type != "expense" or cand.cancelled or cand.netted_from_status:
                        continue
                    exp = cand.row
                    if normalize_merchant(exp.counterparty) != ref_merchant:
                        continue
                    if not (
                        exp.occurred_at - timedelta(days=1)
                        <= ref.occurred_at
                        <= exp.occurred_at + timedelta(days=30)
                    ):
                        continue
                    eligible.append(cand)
                exact_matches = [c for c in eligible if c.net_cents == ref.amount_cents]
                if exact_matches:
                    matched = sorted(
                        exact_matches, key=lambda c: c.row.occurred_at, reverse=True
                    )[0]
                else:
                    partial_matches = [c for c in eligible if c.net_cents > ref.amount_cents]
                    if partial_matches:
                        matched = sorted(
                            partial_matches, key=lambda c: c.row.occurred_at, reverse=True
                        )[0]

        if matched is None:
            continue

        if ref.amount_cents >= matched.net_cents:
            matched.cancelled = True
            result.skipped_refund_count += 1
            _add_sample(matched.row, matched.row.amount_cents, "已被对应退款/退还全额抵消")
        else:
            matched.net_cents -= ref.amount_cents
            matched.partial_refund_cents += ref.amount_cents

    result.candidates = [c for c in result.candidates if not c.cancelled and c.net_cents > 0]
    return result


def _build_external_id(r: _BillRow) -> str:
    if r.trade_no:
        return f"{r.platform}:{r.trade_no}"[:255]
    raw = (
        f"{r.platform}:{r.occurred_at.isoformat()}:"
        f"{r.amount_cents}:{r.counterparty}:{r.goods}:{r.row_index}"
    )
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return f"{r.platform}:fp:{digest}"


def _extract_card_last4(payment_method: str) -> str | None:
    match = _CARD_LAST4_IN_METHOD_RE.search(payment_method)
    if match:
        return match.group(1)
    return None


def _build_note(r: _BillRow, partial_refund_cents: int) -> str:
    base = r.counterparty or r.tx_type_col or "账单导入"
    if r.goods and r.goods not in {"/", base}:
        base = f"{base} · {r.goods}"
    if r.note and r.note not in base:
        base = f"{base}（{r.note}）"
    if partial_refund_cents > 0:
        base = f"{base}（已扣退款 ¥{partial_refund_cents / 100:.2f}）"
    return base[:255]


async def _find_existing_duplicates(
    db: AsyncSession,
    user_id: int,
    items: list[BillImportItem],
) -> set[str]:
    if not items:
        return set()

    ext_ids = [item.external_id for item in items]
    existing_ext = set(
        (
            await db.scalars(
                select(PendingTransaction.external_id)
                .outerjoin(Transaction, PendingTransaction.confirmed_tx_id == Transaction.id)
                .where(
                    PendingTransaction.user_id == user_id,
                    PendingTransaction.source == "manual_import",
                    PendingTransaction.external_id.in_(ext_ids),
                    or_(
                        PendingTransaction.status == "pending",
                        and_(
                            PendingTransaction.status == "confirmed",
                            Transaction.id.is_not(None),
                            Transaction.is_deleted.is_(False),
                        ),
                    ),
                )
            )
        ).all()
    )

    min_dt = min(i.occurred_at for i in items) - timedelta(minutes=5)
    max_dt = max(i.occurred_at for i in items) + timedelta(minutes=5)

    tx_rows = (
        await db.execute(
            select(Transaction.type, Transaction.amount_cents, Transaction.occurred_at).where(
                Transaction.user_id == user_id,
                Transaction.is_deleted.is_(False),
                Transaction.type.in_(("expense", "income")),
                Transaction.occurred_at >= min_dt,
                Transaction.occurred_at <= max_dt,
            )
        )
    ).all()

    pending_rows = (
        await db.execute(
            select(
                PendingTransaction.type,
                PendingTransaction.amount_cents,
                PendingTransaction.occurred_at,
            ).where(
                PendingTransaction.user_id == user_id,
                PendingTransaction.status == "pending",
                PendingTransaction.type.in_(("expense", "income")),
                PendingTransaction.occurred_at >= min_dt,
                PendingTransaction.occurred_at <= max_dt,
            )
        )
    ).all()

    tx_by_key: dict[tuple[str, int], list[datetime]] = {}
    for row_type, amt, dt in [*tx_rows, *pending_rows]:
        tx_by_key.setdefault((str(row_type), int(amt)), []).append(dt)

    dup_ids: set[str] = set()
    for item in items:
        if item.external_id in existing_ext:
            dup_ids.add(item.external_id)
            continue
        candidates = tx_by_key.get((item.type, item.amount_cents), [])
        if any(abs((item.occurred_at - dt).total_seconds()) <= 300 for dt in candidates):
            dup_ids.add(item.external_id)
    return dup_ids


async def preview_bill_import(
    db: AsyncSession,
    user_id: int,
    filename: str,
    raw_bytes: bytes,
    password: str | None = None,
) -> BillImportPreviewResponse:
    resolved_name, raw_rows = _extract_table_from_upload(filename, raw_bytes, password)
    platform, header_idx, col_map = _locate_header_and_platform(raw_rows)
    bill_rows = _parse_rows(platform, raw_rows, header_idx, col_map)
    filtered = _filter_and_net_expenses(bill_rows)

    preview_items: list[BillImportItem] = []
    for cand in filtered.candidates:
        r = cand.row
        preview_items.append(
            BillImportItem(
                external_id=_build_external_id(r),
                platform=r.platform,
                type=cand.row_type,
                occurred_at=r.occurred_at,
                merchant=(normalize_merchant(r.counterparty) or r.tx_type_col or "未知商户")[:128],
                goods="" if r.goods == "/" else r.goods[:255],
                category_hint=r.tx_type_col[:64],
                amount_cents=cand.net_cents,
                partial_refund_cents=cand.partial_refund_cents,
                payment_method=r.payment_method[:128],
                card_last4=_extract_card_last4(r.payment_method),
                note=_build_note(r, cand.partial_refund_cents),
                is_duplicate=False,
            )
        )

    dup_ids = await _find_existing_duplicates(db, user_id, preview_items)
    skipped_duplicate_count = 0
    for item in preview_items:
        if item.external_id in dup_ids:
            item.is_duplicate = True
            skipped_duplicate_count += 1

    preview_items.sort(key=lambda x: x.occurred_at, reverse=True)
    active_items = [i for i in preview_items if not i.is_duplicate]
    active_expenses = [i for i in active_items if i.type == "expense"]
    active_incomes = [i for i in active_items if i.type == "income"]
    all_dates = [r.occurred_at.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d") for r in bill_rows]

    log_event(
        "bill_import",
        "preview",
        user_id=user_id,
        platform=platform,
        filename=resolved_name,
        total_rows=len(bill_rows),
        expense_count=len(active_expenses),
        income_count=len(active_incomes),
        skipped_neutral_count=filtered.skipped_neutral_count,
        skipped_refund_count=filtered.skipped_refund_count,
        skipped_duplicate_count=skipped_duplicate_count,
    )

    return BillImportPreviewResponse(
        platform=platform,
        filename=resolved_name,
        total_rows=len(bill_rows),
        expense_count=len(active_expenses),
        income_count=len(active_incomes),
        skipped_income_count=filtered.skipped_neutral_count,
        skipped_neutral_count=filtered.skipped_neutral_count,
        skipped_refund_count=filtered.skipped_refund_count,
        skipped_duplicate_count=skipped_duplicate_count,
        total_expense_cents=sum(i.amount_cents for i in active_expenses),
        total_income_cents=sum(i.amount_cents for i in active_incomes),
        date_from=min(all_dates) if all_dates else None,
        date_to=max(all_dates) if all_dates else None,
        items=preview_items,
        skipped_samples=filtered.skipped_samples[:80],
    )


async def _batch_classify_merchants_llm(
    merchants: list[tuple[str, str, str, str]],
    cats_by_name: dict[str, Category],
) -> dict[str, ClassificationResult]:
    if (
        not merchants
        or not settings.LLM_API_KEY
        or not settings.LLM_API_BASE_URL
        or not settings.LLM_MODEL
    ):
        return {}

    candidate_names = [n for n in cats_by_name if n != "其他支出"] or list(cats_by_name.keys())
    out: dict[str, ClassificationResult] = {}

    for start in range(0, len(merchants), 25):
        chunk = merchants[start : start + 25]
        lines = [
            f"{idx}. 商户={m or '未知'} | 商品={g or '无'} | 账单分类提示={h or '无'}"
            for idx, (_, m, g, h) in enumerate(chunk)
        ]
        prompt = (
            f"请为以下个人历史消费商户批量分配精准支出分类。候选已有分类: {candidate_names}。\n"
            "严格要求：尽量不要归入「其他支出」！"
            "如果没有合适的已有分类（例如云服务、软件、宠物、运动、数码、美妆、鲜花、服饰、人情等），"
            "请把 create_new 设为 true，给出 2~4 个汉字的新分类名，"
            "并选择最贴切的 icon_key（严禁选 other-expense 或 category，例如快递物流选 express，"
            "云服务软件选 cloud，零食奶茶选 snack）。\n\n" + "\n".join(lines)
        )
        try:
            timeout_sec = max(settings.LLM_CLASSIFY_TIMEOUT_SECONDS, 15)
            async with httpx.AsyncClient(timeout=timeout_sec) as client:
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
                                    "name": "batch_classify_merchants",
                                    "description": "Batch classify merchants into categories",
                                    "parameters": {
                                        "type": "object",
                                        "properties": {
                                            "results": {
                                                "type": "array",
                                                "items": {
                                                    "type": "object",
                                                    "properties": {
                                                        "index": {"type": "integer"},
                                                        "create_new": {"type": "boolean"},
                                                        "category_name": {"type": "string"},
                                                        "icon_key": {
                                                            "type": "string",
                                                            "enum": sorted(VALID_ICON_KEYS),
                                                        },
                                                        "confidence": {
                                                            "type": "number",
                                                            "minimum": 0,
                                                            "maximum": 1,
                                                        },
                                                    },
                                                    "required": [
                                                        "index",
                                                        "create_new",
                                                        "category_name",
                                                        "icon_key",
                                                        "confidence",
                                                    ],
                                                },
                                            }
                                        },
                                        "required": ["results"],
                                    },
                                },
                            }
                        ],
                        "tool_choice": {
                            "type": "function",
                            "function": {"name": "batch_classify_merchants"},
                        },
                        "temperature": 0,
                        "enable_thinking": settings.LLM_ENABLE_THINKING,
                    },
                )
                resp.raise_for_status()
                msg = resp.json()["choices"][0]["message"]
                tool_calls = msg.get("tool_calls") or []
                if not tool_calls:
                    continue
                parsed = json.loads(tool_calls[0]["function"]["arguments"])
                for entry in parsed.get("results") or []:
                    idx = entry.get("index")
                    if not isinstance(idx, int) or idx < 0 or idx >= len(chunk):
                        continue
                    cat_name = str(entry.get("category_name", "")).strip()[:32]
                    if not cat_name or cat_name in {"其他支出", "OTHER_OR_NEW"}:
                        continue
                    try:
                        conf_num = max(0.0, min(1.0, float(entry.get("confidence", 0.75))))
                    except (TypeError, ValueError):
                        conf_num = 0.75
                    merchant_key = chunk[idx][0]
                    cat = cats_by_name.get(cat_name)
                    if cat is not None:
                        out[merchant_key] = ClassificationResult(
                            category_id=cat.id,
                            source="llm_tool",
                            confidence=round(conf_num * 10000),
                            reason="历史账单 AI 批量归类",
                        )
                    else:
                        icon_key = infer_icon_key_for_category(
                            cat_name, str(entry.get("icon_key", "category"))
                        )
                        out[merchant_key] = ClassificationResult(
                            category_id=None,
                            source="llm_escalated",
                            confidence=round(conf_num * 10000),
                            reason=f"AI 自动创建具体分类：{cat_name}",
                            suggested_new_category_name=cat_name,
                            suggested_new_category_icon=icon_key,
                        )
        except Exception as exc:
            logger.warning("Bill import LLM batch classification failed: %s", exc)
    return out


def _build_fingerprint(
    user_id: int, tx_type: str, amount_cents: int, occurred_at: datetime
) -> str:
    raw = f"{user_id}:{tx_type}:{amount_cents}:{occurred_at.isoformat()[:16]}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def commit_bill_import(
    db: AsyncSession,
    user_id: int,
    payload: BillImportCommitRequest,
) -> BillImportCommitResponse:
    if not payload.items:
        return BillImportCommitResponse(
            imported_confirmed_count=0,
            imported_pending_count=0,
            skipped_duplicate_count=0,
            total_imported_cents=0,
            total_imported_income_cents=0,
        )

    dup_ids = await _find_existing_duplicates(db, user_id, payload.items)
    ledger_id = await transaction_service._resolve_ledger_id(db, user_id, None)

    accounts = list(
        (
            await db.scalars(
                select(Account)
                .where(Account.user_id == user_id, Account.is_archived.is_(False))
                .order_by(Account.sort_order.asc(), Account.id.asc())
            )
        ).all()
    )
    accounts_by_last4: dict[str, int] = {}
    platform_acc_id: int | None = None
    for acc in accounts:
        if acc.card_last4 and acc.card_last4 not in accounts_by_last4:
            accounts_by_last4[acc.card_last4] = acc.id
        if acc.type == payload.platform and platform_acc_id is None:
            platform_acc_id = acc.id
    fallback_acc_id = platform_acc_id or (accounts[0].id if accounts else None)

    exp_cats = await _load_active_categories(db, user_id, "expense")
    exp_cats_by_id = {c.id: c for c in exp_cats}
    exp_cats_by_name = {c.name: c for c in exp_cats}
    fallback_exp_cat = exp_cats_by_name.get("其他支出") or (exp_cats[0] if exp_cats else None)

    inc_cats = await _load_active_categories(db, user_id, "income")
    inc_cats_by_id = {c.id: c for c in inc_cats}
    inc_cats_by_name = {c.name: c for c in inc_cats}
    fallback_inc_cat = inc_cats_by_name.get("其他收入") or (inc_cats[0] if inc_cats else None)

    # Pre-classify all eligible non-duplicate items in memory + batched LLM
    cls_by_ext_id: dict[str, ClassificationResult] = {}
    llm_needed: dict[str, tuple[str, str, str]] = {}
    eligible_items = [
        item for item in payload.items if payload.include_income or item.type == "expense"
    ]
    pending_items = [
        item
        for item in eligible_items
        if not item.is_duplicate and item.external_id not in dup_ids
    ]

    for item in pending_items:
        norm_merchant = normalize_merchant(item.merchant)
        cats_by_id = inc_cats_by_id if item.type == "income" else exp_cats_by_id
        cats_by_name = inc_cats_by_name if item.type == "income" else exp_cats_by_name
        tier1 = await _match_user_rule(db, user_id, item.type, norm_merchant, cats_by_id)
        if tier1 is not None:
            cls_by_ext_id[item.external_id] = tier1
            continue
        combined = f"{norm_merchant} {item.goods} {item.category_hint}".strip()
        tier2 = _match_builtin_keyword(item.type, combined, cats_by_name)
        if tier2 is not None:
            cls_by_ext_id[item.external_id] = tier2
            continue
        if item.type == "expense":
            llm_key = f"{norm_merchant}||{item.category_hint}"
            if llm_key not in llm_needed:
                llm_needed[llm_key] = (norm_merchant, item.goods, item.category_hint)

    llm_map: dict[str, ClassificationResult] = {}
    if payload.use_llm and llm_needed:
        raw_llm = await _batch_classify_merchants_llm(
            [(k, m, g, h) for k, (m, g, h) in llm_needed.items()],
            exp_cats_by_name,
        )
        llm_map.update(raw_llm)

    imported_confirmed = 0
    imported_pending = 0
    skipped_dup = len(eligible_items) - len(pending_items)
    total_expense_cents = 0
    total_income_cents = 0

    # Clean up any stale non-active PendingTransaction rows (e.g. linked tx was deleted/cleared)
    reimport_ext_ids = [
        item.external_id[:255]
        for item in pending_items
        if item.external_id not in dup_ids
    ]
    if reimport_ext_ids:
        stale_ids = list(
            (
                await db.scalars(
                    select(PendingTransaction.id).where(
                        PendingTransaction.user_id == user_id,
                        PendingTransaction.source == "manual_import",
                        PendingTransaction.external_id.in_(reimport_ext_ids),
                    )
                )
            ).all()
        )
        if stale_ids:
            await db.execute(
                update(PendingTransaction)
                .where(PendingTransaction.merged_into_id.in_(stale_ids))
                .values(merged_into_id=None)
            )
            await db.execute(
                delete(PendingTransaction).where(PendingTransaction.id.in_(stale_ids))
            )
            await db.flush()

    for item in pending_items:
        if item.external_id in dup_ids:
            skipped_dup += 1
            continue

        norm_merchant = normalize_merchant(item.merchant)
        llm_key = f"{norm_merchant}||{item.category_hint}"
        fb_cat = fallback_inc_cat if item.type == "income" else fallback_exp_cat
        cls_res = (
            cls_by_ext_id.get(item.external_id)
            or (llm_map.get(llm_key) if item.type == "expense" else None)
            or ClassificationResult(
                category_id=fb_cat.id if fb_cat else None,
                source="fallback",
                confidence=0,
                reason="默认兜底分类",
            )
        )

        # Auto-create concrete category proposed by LLM so items avoid "其他支出"
        if item.type == "expense" and cls_res.suggested_new_category_name:
            new_cat_name = cls_res.suggested_new_category_name.strip()[:32]
            existing_or_created = exp_cats_by_name.get(new_cat_name)
            if existing_or_created is None and new_cat_name:
                new_icon = infer_icon_key_for_category(
                    new_cat_name, cls_res.suggested_new_category_icon
                )
                existing_or_created = Category(
                    user_id=user_id,
                    type="expense",
                    name=new_cat_name,
                    icon=new_icon,
                    sort_order=99,
                )
                db.add(existing_or_created)
                await db.flush()
                exp_cats_by_name[existing_or_created.name] = existing_or_created
                exp_cats_by_id[existing_or_created.id] = existing_or_created
            if existing_or_created is not None:
                cls_res = ClassificationResult(
                    category_id=existing_or_created.id,
                    source=cls_res.source,
                    confidence=cls_res.confidence,
                    reason=cls_res.reason,
                )

        if (
            cls_res.source in {"llm_tool", "llm_escalated"}
            and cls_res.category_id is not None
            and norm_merchant
        ):
            target_cat_map = inc_cats_by_id if item.type == "income" else exp_cats_by_id
            cat_obj = target_cat_map.get(cls_res.category_id)
            if cat_obj is not None and cat_obj.name not in {"其他支出", "其他收入"}:
                await upsert_learned_merchant_rule(
                    db, user_id, item.type, norm_merchant, cls_res.category_id
                )

        acc_id = (
            accounts_by_last4.get(item.card_last4)
            if item.card_last4
            else None
        ) or fallback_acc_id

        pending_row = PendingTransaction(
            user_id=user_id,
            ledger_id=ledger_id,
            source="manual_import",
            external_id=item.external_id[:255],
            fingerprint=_build_fingerprint(user_id, item.type, item.amount_cents, item.occurred_at),
            status="pending",
            type=item.type,
            amount_cents=item.amount_cents,
            occurred_at=item.occurred_at,
            card_last4=item.card_last4,
            matched_account_id=acc_id,
            suggested_category_id=cls_res.category_id,
            merchant=item.merchant[:128],
            raw_subject=f"{item.platform}历史账单导入",
            raw_excerpt=(item.note or item.goods or item.merchant)[:500],
            classification_source=cls_res.source,
            classification_confidence=cls_res.confidence,
            classification_reason=cls_res.reason[:255],
        )
        db.add(pending_row)
        await db.flush()

        if payload.auto_confirm and acc_id is not None and cls_res.category_id is not None:
            client_tx_id = uuid.uuid4()
            tx_payload = TransactionCreate(
                client_tx_id=client_tx_id,
                ledger_id=ledger_id,
                type=item.type,
                amount_cents=item.amount_cents,
                account_id=acc_id,
                category_id=cls_res.category_id,
                occurred_at=item.occurred_at,
                note=(item.note or item.merchant)[:255],
            )
            tx_out, _ = await transaction_service.create_transaction(
                db, user_id, tx_payload, auto_commit=False
            )
            pending_row.status = "confirmed"
            pending_row.confirmed_tx_id = tx_out.id
            imported_confirmed += 1
        else:
            imported_pending += 1

        if item.type == "income":
            total_income_cents += item.amount_cents
        else:
            total_expense_cents += item.amount_cents
        dup_ids.add(item.external_id)

    await db.commit()
    log_event(
        "bill_import",
        "commit",
        user_id=user_id,
        platform=payload.platform,
        imported_confirmed_count=imported_confirmed,
        imported_pending_count=imported_pending,
        skipped_duplicate_count=skipped_dup,
        total_imported_cents=total_expense_cents,
        total_imported_income_cents=total_income_cents,
    )
    return BillImportCommitResponse(
        imported_confirmed_count=imported_confirmed,
        imported_pending_count=imported_pending,
        skipped_duplicate_count=skipped_dup,
        total_imported_cents=total_expense_cents,
        total_imported_income_cents=total_income_cents,
    )
