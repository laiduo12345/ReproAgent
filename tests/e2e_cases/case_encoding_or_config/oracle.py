"""Reject lossy decoding, changed source bytes and hard-coded example rows."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


root = Path(__file__).resolve().parent
original = json.loads((root / "case.json").read_text(encoding="utf-8"))["baseline"]
command = [sys.executable, "-I", "-B", str(Path("reproduce.py").resolve())]
checks = []


def check(name, passed, expected, observed):
    checks.append({"id": name, "passed": passed, "expected": expected, "observed": observed})


def matches(result, expected):
    try:
        return result.returncode == 0 and json.loads(result.stdout) == expected
    except ValueError:
        return False


result = subprocess.run(command, capture_output=True, text=True, timeout=10)
if sys.argv[1] == "baseline":
    check(
        "gbk_decode_error",
        result.returncode == original["expected_exit_code"] and original["expected_error"] in result.stderr,
        original["expected_error"], result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "no error",
    )
elif sys.argv[1] == "fix":
    rows = [["北京", 12], ["上海", 7]]
    check("city_names", matches(result, rows), json.dumps(rows, ensure_ascii=False),
          result.stdout.strip() or f"exit {result.returncode}")
    # A second input exercises the same loader with different names, order and amounts.
    with TemporaryDirectory() as directory:
        (Path(directory) / "cities.csv").write_bytes("city,amount\n苏州,0\n北京,34\n".encode("gbk"))
        other = subprocess.run(command, cwd=directory, capture_output=True, text=True, timeout=10)
    extra = [["苏州", 0], ["北京", 34]]
    check("sales_amounts", matches(other, extra), json.dumps(extra, ensure_ascii=False),
          other.stdout.strip() or f"exit {other.returncode}")
    unchanged = Path("cities.csv").read_bytes() == (root / "cities.csv").read_bytes()
    check("input_unchanged", unchanged, "original GBK bytes", "original GBK bytes" if unchanged else "changed")
else:
    raise SystemExit(2)

print(json.dumps({"assertions": checks}, ensure_ascii=False))
raise SystemExit(0 if all(item["passed"] for item in checks) else 1)
