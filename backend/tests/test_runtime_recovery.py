import asyncio
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
import httpx

from reproagent.api.main import create_app
from reproagent.application.agents.command_logs import CommandLogs
from reproagent.application.agents.context import ContextBuilder
from reproagent.application.agents.errors import ContextWindowExceededError
from reproagent.domain.ports import BudgetExceeded, CommandOutput, RunContext
from reproagent.infrastructure.agent.openai_compatible import OpenAICompatibleModel, model_session
from reproagent.infrastructure.agent.retry import run_with_retry
from reproagent.infrastructure.mcp.execution import create_execution_server
from reproagent.infrastructure.mcp.gateway import ToolGateway, PolicyGuard
from reproagent.infrastructure.storage import LocalArtifactStore
from reproagent.infrastructure.storage.budget_ledger import SQLiteBudgetLedger
from reproagent.infrastructure.storage.runtime_records import recording


class RuntimeTests(IsolatedAsyncioTestCase):
    async def test_streamed_execution_without_preview_retries_only_transient_failures(self):
        model = OpenAICompatibleModel(base_url="https://test.invalid/v1", model="test")
        responses = [
            httpx.Response(429, headers={"Retry-After": "2"}), httpx.Response(503),
            httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]}),
            httpx.Response(400, json={"error": {"code": "context_length_exceeded"}}),
        ]
        async with model_session():
            with (patch("httpx.AsyncHTTPTransport.handle_async_request", side_effect=responses) as send,
                  patch("reproagent.infrastructure.agent.retry.sleep", new_callable=AsyncMock) as sleep):
                turn = await run_with_retry(lambda: model.complete([]), lambda: None)
                self.assertEqual(turn.text, "ok")
                self.assertGreaterEqual(sleep.await_count, 2)
                self.assertIn(b'"stream":true', send.await_args.args[0].content)
                with self.assertRaises(ContextWindowExceededError):
                    await run_with_retry(lambda: model.complete([]), lambda: None)
                self.assertEqual(send.await_count, 4)

    async def test_local_tools_preserve_control_errors_and_setup_is_read_only(self):
        context = RunContext(task_id="t", run_id="r", emit_event=AsyncMock())
        provider = AsyncMock()
        tools = create_execution_server(
            provider, sandbox_id="box", gateway=ToolGateway(context, PolicyGuard("execution", autonomous=True)),
            local=True, preparing=True,
        )
        self.assertFalse({"write_file", "edit_file", "apply_patch", "delete_file"} & tools.tools.keys())
        self.assertEqual((await tools.call_tool("read_file", {})).error["code"], "invalid_arguments")
        self.assertEqual((await tools.call_tool("read_file", {"path": "../outside"})).error["code"], "policy_denied")
        provider.read_file.side_effect = [FileNotFoundError(), b"ok", BudgetExceeded("iterations"), asyncio.CancelledError()]
        self.assertTrue((await tools.call_tool("read_file", {"path": "a"})).is_error)
        self.assertIn("ok", (await tools.call_tool("read_file", {"path": "b"})).data)
        for error in (BudgetExceeded, asyncio.CancelledError):
            with self.assertRaises(error):
                await tools.call_tool("read_file", {"path": "b"})

    async def test_record_budget_covers_large_logs_tools_and_history_exactly_once(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "test.db"
        client = self.enterContext(TestClient(create_app(path)))
        settings = client.get("/api/settings/defaults").json()
        limit = 20 * 1024**2 + 1024
        settings["budget"]["max_record_bytes"] = limit
        response = client.put("/api/settings/defaults", json={
            "expected_revision": settings["revision"], "budget": settings["budget"],
        })
        self.assertEqual(response.status_code, 200)
        task = client.post("/api/tasks", json={}).json()["id"]
        store = LocalArtifactStore(path)
        builder = ContextBuilder(store)
        with recording(path, task), ExitStack() as stack:
            refs = []
            logs = CommandLogs(stack, builder, refs, [])
            for i in range(20):
                block = (b"marker\n" if i == 10 else b"").ljust(1024**2 - 1, b".") + b"\n"
                await logs.capture(CommandOutput(stream="stdout", data=block))
            preview = await logs.publish(("test",), ".", None)
            self.assertNotIn("marker", preview["stdout"])
            data = await store.read_slice(refs[0].artifact_id, start=10 * 1024**2, stop=10 * 1024**2 + 256, unit="byte")
            self.assertIn(b"marker", data)
            await builder.retain(b"x" * 25, always_publish=True)
            await builder.retain(b"y" * 25, always_publish=True, media_type="application/json")
            self.assertEqual(SQLiteBudgetLedger(path).read(task).used.record_bytes, refs[0].size_bytes + 50)
            with self.assertRaises(BudgetExceeded):
                await logs.capture(CommandOutput(stream="stderr", data=b"z" * 1024))
            await logs.publish(("test",), ".", None)
            budget = SQLiteBudgetLedger(path).read(task)
            self.assertEqual((budget.used.record_bytes, budget.reserved.record_bytes), (limit, 0))
            self.assertIn("record_bytes", budget.exhausted)
            self.assertIn(b'"record_limit": true', await store.read_slice(
                refs[-1].artifact_id, start=0, stop=256, unit="byte"))
