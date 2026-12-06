from fastapi import APIRouter

from app.api.v1.accounts import router as accounts_router
from app.api.v1.ai_actions import router as ai_actions_router
from app.api.v1.auth import router as auth_router
from app.api.v1.bill_import import router as bill_import_router
from app.api.v1.budgets import router as budgets_router
from app.api.v1.categories import router as categories_router
from app.api.v1.diagnostics import router as diagnostics_router
from app.api.v1.email_sync import router as email_sync_router
from app.api.v1.health import router as health_router
from app.api.v1.invest import router as invest_router
from app.api.v1.pending import router as pending_router
from app.api.v1.rules import router as rules_router
from app.api.v1.stats import router as stats_router
from app.api.v1.transactions import router as transactions_router

api_router = APIRouter()
api_router.include_router(health_router, tags=["system"])
api_router.include_router(auth_router, prefix="/auth", tags=["auth"])
api_router.include_router(accounts_router, prefix="/accounts", tags=["accounts"])
api_router.include_router(categories_router, prefix="/categories", tags=["categories"])
api_router.include_router(transactions_router, prefix="/transactions", tags=["transactions"])
api_router.include_router(stats_router, prefix="/stats", tags=["stats"])
api_router.include_router(budgets_router, prefix="/budgets", tags=["budgets"])
api_router.include_router(pending_router, prefix="/pending", tags=["pending"])
api_router.include_router(rules_router, prefix="/rules", tags=["rules"])
api_router.include_router(email_sync_router, prefix="/email-sync", tags=["email-sync"])
api_router.include_router(invest_router)
api_router.include_router(diagnostics_router, prefix="/diagnostics", tags=["diagnostics"])
api_router.include_router(ai_actions_router, prefix="/ai-actions", tags=["ai-actions"])
api_router.include_router(bill_import_router, prefix="/bill-import", tags=["bill-import"])
