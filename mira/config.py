"""Configuration loading and path utilities.

Every relative path is resolved against the project root (the folder that
contains config.json), so Mira works regardless of the cwd.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

# Project root = parent folder of the `mira` package.
ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT / "config.json"


def _deep_update(base: dict, extra: dict) -> dict:
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_update(base[k], v)
        else:
            base[k] = v
    return base


class Config:
    """Dot-access wrapper (`cfg.llm.core_model`) over the JSON."""

    def __init__(self, data: dict):
        self._data = data

    def __getattr__(self, item: str) -> Any:
        try:
            val = self._data[item]
        except KeyError as e:
            raise AttributeError(item) from e
        if isinstance(val, dict):
            return Config(val)
        return val

    def get(self, item: str, default: Any = None) -> Any:
        val = self._data.get(item, default)
        if isinstance(val, dict):
            return Config(val)
        return val

    def as_dict(self) -> dict:
        return self._data


def load_config(path: os.PathLike | str | None = None) -> Config:
    path = Path(path) if path else CONFIG_FILE
    data: dict = {}
    if path.exists():
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    # Propagate the top-level language ("es"/"en") into the sections whose
    # subsystems need it (ASR language, TTS voice pick) so they don't have to
    # know about the root config.
    lang = data.get("language", "es")
    for section in ("perception", "voice", "memory", "music"):
        data.setdefault(section, {}).setdefault("language", lang)
    return Config(data)


def resolve(rel: str | os.PathLike) -> Path:
    """Resolves a relative path against the project root."""
    p = Path(rel)
    return p if p.is_absolute() else (ROOT / p)
