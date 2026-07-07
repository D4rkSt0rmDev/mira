"""Visión: captura de cámara (CSI/USB) + detección YOLO acelerada (blueprint §4.1).

Backends de detección, por orden de preferencia:
  1. Motor TensorRT de Ultralytics (.engine)  -> máximo rendimiento en Jetson.
  2. Modelo Ultralytics .pt (torch/CUDA)        -> fallback si no hay engine.
  3. Deshabilitado                              -> el agente sigue funcionando "a ciegas".

La cámara se abre con GStreamer (CSI/argus) o V4L2 (USB); si no hay cámara, todo
degrada con elegancia y `detect()` devuelve None.
"""
from __future__ import annotations

import time
from pathlib import Path

import numpy as np

try:
    import cv2
except Exception:
    cv2 = None


class Camera:
    def __init__(self, cfg):
        self.cfg = cfg
        self.rotation = cfg.get("camera_rotation", 0)
        self.source = cfg.get("camera_source", "auto")
        self._cap = None
        self._kind = None
        self._open()

    def _gst_csi(self, w=1280, h=720, fps=30) -> str:
        return (f"nvarguscamerasrc ! video/x-raw(memory:NVMM),width={w},height={h},"
                f"framerate={fps}/1 ! nvvidconv flip-method=0 ! "
                f"video/x-raw,format=BGRx ! videoconvert ! video/x-raw,format=BGR ! "
                f"appsink drop=1 max-buffers=1")

    def _open(self) -> None:
        if cv2 is None:
            print("[VISION] OpenCV no disponible; cámara off", flush=True)
            return
        tried = []
        # 1) CSI (argus) por GStreamer
        if self.source in ("auto", "csi"):
            try:
                cap = cv2.VideoCapture(self._gst_csi(), cv2.CAP_GSTREAMER)
                if cap.isOpened():
                    ok, _ = cap.read()
                    if ok:
                        self._cap, self._kind = cap, "csi"
                        print("[VISION] cámara CSI (nvargus) abierta", flush=True)
                        return
                cap.release()
            except Exception as e:
                tried.append(f"csi:{e}")
        # 2) USB / V4L2
        if self.source in ("auto", "usb"):
            for idx in range(0, 4):
                try:
                    cap = cv2.VideoCapture(idx, cv2.CAP_V4L2)
                    if cap.isOpened():
                        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
                        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
                        ok, _ = cap.read()
                        if ok:
                            self._cap, self._kind = cap, f"usb{idx}"
                            print(f"[VISION] cámara USB /dev/video{idx} abierta",
                                  flush=True)
                            return
                    cap.release()
                except Exception as e:
                    tried.append(f"usb{idx}:{e}")
        print(f"[VISION] sin cámara (intentos: {tried or 'ninguno'})", flush=True)

    @property
    def available(self) -> bool:
        return self._cap is not None

    def read(self) -> np.ndarray | None:
        if self._cap is None:
            return None
        ok, frame = self._cap.read()
        if not ok or frame is None:
            return None
        if self.rotation:
            k = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180,
                 270: cv2.ROTATE_90_COUNTERCLOCKWISE}.get(self.rotation)
            if k is not None:
                frame = cv2.rotate(frame, k)
        return frame

    def release(self) -> None:
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None


class Detector:
    """YOLO con backend TensorRT/torch vía Ultralytics; degrada a no-op."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.model = None
        self.backend = "none"
        self.conf = cfg.get("yolo_conf", 0.35)
        self.imgsz = cfg.get("yolo_imgsz", 480)
        self._load()

    def _load(self) -> None:
        from .config import resolve
        engine = resolve(cfg_get(self.cfg, "yolo_engine", "models/yolo11n.engine"))
        pt = resolve(cfg_get(self.cfg, "yolo_model", "yolo11n.pt"))
        try:
            from ultralytics import YOLO
        except Exception:
            print("[VISION] ultralytics no instalado; detección off", flush=True)
            return
        try:
            if Path(engine).exists():
                self.model = YOLO(str(engine))
                self.backend = "tensorrt"
                print(f"[VISION] YOLO TensorRT engine cargado: {engine.name}",
                      flush=True)
            else:
                # Sin engine -> .pt por torch/CUDA. Si la ruta no existe, usa el
                # nombre base para que Ultralytics lo descargue automáticamente.
                weights = str(pt) if Path(pt).exists() else Path(str(pt)).name
                self.model = YOLO(weights)
                self.backend = "torch"
                print(f"[VISION] YOLO torch cargado: {weights}", flush=True)
        except Exception as e:
            print(f"[VISION] no se pudo cargar YOLO: {e}", flush=True)
            self.model = None

    @property
    def available(self) -> bool:
        return self.model is not None

    def detect(self, frame: np.ndarray) -> list[dict] | None:
        if self.model is None or frame is None:
            return None
        try:
            res = self.model(frame, imgsz=self.imgsz, conf=self.conf, verbose=False)
        except Exception as e:
            print(f"[VISION] inferencia falló: {e}", flush=True)
            return None
        out: list[dict] = []
        for r in res:
            names = r.names
            for b in r.boxes:
                cls = int(b.cls[0])
                out.append({"label": names.get(cls, str(cls)),
                            "conf": float(b.conf[0])})
        # Colapsa duplicados por etiqueta, quedándose con la confianza máxima.
        agg: dict[str, float] = {}
        for d in out:
            agg[d["label"]] = max(agg.get(d["label"], 0.0), d["conf"])
        return [{"label": k, "conf": v} for k, v in
                sorted(agg.items(), key=lambda kv: kv[1], reverse=True)]


def cfg_get(cfg, key, default):
    try:
        return cfg.get(key, default)
    except Exception:
        return default
