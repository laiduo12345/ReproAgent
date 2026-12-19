
"""Consume SQLite jobs using the confirmed task snapshots and a background heartbeat."""

import asyncio
import errno
import json
import logging
import sqlite3
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, nullcontext
from datetime import UTC, datetime, timedelta
from dataclasses import replace
from threading import Event, Thread
from time import monotonic_ns, time_ns
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError

from reproagent.infrastructure.storage.live_budget import current, live_session
from reproagent.application.approvals import live_approver
from reproagent.application.blocker_research import BlockerResearch, enqueue_blocker_research, verify_blocker_source
from reproagent.application.failure_analysis import infrastructure_failure
from reproagent.application import research_chat, research_recovery
from reproagent.application.research_attempts import attempts, ResearchAttempts
from reproagent.application.commands import change_status, put, setting
from reproagent.infrastructure.research_live import publish, current as preview
from reproagent.application.recovery import RecoveryCoordinator
from reproagent.application.research_review import next_plan, reviewed_plan
from reproagent.application.task_control import park_if_requested, park_uncertain, reconcile, verify_output_artifacts

from reproagent.domain import research_events
from reproagent.worker.execution_log import ExecutionLog
from reproagent.domain.models import BudgetLimits
from reproagent.domain.enums import ExecutionStage, RunStatus, TaskStatus
from reproagent.domain.models import BudgetUsage, PlanDraft, Task, VersionRef
from reproagent.domain.ports import (
    ApprovalRevisionRequired, ApprovalUnavailable, BudgetExceeded, ResearchResult, RunContext, RunnerError, RunnerEvent,
)
from reproagent.domain.research_outcome import ResearchOutcome
from reproagent.domain.state_machine import ConfirmPlan, FinishTask, TransitionError
from reproagent.infrastructure.agent.turns import configured_for_tools
from reproagent.infrastructure.agent.outbound import OutboundDenied, RequestLimitExceeded, grant_record
from reproagent.infrastructure.agent.settings import CredentialUnavailable
from reproagent.infrastructure.storage.artifacts import LocalArtifactStore
from reproagent.infrastructure.storage.resources import ResourceExceeded, measure_resources
from reproagent.infrastructure.storage.budget_ledger import (
    BudgetOperationReplay, SQLiteBudgetLedger, has_job_charges, job_operation,
)
from reproagent.infrastructure.storage.events import EventRepository
from reproagent.application.agents.errors import LeaseAbort
from reproagent.infrastructure.storage.jobs import ClaimedJob, JobRepository, LeaseLost
from reproagent.infrastructure.storage.task_repository import TaskRepository, record_research_outcome

from .workflow import ResearchWork, RunOutput, Workflow

logger = logging.getLogger(__name__)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_JOB_STAGES = {"research": TaskStatus.RESEARCHING, "execute": TaskStatus.EXECUTING}


async def _execute_live(workflow, context, package, ledger, ticket, allowance):
    """Keep the coroutine, sandbox and reservation until a decision or lease loss."""
    gate = current.get()
    sandbox = getattr(workflow, "sandbox", None)
    if hasattr(sandbox, "pause_for_budget"):
        gate.sandbox = sandbox
    started = gate.clock()
    operation = asyncio.create_task(workflow.execute(context, package))
    try:
        while not operation.done():
            await gate.ready()
            remaining = allowance / 1000 - (gate.clock() - started)
            if remaining <= 0:
                await ledger.ensure(context.task_id, "execution_ms", max(1, int(-remaining * 1000) + 1))
                extra = ledger.read(context.task_id).remaining.execution_ms
                ledger.grow(context.task_id, ticket, "execution_ms", extra)
                allowance += extra
                continue
            await asyncio.wait({operation}, timeout=remaining)
        return operation.result()
    finally:
        operation.cancel()
        await asyncio.gather(operation, return_exceptions=True)
        gate.sandbox = None


class Worker:
    def __init__(
        self, jobs: JobRepository, tasks: TaskRepository, events: EventRepository,
        workflow: Workflow | Callable[[ClaimedJob], AbstractAsyncContextManager[Workflow]],
        *, interactive_budgets: bool = False, lease_ms: int = 9_000, heartbeat_ms: int = 2_000,
    ) -> None:
        if not 0 < heartbeat_ms < lease_ms:
            raise ValueError("Expected 0 < heartbeat_ms < lease_ms.")
        self.jobs = jobs
        self.tasks = tasks
        self.recovery = RecoveryCoordinator(tasks.path)
        self.events = events
        self.workflow = workflow
        self.interactive_budgets = interactive_budgets
        self.lease_ms = lease_ms
        self.heartbeat_ms = heartbeat_ms
        self._worker_id = uuid4().hex

    async def run_once(self) -> bool:
        """Consume one job if available, returning whether a job was claimed."""

        lease_owner = f"{self._worker_id}/{uuid4().hex}"
        await asyncio.to_thread(self.recovery.scan)
        job = await asyncio.to_thread(self.jobs.claim, lease_owner, lease_ms=self.lease_ms)
        if job is None:
            return False

        stop = Event()
        lost = Event()
        loop = asyncio.get_running_loop()
        if self.interactive_budgets:
            with live_session(live_approver(self.tasks.path, job.task_id, job)):
                execution = asyncio.create_task(self._process(job))
        else:
            execution = asyncio.create_task(self._process(job))

        def heartbeat() -> None:
            while not stop.wait(self.heartbeat_ms / 1000):
                try:
                    self.jobs.renew(job, lease_ms=self.lease_ms)
                except LeaseLost:
                    lost.set()
                    loop.call_soon_threadsafe(execution.cancel)
                    return
                except sqlite3.OperationalError:
                    logger.exception("Could not renew the lease for job %s", job.job_id)

        thread = Thread(target=heartbeat, name="job-heartbeat", daemon=True)
        thread.start()
        try:
            await execution
        except LeaseLost:
            logger.warning("Job %s lost its lease", job.job_id)
        except asyncio.CancelledError:
            if not lost.is_set():
                raise
            logger.warning("Job %s lost its lease", job.job_id)
        finally:
            stop.set()
            thread.join()
            reconcile(self.tasks.path, acknowledged=job.worker_id, task_id=job.task_id)
        return True

    async def _process(self, job: ClaimedJob) -> None:
        task = self.tasks.get_task(job.task_id)
        usage = None
        if task.status is not _JOB_STAGES.get(job.kind):
            logger.warning("Job %s (%s) cannot run in task state %s", job.job_id, job.kind, task.status)
            self.jobs.finish(job, "FAILED")
            return

        try:
            with self.jobs.active_lease(job) as (db, _):
                grant = grant_record(db, job.task_id)
            if grant and grant["used"] >= grant["limit"]:
                if gate := current.get():
                    await gate.extend("requests", grant["limit"], grant["used"] + 1, 2**31 - 1)
                else:
                    raise RequestLimitExceeded(grant["used"] + 1)
            live = publish(self.tasks.path, job, task.revision) if job.kind == "research" else nullcontext()
            monitor = nullcontext()
            if job.kind == "execute" and job.run_id and task.package_version:
                spec = self.tasks.get_package_version(job.task_id, task.package_version).environment_spec
                monitor = measure_resources(self.tasks.path, job.task_id, job.run_id, spec.disk_bytes)
            with live, monitor as usage:
                result = await self._dispatch(job, task)
        except ResourceExceeded as error:
            self._finish(job, task, FinishTask.FAIL, error=str(error))
        except RequestLimitExceeded as error:
            SQLiteBudgetLedger(self.tasks.path).stop_requests(job, error.minimum)
            return
        except BudgetOperationReplay:
            with self.jobs.active_lease(job) as (db, now):
                park_uncertain(self.tasks.path, db, job.task_id, now)
            return
        except (BudgetExceeded, ApprovalRevisionRequired):
            # The task is already waiting for the user and the old lease has been retired.
            return
        except ApprovalUnavailable:
            self._finish(job, task, FinishTask.FAIL, error="ApprovalUnavailable")
        except LeaseAbort as error:
            raise LeaseLost(job.job_id) from error
        except LeaseLost:
            raise
        except asyncio.CancelledError:
            # A lost lease must also reject the shutdown path.
            self._finish(job, task, FinishTask.FAIL, error="Interrupted")
            raise
        except CredentialUnavailable as error:
            logger.error("Job %s (%s) failed: %s %s", job.job_id, job.kind, error.code, error)
            self._finish(job, task, FinishTask.FAIL, error=error.code)
        except Exception as error:
            if usage and usage.stop:
                self._finish(job, task, FinishTask.FAIL, error=usage.stop)
                return
            logger.exception("Job %s (%s) failed", job.job_id, job.kind)
            if isinstance(error, OSError) and error.errno == errno.ENOSPC:
                self._finish(job, task, FinishTask.FAIL, error="HostDiskFull")
                return
            followup = None
            if job.kind == "execute" and job.run_id and task.package_version and not isinstance(error, OutboundDenied):
                followup = self._failure_followup(job, task, type(error).__name__)
            self._finish(job, task, FinishTask.EXECUTION_FOLLOWUP if followup else FinishTask.FAIL,
                         error=type(error).__name__, failure=followup)
        else:
            if result is None:  # Parked before dispatch.
                return
            if isinstance(result, ResearchWork):
                change = result.draft
                if change is None:
                    change = (FinishTask.RESEARCH_BUDGET if result.status == "budget_exhausted"
                              else FinishTask.RESEARCH_FOLLOWUP)
                try:
                    self._finish(job, task, change, research=result)
                except ValidationError:
                    # The transaction rolled back. Publish a technical failure without the invalid adapter data.
                    logger.exception("Invalid research output for job %s", job.job_id)
                    self._finish(job, task, FinishTask.FAIL, error="ValidationError")
            else:
                change = FinishTask.EXECUTION_FOLLOWUP if result.blocker_research else FinishTask.COMPLETE
                self._finish(job, task, change, run_output=result)

    def _failure_followup(self, job, task, error):
        # Even a provider initialization fault can precede creation of the Workflow or the first attempt.
        with self.jobs.active_lease(job) as (db, _):
            if isinstance(self.workflow, Workflow):
                if not self.workflow.analyzes_failures():
                    return None
            elif not configured_for_tools(db, job.task_id, "research"):
                return None
            row = db.execute("""
                SELECT json_extract(payload_json, '$.stage') FROM events
                WHERE task_id=? AND run_id=? AND type='execution.stage_changed' ORDER BY seq DESC LIMIT 1
            """, (job.task_id, job.run_id)).fetchone()
        package = self.tasks.get_package_version(job.task_id, task.package_version)
        return infrastructure_failure(package, job.run_id, error, row[0] if row else "initialization")

    async def _dispatch(self, job: ClaimedJob, task: Task) -> ResearchWork | RunOutput | None:
        token = attempts.set(None)
        try:
            return await self._run_job(job, task)
        finally:
            attempts.reset(token)

    async def _run_job(self, job: ClaimedJob, task: Task) -> ResearchWork | RunOutput | None:
        with self.jobs.active_lease(job) as (db, now):
            output = setting(db, "checkpoint:" + job.job_id)
            if not self.recovery.matches(db, task, job, output):
                if self.tasks.get_task(task.task_id, connection=db).revision == task.revision:
                    self.recovery.require_review(db, task.task_id, job.job_id, now, "checkpoint_mismatch")
                return None
            if park_if_requested(self.tasks.path, db, task, job, now, lambda: output):
                return None
            if output is None and has_job_charges(db, job):
                park_uncertain(self.tasks.path, db, job.task_id, now)
                return None
        if output is not None:
            model = ResearchWork if job.kind == "research" else RunOutput
            try:
                result = TypeAdapter(model).validate_python(output)
            except ValidationError:
                result = None
            if result is not None and await verify_output_artifacts(self.tasks.path, output):
                return result
            with self.jobs.active_lease(job) as (db, now):
                if self.tasks.get_task(task.task_id, connection=db).revision == task.revision:
                    cause = "artifact_mismatch" if result is not None else "invalid_publication"
                    self.recovery.require_review(db, task.task_id, job.job_id, now, cause)
            return None

        def tool_call_allowed() -> bool:
            try:
                with self.jobs.active_lease(job) as (db, _):
                    current = self.tasks.get_task(job.task_id, connection=db)
                    return current.status == _JOB_STAGES[job.kind] and current.revision == task.revision
            except LeaseLost:
                return False

        ledger = SQLiteBudgetLedger(self.tasks.path)

        async def charge_iteration(candidate_id: str, round_number: int) -> None:
            usage = BudgetUsage(iterations=1)
            ticket = await ledger.reserve(
                task_id=job.task_id, run_id=job.run_id, job=job,
                operation_id=job_operation(job, f"iteration:{candidate_id}:{round_number}"), estimate=usage,
            )
            await ledger.settle(ticket, usage)

        execution_log = ExecutionLog()

        async def emit(event: RunnerEvent) -> None:
            if job.kind == "research":
                progress = research_events.research_progress(event.type, event.message, job.job_id)
                if progress is None:
                    return
                if event.type in {"research_collect", "research_generate", "research_validate", "research_intent"}:
                    if sender := preview.get():
                        sender("replace_stage", progress["summary"])
                    return
                if event.type == "tool_audit":
                    # Calls can finish or fail after authorization expires. Only audit writes
                    # survive lease loss. Normal progress and publication remain fenced.
                    self.events.append(
                        event_id=uuid4().hex, task_id=job.task_id, type="research.progress",
                        timestamp=time_ns() // 1_000_000, payload=progress,
                    )
                else:
                    with self.jobs.active_lease(job) as (db, now):
                        self._append(job, "research.progress", progress, db, now)
                return
            log = execution_log.payload(event)
            if event.type == "tool_audit":
                # A denial must remain visible even when the job's lease has expired.
                self.events.append(
                    event_id=uuid4().hex, task_id=job.task_id, run_id=job.run_id,
                    type="log", timestamp=time_ns() // 1_000_000,
                    payload=log,
                )
                return
            with self.jobs.active_lease(job) as (db, now):
                if event.type in ExecutionStage:
                    self._append(job, "execution.stage_changed", {
                        "stage": event.type, "status": RunStatus.RUNNING,
                    }, db, now)
                self._append(job, "log", log, db, now)

        payload = json.loads(job.payload_json)
        context = RunContext(
            approved_budget=BudgetLimits.model_validate(payload["approved_budget"]) if "approved_budget" in payload else None,
            task_id=job.task_id, run_id=job.run_id or job.job_id, job_id=job.job_id, revision=task.revision,
            emit_event=emit, tool_call_allowed=tool_call_allowed,
            remaining_iterations=(lambda: ledger.read(job.task_id).remaining.iterations) if job.kind == "execute" else None,
            charge_iteration=charge_iteration if job.kind == "execute" else None,
        )
        blocker_research = BlockerResearch.model_validate(payload["blocker_research"]) if "blocker_research" in payload else None
        if blocker_research:
            with self.jobs.active_lease(job) as (db, _):
                verify_blocker_source(db, task, blocker_research)
        if job.kind == "research":
            reference = VersionRef.model_validate(payload["goal_version"])
            if reference != task.goal_version:
                raise RunnerError("The research job does not refer to the task's confirmed goal.")
            goal = self.tasks.get_goal_version(job.task_id, reference)
            budget = ledger.read(task.task_id)
            session = ResearchAttempts(self.jobs, job, self.tasks.path)
            attempts.set(session)
            exhausted = budget.research_exhausted_dimension
            can_continue = (session.searches or payload.get("conversation") or payload.get("revalidate")
                            or (blocker_research and blocker_research.blocker.diagnostics))
            if current.get():
                for dimension in ("search_rounds", "tokens", "iterations", "cost_usd_micros"):
                    if dimension in budget.exhausted and not (dimension == "search_rounds" and can_continue):
                        await ledger.ensure(job.task_id, dimension)
                budget = ledger.read(task.task_id)
                exhausted = budget.research_exhausted_dimension
            if exhausted and not (exhausted == "search_rounds" and can_continue):
                result = ResearchResult(evidence=(), candidates=(), budget_exhausted=True)
                return ResearchWork("budget_exhausted", result, exhausted_dimension=exhausted)
        if blocker_research:
            artifacts = LocalArtifactStore(self.tasks.path)
            for ref in blocker_research.blocker.artifacts:
                if await artifacts.verify_integrity(ref.artifact_id) != ref:
                    raise RunnerError("The execution blocker evidence no longer matches its digest.")
        resources = self.workflow(job) if callable(self.workflow) else nullcontext(self.workflow)
        async with resources as workflow:
            if job.kind == "research":
                context = replace(context, approved_budget=budget.limits, confirmed_goal=goal,
                                  remaining_searches=budget.remaining.search_rounds + session.searches)
                if blocker_research:
                    package = self.tasks.get_package_version(job.task_id, blocker_research.package_version)
                    return await workflow.draft_after_blocker(context, goal, package, blocker_research.blocker)
                if ref := payload.get("revalidate"):
                    from .runtime import confirmed_inputs
                    old = reviewed_plan(self.tasks.path, job.task_id, {"draft_version": ref})
                    await emit(RunnerEvent(type="research_validate", message=""))
                    try:
                        draft, validated = await research_recovery.revalidate(
                            self.tasks.path, context, workflow, goal, old, payload,
                            confirmed_inputs(self.tasks.path, self.tasks, job.task_id),
                        )
                    except RunnerError as exc:
                        with self.jobs.active_lease(job) as (db, now):
                            research_chat.append_message(db, self.tasks.path, task.task_id, now, role="assistant",
                                                         text=f"方案未恢复。{exc}")
                        raise
                    return ResearchWork("reviewable", validated, draft)
                feedback = payload.get("research_feedback")
                chat = payload.get("conversation")
                if chat:
                    await emit(RunnerEvent(type="research_intent", message=""))
                    feedback = await self._discuss(job, task, context, workflow, goal, chat)
                    if feedback is None:
                        return None
                if feedback:
                    context = replace(
                        context, research_feedback=feedback["feedback"], remaining_searches=budget.remaining.search_rounds + session.searches,
                        reference_inputs=feedback.get("references", ()),
                        previous_plan=reviewed_plan(self.tasks.path, job.task_id, feedback),
                        keep_candidate_ids=tuple(feedback["keep_candidate_ids"]),
                    )
                await emit(RunnerEvent(type="research_collect", message=""))
                async def draft():
                    return await workflow.draft_plan(context, goal)
                work = await session.run(draft)
                if work.draft:
                    await emit(RunnerEvent(type="research_validate", message=""))
                return work

            reference = VersionRef.model_validate(payload["package_version"])
            if reference != task.package_version or job.run_id is None:
                raise RunnerError("The execution job does not refer to a run and the confirmed package.")
            package = self.tasks.get_package_version(job.task_id, reference)
            budget = ledger.read(task.task_id)
            context = replace(
                context, approved_budget=budget.limits,
                confirmed_goal=self.tasks.get_goal_version(job.task_id, package.goal_version),
            )
            if current.get():
                for key in ("execution_ms", "iterations", "tokens", "cost_usd_micros"):
                    await ledger.ensure(job.task_id, key)
                budget = ledger.read(job.task_id)
                context = replace(context, approved_budget=budget.limits)
            allowance = max(1, budget.remaining.execution_ms)
            ticket = await ledger.reserve(
                task_id=job.task_id, run_id=job.run_id, job=job, operation_id=job_operation(job, "execution"),
                estimate=BudgetUsage(execution_ms=allowance),
            )
            gate = current.get()
            start = gate.clock() if gate else monotonic_ns()
            deadline = asyncio.timeout(allowance / 1000)
            try:
                if gate:
                    return await _execute_live(workflow, context, package, ledger, ticket, allowance)
                async with deadline:
                    return await workflow.execute(context, package)
            except TimeoutError:
                if not deadline.expired():
                    raise
                raise BudgetExceeded("execution_ms") from None
            finally:
                elapsed = int((gate.clock() - start) * 1000) if gate else (monotonic_ns() - start) // 1_000_000
                await ledger.settle(
                    ticket, BudgetUsage(execution_ms=elapsed),
                    elapsed_ms=elapsed, download_ms=getattr(getattr(workflow, "sandbox", None), "download_ms", None),
                    scheduling_ms=job.scheduling_ms, timed_out=deadline.expired(),
                )

    async def _discuss(self, job, task, context, workflow, goal, chat):
        path = self.tasks.path
        feedback = dict(draft_version=chat["plan"], feedback=chat["feedback"], keep_candidate_ids=chat["keep"])
        draft = reviewed_plan(path, job.task_id, feedback)
        messages = self.tasks.list_messages(job.task_id)
        note = next(m for m in messages if m.message_id == chat["message"])
        local = research_chat.local_direction(note, chat, draft)
        agent = getattr(workflow, "research", None)
        if hasattr(agent, "discuss") and chat["action"] == "auto":
            index = messages.index(note)
            history = [{"role": m.role, "text": m.text[:1200]} for m in messages[max(0,index-6):index]]
            direction = await agent.discuss(context, goal, draft, note, chat, history)
        else:
            direction = local
        if direction.inputs or direction.environment or direction.objective or direction.constraint:
            direction.action = "goal"
        if direction.action != "goal" and chat["running"]:
            direction.action = "research"
        if direction.action == "research":
            with self.jobs.active_lease(job) as (db, now):
                db.execute("DELETE FROM review_drafts WHERE task_id=? AND kind='plan'", (job.task_id,))
                key = "research-answer:" + note.message_id
                if not setting(db, key):
                    answer = research_chat.append_message(db, path, job.task_id, now, role="assistant",
                                                          text=direction.reply)
                    put(db, key, {"message": answer.message_id}, now)
            if sender := preview.get():
                sender("replace_text", "")
            if note.attachments:
                feedback["references"] = note.attachments
                feedback["feedback"] = (feedback["feedback"][:2400] + "\n" + direction.reply[:1500])
            return feedback

        def effects(db, now):
            latest = self.tasks.get_task(job.task_id, connection=db)
            if latest.revision != task.revision:
                raise LeaseLost(job.job_id)
            reason = chat["return_to"] or "research_followup"
            if direction.action == "goal":
                db.execute("DELETE FROM review_drafts WHERE task_id=? AND kind='plan'", (job.task_id,))
                research_chat.propose_goal(db, path, task, goal, note, direction, now)
                reason = "confirm_goal"
            research_chat.append_message(db, path, job.task_id, now, role="assistant", text=direction.reply)
            revision = change_status(path, db, job.task_id, "WAITING_USER", now, reason=reason)
            if direction.action == "options":
                put(db, "research-options:" + job.task_id, {"text": note.text[:3000], "revision": revision}, now)
        self.jobs.finish(job, "SUCCEEDED", effects=effects)
        return None

    def _finish(
        self, job: ClaimedJob, task: Task, change: PlanDraft | FinishTask,
        *, run_output: RunOutput | None = None, error: str | None = None,
        research: ResearchWork | None = None, failure: BlockerResearch | None = None,
    ) -> None:
        result = research or run_output
        output = TypeAdapter(type(result)).dump_python(result, mode="json") if result is not None else None
        if output is not None:
            with self.jobs.active_lease(job) as (db, now):
                self.recovery.remember(db, task, job, output, now)

        def checkpoint(db: sqlite3.Connection, now: int) -> bool:
            return output is not None and park_if_requested(self.tasks.path, db, task, job, now, lambda: output)

        def effects(db: sqlite3.Connection, now: int) -> None:
            db.execute("DELETE FROM settings WHERE key IN (?,?,?,?)",
                       ("checkpoint:" + job.job_id, "publication:" + job.job_id,
                        "control:" + job.task_id, "recovery:" + job.task_id))
            result = self.tasks.commit_transition(
                job.task_id, task.revision, next_plan(db, change) if isinstance(change, PlanDraft) else change,
                at=_EPOCH + timedelta(milliseconds=now), connection=db,
            )
            next_task = result.task
            if isinstance(result.draft, PlanDraft):
                payload = json.loads(job.payload_json)
                blocker = payload.get("blocker_research", {})
                base = (blocker.get("package_version") or payload.get("research_feedback", {}).get("draft_version")
                        or payload.get("conversation", {}).get("plan") or payload.get("revalidate"))
                if base:
                    put(db, f"plan-origin:{job.task_id}:{result.draft.version}", {
                        "base_version": base["version"], "source_run_id": blocker.get("source", {}).get("run_id"),
                    }, now)
                self._append(
                    job, "plan.updated", {"version": result.draft.reference().model_dump()}, db, now,
                )
            if job.kind == "research":
                status = research.status if research else "failed"
                blocker_payload = json.loads(job.payload_json).get("blocker_research")
                followup = BlockerResearch.model_validate(blocker_payload) if blocker_payload else None
                if research and research.exhausted_dimension:
                    put(db, "budget_stop:" + job.task_id, {
                        "dimension": research.exhausted_dimension, "stage": "RESEARCHING", "job_id": job.job_id,
                    }, now)
                retry_reason = {
                    "needs_input": "additional_context", "budget_exhausted": "budget_authorization",
                    "failed": "technical_error",
                }.get(status)
                outcome = ResearchOutcome(
                    job_id=job.job_id, status=status, created_at=next_task.updated_at,
                    source_execution=followup.source if followup else None,
                    sources=research.result.evidence if research else (),
                    questions=research.result.questions if research else (),
                    warnings=research.result.warnings if research else (),
                    retry_reason=retry_reason,
                )
                automatic = bool(research and research.result.supplemented and followup and result.draft)
                if automatic:
                    from reproagent.application.public_inputs import valid_supplement
                    verify_blocker_source(db, task, followup)
                    original = self.tasks.get_package_version(job.task_id, followup.package_version)
                    automatic = valid_supplement(db, original, result.draft, followup.blocker)
                if not automatic and (reply := research_chat.outcome_reply(outcome, error)):
                    research_chat.append_message(db, self.tasks.path, job.task_id, now, role="assistant", text=reply)
                record_research_outcome(db, self.events, job.task_id, next_task.revision, outcome)
                if automatic:
                    approved = self.tasks.commit_transition(
                        job.task_id, next_task.revision, ConfirmPlan(
                            reviewed=result.draft.reference(), selected_candidate_ids=original.selected_candidate_ids,
                            confirmation_id="inputs-" + job.job_id, source_run_id=followup.source.run_id,
                        ), at=_EPOCH + timedelta(milliseconds=now), connection=db,
                    )
                    next_task = approved.task
                    extra = result.draft.verification_oracle.public_inputs[len(original.verification_oracle.public_inputs):]
                    research_chat.append_message(
                        db, self.tasks.path, job.task_id, now, role="assistant",
                        text=f"已为方案 v{original.version} 补齐 {', '.join(i.target for i in extra)}。"
                             f"正在按 v{result.draft.version} 重建基线，沿用已确认的候选、判据和剩余预算。",
                    )
                if status != "failed":
                    db.execute("DELETE FROM settings WHERE key=?", ("research-steps:" + job.job_id,))
            if failure:
                enqueue_blocker_research(db, next_task, failure, now)
            if run_output is not None:
                self._append(job, "report.ready", {"report": run_output.report.model_dump()}, db, now)
                if run_output.blocker_research:
                    enqueue_blocker_research(db, next_task, run_output.blocker_research, now)
            self._append(job, "task.status_changed", {
                "status": next_task.status,
                "waiting_reason": next_task.waiting_reason,
                "revision": next_task.revision,
            }, db, now)

        run_result = {"error": error} if error else None
        if failure:
            run_result["blocker_research"] = failure.model_dump(mode="json")
        if run_output is not None:
            run_result = run_output.payload()
        try:
            self.jobs.finish(
                job, "FAILED" if error else "SUCCEEDED", effects=effects, checkpoint=checkpoint,
                run_result=run_result,
                verdict=run_output.verification.verdict if run_output else None,
            )
        except TransitionError:
            # A newer revision owns the task. Retire this job without publishing its effects.
            logger.exception("Job %s could not commit its task transition", job.job_id)
            self.jobs.finish(job, "FAILED", run_result={"error": "TaskConflict"})

    def _append(self, job: ClaimedJob, kind: str, payload: dict, db: sqlite3.Connection, now: int) -> None:
        self.events.append(
            event_id=uuid4().hex, task_id=job.task_id, run_id=job.run_id,
            type=kind, timestamp=now, payload=payload, connection=db,
        )
