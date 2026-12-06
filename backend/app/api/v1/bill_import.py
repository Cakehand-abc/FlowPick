from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.database import get_db
from app.models.user import User
from app.schemas.bill_import import (
    BillImportCommitRequest,
    BillImportCommitResponse,
    BillImportPreviewResponse,
)
from app.services import bill_import_service

router = APIRouter()


@router.post("/preview", response_model=BillImportPreviewResponse)
async def preview_bill_import(
    file: Annotated[UploadFile, File(...)],
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    password: Annotated[str, Form()] = "",
) -> BillImportPreviewResponse:
    raw_bytes = await file.read()
    filename = file.filename or "bill.csv"
    return await bill_import_service.preview_bill_import(
        db=db,
        user_id=current_user.id,
        filename=filename,
        raw_bytes=raw_bytes,
        password=password.strip() or None,
    )


@router.post("/commit", response_model=BillImportCommitResponse)
async def commit_bill_import(
    payload: BillImportCommitRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> BillImportCommitResponse:
    return await bill_import_service.commit_bill_import(
        db=db,
        user_id=current_user.id,
        payload=payload,
    )
