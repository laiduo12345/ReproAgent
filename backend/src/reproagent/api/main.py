from contextlib import asynccontextmanager
from os import getenv
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from reproagent.application.clarification import clarify_offline
from reproagent.domain.ports import ArtifactNotFound
from reproagent.domain.state_machine import NotFound, TransitionError
from reproagent.infrastructure.search.importer import PublicDiscussionImporter
from reproagent.infrastructure.storage.database import migrate, resolve_database_path

from .services import ApiServices
from .tasks import router as task_router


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


def create_app(
    database: str | Path | None = None, *, importer: PublicDiscussionImporter | None = None,
    clarify=clarify_offline, sandbox_capacity: int = 1,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI):
        path = resolve_database_path(database if database is not None else getenv("REPROAGENT_DB_PATH"))
        migrate(path)
        application.state.services = ApiServices.build(
            path, importer=importer if importer is not None else PublicDiscussionImporter(),
            clarify=clarify, sandbox_capacity=sandbox_capacity,
        )
        yield

    application = FastAPI(title="ReproAgent", lifespan=lifespan)
    application.add_exception_handler(TransitionError, transition_error)
    application.add_exception_handler(ArtifactNotFound, missing_artifact)
    application.get("/api/health")(health)
    application.include_router(task_router)
    return application


app = create_app()
