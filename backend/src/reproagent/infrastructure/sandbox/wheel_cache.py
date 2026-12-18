"""Cache only pristine offline pip installations, never a running experiment."""

import asyncio
from hashlib import file_digest, sha256
import json
import logging
from os import fstat
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import BinaryIO

from reproagent.domain.ports import CommandOutput, SandboxError

from .docker_client import DockerClient
from .preflight import wheel_files


LOG = logging.getLogger(__name__)
_MAX_BYTES = 224 * 1024**2  # 192 MiB /deps tmpfs plus tar headers
_ENTRY = re.compile(r"[0-9a-f]{64}\.[0-9a-f]{64}\.tar")


def wheel_fingerprint(directory: Path) -> tuple[tuple[str, str], ...]:
    hashes = []
    for wheel in sorted(wheel_files(directory)):
        with wheel.open("rb") as stream:
            hashes.append((wheel.name, file_digest(stream, "sha256").hexdigest()))
    return tuple(hashes)


class WheelCache:
    def __init__(self, directory: Path, wheels: tuple[tuple[str, str], ...]) -> None:
        self.directory = directory
        self.wheels = wheels

    def key(self, image_id: str, python_version: str | None, requirements: tuple[str, ...]) -> str:
        inputs = ("pip-venv-v1", image_id, python_version, requirements, self.wheels)
        return sha256(json.dumps(inputs).encode()).hexdigest()

    @staticmethod
    def _verified(archive: BinaryIO, path: Path) -> bool:
        if fstat(archive.fileno()).st_size > _MAX_BYTES:
            return False
        digest = file_digest(archive, "sha256").hexdigest()
        archive.seek(0)
        return digest == path.name.split(".")[1]

    async def restore(self, docker: DockerClient, container: str, key: str) -> bool:
        try:
            path = next((p for p in self.directory.glob(f"{key}.*.tar") if _ENTRY.fullmatch(p.name)), None)
            if path is None or path.is_symlink() or not path.is_file():
                return False
            archive = path.open("rb")
        except OSError:
            LOG.warning("Cannot read dependency cache, installing from wheels.", exc_info=True)
            return False
        with archive:
            try:
                if not await asyncio.to_thread(self._verified, archive, path):
                    LOG.warning("Discarding invalid dependency cache entry %s", path.name)
                    archive.close()
                    path.unlink(missing_ok=True)
                    return False
            except OSError:
                LOG.warning("Cannot verify dependency cache, installing from wheels.", exc_info=True)
                return False
            # Stream the verified descriptor. A partial extraction must fail setup.
            await docker.run("exec", "-i", container, "tar", "-C", "/deps", "-xf", "-", data=archive, timeout=120)
            return True

    async def store(self, docker: DockerClient, container: str, key: str) -> None:
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            with TemporaryDirectory(dir=self.directory) as staging, (Path(staging) / "deps.tar").open("wb") as output:
                digest = sha256()

                async def write(chunk: CommandOutput) -> None:
                    if chunk.stream == "stdout":
                        if output.tell() + len(chunk.data) > _MAX_BYTES:
                            raise SandboxError("Dependency cache entry exceeds the archive limit.")
                        digest.update(chunk.data)
                        output.write(chunk.data)

                result = await docker.run(
                    "exec", container, "tar", "-C", "/deps", "-cf", "-", ".",
                    on_output=write, check=False, timeout=120,
                )
                if result.code or not output.tell():
                    LOG.warning("Cannot export dependency cache, Docker exit code %d.", result.code)
                    return
                output.close()
                target = self.directory / f"{key}.{digest.hexdigest()}.tar"
                Path(output.name).replace(target)
                entries = sorted(
                    (p for p in self.directory.iterdir() if _ENTRY.fullmatch(p.name)),
                    key=lambda p: p.stat().st_mtime_ns, reverse=True,
                )
                for old in entries[4:]:
                    old.unlink(missing_ok=True)
        except (OSError, SandboxError, TimeoutError):
            LOG.warning("Cannot populate dependency cache.", exc_info=True)
