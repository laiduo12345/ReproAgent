"""The task ceiling is global even when displaying a single Run's charges."""

from fastapi import APIRouter

from reproagent.application.budget_reconciliation import BudgetReconciliationCommand, reconcile_reservation
from reproagent.infrastructure.storage.budget_ledger import Charge, SQLiteBudgetLedger, TaskBudget

from .schemas import ApiError
from .tasks import NOT_FOUND, Services


router = APIRouter()


@router.get("/api/tasks/{id}/budget", responses={404: NOT_FOUND})
def get_budget(id: str, services: Services, run_id: str | None = None) -> TaskBudget:
    return SQLiteBudgetLedger(services.tasks.path).read(id, run_id)


@router.post("/api/tasks/{id}/budget/reservations/{reservation_id}/reconciliation",
             responses={404: NOT_FOUND, 409: {"model": ApiError}})
def reconcile_budget(id: str, reservation_id: str, body: BudgetReconciliationCommand, services: Services) -> Charge:
    return reconcile_reservation(services.tasks.path, id, reservation_id, body)
