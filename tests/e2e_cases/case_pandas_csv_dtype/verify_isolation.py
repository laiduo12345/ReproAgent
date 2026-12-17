"""Exercise two queued runs in opposite orders with real Docker and deterministic proposals."""

import argparse
import asyncio
from contextlib import asynccontextmanager, closing
from hashlib import sha256
from io import BytesIO
import json
import logging
from pathlib import Path
from time import monotonic, sleep
from zipfile import ZipFile

from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.application.agents.execution import ExecutionAgent
from reproagent.application.verification import IndependentVerifier, ReportBuilder, ReproductionPackager
from reproagent.application.verification.evidence import publish_command
from reproagent.domain.models import CandidateSolution, OracleSpec
from reproagent.domain.ports import ResearchResult
from reproagent.infrastructure.agent.adapters import AgentTurn
from reproagent.infrastructure.sandbox.preflight import host_resources
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider, SandboxOwner
from reproagent.infrastructure.storage import EventRepository, LocalArtifactStore, connect
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository
from reproagent.worker.service import Worker
from reproagent.worker.workflow import Workflow

from verify_with_docker import CASE, approved_package


VERDICTS = {"reference": "VERIFIED_CONDITIONAL", "float": "REPRODUCED_UNRESOLVED"}
PROBE = """
from importlib.util import find_spec
from pathlib import Path
import site, sys
quota, period = map(int, Path("/sys/fs/cgroup/cpu.max").read_text().split())
assert quota == period
assert int(Path("/sys/fs/cgroup/memory.max").read_text()) == 384 * 1024**2
assert find_spec('attempt_marker') is None
target = Path(site.getsitepackages()[0]) / 'attempt_marker.py'
target.write_text('candidate = ' + repr(sys.argv[1]))
import attempt_marker
print(attempt_marker.candidate)
"""


class Proposals:
    def __init__(self, package):
        self.package = package

    async def research(self, context, goal):
        oracle = self.package.verification_oracle
        return ResearchResult(
            evidence=(), candidates=(*self.package.candidates, CandidateSolution(
                candidate_id="float", title="Read id as Float64", steps=("Set nullable Float64.",),
                derivation="Negative control for the frozen dtype assertion.",
            )), environment_spec=self.package.environment_spec,
            reproduction_steps=self.package.reproduction_steps, proposed_scope=self.package.execution_scope,
            oracle_draft=OracleSpec.model_validate(oracle.model_dump(include=set(OracleSpec.model_fields))),
        )

    async def run(self, prompt):
        inputs = json.loads(prompt.split("\n", 1)[1])
        patch = "diff --git a/reproduce.py b/reproduce.py\n" + (CASE / "reference.patch").read_text()
        if inputs["approved_candidate"]["candidate_id"] == "float":
            patch = patch.replace('"Int64"', '"Float64"')
        return AgentTurn(json.dumps({"patch": patch}))


class CheckedExecution:
    def __init__(self, proposals, sandbox, store):
        self.agent = ExecutionAgent(proposals, sandbox, store)
        self.sandbox = sandbox
        self.store = store

    async def run_attempt(self, context, package, attempt):
        sid = attempt.sandbox_id
        assert await self.sandbox.export_diff(sid) == b""
        assert await self.sandbox.read_file(sid, "reproduce.py", start=0, stop=8192) == (CASE / "reproduce.py").read_bytes()
        command = ("python", "-I", "-B", "-c", PROBE, attempt.candidate_id)
        check = await self.sandbox.exec_cmd(sid, command, timeout_ms=10_000)
        assert check.exit_code == 0 and check.stdout.decode().strip() == attempt.candidate_id, check
        log = await publish_command(self.store, "isolation.probe", command, check)
        return await self.agent.run_attempt(context, package, attempt.model_copy(update={"artifacts": (log,)}))


def get(client, url):
    response = client.get(url)
    response.raise_for_status()
    return response


def queue_research(client, package):
    task = client.post("/api/tasks", json={
        "prompt": f"目标：保留整数\n实际：{package.observed_behavior}\n预期：{package.expected_behavior}",
    }).json()
    path = f"/api/tasks/{task['id']}"
    deadline = monotonic() + 10
    while task.get("clarification_id"):
        if monotonic() >= deadline:
            raise TimeoutError("Initial clarification did not finish")
        sleep(0.01)
        task = get(client, path).json()
    goal = get(client, path + "/goal").json()
    client.post(path + "/goal/confirm", json={
        "reviewed": {"object_id": goal["goal_id"], "version": goal["version"], "content_hash": goal["content_hash"]},
        "expected_revision": task["revision"],
    }).raise_for_status()
    return path


def queue_execution(client, path, order):
    plan = get(client, path + "/plan").json()
    response = client.post(path + "/plan/confirm", json={
        "reviewed": plan["reference"], "expected_revision": get(client, path).json()["revision"],
        "selected_candidate_ids": order,
    })
    response.raise_for_status()
    return response.json()["task"]["latest_run_id"]


def check_report(client, path, run_id, order, other):
    run = f"{path}/runs/{run_id}"
    summary = get(client, run + "/report").json()
    package = get(client, run + "/reproduction-package").content
    assert sha256(package).hexdigest() == summary["reproduction_package"]["sha256"]
    assert client.get(f"{other}/runs/{run_id}/reproduction-package").status_code == 404

    def download(ref):
        suffix = "/artifacts/" + ref["artifact_id"]
        data = get(client, path + suffix).content
        assert client.get(other + suffix).status_code == 404
        assert sha256(data).hexdigest() == ref["sha256"] and len(data) == ref["size_bytes"]
        return data

    raw = download(summary["report"])
    report = json.loads(raw)
    attempts = report["attempts"]
    assert [a["candidate_id"] for a in attempts] == list(order)
    assert len({a["sandbox_id"] for a in attempts}) == len({a["attempt_id"] for a in attempts}) == 2
    assert len({a["patch"]["sha256"] for a in attempts}) == 2
    results = {v["attempt_id"]: v for v in report["verifications"]}
    assert len(results) == 2
    signatures = {}
    with ZipFile(BytesIO(package)) as archive:
        assert archive.read("report.json") == raw
        manifest = json.loads(archive.read("run-manifest.json"))
        assert manifest["report_sha256"] == summary["report"]["sha256"]
        for attempt in attempts:
            candidate = attempt["candidate_id"]
            result = results[attempt["attempt_id"]]
            assert result["baseline_id"] == attempt["baseline_id"] == report["baseline"]["baseline_id"]
            assert result["verdict"] == VERDICTS[candidate], result
            logs = attempt["artifacts"]
            evidence = result["fix_verification"]["artifacts"]
            assert logs and evidence
            for ref in [attempt["patch"], *logs, *evidence]:
                assert archive.read("artifacts/" + ref["sha256"]) == download(ref)
            assert json.loads(download(logs[0]))["stdout"].strip() == candidate
            patch = download(attempt["patch"])
            assert (b'"Int64"' if candidate == "reference" else b'"Float64"') in patch
            if candidate == "reference":
                assert summary["verification"] == result
                assert result["verification_id"] == report["primary_verification_id"]
                assert archive.read("changes.patch") == patch
                assert manifest["patch"]["sha256"] == attempt["patch"]["sha256"]
            signatures[candidate] = {
                "verdict": result["verdict"], "patch_sha256": attempt["patch"]["sha256"],
                "diff": [line for line in patch.decode().splitlines() if line.startswith(("+ ", "- "))],
            }
            print(candidate, attempt["baseline_id"], attempt["attempt_id"], attempt["sandbox_id"],
                  signatures[candidate], flush=True)
    return signatures


async def benchmark(package, wheels, cache):
    times = {}
    for label in ("disabled", "cold", "warm"):
        async with DockerSandboxProvider(wheelhouse=wheels, cache_dir=None if label == "disabled" else cache) as sandbox:
            start = monotonic()
            sid = await sandbox.create(package.environment_spec, package.execution_scope, ttl_ms=180_000)
            await sandbox.disable_network(sid)
            await sandbox.list_files(sid)
            times[label] = round((monotonic() - start) * 1000)
            result = await sandbox.exec_cmd(sid, ("python", "-I", "-B", "-c", "import pandas"), timeout_ms=20_000)
            assert not result.exit_code, result
    print("setup_ms", times, flush=True)
    assert len(list(cache.glob("*.tar"))) == 1
    assert times["warm"] < times["disabled"]
    return times


async def run(output, wheels):
    output.mkdir(parents=True, exist_ok=False)
    database = output / "tasks.sqlite3"
    cache = output / "cache"
    with TestClient(create_app(database, sandbox_capacity=1)) as client:
        store = LocalArtifactStore(database)
        package = await approved_package(store)
        proposals = Proposals(package)
        times = await benchmark(package, wheels, cache)
        (output / "setup-ms.json").write_text(json.dumps(times))

        @asynccontextmanager
        async def workflow(job):
            owner = SandboxOwner(database, job.task_id, job.run_id, job.job_id, job.worker_id)
            async with DockerSandboxProvider(
                artifacts=store, owner=owner, wheelhouse=wheels, cache_dir=cache,
            ) as sandbox:
                yield Workflow(
                    research=proposals, execution=CheckedExecution(proposals, sandbox, store), sandbox=sandbox,
                    verification=IndependentVerifier(sandbox, store), reports=ReportBuilder(store),
                    packager=ReproductionPackager(store, wheelhouse=sandbox.frozen_wheelhouse),
                )

        def worker():
            jobs = JobRepository(database, host_resources=host_resources)
            return Worker(jobs, TaskRepository(database), EventRepository(database), workflow)

        # Record occupancy in the inserting transaction. Wall clocks can jump
        # backwards between WSL time synchronization events.
        with closing(connect(database)) as db:
            db.executescript("""
                CREATE TABLE observations (run_id TEXT, live INTEGER);
                CREATE TRIGGER observe_creation AFTER INSERT ON sandboxes BEGIN
                    INSERT INTO observations SELECT new.run_id, count(*) FROM sandboxes
                    WHERE status IN ('CREATING','READY','ACTIVE');
                END;
            """)
        first, second = worker(), worker()
        paths = [queue_research(client, package) for _ in range(2)]
        assert await first.run_once() and await second.run_once()
        orders = (tuple(VERDICTS), tuple(reversed(VERDICTS)))
        runs = [queue_execution(client, path, order) for path, order in zip(paths, orders)]
        assert get(client, "/api/dashboard/summary").json()["queued"] == 2
        active = asyncio.create_task(first.run_once())
        async with asyncio.timeout(10):
            while not get(client, "/api/dashboard/summary").json()["executing"]:
                await asyncio.sleep(0.05)
        assert not await second.run_once()
        dashboard = get(client, "/api/dashboard/summary").json()
        assert dashboard["queued"] == dashboard["executing"] == 1
        assert dashboard["sandbox_usage"] == {"used": 1, "capacity": 1}
        assert await active and await second.run_once()
        assert get(client, "/api/dashboard/summary").json()["sandbox_usage"]["used"] == 0
        one, two = [check_report(client, paths[i], runs[i], orders[i], paths[1 - i]) for i in range(2)]
        assert one == two
        with closing(connect(database)) as db:
            records = db.execute("SELECT run_id, live FROM observations ORDER BY rowid").fetchall()
            assert db.execute("SELECT count(*) FROM sandboxes WHERE status = 'DESTROYED'").fetchone() == (10,)
        assert records == [(run_id, 1) for run_id in runs for _ in range(5)], records
        (output / "evidence.json").write_text(json.dumps({
            "setup_ms": times, "peak_sandboxes": max(row[1] for row in records),
            "tasks": paths, "runs": runs, "orders": orders, "candidates": one,
        }, indent=2))
        print("PASS: 2 jobs, 10 non-overlapping sandboxes, 2 orders, 4 attempts.", output)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run acceptance with Python assertions enabled.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheelhouse", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("reproagent.infrastructure.storage.jobs").setLevel(logging.INFO)
    logging.getLogger("reproagent.infrastructure.sandbox.provider").setLevel(logging.INFO)
    asyncio.run(run(args.output, args.wheelhouse))
