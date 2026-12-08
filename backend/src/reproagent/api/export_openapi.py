"""Export the running application's OpenAPI contract without starting a server."""

import argparse
import json
from pathlib import Path

from .main import app


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("openapi.json"))
    output = parser.parse_args().output
    schema = json.dumps(app.openapi(), ensure_ascii=False, indent=2, sort_keys=True)
    output.write_text(f"{schema}\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
