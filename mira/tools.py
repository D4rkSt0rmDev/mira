"""Tool calling y actuación (blueprint §4.3).

Las tools son las primitivas ejecutables del agente: mapean 1:1 a los operadores
del HTN y se exponen como *function calling* al LLM. Seguridad no negociable:
allowlist de tools, rate-limit de internet y sandbox de `run_python`.
"""
from __future__ import annotations

import json
import subprocess
import sys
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
    """Despachador de tools con memoria/percepción/voz inyectadas."""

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
        self.models = models          # ModelManager (swap núcleo <-> VLM)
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

    # ------------------------------------------------------------------
    def call(self, name: str, **kwargs) -> ToolResult:
        if self.allow and name not in self.allow:
            return ToolResult(False, f"tool '{name}' no permitida por allowlist")
        fn = self._registry.get(name)
        if fn is None:
            return ToolResult(False, f"tool desconocida: {name}")
        try:
            return fn(**kwargs)
        except TypeError as e:
            return ToolResult(False, f"args inválidos para {name}: {e}")
        except Exception as e:
            return ToolResult(False, f"error en {name}: {e}")

    def names(self) -> list[str]:
        return [n for n in self._registry if (not self.allow or n in self.allow)]

    # ------------------------------------------------------------------
    # Primitivas
    # ------------------------------------------------------------------
    def web_search(self, query: str = "", **_) -> ToolResult:
        if not self.cfg.tools.get("web_search_enabled", True):
            return ToolResult(False, "búsqueda web deshabilitada")
        now = time.time()
        if now - self._last_web < self._web_rl:
            return ToolResult(False, "rate-limit de web; espera un momento")
        self._last_web = now
        query = (query or "").strip()
        if not query:
            return ToolResult(False, "consulta vacía")
        try:
            from ddgs import DDGS            # paquete nuevo
        except Exception:
            try:
                from duckduckgo_search import DDGS  # paquete antiguo
            except Exception:
                return ToolResult(False, "librería de búsqueda no instalada")
        try:
            try:
                ddgs = DDGS(timeout=6)       # evita colgarse ante DNS/red lenta
            except TypeError:
                ddgs = DDGS()
            with ddgs:
                results = list(ddgs.text(query, region="wt-wt", max_results=3))
            if not results:
                return ToolResult(True, f"sin resultados para '{query}'", [])
            top = results[0]
            body = top.get("body") or top.get("snippet") or ""
            summary = f"'{query}': {top.get('title','')} — {body[:280]}"
            self.last_observation = summary
            return ToolResult(True, summary, results)
        except Exception as e:
            return ToolResult(False, f"sin conexión para buscar ({str(e)[:60]})")

    def capture_frame(self, **_) -> ToolResult:
        frame = self.perception.capture_frame() if self.perception else None
        if frame is None:
            return ToolResult(False, "sin cámara disponible")
        return ToolResult(True, "frame capturado", frame)

    def detect_objects(self, **_) -> ToolResult:
        if not self.perception:
            return ToolResult(False, "percepción no disponible")
        dets = self.perception.detect_now()
        if dets is None:
            return ToolResult(False, "sin cámara/visión disponible")
        if not dets:
            self.last_observation = "no veo objetos reconocibles ahora mismo"
            return ToolResult(True, self.last_observation, [])
        labels = ", ".join(f"{d['label']}({d['conf']:.2f})" for d in dets[:6])
        self.last_observation = f"veo: {labels}"
        return ToolResult(True, self.last_observation, dets)

    def describe_scene(self, **_) -> ToolResult:
        """Descripción de ESCENA con un VLM pequeño (blueprint §4.1: "ver lo que
        sea"). Uso puntual: swap núcleo->moondream->núcleo vía ModelManager
        (§6.2, en 8 GB no caben ambos residentes). Lento (~15-30s): el agente
        avisa antes de llamarlo."""
        if not self.perception:
            return ToolResult(False, "percepción no disponible")
        frame = self.perception.capture_frame()
        if frame is None:
            return ToolResult(False, "sin cámara disponible")
        try:
            import base64
            import cv2
            ok, jpg = cv2.imencode(".jpg", frame,
                                   [int(cv2.IMWRITE_JPEG_QUALITY), 85])
            if not ok:
                return ToolResult(False, "no pude codificar la imagen")
            b64 = base64.b64encode(jpg.tobytes()).decode()
        except Exception as e:
            return ToolResult(False, f"error preparando imagen: {e}")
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
        finally:
            if self.models:
                self.models.ensure_core()   # vuelve el núcleo (anti-fragmentación)
        if not desc_en:
            return ToolResult(False, "no pude describir la escena")
        # El VLM responde en inglés; el núcleo la trae al español de Mira.
        desc = self.llm.generate(
            f"Traduce al español, breve y natural, sin añadir nada:\n{desc_en}",
            system="Eres traductora. Devuelve SOLO la traducción.",
            temperature=0.2, max_tokens=100).strip() or desc_en
        self.last_observation = f"escena: {desc}"
        return ToolResult(True, desc, desc_en)

    def query_memory(self, query: str = "", k: int = 5, **_) -> ToolResult:
        rows = self.memory.retrieve(query, k=k)
        if not rows:
            return ToolResult(True, "no encuentro recuerdos relevantes", [])
        txt = " | ".join(r["text"][:120] for r in rows)
        return ToolResult(True, f"recuerdos: {txt}", rows)

    def store_memory(self, text: str = "", salience: float = 0.5,
                     kind: str = "observation", **_) -> ToolResult:
        mem_id = self.memory.write(text, kind=kind, salience=float(salience))
        return ToolResult(bool(mem_id), f"guardado ({kind})", mem_id)

    def speak(self, text: str = "", **_) -> ToolResult:
        text = (text or "").strip()
        if not text:
            return ToolResult(False, "nada que decir")
        if self.display:
            self.display.said(text)
        if self.voice:
            self.voice.say(text)
        print(f"[MIRA 🗣] {text}", flush=True)
        return ToolResult(True, f"dije: {text[:80]}")

    def reflect(self, **_) -> ToolResult:
        report = self.memory.consolidate()
        insight = report.get("insight")
        if insight:
            return ToolResult(True, f"reflexión: {insight}", report)
        return ToolResult(True, "consolidé memoria (sin insight nuevo)", report)

    def run_python(self, code: str = "", **_) -> ToolResult:
        if not self.cfg.tools.get("run_python_enabled", True):
            return ToolResult(False, "run_python deshabilitado")
        code = (code or "").strip()
        if not code:
            return ToolResult(False, "código vacío")
        timeout = int(self.cfg.tools.get("run_python_timeout", 5))
        # Sandbox: subproceso aislado, sin red por defecto, con límite de tiempo.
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
            return ToolResult(True, out[:400] or "(sin salida)", out)
        except subprocess.TimeoutExpired:
            return ToolResult(False, "run_python: timeout")

    def wait(self, seconds: float = 1.0, **_) -> ToolResult:
        time.sleep(min(float(seconds), 3.0))
        return ToolResult(True, "esperé")

    # --- Volumen del altavoz (PulseAudio, estilo Alexa) ---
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
                return ToolResult(True, "silencio")
            if action == "unmute":
                subprocess.run(["pactl", "set-sink-mute", sink, "0"], timeout=4)
                return ToolResult(True, "sonido activado")
            cur = self._current_volume()
            cur = cur if cur is not None else 60
            if action == "set" and level is not None:
                new = int(level)
            elif action == "down":
                new = cur - 12
            else:                       # up
                new = cur + 12
            new = max(0, min(130, new))  # techo 130% para no distorsionar
            subprocess.run(["pactl", "set-sink-mute", sink, "0"], timeout=4)
            subprocess.run(["pactl", "set-sink-volume", sink, f"{new}%"], timeout=4)
            return ToolResult(True, f"volumen al {new}%")
        except Exception as e:
            return ToolResult(False, f"no pude cambiar el volumen ({str(e)[:50]})")

    # --- Música (Spotify) ---
    def play_music(self, query: str = "", **_) -> ToolResult:
        if self.music is None:
            return ToolResult(False, "Spotify no está configurado")
        ok, msg = self.music.play(query)
        if ok and self.display:
            # msg tipo "reproduciendo <cancion> de <artista>"
            song = msg.replace("reproduciendo", "").strip()
            self.display.song(song)
        return ToolResult(ok, msg)

    def pause_music(self, **_) -> ToolResult:
        if self.music is None:
            return ToolResult(False, "Spotify no está configurado")
        ok, msg = self.music.pause()
        return ToolResult(ok, msg)

    def next_music(self, **_) -> ToolResult:
        if self.music is None:
            return ToolResult(False, "Spotify no está configurado")
        ok, msg = self.music.next_track()
        return ToolResult(ok, msg)

    # ------------------------------------------------------------------
    # Esquema para function-calling del LLM (subconjunto principal)
    # ------------------------------------------------------------------
    def openai_schema(self) -> list[dict]:
        specs = {
            "web_search": ("Busca información en internet.",
                           {"query": {"type": "string"}}, ["query"]),
            "detect_objects": ("Mira por la cámara y describe qué objetos hay.", {}, []),
            "query_memory": ("Recupera recuerdos relevantes.",
                             {"query": {"type": "string"}}, ["query"]),
            "store_memory": ("Guarda algo importante en memoria.",
                             {"text": {"type": "string"},
                              "salience": {"type": "number"}}, ["text"]),
            "speak": ("Di algo en voz alta.",
                      {"text": {"type": "string"}}, ["text"]),
            "run_python": ("Ejecuta un cálculo en Python (sandbox).",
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
