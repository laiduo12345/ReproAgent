"""Windows workbench fallback. Binary stdin/stdout carry only a local connection."""
from pathlib import Path
import select
import socket
import sys

from .state import occupied, read


def forward(home, port):
    state = read(home / "active.json")
    if not state or state["port"] != port or not occupied(home / "service.lock"):
        return
    with socket.create_connection(("127.0.0.1", port), timeout=5) as peer:
        peer.settimeout(None)
        source = sys.stdin.buffer
        while True:
            ready, _, _ = select.select([source, peer], [], [])
            if source in ready:
                data = source.read1(65536)
                if not data:
                    return
                peer.sendall(data)
            if peer in ready:
                data = peer.recv(65536)
                if not data:
                    return
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()


if __name__ == "__main__":
    forward(Path(sys.argv[1]), int(sys.argv[2]))
