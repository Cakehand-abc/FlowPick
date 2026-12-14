import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import create_access_token, hash_password
from app.models.ledger import Ledger
from app.models.user import User
from app.services import email_ingestor
from app.services.email_parser import parse_by_regex
from app.services.seed_service import bootstrap_owner_and_defaults


async def _auth_headers(async_client: AsyncClient, db_session: AsyncSession) -> dict[str, str]:
    await bootstrap_owner_and_defaults(db_session)
    resp = await async_client.post(
        "/api/v1/auth/login",
        json={"username": settings.OWNER_USERNAME, "password": settings.OWNER_PASSWORD},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_regex_parser_bank_templates() -> None:
    cmb = parse_by_regex(
        "招商银行信用卡交易提醒",
        "您尾号8848的信用卡于2026-11-10 12:30:00消费人民币38.50元，商户：瑞幸咖啡。",
    )
    assert cmb is not None
    assert cmb.type == "expense"
    assert cmb.amount_cents == 3850
    assert cmb.card_last4 == "8848"
    assert cmb.suggested_category_name == "咖啡"

    icbc = parse_by_regex(
        "工商银行借记卡入账通知",
        "您尾号1234账户于2026年11月15日 09:00工资存入RMB 12,500.00元。",
    )
    assert icbc is not None
    assert icbc.type == "income"
    assert icbc.amount_cents == 1250000
    assert icbc.card_last4 == "1234"
    assert icbc.suggested_category_name == "工资"


async def test_ingest_card_match_dedup_confirm_and_ignore(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _auth_headers(async_client, db_session)

    # Create bank card with last4 8848
    card_acc = (
        await async_client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"name": "招行卡", "type": "bank", "card_last4": "8848"},
        )
    ).json()

    # 1. Ingest android notification (without card_last4)
    r1 = await async_client.post(
        "/api/v1/pending/ingest",
        headers=headers,
        json={
            "source": "android_notify",
            "external_id": "notify-1",
            "raw_subject": "微信支付",
            "raw_text": "微信支付消费人民币28.50元，商户：楼下面馆",
            "occurred_at": "2026-11-10T12:30:00+08:00",
        },
    )
    assert r1.status_code == 201
    p1 = r1.json()
    assert p1["amount_cents"] == 2850
    assert p1["matched_account_id"] is None

    # 2. Ingest bank email within ±5 min with same amount & type -> merged into p1
    r2 = await async_client.post(
        "/api/v1/pending/ingest",
        headers=headers,
        json={
            "source": "email_imap",
            "external_id": "<msg-1@cmbchina.com>",
            "raw_subject": "招商银行动账提醒",
            "raw_text": "您尾号8848卡于2026-11-10 12:31:00消费RMB 28.50元",
        },
    )
    assert r2.status_code == 200
    p_merged = r2.json()
    assert p_merged["id"] == p1["id"]
    assert p_merged["card_last4"] == "8848"
    assert p_merged["matched_account_id"] == card_acc["id"]

    # 3. Confirm pending -> creates transaction, updates balance, prevents double confirm (409)
    c_resp = await async_client.post(
        f"/api/v1/pending/{p1['id']}/confirm",
        headers=headers,
        json={"account_id": card_acc["id"], "note": "午饭面馆"},
    )
    assert c_resp.status_code == 200
    assert c_resp.json()["amount_cents"] == 2850

    acc_after = (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"]
    assert next(a for a in acc_after if a["id"] == card_acc["id"])["balance_cents"] == -2850

    c_dup = await async_client.post(
        f"/api/v1/pending/{p1['id']}/confirm",
        headers=headers,
        json={"account_id": card_acc["id"]},
    )
    assert c_dup.status_code == 409

    # 4. Ingest another and ignore it
    r3 = await async_client.post(
        "/api/v1/pending/ingest",
        headers=headers,
        json={
            "source": "manual_import",
            "raw_subject": "推广返现",
            "raw_text": "消费人民币5.00元",
            "occurred_at": "2026-11-11T10:00:00+08:00",
        },
    )
    assert r3.status_code == 201
    p3_id = r3.json()["id"]

    ig_resp = await async_client.post(f"/api/v1/pending/{p3_id}/ignore", headers=headers)
    assert ig_resp.status_code == 204
    assert (await async_client.get("/api/v1/pending", headers=headers)).json()["pending_count"] == 0


async def test_mock_imap_sync_and_cross_user_isolation(
    async_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers1 = await _auth_headers(async_client, db_session)

    monkeypatch.setattr(settings, "IMAP_ENABLED", True)
    monkeypatch.setattr(settings, "IMAP_HOST", "imap.example.com")

    def _fake_fetch(last_uid: int, uid_validity: int | None):
        return (
            105,
            999,
            [
                {
                    "external_id": "<imap-105@cmbchina.com>",
                    "subject": "招行消费提醒",
                    "body": "您尾号6666消费人民币66.00元，商户：滴滴出行",
                    "occurred_at": None,
                }
            ],
        )

    monkeypatch.setattr(email_ingestor, "_fetch_imap_messages_sync", _fake_fetch)

    trig = await async_client.post("/api/v1/email-sync/trigger", headers=headers1)
    assert trig.status_code == 200
    assert trig.json() == {"fetched": 1, "created": 1, "merged": 0, "skipped": 0}

    st = (await async_client.get("/api/v1/email-sync/status", headers=headers1)).json()
    assert st["last_uid"] == 105
    assert st["total_email_captured"] == 1

    # Cross-user isolation
    user2 = User(
        username="phase4a_other",
        password_hash=hash_password("other-pass-123"),
        display_name="Other",
        is_active=True,
    )
    db_session.add(user2)
    await db_session.flush()
    db_session.add(Ledger(owner_id=user2.id, name="Other", currency="CNY", is_default=True))
    await db_session.flush()
    headers2 = {"Authorization": f"Bearer {create_access_token(user2.id)}"}

    assert (
        await async_client.get("/api/v1/pending", headers=headers2)
    ).json()["pending_count"] == 0
    pending_id = (
        await async_client.get("/api/v1/pending", headers=headers1)
    ).json()["items"][0]["id"]
    assert (
        await async_client.post(f"/api/v1/pending/{pending_id}/ignore", headers=headers2)
    ).status_code == 404
    assert uuid.UUID(
        str(uuid.uuid5(uuid.NAMESPACE_URL, f"flowpick:pending:{pending_id}"))
    )

    # Non-owner cannot access /email-sync/* (403)
    assert (
        await async_client.get("/api/v1/email-sync/status", headers=headers2)
    ).status_code == 403
    assert (
        await async_client.post("/api/v1/email-sync/trigger", headers=headers2)
    ).status_code == 403


def test_parser_negative_amount_refund_and_html_cleanup() -> None:
    neg = parse_by_regex("消费提醒", "您尾号8848消费RMB-38.50元，商户：瑞幸咖啡")
    assert neg is not None
    assert neg.type == "expense"
    assert neg.amount_cents == 3850

    refund = parse_by_regex("退款通知", "微信快捷支付退款人民币28.00元")
    assert refund is not None
    assert refund.type == "income"
    assert refund.amount_cents == 2800

    cleaned = email_ingestor._clean_html("<style>body{color:red}</style>&yen;&nbsp;55.20")
    html_parsed = parse_by_regex("银行提醒", cleaned)
    assert html_parsed is not None
    assert html_parsed.amount_cents == 5520


async def test_phase4a_edge_cases_idempotency_422_and_empty_imap(
    async_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = await _auth_headers(async_client, db_session)
    acc = (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"][0]
    exp_cat = next(
        c
        for c in (await async_client.get("/api/v1/categories", headers=headers)).json()
        if c["type"] == "expense"
    )

    # 1. Duplicate external_id idempotent replay -> 200 and count unchanged
    p1 = await async_client.post(
        "/api/v1/pending/ingest",
        headers=headers,
        json={
            "source": "email_imap",
            "external_id": "dup-ext-1",
            "raw_subject": "消费",
            "raw_text": "消费人民币19.90元",
            "occurred_at": "2026-11-10T10:00:00+08:00",
        },
    )
    assert p1.status_code == 201
    p1_dup = await async_client.post(
        "/api/v1/pending/ingest",
        headers=headers,
        json={
            "source": "email_imap",
            "external_id": "dup-ext-1",
            "raw_subject": "消费",
            "raw_text": "消费人民币19.90元",
            "occurred_at": "2026-11-10T10:00:00+08:00",
        },
    )
    assert p1_dup.status_code == 200
    assert (await async_client.get("/api/v1/pending", headers=headers)).json()["pending_count"] == 1

    # 2. Dedup against existing confirmed Transaction within ±5 min
    await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "expense",
            "amount_cents": 4500,
            "account_id": acc["id"],
            "category_id": exp_cat["id"],
            "occurred_at": "2026-11-12T10:00:00+08:00",
        },
    )
    merged_with_tx = await async_client.post(
        "/api/v1/pending/ingest",
        headers=headers,
        json={
            "source": "email_imap",
            "external_id": "match-tx-1",
            "raw_subject": "消费",
            "raw_text": "消费人民币45.00元",
            "occurred_at": "2026-11-12T10:02:00+08:00",
        },
    )
    assert merged_with_tx.status_code == 200
    assert merged_with_tx.json()["status"] == "merged"
    assert (await async_client.get("/api/v1/pending", headers=headers)).json()["pending_count"] == 1

    # 3. Invalid ingest (no amount) -> 422; invalid status -> 422
    assert (
        await async_client.post(
            "/api/v1/pending/ingest",
            headers=headers,
            json={"source": "manual_import", "raw_subject": "hi", "raw_text": "no amount here"},
        )
    ).status_code == 422
    assert (
        await async_client.get("/api/v1/pending", headers=headers, params={"status": "foo"})
    ).status_code == 422

    # 4. Confirm transfer missing target_account_id -> 422 (not 500)
    assert (
        await async_client.post(
            f"/api/v1/pending/{p1.json()['id']}/confirm",
            headers=headers,
            json={"account_id": acc["id"], "type": "transfer"},
        )
    ).status_code == 422

    # 5. IMAP batch with empty body does not abort subsequent valid email
    monkeypatch.setattr(settings, "IMAP_ENABLED", True)
    monkeypatch.setattr(settings, "IMAP_HOST", "imap.example.com")
    monkeypatch.setattr(
        email_ingestor,
        "_fetch_imap_messages_sync",
        lambda _uid, _uv: (
            202,
            1000,
            [
                {"external_id": "empty-1", "subject": "", "body": "", "occurred_at": None},
                {
                    "external_id": "valid-2",
                    "subject": "消费提醒",
                    "body": "消费人民币12.00元",
                    "occurred_at": None,
                },
            ],
        ),
    )
    trig = await async_client.post("/api/v1/email-sync/trigger", headers=headers)
    assert trig.status_code == 200
    assert trig.json() == {"fetched": 2, "created": 1, "merged": 0, "skipped": 1}


@pytest.mark.asyncio
async def test_accessibility_receipt_llm_first_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Accessibility receipts prefer LLM extraction, honor rejection, and fall back to regex."""
    import json as py_json

    from app.services import email_parser

    captured: list[dict] = []

    class _FakeResp:
        def __init__(self, content_dict: dict) -> None:
            self._content = py_json.dumps(content_dict)

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"choices": [{"message": {"content": self._content}}]}

    next_payload = {
        "is_payment_receipt": True,
        "type": "expense",
        "amount_cents": 1590,
        "merchant": "瑞幸咖啡",
        "card_last4": "0453",
    }

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> None:
            return None

        async def post(self, _url: str, *, json: dict, **_kwargs):
            captured.append(json)
            return _FakeResp(next_payload)

    monkeypatch.setattr(settings, "LLM_API_BASE_URL", "https://example.com/v1")
    monkeypatch.setattr(settings, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(settings, "LLM_MODEL", "deepseek-v4.1-flash")
    monkeypatch.setattr(email_parser.httpx, "AsyncClient", _FakeClient)

    # 1. LLM-first extracts real merchant, discounted paid amount, and card last4
    parsed = await email_parser.parse_candidate(
        "微信支付成功页",
        (
            "已支付 15.90 元\n支付成功\n原价 ¥29.00\n实付 ¥15.90\n"
            "收款方 瑞幸咖啡\n招商银行储蓄卡(0453)"
        ),
        prefer_llm=True,
    )
    assert parsed is not None
    assert parsed.amount_cents == 1590
    assert parsed.merchant == "瑞幸咖啡"
    assert parsed.card_last4 == "0453"
    assert len(captured) == 1

    # 2. LLM explicit non-receipt stops regex fallback from booking false positives
    next_payload = {"is_payment_receipt": False}
    rejected = await email_parser.parse_candidate(
        "微信支付成功页",
        "已支付 15.90 元\n余额明细",
        prefer_llm=True,
    )
    assert rejected is None

    # 3. Offline / no LLM config falls back cleanly to regex
    monkeypatch.setattr(settings, "LLM_API_KEY", "")
    fallback = await email_parser.parse_candidate(
        "微信支付成功页",
        "已支付 15.90 元\n支付成功\n￥15.90",
        prefer_llm=True,
    )
    assert fallback is not None
    assert fallback.amount_cents == 1590


@pytest.mark.asyncio
async def test_android_alipay_refund_auto_confirms_to_alipay(
    async_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Alipay notification without '支付宝' in body still routes to 支付宝 via externalId."""
    monkeypatch.setattr(settings, "AUTO_CONFIRM_PENDING_ENABLED", True)
    monkeypatch.setattr(settings, "AUTO_CONFIRM_MIN_CONFIDENCE", 0)
    monkeypatch.setattr(settings, "LLM_API_KEY", "")
    headers = await _auth_headers(async_client, db_session)

    resp = await async_client.post(
        "/api/v1/pending/ingest",
        headers=headers,
        json={
            "source": "android_notify",
            "external_id": "android:com.eg.android.AlipayGphone:1796567600:1234",
            "raw_subject": "退款提醒",
            "raw_text": "你收到一笔32.74元退款，点此查看账单详情!",
            "occurred_at": "2026-12-06T22:34:00+08:00",
        },
    )
    assert resp.status_code == 201
    p = resp.json()
    assert p["status"] == "confirmed"
    assert p["type"] == "income"
    assert p["amount_cents"] == 3274
    tx_resp = await async_client.get(
        f"/api/v1/transactions/{p['confirmed_tx_id']}",
        headers=headers,
    )
    assert tx_resp.status_code == 200
    assert tx_resp.json()["account_name"] == "支付宝"
    assert tx_resp.json()["category_name"] == "其他收入"


@pytest.mark.asyncio
async def test_self_transfer_bonus_income_and_reimbursed_cross_channel_dedup(
    async_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Owner self-transfers & 小荷包 return None; CMB bonuses parse as income; offset merges."""
    from datetime import datetime

    from sqlalchemy import select

    from app.core.constants import SHANGHAI_TZ
    from app.models.account import Account
    from app.models.pending_transaction import PendingTransaction
    from app.services import email_parser

    monkeypatch.setattr(settings, "OWNER_REAL_NAME", "胡吉涵")
    monkeypatch.setattr(settings, "LLM_API_KEY", "")

    # 1. Self-transfers & internal pockets are ignored
    assert (
        await email_parser.parse_candidate(
            "一卡通账户变动通知",
            "您账户0453于12月04日15:53实时转至他行人民币100.00，余额0.00，收款人胡吉涵",
        )
        is None
    )
    assert (
        await email_parser.parse_candidate(
            "一卡通账户变动通知",
            "您账户0453于12月03日他行实时转入人民币134.85，余额134.85，付方胡吉涵",
        )
        is None
    )
    assert (
        await email_parser.parse_candidate(
            "小荷包「胡吉涵的小荷...」资金变动",
            "**涵转出了0.80元，点击查看详情>",
        )
        is None
    )

    # 2. CMB encouragement bonus & red-packet cashout parse as income -> 奖金
    p_bonus = await email_parser.parse_candidate(
        "一卡通账户变动通知",
        "招商银行支付鼓励金已于12月03日11:37成功入账至您的招商银行储蓄卡1802，人民币0.28元",
    )
    assert p_bonus is not None
    assert p_bonus.type == "income"
    assert p_bonus.amount_cents == 28
    assert p_bonus.suggested_category_name == "奖金"

    p_rp = await email_parser.parse_candidate(
        "一卡通账户变动通知",
        "您的账户0453已于12月01日08:51完成活动现金红包提现，人民币0.24元，余额0.24元。",
    )
    assert p_rp is not None
    assert p_rp.type == "income"
    assert p_rp.amount_cents == 24
    assert p_rp.suggested_category_name == "奖金"

    p_qp = await email_parser.parse_candidate(
        "一卡通账户变动通知",
        "您账户0453于12月02日19:51在支付宝-阿里云计算有限公司快捷支付10.00元，余额0.00",
    )
    assert p_qp is not None
    assert p_qp.merchant == "阿里云计算有限公司"

    # 3. Cross-channel dedup against confirmed PendingTransaction even if TX was deleted/offset
    headers = await _auth_headers(async_client, db_session)
    owner = await db_session.scalar(
        select(User).where(User.username == settings.OWNER_USERNAME)
    )
    acc = await db_session.scalar(
        select(Account).where(Account.user_id == owner.id, Account.type == "alipay")
    )
    ledger = await db_session.scalar(select(Ledger).where(Ledger.owner_id == owner.id))
    assert owner is not None and acc is not None and ledger is not None

    db_session.add(
        PendingTransaction(
            user_id=owner.id,
            ledger_id=ledger.id,
            source="manual_import",
            external_id="import-ali-10",
            fingerprint="fp-import-ali-10",
            status="confirmed",
            type="expense",
            amount_cents=1000,
            occurred_at=datetime(2026, 12, 2, 19, 50, 41, tzinfo=SHANGHAI_TZ),
            matched_account_id=acc.id,
            merchant="阿里云",
            raw_subject="alipay历史账单导入",
            raw_excerpt="阿里云",
            confirmed_tx_id=None,
            classification_source="user_rule",
            classification_confidence=10000,
            classification_reason="已导入并报销核销",
        )
    )
    await db_session.commit()

    email_dup = await async_client.post(
        "/api/v1/pending/ingest",
        headers=headers,
        json={
            "source": "email_imap",
            "external_id": "<cmb-ali-dup-10@cmb>",
            "raw_subject": "一卡通账户变动通知",
            "raw_text": "您账户0453于12月02日19:51在支付宝-阿里云计算有限公司快捷支付10.00元",
            "occurred_at": "2026-12-02T19:51:00+08:00",
        },
    )
    assert email_dup.status_code == 200
    # Should stay auto-merged against the confirmed import rather than adding a new pending row
    pend_list = (await async_client.get("/api/v1/pending?status=pending", headers=headers)).json()
    assert pend_list["pending_count"] == 0


async def test_internal_transfer_cmb_treasures_and_ccb_a11y(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CMB three-treasures two-way transfers and CCB self-transfer pages yield transfer anchors."""
    from app.services import email_parser

    monkeypatch.setattr(settings, "OWNER_REAL_NAME", "胡吉涵")
    monkeypatch.setattr(settings, "LLM_API_KEY", "")

    # 1. CMB three treasures (in / out / redeem / maturity) -> parse_candidate=None, signal=transfer
    treasure_samples = [
        (
            "一卡通账户变动通知",
            "您尾号0453的账户于12月07日发起朝朝宝转入，交易金额：人民币6.33元。",
        ),
        (
            "一卡通账户变动通知",
            "您尾号0453的账户于12月07日发起朝朝宝转出，交易金额：人民币500.00元。",
        ),
        ("一卡通账户变动通知", "您的账户0453朝朝宝快速赎回到账人民币200.00元。"),
        ("招商银行通知", "您尾号0453账户周周宝申购人民币1000.00元。"),
        ("招商银行通知", "您尾号0453账户周周宝赎回人民币1000.00元。"),
        ("招商银行通知", "您尾号0453账户多月宝申购人民币2000.00元。"),
        ("招商银行通知", "您尾号0453账户多月宝到期兑付人民币2015.40元。"),
    ]
    for subj, body in treasure_samples:
        assert await email_parser.parse_candidate(subj, body) is None
        sig = email_parser.extract_internal_transfer_signal(subj, body)
        assert sig is not None
        assert sig.type == "transfer"
        assert sig.amount_cents > 0

    # 2. CCB accessibility receipt matching owner name -> transfer anchor (6.33 -> 633 cents)
    ccb_self_text = (
        "转账成功 6.33 元\n"
        "完成\n转账成功\n预计10秒内到账，实际时间取决于收款银行。\n"
        "转账金额\n6.33元\n收款账户\n胡吉涵 6214***0453"
    )
    assert await email_parser.parse_candidate("建行转账成功页", ccb_self_text) is None
    sig_name = email_parser.extract_internal_transfer_signal("建行转账成功页", ccb_self_text)
    assert sig_name is not None
    assert sig_name.type == "transfer"
    assert sig_name.amount_cents == 633

    # 3. Even if OWNER_REAL_NAME is unset, matching owned_card_last4s still detects self transfer
    monkeypatch.setattr(settings, "OWNER_REAL_NAME", "")
    assert (
        await email_parser.parse_candidate(
            "建行转账成功页", ccb_self_text, owned_card_last4s={"0453", "2665"}
        )
        is None
    )
    sig_card = email_parser.extract_internal_transfer_signal(
        "建行转账成功页", ccb_self_text, owned_card_last4s={"0453", "2665"}
    )
    assert sig_card is not None
    assert sig_card.type == "transfer"
    assert sig_card.amount_cents == 633

    # 4. Transfer to someone else (neither owner name nor owned card) stays a normal expense
    monkeypatch.setattr(settings, "OWNER_REAL_NAME", "胡吉涵")
    ccb_other_text = (
        "转账成功 88.00 元\n转账成功\n转账金额\n88.00元\n收款账户\n张三 6222***9999"
    )
    assert (
        email_parser.extract_internal_transfer_signal(
            "建行转账成功页", ccb_other_text, owned_card_last4s={"0453", "2665"}
        )
        is None
    )
    parsed_other = await email_parser.parse_candidate(
        "建行转账成功页", ccb_other_text, owned_card_last4s={"0453", "2665"}
    )
    assert parsed_other is not None
    assert parsed_other.type == "expense"
    assert parsed_other.amount_cents == 8800


@pytest.mark.asyncio
async def test_treasury_auto_transfer_updates_balances_idempotently(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CMB 朝朝宝 transfer-in/out auto-books a transfer tx and updates balances idempotently."""
    from datetime import datetime

    from sqlalchemy import select

    from app.core.constants import SHANGHAI_TZ
    from app.models.account import Account
    from app.models.ledger import Ledger
    from app.models.transaction import Transaction
    from app.schemas.pending import PendingIngestRequest
    from app.services.pending_service import ingest_candidate

    monkeypatch.setattr(settings, "LLM_API_KEY", "")

    user = User(username="treasury_u", password_hash="hashed", display_name="TU")
    db_session.add(user)
    await db_session.flush()
    ledger = Ledger(owner_id=user.id, name="默认账本", is_default=True)
    db_session.add(ledger)
    bank = Account(
        user_id=user.id,
        name="储蓄卡",
        type="bank",
        card_last4="0453",
        balance_cents=10000,
    )
    zhao = Account(
        user_id=user.id,
        name="朝朝宝",
        type="other",
        balance_cents=248816,
    )
    db_session.add_all([bank, zhao])
    await db_session.commit()

    ts_in = datetime(2026, 12, 7, 16, 30, tzinfo=SHANGHAI_TZ)
    out_in, action_in = await ingest_candidate(
        db_session,
        user.id,
        PendingIngestRequest(
            source="email_imap",
            external_id="mail-zhao-in-1",
            raw_subject="一卡通账户变动通知",
            raw_text="您尾号0453的账户于12月07日发起朝朝宝转入，交易金额：人民币6.33元。",
            occurred_at=ts_in,
        ),
    )
    assert action_in == "skipped"
    assert out_in.status == "ignored"
    assert out_in.confirmed_tx_id is not None

    await db_session.refresh(bank)
    await db_session.refresh(zhao)
    assert bank.balance_cents == 10000 - 633
    assert zhao.balance_cents == 248816 + 633

    # Duplicate notification within +-5 min must NOT create another transfer
    out_dup, action_dup = await ingest_candidate(
        db_session,
        user.id,
        PendingIngestRequest(
            source="android_notify",
            external_id="a11y-zhao-in-dup",
            raw_subject="招商银行",
            raw_text="尾号0453 朝朝宝转入 6.33元",
            occurred_at=ts_in,
        ),
    )
    assert action_dup == "skipped"
    assert out_dup.confirmed_tx_id == out_in.confirmed_tx_id

    await db_session.refresh(bank)
    await db_session.refresh(zhao)
    assert bank.balance_cents == 10000 - 633
    assert zhao.balance_cents == 248816 + 633

    # Fast redeem out: 朝朝宝 -200, 储蓄卡 +200
    ts_out = datetime(2026, 12, 7, 17, 0, tzinfo=SHANGHAI_TZ)
    out_redeem, action_redeem = await ingest_candidate(
        db_session,
        user.id,
        PendingIngestRequest(
            source="email_imap",
            external_id="mail-zhao-out-1",
            raw_subject="一卡通账户变动通知",
            raw_text="您的账户0453朝朝宝快速赎回到账人民币2.00元。",
            occurred_at=ts_out,
        ),
    )
    assert action_redeem == "skipped"
    assert out_redeem.confirmed_tx_id is not None

    await db_session.refresh(bank)
    await db_session.refresh(zhao)
    assert bank.balance_cents == 10000 - 633 + 200
    assert zhao.balance_cents == 248816 + 633 - 200

    tx_count = (
        await db_session.scalars(
            select(Transaction).where(
                Transaction.user_id == user.id,
                Transaction.type == "transfer",
            )
        )
    ).all()
    assert len(tx_count) == 2


@pytest.mark.asyncio
async def test_merged_real_merchant_reclassifies_even_after_llm_generic(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Generic 交易提醒 classified by LLM must re-classify when real merchant merges in."""
    from datetime import datetime

    from app.core.constants import SHANGHAI_TZ
    from app.models.account import Account
    from app.models.category import Category
    from app.models.ledger import Ledger
    from app.schemas.pending import PendingIngestRequest
    from app.services import pending_service
    from app.services.category_classifier import ClassificationResult
    from app.services.email_parser import ParsedCandidate

    monkeypatch.setattr(settings, "AUTO_CONFIRM_PENDING_ENABLED", True)
    monkeypatch.setattr(settings, "AUTO_CONFIRM_MIN_CONFIDENCE", 8500)

    user = User(username="merge_reclass_u", password_hash="hashed", display_name="MR")
    db_session.add(user)
    await db_session.flush()
    ledger = Ledger(owner_id=user.id, name="默认账本", is_default=True)
    acc = Account(user_id=user.id, name="工行卡", type="bank", card_last4="2152", balance_cents=0)
    cat_other = Category(
        user_id=user.id, type="expense", name="其他支出", icon="other", sort_order=9
    )
    cat_food = Category(user_id=user.id, type="expense", name="餐饮", icon="food", sort_order=1)
    db_session.add_all([ledger, acc, cat_other, cat_food])
    await db_session.commit()

    async def _fake_classify(
        db,
        user_id: int,
        tx_type: str,
        merchant: str,
        raw_subject: str,
        raw_text: str,
        amount_cents: int,
    ) -> ClassificationResult:
        if "库迪" in merchant:
            return ClassificationResult(
                category_id=cat_food.id,
                source="llm",
                confidence=9200,
                reason="库迪咖啡属于餐饮消费",
            )
        return ClassificationResult(
            category_id=cat_other.id,
            source="llm",
            confidence=4000,
            reason="仅有交易提醒，归入其他支出",
        )

    monkeypatch.setattr(pending_service, "classify_transaction", _fake_classify)

    ts = datetime(2026, 12, 8, 9, 25, tzinfo=SHANGHAI_TZ)

    async def _fake_parse(raw_subject, raw_text, occurred_at=None, **_kwargs):
        if "付款成功" in raw_subject:
            return ParsedCandidate(
                type="expense",
                amount_cents=640,
                occurred_at=ts,
                card_last4="2152",
                merchant="库迪咖啡",
                suggested_category_name="餐饮",
            )
        return ParsedCandidate(
            type="expense",
            amount_cents=640,
            occurred_at=ts,
            card_last4=None,
            merchant="交易提醒",
            suggested_category_name="其他支出",
        )

    monkeypatch.setattr(pending_service, "parse_candidate", _fake_parse)
    first_out, first_act = await pending_service.ingest_candidate(
        db_session,
        user.id,
        PendingIngestRequest(
            source="android_notify",
            external_id="notify-generic-1",
            raw_subject="交易提醒",
            raw_text="你有一笔6.40元的支出，点击领取10个支付宝积分。",
            occurred_at=ts,
        ),
    )
    assert first_act == "created"
    assert first_out.status == "pending"
    assert first_out.suggested_category_id == cat_other.id

    merged_out, merged_act = await pending_service.ingest_candidate(
        db_session,
        user.id,
        PendingIngestRequest(
            source="android_notify",
            external_id="a11y:alipay:1:6.40",
            raw_subject="支付宝付款成功页",
            raw_text="收款方：库迪咖啡\n尾号2152工商银行储蓄卡\n金额：6.40元",
            occurred_at=ts,
        ),
    )
    assert merged_act == "merged"
    assert merged_out.merchant == "库迪咖啡"
    assert merged_out.suggested_category_id == cat_food.id
    assert merged_out.status == "confirmed"
    assert merged_out.confirmed_tx_id is not None
    assert merged_out.matched_account_id == acc.id


@pytest.mark.asyncio
async def test_rapid_multiple_same_amount_email_imap_not_collapsed(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three rapid email_imap 0.10 cashouts + 0.10 treasury transfers must all book separately."""
    from datetime import datetime, timedelta

    from sqlalchemy import select

    from app.core.constants import SHANGHAI_TZ
    from app.models.account import Account
    from app.models.category import Category
    from app.models.ledger import Ledger
    from app.models.transaction import Transaction
    from app.schemas.pending import PendingIngestRequest
    from app.services.pending_service import ingest_candidate

    monkeypatch.setattr(settings, "LLM_API_KEY", "")
    monkeypatch.setattr(settings, "AUTO_CONFIRM_PENDING_ENABLED", True)
    monkeypatch.setattr(settings, "AUTO_CONFIRM_MIN_CONFIDENCE", 8500)

    user = User(username="rapid_imap_u", password_hash="hashed", display_name="RI")
    db_session.add(user)
    await db_session.flush()
    ledger = Ledger(owner_id=user.id, name="默认账本", is_default=True)
    bank = Account(
        user_id=user.id, name="储蓄卡", type="bank", card_last4="0453", balance_cents=0
    )
    zhao = Account(user_id=user.id, name="朝朝宝", type="other", balance_cents=0)
    cat_bonus = Category(
        user_id=user.id, type="income", name="奖金", icon="bonus", sort_order=1
    )
    db_session.add_all([ledger, bank, zhao, cat_bonus])
    await db_session.commit()

    base = datetime(2026, 12, 9, 8, 54, tzinfo=SHANGHAI_TZ)
    for idx in range(3):
        t_in = base + timedelta(seconds=idx * 30)
        out_inc, act_inc = await ingest_candidate(
            db_session,
            user.id,
            PendingIngestRequest(
                source="email_imap",
                external_id=f"<cashout-{idx}@cmb>",
                raw_subject="一卡通账户变动通知",
                raw_text=(
                    "您的账户0453已于12月09日完成活动现金红包提现，人民币0.10元。"
                ),
                occurred_at=t_in,
            ),
        )
        assert act_inc == "created"
        assert out_inc.status == "confirmed"

        t_tr = t_in + timedelta(seconds=15)
        out_tr, act_tr = await ingest_candidate(
            db_session,
            user.id,
            PendingIngestRequest(
                source="email_imap",
                external_id=f"<zhao-{idx}@cmb>",
                raw_subject="一卡通账户变动通知",
                raw_text="您尾号0453的账户于12月09日发起朝朝宝转入，交易金额：人民币0.10元。",
                occurred_at=t_tr,
            ),
        )
        assert act_tr == "skipped"
        assert out_tr.confirmed_tx_id is not None

    # Cross-channel android_notify duplicate must still merge/dedup without double booking
    _, dup_act = await ingest_candidate(
        db_session,
        user.id,
        PendingIngestRequest(
            source="android_notify",
            external_id="notify-dup-010",
            raw_subject="招商银行",
            raw_text="您账户0453完成活动现金红包提现人民币0.10元",
            occurred_at=base + timedelta(seconds=10),
        ),
    )
    assert dup_act in ("merged", "skipped")

    await db_session.refresh(bank)
    await db_session.refresh(zhao)
    assert bank.balance_cents == 0
    assert zhao.balance_cents == 30

    incomes = (
        await db_session.scalars(
            select(Transaction).where(Transaction.user_id == user.id, Transaction.type == "income")
        )
    ).all()
    transfers = (
        await db_session.scalars(
            select(Transaction).where(
                Transaction.user_id == user.id, Transaction.type == "transfer"
            )
        )
    ).all()
    assert len(incomes) == 3
    assert len(transfers) == 3


@pytest.mark.asyncio
async def test_promo_push_notifications_excluded_from_parsing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Marketing promo notifications like 年终福利限时享！ must never parse as expenses."""
    from app.services import email_parser

    monkeypatch.setattr(settings, "LLM_API_KEY", "")
    subj = "年终福利限时享！"
    body = "至高抽100元微信立减金，缴费、看电影、日常消费都能省，速戳>>"
    assert await email_parser.parse_candidate(subj, body) is None
    assert email_parser.extract_internal_transfer_signal(subj, body) is None

    assert (
        await email_parser.parse_candidate(
            "支付宝卡包",
            "你有淘宝闪购无门槛14元红包今晚失效",
        )
        is None
    )
    assert (
        await email_parser.parse_candidate(
            "【1分钱解锁5折乘车】",
            "支付1分钱，领4张支付宝五折乘车券。",
        )
        is None
    )
    assert (
        await email_parser.parse_candidate(
            "【享连续30天支付宝随机立减】",
            "支付0.99元即可参与。",
        )
        is None
    )
    assert (
        await email_parser.parse_candidate(
            "支付宝购车权益专区",
            "本月上新，限量领至高2000元购车权益，领完即止",
        )
        is None
    )
    # bracket-titled push WITH account evidence must still parse
    real = await email_parser.parse_candidate(
        "【招商银行】",
        "您账户0453于12月11日08:17银联扣款人民币3.97元，余额0.00元",
    )
    assert real is not None and real.amount_cents == 397


def test_auto_confirm_threshold_is_looser_for_receipt_pages() -> None:
    from app.services.pending_service import auto_confirm_min_confidence

    base = settings.AUTO_CONFIRM_MIN_CONFIDENCE
    assert auto_confirm_min_confidence("a11y:wechat:1:2.50") == min(base, 6000)
    assert auto_confirm_min_confidence("vlm:wechat:250:x") == min(base, 6000)
    assert auto_confirm_min_confidence("android:com.hihonor.mms:1:2") == base
    assert auto_confirm_min_confidence(None) == base


@pytest.mark.asyncio
async def test_ingest_payment_screenshot_vlm_success_and_ignored(
    async_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Screenshot endpoint parses receipt via VLM into pending/tx and ignores non-receipts."""
    from app.models.account import Account
    from app.services import email_parser

    user = User(username="vlm_shot_u", password_hash="hashed", display_name="VLM")
    db_session.add(user)
    await db_session.flush()
    db_session.add(Ledger(owner_id=user.id, name="默认账本", is_default=True))
    db_session.add(Account(user_id=user.id, name="微信零钱", type="wechat", balance_cents=5000))
    await db_session.commit()

    async def _fake_vlm(image_base64: str, mime_type: str, source_app: str):
        if image_base64.startswith("NOT_RECEIPT"):
            return {"is_payment_receipt": False, "reject_reason": "普通聊天页面"}
        return {
            "is_payment_receipt": True,
            "type": "expense",
            "amount_yuan": 16.9,
            "merchant": "大米先生",
            "goods": "午餐",
            "payment_method": "微信零钱",
            "card_last4": None,
            "occurred_at": "2026-12-10 11:41:23",
        }

    monkeypatch.setattr(email_parser, "parse_payment_screenshot_by_vlm", _fake_vlm)
    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}

    r_ign = await async_client.post(
        "/api/v1/pending/ingest-screenshot",
        headers=headers,
        json={
            "source_app": "wechat",
            "image_base64": "NOT_RECEIPT_" + "A" * 40,
            "mime_type": "image/jpeg",
        },
    )
    assert r_ign.status_code == 200, r_ign.text
    assert r_ign.json()["status"] == "ignored"

    r_ok = await async_client.post(
        "/api/v1/pending/ingest-screenshot",
        headers=headers,
        json={
            "source_app": "wechat",
            "external_id": "vlm:test:1690",
            "image_base64": "RECEIPT_IMG_" + "A" * 40,
            "mime_type": "image/jpeg",
        },
    )
    assert r_ok.status_code == 200, r_ok.text
    body = r_ok.json()
    assert body["status"] == "created"
    assert body["item"]["amount_cents"] == 1690
    assert body["item"]["merchant"] == "大米先生"


@pytest.mark.asyncio
async def test_a11y_animation_discount_frame_refines_tx_and_blocks_touch_promo(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """碰一下红包 promo is filtered; 15.36+card frame 1s after 15.46 refines single tx."""
    from datetime import UTC, datetime

    from sqlalchemy import select

    from app.models.account import Account
    from app.models.category import Category
    from app.models.transaction import Transaction
    from app.schemas.pending import PendingIngestRequest
    from app.services import email_parser, pending_service
    from app.services.category_classifier import ClassificationResult
    from app.services.email_parser import ParsedCandidate

    monkeypatch.setattr(settings, "LLM_API_KEY", "")
    assert (
        await email_parser.parse_candidate(
            "最高6元碰一下红包",
            "周末到店碰一下支付立减，数量有限，赶快去抢～",
        )
        is None
    )

    user = User(username="anim_u", password_hash="hashed", display_name="Anim")
    db_session.add(user)
    await db_session.flush()
    db_session.add(Ledger(owner_id=user.id, name="默认账本", is_default=True))
    alipay = Account(user_id=user.id, name="支付宝", type="alipay", balance_cents=10_000)
    icbc = Account(
        user_id=user.id, name="工行卡", type="bank", card_last4="2152", balance_cents=10_000
    )
    dining = Category(user_id=user.id, name="餐饮", type="expense", icon="food")
    db_session.add_all([alipay, icbc, dining])
    await db_session.commit()

    monkeypatch.setattr(settings, "AUTO_CONFIRM_PENDING_ENABLED", True)
    t0 = datetime(2026, 12, 11, 3, 37, 20, tzinfo=UTC)
    t1 = datetime(2026, 12, 11, 3, 37, 21, tzinfo=UTC)

    async def _fake_parse(raw_subject: str, raw_text: str, occurred_at=None, **kwargs):
        if "15.36" in raw_text:
            return ParsedCandidate(
                type="expense",
                amount_cents=1536,
                occurred_at=t1,
                card_last4="2152",
                merchant="大米先生",
                suggested_category_name="餐饮",
            )
        return ParsedCandidate(
            type="expense",
            amount_cents=1546,
            occurred_at=t0,
            card_last4=None,
            merchant="大米先生",
            suggested_category_name="餐饮",
        )

    monkeypatch.setattr(pending_service, "parse_candidate", _fake_parse)

    async def _fake_classify(db, user_id, tx_type, merchant, raw_subject, raw_text, amount_cents):
        return ClassificationResult(
            category_id=dining.id,
            source="llm",
            confidence=9500,
            reason="大米先生属于餐饮消费",
        )

    monkeypatch.setattr(pending_service, "classify_transaction", _fake_classify)

    p1, a1 = await pending_service.ingest_candidate(
        db_session,
        user.id,
        PendingIngestRequest(
            source="android_notify",
            external_id="a11y:alipay:1:15.46",
            raw_subject="支付宝付款成功页",
            raw_text="已支付 15.46 元\n支付成功\n大米先生\n￥15.46\n完成",
            occurred_at=t0,
        ),
    )
    assert a1 == "created"
    assert p1.status == "confirmed"

    p2, a2 = await pending_service.ingest_candidate(
        db_session,
        user.id,
        PendingIngestRequest(
            source="android_notify",
            external_id="a11y:alipay:1:15.36",
            raw_subject="支付宝付款成功页",
            raw_text=(
                "已支付 15.36 元\n支付成功\n￥15.36\n大米先生\n"
                "￥15.46\n到店支付红包\n-￥0.10\n付款方式\n工商银行信用卡(2152)"
            ),
            occurred_at=t1,
        ),
    )
    assert a2 == "merged"
    assert p2.amount_cents == 1536

    txs = (
        await db_session.scalars(
            select(Transaction).where(
                Transaction.user_id == user.id,
                Transaction.is_deleted.is_(False),
            )
        )
    ).all()
    assert len(txs) == 1
    assert txs[0].amount_cents == 1536
    assert txs[0].account_id == icbc.id
    await db_session.refresh(alipay)
    await db_session.refresh(icbc)
    assert alipay.balance_cents == 10_000
    assert icbc.balance_cents == 10_000 - 1536


@pytest.mark.asyncio
async def test_self_transfers_fx_and_wechat_cashout_filtered_but_redpacket_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Self-transfers, FX conversion, and WeChat cashout are excluded; redpacket cashout stays."""
    from app.services import email_parser

    monkeypatch.setattr(settings, "LLM_API_KEY", "")
    monkeypatch.setattr(settings, "OWNER_REAL_NAME", "胡吉涵")

    # 1. WeChat zero-change withdrawal to own bank card
    s1_subj, s1_txt = (
        "一卡通账户变动通知",
        "您账户1802于12月11日14:24收款13.82元，余额13.94，备注：财付通-胡吉涵-微信零钱提现",
    )
    assert await email_parser.parse_candidate(s1_subj, s1_txt) is None
    assert email_parser.extract_internal_transfer_signal(s1_subj, s1_txt) is not None

    # 2. Personal FX conversion
    assert (
        await email_parser.parse_candidate(
            "银行短信提醒",
            "您尾号5416信用卡12月11日14:37手机银行支出(个人结汇)0.43美元。【工商银行】",
        )
        is None
    )

    # 3. Other-bank incoming transfer with 对方户名 & 对方账户尾号
    s3_subj, s3_txt = (
        "工商银行",
        "您尾号5416信用卡12月11日14:39收入(他行汇入)590.45元，对方户名：胡吉涵，对方账户尾号：0453。",
    )
    assert await email_parser.parse_candidate(s3_subj, s3_txt, owned_card_last4s={"0453"}) is None
    assert (
        email_parser.extract_internal_transfer_signal(
            s3_subj, s3_txt, owned_card_last4s={"0453"}
        )
        is not None
    )

    # 4. Same-bank incoming transfer (本行转入)
    s4_subj, s4_txt = (
        "一卡通账户变动通知",
        "您账户0453于12月11日收到本行转入人民币40.00，余额40.00，付方胡吉涵（3752），备注：转账",
    )
    assert await email_parser.parse_candidate(s4_subj, s4_txt) is None
    assert email_parser.extract_internal_transfer_signal(s4_subj, s4_txt) is not None

    # 5. Activity redpacket cashout still counts as income
    rp = await email_parser.parse_candidate(
        "一卡通账户变动通知",
        "您账户0453于12月09日收款0.10元，备注：活动现金红包提现",
    )
    assert rp is not None
    assert rp.type == "income"
    assert rp.amount_cents == 10


@pytest.mark.asyncio
async def test_fund_purchase_internal_exclusion_and_cash_dividend_income(
    async_client: AsyncClient,
    db_session,
) -> None:
    """南方现金通视作内部理财划转；现金分红解析为收入并自动新建投资分红分类。"""
    from app.models.account import Account
    from app.services import email_parser

    # 1. Fund sweep SMS matches 储蓄卡0453 & excludes as internal fund purchase
    s_subj = "银行短信提醒"
    s_txt = (
        "【招商银行】您的招商银行储蓄卡0453于12月14日08:53，"
        "在南方基金-南方现金通货币E一网通支付人民币10.00元。"
    )
    assert await email_parser.parse_candidate(s_subj, s_txt) is None
    sig = email_parser.extract_internal_transfer_signal(s_subj, s_txt)
    assert sig is not None
    assert sig.card_last4 == "0453"
    assert sig.amount_cents == 1000

    # 2. Cash dividend notification parses as income & auto-creates 投资分红
    user = User(username="div_inc_u", password_hash="hashed", display_name="Div")
    db_session.add(user)
    await db_session.flush()
    ledger = Ledger(owner_id=user.id, name="日常", is_default=True)
    acc = Account(user_id=user.id, name="储蓄卡", type="bank", card_last4="0453", balance_cents=0)
    db_session.add_all([ledger, acc])
    await db_session.commit()

    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}
    res = await async_client.post(
        "/api/v1/pending/ingest",
        headers=headers,
        json={
            "source": "email_imap",
            "external_id": "div-020602-1",
            "raw_subject": "一卡通账户变动通知",
            "raw_text": (
                "【招商银行】到账通知：「易方达中证红利低波动ETF联接发起式A」"
                "现金分红资金0.89元已划入您尾号为0453的账户。"
            ),
        },
    )
    assert res.status_code == 201
    out = res.json()
    assert out["type"] == "income"
    assert out["amount_cents"] == 89
    assert out["card_last4"] == "0453"
    assert out["matched_account_id"] == acc.id
    assert out["suggested_category_name"] == "投资分红"
    assert out["suggested_new_category_name"] is None
