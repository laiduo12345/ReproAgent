"""Capture each sandbox command independently, including output beyond its model preview."""

from contextlib import ExitStack
import json
from tempfile import SpooledTemporaryFile

from reproagent.domain.models import ArtifactRef
from reproagent.domain.ports import CommandOutput, CommandResult
from reproagent.infrastructure.storage.runtime_records import Record

from .context import ContextBuilder


class CommandLogs:
    def __init__(
        self, stack: ExitStack, builder: ContextBuilder, artifacts: list[ArtifactRef], diagnostics: list[dict],
    ):
        self.builder = builder
        self.record = Record()
        self.artifacts = artifacts
        self.readable = []
        self.diagnostics = diagnostics
        self.streams = {
            name: stack.enter_context(SpooledTemporaryFile(max_size=65_536)) for name in ("stdout", "stderr")
        }

    async def capture(self, chunk: CommandOutput) -> None:
        await self.record.write(self.streams[chunk.stream], chunk.data)

    async def publish(
        self, argv: tuple[str, ...], cwd: str, result: CommandResult | None,
    ) -> dict[str, str | bool]:
        preview = {"truncated": bool(result and result.truncated)}
        status = {
            "exit_code": result.exit_code if result else None,
            "elapsed_ms": result.elapsed_ms if result else None,
            "interrupted": result is None,
        }
        record, self.record = self.record, Record()
        ref = None
        try:
            if result and not record.size:
                for name, stream in self.streams.items():
                    await record.write(stream, getattr(result, name))
            status["record_limit"] = record.interrupted

            async def chunks():
                yield json.dumps({"argv": argv, "cwd": cwd, **status}, ensure_ascii=False).encode()
                for name, stream in self.streams.items():
                    yield f"\n--- {name} ---\n".encode()
                    stream.seek(0)
                    while data := stream.read(65_536):
                        yield data

            for name, stream in self.streams.items():
                if stream.tell() > 3500:
                    preview["truncated"] = True
                preview[name] = self.builder.preview(stream, limit=3500, marker="see full command log")
            ref = await self.builder.publish_log(chunks())
        finally:
            for stream in self.streams.values():
                stream.seek(0)
                stream.truncate()
            await record.finish(ref is not None)
        self.artifacts.append(ref)
        self.readable.append(ref)
        self.diagnostics.append(dict(operation="exec_cmd", artifact_id=ref.artifact_id, **status))
        return {"log_artifact_id": ref.artifact_id, **preview}
