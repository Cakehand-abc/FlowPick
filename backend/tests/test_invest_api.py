"""Phase 5C API tests: overview, evaluate, weights, manual trades, VLM reconcile, cash buckets."""

from __future__ import annotations

from datetime import date

import pytest
from httpx import AsyncClient

from app.core.security import create_access_token
from app.models.invest import InvestLot
from app.models.user import User


@pytest.mark.asyncio
async def test_overview_auto_seeds_and_evaluate(async_client: AsyncClient, db_session) -> None:
    """GET /overview auto-seeds 6 groups & 7 funds; POST /evaluate returns COLD_START."""
    user = User(username="ov_user", password_hash="hashed", display_name="OV")
    db_session.add(user)
    await db_session.commit()
    tok = create_access_token(str(user.id))
    headers = {"Authorization": f"Bearer {tok}"}

    ov = await async_client.get("/api/v1/invest/overview", headers=headers)
    assert ov.status_code == 200
    data = ov.json()
    assert len(data["l2_metrics"]) == 6
    assert len(data["funds"]) == 7
    assert data["total_active_aum_cents"] == 0
    assert data["default_plan"]["mode"] == "NO_OP"

    ev = await async_client.post(
        "/api/v1/invest/evaluate",
        headers=headers,
        json={"new_cash_cents": 200_000},
    )
    assert ev.status_code == 200
    plan = ev.json()
    assert plan["mode"] == "COLD_START"
    assert len(plan["comparison_rows"]) == 6
    assert plan["park_cash_cents"] == 0


@pytest.mark.asyncio
async def test_group_weights_must_sum_to_10000(async_client: AsyncClient, db_session) -> None:
    """PUT /groups/weights rejects sum != 10000 with 422."""
    user = User(username="wt_user", password_hash="hashed", display_name="WT")
    db_session.add(user)
    await db_session.commit()
    tok = create_access_token(str(user.id))
    headers = {"Authorization": f"Bearer {tok}"}

    ov = await async_client.get("/api/v1/invest/overview", headers=headers)
    groups = ov.json()["l2_metrics"]
    bad_weights = [{"group_id": g["group_id"], "target_weight_bp": 1000} for g in groups]
    resp = await async_client.put(
        "/api/v1/invest/groups/weights",
        headers=headers,
        json={"weights": bad_weights},
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_manual_trade_reflects_in_overview(async_client: AsyncClient, db_session) -> None:
    """POST /trades/manual creates pending lot that immediately updates /overview effective AUM."""
    user = User(username="mt_user", password_hash="hashed", display_name="MT")
    db_session.add(user)
    await db_session.commit()
    tok = create_access_token(str(user.id))
    headers = {"Authorization": f"Bearer {tok}"}

    ov1 = await async_client.get("/api/v1/invest/overview", headers=headers)
    sp500_id = next(f["id"] for f in ov1.json()["funds"] if f["fund_code"] == "017641")

    tr = await async_client.post(
        "/api/v1/invest/trades/manual",
        headers=headers,
        json={"action": "BUY", "fund_id": sp500_id, "amount_cents": 50_000},
    )
    assert tr.status_code == 201
    assert tr.json()["status"] == "PENDING_BUY"

    ov2 = await async_client.get("/api/v1/invest/overview", headers=headers)
    assert ov2.json()["total_active_aum_cents"] == 50_000


@pytest.mark.asyncio
async def test_reconcile_screenshot_and_commit_positive_and_negative(
    async_client: AsyncClient,
    db_session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """VLM screenshot reconcile + commit handles positive & negative share diffs."""
    user = User(username="rec_user", password_hash="hashed", display_name="REC")
    db_session.add(user)
    await db_session.commit()
    tok = create_access_token(str(user.id))
    headers = {"Authorization": f"Bearer {tok}"}

    ov = await async_client.get("/api/v1/invest/overview", headers=headers)
    funds = {f["fund_code"]: f["id"] for f in ov.json()["funds"]}
    sp500_id = funds["017641"]
    csi_id = funds["000311"]

    # Seed confirmed 10000 shares for CSI300
    db_session.add(
        InvestLot(
            user_id=user.id,
            fund_id=csi_id,
            source="MANUAL",
            trade_date=date(2026, 1, 1),
            amount_cents=10_000,
            shares_1e2=10_000,
            remaining_shares_1e2=10_000,
            nav_1e4=10000,
            status="CONFIRMED",
        )
    )
    await db_session.commit()

    async def _mock_parse(image_bytes: bytes, content_type: str):
        return [
            {"fund_code": "017641", "fund_name": "摩根标普500", "actual_shares_1e2": 5000},
            {"fund_code": "000311", "fund_name": "景顺长城沪深300", "actual_shares_1e2": 7000},
        ]

    monkeypatch.setattr("app.api.v1.invest.parse_holdings_screenshot", _mock_parse)

    ss = await async_client.post(
        "/api/v1/invest/reconcile/screenshot",
        headers=headers,
        files={"file": ("holdings.png", b"fake-png-bytes", "image/png")},
    )
    assert ss.status_code == 200
    diffs = {d["fund_code"]: d for d in ss.json()["diffs"]}
    assert diffs["017641"]["diff_shares_1e2"] == 5000
    assert diffs["000311"]["diff_shares_1e2"] == -3000

    commit = await async_client.post(
        "/api/v1/invest/reconcile/commit",
        headers=headers,
        json={
            "items": [
                {"fund_id": sp500_id, "actual_shares_1e2": 5000},
                {"fund_id": csi_id, "actual_shares_1e2": 7000},
            ]
        },
    )
    assert commit.status_code == 200
    assert commit.json()["adjusted_count"] == 2

    # Positive diff on SP500 is immediately free-sellable
    ov2 = await async_client.get("/api/v1/invest/overview", headers=headers)
    sp_out = next(f for f in ov2.json()["funds"] if f["fund_code"] == "017641")
    csi_out = next(f for f in ov2.json()["funds"] if f["fund_code"] == "000311")
    assert sp_out["confirmed_shares_1e2"] == 5000
    assert sp_out["sellable_free_value_cents"] == 5000
    assert csi_out["confirmed_shares_1e2"] == 7000


@pytest.mark.asyncio
async def test_cash_buckets_crud_and_isolation(async_client: AsyncClient, db_session) -> None:
    """Cash buckets CRUD and cross-user 404 isolation."""
    u1 = User(username="cb_1", password_hash="hashed", display_name="CB1")
    u2 = User(username="cb_2", password_hash="hashed", display_name="CB2")
    db_session.add_all([u1, u2])
    await db_session.commit()
    h1 = {"Authorization": f"Bearer {create_access_token(str(u1.id))}"}
    h2 = {"Authorization": f"Bearer {create_access_token(str(u2.id))}"}

    c = await async_client.post(
        "/api/v1/invest/cash-buckets",
        headers=h1,
        json={
            "name": "旅行专款",
            "bucket_type": "SHORT_TERM_BUDGET",
            "current_cents": 100_000,
            "target_cents": 500_000,
            "liquidity_note": "日本",
        },
    )
    assert c.status_code == 201
    bid = c.json()["id"]

    # User 2 cannot patch or delete User 1's bucket
    p2 = await async_client.patch(
        f"/api/v1/invest/cash-buckets/{bid}",
        headers=h2,
        json={"current_cents": 200_000},
    )
    assert p2.status_code == 404

    d2 = await async_client.delete(f"/api/v1/invest/cash-buckets/{bid}", headers=h2)
    assert d2.status_code == 404


@pytest.mark.asyncio
async def test_group_weights_rejects_duplicate_and_partial(
    async_client: AsyncClient, db_session
) -> None:
    """PUT /groups/weights rejects duplicate group_id or missing groups with 422."""
    user = User(username="wt_dup", password_hash="hashed", display_name="WTD")
    db_session.add(user)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}

    ov = await async_client.get("/api/v1/invest/overview", headers=headers)
    groups = ov.json()["l2_metrics"]

    # Duplicate group_id summing to 10000
    dup = [
        {"group_id": groups[0]["group_id"], "target_weight_bp": 5000},
        {"group_id": groups[0]["group_id"], "target_weight_bp": 5000},
    ]
    r_dup = await async_client.put(
        "/api/v1/invest/groups/weights", headers=headers, json={"weights": dup}
    )
    assert r_dup.status_code == 422

    # Partial (missing groups) summing to 10000
    partial = [{"group_id": groups[0]["group_id"], "target_weight_bp": 10000}]
    r_part = await async_client.put(
        "/api/v1/invest/groups/weights", headers=headers, json={"weights": partial}
    )
    assert r_part.status_code == 422


@pytest.mark.asyncio
async def test_manual_confirmed_sell_deducts_fifo(async_client: AsyncClient, db_session) -> None:
    """POST /trades/manual with already_confirmed=True & SELL deducts FIFO from CONFIRMED lots."""
    user = User(username="fifo_sell", password_hash="hashed", display_name="FS")
    db_session.add(user)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}

    ov = await async_client.get("/api/v1/invest/overview", headers=headers)
    csi_id = next(f["id"] for f in ov.json()["funds"] if f["fund_code"] == "000311")

    lot = InvestLot(
        user_id=user.id,
        fund_id=csi_id,
        source="MANUAL",
        trade_date=date(2026, 1, 1),
        amount_cents=10_000,
        shares_1e2=10_000,
        remaining_shares_1e2=10_000,
        nav_1e4=10000,
        status="CONFIRMED",
    )
    db_session.add(lot)
    await db_session.commit()

    resp = await async_client.post(
        "/api/v1/invest/trades/manual",
        headers=headers,
        json={
            "action": "SELL",
            "fund_id": csi_id,
            "amount_cents": 4_000,
            "already_confirmed": True,
        },
    )
    assert resp.status_code == 201
    await db_session.refresh(lot)
    assert lot.remaining_shares_1e2 == 6_000


@pytest.mark.asyncio
async def test_reconcile_screenshot_handles_dirty_fields(
    async_client: AsyncClient,
    db_session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dirty VLM actual_shares_1e2 (comma string, negative) is safely parsed without 500."""
    user = User(username="rec_dirty", password_hash="hashed", display_name="RD")
    db_session.add(user)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}
    await async_client.get("/api/v1/invest/overview", headers=headers)

    async def _dirty_parse(image_bytes: bytes, content_type: str):
        return [
            {"fund_code": "017641", "fund_name": "标普500", "actual_shares_1e2": "1,234"},
            {"fund_code": "000311", "fund_name": "沪深300", "actual_shares_1e2": -50},
        ]

    monkeypatch.setattr("app.api.v1.invest.parse_holdings_screenshot", _dirty_parse)
    ss = await async_client.post(
        "/api/v1/invest/reconcile/screenshot",
        headers=headers,
        files={"file": ("h.png", b"png", "image/png")},
    )
    assert ss.status_code == 200
    diffs = {d["fund_code"]: d for d in ss.json()["diffs"]}
    assert diffs["017641"]["actual_shares_1e2"] == 1234
    assert diffs["000311"]["actual_shares_1e2"] == 0


@pytest.mark.asyncio
async def test_device_trust_and_auto_login(async_client: AsyncClient, db_session) -> None:
    """Trusted device can auto-login via device_id; untrusted device gets 401."""
    bad = await async_client.post(
        "/api/v1/auth/device-login",
        json={"device_id": "unknown-device-999"},
    )
    assert bad.status_code == 401

    user = User(username="dev_user", password_hash="hashed", display_name="Dev")
    db_session.add(user)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}

    trust = await async_client.post(
        "/api/v1/auth/trust-device",
        headers=headers,
        json={"device_id": "android-abc-123", "label": "Phone"},
    )
    assert trust.status_code == 204

    ok = await async_client.post(
        "/api/v1/auth/device-login",
        json={"device_id": "android-abc-123"},
    )
    assert ok.status_code == 200
    assert ok.json()["user"]["username"] == "dev_user"


@pytest.mark.asyncio
async def test_fund_pnl_and_strategy_rule_trigger(
    async_client: AsyncClient,
    db_session,
) -> None:
    """Overview computes fund PnL and triggers TAKE_PROFIT strategy rules accurately."""
    from app.models.invest import InvestNavHistory

    user = User(username="strat_user", password_hash="hashed", display_name="Strat")
    db_session.add(user)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}

    ov = await async_client.get("/api/v1/invest/overview", headers=headers)
    sp500_id = next(f["id"] for f in ov.json()["funds"] if f["fund_code"] == "017641")

    # Confirmed 10000 shares cost 10000 cents (nav=1.0000), latest NAV moves to 1.2000 (+20%)
    db_session.add(
        InvestLot(
            user_id=user.id,
            fund_id=sp500_id,
            source="MANUAL",
            trade_date=date(2026, 1, 1),
            amount_cents=10_000,
            shares_1e2=10_000,
            remaining_shares_1e2=10_000,
            nav_1e4=10000,
            status="CONFIRMED",
        )
    )
    db_session.add(
        InvestNavHistory(
            fund_code="017641",
            nav_date=date(2026, 3, 5),
            nav_1e4=12000,
        )
    )
    await db_session.commit()

    rule_resp = await async_client.post(
        "/api/v1/invest/strategy-rules",
        headers=headers,
        json={
            "fund_id": sp500_id,
            "rule_type": "TAKE_PROFIT",
            "trigger_return_bp": 1500,
            "action_mode": "PERCENT",
            "action_value": 50,
            "note": "止盈半仓",
        },
    )
    assert rule_resp.status_code == 201
    rule_id = rule_resp.json()["id"]

    ov2 = await async_client.get("/api/v1/invest/overview", headers=headers)
    assert ov2.status_code == 200
    data = ov2.json()
    assert data["total_cost_cents"] == 10_000
    assert data["total_unrealized_pnl_cents"] == 2_000
    sp = next(f for f in data["funds"] if f["id"] == sp500_id)
    assert sp["unrealized_pnl_bp"] == 2000
    assert len(data["strategy_rules"]) == 1
    assert data["strategy_rules"][0]["triggered"] is True

    del_resp = await async_client.delete(
        f"/api/v1/invest/strategy-rules/{rule_id}", headers=headers
    )
    assert del_resp.status_code == 204


@pytest.mark.asyncio
async def test_v21_milestones_dca_suggest_and_legacy_pnl_isolation(
    async_client: AsyncClient,
    db_session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Milestones, DCA suggester & LEGACY_HOLD isolation from main portfolio cost/PnL."""

    async def _noop_sync(*_args, **_kwargs) -> int:
        return 0

    monkeypatch.setattr("app.api.v1.invest.sync_single_fund_nav", _noop_sync)

    user = User(username="v21_user", password_hash="hashed", display_name="V21")
    db_session.add(user)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}

    # Initialize seed and create a LEGACY_HOLD fund with confirmed cost=10,000, NAV=1.0000
    ov0 = await async_client.get("/api/v1/invest/overview", headers=headers)
    assert ov0.status_code == 200
    leg_resp = await async_client.post(
        "/api/v1/invest/funds",
        headers=headers,
        json={
            "group_id": None,
            "fund_code": "999001",
            "fund_name": "测试遗留隔离基金",
            "status": "LEGACY_HOLD",
        },
    )
    assert leg_resp.status_code == 201
    leg_id = leg_resp.json()["id"]

    db_session.add(
        InvestLot(
            user_id=user.id,
            fund_id=leg_id,
            source="MANUAL",
            trade_date=date(2026, 1, 1),
            confirm_date=date(2026, 1, 2),
            amount_cents=10_000,
            shares_1e2=10_000,
            remaining_shares_1e2=10_000,
            nav_1e4=10000,
            status="CONFIRMED",
        )
    )
    await db_session.commit()

    ov1 = await async_client.get("/api/v1/invest/overview", headers=headers)
    assert ov1.status_code == 200
    d1 = ov1.json()
    assert d1["legacy_ignored_aum_cents"] == 10_000
    assert d1["total_active_aum_cents"] == 0
    assert d1["total_cost_cents"] == 0
    assert d1["total_unrealized_pnl_cents"] == 0

    m_resp = await async_client.post(
        "/api/v1/invest/milestones/simulate",
        headers=headers,
        json={"annual_return_bp": 720, "monthly_contribution_cents": 200_000},
    )
    assert m_resp.status_code == 200
    m_data = m_resp.json()
    assert len(m_data["items"]) == 4
    assert m_data["items"][0]["months_needed"] > 0
    assert m_data["items"][0]["compound_gain_cents"] > 0

    s_resp = await async_client.post(
        "/api/v1/invest/dca-schedules/suggest",
        headers=headers,
        json={"monthly_budget_cents": 300_000},
    )
    assert s_resp.status_code == 200
    s_data = s_resp.json()
    assert len(s_data["items"]) >= 6
    assert any("QDII" in w for w in s_data["warnings"])


@pytest.mark.asyncio
async def test_legacy_fund_without_group_cannot_activate(
    async_client: AsyncClient,
    db_session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Enabling a LEGACY_HOLD fund with group_id=None must fail with 422."""

    async def _noop_sync(*_args, **_kwargs) -> int:
        return 0

    monkeypatch.setattr("app.api.v1.invest.sync_single_fund_nav", _noop_sync)

    user = User(username="orphan_leg", password_hash="hashed", display_name="Orphan")
    db_session.add(user)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}

    create_resp = await async_client.post(
        "/api/v1/invest/funds",
        headers=headers,
        json={
            "group_id": None,
            "fund_code": "999002",
            "fund_name": "无分组遗留基金",
            "status": "LEGACY_HOLD",
        },
    )
    assert create_resp.status_code == 201
    fund_id = create_resp.json()["id"]

    patch_resp = await async_client.patch(
        f"/api/v1/invest/funds/{fund_id}",
        headers=headers,
        json={"status": "ACTIVE"},
    )
    assert patch_resp.status_code == 422


@pytest.mark.asyncio
async def test_delete_fund_and_recap_notification_blocked(
    async_client: AsyncClient,
    db_session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DELETE /funds/{id} deletes fund cleanly and recap alerts return None."""
    from app.services.email_parser import parse_candidate

    async def _noop_sync(*_args, **_kwargs) -> int:
        return 0

    monkeypatch.setattr("app.api.v1.invest.sync_single_fund_nav", _noop_sync)

    recap = await parse_candidate(
        "支付宝交易提醒",
        "您昨日通过银行卡累计消费人民币128.50元，点击查看账单汇总",
    )
    assert recap is None

    user = User(username="del_fund_u", password_hash="hashed", display_name="DelFund")
    db_session.add(user)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}

    create_resp = await async_client.post(
        "/api/v1/invest/funds",
        headers=headers,
        json={
            "group_id": None,
            "fund_code": "999003",
            "fund_name": "待删测试基金",
            "status": "LEGACY_HOLD",
        },
    )
    assert create_resp.status_code == 201
    fid = create_resp.json()["id"]

    del_resp = await async_client.delete(f"/api/v1/invest/funds/{fid}", headers=headers)
    assert del_resp.status_code == 204
    del_again = await async_client.delete(f"/api/v1/invest/funds/{fid}", headers=headers)
    assert del_again.status_code == 404


@pytest.mark.asyncio
async def test_vlm_model_separation_and_invest_exclusion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fund DCA messages do not book daily expenses and VLM uses VLM_MODEL over LLM_MODEL."""
    from app.core.config import settings
    from app.services.email_parser import parse_candidate
    from app.services.invest.reconcile import parse_holdings_screenshot

    invest_msg = await parse_candidate(
        "招商银行通知",
        "您尾号0453的储蓄卡基金定投扣款人民币100.00元",
    )
    assert invest_msg is None

    captured_models: list[str] = []

    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            content = (
                '[{"fund_code":"017641","fund_name":"标普","actual_shares_1e2":1000}]'
            )
            return {"choices": [{"message": {"content": content}}]}

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> None:
            return None

        async def post(self, _url: str, *, json: dict, **_kwargs):
            captured_models.append(json["model"])
            return _FakeResp()

    monkeypatch.setattr(settings, "LLM_API_BASE_URL", "https://example.com/v1")
    monkeypatch.setattr(settings, "LLM_API_KEY", "k-test")
    monkeypatch.setattr(settings, "LLM_MODEL", "deepseek-v4.1-flash")
    monkeypatch.setattr(settings, "VLM_MODEL", "qwen3-vl-plus")
    monkeypatch.setattr("app.services.invest.reconcile.httpx.AsyncClient", _FakeClient)

    rows = await parse_holdings_screenshot(b"fake-img", "image/png")
    assert len(rows) == 1
    assert captured_models == ["qwen3-vl-plus"]


@pytest.mark.asyncio
async def test_reconcile_amount_and_profit_mode(
    async_client: AsyncClient,
    db_session,
) -> None:
    """Reconcile computes shares from NAV and cost from value-profit without manual share input."""
    from sqlalchemy import select

    from app.models.invest import InvestNavHistory
    from app.services.invest.reconcile import build_reconcile_diffs

    user = User(username="rec_amt_user", password_hash="hashed", display_name="RA")
    db_session.add(user)
    await db_session.commit()
    tok = create_access_token(str(user.id))
    headers = {"Authorization": f"Bearer {tok}"}

    ov = await async_client.get("/api/v1/invest/overview", headers=headers)
    assert ov.status_code == 200
    sp500 = next(f for f in ov.json()["funds"] if f["fund_code"] == "017641")
    fund_id = sp500["id"]

    existing_nav = await db_session.scalar(
        select(InvestNavHistory).where(
            InvestNavHistory.fund_code == "017641",
            InvestNavHistory.nav_date == date(2026, 12, 4),
        )
    )
    if existing_nav is None:
        db_session.add(
            InvestNavHistory(
                fund_code="017641",
                nav_date=date(2026, 12, 4),
                nav_1e4=12500,  # 1.2500 per share
            )
        )
        await db_session.commit()

    diffs = await build_reconcile_diffs(
        db_session,
        user.id,
        [
            {
                "fund_code": "017641",
                "fund_name": "摩根标普500指数(QDII)A",
                "actual_shares_1e2": None,
                "actual_value_cents": 25000,  # 250.00 yuan -> 200.00 shares at nav 1.2500
                "holding_profit_cents": 1500,  # +15.00 yuan -> cost 235.00 yuan
            }
        ],
    )
    assert len(diffs) == 1
    assert diffs[0].matched is True
    assert diffs[0].actual_shares_1e2 == 20000
    assert diffs[0].actual_value_cents == 25000
    assert diffs[0].actual_cost_cents == 23500

    res = await async_client.post(
        "/api/v1/invest/reconcile/commit",
        headers=headers,
        json={
            "items": [
                {
                    "fund_id": fund_id,
                    "actual_value_cents": 25000,
                    "actual_cost_cents": 23500,
                }
            ]
        },
    )
    assert res.status_code == 200
    assert res.json()["adjusted_count"] == 1

    ov2 = await async_client.get("/api/v1/invest/overview", headers=headers)
    assert ov2.status_code == 200
    f2 = next(f for f in ov2.json()["funds"] if f["id"] == fund_id)
    assert f2["confirmed_shares_1e2"] == 20000
    assert f2["cost_cents"] == 23500


@pytest.mark.asyncio
async def test_fuzzy_match_and_auto_create_missing_fund(
    async_client: AsyncClient,
    db_session,
) -> None:
    """Screenshot reconcile matches suffix variants and auto-creates unseen funds."""
    from app.services.invest.reconcile import build_reconcile_diffs

    user = User(username="fuzzy_user", password_hash="hashed", display_name="FZ")
    db_session.add(user)
    await db_session.commit()
    tok = create_access_token(str(user.id))
    headers = {"Authorization": f"Bearer {tok}"}

    ov = await async_client.get("/api/v1/invest/overview", headers=headers)
    assert ov.status_code == 200

    diffs = await build_reconcile_diffs(
        db_session,
        user.id,
        [
            {
                "fund_code": None,
                "fund_name": "摩根纳斯达克100指数(QDII)人民币A",
                "actual_value_cents": 3008,
                "holding_profit_cents": 8,
            },
            {
                "fund_code": None,
                "fund_name": "易方达中证红利低波动ETF联接发起式A",
                "actual_value_cents": 9034,
                "holding_profit_cents": 34,
            },
            {
                "fund_code": None,
                "fund_name": "华夏沪深300ETF联接A",
                "actual_value_cents": 29949,
                "holding_profit_cents": -51,
            },
        ],
        auto_create=True,
    )
    assert len(diffs) == 3
    assert diffs[0].matched is True and diffs[0].fund_code == "019172"
    assert diffs[0].auto_created is False
    assert diffs[1].matched is True and diffs[1].fund_code == "020602"
    assert diffs[1].auto_created is False
    assert diffs[2].matched is True and diffs[2].fund_code == "000051"
    assert diffs[2].auto_created is True

    ov_after = await async_client.get("/api/v1/invest/overview", headers=headers)
    codes = {f["fund_code"]: f for f in ov_after.json()["funds"]}
    assert "000051" in codes
    assert codes["000051"]["group_code"] == "CN_CSI300"


@pytest.mark.asyncio
async def test_dca_screenshot_import_and_custom_group(
    async_client: AsyncClient,
    db_session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DCA screenshot preview auto-creates fund, commits plans, and creates custom groups."""
    user = User(username="dca_img_u", password_hash="hashed", display_name="DI")
    db_session.add(user)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}

    # 1. Custom invest group
    grp_resp = await async_client.post(
        "/api/v1/invest/groups",
        headers=headers,
        json={"asset_class": "EQUITY", "name": "消费医疗", "target_weight_bp": 0},
    )
    assert grp_resp.status_code == 201
    assert grp_resp.json()["name"] == "消费医疗"

    # 2. Mock parse_dca_screenshot
    async def _fake_parse_dca(*_args, **_kwargs):
        return [
            {
                "fund_code": None,
                "fund_name": "华夏沪深300ETF联接A",
                "group_code": "CN_CSI300",
                "amount_cents": 10000,
                "frequency": "BIWEEKLY",
                "anchor_date": "2026-12-17",
                "schedule_days": [],
                "weekday": 4,
                "raw_freq_text": "每2周周四定投",
                "is_paused": False,
            },
            {
                "fund_code": "017641",
                "fund_name": "摩根标普500指数(QDII)人民币A",
                "group_code": "US_SP500",
                "amount_cents": 1000,
                "frequency": "TRADING_DAILY",
                "anchor_date": None,
                "schedule_days": [],
                "weekday": None,
                "raw_freq_text": "每天定投",
                "is_paused": False,
            },
            {
                "fund_code": None,
                "fund_name": "广发中债1-3年农发债指数A",
                "group_code": "BOND",
                "amount_cents": 10000,
                "frequency": "MONTHLY_DAYS",
                "anchor_date": None,
                "schedule_days": [7],
                "weekday": None,
                "raw_freq_text": "每月7日定投",
                "is_paused": False,
            },
            {
                "fund_code": None,
                "fund_name": "已暂停计划",
                "amount_cents": 5000,
                "frequency": "TRADING_DAILY",
                "is_paused": True,
            },
        ]

    monkeypatch.setattr("app.api.v1.invest.parse_dca_screenshot", _fake_parse_dca)
    prev_resp = await async_client.post(
        "/api/v1/invest/dca-schedules/import-screenshot",
        headers=headers,
        files={"file": ("dca.jpg", b"fake-jpeg-bytes", "image/jpeg")},
    )
    assert prev_resp.status_code == 200
    preview_items = prev_resp.json()["items"]
    assert len(preview_items) == 3
    assert preview_items[0]["auto_created"] is True
    assert preview_items[0]["fund_code"] == "000051"
    assert preview_items[0]["anchor_date"] == "2026-12-17"
    assert preview_items[2]["schedule_days"] == [7]

    commit_resp = await async_client.post(
        "/api/v1/invest/dca-schedules/import-commit",
        headers=headers,
        json={
            "items": [
                {
                    "fund_id": it["fund_id"],
                    "amount_cents": it["amount_cents"],
                    "frequency": it["frequency"],
                    "anchor_date": it["anchor_date"],
                    "schedule_days": it["schedule_days"],
                    "match_keyword": it["match_keyword"],
                }
                for it in preview_items
            ]
        },
    )
    assert commit_resp.status_code == 200
    assert commit_resp.json()["created_count"] == 3
    assert commit_resp.json()["updated_count"] == 0

    scheds_resp = await async_client.get("/api/v1/invest/dca-schedules", headers=headers)
    assert len(scheds_resp.json()) == 3


@pytest.mark.asyncio
async def test_resolve_fund_rejects_cross_company_code_hallucination(
    async_client: AsyncClient,
    db_session,
) -> None:
    """Brand mismatch between VLM fund_code hint (000311) and fund_name (华夏) must not alias."""
    from app.services.invest.reconcile import resolve_or_create_fund

    user = User(username="brand_guard_u", password_hash="hashed", display_name="BG")
    db_session.add(user)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}
    await async_client.get("/api/v1/invest/overview", headers=headers)

    fund, created = await resolve_or_create_fund(
        db_session,
        user.id,
        fund_code="000311",
        fund_name="华夏沪深300ETF联接A",
        auto_create=True,
    )
    assert fund is not None
    assert created is True
    assert fund.fund_code == "000051"
    assert "华夏" in fund.fund_name
