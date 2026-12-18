import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.infrastructure.agent.runtime import RuntimeConfigurationError

from api_client import AUTH, EXTENSION, TAURI, TOKEN, remote_config
from test_real_runtime import _CONFIG


class ClientAccessTests(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "tasks.db"
        self.config = remote_config(self.db.parent)
        clean = {k: v for k, v in os.environ.items() if not k.startswith("REPROAGENT_")}
        self.enterContext(patch.dict(os.environ, clean, clear=True))

    def client(self, *, real=False, peer="192.0.2.1"):
        return TestClient(create_app(self.db, clarify=None) if real else create_app(self.db),
                          client=(peer, 50000), base_url="https://api.example.org")

    def test_local_default_and_explicit_client_origin(self):
        with TestClient(create_app(self.db), client=("127.0.0.1", 50000)) as client:
            self.assertEqual(client.post("/api/tasks", headers={"Origin": "http://127.0.0.1:5173"},
                                         json={}).status_code, 201)
            self.assertEqual(client.get("/api/tasks", headers={"Origin": EXTENSION}).status_code, 403)
            self.assertEqual(client.get("/api/health").status_code, 200)
        with self.client() as external:
            self.assertEqual(external.get("/api/tasks").json()["detail"]["code"], "local_only")
        with (patch.dict(os.environ, {"REPROAGENT_ALLOWED_ORIGINS": EXTENSION}),
              self.client(peer="::1") as local):
            response = local.get("/api/tasks", headers={"Origin": EXTENSION})
            self.assertEqual(response.headers["access-control-allow-origin"], EXTENSION)
            self.assertEqual(len(response.json()), 1)

    def test_misconfiguration_fails_closed_without_echoing_token(self):
        for changes in ({"REPROAGENT_ACCESS_MODE": "remtoe"}, {"REPROAGENT_ACCESS_MODE": "local"},
                        {"REPROAGENT_API_TOKEN_FILE": ""}, {"REPROAGENT_API_TOKEN_FILE": str(self.db)},
                        *({"REPROAGENT_ALLOWED_ORIGINS": s} for s in
                          ("*", "null", "http://example.org", "https://*.example.org", "https://example.org/path"))):
            with patch.dict(os.environ, {**self.config, **changes}), self.assertRaises(RuntimeConfigurationError):
                create_app(self.db)
        Path(self.config["REPROAGENT_API_TOKEN_FILE"]).write_text(TOKEN + "\ninvalid")
        with patch.dict(os.environ, self.config), self.assertRaises(RuntimeConfigurationError) as error:
            create_app(self.db)
        self.assertNotIn(TOKEN, str(error.exception))
        self.assertFalse(self.db.exists())

    def test_transport_authentication_and_rotation(self):
        self.enterContext(patch.dict(os.environ, self.config))
        with self.client(peer="127.0.0.1") as client:
            plain = client.get("http://api.example.org/api/tasks", headers={"X-Forwarded-Proto": "https"})
            self.assertEqual(plain.json()["detail"]["code"], "https_required")
            self.assertEqual(client.get("/api/settings/model-catalog", headers=AUTH).status_code, 403)
            for path in ("/api/tasks", "/api/health", "/api/tasks/1/events/stream", "/api/tasks/1/artifacts/2",
                         "/api/tasks/1/runs/2/reproduction-package", "/docs", "/openapi.json"):
                self.assertEqual(client.get(path).status_code, 401)
            wrong = TOKEN + "bad"
            with self.assertLogs("httpx", level="INFO") as logs:
                for value in ("Basic " + TOKEN, "Bearer " + wrong, TOKEN):
                    response = client.post("/api/tasks", headers={"Authorization": value, "Origin": TAURI},
                                           content=b"not-json")
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.json()["detail"]["code"], "service_unauthorized")
                    self.assertEqual(response.headers["www-authenticate"], "Bearer")
                    self.assertEqual(response.headers["access-control-allow-origin"], TAURI)
                    self.assertNotIn(TOKEN, response.text + str(response.headers))
            self.assertNotIn(TOKEN, str(logs.output))
            duplicate = list(AUTH.items()) * 2
            self.assertEqual(client.get("/api/tasks", headers=duplicate).status_code, 401)
            self.assertEqual(client.get("/api/tasks", headers=AUTH).json(), [])
            schema = client.get("/openapi.json", headers=AUTH).json()
            self.assertEqual(schema["security"], [{"ServiceBearer": {}}])
            self.assertNotIn(TOKEN, str(schema))
            self.assertIn("401", schema["paths"]["/api/tasks"]["post"]["responses"])
        replacement = "n" * 43
        Path(self.config["REPROAGENT_API_TOKEN_FILE"]).write_text(replacement)
        with self.client() as client:
            self.assertEqual(client.get("/api/tasks", headers=AUTH).status_code, 401)
            self.assertEqual(client.get("/api/tasks", headers={"Authorization": "bearer " + replacement}).status_code, 200)

    def test_preflight_and_disallowed_writes(self):
        with patch.dict(os.environ, self.config), self.client() as client:
            # Keep preflight aligned with the custom headers used by task inputs and SSE.
            headers = {"Authorization", "Content-Type", "X-Submission-ID", "X-Previous-Input",
                       "X-ReproAgent-Consent", "Last-Event-ID"}
            preflight = {"Access-Control-Request-Method": "POST",
                         "Access-Control-Request-Headers": ", ".join(sorted(headers))}
            for origin in (TAURI, EXTENSION, "tauri://localhost", "https://tauri.localhost"):
                response = client.options("/api/tasks", headers={**preflight, "Origin": origin})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["access-control-allow-origin"], origin)
                self.assertTrue(headers.issubset(response.headers["access-control-allow-headers"].split(", ")))
                self.assertIn("Origin", response.headers["vary"])
            for origin in ("null", TAURI + ".example.org", "http://localhost:5173"):
                headers = {"Origin": origin}
                self.assertEqual(client.options("/api/tasks", headers={**preflight, **headers}).status_code, 403)
                denied = client.post("/api/tasks", json={}, headers={**AUTH, **headers})
                self.assertEqual(denied.json()["detail"]["code"], "origin_denied")
                self.assertNotIn("access-control-allow-origin", denied.headers)
            self.assertEqual(client.options("/api/tasks", headers={**preflight, "Origin": TAURI,
                             "Access-Control-Request-Headers": "X-Other"}).status_code, 400)
            duplicate = [("Origin", TAURI), ("Origin", EXTENSION), *AUTH.items()]
            self.assertEqual(client.post("/api/tasks", headers=duplicate, json={}).status_code, 403)
            self.assertEqual(client.get("/api/tasks", headers=AUTH).json(), [])

    def test_bearer_does_not_grant_outbound_access_or_follow_a_model_change(self):
        self.enterContext(patch.dict(os.environ, {**_CONFIG, **self.config}))
        model = self.enterContext(patch("reproagent.api.main.model_backend"))
        with self.client(real=True) as client:
            challenge = client.post("/api/tasks", headers=AUTH, json={})
            self.assertEqual(challenge.status_code, 403)
            self.assertEqual(challenge.json()["detail"]["code"], "outbound_consent_required")
            consent = {"X-ReproAgent-Consent": challenge.json()["detail"]["scope"]}
            self.assertEqual(client.post("/api/tasks", headers=consent, json={}).status_code, 401)
            task = client.post("/api/tasks", headers={**AUTH, **consent}, json={}).json()
            path = "/api/tasks/" + task["id"]
            clone = {"command_id": "new-copy", "expected_revision": task["revision"],
                     "goal_version": {"object_id": "goal", "version": 1, "content_hash": "f" * 64}}
            response = client.post(path + "/clone", headers=AUTH, json=clone)
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json()["detail"], challenge.json()["detail"])
            self.assertEqual(len(client.get("/api/tasks", headers=AUTH).json()), 1)
        with patch.dict(os.environ, {"REPROAGENT_MODEL": "changed"}), self.client(real=True) as client:
            self.assertEqual(client.get(path + "/consent", headers=AUTH).json()["state"], "mismatch")
            self.assertEqual(client.post(path + "/messages", headers=AUTH, json={"text": "hi"}).status_code, 403)
            self.assertEqual(client.post("/api/tasks", headers={**AUTH, **consent}, json={}).status_code, 403)
        model.assert_not_called()
