import json
import unittest
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, call

from test_domain_contracts import make_package
from reproagent.application.agents.context import ContextBuilder
from reproagent.application.agents.execution import ExecutionAgent
from reproagent.domain.enums import RunStatus
from reproagent.domain.models import ArtifactRef, ExecutionScope, SolutionAttempt
from reproagent.domain.ports import (
    ApprovalBridge, ApprovalRevisionRequired,
    ArtifactStore, CommandOutput, CommandResult, RunContext, SandboxProvider,
)
from reproagent.infrastructure.agent.adapters import AgentBackendAdapter, AgentTurn, ModelAdapter, ToolCall
from reproagent.infrastructure.mcp.execution_summary import ExecutionHints, execution_start
from reproagent.infrastructure.storage import LocalArtifactStore, migrate

PATCH = (
    "diff --git a/src/case.py b/src/case.py\n--- a/src/case.py\n+++ b/src/case.py\n"
    "@@ -1 +1 @@\n-pass\n+print(1)\n"
)


def decision(*tools):
    return AgentTurn(None, tuple(ToolCall(str(i), name, json.dumps(args)) for i, (name, args) in enumerate(tools)))


class ExecutionSummaryTests(unittest.TestCase):
    scope = ExecutionScope(writable_paths=("src/case.py", "requirements.txt"))
    hints = ExecutionHints(paths=frozenset({"input data.csv"}), dependencies=frozenset({"numpy==1.26.4"}))

    def describe(self, tool, **kwargs):
        message = execution_start(tool, kwargs, self.scope, self.hints)
        self.assertNotIn("hidden", message)
        return message

    def test_static_python_syntax_and_aliases_without_evaluating_or_echoing_source(self):
        code = "import pandas as pd; df = pd.read_csv('input data.csv'); print(df.dtypes); raise ValueError('hidden')"
        for tool, args in [
            ("exec_cmd", {"argv": ["/deps/bin/python3.12", "-I", "-c", code]}),
            ("run_shell", {"command": f'python -c "{code}"'}),
            ("run_shell", {"command": f"python - <<'PY'\n{code}\nPY"}),
        ]:
            with self.subTest(tool=tool):
                title = self.describe(tool, **args)
                self.assertIn("读取 CSV input data.csv", title)
                self.assertIn("查看数据类型", title)
                self.assertNotIn("raise", title)
        check = "import cv2, numpy as np; print(cv2.__version__, np.__version__, 'hidden')"
        title = self.describe("exec_cmd", argv=["python", "-c", check])
        self.assertIn("查询 cv2 版本", title)
        self.assertIn("查询 numpy 版本", title)

    def test_only_exact_command_and_directory_match_the_approved_reproduction(self):
        package = make_package(reproduction_steps=("python -V", "python src/case.py 'hidden value'"))
        hints = ExecutionHints.from_package(package, (), package.candidates[0])
        argv = ["python", "src/case.py", "hidden value"]
        for command, cwd, expected in [(argv, ".", True), (argv[:-1], ".", False), (argv, "other", False)]:
            title = execution_start("exec_cmd", dict(argv=command, cwd=cwd), self.scope, hints)
            self.assertEqual("重跑复现步骤 2/2" in title, expected)
            self.assertNotIn("hidden", title)

    def test_approved_paths_and_pins_only(self):
        title = self.describe("exec_cmd", argv=["python", "-m", "pip", "install", "--index-url",
                                               "https://user:hidden@repo.test", "numpy==1.26.4", "hidden==1.0"])
        self.assertEqual(title, "正在用 pip 安装依赖 · numpy==1.26.4。")
        for argv, expected in [
            (["python", "-m", "pip", "install", "-r", "requirements.txt"], "按 requirements.txt 安装依赖"),
            (["python", "-I", "-B", "-m", "ast", "./src/case.py"], "分析 Python 语法树 src/case.py"),
            (["python", "-m", "pip", "check"], "检查 Python 依赖是否冲突"),
            (["python", "-m", "pytest", "src/case.py::hidden"], "运行 pytest 测试 · src/case.py"),
            (["git", "diff", "hidden"], "查看 Git 差异"),
            (["hidden", "--token", "hidden"], "运行沙箱命令"),
        ]:
            self.assertEqual(self.describe("exec_cmd", argv=argv), f"正在{expected}。")
        self.assertIn("src/case.py", self.describe("exec_cmd", argv=["python", "case.py"], cwd="src"))
        self.assertNotIn("src/case.py", self.describe("exec_cmd", argv=["python", "case.py"], cwd="tmp"))

    def test_only_static_shell_segments_and_bounded_inline_source(self):
        title = self.describe("run_shell", command="head 'input data.csv' | grep hidden")
        self.assertEqual(title, "正在执行 Shell 组合命令 · 查看文件开头 · input data.csv、搜索文本。")
        for command in ["echo hidden", "cat 'hidden", "cat $(echo hidden)", "cat hidden > output",
                        "python - <<PY\nprint('$hidden')\nPY", "pwd && hidden", "cat " + "hidden" * 2000]:
            self.assertEqual(self.describe("run_shell", command=command), "正在运行 Shell 命令。")
        for code in ["hidden(", "hidden" * 1000, "print('hidden')", "import hidden"]:
            self.assertEqual(self.describe("exec_cmd", argv=["python", "-c", code]), "正在运行内联 Python 代码。")

    def test_file_operations_do_not_leak_patterns_hunks_or_log_identifiers(self):
        self.assertIn("第 42 行", self.describe("read_file", path="src/case.py", offset=42))
        self.assertIn("代码块", self.describe("read_file", path="src/case.py", mode="indentation", anchor_line=7))
        self.assertIn("Python 文件", self.describe("grep_files", pattern="hidden", include="*.py"))
        self.assertIn("第 8 行", self.describe("read_log_slice", artifact_id="hidden", offset=8, grep="hidden"))
        for patch in [PATCH, "*** Begin Patch\n*** Update File: src/case.py\n@@\n-pass\n+hidden\n*** End Patch"]:
            self.assertEqual(self.describe("apply_patch", patch=patch), "正在应用补丁 · src/case.py。")


class ExecutionAgentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.mock_model = AsyncMock(spec=AgentBackendAdapter)
        self.sandbox = AsyncMock(spec=SandboxProvider)
        self.store = AsyncMock(spec=ArtifactStore)
        self.ctx = RunContext(task_id="task-1", run_id="run", emit_event=AsyncMock())
        self.package = make_package()
        self.attempt = SolutionAttempt(
            attempt_id="attempt", run_id="run", sandbox_id="sandbox", candidate_id="a",
            baseline_id="base", status=RunStatus.RUNNING,
        )
        self.sandbox.list_files.return_value = ("src/case.py", "tests/check.py")
        self.sandbox.read_file.return_value = b"pass"
        self.sandbox.export_diff.return_value = PATCH.encode()
        self.sandbox.snapshot.return_value = "snapshot-1"
        self.sandbox.exec_cmd.return_value = CommandResult(
            exit_code=0, elapsed_ms=4, stdout=b"ok", stderr=b"",
        )
        self.published: list[tuple[bytes, str]] = []
        self.store.publish.side_effect = self.publish

    async def publish(self, data, *, media_type):
        body = b"".join([chunk async for chunk in data])
        self.published.append((body, media_type))
        return ArtifactRef(
            artifact_id=f"artifact-{len(self.published)}", sha256=sha256(body).hexdigest(), size_bytes=len(body),
        )

    async def test_valid_repair_returns_patch_and_snapshot(self):
        self.mock_model.run.return_value = AgentTurn(json.dumps({"patch": PATCH}))
        agent = ExecutionAgent(self.mock_model, self.sandbox, self.store, checks=(("python", "check.py"),))
        outcome = await agent.run_attempt(self.ctx, self.package, self.attempt)
        self.assertIsNone(outcome.blocker)
        self.assertEqual(outcome.attempt.status, RunStatus.FINISHED)
        self.assertEqual(outcome.attempt.snapshot_id, "snapshot-1")
        self.sandbox.apply_patch.assert_awaited_once_with("sandbox", PATCH.encode())
        self.sandbox.read_file.assert_awaited_once_with("sandbox", "src/case.py", start=0, stop=8192)
        self.assertEqual(self.published, [(PATCH.encode(), "text/x-diff")])

    async def test_scope_review_stops_before_writing_or_snapshotting(self):
        bridge = AsyncMock(spec=ApprovalBridge)
        bridge.request_approval.side_effect = ApprovalRevisionRequired()
        patch = PATCH.replace("src/case.py", "lib/case.py")
        self.mock_model.run.return_value = AgentTurn(json.dumps({"patch": patch}))
        agent = ExecutionAgent(self.mock_model, self.sandbox, self.store, approvals=bridge)
        with self.assertRaises(ApprovalRevisionRequired):
            await agent.run_attempt(self.ctx, self.package, self.attempt)
        bridge.request_approval.assert_awaited_once()
        context, request = bridge.request_approval.await_args.args
        self.assertIs(context, self.ctx)
        self.assertEqual(request.requested_scope.writable_paths, ("src", "lib/case.py"))
        self.assertEqual(request.requested_scope.setup_network_hosts, self.package.execution_scope.setup_network_hosts)
        self.assertEqual(request.artifacts[0].sha256, sha256(patch.encode()).hexdigest())
        self.sandbox.apply_patch.assert_not_awaited()
        self.sandbox.snapshot.assert_not_awaited()

    async def test_no_review_for_mixed_protected_or_malformed_patch(self):
        bridge = AsyncMock(spec=ApprovalBridge)
        agent = ExecutionAgent(self.mock_model, self.sandbox, self.store, approvals=bridge)
        first = PATCH.replace("src/case.py", "lib/case.py")
        for other in ("tests/test_case.py", "oracle/x", ".git/index", "../escape"):
            self.mock_model.run.return_value = AgentTurn(json.dumps({"patch": first + PATCH.replace("src/case.py", other)}))
            result = await agent.run_attempt(self.ctx, self.package, self.attempt)
            self.assertIsNotNone(result.blocker)
        for malformed in (first.replace("@@ -1 +1 @@", "@@ bad"), first.replace("+1 @@", "+1,2 @@"),
                          first.replace("+++ b/lib", "+++ b/tests")):
            self.mock_model.run.return_value = AgentTurn(json.dumps({"patch": malformed}))
            self.assertIsNotNone((await agent.run_attempt(self.ctx, self.package, self.attempt)).blocker)
        bridge.request_approval.assert_not_awaited()
        self.sandbox.apply_patch.assert_not_awaited()
        self.assertEqual(self.ctx.emit_event.await_args.args[0].message, "execution apply_patch denied")

    async def test_oracle_patch_is_blocked_even_if_model_requests_it(self):
        self.mock_model.run.return_value = AgentTurn(json.dumps({
            "patch": PATCH.replace("src/case.py", "tests/check.py"),
        }))
        agent = ExecutionAgent(self.mock_model, self.sandbox, self.store)
        package = make_package(execution_scope=ExecutionScope(writable_paths=(".",)))
        outcome = await agent.run_attempt(self.ctx, package, self.attempt)
        self.assertEqual(outcome.attempt.status, RunStatus.FAILED)
        self.assertIsNotNone(outcome.blocker)
        self.sandbox.apply_patch.assert_not_awaited()
        self.sandbox.snapshot.assert_not_awaited()

    async def test_long_context_retains_head_tail_and_full_artifact(self):
        output = b"head-" + b"middle" * 200 + b"-tail"
        compact = await ContextBuilder(self.store, threshold=32).retain(output)
        self.assertTrue(compact.text.startswith("head-"))
        self.assertTrue(compact.text.endswith("-tail"))
        self.assertIn("artifact_id=artifact-1", compact.text)
        self.assertEqual(self.published, [(output, "text/plain")])

    async def test_history_threshold_is_inclusive_and_measured_in_utf8_bytes(self):
        builder = ContextBuilder(self.store, threshold=16)
        history = "前" * 5
        kept = await builder.retain_prior_checks([history], latest="x")
        self.assertEqual((kept.text, kept.artifact), (history, None))
        archived = await builder.retain_prior_checks([history], latest="xy")
        self.assertEqual(archived.text, "")
        self.assertEqual(archived.artifact.sha256, sha256(history.encode()).hexdigest())

    async def test_repair_compacts_old_checks_and_preserves_frozen_objective_and_recent_failure(self):
        self.mock_model.run.return_value = AgentTurn(json.dumps({"patch": PATCH}))
        first = b"first assertion failed " + b"a" * 5000
        second = b"second assertion failed " + b"b" * 5000
        self.sandbox.exec_cmd.side_effect = [
            CommandResult(exit_code=1, elapsed_ms=1, stdout=first, stderr=b""),
            CommandResult(exit_code=2, elapsed_ms=1, stdout=second, stderr=b""),
            CommandResult(exit_code=0, elapsed_ms=1, stdout=b"ok", stderr=b""),
        ]
        agent = ExecutionAgent(self.mock_model, self.sandbox, self.store, checks=(("python", "check.py"),))
        package = make_package(budget=self.package.budget.model_copy(update={"max_iterations": 3}))
        charge = AsyncMock()
        context = replace(self.ctx, charge_iteration=charge)
        outcome = await agent.run_attempt(context, package, self.attempt)
        self.assertEqual(charge.await_args_list, [call("a", 2), call("a", 3)])
        self.assertIsNone(outcome.blocker)
        self.assertEqual(outcome.attempt.status, RunStatus.FINISHED)
        prompts = [json.loads(call.args[0].split("\n", 1)[1]) for call in self.mock_model.run.await_args_list]
        initial, retry, compacted = prompts
        self.assertEqual(initial["approved_objective"], compacted["approved_objective"])
        self.assertEqual(compacted["approved_objective"]["acceptance_assertions"], ["large ID is unchanged"])
        self.assertEqual(compacted["approved_objective"]["regression_assertions"], ["null remains null"])
        self.assertEqual(compacted["writable_paths"], ["src"])
        self.assertEqual(compacted["repair_round"], 3)
        self.assertIn(first.decode(), retry["untrusted_recent_check_output"])
        self.assertIn(second.decode(), compacted["untrusted_recent_check_output"])
        self.assertEqual(compacted["untrusted_prior_check_output"], "")
        self.assertNotIn(first.decode(), json.dumps(compacted))
        ref, = outcome.attempt.artifacts
        self.assertEqual(compacted["attempt_artifacts"], [ref.model_dump(mode="json")])
        self.assertIn(first, self.published[0][0])
        self.assertEqual(sha256(self.published[0][0]).hexdigest(), ref.sha256)

    async def test_streamed_command_output_is_published_before_preview_truncation(self):
        self.mock_model.run.return_value = AgentTurn(json.dumps({"patch": PATCH}))
        full_log = b"head" + b"x" * 10_000 + b"tail"

        async def run(*args, on_output, **kwargs):
            await on_output(CommandOutput(stream="stdout", data=full_log))
            return CommandResult(exit_code=0, elapsed_ms=1, stdout=b"preview", stderr=b"", truncated=True)

        self.sandbox.exec_cmd.side_effect = run
        with TemporaryDirectory() as temporary:
            database = Path(temporary) / "runtime.sqlite3"
            migrate(database)
            store = LocalArtifactStore(database)
            agent = ExecutionAgent(self.mock_model, self.sandbox, store, checks=(("python", "check.py"),))
            result = await agent.run_attempt(self.ctx, self.package, self.attempt)

            self.assertEqual(result.attempt.status, RunStatus.FINISHED)
            log, = result.attempt.artifacts
            for ref, expected in ((log, full_log), (result.attempt.patch, PATCH.encode())):
                self.assertEqual(await store.verify_integrity(ref.artifact_id), ref)
                self.assertEqual(
                    await store.read_slice(ref.artifact_id, start=0, stop=ref.size_bytes, unit="byte"),
                    expected,
                )

    async def test_autonomous_correction_and_submission_beyond_old_step_limits(self):
        backend = AsyncMock(spec=ModelAdapter)
        charge = AsyncMock()
        context = replace(self.ctx, charge_iteration=charge)
        package = make_package(budget=self.package.budget.model_copy(update={"max_iterations": 14}))
        bridge = AsyncMock(spec=ApprovalBridge)
        edit = {"path": "src/case.py", "old_text": "not found", "new_text": "print(1)"}
        self.sandbox.list_files.return_value = ("sample.csv", "tests/check.py", *(
            f"src/{index}.py" for index in range(10)
        ), "src/case.py")
        backend.complete.side_effect = [
            decision(("read_file", {"path": "sample.csv"}), ("read_file", {"path": "src/case.py"})),
            decision(("edit_file", edit), ("write_file", {"path": "tests/check.py", "content": "fake"})),
            *[decision(("list_files", {})) for _ in range(10)],
            decision(("edit_file", {**edit, "old_text": "pass"}), ("exec_cmd", {"argv": ["python", "-c", "pass"]})),
            decision(("finish_attempt", {"summary": "Updated output."})),
        ]
        agent = ExecutionAgent(backend, self.sandbox, self.store, approvals=bridge)
        outcome = await agent.run_attempt(context, package, self.attempt)
        self.assertIsNone(outcome.blocker)
        self.assertEqual(charge.await_args_list, [call("a", n) for n in range(2, 15)])
        first = backend.complete.await_args_list[0].args[0]
        self.assertNotIn("tests/check.py", str(first))
        self.assertIn("src/9.py", str(first))
        self.assertIn("No exact match", str(backend.complete.await_args_list[2].args[0]))
        self.assertIn("execution write_file denied", [e.args[0].message for e in context.emit_event.await_args_list])
        bridge.request_approval.assert_not_awaited()
        self.sandbox.write_file.assert_awaited_once_with("sandbox", "src/case.py", b"print(1)")
        self.sandbox.exec_cmd.assert_awaited_once()
        self.assertTrue(self.sandbox.exec_cmd.await_args.kwargs["repair"])
        self.sandbox.snapshot.assert_awaited_once_with("sandbox")

    async def test_read_only_input_failed_reproduction_second_edit_and_verified_export(self):
        backend = AsyncMock(spec=ModelAdapter)
        package = make_package(budget=self.package.budget.model_copy(update={"max_iterations": 8}))
        self.sandbox.list_files.return_value = ("sample.csv", "src/case.py")
        self.sandbox.read_file.side_effect = [b"input", b"pass", b"print(1)"]
        self.sandbox.exec_cmd.side_effect = [
            CommandResult(exit_code=1, elapsed_ms=1, stdout=b"", stderr=b"expected 2"),
            CommandResult(exit_code=0, elapsed_ms=1, stdout=b"success", stderr=b""),
        ]
        run = ("exec_cmd", {"argv": ["python", "src/case.py"]})
        backend.complete.side_effect = [
            decision(("read_file", {"path": "sample.csv"})),
            decision(("edit_file", dict(path="src/case.py", old_text="pass", new_text="print(1)")), run),
            decision(("edit_file", dict(path="src/case.py", old_text="print(1)", new_text="print(2)")), run),
            decision(("export_diff", {})),
            decision(("finish_attempt", {"summary": "Retested"})),
        ]
        agent = ExecutionAgent(backend, self.sandbox, self.store)
        result = await agent.run_attempt(self.ctx, package, self.attempt)
        self.assertIsNone(result.blocker)
        messages = [e.args[0].message for e in self.ctx.emit_event.await_args_list]
        self.assertEqual(messages.count("正在修改 Python 源文件 src/case.py。"), 2)
        self.assertEqual(messages.count("正在运行 Python 脚本 src/case.py。"), 2)
        self.assertEqual(messages.count("命令退出码为 1，请查看命令日志。"), 1)
        commands = [e.args[0].activity for e in self.ctx.emit_event.await_args_list
                    if e.args[0].activity and e.args[0].activity.kind == "exec_cmd"]
        started = [a.step_id for a in commands if a.status == "started"]
        self.assertEqual(len(set(started)), 2)
        self.assertEqual({a.step_id for a in commands}, set(started))
        self.assertTrue(any(a.status == "warning" and a.exit_code == 1 and a.step_id == started[0] for a in commands))
        self.assertTrue(any(a.status == "completed" and a.exit_code == 0 and a.step_id == started[1] for a in commands))
        self.assertNotIn("expected 2", str(commands))
        self.assertNotIn("print(1)", str(commands))
        self.assertNotIn("print(1)", str(messages))
        self.assertNotIn("expected 2", str(messages))
        self.assertIn("expected 2", str(backend.complete.await_args_list[2].args[0]))
        self.assertIn("success", str(backend.complete.await_args_list[3].args[0]))
        self.assertEqual(self.sandbox.write_file.await_args_list, [
            call("sandbox", "src/case.py", b"print(1)"), call("sandbox", "src/case.py", b"print(2)"),
        ])
        self.assertEqual(self.sandbox.export_diff.await_count, 2)
        self.sandbox.snapshot.assert_awaited_once()

    def test_execution_progress_does_not_echo_commands_or_variable_values(self):
        for name, args, summary in [
            ("exec_cmd", {"argv": ["python", "-m", "pip", "install", "hidden"]}, "正在用 pip 安装依赖。"),
            ("run_shell", {"command": "pip uninstall hidden"}, "正在用 pip 移除依赖。"),
            ("run_shell", {"command": "pytest -k hidden"}, "正在按名称筛选并运行 pytest 测试。"),
            ("run_shell", {"command": "echo hidden"}, "正在运行 Shell 命令。"),
            ("edit_file", {"path": "requirements.txt", "new_text": "hidden"}, "正在修改依赖文件 requirements.txt。"),
            ("write_file", {"path": ".env", "content": "hidden"}, "正在写入配置文件 .env。"),
            ("set_variable", {"name": "MODE", "value": "hidden"}, "正在设置环境变量 MODE。"),
            ("read_file", {"path": "hidden"}, "正在读取沙箱文件。"),
        ]:
            with self.subTest(name=name):
                self.assertEqual(execution_start(name, args, self.package.execution_scope), summary)

    async def test_empty_diff_and_failed_command_can_be_reported_without_snapshot(self):
        model = AsyncMock(spec=ModelAdapter)
        self.sandbox.export_diff.return_value = b""
        self.sandbox.exec_cmd.return_value = CommandResult(exit_code=1, elapsed_ms=10, stdout=b"", stderr=b"failed")
        package = make_package(budget=self.package.budget.model_copy(update={"max_iterations": 3}))
        model.complete.side_effect = [
            decision(("exec_cmd", {"argv": ["pytest"]})),
            decision(("finish_attempt", {"summary": "No changes"})),
            decision(("report_blocker", {"reason": "Missing dependency"})),
        ]
        outcome = await ExecutionAgent(model, self.sandbox, self.store).run_attempt(self.ctx, package, self.attempt)
        self.assertIn("empty_diff", model.complete.await_args.args[0][-1]["content"])
        self.assertEqual(outcome.blocker.description, "Missing dependency")
        self.assertEqual(outcome.blocker.diagnostics[0]["exit_code"], 1)
        self.assertIn(b"failed", self.published[0][0])
        self.sandbox.snapshot.assert_not_awaited()

    async def test_autonomous_budget_end_does_not_commit_or_execute_the_last_edit(self):
        model = AsyncMock(spec=ModelAdapter)
        model.complete.side_effect = [
            decision(("exec_cmd", {"argv": ["pytest"]})),
            decision(("write_file", {"path": "src/case.py", "content": "pass"})),
        ]
        outcome = await ExecutionAgent(model, self.sandbox, self.store).run_attempt(self.ctx, self.package, self.attempt)
        self.assertIsNotNone(outcome.blocker)
        self.assertEqual(model.complete.await_count, 2)
        self.sandbox.write_file.assert_not_awaited()
        self.sandbox.snapshot.assert_not_awaited()
        self.sandbox.export_diff.assert_not_awaited()

    async def test_file_tools_request_review_before_any_out_of_scope_edit(self):
        for tool, args in (
            ("edit_file", {"path": "lib/new.py", "old_text": "pass", "new_text": "print()"}),
            ("write_file", {"path": "lib/new.py", "content": "print()"}),
            ("apply_patch", {"patch": PATCH.replace("src/case.py", "lib/new.py")}),
        ):
            with self.subTest(tool=tool):
                model = AsyncMock(spec=ModelAdapter)
                bridge = AsyncMock(spec=ApprovalBridge)
                model.complete.return_value = decision((tool, args))
                agent = ExecutionAgent(model, self.sandbox, self.store, approvals=bridge)
                with self.assertRaises(ApprovalRevisionRequired):
                    await agent.run_attempt(self.ctx, self.package, self.attempt)
                request = bridge.request_approval.await_args.args[1]
                self.assertEqual(request.requested_scope.writable_paths, ("src", "lib/new.py"))
                self.assertIn(b"lib/new.py", self.published[-1][0])
                self.sandbox.read_file.assert_not_awaited()
                self.sandbox.apply_patch.assert_not_awaited()
                self.sandbox.write_file.assert_not_awaited()
                self.sandbox.snapshot.assert_not_awaited()
