"""Explicit task commands. Stopping work never requires an outbound permission."""

from fastapi import APIRouter, Response

from reproagent.application.commands import TaskCommand
from reproagent.application.task_control import CancelCommand, ControlResult, control_task

from .schemas import ApiError
from .tasks import NOT_FOUND, Services


router = APIRouter(prefix="/api/tasks/{id}", responses={404: NOT_FOUND, 409: {"model": ApiError}})
_PENDING = {202: {"model": ControlResult, "description": "Waiting for a checkpoint or physical stop"}}


@router.post("/pause", responses=_PENDING)
async def pause_task(id: str, command: TaskCommand, services: Services, response: Response) -> ControlResult:
    result = await control_task(services.tasks.path, id, "pause", command, None)
    if result.controls.pending_action:
        response.status_code = 202
    return result


@router.post("/resume", responses={403: {"model": ApiError}})
async def resume_task(id: str, command: TaskCommand, services: Services) -> ControlResult:
    scope = services.outbound.scope if services.outbound else None
    return await control_task(services.tasks.path, id, "resume", command, scope)


@router.post("/cancel", responses=_PENDING)
async def cancel_task(id: str, command: CancelCommand, services: Services, response: Response) -> ControlResult:
    result = await control_task(services.tasks.path, id, "cancel", command, None)
    if result.controls.pending_action:
        response.status_code = 202
    return result
