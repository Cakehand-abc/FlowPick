from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class BillImportItem(BaseModel):
    external_id: str = Field(min_length=1, max_length=255)
    platform: Literal["wechat", "alipay"]
    occurred_at: datetime
    merchant: str = Field(default="", max_length=128)
    goods: str = Field(default="", max_length=255)
    category_hint: str = Field(default="", max_length=64)
    amount_cents: int = Field(gt=0)
    partial_refund_cents: int = Field(default=0, ge=0)
    payment_method: str = Field(default="", max_length=128)
    card_last4: str | None = Field(default=None, max_length=4)
    note: str = Field(default="", max_length=255)
    is_duplicate: bool = False


class BillSkippedSample(BaseModel):
    occurred_at: str
    merchant: str
    goods: str = ""
    amount_cents: int = Field(ge=0)
    reason: str


class BillImportPreviewResponse(BaseModel):
    platform: Literal["wechat", "alipay"]
    filename: str
    total_rows: int
    expense_count: int
    skipped_income_count: int
    skipped_refund_count: int
    skipped_duplicate_count: int
    total_expense_cents: int
    date_from: str | None = None
    date_to: str | None = None
    items: list[BillImportItem]
    skipped_samples: list[BillSkippedSample]


class BillImportCommitRequest(BaseModel):
    platform: Literal["wechat", "alipay"]
    items: list[BillImportItem]
    auto_confirm: bool = True
    use_llm: bool = True


class BillImportCommitResponse(BaseModel):
    imported_confirmed_count: int
    imported_pending_count: int
    skipped_duplicate_count: int
    total_imported_cents: int
