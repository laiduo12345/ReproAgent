"""Build the configured worker. Scope Docker ownership and snapshots to one job."""

from contextlib import asynccontextmanager
from os import getenv
from pathlib import Path
import shutil
import sys

from reproagent.application.agents.execution import ExecutionAgent
from reproagent.application.agents.research import ResearchAgent
from reproagent.application.approvals import SQLiteApprovalBridge
from reproagent.application.workspace_inputs import workspace_inputs
from reproagent.application.verification.packager import ReproductionPackager
from reproagent.application.verification.report import ReportBuilder
from reproagent.application.verification.runner import IndependentVerifier
from reproagent.infrastructure.agent.metering import MeteredModel, MeteredSearch
from reproagent.infrastructure.agent.outbound import OutboundPolicy, TaskModel, TaskSearch, check_task_scope
from reproagent.infrastructure.agent.settings import read_role, runtime_roles
from reproagent.infrastructure.agent.runtime import RuntimeConfigurationError, model_backend
from reproagent.infrastructure.sandbox.preflight import host_resources
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider, SandboxOwner
from reproagent.infrastructure.search.public import CommunityResearch
from reproagent.infrastructure.storage import EventRepository, LocalArtifactStore
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository

from .service import Worker
from .workflow import Workflow


def real_worker(database: Path) -> Worker:
    def clients():
        roles = runtime_roles(database)
        return (
            model_backend("research", config=roles[0].resolved()),
            model_backend("execution", config=roles[1].resolved()),
            OutboundPolicy.configured(database, roles),
        )

    def current_scope(db):
        roles = read_role(db, "research"), read_role(db, "execution")
        return OutboundPolicy.configured(database, roles).scope

    clients()  # Fail fast at startup, then refresh for each job.
    if sys.platform != "linux":
        raise RuntimeConfigurationError("Real sandbox execution requires Linux or WSL 2.")
    docker = shutil.which("docker")
    if not docker or not Path("/var/run/docker.sock").is_socket():
        raise RuntimeConfigurationError("Real execution requires Docker CLI and /var/run/docker.sock.")
    wheel_directory = getenv("REPROAGENT_WHEELHOUSE")
    wheelhouse = Path(wheel_directory).resolve() if wheel_directory else None
    cache_directory = getenv("REPROAGENT_SANDBOX_CACHE_DIR", str(database.parent / "sandbox-cache"))
    cache_dir = Path(cache_directory).resolve() if cache_directory else None
    if wheelhouse is not None and not wheelhouse.is_dir():
        raise RuntimeConfigurationError("REPROAGENT_WHEELHOUSE must name an existing directory of offline wheels.")

    artifacts = LocalArtifactStore(database)
    tasks = TaskRepository(database)

    @asynccontextmanager
    async def workflow_for_job(job):
        research_backend, execution_backend, policy = clients()
        check_task_scope(database, job.task_id, policy.scope)
        inputs = workspace_inputs(tasks.list_messages(job.task_id)) if job.kind == "research" else ()
        search = MeteredSearch(TaskSearch(CommunityResearch(), policy, job.task_id), job)
        owner = SandboxOwner(
            database=database, task_id=job.task_id, run_id=job.run_id, job_id=job.job_id, worker_id=job.worker_id,
        )
        async with DockerSandboxProvider(
            artifacts=artifacts, owner=owner, wheelhouse=wheelhouse, docker_executable=docker, cache_dir=cache_dir,
        ) as sandbox:
            yield Workflow(
                research=ResearchAgent(
                    MeteredModel(TaskModel(research_backend, policy, job.task_id), job), search, artifacts, inputs=inputs,
                ),
                execution=ExecutionAgent(
                    MeteredModel(TaskModel(execution_backend, policy, job.task_id), job), sandbox, artifacts,
                    approvals=SQLiteApprovalBridge(database, job=job, policy=policy), check_python_inputs=True,
                ),
                sandbox=sandbox, verification=IndependentVerifier(sandbox, artifacts),
                reports=ReportBuilder(artifacts),
                packager=ReproductionPackager(artifacts, wheelhouse=sandbox.frozen_wheelhouse),
            )

    jobs = JobRepository(database, outbound_scope=current_scope, host_resources=host_resources)
    return Worker(jobs, tasks, EventRepository(database), workflow_for_job)
