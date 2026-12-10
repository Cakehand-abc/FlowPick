from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.constants import MAX_AMOUNT_CENTS, normalize_to_utc
from app.schemas.budget import BudgetAlertOut

PendingSource = Literal["email_imap", "android_notify", "manual_import"]
PendingStatus = Literal["pending", "confirmed", "ignored", "merged"]
TransactionType = Literal["expense", "income", "transfer"]


class PendingIngestRequest(BaseModel):
    source: PendingSource = "manual_import"
    external_id: str | None = Field(default=None, max_length=255)
    raw_subject: str = Field(default="", max_length=255)
    raw_text: str = Field(min_length=1, max_length=20000)
    occurred_at: datetime | None = None

    @field_validator("occurred_at")
    @classmethod
    def normalize_occurred_at(cls, v: datetime | None) -> datetime | None:
        return normalize_to_utc(v)


class PendingConfirmRequest(BaseModel):
    account_id: int
    category_id: int | None = None
    target_account_id: int | None = None
    type: TransactionType | None = None
    amount_cents: int | None = Field(default=None, gt=0, le=MAX_AMOUNT_CENTS)
    occurred_at: datetime | None = None
    note: str | None = Field(default=None, max_length=255)
    create_new_category: bool = False
    new_category_name: str | None = Field(default=None, min_length=1, max_length=32)
    new_category_icon: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("occurred_at")
    @classmethod
    def normalize_occurred_at(cls, v: datetime | None) -> datetime | None:
        return normalize_to_utc(v)


class PendingTransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    ledger_id: int
    source: PendingSource
    external_id: str | None
    fingerprint: str
    status: PendingStatus
    type: TransactionType
    amount_cents: int
    occurred_at: datetime
    card_last4: str | None
    matched_account_id: int | None
    matched_account_name: str | None = None
    suggested_category_id: int | None
    suggested_category_name: str | None = None
    suggested_category_icon: str | None = None
    merchant: str
    raw_subject: str
    raw_excerpt: str
    confirmed_tx_id: int | None
    merged_into_id: int | None
    classification_source: str
    classification_confidence: int
    classification_reason: str
    suggested_new_category_name: str | None = None
    suggested_new_category_icon: str | None = None
    budget_alerts: list[BudgetAlertOut] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class PendingListResponse(BaseModel):
    pending_count: int
    items: list[PendingTransactionOut]


class EmailSyncStatusOut(BaseModel):
    imap_enabled: bool
    imap_host: str
    mailbox: str
    last_uid: int
    last_synced_at: datetime | None
    last_error: str | None
    total_email_captured: int


class EmailSyncTriggerOut(BaseModel):
    fetched: int
    created: int
    merged: int
    skipped: int


class MerchantRuleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    tx_type: str
    pattern: str
    match_type: str
    category_id: int
    category_name: str | None = None
    category_icon: str | None = None
    hit_count: int
    source: str
    last_used_at: datetime


class PendingScreenshotIngestRequest(BaseModel):
    source_app: Literal["wechat", "alipay", "other"] = "wechat"
    external_id: str | None = Field(default=None, max_length=255)
    image_base64: str = Field(min_length=32, max_length=4_000_000)
    mime_type: str = Field(default="image/jpeg", max_length=64)
    occurred_at: datetime | None = None

    @field_validator("occurred_at")
    @classmethod
    def normalize_occurred_at(cls, v: datetime | None) -> datetime | None:
        return normalize_to_utc(v)


class PendingScreenshotIngestResponse(BaseModel):
    status: Literal["created", "merged", "deduped", "ignored"]
    reason: str | None = None
    item: PendingTransactionOut | None = None
