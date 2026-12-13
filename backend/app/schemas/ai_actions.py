"""Schemas for two-step AI natural-language-to-action parsing and execution."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.budget import BudgetAlertOut

AiActionType = Literal[
    "create_transaction",
    "update_transaction",
    "delete_transaction",
    "clear_transactions",
    "create_category",
    "calibrate_account_balance",
    "set_default_account",
    "manage_pending",
    "delete_fund",
    "update_fund",
    "adjust_fund_holding",
    "upsert_dca_schedule",
    "delete_dca_schedule",
    "upsert_strategy_rule",
    "delete_strategy_rule",
    "update_invest_config",
    "update_group_weights",
    "offset_reimbursement",
    "create_manual_fund_trade",
]


class ParsedAiAction(BaseModel):
    action_type: AiActionType
    summary: str = Field(min_length=1, max_length=255)
    risk_level: Literal["normal", "danger"] = "normal"
    params: dict[str, Any] = Field(default_factory=dict)


class AiParseRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


class AiParseResponse(BaseModel):
    reply: str
    actions: list[ParsedAiAction] = Field(default_factory=list)


class AiExecuteRequest(BaseModel):
    actions: list[ParsedAiAction] = Field(min_length=1, max_length=20)


class AiExecuteItemResult(BaseModel):
    action_type: str
    summary: str
    ok: bool
    detail: str


class AiExecuteResponse(BaseModel):
    executed_count: int
    results: list[AiExecuteItemResult]
    budget_alerts: list[BudgetAlertOut] = Field(default_factory=list)


class AiTranscribeResponse(BaseModel):
    text: str
