import uuid

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import create_access_token, hash_password
from app.models.ledger import Ledger
from app.models.user import User
from app.services.seed_service import bootstrap_owner_and_defaults


async def _auth_headers(async_client: AsyncClient, db_session: AsyncSession) -> dict[str, str]:
    await bootstrap_owner_and_defaults(db_session)
    resp = await async_client.post(
        "/api/v1/auth/login",
        json={"username": settings.OWNER_USERNAME, "password": settings.OWNER_PASSWORD},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_monthly_and_trend_stats_aggregation(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _auth_headers(async_client, db_session)
    accounts = (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"]
    acc1, acc2 = accounts[0], accounts[1]
    cats = (await async_client.get("/api/v1/categories", headers=headers)).json()
    exp_cat = next(c for c in cats if c["type"] == "expense")
    inc_cat = next(c for c in cats if c["type"] == "income")

    # Expense at 2026-10-31T16:30:00Z -> 2026-11-01 00:30+08:00 (falls into 2026-11)
    await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "expense",
            "amount_cents": 3000,
            "account_id": acc1["id"],
            "category_id": exp_cat["id"],
            "occurred_at": "2026-10-31T16:30:00Z",
        },
    )
    # Income in 2026-11
    await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "income",
            "amount_cents": 10000,
            "account_id": acc1["id"],
            "category_id": inc_cat["id"],
            "occurred_at": "2026-11-15T04:00:00Z",
        },
    )
    # Transfer in 2026-11 (must be excluded from stats)
    await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "transfer",
            "amount_cents": 5000,
            "account_id": acc1["id"],
            "target_account_id": acc2["id"],
            "occurred_at": "2026-11-15T06:00:00Z",
        },
    )

    m_resp = await async_client.get(
        "/api/v1/stats/monthly",
        headers=headers,
        params={"year_month": "2026-11"},
    )
    assert m_resp.status_code == 200
    m = m_resp.json()
    assert m["total_expense_cents"] == 3000
    assert m["total_income_cents"] == 10000
    assert m["net_cents"] == 7000
    assert m["tx_count"] == 2
    assert len(m["daily_series"]) == 30
    assert m["daily_series"][0] == {
        "date": "2026-11-01",
        "expense_cents": 3000,
        "income_cents": 0,
    }
    assert m["daily_series"][14] == {
        "date": "2026-11-15",
        "expense_cents": 0,
        "income_cents": 10000,
    }
    assert len(m["expense_by_category"]) == 1
    assert m["expense_by_category"][0]["ratio_bp"] == 10000

    # Empty month returns zero-filled daily series
    empty_resp = (
        await async_client.get(
            "/api/v1/stats/monthly",
            headers=headers,
            params={"year_month": "2026-02"},
        )
    ).json()
    assert len(empty_resp["daily_series"]) == 28
    assert empty_resp["total_expense_cents"] == 0

    # 6-month trend ending 2026-11
    t_resp = await async_client.get(
        "/api/v1/stats/trend",
        headers=headers,
        params={"months": 6, "end_month": "2026-11"},
    )
    assert t_resp.status_code == 200
    items = t_resp.json()["items"]
    assert len(items) == 6
    assert [i["year_month"] for i in items] == [
        "2026-06",
        "2026-07",
        "2026-08",
        "2026-09",
        "2026-10",
        "2026-11",
    ]
    assert items[4]["expense_cents"] == 0
    assert items[5]["expense_cents"] == 3000
    assert items[5]["income_cents"] == 10000


async def test_budget_upsert_warning_exceeded_and_isolation(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _auth_headers(async_client, db_session)
    acc = (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"][0]
    cats = (await async_client.get("/api/v1/categories", headers=headers)).json()
    exp_cat = next(c for c in cats if c["type"] == "expense")
    inc_cat = next(c for c in cats if c["type"] == "income")

    # Income category budget rejected (422)
    r_inc = await async_client.put(
        "/api/v1/budgets",
        headers=headers,
        json={"year_month": "2026-11", "category_id": inc_cat["id"], "limit_cents": 10000},
    )
    assert r_inc.status_code == 422

    # Create total budget 100.00 (10000 cents)
    b_total = await async_client.put(
        "/api/v1/budgets",
        headers=headers,
        json={"year_month": "2026-11", "category_id": None, "limit_cents": 10000},
    )
    assert b_total.status_code == 200
    assert b_total.json()["status"] == "normal"

    # Spend 85.00 -> warning (85.0%)
    await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "expense",
            "amount_cents": 8500,
            "account_id": acc["id"],
            "category_id": exp_cat["id"],
            "occurred_at": "2026-11-10T10:00:00Z",
        },
    )
    list1 = (
        await async_client.get(
            "/api/v1/budgets", headers=headers, params={"year_month": "2026-11"}
        )
    ).json()
    assert list1["total_budget"]["status"] == "warning"
    assert list1["total_budget"]["usage_percent"] == 85.0
    assert list1["total_budget"]["remaining_cents"] == 1500

    # Spend another 20.00 -> exceeded (105.0%)
    await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "expense",
            "amount_cents": 2000,
            "account_id": acc["id"],
            "category_id": exp_cat["id"],
            "occurred_at": "2026-11-11T10:00:00Z",
        },
    )
    list2 = (
        await async_client.get(
            "/api/v1/budgets", headers=headers, params={"year_month": "2026-11"}
        )
    ).json()
    assert list2["total_budget"]["status"] == "exceeded"
    assert list2["total_budget"]["usage_percent"] == 105.0
    assert list2["total_budget"]["remaining_cents"] == -500

    # Upsert total budget to 200.00 -> updates existing row -> normal
    b_upd = await async_client.put(
        "/api/v1/budgets",
        headers=headers,
        json={"year_month": "2026-11", "category_id": None, "limit_cents": 20000},
    )
    assert b_upd.status_code == 200
    assert b_upd.json()["id"] == b_total.json()["id"]
    assert b_upd.json()["status"] == "normal"

    # Cross-user delete returns 404
    user2 = User(
        username="budget_other",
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
        await async_client.delete(f"/api/v1/budgets/{b_upd.json()['id']}", headers=headers2)
    ).status_code == 404

    assert (
        await async_client.delete(f"/api/v1/budgets/{b_upd.json()['id']}", headers=headers)
    ).status_code == 204


async def test_csv_export_bom_and_formula_injection_protection(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _auth_headers(async_client, db_session)
    acc = (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"][0]
    exp_cat = next(
        c
        for c in (await async_client.get("/api/v1/categories", headers=headers)).json()
        if c["type"] == "expense"
    )

    await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "expense",
            "amount_cents": 1234,
            "account_id": acc["id"],
            "category_id": exp_cat["id"],
            "occurred_at": "2026-11-10T10:00:00Z",
            "note": "=CMD('calc')",
        },
    )

    resp = await async_client.get(
        "/api/v1/transactions/export",
        headers=headers,
        params={"year_month": "2026-11"},
    )
    assert resp.status_code == 200
    assert "text/csv" in resp.headers["content-type"]
    assert 'filename="flowpick-2026-11.csv"' in resp.headers["content-disposition"]
    assert resp.content.startswith(b"\xef\xbb\xbf")

    text = resp.content.decode("utf-8-sig")
    assert "12.34" in text
    assert "'=CMD('calc')" in text
