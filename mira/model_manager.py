"""Model manager — avoids CUDA IOVA fragmentation (blueprint §1.4, §6.2).

On 8 GB unified memory, the core LLM + a VLM don't both fit resident at once.
This manager keeps the core resident and does an explicit *swap* to the vision
model on demand. The swap is disciplined (10-jul saturation incident):

  1. `llm.swap_gate` closes, so background memory writes can't reload the
     embedding model mid-swap.
  2. Core AND embed models are unloaded, and we WAIT until Ollama actually
     released them — loading the VLM while they still occupy memory splits
     it across CPU/GPU (44s+ inferences instead of ~6s).
  3. On restore, the core's placement is VERIFIED via /api/ps: if it came
     back partially on CPU (every reply would crawl), it's reloaded once
     more after the VLM's memory has settled.
"""
from __future__ import annotations

import time

# Vision-call options, shared by the warm-up and the actual chat: they must
# match or Ollama reloads the model in between. num_ctx is small (one image +
# a two-sentence answer) and num_gpu forces EVERY layer onto the iGPU —
# Ollama's free-memory estimate is conservative on unified memory and a
# "safe" split placement runs 5-10x slower than all-GPU.
VISION_OPTS = {"num_ctx": 1024, "num_gpu": 999}


class ModelManager:
    def __init__(self, llm):
        self.llm = llm
        self.resident = None  # "core" | "vision" | None

    # ------------------------------------------------------------------
    def _wait_released(self, names: set[str], timeout: float = 15.0) -> None:
        """Blocks until none of `names` shows up in Ollama's resident list
        (unload is asynchronous server-side)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            loaded = {m["name"].split(":")[0] for m in self.llm.loaded_models()}
            if not (names & loaded):
                return
            time.sleep(0.5)

    def _core_on_gpu(self) -> bool:
        """True if the core model is resident and ≥95% of it sits in GPU
        memory (a split model means CPU-speed generation)."""
        base = self.llm.core.split(":")[0]
        for m in self.llm.loaded_models():
            if m["name"].split(":")[0] == base and m["size"]:
                return m["size_vram"] / m["size"] >= 0.95
        return False

    # ------------------------------------------------------------------
    def ensure_core(self) -> None:
        vmodel = self.llm.cfg.get("vision_model", "moondream")
        try:
            if self.resident == "vision":
                self.llm.unload(vmodel)
                self._wait_released({vmodel.split(":")[0]})
            if self.resident != "core":
                self.llm.warm_up(self.llm.core)
                self.resident = "core"
            # Did it land fully on the GPU? A reload right after the VLM
            # released its memory usually fixes a split placement.
            if not self._core_on_gpu():
                print("[MODELS] core split across CPU/GPU — reloading once",
                      flush=True)
                self.llm.unload(self.llm.core)
                self._wait_released({self.llm.core.split(":")[0]})
                time.sleep(2.0)   # let the allocator settle
                self.llm.warm_up(self.llm.core)
                print("[MODELS] core placement now "
                      f"{'OK (GPU)' if self._core_on_gpu() else 'STILL split'}",
                      flush=True)
        finally:
            self.llm.swap_gate.set()

    def ensure_vision(self) -> None:
        """Unloads core + embeddings and loads the VLM (one-off use)."""
        vmodel = self.llm.cfg.get("vision_model", "moondream")
        self.llm.swap_gate.clear()   # hold background embeddings meanwhile
        if self.resident == "core":
            self.llm.unload(self.llm.core)
        self.llm.unload_embed()
        self._wait_released({self.llm.core.split(":")[0],
                             self.llm.embed_model.split(":")[0]})
        self.llm.warm_up(vmodel, options=VISION_OPTS)
        vram = {m["name"].split(":")[0]: (m["size_vram"], m["size"])
                for m in self.llm.loaded_models()}
        got = vram.get(vmodel.split(":")[0])
        if got:
            pct = 100 * got[0] // max(got[1], 1)
            print(f"[MODELS] vision model loaded ({pct}% on GPU)", flush=True)
        self.resident = "vision"

    def release(self) -> None:
        if self.resident == "core":
            self.llm.unload(self.llm.core)
        elif self.resident == "vision":
            self.llm.unload(self.llm.cfg.get("vision_model", "moondream"))
        self.resident = None
        self.llm.swap_gate.set()
