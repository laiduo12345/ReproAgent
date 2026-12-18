"""Read an order through the pinned schema dependency."""

import json
from pathlib import Path

from marshmallow import Schema, fields


class Order(Schema):
    quantity = fields.Integer(required=True)


def quantity(payload):
    return Order().load(payload).data["quantity"]


if __name__ == "__main__":
    print(quantity(json.loads(Path("order.json").read_text(encoding="utf-8"))))
