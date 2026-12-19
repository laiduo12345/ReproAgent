"""Local Docker CLI transport with bounded output and no inherited credentials."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
from typing import BinaryIO, Literal

from reproagent.infrastructure.storage.live_budget import active_timeout
from reproagent.domain.ports import CommandOutput, SandboxError


@dataclass
class ProcessResult:
    code: int
    stdout: bytes
    stderr: bytes
    truncated: bool


class DockerClient:
    def __init__(self, config_dir: Path, executable: str | None = None) -> None:
        self.executable = executable or shutil.which("docker")
        self.config_dir = config_dir

    async def run(
        self, *args: str, data: bytes | Path | BinaryIO | None = None, timeout: float = 30,
        limit: int = 128 * 1024, on_output: Callable[[CommandOutput], Awaitable[None]] | None = None,
        check: bool = True,
        exchange: Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]] | None = None,
        cwd: Path | None = None, output: Path | None = None,
    ) -> ProcessResult:
        if isinstance(data, Path):
            with data.open("rb") as stream:
                return await self.run(*args, data=stream, timeout=timeout, limit=limit, on_output=on_output,
                                      check=check, exchange=exchange, cwd=cwd, output=output)
        if self.executable is None:
            raise SandboxError("Docker CLI was not found.")
        environment = {"PATH": os.defpath, "HOME": str(self.config_dir), "LC_ALL": "C"}
        with_input = asyncio.subprocess.PIPE if exchange or isinstance(data, bytes) else data or asyncio.subprocess.DEVNULL
        try:
            proc = await asyncio.create_subprocess_exec(
                self.executable, "--config", str(self.config_dir),
                "--host", "unix:///var/run/docker.sock", *args, env=environment,
                stdin=with_input, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
            )
        except OSError as error:
            raise SandboxError(f"Cannot start Docker CLI: {error.strerror}") from error

        async def drain(reader, stream: Literal["stdout", "stderr"]) -> tuple[bytes, bool]:
            if stream == "stdout" and exchange:
                try:
                    await exchange(reader, proc.stdin)
                finally:
                    proc.stdin.close()
            if stream == "stdout" and output is not None:
                with output.open("xb") as target:
                    while chunk := await reader.read(1 << 20):
                        if target.tell() + len(chunk) > limit:
                            raise SandboxError("Workspace exceeds the task disk limit.")
                        target.write(chunk)
                return b"", False
            preview = bytearray()
            truncated = False
            while chunk := await reader.read(16 * 1024):
                remaining = (min(limit, 131072) if output else limit) - len(preview)
                preview.extend(chunk[:remaining])
                truncated |= len(chunk) > remaining
                if on_output is not None:
                    await on_output(CommandOutput(stream=stream, data=chunk))
            return bytes(preview), truncated

        async def feed() -> None:
            if proc.stdin is not None and isinstance(data, bytes):
                try:
                    proc.stdin.write(data)
                    await proc.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    proc.stdin.close()

        tasks = [
            asyncio.create_task(drain(proc.stdout, "stdout")),
            asyncio.create_task(drain(proc.stderr, "stderr")),
            asyncio.create_task(feed()),
        ]
        try:
            async with active_timeout(timeout):
                stdout, stderr, _ = await asyncio.gather(*tasks)
                code = await proc.wait()
        except BaseException:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            # Drain any pipe data buffered between cancelling the readers and killing Docker.
            await proc.communicate()
            raise

        result = ProcessResult(code, stdout[0], stderr[0], stdout[1] or stderr[1])
        if check and (result.code or result.truncated):
            detail = result.stderr.decode("utf-8", errors="replace").strip()
            if result.truncated:
                detail = "Docker output exceeded its limit."
            raise SandboxError(f"Docker {args[0]} failed: {detail or result.code}")
        return result

    async def json(self, *args: str):
        return json.loads((await self.run(*args)).stdout)
