import uuid

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.services.seed_service import bootstrap_owner_and_defaults


async def _auth_headers(async_client: AsyncClient, db_session: AsyncSession) -> dict[str, str]:
    await bootstrap_owner_and_defaults(db_session)
    resp = await async_client.post(
        "/api/v1/auth/login",
        json={"username": settings.OWNER_USERNAME, "password": settings.OWNER_PASSWORD},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def test_expense_income_transfer_balance_linkage(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _auth_headers(async_client, db_session)

    acc_resp = await async_client.get("/api/v1/accounts", headers=headers)
    assert acc_resp.status_code == 200
    accounts = acc_resp.json()["items"]
    acc1 = accounts[0]
    acc2 = accounts[1]

    cat_resp = await async_client.get("/api/v1/categories", headers=headers)
    assert cat_resp.status_code == 200
    cats = cat_resp.json()
    expense_cat = next(c for c in cats if c["type"] == "expense")
    income_cat = next(c for c in cats if c["type"] == "income")

    # 1. Income +10000 cents (100.00) into acc1
    r_inc = await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "income",
            "amount_cents": 10000,
            "account_id": acc1["id"],
            "category_id": income_cat["id"],
            "occurred_at": "2026-11-10T04:00:00Z",
            "note": "Salary",
        },
    )
    assert r_inc.status_code == 201
    assert r_inc.json()["category_name"] == income_cat["name"]
    assert r_inc.json()["account_name"] == acc1["name"]

    # 2. Expense -2850 cents (28.50) from acc1
    r_exp = await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "expense",
            "amount_cents": 2850,
            "account_id": acc1["id"],
            "category_id": expense_cat["id"],
            "occurred_at": "2026-11-10T05:00:00Z",
            "note": "Noodles",
        },
    )
    assert r_exp.status_code == 201

    # 3. Transfer 3000 cents from acc1 -> acc2
    r_tr = await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "transfer",
            "amount_cents": 3000,
            "account_id": acc1["id"],
            "target_account_id": acc2["id"],
            "occurred_at": "2026-11-10T06:00:00Z",
            "note": "Move funds",
        },
    )
    assert r_tr.status_code == 201
    assert r_tr.json()["target_account_name"] == acc2["name"]

    acc_after = (await async_client.get("/api/v1/accounts", headers=headers)).json()
    by_id = {item["id"]: item["balance_cents"] for item in acc_after["items"]}
    assert by_id[acc1["id"]] == 10000 - 2850 - 3000
    assert by_id[acc2["id"]] == 3000
    assert acc_after["total_balance_cents"] == 10000 - 2850

    # Summary excludes transfer
    list_resp = await async_client.get(
        "/api/v1/transactions",
        headers=headers,
        params={"year_month": "2026-11"},
    )
    assert list_resp.status_code == 200
    body = list_resp.json()
    assert body["total_count"] == 3
    assert body["summary"] == {
        "total_expense_cents": 2850,
        "total_income_cents": 10000,
        "net_cents": 7150,
    }


async def test_client_tx_id_idempotency(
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
    client_tx_id = str(uuid.uuid4())
    payload = {
        "client_tx_id": client_tx_id,
        "type": "expense",
        "amount_cents": 1500,
        "account_id": acc["id"],
        "category_id": exp_cat["id"],
        "note": "Coffee",
    }

    r1 = await async_client.post("/api/v1/transactions", headers=headers, json=payload)
    assert r1.status_code == 201

    r2 = await async_client.post("/api/v1/transactions", headers=headers, json=payload)
    assert r2.status_code == 200
    assert r2.json()["id"] == r1.json()["id"]

    acc_after = (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"]
    updated_acc = next(item for item in acc_after if item["id"] == acc["id"])
    assert updated_acc["balance_cents"] == -1500


async def test_update_transaction_reverses_and_reapplies(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _auth_headers(async_client, db_session)
    accounts = (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"]
    acc1, acc2 = accounts[0], accounts[1]
    cats = (await async_client.get("/api/v1/categories", headers=headers)).json()
    exp_cat = next(c for c in cats if c["type"] == "expense")
    inc_cat = next(c for c in cats if c["type"] == "income")

    created = await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "expense",
            "amount_cents": 2000,
            "account_id": acc1["id"],
            "category_id": exp_cat["id"],
        },
    )
    assert created.status_code == 201
    tx_id = created.json()["id"]

    # Change amount and swap account
    u1 = await async_client.patch(
        f"/api/v1/transactions/{tx_id}",
        headers=headers,
        json={"amount_cents": 3500, "account_id": acc2["id"]},
    )
    assert u1.status_code == 200
    by_id = {
        a["id"]: a["balance_cents"]
        for a in (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"]
    }
    assert by_id[acc1["id"]] == 0
    assert by_id[acc2["id"]] == -3500

    # Change expense -> income
    u2 = await async_client.patch(
        f"/api/v1/transactions/{tx_id}",
        headers=headers,
        json={"type": "income", "category_id": inc_cat["id"], "amount_cents": 5000},
    )
    assert u2.status_code == 200
    by_id = {
        a["id"]: a["balance_cents"]
        for a in (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"]
    }
    assert by_id[acc2["id"]] == 5000

    # Change income -> transfer (acc2 -> acc1)
    u3 = await async_client.patch(
        f"/api/v1/transactions/{tx_id}",
        headers=headers,
        json={
            "type": "transfer",
            "account_id": acc2["id"],
            "target_account_id": acc1["id"],
            "category_id": None,
            "amount_cents": 1200,
        },
    )
    assert u3.status_code == 200
    by_id = {
        a["id"]: a["balance_cents"]
        for a in (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"]
    }
    assert by_id[acc2["id"]] == -1200
    assert by_id[acc1["id"]] == 1200


async def test_soft_delete_restores_balance_and_blocks_repeat(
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

    created = await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "expense",
            "amount_cents": 4200,
            "account_id": acc["id"],
            "category_id": exp_cat["id"],
        },
    )
    tx_id = created.json()["id"]

    d1 = await async_client.delete(f"/api/v1/transactions/{tx_id}", headers=headers)
    assert d1.status_code == 204

    acc_after = (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"]
    assert next(a for a in acc_after if a["id"] == acc["id"])["balance_cents"] == 0

    d2 = await async_client.delete(f"/api/v1/transactions/{tx_id}", headers=headers)
    assert d2.status_code == 404

    p_deleted = await async_client.patch(
        f"/api/v1/transactions/{tx_id}",
        headers=headers,
        json={"note": "should fail"},
    )
    assert p_deleted.status_code == 404


async def test_validation_boundaries_and_shanghai_timezone(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _auth_headers(async_client, db_session)
    accounts = (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"]
    acc1, acc2 = accounts[0], accounts[1]
    cats = (await async_client.get("/api/v1/categories", headers=headers)).json()
    exp_cat = next(c for c in cats if c["type"] == "expense")
    inc_cat = next(c for c in cats if c["type"] == "income")

    # 1. Expense with income category -> 422
    r_mismatch = await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "expense",
            "amount_cents": 100,
            "account_id": acc1["id"],
            "category_id": inc_cat["id"],
        },
    )
    assert r_mismatch.status_code == 422

    # 2. Transfer to self -> 422
    r_self = await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "transfer",
            "amount_cents": 100,
            "account_id": acc1["id"],
            "target_account_id": acc1["id"],
        },
    )
    assert r_self.status_code == 422

    # 3. Transfer with category_id -> 422
    r_tr_cat = await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "transfer",
            "amount_cents": 100,
            "account_id": acc1["id"],
            "target_account_id": acc2["id"],
            "category_id": exp_cat["id"],
        },
    )
    assert r_tr_cat.status_code == 422

    # 4. Amount <= 0 -> 422
    r_zero = await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "expense",
            "amount_cents": 0,
            "account_id": acc1["id"],
            "category_id": exp_cat["id"],
        },
    )
    assert r_zero.status_code == 422

    # 5. Modify system preset category -> 403
    r_preset = await async_client.patch(
        f"/api/v1/categories/{exp_cat['id']}",
        headers=headers,
        json={"name": "篡改分类"},
    )
    assert r_preset.status_code == 403

    # 6. card_last4 invalid -> 422; valid -> 201
    r_bad_card = await async_client.post(
        "/api/v1/accounts",
        headers=headers,
        json={"name": "招行卡", "type": "bank", "card_last4": "12ab"},
    )
    assert r_bad_card.status_code == 422

    r_good_card = await async_client.post(
        "/api/v1/accounts",
        headers=headers,
        json={"name": "招行卡", "type": "bank", "card_last4": "8848"},
    )
    assert r_good_card.status_code == 201
    assert r_good_card.json()["card_last4"] == "8848"

    # 7. Archived account cannot be used for new transaction -> 400
    await async_client.patch(
        f"/api/v1/accounts/{acc2['id']}",
        headers=headers,
        json={"is_archived": True},
    )
    r_arch = await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "expense",
            "amount_cents": 500,
            "account_id": acc2["id"],
            "category_id": exp_cat["id"],
        },
    )
    assert r_arch.status_code == 400

    # 8. Asia/Shanghai month boundary: 2026-10-31T16:30:00Z is 2026-11-01 00:30:00+08:00
    r_tz = await async_client.post(
        "/api/v1/transactions",
        headers=headers,
        json={
            "client_tx_id": str(uuid.uuid4()),
            "type": "expense",
            "amount_cents": 999,
            "account_id": acc1["id"],
            "category_id": exp_cat["id"],
            "occurred_at": "2026-10-31T16:30:00Z",
            "note": "Midnight Nov 1 BJT",
        },
    )
    assert r_tz.status_code == 201

    oct_list = (
        await async_client.get(
            "/api/v1/transactions",
            headers=headers,
            params={"year_month": "2026-10"},
        )
    ).json()
    nov_list = (
        await async_client.get(
            "/api/v1/transactions",
            headers=headers,
            params={"year_month": "2026-11"},
        )
    ).json()
    assert oct_list["total_count"] == 0
    assert nov_list["total_count"] == 1
    assert nov_list["items"][0]["note"] == "Midnight Nov 1 BJT"
