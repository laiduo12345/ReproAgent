from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel

from .tasks import router as task_router

app = FastAPI(title="ReproAgent")


class HealthResponse(BaseModel):
    status: Literal["ok"]


@app.get("/api/health")
def health() -> HealthResponse:
    return HealthResponse(status="ok")


app.include_router(task_router)
