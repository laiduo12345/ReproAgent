"""One job's package broker. All pipe frames, including those from container root, are untrusted."""

import asyncio
from hashlib import sha256
from io import BytesIO
import json
import lzma
from pathlib import Path
import re
from time import monotonic
from urllib.parse import unquote

from packaging.utils import parse_wheel_filename

from reproagent.domain.ports import DownloadUsage, RunnerError, SandboxError
from reproagent.infrastructure.search.public import _SIZE_ERROR, fetch_public_bytes
from .preflight import DEBIAN_MIRROR, EnvironmentUnsupported
from .wheels import WheelIndex, _WHEEL, _RESOLVER

_DIST = "dists/bookworm/"
_BASE = "http://127.0.0.1:18123"
CONFIG = f"""
from pathlib import Path
Path('/etc/pip.conf').write_text('[global]\\nindex-url = {_BASE}/simple/\\nonly-binary = :all:\\ndisable-pip-version-check = true\\nno-cache-dir = true\\ntimeout = 100\\nretries = 1\\n')
if Path('/etc/apt').exists():
    for source in Path('/etc/apt/sources.list.d').glob('*'):
        source.unlink()
    Path('/etc/apt/sources.list').write_text('deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] {_BASE}/debian bookworm main\\n')
    Path('/etc/apt/apt.conf.d/99experiment').write_text('Acquire::Languages "none";\\nAcquire::By-Hash "no";\\nAcquire::PDiffs "false";\\nAcquire::http::Timeout "100";\\n')
"""


class PackageBroker:
    def __init__(self, docker, image, policy, directory: Path, local, check_owner, arch):
        self.policy, self.image, self.docker = policy, image, docker
        self.check_owner, self.arch = check_owner, arch
        self.directory = directory
        directory.mkdir(exist_ok=True)
        mirror = policy.version == 3
        self.debian_url = f"https://{DEBIAN_MIRROR if mirror else 'deb.debian.org'}/debian/"
        self.index = WheelIndex(directory, None, check_owner, mirror=mirror)
        self.local = WheelIndex(directory, local, check_owner) if local else None
        self.index.fetch = self.fetch
        self.index.remaining = 1 << 30
        self.usage = DownloadUsage()
        self.metadata = {}
        self.downloads = {}
        self.debs = {}
        self.ready = asyncio.Event()

    async def fetch(self, url, *, limit, accept="*/*"):
        usage = self.usage
        await asyncio.to_thread(self.check_owner)
        if usage.requests >= self.policy.max_requests:
            usage.exhausted = "requests"
        if usage.size >= self.policy.max_bytes:
            usage.exhausted = "bytes"
        if usage.seconds >= self.policy.max_seconds:
            usage.exhausted = "seconds"
        if usage.exhausted:
            raise EnvironmentUnsupported("Experiment download quota exceeded.")
        usage.requests += 1
        remaining = self.policy.max_bytes - usage.size
        start = monotonic()
        try:
            async with asyncio.timeout(self.policy.max_seconds - usage.seconds):
                transfer = asyncio.create_task(fetch_public_bytes(url, limit=min(limit, remaining), accept=accept, timeout=90))
                try:
                    while not transfer.done():
                        await asyncio.wait({transfer}, timeout=0.5)
                        await asyncio.to_thread(self.check_owner)
                    data = transfer.result()
                finally:
                    transfer.cancel()
                    await asyncio.gather(transfer, return_exceptions=True)
            usage.size += len(data)
            if usage.size > self.policy.max_bytes:
                usage.exhausted = "bytes"
                raise EnvironmentUnsupported("Experiment byte quota exceeded.")
            return data
        except RunnerError as exc:
            if str(exc) == _SIZE_ERROR and remaining <= limit:
                usage.exhausted = "bytes"
                usage.size = self.policy.max_bytes
            raise
        except TimeoutError:
            usage.exhausted = "seconds"
            raise
        finally:
            usage.seconds += monotonic() - start

    async def debian(self, path):
        if path in self.metadata:
            return self.metadata[path]
        index = f"main/binary-{self.arch}/Packages.xz"
        if path == _DIST + "InRelease":
            data = await self.fetch(self.debian_url + path, limit=512 * 1024)
            # Never use the experiment's keyring or its signature verdict.
            await self.docker.run(
                "run", "--rm", "-i", "--pull=never", "--network=none", "--read-only",
                "--user=10001:10001", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--memory=96m", "--pids-limit=12", "--entrypoint=/usr/bin/gpgv", self.image,
                "--keyring", "/usr/share/keyrings/debian-archive-keyring.gpg", "-", data=data, timeout=15,
            )
            if b"\nCodename: bookworm\n" not in data:
                raise EnvironmentUnsupported("Unexpected Debian distribution.")
        elif path == _DIST + index:
            release = self.metadata[_DIST + "InRelease"]
            match = re.search(rb"^ ([0-9a-f]{64}) +(\d+) " + re.escape(index.encode()) + rb"$", release, re.M)
            if not match:
                raise EnvironmentUnsupported("Missing signed Debian index.")
            data = await self.fetch(self.debian_url + path, limit=min(int(match[2]), 32 << 20))
            if sha256(data).hexdigest() != match[1].decode():
                raise EnvironmentUnsupported("Invalid Debian index digest.")
            self.debs = await asyncio.to_thread(_packages, data)
        elif path in self.debs:
            name, version, digest, size = self.debs[path]
            filename = path.rsplit("/", 1)[-1]
            file = self.directory / filename
            data = file.read_bytes() if file.exists() else await self.fetch(self.debian_url + path, limit=min(size, 128 << 20))
            if len(data) != size or sha256(data).hexdigest() != digest:
                raise EnvironmentUnsupported("Invalid Debian package digest.")
            file.write_bytes(data)
            self.downloads[filename] = (name, version, digest, "debian-bookworm")
            return data
        else:
            return b""
        self.metadata[path] = data
        return data

    async def get(self, path):
        if len(path) > 512 or self.usage.exhausted:
            return b""
        if path.startswith("/debian/") and "debian-bookworm" in self.policy.sources:
            return await self.debian(path[8:])
        online = "pypi" in self.policy.sources
        index = self.index if online else self.local
        if not index:
            return b""
        if match := re.fullmatch(r"/simple/([a-z0-9][a-z0-9-]{0,199})/", path):
            return await index.index(match[1])
        if path.startswith("/files/") and _WHEEL.fullmatch(path[7:]):
            filename = path[7:]
            if online and filename not in index.sources:
                return b""
            if online and self.local and not (self.directory / filename).exists():
                project, *_ = parse_wheel_filename(filename)
                if filename in self.local.projects.get(project, []):
                    cached = (self.local.local / filename).read_bytes()
                    if sha256(cached).hexdigest() == index.sources[filename][1]:
                        (self.directory / filename).write_bytes(cached)
            data = await index.wheel(filename)
            name, version, *_ = parse_wheel_filename(filename)
            self.downloads[filename] = (name, str(version), sha256(data).hexdigest(), "pypi" if online else "local")
            return data
        return b""

    async def exchange(self, reader, writer):
        if await reader.readline() != b'"ready"\n':
            raise SandboxError("Package broker initialization failed.")
        self.ready.set()
        for _ in range(1024):
            line = await reader.readline()
            if not line:
                return
            await asyncio.to_thread(self.check_owner)
            request = json.loads(line)
            if not isinstance(request, str):
                raise SandboxError("Invalid package channel frame.")
            try:
                data = await self.get(unquote(request))
            except (RunnerError, SandboxError, ValueError, KeyError, TimeoutError, OSError, lzma.LZMAError):
                data = b""
            writer.write(f"{len(data)}\n".encode())
            for offset in range(0, len(data), 65536):
                if offset % (4 << 20) == 0:
                    await asyncio.to_thread(self.check_owner)
                writer.write(data[offset:offset+65536])
                await writer.drain()

    async def start(self, box):
        self.ready.clear()
        await self.docker.run("exec", box.name, box.python, "-ISB", "-c", CONFIG)
        box.channel = asyncio.create_task(self.docker.run(
            "exec", "-i", box.name, box.python, "-ISB", "-c", _RESOLVER, "--experiment",
            timeout=86400, exchange=self.exchange,
        ))
        await asyncio.wait_for(self.ready.wait(), timeout=10)


def _packages(data):
    result = {}
    with lzma.open(BytesIO(data)) as stream:
        fields = {}
        for line in stream:
            if line == b"\n":
                path = fields.get(b"Filename", "")
                if re.fullmatch(r"pool/main/[a-z0-9+.-]+/[a-z0-9+.-]+/[a-z0-9][a-zA-Z0-9_.+~-]+\.deb", path):
                    result[path] = (fields[b"Package"], fields[b"Version"], fields[b"SHA256"], int(fields[b"Size"]))
                fields = {}
            elif line.startswith((b"Filename:", b"Size:", b"SHA256:", b"Package:", b"Version:")):
                key, value = line.strip().split(b": ", 1)
                fields[key] = value.decode()
    return result
