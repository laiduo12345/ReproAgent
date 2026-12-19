"""Host defaults apply to new tasks only."""

from contextlib import closing

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, field_validator

from reproagent.domain.models import BudgetLimits, PositiveInt, ResourceLimits
from reproagent.infrastructure.storage.budget_defaults import BudgetDefaults, read_defaults, save_defaults
from reproagent.infrastructure.storage.database import connect

from .schemas import ApiError
from .resources import validate_limits
from .tasks import Services


class BudgetDefaultsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: PositiveInt
    budget: BudgetLimits
    resources: ResourceLimits | None = None

    @field_validator("budget")
    @classmethod
    def safe_in_web_client(cls, budget: BudgetLimits) -> BudgetLimits:
        if any(value > 2**53 - 1 for value in budget.model_dump(exclude_none=True).values()):
            raise ValueError("Budget values must be safe integers in the Web client.")
        return budget


router = APIRouter(prefix="/api/settings", tags=["Settings"])


@router.get("/defaults")
def get_budget_defaults(services: Services) -> BudgetDefaults:
    with closing(connect(services.tasks.path)) as db:
        return read_defaults(db)


@router.put("/defaults", responses={409: {"model": ApiError, "description": "Default budget revision changed"}})
def put_budget_defaults(body: BudgetDefaultsUpdate, services: Services) -> BudgetDefaults:
    if body.resources is not None:
        validate_limits(services.tasks.path, body.resources)
    return save_defaults(services.tasks.path, body.expected_revision, body.budget, body.resources)
