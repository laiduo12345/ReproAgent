import json
import os
from pathlib import Path

os.environ["OPENBLAS_NUM_THREADS"] = "1"
import pandas as pd


def load_ids(path):
    frame = pd.read_csv(path)
    return frame["id"].astype(int)


if __name__ == "__main__":
    ids = load_ids(Path("sample.csv"))
    print(f"id.dtype = {ids.dtype}")
    print(json.dumps([None if pd.isna(v) else int(v) for v in ids], separators=(",", ":")))
