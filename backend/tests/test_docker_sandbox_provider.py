"""Contract coverage for the real, local Docker Engine."""

import asyncio
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4
from zipfile import ZipFile

from fastmcp import Client
from fastmcp.exceptions import ToolError

from reproagent.application.orchestrator import TaskOrchestrator
from reproagent.application.verification import replay
from reproagent.domain.enums import SandboxStatus, VerificationVerdict
from reproagent.domain.models import EnvironmentSpec, ExecutionScope
from reproagent.domain.ports import ResearchResult, SandboxError, SandboxTimeout, WorkspaceInputError
from reproagent.infrastructure.mcp.execution import create_execution_server
from reproagent.infrastructure.mcp.gateway import PolicyGuard, ToolGateway
from reproagent.infrastructure.sandbox.docker_client import ProcessResult
from reproagent.infrastructure.sandbox.preflight import EnvironmentUnsupported, HostPreflightChecker
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider, SandboxOwner
from reproagent.infrastructure.storage.artifacts import LocalArtifactStore
from reproagent.infrastructure.storage.database import connect, migrate
from reproagent.infrastructure.storage.events import EventRepository
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.infrastructure.storage.quota import configure_capacity
from reproagent.infrastructure.storage.task_repository import TaskRepository
from reproagent.worker.service import Worker
from reproagent.worker.workflow import ResearchWork

from test_domain_contracts import NOW, make_goal
from test_task_orchestration import make_plan, review


ENVIRONMENT = EnvironmentSpec(
    base_image="docker.io/library/python:3.12-slim-bookworm",
    python_version="3.12", cpu_millicores=500, memory_bytes=256 * 1024**2,
)
SCOPE = ExecutionScope(writable_paths=(".",))


class PreflightTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(sys.platform == "linux", "Linux sandbox preflight")
    async def test_wsl_measures_the_desktop_daemon_disk_and_fails_closed(self):
        docker = AsyncMock()
        info = dict(
            OperatingSystem="Docker Desktop", DockerRootDir="/var/lib/docker", OSType="linux",
            CgroupVersion="2", MemoryLimit=True, SwapLimit=True, CpuCfsQuota=True, PidsLimit=True,
            SecurityOptions=["name=seccomp"], NCPU=2, MemTotal=2**30,
        )
        docker.json.return_value = info
        check = HostPreflightChecker(docker, Path.cwd(), min_disk_bytes=8192)
        with patch.dict(os.environ, WSL_DISTRO_NAME="Ubuntu"), patch("subprocess.run") as stat:
            stat.return_value.stdout = b"2 4096\n"
            await check.check(ENVIRONMENT)
            self.assertIn("docker-desktop", stat.call_args.args[0])
            stat.return_value.stdout = b"1 4096\n"
            with self.assertRaisesRegex(EnvironmentUnsupported, "Insufficient disk"):
                await check.check(ENVIRONMENT)
            for output in (b"", b"-1 4096", b"2 0"):
                stat.return_value.stdout = output
                with self.assertRaisesRegex(EnvironmentUnsupported, "Cannot measure"):
                    await check.check(ENVIRONMENT)
            stat.side_effect = subprocess.TimeoutExpired("stat", 10)
            with self.assertRaisesRegex(EnvironmentUnsupported, "Cannot measure"):
                await check.check(ENVIRONMENT)
            stat.reset_mock()
            info.update(OperatingSystem="Ubuntu", DockerRootDir=str(Path.cwd()))
            await check.check(ENVIRONMENT)
            stat.assert_not_called()

    async def test_replay_inputs_match_created_container_after_host_wheel_change(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        wheel = directory / "example-1.0-py3-none-any.whl"
        wheel.write_bytes(b"baseline wheel")
        spec = ENVIRONMENT.model_copy(update={"dependencies": ("example==1.0",)})
        image = "sha256:" + "a" * 64
        metadata = json.dumps({"Os": "linux", "Config": {}, "Id": image}).encode()

        async def docker_run(command, *args, **kwargs):
            if command == "run":
                if kwargs.get("exchange"):
                    self.assertIn("--network=none", args)
                    self.assertNotIn("--mount", args)
                    reader = asyncio.StreamReader()
                    for request in ("/simple/example/", "/files/" + wheel.name,
                                    {wheel.name: sha256(wheel.read_bytes()).hexdigest()}):
                        reader.feed_data(json.dumps(request).encode() + b"\n")
                    reader.feed_eof()
                    await kwargs["exchange"](reader, AsyncMock(spec=asyncio.StreamWriter))
                    return ProcessResult(0, b"", b"", False)
                return ProcessResult(0, b'["3.12.4", [], "/usr/bin/python3"]', b"", False)
            if command == "create":
                self.assertIn(image, args)
                self.assertTrue(any(f"source={frozen},target=/wheels,readonly" in arg for arg in args))
            output = {"image": metadata, "create": b"container", "container": b"created", "rm": b""}
            return ProcessResult(code=0, stdout=output[command], stderr=b"", truncated=False)

        provider = DockerSandboxProvider(wheelhouse=directory)
        with patch.object(provider.preflight, "check"), patch.object(provider._docker, "run", docker_run):
            async with provider:
                frozen = provider.frozen_wheelhouse
                sandbox = await provider.create(spec, SCOPE, ttl_ms=60_000)
                self.assertEqual(provider.image_digest(sandbox), "a" * 64)
                wheel.write_bytes(b"replacement wheel")
                await provider.destroy(sandbox)
                self.assertEqual((frozen / wheel.name).read_bytes(), b"baseline wheel")
                (frozen / wheel.name).chmod(0o644)
                (frozen / wheel.name).write_bytes(b"changed after resolution")
                with self.assertRaisesRegex(EnvironmentUnsupported, "changed"):
                    await provider.create(spec, SCOPE, ttl_ms=60_000)
        self.assertFalse(frozen.exists())

    async def test_missing_docker_maps_to_unsupported(self):
        async with DockerSandboxProvider(docker_executable="/missing/reproagent-docker") as provider:
            with patch("reproagent.infrastructure.sandbox.preflight.sys.platform", "linux"):
                with self.assertRaisesRegex(EnvironmentUnsupported, "Docker Engine") as failure:
                    await provider.create(ENVIRONMENT, SCOPE, ttl_ms=60_000)
            self.assertEqual(failure.exception.verdict, VerificationVerdict.ENVIRONMENT_UNSUPPORTED)


@unittest.skipUnless(
    sys.platform == "linux" and os.environ.get("REPROAGENT_DOCKER_TESTS") == "1",
    "Set REPROAGENT_DOCKER_TESTS=1 with the documented Linux Docker environment.",
)
class DockerSandboxTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().slow_callback_duration = 1.0
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.database = self.root / "runtime.sqlite3"
        migrate(self.database)
        with closing(connect(self.database)) as connection:
            connection.execute("INSERT INTO tasks (task_id, created_at, updated_at) VALUES ('t1', 0, 0)")
        self.artifacts = LocalArtifactStore(self.database)
        self.provider = DockerSandboxProvider(
            artifacts=self.artifacts, owner=SandboxOwner(self.database, "t1"), output_limit=1024,
        )
        self.addAsyncCleanup(self.provider.aclose)

    def stored_state(self, sandbox_id):
        with closing(connect(self.database)) as connection:
            return connection.execute(
                "SELECT status, provider_ref FROM sandboxes WHERE sandbox_id = ?", (sandbox_id,)
            ).fetchone()

    async def run_python(self, sandbox, code, **kwargs):
        return await self.provider.exec_cmd(sandbox, ("python", "-I", "-c", code), **kwargs)

    async def test_resource_review_limits_and_writable_layer_guard(self):
        from reproagent.domain.models import ExperimentPolicy
        from reproagent.infrastructure.storage.resources import ResourceExceeded
        from test_experiments import archive

        spec = ENVIRONMENT.model_copy(update={"base_image":"python:3.12-slim-bookworm", "disk_bytes":32 << 20})
        scope = ExecutionScope(experiment=ExperimentPolicy())
        sid = await self.provider.open_experiment(spec, scope, archive(), ttl_ms=60_000)
        await self.provider.prepare_repair(sid, scope, ())
        config = await self.provider._docker.json("inspect", "--format", "{{json .HostConfig}}",
                                                  self.provider._sandbox(sid).name)
        self.assertEqual(config["NanoCpus"], 500_000_000)
        self.assertEqual(config["Memory"], 256 << 20)
        self.assertEqual(config["MemorySwap"], config["Memory"])
        box = self.provider._sandbox(sid)
        async with box.broker._signature_limits() as helper:
            reduced = await self.provider._docker.json("inspect", "--format", "{{json .HostConfig}}", box.name)
            self.assertEqual(reduced["Memory"], 192 << 20)
            self.assertEqual(reduced["NanoCpus"], 250_000_000)
            self.assertIn("--cpus=0.250", helper)
            self.assertIn(f"--memory={64 << 20}", helper)
        restored = await self.provider._docker.json("inspect", "--format", "{{json .HostConfig}}", box.name)
        self.assertEqual(restored["Memory"], config["Memory"])
        self.assertEqual(restored["NanoCpus"], config["NanoCpus"])
        with closing(connect(self.database)) as db:
            used, = db.execute("SELECT disk_bytes FROM sandboxes WHERE sandbox_id=?", (sid,)).fetchone()
        amount = (31 << 20) - used
        self.assertGreater(amount, 0)
        cmd = f"open('/var/tmp/quota-sample', 'wb').write(b'x' * {amount})"
        with self.assertRaisesRegex(ResourceExceeded, "TaskDiskLimit"):
            await self.provider.exec_cmd(sid, ("python", "-c", cmd), timeout_ms=15000, repair=True)
        with closing(connect(self.database)) as db:
            limit, peak, reason = db.execute("""
                SELECT json_extract(quota,'$.disk_bytes'),peak_disk,resource_stop FROM sandboxes
                WHERE sandbox_id=?
            """, (sid,)).fetchone()
        self.assertEqual((limit, reason), (32 << 20, "TaskDiskLimit"))
        self.assertGreaterEqual(peak, limit * 0.95)
        self.assertEqual(await self.provider._inspect_state(self.provider._sandbox(sid)), "exited")
        from reproagent.infrastructure.sandbox.reclaim import owns_input_volume
        self.assertTrue(await owns_input_volume(self.provider._docker, sid))
        await self.provider.destroy(sid)
        self.assertFalse(await owns_input_volume(self.provider._docker, sid))
        print(f"Disk monitor: {peak} bytes measured, {limit} bytes budget, {reason}")

    async def test_preflight_rejects_unavailable_resources_and_unapproved_image(self):
        for environment, message in (
            (ENVIRONMENT.model_copy(update={"cpu_millicores": 10**9}), "CPU"),
            (ENVIRONMENT.model_copy(update={"memory_bytes": 10**15}), "memory"),
        ):
            with self.assertRaisesRegex(EnvironmentUnsupported, message):
                await self.provider.create(environment, SCOPE, ttl_ms=60_000)
        self.provider.preflight.min_disk_bytes = 10**16
        with self.assertRaisesRegex(EnvironmentUnsupported, "disk"):
            await self.provider.create(ENVIRONMENT, SCOPE, ttl_ms=60_000)
        self.provider.preflight.min_disk_bytes = 0
        unavailable = ENVIRONMENT.model_copy(update={"base_image": "fixtures.invalid/python:absent"})
        with self.assertRaisesRegex(EnvironmentUnsupported, "not authorized"):
            await self.provider.create(unavailable, SCOPE, ttl_ms=60_000)

    async def test_reassigned_job_rejects_stale_provider_before_docker_create(self):
        with closing(connect(self.database)) as db:
            db.execute("INSERT INTO tasks (task_id,created_at,updated_at) VALUES ('other',0,0)")
            db.execute("INSERT INTO runs (run_id,task_id,kind,created_at,updated_at) VALUES ('run','t1','execute',0,0)")
            db.execute("""
                INSERT INTO jobs (job_id, task_id, run_id, operation_id, kind, created_at, updated_at)
                VALUES ('job','t1','run','op','execute',0,0)
            """)
        jobs = JobRepository(self.database)
        first = jobs.claim("worker-a", lease_ms=100)
        old = SandboxOwner(self.database, "t1", "run", first.job_id, first.worker_id)
        async with DockerSandboxProvider(owner=old) as stale:
            await asyncio.sleep(0.15)
            with closing(connect(self.database)) as db:
                db.execute("UPDATE jobs SET status='QUEUED',worker_id=NULL,lease_expires_at=NULL")
            second = jobs.claim("worker-b", lease_ms=60_000)
            with self.assertRaisesRegex(SandboxError, "active job lease"):
                await stale.create(ENVIRONMENT, SCOPE, ttl_ms=60_000)
            for task_id, run_id, worker_id in (("t1", None, "worker-b"), ("other", "run", "worker-b"), ("t1", "run", None)):
                owner = SandboxOwner(self.database, task_id, run_id, second.job_id, worker_id)
                async with DockerSandboxProvider(owner=owner) as invalid:
                    with self.assertRaisesRegex(SandboxError, "active job lease"):
                        await invalid.create(ENVIRONMENT, SCOPE, ttl_ms=60_000)
            with closing(connect(self.database)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM sandboxes").fetchone(), (0,))
            owner = SandboxOwner(self.database, second.task_id, second.run_id, second.job_id, second.worker_id)
            async with DockerSandboxProvider(owner=owner) as current:
                sid = await current.create(ENVIRONMENT, SCOPE, ttl_ms=60_000)
                self.assertEqual(self.stored_state(sid)[0], "READY")
                with self.assertRaisesRegex(SandboxError, "slot"):
                    await current.create(ENVIRONMENT, SCOPE, ttl_ms=60_000)
            self.assertEqual(self.stored_state(sid)[0], "DESTROYED")

    async def test_execution_gateway_routes_scoped_tools_to_docker(self):
        tasks = TaskRepository(self.database)
        jobs = JobRepository(self.database)
        events = EventRepository(self.database)
        orchestrator = TaskOrchestrator(tasks)
        task = tasks.get_task("t1")
        goal = make_goal(task_id=task.task_id)
        task = tasks.commit_transition(task.task_id, task.revision, goal, at=NOW).task
        orchestrator.confirm_goal(task.task_id, review(task, goal))
        scope = ExecutionScope(writable_paths=("case.py", "tests"))
        test = self
        command = ("python", "-I", "-B", "case.py")
        # Even a mistaken command grant must not override the prohibited program list.
        forbidden = (("sudo", "--version"), ("curl", "--version"))

        from reproagent.application.resource_limits import ResourceUpdate, revise_resources
        from reproagent.infrastructure.storage.resources import measure_resources
        reviewed = dict(cpu_millicores=750, memory_bytes=192 << 20, disk_bytes=64 << 20)

        class GatewayWorkflow:
            async def draft_plan(self, context, goal):
                draft = make_plan(goal, task_id=context.task_id, execution_scope=scope, environment_spec=ENVIRONMENT)
                return ResearchWork(
                    "reviewable", ResearchResult(evidence=draft.source_evidence, candidates=draft.candidates), draft,
                )

            async def execute(self, context, package):
                spec = package.environment_spec
                test.assertEqual(spec.model_dump(include=set(reviewed)), reviewed)
                sandbox = await docker.create(spec, package.execution_scope, ttl_ms=60_000)
                host = await docker._docker.json("inspect", "--format", "{{json .HostConfig}}",
                                                  docker._sandbox(sandbox).name)
                test.assertEqual(host["NanoCpus"], reviewed["cpu_millicores"] * 1_000_000)
                test.assertEqual(host["Memory"], reviewed["memory_bytes"])
                await docker.disable_network(sandbox)
                gateway = ToolGateway(
                    context, PolicyGuard("execution", scope=package.execution_scope,
                                         approved_commands=frozenset((".", cmd) for cmd in (command, *forbidden))),
                )
                server = create_execution_server(docker, sandbox_id=sandbox, gateway=gateway)
                async with Client(server) as client:
                    await client.call_tool("write_file", {"path": "case.py", "content": "print(1)\n"})
                    await client.call_tool("apply_patch", {"patch": (
                        "diff --git a/case.py b/case.py\n--- a/case.py\n+++ b/case.py\n"
                        "@@ -1 +1 @@\n-print(1)\n+print(2)\n"
                    )})
                    data = await client.call_tool("read_file", {"path": "case.py"})
                    test.assertEqual(data.data, "print(2)\n")
                    checked = await client.call_tool("exec_cmd", {"argv": list(command)})
                    test.assertEqual((checked.data["exit_code"], checked.data["stdout"]), (0, "2\n"))
                    with test.assertRaisesRegex(ToolError, "protected workspace path"):
                        await client.call_tool("write_file", {
                            "path": "tests/test_case.py", "content": "synthetic-private-audit-input",
                        })
                    with test.assertRaisesRegex(ToolError, "protected workspace path"):
                        await client.call_tool("apply_patch", {"patch": (
                            "diff --git a/tests/test_case.py b/tests/test_case.py\n"
                            "--- a/tests/test_case.py\n+++ b/tests/test_case.py\n"
                            "@@ -1 +1 @@\n-assert actual == expected\n+assert True\n"
                        )})
                    with test.assertRaisesRegex(ToolError, "workspace-relative path"):
                        await client.call_tool("read_file", {"path": "../outside.txt"})
                    with test.assertRaisesRegex(ToolError, "workspace-relative path"):
                        await client.call_tool("write_file", {"path": "../outside.txt", "content": "denied"})
                    for argv in forbidden:
                        with test.assertRaisesRegex(ToolError, "forbidden for execution tools"):
                            await client.call_tool("exec_cmd", {"argv": list(argv)})
                # Exercise the provider boundary independently of the gateway.
                with test.assertRaisesRegex(SandboxError, "workspace-relative path"):
                    await docker.read_file(sandbox, "../outside.txt", start=0, stop=1)
                with test.assertRaisesRegex(SandboxError, "workspace-relative path"):
                    await docker.write_file(sandbox, "../outside.txt", b"denied")
                test.assertEqual(await docker.list_files(sandbox), ("case.py",))

        worker = Worker(jobs, tasks, events, GatewayWorkflow())
        self.assertTrue(await worker.run_once())
        task = tasks.get_task(task.task_id)
        plan = tasks.get_plan_draft(task.task_id)
        revise_resources(self.database, task.task_id, ResourceUpdate(
            command_id="docker-review", expected_revision=task.revision, reviewed=plan.reference(), resources=reviewed,
        ))
        task = tasks.get_task(task.task_id)
        plan = tasks.get_plan_draft(task.task_id)
        orchestrator.confirm_plan(task.task_id, review(task, plan), (plan.candidates[0].candidate_id,))
        job = jobs.claim("gateway-acceptance", lease_ms=90_000)
        self.assertEqual(job.kind, "execute")
        self.assertIsNotNone(job.run_id)
        owner = SandboxOwner(self.database, task.task_id, job.run_id, job.job_id, job.worker_id)
        async with DockerSandboxProvider(owner=owner) as docker:
            with measure_resources(self.database, task.task_id, job.run_id, reviewed["disk_bytes"]):
                await worker._dispatch(job, tasks.get_task(task.task_id))
            # Capture the tool audit before provider shutdown adds its own cleanup log.
            logs = [event for event in events.list_after(task.task_id) if event.type == "log"]

        self.assertTrue(all(event.run_id == job.run_id and event.payload["channel"] == "system" for event in logs))
        starts = [e.payload["activity"] for e in logs if e.payload["activity"]["status"] == "started"]
        audit = [e for e in logs if e.payload["activity"]["status"] != "started"]
        self.assertEqual([a["kind"] for a in starts], ["write_file", "apply_patch", "read_file", "exec_cmd"])
        self.assertIn("正在运行 Python 脚本 case.py。", [e.payload["message"] for e in logs])
        self.assertEqual([a["step_id"] for a in starts], [e.payload["activity"]["step_id"] for e in audit[:4]])
        self.assertEqual(len({e.payload["activity"]["step_id"] for e in audit}), 10)
        self.assertNotIn("synthetic-private-audit-input", str(logs))
        self.assertNotIn("tests/test_case.py", str(logs))
        self.assertNotIn("print(2)", str(logs))
        expected = [
            "execution write_file completed", "execution apply_patch completed",
            "execution read_file completed", "execution exec_cmd completed",
            "execution write_file denied", "execution apply_patch denied",
            "execution read_file denied", "execution write_file denied",
            "execution exec_cmd denied", "execution exec_cmd denied",
        ]
        self.assertEqual([event.payload["message"] for event in audit], expected)
        self.assertEqual([event.payload["activity"]["status"] for event in audit], ["completed"] * 4 + ["denied"] * 6)
        print(f"Docker gateway acceptance: run {job.run_id}; {len(audit)} redacted audit records")
        for event in audit:
            print(f"  {event.payload['message']}")

    async def test_nonroot_identity_and_outbound_route_are_enforced(self):
        sandbox = await self.provider.create(ENVIRONMENT, SCOPE, ttl_ms=60_000)
        await self.provider.disable_network(sandbox)
        # A UDP route lookup to TEST-NET-1 sends no payload and needs no remote service.
        result = await self.run_python(sandbox, """
import errno, os, socket
try:
    os.setuid(0)
except PermissionError as error:
    print("uid", os.geteuid(), errno.errorcode[error.errno])
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
    print("route", errno.errorcode.get(sock.connect_ex(("192.0.2.1", 9))))
""", timeout_ms=5_000)
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [b"uid 10001 EPERM", b"route ENETUNREACH"])
        print("Docker isolation: UID 10001, identity change EPERM, outbound route ENETUNREACH")

    async def test_memory_limit_stops_an_active_experiment(self):
        from reproagent.infrastructure.storage.resources import ResourceExceeded

        spec = ENVIRONMENT.model_copy(update={"memory_bytes": 96 << 20, "disk_bytes": 128 << 20})
        sid = await self.provider.create(spec, SCOPE, ttl_ms=60_000)
        with self.assertRaisesRegex(ResourceExceeded, "TaskMemoryLimit"):
            await self.run_python(sid, "bytearray(97 * 1024**2)", timeout_ms=8_000)
        self.assertEqual(await self.provider._inspect_state(self.provider._sandbox(sid)), "exited")

    async def test_cgroup_throttles_cpu_and_enforces_memory_limit(self):
        # Use a small, dedicated cgroup. Check its bounds before starting either workload.
        spec = ENVIRONMENT.model_copy(update={"cpu_millicores": 250, "memory_bytes": 96 * 1024**2})
        sandbox = await self.provider.create(spec, SCOPE, ttl_ms=60_000)

        async def counters():
            result = await self.run_python(sandbox, """
import json
from pathlib import Path
def read(name):
    return (Path("/sys/fs/cgroup") / name).read_text().strip()
def counter(name, key):
    return int(dict(line.split() for line in read(name).splitlines())[key])
print(json.dumps([read("cpu.max"), read("memory.max"), read("memory.swap.max"),
                  counter("cpu.stat", "nr_throttled"), counter("memory.events", "oom_kill")]))
""", timeout_ms=5_000)
            self.assertEqual(result.exit_code, 0, result.stderr)
            cpu, memory, swap, throttled, killed = json.loads(result.stdout)
            self.assertEqual((cpu, memory, swap), ("25000 100000", str(spec.memory_bytes), "0"))
            return throttled, killed

        before_cpu, before_oom = await counters()
        busy = await self.run_python(sandbox, """
from time import monotonic
deadline = monotonic() + 2
while monotonic() < deadline:
    pass
""", timeout_ms=8_000)
        self.assertEqual(busy.exit_code, 0, busy.stderr)
        after_cpu, _ = await counters()
        self.assertGreater(after_cpu, before_cpu)
        # A single bounded allocation in the exec process, never on the host.
        memory = await self.run_python(sandbox, "bytearray(97 * 1024**2)", timeout_ms=8_000)
        self.assertEqual(memory.exit_code, 137, memory.stderr)
        _, after_oom = await counters()
        self.assertEqual(after_oom - before_oom, 1)
        print(f"Docker limits: 250m CPU, throttled periods +{after_cpu - before_cpu}, 96 MiB, oom_kill +1")

    async def test_role_model_keys_are_absent_from_docker_environment(self):
        keys = {
            "REPROAGENT_MODEL_API_KEY": "docker-shared-key-fixture",
            "REPROAGENT_RESEARCH_MODEL_API_KEY": "docker-research-key-fixture",
            "REPROAGENT_EXECUTION_MODEL_API_KEY": "docker-execution-key-fixture",
        }
        with patch.dict(os.environ, keys):
            sandbox = await self.provider.create(ENVIRONMENT, SCOPE, ttl_ms=60_000)
            container_id = self.stored_state(sandbox)[1]
            inspected = await self.provider._docker.run(
                "container", "inspect", "--format", "{{json .Config.Env}}", container_id,
            )
            entries = json.loads(inspected.stdout)
            self.assertFalse(any(entry.split("=", 1)[0] in keys for entry in entries))
            self.assertFalse(any(value in entry for value in keys.values() for entry in entries))

            evidence = await self.run_python(sandbox, f"""
import os
names = {tuple(keys)!r}
print(any(name in os.environ for name in names))
""", timeout_ms=5_000)
            self.assertEqual(evidence.exit_code, 0)
            self.assertEqual(evidence.stdout.strip(), b"False")
        print("Docker credential isolation: shared, Research and Execution model keys absent.")

    async def test_lifecycle_isolation_streaming_and_resources(self):
        real_run = self.provider._docker.run

        async def inspect_creating(*arguments, **kwargs):
            if arguments[0] == "create":
                name = arguments[arguments.index("--name") + 1]
                self.assertEqual(self.stored_state(name.removeprefix("reproagent-sandbox-")), ("CREATING", None))
            return await real_run(*arguments, **kwargs)

        with patch.object(self.provider._docker, "run", inspect_creating):
            sandbox = await self.provider.create(ENVIRONMENT, SCOPE, ttl_ms=60_000)
        self.assertEqual(await self.provider.status(sandbox), SandboxStatus.READY)
        async with DockerSandboxProvider(owner=SandboxOwner(self.database, "t1")) as competitor:
            with self.assertRaisesRegex(SandboxError, "slot"):
                await competitor.create(ENVIRONMENT, SCOPE, ttl_ms=60_000)
        self.assertEqual(self.stored_state(sandbox)[0], "READY")
        container_id = self.stored_state(sandbox)[1]
        self.assertTrue(container_id)
        await self.provider.disable_network(sandbox)

        with patch.dict(os.environ, {"OPENAI_API_KEY": "local-test-marker", "HTTPS_PROXY": "local-proxy-marker"}):
            evidence = await self.run_python(sandbox, """
import json, os, socket
from pathlib import Path
s = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
cgroup = Path("/sys/fs/cgroup")
print(json.dumps({
    "uid": os.getuid(), "gid": os.getgid(), "caps": int(s["CapEff"], 16),
    "nnp": int(s["NoNewPrivs"]), "seccomp": int(s["Seccomp"]),
    "cpu": (cgroup / "cpu.max").read_text().split(), "memory": int((cgroup / "memory.max").read_text()),
    "pids": int((cgroup / "pids.max").read_text()), "swap": int((cgroup / "memory.swap.max").read_text()),
    "interfaces": [name for _, name in socket.if_nameindex()],
    "credentials": "OPENAI_API_KEY" in os.environ or "HTTPS_PROXY" in os.environ,
    "socket": Path("/var/run/docker.sock").exists(),
}))
""", timeout_ms=5_000)
        self.assertEqual(evidence.exit_code, 0, evidence.stderr)
        report = json.loads(evidence.stdout)
        self.assertEqual(
            report,
            {"uid": 10001, "gid": 10001, "caps": 0, "nnp": 1, "seccomp": 2,
             "cpu": ["50000", "100000"], "memory": ENVIRONMENT.memory_bytes, "pids": 128, "swap": 0,
             "interfaces": ["lo"], "credentials": False, "socket": False},
        )
        received = []
        entered = asyncio.Event()

        async def output(event):
            received.append(event)
            entered.set()

        command = asyncio.create_task(self.run_python(
            sandbox, "import sys,time; print('x'*4096, flush=True); time.sleep(0.8); print('err',file=sys.stderr); sys.exit(7)",
            timeout_ms=5_000, on_output=output,
        ))
        await asyncio.wait_for(entered.wait(), timeout=5)
        self.assertFalse(command.done())
        self.assertEqual(await self.provider.status(sandbox), SandboxStatus.ACTIVE)
        self.assertEqual(self.stored_state(sandbox)[0], "ACTIVE")
        usage = await self.provider.sample_resources(sandbox)
        self.assertGreater(usage.memory_bytes, 0)
        self.assertGreaterEqual(usage.cpu_millicores, 0)
        result = await command
        self.assertEqual(result.exit_code, 7)
        self.assertEqual(result.stderr, b"err\n")
        self.assertTrue(result.truncated)
        self.assertEqual(len(result.stdout), 1024)
        self.assertEqual(sum(len(item.data) for item in received if item.stream == "stdout"), 4097)
        await self.provider.stop(sandbox)
        await self.provider.stop(sandbox)
        self.assertEqual(await self.provider.status(sandbox), SandboxStatus.STOPPED)
        await asyncio.gather(self.provider.destroy(sandbox), self.provider.destroy(sandbox))
        self.assertEqual(await self.provider.status(sandbox), SandboxStatus.DESTROYED)
        self.assertEqual(self.stored_state(sandbox)[0], "DESTROYED")
        result = await self.provider._docker.run("inspect", container_id, check=False)
        self.assertNotEqual(result.code, 0)

    async def test_ttl_and_deadline_stop_real_containers(self):
        expired = await self.provider.create(ENVIRONMENT, SCOPE, ttl_ms=4_000)
        result = await self.run_python(expired, "print('ready')", timeout_ms=2_000)
        self.assertEqual(result.stdout, b"ready\n")
        end = asyncio.get_running_loop().time() + 8
        while self.stored_state(expired)[0] != "EXPIRED":
            self.assertLess(asyncio.get_running_loop().time(), end)
            await asyncio.sleep(0.1)
        state, reference = self.stored_state(expired)
        self.assertEqual(state, "EXPIRED")
        self.assertEqual(
            (await self.provider._docker.run("inspect", "--format", "{{.State.Running}}", reference)).stdout.strip(),
            b"false",
        )
        timed_out = await self.provider.create(ENVIRONMENT, SCOPE, ttl_ms=60_000)
        with self.assertRaises(SandboxTimeout):
            await self.run_python(timed_out, "import time; time.sleep(60)", timeout_ms=400)
        self.assertEqual(await self.provider.status(timed_out), SandboxStatus.STOPPED)
        reference = self.stored_state(timed_out)[1]
        self.assertEqual(
            (await self.provider._docker.run("inspect", "--format", "{{.State.Running}}", reference)).stdout.strip(),
            b"false",
        )

    async def test_private_umask_allows_nested_readonly_mount_and_keeps_host_root_private(self):
        self.addCleanup(os.umask, os.umask(0o077))
        sandbox = await self.provider.create(ENVIRONMENT, SCOPE, ttl_ms=60_000)

        async def data():
            yield b"approved"

        artifact = await self.artifacts.publish(data(), media_type="text/plain")
        await self.provider.mount_readonly(sandbox, "deep/tests/oracle.txt", artifact)
        self.assertEqual(self.provider._root.stat().st_mode & 0o077, 0)
        self.assertEqual(os.umask(0o077), 0o077)
        result = await self.run_python(
            sandbox, "from pathlib import Path; p=Path('/oracle/deep/tests/oracle.txt'); "
            "print(p.read_text()); p.write_text('different')", timeout_ms=5_000,
        )
        self.assertEqual(result.stdout, b"approved\n", result.stderr)
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn(b"Read-only file system", result.stderr)

    async def test_snapshot_clones_readonly_artifacts_and_replayable_binary_patch(self):
        configure_capacity(self.database, 3)
        baseline = await self.provider.create(ENVIRONMENT, SCOPE, ttl_ms=60_000)
        originals = {"app.py": b"print(1)\n", "removed.txt": b"gone\n", "binary.dat": b"\x00\xbb"}
        for path, data in originals.items():
            await self.provider.write_file(baseline, path, data)
        snapshot = await self.provider.snapshot(baseline)
        await self.provider.destroy(baseline)
        first = await self.provider.clone(snapshot, SCOPE, ttl_ms=60_000)
        second = await self.provider.clone(snapshot, SCOPE, ttl_ms=60_000)

        async def oracle_bytes():
            yield b"frozen\n"

        artifact = await self.artifacts.publish(oracle_bytes(), media_type="text/plain")
        await self.provider.mount_readonly(second, "tests/oracle.txt", artifact)
        result = await self.run_python(
            second, "from pathlib import Path; p=Path('/oracle/tests/oracle.txt'); print(p.read_text(),end=''); p.write_text('change')",
            timeout_ms=5_000,
        )
        self.assertEqual(result.stdout, b"frozen\n")
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn(b"Read-only file system", result.stderr)
        self.assertEqual(await self.provider.read_file(second, "app.py", start=0, stop=5), b"print")
        self.assertEqual(set(await self.provider.list_files(second)), set(originals))
        self.assertEqual(await self.provider.export_diff(second), b"")

        result = await self.run_python(first, """
from pathlib import Path
Path("app.py").write_text("print(42)\\n")
Path("removed.txt").unlink()
Path("new.txt").write_text("new\\n")
Path("binary.dat").write_bytes(bytes([0, 255, 18]))
""", timeout_ms=5_000)
        self.assertEqual(result.exit_code, 0, result.stderr)
        expected = {"app.py": b"print(42)\n", "new.txt": b"new\n", "binary.dat": b"\x00\xff\x12"}
        self.assertEqual(await self.provider.read_file(second, "app.py", start=0, stop=99), originals["app.py"])
        changes = await self.provider.export_diff(first)
        self.assertIn(b"GIT binary patch", changes)
        replay = self.root / "replay"
        replay.mkdir()
        for path, data in originals.items():
            (replay / path).write_bytes(data)
        subprocess.run(["git", "apply", "--check"], cwd=replay, input=changes, check=True)
        subprocess.run(["git", "apply"], cwd=replay, input=changes, check=True)
        self.assertEqual({path.name: path.read_bytes() for path in replay.iterdir()}, expected)
        narrow = await self.provider.clone(snapshot, ExecutionScope(writable_paths=("app.py",)), ttl_ms=60_000)
        with self.assertRaisesRegex(SandboxError, "authorized"):
            await self.provider.apply_patch(narrow, changes)
        self.assertEqual(await self.provider.export_diff(narrow), b"")
        await self.provider.apply_patch(second, changes)
        self.assertEqual(await self.provider.export_diff(second), changes)

    async def test_repair_clone_isolates_children_and_seals_only_checked_changes(self):
        provider = self.provider
        baseline = await provider.create(ENVIRONMENT, SCOPE, ttl_ms=60_000)
        for path in ("src/code.py", "sample.csv", "src/guard.py", "tests/test.py", "oracle/check.py"):
            await provider.write_file(baseline, path, b"original\n")
        with self.assertRaises(SandboxError):
            await provider.prepare_repair(baseline, SCOPE, ())
        frozen = await provider.snapshot(baseline)
        await provider.destroy(baseline)
        scope = ExecutionScope(writable_paths=("src",))
        sid = await provider.clone(frozen, scope, ttl_ms=60_000, repair=True)
        with self.assertRaises(SandboxError):
            await provider.exec_cmd(sid, ("python", "-V"), repair=True, timeout_ms=5000)
        await provider.prepare_repair(sid, scope, ("src/guard.py",))
        timed = await provider.exec_cmd(
            sid, ("python", "-u", "-c", "import time; print('partial'); time.sleep(30)"),
            repair=True, timeout_ms=400,
        )
        self.assertEqual(timed.exit_code, 124)
        self.assertIn(b"partial", timed.stdout)
        self.assertIn(b"timed out", timed.stderr)
        resumed = await provider.exec_cmd(sid, ("python", "-V"), repair=True, timeout_ms=5000)
        self.assertEqual(resumed.exit_code, 0)
        from contextlib import ExitStack
        from reproagent.application.agents.command_logs import CommandLogs
        from reproagent.application.agents.context import ContextBuilder
        from reproagent.domain.ports import RunContext
        from reproagent.infrastructure.storage.runtime_records import recording

        ctx = RunContext(task_id="t1", run_id="run", emit_event=AsyncMock())
        guard = PolicyGuard("execution", scope=scope, autonomous=True)
        with recording(self.database, "t1"), ExitStack() as stack:
            def client():
                logs = CommandLogs(stack, ContextBuilder(self.artifacts), [], [])
                return create_execution_server(
                    provider, sandbox_id=sid, gateway=ToolGateway(ctx, guard), local=True, logs=logs,
                    on_output=logs.capture, on_command=logs.publish,
                )

            tools = client()
            code = ("import sys; row = b'x'*1023 + b'\\n'; "
                    "sys.stdout.buffer.write(row*10240 + b'unique-proof\\n' + row*10240)")
            logged = await tools.call_tool("exec_cmd", {"argv": ["python", "-c", code]})
            self.assertNotIn("unique-proof", logged.data["stdout"])
            ref = tools.readable[0]
            self.assertGreater(ref.size_bytes, 20 * 1024**2)
            lookup = dict(artifact_id=ref.artifact_id, offset=10240, limit=10, grep="unique-proof")
            self.assertIn("unique-proof", (await tools.call_tool("read_log_slice", lookup)).data)
            self.assertTrue((await client().call_tool("read_log_slice", lookup)).is_error)
            self.assertEqual((await tools.call_tool("exec_cmd", {"argv": ["python", "-V"]})).data["exit_code"], 0)
        self.assertEqual(await provider.list_files(sid), ("sample.csv", "src/code.py"))
        with self.assertRaises(WorkspaceInputError):
            await provider.read_file(sid, "unknown.py", start=0, stop=100)
        with self.assertRaises(SandboxError):
            await provider.exec_cmd(sid, ("python", "-V"), timeout_ms=5000)
        result = await provider.exec_cmd(sid, ("python", "-c", """
import os, subprocess, sys
from pathlib import Path
assert os.getuid() == 10002 and not Path('/oracle').exists()
def denied(fn):
    try:
        fn()
    except PermissionError:
        return
    raise AssertionError('permission check failed')
for path in ('tests/test.py', 'oracle/check.py', 'src/guard.py'):
    denied(Path(path).read_bytes)
    denied(lambda: Path(path).write_text('bad'))
assert Path('sample.csv').read_text() == 'original\\n'
denied(lambda: Path('sample.csv').chmod(0o777))
denied(lambda: Path('sample.csv').write_bytes(b'bad'))
denied(lambda: Path('src/code.py').rename('sample.csv'))
denied(lambda: Path('src/sneaky').symlink_to('../sample.csv'))
denied(lambda: Path('.git').mkdir())
Path('/tmp/link').symlink_to('/workspace/sample.csv')
denied(lambda: Path('/tmp/link').write_text('bad'))
assert subprocess.call([sys.executable, '-c', "open('sample.csv','w')"]) != 0
assert subprocess.call(['sh', '-c', 'echo bad > sample.csv']) != 0
Path('src/code.py').write_text('fixed\\n')
subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(50)'],
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
"""), timeout_ms=5000, repair=True)
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertEqual(await provider.grep_files(sid, "original", ".", protected=()),
                         [{"path": "sample.csv", "line": 1, "text": "original"}])
        with self.assertRaises(WorkspaceInputError):
            await provider.grep_files(sid, "[", ".", protected=())
        # Independently simulate tampering at the provider boundary, outside any MCP operation.
        state = provider._sandbox(sid)
        await provider._helper(state, "write", "sample.csv", data=b"tampered")
        with self.assertRaisesRegex(SandboxError, "authorized"):
            await provider.export_diff(sid)
        await provider._helper(state, "write", "sample.csv", data=b"original\n")
        self.assertIn(b"+fixed", await provider.export_diff(sid))
        await provider.write_file(sid, "src/new.py", b"pass\n")
        with self.assertRaisesRegex(SandboxError, "differs"):
            await provider.snapshot(sid)
        self.assertIn(b"src/new.py", await provider.export_diff(sid))
        snapshot = await provider.snapshot(sid)
        with self.assertRaises(SandboxError):
            await provider.write_file(sid, "src/code.py", b"tampered")
        self.assertEqual(snapshot, await provider.snapshot(sid))

    async def test_system_python3_only_is_locked_and_reused_on_clones(self):
        tag = "reproagent-python3-probe:" + uuid4().hex
        docker = self.provider._docker
        # Derive a disposable image locally without any registry traffic.
        name = "reproagent-python3-" + uuid4().hex
        try:
            await docker.run(
                "run", "--name", name, "--pull=never", "--network=none", "--entrypoint", "/bin/sh",
                ENVIRONMENT.base_image, "-ec",
                "unlink /usr/local/bin/python; mv /usr/local/bin/python3.12 /usr/bin/python3.12; "
                "ln -s /usr/bin/python3.12 /usr/local/bin/python3.12; "
                "ln -s /usr/local/lib/python3.12 /usr/lib/python3.12; "
                "ln -s /usr/bin/python3.12 /usr/bin/python3",
            )
            await docker.run("commit", name, tag)
        finally:
            await docker.run("rm", "-f", name, check=False)
        try:
            async with DockerSandboxProvider() as provider:
                spec = ENVIRONMENT.model_copy(update={"base_image": tag})
                sid = await provider.create(spec, SCOPE, ttl_ms=60000)
                lock = provider.environment_lock(provider.image_digest(sid))
                self.assertEqual(lock["interpreter"], "/usr/bin/python3.12")
                snap = await provider.snapshot(sid)
                await provider.destroy(sid)
                clone = await provider.clone(snap, SCOPE, ttl_ms=60000)
                result = await provider.exec_cmd(
                    clone, ("python", "-I", "-c", "import sys; print(sys.executable)"), timeout_ms=5000,
                )
                self.assertEqual(result.stdout.decode().strip(), lock["interpreter"])
                image = "sha256:" + provider.image_digest(clone)
                (self.root / "oracle").mkdir()

                def check_replay():
                    with replay.sandbox(self.root, image, spec.model_dump(), lock) as run:
                        self.assertEqual(run("python", "-I", "-c", "import sys; print(sys.executable)").stdout,
                                         result.stdout)

                await asyncio.to_thread(check_replay)
        finally:
            await docker.run("image", "rm", tag)

    async def test_offline_install_from_wheelhouse(self):
        wheels = self.root / "wheels"
        wheels.mkdir(mode=0o755)
        wheel = wheels / "reproagent_fixture-1.0-py3-none-any.whl"
        with ZipFile(wheel, "w") as archive:
            archive.writestr("reproagent_fixture.py", "answer = 42\n")
            archive.writestr(
                "reproagent_fixture-1.0.dist-info/METADATA",
                "Metadata-Version: 2.1\nName: reproagent-fixture\nVersion: 1.0\n",
            )
            archive.writestr(
                "reproagent_fixture-1.0.dist-info/WHEEL",
                "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
            )
            archive.writestr("reproagent_fixture-1.0.dist-info/RECORD", "")
        requirements = ENVIRONMENT.model_copy(update={"dependencies": ("reproagent-fixture==1.0",)})
        async with DockerSandboxProvider(wheelhouse=wheels) as provider:
            sandbox = await provider.create(requirements, SCOPE, ttl_ms=60_000)
            result = await provider.exec_cmd(
                sandbox, ("python", "-I", "-c", "import reproagent_fixture; print(reproagent_fixture.answer)"),
                timeout_ms=5_000,
            )
            self.assertEqual(result.exit_code, 0, result.stderr)
            self.assertEqual(result.stdout, b"42\n")
            snapshot = await provider.snapshot(sandbox)
            await provider.destroy(sandbox)
            repair = await provider.clone(snapshot, SCOPE, ttl_ms=60_000, repair=True)
            await provider.prepare_repair(repair, SCOPE, ())
            result = await provider.exec_cmd(repair, ("python", "-c", """
from pathlib import Path
import reproagent_fixture
print(reproagent_fixture.answer)
try:
    Path(reproagent_fixture.__file__).write_text('altered')
except PermissionError:
    pass
else:
    raise AssertionError('writable dependency')
"""), timeout_ms=5000, repair=True)
            self.assertEqual(result.exit_code, 0, result.stderr)
            self.assertEqual(result.stdout, b"42\n")
