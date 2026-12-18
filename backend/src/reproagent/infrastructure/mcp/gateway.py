import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal

from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import Middleware
from pydantic import TypeAdapter, ValidationError

from reproagent.domain.models import ExecutionScope, WorkspacePath
from reproagent.domain.ports import RunContext, RunnerEvent
from reproagent.infrastructure.search.public import is_public_documentation_url, is_public_query

Role = Literal["research", "execution"]
_ROLE_TOOLS = {
    "research": frozenset({"search_public", "fetch_public", "read_artifact_slice", "inspect_environment",
                           "list_task_inputs", "validate_plan_environment"}),
    "execution": frozenset({"exec_cmd", "read_file", "write_file", "edit_file", "apply_patch",
                            "list_files", "grep_files", "export_diff", "set_variable", "reset_environment"}),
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
        elif tool in {"read_file", "list_files", "grep_files"}:
            self._path(arguments.get("path", None if tool == "read_file" else "."))
        elif tool == "reset_environment":
            if not self.autonomous or not self.scope.experiment:
                raise ToolError("Reset requires an approved experiment")
        elif tool == "set_variable":
            if not self.autonomous or not self.scope.experiment or arguments.get("name") not in self.scope.experiment.variables:
                raise ToolError("Variable outside approved experiment policy")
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
                if program in _DENIED_PROGRAMS or any(
                    "/proc/" in arg and "/environ" in arg for arg in argv[1:]
                ):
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
        if tool in {"write_file", "edit_file"}:
            path = self._path(arguments.get("path"))
            fields = ("content",) if tool == "write_file" else ("old_text", "new_text")
            if any(not isinstance(arguments.get(key), str) or len(arguments[key]) > 65_536 for key in fields):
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
        if not isinstance(patch, str) or len(patch) > 131_072 or not patch.startswith("diff --git ") or "\0" in patch:
            raise ToolError("Expected a Git unified text patch")
        missing = {}
        target = ""
        stage = "hunk"
        old = new = 0
        for line in patch.removesuffix("\n").split("\n"):
            if stage == "hunk" and line == "\\ No newline at end of file":
                continue
            if old or new:
                if not line.startswith((" ", "+", "-")):
                    raise ToolError("Incomplete patch hunk")
                old -= int(line[0] != "+")
                new -= int(line[0] != "-")
                if min(old, new) < 0:
                    raise ToolError("Invalid patch hunk counts")
                continue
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
        if stage != "hunk" or old or new:
            raise ToolError("Incomplete text patch")
        return tuple(missing)


class RepairInputError(ToolError):
    """Only explicitly sanitized, retryable errors may be returned to the model."""

    def __init__(self, detail: str):
        super().__init__("Repair input: " + detail)


class ToolGateway(Middleware):
    def __init__(self, context: RunContext, guard: PolicyGuard) -> None:
        self.context = context
        self.guard = guard

    async def on_call_tool(self, context, call_next):
        tool = context.message.name
        label = tool if tool in _ROLE_TOOLS[self.guard.role] else "unknown"
        status = "denied"
        try:
            active = self.context.tool_call_allowed
            if active is not None and not active():
                raise ToolError("Task or job lease no longer authorizes tool calls")
            try:
                self.guard.authorize(tool, context.message.arguments or {})
            except ToolError as error:
                if self.guard.autonomous:
                    raise RepairInputError(str(error)) from None
                raise
            status = "failed"
            result = await call_next(context)
            status = "completed"
            return result
        finally:
            await self.context.emit_event(RunnerEvent(
                type="tool_audit", message=f"{self.guard.role} {label} {status}",
            ))
