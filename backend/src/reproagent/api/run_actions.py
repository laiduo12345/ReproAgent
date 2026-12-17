"""Commands on historical data. Cloning uses a fresh snapshot of the current defaults."""

from typing import Annotated

from fastapi import APIRouter, Header, Request

from reproagent.application.run_actions import CloneCommand, CloneReceipt, RunReceipt, RunReplay, clone, replay_clone, rerun

from .tasks import CONFIRMATION_CONFLICT, NOT_FOUND, OUTBOUND_DENIED, Services, check_submission_scope

router = APIRouter(prefix="/api/tasks/{id}", responses={
    403: OUTBOUND_DENIED, 404: NOT_FOUND, 409: CONFIRMATION_CONFLICT,
})


@router.post("/runs/{run_id}/rerun", status_code=201)
async def rerun_task(id: str, run_id: str, body: RunReplay, services: Services) -> RunReceipt:
    return RunReceipt(**await rerun(services.tasks, services.artifacts, id, run_id, body, services.outbound))


@router.post("/clone", status_code=201)
def clone_task(id: str, body: CloneCommand, services: Services, request: Request,
               consent: Annotated[str | None, Header(alias="X-ReproAgent-Consent")] = None) -> CloneReceipt:
    receipt = replay_clone(services.tasks, id, body)
    if receipt is not None:
        return CloneReceipt(**receipt)
    policy = services.outbound
    check_submission_scope(policy, consent, remote=request.app.state.remote)
    return CloneReceipt(**clone(services.tasks, services.artifacts, id, body, policy))
