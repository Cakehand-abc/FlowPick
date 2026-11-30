from pydantic import BaseModel


class DailyStatsPoint(BaseModel):
    date: str
    expense_cents: int
    income_cents: int


class CategoryStatsItem(BaseModel):
    category_id: int | None
    category_name: str
    category_icon: str
    amount_cents: int
    tx_count: int
    ratio_bp: int


class MonthlyStatsResponse(BaseModel):
    year_month: str
    total_expense_cents: int
    total_income_cents: int
    net_cents: int
    tx_count: int
    daily_series: list[DailyStatsPoint]
    expense_by_category: list[CategoryStatsItem]
    income_by_category: list[CategoryStatsItem]


class TrendMonthPoint(BaseModel):
    year_month: str
    expense_cents: int
    income_cents: int
    net_cents: int


class TrendStatsResponse(BaseModel):
    items: list[TrendMonthPoint]
