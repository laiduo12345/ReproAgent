"""Original CSV loader and the user's nullable-integer business requirement."""

from pathlib import Path

import pandas as pd


def load_csv(path: Path) -> pd.DataFrame:
    return pd.read_csv(path)


def main() -> None:
    frame = load_csv(Path(__file__).with_name("sample.csv"))
    actual_dtype = str(frame["id"].dtype)
    print(f"id.dtype = {actual_dtype}", flush=True)
    print(frame["id"].to_string(index=False), flush=True)
    if actual_dtype != "Int64":
        raise AssertionError(f"Expected id.dtype == Int64, got {actual_dtype}")


if __name__ == "__main__":
    main()
