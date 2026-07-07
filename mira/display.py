"""Display hub: fans Mira's user-visible state out to the VRM avatar.

Historically this drove a 16x2 I2C LCD; the LCD was retired (Jul 2026) and the
avatar is now the only "face". This module keeps the same tiny interface the
rest of the codebase uses (status/heard/said/song/wake_animation/close) so the
agent never needs to know what is listening on the other side — events go out
as fire-and-forget UDP datagrams via avatar_client and are also printed to the
journal for debugging.
"""
from __future__ import annotations

from .avatar_client import avatar


class Display:
    def __init__(self, enabled: bool = True):
        # `enabled` kept for config compatibility; there is no hardware now.
        self.enabled = enabled

    @property
    def ok(self) -> bool:
        # No physical display: report False so startup logs say "pantalla: off".
        return False

    def wake_animation(self) -> None:
        """Wake-up sequence: the avatar stretches awake and waves."""
        avatar.status("warmup")
        avatar.gesture("wave")

    def status(self, state: str) -> None:
        avatar.status(state)

    def heard(self, text: str) -> None:
        avatar.heard(text)

    def said(self, text: str) -> None:
        avatar.said(text)

    def song(self, name: str) -> None:
        avatar.song(name)

    def close(self) -> None:
        avatar.status("idle")
