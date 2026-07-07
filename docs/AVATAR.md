# Mira's VRM avatar — real-time procedural animation

Mira has a 3D body: a **VRM** model rendered in the browser (three.js +
@pixiv/three-vrm, all vendored, no CDN) whose movements are **synthesized
procedurally** — there is not a single recorded animation clip.

```
┌─────────┐  UDP :8890 (JSON)  ┌──────────────────┐  SSE /events  ┌───────────────┐
│  Mira    │ ─────────────────▶ │ avatar/server.py │ ────────────▶ │ browser        │
│ (agent)  │  fire-and-forget   │ (pure stdlib)    │  HTTP :8890   │ procedural     │
└─────────┘                    └──────────────────┘  static files │ JS engine      │
                                                                  └───────────────┘
```

## Viewing the avatar

- **From any device on the LAN**: http://192.168.100.22:8890
- **On the Jetson desktop**: `~/mira/avatar/ver-avatar.sh` — uses **Firefox**
  (~23 fps; its multithreaded llvmpipe nearly doubles chromium's SwiftShader,
  ~13 fps). No snap browser sees the Tegra GPU: WebGL runs in software and
  costs CPU (competes with Mira's ASR). For continuous use, prefer a
  phone/laptop (real GPU).
- Drag a `.vrm` onto the window to try another model (that session only).
  The fixed model lives at `avatar/static/model/mira.vrm`.

### Performance presets (automatic)

Software WebGL activates `low`: 66% resolution, no antialias, **no MToon
outlines** (half the draw calls) and **light cel-shading** instead of the full
MToon shader: `MeshToonMaterial` with a soft 3-tone gradient and the same
texture. Jetson bench (66% fixed, no cap): MToon 22 fps · cel-shading 30 fps ·
unlit 30 fps → cel-shading matches flat performance with a near-MToon look.
Overrides: `?mat=toon` (original MToon) · `?mat=basic` (unlit). With a real
GPU it runs `hq` (MToon intact). `?q=low|hq`, `?fps=30` (pins the cap and
disables adaptivity). The meter shows `fps · preset · scale%` top right.

More `low` tuning (all MEASURED on the Jetson full screen):

- alpha-blend hair → **cutout** (alphaTest): no hair overdraw, no visual
  difference at 66%.
- `combineMorphs` + `stencil:false`: fewer draw calls, one buffer less.
- What did NOT work: painting the background as a scene quad with
  `alpha:false` (30→24 fps: the quad costs ~1.7 Mpx/frame in llvmpipe; the
  static CSS gradient is cheaper — the compositor caches it).
- **Global 1080p cap**: the render buffer never exceeds 1920×1080 (`fitCap`
  in app.js) on any screen/preset — on the Jetson (1440p) the real backing is
  ~1267×713 at the 66% scale; on high-DPR phones it saves battery. Measured:
  same 30 fps as 1440p → after the other optimizations the limit is NOT fill
  but vertex/skinning + compositor; the cap buys less CPU per frame (headroom
  for Mira) with no visible loss.
- For more fps on the Jetson: smaller window (`ver-avatar.sh`, 760×860) or a
  device with a GPU (hq, uncapped).

In `low`, additionally (to coexist with Mira on the Jetson CPU):

- **fps by state**: speaking/dancing 24 · listening/thinking 16 (that's when
  Mira's ASR/LLM needs the CPU most — we yield it) · idle 20 · deep idle
  (90 s without events) 12.
- **Adaptive resolution** (last resort): if the target isn't met, the scale
  steps down every 4 s to a 55% floor; with headroom it recovers back to 66%.
  The fps target changes on a ramp (no visible cadence jumps).

### Lip-sync timing (where to adjust)

RMS is computed in `mira/audio.py` while pumping PCM into paplay. PulseAudio
buffers playback, so sound comes OUT ~`avatar_mouth_delay_ms` (config.json,
voice section; default 120) after being written: paplay is launched with
`--latency-msec` of that value and the RMS emission is delayed by exactly that
much through a FIFO queue — the mouth moves when you HEAR it, not when it is
written. If the mouth runs early, raise the value; if late, lower it (restart
Mira after changing).

## Services

- `systemctl --user {status,restart} mira-avatar.service` — avatar server
  (enabled, boots with the machine; independent from mira.service: without
  Mira the avatar idles, breathing and blinking).
- Inject events by hand to test:
  `curl -d '{"t":"gesture","v":"wave"}' http://127.0.0.1:8890/emit`
  (types: status/mouth/speak/emotion/gesture/heard/said/song — see server.py).
- **Music pump** (in server.py, no Mira involved): while a `song` is active the
  server taps the PulseAudio sink monitor with `parec` and emits `musicRms`
  (~5 Hz energy), `beat` (detected onsets) and `tempo` (median BPM, folded to
  70-180). The dance phase-locks to the real song. Test without Spotify:
  emit a song event and `paplay` any rhythmic WAV to the output sink.

## What the procedural engine generates (`static/js/procedural.js`)

| Layer | What it does | Driven by |
|---|---|---|
| Base pose | arms down, soft elbows | constant (from T-pose) |
| Breathing | chest/shoulders; faster when aroused | PAD `arousal` |
| Blinking | stochastic, doubles, fast close/slow open | internal |
| Micro-noise | head/spine never 100% still (pseudo-Perlin) | internal |
| Gaze | tracks camera with saccades; "thinking" looks up-side | state |
| Lip-sync | viseme machine: ONE dominant vowel per syllable (90-200 ms, Spanish frequencies), crossfade, opening from real energy | Piper RMS (50 Hz) |
| Emotion | slow mood + fast spikes; squint on smiles; sad low gaze; spontaneous micro-expressions | `valence`/`arousal` from state.py |
| Gestures | full library in `gestures.js` (multi-track) | events + text |
| Micro-gestures | automatic fidgets per state | internal scheduler |
| Beats | arm/head emphasis on voice peaks | TTS energy |
| Groove | 6 dance moves (sway/bob/twist/side-step/arms-up/arm-swing) rotating with crossfade; intensity follows the song's real energy, accents pop on detected beats, oscillators phase-locked to real onsets and estimated BPM | music_monitor + music pump (`musicRms`/`beat`/`tempo`) |
| States | idle / listening / thinking / speaking / music / warmup | display.status |

### Gesture library (`static/js/gestures.js`)

Parametric clips with anticipation, easing, overshoot and decay — no
keyframes. **Main ones**: `wave` (greeting, palm forward, fingers spread),
`nod`, `nod2` (enthusiastic double), `shake`, `tilt` (curious), `shrug`
(palms up), `think` (hand to chin, head to hand), `excited` (fists up with
bounces), `laugh`, `bow`, `stretch`, `sigh`, `lookaround`, `love` (hands to
chest), `hug` (open "come here" arms), `sleepy`, `wink`, `kiss` (blown kiss
with a wink), `celebrate`, `point`, `yawn`, `surprise`, `facepalm`, `nono`,
`shy`.

All tuned by capture on Jul 5 (asymmetry, torso counterweight, lively
fingers: `openHand`/`closeFist`). Second pass same day with **per-gesture
micro-detail**: blinks inside nod/lookaround/bow (people blink when nodding
and on saccades), smiles in nod/tilt, courteous eyes in bow, sigh with a real
shoulder drop + sad tint on the exhale, laugh with arms bouncing along,
stretch stretches the fingers too, sleepy mini-yawn, point with a firm wrist +
emphasis nod, shy with hands truly meeting up front and a timid sway, yawn
with the hand at the mouth, nono with the elbow tucked in. Spontaneous idle
micro-expressions use only `relaxed` (fun): `happy` (joy) opens the mouth and
left Mira with her lips parted while silent.

**Micro-gestures** (independent clocks per track — head more often than
hands, hands more often than torso; they never interrupt a running gesture):
side glance, shoulder roll, deep breath, wrist roll, posture straighten, half
smile, sway, finger drumming, shy gaze, speech beat. In "listening" there is
also a continuous attention micro-nod.

- Multi-track: a head gesture and an arm gesture can coexist; `full`
  displaces everything. Displaced gestures **fade out** in 0.22 s (never cut)
  and fidgets are "soft": they don't interrupt a running gesture.
- Try/tune: `curl -d '{"t":"gesture","v":"love"}' :8890/emit` or open
  `?gest=wave` (repeats every 3.5 s).

### Capture tuning mode (no page reload)

The `freeze` event freezes the avatar in an exact pose to photograph it
(removes breathing/noise/blinking). Inject via `/emit`:

```bash
# gesture frozen at progress p (0-1) with the camera pulled back
curl -d '{"t":"freeze","cam":2.0,"gest":"wave","p":0.55}' :8890/emit
# raw pose: [x,y,z] deltas in radians over the base pose, per bone
curl -d '{"t":"freeze","pose":{"rightLowerArm":[0,2.15,1.2]}}' :8890/emit
# sustained emotion or viseme
curl -d '{"t":"freeze","emo":"0.8,0.7"}' :8890/emit
curl -d '{"t":"freeze","vis":"aa,0.9","cam":1.1}' :8890/emit
# back to life
curl -d '{"t":"freeze","off":1,"cam":1.55}' :8890/emit
```

Axis conventions learned by capture live in the header of `gestures.js` —
read them before touching poses. Highlights: elbow flexion on `y` alone
buries the hand in the chest (height comes from `z`); **torso and head use
OPPOSITE signs** (`spine/chest x+` arches BACK while `head/neck x+` bows
DOWN — a bow written all-positive tips Mira backwards chin-up); the
normalized hip position carries the model's HEIGHT (only animate it relative
to `hipsRest`).

- The TEXT Mira speaks suggests gestures on its own (`gestureFromText`):
  laughter → laugh, "te quiero/cariño" → love, "no sé" → shrug, question →
  tilt, "¡…!" → excited…

Tunable parameters in `CONFIG` at the top of `procedural.js` (amplitudes,
rhythms, dance BPM, mouth speed…). The engine writes the pose from scratch
every frame onto three-vrm's **normalized** bones (no drift).

**Follow-through**: hands, forearms, arms and head don't jump to their target
— they chase it with per-bone lag (`LAG_SPEED`, hands slowest). That gives
physical inertia to every gesture without touching them one by one and sands
away residual discontinuities. Also: a blink at the start of large head turns
(like real people), and micro-noise on arms and wrists too (never 100%
still). In capture mode (`freeze`) follow-through is disabled so poses come
out exact.

## Hooks in Mira (minimal, via `mira/avatar_client.py`, zero-cost UDP)

- `display.py` — status/heard/said/song were already centralized there; they
  fan out to the avatar. `wake_animation` sends the greeting gesture.
- `audio.py` — `_say_paplay` pumps Piper PCM to paplay in 40 ms chunks and
  emits each chunk's RMS (`mouth`) + `speak start/end`.
- `agent.py` — `cognitive_tick` emits `emotion` (valence/arousal);
  `music_monitor` emits `song` when tracks start/stop.

If the avatar server isn't running, the UDP datagrams vanish on the loopback
with no error: **Mira does not depend on the avatar for anything.**

## Known issues

- Snap chromium/Firefox on the Jetson: no hardware WebGL (Tegra drivers
  invisible to the snap). `ver-avatar.sh` uses software rendering and is fine;
  from Phoebe's phone/laptop it runs with a full GPU.
- The current model lacks a `surprised` blendshape (standard VRM0): that
  expression simply doesn't apply; the rest (joy/fun/angry/sorrow) do.
