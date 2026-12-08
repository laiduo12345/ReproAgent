import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from fastmcp import Client
from fastmcp.exceptions import ToolError

from fake_sandbox import FakeSandbox
from reproagent.domain.ports import ArtifactStore
from reproagent.infrastructure.mcp.execution import create_execution_server
from reproagent.infrastructure.mcp.research import PublicResearch, create_research_server


class ResearchToolsTests(unittest.IsolatedAsyncioTestCase):
    async def test_research_catalog_and_grant(self):
        source = AsyncMock(spec=PublicResearch)
        source.search.return_value = [{"url": "https://example.org/docs"}]
        artifacts = AsyncMock(spec=ArtifactStore)
        artifacts.read_slice.return_value = b"content"
        server = create_research_server(source, artifacts, readable_artifacts=frozenset({"allowed"}))
        async with Client(server) as client:
            catalog = {item.name: item for item in await client.list_tools()}
            self.assertEqual(set(catalog), {"search_public", "fetch_public", "read_artifact_slice"})
            self.assertTrue(all(tool.annotations.readOnlyHint for tool in catalog.values()))
            await client.call_tool("search_public", {"query": "pandas Int64", "limit": 1})
            source.search.assert_awaited_once_with("pandas Int64", limit=1)
            with self.assertRaises(ToolError):
                await client.call_tool("search_public", {"query": "pandas Int64", "limit": 11})
            with self.assertRaises(ToolError):
                await client.call_tool("read_artifact_slice", {"artifact_id": "other", "start": 0, "stop": 4})
            artifacts.read_slice.assert_not_awaited()
            await client.call_tool("read_artifact_slice", {"artifact_id": "allowed", "start": 0, "stop": 4})
            artifacts.read_slice.assert_awaited_once_with("allowed", start=0, stop=4, unit="byte")


class ExecutionToolsTests(unittest.IsolatedAsyncioTestCase):
    async def test_execution_catalog_and_provider_calls(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            provider = FakeSandbox(root)
            server = create_execution_server(provider, sandbox_id="test-workspace")
            async with Client(server) as client:
                catalog = {item.name: item for item in await client.list_tools()}
                self.assertEqual(set(catalog), {
                    "read_file", "write_file", "apply_patch", "exec_cmd", "export_diff", "list_files",
                })
                for tool in catalog.values():
                    self.assertNotIn("sandbox_id", tool.inputSchema.get("properties", {}))
                await client.call_tool("write_file", {"path": "case.py", "content": "pass"})
                self.assertEqual((root / "case.py").read_text(), "pass")
                result = await client.call_tool("read_file", {"path": "case.py", "start": 1, "stop": 3})
                self.assertEqual(result.data, "as")
                await client.call_tool("exec_cmd", {"argv": ["python", "case.py"], "timeout_ms": 2000})
                self.assertEqual(provider.commands, [(("python", "case.py"), 2000, ".")])
                await client.call_tool("apply_patch", {"patch": "patch fixture"})
                self.assertEqual((await client.call_tool("export_diff")).data, "patch fixture")
                self.assertEqual((await client.call_tool("list_files")).data, ["case.py"])
                with self.assertRaises(ToolError):
                    await client.call_tool("read_file", {"path": "../outside.txt"})
