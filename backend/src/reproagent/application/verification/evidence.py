"""Bounded command evidence and execution deadlines."""

import json
from time import monotonic

from reproagent.infrastructure.storage.live_budget import current
from reproagent.domain.models import ArtifactRef
from reproagent.domain.ports import ArtifactStore, CommandResult, SandboxTimeout


class Deadline:
    def __init__(self, milliseconds: int) -> None:
        self._end = monotonic() + milliseconds / 1000

    def remaining_ms(self) -> int:
        if current.get():
            # The worker controls cumulative time, commands keep their own safety ceiling.
            return 1_200_000
        remaining = int((self._end - monotonic()) * 1000)
        if remaining <= 0:
            raise SandboxTimeout("Verification execution time budget expired.")
        return remaining


async def publish_command(
    store: ArtifactStore, label: str, argv: tuple[str, ...], result: CommandResult,
) -> ArtifactRef:
    payload = {
        "label": label, "argv": argv, "exit_code": result.exit_code, "elapsed_ms": result.elapsed_ms,
        "stdout": result.stdout.decode("utf-8", "replace"),
        "stderr": result.stderr.decode("utf-8", "replace"), "truncated": result.truncated,
    }

    async def chunks():
        yield json.dumps(payload, ensure_ascii=False).encode("utf-8")

    return await store.publish(chunks(), media_type="application/json")
