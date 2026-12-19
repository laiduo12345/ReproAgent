"""Task-scoped local tool registry. MCP remains an optional transport."""
import json
import re
from dataclasses import dataclass
from inspect import Parameter, getdoc, signature
from typing import Annotated, Callable, Literal

from fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from reproagent.domain.execution_events import ExecutionActivity
from reproagent.domain.ports import RunnerEvent, WorkspaceInputError
from reproagent.domain.research_events import TOOL_SUMMARIES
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


def execution_start(name, values, scope):
    """Describe authorized operations without echoing commands, file contents or settings."""
    if name in {"read_file", "write_file", "edit_file", "delete_file"}:
        path = values["path"]
        if (name != "read_file" or path in scope.writable_paths) and path.isprintable() and len(path) <= 180:
            action = {"read_file": "读取", "write_file": "写入", "edit_file": "修改", "delete_file": "删除"}[name]
            filename = path.rsplit("/", 1)[-1].lower()
            kind = "文件"
            if filename in {"requirements.txt", "pipfile", "poetry.lock", "uv.lock"}:
                kind = "依赖文件"
            elif filename.endswith(".py"):
                kind = " Python 源文件"
            elif filename in {".env", "config.yaml", "config.yml", "config.json"} or filename.endswith((".toml", ".ini", ".cfg")):
                kind = "配置文件"
            return f"正在{action}{kind} {redact(path)}。"
    if name == "set_variable":
        action = "取消设置" if values["value"] is None else "设置"
        return f"正在{action}环境变量 {values['name']}。"
    if name in {"exec_cmd", "run_shell"}:
        # Only classify well-known command prefixes. Never log shell text or arguments.
        argv = values["argv"] if name == "exec_cmd" else values["command"].split(maxsplit=5)
        if argv and re.fullmatch(r"(?:.*/)?python(?:3(?:\.\d+)?)?", argv[0]):
            if argv[1:2] != ["-m"]:
                if len(argv) > 1 and argv[1] in scope.writable_paths and argv[1].isprintable() and argv[1].endswith(".py"):
                    return f"正在运行 Python 脚本 {redact(argv[1])[:180]}。"
                return "正在运行 Python 代码。"
            argv = argv[2:]
        if argv and argv[0] in {"pip", "pip3", "apt", "apt-get"}:
            if argv[1:2] == ["install"]:
                return "正在安装依赖。"
            if argv[1:2] in (["uninstall"], ["remove"]):
                return "正在移除依赖。"
        if argv and argv[0] in {"pytest", "unittest"}:
            return "正在运行测试。"
    return TOOL_SUMMARIES.get(name, "正在调用工具。")


def validation_details(error):
    return [{"loc": list(e["loc"]), "msg": redact(e["msg"])[:300]}
            for e in error.errors(include_input=False, include_context=False, include_url=False)[:16]]


class PlanItem(BaseModel):
    step: str = Field(min_length=1, max_length=240)
    status: Literal["pending", "in_progress", "completed"]


class ToolExecutor:
    def __init__(self, gateway, *, preparing=False):
        self.context, self.guard = gateway.context, gateway.guard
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
                    type="tool_start", message=execution_start(name, values, self.guard.scope), activity=activity,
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
