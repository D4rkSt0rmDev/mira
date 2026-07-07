#!/usr/bin/env python3
"""Exporta YOLO a un engine TensorRT FP16 en el dispositivo (blueprint §4.1).

Descarga yolo11n.pt (estable y ampliamente soportado en Jetson) y genera
models/yolo11n.engine. Ejecutar EN la Jetson (el engine no es portable).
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
        print(f"ultralytics no disponible: {e}")
        return 1
    pt = MODELS / "yolo11n.pt"
    model = YOLO("yolo11n.pt")  # descarga si falta
    try:
        # Genera el engine TensorRT (half=FP16). imgsz reducido para el borde.
        model.export(format="engine", half=True, device=0, imgsz=480)
        # Ultralytics deja el .engine junto al .pt; muévelo a models/.
        for f in Path.cwd().glob("yolo11n.engine"):
            f.replace(MODELS / "yolo11n.engine")
        for f in Path.cwd().glob("yolo11n.pt"):
            if not pt.exists():
                f.replace(pt)
        print(f"Engine TensorRT en {MODELS/'yolo11n.engine'}")
        return 0
    except Exception as e:
        print(f"Export falló: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
