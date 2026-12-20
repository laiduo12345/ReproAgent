"""Per-model routes. Never change the process-wide network environment."""
from contextlib import contextmanager
from dataclasses import dataclass
from http.client import HTTPException, parse_headers
from ipaddress import ip_address
import os
from pathlib import Path
import socket
from socketserver import StreamRequestHandler, ThreadingTCPServer
import subprocess
import threading
from urllib.request import proxy_bypass_environment

import httpx


def _loopback(host):
    if host.rstrip(".").lower() == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _authority(url):
    host = url.raw_host.decode("ascii")
    port = url.port or (80 if url.scheme == "http" else 443)
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _forward_http(handler, helper, proxy, endpoint, first):
    # HTTPX uses absolute-form requests, not CONNECT, for an HTTP origin.
    # Rebuild exactly one request for this endpoint. Keep paths, credentials
    # and the body off the command line and do not pass hop-by-hop headers.
    method = b"GET" if endpoint.path.endswith("/models") else b"POST"
    request = method + b" " + str(endpoint).encode("ascii") + b" HTTP/1.1\r\n"
    if first != request:
        handler.wfile.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")
        return
    headers = parse_headers(handler.rfile)
    length = headers.get("Content-Length", "0")
    if ("Transfer-Encoding" in headers or not length.isascii() or not length.isdigit()
            or len(length) > 12 or len(headers.get_all("Content-Length", [])) > 1):
        return
    remaining = int(length)
    if remaining and method == b"GET":
        return
    request += b"Host: " + endpoint.netloc + b"\r\n"
    for name in ("Authorization", "Content-Type", "Accept", "User-Agent"):
        if name in headers:
            value = headers[name]
            if not value.isascii() or not value.isprintable():
                return
            request += f"{name}: {value}\r\n".encode("ascii")
    request += f"Content-Length: {remaining}\r\nConnection: close\r\n\r\n".encode()
    with subprocess.Popen([helper, "--http", proxy], stdin=subprocess.PIPE,
                          stdout=handler.connection, stderr=subprocess.DEVNULL) as child:
        try:
            with child.stdin as stream:
                stream.write(request)
                while remaining:
                    chunk = handler.rfile.read(min(remaining, 65536))
                    if not chunk:
                        return
                    stream.write(chunk)
                    remaining -= len(chunk)
                handler.connection.settimeout(None)
            child.wait(timeout=1210)
        finally:
            if child.poll() is None:
                child.kill()


def _mirrored(proxy):
    # WSL mirrored networking does not share Windows IPv6 loopback.
    if os.environ["REPROAGENT_MODEL_WSL"] != "mirrored" or proxy.host not in ("localhost", "127.0.0.1"):
        return False
    try:
        with socket.create_connection(("127.0.0.1", proxy.port or (443 if proxy.scheme == "https" else 80)), .5):
            return True
    except OSError:
        return False


@dataclass(frozen=True, repr=False)
class Route:
    proxy: str | None = None
    relay: tuple[str, str] | None = None
    trust_env: bool = False
    http_endpoint: httpx.URL | None = None

    @contextmanager
    def options(self):
        if not self.relay:
            yield {"proxy": self.proxy, "trust_env": self.trust_env}
            return
        helper, target = self.relay
        command = [helper, "--relay", self.proxy, target]
        endpoint = self.http_endpoint
        proxy = self.proxy

        class Tunnel(StreamRequestHandler):
            def handle(self):
                self.connection.settimeout(5)
                try:
                    first = self.rfile.readline(8192)
                    if endpoint is not None:
                        return _forward_http(self, helper, proxy, endpoint, first)
                    # Only the expected HTTPS authority may open a tunnel.
                    if first not in (f"CONNECT {target} HTTP/1.{v}\r\n".encode() for v in (0, 1)):
                        self.wfile.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                        return
                    remaining = 16384
                    while remaining > 0:
                        line = self.rfile.readline(remaining)
                        if not line:
                            return
                        if line == b"\r\n":
                            break
                        remaining -= len(line)
                    else:
                        return
                    self.connection.settimeout(None)
                    # WSL interop maps the accepted socket to the helper's binary
                    # stdin/stdout. TLS to the model stays end-to-end in HTTPX.
                    subprocess.run(command, stdin=self.connection, stdout=self.connection,
                                   stderr=subprocess.DEVNULL, timeout=1210)
                except (OSError, subprocess.SubprocessError, HTTPException):
                    return

        with ThreadingTCPServer(("127.0.0.1", 0), Tunnel) as server:
            worker = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
            worker.start()
            try:
                yield {"proxy": f"http://127.0.0.1:{server.server_address[1]}", "trust_env": False}
            finally:
                server.shutdown()
                worker.join()


def resolve(endpoint: str) -> Route:
    try:
        url = httpx.URL(endpoint)
        if _loopback(url.host):
            return Route()
        windows = "REPROAGENT_MODEL_WSL" in os.environ
        if windows:
            helper = str(Path(os.environ["REPROAGENT_WINDOWS_VAULT_PYTHON"]).with_name("ModelProxy.exe"))
            target = _authority(url)
            result = subprocess.run([helper, "--resolve"], input=f"{url.scheme}://{target}/\n".encode(),
                                    check=True, capture_output=True, timeout=8)
            value = result.stdout.strip().decode("ascii")
            if value == "DIRECT":
                return Route()
        elif "REPROAGENT_MODEL_PROXY" in os.environ:
            value = (os.getenv("REPROAGENT_MODEL_HTTP_PROXY", "") if url.scheme == "http"
                     else os.environ["REPROAGENT_MODEL_PROXY"])
            bypass = os.getenv("REPROAGENT_MODEL_NO_PROXY", "")
            if not value or proxy_bypass_environment(_authority(url), {"no": bypass}):
                return Route()
            if "://" not in value:
                value = "http://" + value
        else:
            return Route(trust_env=True)  # Unpackaged development processes.
        proxy = httpx.URL(value)
        if proxy.scheme not in ("http", "https") or not proxy.host:
            raise ValueError()
        if windows and _loopback(proxy.host) and not _mirrored(proxy):
            return Route(value, (helper, target), http_endpoint=url if url.scheme == "http" else None)
        return Route(value)
    except (ValueError, KeyError, OSError, subprocess.SubprocessError, httpx.InvalidURL):
        raise OSError("Model proxy unavailable") from None
