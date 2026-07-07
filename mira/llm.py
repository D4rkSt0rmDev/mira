"""Neural layer: Ollama client (chat, tool-calling, embeddings, summarization).

Core = llama3.2:3b Q4 (native tool-calling). Embeddings = nomic-embed-text.
Everything local via the Ollama server. Designed to degrade gracefully: if the
server doesn't respond, the methods return neutral values instead of breaking
the agent's loop.
"""
from __future__ import annotations

import json
import time
from typing import Any, Callable

try:
    import ollama
except Exception:  # pragma: no cover
    ollama = None

import numpy as np


class LLM:
    def __init__(self, cfg):
        self.cfg = cfg
        self.core = cfg.core_model
        self.background = cfg.get("background_model", cfg.core_model)
        self.embed_model = cfg.get("embed_model", "nomic-embed-text")
        self.host = cfg.get("host", "http://127.0.0.1:11434")
        self.options = {
            "num_thread": cfg.get("num_thread", 6),
            "temperature": cfg.get("temperature", 0.7),
            "top_k": cfg.get("top_k", 40),
            "top_p": cfg.get("top_p", 0.9),
            "num_ctx": cfg.get("num_ctx", 4096),
        }
        self.keep_alive = cfg.get("keep_alive", "10m")
        self._client = None
        if ollama is not None:
            try:
                self._client = ollama.Client(host=self.host)
            except Exception:
                self._client = None
        self._embed_dim: int | None = None
        self.available = self._client is not None

    # ------------------------------------------------------------------
    def ping(self) -> bool:
        if self._client is None:
            return False
        try:
            self._client.list()
            return True
        except Exception:
            return False

    def warm_up(self, model: str | None = None) -> bool:
        """Loads the model AND runs a minimal inference: an empty prompt only
        loaded weights, and the FIRST real inference used to pay ~5-8s of CUDA
        kernel warm-up on the Jetson. Generating 1 token here pays that cost upfront."""
        if self._client is None:
            return False
        model = model or self.core
        try:
            self._client.generate(model=model, prompt="Hola",
                                  options={"num_predict": 1},
                                  keep_alive=self.keep_alive)
            return True
        except Exception as e:
            print(f"[LLM] warm_up failed ({model}): {e}", flush=True)
            return False

    def unload(self, model: str | None = None) -> None:
        """Explicit unload (model manager / IOVA anti-fragmentation §1.4)."""
        if self._client is None:
            return
        model = model or self.core
        try:
            self._client.generate(model=model, prompt="", keep_alive=0)
        except Exception:
            pass

    # ------------------------------------------------------------------
    def chat(
        self,
        messages: list[dict],
        model: str | None = None,
        tools: list[dict] | None = None,
        stream: bool = False,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> dict:
        """Returns Ollama's `message` dict (possibly with `tool_calls`)."""
        if self._client is None:
            return {"role": "assistant", "content": ""}
        model = model or self.core
        opts = dict(self.options)
        if temperature is not None:
            opts["temperature"] = temperature
        if max_tokens is not None:
            opts["num_predict"] = max_tokens
        kwargs: dict[str, Any] = dict(
            model=model, messages=messages, options=opts, keep_alive=self.keep_alive
        )
        if tools:
            kwargs["tools"] = tools
        try:
            resp = self._client.chat(**kwargs)
            return resp["message"]
        except Exception as e:
            print(f"[LLM] chat error: {e}", flush=True)
            return {"role": "assistant", "content": ""}

    def generate_stream(self, prompt: str, system: str = "",
                        model: str | None = None,
                        temperature: float | None = None,
                        max_tokens: int | None = None):
        """Generates text in streaming mode (chunks as they arrive from Ollama).

        Lets it speak the first sentence while the rest is still generating:
        perceived latency goes from "the whole response" to "the first sentence".
        """
        if self._client is None:
            return
        msgs = []
        if system:
            msgs.append({"role": "system", "content": system})
        msgs.append({"role": "user", "content": prompt})
        opts = dict(self.options)
        if temperature is not None:
            opts["temperature"] = temperature
        if max_tokens is not None:
            opts["num_predict"] = max_tokens
        try:
            for part in self._client.chat(model=model or self.core, messages=msgs,
                                          options=opts, keep_alive=self.keep_alive,
                                          stream=True):
                chunk = (part.get("message") or {}).get("content", "")
                if chunk:
                    yield chunk
        except Exception as e:
            print(f"[LLM] stream error: {e}", flush=True)

    def generate(self, prompt: str, system: str = "", model: str | None = None,
                 temperature: float | None = None, max_tokens: int | None = None) -> str:
        msgs = []
        if system:
            msgs.append({"role": "system", "content": system})
        msgs.append({"role": "user", "content": prompt})
        return (self.chat(msgs, model=model, temperature=temperature,
                          max_tokens=max_tokens) or {}).get("content", "")

    def summarize(self, text: str, instruction: str = "Resume en 1-2 frases claras.") -> str:
        return self.generate(text, system=instruction, model=self.background,
                             temperature=0.3).strip()

    # ------------------------------------------------------------------
    def embed(self, text: str) -> np.ndarray:
        """Semantic embedding. Deterministic fallback if there's no server."""
        if self._client is not None and text.strip():
            try:
                r = self._client.embeddings(model=self.embed_model, prompt=text)
                vec = np.asarray(r["embedding"], dtype=np.float32)
                if vec.size:
                    self._embed_dim = vec.size
                    n = np.linalg.norm(vec)
                    return vec / n if n > 0 else vec
            except Exception as e:
                print(f"[LLM] embed error: {e}", flush=True)
        return self._hash_embed(text)

    def _hash_embed(self, text: str, dim: int | None = None) -> np.ndarray:
        """Fallback bag-of-hashes embedding (keeps RAG operational)."""
        dim = dim or self._embed_dim or 256
        vec = np.zeros(dim, dtype=np.float32)
        for tok in text.lower().split():
            h = hash(tok) % dim
            vec[h] += 1.0
        n = np.linalg.norm(vec)
        return vec / n if n > 0 else vec

    # ------------------------------------------------------------------
    def propose_json(self, prompt: str, system: str, model: str | None = None) -> Any:
        """Asks for a JSON response and parses it leniently."""
        raw = self.generate(prompt, system=system, model=model, temperature=0.2)
        return extract_json(raw)


def extract_json(text: str) -> Any:
    """Extracts the first JSON object/array from an LLM text."""
    if not text:
        return None
    start_chars = {"{": "}", "[": "]"}
    for i, ch in enumerate(text):
        if ch in start_chars:
            close = start_chars[ch]
            depth = 0
            for j in range(i, len(text)):
                if text[j] == ch:
                    depth += 1
                elif text[j] == close:
                    depth -= 1
                    if depth == 0:
                        try:
                            return json.loads(text[i:j + 1])
                        except Exception:
                            break
            break
    return None
