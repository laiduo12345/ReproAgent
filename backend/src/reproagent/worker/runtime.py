"""Build the configured worker. Scope Docker ownership and snapshots to one job."""

from contextlib import asynccontextmanager
from os import getenv
from pathlib import Path
import shutil
import sys

from pydantic import TypeAdapter, ValidationError

from reproagent.application.agents.execution import ExecutionAgent
from reproagent.application.agents.research import ResearchAgent
from reproagent.application.verification.oracle import MAX_FILES, MAX_INPUT_BYTES
from reproagent.application.verification.packager import ReproductionPackager
from reproagent.application.verification.report import ReportBuilder
from reproagent.application.verification.runner import IndependentVerifier
from reproagent.domain.models import ArtifactRef, OracleFile, RelativePath
from reproagent.domain.ports import RunnerError
from reproagent.infrastructure.agent.runtime import RuntimeConfigurationError, model_backend
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider, SandboxOwner
from reproagent.infrastructure.search.public import CommunityResearch
from reproagent.infrastructure.storage import EventRepository, LocalArtifactStore
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository

from .service import Worker
from .workflow import Workflow

_PATH = TypeAdapter(RelativePath)


def _research_inputs(tasks: TaskRepository, task_id: str) -> tuple[OracleFile, ...]:
    selected: dict[str, ArtifactRef] = {}
    for message in tasks.list_messages(task_id):
        for attachment in message.attachments:
            if not attachment.filename:
                raise RunnerError("A task attachment is missing its workspace filename.")
            try:
                path = _PATH.validate_python(attachment.filename)
            except ValidationError:
                raise RunnerError("An attachment has an unsupported workspace filename.") from None
            if "/" in path or path in {".git", "verification.json"}:
                raise RunnerError("An attachment filename conflicts with a reserved workspace path.")
            # The latest upload of the same name is proposed in the next draft.
            selected[path] = ArtifactRef(
                artifact_id=attachment.artifact_id, sha256=attachment.sha256, size_bytes=attachment.size_bytes,
            )
    if len(selected) > MAX_FILES - 2 or sum(item.size_bytes for item in selected.values()) > MAX_INPUT_BYTES:
        raise RunnerError("Task attachments exceed the verification workspace limits.")
    return tuple(OracleFile(path=path, artifact=ref) for path, ref in sorted(selected.items()))


def real_worker(database: Path) -> Worker:
    backend = model_backend()
    if sys.platform != "linux":
        raise RuntimeConfigurationError("Real sandbox execution requires Linux or WSL 2.")
    docker = shutil.which("docker")
    if not docker or not Path("/var/run/docker.sock").is_socket():
        raise RuntimeConfigurationError("Real execution requires Docker CLI and /var/run/docker.sock.")
    wheel_directory = getenv("REPROAGENT_WHEELHOUSE")
    wheelhouse = Path(wheel_directory).resolve() if wheel_directory else None
    if wheelhouse is not None and not wheelhouse.is_dir():
        raise RuntimeConfigurationError("REPROAGENT_WHEELHOUSE must name an existing directory of offline wheels.")

    artifacts = LocalArtifactStore(database)
    tasks = TaskRepository(database)

    @asynccontextmanager
    async def workflow_for_job(job):
        inputs = _research_inputs(tasks, job.task_id) if job.kind == "research" else ()
        owner = SandboxOwner(database=database, task_id=job.task_id, run_id=job.run_id, job_id=job.job_id)
        async with DockerSandboxProvider(
            artifacts=artifacts, owner=owner, wheelhouse=wheelhouse, docker_executable=docker,
        ) as sandbox:
            yield Workflow(
                research=ResearchAgent(backend, CommunityResearch(), artifacts, inputs=inputs),
                execution=ExecutionAgent(backend, sandbox, artifacts),
                sandbox=sandbox, verification=IndependentVerifier(sandbox, artifacts),
                reports=ReportBuilder(artifacts), packager=ReproductionPackager(artifacts, wheelhouse=wheelhouse),
            )

    return Worker(JobRepository(database), tasks, EventRepository(database), workflow_for_job)
