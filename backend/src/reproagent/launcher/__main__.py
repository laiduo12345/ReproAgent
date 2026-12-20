"""User-level entry point for both native Linux and Windows/WSL distributions."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import sys

from . import bundle, host
from .remote import configure
from .services import address, origins
from .state import database, locked, read, release


def models_ready(home, state):
    from ..infrastructure.agent.catalog import Directory
    from ..infrastructure.agent.settings import CredentialUnavailable, RuntimeConfigurationError
    # Match the service's credential backend, including when called from a development shell.
    for name in tuple(os.environ):
        if name.startswith("REPROAGENT_"):
            del os.environ[name]
    os.environ.update(host.vault_env(home, state))
    directory = Directory.read(database(home, state))
    try:
        for role in ("research", "execution"):
            binding = directory.bind(role, directory.catalog.defaults.get(role))
            directory.settings(role, binding).resolved()
    except (CredentialUnavailable, RuntimeConfigurationError):
        return False
    return True


def describe(home, state):
    run = host.current_run(home)
    entry = {"installed": bool(state), "running": bool(run and (run / "take").exists())}
    if not state:
        return entry
    if not database(home, state).is_file():
        raise RuntimeError("正式实例数据库丢失，请检查备份。")
    web = release(home, state) / "web/index.html"
    entry["installed"] = web.is_file()
    if entry["installed"]:
        entry["web_hash"] = bundle.digest(web)
    if state["tls"]:
        path = home / "tls" / state["tls"]
        entry["tls_hash"] = hashlib.sha256(ssl.PEM_cert_to_DER_cert((path / "server.pem").read_text())).hexdigest()
        entry["ca_hash"] = hashlib.sha256(ssl.PEM_cert_to_DER_cert((path / "root.crt").read_text())).hexdigest()
    entry.update(version=state["version"], instance=state["instance"], url=address(state),
                 auth=bool(origins(state)), remote=origins(state).split(",")[1:], data=str(database(home, state).parent),
                 models=models_ready(home, state), log=str(run / "service.log") if run else "",
                 components={role: bool(run and (run / (role + ".ready")).exists()) for role in
                             ("api", "worker", "supervisor")},
                 vault=bool(run and (run / "vault-ok").exists()), port=state["port"],
                 certificate=str(home / "tls" / state["tls"] / "root.crt") if state["tls"] else "")
    return entry


def start_hint():
    return "请点击「启动」" if os.getenv("RA_COMMAND") else "请运行 ./reproagent up"


def show(home, state, machine):
    result = describe(home, state)
    if machine:
        print(json.dumps(result, ensure_ascii=False))
        return
    if not result["installed"]:
        print("尚未安装，" + start_hint() + "，将自动导入缺少的镜像并安装。")
        return
    print("ReproAgent", result["version"], "运行中" if result["running"] else "已停止或尚未就绪")
    print("工作台", result["url"], "数据目录", result["data"])
    if result["log"]:
        print("服务日志", result["log"])
        print("进程", "、".join(k + (" 就绪" if v else " 等待") for k, v in result["components"].items()))
    if not result["models"]:
        print("待配置模型，请打开", result["url"] + "/settings/models")
    if result["running"] and not result["vault"]:
        print("凭据库不可用，请检查系统凭据库及主密钥。")
    if result["remote"]:
        print("多端访问", result["remote"][0])
    if result["certificate"]:
        print("根证书", result["certificate"])
        print("SHA-256", result["ca_hash"])
    if not os.getenv("DISPLAY") and not os.getenv("WSL_DISTRO_NAME"):
        print(f"无桌面主机可用 SSH 转发本机端口 {result['port']}，或执行 ./reproagent remote enable。")


def diagnostics(home, state, source):
    installed = state and release(home, state).is_dir()
    root = release(home, state) if installed else source
    spec = bundle.verify(root, state and state["key"])
    print("发行包已校验", spec["version"], spec["arch"])
    resources = bundle.capacity(home)
    print("Docker 资源", json.dumps(resources, ensure_ascii=False))
    if state:
        from ..infrastructure.storage.budget_defaults import read_defaults
        from ..infrastructure.storage.database import connect
        with closing(connect(database(home, state))) as db:
            quota = read_defaults(db).resources
        if (resources["cpu"] * 1000 < quota.cpu_millicores or resources["memory_MiB"] << 20 < quota.memory_bytes
                or min(resources["state_MiB"], resources["docker_MiB"]) << 20 < quota.disk_bytes + (512 << 20)):
            print("主机资源低于当前任务默认额度，请在设置中调整，执行时将按实际任务重新检查。")
    for tag, item in spec["images"].items():
        identity = bundle.local_image(item, allow_missing=True)
        if not identity:
            if installed:
                raise RuntimeError(f"{tag} 缺失，{start_hint()}自动修复。")
            print("首次启动时自动导入", tag)
        else:
            print("镜像已核对", tag, identity)
    run = host.current_run(home)
    if state and run:
        host.check_http(home, state)
        print("本机 API 和工作台已校验")
        if not (run / "take").exists():
            raise RuntimeError("后台进程尚未全部就绪，请检查日志。")


def display_logs(home):
    name = read(home / "run.json")
    if not name:
        print("没有运行日志")
        return
    with (home / "runs" / name / "service.log").open("rb") as f:
        f.seek(max(0, os.fstat(f.fileno()).st_size - 16000))
        for line in f.read().decode(errors="replace").splitlines()[-80:]:
            if not re.search(r"(?i)api.key|bearer|token|cookie|password|secret|https?://|authorization", line):
                print(line[:350])


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="reproagent")
    parser.add_argument("--home", type=Path, default=Path.home() / ".local/share/reproagent-host")
    parser.add_argument("--json", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("preflight", "up", "status", "doctor", "stop", "restart", "logs", "uninstall"):
        commands.add_parser(name)
    commands.add_parser("replay", help="回放已解压的复现包").add_argument("folder", type=Path)
    remote = commands.add_parser("remote")
    remote.add_argument("action", choices=("enable", "disable"))
    remote.add_argument("--lan", metavar="IP", help="可信局域网 HTTP 的主机 IPv4 地址，省略时仅启用本机密码登录")
    remote.add_argument("--yes", action="store_true")
    remote.add_argument("--password-stdin", action="store_true")
    remote.add_argument("--windows-relay", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    home = args.home.expanduser().resolve()
    source = Path(os.environ["REPROAGENT_DISTRIBUTION"]).resolve()
    if args.command == "preflight":
        state_dir = next(p for p in (home, *home.parents) if p.exists())
        info = bundle.capacity(state_dir)
        info.update(cli=shutil.which("docker"), socket=str(bundle.SOCKET))
        if args.json:
            print(json.dumps(info, ensure_ascii=False))
        else:
            print("环境检查通过。Docker CLI", info["cli"], "已连接", info["socket"])
            print(f"CPU {info['cpu']} 核，内存 {info['memory_MiB']} MiB，Docker 可用空间 {info['docker_MiB']} MiB")
        return
    if args.command == "replay":
        from ..application.verification.replay import replay
        bundle.verify(source)
        os.environ["REPROAGENT_GIT"] = str(source / "tools/git")
        print(json.dumps(replay(args.folder.resolve(strict=True)), indent=2, ensure_ascii=False))
        return
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if home.stat().st_uid != os.getuid() or home.stat().st_mode & 0o077:
        raise RuntimeError("安装目录必须由当前用户独占，请选择权限为 0700 的目录。")
    if args.command == "logs":
        display_logs(home)
        return
    if args.command in ("status", "doctor"):
        state = read(home / "active.json")
        show(home, state, args.json)
        if args.command == "doctor":
            diagnostics(home, state, source)
        return
    with locked(home / "command.lock", wait=True):
        host.recover(home)
        state = read(home / "active.json")
        if args.command == "up":
            state = host.up(home, source)
        elif not state:
            raise RuntimeError("请先运行 up 完成安装。")
        elif args.command == "stop":
            host.stop(home)
        elif args.command == "restart":
            bundle.capacity(home)
            host.stop(home)
            state = host.up(home, release(home, state))
        elif args.command == "remote":
            state = configure(home, state, args)
        elif args.command == "uninstall":
            host.stop(home)
            # Only remove verified program trees. Never delete data, credentials or Docker images.
            for path in (home / "releases").iterdir():
                if path.is_dir() and not path.is_symlink() and (path / "release.json").is_file():
                    spec = bundle.verify(path, state["key"])
                    if path.name == spec["version"] + "-" + bundle.digest(path / "release.json")[:16]:
                        shutil.rmtree(path)
            print("已卸载程序，保留设置、数据与备份。")
            if args.json:
                show(home, state, True)
            return
        show(home, state, args.json)
    if (args.command == "up" and not args.json and not os.getenv("WSL_DISTRO_NAME")
            and (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY"))):
        import webbrowser
        webbrowser.open(address(state))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("已取消。")
    except bundle.EngineOffline as error:
        print(error, file=sys.stderr)
        sys.exit(78)
    except RuntimeError as error:
        sys.exit(str(error))
    except Exception as error:
        sys.exit(f"ReproAgent · {type(error).__name__} {error}")
