import asyncio
import json
from collections.abc import Sequence
from http.client import HTTPException
from ssl import SSLCertVerificationError
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .adapters import AgentBackendError, AgentTurn, JSON, reported_token_count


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
