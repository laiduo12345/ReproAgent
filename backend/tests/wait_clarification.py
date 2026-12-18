"""Wait for the persisted task state, not a fixed model latency."""
from time import monotonic, sleep


def settled(client, path, timeout=10):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        task = client.get(path)
        assert task.status_code == 200, task.text
        if not task.json()["clarification_id"]:
            return task.json()
        sleep(0.01)
    raise AssertionError(f"Clarification still active on {path}")
