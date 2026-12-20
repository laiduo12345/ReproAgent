"""Local process manager. The installed interpreter runs this module for each role."""
import asyncio
import logging
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from .state import database, read, save

ROLES = ("supervisor", "worker", "api")


def address(state):
    return f"{'https' if state['tls'] else 'http'}://127.0.0.1:{state['port']}"


def origins(state):
    if not state.get("auth") and not state["tls"]:
        return ""
    local = address(state)
    scheme = "https" if state["tls"] else "http"
    return local + (f",{scheme}://{state['lan']}:{state['port']}" if state["lan"] else "")


def touch(run, name):
    (run / name).touch()


async def pulse(run, role, parent):
    while True:
        if os.getppid() != parent:
            # Never let a detached worker keep consuming a queue after manager loss.
            os._exit(1)
        touch(run, role + ".pulse")
        await asyncio.sleep(1)


def probe_vault(run, role):
    from ..infrastructure.agent.settings import _vault
    import secrets
    key = "catalog-" + run.name
    vault = _vault()
    if role == "api":
        sample = secrets.token_hex(24)
        vault.set_password("ReproAgent", key, sample)
        from hashlib import sha256
        save(run / "probe", sha256(sample.encode()).hexdigest())
    else:
        from hashlib import sha256
        value = vault.get_password("ReproAgent", key)
        if not value or sha256(value.encode()).hexdigest() != read(run / "probe"):
            raise RuntimeError("凭据库跨进程检查失败")
        vault.delete_password("ReproAgent", key)
        touch(run, "vault-ok")


async def api(home, run, state):
    import uvicorn
    from ..api.main import app
    app.state.maintenance = True
    tls = {}
    if state["tls"]:
        path = home / "tls" / state["tls"]
        tls = dict(ssl_certfile=str(path / "server.pem"), ssl_keyfile=str(path / "server.key"))

    async def guarded(scope, receive, send):
        if scope["type"] == "http" and (not (run / "api.active").exists() or (run / "drain").exists()
                                       or (run / "finish").exists()):
            # The normal health handler must still pass Host, scheme and Origin checks.
            if scope["path"] not in ("/api/health", "/") or scope["method"] != "GET":
                from starlette.responses import PlainTextResponse
                return await PlainTextResponse("服务正在初始化", 503)(scope, receive, send)
        await app(scope, receive, send)

    sockets = []
    try:
        for host in filter(None, ("127.0.0.1", state.get("bind"))):
            sock = socket.socket()
            sockets.append(sock)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, state["port"]))
        server = uvicorn.Server(uvicorn.Config(guarded, lifespan="on", proxy_headers=False, timeout_graceful_shutdown=15,
                                              access_log=False, ws="none", log_level="warning", **tls))
        task = asyncio.create_task(server.serve(sockets=sockets))
        while not server.started:
            if task.done():
                await task
                raise RuntimeError("API 启动失败")
            await asyncio.sleep(.1)
        if not (run / "vault-ok").exists():
            try:
                await asyncio.to_thread(probe_vault, run, "api")
            except Exception:
                touch(run, "vault-error")
        touch(run, "api.ready")
        initialized = False
        while not task.done():
            if (run / "finish").exists():
                server.should_exit = True
                break
            if (run / "initialize").exists() and not initialized:
                await app.state.activate()
                initialized = True
                touch(run, "initialized")
            if initialized and (run / "commit").exists() and not (run / "api.active").exists():
                touch(run, "api.active")
            await asyncio.sleep(.2)
        await task
    finally:
        for sock in sockets:
            sock.close()


async def background(home, run, state, role):
    db = database(home, state)
    with TemporaryDirectory(prefix="reproagent-host-") as temp:
        if role == "worker":
            from ..worker.runtime import real_worker
            worker = real_worker(db)
            while not (run / "api.ready").exists():
                if (run / "finish").exists():
                    return
                await asyncio.sleep(.1)
            if not (run / "vault-error").exists() and not (run / "vault-ok").exists():
                try:
                    await asyncio.to_thread(probe_vault, run, role)
                except Exception:
                    touch(run, "vault-error")
        else:
            from ..supervisor.service import ResourceSupervisor
            from ..infrastructure.sandbox.docker_client import DockerClient
            service = ResourceSupervisor(db, DockerClient(Path(temp)))
        touch(run, role + ".ready")
        while not (run / "commit").exists():
            if (run / "finish").exists():
                return
            await asyncio.sleep(.15)
        if role == "worker":
            while not (run / "finish").exists():
                if (run / "drain").exists():
                    touch(run, "idle")
                elif (run / "take").exists():
                    (run / "idle").unlink(missing_ok=True)
                    if await worker.run_once():
                        continue
                await asyncio.sleep(.3)
        else:
            done = asyncio.Event()
            task = asyncio.create_task(service.serve(done))
            while not task.done() and not (run / "finish").exists():
                await asyncio.sleep(.25)
            done.set()
            await task


async def child(role, run, state, parent):
    home = run.parent.parent
    if database(home, state) != Path(os.environ["REPROAGENT_DB_PATH"]):
        raise RuntimeError("服务数据库路径不一致")
    pulse_task = asyncio.create_task(pulse(run, role, parent))
    try:
        if role == "api":
            await api(home, run, state)
        else:
            await background(home, run, state, role)
    finally:
        pulse_task.cancel()


def manage(run, lock):
    children = {}
    retries = dict.fromkeys(ROLES, 0)
    def start(role):
        for flag in (role + ".pulse", role + ".ready", role + ".active"):
            (run / flag).unlink(missing_ok=True)
        children[role] = subprocess.Popen(
            [sys.executable, "-I", "-B", "-m", __spec__.name, role, str(run), str(os.getpid())],
            pass_fds=(lock,), stdin=subprocess.DEVNULL)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: touch(run, "drain"))
    try:
        for role in ROLES:
            start(role)
        started = time.monotonic()
        while True:
            if (run / "drain").exists() and ((run / "idle").exists() or not (run / "commit").exists()
                                            or children["worker"].poll() is not None):
                break
            if not (run / "commit").exists() and time.monotonic() - started > 150:
                break
            ready = True
            for role, proc in children.items():
                pulse_path = run / (role + ".pulse")
                if proc.poll() is not None:
                    (run / "take").unlink(missing_ok=True)
                    if not (run / "commit").exists() or retries[role] >= 3:
                        save(run / "error", role)
                        return
                    retries[role] += 1
                    time.sleep(.5 * retries[role])
                    start(role)
                    ready = False
                elif not ((run / (role + ".ready")).exists() and pulse_path.exists()
                          and time.time() - pulse_path.stat().st_mtime < 25):
                    ready = False
            if ready:
                touch(run, "prepared")
            else:
                (run / "prepared").unlink(missing_ok=True)
            if ready and (run / "api.active").exists() and not (run / "drain").exists():
                touch(run, "take")
            else:
                (run / "take").unlink(missing_ok=True)
            time.sleep(.3)
    finally:
        touch(run, "finish")
        for role in ("worker", "api", "supervisor"):
            if role in children:
                children[role].wait()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    role, directory, arg = sys.argv[1:]
    root = Path(directory)
    if role == "manager":
        manage(root, int(arg))
    else:
        asyncio.run(child(role, root, read(root / "config"), int(arg)))
