#!/usr/bin/env python3
"""Tests the YOLO11n TensorRT engine on a sample image (bus.jpg).

Demonstrates that accelerated detection actually works, with labels and
confidences, independent of whatever's in front of the CSI camera.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mira.config import load_config
from mira.vision import Detector
import cv2
import urllib.request

SAMPLE = ROOT / "data" / "bus.jpg"


def main():
    if not SAMPLE.exists():
        SAMPLE.parent.mkdir(exist_ok=True)
        url = "https://raw.githubusercontent.com/ultralytics/ultralytics/main/ultralytics/assets/bus.jpg"
        try:
            urllib.request.urlretrieve(url, SAMPLE)
        except Exception as e:
            print(f"couldn't download sample image: {e}")
            return 1
    cfg = load_config()
    det = Detector(cfg.perception)
    print("backend:", det.backend, "| available:", det.available)
    frame = cv2.imread(str(SAMPLE))
    dets = det.detect(frame)
    print("DETECTIONS:", dets)
    return 0


if __name__ == "__main__":
    sys.exit(main())
