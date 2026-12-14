"""Record an explicit task-scoped decision to settle an interrupted budget reservation."""

from pathlib import Path

from pydantic import Field

from reproagent.domain.enums import TaskStatus, WaitingReason
from reproagent.domain.state_machine import NotFound
from reproagent.infrastructure.storage.budget_ledger import BudgetReconciliationConflict, Charge, SQLiteBudgetLedger

from .commands import CommandConflict, TaskCommand, check_revision, perform


class BudgetReconciliationCommand(TaskCommand):
    reason: str = Field(min_length=1, max_length=1000, pattern=r"\S")


def reconcile_reservation(path: Path, task_id: str, reservation_id: str, command: BudgetReconciliationCommand) -> Charge:
    ledger = SQLiteBudgetLedger(path)

    def apply(db, task, now):
        if db.execute("SELECT 1 FROM budget_ledger WHERE task_id=? AND reservation_id=?",
                      (task_id, reservation_id)).fetchone() is None:
            raise NotFound("Unknown budget reservation for this task.")
        check_revision(task, command)
        waiting = task.status is TaskStatus.WAITING_USER and task.waiting_reason in (
            WaitingReason.RECOVERY_UNCERTAIN, WaitingReason.BUDGET_EXHAUSTED,
        )
        if not waiting and task.status not in (TaskStatus.FAILED, TaskStatus.CANCELLED):
            raise CommandConflict("invalid_transition", "任务进入预算或恢复决策、失败或取消状态后才可核销。")
        try:
            charge = ledger.reconcile_estimate(db, task_id, reservation_id, reason=command.reason, now=now)
        except BudgetReconciliationConflict as error:
            raise CommandConflict("invalid_transition", str(error)) from error
        return charge.model_dump(mode="json")

    return Charge.model_validate(perform(path, task_id, "reconcile-budget", command, apply, target=reservation_id))
