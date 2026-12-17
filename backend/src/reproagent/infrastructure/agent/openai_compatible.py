import asyncio
import json
from collections.abc import Sequence
from http.client import HTTPException
from ssl import SSLCertVerificationError
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import httpx

from .adapters import (
    AgentBackendError, AgentTurn, JSON, TransientModelError, model_stream, reported_token_count, transient_http_status,
)


ConnectionFailure = Literal[
    "auth_failed", "access_denied", "rate_limited", "timeout", "tls_failed", "unreachable",
    "model_not_found", "endpoint_not_found", "invalid_response", "provider_error",
]


class ModelConnectionError(AgentBackendError):
    def __init__(self, reason: ConnectionFailure, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _http_failure(error: HTTPError) -> ConnectionFailure:
    if error.code == 401:
        return "auth_failed"
    if error.code == 403:
        return "access_denied"
    if error.code == 429:
        return "rate_limited"
    if error.code in {408, 504}:
        return "timeout"
    if error.code in {400, 404}:
        try:
            payload = json.loads(error.read(4096))
            if payload["error"]["code"] == "model_not_found":
                return "model_not_found"
        except (KeyError, TypeError, ValueError, OSError, HTTPException):
            pass
    return "endpoint_not_found" if error.code == 404 else "provider_error"


def _network_failure(error) -> ConnectionFailure:
    cause = error.reason if isinstance(error, URLError) else error
    if isinstance(cause, TimeoutError):
        return "timeout"
    if isinstance(cause, SSLCertVerificationError):
        return "tls_failed"
    return "unreachable"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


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
    request = Request(base_url.rstrip("/") + "/models", headers=headers)
    local = urlsplit(base_url).hostname in {"localhost", "127.0.0.1", "::1"}
    opener = build_opener(_NoRedirect(), ProxyHandler({}) if local else ProxyHandler())
    try:
        with opener.open(request, timeout=10) as response:
            items = json.loads(response.read(2**20))["data"]
        if not isinstance(items, list):
            raise ValueError()
        return sorted({item["id"] for item in items if isinstance(item, dict)
                       and isinstance(item.get("id"), str) and 0 < len(item["id"]) <= 256
                       and item["id"].isprintable() and item["id"].strip() == item["id"]
                       and (not api_key or api_key not in item["id"])})[:1000]
    except HTTPError as exc:
        try:
            reason = _http_failure(exc)
        finally:
            exc.close()
        raise ModelConnectionError(reason, "Could not list models") from None
    except (OSError, HTTPException) as exc:
        raise ModelConnectionError(_network_failure(exc), "Could not list models") from None
    except (ValueError, TypeError, KeyError):
        raise ModelConnectionError("invalid_response", "Invalid model list") from None


class OpenAICompatibleModel:
    """Chat Completions transport. Function calls are returned for host dispatch."""

    def __init__(
        self, *, base_url: str, model: str, api_key: str | None = None,
        timeout: float = 60,
    ) -> None:
        validate_base_url(base_url)
        self._endpoint = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._api_key = api_key
        self._timeout = timeout

    async def complete(
        self, messages: Sequence[JSON], *, tools: Sequence[JSON] = ()
    ) -> AgentTurn:
        payload: JSON = {"model": self._model, "messages": list(messages)}
        if tools:
            payload["tools"] = list(tools)
        callback = model_stream.get()
        if callback and not tools:
            payload.update(stream=True, stream_options={"include_usage": True})
            return await self._stream(payload, callback)
        return await asyncio.to_thread(self._complete, payload)

    def _complete(self, payload: JSON) -> AgentTurn:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        request = Request(self._endpoint, json.dumps(payload).encode(), headers)
        try:
            # A loopback probe must never forward its bearer token through the host's HTTP proxy.
            local = urlsplit(self._endpoint).hostname in {"localhost", "127.0.0.1", "::1"}
            opener = build_opener(_NoRedirect(), ProxyHandler({}) if local else ProxyHandler())
            with opener.open(request, timeout=self._timeout) as response:
                body = json.load(response)
        except HTTPError as exc:
            try:
                reason = _http_failure(exc)
            finally:
                exc.close()
            raise ModelConnectionError(reason, f"Model endpoint returned HTTP {exc.code}") from None
        except (OSError, HTTPException) as exc:
            raise ModelConnectionError(_network_failure(exc), "Model endpoint connection failed") from None
        except (ValueError, UnicodeError):
            raise AgentBackendError("Model endpoint returned invalid JSON") from None

        return self._parse(body)

    def _parse(self, body: JSON) -> AgentTurn:
        usage = body.get("usage") if isinstance(body, dict) else None
        count = reported_token_count(usage.get("total_tokens")) if isinstance(usage, dict) else None
        try:
            choice = body["choices"][0]
            message = choice["message"]
            text = message.get("content")
            tool_calls = message.get("tool_calls") or []
        except (AttributeError, IndexError, KeyError, TypeError):
            raise AgentBackendError("Missing message in model response", total_tokens=count) from None

        if (
            choice.get("finish_reason") in {"length", "content_filter"}
            or (text is not None and not isinstance(text, str))
            or not isinstance(tool_calls, list)
            or not all(isinstance(call, dict) for call in tool_calls)
            or (text is None and not tool_calls)
        ):
            raise AgentBackendError("Model response did not contain a complete turn", total_tokens=count)
        reported = body.get("model")
        if (not isinstance(reported, str) or len(reported) > 256 or not reported.isprintable()
                or self._api_key and self._api_key in reported):
            reported = None
        return AgentTurn(text, tuple(tool_calls), total_tokens=count, reported_model=reported)


    async def _stream(self, payload: JSON, emit) -> AgentTurn:
        headers = {"Accept": "text/event-stream"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        local = urlsplit(self._endpoint).hostname in {"localhost", "127.0.0.1", "::1"}
        parts: list[str] = []
        usage, reported, finish = None, None, None
        done = False
        try:
            # A long reasoning stream is healthy while tokens are arriving. Comments
            # and heartbeat-only chunks must not keep a stalled turn alive forever.
            async with asyncio.timeout(self._timeout) as idle, httpx.AsyncClient(
                timeout=self._timeout, trust_env=not local, follow_redirects=False,
            ) as client, client.stream("POST", self._endpoint, json=payload, headers=headers) as response:
                response.raise_for_status()
                if "text/event-stream" not in response.headers.get("content-type", "").lower():
                    # Some compatible servers ignore stream=true.
                    body = json.loads(await response.aread())
                    result = self._parse(body)
                    message = body["choices"][0]["message"]
                    reasoning = message.get("reasoning_content") or message.get("reasoning")
                    if isinstance(reasoning, str) and reasoning:
                        emit("reasoning", reasoning)
                    return result
                async for data in _events(response):
                    if data == "[DONE]":
                        done = True
                        break
                    body = json.loads(data)
                    if "error" in body:
                        error = body["error"]
                        code = error.get("code") if isinstance(error, dict) else None
                        if transient_http_status(code) or code in ("rate_limit_exceeded", "server_error", "timeout"):
                            raise TransientModelError("Model service temporarily unavailable")
                        raise ValueError()
                    reported = body.get("model") or reported
                    usage = body.get("usage") or usage
                    if not body.get("choices"):
                        continue  # Usage-only tail.
                    choice = body["choices"][0]
                    finish = choice.get("finish_reason") or finish
                    delta = choice.get("delta") or {}
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                    content = delta.get("content")
                    if (isinstance(reasoning, str) and reasoning) or (isinstance(content, str) and content):
                        idle.reschedule(asyncio.get_running_loop().time() + self._timeout)
                    if isinstance(reasoning, str) and reasoning:
                        emit("reasoning", reasoning)
                    if isinstance(content, str) and content:
                        parts.append(content)
                        emit("content", content)
        except asyncio.CancelledError as exc:
            if isinstance(usage, dict):
                exc.model_total_tokens = reported_token_count(usage.get("total_tokens"))
            raise
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if transient_http_status(status):
                delay = exc.response.headers.get("Retry-After", "").strip()
                raise TransientModelError(
                    f"Model endpoint returned HTTP {status}",
                    retry_after=int(delay) if delay.isascii() and delay.isdigit() and len(delay) <= 6 else 0,
                ) from None
            raise AgentBackendError(f"Model endpoint returned HTTP {status}") from None
        except (httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError, TimeoutError) as exc:
            if isinstance(exc, httpx.ConnectError) and "CERTIFICATE_VERIFY_FAILED" in str(exc):
                raise AgentBackendError("Model TLS verification failed") from None
            count = reported_token_count(usage.get("total_tokens")) if isinstance(usage, dict) else None
            raise TransientModelError("Model stream interrupted", total_tokens=count) from None
        except (httpx.HTTPError, ValueError, AttributeError, TypeError, KeyError, IndexError):
            raise AgentBackendError("Model stream failed", partial_usage=True) from None
        if not done and not finish:
            raise TransientModelError("Incomplete model stream")
        if not parts:
            raise AgentBackendError("Missing model content", partial_usage=True)
        return self._parse({"usage": usage, "model": reported, "choices": [
            {"finish_reason": finish, "message": {"content": "".join(parts)}},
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
