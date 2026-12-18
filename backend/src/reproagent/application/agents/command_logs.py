"""Capture each sandbox command independently, including output beyond its model preview."""

from contextlib import ExitStack
import json
from shutil import copyfileobj
from tempfile import SpooledTemporaryFile

from reproagent.domain.models import ArtifactRef
from reproagent.domain.ports import CommandOutput, CommandResult, SandboxError

from .context import ContextBuilder


class CommandLogs:
    def __init__(
        self, stack: ExitStack, builder: ContextBuilder, artifacts: list[ArtifactRef], diagnostics: list[dict],
    ):
        self.builder = builder
        self.artifacts = artifacts
        self.diagnostics = diagnostics
        self.streams = {
            name: stack.enter_context(SpooledTemporaryFile(max_size=65_536)) for name in ("stdout", "stderr")
        }

    async def capture(self, chunk: CommandOutput) -> None:
        if sum(stream.tell() for stream in self.streams.values()) + len(chunk.data) > 8 * 1024**2:
            raise SandboxError("Debug command exceeded the output limit.")
        self.streams[chunk.stream].write(chunk.data)

    async def publish(
        self, argv: tuple[str, ...], cwd: str, result: CommandResult | None,
    ) -> dict[str, str | bool]:
        preview = {"truncated": bool(result and result.truncated)}
        status = {
            "exit_code": result.exit_code if result else None,
            "elapsed_ms": result.elapsed_ms if result else None,
            "interrupted": result is None,
        }
        with SpooledTemporaryFile(max_size=65_536) as transcript:
            transcript.write(json.dumps({"argv": argv, "cwd": cwd, **status}, ensure_ascii=False).encode())
            for name, stream in self.streams.items():
                transcript.write(f"\n--- {name} ---\n".encode())
                if result and not stream.tell():
                    stream.write(getattr(result, name))
                stream.seek(0)
                copyfileobj(stream, transcript)
                # Use both ends of each full stream. A long stdout must not hide the exception on stderr.
                if stream.tell() > 3500:
                    preview["truncated"] = True
                preview[name] = self.builder.preview(stream, limit=3500, marker="see full command log")
                stream.seek(0)
                stream.truncate()
            ref = (await self.builder.retain_stream(transcript, always_publish=True)).artifact
        self.artifacts.append(ref)
        self.diagnostics.append(dict(operation="exec_cmd", artifact_id=ref.artifact_id, **status))
        return {"log_artifact_id": ref.artifact_id, **preview}
