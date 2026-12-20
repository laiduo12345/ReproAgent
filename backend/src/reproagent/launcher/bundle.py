"""Portable release manifest, offline image import and platform diagnostics."""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ..infrastructure.sandbox.bundled import PYTHON_TAG

INPUT_TAG = "reproagent-inputs:1"
SOCKET = Path("/var/run/docker.sock")


class EngineOffline(RuntimeError):
    """The Windows manager may start Docker Desktop and retry these failures."""


def offline(reason):
    distro = os.getenv("WSL_DISTRO_NAME")
    if distro:
        return EngineOffline(
            f"{distro} · {reason}\n"
            "1. 打开 Docker Desktop，在 Settings → General 启用 Use the WSL 2 based engine。\n"
            f"2. 在 Settings → Resources → WSL Integration 勾选 {distro}，点击 Apply 或 Apply & Restart。\n"
            "3. 等 Docker 就绪后点击「重新检测」。若没有集成选项，检查 Linux containers 模式。"
            "Docker VMM 不提供所需的 WSL Socket，请使用 WSL 2 引擎。"
        )
    return EngineOffline(f"{reason}。请安装本机 Docker Engine 和 Linux CLI，启动 Docker 服务"
                         "（systemd 主机可执行 sudo systemctl start docker），再运行 ./reproagent up。")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def files(root):
    for top in ("runtime", "web", "tools", "images.tar.gz", "reproagent"):
        path = root / top
        for item in sorted(path.rglob("*")) if path.is_dir() else (path,):
            name = item.relative_to(root).as_posix()
            if item.is_symlink():
                if not item.resolve(strict=True).is_relative_to(root):
                    raise ValueError(f"发行包链接越界 {name}")
                yield name, "link:" + os.readlink(item)
            elif item.is_file():
                yield name, digest(item)
            elif not item.is_dir():
                raise ValueError(f"发行文件缺失 {name}")


def verify(root, expected_key=None):
    key = (root / "release.pub").read_text().strip()
    if expected_key and key != expected_key:
        raise ValueError("发行签名与已安装版本不一致")
    raw = (root / "release.json").read_bytes()
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)).verify((root / "release.sig").read_bytes(), raw)
    spec = json.loads(raw)
    if (spec["format"] != 1 or spec["arch"] != platform.machine() or sys.platform != "linux"
            or not re.fullmatch(r"\d+\.\d+\.\d+", spec["version"])):
        raise ValueError("发行格式、版本或平台不兼容")
    actual = dict(files(root))
    for name in actual.keys() | spec["files"].keys():
        if actual.get(name) != spec["files"].get(name):
            raise ValueError(f"发行包校验失败 {name}")
    if set(spec["images"]) != {INPUT_TAG, PYTHON_TAG}:
        raise ValueError("镜像清单缺失")
    for image in spec["images"].values():
        if not all(re.fullmatch(r"sha256:[0-9a-f]{64}", value) for value in signed_ids(image)) or not re.fullmatch(
                r"reproagent-release/(inputs|python):[a-f0-9]{16}", image["alias"]):
            raise ValueError("镜像标识无效")
    return spec


def docker(*args, required=True, timeout=35):
    with TemporaryDirectory() as temp:
        try:
            proc = subprocess.run(["docker", "--config", temp, "-H", "unix:///var/run/docker.sock", *args],
                                  text=True, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            if args[0] == "info":
                raise offline("Docker 引擎响应超时") from None
            raise RuntimeError(f"Docker {args[0]} 超时，请检查磁盘空间及 Docker 服务后重试。") from None
        if proc.returncode:
            if args[0] == "info":
                detail = proc.stderr.lower()
                if "permission denied" in detail:
                    raise socket_denied()
                if "client version" in detail or "client is" in detail and "too old" in detail:
                    raise RuntimeError("Docker CLI 与引擎版本不兼容，请更新 Docker Desktop 或本机 Docker CLI。")
                raise offline("已找到 Docker CLI 和 Socket，但无法连接本机 Docker 引擎")
            if required:
                raise RuntimeError(f"Docker {args[0]} 失败，请检查本机引擎、权限、磁盘与 WSL 集成。")
            return None
        return proc.stdout.strip()


def image_id(name):
    return docker("image", "inspect", "--format", "{{.Id}}", name, required=False)


def socket_denied():
    action = ("请在 Docker Desktop 的 WSL Integration 重新启用所选发行版并应用设置。"
              if os.getenv("WSL_DISTRO_NAME") else "请让管理员为当前用户配置 Docker 访问权限，重新登录后重试。")
    return RuntimeError(f"当前用户无权访问 {SOCKET}。{action}")


def engine():
    missing = []
    if not shutil.which("docker"):
        missing.append("找不到 Linux Docker CLI（docker）")
    try:
        if not SOCKET.is_socket():
            missing.append(f"未检测到 Docker Socket（{SOCKET}）")
    except PermissionError:
        raise socket_denied() from None
    if missing:
        raise offline("，".join(missing))
    if not os.access(SOCKET, os.W_OK):
        raise socket_denied()
    info = json.loads(docker("info", "--format", "{{json .}}", timeout=10))
    if info["OSType"] != "linux":
        raise RuntimeError("Docker 正在使用 Windows 容器，请在托盘菜单选择 Switch to Linux containers 后重试。")
    if str(info["CgroupVersion"]) != "2":
        raise RuntimeError("需要 cgroup v2。请更新 Docker Desktop 和 WSL 2，或在 Linux 主机启用 cgroup v2。")
    missing = [s for s in ("MemoryLimit", "SwapLimit", "CpuCfsQuota", "PidsLimit") if not info.get(s)]
    if missing:
        raise RuntimeError("Docker 未启用必要的资源限制 " + ", ".join(missing) + "。请检查引擎的 cgroup 控制器。")
    if not any("seccomp" in s for s in info.get("SecurityOptions") or []):
        raise RuntimeError("Docker 缺少 seccomp 支持，请启用默认安全配置后重试。")
    return info


def signed_ids(image):
    # Older releases only recorded the build engine's ID.
    yield image["id"]
    for field in ("config_id", "manifest_id"):
        if field in image:
            yield image[field]


def local_image(image, *, allow_missing=False):
    """Select an immutable ID understood by this Docker engine, never the mutable tag."""
    current = image_id(image["alias"])
    if current is None:
        if allow_missing:
            return None
        raise RuntimeError(f"未找到发行镜像 {image['alias']}，请重新启动安装器导入镜像。")
    if current not in signed_ids(image):
        raise RuntimeError(
            f"发行镜像标签冲突，未覆盖 {image['alias']}。\n本机 ID  {current}\n"
            f"发行包允许的 ID  {', '.join(signed_ids(image))}\n"
            "请保留现有镜像并核对安装包版本和校验值。"
        )
    return current


def images(root, spec):
    engine()
    missing = False
    for image in spec["images"].values():
        missing |= local_image(image, allow_missing=True) is None
    if missing:
        print("正在导入随包 Docker 镜像…", flush=True)
        docker("image", "load", "--input", str(root / "images.tar.gz"), timeout=600)
    for tag, image in spec["images"].items():
        current = local_image(image)
        command = ("git --version && curl --version && python --version"
                   if tag == INPUT_TAG else "python -ISB -c 'import sys; assert sys.version_info[:2] == (3,12)'")
        docker("run", "--rm", "--network=none", "--pull=never", "--read-only", "--cap-drop=ALL",
               "--memory=128m", "--cpus=0.5", "--pids-limit=32", "--entrypoint=/bin/sh", current, "-c", command)
    subprocess.run([root / "tools/git", "--version"], check=True, timeout=10, stdout=subprocess.DEVNULL)


def capacity(home):
    from ..infrastructure.sandbox.preflight import _docker_free_bytes, supports_layer_quota
    info = engine()
    docker_root = Path(info["DockerRootDir"])
    system = info["OperatingSystem"]
    try:
        disk = _docker_free_bytes(docker_root, system)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        if os.getenv("WSL_DISTRO_NAME") and system == "Docker Desktop":
            raise RuntimeError("无法读取 Docker Desktop 数据盘容量。请在 Ubuntu 中检查 wsl.exe --list --verbose "
                               "能否运行，确认 WSL Windows 互操作已开启、docker-desktop 正在运行。") from error
        raise RuntimeError(f"无法读取 Docker 数据盘容量，请检查 {docker_root} 的挂载和访问权限。") from error
    state = shutil.disk_usage(home).free
    return {"cpu": info["NCPU"], "memory_MiB": info["MemTotal"] >> 20, "state_MiB": state >> 20,
            "docker_MiB": disk >> 20, "disk_mode": "强制限制" if supports_layer_quota(
                info["Driver"], system, docker_root) else "监控并停止",
            "cgroup": info["CgroupVersion"], "seccomp": any("seccomp" in s for s in info.get("SecurityOptions", []))}
