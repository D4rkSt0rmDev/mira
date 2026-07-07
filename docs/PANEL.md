# Mira web control panel

Browser panel to control, diagnose and configure Mira. Pure Python stdlib
(no dependencies, no venv) running as a user service independent from
`mira.service`, so it stays alive even when Mira is stopped or crashed.

## Access

- From the Jetson: <http://127.0.0.1:8888>
- From the laptop or phone (same WiFi): <http://192.168.100.22:8888>

No password: anyone on the home WiFi can get in. Do not expose it to the
internet (don't forward the port on the router).

## Tabs

| Tab | What it does |
|---|---|
| **Control** | Status of `mira`, `librespot-mira`, the panel and Ollama, with start/stop/restart buttons (Ollama is a system service: read-only). Live RAM, swap, disk, temperature and load (5 s refresh). Voice test: type a text and it speaks through the USB speaker with the configured voice. |
| **Diagnostics** | The installation "doctor": Ollama responding + installed models + GPU (looks for `CUDA0/Orin` in the journal), USB sink/mic present in Pulse, YOLO engine, Piper + voice, venv, Spotify token, swap ≥ 8 GB, free RAM, DNS (`open.spotify.com`) and numpy 1.26.x in the venv. Every failure comes with a fix hint. Covers all the historical gotchas (Ollama on CPU, non-persistent swap, router DNS). |
| **Logs** | Live `mira.log` and `librespot.log` (tail every 2 s), with text filter (e.g. `EAR`, `ERROR`, `spotify`) and colors (errors in red, `[EAR/dbg]` in blue). |
| **Settings** | Form with the frequent settings (persona, models, voice, volumes, wake threshold, `wake_debug`, music…) synced with the full `config.json` editor. Saving validates the JSON and leaves a backup in `config.json.bak`. "Save and restart Mira" button applies everything at once. |

## Service

```bash
systemctl --user {status,restart,stop} mira-panel.service   # enabled: starts at boot
journalctl --user -u mira-panel.service -n 50               # panel errors
```

## Files

- `panel/server.py` — HTTP server (stdlib, port 8888) with the API:
  `GET /api/{status,doctor,logs,meta,config}`, `POST /api/{service,config,speak}`.
- `panel/index.html` — the UI (a single page, no frameworks).
- `~/.config/systemd/user/mira-panel.service` — the unit.

## Security

- `POST /api/service` only accepts `start|stop|restart` on `mira.service`,
  `librespot-mira.service` and `mira-panel.service` (allowlist in `USER_SERVICES`).
- Nothing uses sudo; Ollama (system service) is display-only.
- `POST /api/config` validates the JSON and writes atomically (tmp + rename).
