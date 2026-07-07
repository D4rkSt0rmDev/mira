# 🔑 Authorizing Spotify for Mira

## 1. Open this URL in a browser (Jetson or PC), log in and press "Accept"

```
https://accounts.spotify.com/authorize?client_id=d268c448c4b94f42981b5286ce8e2654&response_type=code&redirect_uri=http%3A%2F%2F127.0.0.1%3A8080%2Fcallback&scope=user-modify-playback-state+user-read-playback-state+user-read-currently-playing+streaming
```

## 2. Copy the redirect URL

After accepting, the browser goes to an address like:

```
http://127.0.0.1:8080/callback?code=AQ...................
```

The browser will say **"can't connect" / "page unavailable"** → **that's
normal** (nothing serves that address). All that matters is **the URL in the
address bar**.

## 3. Paste it

Copy that whole URL (the one starting with
`http://127.0.0.1:8080/callback?code=...`) and paste it in the chat. The token
gets completed and saved from there.

---

### Alternative: do it yourself in the terminal
```bash
cd ~/mira && source venv/bin/activate
python scripts/spotify_login.py
```
(it will ask you to paste that same redirect URL).
