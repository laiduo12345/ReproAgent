"""Manage one model role and confirm one probe, independently of task grants."""

from contextlib import closing
from hashlib import sha256
import json
import secrets
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from reproagent.infrastructure.agent.adapters import AgentBackendError
from reproagent.infrastructure.agent.codex import CodexAppServerClient, CodexLaunchError, CodexTimeout, LoginRequired
from reproagent.infrastructure.agent.connection_check import check_connection
from reproagent.infrastructure.agent.openai_compatible import ConnectionFailure, validate_base_url
from reproagent.infrastructure.agent.runtime import ModelConfiguration, ModelRole, RuntimeConfigurationError, model_backend
from reproagent.infrastructure.agent.settings import RoleSettings, StaleSettings, codex_executable, read_role, save_role
from reproagent.infrastructure.storage.database import connect

from .schemas import ApiError
from .tasks import Services


class ModelFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["openai-compatible", "codex"]
    endpoint: str = Field(max_length=2048)
    model: str = Field(max_length=256)


class ModelSettings(ModelFields):
    revision: int
    masked_key: str | None


class ModelUpdate(ModelFields):
    expected_revision: int = Field(ge=1, strict=True)
    credential: Literal["keep", "replace", "clear"]
    api_key: SecretStr | None = Field(default=None, repr=False, json_schema_extra={"writeOnly": True})

    @model_validator(mode="after")
    def validate_draft(self):
        if (self.credential == "replace") != ("api_key" in self.model_fields_set):
            raise ValueError()
        if self.credential == "replace":
            key = self.api_key.get_secret_value() if self.api_key else ""
            if not key or len(key) > 4096 or not key.isascii() or not key.isprintable() or " " in key:
                raise ValueError()
        self.model = self.model.strip()
        if not self.model.isprintable():
            raise ValueError()
        if self.provider == "codex":
            if self.endpoint or self.credential != "clear":
                raise ValueError()
        else:
            self.endpoint = self.endpoint.strip().rstrip("/")
            validate_base_url(self.endpoint)
            parsed = urlsplit(self.endpoint)
            if (not self.model or not self.endpoint.isascii() or not self.endpoint.isprintable()
                    or any(c in self.endpoint for c in " ?#\\") or parsed.port == 0):
                raise ValueError()
        return self


class ModelDiagnostic(BaseModel):
    result: Literal["connected", "login_expired", "cli_unavailable", ConnectionFailure]


class ProbeTokens:
    """Single-process, short-lived challenges. Never persist a draft or its secret."""

    def __init__(self):
        self._pending: dict[str, tuple[float, bytes]] = {}
        self._lock = Lock()

    def issue(self, digest: bytes) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            if len(self._pending) >= 256:
                self._pending.pop(next(iter(self._pending)))
            self._pending[token] = monotonic() + 120, digest
        return token

    def consume(self, token: str, digest: bytes) -> bool:
        with self._lock:
            expires, expected = self._pending.pop(token, (0, b""))
        return expires > monotonic() and secrets.compare_digest(expected, digest)


def _invalid(message="请检查角色、模型、端点和凭据操作。"):
    return HTTPException(422, {"code": "invalid_model_settings", "message": message})


def _conflict():
    return HTTPException(409, {"code": "model_revision_conflict", "message": "模型配置已变化，请刷新后再试。"})


class _SensitiveRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            if self.path.startswith("/api/settings/") and (
                not request.client or request.client.host not in {"127.0.0.1", "::1"}
            ):
                raise HTTPException(403, {"code": "outbound_denied", "message": "请在本机管理模型配置。"})
            try:
                response = await handler(request)
            except RequestValidationError:
                # FastAPI's default validation errors can echo the entire input object.
                raise _invalid() from None
            response.headers["Cache-Control"] = "no-store"
            return response

        return handle


router = APIRouter(prefix="/api/settings/models", route_class=_SensitiveRoute,
                   responses={422: {"model": ApiError, "description": "Unprocessable Entity"},
                              503: {"model": ApiError}})
_CONFLICT = {409: {"model": ApiError}}


def _current(services: Services, role: ModelRole) -> RoleSettings:
    with closing(connect(services.tasks.path)) as db:
        return read_role(db, role, allow_empty=True)


def _public(settings: RoleSettings) -> ModelSettings:
    config = settings.config
    return ModelSettings(provider=config.kind, endpoint=config.base_url, model=config.model,
                         revision=settings.revision, masked_key="••••••••" if settings.reference else None)


def _prepare(role: ModelRole, current: RoleSettings, body: ModelUpdate) -> ModelConfiguration:
    if current.revision != body.expected_revision:
        raise _conflict()
    key = body.api_key.get_secret_value() if body.api_key else None
    if body.credential == "keep":
        if (current.config.kind, current.config.base_url) != (body.provider, body.endpoint):
            raise _invalid()
        key = current.resolved().api_key
    executable = codex_executable(role) if body.provider == "codex" else None
    return ModelConfiguration(body.provider, body.endpoint, body.model, executable, key)


@router.get("/{role}")
def get_model(role: ModelRole, services: Services) -> ModelSettings:
    return _public(_current(services, role))


@router.put("/{role}", responses=_CONFLICT)
def put_model(role: ModelRole, body: ModelUpdate, services: Services) -> ModelSettings:
    current = _current(services, role)
    config = _prepare(role, current, body)
    if config.kind == "codex":
        try:
            model_backend(role, config=config)  # Check host CLI availability without launching it.
        except RuntimeConfigurationError:
            raise _invalid("找不到 Codex CLI，请检查服务进程的 PATH 或 REPROAGENT_CODEX_EXECUTABLE。") from None
    try:
        return _public(save_role(services.tasks.path, role, current, config, body.credential))
    except StaleSettings:
        raise _conflict() from None


@router.post("/{role}/test", responses={**_CONFLICT, 403: {"model": ApiError}})
async def probe_model(
    role: ModelRole, body: ModelUpdate, services: Services, request: Request,
    consent: Annotated[str | None, Header(alias="X-ReproAgent-Consent")] = None,
) -> ModelDiagnostic:
    denied = HTTPException(403, {"code": "outbound_denied", "message": "当前模式或授权不允许测试。"})
    if services.outbound is None:
        raise denied
    current = _current(services, role)
    config = _prepare(role, current, body)
    tokens: ProbeTokens = request.app.state.probes
    digest = sha256(json.dumps([role, current.revision, body.credential, config.public_scope,
                                config.api_key]).encode()).digest()
    if consent is None:
        raise HTTPException(403, {
            "code": "outbound_consent_required", "scope": tokens.issue(digest),
            "message": (f"{role} 将向 {config.destination} 发送固定消息 ping "
                        "和鉴权信息，仅测试一次连接，可能产生费用。不会附加任务对话、文件或实验数据。"),
        })
    if not tokens.consume(consent, digest):
        raise denied
    return await diagnose(role, config)


async def diagnose(role: ModelRole, config: ModelConfiguration) -> ModelDiagnostic:
    if config.kind == "codex":
        try:
            with TemporaryDirectory() as cwd:
                cli = CodexAppServerClient(executable=config.executable or "codex", model=config.model or None,
                                           cwd=cwd, timeout=15, check_login=True)
                await cli.run("ping")
        except LoginRequired:
            return ModelDiagnostic(result="login_expired")
        except CodexLaunchError:
            return ModelDiagnostic(result="cli_unavailable")
        except CodexTimeout:
            return ModelDiagnostic(result="timeout")
        except AgentBackendError:
            return ModelDiagnostic(result="provider_error")
        return ModelDiagnostic(result="connected")

    check = await check_connection(role, config)
    if not check.scope:
        raise _invalid()
    answer = await check_connection(role, config, consent=check.scope)
    return ModelDiagnostic(result=answer.result)
