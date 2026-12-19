"""Read persisted sandbox observations and hand user requests to the Supervisor."""

from datetime import UTC, datetime
import json
from sqlite3 import Row
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from reproagent.domain.enums import SandboxStatus
from reproagent.domain.models import NonNegativeInt, UtcDatetime
from reproagent.infrastructure.storage.sandbox_control import SandboxControl, now_ms

from .schemas import ApiError
from .tasks import NOT_FOUND, Services


Retention = Literal["destroy_on_stop", "retain_until_ttl"]


class SandboxResources(BaseModel):
    cpu_millicores: NonNegativeInt | None = None
    memory_bytes: NonNegativeInt | None = None
    pids: NonNegativeInt | None = None
    disk_bytes: NonNegativeInt | None = Field(default=None, exclude_if=lambda value: value is None)


class SandboxDetail(BaseModel):
    sandbox_id: str
    task_id: str
    task_title: str
    run_id: str | None
    status: SandboxStatus
    quota: SandboxResources
    usage: SandboxResources | None
    peak: SandboxResources | None = None
    disk_mode: Literal["hard", "monitor"] | None = None
    resource_stop: str | None = None
    sampled_at: UtcDatetime | None
    started_at: UtcDatetime | None
    stopped_at: UtcDatetime | None
    ttl_expires_at: UtcDatetime
    retention_policy: Retention
    requested_action: Literal["stop", "release"] | None
    action_requested_at: UtcDatetime | None
    cleanup: Literal["retry", "ttl_expired", "released", "stopped", "destroyed"] | None
    cleanup_reason: str | None
    cleanup_outcome: str | None

    @classmethod
    def from_row(cls, row: Row) -> "SandboxDetail":
        def instant(key: str) -> datetime | None:
            return datetime.fromtimestamp(row[key] / 1000, UTC) if row[key] is not None else None

        reason, outcome = row["reason"], row["outcome"]
        cleanup = None
        if outcome in ("retry", "awaiting_create"):
            cleanup = "retry"
        elif outcome == "retained":
            cleanup = "stopped"
        elif outcome is not None:
            cleanup = {"ttl_expired": "ttl_expired", "release": "released"}.get(reason, "destroyed")
        usage = None
        if (row["status"] == "ACTIVE" and row["sampled_at"] is not None
                and now_ms() - row["sampled_at"] <= 15_000):
            usage = SandboxResources(cpu_millicores=row["cpu_millicores"], memory_bytes=row["memory_bytes"],
                                     disk_bytes=row["disk_bytes"])
        quota = json.loads(row["quota"])
        peak = SandboxResources(cpu_millicores=row["peak_cpu"], memory_bytes=row["peak_memory"],
                                disk_bytes=row["peak_disk"]) if row["peak_cpu"] is not None or row["peak_disk"] is not None else None
        return cls(
            sandbox_id=row["sandbox_id"], task_id=row["task_id"], task_title=row["task_title"],
            run_id=row["run_id"], status=row["status"], quota=quota, peak=peak,
            disk_mode=quota.get("disk_mode"), resource_stop=row["resource_stop"],
            usage=usage, sampled_at=instant("sampled_at"), started_at=instant("started_at"),
            stopped_at=instant("stopped_at"), ttl_expires_at=datetime.fromtimestamp(row["ttl_expires_at"] / 1000, UTC),
            retention_policy=row["retention_policy"], requested_action=row["requested_action"],
            action_requested_at=instant("action_requested_at"), cleanup=cleanup,
            cleanup_reason=reason, cleanup_outcome=outcome,
        )


class StopSandboxRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    retention_policy: Retention = "destroy_on_stop"


class ReleaseSandboxRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


router = APIRouter(prefix="/api/sandboxes", tags=["Sandboxes"])
_ERRORS = {404: NOT_FOUND, 409: {"model": ApiError, "description": "Sandbox state or cleanup conflicts"}}


@router.get("")
def list_sandboxes(services: Services) -> list[SandboxDetail]:
    return [SandboxDetail.from_row(row) for row in SandboxControl(services.tasks.path).details()]


@router.post("/{id}/stop", status_code=202, responses=_ERRORS)
def stop_sandbox(id: str, body: StopSandboxRequest, services: Services) -> SandboxDetail:
    row = SandboxControl(services.tasks.path).request(id, "stop", body.retention_policy)
    return SandboxDetail.from_row(row)


@router.post("/{id}/release", status_code=202, responses=_ERRORS)
def release_sandbox(id: str, body: ReleaseSandboxRequest, services: Services) -> SandboxDetail:
    return SandboxDetail.from_row(SandboxControl(services.tasks.path).request(id, "release"))
