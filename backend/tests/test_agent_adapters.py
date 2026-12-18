import asyncio
import io
import json
import os
import sys
import time
import unittest
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch
from urllib.error import HTTPError

import httpx

from reproagent.infrastructure.agent.adapters import AgentBackendError, ModelAgentBackend, TransientModelError, model_stream
from reproagent.infrastructure.agent.codex import CodexAppServerClient, LoginRequired, _windows_codex_executable
from reproagent.infrastructure.agent.connection_check import check_connection
from reproagent.infrastructure.agent.openai_compatible import OpenAICompatibleModel
from reproagent.infrastructure.agent.runtime import ModelConfiguration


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
    if request["method"] == "account/read":
        respond(request, requiresOpenaiAuth=True, account={"type": "chatgpt"})
        request = receive()
    assert request["method"] == "thread/start"
    assert request["params"]["ephemeral"]
    assert request["params"]["sandbox"] == "read-only"
    assert request["params"]["model"] == "test-model"
    proposals = request["params"].get("approvalsReviewer") == "user"
    if proposals:
        assert request["params"]["approvalPolicy"] == "on-request"
        assert request["params"]["cwd"] == os.getcwd()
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

    if prompt in {"stream", "stream stop"}:
        notify("item/started", **ids, item={"id": "c", "type": "agentMessage", "phase": "commentary"})
        notify("item/agentMessage/delta", **ids, itemId="c", delta="checking")
        notify("item/completed", **ids, item={"id": "c", "type": "agentMessage",
                                               "phase": "commentary", "text": "checking"})
        notify("item/reasoning/summaryTextDelta", **ids, itemId="s", delta="summary")
        notify("item/reasoning/textDelta", **ids, itemId="s", delta="hidden")
        notify("item/agentMessage/delta", **{**ids, "turnId": "other"}, itemId="a", delta="wrong")
        notify("item/agentMessage/delta", **ids, itemId="a", delta="one")
        if prompt == "stream stop":
            stop = receive()
            assert stop["method"] == "turn/interrupt" and stop["params"] == ids
            return
        notify("item/agentMessage/delta", **ids, itemId="a", delta=" two")
        notify("item/completed", **ids, item={"id": "a", "type": "agentMessage",
                                               "phase": "final_answer", "text": "one two"})
        notify("turn/completed", threadId="thread-1", turn={"id": "turn-1", "status": "completed"})
        return

    if proposals:
        file = prompt.startswith("file")
        kind = "fileChange" if file else "commandExecution"
        item = {"type": kind, "id": "item-1", "status": "inProgress"}
        params = {**ids, "itemId": item["id"]}
        if file:
            path = "../x" if prompt == "file escape" else "src/new.py"
            item["changes"] = [{"path": os.getcwd() + "/" + path, "kind": {"type": "add"}, "diff": "pass\n"}]
            if prompt == "file grant":
                params["grantRoot"] = os.getcwd()
        else:
            command = "python -I -B -m ast ./sample.py"
            if prompt == "compound":
                command += " && exit"
            params.update(command=f"/bin/bash -lc '{command}'", cwd=os.getcwd())
            item.update(command=params["command"], cwd=params["cwd"])
            if prompt == "mismatch":
                params["command"] = "other"
            if prompt == "network":
                params["networkApprovalContext"] = {}
            if prompt == "missing":
                params["itemId"] = "not-started"
        notify("item/started", **ids, item=item)
        notify("thread/tokenUsage/updated", **ids, tokenUsage={"total": {"totalTokens": 17}})
        send(id=9, method=f"item/{kind}/requestApproval", params=params)
        assert receive() == {"id": 9, "result": {"decision": "cancel"}}
        notify("turn/completed", threadId="thread-1", turn={"id": "turn-1", "status": "interrupted"})
        return

    if prompt in ("overload", "forbidden"):
        status = 503 if prompt == "overload" else 403
        notify("turn/completed", threadId="thread-1", turn={
            "id": "turn-1", "status": "failed",
            "error": {"codexErrorInfo": {"responseStreamDisconnected": {"httpStatusCode": status}}},
        })
        return

    if prompt == "expired":
        notify("turn/completed", threadId="thread-1", turn={
            "id": "turn-1", "status": "failed",
            "error": {"codexErrorInfo": "unauthorized", "message": "private refresh failure"},
        })
        return

    if prompt in ("wait", "disconnect"):
        for count in (12, 37):
            notify("thread/tokenUsage/updated", **ids, tokenUsage={"total": {"totalTokens": count}})
        if prompt == "disconnect":
            return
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


class StreamingChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_interleaved_function_calls_match_nonstreaming_without_previewing_arguments(self):
        model = OpenAICompatibleModel(base_url="http://127.0.0.1/v1", model="local")
        tools = [{"type": "function", "function": {"name": "lookup"}}]
        events = []
        token = model_stream.set(lambda *item: events.append(item))
        self.addCleanup(model_stream.reset, token)
        chunks = [
            {"choices": [{"delta": {"reasoning_content": "计划", "tool_calls": [
                {"index": 1, "id": "b", "type": "function", "function": {"name": "look", "arguments": "{"}},
                {"index": 0, "id": "a", "function": {"name": "lookup", "arguments": "{\"q\":"}},
            ]}}]},
            {"choices": [{"delta": {"reasoning": "检索", "tool_calls": [
                {"index": 0, "function": {"arguments": "\"private\"}"}},
                {"index": 1, "function": {"name": "up", "arguments": "}"}},
            ]}, "finish_reason": "tool_calls"}]},
            {"choices": [], "usage": {"total_tokens": 37}, "model": "reported"},
        ]
        wire = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
        with patch("httpx.AsyncHTTPTransport.handle_async_request") as transport:
            transport.return_value = httpx.Response(200, headers={"content-type": "text/event-stream"}, text=wire)
            turn = await model.complete([], tools=tools, tool_choice=tools[0])
            sent = json.loads(transport.call_args.args[-1].content)
            self.assertTrue(sent["stream"])
            self.assertEqual((sent["tools"], sent["tool_choice"]), (tools, tools[0]))
            self.assertEqual(events, [("reasoning", "计划"), ("reasoning", "检索")])
            self.assertEqual((turn.text, turn.reasoning, turn.total_tokens, turn.reported_model),
                             (None, "计划检索", 37, "reported"))
            self.assertEqual([(c.id, c.name, json.loads(c.arguments_json)) for c in turn.tool_calls],
                             [("a", "lookup", {"q": "private"}), ("b", "lookup", {})])
            full = {**chunks[-1], "choices": [{"message": {
                "reasoning": "计划检索", "tool_calls": [dict(c) for c in turn.tool_calls],
            }}]}
            transport.return_value = httpx.Response(200, json=full)
            self.assertEqual(await model.complete([], tools=tools), turn)

    async def test_interrupted_or_malformed_tool_stream_never_returns_partial_calls(self):
        model = OpenAICompatibleModel(base_url="http://127.0.0.1/v1", model="local")
        token = model_stream.set(lambda *_: None)
        self.addCleanup(model_stream.reset, token)
        call = {"index": 0, "id": "id", "function": {"name": "modify", "arguments": "{}"}}
        for calls, tail in [
            ([call], ""), ([call], "data: {broken}\n\n"),
            ([call], 'data: {"error":{"code":503}}\n\n'),
            ([{**call, "index": -1}], "data: [DONE]\n\n"),
            ([call, {**call, "index": 1}], "data: [DONE]\n\n"),
        ]:
            chunk = {"choices": [{"delta": {"tool_calls": calls}}], "usage": {"total_tokens": 19}}
            with self.subTest(calls=calls, tail=tail), patch("httpx.AsyncHTTPTransport.handle_async_request") as send:
                send.return_value = httpx.Response(200, headers={"content-type": "text/event-stream"},
                                                   text=f"data: {json.dumps(chunk)}\n\n{tail}")
                with self.assertRaises(AgentBackendError) as caught:
                    await model.complete([], tools=[{}])
                self.assertEqual(caught.exception.total_tokens, 19)

    async def test_slow_healthy_stream_outlives_idle_timeout_and_only_transient_failures_can_retry(self):
        class SlowStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                for chunk in ("a", "b", "c", "d"):
                    await asyncio.sleep(0.08)
                    yield b'data: ' + json.dumps({"choices": [{"delta": {"content": chunk}}]}).encode() + b'\n\n'
                yield b'data: [DONE]\n\n'

        model = OpenAICompatibleModel(base_url="http://127.0.0.1/v1", model="local", timeout=0.24)
        token = model_stream.set(lambda *_: None)
        self.addCleanup(model_stream.reset, token)
        with patch("httpx.AsyncHTTPTransport.handle_async_request") as transport:
            transport.return_value = httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                                    stream=SlowStream())
            self.assertEqual((await model.complete([])).text, "abcd")
            for status in (401, 403, 400, 408, 429, 502, 503, 504):
                transport.return_value = httpx.Response(status, headers={"Retry-After": "4"})
                with self.assertRaises(AgentBackendError) as caught:
                    await model.complete([])
                self.assertEqual(isinstance(caught.exception, TransientModelError), status >= 408)
                if status == 429:
                    self.assertEqual(caught.exception.retry_after, 4)
            transport.side_effect = httpx.ReadTimeout("stalled")
            with self.assertRaises(TransientModelError):
                await model.complete([])

    async def test_compatible_deltas_usage_and_cancel_during_wait(self):
        sent, events = [], []
        waiting, disconnected = asyncio.Event(), asyncio.Event()

        async def endpoint(reader, writer):
            try:
                head = await reader.readuntil(b"\r\n\r\n")
                length = next(int(h.split(b":")[1]) for h in head.lower().splitlines()
                              if h.startswith(b"content-length:"))
                body = json.loads(await reader.readexactly(length))
                sent.append(body)
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n")
                for field, value in (("reasoning_content", "概要"), ("reasoning", "补充"), ("content", "回"),
                                     ("content", "答")):
                    chunk = {"choices": [{"delta": {field: value}}]}
                    data = ("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode()
                    split = data.index(value.encode()) + 1
                    writer.write(data[:split])
                    await writer.drain()
                    writer.write(data[split:])
                if len(sent) == 2:
                    waiting.set()
                    await reader.read()
                    disconnected.set()
                    return
                writer.write(b'data: {"choices":[],"usage":{"total_tokens":42}}\n\ndata: [DONE]\n\n')
                await writer.drain()
            finally:
                writer.close()

        server = await asyncio.start_server(endpoint, "127.0.0.1", 0)
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        model = OpenAICompatibleModel(base_url=url, model="fixture")
        token = model_stream.set(lambda key, value: events.append((key, value)))
        try:
            async with server:
                turn = await model.complete([])
                self.assertTrue(sent[0]["stream"])
                self.assertEqual((turn.text, turn.total_tokens), ("回答", 42))
                self.assertEqual(events, [("reasoning", "概要"), ("reasoning", "补充"),
                                          ("content", "回"), ("content", "答")])
                pending = asyncio.create_task(model.complete([]))
                await asyncio.wait_for(waiting.wait(), 5)
                pending.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await pending
                await asyncio.wait_for(disconnected.wait(), 5)
        finally:
            model_stream.reset(token)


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

    async def test_public_delta_routing_deduplicates_completed_items_and_interrupts(self):
        client = CodexAppServerClient(executable=sys.executable, model="test-model")
        events = []
        first = asyncio.Event()

        def emit(kind, value):
            events.append((kind, value))
            if kind == "content":
                first.set()

        token = model_stream.set(emit)
        try:
            self.assertEqual((await client.run("stream")).text, "one two")
            self.assertEqual(events, [("reasoning", "checking"), ("reasoning", "summary"),
                                      ("content", "one"), ("content", " two")])
            first.clear()
            pending = asyncio.create_task(client.run("stream stop"))
            await asyncio.wait_for(first.wait(), 5)
            pending.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await pending
            self.assertEqual(self.process.returncode, 0)
        finally:
            model_stream.reset(token)

    async def test_reports_one_turn_cumulative_usage_and_preserves_it_on_failure(self):
        client = CodexAppServerClient(executable=sys.executable, model="test-model")
        self.assertEqual((await client.run("usage")).total_tokens, 19)
        self.assertIsNone((await client.run("decline")).total_tokens)
        with self.assertRaises(AgentBackendError) as rejected:
            await client.run("failed usage")
        self.assertEqual(rejected.exception.total_tokens, 19)

    async def test_sandbox_proposals_cancel_host_and_require_an_exact_started_item(self):
        client = CodexAppServerClient(executable=sys.executable, model="test-model", sandbox_proposals=True)
        command = await client.run("command")
        self.assertEqual(command.proposal.argv, ("python", "-I", "-B", "-m", "ast", "./sample.py"))
        self.assertEqual(command.total_tokens, 17)
        addition = await client.run("file")
        self.assertIn("+++ b/src/new.py\n", addition.proposal.patch)
        self.assertTrue(addition.proposal.patch.endswith("+pass\n"))
        self.assertIsNone(addition.text)
        for case in ("file escape", "file grant", "network", "mismatch", "missing", "compound"):
            with self.subTest(case=case), self.assertRaisesRegex(AgentBackendError, "Unsupported Codex"):
                await client.run(case)

    async def test_codex_retry_classification_uses_structured_failure_codes(self):
        client = CodexAppServerClient(executable=sys.executable, model="test-model")
        with self.assertRaises(TransientModelError):
            await client.run("overload")
        with self.assertRaises(AgentBackendError) as denied:
            await client.run("forbidden")
        self.assertNotIsInstance(denied.exception, TransientModelError)

    async def test_signed_in_account_can_still_fail_auth_during_turn(self):
        client = CodexAppServerClient(executable=sys.executable, model="test-model", check_login=True)
        with self.assertRaises(LoginRequired) as failure:
            await client.run("expired")
        self.assertNotIn("private refresh failure", str(failure.exception))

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
            # Start the timeout after the child has reported usage. Starting the
            # interpreter on a mounted Windows checkout can itself take a second.
            async with asyncio.timeout(0.01):
                await asyncio.Event().wait()

        client = CodexAppServerClient(
            executable=sys.executable, model="test-model", timeout=15, on_approval=wait_for_approval,
        )
        with self.assertRaisesRegex(AgentBackendError, "timed out") as stopped:
            await client.run("wait")
        self.assertEqual(stopped.exception.total_tokens, 37)
        self.assertTrue(stopped.exception.partial_usage)
        with self.assertRaisesRegex(AgentBackendError, "exited") as disconnected:
            await client.run("disconnect")
        self.assertEqual(disconnected.exception.total_tokens, 37)

    async def test_cancellation_settles_last_usage_once(self):
        from reproagent.api.main import create_app
        from reproagent.infrastructure.agent.metering import MeteredModel
        from reproagent.infrastructure.agent.outbound import TaskModel
        from fastapi.testclient import TestClient
        from types import SimpleNamespace

        waiting = asyncio.Event()

        async def wait_for_approval(method, params):
            waiting.set()
            await asyncio.Event().wait()

        client = CodexAppServerClient(executable=sys.executable, model="test-model", on_approval=wait_for_approval)
        with TemporaryDirectory() as folder:
            database = Path(folder) / "tasks.db"
            with TestClient(create_app(database)) as api:
                task = api.post("/api/tasks", json={}).json()["id"]
                policy = SimpleNamespace(database=database, reserve=lambda task_id: None)
                turn = asyncio.create_task(MeteredModel(TaskModel(client, policy, task)).run("wait"))
                await asyncio.wait_for(waiting.wait(), 10)
                turn.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await turn
                bill = api.get(f"/api/tasks/{task}/budget").json()
                charge, = bill["charges"]
                self.assertEqual(charge["status"], "settled")
                self.assertIn("中断", charge["estimate_basis"])
                self.assertEqual(bill["used"]["tokens"], 37)
                self.assertEqual(bill["reserved"]["tokens"], 0)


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

    async def test_json_tool_choice_and_usage_are_preserved_on_nonstreaming_path(self):
        model = OpenAICompatibleModel(base_url="http://127.0.0.1/v1", model="fixture")
        tool = {"type": "function", "function": {"name": "lookup"}}
        example = {"id": "abc", "function": {"name": "lookup", "arguments": "{}"}}
        body = {"choices": [{"message": {"tool_calls": [example], "reasoning_content": "preview"}}],
                "usage": {"total_tokens": 21}}
        with patch("urllib.request.OpenerDirector.open", return_value=io.BytesIO(json.dumps(body).encode())) as send:
            result = await ModelAgentBackend(model).complete([], tools=[tool], tool_choice=tool)
        self.assertEqual(json.loads(send.call_args.args[0].data)["tool_choice"], tool)
        self.assertEqual((result.reasoning, result.tool_calls[0].name), ("preview", "lookup"))
        body["choices"][0]["message"]["tool_calls"].append(example)
        with patch("urllib.request.OpenerDirector.open", return_value=io.BytesIO(json.dumps(body).encode())):
            with self.assertRaises(AgentBackendError) as rejected:
                await model.complete([], tools=[tool])
        self.assertEqual(rejected.exception.total_tokens, 21)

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


class ModelConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_probe_requires_matching_consent_and_redacts_provider_responses(self):
        requests = []
        responses = iter([
            (200, b'{"choices":[{"message":{"content":"sensitive response"}}]}'),
            (401, b'{"error":{"message":"sensitive response"}}'),
            (404, b'{"error":{"code":"model_not_found","message":"sensitive response"}}'),
            (404, b'{"error":{"message":"sensitive response"}}'),
            (200, b'{"unexpected":"sensitive response"}'),
        ])

        class Receiver(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                requests.append((self.path, self.headers["Authorization"], json.loads(body)))
                status, response = next(responses)
                self.send_response(status)
                self.end_headers()
                self.wfile.write(response)

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.03})
            thread.start()
            port = server.server_port
            config = ModelConfiguration("openai-compatible", f"http://127.0.0.1:{port}/v1", "fixture", None, "secret-key")
            try:
                with patch.dict(os.environ, {"NO_PROXY": "127.0.0.1"}):
                    notice = await check_connection("research", config)
                    self.assertEqual(notice.result, "outbound_consent_required")
                    self.assertIn(f"127.0.0.1:{port}", notice.message)
                    self.assertIn("ping", notice.message)
                    results = [
                        await check_connection("execution", config, consent=notice.scope),
                        await check_connection("research", replace(config, model="changed"), consent=notice.scope),
                        await check_connection("research", replace(config, base_url=config.base_url + "/new"),
                                               consent=notice.scope),
                    ]
                    self.assertEqual([result.result for result in results], ["outbound_denied"] * 3)
                    self.assertEqual(requests, [])
                    for expected in ("connected", "auth_failed", "model_not_found", "endpoint_not_found", "invalid_response"):
                        with self.subTest(expected=expected):
                            result = await check_connection("research", config, consent=notice.scope)
                            self.assertEqual(result.result, expected)
                            self.assertNotIn("sensitive response", result.message)
                            self.assertNotIn("secret-key", result.message)
                    self.assertEqual(requests, [
                        ("/v1/chat/completions", "Bearer secret-key",
                         {"model": "fixture", "messages": [{"role": "user", "content": "ping"}]}),
                    ] * 5)
            finally:
                await asyncio.to_thread(server.shutdown)
                thread.join()

        with patch.dict(os.environ, {"NO_PROXY": "127.0.0.1"}):
            stopped = await check_connection("research", config, consent=notice.scope)
        self.assertEqual(stopped.result, "unreachable")

    async def test_codex_is_explicitly_unsupported_by_compatible_probe(self):
        config = ModelConfiguration("codex", "", "", "codex", None)
        self.assertEqual((await check_connection("execution", config)).result, "unsupported_provider")


if __name__ == "__main__" and sys.argv[1:] == ["--fake-codex"]:
    fake_codex_server()
