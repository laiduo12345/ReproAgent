"""Disposable HTTPS instance + unpacked MV3 extension. No account, network service or provider needed."""
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from tempfile import TemporaryDirectory

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
PYTHON = BACKEND / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def localhost_cert(folder):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.now(UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(hours=1)).add_extension(
                x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False
            ).sign(key, hashes.SHA256()))
    (folder / "key").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                    serialization.NoEncryption()))
    (folder / "cert").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    spki = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(hashlib.sha256(spki).digest()).decode()


def smoke(folder, site, password, pin):
    # Pre-grant only the fixture host. CI cannot click the browser's native permission sheet.
    extension = folder / "extension"
    shutil.copytree(ROOT / "apps/extension", extension)
    manifest = extension / "manifest.json"
    spec = json.loads(manifest.read_text(encoding="utf-8"))
    spec["host_permissions"] = ["https://127.0.0.1/*"]
    manifest.write_text(json.dumps(spec), encoding="utf-8")
    with sync_playwright() as p:
        browser = p.chromium.launch_persistent_context(
            str(folder / "profile"), channel=sys.argv[1] if len(sys.argv) > 1 else "chromium",
            executable_path=os.getenv("CHROMIUM_EXECUTABLE"),
            headless=True, args=[f"--disable-extensions-except={extension}", f"--load-extension={extension}",
                                 "--ignore-certificate-errors-spki-list=" + pin, "--no-proxy-server"],
        )
        try:
            worker = (browser.service_workers or [browser.wait_for_event("serviceworker", timeout=10000)])[0]
            popup = browser.new_page()
            popup.on("pageerror", lambda exc: print("popup error", exc))
            popup.goto(worker.url.rsplit("/", 1)[0] + "/popup.html")
            popup.locator("#site").fill(site)
            popup.locator("#password").fill(password)
            popup.locator("#link").fill("https://github.com/fixture/repo/issues/1#issuecomment-42")
            popup.locator("#instruction").fill("测试跨端接续，不访问网页")
            popup.locator("#send").click()
            expect(popup.locator("#status")).to_contain_text("任务已创建", timeout=20000)
            assert len(browser.pages) == 2
            state = worker.evaluate("chrome.storage.local.get(null)")
            assert state == {"site": site}
            popup.close()
            page = browser.pages[0]
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(site + "/settings")
            page.locator('input[name="password"]').fill(password)
            page.get_by_text("进入工作台").click()
            expect(page.get_by_text("退出登录")).to_be_visible()
            data = page.evaluate("fetch('/api/tasks').then(r => r.json())")
            assert len(data) == 1, len(data)
            task = data[0]["id"]
            # Simulate worker loss just after the server committed, before the popup received its reply.
            await_receipt = """async ({id, prompt}) => {
              const {login} = await chrome.storage.session.get("login");
              await chrome.storage.session.set({pending: {id, prompt, site: login.site, instance: login.instance_id}});
            }"""
            worker.evaluate(await_receipt, {
                "id": task,
                "prompt": "来源网址 https://github.com/fixture/repo/issues/1#issuecomment-42\n\n测试跨端接续，不访问网页",
            })
            verify = browser.new_page()
            verify.goto(worker.url.rsplit("/", 1)[0] + "/popup.html")
            verify.get_by_text("核对回执", exact=True).click()
            expect(verify.locator("#send")).to_be_hidden()
            expect(verify.locator("#status")).to_contain_text("任务已创建")
            verify.close()
            assert page.evaluate("fetch('/api/tasks').then(r => r.json()).then(tasks => tasks.length)") == 1
            page.goto(site + "/tasks/" + task + "/chat")
            expect(page.get_by_text("测试跨端接续", exact=False).first).to_be_visible()
            page.reload()
            expect(page.get_by_text("测试跨端接续", exact=False).first).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.goto(site + "/settings")
            page.get_by_text("修改实例密码").click()
            page.locator('input[name="password"]').fill(password)
            for field in ["new_password", "confirm"]:
                page.locator('input[name="' + field + '"]').fill(password + "2")
            page.get_by_text("保存新密码").click()
            expect(page.get_by_text("密码已更新", exact=False)).to_be_visible()
            probe = browser.new_page()
            probe.goto(worker.url.rsplit("/", 1)[0] + "/popup.html")
            probe.locator("#link").fill("https://example.org/")
            probe.locator("#instruction").fill("会话已失效，不能提交")
            probe.locator("#send").click()
            expect(probe.locator("#status")).to_contain_text("登录已失效")
            probe.close()
            assert page.evaluate("fetch('/api/tasks').then(r => r.json()).then(tasks => tasks.length)") == 1
            page.get_by_text("退出登录").click()
            expect(page.get_by_text("进入工作台")).to_be_visible()
            print("PASS", browser.browser.version, "one task", task, "deep link, mobile width, rotation and logout")
        finally:
            browser.close()


def run(folder):
    pin = localhost_cert(folder)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    site = "https://127.0.0.1:" + str(port)
    password = secrets.token_urlsafe(22)
    secret = folder / "password"
    secret.write_text(password)
    env = dict(os.environ, REPROAGENT_DB_PATH=str(folder / "db.sqlite3"), REPROAGENT_API_MODE="stub",
               REPROAGENT_WEB_DIST=str(ROOT / "apps/web/dist"), REPROAGENT_PUBLIC_ORIGINS=site)
    subprocess.run([PYTHON, "-m", "reproagent.access", "init", "--password-file", secret],
                   check=True, cwd=BACKEND, env=env)
    secret.unlink()
    proc = subprocess.Popen([PYTHON, "-m", "uvicorn", "reproagent.api.main:app", "--host", "127.0.0.1",
                             "--port", str(port), "--ssl-keyfile", folder / "key", "--ssl-certfile", folder / "cert"],
                            cwd=BACKEND, env=env)
    try:
        for _ in range(150):
            if proc.poll() is not None:
                raise RuntimeError("instance startup failed")
            with socket.socket() as sock:
                sock.settimeout(0.2)
                if sock.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)
        smoke(folder, site, password, pin)
    finally:
        proc.terminate()
        proc.wait(timeout=10)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        run(Path(directory))
