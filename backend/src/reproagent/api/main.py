from contextlib import asynccontextmanager
from os import getenv
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from reproagent.application.agents.research import ResearchAgent
from reproagent.application.clarification import clarify_offline
from reproagent.application.workspace_inputs import WorkspaceInputError, WorkspaceLimitExceeded
from reproagent.domain.ports import ArtifactNotFound, RunnerError
from reproagent.domain.state_machine import NotFound, TransitionError
from reproagent.infrastructure.agent.outbound import OutboundDenied, OutboundPolicy, TaskModel
from reproagent.infrastructure.agent.runtime import RuntimeConfigurationError, model_backend
from reproagent.infrastructure.search.importer import PublicDiscussionImporter
from reproagent.infrastructure.search.public import CommunityResearch
from reproagent.infrastructure.storage import LocalArtifactStore
from reproagent.infrastructure.storage.database import migrate, resolve_database_path
from reproagent.infrastructure.storage.quota import configure_capacity

from .budget_defaults import router as budget_router
from .sandboxes import router as sandbox_router
from .services import ApiServices
from .tasks import router as task_router
from .runs import router as run_router


class HealthResponse(BaseModel):
    status: Literal["ok"]


def health() -> HealthResponse:
    return HealthResponse(status="ok")


async def transition_error(request: Request, error: TransitionError) -> JSONResponse:
    return JSONResponse(
        status_code=404 if isinstance(error, NotFound) else 409,
        content={"detail": {"code": error.code, "message": str(error)}},
    )


async def missing_artifact(request: Request, error: ArtifactNotFound) -> JSONResponse:
    return JSONResponse(
        status_code=404, content={"detail": {"code": "not_found", "message": str(error)}},
    )


async def invalid_workspace(request: Request, error: WorkspaceInputError) -> JSONResponse:
    return JSONResponse(
        status_code=413 if isinstance(error, WorkspaceLimitExceeded) else 400,
        content={"detail": {"code": "invalid_workspace_input", "message": str(error)}},
    )


async def adapter_failed(request: Request, error: RunnerError) -> JSONResponse:
    if isinstance(error, OutboundDenied):
        return JSONResponse(status_code=403, content={"detail": {"code": "outbound_denied", "message": str(error)}})
    return JSONResponse(
        status_code=503,
        content={"detail": {"code": "adapter_unavailable", "message": "The clarification service could not respond."}},
    )


def create_app(
    database: str | Path | None = None, *, importer: PublicDiscussionImporter | None = None,
    clarify=clarify_offline, sandbox_capacity: int | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI):
        path = resolve_database_path(database if database is not None else getenv("REPROAGENT_DB_PATH"))
        policy = None
        chosen_clarify = clarify
        if chosen_clarify is None:
            mode = getenv("REPROAGENT_API_MODE", "real")
            if mode == "real":
                backend = model_backend("research")
                policy = OutboundPolicy.configured(path)
                artifacts = LocalArtifactStore(path)

                async def clarify_task(context, messages, *, goal):
                    model = TaskModel(backend, policy, context.task_id)
                    agent = ResearchAgent(model, CommunityResearch(), artifacts)
                    return await agent.clarify(context, messages, goal=goal)

                chosen_clarify = clarify_task
            elif mode == "stub":
                chosen_clarify = clarify_offline
            else:
                raise RuntimeConfigurationError("REPROAGENT_API_MODE must be real or stub.")
        migrate(path)
        capacity = sandbox_capacity if sandbox_capacity is not None else int(getenv("REPROAGENT_SANDBOX_CAPACITY", "1"))
        configure_capacity(path, capacity)
        application.state.services = ApiServices.build(
            path, importer=PublicDiscussionImporter() if policy and importer is None else importer,
            clarify=chosen_clarify, outbound=policy,
        )
        yield

    application = FastAPI(title="ReproAgent", lifespan=lifespan)
    application.add_exception_handler(TransitionError, transition_error)
    application.add_exception_handler(ArtifactNotFound, missing_artifact)
    application.add_exception_handler(WorkspaceInputError, invalid_workspace)
    application.add_exception_handler(RunnerError, adapter_failed)
    application.get("/api/health")(health)
    application.include_router(budget_router)
    application.include_router(task_router)
    application.include_router(run_router)
    application.include_router(sandbox_router)
    return application


app = create_app(clarify=None)
