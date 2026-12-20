"""A packaged host only substitutes its pinned, verified official Python image."""
import os
import re

PYTHON_TAG = "python:3.12-slim-bookworm"


def bundled_id(tag: str) -> str | None:
    digest = os.getenv("REPROAGENT_BUNDLED_PYTHON")
    if digest and tag == PYTHON_TAG:
        if not re.fullmatch("sha256:[0-9a-f]{64}", digest):
            raise ValueError("Invalid packaged Python image ID")
        return digest
    return None
