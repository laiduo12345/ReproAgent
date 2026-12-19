"""Task-scoped local tool registry. MCP remains an optional transport."""
import json
from dataclasses import dataclass
from inspect import Parameter, getdoc, signature
from typing import Annotated, Callable, Literal

from fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from reproagent.domain.execution_events import ExecutionActivity
from reproagent.domain.ports import RunnerEvent, WorkspaceInputError
from reproagent.infrastructure.mcp.inputs import redact
from .errors import LeaseAbort, ToolExecutionError, ToolOutcome


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    handler: Callable
    concurrency_safe: bool
    mutating: bool

    @property
    def inputSchema(self):
        return self.input_model.model_json_schema()


_READ = {"read_file", "list_files", "grep_files", "list_dir", "read_log_slice", "export_diff",
         "read_artifact_slice", "list_task_inputs", "fetch_public", "search_public", "inspect_environment"}
_WRITES = {"apply_patch", "write_file", "delete_file", "edit_file"}


def validation_details(error):
    return [{"loc": list(e["loc"]), "msg": redact(e["msg"])[:300]}
            for e in error.errors(include_input=False, include_context=False, include_url=False)[:16]]


class PlanItem(BaseModel):
    step: str = Field(min_length=1, max_length=240)
    status: Literal["pending", "in_progress", "completed"]


class ToolExecutor:
    def __init__(self, gateway, *, preparing=False):
        self.context, self.guard = gateway.context, gateway.guard
        self.describe = gateway.describe
        self.tools: dict[str, ToolSpec] = {}
        self.preparing = preparing
        self.readable = []

    def enable_plan(self):
        @self.tool
        async def update_plan(
            plan: Annotated[list[PlanItem], Field(min_length=1, max_length=24)],
            explanation: Annotated[str, Field(max_length=400)] = "",
        ) -> dict:
            """Replace the current work plan. Only one step may be in progress."""
            if sum(item.status == "in_progress" for item in plan) > 1:
                raise ToolExecutionError("At most one step can be in progress.")
            self.plan = [item.model_dump() for item in plan]
            done = sum(item.status == "completed" for item in plan)
            await self.context.emit_event(RunnerEvent(
                type="tool_start", message=f"计划进度：已完成 {done}/{len(plan)} 步。",
            ))
            return {"steps": self.plan, "explanation": explanation}

    def tool(self, fn=None, *, annotations=None):
        if fn is None:
            return self.tool
        name = fn.__name__
        if self.preparing and name in _WRITES:
            return fn
        fields = {key: (p.annotation, ... if p.default is Parameter.empty else p.default)
                  for key, p in signature(fn, eval_str=True).parameters.items()}
        model = create_model(name, __config__=ConfigDict(extra="forbid"), **fields)
        self.tools[name] = ToolSpec(name, getdoc(fn) or "", model, fn, name in _READ, name in _WRITES)
        return fn

    async def list_tools(self):
        return tuple(self.tools.values())

    async def call_tool(self, name, arguments=None, *, before=None):
        spec = self.tools[name]
        status = "denied"
        activity = ExecutionActivity(kind=name, status="started") if self.guard.role == "execution" else None
        facts = {}
        try:
            if self.context.tool_call_allowed and not self.context.tool_call_allowed():
                raise LeaseAbort("Task or job lease no longer authorizes tools.")
            try:
                validated = spec.input_model.model_validate_json(json.dumps(arguments or {}), strict=True)
            except ValidationError as error:
                return ToolOutcome(error={"code": "invalid_arguments", "details": validation_details(error)})
            values = dict(validated)
            if before:
                await before()
            self.guard.authorize(name, values)
            if self.guard.role == "execution":
                await self.context.emit_event(RunnerEvent(
                    type="tool_start", message=self.describe(name, values),
                    activity=activity,
                ))
                if self.context.tool_call_allowed and not self.context.tool_call_allowed():
                    raise LeaseAbort("Task or job lease no longer authorizes tools.")
            status = "failed"
            result = await spec.handler(**values)
            status = "completed"
            if name in {"exec_cmd", "run_shell"}:
                facts = {key: result[key] for key in ("exit_code", "elapsed_ms", "log_artifact_id") if key in result}
            if facts.get("exit_code"):
                await self.context.emit_event(RunnerEvent(
                    type="command_result", message=f"命令退出码为 {result['exit_code']}，请查看命令日志。",
                    activity=activity.model_copy(update={**facts, "status": "warning"}) if activity else None,
                ))
            return ToolOutcome(result)
        except ToolExecutionError as exc:
            return ToolOutcome(error={"code": exc.code, "message": redact(str(exc))[:600],
                                      "hint": exc.hint, "retryable": exc.retryable})
        except (WorkspaceInputError, ToolError, FileNotFoundError, NotADirectoryError) as exc:
            detail = "Workspace file or directory missing." if isinstance(exc, OSError) else redact(str(exc))
            return ToolOutcome(error={"code": "policy_denied" if status == "denied" else "tool_rejected",
                                      "message": detail[:600], "retryable": True})
        finally:
            if activity:
                activity = activity.model_copy(update={
                    **facts, "status": "warning" if facts.get("exit_code") else status,
                })
            await self.context.emit_event(RunnerEvent(
                type="tool_audit", message=f"{self.guard.role} {name} {status}", activity=activity,
            ))
