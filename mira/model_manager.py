"""Model manager — avoids CUDA IOVA fragmentation (blueprint §1.4, §6.2).

On 8 GB unified memory, the core LLM + a VLM don't both fit resident at once.
This manager keeps the core resident and does an explicit *swap* to the vision
model on demand, unloading beforehand so the address space doesn't fragment.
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
        """Unloads the core and loads the VLM (one-off use)."""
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
