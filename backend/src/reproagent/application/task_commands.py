"""User input and review commands, with event writes in the same SQLite transaction."""

from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from sqlite3 import Connection
from uuid import uuid4

from reproagent.application.approvals import apply_reviewed_budget
from reproagent.domain.enums import FactLevel, ResearchMode, TaskStatus, WaitingReason
from reproagent.domain.models import EnvironmentFact, GoalCardVersion, GoalFact, Task, TaskMessage
from reproagent.domain.ports import ClarificationResult, ConversationMessage, FactUpdate, RunContext, RunnerError
from reproagent.domain.state_machine import (
    ConfirmationConflict, ConfirmGoal, NotFound, StaleConfirmation, TaskChange, Transition,
)
from reproagent.infrastructure.agent.outbound import OutboundDenied, OutboundPolicy
from reproagent.infrastructure.agent.settings import CredentialUnavailable
from reproagent.infrastructure.storage.budget_defaults import freeze_task_defaults, initial_budget
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.events import EventRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository, _at_to_millis

from .commands import put
from .orchestrator import ReviewContext, TaskOrchestrator
from .workspace_inputs import workspace_inputs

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

    async def create(self, prompt: str | None, *, outbound: OutboundPolicy | None = None) -> str:
        task_id = uuid4().hex
        at = datetime.now(UTC)
        message = TaskMessage(
            message_id=uuid4().hex, role="user", text=prompt, created_at=at,
        ) if prompt is not None else None
        with self._transaction() as tx:
            task = self.tasks.create_task(task_id, at=at, connection=tx.db)
            freeze_task_defaults(tx.db, task_id, _at_to_millis(at))
            if outbound:
                outbound.grant(tx.db, task_id)
            tx.status_event(task, at)
            if message is not None:
                tx.add_message(task_id, message)
        if message is not None:
            try:
                await self._clarify(task, sent=message)
            except RunnerError as error:
                # Creation already committed. Return its ID so both Web entry points
                # open the saved conversation instead of retrying POST /tasks.
                with self._transaction() as tx:
                    tx.add_message(task_id, TaskMessage(
                        message_id=uuid4().hex, role="assistant", created_at=datetime.now(UTC),
                        text=("任务和首条消息已保存。" + str(error) if isinstance(error, (OutboundDenied, CredentialUnavailable))
                              else "任务和首条消息已保存，澄清服务暂时不可用。请稍后在本对话中继续。"),
                    ))
        return task_id

    async def submit(self, task_id: str, message: TaskMessage, review: ReviewContext | None) -> None:
        result = None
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
            if review is not None and task.revision != review.expected_revision:
                raise StaleConfirmation("The task revision has changed.")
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

        # A reviewed message that changes the goal was already classified above.
        await self._clarify(task, sent=message, result=result)

    def edit_goal(
        self, task_id: str, expected_revision: int, fields: dict,
    ) -> GoalCardVersion:
        with self._transaction() as tx:
            task = self.tasks.get_task(task_id, connection=tx.db)
            if task.revision != expected_revision:
                raise StaleConfirmation("The task revision has changed.")
            if not can_edit_goal(task):
                raise ConfirmationConflict("The goal can only be edited before it is confirmed.")
            if task.goal_version is not None and "budget" in fields:
                raise ConfirmationConflict("Use the budget decision to change an approved limit.")
            at = datetime.now(UTC)
            current = self.tasks.get_goal_draft(task_id, connection=tx.db)
            message = TaskMessage(
                message_id=uuid4().hex, role="user", created_at=at,
                text=_edit_summary(fields),
            )
            updates = _edited_fields(current, fields, message.message_id)
            draft = _next_goal(tx.db, task_id, current, updates, at)
            tx.add_message(task_id, message)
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
            tx.db.execute("DELETE FROM settings WHERE key IN (?, ?, ?)",
                          ("outbound:" + task_id, "budget:" + task_id, "origin:" + task_id))
            tx.db.execute("DELETE FROM settings WHERE key IN "
                          "(SELECT 'model-charge:' || reservation_id FROM budget_ledger WHERE task_id=?)", (task_id,))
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

    async def _clarify(
        self, task: Task, *, sent: TaskMessage, result: ClarificationResult | None = None,
    ) -> None:
        try:
            goal = self.tasks.get_goal_draft(task.task_id)
            if result is None:
                result = await self.clarify(
                    self._context(task.task_id), self._conversation(task.task_id), goal=goal,
                )
            with self._transaction() as tx:
                current = self.tasks.get_task(task.task_id, connection=tx.db)
                if current.revision != task.revision or not can_edit_goal(current):
                    return
                at = datetime.now(UTC)
                facts = _goal_updates(result.fact_updates, goal)
                if facts or (goal is None and not result.confirms_goal):
                    if goal is None and "goal" not in facts and sent.text.strip():
                        facts["goal"] = _user_fact(sent.text.strip().splitlines()[0][:160], sent.message_id)
                    draft = _next_goal(tx.db, task.task_id, goal, facts, at)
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
        if message.attachments:
            workspace_inputs([*self.tasks.list_messages(task_id, connection=self.db), message])
        self.tasks.add_message(task_id, message, connection=self.db)
        self.emit(task_id, "message.added", {"message_id": message.message_id}, message.created_at)

    def commit_transition(
        self, task_id: str, expected_revision: int, change: TaskChange, *, at: datetime,
    ) -> Transition:
        confirmed_inputs = None
        if isinstance(change, ConfirmGoal):
            messages = self.tasks.list_messages(task_id, connection=self.db)
            confirmed_inputs = workspace_inputs(message for message in messages if message.role == "user")
        result = self.tasks.commit_transition(
            task_id, expected_revision, change, at=at, connection=self.db,
        )
        if confirmed_inputs is not None:
            confirmation = result.approved.confirmation
            put(self.db, "goal-inputs:" + confirmation.confirmation_id,
                {"files": [item.model_dump(mode="json") for item in confirmed_inputs]}, _at_to_millis(at))
        if isinstance(result.draft, GoalCardVersion):
            self.emit(task_id, "goal.updated", {"version": result.draft.reference().model_dump()}, at)
        if result.approved is not None:
            apply_reviewed_budget(self.db, result.approved, _at_to_millis(at))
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


_LIST_LABELS = {"reproduction_steps": "复现步骤", "constraints": "约束", "acceptance_criteria": "验收项"}


def _edit_summary(fields: dict) -> str:
    lines = []
    for field, label in (("goal", "目标"), ("observed_behavior", "实际"), ("expected_behavior", "预期")):
        if field in fields:
            lines.append(f"{label} · {fields[field]}")
    if "environment" in fields:
        items = [f"{item['name']}={item['value'] or '待澄清'}" for item in fields["environment"]]
        lines.append("环境 · " + ("、".join(items) or "已清空"))
    for field, label in _LIST_LABELS.items():
        if field in fields:
            lines.append(f"{label} · " + ("、".join(value or "待澄清" for value in fields[field]) or "已清空"))
    if "research_mode" in fields:
        lines.append("研究模式 · " + ("指定方法 " + fields["specified_solution"] if "specified_solution" in fields else "自动发现"))
    if "budget" in fields:
        limits = fields["budget"]
        cost = limits["max_cost_usd_micros"]
        lines.append(
            f"预算 · 搜索 {limits['max_search_rounds']} 轮，迭代 {limits['max_iterations']} 次，"
            f"执行 {limits['max_execution_ms']} ms，沙箱 TTL {limits['sandbox_ttl_ms']} ms，"
            f"{limits['max_tokens']} Token，费用上限 {str(cost) + ' 微美元' if cost is not None else '未设置'}"
        )
    return "\n".join(lines)


def _edited_fields(current: GoalCardVersion | None, fields: dict, message_id: str) -> dict:
    def edit(value: str | None, previous: GoalFact | None = None) -> GoalFact:
        if previous is not None and previous.value == value:
            return previous
        if value is None:
            return GoalFact(value=None, level=FactLevel.UNKNOWN, source_refs=(message_id,))
        return _user_fact(value, message_id)

    updates = {}
    for field in _GOAL_FIELDS:
        if field in fields:
            updates[field] = edit(fields[field], getattr(current, field, None))
    if "environment" in fields:
        previous = {item.name: item for item in current.environment} if current else {}
        environment = []
        for item in fields["environment"]:
            name, value = item["name"], item["value"]
            if name in previous and previous[name].value == value:
                environment.append(previous[name])
            else:
                environment.append(EnvironmentFact(name=name, **edit(value).model_dump()))
        updates["environment"] = tuple(environment)
    for field in _LIST_LABELS:
        if field not in fields:
            continue
        # Each retained occurrence keeps its own evidence even when the list is reordered.
        by_value = defaultdict(deque)
        for old in getattr(current, field, ()):
            by_value[old.value].append(old)
        updates[field] = tuple(
            by_value[value].popleft() if by_value[value] else edit(value) for value in fields[field]
        )
    if "research_mode" in fields:
        updates.update(research_mode=fields["research_mode"], specified_solution=fields.get("specified_solution"))
    if "budget" in fields:
        updates["budget"] = fields["budget"]
    return updates


def _goal_updates(updates: tuple[FactUpdate, ...], current: GoalCardVersion | None) -> dict:
    """Keep model evidence and the user's ordering, including repeated list fields."""
    facts = {}
    lists: dict[str, list[GoalFact]] = {}
    environment = {item.name: item for item in current.environment} if current else {}
    for update in updates:
        field, _, name = update.field_path.partition(".")
        if field in _GOAL_FIELDS and not name:
            facts[field] = update.fact
        elif field in {"reproduction_steps", "constraints", "acceptance_criteria"}:
            lists.setdefault(field, []).append(update.fact)
        elif field == "environment":
            key = name.strip() or "environment"
            environment[key] = EnvironmentFact(name=key, **update.fact.model_dump())
            facts["environment"] = tuple(environment.values())
    for field, items in lists.items():
        facts[field] = tuple(items)
    return facts


def _next_goal(
    db: Connection, task_id: str, current: GoalCardVersion | None, updates: dict, at: datetime,
) -> GoalCardVersion:
    if current is None:
        values = dict(
            task_id=task_id, goal_id=f"goal-{task_id}", research_mode=ResearchMode.AUTO_DISCOVER,
            budget=initial_budget(db, task_id), goal=_UNKNOWN, observed_behavior=_UNKNOWN,
            expected_behavior=_UNKNOWN, acceptance_criteria=(_UNKNOWN,),
        )
    else:
        values = current.model_dump(exclude={"content_hash"})
    values.update(updates)
    if "acceptance_criteria" in updates:
        values["independent_acceptance"] = True
    elif "expected_behavior" in updates and (
        current is None or (
            not current.independent_acceptance and current.acceptance_criteria == (current.expected_behavior,)
        )
    ):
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
