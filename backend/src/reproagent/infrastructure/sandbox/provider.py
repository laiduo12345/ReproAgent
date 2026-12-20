"""Isolated Docker implementation of the shared asynchronous SandboxProvider port."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager, closing
import csv
from dataclasses import dataclass, field
import hashlib
import io
import json
import logging
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import tarfile
from time import monotonic
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError

from reproagent.infrastructure.storage.live_budget import current, active_timeout
from reproagent.domain.enums import SandboxStatus
from reproagent.domain.models import ArtifactRef, EnvironmentSpec, ExecutionScope, WorkspacePath
from reproagent.domain.ports import (
    ArtifactIntegrityError, ArtifactStore, CommandOutput, CommandResult, SandboxError, SandboxTimeout, SandboxUsage,
    WorkspaceInputError,
)
from reproagent.infrastructure.storage.quota import can_create
from reproagent.infrastructure.storage.resources import ResourceExceeded, stage_file
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.sandbox_control import SandboxControl, now_ms

from reproagent.application.verification.replay import INSTALL_CAPS, variable_args
from reproagent.domain.models import EnvironmentLock, FrozenRepair
from .experiment import checked_archive, install, inventory, lock_environment
from .gateway import PackageBroker
from .docker_client import DockerClient
from .disk import DiskMonitor
from .git_workspace import diff, patch_edits
from .wheel_cache import WheelCache, wheel_fingerprint
from .planning import OFFICIAL_PYTHON, EnvironmentPlanner, probe_python
from .wheels import resolve_wheels
from .preflight import (
    DOCKER_HOSTS, PYPI_MIRROR, SYSTEM_PATH, EnvironmentUnsupported, HostPreflightChecker, helper_limits,
    permits_pypi, registry, wheel_requirements,
)
from .reclaim import LABEL, input_volume, owns_input_volume, reconcile, release_input_volume


WORKSPACE = "/workspace"
ORACLE = "/oracle"
WORKSPACE_LIMIT = 64 * 1024**2
ARCHIVE_LIMIT = 96 * 1024**2
HELPER = Path(__file__).with_name("_workspace.py").read_text(encoding="utf-8")
PATH_TYPE = TypeAdapter(WorkspacePath)
TERMINAL = {SandboxStatus.STOPPED, SandboxStatus.EXPIRED, SandboxStatus.DESTROYED}
LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class SandboxOwner:
    """Bind optional SQLite lifecycle recording to a Worker task/run/job."""

    database: Path
    task_id: str
    run_id: str | None = None
    job_id: str | None = None
    worker_id: str | None = None


class WorkspaceLock:
    """Queue writers at the gate. Readers that entered together share the workspace."""
    def __init__(self):
        self.gate = asyncio.Lock()
        self.empty = asyncio.Event()
        self.empty.set()
        self.readers = 0

    @asynccontextmanager
    async def read(self):
        async with self.gate:
            self.readers += 1
            self.empty.clear()
        try:
            yield
        finally:
            self.readers -= 1
            if not self.readers:
                self.empty.set()

    async def __aenter__(self):
        await self.gate.acquire()
        try:
            await self.empty.wait()
        except BaseException:
            self.gate.release()
            raise

    async def __aexit__(self, *_):
        self.gate.release()


@dataclass
class Sandbox:
    id: str
    spec: EnvironmentSpec
    scope: ExecutionScope
    image: str
    python: str
    version: str
    expires_at: int
    oracle_dir: Path
    wheels: Path | None
    baseline: bytes | Path = b""
    repair: bool = False
    broker: PackageBroker | None = None
    channel: asyncio.Task | None = None
    preparing: bool = False
    initial: tuple = ()
    lock: EnvironmentLock | None = None
    variables: dict[str, str] = field(default_factory=dict)
    protected: tuple[str, ...] | None = None
    exported: bytes | Path | None = None
    paused_for_snapshot: bool = False
    sealed: str | None = None
    status: SandboxStatus = SandboxStatus.CREATING
    provider_ref: str | None = None
    expiration: asyncio.Task | None = None
    sampling: asyncio.Task | None = None
    disk: DiskMonitor | None = None
    disk_watch: asyncio.Task | None = None
    layer_quota: int | None = None
    lifecycle: asyncio.Lock = field(default_factory=asyncio.Lock)
    operations: WorkspaceLock = field(default_factory=WorkspaceLock)

    @property
    def name(self) -> str:
        return f"reproagent-sandbox-{self.id}"


@dataclass(frozen=True)
class Snapshot:
    spec: EnvironmentSpec
    image: str
    archive: bytes | Path
    lock: EnvironmentLock | None = None


def workspace_path(path: str, *, allow_root: bool = False) -> str:
    try:
        PATH_TYPE.validate_python(path)
    except ValidationError as error:
        raise SandboxError("Expected a normalized workspace-relative path.") from error
    if (path == "." and not allow_root) or any(
        part.lower() in {".git", "__pycache__"} for part in path.split("/")
    ):
        raise SandboxError("Reserved workspace path.")
    return path


def readonly_mount(source: Path, target: str) -> str:
    output = io.StringIO()
    csv.writer(output, lineterminator="\n").writerow(
        ("type=bind", f"source={source}", f"target={target}", "readonly", "bind-recursive=disabled")
    )
    return output.getvalue().removesuffix("\n")


class DockerSandboxProvider:
    def __init__(
        self, *, artifacts: ArtifactStore | None = None, owner: SandboxOwner | None = None,
        wheelhouse: Path | None = None, state_dir: Path | None = None, cache_dir: Path | None = None,
        docker_executable: str | None = None, output_limit: int = 64 * 1024,
    ) -> None:
        if output_limit <= 0:
            raise ValueError("output_limit must be positive.")
        self._temporary = tempfile.TemporaryDirectory(prefix="reproagent-sandbox-", dir=state_dir)
        self._root = Path(self._temporary.name).resolve()
        self._docker = DockerClient(self._root, docker_executable)
        self.preflight = HostPreflightChecker(self._docker, self._root)
        self._artifacts = artifacts
        self.input_limit = None
        self._input_seed = None
        self.download_ms = 0
        self._owner = owner
        self._control = SandboxControl(owner.database) if owner else None
        self._wheelhouse = wheelhouse.resolve() if wheelhouse else None
        self._cache_dir = cache_dir
        self._cache: WheelCache | None = None
        self._interpreters: dict[str, tuple[str, str]] = {}
        self._broker: PackageBroker | None = None
        self.baseline_lock: EnvironmentLock | None = None
        self.preparation_error: SandboxError | None = None
        self._initial = ()
        self._selection: tuple[str, tuple[str, ...]] | None = None
        self._hashes: tuple[tuple[str, str], ...] = ()
        self._wheel_lock = asyncio.Lock()
        self._output_limit = output_limit
        self._sandboxes: dict[str, Sandbox] = {}
        self._paused_boxes = []
        self._ttl = None
        self._snapshots: dict[str, Snapshot] = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.aclose()

    async def aclose(self) -> None:
        errors = []
        for sandbox_id in list(self._sandboxes):
            try:
                await self.destroy(sandbox_id)
            except (SandboxError, TimeoutError) as error:
                errors.append(error)
        if errors:
            raise ExceptionGroup("Could not clean up Docker sandboxes.", errors)
        self._snapshots.clear()
        self._temporary.cleanup()

    def release_snapshot(self, snapshot_id: str) -> None:
        self._snapshots.pop(snapshot_id, None)

    def environment_planner(self) -> EnvironmentPlanner:
        return EnvironmentPlanner(self._docker, self.preflight, self._wheelhouse)

    @property
    def frozen_wheelhouse(self) -> Path:
        """Private replay input directory, populated lazily for runs with dependencies."""
        return self._root / "wheels"

    def image_digest(self, sandbox_id: str) -> str:
        return self._sandbox(sandbox_id).image.removeprefix("sha256:")

    def snapshot_image_digest(self, snapshot_id: str) -> str:
        snapshot = self._snapshots.get(snapshot_id)
        if snapshot is None:
            raise SandboxError("Unknown or released sandbox snapshot.")
        return snapshot.image.removeprefix("sha256:")

    def _sandbox(self, sandbox_id: str) -> Sandbox:
        try:
            return self._sandboxes[sandbox_id]
        except KeyError:
            raise SandboxError("Unknown or destroyed sandbox.") from None

    def _require_lease(self, database: sqlite3.Connection, timestamp: int) -> None:
        owner = self._owner
        if owner.job_id is not None and database.execute("""
            SELECT 1 FROM jobs j JOIN tasks t USING (task_id)
             WHERE j.task_id = ? AND j.job_id = ? AND j.worker_id = ? AND j.run_id IS ?
               AND j.kind = 'execute' AND j.status = 'RUNNING' AND j.lease_expires_at > ?
               AND j.cancel_requested_at IS NULL
               AND t.status NOT IN ('CANCELLING', 'CANCELLED')
        """, (owner.task_id, owner.job_id, owner.worker_id, owner.run_id, timestamp)).fetchone() is None:
            raise SandboxError("Sandbox creation requires the current active job lease.")

    def _check_setup_owner(self) -> None:
        if self._owner and self._owner.job_id is not None:
            try:
                with closing(connect(self._owner.database)) as database:
                    self._require_lease(database, now_ms())
            except sqlite3.Error as error:
                raise SandboxError("Cannot check the current setup lease.") from error

    def _persist(self, sandbox: Sandbox, creating: bool) -> None:
        owner = self._owner
        if owner is None:
            return
        with closing(connect(owner.database)) as database:
            if creating:
                database.execute("BEGIN IMMEDIATE")
            timestamp = now_ms()
            if creating:
                # Serialize creation with cancellation and lease revocation so the orchestrator
                # cannot observe an empty task and then receive a sandbox from a stale owner.
                self._require_lease(database, timestamp)
                quota = json.dumps({
                    "cpu_millicores": sandbox.spec.cpu_millicores,
                    "memory_bytes": sandbox.spec.memory_bytes, "pids": 128,
                    **({"input_volume": True} if sandbox.preparing else {}),
                    **({"disk_bytes": sandbox.spec.disk_bytes,
                        "disk_mode": "hard" if sandbox.layer_quota else "monitor"} if sandbox.disk else {}),
                })
                if not can_create(database, owner.job_id, timestamp):
                    raise SandboxError("No available sandbox slot.")
                database.execute(
                    """INSERT INTO sandboxes (
                        sandbox_id, task_id, run_id, job_id, status, quota, ttl_expires_at, created_at, updated_at,
                        lease_owner
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (sandbox.id, owner.task_id, owner.run_id, owner.job_id, sandbox.status,
                     quota, sandbox.expires_at, timestamp, timestamp, owner.worker_id),
                )
                database.execute("COMMIT")
            else:
                changed = database.execute(
                    """UPDATE sandboxes SET status = ?, provider_ref = ?, updated_at = ?
                       WHERE sandbox_id = ? AND status <> 'DESTROYED'
                         AND cleanup_reason IS NULL AND retained_at IS NULL""",
                    (sandbox.status, sandbox.provider_ref, timestamp, sandbox.id),
                ).rowcount
                if not changed and sandbox.status not in TERMINAL:
                    raise SandboxError("The sandbox is already under supervisor control.")

    def _step_deadline(self, sandbox_id: str, timeout_ms: int | None) -> None:
        try:
            with closing(connect(self._owner.database)) as db:
                db.execute("BEGIN IMMEDIATE")
                deadline = now_ms() + timeout_ms if timeout_ms is not None else None
                changed = db.execute("""
                    UPDATE sandboxes SET step_expires_at = ?
                     WHERE sandbox_id = ? AND status = 'ACTIVE' AND cleanup_reason IS NULL
                       AND requested_action IS NULL
                """, (deadline, sandbox_id)).rowcount
                if not changed:
                    raise SandboxError("The sandbox is stopping or has already been reclaimed.")
                db.execute("COMMIT")
        except sqlite3.Error as error:
            raise SandboxError("Cannot record the sandbox command deadline.") from error

    async def _transition(self, sandbox: Sandbox, status: SandboxStatus, *, creating: bool = False) -> None:
        sandbox.status = status
        if self._owner is not None:
            try:
                await asyncio.to_thread(self._persist, sandbox, creating)
            except sqlite3.Error as error:
                raise SandboxError(f"Cannot record sandbox lifecycle status {status} in SQLite.") from error

    async def _image(self, environment: EnvironmentSpec, scope: ExecutionScope) -> str:
        image = environment.base_image
        host = registry(image)
        from .bundled import bundled_id
        pinned = bundled_id(image)
        inspect_args = ("image", "inspect", "--format", "{{json .}}", pinned or image)
        started = monotonic()
        inspect = await self._docker.run(*inspect_args, check=False)
        cached = not inspect.code
        if pinned and not cached:
            raise EnvironmentUnsupported("发行包的 Python 镜像缺失，请用原安装包修复。")
        download_ms = 0
        if inspect.code:
            if (host not in DOCKER_HOSTS or host not in scope.setup_network_hosts
                    or not OFFICIAL_PYTHON.fullmatch(image)):
                raise EnvironmentUnsupported(
                    f"The image is not cached and pulling from {host} is not authorized."
                )
            try:
                await asyncio.to_thread(self._check_setup_owner)
                pull_started = monotonic()
                await self._docker.run("pull", image, timeout=900)
                download_ms = round((monotonic() - pull_started) * 1000)
                self.download_ms += download_ms
                inspect = await self._docker.run(*inspect_args)
            except (SandboxError, TimeoutError) as error:
                raise EnvironmentUnsupported(f"Cannot prepare the Docker image: {error}") from error
        metadata = json.loads(inspect.stdout)
        if pinned and metadata["Id"] != pinned:
            raise EnvironmentUnsupported("发行包的 Python 镜像与清单不一致。")
        if metadata["Os"] != "linux" or metadata["Config"].get("Volumes"):
            raise EnvironmentUnsupported("Use a Linux Python image without predeclared writable volumes.")
        image_id = metadata["Id"]
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", image_id):
            raise EnvironmentUnsupported("Docker did not resolve the base image to a local digest.")
        LOG.info("Job=%s image=%s cache=%s download_ms=%d setup_ms=%d",
                 self._owner.job_id if self._owner else None, image_id, "hit" if cached else "miss",
                 download_ms, round((monotonic() - started) * 1000))
        return image_id

    async def configure_inputs(self):
        from reproagent.application.public_inputs import task_limits
        from reproagent.infrastructure.inputs.container import Limits
        if self._owner:
            with closing(connect(self._owner.database)) as db:
                self.input_limit = task_limits(db, self._owner.task_id).disk_bytes
        else:
            self.input_limit = Limits().disk_bytes

    async def public_archive(self, items, extra):
        from reproagent.infrastructure.inputs.tree import InputArchive, combine
        if self._input_seed and self._input_seed[:2] == (items, extra):
            return self._input_seed[2]
        path = InputArchive(self._root / uuid4().hex)
        try:
            await asyncio.to_thread(combine, self._artifacts.artifact_dir, items, path, self.input_limit, extra)
            if len(path) > self.input_limit:
                raise SandboxError("Input archive including tar headers exceeds the task disk limit.")
        except (OSError, ValueError, tarfile.TarError) as error:
            raise ArtifactIntegrityError("Invalid public input snapshot or insufficient disk space.") from error
        self._input_seed = (items, extra, path)
        return path

    async def seed_public(self, sandbox_id, archive):
        box = self._sandbox(sandbox_id)
        async with box.operations:
            await self._activate(box)
            await self._helper(box, "restore", data=archive)

    async def open_experiment(self, spec, scope, archive, *, ttl_ms):
        await asyncio.to_thread(self._check_setup_owner)
        await self.preflight.check(spec)
        if not scope.experiment or not OFFICIAL_PYTHON.fullmatch(spec.base_image):
            raise EnvironmentUnsupported("An approved official Python image and experiment policy are required.")
        image = await self._image(spec, scope)
        info = await self._docker.json("image", "inspect", "--format", "{{json .}}", image)
        if not self._broker:
            self._broker = PackageBroker(
                self._docker, image, scope.experiment, self.frozen_wheelhouse, self._wheelhouse,
                self._check_setup_owner, info["Architecture"], spec,
            )
        if self._broker.image != image or self._broker.policy != scope.experiment:
            raise SandboxError("Experiment scope or base image changed.")
        sid = await self._create(spec, scope, ttl_ms, image, archive, repair=True, preparing=True)
        return sid

    async def save_repair(self, package, attempt, failure):
        """Keep verified bytes for a later user-approved revision of the checks only."""
        snapshot = self._snapshots[attempt.snapshot_id]
        previous = next((s for s in package.verification_oracle.recheck
                         if s.candidate_id == attempt.candidate_id), None)
        if previous:
            return previous

        async def workspace():
            if isinstance(snapshot.archive, Path):
                async for chunk in blocks(snapshot.archive):
                    yield chunk
            else:
                yield snapshot.archive

        async def blocks(path):
            with path.open("rb") as source:
                while block := source.read(1024 * 1024):
                    yield block

        refs = {}
        for file in (*self.baseline_lock.files, *snapshot.lock.files):
            if file.sha256 in refs:
                continue
            ref = await self._artifacts.publish(blocks(self.frozen_wheelhouse / file.filename),
                                                media_type="application/octet-stream")
            if ref.sha256 != file.sha256:
                raise ArtifactIntegrityError("Dependency changed before freezing repair.")
            refs[ref.sha256] = ref
        return FrozenRepair(
            source_run_id=attempt.run_id, attempt_id=attempt.attempt_id, candidate_id=attempt.candidate_id,
            binding=package.repair_binding(attempt.candidate_id), patch=attempt.patch, failure=failure,
            workspace=await self._artifacts.publish(workspace(), media_type="application/x-tar"),
            baseline=self.baseline_lock, candidate=snapshot.lock, dependencies=tuple(refs.values()),
        )

    async def prepare_recheck(self, package):
        await asyncio.to_thread(self._check_setup_owner)
        await self.preflight.check(package.environment_spec)
        repairs = package.verification_oracle.recheck
        lock = repairs[0].baseline
        self.preparation_error = None
        image = "sha256:" + lock.image_digest
        info = await self._docker.json("image", "inspect", "--format", "{{json .}}", image)
        if info["Id"] != image or info["Architecture"] != lock.architecture:
            raise EnvironmentUnsupported("The frozen image is unavailable.")
        self._broker = PackageBroker(self._docker, image, package.execution_scope.experiment,
                                     self.frozen_wheelhouse, self._wheelhouse, self._check_setup_owner, lock.architecture, package.environment_spec)
        self.frozen_wheelhouse.mkdir(exist_ok=True)
        written = {}
        for repair in repairs:
            if repair.baseline != lock or repair.binding != package.repair_binding(repair.candidate_id):
                raise ArtifactIntegrityError("Revision does not match the frozen repair.")
            refs = {ref.sha256: ref for ref in repair.dependencies}
            for item in (*lock.files, *repair.candidate.files):
                if written.get(item.filename) == item.sha256:
                    continue
                if item.filename in written or item.sha256 not in refs:
                    raise ArtifactIntegrityError("Missing or conflicting immutable package.")
                digest = hashlib.sha256()
                with stage_file(self.frozen_wheelhouse / item.filename) as stream:
                    async for block in self._artifacts.iter_bytes(refs[item.sha256].artifact_id):
                        digest.update(block)
                        stream.write(block)
                if digest.hexdigest() != item.sha256:
                    raise ArtifactIntegrityError("Invalid immutable package.")
                written[item.filename] = item.sha256
        self.baseline_lock = lock

    async def restore_repair(self, package, repair):
        if repair.workspace.size_bytes > (self.input_limit or ARCHIVE_LIMIT):
            raise ArtifactIntegrityError("Repair workspace exceeds the snapshot limit.")
        if await self._artifacts.verify_integrity(repair.workspace.artifact_id) != repair.workspace or (
            repair.patch and await self._artifacts.verify_integrity(repair.patch.artifact_id) != repair.patch
        ):
            raise ArtifactIntegrityError("Saved repair content changed.")
        key = uuid4().hex
        if self.input_limit:
            data = self._artifacts.artifact_dir / repair.workspace.artifact_id
        else:
            data = b"".join([chunk async for chunk in self._artifacts.iter_bytes(repair.workspace.artifact_id)])
        self._snapshots[key] = Snapshot(package.environment_spec, self._broker.image, data, repair.candidate)
        sid = await self.clone(key, ExecutionScope(), ttl_ms=package.budget.sandbox_ttl_ms)
        self._sandbox(sid).sealed = key
        return sid, key

    def snapshot_changes(self, original, candidate):
        from reproagent.application.verification.replay import changed_files
        return changed_files(self._snapshots[original].archive, self._snapshots[candidate].archive)

    def snapshot_lock(self, snapshot_id: str) -> EnvironmentLock | None:
        return self._snapshots[snapshot_id].lock

    async def reset_experiment(self, sid: str) -> str:
        box = self._sandbox(sid)
        if not box.broker or not box.repair or box.preparing or box.sealed or box.protected is None:
            raise SandboxError("Only active candidate experiments can be reset.")
        await self.destroy(sid)
        remaining = box.expires_at - now_ms()
        replacement = await self._create(
            box.spec, box.scope, remaining, box.image, box.baseline, repair=True, lock=self.baseline_lock,
        )
        try:
            await self.prepare_repair(replacement, box.scope, box.protected)
        except BaseException:
            await self.destroy(replacement)
            raise
        return replacement

    def download_usage(self):
        return self._broker.usage if self._broker else None

    def configure_variable(self, sid, name, value):
        box = self._sandbox(sid)
        if not box.repair or not box.broker or name not in box.broker.policy.variables or box.sealed:
            raise WorkspaceInputError("The variable is outside the experiment policy.")
        if value is None:
            box.variables.pop(name, None)
        else:
            variable_args([(name, value)])
            box.variables[name] = value

    async def _checked_archive(self, box):
        if self.input_limit:
            if box.preparing:  # This volume was mounted read-only before running any setup commands.
                return box.baseline
            raw = self._root / uuid4().hex
            try:
                await self._docker.run("cp", box.name + ":/workspace/.", "-", limit=self.input_limit,
                                       timeout=600, output=raw)
                return await asyncio.to_thread(checked_archive, raw, workspace_path, limit=self.input_limit,
                                               dest=self._root / uuid4().hex)
            finally:
                raw.unlink(missing_ok=True)
        response = await self._docker.run("cp", box.name + ":/workspace/.", "-", limit=ARCHIVE_LIMIT)
        return checked_archive(response.stdout, workspace_path)

    async def freeze_experiment(self, sid):
        box = self._sandbox(sid)
        if not box.broker or not box.repair or box.protected is None or box.sealed:
            raise SandboxError("No active experiment.")
        await asyncio.to_thread(self._check_setup_owner)
        state = await inventory(self._docker, box)
        async with box.lifecycle:
            await self._docker.run("pause", box.name)
            box.paused_for_snapshot = True
        try:
            archive = await self._checked_archive(box)
            patch = await asyncio.to_thread(
                diff, self._root, box.baseline, archive, check_path=lambda path: self._writable(box, path),
            )
            lock = await asyncio.to_thread(lock_environment, box, state, archive, preparing=box.preparing)
            if box.preparing:
                if patch:
                    raise EnvironmentUnsupported("Preparation must preserve original inputs.")
                self.baseline_lock = lock
            elif not patch and lock == self.baseline_lock:
                raise EnvironmentUnsupported("Provide a patch or a reproducible environment change.")
            box.lock = lock
            box.exported = archive
            return patch, lock
        except BaseException:
            async with box.lifecycle:
                await self._docker.run("unpause", box.name, check=False)
                box.paused_for_snapshot = False
            raise

    async def _start_locked(self, box):
        config = await self._docker.json("inspect", "--format", "{{json .}}", box.name)
        host = config["HostConfig"]
        mounts = [item for item in config["Mounts"] if item["Type"] != "tmpfs"]
        if box.repair and len(mounts) != int(box.preparing):
            raise SandboxError("Unexpected experiment mount.")
        if (host["Privileged"] or host["NetworkMode"] != "none" or host["PidMode"] == "host"
                or host["IpcMode"] != "private" or host["UTSMode"] == "host" or host["CgroupnsMode"] == "host"
                or host["Devices"] or host.get("DeviceRequests") or host["CapDrop"] != ["ALL"]
                or {c.removeprefix("CAP_") for c in host["CapAdd"] or ()} - set(INSTALL_CAPS)
                or host["Memory"] != box.spec.memory_bytes or host["PidsLimit"] != 128
                or host["NanoCpus"] != box.spec.cpu_millicores * 1_000_000
                or not any(o.startswith("no-new-privileges") for o in host["SecurityOpt"] or ())
                or any("unconfined" in o for o in host["SecurityOpt"] or ())
                or config["Config"]["User"] != ("0:0" if box.repair else "10001:10001")):
            raise SandboxError("Experiment isolation check failed.")
        if box.preparing:
            volume = mounts[0]
            if (volume["Type"] != "volume" or volume["Destination"] != WORKSPACE or volume["RW"]
                    or volume["Driver"] != "local" or volume["Name"] != input_volume(box.id)
                    or not await owns_input_volume(self._docker, box.id)):
                raise SandboxError("Expected one sandbox-owned read-only input volume.")
            # Seed only this container's new volume before it can run. No host bind or Oracle.
            await self._docker.run(
                "run", "--rm", "-i", "--pull=never", "--network=none", "--read-only",
                "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user=0:0",
                "--pids-limit=8", *helper_limits(box.spec, 128, 500), "--workdir", WORKSPACE,
                "--mount", f"type=volume,source={volume['Name']},destination={WORKSPACE},volume-nocopy",
                "--entrypoint", box.python, box.image, "-ISB", "-c", HELPER, "restore", data=box.baseline, timeout=600 if self.input_limit else 30,
            )
        await self._docker.run("start", box.name)
        # Oracle directory is still empty. No uploaded files are present during installation.
        await install(self._docker, box, self.frozen_wheelhouse)
        if box.repair:
            if box.preparing:
                self._initial = await inventory(self._docker, box)
            box.initial = self._initial
            await box.broker.start(box)

    async def create(self, environment: EnvironmentSpec, scope: ExecutionScope, *, ttl_ms: int) -> str:
        wheel_requirements(environment.dependencies)
        permits_pypi(scope.setup_network_hosts, environment.dependencies)
        await asyncio.to_thread(self._check_setup_owner)
        await self.preflight.check(environment)
        if scope.experiment:
            if not self.baseline_lock or not self._broker or self._broker.policy != scope.experiment:
                raise EnvironmentUnsupported("Experiment has no approved baseline lock.")
            return await self._create(environment, scope, ttl_ms, self._broker.image, b"", lock=self.baseline_lock)
        image = await self._image(environment, scope)
        return await self._create(environment, scope, ttl_ms, image, b"")

    def environment_lock(self, digest: str) -> dict:
        path, version = self._interpreters["sha256:" + digest]
        return {"interpreter": path, "version": version, "wheels": dict(self._hashes)}

    async def _create(
        self, environment: EnvironmentSpec, scope: ExecutionScope, ttl_ms: int, image: str, baseline: bytes | Path,
        *, repair: bool = False, preparing: bool = False, lock: EnvironmentLock | None = None,
    ) -> str:
        if ttl_ms < 1:
            raise SandboxError("Sandbox TTL must be positive.")
        requirements = wheel_requirements(environment.dependencies)
        wheels = None
        async with self._wheel_lock:
            if image not in self._interpreters:
                await asyncio.to_thread(self._check_setup_owner)
                version, _, python = await probe_python(self._docker, image, environment)
                self._interpreters[image] = (python, version)
            python, version = self._interpreters[image]
            declared = environment.python_version
            if declared and version != declared and not version.startswith(declared + "."):
                raise EnvironmentUnsupported(f"Image Python {version} does not match {declared}.")
            if requirements and not (preparing or lock):
                wheels = self.frozen_wheelhouse
                if self._selection is None:
                    if baseline:
                        raise EnvironmentUnsupported("Missing frozen wheels for snapshot.")
                    online = permits_pypi(scope.setup_network_hosts, requirements)
                    await asyncio.to_thread(self._check_setup_owner)
                    started = monotonic()
                    await resolve_wheels(
                        self._docker, image, python, requirements, wheels, online=online, local=self._wheelhouse,
                        mirror=PYPI_MIRROR in scope.setup_network_hosts,
                        check_owner=self._check_setup_owner, spec=environment,
                    )
                    if online:
                        self.download_ms += round((monotonic() - started) * 1000)
                    self._hashes = await asyncio.to_thread(wheel_fingerprint, wheels)
                    if self._cache_dir is not None:
                        self._cache = WheelCache(self._cache_dir, self._hashes)
                    self._selection = (image, requirements)
                elif (
                    self._selection != (image, requirements)
                    or await asyncio.to_thread(wheel_fingerprint, wheels) != self._hashes
                ):
                    raise EnvironmentUnsupported("Frozen dependency set changed during execution.")
        if gate := current.get():
            await gate.ready()
            self._ttl = self._ttl or ttl_ms
            ttl_ms = max(ttl_ms, self._ttl) if not baseline else ttl_ms
        sandbox_id = uuid4().hex
        oracle_dir = self._root / sandbox_id
        oracle_dir.mkdir()
        # The private TemporaryDirectory stays 0700. Only its read-only bind mount
        # must be traversable by the container's distinct UID, even under umask 077.
        oracle_dir.chmod(0o755)
        sandbox = Sandbox(
            sandbox_id, environment, scope, image, python, version, now_ms() + ttl_ms,
            oracle_dir, wheels, baseline, repair, preparing=preparing, lock=lock,
            broker=self._broker if preparing or lock else None,
        )
        self._sandboxes[sandbox_id] = sandbox
        recorded = False
        try:
            if environment.disk_bytes:
                sandbox.disk = DiskMonitor(self._docker, self._root, self._owner, self._control, sandbox)
                remaining = await asyncio.to_thread(sandbox.disk.remaining)
                if remaining <= 0:
                    raise ResourceExceeded("TaskDiskLimit")
                if sandbox.broker and self.preflight.layer_quota:
                    sandbox.layer_quota = remaining
            await self._transition(sandbox, SandboxStatus.CREATING, creating=True)
            recorded = True
            args = [
                "create", "--name", sandbox.name, "--label", f"{LABEL}={sandbox_id}",
                "--label", f"{LABEL}.expires-at={sandbox.expires_at}", "--pull=never",
                "--user=10001:10001", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--network=none", "--ipc=private", "--shm-size=64m", "--cgroupns=private", "--read-only",
                "--pids-limit=128", "--memory", str(environment.memory_bytes),
                "--memory-swap", str(environment.memory_bytes),
                "--cpus", f"{environment.cpu_millicores / 1000:.3f}",
                "--tmpfs", "/workspace:rw,noexec,nosuid,nodev,size=64m,uid=10001,gid=10001,mode=0700",
                "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
                "--workdir", WORKSPACE, "--restart=no", "--no-healthcheck", "--entrypoint", python,
            ]
            if sandbox.broker:
                args.remove("--read-only")
                if sandbox.layer_quota:
                    args.extend(["--storage-opt", f"size={sandbox.layer_quota}"])
                args.extend(("--log-driver=none", "--env", "PYTHONDONTWRITEBYTECODE=1",
                             "--env", "OPENBLAS_NUM_THREADS=1", "--env", "DEBIAN_FRONTEND=noninteractive"))
                args.extend("--cap-add=" + c for c in INSTALL_CAPS)
                if repair:
                    # Docker cp reads the image layer, not a tmpfs mounted over /workspace.
                    start = args.index("--tmpfs")
                    del args[start:start + 2]
                    if preparing:
                        # Some Engines reject readonly anonymous volumes. Let Docker create
                        # the labeled volume together with the sandbox and verify it before seeding.
                        args.extend(("--mount", f"type=volume,source={input_volume(sandbox.id)},"
                                     f"volume-label={LABEL}={sandbox.id},destination=/workspace,readonly,volume-nocopy"))
                    args[args.index("--user=10001:10001")] = "--user=0:0"
                    args[args.index("/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777")] = "/tmp:rw,nosuid,nodev,size=1024m,mode=1777"
            if self.input_limit and not (sandbox.broker and repair):
                start = args.index("--tmpfs")
                args[start:start+2] = ["--mount", "type=volume,destination=/workspace,volume-nocopy"]
            if not repair:
                args.extend(["--mount", readonly_mount(oracle_dir, ORACLE)])
            if sandbox.wheels:
                args.extend([
                    "--mount", readonly_mount(sandbox.wheels, "/wheels"),
                    "--tmpfs", "/deps:rw,exec,nosuid,nodev,size=1024m,uid=10001,gid=10001,mode=0700",
                ])
            init = "import signal,time; signal.signal(signal.SIGCHLD,signal.SIG_IGN); time.sleep(2147483647)"
            result = await self._docker.run(*args, image, "-I", "-c", init)
            sandbox.provider_ref = result.stdout.decode().strip()
            if sandbox.disk:
                if meter := sandbox.disk.meter:
                    if not meter.disk_mode or not sandbox.layer_quota:
                        meter.disk_mode = "hard" if sandbox.layer_quota else "monitor"
                sandbox.disk_watch = asyncio.create_task(self._watch_disk(sandbox))
            if sandbox.broker:
                async with active_timeout(ttl_ms / 1000):
                    await self._start_locked(sandbox)
                    if sandbox.disk:
                        await sandbox.disk.check()
            await self._transition(sandbox, SandboxStatus.READY)
            sandbox.expiration = asyncio.create_task(self._expire_at_deadline(sandbox))
            return sandbox_id
        except BaseException as error:
            try:
                if recorded:
                    await self.destroy(sandbox_id)
                else:
                    self._sandboxes.pop(sandbox_id)
                    oracle_dir.rmdir()
            except Exception as cleanup:
                error.add_note(f"Cleanup of {sandbox.name} failed: {cleanup}")
            raise

    async def _inspect_state(self, sandbox: Sandbox) -> str | None:
        result = await self._docker.run(
            "container", "inspect", "--format", "{{.State.Status}}", sandbox.name, check=False,
        )
        if result.code:
            detail = result.stderr.decode(errors="replace").strip()
            if "No such container" in detail or "No such object" in detail:
                return None
            raise SandboxError(f"Cannot inspect sandbox: {detail}")
        return result.stdout.decode().strip()

    async def _stop(self, sandbox: Sandbox, status: SandboxStatus) -> None:
        actual = await self._inspect_state(sandbox)
        if actual in {"running", "restarting", "paused"}:
            await self._docker.run("stop", "--timeout=0", sandbox.name)
        await self._transition(sandbox, status)

    def _hold_deadlines(self, elapsed=None):
        if not self._owner:
            return
        owner = self._owner
        with closing(connect(owner.database)) as db:
            db.execute("BEGIN IMMEDIATE")
            self._require_lease(db, now_ms())
            key = "budget-hold:" + owner.job_id
            if elapsed is None:
                db.execute("INSERT OR REPLACE INTO settings VALUES (?,?,?)", (key, json.dumps(owner.worker_id), now_ms()))
            else:
                db.execute("DELETE FROM settings WHERE key=?", (key,))
                for box in self._sandboxes.values():
                    if box.status not in TERMINAL:
                        db.execute("""UPDATE sandboxes SET ttl_expires_at=?, step_expires_at=step_expires_at+?
                                      WHERE sandbox_id=? AND lease_owner=? AND cleanup_reason IS NULL""",
                                   (box.expires_at, elapsed, box.id, owner.worker_id))
            db.execute("COMMIT")

    async def pause_for_budget(self):
        await asyncio.to_thread(self._hold_deadlines)
        for box in tuple(self._sandboxes.values()):
            if box.status is SandboxStatus.ACTIVE or (box.status is SandboxStatus.READY and box.broker):
                async with asyncio.timeout(10):
                    await self._docker.run("pause", box.name)
                self._paused_boxes.append(box)

    async def resume_after_budget(self, elapsed, closed):
        if closed:
            return  # Lease loss / denial is handled by cleanup, never restart a rejected command.
        ttl = current.get().grants.get("sandbox_ttl_ms", self._ttl)
        delta = (ttl - self._ttl) if self._ttl else 0
        self._ttl = ttl
        for box in self._sandboxes.values():
            if box.status not in TERMINAL:
                box.expires_at += elapsed + delta
        await asyncio.to_thread(self._hold_deadlines, elapsed)
        while self._paused_boxes:
            box = self._paused_boxes.pop()
            if box.status not in TERMINAL:
                await self._docker.run("unpause", box.name, timeout=10)

    async def _expire(self, sandbox: Sandbox) -> None:
        if gate := current.get():
            await gate.ready()
        if sandbox.status in {SandboxStatus.READY, SandboxStatus.ACTIVE} and now_ms() >= sandbox.expires_at:
            await self._stop(sandbox, SandboxStatus.EXPIRED)

    async def _expire_at_deadline(self, sandbox: Sandbox) -> None:
        try:
            while now_ms() < sandbox.expires_at:
                if not (gate := current.get()):
                    await asyncio.sleep((sandbox.expires_at - now_ms()) / 1000)
                    continue
                await gate.ready()
                remaining = sandbox.expires_at - now_ms()
                margin = min(1000, max(1, self._ttl // 10))
                if remaining > margin:
                    await asyncio.sleep((remaining - margin) / 1000)
                else:
                    await gate.extend("sandbox_ttl_ms", self._ttl, self._ttl + 1)
            async with sandbox.lifecycle:
                await self._expire(sandbox)
        except Exception:
            LOG.exception("Failed to expire Docker sandbox %s", sandbox.id)

    async def status(self, sandbox_id: str) -> SandboxStatus:
        sandbox = self._sandboxes.get(sandbox_id)
        if sandbox is None:
            return SandboxStatus.DESTROYED
        async with sandbox.lifecycle:
            await self._expire(sandbox)
            if sandbox.status is SandboxStatus.ACTIVE:
                state = await self._inspect_state(sandbox)
                if state != "running" and not (state == "paused" and sandbox.paused_for_snapshot):
                    await self._transition(sandbox, SandboxStatus.STOPPED)
            return sandbox.status

    async def disable_network(self, sandbox_id: str) -> None:
        sandbox = self._sandbox(sandbox_id)
        async with sandbox.lifecycle:
            await self._expire(sandbox)
            if sandbox.status in TERMINAL:
                raise SandboxError("Sandbox is no longer available.")
            # Only the control plane can access approved setup sources.
            mode = await self._docker.run(
                "inspect", "--format", "{{.HostConfig.NetworkMode}}", sandbox.name,
            )
            if mode.stdout.strip() != b"none":
                raise SandboxError("Docker sandbox is not isolated from the network.")

    async def _activate(self, sandbox: Sandbox) -> None:
        async with sandbox.lifecycle:
            await self._expire(sandbox)
            if sandbox.status is SandboxStatus.ACTIVE:
                return
            if sandbox.status is not SandboxStatus.READY:
                raise SandboxError(f"Sandbox is {sandbox.status}.")
            try:
                async with active_timeout(None if current.get() else max(0, sandbox.expires_at - now_ms()) / 1000):
                    await self._prepare(sandbox)
                await self._transition(sandbox, SandboxStatus.ACTIVE)
                await self._expire(sandbox)
                if sandbox.status is SandboxStatus.EXPIRED:
                    raise SandboxError("Sandbox expired during preparation.")
                if self._control:
                    sandbox.sampling = asyncio.create_task(self._observe_usage(sandbox))
            except BaseException as error:
                if sandbox.status not in TERMINAL:
                    try:
                        target = SandboxStatus.EXPIRED if now_ms() >= sandbox.expires_at else SandboxStatus.STOPPED
                        await self._stop(sandbox, target)
                    except Exception as cleanup:
                        error.add_note(f"Cleanup of {sandbox.name} failed: {cleanup}")
                if isinstance(error, TimeoutError):
                    raise SandboxTimeout("Sandbox setup exceeded its deadline.") from error
                raise

    async def _prepare(self, sandbox: Sandbox) -> None:
        if not sandbox.broker:
            await self._docker.run("start", sandbox.name)
        if self.input_limit and not (sandbox.broker and sandbox.repair):
            await self._docker.run("exec", "--user=0:0", sandbox.name, sandbox.python, "-ISB", "-c",
                                   'import os; os.chmod("/workspace", 0o777)')
        if sandbox.wheels:
            try:
                started = monotonic()
                state = await self._prepare_dependencies(sandbox)
                LOG.info("Job=%s sandbox=%s dependency_cache=%s setup_ms=%d",
                         self._owner.job_id if self._owner else None, sandbox.id, state,
                         round((monotonic() - started) * 1000))
            except SandboxError as error:
                raise EnvironmentUnsupported(f"Cannot prepare the offline Python dependencies: {error}") from error
        if sandbox.baseline and not sandbox.preparing:
            await self._helper(sandbox, "restore", data=sandbox.baseline)

    async def _prepare_dependencies(self, sandbox: Sandbox) -> str:
        requirements = wheel_requirements(sandbox.spec.dependencies)
        cache = self._cache
        if cache:
            key = cache.key(sandbox.image, f"{sandbox.python}@{sandbox.version}", requirements)
            if await cache.restore(self._docker, sandbox.name, key):
                return "hit"
        await self._docker.run(
            "exec", sandbox.name, sandbox.python, "-I", "-m", "venv", "--without-pip", "/deps",
        )
        await self._docker.run(
            "exec", sandbox.name, sandbox.python, "-I", "-m", "pip", "--isolated",
            "--disable-pip-version-check", "--python", "/deps/bin/python", "install",
            "--no-index", "--no-cache-dir", "--only-binary=:all:", "--find-links=/wheels",
            *requirements, timeout=120,
        )
        if cache:
            await cache.store(self._docker, sandbox.name, key)
            return "miss"
        return "disabled"

    async def _helper(self, sandbox: Sandbox, *args: str, data: bytes | Path | None = None, **kwargs):
        if isinstance(data, Path):
            kwargs.setdefault("timeout", 600)
        interactive = ("-i",) if data is not None else ()
        return await self._docker.run(
            "exec", *interactive, sandbox.name, sandbox.python, "-I", "-B", "-c", HELPER, *args,
            data=data, **kwargs,
        )

    async def prepare_repair(
        self, sandbox_id: str, scope: ExecutionScope, protected: tuple[str, ...],
    ) -> None:
        sandbox = self._sandbox(sandbox_id)
        async with sandbox.operations:
            if not sandbox.repair or sandbox.scope != scope or sandbox.status is not SandboxStatus.READY:
                raise SandboxError("Autonomous commands require a new, matching repair clone.")
            await self.disable_network(sandbox_id)
            await self._activate(sandbox)
            if sandbox.wheels:
                await self._helper(sandbox, "freeze_deps")
            sandbox.protected = tuple(dict.fromkeys((".git", "tests", "oracle", *protected)))

    async def exec_cmd(
        self, sandbox_id: str, argv: tuple[str, ...], *, timeout_ms: int,
        cwd: str = ".", repair: bool = False, on_output: Callable[[CommandOutput], Awaitable[None]] | None = None,
    ) -> CommandResult:
        path = workspace_path(cwd, allow_root=True)
        if not argv or timeout_ms <= 0:
            raise SandboxError("A command and a positive timeout are required.")
        sandbox = self._sandbox(sandbox_id)
        async with sandbox.operations:
            if repair != (sandbox.protected is not None) or sandbox.sealed:
                raise SandboxError("Command is not authorized for this sandbox.")
            await self._activate(sandbox)
            if repair and not sandbox.broker:
                self._readable(sandbox, path)
                await self._helper(sandbox, "restrict", data=json.dumps({
                    "writable": sandbox.scope.writable_paths, "protected": sandbox.protected,
                }).encode())
            has_deps = sandbox.wheels or sandbox.broker
            path_env = ("/deps/bin:" if has_deps else "") + SYSTEM_PATH
            if argv[0] in {"python", "python3"}:
                argv = ("/deps/bin/python" if has_deps else sandbox.python, *argv[1:])
            # The supervisor remains a hard backstop if the in-container watchdog fails.
            hard_ms = timeout_ms + (8_000 if repair else 0)
            if self._owner:
                await asyncio.to_thread(self._step_deadline, sandbox_id, hard_ms)
            started = monotonic()
            remaining = max(0, sandbox.expires_at - now_ms())
            try:
                debug = repair and not sandbox.broker
                identity = ("--user", "10002:10001") if debug else ()
                variables = variable_args(sandbox.variables.items())
                mode = "debug" if debug else "experiment" if repair else "exec"
                command = (str(timeout_ms), *argv) if repair else argv
                result = await self._docker.run(
                    "exec", *identity, *variables, "--env", f"PATH={path_env}", sandbox.name, sandbox.python,
                    "-I", "-B", "-c", HELPER, mode, path, *command,
                    timeout=(hard_ms if current.get() else min(hard_ms, remaining)) / 1000,
                    on_output=on_output, limit=self._output_limit, check=False,
                )
                if sandbox.disk:
                    await sandbox.disk.check()
                if debug:
                    await self._docker.run(
                        "exec", *identity, sandbox.name, sandbox.python, "-IB", "-c", HELPER, "reap", timeout=3,
                    )
            except BaseException as error:
                async with sandbox.lifecycle:
                    target = SandboxStatus.EXPIRED if now_ms() >= sandbox.expires_at else SandboxStatus.STOPPED
                    if sandbox.status not in TERMINAL:
                        try:
                            await self._stop(sandbox, target)
                        except (SandboxError, TimeoutError) as cleanup:
                            raise SandboxError("Failed to stop the interrupted sandbox command.") from cleanup
                if isinstance(error, TimeoutError):
                    raise SandboxTimeout("Sandbox command exceeded its deadline and the container was stopped.") from error
                raise
            if sandbox.status is SandboxStatus.EXPIRED:
                raise SandboxTimeout("Sandbox expired while the command was running.")
            elapsed_ms = round((monotonic() - started) * 1000)
            if self._owner:
                await asyncio.to_thread(self._step_deadline, sandbox_id, None)
            return CommandResult(
                exit_code=result.code, elapsed_ms=elapsed_ms,
                stdout=result.stdout, stderr=result.stderr, truncated=result.truncated,
            )

    def _readable(self, sandbox: Sandbox, path: str) -> None:
        if any(path == root or path.startswith(root + "/") for root in sandbox.protected or ()):
            raise SandboxError("Protected workspace path.")

    def _writable(self, sandbox: Sandbox, path: str) -> None:
        workspace_path(path)
        self._readable(sandbox, path)
        if sandbox.sealed or any(root.startswith(path + "/") for root in sandbox.protected or ()):
            raise SandboxError("Cannot replace a sealed or protected workspace path.")
        if not any(
            root == "." or path == root or path.startswith(root + "/") for root in sandbox.scope.writable_paths
        ):
            raise WorkspaceInputError(
                "Path is outside the authorized writable scope. Untrusted path: " + json.dumps(path[:180])
            )

    async def _query(self, sandbox: Sandbox, *args: str, limit: int) -> bytes:
        result = await self._helper(sandbox, *args, limit=limit, check=False)
        if result.code == 66:
            raise WorkspaceInputError("Expected an existing workspace file or directory. Check list_files.")
        if result.code or result.truncated:
            raise SandboxError("Workspace query failed or exceeded the output limit.")
        return result.stdout

    async def read_file(self, sandbox_id: str, path: str, *, start: int, stop: int) -> bytes:
        path = workspace_path(path)
        if not 0 <= start <= stop <= start + WORKSPACE_LIMIT:
            raise SandboxError("Invalid byte range.")
        sandbox = self._sandbox(sandbox_id)
        async with sandbox.operations.read():
            await self._activate(sandbox)
            self._readable(sandbox, path)
            return await self._query(sandbox, "read", path, str(start), str(stop), limit=WORKSPACE_LIMIT)

    async def write_file(self, sandbox_id: str, path: str, content: bytes) -> None:
        sandbox = self._sandbox(sandbox_id)
        self._writable(sandbox, path)
        if len(content) > WORKSPACE_LIMIT:
            raise SandboxError("File exceeds the workspace limit.")
        async with sandbox.operations:
            await self._activate(sandbox)
            await self._helper(sandbox, "write", path, data=content)

    async def list_files(self, sandbox_id: str, path: str = ".") -> tuple[str, ...]:
        path = workspace_path(path, allow_root=True)
        sandbox = self._sandbox(sandbox_id)
        async with sandbox.operations.read():
            await self._activate(sandbox)
            self._readable(sandbox, path)
            result = await self._query(sandbox, "list", path, limit=ARCHIVE_LIMIT)
            return tuple(name for name in json.loads(result) if not any(
                name == root or name.startswith(root + "/") for root in sandbox.protected or ()
            ))

    async def grep_files(
        self, sandbox_id: str, pattern: str, path: str, *, protected: tuple[str, ...], **options,
    ) -> list[dict]:
        sandbox = self._sandbox(sandbox_id)
        path = workspace_path(path, allow_root=True)
        async with sandbox.operations.read():
            await self._activate(sandbox)
            self._readable(sandbox, path)
            hidden = (*protected, *(sandbox.protected or ()))
            result = await self._helper(
                sandbox, "grep", path, pattern, data=json.dumps(dict(protected=hidden, **options)).encode(), timeout=4, limit=512 * 1024,
            )
            matches = json.loads(result.stdout)
            if matches is None:
                raise WorkspaceInputError("Invalid or excessively expensive regular expression.")
            return matches

    async def _archive(self, sandbox: Sandbox) -> bytes | Path:
        await self._activate(sandbox)
        if sandbox.broker and sandbox.repair:
            return sandbox.exported or await self._checked_archive(sandbox)
        if self.input_limit:
            path = self._root / uuid4().hex
            await self._helper(sandbox, "snapshot", str(self.input_limit), limit=self.input_limit,
                               timeout=600, output=path)
            return path
        return (await self._helper(sandbox, "snapshot", limit=ARCHIVE_LIMIT)).stdout

    async def snapshot(self, sandbox_id: str) -> str:
        sandbox = self._sandbox(sandbox_id)
        async with sandbox.operations:
            if sandbox.sealed:
                await self._activate(sandbox)
                return sandbox.sealed
            archive = await self._archive(sandbox)
            if sandbox.protected is not None and archive != sandbox.exported:
                raise SandboxError("Repair snapshot differs from the checked Git export.")
            snapshot_id = uuid4().hex
            self._snapshots[snapshot_id] = Snapshot(sandbox.spec, sandbox.image, archive, sandbox.lock)
            if sandbox.protected is not None:
                sandbox.sealed = snapshot_id
                sandbox.exported = None
            return snapshot_id

    async def clone(
        self, snapshot_id: str, scope: ExecutionScope, *, ttl_ms: int, repair: bool = False,
    ) -> str:
        snapshot = self._snapshots.get(snapshot_id)
        if snapshot is None:
            raise SandboxError("Unknown or released sandbox snapshot.")
        await self.preflight.check(snapshot.spec)
        if snapshot.lock and repair and (not self._broker or scope.experiment != self._broker.policy):
            raise SandboxError("Cannot clone under different experiment permissions.")
        return await self._create(snapshot.spec, scope, ttl_ms, snapshot.image, snapshot.archive,
                                  repair=repair, lock=snapshot.lock)

    async def export_diff(self, sandbox_id: str) -> bytes:
        sandbox = self._sandbox(sandbox_id)
        async with sandbox.operations:
            archive = await self._archive(sandbox)
            patch = await asyncio.to_thread(
                diff, self._root, sandbox.baseline, archive, check_path=lambda path: self._writable(sandbox, path),
            )
            if sandbox.protected is not None and not sandbox.broker:
                sandbox.exported = archive if patch else None
            return patch

    async def apply_patch(self, sandbox_id: str, patch: bytes) -> None:
        sandbox = self._sandbox(sandbox_id)
        if len(patch) > WORKSPACE_LIMIT:
            raise SandboxError("Patch exceeds the workspace limit.")
        async with sandbox.operations:
            current = await self._archive(sandbox)
            edits = await asyncio.to_thread(patch_edits, self._root, current, patch)
            for path in json.loads(edits):
                self._writable(sandbox, path)
            try:
                await self._helper(sandbox, "apply", data=edits)
            except (SandboxError, TimeoutError, asyncio.CancelledError):
                # An interrupted write can leave the scratch workspace partly updated.
                await self.stop(sandbox_id)
                raise

    async def mount_readonly(self, sandbox_id: str, path: str, artifact: ArtifactRef) -> None:
        path = workspace_path(path)
        sandbox = self._sandbox(sandbox_id)
        async with sandbox.lifecycle:
            await self._expire(sandbox)
            if sandbox.repair or sandbox.status is not SandboxStatus.READY or self._artifacts is None:
                raise SandboxError("Mount a verified artifact before the sandbox starts.")
            target = sandbox.oracle_dir / path
            if target.exists() or artifact.size_bytes > WORKSPACE_LIMIT:
                raise SandboxError("Duplicate or oversized Oracle mount.")
            if await self._artifacts.verify_integrity(artifact.artifact_id) != artifact:
                raise ArtifactIntegrityError("Mounted artifact does not match the expected reference.")
            directory = sandbox.oracle_dir
            for part in target.relative_to(directory).parts[:-1]:
                directory = directory / part
                directory.mkdir(exist_ok=True)
                directory.chmod(0o755)
            try:
                digest = hashlib.sha256()
                size = 0
                with stage_file(target) as output:
                    async for chunk in self._artifacts.iter_bytes(artifact.artifact_id):
                        size += len(chunk)
                        if size > artifact.size_bytes:
                            raise ArtifactIntegrityError("Mounted artifact exceeded its expected size.")
                        digest.update(chunk)
                        output.write(chunk)
                if size != artifact.size_bytes or digest.hexdigest() != artifact.sha256:
                    raise ArtifactIntegrityError("Mounted artifact bytes did not match the verified reference.")
                target.chmod(0o444)
            except BaseException:
                target.unlink(missing_ok=True)
                raise

    async def _watch_disk(self, sandbox: Sandbox) -> None:
        try:
            while sandbox.status not in TERMINAL:
                await asyncio.sleep(1)
                if sandbox.status not in TERMINAL:
                    await sandbox.disk.check()
        except ResourceExceeded:
            # Bypass the command lock. Setup can be blocked on a running installer.
            await self._docker.run("stop", "--timeout=0", sandbox.name, check=False, timeout=10)

    async def _observe_usage(self, sandbox: Sandbox) -> None:
        # Keep Docker work out of the HTTP read path and independent of the watchdog.
        while sandbox.status is SandboxStatus.ACTIVE:
            if sandbox.status is not SandboxStatus.ACTIVE:
                return
            try:
                usage = await self.sample_resources(sandbox.id)
                if sandbox.status is not SandboxStatus.ACTIVE or not await asyncio.to_thread(
                    self._control.record_usage, sandbox.id, usage.cpu_millicores, usage.memory_bytes,
                ):
                    return
            except (SandboxError, TimeoutError, sqlite3.Error, ValueError):
                LOG.warning("Resource sample unavailable for sandbox %s", sandbox.id)
            await asyncio.sleep(3)

    async def sample_resources(self, sandbox_id: str) -> SandboxUsage:
        sandbox = self._sandbox(sandbox_id)
        if await self.status(sandbox_id) is not SandboxStatus.ACTIVE or sandbox.paused_for_snapshot:
            return SandboxUsage(cpu_millicores=0, memory_bytes=0)
        result = await self._helper(sandbox, "sample")
        cpu, memory = json.loads(result.stdout)
        return SandboxUsage(cpu_millicores=cpu, memory_bytes=memory)

    async def stop(self, sandbox_id: str) -> None:
        sandbox = self._sandboxes.get(sandbox_id)
        if sandbox is None:
            return
        async with sandbox.lifecycle:
            if sandbox.status not in TERMINAL:
                await self._stop(sandbox, SandboxStatus.STOPPED)

    async def destroy(self, sandbox_id: str) -> None:
        sandbox = self._sandboxes.get(sandbox_id)
        if sandbox is None:
            return
        async with sandbox.lifecycle:
            if sandbox_id not in self._sandboxes:
                return
            if sandbox.disk_watch:
                sandbox.disk_watch.cancel()
                await asyncio.gather(sandbox.disk_watch, return_exceptions=True)
            if sandbox.channel:
                sandbox.channel.cancel()
                await asyncio.gather(sandbox.channel, return_exceptions=True)
            # The owner's finally block can overlap a manual stop or a watchdog scan.
            if self._control:
                await reconcile(self._docker, self._control, sandbox_id, owner_release=True)
            else:
                if await self._inspect_state(sandbox) is not None:
                    await self._docker.run("rm", "--force", "--volumes", sandbox.name)
                if sandbox.preparing:
                    await release_input_volume(self._docker, sandbox.id)
                await self._transition(sandbox, SandboxStatus.DESTROYED)
            observers = [task for task in (sandbox.expiration, sandbox.sampling) if task is not None]
            for task in observers:
                task.cancel()
            await asyncio.gather(*observers, return_exceptions=True)
            # No experiment can write to the host's Oracle directory.
            shutil.rmtree(sandbox.oracle_dir)
            if sandbox.disk:
                await asyncio.to_thread(sandbox.disk.release)
            self._sandboxes.pop(sandbox_id, None)
