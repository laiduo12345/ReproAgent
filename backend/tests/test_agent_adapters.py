import asyncio
import io
import json
import os
import unittest
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import patch
from urllib.error import HTTPError

import httpx

from reproagent.infrastructure.agent.adapters import AgentBackendError, ModelAgentBackend, TransientModelError, model_stream
from reproagent.infrastructure.agent.connection_check import check_connection
from reproagent.infrastructure.agent.openai_compatible import OpenAICompatibleModel
from reproagent.infrastructure.agent.runtime import ModelConfiguration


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


class ModelAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_text_backend_and_endpoint(self):
        model = OpenAICompatibleModel(
            base_url="https://models.example/custom/v1/", model="custom-model", api_key="fake-key",
        )
        with patch("httpx.AsyncHTTPTransport.handle_async_request", return_value=httpx.Response(200, content=
            b'{"choices":[{"message":{"content":"model reply"}}]}'
        )) as open_request:
            self.assertEqual((await ModelAgentBackend(model).run("hello")).text, "model reply")

        request = open_request.call_args.args[0]
        self.assertEqual(str(request.url), "https://models.example/custom/v1/chat/completions")
        self.assertEqual(request.headers["Authorization"], "Bearer fake-key")
        self.assertEqual(json.loads(request.content), {
            "model": "custom-model", "stream": True, "stream_options": {"include_usage": True}, "messages": [{"role": "user", "content": "hello"}],
        })

    async def test_function_call_round_trip(self):
        tool = {"type": "function", "function": {"name": "lookup"}}
        call = {
            "id": "call-1", "type": "function",
            "function": {"name": "lookup", "arguments": "{}"},
        }
        model = OpenAICompatibleModel(base_url="http://127.0.0.1:8000/v1", model="local")
        messages = [{"role": "user", "content": "hello"}]
        with patch("httpx.AsyncHTTPTransport.handle_async_request", return_value=httpx.Response(200, content=
            json.dumps({"choices": [{"message": {"content": None, "tool_calls": [call]}}]}).encode()
        )) as open_request:
            result = await model.complete(messages, tools=[tool])

        self.assertIsNone(result.text)
        self.assertEqual(result.tool_calls, (call,))
        self.assertEqual(json.loads(open_request.call_args.args[0].content)["tools"], [tool])

    async def test_json_tool_choice_and_usage_are_preserved_on_json_fallback(self):
        model = OpenAICompatibleModel(base_url="http://127.0.0.1/v1", model="fixture")
        tool = {"type": "function", "function": {"name": "lookup"}}
        example = {"id": "abc", "function": {"name": "lookup", "arguments": "{}"}}
        body = {"choices": [{"message": {"tool_calls": [example], "reasoning_content": "preview"}}],
                "usage": {"total_tokens": 21}}
        with patch("httpx.AsyncHTTPTransport.handle_async_request", return_value=httpx.Response(200, content=json.dumps(body).encode())) as send:
            result = await ModelAgentBackend(model).complete([], tools=[tool], tool_choice=tool)
        self.assertEqual(json.loads(send.call_args.args[0].content)["tool_choice"], tool)
        self.assertEqual((result.reasoning, result.tool_calls[0].name), ("preview", "lookup"))
        body["choices"][0]["message"]["tool_calls"].append(example)
        with patch("httpx.AsyncHTTPTransport.handle_async_request", return_value=httpx.Response(200, content=json.dumps(body).encode())):
            with self.assertRaises(AgentBackendError) as rejected:
                await model.complete([], tools=[tool])
        self.assertEqual(rejected.exception.total_tokens, 21)

    async def test_keeps_reported_usage_on_complete_and_truncated_turns(self):
        model = OpenAICompatibleModel(base_url="https://models.example/v1", model="custom")
        for raw, expected in ((13, 13), (0, 0), (None, None), (True, None), (-1, None), (2**63, None)):
            with self.subTest(raw=raw):
                choice = {"message": {"content": "reply"}, "finish_reason": "stop"}
                usage = {"total_tokens": raw}
                with patch("httpx.AsyncHTTPTransport.handle_async_request", return_value=httpx.Response(200, content=
                    json.dumps({"choices": [choice], "usage": usage}).encode()
                )):
                    self.assertEqual((await ModelAgentBackend(model).run("hello")).total_tokens, expected)

        detail = model._parse({"choices": [choice], "usage": {
            "prompt_tokens": 40, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 30},
            "completion_tokens_details": {"reasoning_tokens": 15},
        }})
        self.assertEqual((detail.prompt_tokens, detail.completion_tokens, detail.cached_prompt_tokens,
                          detail.reasoning_tokens), (40, 20, 30, 15))
        incomplete = model._parse({"choices": [{"finish_reason": "length", "message": {
            "tool_calls": [{"id": "x", "function": {"arguments": "{"}}],
        }}]})
        self.assertTrue(incomplete.incomplete_tool_calls)
        self.assertFalse(incomplete.tool_calls)

        choice["finish_reason"] = "length"
        with patch("httpx.AsyncHTTPTransport.handle_async_request", return_value=httpx.Response(200, content=
            json.dumps({"choices": [choice], "usage": {"total_tokens": 33}}).encode()
        )):
            turn = await ModelAgentBackend(model).run("hello")
            self.assertEqual((turn.finish_reason, turn.total_tokens), ("length", 33))

    async def test_http_error_omits_provider_body(self):
        model = OpenAICompatibleModel(base_url="https://models.example/v1", model="custom")
        failure = httpx.Response(401, content=b"sensitive details")
        with patch("httpx.AsyncHTTPTransport.handle_async_request", return_value=failure):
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
            config = ModelConfiguration("openai-compatible", f"http://127.0.0.1:{port}/v1", "fixture", "secret-key")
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
