"""Confirm Docker identity and physical cleanup without a live provider object."""

import asyncio
import logging
import re
import sqlite3

from reproagent.domain.ports import SandboxError
from reproagent.infrastructure.storage.sandbox_control import Cleanup, SandboxControl

from .docker_client import DockerClient


LABEL = "io.reproagent.sandbox"
LOG = logging.getLogger(__name__)
_INSPECT = '{{.Id}} {{index .Config.Labels "io.reproagent.sandbox"}} {{.State.Status}}'
_ID = re.compile(r"[a-f0-9]{64}")


async def _inspect(docker: DockerClient, work: Cleanup) -> tuple[str, str] | None:
    # A worker can die between Docker create and persistence of the returned ID.
    target = work.provider_ref or f"reproagent-sandbox-{work.sandbox_id}"
    if work.provider_ref and not _ID.fullmatch(work.provider_ref):
        raise SandboxError("Invalid Docker container reference.")
    result = await docker.run("container", "inspect", "--format", _INSPECT, target, check=False, timeout=2)
    if result.code:
        if b"No such container" in result.stderr or b"No such object" in result.stderr:
            return None
        raise SandboxError("Could not inspect the local Docker container.")
    fields = result.stdout.decode(errors="replace").split()
    if len(fields) != 3 or not _ID.fullmatch(fields[0]) or fields[1] != work.sandbox_id:
        raise SandboxError("Docker sandbox identity does not match the recorded owner.")
    if work.provider_ref and work.provider_ref != fields[0]:
        raise SandboxError("Docker returned an unexpected container ID.")
    return fields[0], fields[2]


async def _reclaim(docker: DockerClient, work: Cleanup) -> str:
    current = await _inspect(docker, work)
    if current is None:
        return "absent"
    container_id, status = current
    if work.reason in ("stop", "cancel") and status not in ("exited", "created", "dead"):
        await docker.run("stop", "--timeout=0", container_id, timeout=3, check=False)
        current = await _inspect(docker, work)
        if current is None:
            return "absent"
        if current[0] != container_id or current[1] not in ("exited", "created", "dead"):
            raise SandboxError("Docker did not confirm that the workload stopped.")
    # A never-started container has no stopped workload to keep and could still race a late start.
    if work.retain and status != "created":
        return "retained"
    # A concurrent provider may already have removed it. Only a confirmed absence is success.
    await docker.run("rm", "--force", "--volumes", container_id, timeout=3, check=False)
    if await _inspect(docker, work) is not None:
        raise SandboxError("Docker did not confirm removal.")
    return "destroyed"


async def reconcile(
    docker: DockerClient, control: SandboxControl, sandbox_id: str, *, owner_release: bool = False,
) -> None:
    try:
        work = await asyncio.to_thread(control.claim, sandbox_id, owner_release=owner_release)
    except sqlite3.OperationalError as error:
        raise SandboxError("Cannot claim sandbox cleanup in SQLite.") from error
    if work is None:
        return
    try:
        outcome = await _reclaim(docker, work)
    except (SandboxError, TimeoutError):
        await asyncio.to_thread(control.complete, work, "retry")
        raise
    try:
        await asyncio.to_thread(control.complete, work, outcome)
    except sqlite3.OperationalError as error:
        raise SandboxError("Cannot confirm sandbox cleanup in SQLite.") from error
    LOG.info("Sandbox %s %s: %s", sandbox_id, work.reason, outcome)
