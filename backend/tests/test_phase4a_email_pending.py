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
