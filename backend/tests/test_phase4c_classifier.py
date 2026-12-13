from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import create_access_token, hash_password
from app.models.ledger import Ledger
from app.models.user import User
from app.services import category_classifier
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


def test_cmb_real_email_parsing() -> None:
    ref = datetime(2026, 11, 30, 11, 5, tzinfo=UTC)
    parsed = parse_by_regex(
        "一卡通账户变动通知",
        "您账户0453于11月30日19:04银联扣款人民币3.60元，余额0.00元（银联在线支付，成都天府通金融支付股份有限公司）",
        fallback_occurred_at=ref,
    )
    assert parsed is not None
    assert parsed.type == "expense"
    assert parsed.amount_cents == 360
    assert parsed.card_last4 == "0453"
    assert parsed.merchant == "成都天府通金融支付股份有限公司"
    assert parsed.suggested_category_name == "交通"
    assert parsed.occurred_at == datetime(2026, 11, 30, 11, 4, tzinfo=UTC)


async def test_user_rule_learning_and_rules_api(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers1 = await _auth_headers(async_client, db_session)
    acc = (await async_client.get("/api/v1/accounts", headers=headers1)).json()["items"][0]
    cats = (await async_client.get("/api/v1/categories", headers=headers1)).json()
    housing_cat = next(c for c in cats if c["type"] == "expense" and c["name"] == "住房")

    # 1. First ingest unknown merchant
    p1 = (
        await async_client.post(
            "/api/v1/pending/ingest",
            headers=headers1,
            json={
                "source": "email_imap",
                "external_id": "rule-1",
                "raw_subject": "消费提醒",
                "raw_text": "您尾号0453消费人民币199.00元，商户：极光未知商户XYZ",
            },
        )
    ).json()
    assert p1["classification_source"] == "fallback"

    # 2. Confirm with chosen category -> learns rule
    c1 = await async_client.post(
        f"/api/v1/pending/{p1['id']}/confirm",
        headers=headers1,
        json={"account_id": acc["id"], "category_id": housing_cat["id"]},
    )
    assert c1.status_code == 200

    # 3. Second ingest same merchant -> hits user_rule with 10000 confidence
    p2 = (
        await async_client.post(
            "/api/v1/pending/ingest",
            headers=headers1,
            json={
                "source": "email_imap",
                "external_id": "rule-2",
                "raw_subject": "消费提醒",
                "raw_text": "您尾号0453消费人民币199.00元，商户：极光未知商户XYZ",
                "occurred_at": "2026-11-30T12:00:00+08:00",
            },
        )
    ).json()
    assert p2["classification_source"] == "user_rule"
    assert p2["classification_confidence"] == 10000
    assert p2["suggested_category_id"] == housing_cat["id"]

    # 4. Rules API + cross-user isolation
    rules = (await async_client.get("/api/v1/rules", headers=headers1)).json()
    assert len(rules) == 1
    rule_id = rules[0]["id"]
    assert rules[0]["pattern"] == "极光未知商户XYZ"

    user2 = User(
        username="phase4c_other",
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
        await async_client.delete(f"/api/v1/rules/{rule_id}", headers=headers2)
    ).status_code == 404
    assert (
        await async_client.delete(f"/api/v1/rules/{rule_id}", headers=headers1)
    ).status_code == 204


async def test_llm_tool_calling_two_stage_and_fallback(
    async_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = await _auth_headers(async_client, db_session)
    acc = (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"][0]

    monkeypatch.setattr(settings, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(settings, "LLM_API_BASE_URL", "https://llm.example.com/v1")
    monkeypatch.setattr(settings, "LLM_MODEL", "test-model")

    # Case A: Tier 3 high confidence hit
    async def _fake_tier3_hit(prompt, tool_name, tool_description, parameters):
        assert tool_name == "classify_transaction"
        return {"category_name": "餐饮", "confidence": 0.92, "reason": "特色小吃店"}

    monkeypatch.setattr(category_classifier, "_call_llm_tool", _fake_tier3_hit)
    p_a = (
        await async_client.post(
            "/api/v1/pending/ingest",
            headers=headers,
            json={
                "source": "email_imap",
                "external_id": "llm-a",
                "raw_subject": "消费",
                "raw_text": "消费人民币22.00元，商户：巷子深小馆",
            },
        )
    ).json()
    assert p_a["classification_source"] == "llm_tool"
    assert p_a["classification_confidence"] == 9200
    assert p_a["suggested_category_name"] == "餐饮"

    # Case B: Tier 3 OTHER_OR_NEW -> Tier 4 propose_new_category -> auto-creates category directly
    async def _fake_two_stage(prompt, tool_name, tool_description, parameters):
        if tool_name == "classify_transaction":
            return {"category_name": "OTHER_OR_NEW", "confidence": 0.4, "reason": "精品咖啡"}
        return {
            "action": "propose_new_category",
            "category_name": "精品手冲",
            "icon_key": "food",
            "confidence": 0.9,
            "reason": "高频咖啡消费",
        }

    monkeypatch.setattr(category_classifier, "_call_llm_tool", _fake_two_stage)
    p_b = (
        await async_client.post(
            "/api/v1/pending/ingest",
            headers=headers,
            json={
                "source": "email_imap",
                "external_id": "llm-b",
                "raw_subject": "消费",
                "raw_text": "消费人民币32.00元，商户：BlueBottle精品",
                "occurred_at": "2026-11-30T14:00:00+08:00",
            },
        )
    ).json()
    assert p_b["classification_source"] == "llm_escalated"
    assert p_b["suggested_category_name"] == "精品手冲"
    assert p_b["suggested_new_category_name"] is None

    # Category was created automatically without asking the user first
    cats_after_ingest = (await async_client.get("/api/v1/categories", headers=headers)).json()
    assert any(c["name"] == "精品手冲" for c in cats_after_ingest)

    c_b = await async_client.post(
        f"/api/v1/pending/{p_b['id']}/confirm",
        headers=headers,
        json={"account_id": acc["id"]},
    )
    assert c_b.status_code == 200
    assert c_b.json()["category_name"] == "精品手冲"

    # Case D: LLM flags ad/marketing notification -> auto-dropped (status=ignored), not in pending
    async def _fake_ad_drop(prompt, tool_name, tool_description, parameters):
        return {
            "category_name": "AD_DROP",
            "confidence": 0.96,
            "reason": "营销广告非真实消费",
        }

    monkeypatch.setattr(category_classifier, "_call_llm_tool", _fake_ad_drop)
    p_ad_resp = await async_client.post(
        "/api/v1/pending/ingest",
        headers=headers,
        json={
            "source": "android_notify",
            "external_id": "llm-ad-drop",
            "raw_subject": "购车节限时礼包",
            "raw_text": "恭喜获得2000元购车补贴，点击查看详情",
            "occurred_at": "2026-12-12T15:00:00+08:00",
        },
    )
    assert p_ad_resp.status_code == 200
    p_ad = p_ad_resp.json()
    assert p_ad["status"] == "ignored"
    assert p_ad["classification_source"] == "ai_ad_dropped"
    pending_inbox = (
        await async_client.get("/api/v1/pending?status=pending", headers=headers)
    ).json()["items"]
    assert all(item["external_id"] != "llm-ad-drop" for item in pending_inbox)

    # Case C: llm_first mode + LLM failure graceful fallback
    monkeypatch.setattr(settings, "CLASSIFIER_MODE", "llm_first")

    async def _fake_fail(prompt, tool_name, tool_description, parameters):
        return None

    monkeypatch.setattr(category_classifier, "_call_llm_tool", _fake_fail)
    p_c = (
        await async_client.post(
            "/api/v1/pending/ingest",
            headers=headers,
            json={
                "source": "email_imap",
                "external_id": "llm-c",
                "raw_subject": "消费",
                "raw_text": "消费人民币15.00元，商户：瑞幸测试店",
                "occurred_at": "2026-11-30T15:00:00+08:00",
            },
        )
    ).json()
    assert p_c["classification_source"] == "builtin_keyword"
    assert p_c["suggested_category_name"] == "咖啡"


async def test_ccb_real_notification_and_generic_merchant_guard(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _auth_headers(async_client, db_session)
    acc = (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"][0]

    # 1. CCB real notification with Chinese 时/分 and generic title 动账提醒
    ccb = (
        await async_client.post(
            "/api/v1/pending/ingest",
            headers=headers,
            json={
                "source": "android_notify",
                "external_id": "ccb-1",
                "raw_subject": "动账提醒",
                "raw_text": "您尾号2665的储蓄账户11月30日21时53分支出人民币15.00元。点击查看>>",
                "occurred_at": "2026-11-30T13:55:00Z",
            },
        )
    ).json()
    assert ccb["card_last4"] == "2665"
    assert ccb["amount_cents"] == 1500
    assert ccb["merchant"] == "动账提醒"
    assert ccb["occurred_at"].startswith("2026-11-30T13:53:00")

    # 2. Cross-channel merge 2 min later with real merchant 老妈蹄花 overwrites generic title
    merged = (
        await async_client.post(
            "/api/v1/pending/ingest",
            headers=headers,
            json={
                "source": "email_imap",
                "external_id": "ccb-merge-1",
                "raw_subject": "消费提醒",
                "raw_text": "消费人民币15.00元，商户：老妈蹄花",
                "occurred_at": "2026-11-30T13:55:00Z",
            },
        )
    ).json()
    assert merged["id"] == ccb["id"]
    assert merged["merchant"] == "老妈蹄花"

    # 3. Confirming a generic-merchant item does NOT pollute merchant_category_rules
    ccb2 = (
        await async_client.post(
            "/api/v1/pending/ingest",
            headers=headers,
            json={
                "source": "android_notify",
                "external_id": "ccb-2",
                "raw_subject": "动账提醒",
                "raw_text": "您尾号2665的储蓄账户11月30日22时05分支出人民币25.00元。",
                "occurred_at": "2026-11-30T14:05:00Z",
            },
        )
    ).json()
    await async_client.post(
        f"/api/v1/pending/{ccb2['id']}/confirm",
        headers=headers,
        json={"account_id": acc["id"]},
    )
    rules = (await async_client.get("/api/v1/rules", headers=headers)).json()
    assert not any(r["pattern"] == "动账提醒" for r in rules)


async def test_llm_null_confidence_and_dedup_skips_llm(
    async_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = await _auth_headers(async_client, db_session)
    acc = (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"][0]
    cats = (await async_client.get("/api/v1/categories", headers=headers)).json()
    exp_cat = next(c for c in cats if c["type"] == "expense")

    monkeypatch.setattr(settings, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(settings, "LLM_API_BASE_URL", "https://llm.example.com/v1")
    monkeypatch.setattr(settings, "LLM_MODEL", "test-model")

    call_count = 0

    async def _fake_null_conf(prompt, tool_name, tool_description, parameters):
        nonlocal call_count
        call_count += 1
        return {"category_name": "餐饮", "confidence": None, "reason": "null conf"}

    monkeypatch.setattr(category_classifier, "_call_llm_tool", _fake_null_conf)

    # 1. Null confidence does not 500
    r1 = await async_client.post(
        "/api/v1/pending/ingest",
        headers=headers,
        json={
            "source": "email_imap",
            "external_id": "null-conf-1",
            "raw_subject": "消费",
            "raw_text": "消费人民币44.00元，商户：未知小店ABC",
        },
    )
    assert r1.status_code == 201
    assert call_count >= 1

    # 2. Existing Transaction within ±5 min skips LLM completely
    await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": "11111111-1111-4111-8111-111111111111",
            "type": "expense",
            "amount_cents": 7700,
            "account_id": acc["id"],
            "category_id": exp_cat["id"],
            "occurred_at": "2026-11-30T10:00:00Z",
        },
    )
    before_calls = call_count
    r2 = await async_client.post(
        "/api/v1/pending/ingest",
        headers=headers,
        json={
            "source": "email_imap",
            "external_id": "skip-llm-1",
            "raw_subject": "消费",
            "raw_text": "消费人民币77.00元，商户：未知小店XYZ",
            "occurred_at": "2026-11-30T10:02:00Z",
        },
    )
    assert r2.status_code == 200
    assert r2.json()["status"] == "merged"
    assert call_count == before_calls


async def test_auto_confirm_pending_enabled_books_transaction(
    async_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = await _auth_headers(async_client, db_session)
    monkeypatch.setattr(settings, "AUTO_CONFIRM_PENDING_ENABLED", True)
    monkeypatch.setattr(settings, "AUTO_CONFIRM_MIN_CONFIDENCE", 7500)

    ing = await async_client.post(
        "/api/v1/pending/ingest",
        headers=headers,
        json={
            "source": "android_notify",
            "external_id": "auto-book-1",
            "raw_subject": "微信支付",
            "raw_text": "微信支付已支付18.00元 收款方瑞幸咖啡",
            "occurred_at": "2026-11-30T15:30:00+08:00",
        },
    )
    assert ing.status_code == 201
    item = ing.json()
    assert item["status"] == "confirmed"
    assert item["confirmed_tx_id"] is not None

    txs = (
        await async_client.get(
            "/api/v1/transactions",
            headers=headers,
            params={"year_month": "2026-11"},
        )
    ).json()["items"]
    assert any(t["id"] == item["confirmed_tx_id"] and t["amount_cents"] == 1800 for t in txs)
