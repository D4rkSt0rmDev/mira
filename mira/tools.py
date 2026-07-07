"""Tool calling and actuation (blueprint §4.3).

Tools are the agent's executable primitives: they map 1:1 to the HTN's
operators and are exposed as *function calling* to the LLM. Non-negotiable
security: tool allowlist, internet rate-limit, and `run_python` sandbox.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from typing import Any, Callable


class ToolResult:
    def __init__(self, ok: bool, summary: str, data: Any = None):
        self.ok = ok
        self.summary = summary
        self.data = data

    def __repr__(self):
        return f"ToolResult(ok={self.ok}, {self.summary!r})"


class ToolBox:
    """Tool dispatcher with memory/perception/voice injected."""

    def __init__(self, cfg, memory, perception, voice, llm, state, music=None,
                 display=None, models=None):
        self.cfg = cfg
        self.memory = memory
        self.perception = perception
        self.voice = voice
        self.llm = llm
        self.state = state
        self.music = music
        self.display = display
        self.models = models          # ModelManager (swap core <-> VLM)
        self.lang = cfg.get("language", "es")
        self.allow = set(cfg.get("safety", {}).as_dict().get("allowlist_tools", [])
                         if hasattr(cfg.get("safety", {}), "as_dict") else [])
        self._last_web = 0.0
        self._web_rl = cfg.tools.get("web_rate_limit_seconds", 8.0)
        self.last_observation: str = ""

        self._registry: dict[str, Callable[..., ToolResult]] = {
            "web_search": self.web_search,
            "capture_frame": self.capture_frame,
            "detect_objects": self.detect_objects,
            "query_memory": self.query_memory,
            "store_memory": self.store_memory,
            "speak": self.speak,
            "reflect": self.reflect,
            "run_python": self.run_python,
            "wait": self.wait,
            "play_music": self.play_music,
            "pause_music": self.pause_music,
            "next_music": self.next_music,
            "volume": self.volume,
            "describe_scene": self.describe_scene,
        }

    def _t(self, es: str, en: str) -> str:
        return en if self.lang == "en" else es

    # ------------------------------------------------------------------
    def call(self, name: str, **kwargs) -> ToolResult:
        if self.allow and name not in self.allow:
            return ToolResult(False, self._t(f"tool '{name}' no permitida por allowlist",
                                             f"tool '{name}' not allowed by allowlist"))
        fn = self._registry.get(name)
        if fn is None:
            return ToolResult(False, self._t(f"tool desconocida: {name}",
                                             f"unknown tool: {name}"))
        try:
            return fn(**kwargs)
        except TypeError as e:
            return ToolResult(False, self._t(f"args inválidos para {name}: {e}",
                                             f"invalid args for {name}: {e}"))
        except Exception as e:
            return ToolResult(False, self._t(f"error en {name}: {e}",
                                             f"error in {name}: {e}"))

    def names(self) -> list[str]:
        return [n for n in self._registry if (not self.allow or n in self.allow)]

    # ------------------------------------------------------------------
    # Primitives
    # ------------------------------------------------------------------
    def web_search(self, query: str = "", **_) -> ToolResult:
        if not self.cfg.tools.get("web_search_enabled", True):
            return ToolResult(False, self._t("búsqueda web deshabilitada",
                                             "web search disabled"))
        now = time.time()
        if now - self._last_web < self._web_rl:
            return ToolResult(False, self._t("rate-limit de web; espera un momento",
                                             "web rate-limit; wait a moment"))
        self._last_web = now
        query = (query or "").strip()
        if not query:
            return ToolResult(False, self._t("consulta vacía", "empty query"))
        try:
            from ddgs import DDGS            # new package
        except Exception:
            try:
                from duckduckgo_search import DDGS  # old package
            except Exception:
                return ToolResult(False, self._t("librería de búsqueda no instalada",
                                                 "search library not installed"))
        try:
            try:
                ddgs = DDGS(timeout=6)       # avoids hanging on slow DNS/network
            except TypeError:
                ddgs = DDGS()
            with ddgs:
                results = list(ddgs.text(query, region="wt-wt", max_results=3))
            if not results:
                return ToolResult(True, self._t(f"sin resultados para '{query}'",
                                                f"no results for '{query}'"), [])
            top = results[0]
            body = top.get("body") or top.get("snippet") or ""
            summary = f"'{query}': {top.get('title','')} — {body[:280]}"
            self.last_observation = summary
            return ToolResult(True, summary, results)
        except Exception as e:
            return ToolResult(False, self._t(f"sin conexión para buscar ({str(e)[:60]})",
                                             f"no connection to search ({str(e)[:60]})"))

    def capture_frame(self, **_) -> ToolResult:
        frame = self.perception.capture_frame() if self.perception else None
        if frame is None:
            return ToolResult(False, self._t("sin cámara disponible", "no camera available"))
        return ToolResult(True, self._t("frame capturado", "frame captured"), frame)

    def detect_objects(self, **_) -> ToolResult:
        if not self.perception:
            return ToolResult(False, self._t("percepción no disponible",
                                             "perception not available"))
        dets = self.perception.detect_now()
        if dets is None:
            return ToolResult(False, self._t("sin cámara/visión disponible",
                                             "no camera/vision available"))
        if not dets:
            self.last_observation = self._t("no veo objetos reconocibles ahora mismo",
                                            "I don't see any recognizable objects right now")
            return ToolResult(True, self.last_observation, [])
        labels = ", ".join(f"{d['label']}({d['conf']:.2f})" for d in dets[:6])
        self.last_observation = self._t(f"veo: {labels}", f"I see: {labels}")
        return ToolResult(True, self.last_observation, dets)

    def describe_scene(self, **_) -> ToolResult:
        """SCENE description with a small VLM (blueprint §4.1: "see whatever it
        is"). One-off use: swap core->moondream->core via ModelManager
        (§6.2, on 8 GB both can't be resident at once). Slow (~15-30s): the
        agent gives a heads-up before calling it."""
        if not self.perception:
            return ToolResult(False, self._t("percepción no disponible",
                                             "perception not available"))
        frame = self.perception.capture_frame()
        if frame is None:
            return ToolResult(False, self._t("sin cámara disponible", "no camera available"))
        try:
            import base64
            import cv2
            # Downscale: the VLM's vision encoder cost grows with pixels and
            # 640 px is plenty for a scene description (camera is 1920x1080).
            h, w = frame.shape[:2]
            scale = 640 / max(h, w)
            if scale < 1:
                frame = cv2.resize(frame, (int(w * scale), int(h * scale)),
                                   interpolation=cv2.INTER_AREA)
            ok, jpg = cv2.imencode(".jpg", frame,
                                   [int(cv2.IMWRITE_JPEG_QUALITY), 85])
            if not ok:
                return ToolResult(False, self._t("no pude codificar la imagen",
                                                 "couldn't encode the image"))
            b64 = base64.b64encode(jpg.tobytes()).decode()
        except Exception as e:
            return ToolResult(False, self._t(f"error preparando imagen: {e}",
                                             f"error preparing image: {e}"))
        vmodel = self.cfg.llm.get("vision_model", "moondream")
        desc_en = ""
        try:
            if self.models:
                self.models.ensure_vision()
            msg = self.llm.chat(
                [{"role": "user",
                  "content": ("Describe this scene briefly in one or two "
                              "short sentences."),
                  "images": [b64]}],
                model=vmodel, temperature=0.2, max_tokens=90)
            desc_en = ((msg or {}).get("content") or "").strip()
        except Exception:
            if self.models:
                self.models.ensure_core()
            raise
        if not desc_en or self.lang == "en":
            # No translation needed: restore the core in the background so the
            # answer (or the failure) isn't stuck behind a ~30 s model load.
            if self.models:
                threading.Thread(target=self.models.ensure_core,
                                 daemon=True).start()
            if not desc_en:
                return ToolResult(False, self._t("no pude describir la escena",
                                                 "I couldn't describe the scene"))
            self.last_observation = f"scene: {desc_en}"
            return ToolResult(True, desc_en, desc_en)
        # The VLM answers in English; the core brings it into Mira's Spanish,
        # so here the core reload has to be waited on.
        if self.models:
            self.models.ensure_core()
        desc = self.llm.generate(
            f"Traduce al español, breve y natural, sin añadir nada:\n{desc_en}",
            system="Eres traductora. Devuelve SOLO la traducción.",
            temperature=0.2, max_tokens=100).strip() or desc_en
        self.last_observation = f"escena: {desc}"
        return ToolResult(True, desc, desc_en)

    def query_memory(self, query: str = "", k: int = 5, **_) -> ToolResult:
        rows = self.memory.retrieve(query, k=k)
        if not rows:
            return ToolResult(True, self._t("no encuentro recuerdos relevantes",
                                            "I can't find any relevant memories"), [])
        txt = " | ".join(r["text"][:120] for r in rows)
        return ToolResult(True, self._t(f"recuerdos: {txt}", f"memories: {txt}"), rows)

    def store_memory(self, text: str = "", salience: float = 0.5,
                     kind: str = "observation", **_) -> ToolResult:
        mem_id = self.memory.write(text, kind=kind, salience=float(salience))
        return ToolResult(bool(mem_id), self._t(f"guardado ({kind})", f"saved ({kind})"), mem_id)

    def speak(self, text: str = "", **_) -> ToolResult:
        text = (text or "").strip()
        if not text:
            return ToolResult(False, self._t("nada que decir", "nothing to say"))
        if self.display:
            self.display.said(text)
        if self.voice:
            self.voice.say(text)
        print(f"[MIRA 🗣] {text}", flush=True)
        return ToolResult(True, self._t(f"dije: {text[:80]}", f"said: {text[:80]}"))

    def reflect(self, **_) -> ToolResult:
        report = self.memory.consolidate()
        insight = report.get("insight")
        if insight:
            return ToolResult(True, self._t(f"reflexión: {insight}",
                                            f"reflection: {insight}"), report)
        return ToolResult(True, self._t("consolidé memoria (sin insight nuevo)",
                                        "consolidated memory (no new insight)"), report)

    def run_python(self, code: str = "", **_) -> ToolResult:
        if not self.cfg.tools.get("run_python_enabled", True):
            return ToolResult(False, self._t("run_python deshabilitado", "run_python disabled"))
        code = (code or "").strip()
        if not code:
            return ToolResult(False, self._t("código vacío", "empty code"))
        timeout = int(self.cfg.tools.get("run_python_timeout", 5))
        # Sandbox: isolated subprocess, no network by default, with a time limit.
        wrapper = (
            "import sys, resource, builtins\n"
            "resource.setrlimit(resource.RLIMIT_CPU, (%d, %d))\n"
            "resource.setrlimit(resource.RLIMIT_AS, (256*1024*1024, 256*1024*1024))\n"
            "for _m in ('socket','urllib','requests','subprocess','os'):\n"
            "    sys.modules[_m] = None\n"
            % (timeout, timeout)
        ) + code
        try:
            proc = subprocess.run(
                [sys.executable, "-I", "-c", wrapper],
                capture_output=True, text=True, timeout=timeout + 1,
            )
            out = (proc.stdout or "").strip()
            err = (proc.stderr or "").strip()
            if proc.returncode != 0:
                return ToolResult(False, f"python error: {err[:200]}")
            return ToolResult(True, out[:400] or self._t("(sin salida)", "(no output)"), out)
        except subprocess.TimeoutExpired:
            return ToolResult(False, "run_python: timeout")

    def wait(self, seconds: float = 1.0, **_) -> ToolResult:
        time.sleep(min(float(seconds), 3.0))
        return ToolResult(True, self._t("esperé", "waited"))

    # --- Speaker volume (PulseAudio, Alexa-style) ---
    def _sink(self) -> str:
        try:
            s = self.cfg.voice.get("output_sink", None)
        except Exception:
            s = None
        return s or "@DEFAULT_SINK@"

    def _current_volume(self) -> int | None:
        try:
            out = subprocess.run(["pactl", "get-sink-volume", self._sink()],
                                 capture_output=True, text=True, timeout=4).stdout
            import re
            m = re.search(r"(\d+)%", out)
            return int(m.group(1)) if m else None
        except Exception:
            return None

    def volume(self, action: str = "up", level: float | None = None, **_) -> ToolResult:
        sink = self._sink()
        try:
            if action == "mute":
                subprocess.run(["pactl", "set-sink-mute", sink, "1"], timeout=4)
                return ToolResult(True, self._t("silencio", "muted"))
            if action == "unmute":
                subprocess.run(["pactl", "set-sink-mute", sink, "0"], timeout=4)
                return ToolResult(True, self._t("sonido activado", "unmuted"))
            cur = self._current_volume()
            cur = cur if cur is not None else 60
            if action == "set" and level is not None:
                new = int(level)
            elif action == "down":
                new = cur - 12
            else:                       # up
                new = cur + 12
            new = max(0, min(130, new))  # cap at 130% so it doesn't distort
            subprocess.run(["pactl", "set-sink-mute", sink, "0"], timeout=4)
            subprocess.run(["pactl", "set-sink-volume", sink, f"{new}%"], timeout=4)
            return ToolResult(True, self._t(f"volumen al {new}%", f"volume at {new}%"))
        except Exception as e:
            return ToolResult(False, self._t(f"no pude cambiar el volumen ({str(e)[:50]})",
                                             f"couldn't change the volume ({str(e)[:50]})"))

    # --- Music (Spotify) ---
    def play_music(self, query: str = "", **_) -> ToolResult:
        if self.music is None:
            return ToolResult(False, self._t("Spotify no está configurado",
                                             "Spotify isn't configured"))
        ok, msg = self.music.play(query)
        if ok and self.display:
            # msg looks like "reproduciendo <cancion> de <artista>" / "playing <song> by <artist>"
            song = msg.replace("reproduciendo" if self.lang != "en" else "playing", "").strip()
            self.display.song(song)
        return ToolResult(ok, msg)

    def pause_music(self, **_) -> ToolResult:
        if self.music is None:
            return ToolResult(False, self._t("Spotify no está configurado",
                                             "Spotify isn't configured"))
        ok, msg = self.music.pause()
        return ToolResult(ok, msg)

    def next_music(self, **_) -> ToolResult:
        if self.music is None:
            return ToolResult(False, self._t("Spotify no está configurado",
                                             "Spotify isn't configured"))
        ok, msg = self.music.next_track()
        return ToolResult(ok, msg)

    # ------------------------------------------------------------------
    # Schema for the LLM's function-calling (main subset)
    # ------------------------------------------------------------------
    def openai_schema(self) -> list[dict]:
        specs = {
            "web_search": (self._t("Busca información en internet.",
                                   "Search for information on the internet."),
                           {"query": {"type": "string"}}, ["query"]),
            "detect_objects": (self._t("Mira por la cámara y describe qué objetos hay.",
                                       "Look through the camera and describe what objects are there."),
                              {}, []),
            "query_memory": (self._t("Recupera recuerdos relevantes.",
                                     "Retrieve relevant memories."),
                             {"query": {"type": "string"}}, ["query"]),
            "store_memory": (self._t("Guarda algo importante en memoria.",
                                     "Save something important to memory."),
                             {"text": {"type": "string"},
                              "salience": {"type": "number"}}, ["text"]),
            "speak": (self._t("Di algo en voz alta.", "Say something out loud."),
                      {"text": {"type": "string"}}, ["text"]),
            "run_python": (self._t("Ejecuta un cálculo en Python (sandbox).",
                                   "Run a calculation in Python (sandboxed)."),
                           {"code": {"type": "string"}}, ["code"]),
        }
        out = []
        for name, (desc, props, req) in specs.items():
            if self.allow and name not in self.allow:
                continue
            out.append({
                "type": "function",
                "function": {
                    "name": name, "description": desc,
                    "parameters": {"type": "object", "properties": props,
                                   "required": req},
                },
            })
        return out
