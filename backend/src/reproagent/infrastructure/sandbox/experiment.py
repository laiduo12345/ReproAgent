"""Export untrusted experiments as bounded workspace files and verified package selections."""

import asyncio
from io import BytesIO
import json
from pathlib import PurePosixPath
import tarfile
from tempfile import TemporaryFile

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from reproagent.application.verification.replay import INSTALL, installation
from reproagent.domain.models import EnvironmentLock, LockedPackage
from reproagent.domain.ports import SandboxError
from reproagent.infrastructure.storage.resources import account_archive
from .wheels import digest_of
from .git_workspace import files_in
from .preflight import EnvironmentUnsupported

_STATE = r"""
from importlib import metadata
import json, pathlib, sysconfig, subprocess
paths = [sysconfig.get_path('purelib'), sysconfig.get_path('platlib')]
packages = {d.name: d.version for d in metadata.distributions(path=set(paths)) if d.name}
debs = {}
if pathlib.Path('/usr/bin/dpkg-query').exists():
    info = subprocess.check_output(['dpkg-query','-W','-f=' + '$' + '{Package}\t' + '$' + '{Version}\t' + '$' + '{db:Status-Status}\n'], text=True)
    debs = dict(row.split('\t')[:2] for row in info.splitlines() if row.endswith('\tinstalled'))
print(json.dumps([packages, debs]))
"""


async def install(docker, box, directory):
    lock = box.lock or EnvironmentLock(image_digest=box.image[7:], architecture=box.broker.arch,
                                        interpreter=box.python, version=box.version)
    if (lock.image_digest != box.image[7:] or lock.interpreter != box.python
            or lock.architecture != box.broker.arch or lock.version != box.version):
        raise EnvironmentUnsupported("Unexpected Python image.")
    try:
        with TemporaryFile(dir=directory.parent) as temporary, account_archive(temporary) as data:
            params, _ = await asyncio.to_thread(installation, lock.model_dump(mode="json"), directory,
                                                experiment=box.repair, data=data)
            await docker.run("exec", "-i", "--user=0:0", box.name, box.python, "-ISB", "-c", INSTALL, params,
                             data=temporary, timeout=1200)
    except (OSError, ValueError, SandboxError) as exc:
        raise EnvironmentUnsupported(f"Cannot reconstruct the locked environment: {exc}") from exc
    box.variables = dict(lock.variables)


async def inventory(docker, box):
    result = await docker.run("exec", box.name, "/deps/bin/python", "-I", "-B", "-c", _STATE, limit=512 * 1024)
    try:
        pkgs, debs = json.loads(result.stdout)
        if not isinstance(debs, dict) or not all(isinstance(v, str) for v in debs.values()):
            raise ValueError
        return {canonicalize_name(k, validate=True): str(Version(v)) for k, v in pkgs.items()}, debs
    except (ValueError, AttributeError, TypeError) as exc:
        raise SandboxError("Invalid installed dependency metadata.") from exc


def checked_archive(raw, check_path, *, dest=None, limit=64 << 20):
    # Docker cp returns a tar stream. Never extract an experiment archive onto the host.
    out = BytesIO()
    seen = set()
    total = 0
    try:
        with (tarfile.open(raw, "r:") if dest else tarfile.open(fileobj=BytesIO(raw), mode="r:")) as source, (
            tarfile.open(dest, "w:") if dest else tarfile.open(fileobj=out, mode="w:")
        ) as target:
            for i, member in enumerate(source):
                name = member.name.removeprefix("./")
                if name in ("", ".") and member.isdir():
                    continue
                if i > (500000 if dest else 8192) or member.sparse or not (member.isfile() or member.isdir()) or name in seen:
                    raise SandboxError("Unsupported experiment workspace entry.")
                seen.add(name)
                if "__pycache__" in PurePosixPath(name).parts:
                    continue
                check_path(name)
                total += member.size
                if total > limit:
                    raise SandboxError("Experiment workspace exceeds the export limit.")
                if member.isfile():
                    clean = tarfile.TarInfo(name)
                    clean.size = member.size
                    clean.mode = 0o755 if member.mode & 0o111 else 0o644
                    target.addfile(clean, source.extractfile(member))
    except (tarfile.TarError, OSError, ValueError) as exc:
        raise SandboxError("Invalid experiment archive.") from exc
    return dest or out.getvalue()


def lock_environment(box, state, archive, *, preparing):
    packages, debs = state
    initial_py, initial_debs = box.initial
    required = list(box.spec.fixed_dependencies)
    if preparing:
        required.extend(box.spec.dependencies)
    entries = files_in(archive)
    if "requirements.txt" in entries:
        for line in entries["requirements.txt"].data.decode("utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if line and not line.startswith("-"):
                req = Requirement(line)
                if not req.marker:
                    required.append(line)
    direct = {canonicalize_name(Requirement(req).name) for req in box.spec.dependencies}
    for item in required:
        req = Requirement(item)
        name = canonicalize_name(req.name)
        direct.add(name)
        if name not in packages or packages[name] not in req.specifier:
            raise EnvironmentUnsupported(f"Installed version does not satisfy {req}.")
    if initial_debs.keys() - debs.keys():
        raise EnvironmentUnsupported("Cannot remove packages supplied by the base image.")
    selected = []
    for kind, versions, original in (("deb", debs, initial_debs), ("whl", packages, initial_py)):
        for name, version in sorted(versions.items()):
            if original.get(name) == version:
                continue
            matches = [(filename, digest, source) for filename, (n, v, digest, source) in box.broker.downloads.items()
                       if filename.endswith("." + kind) and (n, v) == (name, version)]
            if len(matches) != 1:
                raise EnvironmentUnsupported(f"No unique verified download for {name}=={version}.")
            filename, digest, source = matches[0]
            if digest_of(box.broker.directory / filename) != digest:
                raise EnvironmentUnsupported("Download changed after approval.")
            selected.append(LockedPackage(filename=filename, name=name, version=version, sha256=digest,
                                          source=source, direct=name in direct or kind == "deb"))
    return EnvironmentLock(image_digest=box.image[7:], architecture=box.broker.arch, interpreter=box.python,
                           version=box.version, files=tuple(selected), variables=tuple(sorted(box.variables.items())),
                           fixed=box.spec.fixed_dependencies)
