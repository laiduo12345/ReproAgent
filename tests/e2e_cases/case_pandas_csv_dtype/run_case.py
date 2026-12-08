"""Replay the original failure, apply the reference patch to a copy, and verify it."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid

import numpy as np
import pandas as pd


CASE = Path(__file__).resolve().parent
OUTPUT_ROOT = CASE.parents[2] / "var" / "golden-pandas-case"
FROZEN_FILES = ["case.json", "oracle.py", "sample.csv"]


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def verify_oracle(directory: Path) -> str:
    manifest = json.loads((directory / "oracle-manifest.json").read_text(encoding="utf-8"))
    require([item["path"] for item in manifest["files"]] == FROZEN_FILES, "Unexpected Oracle file list.")
    bundle = json.dumps(manifest["files"], sort_keys=True, separators=(",", ":")).encode("utf-8")
    require(hashlib.sha256(bundle).hexdigest() == manifest["bundle_hash"], "Oracle manifest hash mismatch.")
    for item in manifest["files"]:
        digest = hashlib.sha256((directory / item["path"]).read_bytes()).hexdigest()
        require(digest == item["sha256"], f"Frozen asset changed: {item['path']}")
    return manifest["bundle_hash"]


def run_case() -> Path:
    output = OUTPUT_ROOT / uuid.uuid4().hex
    output.mkdir(parents=True, exist_ok=False)
    report = {"case_id": CASE.name, "status": "failed", "baseline_runs": []}

    def command(name: str, arguments: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(arguments, cwd=cwd, capture_output=True, text=True, timeout=30)
        (output / f"{name}.log").write_text(result.stdout + result.stderr, encoding="utf-8")
        return result

    try:
        bundle_hash = verify_oracle(CASE)
        config = json.loads((CASE / "case.json").read_text(encoding="utf-8"))
        environment = config["environment"]
        require(
            list(sys.version_info[:2]) == environment["python_minor"],
            "This fixture requires Python 3.11.",
        )
        require(pd.__version__ == environment["pandas"], "This fixture requires pandas 2.2.3.")
        require(np.__version__ == environment["numpy"], "This fixture requires NumPy 1.26.4.")
        git = shutil.which("git")
        require(git is not None, "Git is required to apply and validate the reference patch.")
        report["environment"] = {
            "python": sys.version.split()[0], "pandas": pd.__version__, "numpy": np.__version__,
        }
        report["bundle_hash"] = bundle_hash
        original_hash = hashlib.sha256((CASE / config["entrypoint"]).read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory(prefix="reproagent-pandas-case-") as temporary:
            root = Path(temporary)
            workspace, frozen = root / "workspace", root / "oracle"
            workspace.mkdir()
            frozen.mkdir()
            for name in [config["entrypoint"], config["input"]]:
                shutil.copyfile(CASE / name, workspace / name)
            for name in [*FROZEN_FILES, "oracle-manifest.json"]:
                shutil.copyfile(CASE / name, frozen / name)
            require(verify_oracle(frozen) == bundle_hash, "Oracle copy differs from frozen source.")
            python = [sys.executable, "-I", "-B"]
            trigger = [*python, config["entrypoint"]]
            oracle = [
                *python, str(frozen / config["oracle"]["script"]),
                "--candidate", str(workspace / config["entrypoint"]),
                "--csv", str(frozen / config["input"]),
            ]

            # An unrelated setup error must never count as a reproduced business failure.
            for repetition in range(1, 4):
                result = command(f"baseline-{repetition}", trigger, workspace)
                require(
                    result.returncode == config["baseline"]["expected_exit_code"]
                    and config["baseline"]["expected_stdout"] in result.stdout
                    and config["baseline"]["expected_error"] in result.stderr,
                    f"Original failure was not reproduced on run {repetition}; see baseline log.",
                )
                report["baseline_runs"].append({"run": repetition, "returncode": result.returncode})
            result = command("baseline-oracle", oracle, frozen)
            baseline = json.loads(result.stdout)
            require(result.returncode == 1, "Original candidate unexpectedly passed the Oracle.")
            require(
                [item["passed"] for item in baseline["assertions"]] == config["baseline"]["assertion_results"],
                "Original candidate does not match the expected three-assertion baseline.",
            )
            (output / "baseline-oracle.json").write_text(result.stdout, encoding="utf-8")

            patch_path = CASE / config["reference_fix"]["patch"]
            stat = command("patch-scope", [git, "apply", "--numstat", str(patch_path)], workspace)
            changed_files = [line.split("\t")[2] for line in stat.stdout.splitlines()]
            require(
                stat.returncode == 0 and changed_files == config["reference_fix"]["allowed_files"],
                "Patch exceeds its approved file scope.",
            )
            check = command("patch-check", [git, "apply", "--check", str(patch_path)], workspace)
            require(check.returncode == 0, "Reference patch cannot be applied to the original candidate.")
            applied = command("patch-apply", [git, "apply", str(patch_path)], workspace)
            require(applied.returncode == 0, "Reference patch application failed.")
            result = command("repaired", trigger, workspace)
            require(
                result.returncode == config["reference_fix"]["expected_exit_code"]
                and config["reference_fix"]["expected_stdout"] in result.stdout,
                "Patched trigger did not meet the expected behavior.",
            )
            result = command("verification", oracle, frozen)
            verification = json.loads(result.stdout)
            require(
                result.returncode == 0 and verification["total"] == verification["passed"] == 3
                and [item["id"] for item in verification["assertions"]] == config["oracle"]["assertion_ids"]
                and [item["passed"] for item in verification["assertions"]] == config["reference_fix"]["assertion_results"],
                "Reference fix did not pass all three frozen assertions.",
            )
            require(verify_oracle(frozen) == bundle_hash, "Frozen Oracle was changed during replay.")
            require(
                (workspace / config["input"]).read_bytes() == (frozen / config["input"]).read_bytes(),
                "Reference fix changed the input data.",
            )
            (output / "verification.json").write_text(result.stdout, encoding="utf-8")
            shutil.copyfile(patch_path, output / "changes.patch")
            report["baseline_assertions"] = baseline["assertions"]
            report["verified_assertions"] = verification["assertions"]
        require(verify_oracle(CASE) == bundle_hash, "Source Oracle changed during replay.")
        require(
            hashlib.sha256((CASE / config["entrypoint"]).read_bytes()).hexdigest() == original_hash,
            "Original fixture was modified.",
        )
        report["status"] = "passed"
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        (output / "result.json").write_text(
            json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8",
        )
    return output


if __name__ == "__main__":
    print(f"PASS: original failure reproduced 3 times; frozen Oracle passed 3/3. Evidence: {run_case()}")
