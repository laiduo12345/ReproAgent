import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from email.utils import parsedate_to_datetime
from time import time
from reproagent.application.agents.errors import ContextWindowExceededError
import json
from collections.abc import Sequence
from typing import Literal
from urllib.parse import urlsplit

import httpx

from . import model_proxy
from .adapters import (
    AgentBackendError, AgentTurn, JSON, ToolCall, TransientModelError, chat_payload, model_stream, reported_token_count,
    transient_http_status,
)


ConnectionFailure = Literal[
    "auth_failed", "access_denied", "rate_limited", "timeout", "tls_failed", "unreachable",
    "model_not_found", "endpoint_not_found", "invalid_response", "provider_error",
]


class ModelConnectionError(AgentBackendError):
    def __init__(self, reason: ConnectionFailure, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _http_failure(status: int, body: bytes) -> ConnectionFailure:
    if status == 401:
        return "auth_failed"
    if status == 403:
        return "access_denied"
    if status == 429:
        return "rate_limited"
    if status in {408, 504}:
        return "timeout"
    if status in {400, 404}:
        try:
            payload = json.loads(body[:4096])
            if payload["error"]["code"] == "model_not_found":
                return "model_not_found"
        except (KeyError, TypeError, ValueError):
            pass
    return "endpoint_not_found" if status == 404 else "provider_error"


def _network_failure(error) -> ConnectionFailure:
    if isinstance(error, (TimeoutError, httpx.TimeoutException)):
        return "timeout"
    if isinstance(error, httpx.ConnectError) and "CERTIFICATE_VERIFY_FAILED" in str(error):
        return "tls_failed"
    return "unreachable"


def validate_base_url(base_url: str) -> None:
    url = urlsplit(base_url)
    if (
        url.scheme not in {"http", "https"} or not url.hostname
        or url.username is not None or url.query or url.fragment
    ):
        raise ValueError("Expected an HTTP(S) API base URL")
    if url.scheme == "http" and url.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Remote model endpoints require HTTPS")


def discover_models(base_url: str, api_key: str | None) -> list[str]:
    validate_base_url(base_url)
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    endpoint = base_url.rstrip("/") + "/models"
    try:
        with (model_proxy.resolve(endpoint).options() as options,
              httpx.Client(timeout=10, follow_redirects=False, **options) as client,
              client.stream("GET", endpoint, headers=headers) as response):
            body = bytearray()
            limit = 2**20 if response.is_success else 4096
            for part in response.iter_bytes(16384):
                body.extend(part)
                if len(body) >= limit:
                    break
            if not response.is_success:
                raise ModelConnectionError(_http_failure(response.status_code, body), "Could not list models")
            items = json.loads(body)["data"]
        if not isinstance(items, list):
            raise ValueError()
        return sorted({item["id"] for item in items if isinstance(item, dict)
                       and isinstance(item.get("id"), str) and 0 < len(item["id"]) <= 256
                       and item["id"].isprintable() and item["id"].strip() == item["id"]
                       and (not api_key or api_key not in item["id"])})[:1000]
    except (OSError, httpx.HTTPError, httpx.InvalidURL) as exc:
        raise ModelConnectionError(_network_failure(exc), "Could not list models") from None
    except (ValueError, TypeError, KeyError):
        raise ModelConnectionError("invalid_response", "Invalid model list") from None


def _calls(raw: object) -> tuple[ToolCall, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ValueError()
    calls = []
    seen = set()
    for item in raw:
        function = item["function"]
        call = ToolCall(item["id"], function["name"], function["arguments"])
        if (item.get("type", "function") != "function"
                or not isinstance(call.id, str) or not call.id.strip() or call.id in seen
                or not isinstance(call.name, str) or not call.name.strip()
                or not isinstance(call.arguments_json, str)):
            raise ValueError()
        seen.add(call.id)
        calls.append(call)
    return tuple(calls)


def _merge_calls(calls: dict[int, JSON], fragments: list[JSON]) -> bool:
    # Calls can be interleaved and even the function name can span multiple deltas.
    progress = False
    for fragment in fragments:
        index = fragment["index"]
        if type(index) is not int or index < 0 or fragment.get("type") not in (None, "function"):
            raise ValueError()
        call = calls.setdefault(index, {"id": "", "function": {"name": "", "arguments": ""}})
        function = fragment.get("function") or {}
        for target, source, key in (
            (call, fragment, "id"), (call["function"], function, "name"), (call["function"], function, "arguments"),
        ):
            value = source.get(key)
            if value is not None:
                target[key] += value
                progress |= bool(value)
    return progress


_clients = ContextVar("agent_clients", default=None)


@asynccontextmanager
async def model_session():
    """Share sockets only for the lifetime of this job or interactive turn."""
    async with AsyncExitStack() as stack:
        token = _clients.set((stack, {}))
        try:
            yield
        finally:
            _clients.reset(token)


def _retry_after(value):
    try:
        return int(value) if value.isdigit() else max(0, parsedate_to_datetime(value).timestamp() - time())
    except (ValueError, TypeError, OverflowError, OSError):
        return 0


class OpenAICompatibleModel:
    """Chat Completions transport. Function calls are returned for host dispatch."""

    def __init__(
        self, *, base_url: str, model: str, api_key: str | None = None,
        timeout: float = 180, probe: bool = False,
    ) -> None:
        validate_base_url(base_url)
        self._endpoint = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._api_key = api_key
        self._timeout = timeout
        self._probe = probe

    async def complete(
        self, messages: Sequence[JSON], *, tools: Sequence[JSON] = (), tool_choice: str | JSON | None = None,
    ) -> AgentTurn:
        payload = {"model": self._model, **chat_payload(messages, tools, tool_choice),
                   "stream": True, "stream_options": {"include_usage": True}}
        if self._probe:
            payload = {"model": self._model, **chat_payload(messages, tools, tool_choice)}
        emit = model_stream.get() or (lambda *_: None)
        async with AsyncExitStack() as own:
            stack, pool = _clients.get() or (own, {})
            if self not in pool:
                try:
                    route = await asyncio.to_thread(model_proxy.resolve, self._endpoint)
                    options = stack.enter_context(route.options())
                    pool[self] = await stack.enter_async_context(httpx.AsyncClient(
                        timeout=httpx.Timeout(self._timeout, connect=min(15, self._timeout)),
                        follow_redirects=False, **options,
                    ))
                except (OSError, ValueError, httpx.InvalidURL):
                    if self._probe:
                        raise ModelConnectionError("unreachable", "Model proxy unavailable") from None
                    raise TransientModelError("Model proxy unavailable") from None
            try:
                async with asyncio.timeout(1200):
                    return await self._stream(payload, emit, pool[self])
            except TimeoutError:
                raise TransientModelError("Model turn timed out") from None

    def _parse(self, body: JSON) -> AgentTurn:
        usage = body.get("usage") if isinstance(body, dict) else None
        count = reported_token_count(usage.get("total_tokens")) if isinstance(usage, dict) else None
        try:
            choice = body["choices"][0]
            message = choice["message"]
            text = message.get("content")
            reasoning = message.get("reasoning_content") or message.get("reasoning")
            finish = choice.get("finish_reason")
            # A truncated argument string is never safe to execute, even if it parses.
            incomplete = finish == "length" and bool(message.get("tool_calls"))
            tool_calls = () if incomplete else _calls(message.get("tool_calls"))
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            raise AgentBackendError("Invalid message in model response", total_tokens=count) from None

        if (
            finish == "content_filter"
            or (text is not None and not isinstance(text, str))
            or (choice.get("finish_reason") == "tool_calls" and not tool_calls)
            or (text is None and not tool_calls and finish != "length")
        ):
            raise AgentBackendError("Model response did not contain a complete turn", total_tokens=count)
        reported = body.get("model")
        if (not isinstance(reported, str) or len(reported) > 256 or not reported.isprintable()
                or self._api_key and self._api_key in reported):
            reported = None
        def metric(name, group=None):
            source = usage.get(group) if group and isinstance(usage, dict) else usage
            return reported_token_count(source.get(name)) if isinstance(source, dict) else None

        return AgentTurn(
            text, tool_calls, total_tokens=count, reported_model=reported,
            reasoning=reasoning if isinstance(reasoning, str) else None,
            finish_reason=finish or ("tool_calls" if tool_calls else None), incomplete_tool_calls=incomplete,
            prompt_tokens=metric("prompt_tokens"), completion_tokens=metric("completion_tokens"),
            cached_prompt_tokens=metric("cached_tokens", "prompt_tokens_details"),
            reasoning_tokens=metric("reasoning_tokens", "completion_tokens_details"),
        )

    async def _stream(self, payload: JSON, emit, client) -> AgentTurn:
        headers = {"Accept": "text/event-stream"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        parts: list[str] = []
        thoughts: list[str] = []
        calls: dict[int, JSON] = {}
        usage, reported, finish = None, None, None
        count = None
        done = False
        try:
            # A long reasoning stream is healthy while tokens are arriving. Comments
            # and heartbeat-only chunks must not keep a stalled turn alive forever.
            async with asyncio.timeout(self._timeout) as idle, client.stream(
                "POST", self._endpoint, json=payload, headers=headers,
            ) as response:
                if response.status_code >= 400:
                    status = response.status_code
                    raw = (await response.aread())[:4096].decode(errors="ignore").lower()
                    if self._probe:
                        reason = {401: "auth_failed", 403: "access_denied", 404: "endpoint_not_found",
                                  408: "timeout", 504: "timeout", 429: "rate_limited"}.get(status, "provider_error")
                        if status in (400, 404) and "model_not_found" in raw:
                            reason = "model_not_found"
                        raise ModelConnectionError(reason, f"Model endpoint returned HTTP {status}")
                    if status == 400 and any(x in raw for x in (
                        "context_length_exceeded", "maximum context length", "too many tokens", "context_window_exceeded",
                    )):
                        raise ContextWindowExceededError("Model context window exceeded")
                response.raise_for_status()
                if "text/event-stream" not in response.headers.get("content-type", "").lower():
                    # Some compatible servers ignore stream=true.
                    body = json.loads(await response.aread())
                    result = self._parse(body)
                    if result.reasoning:
                        emit("reasoning", result.reasoning)
                    return result
                async for data in _events(response):
                    if data == "[DONE]":
                        done = True
                        break
                    body = json.loads(data)
                    if isinstance(body.get("usage"), dict):
                        current = reported_token_count(body["usage"].get("total_tokens"))
                        usage = {**(usage or {}), **body["usage"]}
                        if current is not None:
                            count = current
                    if "error" in body:
                        error = body["error"]
                        code = error.get("code") if isinstance(error, dict) else None
                        if code in ("context_length_exceeded", "context_window_exceeded"):
                            raise ContextWindowExceededError("Model context window exceeded", total_tokens=count)
                        if transient_http_status(code) or code in ("rate_limit_exceeded", "server_error", "timeout"):
                            raise TransientModelError("Model service temporarily unavailable", total_tokens=count)
                        raise ValueError()
                    reported = body.get("model") or reported
                    if not body.get("choices"):
                        continue  # Usage-only tail.
                    choice = body["choices"][0]
                    finish = choice.get("finish_reason") or finish
                    delta = choice.get("delta") or {}
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                    content = delta.get("content")
                    progress = _merge_calls(calls, delta.get("tool_calls") or [])
                    if progress or (isinstance(reasoning, str) and reasoning) or (isinstance(content, str) and content):
                        idle.reschedule(asyncio.get_running_loop().time() + self._timeout)
                    if isinstance(reasoning, str) and reasoning:
                        thoughts.append(reasoning)
                        emit("reasoning", reasoning)
                    if isinstance(content, str) and content:
                        parts.append(content)
                        emit("content", content)
        except asyncio.CancelledError as exc:
            exc.model_total_tokens = count
            raise
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if transient_http_status(status):
                delay = exc.response.headers.get("Retry-After", "").strip()
                raise TransientModelError(
                    f"Model endpoint returned HTTP {status}",
                    retry_after=_retry_after(delay),
                ) from None
            raise AgentBackendError(f"Model endpoint returned HTTP {status}") from None
        except (httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ProxyError, TimeoutError) as exc:
            reason = _network_failure(exc)
            if reason == "tls_failed":
                raise ModelConnectionError("tls_failed", "Model TLS verification failed") from None
            if self._probe:
                raise ModelConnectionError(reason, "Model endpoint connection failed") from None
            raise TransientModelError("Model stream interrupted", total_tokens=count) from None
        except (httpx.HTTPError, ValueError, AttributeError, TypeError, KeyError, IndexError):
            raise AgentBackendError("Model stream failed", total_tokens=count, partial_usage=True) from None
        if not done and not finish:
            raise TransientModelError("Incomplete model stream", total_tokens=count)
        if finish != "length" and sorted(calls) != list(range(len(calls))):
            raise AgentBackendError("Incomplete tool calls", total_tokens=count, partial_usage=True)
        return self._parse({"usage": usage, "model": reported, "choices": [
            {"finish_reason": finish, "message": {
                "content": "".join(parts) if parts else None, "reasoning": "".join(thoughts) or None,
                "tool_calls": [calls[i] for i in sorted(calls)],
            }},
        ]})


async def _events(response: httpx.Response):
    lines = []
    async for line in response.aiter_lines():
        if not line and lines:
            yield "\n".join(lines)
            lines.clear()
        elif line.startswith("data:"):
            lines.append(line[5:].lstrip(" "))
    if lines:
        yield "\n".join(lines)
