"""Disposable LAN HTTP origin + unpacked MV3 extension. No account, network service or provider needed."""
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import time
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
PYTHON = Path(os.getenv("REPROAGENT_TEST_PYTHON") or BACKEND / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))


def smoke(folder, site, password):
    # Pre-grant only the fixture host. CI cannot click the browser's native permission sheet.
    extension = folder / "extension"
    shutil.copytree(ROOT / "apps/extension", extension)
    manifest = extension / "manifest.json"
    spec = json.loads(manifest.read_text(encoding="utf-8"))
    spec["host_permissions"] = ["http://reproagent.test/*"]
    manifest.write_text(json.dumps(spec), encoding="utf-8")
    with sync_playwright() as p:
        def launch():
            return p.chromium.launch_persistent_context(
                str(folder / "profile"), channel=sys.argv[1] if len(sys.argv) > 1 else "chromium",
                executable_path=os.getenv("CHROMIUM_EXECUTABLE"),
                headless=True, args=[f"--disable-extensions-except={extension}", f"--load-extension={extension}",
                                     "--host-resolver-rules=MAP reproagent.test 127.0.0.1", "--no-proxy-server"],
            )
        browser = launch()
        try:
            worker = (browser.service_workers or [browser.wait_for_event("serviceworker", timeout=10000)])[0]
            page = browser.pages[0]
            popup_url = worker.url.rsplit("/", 1)[0] + "/popup.html"

            def open_popup():
                # Keep the source tab active, as a real toolbar popup does.
                with browser.expect_page() as opened:
                    worker.evaluate("url => chrome.tabs.create({url, active: false})", popup_url)
                tab = opened.value
                tab.on("pageerror", lambda exc: print("popup error", exc))
                tab.wait_for_url(popup_url)
                return tab

            page.goto(site + "/settings")
            popup = open_popup()
            expect(popup.locator("#task")).to_be_hidden()
            expect(popup.locator("#forget")).to_be_hidden()
            popup.locator("#site").fill(site.removeprefix("http://"))
            popup.locator("#password").fill("wrong-test-password")
            popup.locator("#connect").click()
            expect(popup.locator("#status")).to_contain_text("密码错误")
            assert not worker.evaluate("chrome.storage.local.get(null)")
            popup.locator("#password").fill(password)
            popup.locator("#connect").click()
            expect(popup.locator("#status")).to_contain_text("连接成功")
            expect(popup.locator("#link")).to_have_value(site + "/settings")
            assert not worker.evaluate("chrome.storage.session.get('pending')")
            page.locator('input[name="password"]').fill(password)
            page.get_by_text("进入工作台").click()
            expect(page.get_by_text("退出登录")).to_be_visible()
            assert page.evaluate("fetch('/api/tasks').then(r=>r.json())") == []
            popup.close()
            popup = open_popup()
            expect(popup.locator("#auth")).to_be_hidden()
            expect(popup.locator("#link")).to_have_value(site + "/settings")
            # A rejected short-lived token should refresh with the saved password.
            worker.evaluate("""async () => {
              const {login} = await chrome.storage.session.get("login");
              await chrome.storage.session.set({login: {...login, token: "expired-test-token"}});
            }""")
            popup.locator("#link").fill("https://github.com/fixture/repo/issues/1#issuecomment-42")
            popup.locator("#instruction").fill("测试跨端接续，不访问网页")
            popup.locator("#send").click()
            expect(popup.locator("#success")).to_be_visible(timeout=20000)
            assert worker.evaluate("chrome.storage.session.get('login').then(x => x.login.token !== 'expired-test-token')")
            assert len(browser.pages) == 2
            state = worker.evaluate("chrome.storage.local.get(null)")
            assert state == {"site": site, "remembered": site}
            data = page.evaluate("fetch('/api/tasks').then(r => r.json())")
            assert len(data) == 1, len(data)
            task = data[0]["id"]
            expect(popup.locator("#taskId")).to_have_text(task)
            popup.close()
            page.set_viewport_size({"width": 390, "height": 844})
            # Simulate worker loss just after the server committed, before the popup received its reply.
            await_receipt = """async ({id, prompt}) => {
              const {login} = await chrome.storage.session.get("login");
              await chrome.storage.session.set({pending: {id, prompt, site: login.site, instance: login.instance_id}});
            }"""
            worker.evaluate(await_receipt, {
                "id": task,
                "prompt": "来源网址 https://github.com/fixture/repo/issues/1#issuecomment-42\n\n测试跨端接续，不访问网页",
            })
            verify = open_popup()
            verify.get_by_text("核对回执", exact=True).click()
            expect(verify.locator("#send")).to_be_hidden()
            expect(verify.locator("#taskId")).to_have_text(task)
            verify.close()
            assert page.evaluate("fetch('/api/tasks').then(r => r.json()).then(tasks => tasks.length)") == 1
            page.goto(site + "/tasks/" + task + "/chat")
            expect(page.get_by_text("测试跨端接续", exact=False).first).to_be_visible()
            page.reload()
            expect(page.get_by_text("测试跨端接续", exact=False).first).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.goto(site + "/settings")
            assert not page.evaluate("isSecureContext")
            browser.close()
            browser = launch()
            worker = (browser.service_workers or [browser.wait_for_event("serviceworker", timeout=10000)])[0]
            page = browser.pages[0]
            page.goto(site + "/settings")
            expect(page.get_by_text("退出登录")).to_be_visible()
            again = open_popup()
            expect(again.locator("#site")).to_have_value(site)
            expect(again.locator("#auth")).to_be_hidden()
            expect(again.locator("#link")).to_have_value(site + "/settings")
            expect(again.locator("#instruction")).to_have_value("")
            again.locator("#send").click()
            expect(again.locator("#success")).to_be_visible(timeout=20000)
            second = again.locator("#taskId").inner_text()
            assert second != task
            messages = page.evaluate("id => fetch('/api/tasks/'+id+'/messages').then(r=>r.json())", second)
            assert messages[0]["text"] == "来源网址 " + site + "/settings"
            again.close()
            page.get_by_text("修改实例密码").click()
            page.locator('input[name="password"]').fill(password)
            for field in ["new_password", "confirm"]:
                page.locator('input[name="' + field + '"]').fill(password + "2")
            page.get_by_text("保存新密码").click()
            expect(page.get_by_text("密码已更新", exact=False)).to_be_visible()
            probe = open_popup()
            probe.locator("#link").fill("https://example.org/")
            probe.locator("#instruction").fill("会话已失效，不能提交")
            probe.locator("#send").click()
            expect(probe.locator("#status")).to_contain_text("登录已失效")
            expect(probe.locator("#auth")).to_be_visible()
            probe.locator("#password").fill(password + "2")
            probe.locator("#connect").click()
            expect(probe.locator("#status")).to_contain_text("连接成功")
            probe.locator("#settings").click()
            probe.locator("#forget").click()
            expect(probe.locator("#status")).to_contain_text("已清除")
            expect(probe.locator("#forget")).to_be_hidden()
            assert worker.evaluate("chrome.storage.local.get(null)") == {"site": site}
            probe.close()
            probe = open_popup()
            expect(probe.locator("#auth")).to_be_visible()
            expect(probe.locator("#site")).to_have_value(site)
            probe.close()
            assert page.evaluate("fetch('/api/tasks').then(r => r.json()).then(tasks => tasks.length)") == 2
            page.get_by_text("退出登录").click()
            expect(page.get_by_text("进入工作台")).to_be_visible()
            print("PASS", browser.browser.version, "HTTP login, active URL, URL-only submit, receipt", task,
                  "deep link, mobile width, browser and extension reopen, rotation, forget and logout")
        finally:
            browser.close()


def run(folder, host="reproagent.test"):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    site = f"http://{host}:{port}"
    password = secrets.token_urlsafe(22)
    secret = folder / "password"
    secret.write_text(password)
    env = dict(os.environ, REPROAGENT_DB_PATH=str(folder / "db.sqlite3"), REPROAGENT_API_MODE="stub",
               REPROAGENT_WEB_DIST=str(ROOT / "apps/web/dist"), REPROAGENT_PUBLIC_ORIGINS=site)
    subprocess.run([PYTHON, "-m", "reproagent.access", "init", "--password-file", secret],
                   check=True, cwd=BACKEND, env=env)
    secret.unlink()
    proc = subprocess.Popen([PYTHON, "-m", "uvicorn", "reproagent.api.main:app", "--host", "127.0.0.1",
                             "--port", str(port), "--no-proxy-headers"],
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
        smoke(folder, site, password)
    finally:
        proc.terminate()
        proc.wait(timeout=10)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        run(Path(directory))
