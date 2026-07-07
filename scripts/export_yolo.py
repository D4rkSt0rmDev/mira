#!/usr/bin/env python3
"""Exports YOLO to an on-device TensorRT FP16 engine (blueprint §4.1).

Downloads yolo11n.pt (stable and widely supported on Jetson) and generates
models/yolo11n.engine. Must run ON the Jetson (the engine isn't portable).
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "models"
MODELS.mkdir(exist_ok=True)


def main():
    try:
        from ultralytics import YOLO
    except Exception as e:
        print(f"ultralytics not available: {e}")
        return 1
    pt = MODELS / "yolo11n.pt"
    model = YOLO("yolo11n.pt")  # downloads if missing
    try:
        # Builds the TensorRT engine (half=FP16). imgsz reduced for the edge.
        model.export(format="engine", half=True, device=0, imgsz=480)
        # Ultralytics drops the .engine next to the .pt; move it to models/.
        for f in Path.cwd().glob("yolo11n.engine"):
            f.replace(MODELS / "yolo11n.engine")
        for f in Path.cwd().glob("yolo11n.pt"):
            if not pt.exists():
                f.replace(pt)
        print(f"TensorRT engine at {MODELS/'yolo11n.engine'}")
        return 0
    except Exception as e:
        print(f"Export failed: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
