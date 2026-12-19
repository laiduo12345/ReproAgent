import re
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import Literal

from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import Middleware
from pydantic import TypeAdapter, ValidationError

from reproagent.domain.execution_events import ExecutionActivity
from reproagent.domain.models import ExecutionScope, WorkspacePath
from reproagent.domain.ports import RunContext, RunnerEvent, WorkspaceInputError
from reproagent.infrastructure.mcp.execution_summary import ExecutionHints, execution_start
from reproagent.infrastructure.sandbox.patch_v4a import parse
from reproagent.infrastructure.search.public import is_public_documentation_url, is_public_query

Role = Literal["research", "execution"]
EXECUTION_TOOLS = frozenset({
    "exec_cmd", "read_file", "write_file", "edit_file", "apply_patch", "list_files", "list_dir",
    "delete_file", "read_log_slice", "run_shell", "update_plan", "grep_files", "export_diff",
    "set_variable", "reset_environment",
})
_ROLE_TOOLS = {
    "research": frozenset({"acquire_input", "inspect_input", "process_input", "select_input",
                           "search_public", "fetch_public", "read_artifact_slice", "inspect_environment",
                           "list_task_inputs", "validate_plan_environment", "update_plan", "update_goal_facts", "set_direction"}),
    "execution": EXECUTION_TOOLS,
}
_PATH = TypeAdapter(WorkspacePath)
_PROTECTED_ROOTS = (".git", "tests", "oracle")
_PRIVILEGED_OR_SHELL = frozenset({
    "sudo", "su", "doas", "sh", "bash", "dash", "zsh", "fish", "cmd", "powershell", "pwsh",
    "rm", "rmdir", "unlink", "chmod", "chown", "env", "printenv", "set", "curl", "wget", "ssh",
    "scp", "docker", "podman",
})
# Never use the relaxed policy for baseline commands or verification.
_DENIED_PROGRAMS = (_PRIVILEGED_OR_SHELL - {"rm", "rmdir", "unlink", "chmod"}) | {
    "sudoedit", "runuser", "pkexec", "mount", "umount", "unshare", "nsenter", "chroot",
    "sftp", "ftp", "telnet", "nc", "ncat", "netcat", "socat", "ping", "dig", "nslookup", "host",
    "kubectl", "nerdctl", "ctr", "runc", "crictl", "export", "setenv", "declare", "xargs", "busybox",
}
_PATCH_HEADER = re.compile(r"diff --git a/([^\s]+) b/([^\s]+)")
_PATCH_TARGET = re.compile(r"(---|\+\+\+) ((?:[ab]/[^\s]+)|/dev/null)")
_HUNK = re.compile(r"@@ -\d+(?:,(\d{1,9}))? \+\d+(?:,(\d{1,9}))? @@(?: .*)?")


@dataclass(frozen=True)
class PolicyGuard:
    role: Role
    scope: ExecutionScope = ExecutionScope()
    protected_paths: tuple[str, ...] = ()
    approved_commands: frozenset[tuple[str, tuple[str, ...]]] = frozenset()
    autonomous: bool = False

    @property
    def protected(self) -> tuple[str, ...]:
        return (*_PROTECTED_ROOTS, *self.protected_paths)

    def visible(self, path: str) -> bool:
        return not (
            any(part.lower() in (".git", "__pycache__") for part in path.split("/"))
            or any(path == root or path.startswith(root + "/") for root in self.protected)
        )

    def authorize(self, tool: str, arguments: dict) -> None:
        if tool not in _ROLE_TOOLS[self.role]:
            raise ToolError("Tool is unavailable for this role")
        if tool == "search_public":
            if not is_public_query(arguments.get("query")):
                raise ToolError("Expected public keywords without secrets or local paths")
        elif tool == "fetch_public":
            if not is_public_documentation_url(arguments.get("url")):
                raise ToolError("Expected a public HTTPS URL without credentials")
        elif tool in {"read_file", "list_files", "list_dir", "grep_files"}:
            self._path(arguments.get("path", None if tool == "read_file" else "."))
        elif tool == "reset_environment":
            if not self.autonomous or not self.scope.experiment:
                raise ToolError("Reset requires an approved experiment")
        elif tool == "set_variable":
            if not self.autonomous or not self.scope.experiment or arguments.get("name") not in self.scope.experiment.variables:
                raise ToolError("Variable outside approved experiment policy")
        elif tool == "run_shell":
            self._path(arguments.get("cwd", "."))
            if not self.autonomous or not self.scope.experiment or "\0" in arguments["command"]:
                raise ToolError("Shell requires an authorized experiment and a valid command")
        elif tool == "exec_cmd":
            cwd = self._path(arguments.get("cwd", "."))
            argv = arguments.get("argv")
            if (
                not isinstance(argv, list) or not argv or len(argv) > 64
                or not all(isinstance(arg, str) and "\0" not in arg for arg in argv)
                or not argv[0] or sum(len(arg.encode()) for arg in argv) > 65_536
            ):
                raise ToolError("Expected a nonempty bounded command argument array")
            if not self.autonomous and (cwd, tuple(argv)) not in self.approved_commands:
                raise ToolError("Command is outside the host-approved command list")
            executable = PurePosixPath(argv[0].replace("\\", "/")).name
            program = executable.casefold().removesuffix(".exe")
            if self.autonomous:
                if not self.scope.experiment and (program in _DENIED_PROGRAMS or any(
                    "/proc/" in arg and "/environ" in arg for arg in argv[1:]
                )):
                    raise ToolError("Command form is forbidden for execution tools")
            elif program in _PRIVILEGED_OR_SHELL or (
                program.startswith(("python", "pypy"))
                and any(arg.startswith("-c") for arg in argv[1:])
            ):
                raise ToolError("Command form is forbidden for execution tools")
        elif self.missing_paths(tool, arguments):
            raise ToolError("Write is outside the approved workspace paths")

    def missing_paths(self, tool: str, arguments: dict) -> tuple[str, ...]:
        if tool == "apply_patch":
            return self.missing_patch_paths(arguments.get("patch"))
        if tool in {"write_file", "edit_file", "delete_file"}:
            path = self._path(arguments.get("path"))
            if tool == "delete_file":
                return () if self._in_scope(path) else (path,)
            fields = ("content",) if tool == "write_file" else ("old_text", "new_text")
            if any(not isinstance(arguments.get(key), str) or len(arguments[key].encode()) > 256 * 1024 for key in fields):
                raise ToolError("Expected bounded text for each file argument")
            if tool == "edit_file" and (not arguments["old_text"] or type(arguments.get("replace_all", False)) is not bool):
                raise ToolError("Expected nonempty old_text and boolean replace_all")
            if not self._in_scope(path):
                return (path,)
        return ()

    def _path(self, path: object) -> str:
        try:
            path = _PATH.validate_python(path, strict=True)
        except ValidationError:
            raise ToolError("Invalid workspace-relative path") from None

        if not self.visible(path):
            raise ToolError("Operation targets a protected workspace path")
        return path

    def _in_scope(self, path: str) -> bool:
        def below(candidate: str, parent: str) -> bool:
            return parent == "." or candidate == parent or candidate.startswith(parent + "/")

        if path == "." or not self.visible(path) or any(below(root, path) for root in self.protected):
            raise ToolError("Write targets a protected workspace path")
        return any(below(path, root) for root in self.scope.writable_paths)

    def missing_patch_paths(self, patch: object) -> tuple[str, ...]:
        """Only ordinary, otherwise permitted file targets can be proposed for review."""
        if isinstance(patch, str) and patch.startswith("*** Begin Patch"):
            try:
                edits = parse(patch)
            except WorkspaceInputError as error:
                raise ToolError(str(error)) from None
            return tuple(path for edit in edits for path in (edit.path, edit.target)
                         if path is not None and not self._in_scope(self._path(path)))
        if not isinstance(patch, str) or len(patch) > 524_288 or not patch.startswith("diff --git ") or "\0" in patch:
            raise ToolError("Expected a Git unified text patch")
        missing = {}
        target = ""
        stage = "hunk"
        old = new = 0
        inconsistent = False
        for line in patch.removesuffix("\n").split("\n"):
            if stage == "hunk" and (line.startswith((" ", "+", "-")) or line == "\\ No newline at end of file"):
                if line[0] != "\\":
                    old -= int(line[0] != "+")
                    new -= int(line[0] != "-")
                continue
            inconsistent |= bool(old or new)
            if line.startswith("diff --git "):
                header = _PATCH_HEADER.fullmatch(line)
                if stage != "hunk" or header is None or header[1] != header[2]:
                    raise ToolError("Patch must keep the same relative path")
                target = self._path(header[1])
                if not self._in_scope(target):
                    missing[target] = None
                stage = "old"
            elif stage in ("old", "new") and line.startswith(("--- ", "+++ ")):
                match = _PATCH_TARGET.fullmatch(line)
                marker, prefix = ("---", "a/") if stage == "old" else ("+++", "b/")
                if not match or match[1] != marker or match[2] not in ("/dev/null", prefix + target):
                    raise ToolError("Invalid patch target")
                stage = "new" if stage == "old" else "body"
            elif stage == "old" and (line.startswith("index ") or line in {
                "new file mode 100644", "deleted file mode 100644", "new file mode 100755", "deleted file mode 100755",
            }):
                continue
            elif stage in ("body", "hunk") and (hunk := _HUNK.fullmatch(line)):
                old, new = (int(size or 1) for size in hunk.groups())
                if not (old or new):
                    raise ToolError("Empty patch hunk")
                stage = "hunk"
            else:
                raise ToolError("Unsupported patch operation")
        if stage != "hunk" or not target:
            raise ToolError("Incomplete text patch")
        # git --recount can fix counts within the existing scope. Never ask for
        # more permissions on the basis of a malformed patch.
        if missing and (inconsistent or old or new):
            raise ToolError("Invalid patch hunk counts")
        return tuple(missing)


class ToolGateway(Middleware):
    def __init__(self, context: RunContext, guard: PolicyGuard, *, hints: ExecutionHints = ExecutionHints()) -> None:
        self.context = context
        self.guard = guard
        self.hints = hints

    def describe(self, tool, arguments):
        # A write to a new file in an approved directory already publishes its path.
        # Later script runs can name that file, but arbitrary command arguments remain private.
        if tool in {"write_file", "edit_file"}:
            self.hints = replace(self.hints, paths=self.hints.paths | {arguments["path"]})
        return execution_start(tool, arguments, self.guard.scope, self.hints)

    async def on_call_tool(self, context, call_next):
        tool = context.message.name
        label = tool if tool in _ROLE_TOOLS[self.guard.role] else "unknown"
        status = "denied"
        activity = ExecutionActivity(kind=label, status="started") if self.guard.role == "execution" else None
        facts = {}
        try:
            active = self.context.tool_call_allowed
            if active is not None and not active():
                raise ToolError("Task or job lease no longer authorizes tool calls")
            self.guard.authorize(tool, context.message.arguments or {})
            if activity:
                await self.context.emit_event(RunnerEvent(
                    type="tool_start", activity=activity,
                    message=self.describe(label, context.message.arguments or {}),
                ))
                if active is not None and not active():
                    raise ToolError("Task or job lease no longer authorizes tool calls")
            status = "failed"
            result = await call_next(context)
            data = getattr(result, "structured_content", None)
            if label in {"exec_cmd", "run_shell"} and isinstance(data, dict):
                facts = {key: data[key] for key in ("exit_code", "elapsed_ms") if key in data}
            status = "completed"
            return result
        finally:
            if activity:
                activity = activity.model_copy(update={
                    **facts, "status": "warning" if facts.get("exit_code") else status,
                })
            await self.context.emit_event(RunnerEvent(
                type="tool_audit", message=f"{self.guard.role} {label} {status}", activity=activity,
            ))
