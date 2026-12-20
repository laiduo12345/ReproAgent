"""Serialize management commands. Only the installed version ever serves requests."""
from cryptography.fernet import Fernet
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import time
from urllib.request import getproxies_environment
from uuid import uuid4

from . import bundle
from .services import address, origins, touch
from .state import database, locked, new_state, occupied, read, recovery_target, release, save


def wait_for(predicate, message, timeout=90):
    until = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= until:
            raise RuntimeError(message)
        time.sleep(.25)


def current_run(home):
    run = read(home / "run.json")
    if run and occupied(home / "service.lock"):
        return home / "runs" / run
    return None


def stop(home):
    run = current_run(home)
    if run:
        print("停止接单，等待正在执行的工作结束…", flush=True)
        touch(run, "drain")
        try:
            wait_for(lambda: not occupied(home / "service.lock"), "仍有工作正在运行，请稍后重试。", 600)
        except (KeyboardInterrupt, RuntimeError):
            if not (run / "finish").exists():
                (run / "drain").unlink(missing_ok=True)
            raise


def check_http(home, state):
    kw = {}
    cls = http.client.HTTPConnection
    if state["tls"]:
        cls = http.client.HTTPSConnection
        kw["context"] = ssl.create_default_context(cafile=str(home / "tls" / state["tls"] / "root.crt"))
    conn = cls("127.0.0.1", state["port"], timeout=8, **kw)
    try:
        conn.request("GET", "/api/health")
        response = conn.getresponse()
        if response.status != 200 or json.loads(response.read()).get("status") != "ok":
            raise RuntimeError("本机 API 健康检查失败")
        conn.request("GET", "/")
        response = conn.getresponse()
        if response.status != 200 or response.read() != (release(home, state) / "web/index.html").read_bytes():
            raise RuntimeError("本机工作台与发行版本不一致")
    finally:
        conn.close()


def vault_env(home, state):
    if state.get("bridge"):
        return {"REPROAGENT_WINDOWS_VAULT_PYTHON": state["bridge"]}
    return {"REPROAGENT_VAULT_DIR": str(home / "vault"), "REPROAGENT_VAULT_KEY_FILE": str(home / "private/vault.key")}


def model_network(state):
    # Never export global proxies to the managed services, Docker or public inputs.
    if not state.get("bridge"):
        proxies = getproxies_environment()
        return {"REPROAGENT_MODEL_PROXY": proxies.get("https") or proxies.get("all") or proxies.get("http", ""),
                "REPROAGENT_MODEL_HTTP_PROXY": proxies.get("http") or proxies.get("all", ""),
                "REPROAGENT_MODEL_NO_PROXY": proxies.get("no", "")}
    try:
        mode = subprocess.run(["wslinfo", "--networking-mode"], check=True, text=True,
                              capture_output=True, timeout=3).stdout.strip().lower()
    except (OSError, subprocess.SubprocessError):
        mode = "unknown"
    return {"REPROAGENT_MODEL_WSL": mode}


def service_env(home, state):
    root = release(home, state)
    spec = read(root / "release.json")
    keep = ("HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "PATH", "TZ", "WSL_DISTRO_NAME", "WSL_INTEROP")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.update(REPROAGENT_DB_PATH=str(database(home, state)), REPROAGENT_API_MODE="real",
               REPROAGENT_WEB_DIST=str(root / "web"), REPROAGENT_GIT=str(root / "tools/git"),
               REPROAGENT_PUBLIC_ORIGINS=origins(state),
               REPROAGENT_INPUT_IMAGE=bundle.local_image(spec["images"][bundle.INPUT_TAG]),
               REPROAGENT_BUNDLED_PYTHON=bundle.local_image(spec["images"][bundle.PYTHON_TAG]))
    env.update(vault_env(home, state))
    env.update(model_network(state))
    return env


def launch(home, state):
    """Hold all three processes behind the commit marker until the durable switch."""
    run = home / "runs" / uuid4().hex
    run.mkdir(parents=True)
    save(run / "config", state)
    root = release(home, state)
    with locked(home / "service.lock") as lock, (run / "service.log").open("ab") as logs:
        save(home / "run.json", run.name)
        child = subprocess.Popen([root / "runtime/bin/python3", "-I", "-B", "-m",
                                  "reproagent.launcher.services", "manager", run, str(lock.fileno())],
                                 env=service_env(home, state), cwd=root, pass_fds=(lock.fileno(),),
                                 stdin=subprocess.DEVNULL, stdout=logs, stderr=logs, start_new_session=True)
    def prepared():
        error = read(run / "error")
        if error or child.poll() is not None:
            raise RuntimeError(f"{error or '管理进程'} 启动失败，请运行 logs")
        return (run / "prepared").exists()
    wait_for(prepared, "等待服务启动超时")
    check_http(home, state)
    # Prepare recovery on the inactive database. No user operations, external
    # requests or cleanup are enabled until the durable active pointer is saved.
    touch(run, "initialize")
    wait_for(lambda: prepared() and (run / "initialized").exists(), "API 初始化超时")
    return run


def activate(run):
    touch(run, "commit")
    wait_for(lambda: (run / "take").exists(), "新版已完成切换，但服务未就绪，请运行 doctor 检查。", 40)


def port_for_new_instance(bridge=None):
    # Linux can pick an ephemeral port that Windows reserves or already uses.
    for attempt in range(12):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", 0 if attempt else 8020))
            except OSError:
                continue
            port = sock.getsockname()[1]
        if bridge:
            helper = Path(bridge).with_name("ModelProxy.exe")
            result = subprocess.run([helper, "--port", str(port)], capture_output=True, timeout=5)
            if result.returncode == 3:
                continue
            result.check_returncode()
        return port
    raise RuntimeError("无法找到可用的本机工作台端口。")


def provision(home, source, spec, previous):
    version = spec["version"]
    if previous and tuple(map(int, version.split("."))) <= tuple(map(int, previous["version"].split("."))):
        raise RuntimeError("只能升级到更高版本。请使用当前安装目录的入口管理正式实例。")
    size = sum(f.stat().st_size for f in source.rglob("*") if f.is_file())
    if previous:
        db = database(home, previous)
        if not db.is_file():
            raise RuntimeError("正式实例数据库丢失，请先从原备份恢复。")
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
            schema = con.execute("PRAGMA user_version").fetchone()[0]
        if not 1 <= schema <= spec["schema"]:
            raise RuntimeError("旧数据库版本超出可迁移范围。")
        size += sum(f.stat().st_size for f in db.parent.rglob("*") if f.is_file())
    if shutil.disk_usage(home).free < size + (512 << 20):
        raise RuntimeError("没有足够的安装与备份空间，旧版本未变更。")
    build = version + "-" + bundle.digest(source / "release.json")[:16]
    dest = home / "releases" / build
    if not dest.is_dir():
        stage = dest.with_name("." + uuid4().hex)
        shutil.copytree(source, stage, symlinks=True)
        bundle.verify(stage, (source / "release.pub").read_text().strip())
        stage.rename(dest)
    else:
        bundle.verify(dest, (source / "release.pub").read_text().strip())
    return build


def backup_marker(home, state):
    if state:
        target = home / "backups" / (state["version"] + "-" + uuid4().hex)
        target.mkdir(parents=True)
        save(target / "instance.json", state)
        # The retained generation is the backup. No old writer is alive when it is sealed.
        print("已保留旧版和原数据，恢复记录", target, flush=True)


def transact(home, previous, make_candidate):
    stop(home)
    pending = home / "pending.json"
    save(pending, {"before": previous})
    try:
        state = make_candidate()
        save(pending, {"before": previous, "after": state})
        run = launch(home, state)
        if previous and (run / "vault-error").exists():
            raise RuntimeError("新版无法访问凭据库")
        save(home / "active.json", state)
    except BaseException:
        stop(home)
        if previous and recovery_target(home) == previous:
            print("检查未通过，正在恢复上一个可用版本…", flush=True)
            activate(launch(home, previous))
        pending.unlink(missing_ok=True)
        raise
    # After this point recovery must use the new generation even if the client dies.
    activate(run)
    pending.unlink(missing_ok=True)
    return state


def recover(home):
    pending = home / "pending.json"
    if not pending.exists():
        return
    target = recovery_target(home)
    run = current_run(home)
    if run and read(run / "config") == target and (run / "take").exists():
        pending.unlink()
        return
    stop(home)
    if target:
        activate(launch(home, target))
    pending.unlink()


def up(home, source):
    previous = read(home / "active.json")
    if previous and not database(home, previous).is_file():
        raise RuntimeError("正式实例数据库丢失，已停止启动以免生成空库。请检查备份。")
    spec = bundle.verify(source, previous and previous["key"])
    key = (source / "release.pub").read_text().strip()
    same = previous and previous["build"] == spec["version"] + "-" + bundle.digest(source / "release.json")[:16]
    run = current_run(home)
    if same and run:
        bundle.engine()
        if not all(bundle.local_image(entry, allow_missing=True) for entry in spec["images"].values()):
            bundle.images(source, spec)
        check_http(home, previous)
        if not (run / "take").exists():
            raise RuntimeError("后台进程未全部就绪，请运行 doctor 或 restart。")
        return previous
    if previous and not same and tuple(map(int, spec["version"].split("."))) <= tuple(
            map(int, previous["version"].split("."))):
        raise RuntimeError("请使用当前版本或更高版本的发行包。")
    resources = bundle.capacity(home)
    if resources["docker_MiB"] < spec.get("image_space_MiB", 512):
        raise RuntimeError("Docker 数据盘可用空间不足，清理后再运行 up。")
    bundle.images(source, spec)
    if same:
        dest = release(home, previous)
        if not dest.exists():
            provision(home, source, spec, None)
        bundle.verify(dest, key)
        activate(launch(home, previous))
        return previous
    build = provision(home, source, spec, previous)
    bridge = os.getenv("REPROAGENT_WINDOWS_VAULT_PYTHON")
    if not previous and not bridge:
        private = home / "private"
        private.mkdir(exist_ok=True, mode=0o700)
        path = private / "vault.key"
        if not path.exists():
            with path.open("xb") as f:
                f.write(Fernet.generate_key())
    def candidate():
        backup_marker(home, previous)
        state = new_state(home, previous, build, spec, key)
        if not previous:
            state["port"] = port_for_new_instance(bridge)
        if bridge:
            state["bridge"] = bridge
        return state
    return transact(home, previous, candidate)
