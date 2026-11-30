from datetime import UTC, datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

PendingSource = Literal["email_imap", "android_notify", "manual_import"]
PendingStatus = Literal["pending", "confirmed", "ignored", "merged"]
TransactionType = Literal["expense", "income", "transfer"]

_SHANGHAI_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")


def _normalize_dt(v: datetime | None) -> datetime | None:
    if v is None:
        return None
    if v.tzinfo is None:
        return v.replace(tzinfo=_SHANGHAI_TZ).astimezone(UTC)
    return v.astimezone(UTC)


class PendingIngestRequest(BaseModel):
    source: PendingSource = "manual_import"
    external_id: str | None = Field(default=None, max_length=255)
    raw_subject: str = Field(default="", max_length=255)
    raw_text: str = Field(min_length=1, max_length=20000)
    occurred_at: datetime | None = None

    @field_validator("occurred_at")
    @classmethod
    def normalize_occurred_at(cls, v: datetime | None) -> datetime | None:
        return _normalize_dt(v)


class PendingConfirmRequest(BaseModel):
    account_id: int
    category_id: int | None = None
    target_account_id: int | None = None
    type: TransactionType | None = None
    amount_cents: int | None = Field(default=None, gt=0, le=9_999_999_999)
    occurred_at: datetime | None = None
    note: str | None = Field(default=None, max_length=255)

    @field_validator("occurred_at")
    @classmethod
    def normalize_occurred_at(cls, v: datetime | None) -> datetime | None:
        return _normalize_dt(v)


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
