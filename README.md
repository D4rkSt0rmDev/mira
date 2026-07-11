# Mira 🌟 — Local embodied autonomous agent (Jetson Orin Nano Super)

to do 
camera view debug

> *Mira*, like the variable star of the same name, changes brightness over
> time: her **personality emerges and drifts** with experience. Runs 100%
> local on an NVIDIA Jetson Orin Nano 8GB "Super" (JetPack 6.2 / L4T r36.4).

Implementation of the hybrid neuro-symbolic agent blueprint, built on the
conceptual base of **be-more-agent** (the reactive Pi assistant) and expanded
into an **autonomous** agent with hierarchical planning, homeostatic drives
and persistent memory.

## Architecture (hybrid neuro-symbolic)

```
        MAIN LOOP (asyncio) · SENSE → THINK → ACT → LEARN
 PERCEPTION                 COGNITION                      ACTION
 CSI/USB camera   ─frame→   homeostatic state     ─plan→   tool calling
 (YOLO/TensorRT)            + HTN planner                   web / run_py
 microphone       ─audio→   + 1B LLM (llama3.2)             memory / voice
 (faster-whisper)           ↕ retrieve/store                (Piper TTS)
                       long-term memory (RAG) + beliefs + personality
```

- **Symbolic layer** — `planner.py`: HTN (operators + methods +
  decomposition), with a **neuro-symbolic fallback** (the LLM proposes a
  decomposition validated against the operator catalog).
- **Neural layer** — `llm.py` (llama3.2 Q4 via Ollama, tool-calling,
  nomic-embed-text embeddings) + `vision.py` (YOLO11n TensorRT) + `audio.py`
  (ASR/TTS).
- **State layer** — `state.py` (drives, PAD affect, affinity, drifting
  traits) + `memory.py` (episodic SQLite + semantic vector store + belief
  store + *Generative Agents*-style consolidation).

## Components (`mira/`)

| File | Role |
|---|---|
| `state.py` | Homeostatic personality matrix and dynamic prompt (§5) |
| `memory.py` | Episodic/semantic memory (RAG), belief store, "sleep" (§3) |
| `llm.py` | Ollama client: chat, tool-calling, embeddings, summaries (§2) |
| `planner.py` | HTN planner + validated LLM fallback (§2.2) |
| `tools.py` | Tools/actuation with allowlist, rate-limit and sandbox (§4.3) |
| `vision.py` | CSI/USB camera + YOLO TensorRT with graceful degradation (§4.1) |
| `audio.py` | Piper TTS + faster-whisper ASR + wake word (§4.2) |
| `perception.py` | Perception worker + novelty events (§4) |
| `model_manager.py` | Model load/unload against IOVA fragmentation (§1.4, §6.2) |
| `agent.py` | Async SENSE→THINK→ACT→LEARN loop (§4.4) |
| `pkg/` | `.mira` personality package format + `~/.mira` runtime home (docs/PACKAGE_FORMAT.md) |
| `integrations/` | Google Calendar/Gmail, Notion, Discord bridge (docs/INTEGRATIONS.md) |
| `avatar/` + `panel/` | VRM avatar (port 8890) and web control panel (port 8888) |

App integrations (calendar, email, notes, chatting with Mira from Discord)
connect from the panel's **Apps** tab — guided wizards, no manual token
juggling. See `docs/INTEGRATIONS.md`.

Docs live in `docs/`: `AVATAR.md`, `PANEL.md`, `PERSONAS.md`,
`INTEGRATIONS.md`, `PACKAGE_FORMAT.md`, `OPTIMIZATION_LOG.md`,
`SPOTIFY_SETUP.md`, `SPOTIFY_AUTH.md`, `mira-format-spec.md`.

## Install

```bash
cd ~/mira
./setup.sh core     # Phase A: venv + cognitive core (required)
./setup.sh voice    # Phase B: Piper TTS
./setup.sh vision   # Phase C: torch (Jetson) + ultralytics + TensorRT engine
```

Provided by the system already: Ollama (systemd service), the
`llama3.2` + `nomic-embed-text` + `moondream` models, OpenCV+CUDA, TensorRT 10.3.

The scene-description VLM uses a patched template (the stock one truncates
the start of every reply):

```bash
ollama create moondream-fixed -f scripts/moondream-fixed.Modelfile
```

## Run

```bash
./run.sh              # indefinite autonomous loop
./run.sh --ticks 5    # 5 ticks (handy for testing)
```

Mira wakes up, greets according to her mood, and on every *tick*: senses the
environment, lets her drives pick a goal, decomposes it with the HTN, executes
tools, verbalizes an inner monologue (visible personality), and consolidates
memory when her energy drops. The "self" persists in `data/self.json` and
memories in `data/mira.sqlite` → **continuity across restarts**.

The loop cadence is **adaptive**: ~10 s while someone is around, stretching up
to 60 s when she is alone and nothing changes (homeostasis integrates real
elapsed time, so her inner life advances at the same wall-clock rate — only
the CPU/LLM work is saved). Camera detection and Spotify polling stretch the
same way.

## Conversational mode (wake word + USB microphone)

With `perception.conversational: true`, Mira listens through the **USB PnP
Audio Device**: detects the wake phrase, records until silence, transcribes
with **faster-whisper** (ES) and answers through Piper, updating affinity and
dialogue memory. While speaking she ignores her own voice (`Voice.speaking`).
Without a wake word model it falls back to voice-energy VAD.

**One-shot commands (minimal latency):** the wake clip is recorded adaptively
(until you stop talking, max 3.5 s) and transcribed whole; if it already
contains the command —"Hey Mira, pause the music", "Mira, volume up"— it runs
immediately, skipping the extra "Yes? Tell me" turn (+ re-record +
re-transcribe, ~5-7 s saved). If you only say "Hey Mira", she answers with a
short *ding* (~0.25 s) and listens. Music *ducking* runs in parallel so it
never blocks the turn.

**Two-level vision:** "what do you see?" uses YOLO (instant, honest);
"describe the scene" uses the **moondream** VLM on demand with model swapping
(core→VLM→core, blueprint §6.2) — it takes a few seconds and Mira says so.

> Audio input goes through PulseAudio (`input_device: "pulse"`) and output to
> the USB sink (`voice.output_sink`), because Pulse/PipeWire own the ALSA
> cards.

## Personality

Mira's character is **swappable** (see `docs/PERSONAS.md`): the active persona
defines prompts, canned phrases, curiosity topics and base traits, while
identity (memory, bonds, homeostatic state) is preserved. When someone is
present she enters **companion mode** (drops autonomous activity and attends
to you); alone, she learns and reflects.

## Choosing the voice

19 Spanish voices (ES and MX) extracted in `voices/es/`. Interactive menu:

```bash
./voice.sh
#  7   -> play voice #7 through the USB speaker
#  e7  -> pick voice #7 (saved to config.json)
```

Then: `systemctl --user restart mira.service`.

## Music with Spotify (by voice)

Say *"Hey Mira… pon música de Bad Bunny"* / *"reproduce jazz"* / *"para la
música"* / *"siguiente canción"*. Mira searches Spotify and controls playback.

One-time setup:
1. Create an app at https://developer.spotify.com/dashboard and add the
   Redirect URI `http://127.0.0.1:8080/callback`.
2. Put `client_id` and `client_secret` in `config.json` → `music.spotify`.
3. Authorize: `python scripts/spotify_login.py` (paste the redirect URL) —
   see `docs/SPOTIFY_AUTH.md`.
4. You need **Spotify Premium** and an active device (your phone/PC with
   Spotify open, or this machine with *librespot* as a Connect speaker named
   "Mira").

## VRM avatar and web panel

- **Avatar**: procedural real-time VRM body at <http://192.168.100.22:8890>
  (`mira-avatar.service`) — breathing, blinking, gaze, viseme lip-sync,
  emotions, 26 gestures, dancing. Guide: `docs/AVATAR.md`.
- **Panel**: control/doctor/logs/config at <http://192.168.100.22:8888>
  (`mira-panel.service`). Guide: `docs/PANEL.md`.
- **Desktop app**: native GTK3 setup/config app on the Jetson desktop
  ("Mira Setup" in the GNOME app grid, or `desktop/mira-setup.sh`) — every
  `config.json` field with proper widgets, plus audio input/output device
  picking (Pulse sinks/sources with friendly names, volume, mic test). A
  thin client over the same panel API. Guide: `docs/DESKTOP_APP.md`.

## Autostart on boot (user systemd)

```bash
systemctl --user status  mira.service     # status
systemctl --user restart mira.service     # restart
systemctl --user stop    mira.service     # stop
tail -f ~/mira/logs/mira.log              # watch Mira "think" live
```

Installed as a **user** service (`~/.config/systemd/user/mira.service`) to
reach the session's audio/mic, with **linger** enabled
(`loginctl enable-linger`) so it starts at boot without a login. Ollama runs
as a separate system service; `run.sh` waits for it.

## System tuning applied (§1.2)

- `nvpmodel -m 2` (MAXN_SUPER, 67 TOPS) + `jetson_clocks` (pinned clocks).
- 8 GB swapfile + `vm.swappiness=10` (safety net for VRAM spikes).
- Ollama with managed `keep_alive`; light embeddings; Q4 core model.

## Engineering honesty (§7)

Mira builds **emergent personality, persistent memory and memory/state-level
learning** — behaviourally, a "character" that evolves. It does not build
phenomenal consciousness: the "consciousness simulation" is functional and
behavioural.

Project conceptually derived from *be-more-agent* (MIT). Voice assets/original
ideas belong to their respective authors.
