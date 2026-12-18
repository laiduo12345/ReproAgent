import tempfile
from dataclasses import replace
from unittest.mock import patch
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from fastmcp import Client
from fastmcp.exceptions import ToolError

from fake_sandbox import FakeSandbox
from reproagent.domain.models import ExecutionScope
from reproagent.domain.ports import ArtifactStore, RunContext
from reproagent.infrastructure.sandbox import _workspace
from reproagent.infrastructure.mcp.gateway import PolicyGuard, ToolGateway
from reproagent.infrastructure.mcp.execution import create_execution_server
from reproagent.infrastructure.mcp.research import PublicResearch, create_research_server


class ResearchToolsTests(unittest.IsolatedAsyncioTestCase):
    async def test_research_catalog_and_grant(self):
        source = AsyncMock(spec=PublicResearch)
        source.search.return_value = [{"url": "https://example.org/docs"}]
        artifacts = AsyncMock(spec=ArtifactStore)
        artifacts.read_slice.return_value = b"content"
        emit = AsyncMock()
        gateway = ToolGateway(RunContext(task_id="t", run_id="r", emit_event=emit), PolicyGuard("research"))
        server = create_research_server(
            source, artifacts, readable_artifacts=frozenset({"allowed"}), gateway=gateway,
        )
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
            emit = AsyncMock()
            guard = PolicyGuard(
                "execution", scope=ExecutionScope(writable_paths=("case.py",)),
                protected_paths=("oracle.py",),
                approved_commands=frozenset({(".", ("python", "case.py"))}),
            )
            gateway = ToolGateway(RunContext(task_id="t", run_id="r", emit_event=emit), guard)
            server = create_execution_server(provider, sandbox_id="test-workspace", gateway=gateway)
            async with Client(server) as client:
                catalog = {item.name: item for item in await client.list_tools()}
                self.assertEqual(set(catalog), {
                    "read_file", "write_file", "edit_file", "apply_patch", "exec_cmd", "export_diff", "list_files",
                    "grep_files",
                })
                for tool in catalog.values():
                    self.assertNotIn("sandbox_id", tool.inputSchema.get("properties", {}))
                await client.call_tool("write_file", {"path": "case.py", "content": "pass"})
                self.assertEqual((root / "case.py").read_text(), "pass")
                result = await client.call_tool("read_file", {"path": "case.py", "start": 1, "stop": 3})
                self.assertEqual(result.data, "as")
                await client.call_tool("exec_cmd", {"argv": ["python", "case.py"], "timeout_ms": 2000})
                self.assertEqual(provider.commands, [(("python", "case.py"), 2000, ".")])
                patch = (
                    "diff --git a/case.py b/case.py\n--- a/case.py\n+++ b/case.py\n"
                    "@@ -1 +1 @@\n-pass\n+print(1)\n"
                )
                await client.call_tool("apply_patch", {"patch": patch})
                self.assertEqual((await client.call_tool("export_diff")).data, patch)
                with self.assertRaises(ToolError):
                    await client.call_tool("apply_patch", {"patch": patch.replace("case.py", "oracle.py")})
                with self.assertRaises(ToolError):
                    await client.call_tool("exec_cmd", {"argv": ["python", "private.py"]})
                with self.assertRaises(ToolError):
                    await client.call_tool("write_file", {"path": "oracle.py", "content": "private"})
                self.assertEqual(provider.patches, [patch.encode()])
                audits = [item.args[0].message for item in emit.await_args_list]
                self.assertIn("execution write_file denied", audits)
                self.assertNotIn("private", " ".join(audits))
                (root / "oracle.py").write_text("secret")
                (root / "inputs.csv").write_text("id,id")
                self.assertEqual((await client.call_tool("list_files")).data, [
                    {"path": "case.py", "writable": True}, {"path": "inputs.csv", "writable": False},
                ])
                self.assertEqual((await client.call_tool("read_file", {"path": "inputs.csv"})).data, "id,id")
                for tool, args in [
                    ("read_file", {"path": "oracle.py"}),
                    ("grep_files", {"path": "oracle.py", "pattern": "secret"}),
                    ("list_files", {"path": "tests"}),
                    ("edit_file", {"path": "inputs.csv", "old_text": "id", "new_text": "name"}),
                ]:
                    with self.assertRaises(ToolError):
                        await client.call_tool(tool, args)
                (root / "case.py").write_text("x + x")
                edit = {"path": "case.py", "old_text": "x", "new_text": "y"}
                with self.assertRaisesRegex(ToolError, "More than one match"):
                    await client.call_tool("edit_file", edit)
                self.assertEqual((await client.call_tool("edit_file", {**edit, "replace_all": True})).data,
                                 {"replaced": 2})
                self.assertEqual((root / "case.py").read_text(), "y + y")
                with self.assertRaises(ToolError):
                    await client.call_tool("read_file", {"path": "../outside.txt"})


class GuardTests(unittest.TestCase):
    def test_role_scope_paths_and_network_policy(self):
        commands = [("python", "case.py"), ("sh", "case.sh"), ("printenv",), ("python", "-c", "print(1)")]
        execution = PolicyGuard(
            "execution", scope=ExecutionScope(writable_paths=(".",)),
            protected_paths=("frozen_probe.py",),
            approved_commands=frozenset((".", command) for command in commands),
        )
        research = replace(execution, role="research")
        for tool, args in (
            ("write_file", {"path": "case.py", "content": "print(1)\n"}),
            ("exec_cmd", {"argv": list(commands[0])}),
        ):
            with self.subTest(tool=tool):
                execution.authorize(tool, args)
                with self.assertRaisesRegex(ToolError, "unavailable for this role"):
                    research.authorize(tool, args)

        research.authorize("fetch_public", {"url": "https://docs.python.org/3/"})
        for url in ("http://localhost/example", "https://example.invalid/"):
            with self.subTest(url=url), self.assertRaises(ToolError):
                research.authorize("fetch_public", {"url": url})

        for command in commands[1:]:
            with self.subTest(command=command), self.assertRaises(ToolError):
                execution.authorize("exec_cmd", {"argv": list(command)})
        for path in ("../outside.txt", "tests/test_case.py", "oracle/check.py", "frozen_probe.py"):
            with self.subTest(path=path), self.assertRaises(ToolError):
                execution.authorize("write_file", {"path": path})

    def test_autonomous_command_policy_keeps_prohibited_programs_and_cwd_out(self):
        guard = PolicyGuard("execution", autonomous=True)
        for argv in (["python", "-c", "print(1)"], ["pytest"], ["python", "-m", "unittest"],
                     ["pip", "list"], ["cat", "requirements.txt"]):
            guard.authorize("exec_cmd", {"argv": argv})
        for program in ("sudo", "su", "/usr/bin/curl", "wget", "ssh", "env", "printenv", "docker", "podman"):
            with self.assertRaises(ToolError):
                guard.authorize("exec_cmd", {"argv": [program]})
        with self.assertRaises(ToolError):
            guard.authorize("exec_cmd", {"argv": ["ls"], "cwd": "tests"})

    def test_setup_network_grant_never_extends_execution_tools(self):
        guard = PolicyGuard("execution", autonomous=True, scope=ExecutionScope(
            writable_paths=("src",), setup_network_hosts=("docker.io", "pypi.org", "files.pythonhosted.org"),
        ))
        for name, args in (
            ("fetch_public", {"url": "https://pypi.org/simple/"}),
            ("exec_cmd", {"argv": ["curl", "https://pypi.org"]}),
            ("exec_cmd", {"argv": ["cat", "/proc/1/environ"]}),
            ("edit_file", {"path": "tests/test_contract.py"}),
        ):
            with self.subTest(name=name), self.assertRaises(ToolError):
                guard.authorize(name, args)
        guard.authorize("exec_cmd", {"argv": ["wc", "-l", "input.csv"]})

    def test_docker_workspace_helper_refuses_symlinked_parent(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            link = root / "linked"
            other = root / "target"
            other.mkdir()
            try:
                link.symlink_to(other, target_is_directory=True)
            except (NotImplementedError, OSError):
                self.skipTest("The host cannot create symbolic links")
            with patch.object(_workspace, "ROOT", root):
                with self.assertRaisesRegex(ValueError, "symbolic links"):
                    _workspace.within_workspace("linked/example.txt")
