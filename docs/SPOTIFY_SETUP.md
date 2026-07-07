# 🎵 Spotify setup for Mira

Guide so you can say *"Hey Mira, pon X canción"* and it plays **on the
Jetson** (USB speaker), from **your account**, with voice playback and volume
control.

**Requirement:** a **Spotify Premium** account (remote playback control via
the API only works with Premium).

There are **2 parts**: (A) link the local "Mira" speaker, and (B) give Mira
the "remote" (API) to search and play music by voice.

---

## Part A — Link the local "Mira" speaker (librespot)

`librespot` already runs as a Spotify Connect device named **"Mira"** (it
plays through the Jetson's USB speaker).

1. Grab your phone or PC, connect to the **same WiFi** as the Jetson.
2. Open **Spotify** with your Premium account.
3. Start playing any song.
4. Tap the **devices** icon (📱🔊 bottom, "Connect to a device").
5. Pick **"Mira"** from the list.
6. Music should start playing **through the Jetson's USB speaker**. ✅

> This links your account to the local player (cached in
> `~/mira/data/librespot-cache`, no need to repeat it).
> If "Mira" doesn't show up: check phone and Jetson share the same WiFi.

---

## Part B — Give Mira the "remote" (Spotify API)

This lets Mira **search** songs and **control** playback by voice.

### B1. Create an app on Spotify Developer
1. Go to https://developer.spotify.com/dashboard and log in.
2. Press **"Create app"**.
3. Fill in:
   - **App name:** `Mira`
   - **App description:** `Local assistant Mira`
   - **Redirect URI:** `http://127.0.0.1:8080/callback`  → press **Add**
   - Tick the **Web API** checkbox.
4. **Save**.
5. Open the app → **Settings**. There you'll see:
   - **Client ID**  (copy it)
   - **Client secret** → press *View client secret* (copy it)

### B2. Paste the credentials into Mira's config
Edit `~/mira/config.json`, `music.spotify` section:

```json
"music": {
  "enabled": true,
  "preferred_device": "Mira",
  "spotify": {
    "client_id": "PASTE_YOUR_CLIENT_ID",
    "client_secret": "PASTE_YOUR_CLIENT_SECRET",
    "redirect_uri": "http://127.0.0.1:8080/callback"
  }
}
```

Quick edit command:
```bash
nano ~/mira/config.json
```

### B3. Authorize once (OAuth)
On the Jetson:
```bash
cd ~/mira
source venv/bin/activate
python scripts/spotify_login.py
```
- It shows a **URL**. Open it in a browser (Jetson or your PC), log in and
  press **Accept/Agree**.
- Spotify redirects to an address starting with
  `http://127.0.0.1:8080/callback?code=...` (the browser will likely say
  "can't connect" — **that's normal**).
- **Copy that whole URL** from the address bar and **paste it** into the
  terminal prompt.
- You'll see: `✅ Autorizado. Token guardado.`

---

## Test it

1. Restart Mira so it loads the credentials:
   ```bash
   systemctl --user restart mira.service
   ```
2. Make sure "Mira" is the active device (Part A, step 5).
3. Talk to the USB mic:
   - **"Hey Mira"** → *"¿Sí? Dime."*
   - **"pon Bohemian Rhapsody"** → it should play on the Jetson 🎶
   - **"sube el volumen"** / **"baja el volumen"** / **"pon el volumen al 50"**
   - **"siguiente canción"** · **"para la música"** · **"silencio"**

---

## Notes and common problems

- **"playback control requires Spotify Premium"** → your account must be
  Premium.
- **"no active Spotify device"** → open Spotify and select "Mira" as the
  device (Part A), or leave Spotify open on another gadget.
- **Volume** (up/down/mute) works **even without Part B**, because it drives
  the USB speaker directly (PulseAudio).
- Service status:
  ```bash
  systemctl --user status librespot-mira.service   # the "Mira" speaker
  systemctl --user status mira.service             # Mira's brain
  tail -f ~/mira/logs/mira.log                     # watch her live
  ```
- Credentials stay in `config.json` and the token in
  `~/mira/data/.spotify_cache` (don't push them to any repo; both are in
  `.gitignore`).
