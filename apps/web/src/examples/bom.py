import csv
import json
from pathlib import Path


def load_rows(path):
    with path.open(encoding="utf-8", newline="") as source:
        return [[int(row["id"]), row["city"]] for row in csv.DictReader(source)]


if __name__ == "__main__":
    print(json.dumps(load_rows(Path("orders.csv")), ensure_ascii=False))
