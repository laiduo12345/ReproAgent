"""Confirm Docker identity and physical cleanup without a live provider object."""

import asyncio
from dataclasses import replace
import logging
import re
import sqlite3

from reproagent.domain.ports import SandboxError
from reproagent.infrastructure.storage.sandbox_control import CLAIM_MS, Cleanup, CleanupBusy, SandboxControl

from .docker_client import DockerClient


LABEL = "io.reproagent.sandbox"
LOG = logging.getLogger(__name__)
_INSPECT = '{{.Id}} {{index .Config.Labels "io.reproagent.sandbox"}} {{.State.Status}}'
_ID = re.compile(r"[a-f0-9]{64}")


def input_volume(sandbox_id: str) -> str:
    return f"reproagent-input-{sandbox_id}"


async def owns_input_volume(docker: DockerClient, sandbox_id: str) -> bool:
    name = input_volume(sandbox_id)
    result = await docker.run(
        "volume", "inspect", "--format", '{{.Name}} {{.Driver}} {{index .Labels "io.reproagent.sandbox"}}',
        name, check=False, timeout=3,
    )
    if result.code:
        detail = result.stderr.lower()
        if b"no such volume" in detail or b"no such object" in detail:
            return False
        raise SandboxError("Cannot inspect the sandbox input volume.")
    if result.stdout.decode().split() != [name, "local", sandbox_id]:
        raise SandboxError("Sandbox input volume ownership does not match.")
    return True


async def release_input_volume(docker: DockerClient, sandbox_id: str) -> None:
    # Named volumes survive docker rm --volumes. Only remove the verified local volume
    # after its container is gone. A busy volume leaves the claim eligible for retry.
    if await owns_input_volume(docker, sandbox_id):
        await docker.run("volume", "rm", input_volume(sandbox_id), timeout=3)


async def find_late_creates(docker: DockerClient, control: SandboxControl) -> None:
    unknown = await asyncio.to_thread(control.unconfirmed)
    if not unknown:
        return
    result = await docker.run(
        "ps", "--all", "--no-trunc", "--filter", f"label={LABEL}",
        "--format", '{{.ID}} {{.Names}} {{.Label "io.reproagent.sandbox"}}', timeout=2,
    )
    for line in result.stdout.decode(errors="replace").splitlines():
        fields = line.split()
        if len(fields) != 3:
            continue
        container, name, sid = fields
        if sid in unknown and name == f"reproagent-sandbox-{sid}" and _ID.fullmatch(container):
            await asyncio.to_thread(control.rediscover, sid, container)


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


async def _reclaim(docker: DockerClient, control: SandboxControl, work: Cleanup) -> str:
    current = await _inspect(docker, work)
    if current is None:
        return "absent"
    container_id, status = current
    if work.provider_ref is None:
        if not await asyncio.to_thread(control.pin_container, work, container_id):
            raise SandboxError("Lost the sandbox cleanup claim before recording the container ID.")
        work = replace(work, provider_ref=container_id)
    if work.reason in ("stop", "cancel") and status not in ("exited", "created", "dead", "removing"):
        await docker.run("stop", "--timeout=0", container_id, timeout=3, check=False)
        current = await _inspect(docker, work)
        if current is None:
            return "absent"
        if current[0] != container_id or current[1] not in ("exited", "created", "dead", "removing"):
            raise SandboxError("Docker did not confirm that the workload stopped.")
        status = current[1]
    # A never-started container has no stopped workload to keep and could still race a late start.
    if work.retain and status not in ("created", "removing"):
        return "retained"
    if status != "removing":
        await docker.run("rm", "--force", "--volumes", container_id, timeout=3, check=False)
    async with asyncio.timeout(3):
        while (current := await _inspect(docker, work)) is not None:
            if current != (container_id, "removing"):
                raise SandboxError("Docker did not confirm removal.")
            await asyncio.sleep(0.1)
    return "destroyed"


async def _run_claimed(docker: DockerClient, control: SandboxControl, work: Cleanup) -> str:
    async def release():
        outcome = await _reclaim(docker, control, work)
        if work.input_volume and outcome != "retained":
            await release_input_volume(docker, work.sandbox_id)
        return outcome

    operation = asyncio.create_task(release())
    try:
        while True:
            done, _ = await asyncio.wait({operation}, timeout=CLAIM_MS / 2000)
            if done:
                return operation.result()
            if not await asyncio.to_thread(control.renew, work):
                raise SandboxError("Lost the sandbox cleanup claim.")
    finally:
        if not operation.done():
            operation.cancel()
            await asyncio.gather(operation, return_exceptions=True)


async def reconcile(
    docker: DockerClient, control: SandboxControl, sandbox_id: str, *, owner_release: bool = False,
) -> None:
    try:
        async with asyncio.timeout(15):
            while True:
                try:
                    work = await asyncio.to_thread(control.claim, sandbox_id, owner_release=owner_release)
                    break
                except CleanupBusy:
                    # Provider destruction must not race ahead of a live Supervisor claim.
                    await asyncio.sleep(0.1)
    except sqlite3.OperationalError as error:
        raise SandboxError("Cannot claim sandbox cleanup in SQLite.") from error
    if work is None:
        return
    try:
        outcome = await _run_claimed(docker, control, work)
    except sqlite3.OperationalError as error:
        # Leave the claim for takeover if SQLite cannot record the ID or renew it.
        raise SandboxError("Cannot update the sandbox cleanup claim in SQLite.") from error
    except (SandboxError, TimeoutError):
        await asyncio.to_thread(control.complete, work, "retry")
        raise
    try:
        await asyncio.to_thread(control.complete, work, outcome)
    except sqlite3.OperationalError as error:
        raise SandboxError("Cannot confirm sandbox cleanup in SQLite.") from error
    LOG.info("Sandbox %s %s: %s", sandbox_id, work.reason, outcome)
