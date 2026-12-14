"""The task ceiling is global even when displaying a single Run's charges."""

from fastapi import APIRouter

from reproagent.infrastructure.storage.budget_ledger import SQLiteBudgetLedger, TaskBudget

from .tasks import NOT_FOUND, Services


router = APIRouter()


@router.get("/api/tasks/{id}/budget", responses={404: NOT_FOUND})
def get_budget(id: str, services: Services, run_id: str | None = None) -> TaskBudget:
    return SQLiteBudgetLedger(services.tasks.path).read(id, run_id)
