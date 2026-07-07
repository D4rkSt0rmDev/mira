"""Vision: camera capture (CSI/USB) + accelerated YOLO detection (blueprint §4.1).

Detection backends, in order of preference:
  1. Ultralytics TensorRT engine (.engine)  -> max performance on Jetson.
  2. Ultralytics .pt model (torch/CUDA)     -> fallback if there's no engine.
  3. Disabled                               -> the agent keeps running "blind".

The camera is opened with GStreamer (CSI/argus) or V4L2 (USB); with no camera,
everything degrades gracefully and `detect()` returns None.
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
            print("[VISION] OpenCV not available; camera off", flush=True)
            return
        tried = []
        # 1) CSI (argus) via GStreamer
        if self.source in ("auto", "csi"):
            try:
                cap = cv2.VideoCapture(self._gst_csi(), cv2.CAP_GSTREAMER)
                if cap.isOpened():
                    ok, _ = cap.read()
                    if ok:
                        self._cap, self._kind = cap, "csi"
                        print("[VISION] CSI camera (nvargus) opened", flush=True)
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
                            print(f"[VISION] USB camera /dev/video{idx} opened",
                                  flush=True)
                            return
                    cap.release()
                except Exception as e:
                    tried.append(f"usb{idx}:{e}")
        print(f"[VISION] no camera (attempts: {tried or 'none'})", flush=True)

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
    """YOLO with a TensorRT/torch backend via Ultralytics; degrades to a no-op."""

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
            print("[VISION] ultralytics not installed; detection off", flush=True)
            return
        try:
            if Path(engine).exists():
                self.model = YOLO(str(engine))
                self.backend = "tensorrt"
                print(f"[VISION] YOLO TensorRT engine loaded: {engine.name}",
                      flush=True)
            else:
                # No engine -> .pt via torch/CUDA. If the path doesn't exist, use
                # the base name so Ultralytics downloads it automatically.
                weights = str(pt) if Path(pt).exists() else Path(str(pt)).name
                self.model = YOLO(weights)
                self.backend = "torch"
                print(f"[VISION] YOLO torch loaded: {weights}", flush=True)
        except Exception as e:
            print(f"[VISION] could not load YOLO: {e}", flush=True)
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
            print(f"[VISION] inference failed: {e}", flush=True)
            return None
        out: list[dict] = []
        for r in res:
            names = r.names
            for b in r.boxes:
                cls = int(b.cls[0])
                out.append({"label": names.get(cls, str(cls)),
                            "conf": float(b.conf[0])})
        # Collapses duplicates by label, keeping the maximum confidence.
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
