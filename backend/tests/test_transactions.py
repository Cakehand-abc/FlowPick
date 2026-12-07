import uuid

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import create_access_token, hash_password
from app.models.account import Account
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


async def test_cross_user_isolation_and_client_tx_id_conflict(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers1 = await _auth_headers(async_client, db_session)
    acc1 = (await async_client.get("/api/v1/accounts", headers=headers1)).json()["items"][0]
    exp_cat = next(
        c
        for c in (await async_client.get("/api/v1/categories", headers=headers1)).json()
        if c["type"] == "expense"
    )
    custom_cat = (
        await async_client.post(
            "/api/v1/categories",
            headers=headers1,
            json={"type": "expense", "name": "专属分类", "icon": "food"},
        )
    ).json()

    shared_uuid = str(uuid.uuid4())
    tx1 = (
        await async_client.post(
            "/api/v1/transactions",
            headers=headers1,
            json={
                "client_tx_id": shared_uuid,
                "type": "expense",
                "amount_cents": 1200,
                "account_id": acc1["id"],
                "category_id": exp_cat["id"],
                "note": "Owner tx",
            },
        )
    ).json()

    # Create a second user directly in test session
    user2 = User(
        username="other_user",
        password_hash=hash_password("other-pass-123"),
        display_name="Other",
        is_active=True,
    )
    db_session.add(user2)
    await db_session.flush()
    db_session.add(Ledger(owner_id=user2.id, name="Other Ledger", currency="CNY", is_default=True))
    acc2 = Account(user_id=user2.id, name="Other Wallet", type="cash", balance_cents=0)
    db_session.add(acc2)
    await db_session.flush()

    headers2 = {"Authorization": f"Bearer {create_access_token(user2.id)}"}

    assert (
        await async_client.get(f"/api/v1/transactions/{tx1['id']}", headers=headers2)
    ).status_code == 404
    assert (
        await async_client.patch(
            f"/api/v1/transactions/{tx1['id']}",
            headers=headers2,
            json={"note": "hack"},
        )
    ).status_code == 404
    assert (
        await async_client.delete(f"/api/v1/transactions/{tx1['id']}", headers=headers2)
    ).status_code == 404
    assert (
        await async_client.patch(
            f"/api/v1/accounts/{acc1['id']}",
            headers=headers2,
            json={"name": "hack"},
        )
    ).status_code == 404
    assert (
        await async_client.patch(
            f"/api/v1/categories/{custom_cat['id']}",
            headers=headers2,
            json={"name": "hack"},
        )
    ).status_code == 404

    # Reusing user1's client_tx_id as user2 must return 409 Conflict
    r_conflict = await async_client.post(
        "/api/v1/transactions",
        headers=headers2,
        json={
            "client_tx_id": shared_uuid,
            "type": "expense",
            "amount_cents": 500,
            "account_id": acc2.id,
            "category_id": exp_cat["id"],
        },
    )
    assert r_conflict.status_code == 409


async def test_get_single_transaction_and_list_filters(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _auth_headers(async_client, db_session)
    accounts = (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"]
    acc1, acc2 = accounts[0], accounts[1]
    cats = (await async_client.get("/api/v1/categories", headers=headers)).json()
    exp_cat = next(c for c in cats if c["type"] == "expense")
    inc_cat = next(c for c in cats if c["type"] == "income")

    t1 = (
        await async_client.post(
            "/api/v1/transactions",
            headers=headers,
            json={
                "client_tx_id": str(uuid.uuid4()),
                "type": "expense",
                "amount_cents": 1000,
                "account_id": acc1["id"],
                "category_id": exp_cat["id"],
                "occurred_at": "2026-11-05T10:00:00Z",
                "note": "100% pure juice",
            },
        )
    ).json()
    t2 = (
        await async_client.post(
            "/api/v1/transactions",
            headers=headers,
            json={
                "client_tx_id": str(uuid.uuid4()),
                "type": "income",
                "amount_cents": 5000,
                "account_id": acc1["id"],
                "category_id": inc_cat["id"],
                "occurred_at": "2026-11-06T10:00:00Z",
                "note": "Bonus",
            },
        )
    ).json()
    t3 = (
        await async_client.post(
            "/api/v1/transactions",
            headers=headers,
            json={
                "client_tx_id": str(uuid.uuid4()),
                "type": "transfer",
                "amount_cents": 2000,
                "account_id": acc1["id"],
                "target_account_id": acc2["id"],
                "occurred_at": "2026-11-07T10:00:00Z",
                "note": "To Alipay",
            },
        )
    ).json()

    # Single GET
    g1 = await async_client.get(f"/api/v1/transactions/{t1['id']}", headers=headers)
    assert g1.status_code == 200
    assert g1.json()["note"] == "100% pure juice"
    assert (
        await async_client.get("/api/v1/transactions/999999", headers=headers)
    ).status_code == 404

    # Filter by keyword with literal '%'
    kw_resp = (
        await async_client.get(
            "/api/v1/transactions",
            headers=headers,
            params={"year_month": "2026-11", "keyword": "100%"},
        )
    ).json()
    assert kw_resp["total_count"] == 1
    assert kw_resp["items"][0]["id"] == t1["id"]

    # Filter by account_id matching target_account_id on transfer
    acc2_resp = (
        await async_client.get(
            "/api/v1/transactions",
            headers=headers,
            params={"year_month": "2026-11", "account_id": acc2["id"]},
        )
    ).json()
    assert acc2_resp["total_count"] == 1
    assert acc2_resp["items"][0]["id"] == t3["id"]

    # Filter by type & category_id
    inc_resp = (
        await async_client.get(
            "/api/v1/transactions",
            headers=headers,
            params={"year_month": "2026-11", "type": "income", "category_id": inc_cat["id"]},
        )
    ).json()
    assert inc_resp["total_count"] == 1
    assert inc_resp["items"][0]["id"] == t2["id"]

    # Pagination
    page = (
        await async_client.get(
            "/api/v1/transactions",
            headers=headers,
            params={"year_month": "2026-11", "limit": 1, "offset": 1},
        )
    ).json()
    assert page["total_count"] == 3
    assert len(page["items"]) == 1
    assert page["items"][0]["id"] == t2["id"]

    # Deleted tx returns 404 on single GET
    await async_client.delete(f"/api/v1/transactions/{t1['id']}", headers=headers)
    assert (
        await async_client.get(f"/api/v1/transactions/{t1['id']}", headers=headers)
    ).status_code == 404


async def test_patch_explicit_null_and_archived_category_edit(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await _auth_headers(async_client, db_session)

    # Account with card_last4 -> explicit null clears card_last4, null name -> 422
    acc = (
        await async_client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"name": "测试卡", "type": "bank", "card_last4": "6688"},
        )
    ).json()
    assert acc["card_last4"] == "6688"

    clear_card = await async_client.patch(
        f"/api/v1/accounts/{acc['id']}",
        headers=headers,
        json={"card_last4": None},
    )
    assert clear_card.status_code == 200
    assert clear_card.json()["card_last4"] is None

    null_acc_name = await async_client.patch(
        f"/api/v1/accounts/{acc['id']}",
        headers=headers,
        json={"name": None},
    )
    assert null_acc_name.status_code == 422

    # Custom category -> null name -> 422
    cat = (
        await async_client.post(
            "/api/v1/categories",
            headers=headers,
            json={"type": "expense", "name": "临时分类", "icon": "food"},
        )
    ).json()
    null_cat_name = await async_client.patch(
        f"/api/v1/categories/{cat['id']}",
        headers=headers,
        json={"name": None},
    )
    assert null_cat_name.status_code == 422

    # Record tx under custom category, archive category, then edit tx note & amount
    tx = (
        await async_client.post(
            "/api/v1/transactions",
            headers=headers,
            json={
                "client_tx_id": str(uuid.uuid4()),
                "type": "expense",
                "amount_cents": 800,
                "account_id": acc["id"],
                "category_id": cat["id"],
                "note": "before archive",
            },
        )
    ).json()

    arch_resp = await async_client.patch(
        f"/api/v1/categories/{cat['id']}",
        headers=headers,
        json={"is_archived": True},
    )
    assert arch_resp.status_code == 200

    edit_after_arch = await async_client.patch(
        f"/api/v1/transactions/{tx['id']}",
        headers=headers,
        json={"amount_cents": 1200, "note": "after archive"},
    )
    assert edit_after_arch.status_code == 200
    assert edit_after_arch.json()["amount_cents"] == 1200
    assert edit_after_arch.json()["note"] == "after archive"


async def test_calibrate_account_balance_creates_income_or_expense(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """Calibrating an account balance books the diff as income/expense and updates balance."""
    headers = await _auth_headers(async_client, db_session)

    zhao = (
        await async_client.post(
            "/api/v1/accounts",
            headers=headers,
            json={"name": "朝朝宝", "type": "other", "balance_cents": 249449},
        )
    ).json()

    # Positive diff -> +734 cents income
    pos = await async_client.post(
        f"/api/v1/accounts/{zhao['id']}/calibrate",
        headers=headers,
        json={"actual_balance_cents": 250183},
    )
    assert pos.status_code == 200
    pos_body = pos.json()
    assert pos_body["diff_cents"] == 734
    assert pos_body["transaction_id"] is not None
    assert pos_body["account"]["balance_cents"] == 250183

    # Zero diff -> no-op
    noop = await async_client.post(
        f"/api/v1/accounts/{zhao['id']}/calibrate",
        headers=headers,
        json={"actual_balance_cents": 250183},
    )
    assert noop.status_code == 200
    assert noop.json()["diff_cents"] == 0
    assert noop.json()["transaction_id"] is None

    # Negative diff -> -183 cents expense
    neg = await async_client.post(
        f"/api/v1/accounts/{zhao['id']}/calibrate",
        headers=headers,
        json={"actual_balance_cents": 250000, "note": "人工扣减"},
    )
    assert neg.status_code == 200
    neg_body = neg.json()
    assert neg_body["diff_cents"] == -183
    assert neg_body["transaction_id"] is not None
    assert neg_body["account"]["balance_cents"] == 250000
