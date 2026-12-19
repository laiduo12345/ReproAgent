from reproagent.application.agents.tool_executor import ToolExecutor
from collections.abc import Awaitable, Callable
from typing import Annotated, Literal
from .slices import numbered, log_slice

from fastmcp import FastMCP
from pydantic import Field

from reproagent.domain.ports import CommandOutput, CommandResult, SandboxProvider, WorkspaceInputError

from .gateway import ToolGateway
from reproagent.application.agents.errors import ToolExecutionError


async def _query[T](operation: Awaitable[T]) -> T:
    try:
        return await operation
    except WorkspaceInputError as error:
        raise ToolExecutionError(str(error)) from None


def create_execution_server(
    provider: SandboxProvider,
    *,
    sandbox_id: str,
    gateway: ToolGateway,
    reset: Callable[[], Awaitable[str]] | None = None,
    on_output: Callable[[CommandOutput], Awaitable[None]] | None = None,
    on_command: Callable[[tuple[str, ...], str, CommandResult | None], Awaitable[dict[str, str | bool]]] | None = None,
    local: bool = False,
    preparing: bool = False,
    logs=None,
) -> FastMCP | ToolExecutor:
    """Bind execution tools to one caller-assigned sandbox."""
    server = ToolExecutor(gateway, preparing=preparing) if local else FastMCP("execution-mcp", middleware=[gateway], mask_error_details=True)

    if local and logs:
        server.readable = logs.readable
    policy = gateway.guard.scope.experiment
    if policy and reset and gateway.guard.autonomous:
        @server.tool
        async def reset_environment() -> None:
            """Discard this candidate's files and packages. Rebuild from the original lock. Quotas are retained."""
            nonlocal sandbox_id
            sandbox_id = await reset()

    if policy and policy.variables and gateway.guard.autonomous:
        @server.tool
        async def set_variable(name: str, value: Annotated[str, Field(max_length=2048)] | None) -> None:
            """Set an approved non-secret variable for all following commands and reconstruction. Null unsets it."""
            provider.configure_variable(sandbox_id, name, value)

    @server.tool
    async def exec_cmd(
        argv: Annotated[list[str], Field(min_length=1, max_length=64)],
        timeout_ms: Annotated[int, Field(ge=1, le=1_200_000)] = 60_000,
        cwd: str = ".",
    ) -> dict[str, str | int | bool]:
        """Run argv in the isolated workspace. Use /tmp for scratch and file tools for new names."""
        result = None
        preview = {}
        try:
            result = await provider.exec_cmd(
                sandbox_id, tuple(argv), timeout_ms=timeout_ms, cwd=cwd, on_output=on_output,
                **({"repair": True} if gateway.guard.autonomous else {}),
            )
        finally:
            if on_command:
                preview = await on_command(tuple(argv), cwd, result)
        return {
            "exit_code": result.exit_code,
            "elapsed_ms": result.elapsed_ms,
            "stdout": result.stdout.decode("utf-8", errors="replace"),
            "stderr": result.stderr.decode("utf-8", errors="replace"),
            "truncated": result.truncated,
            **preview,
        }

    if local and policy and gateway.guard.autonomous and not preparing:
        @server.tool
        async def run_shell(
            command: Annotated[str, Field(min_length=1, max_length=65536)],
            cwd: str = ".", timeout_ms: Annotated[int, Field(ge=1, le=1_200_000)] = 120_000,
            max_output_tokens: Annotated[int, Field(ge=128, le=8000)] = 3000,
        ) -> dict:
            """Run pipelines or redirections inside the authorized experiment only. Timeout returns code 124."""
            wrapper = ('export EXPERIMENT_PATH="$PATH"; '
                       'if [ -x /bin/bash ]; then exec /bin/bash -lc "$1"; else exec /bin/sh -lc "$1"; fi')
            return await exec_cmd(["/bin/sh", "-c", wrapper, "shell", 'export PATH="$EXPERIMENT_PATH"; ' + command],
                                  timeout_ms=timeout_ms, cwd=cwd)

    if logs is not None:
        @server.tool
        async def read_log_slice(
            artifact_id: str, offset: Annotated[int, Field(ge=1)] = 1,
            limit: Annotated[int, Field(ge=1, le=500)] = 150,
            grep: Annotated[str, Field(max_length=200)] | None = None,
        ) -> str:
            """Read numbered lines from this attempt's saved tool output or command log. grep is literal."""
            ref = next((r for r in logs.readable if r.artifact_id == artifact_id), None)
            if not ref:
                raise ToolExecutionError("Log unavailable in this attempt.", "log_unavailable")
            return await log_slice(logs.builder.store, ref, offset, limit, grep)

    @server.tool
    async def read_file(
        path: str, offset: Annotated[int, Field(ge=1)] = 1,
        limit: Annotated[int, Field(ge=1, le=500)] = 200,
        mode: Literal["slice", "indentation"] = "slice", anchor_line: Annotated[int, Field(ge=1)] | None = None,
        max_levels: Annotated[int, Field(ge=0, le=64)] = 0,
        include_siblings: bool = False, include_header: bool = True,
        max_lines: Annotated[int, Field(ge=1, le=500)] | None = None,
        start: Annotated[int, Field(ge=0)] | None = None, stop: Annotated[int, Field(ge=0)] | None = None,
    ) -> str:
        """Read numbered lines from 1, or an indentation block around anchor_line. start/stop are legacy byte offsets."""
        if start is not None or stop is not None or not local:
            start = start or 0
            stop = start + 16_384 if stop is None else stop
            if not 0 <= stop - start <= 16_384:
                raise ToolExecutionError("File slice is outside the permitted range")
            data = await _query(provider.read_file(sandbox_id, path, start=start, stop=stop))
            return data.decode("utf-8", errors="replace")
        data = await _query(provider.read_file(sandbox_id, path, start=0, stop=64 * 1024**2))
        return numbered(data, offset, limit, mode=mode, anchor_line=anchor_line, max_levels=max_levels,
                        include_siblings=include_siblings, include_header=include_header, max_lines=max_lines)

    @server.tool
    async def write_file(path: str, content: Annotated[str, Field(max_length=262_144)]) -> None:
        """Write text inside the assigned sandbox."""
        await provider.write_file(sandbox_id, path, content.encode())

    @server.tool
    async def edit_file(
        path: str, old_text: Annotated[str, Field(min_length=1, max_length=262_144)],
        new_text: Annotated[str, Field(max_length=262_144)], replace_all: bool = False,
    ) -> dict[str, int]:
        """Replace one exact UTF-8 substring. Multiple matches require replace_all=true."""
        limit = 64 * 1024**2
        source = await _query(provider.read_file(sandbox_id, path, start=0, stop=limit))
        try:
            text = source.decode()
        except UnicodeDecodeError:
            raise ToolExecutionError("Expected a UTF-8 text file") from None
        count = text.count(old_text)
        if not count:
            needle = old_text.splitlines()[0].strip()
            candidates = [str(i) for i, line in enumerate(text.splitlines(), 1)
                          if needle and needle in line][:5]
            hint = " Check lines " + ", ".join(candidates) if candidates else " Read the file again"
            raise ToolExecutionError("No exact match." + hint)
        if count > 1 and not replace_all:
            raise ToolExecutionError("More than one match. Supply more context or set replace_all")
        if len(source) + count * (len(new_text.encode()) - len(old_text.encode())) > limit:
            raise ToolExecutionError("Replacement exceeds the workspace limit")
        await provider.write_file(sandbox_id, path, text.replace(old_text, new_text).encode())
        return {"replaced": count}

    @server.tool
    async def grep_files(
        pattern: Annotated[str, Field(min_length=1, max_length=512)], path: str = ".",
        include: str | None = None, case_insensitive: bool = False,
        context_lines: Annotated[int, Field(ge=0, le=5)] = 0, limit: Annotated[int, Field(ge=1, le=100)] = 64,
    ) -> list[dict]:
        """Search visible text files by regex. Up to 64 matches, first 16 KiB per line, 1-based lines."""
        options = {}
        if include or case_insensitive or context_lines or limit != 64:
            options = dict(include=include, case_insensitive=case_insensitive, context_lines=context_lines, limit=limit)
        matches = await _query(provider.grep_files(sandbox_id, pattern, path, protected=gateway.guard.protected, **options))
        return [m for m in matches if gateway.guard.visible(m["path"])]

    @server.tool
    async def apply_patch(patch: Annotated[str, Field(min_length=1, max_length=524_288)]) -> None:
        """Apply *** Begin Patch with *** Add/Update/Delete File: path, optional *** Move to: path,
        @@ anchor and context/+/- lines, ending *** End Patch. Git unified diff is supported too."""
        await _query(provider.apply_patch(sandbox_id, patch.encode()))

    @server.tool
    async def list_files(path: str = ".") -> list[dict[str, str | bool]]:
        """List visible workspace files and whether each may be modified."""
        guard = gateway.guard
        return [
            {"path": name, "writable": guard._in_scope(name)}
            for name in await _query(provider.list_files(sandbox_id, path)) if guard.visible(name)
        ]

    @server.tool
    async def export_diff() -> str:
        """Return the assigned sandbox's working tree diff."""
        return (await provider.export_diff(sandbox_id)).decode("utf-8", errors="replace")

    if local:
        @server.tool
        async def delete_file(path: str) -> None:
            """Remove one approved regular file."""
            if any(c in path for c in "\r\n"):
                raise ToolExecutionError("Invalid file name.")
            patch = f"*** Begin Patch\n*** Delete File: {path}\n*** End Patch\n"
            await _query(provider.apply_patch(sandbox_id, patch.encode()))

        @server.tool
        async def list_dir(
            path: str = ".", depth: Annotated[int, Field(ge=1, le=4)] = 2,
            offset: Annotated[int, Field(ge=1)] = 1, limit: Annotated[int, Field(ge=1, le=200)] = 50,
        ) -> str:
            """List visible paths with / for directories and read/write markers, paged from 1."""
            prefix = "" if path == "." else path.strip("/") + "/"
            entries = {}
            for item in await list_files(path):
                parts = item["path"].removeprefix(prefix).split("/")
                for n in range(1, min(depth, len(parts)) + 1):
                    key = "/".join(parts[:n]) + ("/" if n < len(parts) else "")
                    entries[key] = entries.get(key, False) or item["writable"]
            names = sorted(entries)[offset-1:offset-1+limit]
            return "\n".join(("[rw] " if entries[name] else "[ro] ") + name for name in names)

    return server
