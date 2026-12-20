"""No external services or credentials. Exercise actual CONNECT clients on loopback."""
import asyncio
import os
from pathlib import Path
import socket
from socketserver import StreamRequestHandler, ThreadingTCPServer
import subprocess
from tempfile import TemporaryDirectory
import threading
from unittest import TestCase
from unittest.mock import patch

from reproagent.infrastructure.agent import model_proxy
from reproagent.infrastructure.agent.openai_compatible import (
    ModelConnectionError, OpenAICompatibleModel, discover_models,
)
from reproagent.infrastructure.agent.adapters import TransientModelError
from reproagent.launcher import host, loopback
from reproagent.launcher.state import locked, save


URL = "https://models.invalid/private/v1"
BRIDGE = "/mnt/c/host/bridge/python.exe"


class ModelProxyTests(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))

    def windows(self, mode="nat"):
        os.environ.update(REPROAGENT_WINDOWS_VAULT_PYTHON=BRIDGE, REPROAGENT_MODEL_WSL=mode)

    def test_system_routes_for_linux_and_bypass(self):
        os.environ.update(HTTPS_PROXY="http://127.0.0.1:3128", HTTP_PROXY="fallback:9000",
                          NO_PROXY=".internal,models.invalid:8443")
        network = host.model_network({})
        self.assertEqual(set(network), {"REPROAGENT_MODEL_PROXY", "REPROAGENT_MODEL_HTTP_PROXY",
                                        "REPROAGENT_MODEL_NO_PROXY"})
        os.environ.clear()
        os.environ.update(network)
        self.assertEqual(model_proxy.resolve(URL).proxy, "http://127.0.0.1:3128")
        self.assertEqual(model_proxy.resolve("http://models.invalid/v1").proxy, "http://fallback:9000")
        self.assertIsNone(model_proxy.resolve("http://models.invalid:8443/v1").proxy)
        for name in ("test.internal", "models.invalid:8443", "localhost", "127.0.0.1", "[::1]"):
            self.assertEqual(model_proxy.resolve("https://" + name), model_proxy.Route())
        os.environ["REPROAGENT_MODEL_NO_PROXY"] = "*"
        self.assertIsNone(model_proxy.resolve(URL).proxy)

    def test_wsl_mode_detection_handles_old_distros(self):
        for mode, expected in (("mirrored\n", "mirrored"), ("nat\n", "nat"), (None, "unknown")):
            with patch("subprocess.run") as run:
                if mode:
                    run.return_value.stdout = mode
                else:
                    run.side_effect = FileNotFoundError()
                self.assertEqual(host.model_network({"bridge": BRIDGE}), {"REPROAGENT_MODEL_WSL": expected})
                self.assertEqual(run.call_args.args[0], ["wslinfo", "--networking-mode"])

    def test_windows_rereads_bypass_and_proxy_without_disclosing_request(self):
        self.windows()
        with patch("subprocess.run") as run:
            run.return_value.stdout = b"http://localhost:7890\r\n"
            first = model_proxy.resolve(URL)
            self.assertEqual(first.relay, ("/mnt/c/host/bridge/ModelProxy.exe", "models.invalid:443"))
            self.assertEqual(run.call_args.kwargs["input"], b"https://models.invalid:443/\n")
            run.return_value.stdout = b"http://office.invalid:8080\r\n"
            self.assertEqual(model_proxy.resolve(URL), model_proxy.Route("http://office.invalid:8080"))
            run.return_value.stdout = b"DIRECT\r\n"
            self.assertEqual(model_proxy.resolve(URL), model_proxy.Route())
            self.assertEqual(model_proxy.resolve("http://localhost:8000"), model_proxy.Route())
            self.assertEqual(run.call_count, 3)

    def test_mirrored_uses_reachable_ipv4_or_falls_back(self):
        self.windows("mirrored")
        with patch("subprocess.run") as run, patch("socket.create_connection") as connect:
            run.return_value.stdout = b"http://127.0.0.1:7890"
            self.assertIsNone(model_proxy.resolve(URL).relay)
            connect.side_effect = ConnectionRefusedError()
            self.assertTrue(model_proxy.resolve(URL).relay)
            run.return_value.stdout = b"http://[::1]:7890"
            self.assertTrue(model_proxy.resolve(URL).relay)
            self.assertEqual(connect.call_count, 2)

    def test_http_proxy_resolution_uses_the_original_scheme_and_port(self):
        self.windows()
        with patch("subprocess.run") as run:
            run.return_value.stdout = b"DIRECT"
            self.assertEqual(model_proxy.resolve("http://192.168.0.9:8080/v1"), model_proxy.Route())
            self.assertEqual(run.call_args.kwargs["input"], b"http://192.168.0.9:8080/\n")
            run.return_value.stdout = b"http://127.0.0.1:7890"
            route = model_proxy.resolve("http://models.invalid/v1/models")
            self.assertEqual(run.call_args.kwargs["input"], b"http://models.invalid:80/\n")
        with route.options() as options, patch("subprocess.Popen") as child:
            address = ("127.0.0.1", int(options["proxy"].rsplit(":", 1)[-1]))
            for path in ("http://elsewhere.invalid/v1/models", "http://models.invalid/other"):
                with socket.create_connection(address, 2) as client:
                    client.sendall(f"GET {path} HTTP/1.1\r\n\r\n".encode())
                    self.assertIn(b"403", client.recv(100))
            child.assert_not_called()
            with socket.create_connection(address, 2) as client:
                client.sendall(b"GET http://models.invalid/v1/models HTTP/1.1\r\nHost: other.invalid\r\n"
                               b"Authorization: Bearer fixture\r\nProxy-Authorization: private\r\n\r\n")
                self.assertEqual(client.recv(100), b"")
            self.assertEqual(child.call_args.args[0], [route.relay[0], "--http", route.proxy])
            pipe = child.return_value.__enter__.return_value.stdin.__enter__.return_value
            self.assertEqual(pipe.write.call_args.args[0],
                             b"GET http://models.invalid/v1/models HTTP/1.1\r\nHost: models.invalid\r\n"
                             b"Authorization: Bearer fixture\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")

    def test_failed_resolution_never_bypasses_proxy_or_reports_secrets(self):
        self.windows()
        with patch("subprocess.run", side_effect=OSError("private proxy")), patch("socket.create_connection") as net:
            with self.assertRaises(ModelConnectionError) as exc:
                discover_models(URL, "private token")
            self.assertEqual(exc.exception.reason, "unreachable")
            self.assertNotIn("private", str(exc.exception))
            for probe in (False, True):
                model = OpenAICompatibleModel(base_url=URL, model="offline", probe=probe)
                with self.assertRaises(ModelConnectionError if probe else TransientModelError) as exc:
                    asyncio.run(model.complete([]))
                self.assertNotIn("private", str(exc.exception))
            net.assert_not_called()

    def test_real_connect_for_discovery_probe_and_stream(self):
        requests = []

        class Receiver(StreamRequestHandler):
            def handle(self):
                headers = []
                while line := self.rfile.readline().strip():
                    headers.append(line)
                requests.append(headers)
                self.wfile.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")

        with ThreadingTCPServer(("127.0.0.1", 0), Receiver) as server:
            threading.Thread(target=server.serve_forever, args=(.05,), daemon=True).start()
            os.environ["REPROAGENT_MODEL_PROXY"] = f"http://127.0.0.1:{server.server_address[1]}"
            try:
                with self.assertRaises(ModelConnectionError):
                    discover_models(URL, "private-token")
                for probe in (True, False):
                    model = OpenAICompatibleModel(base_url=URL, model="offline", api_key="private-token", probe=probe)
                    with self.assertRaises(ModelConnectionError if probe else TransientModelError):
                        asyncio.run(model.complete([]))
            finally:
                server.shutdown()
        self.assertEqual(len(requests), 3)
        for headers in requests:
            self.assertEqual(headers[0], b"CONNECT models.invalid:443 HTTP/1.1")
            self.assertNotIn(b"private", b" ".join(headers))

    def test_relay_is_local_restricted_and_closed_after_use(self):
        route = model_proxy.Route("http://127.0.0.1:7890", ("helper.exe", "models.invalid:443"))
        with patch("subprocess.run") as run, route.options() as options:
            address = ("127.0.0.1", int(options["proxy"].rsplit(":", 1)[-1]))
            with socket.create_connection(address, 2) as client:
                client.sendall(b"CONNECT other.invalid:443 HTTP/1.1\r\n\r\n")
                self.assertIn(b"403", client.recv(100))
            run.assert_not_called()
            with socket.create_connection(address, 2) as client:
                client.sendall(b"CONNECT models.invalid:443 HTTP/1.1\r\nX: private\r\n\r\n")
                self.assertEqual(client.recv(100), b"")
            self.assertEqual(run.call_args.args[0], ["helper.exe", "--relay", route.proxy, "models.invalid:443"])
        with self.assertRaises(OSError):
            socket.create_connection(address, 1)

    def test_new_windows_instance_skips_a_reserved_port(self):
        with patch("subprocess.run", side_effect=[subprocess.CompletedProcess([], 3),
                                                   subprocess.CompletedProcess([], 0)]) as run:
            port = host.port_for_new_instance(BRIDGE)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args.args[0][-2:], ["--port", str(port)])

    def test_workbench_tunnel_requires_matching_live_service(self):
        with TemporaryDirectory() as folder, patch("socket.create_connection") as connect:
            home = Path(folder)
            save(home / "active.json", {"port": 8020})
            loopback.forward(home, 8020)
            with locked(home / "service.lock"):
                loopback.forward(home, 8021)
            connect.assert_not_called()
