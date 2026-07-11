"""Mira's main loop — SENSE → THINK → ACT → LEARN (blueprint §4.4).

Ties all the layers together:
  - Homeostatic state picks the goal (drives -> goal).
  - HTN decomposes the goal into operators; the LLM fills in the details.
  - Tools are executed; results flow back into memory and modulate the state.
  - An "inner monologue" renders the emergent personality via a dynamic prompt.
  - Periodically, consolidation ("sleep") + trait drift.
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

# Character texts (greetings, filler phrases, prompts, curiosity topics,
# base traits) live in the active PERSONA (mira/persona.py + personas/*.json),
# chosen via "persona" in config.json. The static chat prompt must stay
# byte-identical between turns (Ollama's KV prefix cache): the persona is
# loaded ONCE at startup, so that guarantee holds.

_DIAS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
_MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
          "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
_MONTHS = ["January", "February", "March", "April", "May", "June", "July",
           "August", "September", "October", "November", "December"]

# Translation of common COCO labels for more natural topics.
_LABEL_ES = {
    "person": "las personas", "cat": "los gatos", "dog": "los perros",
    "keyboard": "los teclados", "laptop": "los ordenadores portátiles",
    "cell phone": "los teléfonos", "book": "los libros", "chair": "las sillas",
    "cup": "las tazas", "bottle": "las botellas", "tv": "las pantallas",
    "mouse": "los ratones de ordenador", "clock": "los relojes",
}
# English topic form (plural) — the COCO label is already English, this just
# makes it read naturally as a curiosity topic ("laptops" instead of "laptop").
_LABEL_EN = {
    "person": "people", "cat": "cats", "dog": "dogs", "keyboard": "keyboards",
    "laptop": "laptops", "cell phone": "phones", "book": "books",
    "chair": "chairs", "cup": "cups", "bottle": "bottles", "tv": "screens",
    "mouse": "computer mice", "clock": "clocks",
}


def _clean_label(label: str, lang: str = "es") -> str:
    """Strips the confidence '(0.87)' from a label and translates it if it's COCO."""
    import re as _re
    name = _re.sub(r"\(.*?\)", "", label or "").strip().lower()
    return (_LABEL_EN if lang == "en" else _LABEL_ES).get(name, name)


# Singular translation with article to describe what the camera sees.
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
# English singular form with article ("a"/"an") for the same COCO labels.
_COCO_EN = {
    "person": "a person", "cat": "a cat", "dog": "a dog", "keyboard": "a keyboard",
    "laptop": "a laptop", "mouse": "a mouse", "cell phone": "a phone",
    "book": "a book", "chair": "a chair", "couch": "a couch", "cup": "a cup",
    "bottle": "a bottle", "wine glass": "a wine glass", "tv": "a tv",
    "remote": "a remote", "clock": "a clock", "backpack": "a backpack",
    "handbag": "a handbag", "bowl": "a bowl", "banana": "a banana",
    "apple": "an apple", "orange": "an orange", "scissors": "some scissors",
    "teddy bear": "a teddy bear", "potted plant": "a potted plant",
    "bed": "a bed", "dining table": "a table", "toothbrush": "a toothbrush",
    "spoon": "a spoon", "fork": "a fork", "knife": "a knife", "car": "a car",
    "bicycle": "a bike", "sports ball": "a ball", "umbrella": "an umbrella",
}


def describe_detections(dets: list[dict], lang: str = "es") -> str:
    """Natural sentence built from real YOLO detections, in the given language."""
    if not dets:
        return ""
    table = _COCO_EN if lang == "en" else _COCO_ES
    partes = []
    for d in dets[:4]:
        import re as _re
        name = _re.sub(r"\(.*?\)", "", d["label"]).strip().lower()
        partes.append(table.get(name, name))
    if len(partes) == 1:
        return partes[0]
    joiner = " and " if lang == "en" else " y "
    return ", ".join(partes[:-1]) + joiner + partes[-1]


class Mira:
    def __init__(self, config_path=None):
        self.cfg = load_config(config_path)
        # If the active persona comes from a .mira package, apply its policy
        # (denied permissions, voice, face) onto the IN-MEMORY config, before
        # building the subsystems. Never blocks startup.
        try:
            from .pkg.policy import apply_policy
            for note in apply_policy(self.cfg.as_dict()):
                print(f"[PKG] {note}", flush=True)
        except Exception as e:
            print(f"[PKG] package policy not applied: {e}", flush=True)
        self.name = self.cfg.get("agent_name", "Mira")
        self.lang = self.cfg.get("language", "es")
        self.persona = Persona.load(resolve("personas"),
                                    self.cfg.get("persona", "bmo"),
                                    agent_name=self.name,
                                    user_name=self.cfg.get("user_name", ""),
                                    language=self.lang)
        print(f"[PERSONA] active: {self.persona.key} ({self.lang})", flush=True)

        # Persistent state of the "self"
        self.state_path = resolve("data/self.json")
        self.state = PersonalityState.load(self.state_path)
        # Affinity is keyed by a language-NEUTRAL entity (the user's name, or
        # "user"): the old keys were the localized phrase "la persona presente"/
        # "the person present", which split the same bond in two when the
        # language switched. Merge any legacy keys into the neutral one.
        self.user_key = self.cfg.get("user_name", "") or "user"
        legacy_vals = [self.state.affinity.pop(k)
                       for k in ("la persona presente", "the person present")
                       if k in self.state.affinity]
        if legacy_vals:
            merged = max(*legacy_vals, self.state.affinity.get(self.user_key, 0.0)) \
                if len(legacy_vals) > 1 else \
                max(legacy_vals[0], self.state.affinity.get(self.user_key, 0.0))
            self.state.affinity[self.user_key] = merged
            self.state.save(self.state_path)
        # Persona change (or its base traits) -> re-anchors the traits (identity,
        # memory and bonds are preserved; only the character it drifts toward
        # changes).
        if (self.state.persona != self.persona.key
                or self.state.persona_traits != self.persona.traits):
            self.state.traits.update(self.persona.traits)
            self.state.persona = self.persona.key
            self.state.persona_traits = dict(self.persona.traits)
            self.state.save(self.state_path)

        # Layers
        self.llm = LLM(self.cfg.llm)
        self.memory = Memory(self.cfg.memory, self.llm)
        self.perception = Perception(self.cfg.perception)
        self.voice = Voice(self.cfg.voice)
        self.ear = Ear(self.cfg.perception)
        self.music = self._init_music()
        self.apps = self._init_apps()   # Google/Notion/Discord bridges
        self.display = Display()   # event hub -> avatar (the LCD was retired)
        self.models = ModelManager(self.llm)
        self.tools = ToolBox(self.cfg, self.memory, self.perception,
                             self.voice, self.llm, self.state, music=self.music,
                             display=self.display, models=self.models,
                             apps=self.apps)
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
        # Conversational initiative: if someone is around but nobody has talked
        # for a while, Mira sometimes breaks the ice herself.
        self.initiative_min = self.cfg.loop.get("initiative_minutes", 25.0)
        self.initiative_prob = self.cfg.loop.get("initiative_probability", 0.25)
        self._last_initiative_ts = 0.0
        self.duck_to = self.cfg.get("music", {}).get("duck_by_percent", 20)
        # Chattiness between songs: probability of remarking on a mid-playlist
        # transition, with a cooldown (a stop always gets the shuffle offer).
        self._comment_prob = self.cfg.get("music", {}).get(
            "comment_probability", 0.4)
        self._comment_cooldown = self.cfg.get("music", {}).get(
            "comment_cooldown_minutes", 8.0)
        self._last_comment_ts = 0.0
        self.queue: asyncio.Queue[Event] = asyncio.Queue()
        self.running = True
        self._stop = threading.Event()   # cuts off blocking listening on shutdown
        self._turn_lock = threading.Lock()  # serializes remote turns vs Ollama
        self.conversing = threading.Event()  # pauses autonomous speech during a turn
        self._last_person_ts = 0.0       # last time someone was present
        self._last_seen = ""             # last camera description
        self._awaiting_shuffle = False   # waiting for yes/no after a song ends
        self._shuffle_seed = None
        self._awaiting_shuffle_ts = 0.0
        self._current_topic = random.choice(self.persona.curiosity_seeds)
        # Background memory writes: each write embeds with Ollama (~0.1-0.4s)
        # and was on the critical path of every response.
        self._bg = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mem-bg")

    def _t(self, es: str, en: str) -> str:
        return en if self.lang == "en" else es

    def _remember(self, text: str, **kw) -> None:
        """memory.write without blocking the conversation turn."""
        def _w():
            try:
                self.memory.write(text, **kw)
            except Exception as e:
                print(f"[MEM] background write failed: {e}", flush=True)
        try:
            self._bg.submit(_w)
        except RuntimeError:
            pass   # shutting down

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
            print(f"[MUSIC] Spotify not initialized: {e}", flush=True)
            return None

    def _init_apps(self) -> dict:
        """External app bridges (docs/INTEGRATIONS.md). Each one is optional
        and a failure to build one never blocks startup."""
        apps: dict = {}
        icfg = self.cfg.get("integrations", None)
        icfg = icfg.as_dict() if hasattr(icfg, "as_dict") else (icfg or {})
        g = icfg.get("google", {})
        if g.get("enabled") and g.get("client_id"):
            try:
                from .integrations.google_auth import GoogleAuth
                from .integrations.gcal import GoogleCalendar
                from .integrations.gmail import Gmail
                auth = GoogleAuth(g["client_id"], g.get("client_secret", ""),
                                  resolve("data/.google_token.json"))
                apps["gcal"] = GoogleCalendar(auth, g.get("calendar_id", "primary"),
                                              self.lang)
                if g.get("gmail_enabled", True):
                    apps["gmail"] = Gmail(auth, self.lang)
                print("[APPS] google: " +
                      ("linked" if auth.authorized
                       else "configured but NOT authorized (panel → Apps)"),
                      flush=True)
            except Exception as e:
                print(f"[APPS] google not initialized: {e}", flush=True)
        n = icfg.get("notion", {})
        if n.get("enabled") and n.get("token"):
            try:
                from .integrations.notion import Notion
                apps["notion"] = Notion(n["token"], n.get("page_id", ""), self.lang)
                print("[APPS] notion: linked", flush=True)
            except Exception as e:
                print(f"[APPS] notion not initialized: {e}", flush=True)
        d = icfg.get("discord", {})
        if d.get("enabled") and d.get("token"):
            try:
                from .integrations.discord_bot import DiscordBridge
                apps["discord"] = DiscordBridge(d, self)
                print("[APPS] discord: bridge ready (connects on start)", flush=True)
            except Exception as e:
                print(f"[APPS] discord not initialized: {e}", flush=True)
        m = icfg.get("mobile", {})
        if m.get("enabled") and m.get("token"):
            try:
                from .integrations.mobile_bridge import MobileBridge
                apps["mobile"] = MobileBridge(m, self)
                print("[APPS] mobile: bridge ready (listens on start)", flush=True)
            except Exception as e:
                print(f"[APPS] mobile not initialized: {e}", flush=True)
        return apps

    # ------------------------------------------------------------------
    # Voice music intent -> Spotify
    # ------------------------------------------------------------------
    def music_intent(self, text: str):
        """Returns (action, query) if the text is requesting music; otherwise None.
        Patterns accept BOTH Spanish and English phrasing regardless of the
        active language: the ASR can mishear either, and it costs nothing to
        recognize both."""
        import re as _re
        t = text.lower().strip()
        has_music = bool(_re.search(
            r"m[úu]sica|canci[óo]n|tema|reproduc|spotify|music|song", t))
        # PAUSE: "pausa", "para", "detente", "stop", "apaga/quita la música"...
        if t in ("pausa", "para", "stop", "pausala", "parala", "detente", "pausa la",
                 "pause", "pause it", "pause the music"):
            return ("pause", "")
        if _re.search(r"\b(pausa|pausala|para|parala|det[eé]n|det[eé]nte|stop|pause)\b", t) and \
           (has_music or "la" in t.split() or "it" in t.split()):
            return ("pause", "")
        if _re.search(r"\b(apaga|quita|calla|turn off|stop)\b", t) and has_music:
            return ("pause", "")
        # NEXT
        if t in ("siguiente", "otra", "siguiente canción", "pasa", "cambia",
                  "next", "next song", "skip", "next track"):
            return ("next", "")
        if _re.search(r"\b(siguiente|otra|cambia|pasa|salta|next|skip)\b"
                      r".{0,14}(canci[óo]n|tema|m[úu]sica|song|track)\b", t):
            return ("next", "")
        # Favorites ("mis me gusta") and playlists — BEFORE the generic verb.
        if _re.search(r"\bmis (favorit[oa]s|me gusta|canciones favoritas|"
                      r"me gustas|likes?)\b|\bm[úu]sica que me gusta\b|"
                      r"\bcanciones que me gustan\b|"
                      r"\bmy (favorites?|liked songs|likes)\b|"
                      r"\bsongs? i like\b", t):
            return ("liked", "")
        mpl = _re.search(r"\b(playlist|play list|lista de reproducci[óo]n)\b"
                         r"\s*(de |llamada |que se llama |of |called |named )?(.*)", t)
        if mpl:
            name = mpl.group(3).strip(" .,-¿?¡!")
            name = _re.sub(r"\b(por favor|porfa|en spotify|please|on spotify)\b", "",
                           name).strip()
            return ("playlist", name)
        # "pong"/"ponle"/"ponga": common ASR mis-transcriptions of "pon".
        m = _re.search(r"\b(pon|pong|ponme|ponle|ponga|ponte|toca|t[óo]came|"
                       r"reproduce|play|coloca|put on|"
                       r"quiero (?:escuchar|oír|oir)|escuchar|suena|dale a|"
                       r"i want to (?:hear|listen to)|listen to)\b(.*)", t)
        # No verb but clearly music: "música de X", "canciones de X",
        # "algo de X" (the ASR sometimes eats the "pon").
        if not m:
            m2 = _re.search(r"^(algo|m[úu]sica|canciones|una canci[óo]n)\s+de\s+(.+)"
                            r"|^(some|music|songs?)\s+by\s+(.+)", t)
            if m2:
                return ("play", (m2.group(2) or m2.group(4)).strip(" .,-"))
        if m:
            q = m.group(2).strip()
            q = _re.sub(r"^(me |la canción |la cancion |algo de |música de |musica de |"
                        r"música |musica |la |el |un |una |a |to |the |a song by |"
                        r"some music by )+", "", q).strip()
            q = _re.sub(r"\b(en spotify|por favor|porfa|on spotify|please)\b", "",
                        q).strip(" .,-")
            # Only if it mentioned music or something after the verb.
            if ("músic" in t or "musica" in t or "canción" in t or "cancion" in t
                    or "music" in t or "song" in t or q):
                return ("play", q)
        return None

    def volume_intent(self, text: str):
        """Returns (action, level) for volume control, or None. Accepts both
        Spanish and English phrasing regardless of the active language."""
        import re as _re
        t = text.lower()
        # Explicit level: "volumen al 40", "ponlo al 60%", "al 30 por ciento", "volume to 40"
        m = _re.search(r"\b(al|a|en|to)\b\s*(\d{1,3})\s*(%|por ciento|percent)?", t)
        if m and ("volumen" in t or "vol" in t or "%" in t or "por ciento" in t
                  or "volume" in t or "percent" in t):
            return ("set", int(m.group(2)))
        # Up: sube, súbele, súbelo, subir, más alto/fuerte/volumen, "louder"/"turn it up"
        if _re.search(r"\b(s[úu]be(le|lo|la)?|subir|más\s+(alto|fuerte|volumen|alta)|"
                      r"mas\s+(alto|fuerte|volumen)|louder|turn (it |the volume )?up|"
                      r"volume up)\b", t):
            return ("up", None)
        # Down: baja, bájale, bajar, más bajo/flojo/bajito, menos volumen, "quieter"/"turn it down"
        if _re.search(r"\b(b[áa]ja(le|lo|la)?|bajar|más\s+(bajo|bajito|flojo)|"
                      r"mas\s+(bajo|bajito|flojo)|menos\s+volumen|quieter|softer|"
                      r"turn (it |the volume )?down|volume down)\b", t):
            return ("down", None)
        if _re.search(r"\b(silencio|mute|c[aá]llate|calla la m[uú]sica|sin sonido|"
                      r"quita el sonido|shut up|be quiet|silence)\b", t):
            return ("mute", None)
        if _re.search(r"\b(quita el silencio|activa el sonido|unmute|vuelve a sonar|"
                      r"sound back on)\b", t):
            return ("unmute", None)
        return None

    def vision_intent(self, text: str) -> bool:
        """Is it asking about what Mira sees/has in front of her? Accepts both
        Spanish and English phrasing regardless of the active language."""
        import re as _re
        t = text.lower()
        return bool(_re.search(
            r"\b(qué|que) (ves|estás viendo|estas viendo|hay (ahí|aqui|aquí|delante)|"
            r"tengo (en la mano|delante)|es esto|tienes delante)\b", t)
            or _re.search(r"\b(me ves|puedes ver|qué me ves|descríbeme lo que ves|"
                          r"describe lo que ves|mira (bien|esto)|qué distingues)\b", t)
            or _re.search(r"\bwhat do you see|what are you looking at|"
                          r"what('s| is) (in front of you|there|that)|"
                          r"can you see (me|this)|do you see (me|this|anything)|"
                          r"describe what you see\b", t))

    def scene_intent(self, text: str) -> bool:
        """Is it asking for a full SCENE description (VLM, slow but rich)?"""
        import re as _re
        t = text.lower()
        return bool(_re.search(
            r"describe (la |el |tu )?(escena|habitaci[óo]n|entorno|cuarto)|"
            r"(qué|que) ves (a|con) (detalle|calma)|m[íi]rala (bien|con calma)|"
            r"mira bien y (dime|cuenta)|descr[íi]beme (la escena|todo lo que ves)|"
            r"cu[ée]ntame (todo )?lo que ves|"
            r"describe the (scene|room|surroundings)|"
            r"tell me (everything|all) you see|look carefully and (tell|describe)",
            t))

    # ------------------------------------------------------------------
    # App intents (calendar / email / Notion / Discord / explicit web search)
    # ------------------------------------------------------------------
    _CAL_WORDS = (r"(agenda|calendario|calendar|schedule|planes|plans|"
                  r"eventos?|events?|reuni[óo]n(es)?|meetings?|citas?)")

    def app_intent(self, text: str):
        """Cheap matcher: returns (kind, payload) or None. Never calls tools —
        `_one_shot_ready` uses it as a predicate; `handle_app_intent` executes.
        Accepts ES and EN phrasing regardless of the active language."""
        import re as _re
        t = " " + text.lower().strip(" .,¿?¡!") + " "
        # Notion search BEFORE web search ("busca X en notion").
        m = _re.search(r"\b(?:busca|buscar|find|search)\b(.*)\ben (notion|mis notas|my notes)\b", t)
        if m:
            q = m.group(1).strip(" .,")
            return ("notion_search", q) if q else None
        # Explicit web search: "busca...", "googlea...", "look up...".
        m = _re.search(r"\b(?:busca(?:me)?|b[úu]scame|googlea|investiga sobre|"
                       r"investiga|search for|search|google|look up)\b(.+)", t)
        if m:
            q = _re.sub(r"\b(en internet|en la web|en google|online|"
                        r"on the (internet|web)|por favor|porfa|please)\b", "",
                        m.group(1)).strip(" .,¿?¡!")
            if q:
                return ("web_search", q)
        # Calendar add: "recuérdame...", "agéndame...", "add to my calendar...".
        m = _re.search(r"\b(?:recu[ée]rdame|remind me to|remind me|ag[ée]ndame|"
                       r"ag[ée]nda|ap[úu]nta(?:me)? en (?:el|mi) calendario|"
                       r"a[ñn]ade (?:al|a mi) calendario|pon en (?:el|mi) calendario|"
                       r"add to (?:my|the) calendar|schedule|"
                       r"crea un evento(?: de| para)?|create an event(?: for)?)\b(.+)", t)
        if m:
            rest = m.group(1).strip(" .,:;")
            rest = _re.sub(r"^(que |to |de |el |la )", "", rest).strip()
            if rest:
                return ("calendar_add", rest)
        # Calendar query: "qué tengo hoy", "what's on my calendar", "am I free...".
        when = "today"
        if _re.search(r"\bma[ñn]ana\b|\btomorrow\b", t):
            when = "tomorrow"
        elif _re.search(r"\b(esta )?semana\b|\b(this )?week\b", t):
            when = "week"
        if (_re.search(rf"\b(qu[ée]|what|cu[áa]les|which|tengo|do i have|hay|"
                       rf"any|revisa|mira|check)\b.*\b{self._CAL_WORDS}\b", t)
                or _re.search(rf"\b{self._CAL_WORDS}\b.*\b(hoy|ma[ñn]ana|semana|"
                              rf"today|tomorrow|week)\b", t)
                or _re.search(r"\bqu[ée] tengo (hoy|ma[ñn]ana|esta semana)\b|"
                              r"\bdo i have anything\b|\bam i free\b|"
                              r"\bestoy libre\b|\btengo algo (hoy|ma[ñn]ana)\b", t)):
            return ("calendar_events", when)
        # Email: "¿tengo correos nuevos?", "check my email".
        if _re.search(r"\b(correos?|emails?|mails?|inbox|bandeja)\b", t) and \
           _re.search(r"\b(nuev[oa]s?|sin leer|revisa|mira|checa|tengo|hay|lleg[óo]|"
                      r"check|new|unread|any|got)\b", t):
            return ("check_email", "")
        # Notion to-do: "añade a la lista...", "add to my to-do list...".
        m = _re.search(r"\b(?:a[ñn]ade|agrega|pon|apunta|add|put)\b(.*)\b"
                       r"(?:a (?:la|mi) lista(?: de (?:tareas|pendientes|compras?))?|"
                       r"to (?:my|the) (?:to.?do list|list|to.?dos))\b(.*)", t)
        if m:
            item = (m.group(1) + " " + m.group(2)).strip(" .,")
            if item:
                return ("notion_todo", item)
        # Notion note: "apunta/anota X (en notion)". Without an explicit
        # "notion"/"notas" mention, only when Notion IS connected (otherwise
        # keep the old behavior: the phrase just goes to the LLM).
        m = _re.search(r"\b(?:apunta(?:me)?|anota(?:me)?|toma nota de|"
                       r"note down|write down|jot down|guarda en (?:notion|mis notas)|"
                       r"save to (?:notion|my notes))\b(.+)", t)
        if m:
            note = _re.sub(r"\b(en|in) (notion|mis notas|my notes)\b", "",
                           m.group(1)).strip(" .,:")
            explicit = bool(_re.search(r"\b(notion|notas?|notes?)\b", t))
            if note and (explicit or self.tools._app("notion")):
                return ("notion_note", note)
        # Discord DM to her person: "mándame X por discord".
        m = _re.search(r"\b(?:m[áa]ndame|env[íi]ame|send me)\b(.*)\b"
                       r"(?:por|en|a|on|to|via)\s+discord\b", t)
        if m:
            msg = m.group(1).strip(" .,")
            return ("discord_send", msg or text)
        return None

    def handle_app_intent(self, text: str, ack=None) -> str | None:
        """Executes a matched app intent and returns the reply text (spoken by
        the mic path, sent as-is by Discord). `ack` runs before slow ops."""
        hit = self.app_intent(text)
        if hit is None:
            return None
        kind, payload = hit
        if kind == "web_search":
            if ack:
                ack()
            return self._answer_from_search(payload, text)
        if kind == "calendar_add":
            return self.tools.call("calendar_add", title=payload).summary
        if kind == "calendar_events":
            return self.tools.call("calendar_events", when=payload).summary
        if kind == "check_email":
            if ack:
                ack()
            return self.tools.call("check_email").summary
        if kind == "notion_note":
            return self.tools.call("notion_note", text=payload).summary
        if kind == "notion_todo":
            return self.tools.call("notion_note", text=payload, todo=True).summary
        if kind == "notion_search":
            return self.tools.call("notion_search", query=payload).summary
        if kind == "discord_send":
            return self.tools.call("discord_send", text=payload).summary
        return None

    def _answer_from_search(self, query: str, user_text: str) -> str:
        """Web search + a short in-character answer grounded on the snippets."""
        res = self.tools.call("web_search", query=query)
        if not res.ok:
            return res.summary
        self._remember(res.summary, kind="observation", source="web_search",
                       salience=0.5)
        prompt = self._t(
            f'Te pidió: "{user_text}".\nResultados de la web: {res.summary}\n'
            f"Respóndele en 1-2 frases, con tu voz, basándote SOLO en los "
            f"resultados. Si no responden a lo que pidió, dilo con honestidad.",
            f'They asked you: "{user_text}".\nWeb results: {res.summary}\n'
            f"Answer in 1-2 sentences, in your voice, based ONLY on the "
            f"results. If they don't answer the question, say so honestly.")
        reply = self.llm.generate(prompt, system=self.persona.chat_static,
                                  temperature=0.4, max_tokens=120).strip()
        return reply or res.summary

    def smalltalk_reply(self, text: str) -> str | None:
        """Pre-made, instant reply for very common phrases (no LLM).
        Only short, unambiguous phrases; everything else still goes to the LLM.
        Recognizes both Spanish and English phrasing regardless of the active
        language, but replies in self.lang."""
        t = re.sub(r"[¿?¡!.,;]", "", (text or "").lower()).strip()
        t = re.sub(r"\s+", " ", t)
        if not t:
            return None
        nwords = len(t.split())
        # Time and date: real data that Mira CAN actually know (before, the LLM
        # used to make it up or say it didn't know).
        if re.search(r"\b(qu[ée] hora es|dime la hora|la hora|hora tienes|"
                     r"what time is it|what's the time|do you have the time|tell me the time)\b", t):
            now = datetime.now()
            return self._t(f"Son las {now.hour} y {now.minute:02d}.",
                          now.strftime("It's %-I:%M %p."))
        if re.search(r"\b(qu[ée] d[íi]a es|a qu[ée] (d[íi]a|fecha)|qu[ée] fecha|"
                     r"what day is it|what's (today's date|the date)|what date is it)\b", t):
            now = datetime.now()
            return self._t(
                f"Hoy es {_DIAS[now.weekday()]}, {now.day} de {_MESES[now.month - 1]}.",
                f"Today is {_DAYS[now.weekday()]}, {_MONTHS[now.month - 1]} {now.day}.")
        if nwords > 6:
            return None
        core = re.sub(r"\bmira\b", "", t).strip()
        # "Good morning" deserves a morning answer, not a generic hello.
        if re.fullmatch(r"(muy )?buenos d[íi]as|good morning", core):
            return random.choice(self.persona.morning_replies)
        if re.fullmatch(r"(hola|holi|buenas|hey|buenos d[íi]as|buenas tardes|"
                        r"buenas noches|qu[ée] onda|qu[ée] tal|"
                        r"hi|hello|hey there|good morning|good afternoon|good evening)",
                        core):
            # After hours without talking, the greeting is a REUNION ("I missed you").
            if getattr(self, "_reunion_h", 0.0) >= self.reunion_after_h:
                return random.choice(self.persona.reunion_greetings)
            return random.choice(self.persona.greetings)
        if re.search(r"\b(c[óo]mo est[áa]s|qu[ée] tal est[áa]s|todo bien|"
                     r"c[óo]mo te sientes|c[óo]mo (va|estuvo) tu d[íi]a|"
                     r"how are you|how('s| is) it going|you (ok|okay|good)|"
                     r"how (do you feel|are you feeling)|how('s| was) your day)\b", t):
            return random.choice(self.persona.howareyou)
        # Going to sleep: a good-night send-off, not a generic goodbye.
        if re.search(r"\b(me voy a dormir|ya me duermo|voy a dormir|hora de dormir|"
                     r"i'm going to (bed|sleep)|going to bed|off to bed|"
                     r"time for bed|bedtime)\b", t):
            return random.choice(self.persona.goodnight_replies)
        if re.search(r"\bqu[ée] (haces|est[áa]s haciendo|andas haciendo)\b|"
                     r"\bwhat (are you|you) (doing|up to)\b|\bwhatcha doing\b", t):
            return random.choice(self.persona.whatdoing_replies)
        if re.search(r"\bte (extra[ñn][ée]|extra[ñn]aba|he extra[ñn]ado)\b|"
                     r"\bi('ve)? missed you\b|\bmissed you\b", t):
            return random.choice(self.persona.missed_you_replies)
        if re.fullmatch(r"(muchas )?gracias( mira)?( eh)?|thanks( mira)?|thank you( mira)?", t):
            return random.choice(self.persona.thanks_replies)
        if re.fullmatch(r"(adi[óo]s|hasta (luego|mañana|pronto)|chao|chau|"
                        r"nos vemos|me voy|ya me voy|descansa)( mira)?|"
                        r"(bye|goodbye|see you( later| soon)?|i('m| am) (off|leaving)|"
                        r"good night)( mira)?", t):
            return random.choice(self.persona.bye_replies)
        if re.search(r"\b(qui[ée]n eres|c[óo]mo te llamas|cu[áa]l es tu nombre|"
                     r"qu[ée] eres|who are you|what('s| is) your name|what are you)\b", t):
            return self.persona.whoami
        # Affection: gold for the companion persona (instant, in character).
        if re.search(r"\bte (quiero|amo)( mucho| much[íi]simo)?\b|\bme encantas\b|"
                     r"\bi love you( so much)?\b|\bi adore you\b", t):
            return random.choice(self.persona.love_replies)
        # Compliments -> a warm, slightly flustered thank-you.
        if re.search(r"\beres (muy )?(lind[ao]|bonit[ao]|guap[ao]|tiern[ao]|"
                     r"adorable|hermos[ao]|precios[ao]|un amor)\b|"
                     r"\bqu[ée] (lind[ao]|bonit[ao]|tiern[ao]|mon[ao]) eres\b|"
                     r"\byou('re| are) (so |really |very )?(cute|sweet|adorable|"
                     r"pretty|beautiful|lovely|amazing)\b", t):
            return random.choice(self.persona.compliment_replies)
        # Age: real data from her own state (conscious lifetime).
        if re.search(r"\bcu[áa]ntos a[ñn]os tienes\b|\bqu[ée] edad tienes\b|"
                     r"\bcu[áa]ndo naciste\b|\bhow old are you\b|"
                     r"\bwhen were you born\b", t):
            desc = self.state.age_descriptor(self.lang)
            return self._t(f"Llevo {desc}... y casi todo ese tiempo contigo.",
                          f"I've had {desc}... and most of it with you.")
        # Capabilities: what she can actually do (honest, per persona).
        if re.search(r"\bqu[ée] (puedes|sabes) hacer\b|\bqu[ée] cosas haces\b|"
                     r"\bpara qu[ée] sirves\b|\bwhat can you do\b|"
                     r"\bwhat (do you|are you able to) do\b", t):
            return self.persona.capabilities
        return None

    # ------------------------------------------------------------------
    # Streaming speech: says each sentence as the LLM generates it
    # ------------------------------------------------------------------
    def speak_streaming(self, prompt: str, system: str,
                        temperature: float = 0.7, max_tokens: int = 120,
                        max_sentences: int = 4) -> str:
        """Generates with the LLM in streaming mode and speaks sentence by sentence.

        The first sentence plays as soon as it exists (instead of waiting for the
        full response); while Piper plays it, the LLM keeps generating. If the
        first sentence takes >2s, it drops an "I'm thinking" filler."""
        q: _queue.Queue = _queue.Queue()

        def producer():
            buf, sent_n = "", 0
            gen = self.llm.generate_stream(prompt, system=system,
                                           temperature=temperature,
                                           max_tokens=max_tokens)
            try:
                for chunk in gen:
                    buf += chunk
                    if "\n\n" in buf:      # only the first paragraph
                        buf = buf.split("\n\n")[0]
                        break
                    while True:
                        m = re.search(r"[.!?…]+[\s\"»)]", buf)
                        if not m:
                            break
                        sent, buf = buf[:m.end()].strip(), buf[m.end():]
                        sent = sent.strip('"«»\'` ')   # the LLM sometimes adds quotes
                        if len(sent) >= 2:
                            q.put(sent)
                            sent_n += 1
                    if sent_n >= max_sentences:
                        buf = ""
                        break
            except Exception as e:
                print(f"[LLM] stream failed: {e}", flush=True)
            finally:
                try:
                    gen.close()
                except Exception:
                    pass
            if buf.strip():
                q.put(buf.strip().strip('"«»\'` '))
            q.put(None)

        threading.Thread(target=producer, daemon=True).start()

        # Kokoro synthesizes at ~0.8x realtime on this CPU: a middle stage
        # renders sentence N+1 WHILE N is sounding, so back-to-back sentences
        # play without the synthesis gap in between. Piper streams by itself.
        pipelined = self.voice.ok and getattr(self.voice, "_kokoro", None)
        src = q
        if pipelined:
            q2: _queue.Queue = _queue.Queue()

            def synther():
                while True:
                    sent = q.get()
                    if sent is None:
                        q2.put(None)
                        break
                    q2.put((sent, self.voice.synth_pcm(sent)))

            threading.Thread(target=synther, daemon=True).start()
            src = q2

        parts: list[str] = []
        said_filler = False
        while True:
            try:
                item = src.get(timeout=2.0 if not (parts or said_filler) else 60.0)
            except _queue.Empty:
                if not parts and not said_filler:
                    said_filler = True
                    self.voice.say(random.choice(self.persona.thinking_fillers))
                    continue
                break                       # the stream died: don't wait any longer
            if item is None:
                break
            if pipelined:
                sent, audio = item
            else:
                sent, audio = item, None
            if len(parts) >= max_sentences:
                continue                    # drain without speaking any more
            parts.append(sent)
            print(f"[MIRA 🗣] {sent}", flush=True)
            if self.display:
                self.display.said(sent)
            if audio is not None:
                self.voice.say_pcm(audio, sent)
            else:
                self.voice.say(sent)
        return " ".join(parts).strip()

    # ------------------------------------------------------------------
    # Dynamic prompt (blueprint §5.3) — personality emerges from the state
    # ------------------------------------------------------------------
    def build_system_prompt(self, memories: list[dict], goal: str,
                            include_goal: bool = True) -> str:
        s = self.state
        mems = "\n".join(f"- {m['text'][:140]}" for m in memories[:5]) or \
            self._t("- (aún pocas)", "- (not many yet)")
        # The autonomous goal/topic is NOT injected during conversation: it used
        # to make Mira steer the chat toward her curiosity topic ("the stars").
        if include_goal:
            goal_block = self._t(
                f"\n# Objetivo interno\n{goal} (tema: {self._current_topic})\n",
                f"\n# Internal goal\n{goal} (topic: {self._current_topic})\n")
        else:
            goal_block = ""
        if self.lang == "en":
            energy_word = "energetic" if s.energy > 0.5 else "a bit tired"
            return f"""{self.persona.character_block}

# Current internal state
- Mood: {s.mood_descriptor("en")} (valence {s.valence:+.2f}, arousal {s.arousal:.2f}).
- Energy: {energy_word} ({s.energy:.2f}).
- Curiosity {s.curiosity:.2f} | Boredom {s.boredom:.2f} | Need for company {s.social_need:.2f}.
- Bonds: {s.top_affinity("en")}. · {s.age_descriptor("en")}.

{goal_block}
# Relevant memories
{mems}

{self.persona.closing_line}"""
        energy_word = "con ganas" if s.energy > 0.5 else "un poco cansada"
        return f"""{self.persona.character_block}

# Estado interno ahora mismo
- Ánimo: {s.mood_descriptor()} (valencia {s.valence:+.2f}, activación {s.arousal:.2f}).
- Energía: {energy_word} ({s.energy:.2f}).
- Curiosidad {s.curiosity:.2f} | Aburrimiento {s.boredom:.2f} | Ganas de compañía {s.social_need:.2f}.
- Vínculos: {s.top_affinity()}. · {s.age_descriptor()}.

{goal_block}
# Recuerdos relevantes
{mems}

{self.persona.closing_line}"""

    # ------------------------------------------------------------------
    # Topic selection (curiosity -> what to look into)
    # ------------------------------------------------------------------
    def pick_topic(self) -> str:
        # Prioritizes a recent novel observation from the camera.
        for m in self.memory.recent(k=6):
            if m["kind"] == "observation" and "Veo:" in m["text"]:
                obj = m["text"].split("Veo:")[-1].split(",")[0].strip()
                obj = _clean_label(obj, self.lang)   # strips "(0.87)" and translates
                if obj and random.random() < 0.5:
                    return obj
        # Otherwise, rotate a curiosity seed.
        if random.random() < 0.4:
            self._current_topic = random.choice(self.persona.curiosity_seeds)
        return self._current_topic

    # ------------------------------------------------------------------
    # Symbolic state for the HTN
    # ------------------------------------------------------------------
    def build_sym_state(self, goal: str, topic: str) -> dict:
        s = self.state
        return {
            "curiosity": round(s.curiosity, 2), "boredom": round(s.boredom, 2),
            "social_need": round(s.social_need, 2), "energy": round(s.energy, 2),
            "topic": topic, "observed": False, "researched": False,
        }

    # ------------------------------------------------------------------
    # Resolving + executing an operator (the LLM fills in the details)
    # ------------------------------------------------------------------
    def resolve_args(self, op_name: str, args: dict, goal: str) -> dict:
        args = dict(args or {})
        op = self.planner.ops.get(op_name)
        tool = op.tool if op else op_name
        # Placeholder -> last observation
        for k, v in list(args.items()):
            if v == "__last_observation__":
                args[k] = self.tools.last_observation or self._t(
                    f"observación sobre {self._current_topic}",
                    f"observation about {self._current_topic}")
        if tool == "web_search" and not args.get("query"):
            args["query"] = self._current_topic
        if tool == "query_memory" and not args.get("query"):
            args["query"] = self._current_topic
        if tool == "store_memory" and not args.get("text"):
            args["text"] = self.tools.last_observation or self._t(
                f"pensé en {self._current_topic}", f"I thought about {self._current_topic}")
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
        # Relevant results settle into memory.
        if result.ok and tool in ("web_search", "detect_objects"):
            self.memory.write(result.summary, kind="observation",
                              source=tool, salience=0.5)
        if result.ok and tool == "web_search":
            # Updates the belief store with the finding (low initial confidence).
            self.memory.upsert_belief(result.summary[:200], confidence=0.45)
            # Blueprint §2.2 (op_search_web): researching SATIATES the real
            # state's curiosity —otherwise it pins at 1.0 and the goal never rotates.
            from .state import clip
            self.state.curiosity = clip(self.state.curiosity - 0.15)
            self.state.boredom = clip(self.state.boredom - 0.10)
        return line

    async def _maybe_initiate(self) -> bool:
        """Conversational initiative: if someone is present but nobody has
        talked for a while, Mira sometimes starts the conversation herself.

        The urge scales with social_need (homeostasis drives the behavior),
        and it never fires more than once per quiet window: a started
        conversation resets via last_talk_ts, an ignored attempt via
        _last_initiative_ts."""
        if self.conversing.is_set() or not self.person_present():
            return False
        now = time.time()
        quiet_s = now - max(self.state.last_talk_ts, self._last_initiative_ts)
        if quiet_s < self.initiative_min * 60:
            return False
        # The lonelier she feels, the more likely she reaches out.
        p = self.initiative_prob * (0.5 + self.state.social_need)
        if random.random() > p:
            return False
        self._last_initiative_ts = now
        line = ""
        # Half the time, a fresh LLM line tied to her current state/topic;
        # otherwise (or if it fails) a canned persona starter -> instant.
        if random.random() < 0.5 and self.llm.available:
            try:
                mems = self.memory.retrieve(self._current_topic, k=3)
                sys_p = self.build_system_prompt(mems, "converse",
                                                 include_goal=False)
                prompt = self._t(
                    "Hace rato que nadie habla y te apetece charlar. Di UNA "
                    "sola frase corta y natural para iniciar conversación con "
                    "ella (una pregunta o un comentario cercano). Solo la frase.",
                    "It's been quiet for a while and you feel like chatting. "
                    "Say ONE short, natural sentence to start a conversation "
                    "with her (a question or a warm remark). Only the sentence.")
                line = (await asyncio.to_thread(
                    self.llm.generate, prompt, system=sys_p,
                    temperature=0.8, max_tokens=60)).strip()
                line = line.split("\n")[0].strip('"«»\'` ')[:200]
            except Exception as e:
                print(f"[INIT] LLM starter failed: {e}", flush=True)
                line = ""
        if not line:
            line = random.choice(self.persona.conversation_starters)
        if self.conversing.is_set():        # she got spoken to meanwhile
            return False
        print(f"[INIT] initiating conversation ({quiet_s/60:.0f} min quiet)",
              flush=True)
        self.tools.call("speak", text=line)
        # Reaching out satisfies a little of the social drive by itself.
        from .state import clip
        self.state.social_need = clip(self.state.social_need - 0.10)
        self._remember(self._t(f"Tomé la iniciativa y le dije: {line}",
                              f"I took the initiative and said: {line}"),
                      kind="dialogue", source="self", salience=0.4)
        return True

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
    # Conversational mode: listen on the USB mic and reply by speaking
    # ------------------------------------------------------------------
    def _one_shot_ready(self, tail: str) -> bool:
        """Does the wake clip itself already carry the full message?
        ("Hey Mira, pausa la música" -> execute NOW, no '¿Sí? Dime')."""
        if not tail:
            return False
        # Waiting for the yes/no about shuffle: any short reply counts.
        if self._awaiting_shuffle and (time.time() - self._awaiting_shuffle_ts) < 90:
            return True
        if (self.music_intent(tail) or self.volume_intent(tail)
                or self.vision_intent(tail) or self.smalltalk_reply(tail)
                or self.app_intent(tail)):
            return True
        return len(tail.split()) >= 3      # full sentence -> answer directly

    async def mic_worker(self) -> None:
        if not self.ear.can_listen:
            print("[MIC] conversational mode inactive (no mic/ASR)", flush=True)
            return
        print(f"[MIC] listening on the USB microphone ({self.ear.wake_label})",
              flush=True)
        self.display.status("idle")
        while self.running:
            heard = await asyncio.to_thread(self.ear.wait_for_wake,
                                            self.voice.speaking, self._stop)
            if heard is None:
                await asyncio.sleep(0.3)
                continue
            # Conversation turn: pauses autonomous speech for its duration.
            self.conversing.set()
            self._last_person_ts = time.time()
            ducked = False
            duck_task = None
            try:
                # Ducking in PARALLEL (the Spotify call takes ~0.5-1.5s; it
                # doesn't block the turn's startup).
                if self.music and self.music.available:
                    duck_task = asyncio.create_task(
                        asyncio.to_thread(self.music.duck, self.duck_to))
                tail = self.ear.strip_wake(heard) if heard else ""
                if self._one_shot_ready(tail):
                    # Command in the same sentence as the wake word: direct.
                    print(f"[YOU 🎤] {tail}  (one-shot)", flush=True)
                    self.display.heard(tail)
                    self.display.status("thinking")
                    await asyncio.to_thread(self.converse, tail)
                else:
                    # Short spoken ack ("¿Sí? Dime."): the ding alone wasn't
                    # understood as "I'm listening".
                    self.display.status("listening")
                    await asyncio.to_thread(self.voice.say,
                                            random.choice(self.persona.wake_acks))
                    wav = await asyncio.to_thread(self.ear.record_until_silence)
                    text = await asyncio.to_thread(self.ear.transcribe, wav) \
                        if wav else ""
                    if not text:
                        self.tools.call("speak", text=self._t(
                            "No te entendí, ¿me repites?",
                            "I didn't catch that, can you say it again?"))
                        continue
                    print(f"[YOU 🎤] {text}", flush=True)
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
        """A conversation turn: modulates the state, replies, and remembers."""
        entity = self.user_key    # language-neutral (affinity survives switching)
        now = time.time()
        self._last_person_ts = now
        # Reunion: hours since the last real conversation (0 if it's the first).
        prev_talk = self.state.last_talk_ts
        self._reunion_h = ((now - prev_talk) / 3600.0) if prev_talk else 0.0
        self.state.last_talk_ts = now
        evt = Event(kind="dialogue", text=user_text, entity=entity,
                    is_positive_social=True, salience=0.6, source="mic")
        self.state.on_event(evt)
        self._remember(self._t(f"La persona me dijo: {user_text}",
                              f"The person said to me: {user_text}"),
                      kind="dialogue", source="mic", salience=0.6)

        # Is it replying to "keep shuffling?" (after a song ends)?
        import re as _re
        if self._awaiting_shuffle and (time.time() - self._awaiting_shuffle_ts) < 90:
            self._awaiting_shuffle = False
            tl = user_text.lower()
            if _re.search(r"\b(s[ií]|vale|dale|claro|venga|ok|okay|sigue|adelante|"
                          r"por supuesto|bueno|aja|aha|yes|yeah|yep|sure|"
                          r"go ahead|of course)\b", tl):
                ok, msg = self.music.play_radio(self._shuffle_seed) if self.music \
                    else (False, self._t("sin música", "no music"))
                reply = (self._t("¡Genial! ", "Great! ") + msg) if ok else msg
            else:
                reply = self._t("Vale, lo dejo así. Dime si quieres otra cosa.",
                               "Okay, I'll leave it as is. Let me know if you want something else.")
            self.tools.call("speak", text=reply)
            return

        # Common phrase? -> pre-made reply, zero LLM, zero wait.
        quick = self.smalltalk_reply(user_text)
        if quick:
            self.tools.call("speak", text=quick)
            self._remember(self._t(f"Le respondí: {quick}", f"I replied: {quick}"),
                          kind="dialogue", source="self", salience=0.3)
            return

        # Volume control? -> PulseAudio, instant reply.
        vol = self.volume_intent(user_text)
        if vol:
            action, level = vol
            res = self.tools.call("volume", action=action, level=level)
            if not res.ok:
                reply = res.summary
            elif action == "set":
                reply = res.summary            # "volumen al 40%" / "volume at 40%"
            else:
                reply = self._t(
                    {"up": "¡Más alto!", "down": "Más bajito",
                     "mute": "Silencio", "unmute": "¡Ya vuelvo a sonar!"}.get(action, "Vale"),
                    {"up": "Louder!", "down": "A bit quieter",
                     "mute": "Muted", "unmute": "Sound's back!"}.get(action, "Okay"))
            self.tools.call("speak", text=reply)
            return

        # App / web intents: calendar, email, Notion, Discord, explicit search.
        app_reply = self.handle_app_intent(
            user_text,
            ack=lambda: self.voice.say(
                random.choice(self.persona.thinking_fillers)))
        if app_reply:
            self.tools.call("speak", text=app_reply)
            self._remember(self._t(f"Le respondí: {app_reply}",
                                  f"I replied: {app_reply}"),
                          kind="dialogue", source="self", salience=0.4)
            return

        # Asking to describe the SCENE? -> one-off VLM (moondream, with swap).
        # Goes BEFORE vision_intent because some phrases overlap.
        if self.scene_intent(user_text):
            if not (self.perception and self.perception.vision_available):
                self.tools.call("speak", text=self._t(
                    "Ahora mismo no tengo cámara para mirar, lo siento.",
                    "I don't have a camera to look through right now, sorry."))
                return
            # Heads-up: the model swap takes a little while (blueprint §6.2).
            self.tools.call("speak", text=self._t(
                "A ver... déjame mirar con calma un momentito.",
                "Let's see... give me a moment to take a good look."))
            res = self.tools.call("describe_scene")
            reply = res.summary if res.ok else self._t(
                "Uy, no pude ver bien la escena esta vez, perdona.",
                "Oops, I couldn't get a good look this time, sorry.")
            self.tools.call("speak", text=reply)
            self._remember(self._t(f"Describí la escena: {reply}",
                                  f"I described the scene: {reply}"),
                          kind="dialogue", source="self", salience=0.5)
            return

        # Asking what she sees? -> REAL detection with the camera (don't make it up).
        if self.vision_intent(user_text):
            dets = self.perception.detect_now() if self.perception else None
            if dets is None:
                reply = self._t("Ahora mismo no tengo cámara para mirar, lo siento.",
                               "I don't have a camera to look through right now, sorry.")
            elif not dets:
                reply = self._t(
                    "Miro con mi cámara... pero no reconozco nada en concreto "
                    "ahora mismo. ¿Me lo acercas un poco?",
                    "I'm looking through my camera... but I don't recognize anything "
                    "specific right now. Can you bring it a bit closer?")
            else:
                reply = self._t(f"¡A ver...! Veo {describe_detections(dets, self.lang)}.",
                               f"Let's see...! I see {describe_detections(dets, self.lang)}.")
            self.tools.call("speak", text=reply)
            self._remember(self._t(f"Le describí lo que veo: {reply}",
                                  f"I described what I see: {reply}"),
                          kind="dialogue", source="self", salience=0.4)
            return

        # Asking for music? -> Spotify, bypassing the LLM (instant reply).
        intent = self.music_intent(user_text)
        if intent:
            action, query = intent
            # User's favorites / playlist: immediate ack + parallel action.
            if action in ("liked", "playlist"):
                if self.music is None:
                    self.tools.call("speak", text=self._t(
                        "Spotify no está configurado.", "Spotify isn't configured."))
                    return
                box: list = []
                fn = (self.music.play_liked if action == "liked"
                      else lambda: self.music.play_playlist(query))
                th = threading.Thread(target=lambda: box.append(fn()),
                                      daemon=True)
                th.start()
                self.voice.say(random.choice(self.persona.music_acks))
                th.join(timeout=20)
                ok, msg = box[0] if box else (False, self._t(
                    "Spotify no me responde", "Spotify isn't responding"))
                self.tools.call("speak", text=(
                    self._t(f"¡Listo! {msg} 🎵", f"Done! {msg} 🎵") if ok else msg))
                if ok:
                    verb = "playing" if self.lang == "en" else "poniendo"
                    self.display.song(msg.replace(verb, "").strip())
                self._remember(self._t(f"Música: {msg}", f"Music: {msg}"),
                               kind="dialogue", source="self", salience=0.3)
                return
            tool = {"play": "play_music", "pause": "pause_music",
                    "next": "next_music"}[action]
            if action == "play":
                # The Spotify search takes 1-2s: launch it in parallel and use
                # that gap for the spoken ack ("¡Voy!") -> immediate response.
                box: list = []
                th = threading.Thread(
                    target=lambda: box.append(self.tools.call(tool, query=query)),
                    daemon=True)
                th.start()
                self.voice.say(random.choice(self.persona.music_acks))
                th.join(timeout=15)
                res = box[0] if box else None
                if res is None:
                    reply = self._t("Uy, Spotify no me responde ahora mismo.",
                                   "Oops, Spotify isn't responding right now.")
                elif res.ok:
                    reply = f"{res.summary} 🎵"
                else:
                    reply = res.summary
            else:
                res = self.tools.call(tool, query=query)
                reply = res.summary.capitalize() if res.ok else res.summary
            self.tools.call("speak", text=reply)
            # Leaves the song visible on the display after speaking.
            if res is not None and res.ok and action == "play":
                verb = "playing" if self.lang == "en" else "reproduciendo"
                song = res.summary.replace(verb, "").strip()
                self.display.song(song)
            if res is not None:
                self._remember(self._t(f"Música: {res.summary}", f"Music: {res.summary}"),
                               kind="dialogue", source="self", salience=0.3)
            return

        mems = self.memory.retrieve(user_text, k=3)
        s = self.state
        visto = self._last_seen or self._t("nada reconocible en concreto",
                                           "nothing specific I can recognize")
        mtxt = "\n".join(f"- {m['text'][:120]}" for m in mems[:3]) or \
            self._t("- (aún pocas)", "- (not many yet)")
        reunion = ""
        if getattr(self, "_reunion_h", 0.0) >= self.reunion_after_h:
            reunion = self._t(
                f"- Hacía {self._reunion_h:.0f} horas que no hablaban y "
                f"te alegra tenerle de vuelta: que se note el cariño.\n",
                f"- It had been {self._reunion_h:.0f} hours since you last talked and "
                f"you're glad to have them back: let the warmth show.\n")
        if self.lang == "en":
            energy_word = "energetic" if s.energy > 0.5 else "a bit tired"
            sys = (self.persona.chat_static +
                   f"\n\n# Right now\n"
                   f"{reunion}"
                   f"- Mood: {s.mood_descriptor('en')}; {energy_word}. "
                   f"Bonds: {s.top_affinity('en')}.\n"
                   f"- Through your camera you see: {visto}. If asked what you see, "
                   f"base it ONLY on this; don't make up objects.\n"
                   f"# Memories that might help\n{mtxt}")
        else:
            energy_word = "con energía" if s.energy > 0.5 else "un poco cansada"
            sys = (self.persona.chat_static +
                   f"\n\n# Ahora mismo\n"
                   f"{reunion}"
                   f"- Ánimo: {s.mood_descriptor()}; {energy_word}. "
                   f"Vínculos: {s.top_affinity()}.\n"
                   f"- Por tu cámara ves: {visto}. Si te preguntan qué ves, "
                   f"básate SOLO en esto; no inventes objetos.\n"
                   f"# Recuerdos que pueden ayudar\n{mtxt}")
        # Streaming: speaks the first sentence as soon as it exists; if it takes
        # a while, drops a filler. The full response keeps generating while it speaks.
        reply = self.speak_streaming(
            self._t(f'La persona te dice: "{user_text}"\nTu respuesta:',
                   f'The person says to you: "{user_text}"\nYour response:'),
            system=sys, temperature=0.7, max_tokens=100)
        if not reply:
            reply = self._t("Perdona, no te seguí.", "Sorry, I didn't follow that.")
            self.tools.call("speak", text=reply)
        self._remember(self._t(f"Le respondí: {reply}", f"I replied: {reply}"),
                      kind="dialogue", source="self", salience=0.4)

    # ------------------------------------------------------------------
    # Remote (text) conversation turn — Discord and future text channels.
    # Same Mira: same persona, memory and state; just no TTS on this side.
    # ------------------------------------------------------------------
    def converse_remote(self, user_text: str, source: str = "discord",
                        who: str = "") -> str:
        with self._turn_lock:        # one conversation at a time on Ollama
            now = time.time()
            prev_talk = self.state.last_talk_ts
            self._reunion_h = ((now - prev_talk) / 3600.0) if prev_talk else 0.0
            self.state.last_talk_ts = now
            evt = Event(kind="dialogue", text=user_text, entity=self.user_key,
                        is_positive_social=True, salience=0.6, source=source)
            self.state.on_event(evt)
            self._remember(self._t(f"Me escribió por {source}: {user_text}",
                                  f"They texted me on {source}: {user_text}"),
                          kind="dialogue", source=source, salience=0.6)
            self.display.heard(f"[{source}] {user_text}")
            reply = self._remote_reply(user_text)
            self._remember(self._t(f"Le respondí por {source}: {reply}",
                                  f"I replied on {source}: {reply}"),
                          kind="dialogue", source="self", salience=0.4)
            return reply

    def _remote_reply(self, user_text: str) -> str:
        # Instant paths first, same as the voice turn.
        quick = self.smalltalk_reply(user_text)
        if quick:
            return quick
        vol = self.volume_intent(user_text)
        if vol:
            action, level = vol
            res = self.tools.call("volume", action=action, level=level)
            return res.summary
        # Music still makes sense remotely: it plays on the home speakers.
        intent = self.music_intent(user_text)
        if intent:
            action, query = intent
            if self.music is None:
                return self._t("Spotify no está configurado.",
                               "Spotify isn't configured.")
            if action == "liked":
                ok, msg = self.music.play_liked()
            elif action == "playlist":
                ok, msg = self.music.play_playlist(query)
            else:
                tool = {"play": "play_music", "pause": "pause_music",
                        "next": "next_music"}[action]
                res = self.tools.call(tool, query=query)
                ok, msg = res.ok, res.summary
            return (msg + " 🎵") if ok else msg
        app_reply = self.handle_app_intent(user_text)
        if app_reply:
            return app_reply
        # "What do you see?" works remotely too — she looks through her camera
        # at home and tells you by text.
        if self.scene_intent(user_text):
            res = self.tools.call("describe_scene")
            return res.summary if res.ok else self._t(
                "No pude ver bien la escena esta vez, perdona.",
                "I couldn't get a good look this time, sorry.")
        if self.vision_intent(user_text):
            dets = self.perception.detect_now() if self.perception else None
            if dets is None:
                return self._t("Ahora mismo no tengo cámara para mirar, lo siento.",
                               "I don't have a camera to look through right now, sorry.")
            if not dets:
                return self._t("Miro con mi cámara... pero no reconozco nada "
                               "en concreto ahora mismo.",
                               "I'm looking through my camera... but I don't "
                               "recognize anything specific right now.")
            return self._t(f"¡A ver...! Veo {describe_detections(dets, self.lang)}.",
                           f"Let's see...! I see {describe_detections(dets, self.lang)}.")
        # Free conversation via the LLM (non-streaming: it's a text reply).
        mems = self.memory.retrieve(user_text, k=3)
        s = self.state
        mtxt = "\n".join(f"- {m['text'][:120]}" for m in mems[:3]) or \
            self._t("- (aún pocas)", "- (not many yet)")
        medium = self._t(
            "- Te está escribiendo por mensaje de texto (Discord), no está en "
            "casa contigo: responde como en un chat, breve y con cariño.\n",
            "- They're texting you (Discord), they're not home with you: "
            "reply like in a chat, brief and warm.\n")
        if self.lang == "en":
            energy_word = "energetic" if s.energy > 0.5 else "a bit tired"
            sys = (self.persona.chat_static +
                   f"\n\n# Right now\n{medium}"
                   f"- Mood: {s.mood_descriptor('en')}; {energy_word}. "
                   f"Bonds: {s.top_affinity('en')}.\n"
                   f"# Memories that might help\n{mtxt}")
        else:
            energy_word = "con energía" if s.energy > 0.5 else "un poco cansada"
            sys = (self.persona.chat_static +
                   f"\n\n# Ahora mismo\n{medium}"
                   f"- Ánimo: {s.mood_descriptor()}; {energy_word}. "
                   f"Vínculos: {s.top_affinity()}.\n"
                   f"# Recuerdos que pueden ayudar\n{mtxt}")
        reply = self.llm.generate(
            self._t(f'Te escribe: "{user_text}"\nTu respuesta:',
                   f'They text you: "{user_text}"\nYour response:'),
            system=sys, temperature=0.7, max_tokens=140).strip()
        reply = reply.strip('"«»\'` ')
        return reply or self._t("Perdona, no te seguí.",
                                "Sorry, I didn't follow that.")

    # ------------------------------------------------------------------
    # One full cognitive tick
    # ------------------------------------------------------------------
    async def cognitive_tick(self) -> None:
        s = self.state
        # The VRM avatar reflects the affective state (rate-limited on the client).
        _avatar.emotion(s.valence, s.arousal)

        # 1) SENSE — drain perception into working memory and modulate state
        drained = 0
        while not self.queue.empty():
            evt = await self.queue.get()
            s.on_event(evt)
            if evt.source == "camera" and "Veo:" in evt.text:
                raw = evt.text.split("Veo:")[-1].strip()
                dets = [{"label": p.strip()} for p in raw.split(",") if p.strip()]
                self._last_seen = describe_detections(dets, self.lang) or raw
            if "person" in evt.text.lower() or "persona" in evt.text.lower():
                self._last_person_ts = time.time()   # someone is present
            if evt.salience >= 0.5:
                self.memory.write(evt.text, kind=evt.kind, source=evt.source,
                                  salience=evt.salience)
            drained += 1

        # COMPANION MODE: if someone is around, do NOT run heavy activity
        # (web/reflection) that would occupy Ollama. Just observe and update
        # your state, so you can respond instantly when spoken to.
        if self.person_present():
            print(f"\n── tick #{s.ticks} · {s.age_descriptor()} · "
                  f"keeping company (someone present) ──", flush=True)
            self._advance_homeostasis()
            self._adapt_tick(eventful=True)
            return

        # 2) THINK — drives pick a goal; HTN decomposes it
        goal = s.select_goal()
        topic = self.pick_topic()
        self._current_topic = topic
        sym = self.build_sym_state(goal, topic)
        plan = await asyncio.to_thread(self.planner.plan_goal, sym, goal)
        plan = plan[: self.max_ops]

        age = s.age_descriptor()
        print(f"\n── tick #{s.ticks} · {age} · sensed:{drained} ──", flush=True)
        print(f"   drives → cur {s.curiosity:.2f} bore {s.boredom:.2f} "
              f"soc {s.social_need:.2f} ene {s.energy:.2f} | mood {s.mood_descriptor()}",
              flush=True)
        print(f"   GOAL: {goal} (topic: {topic})", flush=True)
        print(f"   HTN PLAN: {[p[0] for p in plan]}", flush=True)

        # 3) ACT — execute operators
        for op_name, args in plan:
            await asyncio.to_thread(self.execute_op, op_name, args, goal)

        # 3b) Conversational INITIATIVE: someone is around but nobody has
        # talked in a while -> sometimes Mira breaks the ice herself. Takes
        # priority over (and suppresses) the generic monologue this tick.
        initiated = await self._maybe_initiate()

        # 3c) Autonomous speech: ONLY occasional and only if someone is present.
        # If alone or mid conversation turn, think silently (logs only).
        may_speak = (not initiated
                     and not self.conversing.is_set()
                     and (self.person_present() or not self.silent_alone)
                     and random.random() < self.speak_prob)
        if may_speak:
            utter = await asyncio.to_thread(self._generate_utterance, goal)
            if not self.conversing.is_set():
                self.tools.call("speak", text=utter)
                self.memory.write(self._t(f"Pensé en voz alta: {utter}",
                                         f"I thought out loud: {utter}"),
                                 kind="dialogue", source="self", salience=0.3)

        # 4) LEARN — consolidate if energy is low ("sleep")
        if s.energy < self.energy_thresh:
            print("   💤 low energy → consolidating memory (sleep)", flush=True)
            report = await asyncio.to_thread(self.memory.consolidate)
            if report.get("insight"):
                print(f"   ✨ insight: {report['insight']}", flush=True)
            # Trait drift based on accumulated experience.
            s.drift_traits({
                "openness": 0.02 if s.curiosity > 0.6 else -0.01,
                "playfulness": 0.01 if s.valence > 0 else -0.01,
            })
            s.rest()

        # 5) Homeostasis on the real-time clock + throttled persistence
        self._advance_homeostasis()
        self._adapt_tick(eventful=drained > 0)

    # ------------------------------------------------------------------
    # Music monitor: comments on the song when it ends and offers shuffle
    # ------------------------------------------------------------------
    async def music_monitor(self) -> None:
        if not (self.music and self.music.available):
            return
        print("[MUSIC] playback monitor active", flush=True)
        last = None
        commented: set = set()
        _song_sent_ts = 0.0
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
            # Natural end: it was playing near the end and has now stopped/changed.
            ended = None
            if last and last.get("progress_frac", 0) > 0.80:
                if st is None or not st.get("is_playing") or st.get("id") != last["id"]:
                    ended = last
            if ended and ended["id"] not in commented:
                commented.add(ended["id"])
                still_playing = bool(st and st.get("is_playing"))
                if not still_playing:
                    # Playback actually stopped: offering to continue is useful.
                    await asyncio.to_thread(self._comment_on_song, ended, True)
                elif (random.random() < self._comment_prob
                      and time.time() - self._last_comment_ts
                          > self._comment_cooldown * 60):
                    # Mid-playlist transition: brief remark, no question,
                    # and only sometimes (commenting EVERY song got old fast).
                    await asyncio.to_thread(self._comment_on_song, ended, False)
            # The avatar dances while something is playing and stops when paused/ended.
            # The song is re-sent every ~30 s as a keepalive: if the avatar
            # server restarts mid-track it loses its snapshot and would
            # otherwise stay still until the next track change.
            if st and st.get("is_playing"):
                if (not last or last.get("id") != st.get("id")
                        or time.time() - _song_sent_ts > 30):
                    _avatar.song(f"{st.get('name', '')} · {st.get('artist', '')}")
                    _song_sent_ts = time.time()
            elif last:
                _avatar.song("")
            last = st if (st and st.get("is_playing")) else None

    # Pre-made comments when a song ends: instant. It used to do a web_search
    # (2-6s) + LLM (3-10s) and the comment would arrive way too late.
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

    # Brief remarks for a mid-playlist transition: no question, the music
    # keeps going on its own.
    SONG_REMARKS = {
        "es": [
            "¡Qué bonita estuvo {name}!",
            "Me encantó esa de {artist}.",
            "Uy, {name} me gustó mucho.",
            "Esa de {artist} estuvo preciosa.",
        ],
        "en": [
            "Oh, {name} was lovely!",
            "I really liked that one by {artist}.",
            "Mmm, {name} was so good.",
            "That {artist} song was beautiful.",
        ],
    }

    def _comment_on_song(self, track: dict, offer_shuffle: bool = True) -> None:
        """Comments on the song that just ended; optionally offers to keep going."""
        self.conversing.set()
        ducked = False
        try:
            info = self._t(f"{track['name']} de {track['artist']}",
                          f"{track['name']} by {track['artist']}")
            table = self.SONG_COMMENTS if offer_shuffle else self.SONG_REMARKS
            comments = table.get(self.lang, table["es"])
            comment = random.choice(comments).format(
                name=track["name"], artist=track["artist"])
            if offer_shuffle:
                self._shuffle_seed = track.get("id")
                self._awaiting_shuffle = bool(self._shuffle_seed)
                self._awaiting_shuffle_ts = time.time()
            else:
                # The next track is already playing: duck it so she's heard.
                ducked = self.music.duck(self.duck_to)
            self._last_comment_ts = time.time()
            self.tools.call("speak", text=comment)
            self._remember(self._t(f"Terminó la canción {info}; comenté: {comment}",
                                  f"The song {info} ended; I commented: {comment}"),
                          kind="dialogue", source="self", salience=0.4)
        finally:
            if ducked:
                self.music.unduck()
            self.conversing.clear()

    async def _wake_up_sequence(self) -> None:
        """Mira 'wakes up' like a little person and lets you know she's ready."""
        print("── wake-up sequence ──", flush=True)
        # 1) Eyes-opening animation on the display.
        await asyncio.to_thread(self.display.wake_animation)
        # 2) Ascending chime = 'ready' signal.
        await asyncio.to_thread(self.voice.chime, True)
        # 3) Just-woke-up greeting (fixed -> instant and full of character).
        greet = random.choice(self.persona.wake_greetings)
        self.tools.call("speak", text=greet)
        # 4) Stays listening.
        self.display.status("idle")

    # ------------------------------------------------------------------
    # Orchestration
    # ------------------------------------------------------------------
    async def run(self, max_ticks: int | None = None) -> None:
        print(f"═══ {self.name} wakes up ═══", flush=True)
        print(f"    LLM: {'OK' if self.llm.ping() else 'NOT AVAILABLE'} · "
              f"vision: {'OK' if self.perception.vision_available else 'off'} · "
              f"voice: {'OK' if self.voice.ok else 'text'} · "
              f"hearing: {'OK' if self.ear.asr_available else 'off'} · "
              f"display: {'OK' if self.display.ok else 'off'} · "
              f"memories: {self.memory.count()}", flush=True)

        self.display.status("warmup")
        self.models.ensure_core()      # everything is ALREADY loaded (vision/audio/LLM)
        # Pre-warms the conversation prompt PREFIX: leaves its KV in Ollama's
        # cache so the first turn responds in ~1s.
        try:
            self.llm.generate("Hola", system=self.persona.chat_static, max_tokens=1)
        except Exception:
            pass

        # --- "Wake up" sequence: signal that she's ready ---
        await self._wake_up_sequence()

        # Canned phrases (wake acks, fillers, music acks) render instantly
        # once cached; warm them in the background so even the FIRST "Yes?
        # tell me" doesn't pay Kokoro's synthesis time.
        threading.Thread(target=self.voice.prewarm, daemon=True,
                         args=([*self.persona.wake_acks,
                                *self.persona.thinking_fillers,
                                *self.persona.music_acks],)).start()

        # Perception (camera) + conversation (microphone) workers
        tasks = [asyncio.create_task(self.perception.run(self.queue))]
        if self.cfg.perception.get("conversational", True):
            tasks.append(asyncio.create_task(self.mic_worker()))
        if self.music and self.music.available:
            tasks.append(asyncio.create_task(self.music_monitor()))
        bridge = self.apps.get("discord")
        if bridge is not None and bridge.available:
            tasks.append(asyncio.create_task(bridge.run()))
        mbridge = self.apps.get("mobile")
        if mbridge is not None and mbridge.available:
            tasks.append(asyncio.create_task(mbridge.run()))

        n = 0
        try:
            while self.running:
                # Absolute priority to conversation: while you're talking to her,
                # the autonomous loop stops so it doesn't steal time from Ollama.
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
            self._stop.set()             # unblocks the mic listening
            for t in tasks:
                t.cancel()
            self.shutdown()

    def shutdown(self) -> None:
        print(f"\n═══ {self.name} goes to sleep ═══", flush=True)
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
    ap = argparse.ArgumentParser(description="Mira — local autonomous agent")
    ap.add_argument("--ticks", type=int, default=None,
                    help="number of ticks to run (default: unlimited)")
    ap.add_argument("--config", default=None)
    args = ap.parse_args()
    mira = Mira(args.config)
    try:
        asyncio.run(mira.run(max_ticks=args.ticks))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
