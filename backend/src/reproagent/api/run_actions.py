"""Commands on historical data. Cloning requires its own creation consent."""

from typing import Annotated

from fastapi import APIRouter, Header, HTTPException

from reproagent.application.run_actions import CloneCommand, CloneReceipt, RunReceipt, RunReplay, clone, replay_clone, rerun

from .tasks import CONFIRMATION_CONFLICT, NOT_FOUND, OUTBOUND_DENIED, Services

router = APIRouter(prefix="/api/tasks/{id}", responses={
    403: OUTBOUND_DENIED, 404: NOT_FOUND, 409: CONFIRMATION_CONFLICT,
})


@router.post("/runs/{run_id}/rerun", status_code=201)
async def rerun_task(id: str, run_id: str, body: RunReplay, services: Services) -> RunReceipt:
    return RunReceipt(**await rerun(services.tasks, services.artifacts, id, run_id, body, services.outbound))


@router.post("/clone", status_code=201)
def clone_task(id: str, body: CloneCommand, services: Services,
               consent: Annotated[str | None, Header(alias="X-ReproAgent-Consent")] = None) -> CloneReceipt:
    receipt = replay_clone(services.tasks, id, body)
    if receipt is not None:
        return CloneReceipt(**receipt)
    policy = services.outbound
    if policy and policy.scope == "unavailable":
        raise HTTPException(409, {"code": "invalid_model_settings", "message": policy.notice})
    if policy and consent != policy.scope:
        raise HTTPException(status_code=403, detail={
            "code": "outbound_consent_required", "message": policy.notice, "scope": policy.scope,
        })
    return CloneReceipt(**clone(services.tasks, services.artifacts, id, body, policy))
