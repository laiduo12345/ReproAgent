"""Offline fixtures for the public-input tools, provenance, sandbox and replay."""
import asyncio
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from urllib.parse import urlsplit
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile

from fastapi.testclient import TestClient
from reproagent.api.main import create_app
from reproagent.application.agents.execution import ExecutionAgent
from reproagent.application.agents.failure import FailureMatcher
from reproagent.application.agents.tool_executor import ToolExecutor
from reproagent.application.commands import put
from reproagent.application.public_inputs import Materials, records, task_limits
from reproagent.application.verification.packager import ReproductionPackager
from reproagent.application.verification.report import ReportBuilder
from reproagent.application.verification.runner import IndependentVerifier
from reproagent.domain.models import ChangeTarget, ExecutionScope, ExperimentPolicy, OracleFile
from reproagent.domain.ports import RunContext
from reproagent.infrastructure.agent.adapters import AgentTurn, ModelAdapter
from reproagent.infrastructure.inputs.transport import parse_command, Request, upstream
from reproagent.infrastructure.inputs.container import validate_packages
from reproagent.infrastructure.inputs.tree import InputArchive, Names, normalize_tree
from reproagent.infrastructure.mcp.gateway import PolicyGuard, ToolGateway
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider
from reproagent.infrastructure.storage import LocalArtifactStore, migrate
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.resources import retained_bytes
from reproagent.worker.workflow import Workflow
from test_domain_contracts import BUDGET, make_oracle, make_package
from test_experiments import SPEC
from test_repair_workflow import chunks, decision


class Inputs(unittest.TestCase):
    def test_older_scope_does_not_grant_new_tools(self):
        from reproagent.infrastructure.agent.outbound import OutboundPolicy, _DOCUMENT_NOTICE, _MATERIAL_NOTICE
        role = SimpleNamespace(revision=1, config=SimpleNamespace(destination="example", public_scope="demo"))
        current = OutboundPolicy.configured(Path("db"), (role, role))
        old = OutboundPolicy.configured(Path("db"), (role, role), prior_notice=_DOCUMENT_NOTICE)
        self.assertNotEqual(current.scope, old.scope)
        self.assertNotIn(_MATERIAL_NOTICE, old.notice)
        self.assertEqual(old, OutboundPolicy.configured(Path("db"), (role, role), prior_notice=old.notice))

    def test_commands_and_paths(self):
        url = "https://github.com/example/test.git"
        self.assertEqual(parse_command(["git", "clone", "--commit", "b"*40, url, "src"], False, "").ref, "b"*40)
        for args in (["curl", "-o", "a", "file:///a"], ["curl", "-o", "../a", url],
                     ["git", "clone", "--config", "test", url, "src"], ["curl", "-o", "a", url+"?token=foo"],
                     ["curl", "-o", ".git/config", url], ["curl", "-o", "x", "https://user:pw@example.org/a"]):
            with self.subTest(command=args), self.assertRaises(ValueError):
                parse_command(args, False, "")
        names = Names()
        names.add("src/Foo/a.txt")
        for path in ("src/foo/a.txt", "src/Foo", "src/Foo/a.txt/sub", "/etc", "a/../secret", "a\\b"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                names.add(path)

    def test_package_names_cannot_choose_another_source(self):
        validate_packages(["packaging==24.0"], ["jq"])
        for names in (["-r"], ["--index-url"], ["pkg @ https://example.org/x"], ["/tmp/a"]):
            with self.assertRaises(ValueError):
                validate_packages(names, [])
            with self.assertRaises(ValueError):
                validate_packages([], names)

    def test_seed_length_counts_tar_headers_for_volume_accounting(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        seed = InputArchive(root / "seed.tar")
        with tarfile.open(seed, "w:") as archive:
            archive.addfile(tarfile.TarInfo("empty.csv"))
        self.assertEqual(len(seed), 10240)

    def test_reject_archive_links_and_budget(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        req = Request("https://example.org/archive", "src", extract=True)
        for key in ("link", "large", "traversal"):
            with tarfile.open(root/"raw", "w:") as archive:
                info = tarfile.TarInfo("../a" if key == "traversal" else "a")
                if key == "link":
                    info.type, info.linkname = tarfile.SYMTYPE, "/etc"
                elif key == "large":
                    info.size = 2048
                archive.addfile(info, BytesIO(bytes(2048)))
            with self.assertRaises(ValueError):
                normalize_tree(root/"raw", root/"out", req, 1024)

    def test_task_scoped_progress_cancel_and_quota(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "db"
        with TestClient(create_app(path)) as client:
            task, other = [client.post("/api/tasks", json={"prompt": "sample"}).json()["id"] for _ in range(2)]
            service = Materials(path, LocalArtifactStore(path), task)
            service.save("one", target="a", source="https://example.org/a", purpose="sample",
                         status="fetching", transferred=23, cancel=False, error="")
            with closing(connect(path)) as db:
                default = task_limits(db, task)
                self.assertEqual((default.cpu_millicores, default.memory_bytes, default.disk_bytes),
                                 (2000, 4 << 30, 20 << 30))
                put(db, "resources:"+task, {**default.model_dump(), "disk_bytes": 12345678}, 1)
                self.assertEqual(task_limits(db, task).disk_bytes, 12345678)
                self.assertGreater(retained_bytes(db, task), 0)
                db.commit()
            url = f"/api/tasks/{task}/research"
            response = client.get(url + "/versions")
            self.assertEqual(response.json()["input_requests"][0]["transferred"], 23)
            self.assertEqual(client.post(f"/api/tasks/{other}/research/inputs/one/cancel").status_code, 404)
            self.assertEqual(client.post(url + "/inputs/one/cancel").json()["status"], "cancelled")
            with self.assertRaises(ValueError):
                service.save("one", status="ready")


class Redirects(unittest.IsolatedAsyncioTestCase):
    async def test_only_github_can_redirect_to_its_signed_attachment(self):
        from reproagent.infrastructure.inputs.transport import destination, redirect

        src = "https://github.com/user-attachments/files/123/data.csv"
        cdn = ("https://objects.githubusercontent.com/github-production-repository-file-abcd/7/123"
               "?X-Amz-Credential=temp&X-Amz-Signature=test")
        self.assertEqual(redirect(src, cdn), cdn)
        with self.assertRaises(ValueError):
            destination(cdn)
        for origin, target in [
            (src.replace("github.com", "example.org"), cdn), (src, cdn.replace("/123", "/456")),
            (src, cdn.replace("objects.githubusercontent.com", "127.0.0.1")),
            (src, cdn.replace("https:", "http:")), (src, cdn + "&token=x"), (src, cdn + "#x"),
        ]:
            with self.subTest(origin=origin, target=target), self.assertRaises(ValueError):
                redirect(origin, target)

    async def test_proxy_keeps_the_origin_certificate_check(self):
        import ssl
        from reproagent.domain.ports import RunnerError
        from reproagent.infrastructure.search.public import public_client

        with patch.dict(os.environ, REPROAGENT_PUBLIC_PROXY="http://localhost:7890"), patch(
            "httpx.AsyncClient"
        ) as client:
            public_client("example.org", 3)
            options = client.call_args.kwargs
            self.assertFalse(options["trust_env"])
            self.assertEqual(options["proxy"], "http://localhost:7890")
            ctx = options["verify"]
            self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(ctx.check_hostname)
            stream = ctx.wrap_bio(ssl.MemoryBIO(), ssl.MemoryBIO(), False, "1.1.1.1", None)
            self.assertEqual(stream.server_hostname, "example.org")
        with patch.dict(os.environ, REPROAGENT_PUBLIC_PROXY="http://user:secret@localhost:7890"):
            with self.assertRaises(RunnerError):
                public_client("example.org", 3)

    async def test_each_redirect_rechecks_dns_and_charges_without_leaking_headers(self):
        import httpx
        from reproagent.domain.ports import RunnerError
        from reproagent.infrastructure.inputs import transport

        calls = []
        charge = AsyncMock()
        async def handler(client, request, **kwargs):
            calls.append((request.url.host, request.headers["host"]))
            if len(calls) == 1:
                return httpx.Response(302, headers={"location": "https://cdn.example.org/path"}, request=request)
            return httpx.Response(200, stream=httpx.ByteStream(b"csv"), request=request)

        async def read():
            return b"".join([chunk async for chunk in upstream("https://example.org/path", body=None,
                                                               headers={}, charge=charge)])
        with patch("httpx.AsyncHTTPTransport.handle_async_request", handler), patch.object(
            transport, "_resolve", side_effect=["1.1.1.1", "8.8.8.8"]
        ):
            self.assertEqual(await read(), b"csv")
        self.assertEqual(calls, [("1.1.1.1", "example.org"), ("8.8.8.8", "cdn.example.org")])
        self.assertEqual(charge.await_count, 2)
        calls.clear()
        answers = [[(None, None, None, None, (ip, 443))] for ip in ("1.1.1.1", "127.0.0.1")]
        with patch("httpx.AsyncHTTPTransport.handle_async_request", handler), patch.object(
            asyncio.get_running_loop(), "getaddrinfo", side_effect=answers
        ), self.assertRaises(RunnerError):
            await read()
        self.assertEqual(len(calls), 1)


@unittest.skipUnless(sys.platform == "linux" and os.getenv("REPROAGENT_INPUT_TESTS") == "1",
                     "Requires Docker and reproagent-inputs:1")
class DockerInputs(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "task.db"
        migrate(self.path)
        self.store = LocalArtifactStore(self.path)
        self.materials = Materials(self.path, self.store, "task-1")
        self.materials.enabled = True
        self.context = RunContext(task_id="task-1", run_id="run", emit_event=AsyncMock(), charge_iteration=AsyncMock())
        self.server = ToolExecutor(ToolGateway(self.context, PolicyGuard("research")))
        self.materials.register(self.server, self.context)

    async def tool(self, name, **kwargs):
        result = await self.server.call_tool(name, kwargs)
        self.assertIsNone(result.error, result.error)
        return result.data

    async def test_agent_uses_issue_evidence_to_freeze_an_input(self):
        from reproagent.application.agents.research import ResearchAgent
        from test_autonomous_research import Model, plan
        from test_domain_contracts import make_goal

        url = "https://example.org/sample.csv"
        source = AsyncMock()
        source.fetch.return_value = dict(url="https://github.com/example/project/issues/7",
                                         excerpt=f"Sample data: {url}")
        def download(messages):
            self.assertIn(url, messages[-1]["content"])
            return dict(argv=["curl", "--fail", "--output", "sample.csv", url], purpose="reproduction")

        model = Model(("fetch_public", dict(url=source.fetch.return_value["url"])),
                      ("acquire_input", download), ("submit_plan", plan()))
        async def response(actual, **kwargs):
            self.assertEqual(actual, url)
            yield b"sample\\n"
        with patch("reproagent.infrastructure.inputs.transport.upstream", response):
            agent = ResearchAgent(model, source, self.store, materials=self.materials)
            result = await agent.research(self.context, make_goal())
        self.assertIn("acquire_input", model.tools[0])
        self.assertEqual(result.oracle_draft.public_inputs[0].source, url)

    async def test_git_smart_http_branch_tag_and_commit(self):
        # Intercept only the pinned HTTPS transport. Git itself speaks upload-pack on both ends.
        repo = self.root / "demo.git"
        repo.mkdir()
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=repo, timeout=20)
        git("init", "-q", "-b", "main")
        (repo / "src").mkdir()
        (repo / "src/demo").write_bytes(b"#!/bin/sh\nexit 0\n")
        (repo / "src/demo").chmod(0o755)
        (repo / ".sample").write_bytes(bytes(range(256)))
        git("add", ".")
        git("update-index", "--add", "--cacheinfo", "160000", "ab" * 20, "sample-files")
        git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "fixture")
        commit = git("rev-parse", "HEAD").decode().strip()
        git("tag", "v1")
        async def response(url, *, body, headers, charge):
            parsed = urlsplit(url)
            env = dict(os.environ, GIT_PROJECT_ROOT=str(self.root), GIT_HTTP_EXPORT_ALL="1",
                       REQUEST_METHOD="POST" if body else "GET", PATH_INFO=parsed.path, QUERY_STRING=parsed.query,
                       HTTP_GIT_PROTOCOL=headers.get("Git-Protocol", ""),
                       CONTENT_LENGTH=str(len(body or b"")), CONTENT_TYPE=headers.get("Content-Type", ""))
            reply = await asyncio.to_thread(subprocess.check_output, ["git", "http-backend"],
                                            env=env, input=body or b"", timeout=20)
            yield reply.split(b"\r\n\r\n", 1)[1]

        with patch("reproagent.infrastructure.inputs.transport.upstream", response):
            for flag, ref in [("--branch", "main"), ("--branch", "v1"), ("--commit", commit)]:
                result = await self.tool("acquire_input", argv=["git", "clone", flag, ref,
                                         "https://example.org/demo.git", "demo"], purpose="source", selected=False)
                self.assertEqual(result["commit"], commit)
                self.assertEqual(result["files"], 2)
                with tarfile.open(self.store.artifact_dir / result["id"]) as tree:
                    self.assertEqual(tree.extractfile("demo/.sample").read(), bytes(range(256)))
                    self.assertEqual(tree.getmember("demo/src/demo").mode, 0o755)

    async def test_archive_preserves_original_and_no_publication_after_checksum_error(self):
        source = BytesIO()
        with ZipFile(source, "w") as package:
            package.writestr("nested/file.txt", "demo")
        async def response(*args, **kwargs):
            yield source.getvalue()

        args = dict(argv=["curl", "-o", "project", "https://example.org/input.zip"], extract=True, purpose="archive")
        with patch("reproagent.infrastructure.inputs.transport.upstream", response):
            error = await self.server.call_tool("acquire_input", dict(**args, sha256="0" * 64))
            self.assertIsNotNone(error.error)
            self.assertFalse(self.materials.selected())
            item = await self.tool("acquire_input", **args)
        frozen, = self.materials.selected()
        self.assertEqual((item["kind"], item["process_path"]), ("directory", "/inputs/project"))
        self.assertEqual(frozen.parents[0].sha256, sha256(source.getvalue()).hexdigest())
        index = json.loads((self.store.artifact_dir / frozen.file_manifest.artifact_id).read_bytes())
        self.assertEqual(index["path"], "project/nested/file.txt")
        self.assertEqual(index["sha256"], sha256(b"demo").hexdigest())
        view = await self.tool("inspect_input", input_id=item["id"], path=index["path"])
        self.assertEqual(view["text"], "demo")

    async def test_intermediate_outputs_and_overlapping_versions(self):
        async def response(*args, **kwargs):
            yield b"sample"

        with patch("reproagent.infrastructure.inputs.transport.upstream", response):
            raw = await self.tool("acquire_input", argv=["curl", "-o", "raw.csv", "https://example.org/a"],
                                  purpose="input")
        args = dict(input_ids=[raw["id"]], language="shell", target="repro", purpose="trial")
        check = dict(**args, script="echo count=7; echo token=redaction-fixture")
        preview = await self.tool("process_input", **check)
        self.assertEqual(preview["kind"], "diagnostic")
        self.assertIn("count=7", preview["stdout"])
        self.assertNotIn("redaction-fixture", preview["stdout"])
        self.assertFalse(preview["selected"])
        self.assertNotIn("id", preview)
        self.assertEqual(preview, await self.tool("process_input", **check))
        self.assertEqual([x.target for x in self.materials.selected()], ["raw.csv"])
        first = await self.tool("process_input", **args, script="echo one > /outputs/example", selected=False)
        self.assertEqual(first["output_paths"], ["repro/example"])
        self.assertFalse(first["selected"])
        await self.tool("process_input", **args, script="echo two > /outputs/example")
        await self.materials.validate_selection(())
        await self.tool("select_input", input_id=first["id"], selected=True)
        with self.assertRaisesRegex(ValueError, "repro/example.*select_input"):
            await self.materials.validate_selection(())
        await self.tool("select_input", input_id=first["id"], selected=False)
        await self.materials.validate_selection(())

    async def test_download_process_frozen_run_and_offline_replay(self):
        async def response(*args, **kwargs):
            yield b"9007199254740993\n"
        req = dict(argv=["curl", "-o", "raw.csv", "https://example.org/sample.csv"], selected=False, purpose="raw data")
        with patch("reproagent.infrastructure.inputs.transport.upstream", response):
            raw = await self.tool("acquire_input", **req)
        self.assertEqual((raw["kind"], raw["workspace_path"]), ("file", "/workspace/raw.csv"))
        self.assertEqual(raw, await self.tool("acquire_input", **req))
        self.assertEqual(self.materials.selected(), ())
        large = os.getenv("REPROAGENT_LARGE_INPUTS") == "1"
        script = r"""import pathlib, os
assert not os.access('/inputs/raw.csv', os.W_OK)
root = pathlib.Path('/outputs')
(root / 'sample.csv').write_bytes(pathlib.Path('/inputs/raw.csv').read_bytes())
(root / 'src').mkdir()
(root / 'src/case.py').write_text("print(int(float(open('data/sample.csv').read())))\n")
"""
        if large:
            script += """
(root / "src/lib").mkdir()
for i in range(8300):
    (root / f"src/lib/{i}.py").write_bytes(b"#" * 26000)
with (root / "dataset").open("wb") as f:
    for i in range(1024):
        f.write(bytes(1 << 20))
"""
        output = await self.tool("process_input", input_ids=[raw["id"]], language="python",
                                 script=script, target="data", purpose="precision test")
        if large:
            self.assertEqual(output["files"], 8303)
            self.assertGreater(output["bytes"], (1 << 30) + (200 << 20))
        data = await self.tool("inspect_input", input_id=output["id"], path="data/sample.csv")
        self.assertEqual(data["text"], "9007199254740993\n")
        with closing(connect(self.path)) as db:
            self.assertEqual(len(records(db, "task-1")), 2)
            self.assertGreaterEqual(retained_bytes(db, "task-1"), output["bytes"])
        files = []
        for path, text in {
            "verification.json": json.dumps({"schema_version": 1, "script": "judge.py", "inputs": []}),
            "judge.py": """import json, subprocess, sys
actual = subprocess.check_output([sys.executable, 'data/src/case.py'], text=True).strip()
passed = actual == '9007199254740993'
print(json.dumps({'assertions': [{'id': 'precise', 'passed': passed}]}))
sys.exit(0 if passed else 1)
""",
        }.items():
            ref = await self.store.publish(chunks(text), media_type="text/plain")
            files.append(OracleFile(path=path, artifact=ref))
        oracle = make_oracle(files=tuple(files), failure_assertions=(), acceptance_assertions=("precise",),
                             regression_assertions=(), public_inputs=self.materials.selected())
        candidate = make_package().candidates[0].model_copy(update={"target": ChangeTarget(files=("data/src/case.py",))})
        package = make_package(
            environment_spec=SPEC, verification_oracle=oracle, reproduction_steps=("python data/src/case.py",),
            candidates=(candidate,), execution_scope=ExecutionScope(writable_paths=("data/src/case.py",), experiment=ExperimentPolicy()),
            budget=BUDGET.model_copy(update={"max_execution_ms": 600000, "sandbox_ttl_ms": 600000, "max_iterations": 8}),
        )
        classifier = AsyncMock()
        classifier.run.return_value = AgentTurn(json.dumps({
            "decision": "same", "stream": "stdout", "excerpt": "9007199254740992", "reason": "Precision lost",
        }))
        model = AsyncMock(spec=ModelAdapter)
        model.complete.side_effect = [
            decision(("finish_environment", {"summary": "No dependencies."})),
            decision(("edit_file", {"path": "data/src/case.py", "old_text": "float", "new_text": "int"})),
            decision(("exec_cmd", {"argv": ["python", "-c", "open('data/output.pdf', 'wb').write(b'test')"]})),
            decision(("finish_attempt", {"summary": "Generated output still present."})),
            decision(("exec_cmd", {"argv": ["python", "-c", "import os; os.unlink('data/output.pdf')"]})),
            decision(("finish_attempt", {"summary": "Preserve integer precision."})),
        ]
        async with DockerSandboxProvider(artifacts=self.store) as sandbox:
            workflow = Workflow(
                research=None, sandbox=sandbox, execution=ExecutionAgent(model, sandbox, self.store),
                verification=IndependentVerifier(sandbox, self.store, matcher=FailureMatcher(classifier)),
                reports=ReportBuilder(self.store), packager=ReproductionPackager(self.store, wheelhouse=sandbox.frozen_wheelhouse),
            )
            result = await workflow.execute(self.context, package)
            self.assertEqual(result.verification.verdict.value, "VERIFIED_CONDITIONAL", result.verification)
            self.assertEqual(model.complete.await_count, 6)
            retry = model.complete.await_args_list[4].args[0][-1]["content"]
            self.assertIn("Snapshot rejected", retry)
            self.assertIn("data/output.pdf", retry)
        replay = self.root / "replay"
        with ZipFile(self.store.artifact_dir / result.reproduction_package.artifact_id) as bundle:
            self.assertEqual(json.loads(bundle.read("run-manifest.json"))["schema_version"], 3)
            self.assertIn("inputs/blobs/" + raw["sha256"], bundle.namelist())
            self.assertNotIn(b"output.pdf", bundle.read("changes.patch"))
            bundle.extractall(replay)
        async def run():
            return await asyncio.to_thread(subprocess.run, [sys.executable, "replay.py"],
                                           cwd=replay, capture_output=True, timeout=600)
        good = await run()
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertEqual(json.loads(good.stdout)["verdict"], "VERIFIED_CONDITIONAL")
        blob = replay / "inputs/blobs" / raw["sha256"]
        blob.write_bytes(b"tampered")
        self.assertNotEqual((await run()).returncode, 0)
