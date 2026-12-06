"""Tests for WeChat/Alipay official bill import, refund netting, and idempotent commit."""

from __future__ import annotations

import io
import uuid
import zipfile
from datetime import datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import SHANGHAI_TZ
from app.core.security import create_access_token
from app.models.account import Account
from app.models.category import Category
from app.models.ledger import Ledger
from app.models.transaction import Transaction
from app.models.user import User
from app.services import bill_import_service


def _build_minimal_xlsx(rows: list[list[str]]) -> bytes:
    """Build a valid minimal .xlsx zip archive using Python stdlib only."""
    col_letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    sheet_rows_xml: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        cells_xml: list[str] = []
        for c_idx, val in enumerate(row):
            if val == "":
                continue
            ref = f"{col_letters[c_idx]}{r_idx}"
            escaped = (
                val.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
            )
            cells_xml.append(f'<c r="{ref}" t="inlineStr"><is><t>{escaped}</t></is></c>')
        sheet_rows_xml.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(sheet_rows_xml)}</sheetData>'
        "</worksheet>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/worksheets/sheet1.xml"/>'
        "</Relationships>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


_WECHAT_CSV_SAMPLE = "\n".join(
    [
        "微信支付账单明细",
        "----------------------微信支付账单明细列表--------------------",
        "交易时间,交易类型,交易对方,商品,收/支,金额(元),支付方式,当前状态,交易单号,商户单号,备注",
        (
            "2026-12-01 09:10:00,商户消费,瑞幸咖啡,生椰拿铁,支出,¥18.50,"
            "零钱,支付成功,WX1001\t,M1001\t,/"
        ),
        (
            "2026-12-01 12:00:00,商户消费,外卖商家,午饭,支出,¥50.00,"
            "招商银行信用卡(8848),已全额退款,WX1002\t,M1002\t,/"
        ),
        (
            "2026-12-01 12:05:00,商户消费-退款,外卖商家,退款,收入,¥50.00,"
            "零钱,已存入零钱,WX1002_R\t,M1002\t,/"
        ),
        "2026-12-02 14:00:00,转账,老张,转账,支出,¥200.00,零钱,已转账,WX1003\t,M1003\t,/",
        "2026-12-02 18:00:00,转账-退还,老张,转账退还,收入,¥200.00,零钱,已退还,WX1003_R\t,M1003\t,/",
        (
            "2026-12-03 10:00:00,商户消费,山姆会员店,日用品,支出,¥100.00,"
            "招商银行信用卡(8848),已退款(￥20.00),WX1004\t,M1004\t,/"
        ),
        "2026-12-03 16:00:00,二维码收款,客户A,货款,收入,¥500.00,零钱,已收钱,WX1005\t,M1005\t,/",
        "2026-12-04 09:00:00,信用卡还款,招商银行,还款,/,¥1200.00,零钱,已还款,WX1006\t,M1006\t,/",
        "2026-12-04 20:00:00,转账,朋友B,AA制,支出,¥88.00,零钱,对方已退还,WX1007\t,M1007\t,/",
    ]
)


_ALIPAY_CSV_SAMPLE = "\n".join(
    [
        "支付宝交易流水明细",
        "----------------------交易明细列表--------------------",
        (
            "交易时间,交易分类,交易对方,对方账号,商品说明,收/支,"
            "金额,收/付款方式,交易状态,交易订单号,商家订单号,备注"
        ),
        (
            "2026-12-01 08:30:00,交通出行,杭州地铁,metro@alipay.com,"
            "地铁乘车,支出,4.00,余额宝,交易成功,ALI2001\t,/,"
        ),
        (
            "2026-12-02 11:00:00,服饰装扮,淘宝旗舰店,shop@alipay.com,"
            "外套,支出,300.00,花呗,交易关闭,ALI2002\t,/,"
        ),
        (
            "2026-12-03 15:00:00,餐饮美食,盒马鲜生,hema@alipay.com,"
            "生鲜食品,支出,120.00,余额宝,交易成功,ALI2003\t,MALI3\t,"
        ),
        (
            "2026-12-03 17:00:00,退款,盒马鲜生,hema@alipay.com,"
            "部分退款,不计收支,30.00,余额宝,退款成功,ALI2003_1\t,MALI3\t,"
        ),
        (
            "2026-12-04 10:00:00,餐饮美食,盒马鲜生,hema@alipay.com,"
            "苹果,支出,25.00,余额宝,交易成功,ALI2004\t,MALI4\t,"
        ),
        (
            "2026-12-04 12:00:00,转账,老王,wang@alipay.com,"
            "转账收款,收入,666.00,余额,交易成功,ALI2005\t,/,"
        ),
        (
            "2026-12-05 09:00:00,转账,同事C,c@alipay.com,"
            "借钱,支出,100.00,余额,交易成功,ALI2006\t,/,"
        ),
        (
            "2026-12-05 18:00:00,退款,同事C,c@alipay.com,"
            "未领退回,不计收支,100.00,余额,退款成功,ALI2006_RET\t,/,"
        ),
    ]
)


@pytest.mark.asyncio
async def test_wechat_csv_xlsx_and_alipay_gb18030_parsing_and_refund_netting(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    user = User(
        username=f"bill_user_{uuid.uuid4().hex[:8]}",
        password_hash="hashed",
        display_name="Bill User",
    )
    db_session.add(user)
    await db_session.flush()
    ledger = Ledger(owner_id=user.id, name="日常账本", is_default=True)
    db_session.add(ledger)
    await db_session.commit()

    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}

    # 1. WeChat CSV preview
    resp = await async_client.post(
        "/api/v1/bill-import/preview",
        headers=headers,
        files={"file": ("wechat.csv", _WECHAT_CSV_SAMPLE.encode("utf-8-sig"), "text/csv")},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["platform"] == "wechat"
    assert data["total_rows"] == 9
    # Net expenses kept: 瑞幸咖啡(1850) + 山姆会员店(10000 - 2000 = 8000)
    assert data["expense_count"] == 2
    assert data["total_expense_cents"] == 9850
    # Income/neutral: 客户A(收入500) + 信用卡还款(/) = 2
    assert data["skipped_income_count"] == 2
    # Refund/return: WX1002, WX1002_R, WX1003_R, WX1003, WX1007 = 5
    assert data["skipped_refund_count"] == 5

    by_ext = {i["external_id"]: i for i in data["items"]}
    assert by_ext["wechat:WX1001"]["amount_cents"] == 1850
    assert by_ext["wechat:WX1004"]["amount_cents"] == 8000
    assert by_ext["wechat:WX1004"]["partial_refund_cents"] == 2000
    assert by_ext["wechat:WX1004"]["card_last4"] == "8848"

    # 2. WeChat XLSX preview (with skipped empty cells in column)
    xlsx_bytes = _build_minimal_xlsx(
        [
            ["微信支付账单明细", "", ""],
            [
                "交易时间",
                "交易类型",
                "交易对方",
                "商品",
                "收/支",
                "金额(元)",
                "支付方式",
                "当前状态",
                "交易单号",
                "商户单号",
                "备注",
            ],
            [
                "2026-12-01 09:10:00",
                "商户消费",
                "瑞幸咖啡",
                "美式",
                "支出",
                "¥15.00",
                "零钱",
                "支付成功",
                "WX_XLSX_1",
                "",
                "",
            ],
        ]
    )
    resp_xlsx = await async_client.post(
        "/api/v1/bill-import/preview",
        headers=headers,
        files={
            "file": (
                "wechat.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert resp_xlsx.status_code == 200
    dx = resp_xlsx.json()
    assert dx["platform"] == "wechat"
    assert dx["expense_count"] == 1
    assert dx["items"][0]["amount_cents"] == 1500

    # 3. Alipay GB18030 CSV preview
    resp_ali = await async_client.post(
        "/api/v1/bill-import/preview",
        headers=headers,
        files={"file": ("alipay.csv", _ALIPAY_CSV_SAMPLE.encode("gb18030"), "text/csv")},
    )
    assert resp_ali.status_code == 200
    da = resp_ali.json()
    assert da["platform"] == "alipay"
    assert da["total_rows"] == 8
    # Kept: ALI2001(400), ALI2003(9000), ALI2004(2500) -> 11900; ALI2002/ALI2006 cancelled
    assert da["expense_count"] == 3
    assert da["total_expense_cents"] == 11900
    assert da["skipped_income_count"] == 1
    # Skipped refunds: ALI2002, ALI2003_1, ALI2006_RET, ALI2006 = 4
    assert da["skipped_refund_count"] == 4
    ali_ext = {i["external_id"]: i for i in da["items"]}
    assert ali_ext["alipay:ALI2003"]["amount_cents"] == 9000
    assert ali_ext["alipay:ALI2003"]["partial_refund_cents"] == 3000
    assert "ALI2004" in {i["external_id"].split(":")[1] for i in da["items"]}


@pytest.mark.asyncio
async def test_zip_password_handling_and_idempotent_commit_and_time_dedup(
    async_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = User(
        username=f"bill_commit_{uuid.uuid4().hex[:8]}",
        password_hash="hashed",
        display_name="Commit User",
    )
    db_session.add(user)
    await db_session.flush()

    ledger = Ledger(owner_id=user.id, name="日常账本", is_default=True)
    acc_wc = Account(user_id=user.id, name="微信零钱", type="wechat", balance_cents=50000)
    acc_cmb = Account(
        user_id=user.id, name="招行信用卡", type="bank", card_last4="8848", balance_cents=0
    )
    cat_coffee = Category(user_id=user.id, type="expense", name="咖啡", icon="coffee")
    cat_other = Category(user_id=user.id, type="expense", name="其他支出", icon="other-expense")
    db_session.add_all([ledger, acc_wc, acc_cmb, cat_coffee, cat_other])
    await db_session.flush()

    # Existing manual transaction at 2026-12-01 09:11+08:00 for 18.50 (within 5 min of WX1001)
    existing_tx = Transaction(
        client_tx_id=uuid.uuid4(),
        ledger_id=ledger.id,
        user_id=user.id,
        account_id=acc_wc.id,
        category_id=cat_coffee.id,
        type="expense",
        amount_cents=1850,
        occurred_at=datetime(2026, 12, 1, 9, 11, 0, tzinfo=SHANGHAI_TZ),
        note="瑞幸咖啡",
    )
    db_session.add(existing_tx)
    await db_session.commit()

    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}

    # Build plain ZIP and test password error handling
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("wechat_bill.csv", _WECHAT_CSV_SAMPLE.encode("utf-8-sig"))
    zip_bytes = zip_buf.getvalue()

    orig_read = zipfile.ZipFile.read

    def _mock_zip_read(
        self: zipfile.ZipFile, name: zipfile.ZipInfo | str, pwd: bytes | None = None
    ) -> bytes:
        if pwd != b"123456":
            raise RuntimeError("Bad password for file")
        return orig_read(self, name, pwd=None)

    monkeypatch.setattr(zipfile.ZipFile, "read", _mock_zip_read)

    bad_pwd_resp = await async_client.post(
        "/api/v1/bill-import/preview",
        headers=headers,
        files={"file": ("wechat.zip", zip_bytes, "application/zip")},
        data={"password": "000000"},
    )
    assert bad_pwd_resp.status_code == 400
    assert "密码" in bad_pwd_resp.json()["detail"]

    ok_zip_resp = await async_client.post(
        "/api/v1/bill-import/preview",
        headers=headers,
        files={"file": ("wechat.zip", zip_bytes, "application/zip")},
        data={"password": "123456"},
    )
    assert ok_zip_resp.status_code == 200
    preview = ok_zip_resp.json()
    # WX1001 should be flagged as duplicate because existing_tx is within ±5 min for 1850 cents!
    assert preview["skipped_duplicate_count"] == 1
    assert preview["expense_count"] == 1
    assert preview["total_expense_cents"] == 8000

    # Commit once (disable external LLM call cleanly in test)
    monkeypatch.setattr(bill_import_service.settings, "LLM_API_KEY", "")
    commit_resp = await async_client.post(
        "/api/v1/bill-import/commit",
        headers=headers,
        json={
            "platform": preview["platform"],
            "items": preview["items"],
            "auto_confirm": True,
            "use_llm": False,
        },
    )
    assert commit_resp.status_code == 200
    c1 = commit_resp.json()
    assert c1["imported_confirmed_count"] == 1
    assert c1["imported_pending_count"] == 0
    assert c1["skipped_duplicate_count"] == 1
    assert c1["total_imported_cents"] == 8000

    # Verify DB transaction used card_last4=8848 account (招行信用卡)
    tx_rows = (
        await db_session.scalars(
            select(Transaction).where(
                Transaction.user_id == user.id, Transaction.amount_cents == 8000
            )
        )
    ).all()
    assert len(tx_rows) == 1
    assert tx_rows[0].account_id == acc_cmb.id

    # Commit the exact same payload a second time -> 100% idempotent duplicate skip
    commit_resp_2 = await async_client.post(
        "/api/v1/bill-import/commit",
        headers=headers,
        json={
            "platform": preview["platform"],
            "items": [dict(item, is_duplicate=False) for item in preview["items"]],
            "auto_confirm": True,
            "use_llm": False,
        },
    )
    assert commit_resp_2.status_code == 200
    c2 = commit_resp_2.json()
    assert c2["imported_confirmed_count"] == 0
    assert c2["skipped_duplicate_count"] == 2
    assert c2["total_imported_cents"] == 0
