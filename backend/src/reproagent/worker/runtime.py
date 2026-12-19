"""Build the configured worker. Scope Docker ownership and snapshots to one job."""

from contextlib import asynccontextmanager, closing
from os import getenv
from pathlib import Path
import shutil
import sys

from reproagent.application.agents.execution import ExecutionAgent
from reproagent.application.agents.failure import FailureMatcher
from reproagent.application.agents.research import ResearchAgent
from reproagent.application.approvals import SQLiteApprovalBridge
from reproagent.application.workspace_inputs import workspace_inputs
from reproagent.application.commands import setting
from reproagent.infrastructure.storage.database import connect
from reproagent.domain.models import OracleFile
from reproagent.application.verification.packager import ReproductionPackager
from reproagent.application.verification.report import ReportBuilder
from reproagent.application.verification.runner import IndependentVerifier
from reproagent.infrastructure.agent.openai_compatible import model_session
from reproagent.infrastructure.storage.runtime_records import recording
from reproagent.infrastructure.agent.metering import MeteredSearch
from reproagent.infrastructure.agent.outbound import OutboundPolicy, TaskSearch
from reproagent.infrastructure.agent.turns import JobTurns
from reproagent.infrastructure.agent.runtime import RuntimeConfigurationError, model_backend
from reproagent.infrastructure.sandbox.preflight import host_resources
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider, SandboxOwner
from reproagent.infrastructure.search.public import CommunityResearch
from reproagent.infrastructure.storage import EventRepository, LocalArtifactStore
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository

from .service import Worker
from .workflow import Workflow


def confirmed_inputs(database, tasks, task_id):
    return confirmed_materials(database, tasks, task_id)[0]


def confirmed_materials(database, tasks, task_id):
    with closing(connect(database)) as db:
        goal = tasks.get_task(task_id, connection=db).goal_version
        if not goal:
            return (), (), ()
        row = db.execute("""SELECT confirmation_id,confirmed_at FROM confirmations
            WHERE task_id=? AND goal_id=? AND target_version=? AND target_content_hash=?""",
            (task_id, goal.object_id, goal.version, goal.content_hash)).fetchone()
        if not row:
            raise RuntimeConfigurationError("无法找到已确认的实验输入。")
        frozen = setting(db, "goal-inputs:" + row[0])
        if frozen is not None:
            ids = set(frozen.get("imports", ()))
            imports = tuple(m for m in tasks.list_messages(task_id, connection=db)
                            if m.message_id in ids and m.role == "user" and m.source) if ids else ()
            return (tuple(OracleFile.model_validate(item) for item in frozen["files"]), imports,
                    tuple(frozen.get("supplied_urls", ())))
        return workspace_inputs(m for m in tasks.list_messages(task_id, connection=db)
                                if m.role == "user" and int(m.created_at.timestamp() * 1000) <= row[1]), (), ()


def real_worker(database: Path) -> Worker:
    OutboundPolicy.request_limit()

    def current_scope(db, task_id):
        return OutboundPolicy.lookup(database, task_id, db=db).scope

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
        research = JobTurns(database, job, "research", model_backend)
        execution = JobTurns(database, job, "execution", model_backend)
        inputs, imports, urls = (confirmed_materials(database, tasks, job.task_id)
                                 if job.kind == "research" else ((), (), ()))
        search = MeteredSearch(TaskSearch(CommunityResearch(supplied_urls=urls), research, job.task_id), job)
        owner = SandboxOwner(
            database=database, task_id=job.task_id, run_id=job.run_id, job_id=job.job_id, worker_id=job.worker_id,
        )
        async with model_session(), DockerSandboxProvider(
            artifacts=artifacts, owner=owner, wheelhouse=wheelhouse, docker_executable=docker, cache_dir=cache_dir,
            state_dir=database.parent,
        ) as sandbox:
            with recording(database, job.task_id, job):
                from reproagent.application.public_inputs import Materials
                materials = Materials(database, artifacts, job.task_id, job=job)
                analyst = ResearchAgent(research, search, artifacts, inputs=inputs, materials=materials, imports=imports,
                                        planner=sandbox.environment_planner(), supplied_urls=urls)
                yield Workflow(
                    research=analyst,
                    execution=ExecutionAgent(
                        execution, sandbox, artifacts,
                        approvals=SQLiteApprovalBridge(database, job=job, policy=execution), check_python_inputs=True,
                    ),
                    sandbox=sandbox, verification=IndependentVerifier(
                        sandbox, artifacts, matcher=FailureMatcher(execution), supplement=analyst.supplement,
                    ),
                    reports=ReportBuilder(artifacts),
                    packager=ReproductionPackager(
                        artifacts, wheelhouse=sandbox.frozen_wheelhouse, environment_lock=sandbox.environment_lock,
                    ),
                )

    jobs = JobRepository(database, outbound_scope=current_scope, host_resources=lambda: host_resources(database.parent))
    return Worker(jobs, tasks, EventRepository(database), workflow_for_job, interactive_budgets=True)
