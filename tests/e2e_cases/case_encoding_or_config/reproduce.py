"""Load the local sales export without altering the city names or totals."""

import csv
import json
from pathlib import Path


def read_sales(path):
    with path.open(encoding="utf-8", newline="") as source:
        return [(row["city"], int(row["amount"])) for row in csv.DictReader(source)]


if __name__ == "__main__":
    print(json.dumps(read_sales(Path("cities.csv")), ensure_ascii=False))
