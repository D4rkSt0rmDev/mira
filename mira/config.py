"""Carga de configuración y utilidades de rutas.

Toda ruta relativa se resuelve respecto a la raíz del proyecto (carpeta que
contiene config.json), de modo que Mira funcione sin importar el cwd.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

# Raíz del proyecto = carpeta padre del paquete `mira`.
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
    """Wrapper de acceso por punto (`cfg.llm.core_model`) sobre el JSON."""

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
    for section in ("perception", "voice"):
        data.setdefault(section, {}).setdefault("language", lang)
    return Config(data)


def resolve(rel: str | os.PathLike) -> Path:
    """Resuelve una ruta relativa contra la raíz del proyecto."""
    p = Path(rel)
    return p if p.is_absolute() else (ROOT / p)
