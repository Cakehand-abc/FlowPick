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
    # Valid income retained: 客户A(收入500.00 = 50000 cents)
    assert data["income_count"] == 1
    assert data["total_income_cents"] == 50000
    # Neutral skipped: 信用卡还款(/) = 1
    assert data["skipped_neutral_count"] == 1
    assert data["skipped_income_count"] == 1
    # Refund/return: WX1002, WX1002_R, WX1003_R, WX1003, WX1007 = 5
    assert data["skipped_refund_count"] == 5

    by_ext = {i["external_id"]: i for i in data["items"]}
    assert by_ext["wechat:WX1001"]["type"] == "expense"
    assert by_ext["wechat:WX1001"]["amount_cents"] == 1850
    assert by_ext["wechat:WX1004"]["amount_cents"] == 8000
    assert by_ext["wechat:WX1004"]["partial_refund_cents"] == 2000
    assert by_ext["wechat:WX1004"]["card_last4"] == "8848"
    assert by_ext["wechat:WX1005"]["type"] == "income"
    assert by_ext["wechat:WX1005"]["amount_cents"] == 50000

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
    # Kept expenses: ALI2001(400), ALI2003(9000), ALI2004(2500); kept income: ALI2005(66600)
    assert da["expense_count"] == 3
    assert da["total_expense_cents"] == 11900
    assert da["income_count"] == 1
    assert da["total_income_cents"] == 66600
    assert da["skipped_neutral_count"] == 0
    assert da["skipped_income_count"] == 0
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
    cat_inc = Category(user_id=user.id, type="income", name="其他收入", icon="other-income")
    db_session.add_all([ledger, acc_wc, acc_cmb, cat_coffee, cat_other, cat_inc])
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
    # WX1001 flagged as duplicate; WX1004(8000 exp) and WX1005(50000 inc) retained
    assert preview["skipped_duplicate_count"] == 1
    assert preview["expense_count"] == 1
    assert preview["income_count"] == 1
    assert preview["total_expense_cents"] == 8000
    assert preview["total_income_cents"] == 50000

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
            "include_income": True,
        },
    )
    assert commit_resp.status_code == 200
    c1 = commit_resp.json()
    assert c1["imported_confirmed_count"] == 2
    assert c1["imported_pending_count"] == 0
    assert c1["skipped_duplicate_count"] == 1
    assert c1["total_imported_cents"] == 8000
    assert c1["total_imported_income_cents"] == 50000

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
            "include_income": True,
        },
    )
    assert commit_resp_2.status_code == 200
    c2 = commit_resp_2.json()
    assert c2["imported_confirmed_count"] == 0
    assert c2["skipped_duplicate_count"] == 3
    assert c2["total_imported_cents"] == 0
    assert c2["total_imported_income_cents"] == 0


@pytest.mark.asyncio
async def test_reimbursement_suggestions_offset_and_ai_copilot(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    user = User(
        username=f"reimb_user_{uuid.uuid4().hex[:8]}",
        password_hash="hashed",
        display_name="Reimb User",
    )
    db_session.add(user)
    await db_session.flush()

    ledger = Ledger(owner_id=user.id, name="日常账本", is_default=True)
    acc_ali = Account(user_id=user.id, name="支付宝", type="alipay", balance_cents=10000)
    acc_wc = Account(user_id=user.id, name="微信零钱", type="wechat", balance_cents=20000)
    cat_exp = Category(user_id=user.id, type="expense", name="餐饮", icon="food")
    cat_inc = Category(user_id=user.id, type="income", name="其他收入", icon="other-income")
    cat_salary = Category(user_id=user.id, type="income", name="工资", icon="salary")
    db_session.add_all([ledger, acc_ali, acc_wc, cat_exp, cat_inc, cat_salary])
    await db_session.flush()

    # 1. Cross-platform equal reimbursement: Alipay -10.00 Aliyun, WeChat +10.00 friend 2 days later
    # Simulate post-transaction balances: Alipay 9000 (-1000), WeChat 21000 (+1000)
    acc_ali.balance_cents = 9000
    acc_wc.balance_cents = 21000
    exp_aliyun = Transaction(
        client_tx_id=uuid.uuid4(),
        ledger_id=ledger.id,
        user_id=user.id,
        account_id=acc_ali.id,
        category_id=cat_exp.id,
        type="expense",
        amount_cents=1000,
        occurred_at=datetime(2026, 12, 2, 10, 0, 0, tzinfo=SHANGHAI_TZ),
        note="阿里云服务器",
    )
    inc_friend = Transaction(
        client_tx_id=uuid.uuid4(),
        ledger_id=ledger.id,
        user_id=user.id,
        account_id=acc_wc.id,
        category_id=cat_inc.id,
        type="income",
        amount_cents=1000,
        occurred_at=datetime(2026, 12, 4, 15, 0, 0, tzinfo=SHANGHAI_TZ),
        note="张三转账报销",
    )
    # 2. Partial AA case: Dinner 100.00, Friend AA 50.00
    exp_dinner = Transaction(
        client_tx_id=uuid.uuid4(),
        ledger_id=ledger.id,
        user_id=user.id,
        account_id=acc_wc.id,
        category_id=cat_exp.id,
        type="expense",
        amount_cents=10000,
        occurred_at=datetime(2026, 12, 3, 19, 0, 0, tzinfo=SHANGHAI_TZ),
        note="团队聚餐",
    )
    inc_aa = Transaction(
        client_tx_id=uuid.uuid4(),
        ledger_id=ledger.id,
        user_id=user.id,
        account_id=acc_wc.id,
        category_id=cat_inc.id,
        type="income",
        amount_cents=5000,
        occurred_at=datetime(2026, 12, 4, 11, 0, 0, tzinfo=SHANGHAI_TZ),
        note="李四AA餐费",
    )
    # Salary income with same amount as dinner shouldn't trigger suggestion
    inc_salary = Transaction(
        client_tx_id=uuid.uuid4(),
        ledger_id=ledger.id,
        user_id=user.id,
        account_id=acc_wc.id,
        category_id=cat_salary.id,
        type="income",
        amount_cents=10000,
        occurred_at=datetime(2026, 12, 3, 12, 0, 0, tzinfo=SHANGHAI_TZ),
        note="工资",
    )
    db_session.add_all([exp_aliyun, inc_friend, exp_dinner, inc_aa, inc_salary])
    await db_session.commit()

    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}

    sugg_resp = await async_client.get(
        "/api/v1/transactions/reimbursement-suggestions?year_month=2026-12",
        headers=headers,
    )
    assert sugg_resp.status_code == 200
    suggestions = sugg_resp.json()["items"]
    assert len(suggestions) == 1
    assert suggestions[0]["expense_tx"]["id"] == exp_aliyun.id
    assert suggestions[0]["income_tx"]["id"] == inc_friend.id
    assert suggestions[0]["offset_amount_cents"] == 1000
    assert suggestions[0]["days_apart"] == 2

    # Full offset of the ¥10 pair
    off1 = await async_client.post(
        "/api/v1/transactions/offset-reimbursement",
        headers=headers,
        json={"expense_tx_id": exp_aliyun.id, "income_tx_id": inc_friend.id},
    )
    assert off1.status_code == 200
    d1 = off1.json()
    assert d1["offset_amount_cents"] == 1000
    assert d1["expense_action"] == "deleted"
    assert d1["income_action"] == "deleted"

    # Partial AA offset via AI Copilot execution endpoint
    off_ai = await async_client.post(
        "/api/v1/ai-actions/execute",
        headers=headers,
        json={
            "actions": [
                {
                    "action_type": "offset_reimbursement",
                    "summary": "用李四AA转账50元抵消团队聚餐100元",
                    "risk_level": "normal",
                    "params": {
                        "expense_tx_id": exp_dinner.id,
                        "income_tx_id": inc_aa.id,
                    },
                }
            ]
        },
    )
    assert off_ai.status_code == 200
    ai_res = off_ai.json()
    assert ai_res["executed_count"] == 1
    assert ai_res["results"][0]["ok"] is True

    await db_session.refresh(exp_dinner)
    await db_session.refresh(inc_aa)
    assert exp_dinner.is_deleted is False
    assert exp_dinner.amount_cents == 5000
    assert "已抵消报销 ¥50.00" in exp_dinner.note
    assert inc_aa.is_deleted is True

    # Suggestions should now be empty
    sugg_after = await async_client.get(
        "/api/v1/transactions/reimbursement-suggestions?year_month=2026-12",
        headers=headers,
    )
    assert sugg_after.status_code == 200
    assert sugg_after.json()["items"] == []


@pytest.mark.asyncio
async def test_bill_import_auto_creates_concrete_category_via_llm(
    async_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    user = User(
        username=f"bill_autocat_{uuid.uuid4().hex[:8]}",
        password_hash="hashed",
        display_name="AutoCat User",
    )
    db_session.add(user)
    await db_session.flush()
    ledger = Ledger(owner_id=user.id, name="日常账本", is_default=True)
    acc = Account(user_id=user.id, name="支付宝", type="alipay", balance_cents=10000)
    cat_other = Category(user_id=user.id, type="expense", name="其他支出", icon="other-expense")
    db_session.add_all([ledger, acc, cat_other])
    await db_session.commit()

    class _FakeLlmResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "function": {
                                        "arguments": json.dumps(
                                            {
                                                "results": [
                                                    {
                                                        "index": 0,
                                                        "create_new": True,
                                                        "category_name": "云服务",
                                                        "icon_key": "telecom",
                                                        "confidence": 0.92,
                                                    }
                                                ]
                                            },
                                            ensure_ascii=False,
                                        )
                                    }
                                }
                            ]
                        }
                    }
                ]
            }

    orig_post = bill_import_service.httpx.AsyncClient.post

    async def _fake_post(self, url: str, **kwargs):
        if "example.com" in str(url):
            return _FakeLlmResp()
        return await orig_post(self, url, **kwargs)

    monkeypatch.setattr(bill_import_service.settings, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(
        bill_import_service.settings, "LLM_API_BASE_URL", "https://example.com/v1"
    )
    monkeypatch.setattr(bill_import_service.settings, "LLM_MODEL", "deepseek-v4.1-flash")
    monkeypatch.setattr(bill_import_service.httpx.AsyncClient, "post", _fake_post)

    csv_body = "\n".join(
        [
            "支付宝交易流水明细",
            (
                "交易时间,交易分类,交易对方,对方账号,商品说明,收/支,"
                "金额,收/付款方式,交易状态,交易订单号,商家订单号,备注"
            ),
            (
                "2026-12-06 10:00:00,生活服务,阿里云计算有限公司,"
                "aliyun@alipay.com,ECS主机,支出,35.00,支付宝,交易成功,ALI_C1,/,"
            ),
            (
                "2026-12-06 11:00:00,生活服务,阿里云计算有限公司,"
                "aliyun@alipay.com,OSS存储,支出,12.00,支付宝,交易成功,ALI_C2,/,"
            ),
        ]
    )
    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}
    p_resp = await async_client.post(
        "/api/v1/bill-import/preview",
        headers=headers,
        files={"file": ("ali.csv", csv_body.encode("utf-8"), "text/csv")},
    )
    assert p_resp.status_code == 200
    preview = p_resp.json()
    assert preview["expense_count"] == 2

    c_resp = await async_client.post(
        "/api/v1/bill-import/commit",
        headers=headers,
        json={
            "platform": "alipay",
            "items": preview["items"],
            "auto_confirm": True,
            "use_llm": True,
            "include_income": True,
        },
    )
    assert c_resp.status_code == 200
    assert c_resp.json()["imported_confirmed_count"] == 2

    new_cats = (
        await db_session.scalars(
            select(Category).where(Category.user_id == user.id, Category.name == "云服务")
        )
    ).all()
    assert len(new_cats) == 1
    assert new_cats[0].icon == "telecom"

    tx_rows = (
        await db_session.scalars(select(Transaction).where(Transaction.user_id == user.id))
    ).all()
    assert len(tx_rows) == 2
    assert all(tx.category_id == new_cats[0].id for tx in tx_rows)

    # Verify merchant rule was persisted and future classification bypasses LLM
    from app.models.merchant_rule import MerchantCategoryRule
    from app.services.category_classifier import classify_transaction

    learned_rules = (
        await db_session.scalars(
            select(MerchantCategoryRule).where(
                MerchantCategoryRule.user_id == user.id,
                MerchantCategoryRule.pattern == "阿里云计算有限公司",
            )
        )
    ).all()
    assert len(learned_rules) == 1
    assert learned_rules[0].category_id == new_cats[0].id

    monkeypatch.setattr(bill_import_service.settings, "LLM_API_KEY", "")
    cls_again = await classify_transaction(
        db_session, user.id, "expense", "阿里云计算有限公司", "支付宝", "消费", 3500
    )
    assert cls_again.source == "user_rule"
    assert cls_again.category_id == new_cats[0].id


@pytest.mark.asyncio
async def test_ai_actions_transcribe_endpoint(
    async_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wave

    from app.services import ai_action_service

    user = User(
        username=f"asr_user_{uuid.uuid4().hex[:8]}",
        password_hash="hashed",
        display_name="ASR User",
    )
    db_session.add(user)
    await db_session.commit()

    class _FakeAsrResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"choices": [{"message": {"content": "微信在瑞幸咖啡花了十八块五"}}]}

    orig_post = ai_action_service.httpx.AsyncClient.post

    async def _fake_asr_post(self, url: str, **kwargs):
        if "example.com" in str(url):
            return _FakeAsrResp()
        return await orig_post(self, url, **kwargs)

    monkeypatch.setattr(ai_action_service.settings, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(
        ai_action_service.settings, "LLM_API_BASE_URL", "https://example.com/v1"
    )
    monkeypatch.setattr(ai_action_service.httpx.AsyncClient, "post", _fake_asr_post)

    wav_buf = io.BytesIO()
    with wave.open(wav_buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 1600)

    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}
    resp = await async_client.post(
        "/api/v1/ai-actions/transcribe",
        headers=headers,
        files={"file": ("voice.wav", wav_buf.getvalue(), "audio/wav")},
    )
    assert resp.status_code == 200
    assert resp.json()["text"] == "微信在瑞幸咖啡花了十八块五"


@pytest.mark.asyncio
async def test_bill_import_can_reimport_after_delete_and_clear(
    async_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = User(
        username=f"bill_reimport_{uuid.uuid4().hex[:8]}",
        password_hash="hashed",
        display_name="Reimport User",
    )
    db_session.add(user)
    await db_session.flush()

    ledger = Ledger(owner_id=user.id, name="日常账本", is_default=True)
    acc_wc = Account(user_id=user.id, name="微信零钱", type="wechat", balance_cents=0)
    cat_coffee = Category(user_id=user.id, type="expense", name="咖啡", icon="coffee")
    cat_other_exp = Category(user_id=user.id, type="expense", name="其他支出", icon="other-expense")
    cat_other_inc = Category(user_id=user.id, type="income", name="其他收入", icon="other-income")
    db_session.add_all([ledger, acc_wc, cat_coffee, cat_other_exp, cat_other_inc])
    await db_session.commit()

    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}
    monkeypatch.setattr(bill_import_service.settings, "LLM_API_KEY", "")

    # 1. Import WeChat bill initially
    p1 = (
        await async_client.post(
            "/api/v1/bill-import/preview",
            headers=headers,
            files={"file": ("wechat.csv", _WECHAT_CSV_SAMPLE.encode("utf-8-sig"), "text/csv")},
        )
    ).json()
    assert p1["expense_count"] == 2
    assert p1["income_count"] == 1
    c1 = (
        await async_client.post(
            "/api/v1/bill-import/commit",
            headers=headers,
            json={
                "platform": "wechat",
                "items": p1["items"],
                "auto_confirm": True,
                "use_llm": False,
                "include_income": True,
            },
        )
    ).json()
    assert c1["imported_confirmed_count"] == 3
    assert c1["total_imported_cents"] == 9850

    # 2. Simulate deleting all transactions WITHOUT clearing pending_transactions
    txs = (
        await db_session.scalars(select(Transaction).where(Transaction.user_id == user.id))
    ).all()
    for t in txs:
        await async_client.delete(f"/api/v1/transactions/{t.id}", headers=headers)

    # 3. Preview again -> deleted transactions should NOT be blocked as duplicates
    p2 = (
        await async_client.post(
            "/api/v1/bill-import/preview",
            headers=headers,
            files={"file": ("wechat.csv", _WECHAT_CSV_SAMPLE.encode("utf-8-sig"), "text/csv")},
        )
    ).json()
    assert p2["skipped_duplicate_count"] == 0
    assert p2["expense_count"] == 2
    assert p2["income_count"] == 1

    # 4. Re-commit -> all 3 transactions should become active (not blocked by deleted client_tx_id)
    c2 = (
        await async_client.post(
            "/api/v1/bill-import/commit",
            headers=headers,
            json={
                "platform": "wechat",
                "items": p2["items"],
                "auto_confirm": True,
                "use_llm": False,
                "include_income": True,
            },
        )
    ).json()
    assert c2["imported_confirmed_count"] == 3
    active_txs = (
        await db_session.scalars(
            select(Transaction).where(
                Transaction.user_id == user.id, Transaction.is_deleted.is_(False)
            )
        )
    ).all()
    assert len(active_txs) == 3
    await db_session.refresh(acc_wc)
    assert acc_wc.balance_cents == 50000 - 9850


@pytest.mark.asyncio
async def test_transfer_income_category_and_express_icon(
    async_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Transfer income defaults to 转账收款 and auto-created 快递 gets icon='express'."""
    import httpx

    from app.services.category_classifier import infer_icon_key_for_category
    from app.services.email_parser import suggest_category_name

    assert suggest_category_name("income", "章利 转账") == "转账收款"
    assert suggest_category_name("income", "余额宝收益") == "理财"
    assert infer_icon_key_for_category("快递", "category") == "express"
    assert infer_icon_key_for_category("云服务", "other-expense") == "cloud"

    user = User(username="transfer_icon_u", password_hash="hashed", display_name="TI")
    db_session.add(user)
    await db_session.flush()
    ledger = Ledger(owner_id=user.id, name="日常账本", currency="CNY", is_default=True)
    db_session.add(ledger)
    acc = Account(user_id=user.id, name="支付宝", type="alipay", balance_cents=0, sort_order=1)
    cat_transfer = Category(user_id=user.id, type="income", name="转账收款", icon="transfer")
    cat_exp = Category(user_id=user.id, type="expense", name="餐饮", icon="food")
    cat_other_inc = Category(user_id=user.id, type="income", name="其他收入", icon="other-income")
    cat_other_exp = Category(user_id=user.id, type="expense", name="其他支出", icon="other-expense")
    db_session.add_all([acc, cat_transfer, cat_exp, cat_other_inc, cat_other_exp])
    await db_session.commit()

    monkeypatch.setattr(bill_import_service.settings, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(bill_import_service.settings, "LLM_API_BASE_URL", "https://example.com/v1")
    monkeypatch.setattr(bill_import_service.settings, "LLM_MODEL", "deepseek-v4.1-flash")

    orig_post = httpx.AsyncClient.post

    class _FakeLlmResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "function": {
                                        "arguments": (
                                            '{"results":[{"index":0,"create_new":true,'
                                            '"category_name":"快递","icon_key":"category",'
                                            '"confidence":0.95}]}'
                                        )
                                    }
                                }
                            ]
                        }
                    }
                ]
            }

    async def _fake_post(self, url, *args, **kwargs):
        if "example.com" in str(url):
            return _FakeLlmResp()
        return await orig_post(self, url, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", _fake_post)

    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}
    c_resp = await async_client.post(
        "/api/v1/bill-import/commit",
        headers=headers,
        json={
            "platform": "alipay",
            "auto_confirm": True,
            "use_llm": True,
            "include_income": True,
            "items": [
                {
                    "external_id": "ali-trf-1",
                    "platform": "alipay",
                    "type": "income",
                    "amount_cents": 50000,
                    "occurred_at": "2026-12-04T10:00:00+08:00",
                    "merchant": "章利",
                    "goods": "转账",
                    "category_hint": "转账收款",
                    "note": "支付宝 · 章利 · 转账",
                    "is_duplicate": False,
                },
                {
                    "external_id": "ali-exp-1",
                    "platform": "alipay",
                    "type": "expense",
                    "amount_cents": 390,
                    "occurred_at": "2026-12-06T10:11:00+08:00",
                    "merchant": "杭州菜鸟供应链管理有限公司",
                    "goods": "菜鸟裹裹-寄件费",
                    "category_hint": "物流快递",
                    "note": "菜鸟裹裹-寄件费",
                    "is_duplicate": False,
                },
            ],
        },
    )
    assert c_resp.status_code == 200
    assert c_resp.json()["imported_confirmed_count"] == 2

    txs = (
        await db_session.scalars(
            select(Transaction)
            .where(Transaction.user_id == user.id, Transaction.is_deleted.is_(False))
            .order_by(Transaction.id.asc())
        )
    ).all()
    assert len(txs) == 2
    assert txs[0].category_id == cat_transfer.id
    express_cat = await db_session.scalar(
        select(Category).where(Category.user_id == user.id, Category.name == "快递")
    )
    assert express_cat is not None
    assert express_cat.icon == "express"
    assert txs[1].category_id == express_cat.id


@pytest.mark.asyncio
async def test_alipay_xhh_expense_included_and_transfer_to_balance_skipped(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """Alipay 小荷包 merchant spending is parsed as expense, while 转出到余额 is skipped."""
    user = User(username="xhh_u", password_hash="hashed", display_name="XHH")
    db_session.add(user)
    await db_session.flush()
    db_session.add(Ledger(owner_id=user.id, name="默认账本"))
    await db_session.commit()

    row1 = (
        "2026-12-06 21:54:49,账户存取,支付宝小荷包(胡吉涵的小荷包),/,"
        "支付宝小荷包-转出到余额,收入,0.80,账户余额,交易成功,ALI_XHH_OUT\t,/,"
    )
    row2 = (
        "2026-12-02 21:33:41,日用百货,七沃省钱超市大峰景店,/,"
        "1-大峰景店,不计收支,1.80,支付宝小荷包(胡吉涵的小荷包),交易成功,ALI_XHH_SPEND\t,/,"
    )
    csv_text = "\n".join(
        [
            "支付宝交易明细",
            "交易时间,交易分类,交易对方,对方账号,商品说明,收/支,金额,收/付款方式,交易状态,交易订单号,商家订单号,备注",
            row1,
            row2,
        ]
    )
    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}
    resp = await async_client.post(
        "/api/v1/bill-import/preview",
        headers=headers,
        files={"file": ("alipay.csv", csv_text.encode("gb18030"), "text/csv")},
        data={"use_llm": "false", "include_income": "true"},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["expense_count"] == 1
    assert data["income_count"] == 0
    assert data["skipped_neutral_count"] == 1
    assert len(data["items"]) == 1
    assert data["items"][0]["type"] == "expense"
    assert data["items"][0]["amount_cents"] == 180
    assert data["items"][0]["merchant"] == "七沃省钱超市大峰景店"
