"""User input and review commands, with event writes in the same SQLite transaction."""

from collections.abc import Awaitable, Callable
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from sqlite3 import Connection
from uuid import uuid4

from reproagent.domain.enums import FactLevel, ResearchMode, TaskStatus, WaitingReason
from reproagent.domain.models import BudgetLimits, GoalCardVersion, GoalFact, Task, TaskMessage
from reproagent.domain.ports import ConversationMessage, RunContext
from reproagent.domain.state_machine import (
    ConfirmationConflict, NotFound, StaleConfirmation, TaskChange, Transition,
)
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.events import EventRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository, _at_to_millis

from .orchestrator import ReviewContext, TaskOrchestrator

_DEFAULT_BUDGET = BudgetLimits(
    max_search_rounds=3, max_iterations=2, max_execution_ms=120_000,
    sandbox_ttl_ms=300_000, max_tokens=20_000,
)
_UNKNOWN = GoalFact(value=None, level=FactLevel.UNKNOWN)
_GOAL_FIELDS = ("goal", "observed_behavior", "expected_behavior")


def can_edit_goal(task: Task) -> bool:
    return task.status is TaskStatus.CREATED or task.waiting_reason is WaitingReason.CONFIRM_GOAL


async def _ignore_clarification_event(event) -> None:
    pass


class TaskCommands:
    def __init__(
        self, path: Path, tasks: TaskRepository, events: EventRepository, clarify: Callable[..., Awaitable],
    ) -> None:
        self.path = path
        self.tasks = tasks
        self.events = events
        self.clarify = clarify

    async def create(self, prompt: str | None) -> str:
        task_id = uuid4().hex
        at = datetime.now(UTC)
        message = TaskMessage(
            message_id=uuid4().hex, role="user", text=prompt, created_at=at,
        ) if prompt is not None else None
        with self._transaction() as tx:
            task = self.tasks.create_task(task_id, at=at, connection=tx.db)
            tx.status_event(task, at)
            if message is not None:
                tx.add_message(task_id, message)
        if message is not None:
            await self._clarify(task, sent=message)
        return task_id

    async def submit(self, task_id: str, message: TaskMessage, review: ReviewContext | None) -> None:
        if review is not None:
            goal = self.tasks.get_goal_draft(task_id)
            result = await self.clarify(
                self._context(task_id), self._conversation(task_id, extra=message), goal=goal,
            )
            if result.confirms_goal and not result.fact_updates:
                with self._transaction() as tx:
                    TaskOrchestrator(tx).confirm_goal_from_message(
                        task_id, _conversation_message(message), result, reviewed_goal=review,
                    )
                    tx.add_message(task_id, message)
                return

        with self._transaction() as tx:
            task = self.tasks.get_task(task_id, connection=tx.db)
            tx.add_message(task_id, message)
            if not can_edit_goal(task):
                return
            # Make any pending clarification for an earlier input stale before leaving the transaction.
            revision = task.revision + 1
            tx.db.execute(
                "UPDATE tasks SET revision = ?, updated_at = ? WHERE task_id = ?",
                (revision, _at_to_millis(message.created_at), task_id),
            )
            task = task.model_copy(update={"revision": revision})
            tx.status_event(task, message.created_at)

        await self._clarify(task, sent=message)

    def edit_goal(
        self, task_id: str, expected_revision: int, fields: dict[str, str],
    ) -> GoalCardVersion:
        with self._transaction() as tx:
            task = self.tasks.get_task(task_id, connection=tx.db)
            if task.revision != expected_revision:
                raise StaleConfirmation("The task revision has changed.")
            if not can_edit_goal(task):
                raise ConfirmationConflict("The goal can only be edited before it is confirmed.")
            at = datetime.now(UTC)
            message = TaskMessage(
                message_id=uuid4().hex, role="user", created_at=at,
                text="\n".join(
                    f"{label}: {fields[field]}" for label, field in (
                        ("目标", "goal"), ("实际", "observed_behavior"), ("预期", "expected_behavior"),
                    ) if field in fields
                ),
            )
            tx.add_message(task_id, message)
            current = self.tasks.get_goal_draft(task_id, connection=tx.db)
            facts = {key: _user_fact(value, message.message_id) for key, value in fields.items()}
            draft = _next_goal(task_id, current, facts, at)
            tx.commit_transition(task_id, expected_revision, draft, at=at)
        return draft

    def confirm_goal(self, task_id: str, review: ReviewContext) -> Transition:
        with self._transaction() as tx:
            return TaskOrchestrator(tx).confirm_goal(task_id, review)

    def confirm_plan(self, task_id: str, review: ReviewContext, candidates: tuple[str, ...]) -> Transition:
        with self._transaction() as tx:
            return TaskOrchestrator(tx).confirm_plan(task_id, review, candidates)

    def delete_draft(self, task_id: str) -> None:
        with self._transaction() as tx:
            task = self.tasks.get_task(task_id, connection=tx.db)
            if not can_edit_goal(task) or task.goal_version is not None:
                raise ConfirmationConflict("Only an unconfirmed task draft can be deleted.")
            tx.db.execute("DELETE FROM review_drafts WHERE task_id = ?", (task_id,))
            tx.db.execute("DELETE FROM messages WHERE task_id = ?", (task_id,))
            tx.db.execute("DELETE FROM events WHERE task_id = ?", (task_id,))
            tx.db.execute("DELETE FROM tasks WHERE task_id = ?", (task_id,))

    def _conversation(
        self, task_id: str, *, extra: TaskMessage | None = None,
    ) -> tuple[ConversationMessage, ...]:
        messages = self.tasks.list_messages(task_id)
        if extra is not None:
            messages.append(extra)
        return tuple(_conversation_message(message) for message in messages)

    @staticmethod
    def _context(task_id: str) -> RunContext:
        return RunContext(task_id=task_id, run_id=f"clarification-{task_id}", emit_event=_ignore_clarification_event)

    async def _clarify(self, task: Task, *, sent: TaskMessage) -> None:
        try:
            goal = self.tasks.get_goal_draft(task.task_id)
            result = await self.clarify(
                self._context(task.task_id), self._conversation(task.task_id), goal=goal,
            )
            with self._transaction() as tx:
                current = self.tasks.get_task(task.task_id, connection=tx.db)
                if current.revision != task.revision or not can_edit_goal(current):
                    return
                at = datetime.now(UTC)
                facts = {
                    update.field_path: update.fact for update in result.fact_updates
                    if update.field_path in _GOAL_FIELDS
                }
                if not result.confirms_goal and (goal is None or facts):
                    if goal is None and "goal" not in facts and sent.text.strip():
                        facts["goal"] = _user_fact(sent.text.strip().splitlines()[0][:160], sent.message_id)
                    draft = _next_goal(task.task_id, goal, facts, at)
                    tx.commit_transition(task.task_id, task.revision, draft, at=at)
                questions = result.questions
                if result.confirms_goal:
                    questions = ("请先审阅当前目标卡片，再附上当前版本和修订号确认。",)
                if questions:
                    tx.add_message(task.task_id, TaskMessage(
                        message_id=uuid4().hex, role="assistant", text="\n".join(questions), created_at=at,
                    ))
        except NotFound:
            # The user may delete the draft after the input is saved and before clarification ends.
            return

    @contextmanager
    def _transaction(self):
        with closing(connect(self.path)) as db:
            db.execute("BEGIN IMMEDIATE")
            yield _TaskWrite(db, self.tasks, self.events)
            db.execute("COMMIT")


class _TaskWrite:
    def __init__(self, db: Connection, tasks: TaskRepository, events: EventRepository) -> None:
        self.db = db
        self.tasks = tasks
        self.events = events

    def add_message(self, task_id: str, message: TaskMessage) -> None:
        self.tasks.add_message(task_id, message, connection=self.db)
        self.emit(task_id, "message.added", {"message_id": message.message_id}, message.created_at)

    def commit_transition(
        self, task_id: str, expected_revision: int, change: TaskChange, *, at: datetime,
    ) -> Transition:
        result = self.tasks.commit_transition(
            task_id, expected_revision, change, at=at, connection=self.db,
        )
        if isinstance(result.draft, GoalCardVersion):
            self.emit(task_id, "goal.updated", {"version": result.draft.reference().model_dump()}, at)
        self.status_event(result.task, at)
        return result

    def status_event(self, task: Task, at: datetime) -> None:
        self.emit(task.task_id, "task.status_changed", {
            "status": task.status, "waiting_reason": task.waiting_reason, "revision": task.revision,
        }, at)

    def emit(self, task_id: str, kind: str, payload: dict, at: datetime) -> None:
        self.events.append(
            event_id=uuid4().hex, task_id=task_id, type=kind, timestamp=_at_to_millis(at),
            payload=payload, connection=self.db,
        )


def _next_goal(
    task_id: str, current: GoalCardVersion | None, updates: dict[str, GoalFact], at: datetime,
) -> GoalCardVersion:
    if current is None:
        values = dict(
            task_id=task_id, goal_id=f"goal-{task_id}", research_mode=ResearchMode.AUTO_DISCOVER,
            budget=_DEFAULT_BUDGET, goal=_UNKNOWN, observed_behavior=_UNKNOWN,
            expected_behavior=_UNKNOWN, acceptance_criteria=(_UNKNOWN,),
        )
    else:
        values = current.model_dump(exclude={"content_hash"})
    values.update(updates)
    if "expected_behavior" in updates:
        values["acceptance_criteria"] = (updates["expected_behavior"],)
    values.update(version=(current.version + 1 if current else 1), created_at=at)
    return GoalCardVersion.freeze(**values)


def _conversation_message(message: TaskMessage) -> ConversationMessage:
    return ConversationMessage(
        message_id=message.message_id, role=message.role, text=message.text,
        attachments=tuple(message.attachments),
    )


def _user_fact(value: str, message_id: str) -> GoalFact:
    return GoalFact(value=value, level=FactLevel.CONFIRMED, source_refs=(message_id,))
