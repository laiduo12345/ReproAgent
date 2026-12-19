"""Exercise both OpenCV candidate orders through Worker, Docker, HTTP and the built report page."""

import argparse
import asyncio
from contextlib import asynccontextmanager, contextmanager
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import socket
from threading import Thread
from time import monotonic, sleep
from zipfile import ZipFile

from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
import httpx
from playwright.sync_api import expect, sync_playwright
import uvicorn

from reproagent.api.main import create_app
from reproagent.application.verification import IndependentVerifier, ReportBuilder, ReproductionPackager
from reproagent.domain.enums import RunStatus
from reproagent.domain.models import OracleSpec
from reproagent.domain.ports import ExecutionOutcome, ResearchResult
from reproagent.infrastructure.sandbox.preflight import host_resources
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider, SandboxOwner
from reproagent.infrastructure.storage import EventRepository, LocalArtifactStore
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository
from reproagent.worker.service import Worker
from reproagent.worker.workflow import Workflow

from verify_golden import ROOT, prepare_original, apply_candidate, approved_package, frozen_files


DIRECTORY = ROOT / "case_numpy_opencv_compat"
ORDER = ("reference", "alternative")


@contextmanager
def live_api(database, dist):
    app = create_app(database, sandbox_capacity=1)
    app.mount("/assets", StaticFiles(directory=dist / "assets"))

    @app.get("/tasks/{task_id}/report")
    def report_page(task_id: str):
        return FileResponse(dist / "index.html")

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=2))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 10
            while thread.is_alive() and not server.started and monotonic() < deadline:
                sleep(0.02)
            if not server.started:
                raise RuntimeError("Local report server did not start")
            with httpx.Client(base_url=f"http://127.0.0.1:{sock.getsockname()[1]}", trust_env=False) as api:
                yield api
        finally:
            server.should_exit = True
            thread.join(timeout=5)


class GoldenAdapters:
    """Fix only the proposals and patches. Worker publishes the actual run and artifact references."""

    def __init__(self, store, sandbox, case, inputs):
        self.store, self.sandbox = store, sandbox
        self.case, self.inputs = case, inputs

    async def research(self, context, goal):
        package = await approved_package(self.store, self.case, self.inputs, ORDER)
        return ResearchResult(
            evidence=(), candidates=package.candidates, environment_spec=package.environment_spec,
            reproduction_steps=package.reproduction_steps, proposed_scope=package.execution_scope,
            oracle_draft=OracleSpec.model_validate(
                package.verification_oracle.model_dump(include=set(OracleSpec.model_fields))
            ),
        )

    async def prepare_environment(self, context, package):
        await prepare_original(self.sandbox, self.store, package)

    async def run_attempt(self, context, package, attempt):
        await self.sandbox.prepare_repair(attempt.sandbox_id, package.execution_scope, ())
        fix = self.case[attempt.candidate_id + "_fix"]
        original = await self.sandbox.read_file(attempt.sandbox_id, "requirements.txt", start=0, stop=8192)
        assert original == self.inputs["requirements.txt"]
        patch, log, lock = await apply_candidate(self.sandbox, self.store, attempt.sandbox_id, DIRECTORY, self.case, fix)
        return ExecutionOutcome(attempt=attempt.model_copy(update={
            "snapshot_id": await self.sandbox.snapshot(attempt.sandbox_id),
            "status": RunStatus.FINISHED, "patch": patch, "environment_lock": lock, "artifacts": (log,),
        }))


async def publish_runs(api, database, case, inputs):
    store = LocalArtifactStore(database)

    @asynccontextmanager
    async def workflow(job):
        owner = SandboxOwner(database, job.task_id, job.run_id, job.job_id, job.worker_id)
        async with DockerSandboxProvider(owner=owner, artifacts=store, wheelhouse=Path(os.environ["REPROAGENT_WHEELHOUSE"])) as sandbox:
            adapters = GoldenAdapters(store, sandbox, case, inputs)
            yield Workflow(
                research=adapters, execution=adapters, sandbox=sandbox, verification=IndependentVerifier(sandbox, store),
                reports=ReportBuilder(store), packager=ReproductionPackager(store, wheelhouse=sandbox.frozen_wheelhouse),
            )

    def worker():
        jobs = JobRepository(database, host_resources=host_resources)
        return Worker(jobs, TaskRepository(database), EventRepository(database), workflow)

    first, second = worker(), worker()
    paths = []
    for _ in range(2):
        task = api.post("/api/tasks", json={"prompt": (
            "目标：保留 OpenCV 4.9.0.80\n实际：" + case["baseline"]["expected_error"] +
            "\n预期：恢复 OpenCV 导入并正确转换灰度像素"
        )}).raise_for_status().json()
        path = f"/api/tasks/{task['id']}"
        deadline = monotonic() + 10
        while task.get("clarification_id"):
            if monotonic() >= deadline:
                raise TimeoutError("Initial clarification did not finish")
            await asyncio.sleep(0.01)
            task = api.get(path).raise_for_status().json()
        goal = api.get(path + "/goal").raise_for_status().json()
        api.post(path + "/goal/confirm", json={
            "reviewed": {"object_id": goal["goal_id"], "version": goal["version"], "content_hash": goal["content_hash"]},
            "expected_revision": task["revision"],
        }).raise_for_status()
        paths.append(path)
    assert await first.run_once() and await second.run_once()
    runs = []
    for path, order in zip(paths, (ORDER, ORDER[::-1]), strict=True):
        plan = api.get(path + "/plan").raise_for_status().json()
        task = api.get(path).raise_for_status().json()
        result = api.post(path + "/plan/confirm", json={
            "reviewed": plan["reference"], "expected_revision": task["revision"], "selected_candidate_ids": order,
        }).raise_for_status().json()
        runs.append(result["task"]["latest_run_id"])

    active = asyncio.create_task(first.run_once())
    async with asyncio.timeout(15):
        while not api.get("/api/dashboard/summary").raise_for_status().json()["executing"]:
            await asyncio.sleep(0.05)
    assert not await second.run_once()
    usage = api.get("/api/dashboard/summary").raise_for_status().json()
    assert usage["queued"] == usage["executing"] == 1 and usage["sandbox_usage"] == {"used": 1, "capacity": 1}
    assert await active and await second.run_once()
    assert api.get("/api/dashboard/summary").raise_for_status().json()["sandbox_usage"]["used"] == 0
    return paths, runs


def checked_bytes(data, ref):
    assert len(data) == ref["size_bytes"] and sha256(data).hexdigest() == ref["sha256"], ref
    return data


def check_api(api, path, other, run_id, order, case):
    """Check access through each task's own URLs, including all non-primary evidence."""
    def fetch(suffix, ref=None):
        response = api.get(path + suffix).raise_for_status()
        assert api.get(other + suffix).status_code == 404, suffix
        return checked_bytes(response.content, ref) if ref else response.json()

    def artifact(ref):
        return fetch("/artifacts/" + ref["artifact_id"], ref)

    run = f"/runs/{run_id}"
    summary = fetch(run + "/report")
    raw = artifact(summary["report"])
    report = json.loads(raw)
    archive = fetch(run + "/reproduction-package", summary["reproduction_package"])
    assert report["task_id"] == path.rsplit("/", 1)[1] and report["run_id"] == run_id
    baseline = report["baseline"]
    assert baseline["reproduced"] and baseline["snapshot_id"] and baseline["run_id"] == run_id
    attempts = report["attempts"]
    assert [a["candidate_id"] for a in attempts] == list(order)
    assert len({a["sandbox_id"] for a in attempts}) == len({a["attempt_id"] for a in attempts}) == 2
    results = {item["attempt_id"]: item for item in report["verifications"]}
    assert len(report["verifications"]) == len(results) == 2
    with ZipFile(BytesIO(archive)) as bundle:
        assert bundle.read("report.json") == raw
        manifest = json.loads(bundle.read("run-manifest.json"))
        assert manifest["report_sha256"] == summary["report"]["sha256"]
        for attempt in attempts:
            candidate = attempt["candidate_id"]
            fix = case[candidate + "_fix"]
            result = results[attempt["attempt_id"]]
            assert attempt["run_id"] == run_id and attempt["sandbox_id"] != baseline["sandbox_id"]
            assert result["baseline_id"] == attempt["baseline_id"] == baseline["baseline_id"]
            assert result["verdict"] == fix["expected_verdict"], result
            stage = result["fix_verification"]
            assert [item["passed"] for item in stage["assertions"]] == fix["assertion_results"]
            (log,) = attempt["artifacts"]
            (evidence,) = stage["artifacts"]
            for ref in (log, evidence, attempt["patch"]):
                assert bundle.read("artifacts/" + ref["sha256"]) == artifact(ref)
            trigger = json.loads(bundle.read("artifacts/" + log["sha256"]))
            assert trigger["stdout"].strip() == fix["expected_stdout"] and trigger["exit_code"] == 0
            oracle = json.loads(bundle.read("artifacts/" + evidence["sha256"]))
            assert all(item["evidence"] == evidence for item in stage["assertions"])
            assert json.loads(oracle["stdout"])["assertions"] == [
                {"id": item["assertion_id"], "passed": item["passed"],
                 "expected": item["expected"], "observed": item["observed"]}
                for item in stage["assertions"]
            ]
            patch = bundle.read("artifacts/" + attempt["patch"]["sha256"])
            # Git adds an index line with blob IDs to the exported diff.
            assert patch.splitlines()[2:] == (DIRECTORY / fix["patch"]).read_bytes().splitlines()[1:]
            if candidate == "reference":
                assert summary["verification"] == result
                assert report["primary_verification_id"] == result["verification_id"]
                assert manifest["patch"]["sha256"] == attempt["patch"]["sha256"]
                assert bundle.read("changes.patch") == patch
    return report, summary


def download(page, label, ref, target):
    with page.expect_download() as response:
        page.get_by_role("button", name="下载" + label, exact=True).click()
    response.value.save_as(target)
    checked_bytes(target.read_bytes(), ref)


def check_page(browser, url, report, summary, case, output):
    page = browser.new_page(viewport={"width": 1440, "height": 1520})
    # No remote fonts are needed. All app requests go to the local HTTP server.
    page.route("https://**", lambda route: route.abort())
    page.goto(url)
    selection = page.get_by_role("region", name="方案与尝试")
    primary = page.get_by_role("region", name="运行主裁决")
    main = selection.get_by_role("button", name=case["reference_fix"]["title"])
    expect(main).to_have_attribute("aria-pressed", "true")
    expect(main).to_contain_text("主裁决")
    expect(primary).to_contain_text("有条件验证通过")
    expect(primary).to_contain_text(case["reference_fix"]["title"])
    expect(primary).not_to_contain_text(summary["verification"]["attempt_id"])
    expect(primary).not_to_contain_text(report["run_id"])
    header = primary.inner_text()
    results = {r["attempt_id"]: r for r in report["verifications"]}
    output.mkdir()
    for attempt in report["attempts"]:
        name = attempt["candidate_id"]
        fix = case[name + "_fix"]
        choice = selection.get_by_role("button", name=fix["title"])
        choice.click()
        expect(choice).to_have_attribute("aria-pressed", "true")
        expect(page.get_by_role("heading", name=fix["title"], exact=True)).to_be_visible()
        verdict = "有条件验证通过" if name == "reference" else "已复现，未解决"
        expect(page.get_by_label("当前尝试裁决")).to_have_text(verdict)
        results_for_attempt = results[attempt["attempt_id"]]["fix_verification"]
        for check in results_for_attempt["assertions"]:
            row = page.get_by_role("row", name=check["assertion_id"])
            expect(row).to_contain_text("通过" if check["passed"] else "失败")
            expect(row).to_contain_text(check["observed"])
        page.get_by_text("验证证据", exact=True).click()
        download(page, "独立验证证据", results_for_attempt["artifacts"][0], output / f"{name}.json")
        page.get_by_text("执行日志 · 1 份", exact=True).click()
        page.get_by_role("button", name="预览执行日志", exact=True).click()
        expect(page.locator("pre")).to_contain_text(fix["expected_stdout"].splitlines()[0])
        tab = "代码与环境" if report.get("environment_changes", {}).get(attempt["attempt_id"]) else "代码改动"
        page.get_by_role("tab", name=tab).click()
        added = next(line[1:] for line in (DIRECTORY / fix["patch"]).read_text().splitlines()
                     if line.startswith("+") and not line.startswith("+++"))
        expect(page.get_by_role("cell", name=added, exact=True)).to_be_visible()
        assert primary.inner_text() == header
        download(page, "执行日志", attempt["artifacts"][0], output / f"{name}.log")
        download(page, "方案补丁", attempt["patch"], output / f"{name}.patch")
        page.get_by_role("tab", name="结论与验证").click()
        page.get_by_role("link", name="返回执行记录").scroll_into_view_if_needed()
        page.screenshot(path=output / f"{name}.png", full_page=True)
    main.click()
    expect(page.get_by_label("当前尝试裁决")).to_have_text("有条件验证通过")
    page.get_by_role("button", name="运行文件").click()
    download(page, "原始报告", summary["report"], output / "report.json")
    download(page, "复现包", summary["reproduction_package"], output / "reproduction.zip")
    page.close()


def run(output, dist):
    output.mkdir(parents=True, exist_ok=False)
    case, inputs = frozen_files(DIRECTORY)
    database = output / "tasks.sqlite3"
    with live_api(database, dist) as api:
        paths, runs = asyncio.run(publish_runs(api, database, case, inputs))
        signatures = []
        with sync_playwright() as playwright, playwright.chromium.launch() as browser:
            for index, order in enumerate((ORDER, ORDER[::-1])):
                path = paths[index]
                report, summary = check_api(api, path, paths[1 - index], runs[index], order, case)
                url = f"{api.base_url}/tasks/{report['task_id']}/report"
                check_page(browser, url, report, summary, case, output / f"{order[0]}-first")
                signatures.append({a["candidate_id"]: a["patch"]["sha256"] for a in report["attempts"]})
                print(f"PASS: {order}, run={runs[index]}, baseline={report['baseline']['baseline_id']}", flush=True)
        assert signatures[0] == signatures[1]
    print(f"PASS: two ordered runs, all browser downloads matched the API and ZIP. Evidence: {output}")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run acceptance with Python assertions enabled.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, default=ROOT.parents[1] / "apps/web/dist")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.output, args.dist)
