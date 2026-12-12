"""Select a configured model adapter without connecting during initialization."""

from os import getenv
from shutil import which

from .adapters import AgentBackendAdapter, ModelAgentBackend
from .codex import CodexAppServerClient
from .openai_compatible import OpenAICompatibleModel


class RuntimeConfigurationError(ValueError):
    """Required host configuration cannot support the requested runtime."""


def model_backend() -> AgentBackendAdapter:
    kind = getenv("REPROAGENT_MODEL_BACKEND", "").strip()
    model = getenv("REPROAGENT_MODEL", "").strip()
    if kind == "codex":
        executable = which(getenv("REPROAGENT_CODEX_EXECUTABLE", "codex"))
        if not executable:
            raise RuntimeConfigurationError("Codex CLI not found. Set REPROAGENT_CODEX_EXECUTABLE.")
        return CodexAppServerClient(executable=executable, model=model or None)
    if kind != "openai-compatible":
        raise RuntimeConfigurationError("Set REPROAGENT_MODEL_BACKEND to codex or openai-compatible.")
    base_url = getenv("REPROAGENT_MODEL_BASE_URL", "").strip()
    if not base_url or not model:
        raise RuntimeConfigurationError("Set REPROAGENT_MODEL_BASE_URL and REPROAGENT_MODEL.")
    try:
        return ModelAgentBackend(OpenAICompatibleModel(
            base_url=base_url, model=model, api_key=getenv("REPROAGENT_MODEL_API_KEY"),
        ))
    except ValueError:
        raise RuntimeConfigurationError("Set a valid HTTP(S) model base URL. Remote endpoints require HTTPS.") from None
