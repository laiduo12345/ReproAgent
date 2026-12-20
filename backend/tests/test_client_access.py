from contextlib import closing
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.infrastructure.agent.server_vault import ServerVault
from reproagent.infrastructure.storage.access import Access, digest
from reproagent.infrastructure.storage.database import connect, migrate

SITE = "https://lab.example:9443"
EXT = "chrome-extension://" + "a" * 32
PASSWORD = "correct-instance-password"


class AccessTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "db.sqlite"
        migrate(self.path)
        self.access = Access(self.path)

    def start(self, *, real=False):
        self.access.configure(PASSWORD)
        options = {"clarify": None} if real else {}
        return self.enterContext(TestClient(
            create_app(self.path, origins=SITE, **options),
            base_url=SITE, client=("192.168.1.2", 5555),
        ))

    def login(self, client, extension=False):
        origin = EXT if extension else SITE
        resp = client.post("/api/extension/session" if extension else "/api/session",
                           headers={"Origin": origin}, json={"password": PASSWORD})
        self.assertEqual(200, resp.status_code, resp.text)
        self.assertNotIn(PASSWORD, resp.text)
        self.assertEqual("no-store", resp.headers["cache-control"])
        if extension:
            return {"Origin": EXT, "Authorization": "Bearer " + resp.json()["token"]}
        self.assertIn("HttpOnly", resp.headers["set-cookie"])
        self.assertIn("Secure", resp.headers["set-cookie"])
        return {"Origin": SITE, "X-CSRF-Token": resp.json()["csrf"]}

    def test_fail_closed_without_both_password_and_origins(self):
        with TestClient(create_app(self.path), client=("192.168.1.2", 5555)) as client:
            self.assertEqual(403, client.get("/api/tasks").status_code)
        with self.assertRaises(RuntimeError), TestClient(create_app(self.path, origins=SITE)):
            pass
        self.access.configure(PASSWORD)
        with self.assertRaises(RuntimeError), TestClient(create_app(self.path, origins="")):
            pass
        with self.assertRaises(ValueError):
            self.access.configure(PASSWORD)

    def test_http_lan_remembers_login_checks_origin_and_revokes_other_devices(self):
        self.access.configure(PASSWORD)
        site = "http://192.168.1.20:8020"
        other = "http://192.168.1.20:8021"
        app = create_app(self.path, origins=site + "," + other)
        with TestClient(app, base_url=site) as c:
            self.assertEqual(c.get("/api/tasks").status_code, 401)
            auth = c.post("/api/session", headers={"Origin": site}, json={"password": PASSWORD})
            self.assertEqual(auth.status_code, 200)
            self.assertIn("HttpOnly", auth.headers["set-cookie"])
            self.assertIn("Max-Age=", auth.headers["set-cookie"])
            self.assertNotIn("Secure", auth.headers["set-cookie"])
            headers = {"Origin": site, "X-CSRF-Token": auth.json()["csrf"]}
            self.assertEqual(c.get(other + "/api/tasks").status_code, 401)
            self.assertEqual(c.get("https://192.168.1.20:8020/api/tasks").status_code, 403)
            self.assertEqual(c.post("/api/tasks", headers={"Origin": site}, json={}).status_code, 403)
            self.assertEqual(c.post("/api/tasks", headers={**headers, "Origin": other}, json={}).status_code, 403)
            self.assertEqual(c.post("/api/tasks", headers=headers, json={}).status_code, 201)
            saved = c.cookies.get("reproagent-http-8020")
            extension = self.login(c, True)
            self.assertEqual(c.get(other + "/api/extension/submissions/" + str(uuid4()), headers=extension).status_code, 401)
        with TestClient(create_app(self.path, origins=site), base_url=site) as reopened:
            reopened.cookies.set("reproagent-http-8020", saved)
            self.assertEqual(reopened.get("/api/session").status_code, 200)
            updated = reopened.put("/api/settings/access-password", headers=headers,
                                   json={"password": PASSWORD, "new_password": PASSWORD + "-new"})
            self.assertEqual(updated.status_code, 200)
            self.assertIsNone(self.access.lookup(saved, site))
            self.assertEqual(reopened.get("/api/extension/submissions/" + str(uuid4()), headers=extension).status_code, 401)
            headers["X-CSRF-Token"] = updated.json()["csrf"]
            self.assertEqual(reopened.delete("/api/session", headers=headers).status_code, 200)
            self.assertEqual(reopened.get("/api/session").status_code, 401)

    def test_origin_transport_csrf_secret_redaction_and_logout(self):
        c = self.start()
        for path in ["/api/session", "/api/tasks", "/api/settings/models/research",
                     "/api/tasks/1/events/stream", "/api/tasks/1/reproduction-package", "/openapi.json"]:
            self.assertEqual(401, c.get(path).status_code, path)
        self.assertEqual(403, c.get("http://lab.example:9443/api/session").status_code)
        probe = c.get("/api/health", headers={"Origin": "http://tauri.localhost"})
        self.assertEqual({"status": "ok", "workbench": 1}, probe.json())
        self.assertEqual(403, c.get("/api/tasks", headers={"Origin": "http://tauri.localhost"}).status_code)
        self.assertEqual(403, c.get("/api/session", headers={"host": "unknown.invalid"}).status_code)
        self.assertEqual(403, c.post("/api/session", json={"password": PASSWORD}).status_code)
        bad = c.post("/api/session", headers={"Origin": SITE}, json={"password": [PASSWORD]})
        self.assertEqual(422, bad.status_code)
        self.assertNotIn(PASSWORD, bad.text)
        headers = self.login(c)
        self.assertEqual(200, c.get("/api/tasks").status_code)
        self.assertEqual(403, c.post("/api/tasks", headers={"Origin": SITE}, json={}).status_code)
        self.assertEqual(403, c.post("/api/tasks", headers={**headers, "Origin": "https://bad.test"}, json={}).status_code)
        self.assertEqual(201, c.post("/api/tasks", headers=headers, json={}).status_code)
        self.assertEqual(200, c.delete("/api/session", headers=headers).status_code)
        self.assertEqual(401, c.get("/api/tasks").status_code)

    def test_remote_model_settings_and_rotation(self):
        c = self.start(real=True)
        headers = self.login(c)
        ext = self.login(c, True)
        old = c.cookies.get("__Host-reproagent")
        self.assertEqual(200, c.get("/api/settings/models/research").status_code)
        resp = c.put("/api/settings/access-password", headers=headers,
                     json={"password": PASSWORD, "new_password": PASSWORD + "-new"})
        self.assertEqual(200, resp.status_code, resp.text)
        self.assertIsNone(self.access.lookup(old, SITE))
        self.assertIsNone(self.access.lookup(ext["Authorization"][7:], EXT + "@" + SITE))
        self.assertEqual(200, c.get("/api/session").status_code)
        self.assertEqual(401, c.post("/api/session", headers={"Origin": SITE}, json={"password": PASSWORD}).status_code)
        self.access.configure(PASSWORD, reset=True)
        self.assertEqual(401, c.get("/api/session").status_code)

    def test_extension_reconciliation_scope_and_duplicate(self):
        c = self.start()
        headers = self.login(c, True)
        self.assertEqual(403, c.get("/api/tasks", headers=headers).status_code)
        self.assertEqual(401, c.get("/api/tasks", headers={"Authorization": headers["Authorization"]}).status_code)
        submission = uuid4()
        headers["X-Submission-ID"] = str(submission)
        path = f"/api/extension/submissions/{submission}"
        self.assertEqual(404, c.get(path, headers=headers).status_code)
        prompt = "来源网址 https://github.com/example/repo/issues/1#issuecomment-2\n\n解释这条回复"
        create = c.post("/api/tasks", headers=headers, json={"prompt": prompt})
        self.assertEqual(201, create.status_code, create.text)
        self.assertEqual(submission.hex, create.json()["id"])
        receipt = c.get(path, headers={"X-ReproAgent-Extension": EXT, "Authorization": headers["Authorization"]})
        self.assertEqual({"task_id": submission.hex, "payload_hash": digest(prompt)}, receipt.json())
        self.assertEqual(403, c.get(path, headers={**headers, "Origin": SITE, "X-ReproAgent-Extension": EXT}).status_code)
        for text in [prompt, "other text"]:
            self.assertEqual(409, c.post("/api/tasks", headers=headers, json={"prompt": text}).status_code)
        with closing(connect(self.path)) as db:
            self.assertEqual(1, db.execute("SELECT count(*) FROM tasks").fetchone()[0])
            self.assertEqual(1, db.execute("SELECT count(*) FROM extension_receipts").fetchone()[0])

    def test_extension_source_survives_web_confirmation_but_not_quoted_links(self):
        from test_task_api import _PROMPT, _goal_review, settled
        from reproagent.worker.runtime import confirmed_materials
        from reproagent.infrastructure.storage.task_repository import TaskRepository

        client = self.start()
        ext = self.login(client, True)
        submission = uuid4()
        ext["X-Submission-ID"] = str(submission)
        url = "https://github.com/py-pdf/pypdf/issues/3487"
        prompt = f"来源网址 {url}\n\n{_PROMPT}\n\n[网页摘录]\nhttps://example.org/quoted"
        response = client.post("/api/tasks", headers=ext, json={"prompt": prompt})
        self.assertEqual(response.status_code, 201, response.text)
        headers = self.login(client)
        path = "/api/tasks/" + submission.hex
        task = settled(client, path)
        review = _goal_review(client.get(path + "/goal").json(), task)
        response = client.post(path + "/goal/confirm", json=review, headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(confirmed_materials(self.path, TaskRepository(self.path), submission.hex),
                         ((), (), (url,)))
        self.assertEqual(200, client.get(path + "/resources").status_code)
        self.assertEqual(403, client.get(path + "/resources", headers=ext).status_code)

    def test_login_rate_limit(self):
        c = self.start()
        for attempt in range(9):
            resp = c.post("/api/session", headers={"Origin": SITE}, json={"password": "wrong"})
            self.assertEqual(401 if attempt < 8 else 429, resp.status_code)

    def test_vault_reopens_with_same_service_key_only(self):
        key = self.path.with_name("service.key")
        key.write_bytes(Fernet.generate_key())
        key.chmod(0o600)
        root = self.path.with_name("vault")
        vault = ServerVault(str(root), str(key))
        vault.set_password("model", "key", "fake-secret")
        self.assertNotIn(b"fake-secret", next(root.iterdir()).read_bytes())
        worker = ServerVault(str(root), str(key))
        self.assertEqual("fake-secret", worker.get_password("model", "key"))
        key.write_bytes(Fernet.generate_key())
        with self.assertRaises(InvalidToken):
            worker.get_password("model", "key")
        with self.assertRaises(ValueError):
            ServerVault(str(key.parent), str(key))
        vault.delete_password("model", "key")
        self.assertIsNone(worker.get_password("model", "key"))

    def test_remote_settings_write_then_fresh_process_reads_encrypted_key(self):
        key = self.path.with_name("service.key")
        key.write_bytes(Fernet.generate_key())
        key.chmod(0o600)
        self.enterContext(patch.dict(os.environ, {
            "REPROAGENT_VAULT_DIR": str(self.path.with_name("vault")),
            "REPROAGENT_VAULT_KEY_FILE": str(key),
        }))
        client = self.start(real=True)
        headers = self.login(client)
        url = "/api/settings/models/research"
        config = client.get(url).json()
        body = dict(provider="openai-compatible", endpoint="https://example.org/v1", model="demo",
                    credential="replace", expected_revision=config["revision"], api_key="synthetic-api-key")
        response = client.put(url, headers=headers, json=body)
        self.assertEqual(200, response.status_code, response.text)
        self.assertNotIn(body["api_key"], response.text)
        subprocess.run([sys.executable, "-c", """
import sys
from reproagent.infrastructure.agent.settings import read_role
from reproagent.infrastructure.storage.database import connect
with connect(sys.argv[1]) as db:
    assert read_role(db, "research").resolved().api_key == "synthetic-api-key"
""", str(self.path)], check=True, timeout=25)
        for file in self.path.parent.rglob("*"):
            if file.is_file():
                self.assertNotIn(body["api_key"].encode(), file.read_bytes())
