"""Resolve the retry count for a single synchronization job."""

from configparser import ConfigParser
from pathlib import Path


def retries(path, override=None):
    config = ConfigParser()
    config.read(path, encoding="utf-8")
    return config.getint("sync", "retries", fallback=override or 3)


if __name__ == "__main__":
    value = retries(Path("settings.ini"), 0)
    print(f"retries={value}")
    if value != 0:
        raise ValueError("Explicit zero retries was ignored")
