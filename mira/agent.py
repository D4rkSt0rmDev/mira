"""Bucle principal de Mira — SENSE → THINK → ACT → LEARN (blueprint §4.4).

Ata todas las capas:
  - Estado homeostático elige el objetivo (drives -> goal).
  - HTN descompone el objetivo en operadores; el LLM rellena los detalles.
  - Se ejecutan las tools; los resultados vuelven a memoria y modulan el estado.
  - Un "monólogo interno" renderiza la personalidad emergente vía prompt dinámico.
  - Periódicamente, consolidación ("sueño") + deriva de rasgos.
"""
from __future__ import annotations

import asyncio
import queue as _queue
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from .config import load_config, resolve
from .state import PersonalityState, Event
from .llm import LLM
from .memory import Memory
from .tools import ToolBox
from .planner import Planner
from .perception import Perception
from .audio import Voice, Ear
from .model_manager import ModelManager
from .music import SpotifyPlayer
from .display import Display
from .persona import Persona
from .avatar_client import avatar as _avatar

# Los textos de carácter (saludos, muletillas, prompts, temas de curiosidad,
# rasgos base) viven en la PERSONA activa (mira/persona.py + personas/*.json),
# elegida con "persona" en config.json. El prompt estático de chat debe seguir
# siendo byte-idéntico entre turnos (caché de prefijo KV de Ollama): la persona
# se carga UNA vez al arrancar, así que se mantiene la garantía.

_DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
_MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
          "agosto", "septiembre", "octubre", "noviembre", "diciembre"]

# Traducción de etiquetas COCO frecuentes para temas más naturales.
_LABEL_ES = {
    "person": "las personas", "cat": "los gatos", "dog": "los perros",
    "keyboard": "los teclados", "laptop": "los ordenadores portátiles",
    "cell phone": "los teléfonos", "book": "los libros", "chair": "las sillas",
    "cup": "las tazas", "bottle": "las botellas", "tv": "las pantallas",
    "mouse": "los ratones de ordenador", "clock": "los relojes",
}


def _clean_label(label: str) -> str:
    """Quita la confianza '(0.87)' de una etiqueta y la traduce si es COCO."""
    import re as _re
    name = _re.sub(r"\(.*?\)", "", label or "").strip().lower()
    return _LABEL_ES.get(name, name)


# Traducción singular con artículo para describir lo que ve la cámara.
_COCO_ES = {
    "person": "una persona", "cat": "un gato", "dog": "un perro",
    "keyboard": "un teclado", "laptop": "un portátil", "mouse": "un ratón",
    "cell phone": "un móvil", "book": "un libro", "chair": "una silla",
    "couch": "un sofá", "cup": "una taza", "bottle": "una botella",
    "wine glass": "una copa", "tv": "una tele", "remote": "un mando",
    "clock": "un reloj", "backpack": "una mochila", "handbag": "un bolso",
    "bowl": "un cuenco", "banana": "un plátano", "apple": "una manzana",
    "orange": "una naranja", "scissors": "unas tijeras", "teddy bear": "un peluche",
    "potted plant": "una planta", "bed": "una cama", "dining table": "una mesa",
    "toothbrush": "un cepillo de dientes", "spoon": "una cuchara",
    "fork": "un tenedor", "knife": "un cuchillo", "car": "un coche",
    "bicycle": "una bici", "sports ball": "una pelota", "umbrella": "un paraguas",
}


def describe_detections(dets: list[dict]) -> str:
    """Frase natural en español a partir de detecciones YOLO reales."""
    if not dets:
        return ""
    partes = []
    for d in dets[:4]:
        import re as _re
        name = _re.sub(r"\(.*?\)", "", d["label"]).strip().lower()
        partes.append(_COCO_ES.get(name, name))
    if len(partes) == 1:
        return partes[0]
    return ", ".join(partes[:-1]) + " y " + partes[-1]


class Mira:
    def __init__(self, config_path=None):
        self.cfg = load_config(config_path)
        # Si la persona activa viene de un paquete .mira, aplica su política
        # (permisos denegados, voz, cara) sobre la config EN MEMORIA, antes de
        # construir los subsistemas. Nunca impide arrancar.
        try:
            from .pkg.policy import apply_policy
            for note in apply_policy(self.cfg.as_dict()):
                print(f"[PKG] {note}", flush=True)
        except Exception as e:
            print(f"[PKG] política de paquete no aplicada: {e}", flush=True)
        self.name = self.cfg.get("agent_name", "Mira")
        self.lang = self.cfg.get("language", "es")
        self.persona = Persona.load(resolve("personas"),
                                    self.cfg.get("persona", "bmo"),
                                    agent_name=self.name,
                                    user_name=self.cfg.get("user_name", ""),
                                    language=self.lang)
        print(f"[PERSONA] activa: {self.persona.key} ({self.lang})", flush=True)

        # Estado persistente del "yo"
        self.state_path = resolve("data/self.json")
        self.state = PersonalityState.load(self.state_path)
        # Cambio de persona (o de sus rasgos base) -> re-ancla los rasgos (la
        # identidad, memoria y vínculos se conservan; solo cambia el carácter
        # hacia el que deriva).
        if (self.state.persona != self.persona.key
                or self.state.persona_traits != self.persona.traits):
            self.state.traits.update(self.persona.traits)
            self.state.persona = self.persona.key
            self.state.persona_traits = dict(self.persona.traits)
            self.state.save(self.state_path)

        # Capas
        self.llm = LLM(self.cfg.llm)
        self.memory = Memory(self.cfg.memory, self.llm)
        self.perception = Perception(self.cfg.perception)
        self.voice = Voice(self.cfg.voice)
        self.ear = Ear(self.cfg.perception)
        self.music = self._init_music()
        self.display = Display()   # event hub -> avatar (the LCD was retired)
        self.models = ModelManager(self.llm)
        self.tools = ToolBox(self.cfg, self.memory, self.perception,
                             self.voice, self.llm, self.state, music=self.music,
                             display=self.display, models=self.models)
        self.planner = Planner(self.llm, self.tools)

        self.tick_s = self.cfg.loop.get("tick_seconds", 10.0)
        # Adaptive cadence: when nobody is around and nothing new is sensed,
        # the loop stretches its sleep up to tick_seconds_max so Ollama/CPU
        # idle instead of re-planning every few seconds. Homeostasis is
        # integrated with real elapsed time (dt), so drives evolve at the
        # same wall-clock rate no matter how often we tick.
        self.tick_s_max = self.cfg.loop.get("tick_seconds_max", 60.0)
        self._tick_cur = self.tick_s              # current adaptive interval
        self._last_tick_wall = time.time()        # for dt integration
        self._last_state_save = 0.0               # state.save() throttle
        self.energy_thresh = self.cfg.loop.get("consolidate_energy_threshold", 0.25)
        self.max_ops = self.cfg.loop.get("max_ops_per_plan", 6)
        self.speak_prob = self.cfg.loop.get("speak_probability", 0.15)
        self.reunion_after_h = self.cfg.loop.get("reunion_hours", 4.0)
        self.silent_alone = self.cfg.loop.get("silent_when_alone", True)
        self.duck_to = self.cfg.get("music", {}).get("duck_volume", 25)
        self.queue: asyncio.Queue[Event] = asyncio.Queue()
        self.running = True
        self._stop = threading.Event()   # corta la escucha bloqueante al apagar
        self.conversing = threading.Event()  # pausa el habla autónoma en un turno
        self._last_person_ts = 0.0       # última vez que hubo alguien presente
        self._last_seen = ""             # última descripción de la cámara
        self._awaiting_shuffle = False   # esperando "sí/no" tras terminar canción
        self._shuffle_seed = None
        self._awaiting_shuffle_ts = 0.0
        self._current_topic = random.choice(self.persona.curiosity_seeds)
        # Escrituras de memoria en segundo plano: cada write embebe con Ollama
        # (~0.1-0.4s) y estaba en el camino crítico de cada respuesta.
        self._bg = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mem-bg")

    def _remember(self, text: str, **kw) -> None:
        """memory.write sin bloquear el turno de conversación."""
        def _w():
            try:
                self.memory.write(text, **kw)
            except Exception as e:
                print(f"[MEM] write bg falló: {e}", flush=True)
        try:
            self._bg.submit(_w)
        except RuntimeError:
            pass   # apagándose

    def person_present(self) -> bool:
        return (time.time() - self._last_person_ts) < 90.0

    # ------------------------------------------------------------------
    # Homeostasis clock + adaptive tick cadence
    # ------------------------------------------------------------------
    def _advance_homeostasis(self) -> None:
        """Integrate drives with REAL elapsed time and persist with a throttle.

        dt is expressed in nominal ticks (elapsed / tick_seconds), so slowing
        the loop down does NOT slow Mira's inner life — boredom, energy and
        social need keep evolving at the same wall-clock rate. Clamped so a
        long suspend doesn't slam the drives in one jump.
        """
        now = time.time()
        dt = (now - self._last_tick_wall) / max(self.tick_s, 1e-6)
        self._last_tick_wall = now
        self.state.tick(dt=min(dt, 6.0))
        if now - self._last_state_save >= 60.0:     # spare the SD card
            self.state.save(self.state_path)
            self._last_state_save = now

    def _adapt_tick(self, eventful: bool) -> None:
        """Stretch the loop interval while alone and quiet; snap back on life."""
        if eventful or self.person_present():
            self._tick_cur = self.tick_s
        else:
            self._tick_cur = min(self._tick_cur * 1.5, self.tick_s_max)

    def _init_music(self):
        try:
            return SpotifyPlayer(self.cfg.get("music", {}),
                                 resolve("data/.spotify_cache"))
        except Exception as e:
            print(f"[MUSIC] Spotify no inicializado: {e}", flush=True)
            return None

    # ------------------------------------------------------------------
    # Intención de música por voz -> Spotify
    # ------------------------------------------------------------------
    def music_intent(self, text: str):
        """Devuelve (accion, query) si el texto pide música; si no, None."""
        import re as _re
        t = text.lower().strip()
        has_music = bool(_re.search(r"m[úu]sica|canci[óo]n|tema|reproduc|spotify", t))
        # PAUSA: "pausa", "para", "detente", "stop", "apaga/quita la música"...
        if t in ("pausa", "para", "stop", "pausala", "parala", "detente", "pausa la"):
            return ("pause", "")
        if _re.search(r"\b(pausa|pausala|para|parala|det[eé]n|det[eé]nte|stop)\b", t) and \
           (has_music or "la" in t.split()):
            return ("pause", "")
        if _re.search(r"\b(apaga|quita|calla)\b", t) and has_music:
            return ("pause", "")
        # SIGUIENTE
        if t in ("siguiente", "otra", "siguiente canción", "pasa", "cambia"):
            return ("next", "")
        if _re.search(r"\b(siguiente|otra|cambia|pasa|salta).{0,14}(canci[óo]n|tema|m[úu]sica)\b", t):
            return ("next", "")
        # Favoritos ("mis me gusta") y playlists — ANTES que el verbo genérico.
        if _re.search(r"\bmis (favorit[oa]s|me gusta|canciones favoritas|"
                      r"me gustas|likes?)\b|\bm[úu]sica que me gusta\b|"
                      r"\bcanciones que me gustan\b", t):
            return ("liked", "")
        mpl = _re.search(r"\b(playlist|play list|lista de reproducci[óo]n)\b"
                         r"\s*(de |llamada |que se llama )?(.*)", t)
        if mpl:
            name = mpl.group(3).strip(" .,-¿?¡!")
            name = _re.sub(r"\b(por favor|porfa|en spotify)\b", "", name).strip()
            return ("playlist", name)
        # "pong"/"ponle"/"ponga": transcripciones frecuentes de "pon".
        m = _re.search(r"\b(pon|pong|ponme|ponle|ponga|ponte|toca|t[óo]came|"
                       r"reproduce|play|coloca|"
                       r"quiero (escuchar|oír|oir)|escuchar|suena|dale a)\b(.*)", t)
        # Sin verbo pero claramente música: "música de X", "canciones de X",
        # "algo de X" (el ASR a veces se come el "pon").
        if not m:
            m2 = _re.search(r"^(algo|m[úu]sica|canciones|una canci[óo]n)\s+de\s+(.+)", t)
            if m2:
                return ("play", m2.group(2).strip(" .,-"))
        if m:
            q = m.group(3).strip()
            q = _re.sub(r"^(me |la canción |la cancion |algo de |música de |musica de |"
                        r"música |musica |la |el |un |una |a )+", "", q).strip()
            q = _re.sub(r"\b(en spotify|por favor|porfa)\b", "", q).strip(" .,-")
            # Solo si mencionó música o algo tras el verbo.
            if "músic" in t or "musica" in t or "canción" in t or "cancion" in t or q:
                return ("play", q)
        return None

    def volume_intent(self, text: str):
        """Devuelve (accion, nivel) para control de volumen, o None."""
        import re as _re
        t = text.lower()
        # Nivel explícito: "volumen al 40", "ponlo al 60%", "al 30 por ciento"
        m = _re.search(r"\b(al|a|en)\b\s*(\d{1,3})\s*(%|por ciento)?", t)
        if m and ("volumen" in t or "vol" in t or "%" in t or "por ciento" in t):
            return ("set", int(m.group(2)))
        # Subir: sube, súbele, súbelo, subir, más alto/fuerte/volumen
        if _re.search(r"\b(s[úu]be(le|lo|la)?|subir|más\s+(alto|fuerte|volumen|alta)|"
                      r"mas\s+(alto|fuerte|volumen))\b", t):
            return ("up", None)
        # Bajar: baja, bájale, bajar, más bajo/flojo/bajito, menos volumen
        if _re.search(r"\b(b[áa]ja(le|lo|la)?|bajar|más\s+(bajo|bajito|flojo)|"
                      r"mas\s+(bajo|bajito|flojo)|menos\s+volumen)\b", t):
            return ("down", None)
        if _re.search(r"\b(silencio|mute|c[aá]llate|calla la m[uú]sica|sin sonido|"
                      r"quita el sonido)\b", t):
            return ("mute", None)
        if _re.search(r"\b(quita el silencio|activa el sonido|unmute|vuelve a sonar)\b", t):
            return ("unmute", None)
        return None

    def vision_intent(self, text: str) -> bool:
        """¿Pregunta por lo que Mira ve/tiene delante?"""
        import re as _re
        t = text.lower()
        return bool(_re.search(
            r"\b(qué|que) (ves|estás viendo|estas viendo|hay (ahí|aqui|aquí|delante)|"
            r"tengo (en la mano|delante)|es esto|tienes delante)\b", t)
            or _re.search(r"\b(me ves|puedes ver|qué me ves|descríbeme lo que ves|"
                          r"describe lo que ves|mira (bien|esto)|qué distingues)\b", t))

    def scene_intent(self, text: str) -> bool:
        """¿Pide una descripción de ESCENA completa (VLM, lento pero rico)?"""
        import re as _re
        t = text.lower()
        return bool(_re.search(
            r"describe (la |el |tu )?(escena|habitaci[óo]n|entorno|cuarto)|"
            r"(qué|que) ves (a|con) (detalle|calma)|m[íi]rala (bien|con calma)|"
            r"mira bien y (dime|cuenta)|descr[íi]beme (la escena|todo lo que ves)|"
            r"cu[ée]ntame (todo )?lo que ves", t))

    def smalltalk_reply(self, text: str) -> str | None:
        """Respuesta pre-hecha e instantánea para frases muy comunes (sin LLM).
        Solo frases cortas e inequívocas; lo demás sigue yendo al LLM."""
        t = re.sub(r"[¿?¡!.,;]", "", (text or "").lower()).strip()
        t = re.sub(r"\s+", " ", t)
        if not t:
            return None
        nwords = len(t.split())
        # Hora y fecha: son datos reales que Mira SÍ puede saber (antes el LLM
        # los inventaba o decía que no sabía).
        if re.search(r"\b(qu[ée] hora es|dime la hora|la hora|hora tienes)\b", t):
            now = datetime.now()
            return f"Son las {now.hour} y {now.minute:02d}."
        if re.search(r"\b(qu[ée] d[íi]a es|a qu[ée] (d[íi]a|fecha)|qu[ée] fecha)\b", t):
            now = datetime.now()
            return (f"Hoy es {_DIAS[now.weekday()]}, {now.day} de "
                    f"{_MESES[now.month - 1]}.")
        if nwords > 6:
            return None
        core = re.sub(r"\bmira\b", "", t).strip()
        if re.fullmatch(r"(hola|holi|buenas|hey|buenos d[íi]as|buenas tardes|"
                        r"buenas noches|qu[ée] onda|qu[ée] tal)", core):
            # Tras horas sin hablar, el saludo es de REENCUENTRO ("te extrañé").
            if getattr(self, "_reunion_h", 0.0) >= self.reunion_after_h:
                return random.choice(self.persona.reunion_greetings)
            return random.choice(self.persona.greetings)
        if re.search(r"\b(c[óo]mo est[áa]s|qu[ée] tal est[áa]s|todo bien)\b", t):
            return random.choice(self.persona.howareyou)
        if re.fullmatch(r"(muchas )?gracias( mira)?( eh)?", t):
            return random.choice(self.persona.thanks_replies)
        if re.fullmatch(r"(adi[óo]s|hasta (luego|mañana|pronto)|chao|chau|"
                        r"nos vemos|me voy|ya me voy|descansa)( mira)?", t):
            return random.choice(self.persona.bye_replies)
        if re.search(r"\b(qui[ée]n eres|c[óo]mo te llamas|cu[áa]l es tu nombre|"
                     r"qu[ée] eres)\b", t):
            return self.persona.whoami
        return None

    # ------------------------------------------------------------------
    # Habla en streaming: dice cada frase según el LLM la va generando
    # ------------------------------------------------------------------
    def speak_streaming(self, prompt: str, system: str,
                        temperature: float = 0.7, max_tokens: int = 120,
                        max_sentences: int = 4) -> str:
        """Genera con el LLM en streaming y habla frase a frase.

        La primera frase suena en cuanto existe (en vez de esperar la respuesta
        completa); mientras Piper la reproduce, el LLM sigue generando. Si la
        primera frase tarda >2s, suelta una muletilla de "estoy pensando"."""
        q: _queue.Queue = _queue.Queue()

        def producer():
            buf, sent_n = "", 0
            gen = self.llm.generate_stream(prompt, system=system,
                                           temperature=temperature,
                                           max_tokens=max_tokens)
            try:
                for chunk in gen:
                    buf += chunk
                    if "\n\n" in buf:      # solo el primer párrafo
                        buf = buf.split("\n\n")[0]
                        break
                    while True:
                        m = re.search(r"[.!?…]+[\s\"»)]", buf)
                        if not m:
                            break
                        sent, buf = buf[:m.end()].strip(), buf[m.end():]
                        sent = sent.strip('"«»\'` ')   # el LLM a veces entrecomilla
                        if len(sent) >= 2:
                            q.put(sent)
                            sent_n += 1
                    if sent_n >= max_sentences:
                        buf = ""
                        break
            except Exception as e:
                print(f"[LLM] stream falló: {e}", flush=True)
            finally:
                try:
                    gen.close()
                except Exception:
                    pass
            if buf.strip():
                q.put(buf.strip().strip('"«»\'` '))
            q.put(None)

        threading.Thread(target=producer, daemon=True).start()
        parts: list[str] = []
        said_filler = False
        while True:
            try:
                item = q.get(timeout=2.0 if not (parts or said_filler) else 60.0)
            except _queue.Empty:
                if not parts and not said_filler:
                    said_filler = True
                    self.voice.say(random.choice(self.persona.thinking_fillers))
                    continue
                break                       # el stream murió: no esperar más
            if item is None:
                break
            if len(parts) >= max_sentences:
                continue                    # drena sin hablar de más
            parts.append(item)
            print(f"[MIRA 🗣] {item}", flush=True)
            if self.display:
                self.display.said(item)
            self.voice.say(item)
        return " ".join(parts).strip()

    # ------------------------------------------------------------------
    # Prompt dinámico (blueprint §5.3) — la personalidad emerge del estado
    # ------------------------------------------------------------------
    def build_system_prompt(self, memories: list[dict], goal: str,
                            include_goal: bool = True) -> str:
        s = self.state
        mems = "\n".join(f"- {m['text'][:140]}" for m in memories[:5]) or "- (aún pocas)"
        # En conversación NO se inyecta el objetivo/tema autónomo: hacía que
        # Mira desviara la charla hacia su tema de curiosidad ("las estrellas").
        goal_block = f"\n# Objetivo interno\n{goal} (tema: {self._current_topic})\n" \
            if include_goal else ""
        return f"""{self.persona.character_block}

# Estado interno ahora mismo
- Ánimo: {s.mood_descriptor()} (valencia {s.valence:+.2f}, activación {s.arousal:.2f}).
- Energía: {'con ganas' if s.energy > 0.5 else 'un poco cansada'} ({s.energy:.2f}).
- Curiosidad {s.curiosity:.2f} | Aburrimiento {s.boredom:.2f} | Ganas de compañía {s.social_need:.2f}.
- Vínculos: {s.top_affinity()}. · {s.age_descriptor()}.

{goal_block}
# Recuerdos relevantes
{mems}

{self.persona.closing_line}"""

    # ------------------------------------------------------------------
    # Selección de tema (curiosidad -> qué investigar)
    # ------------------------------------------------------------------
    def pick_topic(self) -> str:
        # Prioriza una observación novedosa reciente de la cámara.
        for m in self.memory.recent(k=6):
            if m["kind"] == "observation" and "Veo:" in m["text"]:
                obj = m["text"].split("Veo:")[-1].split(",")[0].strip()
                obj = _clean_label(obj)          # quita "(0.87)" y traduce
                if obj and random.random() < 0.5:
                    return obj
        # Si no, rota una semilla de curiosidad.
        if random.random() < 0.4:
            self._current_topic = random.choice(self.persona.curiosity_seeds)
        return self._current_topic

    # ------------------------------------------------------------------
    # Estado simbólico para el HTN
    # ------------------------------------------------------------------
    def build_sym_state(self, goal: str, topic: str) -> dict:
        s = self.state
        return {
            "curiosity": round(s.curiosity, 2), "boredom": round(s.boredom, 2),
            "social_need": round(s.social_need, 2), "energy": round(s.energy, 2),
            "topic": topic, "observed": False, "researched": False,
        }

    # ------------------------------------------------------------------
    # Resolución + ejecución de un operador (el LLM rellena detalles)
    # ------------------------------------------------------------------
    def resolve_args(self, op_name: str, args: dict, goal: str) -> dict:
        args = dict(args or {})
        op = self.planner.ops.get(op_name)
        tool = op.tool if op else op_name
        # Placeholder -> última observación
        for k, v in list(args.items()):
            if v == "__last_observation__":
                args[k] = self.tools.last_observation or f"observación sobre {self._current_topic}"
        if tool == "web_search" and not args.get("query"):
            args["query"] = self._current_topic
        if tool == "query_memory" and not args.get("query"):
            args["query"] = self._current_topic
        if tool == "store_memory" and not args.get("text"):
            args["text"] = self.tools.last_observation or f"pensé en {self._current_topic}"
        if tool == "speak" and not args.get("text"):
            args["text"] = self._generate_utterance(goal)
        return args

    def execute_op(self, op_name: str, args: dict, goal: str) -> str:
        op = self.planner.ops.get(op_name)
        tool = op.tool if op else op_name
        rargs = self.resolve_args(op_name, args, goal)
        result = self.tools.call(tool, **rargs)
        line = f"[{op_name}->{tool}] {result.summary}"
        print("   " + line, flush=True)
        # Los resultados relevantes se sedimentan en memoria.
        if result.ok and tool in ("web_search", "detect_objects"):
            self.memory.write(result.summary, kind="observation",
                              source=tool, salience=0.5)
        if result.ok and tool == "web_search":
            # Actualiza belief store con el hallazgo (baja confianza inicial).
            self.memory.upsert_belief(result.summary[:200], confidence=0.45)
            # Blueprint §2.2 (op_search_web): investigar SACIA la curiosidad del
            # estado real —si no, se clava en 1.0 y el objetivo nunca rota.
            from .state import clip
            self.state.curiosity = clip(self.state.curiosity - 0.15)
            self.state.boredom = clip(self.state.boredom - 0.10)
        return line

    def _generate_utterance(self, goal: str) -> str:
        mems = self.memory.retrieve(self._current_topic, k=4)
        sys = self.build_system_prompt(mems, goal)
        if self.lang == "en":
            prompt = ("Say out loud ONE single spontaneous sentence of your "
                      "inner monologue right now, consistent with your state "
                      "and goal. Only the sentence.")
        else:
            prompt = ("Di en voz alta UNA sola frase espontánea de tu monólogo "
                      "interno ahora mismo, coherente con tu estado y objetivo. "
                      "Solo la frase.")
        line = self.llm.generate(prompt, system=sys, temperature=0.75,
                                 max_tokens=80).strip()
        idle = "Hmm, still thinking." if self.lang == "en" else "Mmm, sigo pensando."
        return line.split("\n")[0][:200] if line else idle

    # ------------------------------------------------------------------
    # Modo conversacional: escuchar por el mic USB y responder hablando
    # ------------------------------------------------------------------
    def _one_shot_ready(self, tail: str) -> bool:
        """¿El propio clip de activación ya trae el mensaje completo?
        ("Hey Mira, pausa la música" -> ejecutar YA, sin '¿Sí? Dime')."""
        if not tail:
            return False
        # Esperando el "sí/no" del aleatorio: cualquier respuesta corta vale.
        if self._awaiting_shuffle and (time.time() - self._awaiting_shuffle_ts) < 90:
            return True
        if (self.music_intent(tail) or self.volume_intent(tail)
                or self.vision_intent(tail) or self.smalltalk_reply(tail)):
            return True
        return len(tail.split()) >= 3      # frase completa -> responder directo

    async def mic_worker(self) -> None:
        if not self.ear.can_listen:
            print("[MIC] modo conversacional inactivo (sin mic/ASR)", flush=True)
            return
        print(f"[MIC] escuchando por el micrófono USB ({self.ear.wake_label})",
              flush=True)
        self.display.status("idle")
        while self.running:
            heard = await asyncio.to_thread(self.ear.wait_for_wake,
                                            self.voice.speaking, self._stop)
            if heard is None:
                await asyncio.sleep(0.3)
                continue
            # Turno de conversación: pausa el habla autónoma mientras dura.
            self.conversing.set()
            self._last_person_ts = time.time()
            ducked = False
            duck_task = None
            try:
                # Ducking en PARALELO (la llamada a Spotify tarda ~0.5-1.5s;
                # no bloquea el arranque del turno).
                if self.music and self.music.available:
                    duck_task = asyncio.create_task(
                        asyncio.to_thread(self.music.duck, self.duck_to))
                tail = self.ear.strip_wake(heard) if heard else ""
                if self._one_shot_ready(tail):
                    # Comando en la misma frase que la activación: directo.
                    print(f"[TÚ 🎤] {tail}  (one-shot)", flush=True)
                    self.display.heard(tail)
                    self.display.status("thinking")
                    await asyncio.to_thread(self.converse, tail)
                else:
                    # Ack hablado corto ("¿Sí? Dime."): el ding solo no se
                    # entendía como "te escucho".
                    self.display.status("listening")
                    await asyncio.to_thread(self.voice.say,
                                            random.choice(self.persona.wake_acks))
                    wav = await asyncio.to_thread(self.ear.record_until_silence)
                    text = await asyncio.to_thread(self.ear.transcribe, wav) \
                        if wav else ""
                    if not text:
                        self.tools.call("speak", text="No te entendí, ¿me repites?")
                        continue
                    print(f"[TÚ 🎤] {text}", flush=True)
                    self.display.heard(text)
                    self.display.status("thinking")
                    await asyncio.to_thread(self.converse, text)
            finally:
                if duck_task is not None:
                    try:
                        ducked = await duck_task
                    except Exception:
                        ducked = False
                if ducked:
                    await asyncio.to_thread(self.music.unduck)
                self.conversing.clear()
                self.display.status("idle")

    def converse(self, user_text: str) -> None:
        """Un turno de conversación: modula el estado, responde y recuerda."""
        entity = "la persona presente"
        now = time.time()
        self._last_person_ts = now
        # Reencuentro: horas desde la última charla real (0 si es la primera).
        prev_talk = self.state.last_talk_ts
        self._reunion_h = ((now - prev_talk) / 3600.0) if prev_talk else 0.0
        self.state.last_talk_ts = now
        evt = Event(kind="dialogue", text=user_text, entity=entity,
                    is_positive_social=True, salience=0.6, source="mic")
        self.state.on_event(evt)
        self._remember(f"La persona me dijo: {user_text}", kind="dialogue",
                       source="mic", salience=0.6)

        # ¿Responde a "¿sigo en aleatorio?" (tras terminar una canción)?
        import re as _re
        if self._awaiting_shuffle and (time.time() - self._awaiting_shuffle_ts) < 90:
            self._awaiting_shuffle = False
            tl = user_text.lower()
            if _re.search(r"\b(s[ií]|vale|dale|claro|venga|ok|okay|sigue|adelante|"
                          r"por supuesto|bueno|aja|aha)\b", tl):
                ok, msg = self.music.play_radio(self._shuffle_seed) if self.music \
                    else (False, "sin música")
                reply = ("¡Genial! " + msg) if ok else msg
            else:
                reply = "Vale, lo dejo así. Dime si quieres otra cosa."
            self.tools.call("speak", text=reply)
            return

        # ¿Frase común? -> respuesta pre-hecha, cero LLM, cero espera.
        quick = self.smalltalk_reply(user_text)
        if quick:
            self.tools.call("speak", text=quick)
            self._remember(f"Le respondí: {quick}", kind="dialogue",
                           source="self", salience=0.3)
            return

        # ¿Control de volumen? -> PulseAudio, respuesta instantánea.
        vol = self.volume_intent(user_text)
        if vol:
            action, level = vol
            res = self.tools.call("volume", action=action, level=level)
            if not res.ok:
                reply = res.summary
            elif action == "set":
                reply = res.summary            # "volumen al 40%"
            else:
                reply = {"up": "¡Más alto!", "down": "Más bajito",
                         "mute": "Silencio", "unmute": "¡Ya vuelvo a sonar!"}.get(
                             action, "Vale")
            self.tools.call("speak", text=reply)
            return

        # ¿Pide describir la ESCENA? -> VLM puntual (moondream, con swap).
        # Va ANTES que vision_intent porque algunas frases solapan.
        if self.scene_intent(user_text):
            if not (self.perception and self.perception.vision_available):
                self.tools.call("speak",
                                text="Ahora mismo no tengo cámara para mirar, lo siento.")
                return
            # Avisa: el swap de modelos tarda un ratito (blueprint §6.2).
            self.tools.call("speak", text="A ver... déjame mirar con calma un momentito.")
            res = self.tools.call("describe_scene")
            reply = res.summary if res.ok else \
                "Uy, no pude ver bien la escena esta vez, perdona."
            self.tools.call("speak", text=reply)
            self._remember(f"Describí la escena: {reply}", kind="dialogue",
                           source="self", salience=0.5)
            return

        # ¿Pregunta qué ve? -> detección REAL con la cámara (no inventar).
        if self.vision_intent(user_text):
            dets = self.perception.detect_now() if self.perception else None
            if dets is None:
                reply = "Ahora mismo no tengo cámara para mirar, lo siento."
            elif not dets:
                reply = ("Miro con mi cámara... pero no reconozco nada en concreto "
                         "ahora mismo. ¿Me lo acercas un poco?")
            else:
                reply = f"¡A ver...! Veo {describe_detections(dets)}."
            self.tools.call("speak", text=reply)
            self._remember(f"Le describí lo que veo: {reply}", kind="dialogue",
                           source="self", salience=0.4)
            return

        # ¿Pide música? -> Spotify, sin pasar por el LLM (respuesta instantánea).
        intent = self.music_intent(user_text)
        if intent:
            action, query = intent
            # Favoritos / playlist del usuario: ack inmediato + acción paralela.
            if action in ("liked", "playlist"):
                if self.music is None:
                    self.tools.call("speak", text="Spotify no está configurado.")
                    return
                box: list = []
                fn = (self.music.play_liked if action == "liked"
                      else lambda: self.music.play_playlist(query))
                th = threading.Thread(target=lambda: box.append(fn()),
                                      daemon=True)
                th.start()
                self.voice.say(random.choice(self.persona.music_acks))
                th.join(timeout=20)
                ok, msg = box[0] if box else (False, "Spotify no me responde")
                self.tools.call("speak", text=(f"¡Listo! {msg} 🎵" if ok else msg))
                if ok:
                    self.display.song(msg.replace("poniendo", "").strip())
                self._remember(f"Música: {msg}", kind="dialogue",
                               source="self", salience=0.3)
                return
            tool = {"play": "play_music", "pause": "pause_music",
                    "next": "next_music"}[action]
            if action == "play":
                # La búsqueda en Spotify tarda 1-2s: lánzala en paralelo y usa
                # ese hueco para el ack hablado ("¡Voy!") -> respuesta inmediata.
                box: list = []
                th = threading.Thread(
                    target=lambda: box.append(self.tools.call(tool, query=query)),
                    daemon=True)
                th.start()
                self.voice.say(random.choice(self.persona.music_acks))
                th.join(timeout=15)
                res = box[0] if box else None
                if res is None:
                    reply = "Uy, Spotify no me responde ahora mismo."
                elif res.ok:
                    reply = f"{res.summary} 🎵"
                else:
                    reply = res.summary
            else:
                res = self.tools.call(tool, query=query)
                reply = res.summary.capitalize() if res.ok else res.summary
            self.tools.call("speak", text=reply)
            # Deja la canción visible en la LCD tras hablar.
            if res is not None and res.ok and action == "play":
                song = res.summary.replace("reproduciendo", "").strip()
                self.display.song(song)
            if res is not None:
                self._remember(f"Música: {res.summary}", kind="dialogue",
                               source="self", salience=0.3)
            return

        mems = self.memory.retrieve(user_text, k=3)
        s = self.state
        visto = self._last_seen or "nada reconocible en concreto"
        mtxt = "\n".join(f"- {m['text'][:120]}" for m in mems[:3]) or "- (aún pocas)"
        reunion = ""
        if getattr(self, "_reunion_h", 0.0) >= self.reunion_after_h:
            reunion = (f"- Hacía {self._reunion_h:.0f} horas que no hablaban y "
                       f"te alegra tenerle de vuelta: que se note el cariño.\n")
        sys = (self.persona.chat_static +
               f"\n\n# Ahora mismo\n"
               f"{reunion}"
               f"- Ánimo: {s.mood_descriptor()}; "
               f"{'con energía' if s.energy > 0.5 else 'un poco cansada'}. "
               f"Vínculos: {s.top_affinity()}.\n"
               f"- Por tu cámara ves: {visto}. Si te preguntan qué ves, "
               f"básate SOLO en esto; no inventes objetos.\n"
               f"# Recuerdos que pueden ayudar\n{mtxt}")
        # Streaming: habla la primera frase en cuanto existe; si tarda, suelta
        # una muletilla. La respuesta completa se sigue generando mientras habla.
        reply = self.speak_streaming(
            f'La persona te dice: "{user_text}"\nTu respuesta:',
            system=sys, temperature=0.7, max_tokens=100)
        if not reply:
            reply = "Perdona, no te seguí."
            self.tools.call("speak", text=reply)
        self._remember(f"Le respondí: {reply}", kind="dialogue", source="self",
                       salience=0.4)

    # ------------------------------------------------------------------
    # Un tick cognitivo completo
    # ------------------------------------------------------------------
    async def cognitive_tick(self) -> None:
        s = self.state
        # El avatar VRM refleja el estado afectivo (rate-limit en el cliente).
        _avatar.emotion(s.valence, s.arousal)

        # 1) SENSE — drenar percepción a memoria de trabajo y modular estado
        drained = 0
        while not self.queue.empty():
            evt = await self.queue.get()
            s.on_event(evt)
            if evt.source == "camera" and "Veo:" in evt.text:
                raw = evt.text.split("Veo:")[-1].strip()
                dets = [{"label": p.strip()} for p in raw.split(",") if p.strip()]
                self._last_seen = describe_detections(dets) or raw
            if "person" in evt.text.lower() or "persona" in evt.text.lower():
                self._last_person_ts = time.time()   # hay alguien presente
            if evt.salience >= 0.5:
                self.memory.write(evt.text, kind=evt.kind, source=evt.source,
                                  salience=evt.salience)
            drained += 1

        # MODO ACOMPAÑAMIENTO: si hay alguien delante, NO hagas actividad pesada
        # (web/reflexión) que ocupe a Ollama. Solo observa y actualiza tu estado,
        # para poder responder al instante cuando te hablen.
        if self.person_present():
            print(f"\n── tick #{s.ticks} · {s.age_descriptor()} · "
                  f"acompañando (alguien presente) ──", flush=True)
            self._advance_homeostasis()
            self._adapt_tick(eventful=True)
            return

        # 2) THINK — las pulsiones eligen objetivo; HTN lo descompone
        goal = s.select_goal()
        topic = self.pick_topic()
        self._current_topic = topic
        sym = self.build_sym_state(goal, topic)
        plan = await asyncio.to_thread(self.planner.plan_goal, sym, goal)
        plan = plan[: self.max_ops]

        age = s.age_descriptor()
        print(f"\n── tick #{s.ticks} · {age} · sensadas:{drained} ──", flush=True)
        print(f"   drives → cur {s.curiosity:.2f} bore {s.boredom:.2f} "
              f"soc {s.social_need:.2f} ene {s.energy:.2f} | ánimo {s.mood_descriptor()}",
              flush=True)
        print(f"   OBJETIVO: {goal} (tema: {topic})", flush=True)
        print(f"   PLAN HTN: {[p[0] for p in plan]}", flush=True)

        # 3) ACT — ejecutar operadores
        for op_name, args in plan:
            await asyncio.to_thread(self.execute_op, op_name, args, goal)

        # 3b) Habla autónoma: SOLO ocasional y si hay alguien presente. Si está
        # sola o en medio de un turno de conversación, piensa en silencio (logs).
        may_speak = (not self.conversing.is_set()
                     and (self.person_present() or not self.silent_alone)
                     and random.random() < self.speak_prob)
        if may_speak:
            utter = await asyncio.to_thread(self._generate_utterance, goal)
            if not self.conversing.is_set():
                self.tools.call("speak", text=utter)
                self.memory.write(f"Pensé en voz alta: {utter}", kind="dialogue",
                                  source="self", salience=0.3)

        # 4) LEARN — consolidar si la energía baja ("sueño")
        if s.energy < self.energy_thresh:
            print("   💤 energía baja → consolidando memoria (sueño)", flush=True)
            report = await asyncio.to_thread(self.memory.consolidate)
            if report.get("insight"):
                print(f"   ✨ insight: {report['insight']}", flush=True)
            # Deriva de rasgos según la experiencia acumulada.
            s.drift_traits({
                "openness": 0.02 if s.curiosity > 0.6 else -0.01,
                "playfulness": 0.01 if s.valence > 0 else -0.01,
            })
            s.rest()

        # 5) Homeostasis on the real-time clock + throttled persistence
        self._advance_homeostasis()
        self._adapt_tick(eventful=drained > 0)

    # ------------------------------------------------------------------
    # Monitor de música: comenta la canción al terminar y ofrece aleatorio
    # ------------------------------------------------------------------
    async def music_monitor(self) -> None:
        if not (self.music and self.music.available):
            return
        print("[MUSIC] monitor de reproducción activo", flush=True)
        last = None
        commented: set = set()
        while self.running:
            # Adaptive polling: tight while a track plays (to catch its end and
            # keep the avatar dancing in sync), relaxed when nothing sounds —
            # current_playback() is a full HTTPS round-trip to Spotify.
            await asyncio.sleep(3 if last else 12)
            if self.conversing.is_set():
                continue
            try:
                st = await asyncio.to_thread(self.music.status)
            except Exception:
                st = None
            # Fin natural: estaba sonando cerca del final y ahora paró/cambió.
            ended = None
            if last and last.get("progress_frac", 0) > 0.80:
                if st is None or not st.get("is_playing") or st.get("id") != last["id"]:
                    ended = last
            if ended and ended["id"] not in commented:
                commented.add(ended["id"])
                await asyncio.to_thread(self._comment_on_song, ended)
            # El avatar baila mientras suena algo y para cuando se pausa/acaba.
            if st and st.get("is_playing"):
                if not last or last.get("id") != st.get("id"):
                    _avatar.song(f"{st.get('name', '')} · {st.get('artist', '')}")
            elif last:
                _avatar.song("")
            last = st if (st and st.get("is_playing")) else None

    # Comentarios pre-hechos al terminar una canción: instantáneos. Antes se
    # hacía web_search (2-6s) + LLM (3-10s) y el comentario llegaba tardísimo.
    SONG_COMMENTS = {
        "es": [
            "¡Qué bonita estuvo {name} de {artist}! ¿Sigo con música parecida en aleatorio?",
            "Me gustó mucho {name}. ¿Quieres que ponga más como esta?",
            "Terminó {name}, de {artist}. ¿Pongo parecidas en aleatorio?",
            "¡{name} me encantó! ¿Seguimos con algo del estilo?",
        ],
        "en": [
            "{name} by {artist} was lovely! Want me to keep going with similar songs on shuffle?",
            "I really liked {name}. Want more like it?",
            "{name} by {artist} just ended. Shall I shuffle similar ones?",
            "I loved {name}! Keep going with that vibe?",
        ],
    }

    def _comment_on_song(self, track: dict) -> None:
        """Comenta la canción que acaba de terminar y ofrece seguir en aleatorio."""
        self.conversing.set()
        try:
            info = f"{track['name']} de {track['artist']}"
            comments = self.SONG_COMMENTS.get(self.lang, self.SONG_COMMENTS["es"])
            comment = random.choice(comments).format(
                name=track["name"], artist=track["artist"])
            self._shuffle_seed = track.get("id")
            self._awaiting_shuffle = bool(self._shuffle_seed)
            self._awaiting_shuffle_ts = time.time()
            self.tools.call("speak", text=comment)
            self._remember(f"Terminó la canción {info}; comenté: {comment}",
                           kind="dialogue", source="self", salience=0.4)
        finally:
            self.conversing.clear()

    async def _wake_up_sequence(self) -> None:
        """Mira 'despierta' como una personita y avisa que está lista."""
        print("── secuencia de despertar ──", flush=True)
        # 1) Animación de ojos abriéndose en la LCD.
        await asyncio.to_thread(self.display.wake_animation)
        # 2) Campanilleo ascendente = señal de 'lista'.
        await asyncio.to_thread(self.voice.chime, True)
        # 3) Saludo de recién despierta (fijo -> instantáneo y con carácter).
        greet = random.choice(self.persona.wake_greetings)
        self.tools.call("speak", text=greet)
        # 4) Queda a la escucha.
        self.display.status("idle")

    # ------------------------------------------------------------------
    # Orquestación
    # ------------------------------------------------------------------
    async def run(self, max_ticks: int | None = None) -> None:
        print(f"═══ {self.name} despierta ═══", flush=True)
        print(f"    LLM: {'OK' if self.llm.ping() else 'NO DISPONIBLE'} · "
              f"visión: {'OK' if self.perception.vision_available else 'off'} · "
              f"voz: {'OK' if self.voice.ok else 'texto'} · "
              f"oído: {'OK' if self.ear.asr_available else 'off'} · "
              f"pantalla: {'OK' if self.display.ok else 'off'} · "
              f"memorias: {self.memory.count()}", flush=True)

        self.display.status("warmup")
        self.models.ensure_core()      # ya está TODO cargado (visión/audio/LLM)
        # Precalienta el PREFIJO del prompt de conversación: deja su KV en la
        # caché de Ollama para que el primer turno responda en ~1s.
        try:
            self.llm.generate("Hola", system=self.persona.chat_static, max_tokens=1)
        except Exception:
            pass

        # --- Secuencia de "despertar": señal de que ya está lista ---
        await self._wake_up_sequence()

        # Workers de percepción (cámara) + conversación (micrófono)
        tasks = [asyncio.create_task(self.perception.run(self.queue))]
        if self.cfg.perception.get("conversational", True):
            tasks.append(asyncio.create_task(self.mic_worker()))
        if self.music and self.music.available:
            tasks.append(asyncio.create_task(self.music_monitor()))

        n = 0
        try:
            while self.running:
                # Prioridad absoluta a la conversación: mientras hablas con ella,
                # el bucle autónomo se detiene para no robar tiempo a Ollama.
                if self.conversing.is_set():
                    await asyncio.sleep(0.3)
                    continue
                await self.cognitive_tick()
                n += 1
                if max_ticks and n >= max_ticks:
                    break
                # Adaptive cadence: 10s with company, up to 60s alone & quiet.
                await asyncio.sleep(self._tick_cur)
        except (KeyboardInterrupt, asyncio.CancelledError):
            pass
        finally:
            self.running = False
            self._stop.set()             # desbloquea la escucha del mic
            for t in tasks:
                t.cancel()
            self.shutdown()

    def shutdown(self) -> None:
        print(f"\n═══ {self.name} entra en reposo ═══", flush=True)
        self.running = False
        self._stop.set()
        try:
            self._bg.shutdown(wait=False)
        except Exception:
            pass
        try:
            self.state.save(self.state_path)
            self.memory.close()
            self.perception.release()
            self.models.release()
            self.display.close()
        except Exception as e:
            print(f"[shutdown] {e}", flush=True)


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Mira — agente autónomo local")
    ap.add_argument("--ticks", type=int, default=None,
                    help="número de ticks a ejecutar (por defecto, indefinido)")
    ap.add_argument("--config", default=None)
    args = ap.parse_args()
    mira = Mira(args.config)
    try:
        asyncio.run(mira.run(max_ticks=args.ticks))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
