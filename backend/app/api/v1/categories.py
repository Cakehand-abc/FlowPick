from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.category import Category
from app.models.user import User
from app.schemas.category import CategoryCreate, CategoryOut, CategoryType, CategoryUpdate

router = APIRouter()


@router.get("", response_model=list[CategoryOut])
async def list_categories(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    cat_type: Annotated[CategoryType | None, Query(alias="type")] = None,
    include_archived: Annotated[bool, Query()] = False,
) -> list[CategoryOut]:
    stmt = select(Category).where(
        or_(Category.user_id.is_(None), Category.user_id == current_user.id)
    )
    if not include_archived:
        stmt = stmt.where(Category.is_archived.is_(False))
    if cat_type is not None:
        stmt = stmt.where(Category.type == cat_type)
    stmt = stmt.order_by(Category.sort_order.asc(), Category.id.asc())

    rows = (await db.scalars(stmt)).all()
    return [CategoryOut.model_validate(cat) for cat in rows]


@router.post("", response_model=CategoryOut, status_code=status.HTTP_201_CREATED)
async def create_category(
    payload: CategoryCreate,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> CategoryOut:
    cat = Category(
        user_id=current_user.id,
        type=payload.type,
        name=payload.name,
        icon=payload.icon,
        sort_order=payload.sort_order,
    )
    db.add(cat)
    await db.commit()
    await db.refresh(cat)
    return CategoryOut.model_validate(cat)


@router.patch("/{category_id}", response_model=CategoryOut)
async def update_category(
    category_id: int,
    payload: CategoryUpdate,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> CategoryOut:
    cat = await db.scalar(select(Category).where(Category.id == category_id))
    if cat is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Category not found")
    if cat.user_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="System preset categories cannot be modified",
        )
    if cat.user_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Category not found")

    for field in payload.model_fields_set:
        setattr(cat, field, getattr(payload, field))

    await db.commit()
    await db.refresh(cat)
    return CategoryOut.model_validate(cat)
