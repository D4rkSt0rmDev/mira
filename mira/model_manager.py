"""Gestor de modelos — evita la fragmentación IOVA de CUDA (blueprint §1.4, §6.2).

En 8 GB unificados no caben residentes a la vez el LLM núcleo + un VLM. Este
gestor mantiene el núcleo residente y hace *swap* explícito al modelo de visión
bajo demanda, con descarga previa para no fragmentar el espacio de direcciones.
"""
from __future__ import annotations


class ModelManager:
    def __init__(self, llm):
        self.llm = llm
        self.resident = None  # "core" | "vision" | None

    def ensure_core(self) -> None:
        if self.resident == "vision":
            self.llm.unload(self.llm.cfg.get("vision_model", "moondream"))
        if self.resident != "core":
            self.llm.warm_up(self.llm.core)
            self.resident = "core"

    def ensure_vision(self) -> None:
        """Descarga el núcleo y carga el VLM (uso puntual)."""
        vmodel = self.llm.cfg.get("vision_model", "moondream")
        if self.resident == "core":
            self.llm.unload(self.llm.core)
        self.llm.warm_up(vmodel)
        self.resident = "vision"

    def release(self) -> None:
        if self.resident == "core":
            self.llm.unload(self.llm.core)
        elif self.resident == "vision":
            self.llm.unload(self.llm.cfg.get("vision_model", "moondream"))
        self.resident = None
