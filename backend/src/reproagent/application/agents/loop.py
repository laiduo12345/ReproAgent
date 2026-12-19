"""Task-scoped agent decisions with ordered, cancellable read batches."""

import asyncio

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
import json

from fastmcp import Client
from fastmcp.exceptions import ToolError
from pydantic import BaseModel

from reproagent.infrastructure.storage.live_budget import current
from reproagent.infrastructure.mcp.gateway import EXECUTION_TOOLS
from reproagent.domain.models import ArtifactRef, ContextPolicy, canonical_json_sha256
from reproagent.domain.ports import (
    ApprovalBridge, ApprovalRequest, ApprovalUnavailable, RunContext, RunnerError, RunnerEvent,
)
from reproagent.domain.research_events import TOOL_SUMMARIES
from reproagent.infrastructure.agent.adapters import (
    AgentBackendError, AgentTurn, JSON, ModelAdapter, ToolCall, TurnBackend, begin_turn, model_stream,
)
from reproagent.infrastructure.research_live import current as research_preview
from reproagent.application.research_attempts import attempts
from .compaction import ContextManager, normalize_history
from .errors import ContextWindowExceededError, LeaseAbort
from .tool_executor import ToolExecutor
from .context import ContextBuilder, TruncationPolicy, formatted_truncate_text
from .terminals import TerminalTool


_REVIEWED = frozenset({"write_file", "edit_file", "apply_patch", "delete_file", "exec_cmd", "run_shell"})


@dataclass(frozen=True, slots=True)
class ToolReview:
    """The host binds the request to this candidate, sandbox, revision and exact operation."""

    bridge: ApprovalBridge
    request_for: Callable[[ToolCall], Awaitable[ApprovalRequest]]

    async def admit(
        self, context: RunContext, call: ToolCall, check_continuation: Callable[[], Awaitable[None]],
    ) -> ApprovalRequest:
        request = await self.request_for(call)
        _active(context)
        decision = await self.bridge.request_approval(context, request)
        if not decision.approved:
            raise ApprovalUnavailable("Sandbox operation declined.")
        _active(context)
        await check_continuation()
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
        raise LeaseAbort("Task or job lease no longer authorizes agent steps.")


def _definition(name: str, description: str, parameters: JSON) -> JSON:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": parameters}}


class AgentLoop:
    """One history per run. Repairs charge one decision per request, independent of batch size."""

    def __init__(
        self, backend: ModelAdapter, builder: ContextBuilder, *, max_steps: int = 12,
        bound: bool = False, reply_stream=None, answer=None,
    ) -> None:
        if max_steps < 1:
            raise ValueError("Agent limits must be positive")
        self._bound = bound
        self._reply_stream = reply_stream
        self._answer = answer
        self._backend = backend
        self._builder = builder
        self._max_steps = max_steps

    async def run(
        self, context: RunContext, client: Client | ToolExecutor, messages: Sequence[JSON], *,
        terminals: Sequence[TerminalTool], review: ToolReview | None = None,
        repair: RepairPolicy | None = None,
    ) -> LoopResult:
        """Use the open client of the role's gateway-bound server. Only the host supplies terminal tools."""
        _active(context)
        local = isinstance(client, ToolExecutor)
        if local and not self._answer:
            client.enable_plan()
        catalog = await client.list_tools()
        final = {tool.name: tool for tool in terminals}
        if not final or len(final) != len(terminals) or any(tool.name in final for tool in catalog):
            raise ValueError("Terminal tools must be nonempty, unique and separate from MCP tools")
        if repair and review:
            raise ValueError("Use only one sandbox approval policy")
        exposed = {t.name for t in catalog if repair or review or t.name not in _REVIEWED}
        tools = [_definition(t.name, t.description or "", t.inputSchema) for t in catalog if t.name in exposed]
        if not self._answer:
            tools.extend(_definition(t.name, t.description, t.schema.model_json_schema()) for t in terminals)
        history = list(messages)
        normalize_history(history)
        artifacts: list[ArtifactRef] = []
        remaining = self._max_steps
        if not self._bound:
            begin_turn(self._backend)

        async def summarize(messages):
            return await self._complete(context, messages, [], silent=True)

        manager = ContextManager(
            self._builder, getattr(self._backend, "context_policy", None) or ContextPolicy(),
            len(history), client.readable if local else [], summarize,
            getattr(self._backend, "can_summarize", lambda: True),
        )
        failures = 0
        denials = 0
        repeats = 0
        previous = None
        silence = decision = 0
        gate = current.get()
        ceiling = remaining
        while remaining or (gate and decision == ceiling):
            if gate:
                await gate.ready()
                if decision == ceiling:
                    if repair:
                        # The next iteration is admitted by the shared ledger below.
                        remaining = max(1, context.remaining_iterations() if context.remaining_iterations else 1)
                        ceiling += remaining
                    else:
                        new = await gate.extend("research_steps", ceiling, ceiling + 1)
                        remaining = new - ceiling
                        ceiling = new
            _active(context)
            decision += 1
            if repair and context.remaining_iterations and not gate:
                remaining = min(remaining, context.remaining_iterations() + int(decision == 1))
                if not remaining:
                    await self._check_continuation()
                    break
            if remaining == 2 and not self._answer:
                history.append({"role": "user", "content": "<system_reminder>Two turns left. Prepare to submit or report a blocker.</system_reminder>"})
            if remaining == 1 and not self._answer and not gate:
                tools = [t for t in tools if t["function"]["name"] in final]
                exposed.clear()
            if repair and decision > 1:
                # Workflow charged the first decision just before cloning this candidate.
                if context.charge_iteration:
                    await context.charge_iteration(repair.candidate_id, decision)
                begin_turn(self._backend)
            policy = getattr(self._backend, "context_policy", None)
            if isinstance(policy, ContextPolicy):
                manager.policy = policy
            await manager.prepare(history, tools)
            try:
                turn = await self._decision(context, history, tools, manager.policy)
            except ContextWindowExceededError:
                await manager.run_compact_task(history, tools, overflow=True)
                turn = await self._decision(context, history, tools, manager.policy)
            manager.observe(history, tools, turn)
            _active(context)
            calls = turn.tool_calls
            remaining -= 1
            if not calls:
                if self._answer and turn.text and turn.text.strip():
                    return LoopResult("reply", self._answer(turn.text.strip()), tuple(artifacts))
                silence += 1
                if silence >= 2:
                    remaining = min(1, remaining)
                history.extend([
                    _assistant(turn, manager.policy),
                    {"role": "user", "content": "<system_reminder>Use a tool or finish with one terminal call.</system_reminder>"},
                ])
                continue
            silence = 0
            if len({call.id for call in calls}) != len(calls):
                raise RunnerError("Duplicate tool call ID in model response.")
            history.append({**_assistant(turn, manager.policy), "tool_calls": [dict(c) for c in calls]})
            mixed = len(calls) > 1 and any(call.name in final for call in calls)
            async def perform(call):
                _active(context)
                if repair and len(calls) > 8:
                    data = {"error": {"code": "at_most_eight_tools_per_decision"}}
                elif mixed and call.name in final:
                    data = {"error": {"code": "terminal_must_be_called_alone"}}
                elif call.name not in final and call.name not in exposed:
                    data = {"error": {"code": "unavailable_tool"}}
                else:
                    # The execution gateway announces authorized calls. Research progress
                    # and terminal actions still originate in the loop.
                    execution = client.guard.role == "execution" if local else call.name in EXECUTION_TOOLS
                    if call.name in final or not execution:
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
                return data

            for group in _batches(calls, client):
                if len(group) == 1:
                    results = [await perform(group[0])]
                else:
                    tasks = [asyncio.create_task(perform(call)) for call in group]
                    try:
                        results = await asyncio.gather(*tasks)
                    finally:
                        for task in tasks:
                            if not task.done():
                                task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
                for call, data in zip(group, results, strict=True):
                    if isinstance(data, LoopResult):
                        return data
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
                        "role": "tool", "tool_call_id": call.id, "content": _render(call.name, data, local),
                    })
        if repair:
            # The ledger parks the job at the exact shared limit, even for an invalid terminal call.
            await self._check_continuation()
        raise RunnerError("Agent step limit exhausted without a valid terminal call.")

    async def _decision(self, context, history, tools, policy):
        # Continuations are separately metered requests in this same decision.
        working, pieces = list(history), []
        for attempt in range(3):
            turn = await self._complete(context, working, tools)
            if turn.finish_reason != "length":
                if not attempt:
                    return turn
                return replace(turn, text="".join(pieces) + (turn.text or ""), prompt_tokens=None)
            if turn.incomplete_tool_calls or turn.tool_calls or not turn.text:
                reminder = "Output limit reached. No tool ran. Submit a complete smaller call."
            else:
                pieces.append(turn.text)
                working.append(_assistant(turn, policy))
                reminder = "Continue the truncated response exactly where it stopped, without repetition."
            working.append({"role": "user", "content": f"<system_reminder>{reminder}</system_reminder>"})
        raise AgentBackendError("Model response still truncated after two continuations")

    async def _complete(self, context: RunContext, history: list[JSON], tools: list[JSON], *, silent=False) -> AgentTurn:
        normalize_history(history)
        preview = None if silent else context.on_delta or research_preview.get() or model_stream.get()

        def stream(kind: str, value: str) -> None:
            if kind == "reasoning":
                preview(kind, value)
            elif self._reply_stream:
                self._reply_stream(kind, value)

        token = model_stream.set(stream if preview else None)
        try:
            async def request():
                _active(context)
                return await self._backend.complete(tuple(history), tools=tools, tool_choice="auto" if tools else None)

            session = attempts.get()
            return await session.run(request) if session else await request()
        finally:
            model_stream.reset(token)

    async def _check_continuation(self) -> None:
        if current.get() and hasattr(self._backend, "admit_continuation"):
            await self._backend.admit_continuation()
        elif isinstance(self._backend, TurnBackend):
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
        await self._check_continuation()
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
        if isinstance(client, ToolExecutor) and call.name in {"exec_cmd", "run_shell"} and result.data.get("log_artifact_id"):
            command = result.data
            log_id = command["log_artifact_id"]
            output = command["stdout"]
            if command["stderr"]:
                output += "\n--- stderr ---\n" + command["stderr"]
            output = formatted_truncate_text(
                output, TruncationPolicy(arguments.get("max_output_tokens", 3000 if call.name == "run_shell" else 2200), head_percent=35),
                f"artifact_id={log_id}",
            )
            text = (f'Exit code: {command["exit_code"]}\nWall time: {command["elapsed_ms"] / 1000:.2f}s\n'
                    f'Log: {log_id} (read_log_slice)\nOutput:\n{output}')
            return {"untrusted_tool_output": text, "artifact_id": log_id}
        raw = result.data if isinstance(result.data, str) else json.dumps(result.data, ensure_ascii=False)
        retained = await self._builder.retain(raw.encode())
        if (isinstance(client, ToolExecutor) and retained.artifact is None
                and TruncationPolicy().size(retained.text) > 3000):
            retained = await self._builder.retain(raw.encode(), always_publish=True)
        output = {"untrusted_tool_output": formatted_truncate_text(
            retained.text, TruncationPolicy(), f"artifact_id={retained.artifact.artifact_id}"
        ) if retained.artifact else retained.text}
        if retained.artifact:
            if isinstance(client, ToolExecutor):
                client.readable.append(retained.artifact)
            artifacts.append(retained.artifact)
            output["artifact_id"] = retained.artifact.artifact_id
        return output


def _assistant(turn, policy):
    msg = {"role": "assistant", "content": turn.text}
    if turn.reasoning and policy.retain_reasoning_content:
        msg["reasoning_content"] = turn.reasoning
    return msg


def _batches(calls, client):
    """A write or terminal is a barrier. Never reorder calls across it."""
    reads = []
    for call in calls:
        spec = client.tools.get(call.name) if isinstance(client, ToolExecutor) else None
        if spec and spec.concurrency_safe:
            reads.append(call)
            if len(reads) == 4:
                yield reads
                reads = []
        else:
            if reads:
                yield reads
                reads = []
            yield [call]
    if reads:
        yield reads


def _render(name, data, local):
    if not local or "error" in data:
        return json.dumps(data, ensure_ascii=False)
    text = data["untrusted_tool_output"]
    ident = data.get("artifact_id")
    attr = f' artifact_id="{ident}"' if ident else ""
    text = text.replace("</untrusted_tool_output", "&lt;/untrusted_tool_output")
    return f'<untrusted_tool_output tool="{name}"{attr}>\n{text}\n</untrusted_tool_output>'
