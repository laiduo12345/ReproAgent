"""Task-local resource review and observed host capacity."""

from pathlib import Path
import shutil
import sys

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from reproagent.application.resource_limits import ResourceUpdate, TaskResources, read_resources, revise_resources
from reproagent.domain.models import ResourceLimits
from reproagent.infrastructure.sandbox.preflight import host_resources

from .tasks import CONFIRMATION_CONFLICT, NOT_FOUND, Services, WritableServices


router = APIRouter(prefix="/api", tags=["Resources"])


class Capacity(BaseModel):
    cpu_millicores: int | None
    memory_bytes: int | None
    available_bytes: int | None
    disk_free_bytes: int
    disk_total_bytes: int
    layer_quota: bool | None


def capacity(database: Path) -> Capacity:
    host = host_resources() if sys.platform == "linux" else None
    disk = shutil.disk_usage(database.parent)
    return Capacity(cpu_millicores=(host.cpu_millicores or None) if host else None,
                    memory_bytes=(host.memory_bytes or None) if host else None,
                    layer_quota=host.layer_quota if host and host.cpu_millicores else None,
                    available_bytes=host.available_bytes if host and host.memory_bytes else None,
                    disk_free_bytes=disk.free, disk_total_bytes=disk.total)


def validate_limits(path: Path, limits: ResourceLimits):
    host = capacity(path)
    for label, value, total in (("CPU", limits.cpu_millicores, host.cpu_millicores),
                                ("内存", limits.memory_bytes, host.memory_bytes),
                                ("磁盘", limits.disk_bytes, host.disk_total_bytes)):
        if total and value > total:
            raise HTTPException(422, detail={"code": "host_capacity", "message": f"{label}额度超过主机总容量。"})


@router.get("/resources/capabilities")
def get_capacity(services: Services) -> Capacity:
    return capacity(services.tasks.path)


@router.get("/tasks/{id}/resources", responses={404: NOT_FOUND})
def get_resources(id: str, services: Services) -> TaskResources:
    return read_resources(services.tasks.path, id)


@router.patch("/tasks/{id}/resources", responses={404: NOT_FOUND, 409: CONFIRMATION_CONFLICT})
def update_resources(id: str, body: ResourceUpdate, services: WritableServices) -> TaskResources:
    validate_limits(services.tasks.path, body.resources)
    return revise_resources(services.tasks.path, id, body)
