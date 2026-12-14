"""Offline checks for the two M2 fixture contracts and the encoding oracle."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from verify_golden import CASES, ROOT, frozen_files


class GoldenFixtureTests(unittest.TestCase):
    def setUp(self):
        self.workspace = Path(self.enterContext(TemporaryDirectory()))

    def test_each_frozen_file_is_checked_before_approval(self):
        for name in CASES:
            directory = shutil.copytree(ROOT / name, self.workspace / name)
            _, data = frozen_files(directory)
            for path, original in data.items():
                with self.subTest(case=name, path=path):
                    (directory / path).write_bytes(original + b"\n")
                    with self.assertRaisesRegex(ValueError, "Frozen asset changed"):
                        frozen_files(directory)
                    (directory / path).write_bytes(original)

    def test_each_patch_applies_only_to_declared_files_on_the_original_baseline(self):
        for name in CASES:
            case, data = frozen_files(ROOT / name)
            for key in ("reference_fix", "alternative_fix"):
                if key not in case:
                    continue
                with self.subTest(case=name, patch=key):
                    work = self.workspace / f"{name}-{key}"
                    work.mkdir()
                    for path in (case["entrypoint"], case["input"]):
                        (work / path).write_bytes(data[path])
                    fix = case[key]
                    subprocess.run(["git", "apply", ROOT / name / fix["patch"]], cwd=work, check=True)
                    changed = {p.name for p in work.iterdir() if p.read_bytes() != data.get(p.name)}
                    self.assertEqual(changed, set(fix["allowed_files"]))

    def encoding_checks(self, phase, source):
        directory = ROOT / "case_encoding_or_config"
        shutil.copyfile(directory / "cities.csv", self.workspace / "cities.csv")
        (self.workspace / "reproduce.py").write_text(source, encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-I", "-B", directory / "oracle.py", phase],
            cwd=self.workspace, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        return [item["passed"] for item in json.loads(result.stdout)["assertions"]]

    def test_unrelated_error_does_not_reproduce_encoding_failure(self):
        self.assertEqual(self.encoding_checks("baseline", 'raise RuntimeError("wrong error")'), [False])

    def test_hard_coded_rows_fail_the_second_input(self):
        source = """print('[["北京", 12], ["上海", 7]]')"""
        self.assertEqual(self.encoding_checks("fix", source), [True, False, True])

    def test_lossy_decoding_is_not_a_fix(self):
        source = (ROOT / "case_encoding_or_config" / "reproduce.py").read_text(encoding="utf-8")
        lossy = source.replace('encoding="utf-8"', 'encoding="utf-8", errors="ignore"')
        self.assertEqual(self.encoding_checks("fix", lossy), [False, False, True])
