import csv
import io

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.transaction_service import SHANGHAI_TZ, list_transactions

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_csv_cell(value: str | None) -> str:
    if not value:
        return ""
    if value.startswith(_FORMULA_PREFIXES) or value.lstrip().startswith(("=", "+", "-", "@")):
        return f"'{value}"
    return value


def _format_cents_yuan(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    abs_val = abs(cents)
    return f"{sign}{abs_val // 100}.{abs_val % 100:02d}"


async def export_transactions_csv(
    db: AsyncSession,
    user_id: int,
    *,
    year_month: str | None = None,
    ledger_id: int | None = None,
    tx_type: str | None = None,
    account_id: int | None = None,
    category_id: int | None = None,
    keyword: str | None = None,
) -> tuple[str, bytes]:
    """Generate UTF-8 BOM CSV bytes with formula-injection protection."""
    res = await list_transactions(
        db,
        user_id,
        year_month=year_month,
        ledger_id=ledger_id,
        tx_type=tx_type,
        account_id=account_id,
        category_id=category_id,
        keyword=keyword,
        limit=50000,
        offset=0,
    )

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(["时间", "类型", "金额(元)", "分类", "账户", "转入账户", "备注", "流水ID"])

    type_labels = {"expense": "支出", "income": "收入", "transfer": "转账"}
    for item in res.items:
        local_dt = item.occurred_at.astimezone(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M:%S")
        writer.writerow(
            [
                local_dt,
                type_labels.get(item.type, item.type),
                _format_cents_yuan(item.amount_cents),
                _sanitize_csv_cell(
                    item.category_name or ("转账" if item.type == "transfer" else "")
                ),
                _sanitize_csv_cell(item.account_name),
                _sanitize_csv_cell(item.target_account_name),
                _sanitize_csv_cell(item.note),
                str(item.client_tx_id),
            ]
        )

    csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
    filename = f"flowpick-{res.year_month}.csv"
    return filename, csv_bytes
