# Mira Mobile — build guide (app lives on your PC, backend lives here)

The phone app is developed **on your PC with Android Studio**, in its own
repository. The Jetson side (everything the app talks to) is already
implemented in this repo:

- **Chat**: WebSocket bridge inside the agent — `mira/integrations/mobile_bridge.py`,
  port **8891**, runs whenever `mira.service` is up.
- **Everything else** (personas, settings, service control): the panel's HTTP
  API on port **8888** (`panel/server.py`), which runs 24/7 independently of Mira.

Reachability: **Tailscale** on the Jetson and the phone (same account). The
app dials the Jetson's Tailscale IP; nothing is exposed to the internet.
On the home Wi-Fi the LAN IP (`192.168.100.22`) works too.

Pairing: panel → **Apps → Mira Mobile → Generate pairing code**. That mints
`integrations.mobile.token`, shown once. The app stores host + token and uses
the token for BOTH the WebSocket handshake and the panel's REST API
(`Authorization: Bearer <token>`; required from Tailscale, waived on LAN).

---

## Protocol reference (implemented, tested on the Jetson)

### WebSocket — chat (`ws://<host>:8891/ws`)

All messages are JSON text frames. Heartbeat ping/pong is handled by aiohttp
(30 s); the app may also send `{"type":"ping"}` → `{"type":"pong"}`.

| direction | message | notes |
|---|---|---|
| app → Mira | `{"type":"auth","token":"..."}` | MUST be the first frame. Wrong/missing → `{"type":"error","msg":"bad token"}` then close **4001**. 10 s timeout. |
| Mira → app | `{"type":"ready","name":"Mira","persona":"companera","language":"en"}` | auth accepted |
| app → Mira | `{"type":"chat","text":"..."}` | max 2000 chars |
| Mira → app | `{"type":"typing"}` | turn accepted; reply may take 5–60 s (local LLM; much longer if she's mid-vision-swap) |
| Mira → app | `{"type":"reply","text":"..."}` | |
| app → Mira | `{"type":"status"}` | |
| Mira → app | `{"type":"status","persona":...,"language":...,"mood":"calm and in a good mood","drives":{"curiosity":0.7,"boredom":0.2,"social":0.5,"energy":0.9}}` | |
| Mira → app | `{"type":"error","msg":"..."}` | bad json / empty text / unknown type |

The socket **drops whenever Mira restarts** (persona switch, settings apply,
manual restart) and whenever she's stopped. Reconnect with backoff (2 s → 30 s,
keep trying ~3 min) and show a friendly banner; a failed dial when she's off
is normal, not an error state.

Chat goes through `agent.converse_remote()` — the same Mira as voice and
Discord: same persona, same memory (she remembers phone chats when you later
talk out loud), and she can run real commands from chat (music, calendar,
"what do you see", web search).

### REST — panel (`http://<host>:8888`)

Send `Authorization: Bearer <token>` on every request (harmless on LAN,
required over Tailscale for POSTs). All responses are JSON.

| endpoint | use in the app |
|---|---|
| `GET /api/personas` | `{"personas":[{"key","name","desc","trust","version","active"}],"active":"companera"}` — includes `.mira`-installed packs (they carry `trust`/`version`). |
| `POST /api/persona` `{"key":"bmo"}` | Switches persona, writes config, and **restarts Mira only if she was running**. Replies `{"ok","restarted","msg"}`. |
| `GET /api/status` | services (is Mira running?), RAM, disk, temperatures, load — for a small "health" header/screen. |
| `POST /api/service` `{"name":"mira.service","action":"start"|"stop"|"restart"}` | on/off switch for Mira. |
| `GET /api/config` | Full config **with secrets masked as `"***"`**. |
| `POST /api/config` `<full config object>` | Whole-document save. **Always GET-modify-POST**; `"***"` values are restored server-side so round-tripping the redacted GET is safe. |
| `POST /api/audio_volume` `{"kind":"sink","name":"<sink>","volume":0-150}` | voice volume slider (`sink name` from `GET /api/audio`.`configured_sink`). |
| `GET /api/logs?file=mira&offset=-1` | tail of her log (nice-to-have debug screen). |
| `POST /api/speak` `{"text":"..."}` | make her say something out loud at home (fun button). |

Config fields the app's Settings screen may edit (keep it to this allowlist,
it's NOT a JSON editor): `language` (`"es"`/`"en"`), `user_name`,
`loop.initiative_minutes`, `music.comment_probability`. Changes need a Mira
restart to apply (offer it right after saving).

---

## The app (spec for the code agent on the PC)

Copy the prompt below into your coding agent (Claude Code) in an empty
folder on the PC. Prereqs on the PC: Node LTS, JDK 17, Android Studio with
an emulator or a USB-debugging phone. Expo dev-loop:
`npx expo start` + Expo Go on the phone (same network), or
`npx expo run:android` for a real local build; final APK via
`eas build -p android` or `cd android && ./gradlew assembleRelease`.

```text
Build a React Native (Expo, TypeScript) Android app called "Mira" — a companion
app for a local AI agent that lives on a Jetson board at my home. The Jetson
side is DONE; this app is a client. Do not invent server behavior: the exact
protocol is specified below and must be followed to the letter.

## Who uses it
One person (Spanish speaker). ALL UI text in Spanish. It must feel like a
polished consumer chat app, not a developer tool: no raw JSON, no jargon,
friendly empty/error states, dark theme by default. Mira herself has a warm,
companion-like personality — the visual language should be warm and personal
(rounded bubbles, an accent color, her name and mood visible), not corporate.

## Connectivity model
The phone reaches the Jetson via its IP (Tailscale VPN or home LAN — to the
app it's just an IP/hostname). Two backends on that host:
- Chat: WebSocket ws://<host>:8891/ws (only alive while the agent runs)
- Control: REST http://<host>:8888/api/* (always alive)
Auth: one shared bearer token, entered once at pairing. WS: first frame must
be {"type":"auth","token":"..."}; wrong token → server sends
{"type":"error","msg":"bad token"} and closes with code 4001. REST: send
"Authorization: Bearer <token>" on every request.
Persist host+token with expo-secure-store.

## WebSocket protocol (JSON text frames)
send {"type":"auth","token"} first → receive {"type":"ready","name","persona","language"}
send {"type":"chat","text"} (≤2000 chars) → receive {"type":"typing"} then {"type":"reply","text"}
send {"type":"status"} → receive {"type":"status","persona","language","mood","drives":{curiosity,boredom,social,energy}}
send {"type":"ping"} → {"type":"pong"}
Replies can take 5–60 seconds (local LLM on a small board): keep the typing
indicator alive, never time out a turn before 120 s. The socket drops on every
agent restart: auto-reconnect with backoff (2s doubling to 30s, retry ~3min),
re-auth on every reconnect, show a subtle "reconectando…" banner. If the dial
fails outright, the agent is likely OFF: show a card offering to turn her on
(POST /api/service {"name":"mira.service","action":"start"}) and keep retrying —
startup takes ~60–90 s.

## REST endpoints used
GET  /api/personas → {"personas":[{key,name,desc,trust,version,active}],"active"}
POST /api/persona {"key"} → {"ok","restarted","msg"}   (switches personality; restarts the agent if it was running)
GET  /api/status → {services:[{name,active,...}],mem:{...kB},temps:{...},...}   ("mira.service" active === "active" means she's awake)
POST /api/service {"name":"mira.service","action":"start"|"stop"|"restart"}
GET  /api/config → full config, secrets masked as "***"
POST /api/config <full object> → save (server restores "***" secrets; ALWAYS
     GET, mutate only the intended keys, POST the whole object back)
GET  /api/audio → {sinks:[...],configured_sink,...}
POST /api/audio_volume {"kind":"sink","name":<configured_sink>,"volume":0-150}
POST /api/speak {"text"} → she says it out loud at home
Config keys the Settings screen edits (nothing else): language ("es"|"en"),
user_name, loop.initiative_minutes (number), music.comment_probability (0-1).
After saving config or before it matters, offer "Reiniciar a Mira" to apply.

## Screens (bottom tabs: Chat · Personalidades · Ajustes; pairing outside tabs)
1. Emparejar (first run, or from Ajustes → "volver a emparejar"):
   fields for address and pairing code, a "Probar conexión" button that does
   the WS auth handshake and reports success/failure kindly, then saves and
   enters the app. Explain in one friendly sentence where the code comes from
   (panel de Mira → Apps → Mira Mobile).
2. Chat (home): message bubbles (hers left, mine right), persistent local
   history (AsyncStorage, last ~200 messages), input bar, typing indicator
   ("Mira está escribiendo…"), a header with her name, a colored dot for
   connection state and her current mood (from a status request on connect).
   Messages sent while disconnected are rejected with a gentle hint, not queued.
3. Personalidades: cards from GET /api/personas (name, desc, "activa" badge,
   trust badge "oficial" when trust==="official"). Tapping another one asks
   "¿Cambiar a X? Mira se reiniciará y tardará un minutito" → POST /api/persona
   → success state → back to Chat, which shows the reconnect banner until she's
   back. Pull-to-refresh.
4. Ajustes: grouped list —
   · Mira: awake/asleep switch (service start/stop) with her status from
     /api/status (RAM & temperature shown small), "Reiniciar" row;
   · Conversación: idioma (es/en segmented), mi nombre (text), iniciativa
     (minutes slider 5–60), comentarios de música (slider 0–100%);
   · Voz: volumen slider (audio_volume), "Decir algo en casa" fun row → dialog → /api/speak;
   · Conexión: current host, "volver a emparejar".
   Config edits follow GET-modify-POST and then offer restart once.

## Code expectations
Expo SDK ≥ 51, TypeScript strict, expo-router with tabs, a single
lib/api.ts (REST client with bearer header + error normalization) and
lib/ws.ts (WebSocket manager: auth handshake, reconnect/backoff, typed events,
subscription API) — keep networking OUT of components. Zustand or React
context for connection/session state. No backend mocks: point it at the real
host. Include a README (Spanish) with: prereqs, npx expo start + Expo Go
usage, how to build an installable APK, and a troubleshooting section
(Tailscale off, Mira apagada, token regenerated → re-pair).
```

---

## Testing from the PC

1. On the home Wi-Fi first: host `192.168.100.22`. Generate the pairing code
   in the panel (`http://192.168.100.22:8888` → Apps → Mira Mobile).
2. Start Mira (`Ajustes` switch in the app, or the panel) — port 8891 only
   listens while she runs.
3. A quick protocol sanity check without the app, from any machine with the
   repo: `venv/bin/python scripts/test_mobile_bridge.py <host>` (reads the
   token from `config.json`, exercises bad auth, status and one chat turn).
4. Then over Tailscale: swap the host for the Jetson's `100.x.y.z` IP —
   POSTs now genuinely require the Bearer token (LAN waives it).

## Out of scope for v1 (deliberate)

- Push notifications / Mira texting first (needs a push relay; Discord DMs
  already cover it via `discord_send`).
- Installing `.mira` persona packages from the phone (they're installed with
  `mira-cli install`; the app just lists whatever is in `personas/`).
- Voice notes / audio chat.
