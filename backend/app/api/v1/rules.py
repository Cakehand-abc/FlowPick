from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.category import Category
from app.models.merchant_rule import MerchantCategoryRule
from app.models.user import User
from app.schemas.pending import MerchantRuleOut

router = APIRouter()


@router.get("", response_model=list[MerchantRuleOut])
async def list_rules(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> list[MerchantRuleOut]:
    rows = (
        await db.execute(
            select(MerchantCategoryRule, Category.name, Category.icon)
            .join(Category, MerchantCategoryRule.category_id == Category.id)
            .where(MerchantCategoryRule.user_id == current_user.id)
            .order_by(MerchantCategoryRule.hit_count.desc(), MerchantCategoryRule.id.desc())
        )
    ).all()
    return [
        MerchantRuleOut(
            id=rule.id,
            tx_type=rule.tx_type,
            pattern=rule.pattern,
            match_type=rule.match_type,
            category_id=rule.category_id,
            category_name=cat_name,
            category_icon=cat_icon,
            hit_count=rule.hit_count,
            source=rule.source,
            last_used_at=rule.last_used_at,
        )
        for rule, cat_name, cat_icon in rows
    ]


@router.delete("/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_rule(
    rule_id: int,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    rule = await db.scalar(
        select(MerchantCategoryRule).where(
            MerchantCategoryRule.id == rule_id,
            MerchantCategoryRule.user_id == current_user.id,
        )
    )
    if rule is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Rule not found")
    await db.delete(rule)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
