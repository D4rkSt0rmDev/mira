"""Perception: camera/vision worker + novelty events (blueprint §4).

Wraps Camera + Detector. Provides:
  - detect_now()     : synchronous on-demand detection (detect_objects tool).
  - capture_frame()  : latest frame (for a one-off VLM call).
  - run()            : async loop that periodically detects and pushes Events to
                       a queue; flags novelty (an object not seen before) to
                       excite the homeostatic state's curiosity.
"""
from __future__ import annotations

import asyncio
import threading
import time

from .state import Event
from .vision import Camera, Detector


class Perception:
    def __init__(self, cfg):
        self.cfg = cfg
        self.enabled = cfg.get("camera_enabled", True)
        self.period = cfg.get("detect_period_seconds", 4.0)
        self.camera = Camera(cfg) if self.enabled else None
        self.detector = Detector(cfg) if self.enabled else None
        self._seen_labels: set[str] = set()
        self._last_frame = None
        self._lock = threading.Lock()   # serializes access to camera/detector

    @property
    def vision_available(self) -> bool:
        return bool(self.camera and self.camera.available and
                    self.detector and self.detector.available)

    def capture_frame(self):
        if self.camera and self.camera.available:
            self._last_frame = self.camera.read()
            return self._last_frame
        return None

    def detect_now(self) -> list[dict] | None:
        with self._lock:
            frame = self.capture_frame()
            if frame is None:
                return None
            if not (self.detector and self.detector.available):
                return None
            return self.detector.detect(frame)

    async def run(self, queue: "asyncio.Queue[Event]") -> None:
        if not self.vision_available:
            print("[PERCEPTION] vision inactive; camera worker won't start",
                  flush=True)
            return
        print("[PERCEPTION] camera worker active", flush=True)
        # Adaptive cadence: a static scene doesn't need YOLO every few seconds.
        # The period stretches up to 3x base while nothing changes and snaps
        # back to base the moment the label set changes or a person shows up
        # (presence drives conversation responsiveness).
        period = self.period
        prev_labels: set[str] = set()
        while True:
            try:
                dets = await asyncio.to_thread(self.detect_now)
                labels = {d["label"] for d in dets} if dets else set()
                if dets:
                    novel = labels - self._seen_labels
                    self._seen_labels |= labels
                    desc = ", ".join(f"{d['label']}({d['conf']:.2f})"
                                     for d in dets[:5])
                    evt = Event(
                        kind="observation",
                        text=f"Veo: {desc}",
                        source="camera",
                        is_novel=bool(novel),
                        salience=0.55 if novel else 0.3,
                    )
                    await queue.put(evt)
                if labels != prev_labels or "person" in labels:
                    period = self.period
                else:
                    period = min(period * 1.25, self.period * 3)
                prev_labels = labels
            except Exception as e:
                print(f"[PERCEPTION] error: {e}", flush=True)
            await asyncio.sleep(period)

    def release(self):
        if self.camera:
            self.camera.release()
