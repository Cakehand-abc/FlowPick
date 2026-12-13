from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.invest import InvestConfig, InvestFund, InvestGroup

DEFAULT_GROUPS: tuple[tuple[str, str, str, int, int], ...] = (
    ("EQUITY", "US_SP500", "美股标普500", 1050, 1),
    ("EQUITY", "US_NDX100", "美股纳斯达克100", 2100, 2),
    ("EQUITY", "CN_CSI300", "A股沪深300", 2500, 3),
    ("EQUITY", "CN_DIVIDEND", "A股红利低波", 2350, 4),
    ("GOLD", "GOLD", "黄金ETF联接", 1000, 5),
    ("BOND", "BOND", "纯债基金", 1000, 6),
)

DEFAULT_FUNDS: tuple[tuple[str, str, str, int, int, int | None, int, int, int], ...] = (
    ("US_SP500", "017641", "摩根标普500指数(QDII)A", 12, 50, 1000, 7, 3500, 2),
    ("US_NDX100", "019172", "摩根纳斯达克100指数(QDII)A", 12, 50, 1000, 7, 6000, 2),
    ("US_NDX100", "016452", "南方纳斯达克100指数(QDII)A", 12, 50, 1000, 7, 6000, 2),
    ("CN_CSI300", "000311", "景顺长城沪深300指数增强A", 10, 50, None, 7, 1500, 1),
    ("CN_DIVIDEND", "020602", "易方达红利低波ETF联接A", 10, 50, None, 7, 0, 1),
    ("GOLD", "008701", "华夏黄金ETF联接A", 10, 50, None, 7, 0, 1),
    ("BOND", "005623", "广发中债1-3年农发债A", 5, 25, None, 30, 0, 1),
)


async def seed_default_invest_portfolio(db: AsyncSession, user_id: int) -> None:
    """Idempotently initialize default invest config, 6 L2 groups, and 7 funds."""
    cfg = await db.scalar(select(InvestConfig).where(InvestConfig.user_id == user_id))
    if cfg is None:
        db.add(InvestConfig(user_id=user_id))
        await db.flush()

    existing_groups = (
        await db.scalars(select(InvestGroup).where(InvestGroup.user_id == user_id))
    ).all()
    groups_by_code = {g.code: g for g in existing_groups}

    if not groups_by_code:
        for asset_class, code, name, weight_bp, sort_order in DEFAULT_GROUPS:
            is_qdii = code in {"US_SP500", "US_NDX100"}
            grp = InvestGroup(
                user_id=user_id,
                asset_class=asset_class,
                code=code,
                name=name,
                target_weight_bp=weight_bp,
                is_qdii=is_qdii,
                upper_threshold_bp=800 if is_qdii else 500,
                lower_threshold_bp=-500,
                sort_order=sort_order,
            )
            db.add(grp)
            await db.flush()
            groups_by_code[code] = grp

    existing_funds = (
        await db.scalars(select(InvestFund).where(InvestFund.user_id == user_id))
    ).all()
    if not existing_funds:
        for (
            grp_code,
            f_code,
            f_name,
            buy_bp,
            ann_bp,
            limit_cents,
            free_days,
            ai_bp,
            settle_days,
        ) in DEFAULT_FUNDS:
            grp = groups_by_code.get(grp_code)
            if grp is None:
                continue
            db.add(
                InvestFund(
                    user_id=user_id,
                    group_id=grp.id,
                    account_id="CMB",
                    currency="CNY",
                    fund_code=f_code,
                    fund_name=f_name,
                    buy_fee_bp=buy_bp,
                    annual_fee_bp=ann_bp,
                    daily_purchase_limit_cents=limit_cents,
                    free_redemption_days=free_days,
                    settle_days=settle_days,
                    ai_exposure_bp=ai_bp,
                    status="ACTIVE",
                )
            )

    await db.commit()
