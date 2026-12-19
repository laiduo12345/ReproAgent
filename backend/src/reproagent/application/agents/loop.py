"""Bounded multi-turn runtime for job-scoped FastMCP clients."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
import json

from fastmcp import Client
from fastmcp.exceptions import ToolError
from pydantic import BaseModel

from reproagent.domain.models import ArtifactRef, canonical_json_sha256
from reproagent.domain.ports import (
    ApprovalBridge, ApprovalRequest, ApprovalUnavailable, RunContext, RunnerError, RunnerEvent,
)
from reproagent.domain.research_events import TOOL_SUMMARIES
from reproagent.infrastructure.agent.adapters import (
    AgentTurn, JSON, ModelAdapter, ToolCall, TurnBackend, begin_turn, model_stream,
)
from reproagent.infrastructure.research_live import current as research_preview
from reproagent.application.research_attempts import attempts
from .tool_executor import ToolExecutor
from .context import ContextBuilder
from .terminals import TerminalTool


_REVIEWED = frozenset({"write_file", "edit_file", "apply_patch", "exec_cmd"})


@dataclass(frozen=True, slots=True)
class ToolReview:
    """The host binds the request to this candidate, sandbox, revision and exact operation."""

    bridge: ApprovalBridge
    request_for: Callable[[ToolCall], Awaitable[ApprovalRequest]]

    async def admit(
        self, context: RunContext, call: ToolCall, check_continuation: Callable[[], None],
    ) -> ApprovalRequest:
        request = await self.request_for(call)
        _active(context)
        decision = await self.bridge.request_approval(context, request)
        if not decision.approved:
            raise ApprovalUnavailable("Sandbox operation declined.")
        _active(context)
        check_continuation()
        await self.bridge.claim_operation(context, request)
        return request


@dataclass(frozen=True, slots=True)
class RepairPolicy:
    """Only a prepared repair clone may use scoped writes and autonomous commands."""

    candidate_id: str
    check_scope: Callable[[str, JSON, int], Awaitable[None]]
    check_downloads: Callable[[], Awaitable[None]] | None = None


@dataclass(frozen=True, slots=True)
class LoopResult:
    terminal: str
    value: BaseModel
    artifacts: tuple[ArtifactRef, ...]


def _active(context: RunContext) -> None:
    if context.tool_call_allowed is not None and not context.tool_call_allowed():
        raise RunnerError("Task or job lease no longer authorizes agent steps.")


def _definition(name: str, description: str, parameters: JSON) -> JSON:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": parameters}}


class AgentLoop:
    """One history per run. Repairs charge one decision per request, independent of batch size."""

    def __init__(
        self, backend: ModelAdapter, builder: ContextBuilder, *, max_steps: int = 12,
        max_context_bytes: int = 128 * 1024, bound: bool = False, reply_stream=None,
    ) -> None:
        if max_steps < 1 or max_context_bytes < 1:
            raise ValueError("Agent limits must be positive")
        self._bound = bound
        self._reply_stream = reply_stream
        self._backend = backend
        self._builder = builder
        self._max_steps = max_steps
        self._max_context_bytes = max_context_bytes

    async def run(
        self, context: RunContext, client: Client | ToolExecutor, messages: Sequence[JSON], *,
        terminals: Sequence[TerminalTool], review: ToolReview | None = None,
        repair: RepairPolicy | None = None,
    ) -> LoopResult:
        """Use the open client of the role's gateway-bound server. Only the host supplies terminal tools."""
        _active(context)
        catalog = await client.list_tools()
        final = {tool.name: tool for tool in terminals}
        if not final or len(final) != len(terminals) or any(tool.name in final for tool in catalog):
            raise ValueError("Terminal tools must be nonempty, unique and separate from MCP tools")
        if repair and review:
            raise ValueError("Use only one sandbox approval policy")
        exposed = {t.name for t in catalog if repair or review or t.name not in _REVIEWED}
        tools = [_definition(t.name, t.description or "", t.inputSchema) for t in catalog if t.name in exposed]
        tools.extend(_definition(t.name, t.description, t.schema.model_json_schema()) for t in terminals)
        history = list(messages)
        prefix = len(history)
        available = self._max_context_bytes - len(json.dumps(tools, ensure_ascii=False).encode())
        artifacts: list[ArtifactRef] = []
        remaining = self._max_steps
        if not self._bound:
            begin_turn(self._backend)
        failures = 0
        denials = 0
        repeats = 0
        previous = None
        while remaining:
            _active(context)
            archived = await self._builder.fit_history(history, prefix=prefix, max_bytes=available)
            if archived:
                artifacts.append(archived)
            decision = self._max_steps - remaining + 1
            if repair and decision > 1:
                # Workflow charged the first decision just before cloning this candidate.
                if context.charge_iteration:
                    await context.charge_iteration(repair.candidate_id, decision)
                begin_turn(self._backend)
            turn = await self._complete(context, history, tools)
            _active(context)
            calls = turn.tool_calls
            cost = 1 if repair else max(1, len(calls))
            # A nonterminal result must have a following model step to consume it.
            if cost > remaining or (cost == remaining and not (len(calls) == 1 and calls[0].name in final)):
                break
            remaining -= cost
            if not calls:
                history.extend([
                    {"role": "assistant", "content": turn.text or ""},
                    {"role": "user", "content": "Use an available tool. Finish with a single terminal call."},
                ])
                continue
            if len({call.id for call in calls}) != len(calls):
                raise RunnerError("Duplicate tool call ID in model response.")
            history.append({"role": "assistant", "content": turn.text, "tool_calls": [dict(c) for c in calls]})
            mixed = len(calls) > 1 and any(call.name in final for call in calls)
            for call in calls:
                _active(context)
                if repair and len(calls) > 8:
                    data = {"error": {"code": "at_most_eight_tools_per_decision"}}
                elif mixed:
                    # Never partly execute a batch that also claims to be finished.
                    data = {"error": {"code": "terminal_must_be_called_alone"}}
                elif call.name not in final and call.name not in exposed:
                    data = {"error": {"code": "unavailable_tool"}}
                else:
                    await context.emit_event(RunnerEvent(
                        type="tool_start", message=TOOL_SUMMARIES.get(call.name, "正在调用工具。"),
                    ))
                    _active(context)
                    if self._reply_stream and context.on_delta and call.name in TOOL_SUMMARIES:
                        context.on_delta("stage", TOOL_SUMMARIES[call.name])
                    if terminal := final.get(call.name):
                        value = await terminal.validate(call.arguments_json)
                        _active(context)
                        if isinstance(value, BaseModel):
                            return LoopResult(call.name, value, tuple(artifacts))
                        data = {"error": value}
                    else:
                        data = await self._dispatch(context, client, call, review, artifacts, repair, decision)
                error = data.get("error")
                if error:
                    data["is_error"] = True
                    key = (error["code"], call.name, canonical_json_sha256(call.arguments_json))
                    failures = failures + 1 if previous and key[0] == previous[0] else 1
                    repeats = repeats + 1 if key == previous else 1
                    denials = denials + 1 if key[0] == "policy_denied" else 0
                    previous = key
                    if failures >= 3:
                        data["reminder"] = "<system_reminder>Change strategy or report a blocker.</system_reminder>"
                    if repeats >= 4 or denials >= 6:
                        remaining = min(remaining, 1)
                        tools = [t for t in tools if t["function"]["name"] in final]
                        exposed.clear()
                else:
                    failures = denials = repeats = 0
                    previous = None
                history.append({
                    "role": "tool", "tool_call_id": call.id, "content": json.dumps(data, ensure_ascii=False),
                })
        if repair:
            # The ledger parks the job at the exact shared limit, even for an invalid terminal call.
            self._check_continuation()
        raise RunnerError("Agent step limit exhausted without a valid terminal call.")

    async def _complete(self, context: RunContext, history: list[JSON], tools: list[JSON]) -> AgentTurn:
        preview = context.on_delta or research_preview.get() or model_stream.get()

        def stream(kind: str, value: str) -> None:
            if kind == "reasoning":
                preview(kind, value)
            elif kind == "clarification" and self._reply_stream:
                self._reply_stream("content", value)

        token = model_stream.set(stream if preview else None)
        try:
            async def request():
                _active(context)
                if self._reply_stream and self._reply_stream.raw:
                    self._reply_stream.restart()
                return await self._backend.complete(tuple(history), tools=tools, tool_choice="required")

            session = attempts.get()
            return await session.run(request) if session else await request()
        finally:
            model_stream.reset(token)

    def _check_continuation(self) -> None:
        if isinstance(self._backend, TurnBackend):
            self._backend.check_continuation()

    async def _dispatch(
        self, context: RunContext, client: Client | ToolExecutor, call: ToolCall, review: ToolReview | None,
        artifacts: list[ArtifactRef], repair: RepairPolicy | None, decision: int,
    ) -> JSON:
        try:
            arguments = json.loads(call.arguments_json)
        except (ValueError, RecursionError):
            arguments = None
        if not isinstance(arguments, dict):
            return {"error": {"code": "invalid_arguments"}}
        self._check_continuation()
        request = None
        async def admit():
            nonlocal request
            if repair and call.name in _REVIEWED:
                await repair.check_scope(call.name, arguments, decision)
            elif call.name in _REVIEWED:
                if review is None:
                    raise ApprovalUnavailable("Missing sandbox review.")
                request = await review.admit(context, call, self._check_continuation)
            _active(context)

        _active(context)
        try:
            if isinstance(client, ToolExecutor):
                result = await client.call_tool(call.name, arguments, before=admit)
                _active(context)
                if result.is_error:
                    return {"is_error": True, "error": result.error}
            else:
                await admit()
                result = await client.call_tool(call.name, arguments)
        except ToolError:
            _active(context)
            return {"is_error": True, "error": {"code": "tool_rejected", "message": "See gateway policy."}}
        finally:
            if repair and repair.check_downloads:
                await repair.check_downloads()
        if request and review:
            await review.bridge.record_result(context, request.request_id, canonical_json_sha256(result.data))
        _active(context)
        raw = result.data if isinstance(result.data, str) else json.dumps(result.data, ensure_ascii=False)
        retained = await self._builder.retain(raw.encode())
        output = {"untrusted_tool_output": retained.text}
        if retained.artifact:
            artifacts.append(retained.artifact)
            output["artifact_id"] = retained.artifact.artifact_id
        return output
