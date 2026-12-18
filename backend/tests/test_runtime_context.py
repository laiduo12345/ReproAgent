"""Long sessions, provider protocol repair and isolation of private context."""
import asyncio
from contextlib import ExitStack
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import httpx

from reproagent.application.agents.command_logs import CommandLogs
from reproagent.application.agents.compaction import (
    HANDOFF, SUMMARY_PREFIX, ContextManager, build_compacted_history, normalize_history,
)
from reproagent.application.agents.context import (
    ContextBuilder, TruncationPolicy, estimate_tokens, formatted_truncate_text, preview_stream,
)
from reproagent.application.agents.loop import AgentLoop, RepairPolicy
from reproagent.application.agents.terminals import report_blocker
from reproagent.domain.enums import SandboxStatus
from reproagent.domain.models import ContextPolicy
from reproagent.domain.ports import CommandResult, RunContext
from reproagent.infrastructure.agent.adapters import AgentTurn, ToolCall
from reproagent.infrastructure.agent.openai_compatible import OpenAICompatibleModel
from reproagent.infrastructure.mcp.execution import create_execution_server
from reproagent.infrastructure.mcp.gateway import PolicyGuard, ToolGateway
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider
from reproagent.infrastructure.storage import LocalArtifactStore, migrate


def call(name, **arguments):
    return ToolCall("id", name, json.dumps(arguments))


GOAL = [{"role": "system", "content": "fixed objective"}, {"role": "user", "content": "retain my feedback"}]


class ContextTests(IsolatedAsyncioTestCase):
    def setUp(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "test.db"
        migrate(db)
        self.builder = ContextBuilder(LocalArtifactStore(db))
        self.ctx = RunContext(task_id="t", run_id="r", emit_event=AsyncMock())
        self.provider = AsyncMock()
        self.refs = []
        self.logs = CommandLogs(self.enterContext(ExitStack()), self.builder, self.refs, [])
        self.client = create_execution_server(
            self.provider, sandbox_id="box", gateway=ToolGateway(self.ctx, PolicyGuard("execution", autonomous=True)),
            local=True, logs=self.logs, on_output=self.logs.capture, on_command=self.logs.publish,
        )

    def test_unicode_edges_in_memory_and_on_disk(self):
        text = "开始🌿\n" + "故障🙂abc\n" * 11021 + "末尾✈️"
        self.assertEqual(estimate_tokens("abcd"), 1)
        self.assertGreater(estimate_tokens("中文测试"), 1)
        for unit in ("tokens", "bytes"):
            policy = TruncationPolicy(119, unit)
            for value in (formatted_truncate_text(text, policy), preview_stream(BytesIO(text.encode()), policy, "")):
                self.assertTrue(value.startswith("开始🌿"))
                self.assertTrue(value.endswith("末尾✈️"))
                self.assertIn("Total output lines: 11023", value)
                self.assertNotIn("\ufffd", value)

    def test_aborted_parallel_batch_and_reused_id(self):
        batch = {"role": "assistant", "tool_calls": [{"id": "x"}, {"id": "y"}]}
        ok = {"role": "tool", "tool_call_id": "y", "content": "ok"}
        history = [ok, batch, ok, ok, GOAL[1], ok, batch]
        normalize_history(history)
        self.assertEqual([m.get("tool_call_id") for m in history], [None, "x", "y", None, None, "x", "y"])
        self.assertEqual(history[2], ok)
        self.assertEqual(sum("aborted" in m.get("content", "") for m in history), 3)
        copy = list(history)
        normalize_history(history)
        self.assertEqual(history, copy)

    def test_rebuild_keeps_latest_feedback_and_excludes_reminders(self):
        messages = GOAL + [{"role": "user", "content": "老" * 40000},
                           {"role": "user", "content": "新增约束"},
                           {"role": "user", "content": "<system_reminder>old</system_reminder>"}]
        rebuilt = build_compacted_history(messages, 2, "progress", "ref", keep_latest=False,
                                          user_limit=50000, log_ids=[])
        self.assertEqual(rebuilt[:2], GOAL)
        self.assertLessEqual(sum(estimate_tokens(m["content"]) for m in rebuilt[2:-1]), 20000)
        self.assertIn("新增约束", str(rebuilt))
        self.assertNotIn("system_reminder", str(rebuilt))

    async def test_44_commands_of_20_kib_fold_handoff_and_read_back_first_log(self):
        line = b"x" * 1023 + b"\n"
        data = line * 10 + b"hidden-proof".ljust(1023) + b"\n" + line * 8 + b"tail!".rjust(1024)
        self.assertEqual(len(data), 20 * 1024)
        self.provider.exec_cmd.return_value = CommandResult(exit_code=1, elapsed_ms=13, stdout=data, stderr=b"")
        model = SimpleNamespace(context_policy=ContextPolicy(context_window_tokens=32000, retain_reasoning_content=True))
        decisions = 0
        seen = set()

        async def complete(messages, *, tools, tool_choice):
            nonlocal decisions
            self.assertEqual(list(messages[:2]), GOAL)
            if not tools:
                self.assertEqual(messages[-1]["content"], HANDOFF)
                seen.add("summary")
                return AgentTurn("Disproven attempt. Check earlier output.")
            decisions += 1
            if decisions == 2:
                self.assertIn("Total output lines", messages[-1]["content"])
                self.assertNotIn("hidden-proof", messages[-1]["content"])
                self.assertIn("tail!", messages[-1]["content"])
                self.assertEqual(messages[-2]["reasoning_content"], "private reasoning")
            if any("[folded]" in (m.get("content") or "") for m in messages):
                seen.add("folded")
            if any(SUMMARY_PREFIX in (m.get("content") or "") for m in messages):
                seen.add("rebuilt")
            if decisions <= 44:
                return AgentTurn(None, (call("exec_cmd", argv=["diagnostic", str(decisions)]),),
                                 reasoning="private reasoning", prompt_tokens=30000 if decisions == 30 else None)
            if decisions == 45:
                first = self.refs[0].artifact_id
                self.assertIn(first, str(messages))
                return AgentTurn(None, (call("read_log_slice", artifact_id=first, grep="hidden-proof"),))
            self.assertIn("hidden-proof", messages[-1]["content"])
            return AgentTurn(None, (call("report_blocker", description="done"),))

        model.complete = complete
        result = await AgentLoop(model, self.builder, max_steps=46).run(
            self.ctx, self.client, GOAL, terminals=[report_blocker], repair=RepairPolicy("fix", AsyncMock()),
        )
        self.assertEqual((decisions, len(self.refs)), (46, 44))
        self.assertEqual(seen, {"summary", "folded", "rebuilt"})
        self.assertFalse(result.artifacts)
        self.assertEqual(self.client.readable, self.refs)

    async def test_http_overflow_then_summary_overflow_removes_one_complete_exchange(self):
        requests = []
        model = OpenAICompatibleModel(base_url="https://model.invalid/v1", model="fixture")
        self.provider.read_file.return_value = b"data"

        async def send(request):
            body = json.loads(request.content)
            requests.append(body)
            n = len(requests)
            if n in (2, 3):
                return httpx.Response(400, json={"error": {"code": "context_length_exceeded"}})
            if n == 4:
                return httpx.Response(200, json={"choices": [{"message": {"content": "do not repeat"}}]})
            tool = call("read_file", path="a") if n == 1 else call("report_blocker", description="done")
            return httpx.Response(200, json={"choices": [{"message": {"tool_calls": [dict(tool)]}}]})

        with patch("httpx.AsyncHTTPTransport.handle_async_request", side_effect=send):
            await AgentLoop(model, self.builder).run(self.ctx, self.client, GOAL, terminals=[report_blocker])
        self.assertEqual(len(requests), 5)
        self.assertNotIn("tools", requests[2])
        self.assertEqual(len(requests[2]["messages"]) - len(requests[3]["messages"]), 2)
        self.assertEqual(requests[-1]["messages"][:2], GOAL)
        self.assertIn("do not repeat", requests[-1]["messages"][-1]["content"])
        self.provider.read_file.assert_awaited_once()

    async def test_length_recovery_keeps_text_but_never_dispatches_partial_tools(self):
        model = SimpleNamespace(complete=AsyncMock(side_effect=[
            AgentTurn(None, (call("read_file", path="danger"),), finish_reason="length"),
            AgentTurn("first", finish_reason="length"), AgentTurn(" second"),
        ]))
        answer = await AgentLoop(model, self.builder, answer=str).run(
            self.ctx, self.client, GOAL, terminals=[report_blocker],
        )
        self.assertEqual(answer.value, "first second")
        self.provider.read_file.assert_not_awaited()

    async def test_paused_snapshot_is_active_but_an_unexpected_stop_is_terminal(self):
        box = SimpleNamespace(status=SandboxStatus.ACTIVE, lifecycle=asyncio.Lock(), paused_for_snapshot=True)
        host = SimpleNamespace(_sandboxes={"id": box}, _expire=AsyncMock(), _transition=AsyncMock(),
                               _inspect_state=AsyncMock(side_effect=["paused", "exited"]))
        self.assertEqual(await DockerSandboxProvider.status(host, "id"), SandboxStatus.ACTIVE)
        host._transition.assert_not_awaited()
        await DockerSandboxProvider.status(host, "id")
        host._transition.assert_awaited_once_with(box, SandboxStatus.STOPPED)

    async def test_no_summary_request_on_last_grant_and_archive_excludes_reasoning(self):
        manager = ContextManager(self.builder, ContextPolicy(), 2, [], AsyncMock(), lambda: False)
        history = GOAL + [{"role": "assistant", "reasoning_content": "private thoughts", "content": "token=secret"}]
        await manager.run_compact_task(history, [])
        manager.summarize.assert_not_awaited()
        ident = history[-1]["content"].split("artifact_id=")[1].split(".")[0]
        raw = await self.builder.store.read_slice(ident, start=0, stop=4096, unit="byte")
        self.assertNotIn(b"private thoughts", raw)
        self.assertNotIn(b"secret", raw)
        self.assertFalse(manager.readable)
