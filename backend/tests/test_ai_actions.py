"""Tests for two-step AI natural-language-to-action parsing and execution."""

from __future__ import annotations

import json
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import create_access_token
from app.models.account import Account
from app.models.category import Category
from app.models.ledger import Ledger
from app.models.user import User
from app.services import ai_action_service


@pytest.mark.asyncio
async def test_ai_actions_parse_and_execute_full_flow(
    async_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user = User(
        username=f"ai_user_{uuid.uuid4().hex[:8]}",
        password_hash="hashed",
        display_name="AI User",
    )
    db_session.add(user)
    await db_session.flush()

    ledger = Ledger(owner_id=user.id, name="日常账本", is_default=True)
    acc = Account(user_id=user.id, name="微信零钱", type="wechat", balance_cents=10000)
    cat = Category(user_id=user.id, type="expense", name="餐饮", icon="food")
    db_session.add_all([ledger, acc, cat])
    await db_session.commit()
    await db_session.refresh(acc)
    await db_session.refresh(cat)

    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}
    ov = await async_client.get("/api/v1/invest/overview", headers=headers)
    assert ov.status_code == 200
    funds_by_code = {f["fund_code"]: f["id"] for f in ov.json()["funds"]}
    sp500_id = funds_by_code["017641"]
    csi300_id = funds_by_code["000311"]

    mocked_llm = {
        "reply": "已识别 4 项操作（包含 1 项删除操作），请确认后执行。",
        "actions": [
            {
                "action_type": "create_transaction",
                "summary": "微信在瑞幸咖啡支出 ¥18.50",
                "risk_level": "normal",
                "params": {
                    "type": "expense",
                    "amount_cents": 1850,
                    "account_id": acc.id,
                    "category_id": cat.id,
                    "note": "瑞幸咖啡",
                },
            },
            {
                "action_type": "adjust_fund_holding",
                "summary": "调整标普500份额为 100.00 份",
                "risk_level": "normal",
                "params": {
                    "fund_id": sp500_id,
                    "actual_shares_1e2": 10000,
                    "actual_cost_cents": 12000,
                },
            },
            {
                "action_type": "upsert_strategy_rule",
                "summary": "设置标普500涨超 15% 止盈卖出 50%",
                "risk_level": "normal",
                "params": {
                    "fund_id": sp500_id,
                    "rule_type": "TAKE_PROFIT",
                    "trigger_return_bp": 1500,
                    "action_mode": "PERCENT",
                    "action_value": 50,
                    "note": "AI配置止盈",
                },
            },
            {
                "action_type": "delete_fund",
                "summary": "删除景顺长城沪深300指数增强A",
                "risk_level": "normal",
                "params": {"fund_id": csi300_id},
            },
        ],
    }

    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"choices": [{"message": {"content": json.dumps(mocked_llm)}}]}

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> None:
            return None

        async def post(self, _url: str, **_kwargs):
            return _FakeResp()

    monkeypatch.setattr(settings, "LLM_API_BASE_URL", "https://example.com/v1")
    monkeypatch.setattr(settings, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(settings, "LLM_MODEL", "deepseek-v4.1-flash")
    monkeypatch.setattr(ai_action_service.httpx, "AsyncClient", _FakeClient)

    parse_resp = await async_client.post(
        "/api/v1/ai-actions/parse",
        headers=headers,
        json={
            "text": (
                "在瑞幸咖啡花了18.5元，把标普500调成100份并设置涨15%止盈50%，"
                "顺便删掉景顺沪深300"
            )
        },
    )
    assert parse_resp.status_code == 200
    parsed = parse_resp.json()
    assert len(parsed["actions"]) == 4
    assert parsed["actions"][3]["risk_level"] == "danger"

    exec_resp = await async_client.post(
        "/api/v1/ai-actions/execute",
        headers=headers,
        json={"actions": parsed["actions"]},
    )
    assert exec_resp.status_code == 200
    exec_data = exec_resp.json()
    assert exec_data["executed_count"] == 4
    assert all(r["ok"] for r in exec_data["results"])

    acc_after = (await async_client.get("/api/v1/accounts", headers=headers)).json()["items"]
    assert acc_after[0]["balance_cents"] == 8150

    ov_after = (await async_client.get("/api/v1/invest/overview", headers=headers)).json()
    codes_after = {f["fund_code"]: f for f in ov_after["funds"]}
    assert "000311" not in codes_after
    assert codes_after["017641"]["confirmed_shares_1e2"] == 10000
    assert len(ov_after["strategy_rules"]) == 1
    assert ov_after["strategy_rules"][0]["trigger_return_bp"] == 1500


@pytest.mark.asyncio
async def test_ai_actions_delete_and_clear_transactions(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    from datetime import datetime

    from app.core.constants import SHANGHAI_TZ
    from app.models.transaction import Transaction

    user = User(
        username=f"ai_clear_{uuid.uuid4().hex[:8]}",
        password_hash="hashed",
        display_name="AI Clear User",
    )
    db_session.add(user)
    await db_session.flush()

    ledger = Ledger(owner_id=user.id, name="日常账本", is_default=True)
    acc = Account(user_id=user.id, name="支付宝", type="alipay", balance_cents=-5000)
    cat = Category(user_id=user.id, type="expense", name="餐饮", icon="food")
    db_session.add_all([ledger, acc, cat])
    await db_session.flush()

    t1 = Transaction(
        client_tx_id=uuid.uuid4(),
        ledger_id=ledger.id,
        user_id=user.id,
        account_id=acc.id,
        category_id=cat.id,
        type="expense",
        amount_cents=2000,
        occurred_at=datetime(2026, 12, 5, 12, 0, 0, tzinfo=SHANGHAI_TZ),
        note="午饭",
    )
    t2 = Transaction(
        client_tx_id=uuid.uuid4(),
        ledger_id=ledger.id,
        user_id=user.id,
        account_id=acc.id,
        category_id=cat.id,
        type="expense",
        amount_cents=3000,
        occurred_at=datetime(2026, 12, 6, 12, 0, 0, tzinfo=SHANGHAI_TZ),
        note="晚饭",
    )
    db_session.add_all([t1, t2])
    await db_session.commit()

    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}

    # 1. Single delete
    del_resp = await async_client.post(
        "/api/v1/ai-actions/execute",
        headers=headers,
        json={
            "actions": [
                {
                    "action_type": "delete_transaction",
                    "summary": "删除午饭 20 元",
                    "risk_level": "danger",
                    "params": {"tx_id": t1.id},
                }
            ]
        },
    )
    assert del_resp.status_code == 200
    assert del_resp.json()["executed_count"] == 1
    await db_session.refresh(acc)
    assert acc.balance_cents == -3000

    # 2. Clear all transactions
    clr_resp = await async_client.post(
        "/api/v1/ai-actions/execute",
        headers=headers,
        json={
            "actions": [
                {
                    "action_type": "clear_transactions",
                    "summary": "清空全部收支记录",
                    "risk_level": "danger",
                    "params": {"year_month": None, "include_pending": True},
                }
            ]
        },
    )
    assert clr_resp.status_code == 200
    assert clr_resp.json()["executed_count"] == 1
    await db_session.refresh(acc)
    assert acc.balance_cents == 0
    remaining = (
        await db_session.scalars(select(Transaction).where(Transaction.user_id == user.id))
    ).all()
    assert remaining == []


@pytest.mark.asyncio
async def test_ai_actions_dca_auto_create_missing_fund(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """AI execute upsert_dca_schedule auto-creates an unseen fund from fund_name."""
    from app.models.invest import InvestDcaSchedule, InvestFund

    user = User(username="ai_dca_u", password_hash="hashed", display_name="AD")
    db_session.add(user)
    await db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}

    exec_resp = await async_client.post(
        "/api/v1/ai-actions/execute",
        headers=headers,
        json={
            "actions": [
                {
                    "action_type": "upsert_dca_schedule",
                    "summary": "每两周周四定投华夏沪深300ETF联接A 100元",
                    "risk_level": "normal",
                    "params": {
                        "fund_id": None,
                        "fund_name": "华夏沪深300ETF联接A",
                        "amount_cents": 10000,
                        "frequency": "BIWEEKLY",
                        "anchor_date": "2026-12-17",
                        "match_keyword": "华夏沪深300",
                    },
                }
            ]
        },
    )
    assert exec_resp.status_code == 200
    assert exec_resp.json()["executed_count"] == 1

    created_fund = await db_session.scalar(
        select(InvestFund).where(
            InvestFund.user_id == user.id, InvestFund.fund_code == "000051"
        )
    )
    assert created_fund is not None
    sched = await db_session.scalar(
        select(InvestDcaSchedule).where(
            InvestDcaSchedule.user_id == user.id, InvestDcaSchedule.fund_id == created_fund.id
        )
    )
    assert sched is not None
    assert sched.amount_cents == 10000
    assert sched.frequency == "BIWEEKLY"


@pytest.mark.asyncio
async def test_ai_actions_extreme_permissions_crud_and_defaults(
    async_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    """AI creates new categories, updates txs, defaults to ICBC, and edits rules."""
    from app.models.invest import InvestConfig, InvestGroup, InvestStrategyRule
    from app.models.transaction import Transaction

    user = User(username="ai_power_u", password_hash="hashed", display_name="Power")
    db_session.add(user)
    await db_session.flush()

    ledger = Ledger(owner_id=user.id, name="日常账本", is_default=True)
    acc_icbc = Account(
        user_id=user.id,
        name="工行卡",
        type="bank",
        card_last4="2152",
        balance_cents=0,
        sort_order=0,
    )
    acc_cmb = Account(
        user_id=user.id,
        name="储蓄卡",
        type="bank",
        card_last4="0453",
        balance_cents=0,
        sort_order=3,
    )
    cat_food = Category(user_id=user.id, type="expense", name="餐饮", icon="food")
    db_session.add_all([ledger, acc_icbc, acc_cmb, cat_food])
    await db_session.commit()

    headers = {"Authorization": f"Bearer {create_access_token(str(user.id))}"}
    ov = (await async_client.get("/api/v1/invest/overview", headers=headers)).json()
    sp500_id = next(f["id"] for f in ov["funds"] if f["fund_code"] == "017641")

    # 1. Create transaction without account_id & with brand new category name
    res1 = await async_client.post(
        "/api/v1/ai-actions/execute",
        headers=headers,
        json={
            "actions": [
                {
                    "action_type": "create_transaction",
                    "summary": "宠物医院体检 ¥280.00（自动新建宠物医疗分类）",
                    "risk_level": "normal",
                    "params": {
                        "type": "expense",
                        "amount_cents": 28000,
                        "account_id": None,
                        "category_id": None,
                        "new_category_name": "宠物医疗",
                        "note": "瑞鹏宠物医院",
                    },
                },
                {
                    "action_type": "upsert_strategy_rule",
                    "summary": "通过基金名直接设置止盈规则",
                    "risk_level": "normal",
                    "params": {
                        "fund_name": "摩根标普500",
                        "rule_type": "TAKE_PROFIT",
                        "trigger_return_bp": 2200,
                        "action_mode": "PERCENT",
                        "action_value": 40,
                        "note": "高权限规则直改",
                    },
                },
                {
                    "action_type": "update_invest_config",
                    "summary": "调低最小卖出门槛为 300 元",
                    "risk_level": "normal",
                    "params": {"min_sell_amount_cents": 30000},
                },
            ]
        },
    )
    assert res1.status_code == 200
    assert res1.json()["executed_count"] == 3

    tx = await db_session.scalar(select(Transaction).where(Transaction.user_id == user.id))
    assert tx is not None
    assert tx.account_id == acc_icbc.id  # Defaulted to ICBC, not CMB
    pet_cat = await db_session.scalar(
        select(Category).where(Category.user_id == user.id, Category.name == "宠物医疗")
    )
    assert pet_cat is not None
    assert tx.category_id == pet_cat.id

    # 2. Update the transaction amount & note
    res2 = await async_client.post(
        "/api/v1/ai-actions/execute",
        headers=headers,
        json={
            "actions": [
                {
                    "action_type": "update_transaction",
                    "summary": "更正宠物医院金额为 ¥260.00",
                    "risk_level": "normal",
                    "params": {
                        "tx_id": tx.id,
                        "amount_cents": 26000,
                        "note": "瑞鹏宠物医院(团购)",
                    },
                }
            ]
        },
    )
    assert res2.status_code == 200
    assert res2.json()["executed_count"] == 1
    await db_session.refresh(tx)
    await db_session.refresh(acc_icbc)
    assert tx.amount_cents == 26000
    assert acc_icbc.balance_cents == -26000

    rule = await db_session.scalar(
        select(InvestStrategyRule).where(
            InvestStrategyRule.user_id == user.id, InvestStrategyRule.fund_id == sp500_id
        )
    )
    assert rule is not None and rule.trigger_return_bp == 2200
    cfg = await db_session.scalar(select(InvestConfig).where(InvestConfig.user_id == user.id))
    assert cfg is not None and cfg.min_sell_amount_cents == 30000

    # Verify update_group_weights can update thresholds
    groups = (
        await db_session.scalars(select(InvestGroup).where(InvestGroup.user_id == user.id))
    ).all()
    ndx_grp = next(g for g in groups if g.code == "US_NDX100")
    res3 = await async_client.post(
        "/api/v1/ai-actions/execute",
        headers=headers,
        json={
            "actions": [
                {
                    "action_type": "update_group_weights",
                    "summary": "调整纳指上限为 9%",
                    "risk_level": "normal",
                    "params": {"groups": [{"group_id": ndx_grp.id, "upper_threshold_bp": 900}]},
                }
            ]
        },
    )
    assert res3.status_code == 200
    assert res3.json()["executed_count"] == 1
    await db_session.refresh(ndx_grp)
    assert ndx_grp.upper_threshold_bp == 900
