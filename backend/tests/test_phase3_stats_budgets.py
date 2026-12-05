import uuid
from datetime import UTC, datetime

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import create_access_token, hash_password
from app.models.ledger import Ledger
from app.models.transaction import Transaction
from app.models.user import User
from app.services.export_service import _sanitize_csv_cell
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


async def test_category_budget_thresholds_and_zero_limit(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _auth_headers(async_client, db_session)
    acc = (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"][0]
    cats = (await async_client.get("/api/v1/categories", headers=headers)).json()
    exp_cats = [c for c in cats if c["type"] == "expense"]
    cat1, cat2 = exp_cats[0], exp_cats[1]

    # Zero-limit budget: normal when spent=0, exceeded when spent>0
    b_zero = (
        await async_client.put(
            "/api/v1/budgets",
            headers=headers,
            json={"year_month": "2026-11", "category_id": cat1["id"], "limit_cents": 0},
        )
    ).json()
    assert b_zero["status"] == "normal"

    await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "expense",
            "amount_cents": 100,
            "account_id": acc["id"],
            "category_id": cat1["id"],
            "occurred_at": "2026-11-10T10:00:00Z",
        },
    )
    b_zero_list = (
        await async_client.get("/api/v1/budgets", headers=headers, params={"year_month": "2026-11"})
    ).json()
    c1_zero = next(
        b for b in b_zero_list["category_budgets"] if b["category_id"] == cat1["id"]
    )
    assert c1_zero["status"] == "exceeded"

    # Exact 80.0% -> warning, exact 100.0% -> exceeded
    await async_client.put(
        "/api/v1/budgets",
        headers=headers,
        json={"year_month": "2026-11", "category_id": cat2["id"], "limit_cents": 10000},
    )
    await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "expense",
            "amount_cents": 8000,
            "account_id": acc["id"],
            "category_id": cat2["id"],
            "occurred_at": "2026-11-10T11:00:00Z",
        },
    )
    b_80 = (
        await async_client.get("/api/v1/budgets", headers=headers, params={"year_month": "2026-11"})
    ).json()
    c2_80 = next(b for b in b_80["category_budgets"] if b["category_id"] == cat2["id"])
    assert c2_80["usage_percent"] == 80.0
    assert c2_80["status"] == "warning"

    await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "expense",
            "amount_cents": 2000,
            "account_id": acc["id"],
            "category_id": cat2["id"],
            "occurred_at": "2026-11-10T12:00:00Z",
        },
    )
    b_100 = (
        await async_client.get("/api/v1/budgets", headers=headers, params={"year_month": "2026-11"})
    ).json()
    c2_100 = next(b for b in b_100["category_budgets"] if b["category_id"] == cat2["id"])
    assert c2_100["usage_percent"] == 100.0
    assert c2_100["status"] == "exceeded"

    # Archived custom category cannot have new budget set (404)
    custom = (
        await async_client.post(
            "/api/v1/categories",
            headers=headers,
            json={"type": "expense", "name": "归档测试", "icon": "food"},
        )
    ).json()
    await async_client.patch(
        f"/api/v1/categories/{custom['id']}",
        headers=headers,
        json={"is_archived": True},
    )
    arch_budget = await async_client.put(
        "/api/v1/budgets",
        headers=headers,
        json={"year_month": "2026-11", "category_id": custom["id"], "limit_cents": 5000},
    )
    assert arch_budget.status_code == 404


async def test_soft_delete_exclusion_cross_year_trend_and_multi_category_sort(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _auth_headers(async_client, db_session)
    acc = (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"][0]
    exp_cats = [
        c for c in (await async_client.get("/api/v1/categories", headers=headers)).json()
        if c["type"] == "expense"
    ]
    cat1, cat2 = exp_cats[0], exp_cats[1]

    await async_client.put(
        "/api/v1/budgets",
        headers=headers,
        json={"year_month": "2026-02", "category_id": None, "limit_cents": 10000},
    )
    await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "expense",
            "amount_cents": 3000,
            "account_id": acc["id"],
            "category_id": cat1["id"],
            "occurred_at": "2026-02-10T10:00:00Z",
        },
    )
    await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "expense",
            "amount_cents": 7000,
            "account_id": acc["id"],
            "category_id": cat2["id"],
            "occurred_at": "2026-02-11T10:00:00Z",
        },
    )
    deleted_tx = (
        await async_client.post(
            "/api/v1/transactions",
            headers=headers,
            json={
                "client_tx_id": str(uuid.uuid4()),
                "type": "expense",
                "amount_cents": 9000,
                "account_id": acc["id"],
                "category_id": cat1["id"],
                "occurred_at": "2026-02-12T10:00:00Z",
                "note": "Should be excluded",
            },
        )
    ).json()
    await async_client.delete(f"/api/v1/transactions/{deleted_tx['id']}", headers=headers)

    stats = (
        await async_client.get(
            "/api/v1/stats/monthly", headers=headers, params={"year_month": "2026-02"}
        )
    ).json()
    assert stats["total_expense_cents"] == 10000
    assert stats["tx_count"] == 2
    assert [c["category_id"] for c in stats["expense_by_category"]] == [cat2["id"], cat1["id"]]
    assert sum(c["ratio_bp"] for c in stats["expense_by_category"]) == 10000

    budgets = (
        await async_client.get("/api/v1/budgets", headers=headers, params={"year_month": "2026-02"})
    ).json()
    assert budgets["total_budget"]["spent_cents"] == 10000

    csv_resp = await async_client.get(
        "/api/v1/transactions/export", headers=headers, params={"year_month": "2026-02"}
    )
    assert "Should be excluded" not in csv_resp.content.decode("utf-8-sig")

    trend = (
        await async_client.get(
            "/api/v1/stats/trend",
            headers=headers,
            params={"end_month": "2026-02", "months": 6},
        )
    ).json()
    assert [i["year_month"] for i in trend["items"]] == [
        "2025-09",
        "2025-10",
        "2025-11",
        "2025-12",
        "2026-01",
        "2026-02",
    ]
    assert trend["items"][5]["expense_cents"] == 10000

    assert (
        await async_client.get("/api/v1/stats/trend", headers=headers, params={"months": 2})
    ).status_code == 422
    assert (
        await async_client.get(
            "/api/v1/stats/monthly", headers=headers, params={"year_month": "2026-13"}
        )
    ).status_code == 422


async def test_isolation_csv_prefixes_overflow_bounds_and_category_restore(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers1 = await _auth_headers(async_client, db_session)
    accounts = (await async_client.get("/api/v1/accounts", headers=headers1)).json()["items"]
    acc1, acc2 = accounts[0], accounts[1]
    exp_cat = next(
        c
        for c in (await async_client.get("/api/v1/categories", headers=headers1)).json()
        if c["type"] == "expense"
    )

    # Leading \t, \r, +, -, @ CSV sanitization + transfer row
    assert _sanitize_csv_cell("\tabc") == "'\tabc"
    assert _sanitize_csv_cell("\rabc") == "'\rabc"

    ledger = await db_session.scalar(select(Ledger).where(Ledger.is_default.is_(True)).limit(1))
    assert ledger is not None
    for raw_note in ("\tabc", "\rabc"):
        db_session.add(
            Transaction(
                client_tx_id=uuid.uuid4(),
                ledger_id=ledger.id,
                user_id=ledger.owner_id,
                account_id=acc1["id"],
                category_id=exp_cat["id"],
                type="expense",
                amount_cents=100,
                occurred_at=datetime(2026, 11, 10, 10, 0, tzinfo=UTC),
                note=raw_note,
            )
        )
    await db_session.flush()

    for note in ("+123", "-456", "@SUM"):
        await async_client.post(
            "/api/v1/transactions",
            headers=headers1,
            json={
                "client_tx_id": str(uuid.uuid4()),
                "type": "expense",
                "amount_cents": 100,
                "account_id": acc1["id"],
                "category_id": exp_cat["id"],
                "occurred_at": "2026-11-10T10:00:00Z",
                "note": note,
            },
        )
    await async_client.post(
        "/api/v1/transactions",
        headers=headers1,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "transfer",
            "amount_cents": 500,
            "account_id": acc1["id"],
            "target_account_id": acc2["id"],
            "occurred_at": "2026-11-10T11:00:00Z",
            "note": "Transfer note",
        },
    )
    csv_text = (
        await async_client.get(
            "/api/v1/transactions/export", headers=headers1, params={"year_month": "2026-11"}
        )
    ).content.decode("utf-8-sig")
    for expected in ("'\tabc", "'\rabc", "'+123", "'-456", "'@SUM", "转账"):
        assert expected in csv_text

    # Huge integers rejected with 422 (no 500 DataError)
    huge = 10**20
    assert (
        await async_client.put(
            "/api/v1/budgets",
            headers=headers1,
            json={"year_month": "2026-11", "category_id": None, "limit_cents": huge},
        )
    ).status_code == 422
    assert (
        await async_client.post(
            "/api/v1/accounts",
            headers=headers1,
            json={"name": "Big", "type": "bank", "balance_cents": huge},
        )
    ).status_code == 422
    assert (
        await async_client.post(
            "/api/v1/transactions",
            headers=headers1,
            json={
                "client_tx_id": str(uuid.uuid4()),
                "type": "expense",
                "amount_cents": huge,
                "account_id": acc1["id"],
                "category_id": exp_cat["id"],
            },
        )
    ).status_code == 422

    # Archive and restore custom category via include_archived=true
    custom = (
        await async_client.post(
            "/api/v1/categories",
            headers=headers1,
            json={"type": "expense", "name": "可恢复分类", "icon": "food"},
        )
    ).json()
    await async_client.patch(
        f"/api/v1/categories/{custom['id']}", headers=headers1, json={"is_archived": True}
    )
    active_ids = {
        c["id"] for c in (await async_client.get("/api/v1/categories", headers=headers1)).json()
    }
    all_ids = {
        c["id"]
        for c in (
            await async_client.get(
                "/api/v1/categories", headers=headers1, params={"include_archived": True}
            )
        ).json()
    }
    assert custom["id"] not in active_ids
    assert custom["id"] in all_ids

    restored = await async_client.patch(
        f"/api/v1/categories/{custom['id']}", headers=headers1, json={"is_archived": False}
    )
    assert restored.status_code == 200
    assert restored.json()["is_archived"] is False

    # Cross-user isolation on stats/budgets/export
    user2 = User(
        username="phase3_other",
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
        await async_client.get(
            "/api/v1/stats/monthly", headers=headers2, params={"year_month": "2026-11"}
        )
    ).json()["total_expense_cents"] == 0
    assert (
        await async_client.get(
            "/api/v1/stats/trend", headers=headers2, params={"end_month": "2026-11"}
        )
    ).json()["items"][5]["expense_cents"] == 0
    assert (
        await async_client.get(
            "/api/v1/budgets", headers=headers2, params={"year_month": "2026-11"}
        )
    ).json()["total_budget"] is None
    assert "Transfer note" not in (
        await async_client.get(
            "/api/v1/transactions/export", headers=headers2, params={"year_month": "2026-11"}
        )
    ).content.decode("utf-8-sig")


async def test_coffee_recurring_budget_and_tiered_alerts(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _auth_headers(async_client, db_session)
    acc = (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"][0]
    cats = (await async_client.get("/api/v1/categories", headers=headers)).json()
    coffee_cat = next(c for c in cats if c["type"] == "expense" and c["name"] == "咖啡")
    food_cat = next(c for c in cats if c["type"] == "expense" and c["name"] == "餐饮")

    # 1. Default recurring coffee budget (¥200 / 20000 cents) works across months
    b_nov = (
        await async_client.get("/api/v1/budgets", headers=headers, params={"year_month": "2026-11"})
    ).json()
    b_dec = (
        await async_client.get("/api/v1/budgets", headers=headers, params={"year_month": "2026-12"})
    ).json()
    nov_coffee = next(b for b in b_nov["category_budgets"] if b["category_id"] == coffee_cat["id"])
    dec_coffee = next(b for b in b_dec["category_budgets"] if b["category_id"] == coffee_cat["id"])
    assert nov_coffee["limit_cents"] == 20000
    assert nov_coffee["is_recurring"] is True
    assert dec_coffee["limit_cents"] == 20000
    assert dec_coffee["is_recurring"] is True

    # 2. Tiered 80% / 100% alerts with strict once-per-month deduplication
    async def _spend(cat_id: int, cents: int, occurred_at: str = "2026-11-10T10:00:00+08:00"):
        r = await async_client.post(
            "/api/v1/transactions",
            headers=headers,
            json={
                "client_tx_id": str(uuid.uuid4()),
                "type": "expense",
                "amount_cents": cents,
                "account_id": acc["id"],
                "category_id": cat_id,
                "occurred_at": occurred_at,
            },
        )
        assert r.status_code == 201
        return r.json()["budget_alerts"]

    assert await _spend(coffee_cat["id"], 10000) == []  # 50%
    alerts_80 = await _spend(coffee_cat["id"], 6000)  # 80%
    assert len(alerts_80) == 1
    assert alerts_80[0]["threshold"] == 80

    assert await _spend(coffee_cat["id"], 2000) == []  # 90%, no duplicate 80%
    alerts_100 = await _spend(coffee_cat["id"], 3000)  # 105%
    assert len(alerts_100) == 1
    assert alerts_100[0]["threshold"] == 100

    assert await _spend(coffee_cat["id"], 1000) == []  # 110%, no duplicate 100%

    # 3. Single expense jumping straight to 120% on another category emits only 100% alert
    await async_client.put(
        "/api/v1/budgets",
        headers=headers,
        json={"year_month": "default", "category_id": food_cat["id"], "limit_cents": 10000},
    )
    jump_alerts = await _spend(food_cat["id"], 12000)
    assert len(jump_alerts) == 1
    assert jump_alerts[0]["threshold"] == 100

    # 4. Raising limit resets alert logs so crossing 80% again re-triggers
    await async_client.put(
        "/api/v1/budgets",
        headers=headers,
        json={"year_month": "2026-11", "category_id": coffee_cat["id"], "limit_cents": 50000},
    )
    # Currently 22000 / 50000 = 44%; spend 20500 -> 42500 / 50000 = 85%
    retrigger_alerts = await _spend(coffee_cat["id"], 20500)
    assert len(retrigger_alerts) == 1
    assert retrigger_alerts[0]["threshold"] == 80

    # 5. Exact integer boundary: 15999/20000 (79.995%) must NOT trigger 80%,
    #    and 19999/20000 (99.995%) must NOT trigger 100%
    await async_client.put(
        "/api/v1/budgets",
        headers=headers,
        json={"year_month": "2026-10", "category_id": food_cat["id"], "limit_cents": 20000},
    )
    assert await _spend(food_cat["id"], 15999, "2026-10-10T10:00:00+08:00") == []
    assert len(await _spend(food_cat["id"], 1, "2026-10-10T11:00:00+08:00")) == 1  # 16000 -> 80%
    assert await _spend(food_cat["id"], 3999, "2026-10-10T12:00:00+08:00") == []  # 19999 -> <100%
    last_alerts = await _spend(food_cat["id"], 1, "2026-10-10T13:00:00+08:00")  # 20000 -> 100%
    assert len(last_alerts) == 1
    assert last_alerts[0]["threshold"] == 100
