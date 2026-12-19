import asyncio
import base64
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import httpx
from fastmcp.exceptions import ToolError

from reproagent.application.agents.context import ContextBuilder
from reproagent.application.agents.loop import AgentLoop
from reproagent.application.agents.terminals import report_blocker
from reproagent.domain.models import ExecutionScope
from reproagent.domain.ports import RunContext, WorkspaceInputError, RunnerError
from reproagent.infrastructure.agent.adapters import AgentTurn, ModelAdapter, ToolCall
from reproagent.infrastructure.mcp.execution import create_execution_server
from reproagent.infrastructure.mcp.gateway import PolicyGuard, ToolGateway
from reproagent.infrastructure.mcp.slices import numbered
from reproagent.infrastructure.sandbox.git_workspace import Entry
from reproagent.infrastructure.sandbox.patch_v4a import resolve
from reproagent.infrastructure.search.public import CommunityResearch, is_public_query
from reproagent.infrastructure.storage import LocalArtifactStore, migrate


class ToolsTests(IsolatedAsyncioTestCase):
    def test_v4a_move_add_delete_and_ambiguity(self):
        patch = """*** Begin Patch
*** Update File: app.py
*** Move to: lib.py
@@ def test():
-    x = 'ok'
+    x = 'done'
*** Add File: extra.py
+print(1)
*** Delete File: old.py
*** End Patch"""
        item = Entry("100644", "def test():\n    x = ‘ok’\n".encode())
        result = json.loads(resolve({"app.py": item, "old.py": item}, patch))
        self.assertEqual(base64.b64decode(result["lib.py"][1]), b"def test():\n    x = 'done'\n")
        self.assertIsNone(result["app.py"])
        self.assertIsNone(result["old.py"])
        self.assertEqual(base64.b64decode(result["extra.py"][1]), b"print(1)\n")
        guard = PolicyGuard("execution", ExecutionScope(writable_paths=(".",)), autonomous=True)
        guard.authorize("apply_patch", {"patch": patch})
        for path in ("tests/test.py", "../lib.py", ".git/config"):
            with self.assertRaises(ToolError):
                guard.authorize("apply_patch", {"patch": patch.replace("lib.py", path)})
        with self.assertRaisesRegex(WorkspaceInputError, "ambiguous_match"):
            resolve({"app.py": Entry("100644", item.data * 2)}, patch)

    def test_indentation_selects_block_and_decorators(self):
        source = b"@logged\ndef run():\n    if True:\n        print(1)\nnext_call()\n"
        result = numbered(source, 1, 200, mode="indentation", anchor_line=4)
        self.assertIn("L1: @logged", result)
        self.assertIn("L4:         print(1)", result)
        self.assertNotIn("next_call", result)

    async def test_parallel_reads_finish_out_of_order_before_write_and_history_is_ordered(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        migrate(root / "db")
        store = LocalArtifactStore(root / "db")
        ctx = RunContext(task_id="task", run_id="run", emit_event=AsyncMock())
        provider = AsyncMock()
        gate, completed = asyncio.Event(), []

        async def read(sid, path, **kwargs):
            if path == "a":
                await asyncio.wait_for(gate.wait(), 1)
            else:
                gate.set()
            completed.append(path)
            return path.encode()

        provider.read_file.side_effect = read
        guard = PolicyGuard("execution", ExecutionScope(writable_paths=("c",)), autonomous=True)
        client = create_execution_server(provider, sandbox_id="s", gateway=ToolGateway(ctx, guard), local=True)
        model = AsyncMock(spec=ModelAdapter)
        model.complete.side_effect = [
            AgentTurn(None, (
                ToolCall("a", "read_file", '{"path":"a"}'), ToolCall("b", "read_file", '{"path":"b"}'),
                ToolCall("c", "write_file", '{"path":"c","content":"OK"}'),
            )),
            AgentTurn(None, (ToolCall("x", "report_blocker", '{"description":"done"}'),)),
        ]
        from reproagent.application.agents.loop import RepairPolicy
        await AgentLoop(model, ContextBuilder(store), max_steps=2).run(
            ctx, client, [{"role":"user", "content":"read"}], terminals=[report_blocker],
            repair=RepairPolicy("c", AsyncMock()),
        )
        self.assertEqual(completed, ["b", "a"])
        provider.write_file.assert_awaited_once()
        self.assertEqual([m["tool_call_id"] for m in model.complete.await_args.args[0] if m["role"] == "tool"],
                         ["a", "b", "c"])

    async def test_checked_redirect_and_structured_html(self):
        for value in ("@dataclass", "@types/node", "numpy/numpy", "x86_64/arm64", "UTF-8/ASCII"):
            self.assertTrue(is_public_query(value))
        for value in ("token=secret", "/tmp/data", r"C:\users\foo", "user@example.com"):
            self.assertFalse(is_public_query(value))
        responses = [httpx.Response(302, headers={"location": "https://docs.example.com/next"}),
                     httpx.Response(200, stream=httpx.ByteStream(b"<main><h2>API</h2><pre>try:\n    run()</pre></main>")),
                     httpx.Response(302, headers={"location": "https://127.0.0.1/test"})]
        with (patch("reproagent.infrastructure.search.public._resolve", return_value="8.8.8.8") as resolver,
              patch("httpx.AsyncHTTPTransport.handle_async_request", side_effect=responses) as send):
            result = await CommunityResearch().fetch("https://example.com/a")
            self.assertEqual(resolver.await_count, 2)
            self.assertIn("## API", result["excerpt"])
            self.assertIn("try:\n    run()", result["excerpt"])
            with self.assertRaises(RunnerError):
                await CommunityResearch().fetch("https://example.com/b")
            self.assertEqual(send.await_count, 3)
