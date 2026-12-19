"""One job's package broker. All pipe frames, including those from container root, are untrusted."""

import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
from io import BytesIO
import json
import lzma
from pathlib import Path
import re
from reproagent.infrastructure.storage.live_budget import current, clock
from urllib.parse import unquote

from packaging.utils import parse_wheel_filename

from reproagent.domain.ports import DownloadUsage, RunnerError, SandboxError
from reproagent.infrastructure.search.public import SourceNotFound, fetch_public_bytes
from .preflight import DEBIAN_MIRROR, EnvironmentUnsupported, docker_limits, helper_limits
from .wheels import WheelIndex, _WHEEL, _RESOLVER, digest_of, download_file, send_frame

_DIST = "dists/bookworm/"
_BASE = "http://127.0.0.1:18123"
CONFIG = f"""
from pathlib import Path
Path('/etc/pip.conf').write_text('[global]\\nindex-url = {_BASE}/simple/\\nonly-binary = :all:\\ndisable-pip-version-check = true\\nno-cache-dir = true\\ntimeout = 660\\nretries = 1\\n')
if Path('/etc/apt').exists():
    for source in Path('/etc/apt/sources.list.d').glob('*'):
        source.unlink()
    Path('/etc/apt/sources.list').write_text('deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] {_BASE}/debian bookworm main\\n')
    Path('/etc/apt/apt.conf.d/99experiment').write_text('Acquire::Languages "none";\\nAcquire::By-Hash "no";\\nAcquire::PDiffs "false";\\nAcquire::http::Timeout "660";\\n')
"""


class PackageBroker:
    def __init__(self, docker, image, policy, directory: Path, local, check_owner, arch, spec=None):
        self.spec = spec
        self.container = None
        self.policy, self.image, self.docker = policy, image, docker
        self.check_owner, self.arch = check_owner, arch
        self.directory = directory
        directory.mkdir(exist_ok=True)
        mirror = policy.version == 3
        self.debian_url = f"https://{DEBIAN_MIRROR if mirror else 'deb.debian.org'}/debian/"
        self.index = WheelIndex(directory, None, check_owner, mirror=mirror)
        self.local = WheelIndex(directory, local, check_owner) if local else None
        self.index.fetch = self.fetch
        self.limits = {k: getattr(policy, "max_" + k) for k in ("requests", "bytes", "seconds")}
        self.usage = DownloadUsage()
        self.metadata = {}
        self.downloads = {}
        self.debs = {}
        self.ready = asyncio.Event()

    async def _admit(self, key, minimum):
        old = self.limits[key]
        if minimum <= old:
            return
        if gate := current.get():
            self.limits[key] = await gate.extend("download_" + key, old, minimum,
                                                 {"requests": 2048, "bytes": 8 << 30, "seconds": 3600}[key])
            return
        self.usage.exhausted = key
        raise EnvironmentUnsupported("Experiment download quota exceeded.")

    async def fetch(self, url, *, limit, accept="*/*", sink=None, timeout=600, idle=90):
        usage = self.usage
        await asyncio.to_thread(self.check_owner)
        await self._admit("requests", usage.requests + 1)
        await self._admit("bytes", usage.size + 1)
        await self._admit("seconds", int(usage.seconds) + 1)
        usage.requests += 1
        start = clock()
        if not current.get():
            limit = min(limit, self.limits["bytes"] - usage.size)

        async def received(count):
            # Count bytes even if the stream is interrupted or verification fails.
            usage.size += count
            await self._admit("bytes", usage.size)

        transfer = asyncio.create_task(fetch_public_bytes(
            url, limit=limit, accept=accept, timeout=timeout, idle=idle, progress=received, sink=sink,
        ))
        try:
            while not transfer.done():
                left = self.limits["seconds"] - usage.seconds - (clock() - start)
                if left <= 0:
                    await self._admit("seconds", self.limits["seconds"] + 1)
                    continue
                await asyncio.wait({transfer}, timeout=min(left, 0.5))
                await asyncio.to_thread(self.check_owner)
            result = transfer.result()
            elapsed = usage.seconds + clock() - start
            if elapsed > self.limits["seconds"]:
                await self._admit("seconds", int(elapsed) + 1)
            return result
        finally:
            transfer.cancel()
            await asyncio.gather(transfer, return_exceptions=True)
            usage.seconds += clock() - start

    @asynccontextmanager
    async def _signature_limits(self):
        # Unlike the inventory and seeding helpers, gpgv overlaps the experiment.
        # Release its share from the main cgroup before starting the trusted verifier.
        if not self.spec or not self.container:
            yield helper_limits(self.spec, 96, 500)
            return
        memory, cpu = self.spec.memory_bytes, self.spec.cpu_millicores
        helper_memory, helper_cpu = min(memory // 4, 96 << 20), min(cpu // 2, 500)
        if helper_memory < 6 << 20 or helper_cpu < 10:
            raise EnvironmentUnsupported("Insufficient resources to verify Debian signatures.")
        name = self.container
        await self.docker.run("update", *docker_limits(memory - helper_memory, cpu - helper_cpu), name)
        try:
            yield docker_limits(helper_memory, helper_cpu)
        finally:
            await self.docker.run("update", *docker_limits(memory, cpu), name)

    async def debian(self, path):
        if path in self.metadata:
            return self.metadata[path]
        index = f"main/binary-{self.arch}/Packages.xz"
        if path == _DIST + "InRelease":
            data = await self.fetch(self.debian_url + path, limit=512 * 1024)
            # Never use the experiment's keyring or its signature verdict.
            async with self._signature_limits() as limits:
                await self.docker.run(
                    "run", "--rm", "-i", "--pull=never", "--network=none", "--read-only",
                    "--user=10001:10001", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                    *limits, "--pids-limit=12", "--entrypoint=/usr/bin/gpgv", self.image,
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
            data = await download_file(file, self.debian_url + path, digest, 128 << 20, size=size, fetch=self.fetch)
            self.downloads[filename] = (name, version, digest, "debian-bookworm")
            return data
        else:
            return b""
        self.metadata[path] = data
        return data

    async def get(self, path):
        if self.usage.exhausted:
            return 429
        if len(path) > 512:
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
                    cached = self.local.local / filename
                    digest = index.sources[filename][1]
                    if await asyncio.to_thread(digest_of, cached) == digest:
                        await download_file(self.directory / filename, None, digest, 1 << 30, local=cached)
            data = await index.wheel(filename)
            name, version, *_ = parse_wheel_filename(filename)
            digest = index.sources[filename][1] if online else await asyncio.to_thread(digest_of, data)
            self.downloads[filename] = (name, str(version), digest, "pypi" if online else "local")
            return data
        return b""

    async def exchange(self, reader, writer):
        if await reader.readline() != b'"ready"\n':
            raise SandboxError("Package broker initialization failed.")
        self.ready.set()
        while True:
            line = await reader.readline()
            if not line:
                return
            await asyncio.to_thread(self.check_owner)
            request = json.loads(line)
            if not isinstance(request, str):
                raise SandboxError("Invalid package channel frame.")
            try:
                data = await self.get(unquote(request))
            except SourceNotFound:
                data = 404
            except TimeoutError:
                data = 504
            except (RunnerError, SandboxError, ValueError, KeyError, OSError, lzma.LZMAError):
                data = 429 if self.usage.exhausted else 502
            await send_frame(writer, data, self.check_owner)

    async def start(self, box):
        self.container = box.name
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
