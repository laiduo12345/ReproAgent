"""Frozen three-assertion oracle matching Assignment 2 UI-02/03/05."""

import argparse
import csv
import importlib.util
import json
from pathlib import Path

import pandas as pd


ORACLE_ID = "case_pandas_csv_dtype/oracle-v1"


def evaluate(frame: pd.DataFrame, csv_path: Path) -> dict:
    # Read expected values without pandas inference or candidate implementation code.
    with csv_path.open(encoding="utf-8", newline="") as source:
        rows = list(csv.DictReader(source))
    expected_missing = [index for index, row in enumerate(rows) if row["id"] == ""]
    expected_integers = [int(row["id"]) for row in rows if row["id"] != ""]
    ids = frame["id"]
    actual_missing = [index for index, value in enumerate(ids) if pd.isna(value)]
    actual_integers = [value for value in ids if not pd.isna(value)]
    checks = [
        {
            "id": "id_dtype", "name": "id 列类型为 Int64",
            "passed": ids.dtype == pd.Int64Dtype(),
            "expected": "Int64", "actual": str(ids.dtype),
        },
        {
            "id": "missing_values", "name": "缺失值保留为 <NA>",
            "passed": (
                len(frame) == len(rows) and actual_missing == expected_missing
                and all(ids.iloc[index] is pd.NA for index in expected_missing)
            ),
            "expected": {"positions": expected_missing, "sentinel": "<NA>"},
            "actual": {
                "positions": actual_missing,
                "sentinels": [repr(ids.iloc[index]) for index in actual_missing],
            },
        },
        {
            "id": "non_null_integers", "name": "非空整数值保持一致",
            "passed": (
                len(frame) == len(rows) and actual_integers == expected_integers
                and list(frame.columns) == ["id", "name"]
                and frame["name"].tolist() == [row["name"] for row in rows]
            ),
            "expected": expected_integers,
            "actual": [value.item() if hasattr(value, "item") else value for value in actual_integers],
        },
    ]
    for check in checks:
        check["passed"] = bool(check["passed"])
    return {
        "oracle_id": ORACLE_ID, "assertions": checks,
        "passed": sum(check["passed"] for check in checks), "total": len(checks),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--csv", type=Path, required=True)
    arguments = parser.parse_args()
    spec = importlib.util.spec_from_file_location("candidate", arguments.candidate.resolve())
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result = evaluate(module.load_csv(arguments.csv.resolve()), arguments.csv)
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    return 0 if result["passed"] == result["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
