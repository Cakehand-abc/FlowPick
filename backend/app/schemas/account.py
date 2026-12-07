import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.constants import MAX_AMOUNT_CENTS

AccountType = Literal["wechat", "alipay", "bank", "cash", "credit", "other"]
_CARD_LAST4_RE = re.compile(r"^\d{4}$")


def _normalize_card_last4(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    if not _CARD_LAST4_RE.match(stripped):
        raise ValueError("card_last4 must be exactly 4 digits")
    return stripped


class AccountCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    type: AccountType
    balance_cents: int = Field(default=0, ge=-MAX_AMOUNT_CENTS, le=MAX_AMOUNT_CENTS)
    card_last4: str | None = None
    sort_order: int = 0

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Account name cannot be blank")
        return cleaned

    @field_validator("card_last4")
    @classmethod
    def validate_card_last4(cls, v: str | None) -> str | None:
        return _normalize_card_last4(v)


class AccountUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    type: AccountType | None = None
    card_last4: str | None = None
    sort_order: int | None = None
    is_archived: bool | None = None

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Account name cannot be blank")
        return cleaned

    @field_validator("card_last4")
    @classmethod
    def validate_card_last4(cls, v: str | None) -> str | None:
        return _normalize_card_last4(v)

    @model_validator(mode="after")
    def reject_null_required_fields(self) -> "AccountUpdate":
        for field in ("name", "type", "sort_order", "is_archived"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class AccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    type: AccountType
    card_last4: str | None
    balance_cents: int
    sort_order: int
    is_archived: bool
    created_at: datetime
    updated_at: datetime


class AccountListResponse(BaseModel):
    total_balance_cents: int
    items: list[AccountOut]


class AccountCalibrateRequest(BaseModel):
    actual_balance_cents: int = Field(ge=-MAX_AMOUNT_CENTS, le=MAX_AMOUNT_CENTS)
    note: str = Field(default="", max_length=200)


class AccountCalibrateResponse(BaseModel):
    account: AccountOut
    diff_cents: int
    transaction_id: int | None = None
