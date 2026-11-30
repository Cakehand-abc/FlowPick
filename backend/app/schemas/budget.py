import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.core.constants import MAX_AMOUNT_CENTS

BudgetStatus = Literal["normal", "warning", "exceeded"]
_YEAR_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


class BudgetUpsertRequest(BaseModel):
    ledger_id: int | None = None
    year_month: str
    category_id: int | None = None
    limit_cents: int = Field(ge=0, le=MAX_AMOUNT_CENTS)

    @field_validator("year_month")
    @classmethod
    def validate_year_month(cls, v: str) -> str:
        cleaned = v.strip()
        if not _YEAR_MONTH_RE.match(cleaned):
            raise ValueError("year_month must match YYYY-MM")
        return cleaned


class BudgetProgressOut(BaseModel):
    id: int
    ledger_id: int
    category_id: int | None
    category_name: str | None = None
    category_icon: str | None = None
    year_month: str
    limit_cents: int
    spent_cents: int
    remaining_cents: int
    usage_percent: float
    status: BudgetStatus


class BudgetListResponse(BaseModel):
    year_month: str
    total_budget: BudgetProgressOut | None
    category_budgets: list[BudgetProgressOut]
