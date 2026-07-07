"""Cara reactiva opcional (BMO-style) — reutiliza los assets de be-more-agent.

Totalmente opcional y aislado: si no hay display o falta tkinter/PIL, `FaceDisplay`
queda inactivo y el agente sigue en modo headless sin errores. Se activa con
`ui.faces_enabled = true` en config.json.

Corre en su propio hilo con un bucle Tk; el agente solo llama a `set_state()`.
"""
from __future__ import annotations

import os
import random
import threading
from pathlib import Path

from .config import resolve

STATES = ["idle", "listening", "thinking", "speaking", "error", "capturing", "warmup"]


class FaceDisplay:
    def __init__(self, cfg):
        self.enabled = cfg.get("faces_enabled", False)
        self.faces_dir = resolve(cfg.get("faces_dir", "assets/faces"))
        self._state = "warmup"
        self._frames: dict[str, list] = {}
        self._idx = 0
        self._root = None
        self._label = None
        self._ok = False
        if self.enabled:
            self._start()

    def _start(self) -> None:
        if not os.environ.get("DISPLAY"):
            print("[UI] sin DISPLAY; caras deshabilitadas", flush=True)
            return
        try:
            import tkinter  # noqa
            from PIL import Image  # noqa
        except Exception as e:
            print(f"[UI] tkinter/PIL no disponibles: {e}", flush=True)
            return
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        import tkinter as tk
        from PIL import Image, ImageTk
        self._root = tk.Tk()
        self._root.title("Mira")
        try:
            self._root.attributes("-fullscreen", True)
        except Exception:
            pass
        self._label = tk.Label(self._root, bg="black")
        self._label.pack(fill="both", expand=True)
        W, H = 800, 480
        for st in STATES:
            folder = self.faces_dir / st
            self._frames[st] = []
            if folder.exists():
                for f in sorted(p for p in folder.iterdir()
                                if p.suffix.lower() == ".png"):
                    try:
                        img = Image.open(f).resize((W, H))
                        self._frames[st].append(ImageTk.PhotoImage(img))
                    except Exception:
                        pass
        self._ok = True
        self._animate()
        self._root.mainloop()

    def _animate(self) -> None:
        if not self._root:
            return
        frames = self._frames.get(self._state) or self._frames.get("idle") or []
        if frames:
            self._idx = (self._idx + 1) % len(frames)
            self._label.config(image=frames[self._idx])
        speed = 60 if self._state == "speaking" else 400
        self._root.after(speed, self._animate)

    def set_state(self, state: str) -> None:
        if state in STATES:
            self._state = state
