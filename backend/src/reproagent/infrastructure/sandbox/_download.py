"""Isolated pip resolver. The only external channel is a small, synchronous pipe protocol."""

from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
from threading import Thread


class Index(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        print(json.dumps(self.path), flush=True)
        source = sys.stdin.buffer
        size = int(source.readline())
        if not size:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html" if self.path.startswith("/simple/") else "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.end_headers()
        while size:
            data = source.read(min(size, 65536))
            if not data:
                raise EOFError()
            self.wfile.write(data)
            size -= len(data)


if sys.argv[1:] == ["--experiment"]:
    with HTTPServer(("127.0.0.1", 18123), Index) as server:
        print('"ready"', flush=True)
        server.serve_forever()
    sys.exit(0)


with HTTPServer(("127.0.0.1", 0), Index) as server:
    Thread(target=server.serve_forever, daemon=True).start()
    result = subprocess.run(
        [sys.executable, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
         "download", "--dest", "/wheels", "--only-binary=:all:", "--no-cache-dir",
         "--index-url", f"http://127.0.0.1:{server.server_port}/simple/", "--retries=0", "--timeout=30",
         *sys.argv[1:]],
        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "PIP_CONFIG_FILE": "/dev/null", "HOME": "/tmp"},
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, timeout=150,
    )
    server.shutdown()
    if result.returncode:
        sys.exit(result.returncode)
    print(json.dumps({p.name: sha256(p.read_bytes()).hexdigest() for p in Path("/wheels").iterdir()}), flush=True)
