from collections.abc import Sequence
from dataclasses import dataclass
from io import BytesIO
import json
from typing import BinaryIO

from reproagent.domain.models import ArtifactRef
from reproagent.infrastructure.storage.runtime_records import Record
from reproagent.domain.ports import ArtifactStore, RunnerError


@dataclass(frozen=True, slots=True)
class ContextOutput:
    text: str
    artifact: ArtifactRef | None = None


class ContextBuilder:
    def __init__(self, artifacts: ArtifactStore, *, threshold: int = 8_192) -> None:
        if threshold < 16:
            raise ValueError("Context threshold must be at least 16 bytes")
        self._artifacts = artifacts
        self._threshold = threshold

    @property
    def store(self):
        return self._artifacts

    async def publish_log(self, chunks):
        # CommandLogs has already reserved and measured both streams.
        return await self._artifacts.publish(chunks, media_type="text/plain")

    async def fit_history(
        self, messages: list[dict], *, prefix: int, max_bytes: int,
    ) -> ArtifactRef | None:
        """Keep the prompt and the latest exchange. Evict earlier exchanges as complete units."""
        sizes = [len(json.dumps(item, ensure_ascii=False).encode()) + 2 for item in messages]
        size = sum(sizes)
        if size <= max_bytes:
            return None
        start = prefix
        for index in range(prefix + 1, len(messages)):
            if messages[index]["role"] != "assistant":
                continue
            size -= sum(sizes[start:index])
            start = index
            if size <= max_bytes:
                archived = await self.retain(
                    json.dumps(messages[prefix:start], ensure_ascii=False).encode(),
                    media_type="application/json", always_publish=True,
                )
                del messages[prefix:start]
                return archived.artifact
        raise RunnerError("The prompt and latest tool exchange exceed the context limit.")

    async def retain_prior_checks(self, prior: Sequence[str], *, latest: str) -> ContextOutput:
        history = "\n\n".join(prior)
        if not history or len(history.encode()) + len(latest.encode()) <= self._threshold:
            return ContextOutput(history)

        stored = await self.retain(history.encode(), always_publish=True)
        return ContextOutput("", stored.artifact)

    async def retain(
        self, data: bytes, *, media_type: str = "text/plain", always_publish: bool = False,
    ) -> ContextOutput:
        return await self.retain_stream(
            BytesIO(data), media_type=media_type, always_publish=always_publish,
        )

    async def retain_stream(
        self, stream: BinaryIO, *, media_type: str = "text/plain", always_publish: bool = False,
    ) -> ContextOutput:
        stream.seek(0, 2)
        length = stream.tell()
        stream.seek(0)
        if length <= self._threshold and not always_publish:
            return ContextOutput(stream.read().decode(errors="replace"))

        async def chunks():
            while chunk := stream.read(65_536):
                yield chunk

        record = Record()
        await record.start(length)
        record.size = length
        artifact = None
        try:
            artifact = await self._artifacts.publish(chunks(), media_type=media_type)
        finally:
            await record.finish(artifact is not None)
        text = self.preview(stream, limit=self._threshold, marker=f"artifact_id={artifact.artifact_id}")
        return ContextOutput(text, artifact)

    @staticmethod
    def preview(stream: BinaryIO, *, limit: int, marker: str) -> str:
        if stream.seek(0, 2) <= limit:
            stream.seek(0)
            return stream.read().decode(errors="replace")
        stream.seek(0)
        size = limit // 2
        head = stream.read(size).decode(errors="replace")
        stream.seek(-size, 2)
        tail = stream.read(size).decode(errors="replace")
        return f"{head}\n[… {marker} …]\n{tail}"
