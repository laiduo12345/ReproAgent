"""One login for same-origin WebViews and browsers. Extension grants can only submit and reconcile."""
import asyncio
from collections import deque
from contextlib import closing
from hmac import compare_digest
from os import getenv
from pathlib import Path
import re
from time import monotonic, time
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, SecretStr
from starlette.types import ASGIApp, Scope, Receive, Send

from reproagent.infrastructure.storage.access import Access, Grant, digest
from reproagent.infrastructure.storage.database import connect

router = APIRouter(prefix="/api", tags=["Session"])


def cookie_name(request: Request) -> str:
    if request.url.scheme == "https":
        return "__Host-reproagent"
    # Browser cookies are shared across ports. Keep local instances separate.
    return f"reproagent-http-{request.url.port or 80}"


EXTENSION = re.compile(r"chrome-extension://[a-p]{32}")
LOCAL = {"127.0.0.1", "::1", "localhost"}
PICKERS = {"http://tauri.localhost", "https://tauri.localhost", "tauri://localhost"}


class Password(BaseModel):
    password: SecretStr


class Change(Password):
    new_password: SecretStr


def origin_set(value: str) -> set[str]:
    origins = set()
    for raw in value.split(","):
        raw = raw.strip().rstrip("/")
        if not raw:
            continue
        parsed = urlsplit(raw)
        if (not parsed.hostname or parsed.scheme not in {"http", "https"} or parsed.username is not None
                or parsed.port == 0 or parsed.netloc.endswith(":") or re.search(r"[\s\\]", raw)
                or parsed.path or parsed.query or parsed.fragment or parsed.netloc.lower() != parsed.netloc):
            raise ValueError("REPROAGENT_PUBLIC_ORIGINS requires comma separated HTTP(S) origins")
        origins.add(site_origin(parsed.scheme, parsed.netloc))
    return origins


def site_origin(scheme: str, host: str) -> str:
    return scheme + "://" + host.removesuffix(":443" if scheme == "https" else ":80")


class Sessions:
    def __init__(self, database: Path, origins: str):
        self.access = Access(database)
        self.origins = origin_set(origins)
        self.enabled = self.access.configured()
        self.extensions = getenv("REPROAGENT_DISABLE_EXTENSION") != "1"
        if bool(self.origins) != self.enabled:
            raise RuntimeError("Set REPROAGENT_PUBLIC_ORIGINS and initialize the password with python -m reproagent.access init")
        self.attempts: dict[str, deque] = {}
        self.hashing = asyncio.Semaphore(2)

    async def issue(self, request: Request, body: Password) -> Grant:
        if not self.enabled:
            raise HTTPException(403, "尚未启用远程访问。")
        now = monotonic()
        host = request.client.host if request.client else "-"
        if len(self.attempts) > 1024:
            self.attempts = {k: v for k, v in self.attempts.items() if v and v[-1] > now-60}
        attempts = self.attempts.setdefault(host, deque())
        while attempts and attempts[0] <= now-60:
            attempts.popleft()
        if len(attempts) >= 8 or len(self.attempts) > 1024:
            raise HTTPException(429, "尝试次数过多，请稍后重试。", headers={"Retry-After": "60"})
        attempts.append(now)
        password = body.password.get_secret_value()
        if len(password) > 256:
            raise HTTPException(401, "密码错误。")
        async with self.hashing:
            try:
                grant = await asyncio.to_thread(
                    self.access.login, password, request.state.audience,
                    change_to=body.new_password.get_secret_value() if isinstance(body, Change) else None,
                    current=request.cookies.get(cookie_name(request)),
                )
            except ValueError as error:
                raise HTTPException(400, str(error)) from None
        if not grant:
            raise HTTPException(401, "密码错误或会话已失效。")
        attempts.clear()
        return grant


def _browser(request: Request, grant: Grant, *, fresh: bool = False):
    response = JSONResponse(dict(instance_id=grant.instance_id, expires=grant.expires,
                                 csrf=digest("csrf:" + grant.token), mode="password"))
    if fresh:
        response.set_cookie(cookie_name(request), grant.token, max_age=grant.expires-int(time()), path="/",
                            secure=request.url.scheme == "https", httponly=True, samesite="lax")
    return response


@router.get("/session")
async def session(request: Request):
    if not request.app.state.sessions.enabled:
        return {"mode": "local"}
    return _browser(request, request.state.grant)


@router.post("/session")
async def login(request: Request, body: Password):
    return _browser(request, await request.app.state.sessions.issue(request, body), fresh=True)


@router.put("/settings/access-password")
async def rotate(request: Request, body: Change):
    return _browser(request, await request.app.state.sessions.issue(request, body), fresh=True)


@router.delete("/session")
async def logout(request: Request):
    if request.app.state.sessions.enabled:
        await asyncio.to_thread(request.app.state.sessions.access.revoke, request.state.grant.token)
    response = JSONResponse({"signed_out": True})
    response.delete_cookie(cookie_name(request), secure=request.url.scheme == "https", httponly=True, samesite="lax")
    return response


@router.post("/extension/session")
async def extension_login(request: Request, body: Password):
    grant = await request.app.state.sessions.issue(request, body)
    return {"instance_id": grant.instance_id, "token": grant.token, "expires": grant.expires}


@router.get("/extension/submissions/{submission_id}")
def receipt(request: Request, submission_id: UUID):
    with closing(connect(request.app.state.sessions.access.database)) as db:
        row = db.execute("SELECT payload_hash FROM extension_receipts WHERE submission_id=?",
                         (submission_id.hex,)).fetchone()
    if not row:
        raise HTTPException(404, "没有提交记录。")
    return {"task_id": submission_id.hex, "payload_hash": row[0]}


class AccessGate:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        sessions: Sessions = request.app.state.sessions
        host = request.headers.get("host", "").lower()
        path, method = scope["path"], request.method
        origin = request.headers.get("origin", "")
        audience = site_origin(request.url.scheme, host)
        request.state.extension = False

        async def reject(status: int):
            msg = "请重新登录。" if status == 401 else "请检查实例地址、来源或访问权限。"
            return await JSONResponse({"detail": {"code": "access_denied", "message": msg}}, status,
                                      headers={"Cache-Control": "no-store"})(scope, receive, send)

        if not sessions.enabled:
            # Existing development server is loopback-only. No forwarded requests or LAN clients.
            testing = "http.response.debug" in scope.get("extensions", {})
            peers = LOCAL | ({"testclient"} if testing else set())
            hosts = LOCAL | ({"testserver"} if testing else set())
            if (not request.client or request.client.host not in peers
                    or request.url.hostname not in hosts or "forwarded" in request.headers
                    or any(k.startswith("x-forwarded-") for k in request.headers)
                    or (origin and not re.fullmatch(r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?", origin))):
                return await reject(403)
            return await self.app(scope, receive, send)

        if audience not in sessions.origins:
            return await reject(403)
        if path == "/api/health" and method == "GET" and origin in PICKERS:
            # Native connection preflight. No credentials, task data or instance identity.
            return await JSONResponse({"status": "ok", "workbench": 1}, headers={
                "Access-Control-Allow-Origin": origin, "Vary": "Origin", "Cache-Control": "no-store",
            })(scope, receive, send)
        # Extension workers may omit Origin on GET. Never override a browser-supplied Origin.
        claimed = request.headers.get("x-reproagent-extension", "")
        if claimed and origin and claimed != origin:
            return await reject(403)
        if method == "GET" and not origin and claimed and path.startswith("/api/extension/submissions/"):
            origin = claimed
        extension = bool(EXTENSION.fullmatch(origin))
        if extension:
            if not sessions.extensions:
                return await reject(403)
            if not ((method == "POST" and path in ("/api/extension/session", "/api/tasks"))
                    or (method == "GET" and path.startswith("/api/extension/submissions/"))):
                return await reject(403)
            audience = origin + "@" + audience
        elif path.startswith("/api/extension/") or (origin and origin != audience):
            return await reject(403)
        request.state.audience = audience
        request.state.extension = extension
        public = (method in {"GET", "HEAD"} and
                  (path in {"/", "/api/health", "/login", "/favicon.ico", "/settings", "/settings/models", "/tasks"}
                   or path.startswith(("/assets/", "/tasks/"))))
        write = method not in {"GET", "HEAD", "OPTIONS"}
        if write and not extension and origin != audience:
            return await reject(403)
        login_path = "/api/extension/session" if extension else "/api/session"
        token = ""
        if not public and not (method == "POST" and path == login_path):
            if extension:
                auth = request.headers.get("authorization", "")
                token = auth[7:] if auth.startswith("Bearer ") else ""
            else:
                token = request.cookies.get(cookie_name(request), "")
            grant = await asyncio.to_thread(sessions.access.lookup, token, audience)
            if not grant:
                return await reject(401)
            request.state.grant = grant
            if write and not extension and not compare_digest(
                request.headers.get("x-csrf-token", "").encode(), digest("csrf:" + token).encode()
            ):
                return await reject(403)

        streaming = False

        async def send_private(message):
            nonlocal streaming
            if message["type"] == "http.response.start":
                from starlette.datastructures import MutableHeaders
                headers = MutableHeaders(scope=message)
                streaming = headers.get("content-type", "").startswith("text/event-stream")
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
                headers["X-Frame-Options"] = "DENY"
                if not path.startswith("/assets/"):
                    headers["Cache-Control"] = "no-store"
            await send(message)

        if not token or not (path.endswith(("/events/stream", "/reproduction-package")) or "/artifacts/" in path):
            return await self.app(scope, receive, send_private)
        # A revoked login must not keep receiving an idle SSE stream indefinitely.
        active = asyncio.create_task(self.app(scope, receive, send_private))
        try:
            while not active.done():
                if not (await asyncio.wait({active}, timeout=2))[0]:
                    if not await asyncio.to_thread(sessions.access.lookup, token, audience):
                        if not active.done() and streaming:
                            active.cancel()
                            await asyncio.gather(active, return_exceptions=True)
                            await send({"type": "http.response.body", "body": b"", "more_body": False})
                        return
            await active
        finally:
            if not active.done():
                active.cancel()
                await asyncio.gather(active, return_exceptions=True)
