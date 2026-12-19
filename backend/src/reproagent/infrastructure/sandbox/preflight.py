"""Check local Linux/Docker prerequisites before provisioning an experiment."""

import asyncio
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from packaging.requirements import InvalidRequirement, Requirement

from reproagent.domain.enums import VerificationVerdict
from reproagent.domain.models import EnvironmentSpec
from reproagent.domain.ports import SandboxError
from reproagent.infrastructure.storage.quota import HostResources

from .docker_client import DockerClient

DOCKER_MIRROR = "docker.m.daocloud.io"
DOCKER_HOSTS = frozenset({"docker.io", DOCKER_MIRROR})
PYPI_MIRROR = "pypi.tuna.tsinghua.edu.cn"
DEBIAN_MIRROR = "mirrors.tuna.tsinghua.edu.cn"
PYPI_HOSTS = frozenset({"pypi.org", "files.pythonhosted.org"})
SYSTEM_PATH = "/usr/local/bin:/usr/bin:/bin"
PYTHON_PATH = re.compile(r"/(?:usr/local/bin|usr/bin|bin)/python(?:3(?:\.\d+)?)?")


class EnvironmentUnsupported(SandboxError):
    verdict = VerificationVerdict.ENVIRONMENT_UNSUPPORTED


def registry(image: str) -> str:
    if image.startswith("-") or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./:_@-]*", image):
        raise EnvironmentUnsupported("Invalid Docker image reference.")
    first, separator, _ = image.partition("/")
    return first if separator and ("." in first or ":" in first or first == "localhost") else "docker.io"


def permits_pypi(hosts: tuple[str, ...], dependencies: tuple[str, ...]) -> bool:
    approved = set(hosts)
    if (approved - PYPI_HOSTS - DOCKER_HOSTS - {PYPI_MIRROR} or len(hosts) != len(approved)
            or len(approved & DOCKER_HOSTS) > 1):
        raise EnvironmentUnsupported("Unsupported or duplicate setup network host.")
    indexes = approved - DOCKER_HOSTS
    if indexes:
        if not dependencies or indexes not in (PYPI_HOSTS, {PYPI_MIRROR}):
            raise EnvironmentUnsupported("Wheel downloads require one approved index and its file host.")
        return True
    return False


def wheel_requirements(dependencies: tuple[str, ...]) -> tuple[str, ...]:
    if len(dependencies) > 128:
        raise EnvironmentUnsupported("At most 128 direct dependencies are supported.")
    requirements = []
    for dependency in dependencies:
        if len(dependency) > 512:
            raise EnvironmentUnsupported("Package requirement exceeds the length limit.")
        try:
            requirement = Requirement(dependency)
        except InvalidRequirement as error:
            raise EnvironmentUnsupported("Expected a package requirement for offline installation.") from error
        if requirement.url or requirement.marker:
            raise EnvironmentUnsupported("Offline packages must use requirements without URLs or markers.")
        requirements.append(str(requirement))
    return tuple(requirements)


def wheel_files(source: Path | None) -> list[Path]:
    files = list(source.iterdir()) if source is not None and not source.is_symlink() and source.is_dir() else []
    if not files or any(
        entry.is_symlink() or not entry.is_file() or entry.suffix != ".whl" for entry in files
    ):
        raise EnvironmentUnsupported("Offline dependencies require a dedicated directory of wheel files.")
    if sum(entry.stat().st_size for entry in files) > 1024**3:
        raise EnvironmentUnsupported("The dedicated wheel directory exceeds 1 GiB.")
    return files


def effective_resources(engine_cpus: int, engine_memory: int) -> HostResources:
    """Intersect the Worker's Linux view with the daemon's VM limits."""
    memory = {
        line.split(":")[0]: int(line.split()[1]) * 1024
        for line in Path("/proc/meminfo").read_text().splitlines()
        if line.startswith(("MemTotal:", "MemAvailable:"))
    }
    total = min(memory["MemTotal"], engine_memory)
    return HostResources(min(len(os.sched_getaffinity(0)), engine_cpus) * 1000,
                         total, min(memory["MemAvailable"], total))


def host_resources(state_dir: Path | None = None) -> HostResources:
    """Probe before the SQLite claim lock. Use the same local socket and isolated CLI as provisioning."""
    try:
        with TemporaryDirectory(prefix="reproagent-capacity-") as directory:
            info = subprocess.run(
                [shutil.which("docker") or "docker", "--config", directory, "--host", "unix:///var/run/docker.sock",
                 "info", "--format", "{{.NCPU}}|{{.MemTotal}}|{{.DockerRootDir}}|{{.OperatingSystem}}|{{.Driver}}"],
                env={"PATH": os.defpath, "HOME": directory, "LC_ALL": "C"},
                stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=3,
            )
        cpu, memory, root, system, driver = info.stdout.decode().strip().split("|", 4)
        host = effective_resources(int(cpu), int(memory))
        if state_dir is None:
            quota = supports_layer_quota(driver, system, Path(root))
            return HostResources(host.cpu_millicores, host.memory_bytes, host.available_bytes, layer_quota=quota)
        free = min(shutil.disk_usage(state_dir).free, _docker_free_bytes(Path(root), system))
        return HostResources(host.cpu_millicores, host.memory_bytes, host.available_bytes,
                             max(0, free - (512 << 20)))
    except (OSError, subprocess.SubprocessError, ValueError, EnvironmentUnsupported) as error:
        # Do not admit concurrent work with unknown limits. The ordinary idle
        # preflight still reports an unavailable engine to the user.
        logging.getLogger(__name__).warning("Could not measure Docker capacity: %s", error)
        return HostResources(0, 0, 0)


def _docker_free_bytes(root: Path, operating_system: str) -> int:
    # Docker Desktop's daemon and the WSL client have different mount namespaces.
    # Even an existing /var/lib/docker in the client may belong to a different engine.
    if not (operating_system == "Docker Desktop" and os.getenv("WSL_DISTRO_NAME")):
        return shutil.disk_usage(root).free
    if root != Path("/var/lib/docker"):
        raise EnvironmentUnsupported("Unknown Docker Desktop data root.")
    result = subprocess.run(
        ["wsl.exe", "--distribution", "docker-desktop", "--cd", "/", "--exec",
         "stat", "-f", "-c", "%a %S", "/mnt/docker-desktop-disk/data/docker"],
        capture_output=True, check=True, timeout=10,
    )
    blocks, size = result.stdout.split()
    if not blocks.isdigit() or not size.isdigit() or not int(size):
        raise ValueError("Invalid Docker Desktop filesystem statistics.")
    return int(blocks) * int(size)


class HostPreflightChecker:
    def __init__(self, docker: DockerClient, state_dir: Path, *, min_disk_bytes: int = 512 * 1024**2):
        self.docker = docker
        self.state_dir = state_dir
        self.min_disk_bytes = min_disk_bytes
        self.layer_quota = False

    async def check(self, environment: EnvironmentSpec) -> None:
        if sys.platform != "linux":
            raise EnvironmentUnsupported("Docker sandbox requires Linux or WSL 2.")
        try:
            info = await self.docker.json("info", "--format", "{{json .}}")
        except (SandboxError, TimeoutError) as error:
            raise EnvironmentUnsupported(f"Cannot access the local Docker Engine: {error}") from error
        if info["OSType"] != "linux" or str(info["CgroupVersion"]) != "2":
            raise EnvironmentUnsupported("Docker must run Linux containers with cgroup v2.")
        limits = ("MemoryLimit", "SwapLimit", "CpuCfsQuota", "PidsLimit")
        if not all(info.get(key, False) for key in limits):
            missing = ", ".join(key for key in limits if not info.get(key))
            raise EnvironmentUnsupported(f"Docker cannot enforce required limits: {missing}.")
        if not any("name=seccomp" in option for option in info.get("SecurityOptions", ())):
            raise EnvironmentUnsupported("Docker must provide a seccomp profile.")
        resources = effective_resources(info["NCPU"], info["MemTotal"])
        if resources.cpu_millicores < environment.cpu_millicores:
            raise EnvironmentUnsupported("Available CPU capacity is lower than the requested quota.")
        if environment.memory_bytes < 6 * 1024**2:
            raise EnvironmentUnsupported("Docker requires a memory quota of at least 6 MiB.")
        if resources.memory_bytes < environment.memory_bytes:
            raise EnvironmentUnsupported("Total memory capacity is lower than the requested quota.")
        if resources.available_bytes < environment.memory_bytes:
            raise EnvironmentUnsupported("Available memory is lower than the requested quota.")
        docker_root = Path(info["DockerRootDir"])
        try:
            docker_free = await asyncio.to_thread(_docker_free_bytes, docker_root, info.get("OperatingSystem", ""))
            free = min(shutil.disk_usage(self.state_dir).free, docker_free)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise EnvironmentUnsupported(
                "Cannot measure free space in the sandbox state directory or Docker data root."
            ) from error
        self.layer_quota = await asyncio.to_thread(
            supports_layer_quota, info.get("Driver"), info.get("OperatingSystem"), docker_root,
        )
        if free < self.min_disk_bytes + (environment.disk_bytes or 0):
            raise EnvironmentUnsupported("Insufficient disk space for Docker sandbox preparation.")


def supports_layer_quota(driver: str | None, system: str | None, root: Path) -> bool:
    """Only advertise --storage-opt size on a known quota-enabled backing store."""
    if driver != "overlay2" or system == "Docker Desktop":
        return False
    try:
        result = subprocess.run(["findmnt", "-no", "FSTYPE,OPTIONS", "-T", str(root)],
                                capture_output=True, text=True, check=True, timeout=2)
        filesystem, options = result.stdout.split()
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return filesystem == "xfs" and bool({"pquota", "prjquota"} & set(options.split(",")))


def helper_limits(spec: EnvironmentSpec | None, mib: int, millicores: int) -> tuple[str, ...]:
    memory = mib << 20
    if spec:
        memory = min(memory, spec.memory_bytes)
        millicores = min(millicores, spec.cpu_millicores)
    return docker_limits(memory, millicores)


def docker_limits(memory: int, millicores: int) -> tuple[str, ...]:
    return f"--memory={memory}", f"--memory-swap={memory}", f"--cpus={millicores / 1000:.3f}"
