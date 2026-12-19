"""REST routes for the persistent task lifecycle and its event stream."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import nullcontext
from datetime import UTC, datetime
from time import monotonic
from typing import Annotated
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse

from reproagent.application import uploads
from reproagent.infrastructure.storage.access import digest
from reproagent.application.orchestrator import ReviewContext
from reproagent.application.workspace_inputs import upload_capacity
from reproagent.application.task_control import controls
from reproagent.domain.enums import TaskStatus
from reproagent.domain.models import GoalCardVersion, MessageAttachment, TaskMessage
from reproagent.domain.ports import RunnerError
from reproagent.domain.research_outcome import ResearchOutcome
from reproagent.domain.state_machine import NotFound
from reproagent.infrastructure.agent.catalog import Directory, Unavailable
from reproagent.infrastructure.agent.outbound import OutboundPolicy, check_task_scope
from reproagent.infrastructure.search.importer import UnsupportedSource
from reproagent.infrastructure.storage.task_queries import TaskOverview

from .events import EventPage, TaskEvent
from .schemas import (
    ApiError,
    ConfirmationRequest,
    ConfirmationResponse,
    DashboardSummary,
    GoalUpdateRequest,
    MessageCreateRequest,
    OfflineConsent,
    OutboundGrant,
    PlanConfirmationRequest,
    PlanDraft,
    ReportResponse,
    RunProgress,
    SandboxUsage,
    TaskCreateRequest,
    TaskDetail,
    TaskSummary,
    UrlImportRequest,
)
from .services import ApiServices

NOT_FOUND = {"model": ApiError, "description": "Task or requested resource not found"}
CONFIRMATION_CONFLICT = {"model": ApiError, "description": "Reviewed revision or task state conflicts"}
INVALID_CURSOR = {"model": ApiError, "description": "Cursor cannot be resolved for this task"}
OUTBOUND_DENIED = {"model": ApiError, "description": "Missing authorization or insufficient request allowance"}
INVALID_INPUT = {"model": ApiError, "description": "The attachment filename is unsupported"}
INPUT_LIMIT = {"model": ApiError, "description": "The input does not fit the verification workspace"}
ADAPTER_UNAVAILABLE = {"model": ApiError, "description": "The clarification adapter could not respond"}
DOWNLOAD_HEADERS = {"Content-Disposition": {"schema": {"type": "string"}}}
_HEARTBEAT_SECONDS = 15
_POLL_SECONDS = 0.2

router = APIRouter(prefix="/api", tags=["Task lifecycle"])


def _services(request: Request) -> ApiServices:
    if request.app.state.real:
        task_id = request.path_params.get("id")
        return request.app.state.services(None if request.url.path.endswith("/clone") else task_id)
    return request.app.state.services()


Services = Annotated[ApiServices, Depends(_services)]
Submission = Annotated[UUID | None, Header(alias='X-Submission-ID')]


def _writable(id: str, services: Services) -> ApiServices:
    services.tasks.get_task(id)
    policy = services.outbound
    check_task_scope(services.tasks.path, id, policy.scope if policy else None)
    return services


WritableServices = Annotated[ApiServices, Depends(_writable)]


def _detail(overview: TaskOverview) -> TaskDetail:
    task = overview.task
    return TaskDetail(
        id=task.task_id, title=overview.title, status=task.status, waiting_reason=task.waiting_reason,
        research_chat=True,
        created_at=task.created_at, updated_at=task.updated_at, revision=task.revision,
        goal_version=task.goal_version, package_version=task.package_version, latest_run_id=overview.latest_run_id,
        research_status=overview.research_status, controls=controls(task.status, overview.control), origin=overview.origin,
    )


def _error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code, detail={"code": code, "message": message})


@router.get("/dashboard/summary")
def get_dashboard_summary(services: Services) -> DashboardSummary:
    waiting, executing, queued, used, capacity = services.queries.dashboard()
    return DashboardSummary(
        waiting_confirmation=waiting, executing=executing, queued=queued,
        sandbox_usage=SandboxUsage(used=used, capacity=capacity),
    )


@router.get("/tasks")
def list_tasks(
    services: Services, search: Annotated[str | None, Query(min_length=1)] = None,
    status: TaskStatus | None = None,
) -> list[TaskSummary]:
    needle = search.casefold() if search else ""
    return [
        _detail(item) for item in services.queries.list_tasks(status)
        if needle in item.title.casefold() or needle in item.task.task_id.casefold()
    ]


def check_submission_scope(policy: OutboundPolicy | None, consent: str | None) -> None:
    # Old clients may still send an explicit scope. Never silently substitute a new destination.
    if policy and policy.scope == "unavailable":
        raise Unavailable()
    if policy and consent is not None and consent != policy.scope:
        raise _error(403, "outbound_denied", "模型配置已变更，请刷新后再提交。")


@router.post("/tasks", status_code=201, responses={403: OUTBOUND_DENIED, 409: CONFIRMATION_CONFLICT})
async def create_task(
    body: TaskCreateRequest, services: Services, request: Request, submission: Submission = None,
    consent: Annotated[str | None, Header(alias="X-ReproAgent-Consent")] = None,
) -> TaskDetail:
    extension = request.state.extension
    if extension and (not submission or not body.prompt or body.model_selection):
        raise _error(400, "invalid_submission", "扩展需要提交标识和提示词，使用实例默认模型。")
    policy = services.outbound
    if policy and body.model_selection:
        policy = OutboundPolicy.resolve(services.tasks.path, Directory.read(services.tasks.path),
                                        changes=body.model_selection)
    check_submission_scope(policy, consent)
    if body.expected_model_fingerprints is not None:
        actual = {role: binding.fingerprint for role, binding in (policy.bindings or {}).items()} if policy else {}
        if body.expected_model_fingerprints != actual:
            raise _error(409, "model_revision_conflict", "模型配置已变更，请重新选择模型后发送。")
    task_id = (submission or uuid4()).hex
    message = services.commands.create(body.prompt, task_id=task_id, outbound=policy,
                                       receipt=digest(body.prompt) if extension and body.prompt else None)
    return _detail(services.queries.overview(task_id)).model_copy(update={
        "initial_message": message, "clarification_id": message.message_id if message else None,
    })


@router.get("/tasks/{id}", responses={404: NOT_FOUND})
async def get_task(id: str, services: Services) -> TaskDetail:
    detail = _detail(services.queries.overview(id))
    active = services.commands.stream.active.get(id)
    return detail.model_copy(update={"clarification_id": active.turn_id if active else None})


@router.post("/tasks/{id}/messages/{reply_id}/retry", status_code=202,
             responses={403: OUTBOUND_DENIED, 404: NOT_FOUND, 409: CONFIRMATION_CONFLICT})
async def retry_clarification(id: str, reply_id: str, services: WritableServices) -> TaskDetail:
    turn_id = services.commands.retry(id, reply_id)
    return _detail(services.queries.overview(id)).model_copy(update={"clarification_id": turn_id})


@router.post("/tasks/{id}/clarifications/{turn_id}/stop", responses={404: NOT_FOUND, 409: CONFIRMATION_CONFLICT})
async def stop_clarification(id: str, turn_id: str, services: Services) -> dict[str, str]:
    return {"status": services.commands.stop(id, turn_id)}


@router.delete("/tasks/{id}", status_code=204, responses={404: NOT_FOUND, 409: CONFIRMATION_CONFLICT})
async def delete_task(id: str, services: Services) -> Response:
    services.commands.delete_draft(id)
    return Response(status_code=204)


@router.get("/tasks/{id}/messages", responses={404: NOT_FOUND})
def list_messages(id: str, services: Services) -> list[TaskMessage]:
    services.tasks.get_task(id)
    return services.tasks.list_messages(id)


@router.post(
    "/tasks/{id}/messages", status_code=201,
    responses={400: INVALID_INPUT, 403: OUTBOUND_DENIED, 404: NOT_FOUND, 409: CONFIRMATION_CONFLICT, 413: INPUT_LIMIT,
               503: ADAPTER_UNAVAILABLE},
)
async def add_message(id: str, body: MessageCreateRequest, services: WritableServices,
                      previous: Annotated[str | None, Header(alias="X-Previous-Input")] = None,
                      submission: Submission = None) -> TaskMessage:
    review = None
    if body.reviewed_goal is not None:
        review = ReviewContext(
            reviewed=body.reviewed_goal.reviewed, expected_revision=body.reviewed_goal.expected_revision,
        )
    ids = body.attachment_ids or []
    if ids and review:
        raise _error(400, "invalid_workspace_input", "请先审阅新增附件。")
    attachments = await uploads.materialize(services, id, ids)
    message = TaskMessage(message_id=(submission or uuid4()).hex, role="user", text=body.text,
                          attachments=attachments, created_at=datetime.now(UTC))
    services.commands.submit(id, message, review, staged=ids, prior_input=previous or None,
                             check_order=previous is not None)
    return message


@router.post("/tasks/{id}/uploads", status_code=201)
async def stage_file(id: str, services: WritableServices, file: Annotated[UploadFile, File()]) -> dict[str, str]:
    filename = _filename(file.filename or "", fallback="attachment")
    data = await file.read(uploads.MAX + 1)
    return {"upload_id": uploads.stage(services.tasks.path, id, filename, data)}


@router.post(
    "/tasks/{id}/attachments", status_code=201,
    responses={400: INVALID_INPUT, 403: OUTBOUND_DENIED, 404: NOT_FOUND, 409: CONFIRMATION_CONFLICT, 413: INPUT_LIMIT, 503: ADAPTER_UNAVAILABLE},
)
async def upload_attachment(
    id: str, services: WritableServices, request: Request, file: Annotated[UploadFile, File()],
    text: Annotated[str | None, Form()] = None, submission: Submission = None,
    previous: Annotated[str | None, Header(alias='X-Previous-Input')] = None,
) -> TaskMessage:
    prior = previous if previous is not None else services.commands.latest_input(id)
    filename = _filename(file.filename or "", fallback="attachment")
    capacity = upload_capacity(services.tasks.list_messages(id), filename)
    if file.size is not None and file.size > capacity:
        raise _error(413, "attachment_too_large", "实验输入合计不能超过 64 MiB，请缩小附件后重试。")

    async def chunks() -> AsyncIterator[bytes]:
        size = 0
        while chunk := await file.read(64 * 1024):
            size += len(chunk)
            if size > capacity:
                raise _error(413, "attachment_too_large", "实验输入合计不能超过 64 MiB，请缩小附件后重试。")
            yield chunk

    artifact = await services.artifacts.publish(chunks(), media_type="application/octet-stream")
    message = TaskMessage(
        message_id=(submission or uuid4()).hex, role="user", text=(text or "").strip() or filename,
        created_at=datetime.now(UTC),
        attachments=(MessageAttachment(**artifact.model_dump(), filename=filename),),
    )
    if await request.is_disconnected():
        raise _error(409, "confirmation_conflict", "已取消提交。")
    services.commands.submit(id, message, None, prior_input=prior or None, check_order=True)
    return message


@router.post(
    "/tasks/{id}/imports", status_code=201,
    responses={
        400: {"model": ApiError, "description": "Unsupported discussion URL"},
        403: OUTBOUND_DENIED,
        404: NOT_FOUND,
        409: CONFIRMATION_CONFLICT,
        502: {"model": ApiError, "description": "Public discussion could not be retrieved"},
        503: ADAPTER_UNAVAILABLE,
    },
)
async def import_url(id: str, body: UrlImportRequest, services: WritableServices, request: Request,
                     submission: Submission = None,
                     previous: Annotated[str | None, Header(alias='X-Previous-Input')] = None) -> TaskMessage:
    prior = previous if previous is not None else services.commands.latest_input(id)
    if services.importer is None:
        raise _error(403, "outbound_denied", "离线模式不访问外部讨论。请粘贴需要分析的内容。")
    if services.outbound:
        services.outbound.reserve(id, import_url=body.url)
    try:
        source, text = await services.importer.load(body.url)
    except UnsupportedSource as error:
        raise _error(400, "unsupported_url", str(error)) from error
    except RunnerError as error:
        raise _error(502, "import_failed", str(error)) from error
    message = TaskMessage(
        message_id=(submission or uuid4()).hex, role="user", text=text, created_at=datetime.now(UTC), source=source,
    )
    if await request.is_disconnected():
        raise _error(409, "confirmation_conflict", "已取消提交。")
    services.commands.submit(id, message, None, prior_input=prior or None, check_order=True)
    return message


@router.get("/tasks/{id}/consent", responses={404: NOT_FOUND})
def get_consent(id: str, services: Services) -> OfflineConsent | OutboundGrant:
    record = services.queries.outbound_grant(id)
    if record is None:
        return OfflineConsent(state="offline")
    if services.outbound is None or services.outbound.scope != record["scope"]:
        state = "mismatch"
    elif record["used"] >= record["limit"]:
        state = "exhausted"
    else:
        state = "active"
    return OutboundGrant(
        state=state, scope=record["scope"], notice=record["notice"],
        at=datetime.fromtimestamp(record["at"] / 1000, UTC), used=record["used"], limit=record["limit"],
    )


@router.get("/tasks/{id}/goal", responses={404: NOT_FOUND})
def get_goal(id: str, services: Services) -> GoalCardVersion:
    draft = services.tasks.get_goal_draft(id)
    if draft is not None:
        return draft
    task = services.tasks.get_task(id)
    if task.goal_version is None:
        raise NotFound("The task has no goal card.")
    return services.tasks.get_goal_version(id, task.goal_version)


@router.patch("/tasks/{id}/goal", responses={403: OUTBOUND_DENIED, 404: NOT_FOUND, 409: CONFIRMATION_CONFLICT})
def edit_goal(id: str, body: GoalUpdateRequest, services: WritableServices) -> GoalCardVersion:
    # Keep explicit unknowns inside replacement lists, including environment values.
    fields = body.model_dump(exclude={"expected_revision"})
    return services.commands.edit_goal(id, body.expected_revision, {k: v for k, v in fields.items() if v is not None})


@router.post("/tasks/{id}/goal/confirm", responses={400: INVALID_INPUT, 403: OUTBOUND_DENIED, 404: NOT_FOUND, 409: CONFIRMATION_CONFLICT, 413: INPUT_LIMIT})
def confirm_goal(id: str, body: ConfirmationRequest, services: WritableServices) -> ConfirmationResponse:
    result = services.commands.confirm_goal(
        id, ReviewContext(reviewed=body.reviewed, expected_revision=body.expected_revision),
    )
    return ConfirmationResponse(
        task=_detail(services.queries.overview(id)), confirmation=result.approved.confirmation,
    )


@router.get("/tasks/{id}/plan", responses={404: NOT_FOUND})
def get_plan(id: str, services: Services) -> PlanDraft:
    draft = services.tasks.get_plan_draft(id)
    if draft is None:
        raise NotFound("The task has no reviewable plan.")
    return PlanDraft(reference=draft.reference(), **draft.model_dump(exclude={"content_hash"}))


@router.post("/tasks/{id}/plan/confirm", responses={403: OUTBOUND_DENIED, 404: NOT_FOUND, 409: CONFIRMATION_CONFLICT})
def confirm_plan(id: str, body: PlanConfirmationRequest, services: WritableServices) -> ConfirmationResponse:
    result = services.commands.confirm_plan(
        id, ReviewContext(reviewed=body.reviewed, expected_revision=body.expected_revision),
        tuple(body.selected_candidate_ids),
    )
    return ConfirmationResponse(
        task=_detail(services.queries.overview(id)), confirmation=result.approved.confirmation,
    )


@router.get("/tasks/{id}/research-outcome", responses={404: NOT_FOUND})
def get_research_outcome(id: str, services: Services) -> ResearchOutcome | None:
    return services.queries.research_outcome(id)


@router.get("/tasks/{id}/progress", responses={404: NOT_FOUND})
def get_progress(id: str, services: Services) -> RunProgress | None:
    services.tasks.get_task(id)
    row = services.queries.latest_progress(id)
    if row is None:
        return None
    run_id, status, stage = row
    return RunProgress(run_id=run_id, status=status, stage=stage)


@router.get("/tasks/{id}/runs/{run_id}/report", responses={404: NOT_FOUND})
def get_report(id: str, run_id: str, services: Services) -> ReportResponse:
    return ReportResponse(run_id=run_id, **services.queries.report(id, run_id))


def _filename(name: str, *, fallback: str) -> str:
    leaf = name.replace("\\", "/").rsplit("/", 1)[-1]
    clean = "".join(ch for ch in leaf if ch.isprintable()).strip()[:200]
    return clean if clean and clean not in {".", ".."} else fallback


async def _download(
    services: ApiServices, artifact_id: str, filename: str, media_type: str,
) -> StreamingResponse:
    filename = _filename(filename, fallback="artifact")
    ref = await services.artifacts.stat(artifact_id)
    stream = services.artifacts.iter_bytes(artifact_id)
    first = await anext(stream, b"")  # Open the artifact before sending the successful response.

    async def body() -> AsyncIterator[bytes]:
        try:
            if first:
                yield first
            async for chunk in stream:
                yield chunk
        finally:
            await stream.aclose()

    fallback = "".join(ch if ch.isascii() and ch not in {'"', "\\"} else "_" for ch in filename)
    return StreamingResponse(body(), media_type=media_type, headers={
        "Content-Disposition": f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}",
        "Content-Length": str(ref.size_bytes),
        "X-Content-Type-Options": "nosniff",
    })


@router.get(
    "/tasks/{id}/artifacts/{artifact_id}",
    response_class=Response,
    responses={
        200: {
            "description": "Artifact bytes",
            "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
            "headers": DOWNLOAD_HEADERS,
        },
        404: NOT_FOUND,
    },
)
async def download_artifact(id: str, artifact_id: str, services: Services) -> Response:
    filename = services.queries.artifact_filename(id, artifact_id)
    return await _download(services, artifact_id, filename, "application/octet-stream")


@router.get(
    "/tasks/{id}/runs/{run_id}/reproduction-package",
    response_class=Response,
    responses={
        200: {
            "description": "Reproduction ZIP archive",
            "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
            "headers": DOWNLOAD_HEADERS,
        },
        404: NOT_FOUND,
    },
)
async def download_reproduction_package(id: str, run_id: str, services: Services) -> Response:
    report = get_report(id, run_id, services)
    if report.reproduction_package is None:
        raise NotFound("The run has no published reproduction package.")
    return await _download(
        services, report.reproduction_package.artifact_id, "reproduction.zip", "application/zip",
    )


def _cursor_seq(services: ApiServices, task_id: str, event_id: str) -> int:
    event = services.events.get_by_event_id(task_id, event_id)
    if event is None:
        raise _error(400, "invalid_cursor", "The cursor does not belong to this task.")
    return event.seq


@router.get("/tasks/{id}/events", responses={400: INVALID_CURSOR, 404: NOT_FOUND})
def list_events(
    id: str, services: Services,
    cursor: Annotated[str | None, Query(min_length=1, description="Opaque cursor from the previous page")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> EventPage:
    services.tasks.get_task(id)
    after = _cursor_seq(services, id, cursor) if cursor is not None else 0
    rows = services.events.list_after(id, after_seq=after, limit=limit + 1)
    return EventPage(
        items=[TaskEvent.from_stored(row) for row in rows[:limit]],
        next_cursor=rows[limit - 1].event_id if len(rows) > limit else None,
    )


@router.get(
    "/tasks/{id}/events/stream",
    response_class=Response,
    responses={
        200: {
            "description": "Default events are TaskEvent. With clarifications=true, named clarification frames use a separate sequence.",
            "content": {
                "text/event-stream": {
                    "schema": {"type": "string"},
                    "x-event-data-schema": {"$ref": "#/components/schemas/TaskEvent"},
                },
            },
        },
        400: INVALID_CURSOR,
        404: NOT_FOUND,
    },
)
def stream_events(
    id: str, services: Services,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID", min_length=1)] = None,
    after_seq: Annotated[int | None, Query(ge=0, le=9223372036854775807)] = None,
    clarifications: bool = False,
) -> Response:
    services.tasks.get_task(id)
    start = _cursor_seq(services, id, last_event_id) if last_event_id is not None else (after_seq or 0)

    async def frames() -> AsyncIterator[str]:
        from reproagent.infrastructure.research_live import read
        seen = None
        after = start
        last_sent = monotonic()
        yield ": connected\n\n"
        subscription = services.commands.stream.subscribe(id) if clarifications else nullcontext()
        with subscription as queue:
            poll_at = 0.0
            while True:
                now = monotonic()
                if now >= poll_at:
                    rows = await asyncio.to_thread(services.events.list_after, id, after_seq=after)
                    for row in rows:
                        event = TaskEvent.from_stored(row)
                        yield f"id: {row.event_id}\ndata: {event.model_dump_json()}\n\n"
                        last_sent = monotonic()
                        after = row.seq
                    if rows:
                        continue
                    if clarifications:
                        live = await asyncio.to_thread(read, services.tasks.path, id)
                        if live and seen != (live["job_id"], live["seq"]):
                            seen = live["job_id"], live["seq"]
                            yield f"event: research_live\ndata: {json.dumps(live, ensure_ascii=False)}\n\n"
                    poll_at = monotonic() + _POLL_SECONDS
                if monotonic() - last_sent >= _HEARTBEAT_SECONDS:
                    yield ": heartbeat\n\n"
                    last_sent = monotonic()
                timeout = max(0, poll_at - monotonic())
                if queue is None:
                    await asyncio.sleep(timeout)
                    continue
                try:
                    update = await asyncio.wait_for(queue.get(), timeout)
                except TimeoutError:
                    continue
                # Ephemeral frames must never advance the persistent Last-Event-ID cursor.
                yield f"event: clarification\ndata: {json.dumps(update, ensure_ascii=False)}\n\n"
                last_sent = monotonic()

    return StreamingResponse(
        frames(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
