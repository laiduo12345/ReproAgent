import asyncio
import io
import json
import os
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from reproagent.infrastructure.agent.adapters import AgentBackendError, ModelAgentBackend
from reproagent.infrastructure.agent.codex import CodexAppServerClient, _windows_codex_executable
from reproagent.infrastructure.agent.openai_compatible import OpenAICompatibleModel


def fake_codex_server():
    def receive():
        return json.loads(sys.stdin.readline())

    def send(**message):
        print(json.dumps(message), flush=True)

    def respond(request, **result):
        send(id=request["id"], result=result)

    def notify(method, **params):
        send(method=method, params=params)

    request = receive()
    assert request["method"] == "initialize"
    respond(request)
    assert receive() == {"method": "initialized"}
    request = receive()
    assert request["method"] == "thread/start"
    assert request["params"]["ephemeral"]
    assert request["params"]["sandbox"] == "read-only"
    assert request["params"]["model"] == "test-model"
    respond(request, thread={"id": "thread-1"})

    request = receive()
    assert request["method"] == "turn/start"
    assert request["params"]["threadId"] == "thread-1"
    prompt = request["params"]["input"][0]["text"]
    if prompt == "check environment":
        assert all("fixture-key" not in value for value in os.environ.values())
    if prompt == "rpc error":
        send(id=request["id"], error={"code": -32602, "message": "ignored"})
        return
    ids = {"threadId": "thread-1", "turnId": "turn-1"}
    notify("item/started", **ids, item={"type": "agentMessage"})
    respond(request, turn={"id": "turn-1"})

    send(id=9, method="item/commandExecution/requestApproval", params=ids)
    expected_decision = "accept" if prompt == "approve" else "decline"
    assert receive() == {"id": 9, "result": {"decision": expected_decision}}
    send(id=10, method="item/fileChange/requestApproval", params={**ids, "turnId": "other"})
    assert receive() == {"id": 10, "result": {"decision": "decline"}}
    if prompt == "eof":
        return

    notify("item/completed", **ids, item={
        "type": "agentMessage", "phase": "commentary", "text": "progress message",
    })
    notify("item/completed", **ids, item={
        "type": "agentMessage", "phase": "final_answer", "text": "mock reply",
    })
    if prompt in {"usage", "failed usage"}:
        for total, turn_id in ((7, "turn-1"), (19, "turn-1"), (999, "other"), (True, "turn-1")):
            notify("thread/tokenUsage/updated", threadId="thread-1", turnId=turn_id,
                   tokenUsage={"total": {"totalTokens": total}, "last": {"totalTokens": 5}})
    status = "failed" if prompt == "failed usage" else "completed"
    notify("turn/completed", threadId="thread-1", turn={"id": "turn-1", "status": status})
    assert sys.stdin.readline() == ""
    if prompt == "stuck exit":
        time.sleep(30)


class WindowsCodexExecutableTests(unittest.TestCase):
    def test_resolves_npm_launcher_to_native_binary(self):
        layouts = (
            ("codex.cmd", "node_modules/@openai/codex/node_modules", "AMD64", "x64", "x86_64"),
            ("node_modules/.bin/codex.cmd", "node_modules", "ARM64", "arm64", "aarch64"),
        )
        for launcher_path, modules_path, host_arch, package_arch, target_arch in layouts:
            with self.subTest(launcher=launcher_path), TemporaryDirectory() as folder:
                root = Path(folder)
                launcher = root / launcher_path
                launcher.parent.mkdir(parents=True, exist_ok=True)
                launcher.touch()
                binary = (
                    root / modules_path / "@openai" / f"codex-win32-{package_arch}" / "vendor"
                    / f"{target_arch}-pc-windows-msvc" / "bin" / "codex.exe"
                )
                binary.parent.mkdir(parents=True, exist_ok=True)
                binary.touch()
                with (
                    patch("reproagent.infrastructure.agent.codex.shutil.which", return_value=str(launcher)),
                    patch("reproagent.infrastructure.agent.codex.machine", return_value=host_arch),
                ):
                    self.assertEqual(_windows_codex_executable("codex"), str(binary))
                    self.assertEqual(_windows_codex_executable(str(launcher)), str(binary))

    def test_uses_native_executable_on_path_when_shim_has_no_package(self):
        with TemporaryDirectory() as folder:
            shim = str(Path(folder) / "codex.cmd")
            binary = str(Path(folder) / "codex.exe")
            with patch("reproagent.infrastructure.agent.codex.shutil.which", side_effect=[shim, binary]):
                self.assertEqual(_windows_codex_executable("codex"), binary)


class CodexAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        start = asyncio.create_subprocess_exec

        async def start_mock(*args, **kwargs):
            self.assertIn("shell_environment_policy.inherit=none", args)
            self.process = await start(sys.executable, str(Path(__file__).resolve()), "--fake-codex", **kwargs)
            return self.process

        patcher = patch("asyncio.create_subprocess_exec", side_effect=start_mock)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_reports_one_turn_cumulative_usage_and_preserves_it_on_failure(self):
        client = CodexAppServerClient(executable=sys.executable, model="test-model")
        self.assertEqual((await client.run("usage")).total_tokens, 19)
        self.assertIsNone((await client.run("decline")).total_tokens)
        with self.assertRaises(AgentBackendError) as rejected:
            await client.run("failed usage")
        self.assertEqual(rejected.exception.total_tokens, 19)

    async def test_items_and_approval(self):
        events = []
        approvals = []

        async def approve(method, params):
            approvals.append((method, params["turnId"]))
            return "accept"

        client = CodexAppServerClient(
            executable=sys.executable, model="test-model", on_item=lambda method, params: events.append(method),
            on_approval=approve,
        )
        self.assertEqual((await client.run("approve")).text, "mock reply")
        self.assertEqual(events, ["item/started", "item/completed", "item/completed"])
        self.assertEqual(approvals, [("item/commandExecution/requestApproval", "turn-1")])

    async def test_codex_child_does_not_inherit_compatible_model_keys(self):
        values = {
            "REPROAGENT_MODEL_API_KEY": "shared-fixture-key",
            "REPROAGENT_RESEARCH_MODEL_API_KEY": "research-fixture-key",
            "REPROAGENT_EXECUTION_MODEL_API_KEY": "execution-fixture-key",
        }
        with patch.dict(os.environ, values):
            client = CodexAppServerClient(executable=sys.executable, model="test-model")
            self.assertEqual((await client.run("check environment")).text, "mock reply")

    async def test_default_denies_and_finishes(self):
        client = CodexAppServerClient(executable=sys.executable, model="test-model")
        self.assertEqual((await client.run("decline")).text, "mock reply")
        self.assertEqual(self.process.returncode, 0)

    async def test_kills_server_that_does_not_exit_after_stdin_closes(self):
        client = CodexAppServerClient(executable=sys.executable, model="test-model")
        with patch("reproagent.infrastructure.agent.codex._SHUTDOWN_GRACE_SECONDS", 0.1):
            result = await asyncio.wait_for(client.run("stuck exit"), timeout=5)
        self.assertEqual(result.text, "mock reply")
        self.assertNotIn(self.process.returncode, (None, 0))

    async def test_rpc_error(self):
        with self.assertRaisesRegex(AgentBackendError, "turn/start.*-32602"):
            await CodexAppServerClient(executable=sys.executable, model="test-model").run("rpc error")

    async def test_eof(self):
        with self.assertRaisesRegex(AgentBackendError, "exited"):
            await CodexAppServerClient(executable=sys.executable, model="test-model").run("eof")

    async def test_timeout_during_approval(self):
        async def wait_for_approval(method, params):
            await asyncio.Event().wait()

        client = CodexAppServerClient(
            executable=sys.executable, model="test-model", timeout=1, on_approval=wait_for_approval,
        )
        with self.assertRaisesRegex(AgentBackendError, "timed out"):
            await client.run("approve")


class ModelAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_text_backend_and_endpoint(self):
        model = OpenAICompatibleModel(
            base_url="https://models.example/custom/v1/", model="custom-model", api_key="fake-key",
        )
        with patch("urllib.request.OpenerDirector.open", return_value=io.BytesIO(
            b'{"choices":[{"message":{"content":"model reply"}}]}'
        )) as open_request:
            self.assertEqual((await ModelAgentBackend(model).run("hello")).text, "model reply")

        request = open_request.call_args.args[0]
        self.assertEqual(request.full_url, "https://models.example/custom/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer fake-key")
        self.assertEqual(json.loads(request.data), {
            "model": "custom-model", "messages": [{"role": "user", "content": "hello"}],
        })

    async def test_function_call_round_trip(self):
        tool = {"type": "function", "function": {"name": "lookup"}}
        call = {
            "id": "call-1", "type": "function",
            "function": {"name": "lookup", "arguments": "{}"},
        }
        model = OpenAICompatibleModel(base_url="http://127.0.0.1:8000/v1", model="local")
        messages = [{"role": "user", "content": "hello"}]
        with patch("urllib.request.OpenerDirector.open", return_value=io.BytesIO(
            json.dumps({"choices": [{"message": {"content": None, "tool_calls": [call]}}]}).encode()
        )) as open_request:
            result = await model.complete(messages, tools=[tool])

        self.assertIsNone(result.text)
        self.assertEqual(result.tool_calls, (call,))
        self.assertEqual(json.loads(open_request.call_args.args[0].data)["tools"], [tool])

    async def test_keeps_reported_usage_on_complete_and_truncated_turns(self):
        model = OpenAICompatibleModel(base_url="https://models.example/v1", model="custom")
        for raw, expected in ((13, 13), (0, 0), (None, None), (True, None), (-1, None), (2**63, None)):
            with self.subTest(raw=raw):
                choice = {"message": {"content": "reply"}, "finish_reason": "stop"}
                usage = {"total_tokens": raw}
                with patch("urllib.request.OpenerDirector.open", return_value=io.BytesIO(
                    json.dumps({"choices": [choice], "usage": usage}).encode()
                )):
                    self.assertEqual((await ModelAgentBackend(model).run("hello")).total_tokens, expected)

        choice["finish_reason"] = "length"
        with patch("urllib.request.OpenerDirector.open", return_value=io.BytesIO(
            json.dumps({"choices": [choice], "usage": {"total_tokens": 33}}).encode()
        )):
            with self.assertRaises(AgentBackendError) as rejected:
                await ModelAgentBackend(model).run("hello")
            self.assertEqual(rejected.exception.total_tokens, 33)

    async def test_http_error_omits_provider_body(self):
        model = OpenAICompatibleModel(base_url="https://models.example/v1", model="custom")
        failure = HTTPError("", 401, "Unauthorized", {}, io.BytesIO(b"sensitive details"))
        with patch("urllib.request.OpenerDirector.open", side_effect=failure):
            with self.assertRaisesRegex(AgentBackendError, "^Model endpoint returned HTTP 401$"):
                await ModelAgentBackend(model).run("hello")


if __name__ == "__main__" and sys.argv[1:] == ["--fake-codex"]:
    fake_codex_server()
