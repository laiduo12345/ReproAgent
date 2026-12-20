"""Exercise the production repair tools, snapshot handoff and ZIP replay with scripted model turns."""

import asyncio
from contextlib import closing
from dataclasses import replace
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, call
from zipfile import ZipFile

from reproagent.application.agents.execution import ExecutionAgent
from reproagent.application.agents.failure import FailureMatcher
from reproagent.application.verification.packager import ReproductionPackager
from reproagent.application.verification.report import ReportBuilder
from reproagent.application.verification.runner import IndependentVerifier
from reproagent.domain.enums import VerificationVerdict
from reproagent.domain.models import ExecutionScope, OracleFile
from reproagent.domain.ports import RunContext
from reproagent.infrastructure.agent.adapters import AgentTurn, ModelAdapter, ToolCall
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider
from reproagent.infrastructure.storage import LocalArtifactStore, connect, migrate
from reproagent.infrastructure.storage.resources import measure_resources
from reproagent.worker.workflow import Workflow

from test_docker_sandbox_provider import ENVIRONMENT
from test_domain_contracts import BUDGET, make_oracle, make_package


def decision(*tools):
    return AgentTurn(None, tuple(ToolCall(str(i), name, json.dumps(args)) for i, (name, args) in enumerate(tools)))


async def chunks(content):
    yield content.encode()


@unittest.skipUnless(
    sys.platform == "linux" and os.getenv("REPROAGENT_DOCKER_TESTS") == "1", "Requires a Linux Docker Engine",
)
class DockerRepairWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def test_debug_then_submit_despite_optional_failure_verify_and_replay(self):
        # The server vault setup and the standalone replay can both inherit umask 077.
        self.addCleanup(os.umask, os.umask(0o077))
        asyncio.get_running_loop().slow_callback_duration = 1.0
        root = Path(self.enterContext(TemporaryDirectory()))
        db = root / "repair.db"
        migrate(db)
        store = LocalArtifactStore(db)
        files = []
        for path, text in {
            "verification.json": json.dumps({"schema_version": 1, "script": "judge.py",
                                             "inputs": ["case.py", "sample.csv"]}),
            "case.py": "print(int(float(open('sample.csv').read())))\n",
            "sample.csv": "9007199254740993\n",
            "judge.py": """import json, subprocess, sys
actual = subprocess.check_output([sys.executable, 'case.py'], text=True).strip()
passed = actual == '9007199254740993'
print(json.dumps({'assertions': [{'id': 'precise', 'passed': passed}]}))
sys.exit(0 if passed else 1)
""",
        }.items():
            ref = await store.publish(chunks(text), media_type="text/plain")
            files.append(OracleFile(path=path, artifact=ref))
        oracle = make_oracle(files=tuple(files), failure_assertions=(), acceptance_assertions=("precise",),
                             regression_assertions=())
        package = make_package(
            environment_spec=ENVIRONMENT.model_copy(update={"disk_bytes": 256 << 20}),
            verification_oracle=oracle, reproduction_steps=("python case.py",),
            execution_scope=ExecutionScope(writable_paths=("case.py",)),
            budget=BUDGET.model_copy(update={"max_execution_ms": 90_000, "sandbox_ttl_ms": 90_000,
                                            "max_iterations": 4}),
        )
        classifier = AsyncMock()
        classifier.run.return_value = AgentTurn(json.dumps({
            "decision": "same", "stream": "stdout", "excerpt": "9007199254740992", "reason": "Precision lost",
        }))
        model = AsyncMock(spec=ModelAdapter)
        run = ("exec_cmd", {"argv": ["python", "case.py"]})
        model.complete.side_effect = [
            decision(("grep_files", {"pattern": "float"}), ("read_file", {"path": "sample.csv"})),
            decision(("edit_file", {"path": "case.py", "old_text": "float", "new_text": "missing"}), run),
            replace(decision(("edit_file", {"path": "case.py", "old_text": "missing", "new_text": "int"}), run,
                     ("exec_cmd", {"argv": ["python", "-c", "import sys; print('x'*90000 + 'last lines'); sys.exit('optional failed')"]})),
                    prompt_tokens=116000),
            AgentTurn("Private handoff. Submit the integer fix."),
            decision(("finish_attempt", {"summary": "Integer output matches. Optional diagnostic failed."})),
        ]
        context = RunContext(task_id=package.task_id, run_id="run", emit_event=AsyncMock(), charge_iteration=AsyncMock())
        async with DockerSandboxProvider(artifacts=store) as sandbox:
            workflow = Workflow(
                research=None, sandbox=sandbox, execution=ExecutionAgent(model, sandbox, store),
                verification=IndependentVerifier(sandbox, store, matcher=FailureMatcher(classifier)),
                reports=ReportBuilder(store), packager=ReproductionPackager(store),
            )
            with closing(connect(db)) as connection:
                connection.execute("INSERT INTO tasks (task_id,created_at,updated_at) VALUES (?,0,0)", (package.task_id,))
                connection.execute("""INSERT INTO runs (run_id,task_id,kind,created_at,updated_at)
                                      VALUES ('run',?,'execute',0,0)""", (package.task_id,))
            with measure_resources(db, package.task_id, "run", package.environment_spec.disk_bytes):
                output = await workflow.execute(context, package)
            self.assertEqual(output.verification.verdict, VerificationVerdict.VERIFIED_CONDITIONAL, output.verification)
            self.assertFalse(sandbox._sandboxes)
        messages = [entry.args[0].message for entry in context.emit_event.await_args_list]
        self.assertEqual(messages.count("正在重跑复现步骤 1/1 · 运行 Python 脚本 case.py。"), 2)
        self.assertIn("正在独立重跑原触发命令 · 运行 Python 脚本 case.py", messages)
        self.assertNotIn("optional failed", str(messages))
        self.assertNotIn("Private handoff", str(messages))
        self.assertEqual(context.charge_iteration.await_args_list, [call("a", i) for i in range(1, 5)])
        initial, second, third, handoff, fourth = [item.args[0] for item in model.complete.await_args_list]
        self.assertIn("factual handoff", handoff[-1]["content"])
        self.assertFalse(model.complete.await_args_list[-2].kwargs["tools"])
        private = next(m["content"] for m in fourth if "Private archive artifact_id=" in (m.get("content") or ""))
        archive_id = private.split("Private archive artifact_id=")[1].split(".")[0]
        transcript = await store.verify_integrity(archive_id)
        self.assertNotIn("judge.py", str(initial))
        self.assertIn("float", second[-2]["content"])
        self.assertIn("9007199254740993", second[-1]["content"])
        self.assertIn("Two turns left", third[-1]["content"])
        self.assertIn("NameError", next(m["content"] for m in reversed(third) if m["role"] == "tool"))
        self.assertIn("9007199254740993", fourth[-2]["content"])
        self.assertIn("optional failed", fourth[-1]["content"])
        self.assertIn("last lines", fourth[-1]["content"])
        self.assertLess(len(fourth[-1]["content"]), 10000)
        archive = b"".join([chunk async for chunk in store.iter_bytes(output.reproduction_package.artifact_id)])
        replay = root / "replay"
        with ZipFile(BytesIO(archive)) as bundle:
            frozen = json.loads(bundle.read("run-manifest.json"))
            self.assertEqual(frozen["disk_mode"], "monitor")
            self.assertEqual(frozen["environment_spec"]["disk_bytes"], 256 << 20)
            self.assertNotIn("artifacts/" + transcript.sha256, bundle.namelist())
            self.assertNotIn(archive_id.encode(), bundle.read("replay-plan.json"))
            self.assertIn(b"+print(int(int(", bundle.read("changes.patch"))
            artifacts = output.attempts[0].artifacts
            summary = json.loads(bundle.read("artifacts/" + artifacts[-1].sha256))
            self.assertEqual([c["exit_code"] for c in summary["commands"]], [1, 0, 1])
            self.assertIn(b"x" * 90000, bundle.read("artifacts/" + artifacts[2].sha256))
            bundle.extractall(replay)
        result = await asyncio.to_thread(
            subprocess.run, [sys.executable, "replay.py"], cwd=replay, capture_output=True, timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["verdict"], "VERIFIED_CONDITIONAL")
        if launcher := os.environ.get("REPROAGENT_TEST_LAUNCHER"):
            packaged = await asyncio.to_thread(
                subprocess.run, [launcher, "replay", replay], cwd=root, capture_output=True, timeout=150,
            )
            self.assertEqual(packaged.returncode, 0, packaged.stderr)
            self.assertEqual(json.loads(packaged.stdout), json.loads(result.stdout))
