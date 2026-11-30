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
    assert cmb.suggested_category_name == "餐饮"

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
