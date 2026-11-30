import uuid
from datetime import UTC, datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TransactionType = Literal["expense", "income", "transfer"]
_SHANGHAI_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")


def _normalize_occurred_at(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=_SHANGHAI_TZ).astimezone(UTC)
    return value.astimezone(UTC)


class TransactionCreate(BaseModel):
    client_tx_id: uuid.UUID
    ledger_id: int | None = None
    type: TransactionType
    amount_cents: int = Field(gt=0, le=9_999_999_999)
    account_id: int
    target_account_id: int | None = None
    category_id: int | None = None
    occurred_at: datetime | None = None
    note: str = Field(default="", max_length=255)

    @field_validator("occurred_at")
    @classmethod
    def normalize_occurred_at(cls, v: datetime | None) -> datetime | None:
        return _normalize_occurred_at(v)

    @model_validator(mode="after")
    def validate_type_relations(self) -> "TransactionCreate":
        if self.type == "transfer":
            if self.target_account_id is None:
                raise ValueError("target_account_id is required for transfer")
            if self.target_account_id == self.account_id:
                raise ValueError("target_account_id must differ from account_id")
            if self.category_id is not None:
                raise ValueError("category_id must be null for transfer")
        else:
            if self.category_id is None:
                raise ValueError("category_id is required for expense and income")
            if self.target_account_id is not None:
                raise ValueError("target_account_id must be null for expense and income")
        return self


class TransactionUpdate(BaseModel):
    ledger_id: int | None = None
    type: TransactionType | None = None
    amount_cents: int | None = Field(default=None, gt=0, le=9_999_999_999)
    account_id: int | None = None
    target_account_id: int | None = None
    category_id: int | None = None
    occurred_at: datetime | None = None
    note: str | None = Field(default=None, max_length=255)

    @field_validator("occurred_at")
    @classmethod
    def normalize_occurred_at(cls, v: datetime | None) -> datetime | None:
        return _normalize_occurred_at(v)


class TransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    client_tx_id: uuid.UUID
    ledger_id: int
    user_id: int
    account_id: int
    target_account_id: int | None
    category_id: int | None
    type: TransactionType
    amount_cents: int
    occurred_at: datetime
    note: str
    is_deleted: bool
    created_at: datetime
    updated_at: datetime
    category_name: str | None = None
    category_icon: str | None = None
    account_name: str
    target_account_name: str | None = None


class TransactionSummary(BaseModel):
    total_expense_cents: int
    total_income_cents: int
    net_cents: int


class TransactionListResponse(BaseModel):
    year_month: str
    summary: TransactionSummary
    total_count: int
    items: list[TransactionOut]
