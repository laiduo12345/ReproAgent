"""User input and review commands, with event writes in the same SQLite transaction."""

import asyncio
import json
import logging
from collections import defaultdict, deque
from collections.abc import Callable
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from sqlite3 import Connection
from uuid import uuid4

from reproagent.application.approvals import apply_reviewed_budget
from reproagent.domain.enums import FactLevel, ResearchMode, TaskStatus, WaitingReason
from reproagent.domain.models import EnvironmentFact, GoalCardVersion, GoalFact, Task, TaskMessage
from reproagent.domain.ports import (
    ClarificationResult, ClarificationRetriesExhausted, ConversationMessage, FactUpdate, RunContext, RunnerError,
)
from reproagent.domain.state_machine import (
    ConfirmationConflict, ConfirmGoal, NotFound, StaleConfirmation, TaskChange, Transition,
)
from reproagent.infrastructure.agent.outbound import OutboundDenied, OutboundPolicy
from reproagent.infrastructure.search.clarification import supplied_links
from reproagent.domain.ports import ApprovalUnavailable
from reproagent.infrastructure.agent.settings import CredentialUnavailable
from reproagent.infrastructure.storage.budget_defaults import freeze_task_defaults, initial_budget
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.events import EventRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository, _at_to_millis

from .clarification import incomplete_goal_hint, is_confirmation
from .clarification_stream import ClarificationStream, Turn
from .commands import put, setting
from .orchestrator import ReviewContext, TaskOrchestrator
from .workspace_inputs import workspace_inputs

_UNKNOWN = GoalFact(value=None, level=FactLevel.UNKNOWN)
_GOAL_FIELDS = ("goal", "observed_behavior", "expected_behavior")


def can_edit_goal(task: Task) -> bool:
    return task.status is TaskStatus.CREATED or task.waiting_reason is WaitingReason.CONFIRM_GOAL


def _latest_input(db, task_id):
    row = db.execute("SELECT message_id FROM messages WHERE task_id=? AND role='user' ORDER BY seq DESC LIMIT 1",
                     (task_id,)).fetchone()
    return row[0] if row else None


def active_id(db: Connection, task_id: str) -> str | None:
    row = db.execute("SELECT turn_id FROM clarification_turns WHERE task_id=? AND status='generating'",
                     (task_id,)).fetchone()
    return row[0] if row else None


def require_idle(db: Connection, task_id: str):
    if active_id(db, task_id):
        raise ConfirmationConflict("目标正在更新，请在更新后重新审阅。")


class TaskCommands:
    def __init__(self, path: Path, tasks: TaskRepository, events: EventRepository,
                 clarify: Callable, stream: ClarificationStream, outbound: OutboundPolicy | None):
        self.path = path
        self.tasks = tasks
        self.events = events
        self.clarify = clarify
        self.stream = stream
        self.outbound = outbound

    def recover(self):
        """An API restart cannot resume an upstream transport. Never charge for an automatic retry."""
        with self._transaction() as tx:
            for task_id, reply_id, retry_of in tx.db.execute(
                "SELECT task_id,reply_id,retry_of FROM clarification_turns WHERE status='generating'"
            ).fetchall():
                tx.db.execute("UPDATE clarification_turns SET status='failed' WHERE reply_id=?", (reply_id,))
                tx.add_message(task_id, TaskMessage(
                    message_id=reply_id, role="assistant", created_at=datetime.now(UTC),
                    text="服务重启，本轮澄清已中断。请在本对话中继续。", retry_of=retry_of,
                ))

    def create(self, prompt: str | None, *, outbound: OutboundPolicy | None, task_id: str,
               receipt: str | None = None):
        at = datetime.now(UTC)
        message = TaskMessage(
            message_id=uuid4().hex, role="user", text=prompt, created_at=at,
        ) if prompt is not None else None
        with self._transaction() as tx:
            if (tx.db.execute("SELECT 1 FROM tasks WHERE task_id=?", (task_id,)).fetchone()
                    or tx.db.execute("SELECT 1 FROM extension_receipts WHERE submission_id=?", (task_id,)).fetchone()):
                raise ConfirmationConflict("该任务已保存，请重新读取。")
            if receipt:
                tx.db.execute("INSERT INTO extension_receipts VALUES (?,?,?)", (task_id, receipt, _at_to_millis(at)))
            task = self.tasks.create_task(task_id, at=at, connection=tx.db)
            freeze_task_defaults(tx.db, task_id, _at_to_millis(at))
            if outbound:
                outbound.grant(tx.db, task_id)
            tx.status_event(task, at)
            if message is not None:
                tx.add_message(task_id, message)
                turn = self._register(tx, task, message)
        if message is not None:
            self.stream.start(turn, self._clarify(turn, message, outbound))
        return message

    def latest_input(self, task_id: str) -> str | None:
        with closing(connect(self.path)) as db:
            return _latest_input(db, task_id)

    def submit(self, task_id: str, message: TaskMessage, review: ReviewContext | None, *,
               prior_input: str | None = None, check_order: bool = False, staged=()):
        previous = self.stream.active.get(task_id)
        with self._transaction() as tx:
            task = self.tasks.get_task(task_id, connection=tx.db)
            if tx.db.execute("SELECT 1 FROM messages WHERE message_id=?", (message.message_id,)).fetchone():
                raise ConfirmationConflict("该消息已保存，请重新读取。")
            if check_order and prior_input != _latest_input(tx.db, task_id):
                raise ConfirmationConflict("已有更新的输入，请核对后重新发送。")
            if staged:
                from .uploads import consume
                consume(tx.db, task_id, staged)
            explicit_confirmation = not message.attachments and not message.source and is_confirmation(message.text)
            if review is not None or explicit_confirmation:
                require_idle(tx.db, task_id)
            if review is not None:
                goal = self.tasks.get_goal_draft(task_id, connection=tx.db)
                if task.revision != review.expected_revision or not goal or goal.reference() != review.reviewed:
                    raise StaleConfirmation("The task revision has changed.")
                # Only exact, explicit confirmation phrases may freeze the reviewed version.
                # A message with new constraints must go back through normal clarification.
                if explicit_confirmation:
                    TaskOrchestrator(tx).confirm_goal_from_message(
                        task_id, _conversation_message(message), ClarificationResult(confirms_goal=True),
                        reviewed_goal=review,
                    )
                    tx.add_message(task_id, message)
                    return
            if not can_edit_goal(task):
                tx.add_message(task_id, message)
                return
            if previous:
                stopped = self._finish(tx, previous, "stopped", previous.text)
            tx.add_message(task_id, message)
            task = self._advance(tx, task, message.created_at)
            turn = self._register(tx, task, message)
        # No await between the commit and replacing the live turn on the application loop.
        if previous:
            self.stream.finish(previous, "stopped", stopped)
        self.stream.start(turn, self._clarify(turn, message, self.outbound))

    def _advance(self, tx, task, at):
        revision = task.revision + 1
        tx.db.execute(
            "UPDATE tasks SET revision = ?, updated_at = ? WHERE task_id = ?",
            (revision, _at_to_millis(at), task.task_id),
        )
        task = task.model_copy(update={"revision": revision})
        tx.status_event(task, at)
        return task

    def _register(self, tx, task, message, *, retry_of=None):
        turn_id = uuid4().hex if retry_of else message.message_id
        turn = Turn(task.task_id, turn_id, task.revision, retry_of=retry_of)
        tx.db.execute(
            """INSERT INTO clarification_turns (turn_id,task_id,input_id,reply_id,retry_of,status)
               VALUES (?,?,?,?,?,'generating')""",
            (turn.turn_id, turn.task_id, message.message_id, turn.reply_id, retry_of),
        )
        return turn

    def retry(self, task_id: str, reply_id: str) -> str:
        with self._transaction() as tx:
            task = self.tasks.get_task(task_id, connection=tx.db)
            require_idle(tx.db, task_id)
            row = tx.db.execute(
                """SELECT input_id, status FROM clarification_turns WHERE task_id=? AND reply_id=?""",
                (task_id, reply_id),
            ).fetchone()
            if not row:
                raise NotFound("未找到该任务的回复。")
            if not can_edit_goal(task) or row[1] != "failed" or tx.db.execute(
                "SELECT 1 FROM clarification_turns WHERE retry_of=? AND status <> 'stopped'", (reply_id,)
            ).fetchone():
                raise ConfirmationConflict("这条回复已重试或当前任务不允许重试，请刷新对话。")
            source = next(m for m in self.tasks.list_messages(task_id, connection=tx.db)
                          if m.message_id == row[0] and m.role == "user")
            task = self._advance(tx, task, datetime.now(UTC))
            turn = self._register(tx, task, source, retry_of=reply_id)
        self.stream.start(turn, self._clarify(turn, source, self.outbound))
        return turn.turn_id

    def _finish(self, tx, turn: Turn, status: str, text: str) -> TaskMessage | None:
        updated = tx.db.execute(
            "UPDATE clarification_turns SET status=?,steps_json=? WHERE turn_id=? AND status='generating'",
            (status, json.dumps(turn.steps, ensure_ascii=False), turn.turn_id),
        )
        if not updated.rowcount or not text.strip():
            return None
        reply = TaskMessage(
            message_id=turn.reply_id, role="assistant", created_at=datetime.now(UTC), text=text,
            generation_status=status if status in ("failed", "stopped") else None,
            generation_steps=tuple(turn.steps), retry_of=turn.retry_of,
        )
        tx.add_message(turn.task_id, reply)
        return reply

    def stop(self, task_id: str, turn_id: str):
        turn = self.stream.active.get(task_id)
        with self._transaction() as tx:
            row = tx.db.execute("SELECT status FROM clarification_turns WHERE task_id=? AND turn_id=?",
                                (task_id, turn_id)).fetchone()
            if not row:
                raise NotFound("Unknown clarification.")
            if row[0] != "generating":
                return row[0]
            if not turn or turn.turn_id != turn_id:
                raise ConfirmationConflict("该轮次已经变化，请刷新对话。")
            reply = self._finish(tx, turn, "stopped", turn.text)
        self.stream.finish(turn, "stopped", reply)
        return "stopped"

    def edit_goal(
        self, task_id: str, expected_revision: int, fields: dict,
    ) -> GoalCardVersion:
        with self._transaction() as tx:
            task = self.tasks.get_task(task_id, connection=tx.db)
            require_idle(tx.db, task_id)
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
            require_idle(tx.db, task_id)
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

        if turn := self.stream.active.get(task_id):
            self.stream.finish(turn, "stopped", None)

    async def _clarify(self, turn: Turn, sent: TaskMessage, policy: OutboundPolicy | None):
        task_id = turn.task_id

        def delta(kind, value):
            self.stream.emit(turn, kind, value)

        async def emit(event):
            delta(event.type, event.message)

        def current():
            return self.stream.active.get(task_id) is turn

        context = RunContext(task_id=task_id, run_id=turn.turn_id, emit_event=emit,
                             tool_call_allowed=current, on_delta=delta)
        try:
            goal = self.tasks.get_goal_draft(task_id)
            # Replay the selected input exactly once, even when it includes an upload
            # or an imported source. Never replay a failed assistant response.
            messages = tuple(_conversation_message(m) for m in self.tasks.list_messages(task_id)
                             if not m.generation_status and m.message_id != sent.message_id)
            messages += (_conversation_message(sent),)
            delta("stage", "正在提取事实")
            if not sent.attachments and not sent.source and is_confirmation(sent.text):
                # A plain confirmation without a reviewed version can never authorize research.
                result = ClarificationResult(confirms_goal=True)
            elif self.outbound is None:
                result = await self.clarify(context, messages, goal=goal)
            else:
                delta("stage", "正在等待模型响应")
                result = await self.clarify(context, messages, goal=goal, policy=policy)
            if not current():
                return
            delta("stage", "正在更新目标卡片")
            goal_version = None
            with self._transaction() as tx:
                task = self.tasks.get_task(task_id, connection=tx.db)
                if task.revision != turn.revision or not can_edit_goal(task):
                    status = "stopped"
                    reply = self._finish(tx, turn, status, turn.text)
                else:
                    at = datetime.now(UTC)
                    facts = _goal_updates(result.fact_updates, goal)
                    if facts or (goal is None and not result.confirms_goal):
                        if goal is None and "goal" not in facts and sent.text.strip():
                            facts["goal"] = _user_fact(sent.text.strip().splitlines()[0][:160], sent.message_id)
                        draft = _next_goal(tx.db, task_id, goal, facts, at)
                        result_task = tx.commit_transition(task_id, turn.revision, draft, at=at)
                        goal_version = result_task.draft.reference().model_dump(mode="json")
                    text = turn.text or "\n".join(result.questions)
                    if not turn.text and result.confirms_goal and not result.fact_updates:
                        text = incomplete_goal_hint(goal) or "请核对目标卡片，确认无误后点击「确认目标」。"
                    if not text.strip():
                        text = ("已更新目标卡片，请审阅。" if goal_version else "已记录这条补充，当前目标没有变化。")
                    status = "completed"
                    reply = self._finish(tx, turn, status, text)
            self.stream.finish(turn, status, reply, goal_version=goal_version)
        except asyncio.CancelledError:
            # Stop and supersession already published a terminal state. Shutdown is recovered at startup.
            raise
        except Exception as error:
            if not current():
                return
            if not isinstance(error, (RunnerError, ApprovalUnavailable)):
                logging.getLogger(__name__).error("Clarification %s failed (%s)", turn.turn_id, type(error).__name__)
            reason = (str(error) if isinstance(error, (OutboundDenied, CredentialUnavailable, ClarificationRetriesExhausted, ApprovalUnavailable))
                      else "澄清服务暂时不可用，请稍后在本对话中继续。")
            text = turn.text or "任务和消息已保存。" + reason
            with self._transaction() as tx:
                reply = self._finish(tx, turn, "failed", text)
            self.stream.finish(turn, "failed", reply)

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
            approved = []
            for message in messages:
                if message.role != "user" or not message.attachments:
                    continue
                selection = setting(self.db, "research-files:" + message.message_id)
                if selection is not None:
                    message = message.model_copy(update={"attachments": tuple(
                        a for a in message.attachments if a.filename in selection["inputs"]
                    )})
                approved.append(message)
            confirmed_inputs = workspace_inputs(approved)
        result = self.tasks.commit_transition(
            task_id, expected_revision, change, at=at, connection=self.db,
        )
        if confirmed_inputs is not None:
            confirmation = result.approved.confirmation
            put(self.db, "goal-inputs:" + confirmation.confirmation_id,
                {"files": [item.model_dump(mode="json") for item in confirmed_inputs],
                 "imports": [m.message_id for m in messages if m.role == "user" and m.source],
                 "supplied_urls": supplied_links([_conversation_message(m) for m in messages])},
                _at_to_millis(at))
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
        ceiling = f"{Decimal(cost) / 1_000_000} 美元" if cost is not None else "未设置"
        lines.append(
            f"预算 · 搜索 {limits['max_search_rounds']} 轮，迭代 {limits['max_iterations']} 次，"
            f"执行 {Decimal(limits['max_execution_ms']) / 1000} 秒，"
            f"沙箱保留时长 {Decimal(limits['sandbox_ttl_ms']) / 1000} 秒，"
            f"{limits['max_tokens']} Token，费用上限 {ceiling}"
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
    extra = setting(db, "budget_extension:" + task_id)
    if extra and extra.get("clarification"):
        values["budget"] = extra["limits"]
        db.execute("DELETE FROM settings WHERE key=?", ("budget_extension:" + task_id,))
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
        attachments=tuple(message.attachments), imported=message.source is not None,
    )


def _user_fact(value: str, message_id: str) -> GoalFact:
    return GoalFact(value=value, level=FactLevel.CONFIRMED, source_refs=(message_id,))
