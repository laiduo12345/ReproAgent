"""Verify the actual native import and BGR conversion with the workspace pins."""

import json
from pathlib import Path
import subprocess
import sys


root = Path(__file__).resolve().parent
case = json.loads((root / "case.json").read_text(encoding="utf-8"))
# Run the immutable workload. Only the workspace's requirements.txt may vary.
result = subprocess.run(
    [sys.executable, "-I", "-B", str(root / "reproduce.py")], capture_output=True, text=True, timeout=20,
)
lines = result.stdout.splitlines()
versions = lines[0] if lines else "unavailable"
checks = []


def check(name, passed, expected, observed):
    checks.append({"id": name, "passed": passed, "expected": expected, "observed": observed})


if sys.argv[1] == "baseline":
    original = case["baseline"]
    check(
        "numpy_abi_error",
        result.returncode == original["expected_exit_code"] and versions == original["expected_stdout"]
        and original["expected_error"] in result.stderr and "_ARRAY_API not found" in result.stderr,
        original["expected_error"], result.stderr.strip().splitlines()[-1] if result.stderr.strip() else versions,
    )
elif sys.argv[1] == "fix":
    pinned = "OpenCV " + case["environment"]["opencv-python-headless"]
    check("cv2_import", result.returncode == 0, "exit 0", f"exit {result.returncode}, {versions}")
    check("keep_opencv", versions.endswith(", " + pinned), pinned, versions)
    pixels = lines[1] if len(lines) == 2 else "unavailable"
    check("grayscale_pixels", pixels == "[[0, 29], [150, 76]]", "[[0, 29], [150, 76]]", pixels)
else:
    raise SystemExit(2)

print(json.dumps({"assertions": checks}))
raise SystemExit(0 if all(item["passed"] for item in checks) else 1)
