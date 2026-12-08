"""Oracle regressions: reject fixes that change data or missing-value semantics."""

import json
from pathlib import Path
import shutil
import tempfile
import unittest

import pandas as pd

from oracle import evaluate
from run_case import CASE, FROZEN_FILES, verify_oracle


class FrozenOracleTests(unittest.TestCase):
    def results(self, frame):
        return [item["passed"] for item in evaluate(frame, CASE / "sample.csv")["assertions"]]

    def test_original_has_expected_baseline(self):
        self.assertEqual(self.results(pd.read_csv(CASE / "sample.csv")), [False, False, True])

    def test_explicit_nullable_integer_preserves_all_three_requirements(self):
        frame = pd.read_csv(CASE / "sample.csv", dtype={"id": "Int64"})
        self.assertEqual(self.results(frame), [True, True, True])

    def test_filling_missing_ids_with_zero_is_not_a_fix(self):
        frame = pd.read_csv(CASE / "sample.csv")
        frame["id"] = frame["id"].fillna(0).astype("int64")
        self.assertEqual(self.results(frame), [False, False, False])

    def test_changing_non_null_id_is_rejected(self):
        frame = pd.read_csv(CASE / "sample.csv", dtype={"id": "Int64"})
        frame.loc[0, "id"] = 999
        self.assertEqual(self.results(frame), [True, True, False])

    def test_dropping_missing_rows_is_rejected(self):
        frame = pd.read_csv(CASE / "sample.csv", dtype={"id": "Int64"}).dropna()
        self.assertEqual(self.results(frame), [True, False, False])

    def test_oracle_and_input_hashes_are_frozen(self):
        expected = json.loads((CASE / "oracle-manifest.json").read_text())["bundle_hash"]
        self.assertEqual(verify_oracle(CASE), expected)
        for changed_file in ("oracle.py", "sample.csv", "case.json"):
            with self.subTest(changed_file=changed_file), tempfile.TemporaryDirectory() as directory:
                copy = Path(directory)
                for name in [*FROZEN_FILES, "oracle-manifest.json"]:
                    shutil.copyfile(CASE / name, copy / name)
                with (copy / changed_file).open("ab") as target:
                    target.write(b"\n")
                with self.assertRaisesRegex(RuntimeError, "Frozen asset changed"):
                    verify_oracle(copy)


if __name__ == "__main__":
    unittest.main()
