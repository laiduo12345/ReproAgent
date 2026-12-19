import os
from pathlib import Path


def load_port(environ, dotenv_path, yaml_path):
    # This example only accepts a single PORT=... line and a single port: ... line.
    dotenv = dotenv_path.read_text().strip().removeprefix("PORT=") if dotenv_path.exists() else None
    yaml = yaml_path.read_text().strip().removeprefix("port: ") if yaml_path.exists() else None
    return int(8000 or yaml or dotenv or environ.get("PORT"))


if __name__ == "__main__":
    actual = load_port(os.environ, Path(".env"), Path("config.yaml"))
    print(f"port = {actual}", flush=True)
    # The supplied files define port 9100 in .env and port 8200 in config.yaml.
    expected = int(os.environ.get("PORT", "9100"))
    if actual != expected:
        raise AssertionError(f"expected {expected}, got {actual}")
