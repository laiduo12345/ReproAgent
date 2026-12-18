"""Service access is independent of model credentials and per-task consent."""

from hashlib import sha256
from hmac import compare_digest
from os import getenv
from pathlib import Path
import re
from urllib.parse import urlsplit

from fastapi import FastAPI
from starlette.datastructures import Headers
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from reproagent.infrastructure.agent.runtime import RuntimeConfigurationError


_LOCAL_ORIGINS = {
    f"http://{host}:{port}" for host in ("127.0.0.1", "localhost", "[::1]") for port in (5173, 8010)
}


def _valid_origin(origin: str) -> bool:
    if not origin.isascii() or not origin.isprintable() or any(c in origin for c in " *?#@\\"):
        return False
    try:
        parsed = urlsplit(origin)
        if (not parsed.hostname or parsed.port == 0 or parsed.path or parsed.netloc.endswith(":")
                or origin != f"{parsed.scheme}://{parsed.netloc}"):
            return False
    except ValueError:
        return False
    if parsed.scheme == "http":
        return parsed.hostname in {"localhost", "127.0.0.1", "::1", "tauri.localhost"}
    return parsed.scheme in {"https", "chrome-extension", "tauri"}


def _token_digest() -> bytes | None:
    mode = getenv("REPROAGENT_ACCESS_MODE", "local")
    filename = getenv("REPROAGENT_API_TOKEN_FILE")
    if mode == "local" and filename is None:
        return None
    if mode != "remote" or not filename:
        raise RuntimeConfigurationError("Set REPROAGENT_ACCESS_MODE=remote and REPROAGENT_API_TOKEN_FILE together.")
    try:
        with Path(filename).open("rb") as file:
            token = file.read(131).removesuffix(b"\n").removesuffix(b"\r")
    except OSError:
        raise RuntimeConfigurationError("Cannot read REPROAGENT_API_TOKEN_FILE.") from None
    if not re.fullmatch(rb"[A-Za-z0-9_-]{32,128}", token):
        raise RuntimeConfigurationError("Expected one 32-128 character URL-safe token in REPROAGENT_API_TOKEN_FILE.")
    return sha256(token).digest()


def _denied(code: str, message: str, status: int = 403) -> JSONResponse:
    headers = {"Cache-Control": "no-store"}
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse({"detail": {"code": code, "message": message}}, status, headers)


class ClientAccess:
    """Reject untrusted origins before writes. Only CORS preflight can skip Bearer authentication."""

    def __init__(self, app: ASGIApp, *, digest: bytes | None, origins: set[str]):
        self.app = app
        self.digest = digest
        self.cors = CORSMiddleware(
            self._authenticate, allow_origins=origins,
            allow_methods=("GET", "POST", "PUT", "PATCH", "DELETE"),
            allow_headers=("Authorization", "Content-Type", "Last-Event-ID", "X-ReproAgent-Consent",
                           "X-Submission-ID", "X-Previous-Input"),
            expose_headers=("Content-Disposition", "WWW-Authenticate"),
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        origins = Headers(scope=scope).getlist("origin")
        if len(origins) > 1 or (origins and not self.cors.is_allowed_origin(origins[0])):
            error = _denied("origin_denied", "请求来源未获允许。")
        elif self.digest is None and (not scope.get("client") or scope["client"][0] not in {"127.0.0.1", "::1"}):
            error = _denied("local_only", "仅允许本机访问。")
        elif self.digest is not None and scope["scheme"] != "https":
            error = _denied("https_required", "远程服务需要 HTTPS。")
        else:
            return await self.cors(scope, receive, send)
        await error(scope, receive, send)

    async def _authenticate(self, scope: Scope, receive: Receive, send: Send):
        if self.digest is not None:
            values = Headers(scope=scope).getlist("authorization")
            scheme, _, token = values[0].partition(" ") if len(values) == 1 else ("", "", "")
            if scheme.lower() != "bearer" or not compare_digest(sha256(token.encode()).digest(), self.digest):
                error = _denied("service_unauthorized", "请检查服务访问令牌。", 401)
                return await error(scope, receive, send)
        await self.app(scope, receive, send)


def configure_access(app: FastAPI) -> None:
    digest = _token_digest()
    origins = {s.strip() for s in getenv("REPROAGENT_ALLOWED_ORIGINS", "").split(",") if s.strip()}
    if not all(map(_valid_origin, origins)):
        raise RuntimeConfigurationError("REPROAGENT_ALLOWED_ORIGINS must contain exact client origins.")
    if digest is None:
        origins.update(_LOCAL_ORIGINS)
    app.state.remote = digest is not None
    app.add_middleware(ClientAccess, digest=digest, origins=origins)
