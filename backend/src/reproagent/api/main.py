import asyncio
from contextlib import asynccontextmanager
from os import getenv
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from pydantic import BaseModel

from reproagent.application.agents.research import ResearchAgent
from reproagent.application.clarification_stream import ClarificationStream
from reproagent.application.clarification import clarify_offline
from reproagent.application.workspace_inputs import WorkspaceInputError, WorkspaceLimitExceeded
from reproagent.domain.ports import ArtifactNotFound, RunnerError
from reproagent.domain.state_machine import NotFound, TransitionError
from reproagent.infrastructure.agent.openai_compatible import model_session
from reproagent.infrastructure.storage.runtime_records import recording
from reproagent.infrastructure.storage.live_budget import live_session
from reproagent.application.approvals import live_approver
from reproagent.domain.ports import BudgetExceeded
from reproagent.infrastructure.agent.outbound import OutboundDenied, OutboundPolicy, RequestLimitExceeded
from reproagent.infrastructure.agent.runtime import RuntimeConfigurationError, model_backend
from reproagent.infrastructure.agent.settings import CredentialUnavailable
from reproagent.infrastructure.agent.catalog import Unavailable
from reproagent.infrastructure.agent.turns import bind_turn
from reproagent.infrastructure.search.importer import PublicDiscussionImporter
from reproagent.infrastructure.search.clarification import attach_reader
from reproagent.infrastructure.search.public import CommunityResearch
from reproagent.infrastructure.storage import LocalArtifactStore
from reproagent.infrastructure.storage.database import migrate, resolve_database_path
from reproagent.infrastructure.storage.quota import configure_capacity

from .catalog import router as catalog_router
from .selection import router as selection_router
from .run_actions import router as run_actions_router
from .budget import router as task_budget_router
from .budget_defaults import router as budget_router
from .resources import router as resources_router
from .sandboxes import router as sandbox_router
from .model_settings import router as model_router
from .controls import router as controls_router
from .research import router as research_router
from .services import ApiServices
from .session import AccessGate, Sessions, router as session_router
from .tasks import router as task_router
from .runs import router as run_router
from .approvals import router as approval_router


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
    if isinstance(error, RequestLimitExceeded):
        return JSONResponse(status_code=403, content={"detail": {"code": "request_limit_exceeded", "message": str(error)}})
    if isinstance(error, OutboundDenied):
        return JSONResponse(status_code=403, content={"detail": {"code": "outbound_denied", "message": str(error)}})
    return JSONResponse(
        status_code=503,
        content={"detail": {"code": "adapter_unavailable", "message": "The clarification service could not respond."}},
    )


def create_app(
    database: str | Path | None = None, *, importer: PublicDiscussionImporter | None = None,
    clarify=clarify_offline, sandbox_capacity: int | None = None,
    origins: str | None = None, web_dist: str | Path | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI):
        path = resolve_database_path(database if database is not None else getenv("REPROAGENT_DB_PATH"))
        mode = getenv("REPROAGENT_API_MODE", "real") if clarify is None else "stub"
        if mode not in {"real", "stub"}:
            raise RuntimeConfigurationError("REPROAGENT_API_MODE must be real or stub.")

        stream = ClarificationStream()

        def services(task_id=None):
            if mode == "stub":
                return ApiServices.build(path, stream=stream, importer=importer, clarify=clarify or clarify_offline)
            policy = OutboundPolicy.lookup(path, task_id)

            async def clarify_task(context, messages, *, goal, policy):
                model = await asyncio.to_thread(bind_turn, path, context.task_id, "research", model_backend,
                                                policy=policy)
                source = CommunityResearch()
                agent = ResearchAgent(
                    model, source, LocalArtifactStore(path),
                    clarification_reader=None if getenv("REPROAGENT_DISABLE_CLARIFICATION_LINKS") == "1" else (
                        lambda tools, history: attach_reader(tools, history, source, policy, context.task_id, importer)
                    ),
                )
                async with model_session():
                    with recording(path, context.task_id), live_session(live_approver(path, context.task_id)):
                        try:
                            return await agent.clarify(context, messages, goal=goal)
                        except BudgetExceeded as error:
                            raise OutboundDenied("澄清所需的运行记录额度不足。") from error

            return ApiServices.build(path, stream=stream, importer=importer or PublicDiscussionImporter(),
                                     clarify=clarify_task, outbound=policy)

        application.state.real = mode == "real"
        if mode == "real":
            OutboundPolicy.request_limit()
        migrate(path)
        application.state.sessions = Sessions(
            path, origins if origins is not None else getenv("REPROAGENT_PUBLIC_ORIGINS", "")
        )
        capacity = sandbox_capacity if sandbox_capacity is not None else int(getenv("REPROAGENT_SANDBOX_CAPACITY", "1"))
        application.state.services = services

        async def activate():
            await asyncio.to_thread(LocalArtifactStore(path).reap_abandoned_temporary_files)
            configure_capacity(path, capacity)
            services().commands.recover()

        # A packaged upgrade validates the candidate in maintenance mode before
        # allowing recovery, user writes or worker/cleanup side effects.
        if getattr(application.state, "maintenance", False):
            application.state.activate = activate
        else:
            await activate()
        try:
            yield
        finally:
            await stream.close()

    application = FastAPI(title="ReproAgent", lifespan=lifespan)
    application.add_middleware(AccessGate)
    application.include_router(session_router)

    @application.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError):
        if request.url.path.rstrip("/") in {"/api/session", "/api/extension/session", "/api/settings/access-password"}:
            return JSONResponse(status_code=422, content={"detail": {
                "code": "invalid_password_input", "message": "请检查密码输入。",
            }})
        return await request_validation_exception_handler(request, error)
    application.add_exception_handler(TransitionError, transition_error)
    application.add_exception_handler(ArtifactNotFound, missing_artifact)
    application.add_exception_handler(WorkspaceInputError, invalid_workspace)
    application.add_exception_handler(RunnerError, adapter_failed)
    application.get("/api/health")(health)
    application.include_router(run_actions_router)
    application.include_router(task_budget_router)
    application.include_router(budget_router)
    application.include_router(resources_router)
    application.include_router(task_router)
    application.include_router(run_router)
    application.include_router(approval_router)
    application.include_router(sandbox_router)
    application.include_router(model_router)
    application.include_router(catalog_router)
    application.include_router(selection_router)
    application.include_router(controls_router)
    application.include_router(research_router)

    if web_dist:
        root = Path(web_dist).resolve()
        if not (root / "index.html").is_file():
            raise ValueError("REPROAGENT_WEB_DIST must point to the built Web app")
        application.mount("/assets", StaticFiles(directory=root / "assets"))

        @application.get("/", include_in_schema=False)
        @application.get("/login", include_in_schema=False)
        @application.get("/tasks", include_in_schema=False)
        @application.get("/tasks/{rest:path}", include_in_schema=False)
        @application.get("/settings", include_in_schema=False)
        @application.get("/settings/models", include_in_schema=False)
        async def workbench():
            return FileResponse(root / "index.html", headers={"Cache-Control": "no-store"})

    @application.exception_handler(Unavailable)
    async def unavailable(request, error):
        return JSONResponse(status_code=409, content={"detail": {
            "code": "invalid_model_settings", "message": str(error),
        }})

    @application.exception_handler(CredentialUnavailable)
    async def missing_credential(request, error):
        return JSONResponse(status_code=503, headers={"Cache-Control": "no-store"}, content={
            "detail": {"code": error.code, "message": str(error)},
        })

    return application


app = create_app(clarify=None, web_dist=getenv("REPROAGENT_WEB_DIST"))
