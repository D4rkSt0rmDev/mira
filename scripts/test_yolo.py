#!/usr/bin/env python3
"""Prueba del engine YOLO11n TensorRT sobre una imagen de muestra (bus.jpg).

Demuestra que la detección acelerada funciona de verdad, con etiquetas y
confianzas, independientemente de lo que haya frente a la cámara CSI.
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
            print(f"no pude descargar imagen de muestra: {e}")
            return 1
    cfg = load_config()
    det = Detector(cfg.perception)
    print("backend:", det.backend, "| disponible:", det.available)
    frame = cv2.imread(str(SAMPLE))
    dets = det.detect(frame)
    print("DETECCIONES:", dets)
    return 0


if __name__ == "__main__":
    sys.exit(main())
