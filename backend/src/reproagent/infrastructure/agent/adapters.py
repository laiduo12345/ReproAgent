from collections.abc import Callable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

JSON = dict[str, Any]

# Scoped to a single model invocation, including through policy and metering decorators.
model_stream: ContextVar[Callable[[str, str], None] | None] = ContextVar("model_stream", default=None)


def chat_payload(messages: Sequence[JSON], tools: Sequence[JSON], tool_choice: str | JSON | None) -> JSON:
    """Keep transport and input usage estimates on the same message and tool representation."""
    payload: JSON = {"messages": list(messages)}
    if tools:
        payload["tools"] = list(tools)
    if tool_choice is not None:
        payload["tool_choice"] = tool_choice
    return payload


@dataclass(frozen=True, slots=True)
class SandboxProposal:
    """An intercepted tool request. The host never executes its contents."""
    callback_digest: str
    patch: str | None = None
    argv: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, eq=False)
class ToolCall(Mapping[str, Any]):
    """Typed invocation with a read-only Chat Completions view for existing callers."""

    id: str
    name: str
    arguments_json: str

    def __iter__(self) -> Iterator[str]:
        return iter(("id", "type", "function"))

    def __len__(self) -> int:
        return 3

    def __getitem__(self, key: str) -> Any:
        if key == "id":
            return self.id
        if key == "type":
            return "function"
        if key == "function":
            return {"name": self.name, "arguments": self.arguments_json}
        raise KeyError(key)


@dataclass(frozen=True)
class AgentTurn:
    text: str | None
    tool_calls: tuple[ToolCall, ...] = ()
    total_tokens: int | None = None
    elapsed_ms: int | None = None
    proposal: SandboxProposal | None = None
    reported_model: str | None = None
    reasoning: str | None = None


def reported_token_count(value: object) -> int | None:
    # Keep missing or invalid provider metadata distinct from a reported zero.
    return value if type(value) is int and 0 <= value <= 2**63 - 1 else None


class AgentBackendAdapter(Protocol):
    """Run one self-contained turn using an agent or model backend."""

    async def run(self, prompt: str) -> AgentTurn: ...


class TurnBackend:
    """Production adapters take one snapshot per logical round, including all retries."""

    def begin_turn(self) -> None:
        raise NotImplementedError

    def check_continuation(self) -> None:
        """A nonterminal tool needs another funded model request to consume its result."""
        raise NotImplementedError


@runtime_checkable
class ModelAdapter(Protocol):
    """Complete a model turn and return proposed function calls to the caller."""

    async def complete(
        self, messages: Sequence[JSON], *, tools: Sequence[JSON] = (), tool_choice: str | JSON | None = None,
    ) -> AgentTurn: ...


def begin_turn(backend: AgentBackendAdapter | ModelAdapter):
    if isinstance(backend, TurnBackend):
        backend.begin_turn()


class ModelAgentBackend:
    def __init__(self, model: ModelAdapter) -> None:
        self._model = model

    async def run(self, prompt: str) -> AgentTurn:
        return await self._model.complete([{"role": "user", "content": prompt}])

    async def complete(
        self, messages: Sequence[JSON], *, tools: Sequence[JSON] = (), tool_choice: str | JSON | None = None,
    ) -> AgentTurn:
        return await self._model.complete(messages, tools=tools, tool_choice=tool_choice)


class AgentBackendError(RuntimeError):
    """A backend rejected the turn or failed to produce a usable response."""

    def __init__(self, message: str, *, total_tokens: int | None = None, partial_usage: bool = False) -> None:
        super().__init__(message)
        self.total_tokens = total_tokens
        self.partial_usage = partial_usage
        self.elapsed_ms: int | None = None


def transient_http_status(code: object) -> bool:
    if isinstance(code, str) and len(code) == 3 and code.isdecimal():
        code = int(code)
    return isinstance(code, int) and (code in (408, 429) or 500 <= code < 600)


class TransientModelError(AgentBackendError):
    """A transport or capacity issue that a subsequent model request may resolve."""

    def __init__(self, message: str, *, retry_after: int = 0, total_tokens: int | None = None,
                 partial_usage: bool = True) -> None:
        super().__init__(message, total_tokens=total_tokens, partial_usage=partial_usage)
        self.retry_after = retry_after
