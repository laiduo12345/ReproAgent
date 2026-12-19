"""Task-scoped local tool registry. MCP remains an optional transport."""
from dataclasses import dataclass
from inspect import Parameter, getdoc, signature
from typing import Callable

from fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, ValidationError, create_model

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


class ToolExecutor:
    def __init__(self, gateway, *, preparing=False):
        self.context, self.guard = gateway.context, gateway.guard
        self.tools: dict[str, ToolSpec] = {}
        self.preparing = preparing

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
        try:
            if self.context.tool_call_allowed and not self.context.tool_call_allowed():
                raise LeaseAbort("Task or job lease no longer authorizes tools.")
            try:
                validated = spec.input_model.model_validate(arguments or {}, strict=True)
            except ValidationError as error:
                return ToolOutcome(error={"code": "invalid_arguments", "details": validation_details(error)})
            values = dict(validated)
            if before:
                await before()
            self.guard.authorize(name, values)
            status = "failed"
            result = await spec.handler(**values)
            status = "completed"
            return ToolOutcome(result)
        except ToolExecutionError as exc:
            return ToolOutcome(error={"code": exc.code, "message": redact(str(exc))[:600],
                                      "hint": exc.hint, "retryable": exc.retryable})
        except (WorkspaceInputError, ToolError, FileNotFoundError, NotADirectoryError) as exc:
            detail = "Workspace file or directory missing." if isinstance(exc, OSError) else redact(str(exc))
            return ToolOutcome(error={"code": "policy_denied" if status == "denied" else "tool_rejected",
                                      "message": detail[:600], "retryable": True})
        finally:
            await self.context.emit_event(RunnerEvent(
                type="tool_audit", message=f"{self.guard.role} {name} {status}",
            ))
