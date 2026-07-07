# Mira Setup — native desktop configuration app

A GTK3 desktop app to set up and configure Mira without touching
`config.json` by hand or knowing curl commands: personas, language, LLM
settings, memory, vision, voice/wake tuning, tools, Spotify, **audio
input/output devices**, service control, diagnostics and live logs — one
window, one place.

## Launching it

- From the GNOME app grid (Activities): **Mira Setup**.
- From a terminal: `~/mira/desktop/mira-setup.sh`.

It requires GTK3 + PyGObject, which the GNOME desktop already ships system
-wide; the project venv was created with `--system-site-packages` so it can
see them too — nothing extra to install.

## Architecture: a thin client, not a second brain

The app does **not** duplicate any business logic. It's a native GTK client
over the exact same local HTTP API the web panel (`panel/server.py`,
<http://127.0.0.1:8888>) already exposes: doctor checks, service start/stop/
restart, config read/write, TTS test and the audio endpoints all live in the
panel, which stays the single source of truth reachable from a browser too.
If the panel isn't running, the app starts it
(`systemctl --user start mira-panel.service`) before giving up.

New panel endpoints added to support this app (in `panel/server.py`):

- `GET /api/audio` — Pulse sinks/sources with friendly descriptions, current
  Pulse defaults and what's configured in `config.json`
  (`voice.output_sink` / `perception.input_source`).
- `POST /api/audio_select` — sets a device as the **Pulse default** AND
  writes it into `config.json`, so both take effect together (`{"kind":
  "sink"|"source", "name": "..."}`).
- `POST /api/audio_volume` — sets a device's Pulse volume; for sinks also
  updates `voice.tts_volume` (`{"kind", "name", "volume"}`).

## Pages

| Page | What it does |
|---|---|
| **Inicio rápido** | The handful of settings that matter most: agent name, your name, persona, language, voice, with a "Probar voz" button. |
| **Configuración** | The full `config.json` schema as collapsible sections (Identidad, LLM, Bucle cognitivo, Memoria, Visión/cámara, Voz y escucha, TTS, Avatar/interfaz, Herramientas, Música y Spotify, Seguridad) — every leaf value with the right widget (switch, spinner, combo, password field, multi-line list). `safety.allowlist_tools` gets a checkbox list of known tools + a free-text field for anything else. Audio in/out are deliberately **not** here — see Audio. |
| **Audio** | Lists real Pulse sinks (speakers) and sources (microphones) with human names ("USB PnP Audio Device Analog Stereo", not the raw ALSA id). Picking one sets it as the Pulse default **and** writes it into config.json immediately (no restart needed for Pulse; Mira picks it up on its next restart). Volume slider for the speaker, "Probar altavoz" (real TTS through the panel), "Probar micrófono" (3 s live level meter reading raw PCM via `parec`). |
| **Servicios** | Start/stop/restart for `mira.service`, `librespot-mira.service`, `mira-panel.service`; read-only status for `ollama.service` (system-level). Live RAM/swap/load/temperature. |
| **Diagnóstico** | Runs the same doctor checks as the web panel (Ollama + GPU + models, USB audio, YOLO engine, Piper+voice, venv, Spotify token, swap, DNS, numpy) with pass/warn/fail icons and fix hints. |
| **Logs** | Live tail of `mira.log`/`librespot.log` with a text filter, same incremental-offset polling as the web panel. |

Header bar: **Guardar** (writes the in-memory config to disk via the panel),
**Guardar y reiniciar Mira** (save + restart `mira.service` in one click), and
a refresh icon to reload everything from the panel.

## Design notes / gotchas

- **Gtk.Stack has no reorder API.** Pages are permanent containers added to
  the stack once, in order, at startup; "reloading" a page clears and
  refills that container's children in place — never removes/re-adds it to
  the stack (that would scramble the sidebar order on every refresh).
- **`Gdk` must not be imported explicitly.** Importing `gi.repository.Gdk`
  without a version pin (which nothing in this app needs directly — `Gtk`
  already carries its own matching `Gdk` dependency) raced against GTK3's
  own version requirement in some session contexts and crashed at import
  with `Requiring namespace 'Gdk' version '3.0', but '4.0' is already
  loaded`. Fix: don't import `Gdk` at all.
- **`self.show_all()` is mandatory.** `Gtk.ApplicationWindow.present()`
  alone does not recursively show a freshly built widget tree — without an
  explicit `show_all()` after constructing the header bar/stack/sidebar, the
  window opens as a blank black rectangle.
- Config edits live-update an in-memory dict as you type/toggle (mirroring
  the web panel's approach); **Guardar** POSTs the whole thing, so switching
  pages before saving never loses changes made on another page.
