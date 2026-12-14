from fastapi import APIRouter

from reproagent.application.approvals import Approval, DecisionInput, SQLiteApprovalBridge

from .schemas import ApiError
from .tasks import NOT_FOUND, Services


router = APIRouter(prefix="/api/tasks/{id}/approvals", responses={404: NOT_FOUND})


@router.get("")
def list_approvals(id: str, services: Services) -> list[Approval]:
    return SQLiteApprovalBridge(services.tasks.path).list(id)


@router.post("/{request_id}/decision", responses={403: {"model": ApiError}, 409: {"model": ApiError}})
def decide(id: str, request_id: str, body: DecisionInput, services: Services) -> Approval:
    scope = services.outbound.scope if services.outbound else None
    return Approval.model_validate(SQLiteApprovalBridge(services.tasks.path).decide(id, request_id, body, scope=scope))
