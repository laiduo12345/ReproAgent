"""Bounded local capabilities for research. No model-supplied Docker commands or registry access."""

import asyncio
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Annotated
from uuid import uuid4

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version
from pydantic import Field, TypeAdapter

from reproagent.domain.models import EnvironmentSpec, ExecutionScope
from reproagent.domain.ports import SandboxError

from .bundled import PYTHON_TAG, bundled_id
from .docker_client import DockerClient
from .preflight import (
    DOCKER_HOSTS, DOCKER_MIRROR, PYTHON_PATH, SYSTEM_PATH, EnvironmentUnsupported, HostPreflightChecker, permits_pypi, registry,
    helper_limits, wheel_files, wheel_requirements,
)

# Only local experiment images opt in to the fixed, isolated inventory probe.
# Do not enumerate unrelated repositories, pass files, run a user command or import packages.
_PROBE = """
import importlib.metadata as meta
import json
import sys
import sysconfig
import os
paths = {sysconfig.get_path(kind) for kind in ('purelib', 'platlib')}
installed = {f'{d.name}=={d.version}' for d in meta.distributions(path=paths) if d.name}
print(json.dumps([sys.version.split()[0], sorted(installed), os.path.realpath(sys.executable)]))
"""
_Pin = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.-]{1,80}==[a-zA-Z0-9_.+-]{1,60}$")]
_PROBE_RESULT = TypeAdapter(tuple[Annotated[str, Field(pattern=r"^3\.[0-9]+\.[0-9]+$")],
                                  tuple[_Pin, ...], str])
OFFICIAL_PYTHON = re.compile(
    rf"(?:(?:docker\.io/)?(?:library/)?|{re.escape(DOCKER_MIRROR)}/library/)python:"
    r"(\d+\.\d+(?:\.\d+)?)(?:-[\w.-]+)?", re.ASCII,
)


@dataclass(frozen=True)
class Image:
    tag: str
    python: str
    installed: tuple[str, ...] = ()


@dataclass(frozen=True)
class Inventory:
    images: tuple[Image, ...]
    wheels: tuple[str, ...]

    def find(self, reference: str) -> Image | None:
        tag = reference.removeprefix("docker.io/").removeprefix("library/")
        return next((image for image in self.images if image.tag in {reference, tag}), None)

    def check(self, env: EnvironmentSpec, scope: ExecutionScope,
              *, python: str | None = None, offline: bool = False) -> str | None:
        host = registry(env.base_image)
        cached = self.find(env.base_image)
        match = OFFICIAL_PYTHON.fullmatch(env.base_image)
        hosts = scope.setup_network_hosts
        policy = scope.experiment
        if not match:
            return "新方案只支持官方 Python 基础镜像。"
        if policy and set(hosts) - DOCKER_HOSTS:
            return "实验依赖源通过 experiment.sources 单独授权。"
        if (hosts or policy and policy.sources) and offline:
            return "任务要求离线，请清空 setup_network_hosts 和 experiment.sources。"
        try:
            online = permits_pypi(hosts, env.dependencies) or bool(policy and 'pypi' in policy.sources)
        except EnvironmentUnsupported as error:
            return str(error)
        if cached:
            version = cached.python
        else:
            if not match:
                return "候选镜像不在可用清单中，且无法按官方 Python 镜像拉取。"
            if offline:
                return "任务要求离线，但候选镜像未缓存。"
            if host not in hosts:
                return f"本机未缓存该镜像，方案也未包含从 {host} 拉取所需的权限。"
            version = match[1]
        for required in (python, env.python_version):
            if required and version != required and not version.startswith(required + "."):
                return f"镜像的 Python 版本与要求的 {required} 不一致。"
        groups = {}
        for requirement in wheel_requirements((*env.dependencies, *env.fixed_dependencies)):
            if canonicalize_name(Requirement(requirement).name) in {"python", "cpython"}:
                return "Python 版本仅填入 python_version，依赖和固定依赖仅填写第三方包。"
            req = Requirement(requirement)
            groups.setdefault(canonicalize_name(req.name), []).append(req.specifier)
        for name, constraints in groups.items():
            pins = {Version(spec.version) for group in constraints for spec in group
                    if spec.operator == "==" and not spec.version.endswith(".*")}
            if len(pins) > 1:
                return f"不能将 {name} 的多个固定版本装入同一环境。"
            if not online and not any(
                pkg == name and all(v in group for group in constraints)
                for pkg, v in (pin.split("==") for pin in self.wheels)
            ):
                return f"没有满足 {name} 版本要求的离线 wheel。允许联网时可申请 PyPI wheel。"
        return None


async def probe_python(docker: DockerClient, image: str, spec: EnvironmentSpec | None = None) -> tuple[str, tuple[str, ...], str]:
    """Run a fixed probe without volumes, user data, image entrypoint or a writable PATH."""
    for command in ("python3", "python"):
        name = "reproagent-inventory-" + uuid4().hex
        try:
            result = await docker.run(
                "run", "--rm", "--name", name, "--pull=never", "--network=none", "--read-only",
                "--user=10001:10001", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--pids-limit=16", *helper_limits(spec, 96, 500),
                "--no-healthcheck", "--log-driver=none", "--env", f"PATH={SYSTEM_PATH}",
                "--entrypoint", command, image, "-ISB", "-c", _PROBE,
                timeout=8, limit=65536, check=False,
            )
        except (TimeoutError, SandboxError, asyncio.CancelledError):
            await docker.run("rm", "-f", name, check=False, timeout=5)
            raise
        if result.code or result.truncated:
            continue
        try:
            version, installed, path = _PROBE_RESULT.validate_json(result.stdout)
        except ValueError:
            break
        if PYTHON_PATH.fullmatch(path):
            return version, installed, path
        break
    raise EnvironmentUnsupported("Expected Python 3 in a read-only system directory.")


class EnvironmentPlanner:
    def __init__(self, docker: DockerClient, host: HostPreflightChecker, wheelhouse: Path | None):
        self.docker, self.host, self.wheelhouse = docker, host, wheelhouse

    async def inventory(self) -> Inventory:
        result = await self.docker.run("image", "ls", "--filter", "reference=python:*",
                                       "--filter", f"reference={DOCKER_MIRROR}/library/python:*",
                                       "--format", "{{.Repository}}:{{.Tag}}", timeout=8)
        tags = dict.fromkeys(tag for tag in result.stdout.decode().splitlines() if OFFICIAL_PYTHON.fullmatch(tag))
        if bundled_id(PYTHON_TAG):
            tags = {PYTHON_TAG: None, **tags}
        images = []
        for tag in list(tags)[:16]:
            try:
                image = await self._inspect(tag)
            except (TimeoutError, SandboxError, ValueError):
                # Removed between ls and inspect, unsupported interpreter or invalid probe output.
                continue
            if image:
                images.append(image)
        wheels = set()
        if self.wheelhouse:
            try:
                for entry in await asyncio.to_thread(wheel_files, self.wheelhouse):
                    name, version, _, _ = parse_wheel_filename(entry.name)
                    wheels.add(f"{name}=={version}")
            except (OSError, ValueError, EnvironmentUnsupported):
                wheels.clear()
        return Inventory(tuple(images), tuple(sorted(wheels)))

    async def _inspect(self, tag: str) -> Image | None:
        pinned = bundled_id(tag)
        meta = await self.docker.json("image", "inspect", "--format", "{{json .}}", pinned or tag)
        if pinned and meta["Id"] != pinned:
            return None
        if (meta["Os"] != "linux" or meta["Config"].get("Volumes")
                or not re.fullmatch(r"sha256:[a-f0-9]{64}", meta["Id"])):
            return None
        python, installed, _ = await probe_python(self.docker, meta["Id"])
        return Image(tag, python, installed)
