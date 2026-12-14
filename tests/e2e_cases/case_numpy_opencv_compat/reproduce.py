"""Load the pinned native wheels and convert a small BGR image to grayscale."""

from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import sys


# Each distribution has a separate, read-only pip --target directory in the test image.
# New interpreters select only the dependencies in this workspace's requirements.txt.
for pin in Path("requirements.txt").read_text(encoding="ascii").splitlines():
    if not re.fullmatch(r"(numpy|opencv-python-headless)==[0-9.]+", pin):
        raise ValueError(f"Expected an exact package pin, got {pin!r}")
    sys.path.insert(0, str(Path("/opt/packages") / pin))

os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np

print(f"NumPy {np.__version__}, OpenCV {version('opencv-python-headless')}", flush=True)
import cv2

image = np.array([[[0, 0, 0], [255, 0, 0]], [[0, 255, 0], [0, 0, 255]]], dtype=np.uint8)
gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
print(json.dumps(gray.tolist()))
