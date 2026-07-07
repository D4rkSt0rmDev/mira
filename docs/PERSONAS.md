# Mira personas

Since 2026-07-03 Mira's character is swappable. The **identity** (name, memory,
bonds, homeostatic state) is a single one; the **persona** defines how she
expresses herself: prompts, canned phrases, curiosity topics and base traits.

## Switching persona

In `config.json`:

```json
"persona": "companera"
```

then restart Mira (`systemctl --user restart mira.service`). Available personas
live in the `personas/` folder:

| key         | character |
|-------------|-----------|
| `companera` | Close, slightly romantic companion: warm, attentive, pet names, misses you. **Active.** |
| `bmo`       | The original BMO-style: sweet, playful, childlike. |

Optional: `"user_name": "YourName"` in `config.json` lets the persona know your
name and use it when it sounds natural (empty = generic). In the canned phrases
of the JSONs, `{user}` is replaced with that name (without a name those phrases
are dropped).

## Reunions

Mira records when the last real conversation happened (`last_talk_ts` in
`data/self.json`). If you talk to her after more than `loop.reunion_hours`
hours (default 4, config.json), she greets you with a `reunion_greetings`
phrase ("I missed you...") and the LLM prompt receives a note that you hadn't
talked for hours, so the affection also shows in generated replies.

## Creating a new persona

Copy `personas/companera.json` to `personas/<key>.json`, edit it, and set the
key in `config.json`. Any missing field falls back to the defaults (BMO,
defined in `mira/persona.py`). Fields:

- `chat_static` — conversation-turn prompt. **Must stay fixed**: it is the
  prefix Ollama caches (KV) to reply in ~1 s. Short sentences and clear rules
  work best with the 1b model.
- `character_block` — the "You are {name}..." block of the autonomous dynamic
  prompt (`{name}` is replaced with `agent_name`). `closing_line` closes it.
- `wake_greetings`, `wake_acks`, `greetings`, `howareyou`, `thanks_replies`,
  `bye_replies`, `whoami`, `thinking_fillers`, `music_acks` — canned phrases
  (instant replies with no LLM).
- `curiosity_seeds` — topics she explores on her own.
- `traits` — base traits (`playfulness`, `openness`, `warmth`, `caution`, 0-1).

## Language (es/en)

`"language": "es"` in `config.json` (top level) switches Mira's language:

- **ASR** transcribes in that language (faster-whisper `language=`).
- **Persona**: with `en`, `personas/<key>.en.json` overlays the base JSON —
  any field it defines (prompts, canned phrases, seeds) replaces the Spanish
  one; missing fields keep the base. `companera` ships a full English overlay.
- **Fixed runtime lines** (song-end comments, monologue instruction, the
  user-name prompt line) switch with it.
- **TTS voice**: optional `voice.voice_model_en` picks an English Piper voice;
  without it the Spanish voice reads the English text (works, accented).
- Wake phrases stay as configured (`hey mira` works in both languages).

Change it from the panel (Settings → "Idioma") or config.json, then restart
Mira.

## What happens when you switch

When starting with a persona different from the one saved in `data/self.json`,
the **traits re-anchor** to the new persona's (and keep drifting with
experience afterwards). Episodic memory, bonds (affinity) and the age of the
"self" are preserved: Mira is still herself, with a different character.
