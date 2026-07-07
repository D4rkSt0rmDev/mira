"""Emisor de eventos hacia el avatar VRM (avatar/server.py, UDP :8890).

Fire-and-forget: si el servidor del avatar no está corriendo, los datagramas
se pierden en el loopback sin coste ni error — Mira no depende del avatar.
Se usa como singleton: `from .avatar_client import avatar`.
"""
from __future__ import annotations

import json
import socket
import time


class AvatarClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 8890):
        self._addr = (host, port)
        try:
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        except Exception:
            self._sock = None
        self._last_emotion = 0.0

    def emit(self, **ev) -> None:
        if self._sock is None:
            return
        try:
            self._sock.sendto(json.dumps(ev).encode(), self._addr)
        except Exception:
            pass

    # -- azúcar para los puntos de enganche --------------------------------
    def status(self, state: str) -> None:
        self.emit(t="status", v=state)

    def mouth(self, level: float) -> None:
        self.emit(t="mouth", v=round(max(0.0, min(1.0, level)), 3))

    def speak(self, phase: str, text: str = "") -> None:
        self.emit(t="speak", v=phase, text=text[:200])

    def emotion(self, valence: float, arousal: float,
                min_interval: float = 2.0) -> None:
        """Valencia/activación del estado interno; con rate-limit propio."""
        now = time.monotonic()
        if now - self._last_emotion < min_interval:
            return
        self._last_emotion = now
        self.emit(t="emotion", valence=round(valence, 3),
                  arousal=round(arousal, 3))

    def gesture(self, name: str) -> None:
        self.emit(t="gesture", v=name)

    def heard(self, text: str) -> None:
        self.emit(t="heard", text=str(text)[:200])

    def said(self, text: str) -> None:
        self.emit(t="said", text=str(text)[:300])

    def song(self, name: str) -> None:
        self.emit(t="song", name=str(name)[:120])


avatar = AvatarClient()
