"""Select a configured model adapter without connecting during initialization."""

from dataclasses import dataclass, field
from hashlib import sha256
from os import getenv
from shutil import which
from typing import Literal
from urllib.parse import urlsplit

from .adapters import AgentBackendAdapter, ModelAgentBackend
from .codex import CodexAppServerClient
from .openai_compatible import OpenAICompatibleModel, validate_base_url

ModelRole = Literal["research", "execution"]
MODEL_ROLES: tuple[ModelRole, ...] = ("research", "execution")


class RuntimeConfigurationError(ValueError):
    """Required host configuration cannot support the requested runtime."""


@dataclass(frozen=True)
class ModelConfiguration:
    kind: str
    base_url: str
    model: str
    executable: str | None
    api_key: str | None = field(repr=False)

    @property
    def destination(self) -> str:
        # Private gateways can embed tenant identifiers in their paths.
        if self.kind == "codex":
            service = "Codex CLI 当前登录的服务"
            route = self.executable or "codex"
        else:
            url = urlsplit(self.base_url)
            service = f"{url.scheme}://{url.netloc}"
            route = url.path
        tag = sha256(route.encode()).hexdigest()[:12]
        return f"{service}（路径标识 {tag}，模型 {self.model or '默认模型'}）"

    @property
    def public_scope(self) -> tuple[str, str, str, str | None]:
        return self.kind, self.base_url, self.model, self.executable


def model_configuration(role: ModelRole | None = None) -> ModelConfiguration:
    def setting(name: str, default: str = "") -> str:
        shared = getenv(f"REPROAGENT_{name}", default)
        return getenv(f"REPROAGENT_{role.upper()}_{name}", shared) if role else shared

    kind = setting("MODEL_BACKEND").strip()
    model = setting("MODEL").strip()
    executable = setting("CODEX_EXECUTABLE") or None
    if kind == "codex":
        return ModelConfiguration(kind, "", model, executable, None)

    role_prefix = f"REPROAGENT_{role.upper()}_" if role else "REPROAGENT_"
    if kind != "openai-compatible":
        raise RuntimeConfigurationError(
            f"Set {role_prefix}MODEL_BACKEND or REPROAGENT_MODEL_BACKEND to codex or openai-compatible."
        )
    base_url = setting("MODEL_BASE_URL").strip().rstrip("/")
    if not base_url or not model:
        raise RuntimeConfigurationError(f"Set {role_prefix}MODEL_BASE_URL and {role_prefix}MODEL (or shared defaults).")
    try:
        validate_base_url(base_url)
    except ValueError:
        raise RuntimeConfigurationError(
            f"Set a valid HTTP(S) model base URL in {role_prefix}MODEL_BASE_URL. Remote endpoints require HTTPS."
        ) from None

    # A shared credential belongs to the exact shared API base, including its path.
    shared_base = getenv("REPROAGENT_MODEL_BASE_URL", "").strip().rstrip("/")
    shared_key = getenv("REPROAGENT_MODEL_API_KEY") if base_url == shared_base else None
    api_key = getenv(f"{role_prefix}MODEL_API_KEY", shared_key) if role else shared_key
    return ModelConfiguration(kind, base_url, model, None, api_key)


def model_backend(role: ModelRole | None = None, *, config: ModelConfiguration | None = None) -> AgentBackendAdapter:
    config = config or model_configuration(role)
    if config.kind == "codex":
        executable = which(config.executable or "codex")
        if not executable:
            key = f"REPROAGENT_{role.upper()}_CODEX_EXECUTABLE" if role else "REPROAGENT_CODEX_EXECUTABLE"
            raise RuntimeConfigurationError(f"Codex CLI not found. Set {key}.")
        return CodexAppServerClient(
            executable=executable, model=config.model or None, sandbox_proposals=role == "execution",
        )
    return ModelAgentBackend(OpenAICompatibleModel(
        base_url=config.base_url, model=config.model, api_key=config.api_key,
    ))
