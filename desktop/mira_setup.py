#!/usr/bin/env python3
"""Mira Setup — native desktop app for configuring Mira (GTK3).

Thin GTK client over the SAME local API the web panel already exposes
(`panel/server.py`, http://127.0.0.1:8888) — no business logic is duplicated
here: doctor checks, service control, config read/write, TTS test and the
new audio endpoints all live in the panel, which stays the single source of
truth reachable from the browser too. If the panel isn't running, this app
starts it (`systemctl --user start mira-panel.service`) before giving up.

Requires PyGObject/GTK3, which ships with the GNOME desktop already — no
extra install needed on the Jetson.
"""
from __future__ import annotations

import json
import subprocess
import threading
import time
import urllib.request

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk  # noqa: E402

API = "http://127.0.0.1:8888"


# ============================================================== API client

def api_get(path: str, timeout: float = 6.0):
    with urllib.request.urlopen(f"{API}{path}", timeout=timeout) as r:
        return json.loads(r.read())


def api_post(path: str, data: dict, timeout: float = 20.0):
    body = json.dumps(data).encode()
    req = urllib.request.Request(
        f"{API}{path}", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def panel_reachable() -> bool:
    try:
        api_get("/api/meta", timeout=2.0)
        return True
    except Exception:
        return False


def ensure_panel_running() -> bool:
    """Starts mira-panel.service if it's down; polls briefly for it to answer."""
    if panel_reachable():
        return True
    subprocess.run(["systemctl", "--user", "start", "mira-panel.service"],
                   capture_output=True, timeout=15)
    for _ in range(20):
        time.sleep(0.3)
        if panel_reachable():
            return True
    return False


# ============================================================ dotted paths

def get_path(d: dict, path: str, default=None):
    cur = d
    for k in path.split("."):
        if not isinstance(cur, dict) or k not in cur:
            return default
        cur = cur[k]
    return cur


def set_path(d: dict, path: str, value) -> None:
    keys = path.split(".")
    cur = d
    for k in keys[:-1]:
        cur = cur.setdefault(k, {})
    cur[keys[-1]] = value


def toast(parent: Gtk.Window, text: str) -> None:
    """Small transient info bar at the bottom, roughly like the web panel's toast."""
    dialog = Gtk.MessageDialog(
        transient_for=parent, modal=False,
        message_type=Gtk.MessageType.INFO, buttons=Gtk.ButtonsType.OK,
        text=text)
    dialog.connect("response", lambda d, r: d.destroy())
    GLib.timeout_add(3500, lambda: (dialog.destroy(), False)[1]
                     if dialog.get_mapped() else False)
    dialog.show()


# ==================================================================== data

KNOWN_TOOLS = ["web_search", "capture_frame", "detect_objects", "query_memory",
               "store_memory", "speak", "reflect", "run_python", "wait",
               "play_music", "pause_music", "next_music", "volume",
               "describe_scene"]

# (label, dotted path, kind, extra) — the exhaustive config.json schema.
# output_sink / input_source are deliberately NOT here: the Audio tab owns
# those (it applies them live via pactl too, not just on next restart).
SECTIONS: list[tuple[str, list[tuple[str, str, str, dict]]]] = [
    ("Identidad", [
        ("Nombre del agente", "agent_name", "text", {}),
        ("Persona activa", "persona", "combo", {"meta": "personas"}),
        ("Nombre de la usuaria", "user_name", "text", {}),
        ("Idioma", "language", "combo", {"options": ["es", "en"]}),
    ]),
    ("Modelo de lenguaje (LLM)", [
        ("Modelo núcleo", "llm.core_model", "text", {}),
        ("Modelo de fondo", "llm.background_model", "text", {}),
        ("Modelo de embeddings", "llm.embed_model", "text", {}),
        ("Modelo de visión (VLM)", "llm.vision_model", "text", {}),
        ("Host de Ollama", "llm.host", "text", {}),
        ("keep_alive", "llm.keep_alive", "text", {}),
        ("Hilos (num_thread)", "llm.num_thread", "int", {"min": 1, "max": 16}),
        ("Temperatura", "llm.temperature", "float", {"min": 0, "max": 2, "step": 0.05}),
        ("top_k", "llm.top_k", "int", {"min": 1, "max": 200}),
        ("top_p", "llm.top_p", "float", {"min": 0, "max": 1, "step": 0.05}),
        ("Contexto (num_ctx)", "llm.num_ctx", "int", {"min": 256, "max": 32768, "step": 256}),
    ]),
    ("Bucle cognitivo", [
        ("Intervalo del tick (s)", "loop.tick_seconds", "float", {"min": 1, "max": 120, "step": 1}),
        ("Intervalo máx. en soledad (s)", "loop.tick_seconds_max", "float", {"min": 1, "max": 300, "step": 1}),
        ("Umbral de energía p/consolidar", "loop.consolidate_energy_threshold", "float", {"min": 0, "max": 1, "step": 0.05}),
        ("Máx. operadores por plan", "loop.max_ops_per_plan", "int", {"min": 1, "max": 20}),
        ("Prob. de hablar sola", "loop.speak_probability", "float", {"min": 0, "max": 1, "step": 0.01}),
        ("Silenciosa si está sola", "loop.silent_when_alone", "bool", {}),
        ("Horas para 'reencuentro'", "loop.reunion_hours", "float", {"min": 0, "max": 72, "step": 0.5}),
    ]),
    ("Memoria", [
        ("Decaimiento (lambda)", "memory.decay_lambda", "float", {"min": 0, "max": 1, "step": 0.01}),
        ("Peso recencia", "memory.w_recency", "float", {"min": 0, "max": 3, "step": 0.1}),
        ("Peso importancia", "memory.w_importance", "float", {"min": 0, "max": 3, "step": 0.1}),
        ("Peso relevancia", "memory.w_relevance", "float", {"min": 0, "max": 3, "step": 0.1}),
        ("Recuerdos a recuperar (k)", "memory.retrieve_k", "int", {"min": 1, "max": 30}),
        ("Podar bajo salience", "memory.prune_below_salience", "float", {"min": 0, "max": 1, "step": 0.01}),
        ("Ruta BD (no cambiar en caliente)", "memory.db_path", "text", {}),
        ("Ruta vectores (no cambiar en caliente)", "memory.vector_path", "text", {}),
    ]),
    ("Visión / cámara", [
        ("Cámara activada", "perception.camera_enabled", "bool", {}),
        ("Fuente de cámara", "perception.camera_source", "text", {}),
        ("Rotación", "perception.camera_rotation", "combo", {"options": ["0", "90", "180", "270"]}),
        ("Modelo YOLO", "perception.yolo_model", "text", {}),
        ("Engine TensorRT", "perception.yolo_engine", "text", {}),
        ("Tamaño de imagen YOLO", "perception.yolo_imgsz", "int", {"min": 160, "max": 1280, "step": 32}),
        ("Confianza mínima YOLO", "perception.yolo_conf", "float", {"min": 0, "max": 1, "step": 0.05}),
        ("Periodo de detección (s)", "perception.detect_period_seconds", "float", {"min": 1, "max": 60, "step": 0.5}),
    ]),
    ("Voz y escucha", [
        ("Micrófono activado", "perception.audio_enabled", "bool", {}),
        ("Modo conversacional", "perception.conversational", "bool", {}),
        ("Dispositivo de entrada (Pulse)", "perception.input_device", "text", {}),
        ("Modo de activación", "perception.wake_mode", "combo", {"options": ["asr", "wakeword", "energy"]}),
        ("Frases de activación (una por línea)", "perception.wake_phrases", "lines", {}),
        ("Umbral difuso de activación", "perception.wake_fuzzy_threshold", "float", {"min": 0, "max": 1, "step": 0.01}),
        ("Nivel de energía de voz", "perception.voice_onset_level", "int", {"min": 0, "max": 5000, "step": 10}),
        ("Modelo de wakeword", "perception.wakeword_model", "text", {}),
        ("Umbral de wakeword", "perception.wakeword_threshold", "float", {"min": 0, "max": 1, "step": 0.01}),
        ("Modelo ASR (conversación)", "perception.asr_model", "combo", {"options": ["tiny", "base", "small", "medium", "large-v3"]}),
        ("Beam size ASR", "perception.asr_beam", "int", {"min": 1, "max": 10}),
        ("Modelo ASR (wake)", "perception.wake_asr_model", "combo", {"options": ["tiny", "base", "small"]}),
        ("Sample rate forzado (Hz, vacío=auto)", "perception.input_sample_rate", "int_null", {}),
        ("Debug del wake en logs", "perception.wake_debug", "bool", {}),
    ]),
    ("Síntesis de voz (TTS)", [
        ("TTS activado", "voice.tts_enabled", "bool", {}),
        ("Binario de Piper", "voice.piper_bin", "text", {}),
        ("Voz principal", "voice.voice_model", "combo", {"meta": "voices"}),
        ("Voz de respaldo", "voice.voice_fallback", "combo_entry", {"meta": "voices"}),
        ("Sample rate de Piper", "voice.piper_rate", "int", {"min": 8000, "max": 48000, "step": 1000}),
        ("Volumen de voz (%)", "voice.tts_volume", "int", {"min": 0, "max": 150}),
        ("Voz en inglés (opcional)", "voice.voice_model_en", "combo_entry", {"meta": "voices"}),
        ("Retardo boca-avatar (ms)", "voice.avatar_mouth_delay_ms", "int", {"min": 0, "max": 1000, "step": 10}),
    ]),
    ("Avatar / interfaz", [
        ("Caras 2D activadas", "ui.faces_enabled", "bool", {}),
        ("Carpeta de caras", "ui.faces_dir", "text", {}),
    ]),
    ("Herramientas", [
        ("Búsqueda web activada", "tools.web_search_enabled", "bool", {}),
        ("Límite de búsqueda web (s)", "tools.web_rate_limit_seconds", "float", {"min": 0, "max": 120, "step": 1}),
        ("Ejecutar Python activado", "tools.run_python_enabled", "bool", {}),
        ("Timeout de run_python (s)", "tools.run_python_timeout", "int", {"min": 1, "max": 60}),
        ("GPIO activado", "tools.gpio_enabled", "bool", {}),
    ]),
    ("Música y Spotify", [
        ("Música activada", "music.enabled", "bool", {}),
        ("Dispositivo Spotify preferido", "music.preferred_device", "text", {}),
        ("Volumen de ducking (%)", "music.duck_volume", "int", {"min": 0, "max": 100}),
        ("Client ID de Spotify", "music.spotify.client_id", "text", {}),
        ("Client secret de Spotify", "music.spotify.client_secret", "password", {}),
        ("Redirect URI de Spotify", "music.spotify.redirect_uri", "text", {}),
    ]),
]


# ============================================================== widget row

def _make_widget(kind: str, value, extra: dict, meta: dict):
    """Returns (widget, getter()->value). Widgets bind live via signals to a
    caller-supplied setter, so the shared cfg dict always mirrors the UI."""
    if kind == "bool":
        w = Gtk.Switch(active=bool(value), valign=Gtk.Align.CENTER)
        return w, (lambda: w.get_active())
    if kind in ("int", "float"):
        lo = extra.get("min", 0)
        hi = extra.get("max", 1_000_000)
        step = extra.get("step", 1 if kind == "int" else 0.1)
        adj = Gtk.Adjustment(value=float(value or 0), lower=float(lo),
                             upper=float(hi), step_increment=float(step),
                             page_increment=float(step) * 5)
        digits = 0 if kind == "int" else 3
        w = Gtk.SpinButton(adjustment=adj, digits=digits, numeric=True)
        w.set_value(float(value or 0))
        if kind == "int":
            return w, (lambda: int(w.get_value()))
        return w, (lambda: round(w.get_value(), 4))
    if kind == "int_null":
        w = Gtk.Entry(text="" if value in (None, "") else str(value),
                      placeholder_text="auto")

        def _get():
            t = w.get_text().strip()
            return int(t) if t else None
        return w, _get
    if kind == "password":
        w = Gtk.Entry(text=str(value or ""), visibility=False)
        return w, (lambda: w.get_text())
    if kind == "lines":
        buf = Gtk.TextBuffer()
        buf.set_text("\n".join(value or []))
        w = Gtk.TextView(buffer=buf, wrap_mode=Gtk.WrapMode.WORD)
        w.set_size_request(-1, 90)

        def _get():
            text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
            return [ln.strip() for ln in text.splitlines() if ln.strip()]
        frame = Gtk.Frame()
        frame.add(w)
        return frame, _get
    if kind in ("combo", "combo_entry"):
        options = extra.get("options")
        if options is None:
            options = meta.get(extra.get("meta", ""), [])
        w = Gtk.ComboBoxText(has_entry=(kind == "combo_entry"))
        for opt in options:
            w.append_text(opt)
        cur = str(value or "")
        if kind == "combo_entry":
            w.get_child().set_text(cur)
        else:
            if cur and cur not in options:
                w.append_text(cur)
            w.set_active(options.index(cur) if cur in options else
                         (len(options) if cur else -1))
        return w, (lambda: w.get_active_text() or "")
    # fallback: plain text
    w = Gtk.Entry(text=str(value if value is not None else ""))
    return w, (lambda: w.get_text())


def build_config_form(cfg: dict, meta: dict) -> tuple[Gtk.Widget, list]:
    """Builds the full scrollable, sectioned config form. Returns the widget
    tree plus a list of (path, getter) used to read live values back."""
    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10,
                    margin=14)
    note = Gtk.Label(
        label="La entrada/salida de audio (micrófono/altavoz) se gestiona "
              "en la pestaña Audio. Los cambios de aquí se aplican al "
              "reiniciar a Mira.",
        wrap=True, xalign=0)
    note.get_style_context().add_class("dim-label")
    outer.pack_start(note, False, False, 0)

    getters: list[tuple[str, callable]] = []
    for title, fields in SECTIONS:
        expander = Gtk.Expander(label=f"  {title}", expanded=(title == "Identidad"))
        grid = Gtk.Grid(row_spacing=8, column_spacing=14, margin=10)
        for row, (label, path, kind, extra) in enumerate(fields):
            lbl = Gtk.Label(label=label, xalign=0)
            lbl.set_size_request(260, -1)
            value = get_path(cfg, path)
            widget, getter = _make_widget(kind, value, extra, meta)
            widget.set_hexpand(True)
            grid.attach(lbl, 0, row, 1, 1)
            grid.attach(widget, 1, row, 1, 1)
            getters.append((path, getter))
        expander.add(grid)
        outer.pack_start(expander, False, False, 0)

    # safety.allowlist_tools: friendlier checklist instead of raw JSON list.
    expander = Gtk.Expander(label="  Seguridad — herramientas permitidas")
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=10)
    current = set(get_path(cfg, "safety.allowlist_tools", []) or [])
    checks: list[tuple[str, Gtk.CheckButton]] = []
    flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE,
                       max_children_per_line=3, row_spacing=4, column_spacing=10)
    for tool in KNOWN_TOOLS:
        cb = Gtk.CheckButton(label=tool, active=(tool in current))
        checks.append((tool, cb))
        flow.add(cb)
    box.pack_start(flow, False, False, 0)
    extra_tools = sorted(current - set(KNOWN_TOOLS))
    extra_entry = Gtk.Entry(text=", ".join(extra_tools),
                            placeholder_text="otras tools, separadas por coma")
    box.pack_start(Gtk.Label(label="Otras (no listadas arriba):", xalign=0), False, False, 0)
    box.pack_start(extra_entry, False, False, 0)
    expander.add(box)
    outer.pack_start(expander, False, False, 0)

    def _get_allowlist():
        chosen = [t for t, cb in checks if cb.get_active()]
        extra = [t.strip() for t in extra_entry.get_text().split(",") if t.strip()]
        return chosen + [t for t in extra if t not in chosen]
    getters.append(("safety.allowlist_tools", _get_allowlist))

    scroller = Gtk.ScrolledWindow()
    scroller.add(outer)
    return scroller, getters


# =============================================================== main app

class MiraSetupWindow(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application):
        super().__init__(application=app, title="Mira — Configuración",
                         default_width=980, default_height=680)
        self.cfg: dict = {}
        self.meta: dict = {"personas": [], "voices": []}
        self.getters: list[tuple[str, callable]] = []
        self._mic_thread: threading.Thread | None = None
        self._mic_stop = threading.Event()

        header = Gtk.HeaderBar(show_close_button=True, title="Mira",
                               subtitle="configuración y ajustes")
        self.set_titlebar(header)
        save_btn = Gtk.Button(label="Guardar")
        save_btn.get_style_context().add_class("suggested-action")
        save_btn.connect("clicked", self.on_save)
        header.pack_end(save_btn)
        restart_btn = Gtk.Button(label="Guardar y reiniciar Mira")
        restart_btn.connect("clicked", self.on_save_and_restart)
        header.pack_end(restart_btn)
        reload_btn = Gtk.Button.new_from_icon_name(
            "view-refresh-symbolic", Gtk.IconSize.BUTTON)
        reload_btn.set_tooltip_text("Recargar todo desde el panel")
        reload_btn.connect("clicked", lambda *_: self.reload_all())
        header.pack_start(reload_btn)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        sidebar = Gtk.StackSidebar(stack=self.stack)
        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        body.pack_start(sidebar, False, False, 0)
        body.pack_start(self.stack, True, True, 0)
        self.add(body)

        # Each page is a PERMANENT container added to the stack once, in
        # order. Reloading fills it with fresh content instead of removing
        # and re-adding it — Gtk.Stack has no reorder API, so swapping pages
        # in and out would scramble the sidebar order on every refresh.
        self.page_setup = self._build_placeholder()
        self.page_config = self._build_placeholder()
        self.page_audio = self._build_placeholder()
        self.page_control = self._build_placeholder()
        self.page_doctor = self._build_placeholder()
        self.page_logs = self._build_placeholder()
        self.stack.add_titled(self.page_setup, "setup", "Inicio rápido")
        self.stack.add_titled(self.page_config, "config", "Configuración")
        self.stack.add_titled(self.page_audio, "audio", "Audio")
        self.stack.add_titled(self.page_control, "control", "Servicios")
        self.stack.add_titled(self.page_doctor, "doctor", "Diagnóstico")
        self.stack.add_titled(self.page_logs, "logs", "Logs")

        self._log_offset = -1
        self.connect("destroy", lambda *_: self._mic_stop.set())

        self.show_all()
        GLib.idle_add(self.reload_all)
        GLib.timeout_add(5000, self._tick_control)
        GLib.timeout_add(2000, self._tick_logs)

    def _build_placeholder(self) -> Gtk.Widget:
        box = Gtk.Box()
        box.pack_start(Gtk.Spinner(active=True, halign=Gtk.Align.CENTER,
                                   valign=Gtk.Align.CENTER), True, True, 20)
        return box

    def _fill_page(self, container: Gtk.Container, new_child: Gtk.Widget) -> None:
        """Replaces `container`'s single child with `new_child` in place —
        the container itself stays put in the stack, so page order/identity
        never changes across reloads."""
        for child in list(container.get_children()):
            container.remove(child)
        container.pack_start(new_child, True, True, 0)
        new_child.show_all()

    # ---------------------------------------------------------- data reload

    def reload_all(self, *_a):
        try:
            self.meta = api_get("/api/meta")
            self.cfg = api_get("/api/config")
        except Exception as e:
            toast(self, f"No se pudo hablar con el panel: {e}")
            return False
        self._rebuild_setup()
        self._rebuild_config()
        self._rebuild_audio()
        self._rebuild_control()
        self._rebuild_doctor()
        self._rebuild_logs()
        return False

    # -------------------------------------------------------------- setup

    def _rebuild_setup(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14,
                     margin=24)
        title = Gtk.Label(xalign=0)
        title.set_markup("<span size='x-large' weight='bold'>Inicio rápido</span>")
        box.pack_start(title, False, False, 0)
        box.pack_start(Gtk.Label(
            label="Lo esencial para que Mira hable con quien tú quieras, "
                 "en el idioma que quieras.", xalign=0, wrap=True), False, False, 0)

        grid = Gtk.Grid(row_spacing=10, column_spacing=14)

        def row(i, label, widget):
            lbl = Gtk.Label(label=label, xalign=0)
            lbl.set_size_request(200, -1)
            grid.attach(lbl, 0, i, 1, 1)
            grid.attach(widget, 1, i, 1, 1)

        name_e = Gtk.Entry(text=get_path(self.cfg, "agent_name", "Mira"))
        name_e.connect("changed", lambda w: set_path(self.cfg, "agent_name", w.get_text()))
        row(0, "Nombre del agente", name_e)

        user_e = Gtk.Entry(text=get_path(self.cfg, "user_name", ""))
        user_e.connect("changed", lambda w: set_path(self.cfg, "user_name", w.get_text()))
        row(1, "Tu nombre", user_e)

        personas = self.meta.get("personas", [])
        persona_c = Gtk.ComboBoxText()
        for p in personas:
            persona_c.append_text(p)
        cur_p = get_path(self.cfg, "persona", "")
        if cur_p in personas:
            persona_c.set_active(personas.index(cur_p))
        persona_c.connect("changed", lambda w: set_path(self.cfg, "persona", w.get_active_text()))
        row(2, "Persona", persona_c)

        lang_c = Gtk.ComboBoxText()
        for opt in ("es", "en"):
            lang_c.append_text(opt)
        lang_c.set_active(0 if get_path(self.cfg, "language", "es") == "es" else 1)
        lang_c.connect("changed", lambda w: set_path(self.cfg, "language", w.get_active_text()))
        row(3, "Idioma", lang_c)

        voices = self.meta.get("voices", [])
        voice_c = Gtk.ComboBoxText()
        for v in voices:
            voice_c.append_text(v)
        cur_v = get_path(self.cfg, "voice.voice_model", "")
        if cur_v in voices:
            voice_c.set_active(voices.index(cur_v))
        voice_c.connect("changed", lambda w: set_path(self.cfg, "voice.voice_model", w.get_active_text()))
        row(4, "Voz", voice_c)

        box.pack_start(grid, False, False, 0)

        btn_box = Gtk.Box(spacing=8)
        test_btn = Gtk.Button(label="Probar voz")
        test_btn.connect("clicked", self.on_test_voice)
        btn_box.pack_start(test_btn, False, False, 0)
        save_btn = Gtk.Button(label="Guardar inicio rápido")
        save_btn.get_style_context().add_class("suggested-action")
        save_btn.connect("clicked", self.on_save)
        btn_box.pack_start(save_btn, False, False, 0)
        box.pack_start(btn_box, False, False, 10)

        box.pack_start(Gtk.Separator(), False, False, 6)
        box.pack_start(Gtk.Label(
            label="Spotify, audio, herramientas y el resto de variables "
                 "están en las otras pestañas.", xalign=0, wrap=True), False, False, 0)

        self._fill_page(self.page_setup, box)

    def on_test_voice(self, *_a):
        try:
            phrase = ("Hola, probando mi voz. ¿Se me escucha bien?"
                     if get_path(self.cfg, "language", "es") == "es"
                     else "Hi, testing my voice. Can you hear me okay?")
            r = api_post("/api/speak", {"text": phrase})
            toast(self, r.get("msg", "ok" if r.get("ok") else "error"))
        except Exception as e:
            toast(self, f"Error probando la voz: {e}")

    # ------------------------------------------------------------- config

    def _rebuild_config(self):
        widget, getters = build_config_form(self.cfg, self.meta)
        self.getters = getters
        self._fill_page(self.page_config, widget)

    def _collect(self):
        for path, getter in self.getters:
            try:
                set_path(self.cfg, path, getter())
            except Exception:
                pass

    def on_save(self, *_a):
        self._collect()
        try:
            r = api_post("/api/config", self.cfg)
            toast(self, r.get("msg", "guardado"))
        except Exception as e:
            toast(self, f"No se pudo guardar: {e}")

    def on_save_and_restart(self, *_a):
        self._collect()
        try:
            r = api_post("/api/config", self.cfg)
            if not r.get("ok", True) and "error" in r:
                toast(self, f"No se guardó: {r['error']}")
                return
            r2 = api_post("/api/service", {"name": "mira.service", "action": "restart"})
            toast(self, "Guardado y Mira reiniciada" if r2.get("ok")
                 else f"Guardado, pero el reinicio falló: {r2.get('msg')}")
        except Exception as e:
            toast(self, f"Error: {e}")

    # -------------------------------------------------------------- audio

    def _rebuild_audio(self):
        try:
            audio = api_get("/api/audio")
        except Exception as e:
            toast(self, f"No se pudo leer el audio: {e}")
            return
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin=18)

        def device_section(title, devices, default_name, configured_name, kind):
            box.pack_start(Gtk.Label(
                label=f"<b>{title}</b>", use_markup=True, xalign=0), False, False, 0)
            listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
            group_radio = None
            for dev in devices:
                row_box = Gtk.Box(spacing=10, margin=6)
                radio = Gtk.RadioButton.new_from_widget(group_radio)
                if group_radio is None:
                    group_radio = radio
                radio.set_active(dev["name"] == default_name)
                row_box.pack_start(radio, False, False, 0)
                label_text = dev["description"]
                if dev["name"] == configured_name:
                    label_text += "  (en config.json)"
                lbl = Gtk.Label(label=label_text, xalign=0)
                row_box.pack_start(lbl, True, True, 0)
                vol_lbl = Gtk.Label(label=f"{dev['volume']}%")
                row_box.pack_start(vol_lbl, False, False, 0)

                def make_handler(name=dev["name"], radio=radio):
                    def handler(_btn):
                        if not radio.get_active():
                            return
                        try:
                            r = api_post("/api/audio_select", {"kind": kind, "name": name})
                            toast(self, r.get("msg", "listo"))
                        except Exception as e:
                            toast(self, f"Error: {e}")
                    return handler
                radio.connect("toggled", make_handler())
                lbrow = Gtk.ListBoxRow()
                lbrow.add(row_box)
                listbox.add(lbrow)
            box.pack_start(listbox, False, False, 0)

        device_section("Salida de audio (altavoz)", audio["sinks"],
                       audio["default_sink"], audio["configured_sink"], "sink")

        vol_box = Gtk.Box(spacing=8)
        vol_box.pack_start(Gtk.Label(label="Volumen de voz"), False, False, 0)
        vol_adj = Gtk.Adjustment(value=get_path(self.cfg, "voice.tts_volume", 78),
                                 lower=0, upper=150, step_increment=1)
        vol_scale = Gtk.Scale(orientation=Gtk.Orientation.HORIZONTAL, adjustment=vol_adj,
                             digits=0, hexpand=True)

        def on_vol_changed(_s):
            name = audio["configured_sink"] or audio["default_sink"]
            if not name:
                return
            try:
                api_post("/api/audio_volume",
                        {"kind": "sink", "name": name, "volume": int(vol_adj.get_value())})
            except Exception:
                pass
        vol_scale.connect("value-changed", on_vol_changed)
        vol_box.pack_start(vol_scale, True, True, 0)
        box.pack_start(vol_box, False, False, 0)

        test_speaker = Gtk.Button(label="Probar altavoz")
        test_speaker.connect("clicked", self.on_test_voice)
        box.pack_start(test_speaker, False, False, 4)

        box.pack_start(Gtk.Separator(), False, False, 4)

        device_section("Entrada de audio (micrófono)", audio["sources"],
                       audio["default_source"], audio["configured_source"], "source")

        mic_box = Gtk.Box(spacing=8)
        test_mic = Gtk.Button(label="Probar micrófono (3 s)")
        mic_level = Gtk.LevelBar(min_value=0, max_value=1.0, hexpand=True)
        test_mic.connect("clicked", lambda *_: self._start_mic_test(mic_level))
        mic_box.pack_start(test_mic, False, False, 0)
        mic_box.pack_start(mic_level, True, True, 0)
        box.pack_start(mic_box, False, False, 4)

        refresh = Gtk.Button(label="Refrescar dispositivos")
        refresh.connect("clicked", lambda *_: self._rebuild_audio())
        box.pack_start(refresh, False, False, 4)

        scroller = Gtk.ScrolledWindow()
        scroller.add(box)
        self._fill_page(self.page_audio, scroller)

    def _start_mic_test(self, level_widget: Gtk.LevelBar):
        if self._mic_thread and self._mic_thread.is_alive():
            return
        self._mic_stop.clear()

        def worker():
            try:
                proc = subprocess.Popen(
                    ["parec", "--raw", "--format=s16le", "--rate=16000", "--channels=1"],
                    stdout=subprocess.PIPE)
            except Exception:
                return
            import struct
            end = time.time() + 3.0
            try:
                while time.time() < end and not self._mic_stop.is_set():
                    chunk = proc.stdout.read(3200)  # ~0.1s at 16kHz s16le mono
                    if not chunk:
                        break
                    n = len(chunk) // 2
                    samples = struct.unpack(f"<{n}h", chunk[:n * 2])
                    rms = (sum(s * s for s in samples) / max(n, 1)) ** 0.5
                    level = min(1.0, rms / 8000.0)
                    GLib.idle_add(level_widget.set_value, level)
            finally:
                proc.terminate()
                GLib.idle_add(level_widget.set_value, 0.0)
        self._mic_thread = threading.Thread(target=worker, daemon=True)
        self._mic_thread.start()

    # ------------------------------------------------------------ control

    def _rebuild_control(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=18)
        self._control_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.pack_start(Gtk.Label(label="<b>Servicios</b>", use_markup=True, xalign=0),
                      False, False, 0)
        box.pack_start(self._control_box, False, False, 0)
        self._stats_label = Gtk.Label(xalign=0, wrap=True)
        box.pack_start(Gtk.Label(label="<b>Sistema</b>", use_markup=True, xalign=0),
                      False, False, 10)
        box.pack_start(self._stats_label, False, False, 0)
        self._fill_page(self.page_control, box)
        self._tick_control()

    def _tick_control(self):
        if not hasattr(self, "_control_box"):
            return True
        try:
            status = api_get("/api/status")
        except Exception:
            return True
        for child in list(self._control_box.get_children()):
            self._control_box.remove(child)
        for svc in status["services"]:
            row = Gtk.Box(spacing=10)
            dot = "●" if svc["active"] == "active" else "○"
            row.pack_start(Gtk.Label(label=f"{dot} {svc['name']}", xalign=0,
                                    width_chars=28), False, False, 0)
            row.pack_start(Gtk.Label(label=svc["active"]), False, False, 0)
            if svc["name"] in ("mira.service", "librespot-mira.service",
                              "mira-panel.service"):
                for action in ("start", "stop", "restart"):
                    btn = Gtk.Button(label=action)
                    btn.connect("clicked", self._make_service_handler(svc["name"], action))
                    row.pack_start(btn, False, False, 0)
            self._control_box.pack_start(row, False, False, 0)
        self._control_box.show_all()
        m = status["mem"]
        gb = lambda kb: kb / 1048576
        self._stats_label.set_text(
            f"RAM: {gb(m['total'] - m['available']):.1f} / {gb(m['total']):.1f} GB   ·   "
            f"Swap: {gb(m['swap_used']):.1f} / {gb(m['swap_total']):.1f} GB   ·   "
            f"Carga: {' '.join(status['load'])}   ·   "
            f"Temps: {', '.join(f'{k}={v}°C' for k, v in status['temps'].items())}")
        return True

    def _make_service_handler(self, name, action):
        def handler(*_a):
            try:
                r = api_post("/api/service", {"name": name, "action": action})
                toast(self, r.get("msg", "listo"))
            except Exception as e:
                toast(self, f"Error: {e}")
            self._tick_control()
        return handler

    # ------------------------------------------------------------ doctor

    def _rebuild_doctor(self, checks=None):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=18)
        btn = Gtk.Button(label="Ejecutar diagnóstico")
        btn.connect("clicked", lambda *_: self._run_doctor())
        box.pack_start(btn, False, False, 0)
        self._doctor_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        scroller = Gtk.ScrolledWindow()
        scroller.add(self._doctor_list)
        box.pack_start(scroller, True, True, 0)
        self._fill_page(self.page_doctor, box)
        if checks:
            self._render_doctor(checks)

    def _run_doctor(self):
        for child in list(self._doctor_list.get_children()):
            self._doctor_list.remove(child)
        self._doctor_list.pack_start(Gtk.Spinner(active=True), False, False, 6)
        self._doctor_list.show_all()

        def worker():
            try:
                checks = api_get("/api/doctor", timeout=30)
            except Exception as e:
                checks = [{"name": "error", "level": "fail", "detail": str(e), "hint": ""}]
            GLib.idle_add(self._render_doctor, checks)
        threading.Thread(target=worker, daemon=True).start()

    def _render_doctor(self, checks):
        for child in list(self._doctor_list.get_children()):
            self._doctor_list.remove(child)
        icon = {"ok": "✅", "warn": "⚠️", "fail": "❌"}
        for c in checks:
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            top = Gtk.Box(spacing=8)
            top.pack_start(Gtk.Label(label=icon.get(c["level"], "?")), False, False, 0)
            top.pack_start(Gtk.Label(label=f"<b>{c['name']}</b>", use_markup=True,
                                    xalign=0), False, False, 0)
            top.pack_start(Gtk.Label(label=c["detail"], xalign=0, wrap=True), True, True, 0)
            row.pack_start(top, False, False, 0)
            if c.get("hint"):
                hint = Gtk.Label(label=f"↳ {c['hint']}", xalign=0, wrap=True)
                hint.get_style_context().add_class("dim-label")
                row.pack_start(hint, False, False, 0)
            self._doctor_list.pack_start(row, False, False, 4)
        self._doctor_list.show_all()

    # -------------------------------------------------------------- logs

    def _rebuild_logs(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=10)
        toolbar = Gtk.Box(spacing=8)
        self._log_combo = Gtk.ComboBoxText()
        for name in self.meta.get("logs", ["mira", "librespot"]):
            self._log_combo.append_text(name)
        self._log_combo.set_active(0)
        self._log_combo.connect("changed", lambda *_: self._reset_log())
        toolbar.pack_start(self._log_combo, False, False, 0)
        self._log_filter = Gtk.Entry(placeholder_text="filtrar (p. ej. EAR, ERROR)…")
        toolbar.pack_start(self._log_filter, True, True, 0)
        clear_btn = Gtk.Button(label="Limpiar vista")
        clear_btn.connect("clicked", lambda *_: self._log_buffer.set_text(""))
        toolbar.pack_start(clear_btn, False, False, 0)
        box.pack_start(toolbar, False, False, 0)

        self._log_buffer = Gtk.TextBuffer()
        view = Gtk.TextView(buffer=self._log_buffer, editable=False,
                           monospace=True, wrap_mode=Gtk.WrapMode.CHAR)
        scroller = Gtk.ScrolledWindow()
        scroller.add(view)
        self._log_view = view
        box.pack_start(scroller, True, True, 0)

        self._fill_page(self.page_logs, box)
        self._log_offset = -1

    def _reset_log(self):
        self._log_offset = -1
        self._log_buffer.set_text("")

    def _tick_logs(self):
        if not hasattr(self, "_log_buffer"):
            return True
        name = self._log_combo.get_active_text() or "mira"
        try:
            r = api_get(f"/api/logs?file={name}&offset={self._log_offset}")
        except Exception:
            return True
        if r.get("data"):
            filt = self._log_filter.get_text().strip()
            lines = r["data"].splitlines()
            if filt:
                lines = [ln for ln in lines if filt.lower() in ln.lower()]
            if lines:
                end_iter = self._log_buffer.get_end_iter()
                self._log_buffer.insert(end_iter, "\n".join(lines) + "\n")
                mark = self._log_buffer.create_mark(None, self._log_buffer.get_end_iter(), False)
                self._log_view.scroll_to_mark(mark, 0, False, 0, 0)
        self._log_offset = r.get("offset", self._log_offset)
        return True


class MiraSetupApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="com.mira.setup")

    def do_activate(self):
        win = self.get_active_window()
        if not win:
            win = MiraSetupWindow(self)
        win.present()


def main():
    if not ensure_panel_running():
        d = Gtk.MessageDialog(
            transient_for=None, modal=True, message_type=Gtk.MessageType.ERROR,
            buttons=Gtk.ButtonsType.OK,
            text="No se pudo conectar con el panel de Mira (puerto 8888).\n\n"
                "Prueba: systemctl --user restart mira-panel.service")
        d.run()
        d.destroy()
        return 1
    app = MiraSetupApp()
    return app.run(None)


if __name__ == "__main__":
    raise SystemExit(main())
