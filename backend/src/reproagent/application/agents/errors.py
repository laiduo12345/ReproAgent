"""Only safe, actionable failures cross the model boundary."""
from dataclasses import dataclass

from fastmcp.exceptions import ToolError

from reproagent.domain.ports import PortError
from reproagent.infrastructure.agent.adapters import AgentBackendError


class ControlAbort(PortError):
    """Never convert cancellation, lease loss or budget suspension into a tool result."""


class LeaseAbort(ControlAbort):
    pass


class ToolExecutionError(ToolError):
    def __init__(self, message: str, code: str = "tool_rejected", *, hint: str = "", retryable: bool = True):
        super().__init__(message)
        self.code, self.hint, self.retryable = code, hint, retryable


class ContextWindowExceededError(AgentBackendError):
    pass


@dataclass(frozen=True)
class ToolOutcome:
    data: object = None
    error: dict | None = None

    @property
    def is_error(self):
        return self.error is not None
