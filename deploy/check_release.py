"""Run against two EXTRACTED, identically signed builds. Only touches a new test instance."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
from http.client import HTTPConnection, HTTPSConnection
import json
import os
from pathlib import Path
import secrets
import sqlite3
import ssl
import subprocess
import time
from tempfile import TemporaryDirectory


def exercise(first, second, home):
    dev = home / "simulated-development.sqlite3"
    dev.write_bytes(b"unrelated")
    os.environ["REPROAGENT_DB_PATH"] = str(dev)
    os.environ["REPROAGENT_WEB_DIST"] = str(home / "missing-dev-web")
    os.environ["REPROAGENT_MODEL_API_KEY"] = "fixture-only"
    def run(entry, *args, fail=False, data="", **env):
        proc = subprocess.run([entry, "--home", home, "--json", *args], cwd=home, text=True, input=data,
                              env={**os.environ, **env}, capture_output=True, timeout=240)
        if (proc.returncode != 0) != fail:
            raise RuntimeError(str(args) + proc.stdout + proc.stderr)
        if fail:
            assert "正在恢复" in proc.stdout, proc.stdout + proc.stderr
            assert "新版无法访问凭据库" in proc.stderr, proc.stderr
            return
        return json.loads(proc.stdout.splitlines()[-1])

    def http(status, path, method="GET", body=None, expected=200, cookie=None):
        headers = {"Content-Type": "application/json", "Origin": status["url"]}
        headers["Host"] = status["url"].split("://", 1)[1]
        if cookie:
            headers["Cookie"] = cookie
        if status["certificate"]:
            context = ssl.create_default_context(cafile=status["certificate"])
            conn = HTTPSConnection("127.0.0.1", status["port"], timeout=10, context=context)
        else:
            conn = HTTPConnection("127.0.0.1", status["port"], timeout=10)
        try:
            conn.request(method, path, body, headers)
            response = conn.getresponse()
            value = response.read()
            assert response.status == expected, (path, response.status, value[:200])
            if path == "/api/session" and expected == 200:
                return response.getheader("Set-Cookie").split(";", 1)[0]
            return value
        finally:
            conn.close()

    try:
        assert run(second, "preflight")["socket"] == "/var/run/docker.sock"
        diagnostic = subprocess.run([second, "--home", home, "doctor"], capture_output=True, text=True, timeout=90)
        assert diagnostic.returncode == 0, diagnostic.stdout + diagnostic.stderr
        assert "尚未安装" in diagnostic.stdout
        print("PASS diagnostic before the first installation", flush=True)
        assert not (home / "active.json").exists()
        before = time.monotonic()
        with ThreadPoolExecutor(max_workers=2) as pool:
            initial, other = list(pool.map(lambda _: run(first, "up"), range(2)))
        assert initial["instance"] == other["instance"]
        print("Concurrent first launch %.1fs" % (time.monotonic() - before), flush=True)
        assert initial["running"] and initial["vault"] and not initial["models"]
        assert json.loads(http(initial, "/api/tasks")) == []
        assert b"<html" in http(initial, "/settings/models")
        marker = (home / "run.json").read_bytes()
        assert run(first, "up")["instance"] == initial["instance"]
        assert marker == (home / "run.json").read_bytes()
        print("PASS fresh installation, local Web, cross-process vault, repeated start", flush=True)
        password = secrets.token_urlsafe(24)
        initial = run(first, "remote", "enable", "--yes", "--password-stdin", data=password + "\n")
        assert not initial["remote"]
        http(initial, "/api/tasks", expected=401)
        def login(status):
            return http(status, "/api/session", "POST", json.dumps({"password": password}))
        assert not run(first, "stop")["running"]
        # Seed a historical fixture without granting access to a model or using a live DB.
        folder = Path(initial["data"])
        blob = folder / "artifacts" / "fixture.txt"
        blob.parent.mkdir(exist_ok=True)
        blob.write_bytes(b"pre-upgrade fixture")
        with closing(sqlite3.connect(folder / "tasks.sqlite3")) as db:
            db.execute("INSERT INTO tasks(task_id,created_at,updated_at) VALUES(?,?,?)",
                       ("b" * 32, 1700000000000, 1700000000000))
            db.execute("INSERT INTO artifacts VALUES(?,?,?,?,?,?)",
                       ("a" * 32, hashlib.sha256(blob.read_bytes()).hexdigest(), blob.stat().st_size,
                        "text/plain", "artifacts/fixture.txt", 1))
            db.commit()
        run(first, "up")
        def history(status):
            return json.loads(http(status, "/api/tasks", cookie=login(status)))
        tasks = history(initial)
        assert len(tasks) == 1
        run(second, "up", fail=True, REPROAGENT_WINDOWS_VAULT_PYTHON="/missing/test-bridge.exe")
        restored = run(first, "status")
        assert restored["running"] and restored["version"] == initial["version"]
        assert history(restored) == tasks
        print("PASS candidate startup failure restored previous service and history", flush=True)
        updated = run(second, "up")
        assert updated["running"] and updated["version"] != initial["version"]
        assert updated["instance"] == initial["instance"] and updated["data"] != initial["data"]
        assert history(updated) == tasks
        assert (Path(updated["data"]) / "artifacts/fixture.txt").read_bytes() == blob.read_bytes()
        print("PASS upgrade preserved tasks, artifacts and original data", flush=True)
        # Simulate the Windows relay without opening a physical network interface.
        enabled = run(second, "remote", "enable", "--yes", "--windows-relay", "--lan", "192.168.1.20")
        assert enabled["remote"] == [f"http://192.168.1.20:{enabled['port']}"]
        remote = dict(enabled, url=enabled["remote"][0])
        http(remote, "/api/tasks", expected=401)
        remote_cookie = login(remote)
        assert json.loads(http(remote, "/api/tasks", cookie=remote_cookie)) == tasks
        http(enabled, "/api/tasks", cookie=remote_cookie, expected=401)
        disabled = run(second, "remote", "disable", "--yes")
        assert disabled["auth"] and not disabled["certificate"] and not disabled["remote"]
        http(remote, "/api/tasks", cookie=remote_cookie, expected=403)
        http(disabled, "/api/tasks", expected=401)
        assert history(disabled) == tasks
        print("PASS local HTTP, login, disable LAN and retain password", flush=True)
        assert not run(second, "uninstall")["installed"]
        assert blob.is_file()
        assert history(run(second, "up")) == tasks
        assert dev.read_bytes() == b"unrelated"
        print("PASS reinstall preserved data and login", flush=True)
    finally:
        if (home / "active.json").exists():
            run(second, "stop")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("current", type=Path)
    parser.add_argument("newer", type=Path)
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("Release acceptance requires assertions")
    with TemporaryDirectory(prefix="ReproAgent 测试 ") as folder:
        exercise(args.current.resolve(), args.newer.resolve(), Path(folder))
