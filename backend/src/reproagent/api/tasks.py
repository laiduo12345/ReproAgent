"""Task lifecycle route declarations for the M0 contract draft."""

from typing import Annotated, NoReturn

from fastapi import APIRouter, Header, HTTPException, Query, Response

from reproagent.domain.enums import TaskStatus
from reproagent.domain.models import GoalCardVersion

from .events import EventPage
from .schemas import (
    ApiError,
    ConfirmationRequest,
    ConfirmationResponse,
    DashboardSummary,
    MessageCreateRequest,
    PlanConfirmationRequest,
    PlanDraft,
    ReportResponse,
    RunProgress,
    TaskCreateRequest,
    TaskDetail,
    TaskMessage,
    TaskSummary,
)

NOT_FOUND = {"model": ApiError, "description": "Task or requested resource not found"}
CONFIRMATION_CONFLICT = {"model": ApiError, "description": "Reviewed revision or confirmation conflicts"}
INVALID_CURSOR = {"model": ApiError, "description": "Cursor cannot be resolved for this task"}
DOWNLOAD_HEADERS = {"Content-Disposition": {"schema": {"type": "string"}}}

router = APIRouter(
    prefix="/api",
    tags=["Task lifecycle (draft)"],
    responses={501: {"model": ApiError, "description": "Draft route without a runtime implementation"}},
)


def _draft() -> NoReturn:
    raise HTTPException(
        status_code=501,
        detail={"code": "not_implemented", "message": "This route is an API contract draft."},
    )


@router.get("/dashboard/summary")
def get_dashboard_summary() -> DashboardSummary:
    return _draft()


@router.get("/tasks")
def list_tasks(
    search: Annotated[str | None, Query(min_length=1)] = None,
    status: TaskStatus | None = None,
) -> list[TaskSummary]:
    return _draft()


@router.post("/tasks", status_code=201)
def create_task(body: TaskCreateRequest) -> TaskDetail:
    return _draft()


@router.get("/tasks/{id}", responses={404: NOT_FOUND})
def get_task(id: str) -> TaskDetail:
    return _draft()


@router.get("/tasks/{id}/messages", responses={404: NOT_FOUND})
def list_messages(id: str) -> list[TaskMessage]:
    return _draft()


@router.post("/tasks/{id}/messages", status_code=201, responses={404: NOT_FOUND})
def add_message(id: str, body: MessageCreateRequest) -> TaskMessage:
    return _draft()


@router.get("/tasks/{id}/goal", responses={404: NOT_FOUND})
def get_goal(id: str) -> GoalCardVersion:
    return _draft()


@router.post("/tasks/{id}/goal/confirm", responses={404: NOT_FOUND, 409: CONFIRMATION_CONFLICT})
def confirm_goal(id: str, body: ConfirmationRequest) -> ConfirmationResponse:
    return _draft()


@router.get("/tasks/{id}/plan", responses={404: NOT_FOUND})
def get_plan(id: str) -> PlanDraft:
    return _draft()


@router.post("/tasks/{id}/plan/confirm", responses={404: NOT_FOUND, 409: CONFIRMATION_CONFLICT})
def confirm_plan(id: str, body: PlanConfirmationRequest) -> ConfirmationResponse:
    return _draft()


@router.get("/tasks/{id}/progress", responses={404: NOT_FOUND})
def get_progress(id: str) -> RunProgress | None:
    return _draft()


@router.get("/tasks/{id}/runs/{run_id}/report", responses={404: NOT_FOUND})
def get_report(id: str, run_id: str) -> ReportResponse:
    return _draft()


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
def download_artifact(id: str, artifact_id: str) -> Response:
    return _draft()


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
def download_reproduction_package(id: str, run_id: str) -> Response:
    return _draft()


@router.get("/tasks/{id}/events", responses={400: INVALID_CURSOR, 404: NOT_FOUND})
def list_events(
    id: str,
    cursor: Annotated[str | None, Query(min_length=1, description="Opaque cursor from the previous page")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> EventPage:
    return _draft()


@router.get(
    "/tasks/{id}/events/stream",
    response_class=Response,
    responses={
        200: {
            "description": "SSE stream. Each data field is one JSON TaskEvent.",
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
    id: str,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID", min_length=1)] = None,
    after_seq: Annotated[int | None, Query(ge=0)] = None,
) -> Response:
    return _draft()
