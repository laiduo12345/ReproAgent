"""Load the pinned native wheels and convert a small BGR image to grayscale."""

from importlib.metadata import version
import json

import numpy as np

print(f"NumPy {np.__version__}, OpenCV {version('opencv-python-headless')}", flush=True)
import cv2

image = np.array([[[0, 0, 0], [255, 0, 0]], [[0, 255, 0], [0, 0, 255]]], dtype=np.uint8)
gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
print(json.dumps(gray.tolist()))
