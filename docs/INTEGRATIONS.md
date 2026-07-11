# App integrations — Google Calendar, Gmail, Notion, Discord (+ easy Spotify)

Mira can act on your apps: read and fill your calendar, check your unread
mail, write notes and to-dos in Notion, and chat with you over Discord from
anywhere. All of it goes through the same agent — same persona, same memory,
same state — so she remembers a Discord chat when you talk to her by voice
later, and vice versa.

## Connecting apps: the Apps tab (recommended)

Open the panel (`http://<jetson>:8888`) → **Apps**. Each app is a card with
a status light, step-by-step instructions with direct links, and a form.
You never edit `config.json` by hand; the panel validates tokens, runs the
OAuth flows, and writes everything where Mira expects it:

| app | you provide | tokens end up in |
|---|---|---|
| Spotify | Client ID + secret of your Spotify app | `data/.spotify_cache` (spotipy format) |
| Google | Client ID + secret of a **Desktop app** OAuth client | `data/.google_token.json` |
| Notion | integration secret (+ notes page link) | `config.json` → `integrations.notion` |
| Discord | bot token (+ your user id, optional) | `config.json` → `integrations.discord` |

After connecting anything, hit **Restart Mira** (button in the same tab).

### The OAuth popup, from another machine

Spotify and Google only allow loopback (`http://127.0.0.1:8888/...`) redirect
URIs, so the automatic catch only works when the browser runs **on the
Jetson** (e.g. from the desktop). From a laptop/phone, the popup will end on a
"can't reach this page" tab after you authorize — that's expected: copy that
tab's address and paste it into the wizard's "Finish" box. One paste, done.
(Or tunnel first: `ssh -L 8888:127.0.0.1:8888 <jetson>` and browse
`http://127.0.0.1:8888` — then it's fully automatic.)

### CLI fallback

Google can also be linked from a terminal: `venv/bin/python
scripts/google_auth.py` (add `--no-gmail` for calendar only). Spotify keeps
`scripts/spotify_login.py` working, but the Apps tab is easier.

## What you can say

Intents are recognized in **both Spanish and English** regardless of the
active language (same policy as music/volume). Examples:

**Calendar** (Google account, `calendar.events` scope)
- "¿Qué tengo hoy?" · "What's on my calendar this week?" · "Am I free tomorrow?"
- "Recuérdame llamar al médico mañana a las 10" · "Remind me to water the
  plants on Friday at 7am" · "Agéndame dentista el viernes a las 3"
- Bare hours 1–7 are assumed to be afternoon ("a las 5" → 17:00); events
  default to 60 minutes.

**Email** (read-only)
- "¿Tengo correos nuevos?" · "Check my email" — unread count + latest
  senders/subjects from the Primary category. Mira never sends mail.

**Notion**
- "Apunta que las fresas estaban ricas" · "Write down that I need new
  headphones" — appends to your configured notes page.
- "Añade pan a la lista" · "Add milk to my to-do list" — as a checkbox.
- "Busca mis apuntes de física en Notion" — search across shared pages.
- Remember: the target page needs your integration under **⋯ → Connections**.

**Web search** (improved)
- "Busca cuánto mide la torre Eiffel" · "Look up the latest JetPack version" —
  explicit search in conversation; Mira answers grounded on the top 3 snippets.
- Autonomous/HTN search also benefits: multiple combined sources, news
  backend for time-sensitive queries (hoy/latest/news/precio/weather...),
  language-matched region (`tools.web_region` overrides), one retry.

**Discord**
- DM the bot, @mention it, or write in a channel listed in `channel_ids`.
- She can also reach out: "Mándame el resumen por Discord" (voice) uses the
  `discord_send` tool → DM to `owner_id`.
- If `owner_id` is empty, the **first person to DM her** is adopted as owner
  for that session (set it in the panel to make it permanent). Set
  `allowed_users` to restrict who she answers.
- Remote turns run `converse_remote()`: same smalltalk/music/volume/vision/
  calendar/notion intents, then free LLM chat with a "you're texting" system
  block. Asking "what do you see?" from Discord makes her look through the
  camera at home and describe it by text.

## Config reference (`config.json → integrations`)

```json
"integrations": {
  "google":  { "enabled": true, "client_id": "...", "client_secret": "...",
               "calendar_id": "primary", "gmail_enabled": true },
  "notion":  { "enabled": true, "token": "ntn_...", "page_id": "32-hex id" },
  "discord": { "enabled": true, "token": "...", "owner_id": "1234...",
               "allowed_users": [], "channel_ids": [] }
}
```

New tools (in `safety.allowlist_tools`): `calendar_events`, `calendar_add`,
`check_email`, `notion_note`, `notion_search`, `discord_send`. The LLM
function-calling schema only advertises tools whose app is actually
connected — every extra tool costs the 1B brain accuracy.

## Gotchas

- **Discord**: enable **Message Content Intent** in the dev portal (Bot tab)
  or the bot connects but hears nothing. `discord.py` must be importable in
  the venv (`venv/bin/pip install 'discord.py>=2.3'`); the Doctor checks it.
- **Google**: the OAuth client must be type **Desktop app**; add yourself as
  a *test user* on the consent screen (External) or auth fails with
  `access_denied`. If re-linking stops returning a refresh token, revoke at
  myaccount.google.com/permissions and connect again.
- **Notion**: a valid token that can't write means the page isn't shared
  with the integration (page → ⋯ → Connections).
- **Spotify**: the wizard registers redirect
  `http://127.0.0.1:8888/oauth/spotify/callback` — it must be typed exactly
  the same in the Spotify app settings.
- All clients degrade gracefully: if a token dies or the network is down,
  tools answer with a friendly "couldn't reach it" instead of breaking the
  loop (same contract as `music.py`).
