"""App connection wizards for the panel — Spotify, Google, Notion, Discord.

Goal: connecting an app should be a guided form in the browser, not editing
config.json by hand. The panel itself catches the OAuth redirects (loopback
http://127.0.0.1:8888/oauth/<app>/callback), exchanges the code, and writes
the tokens where Mira's runtime already looks for them:

  spotify -> data/.spotify_cache        (spotipy's cache format, music.py)
  google  -> data/.google_token.json    (mira/integrations/google_auth.py)
  notion  -> config.json integrations.notion (plain token, no OAuth)
  discord -> config.json integrations.discord (bot token, no OAuth)

When the panel is browsed from another machine, the loopback redirect can't
reach us — the wizard falls back to "paste the URL of the failed tab"
(a single paste, still no digging through JSON).

stdlib only, like the rest of the panel.
"""
from __future__ import annotations

import base64
import binascii
import json
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CONFIG = BASE / "config.json"
SPOTIFY_CACHE = BASE / "data/.spotify_cache"
GOOGLE_TOKEN = BASE / "data/.google_token.json"
PANEL_PORT = 8888

REDIRECTS = {
    "spotify": f"http://127.0.0.1:{PANEL_PORT}/oauth/spotify/callback",
    "google": f"http://127.0.0.1:{PANEL_PORT}/oauth/google/callback",
}
# Same scope set music.py requests; the cached token's scope wins at runtime.
SPOTIFY_SCOPE = ("user-modify-playback-state user-read-playback-state "
                 "user-read-currently-playing streaming user-library-read "
                 "playlist-read-private playlist-read-collaborative")
GOOGLE_SCOPE_CAL = "https://www.googleapis.com/auth/calendar.events"
GOOGLE_SCOPE_MAIL = "https://www.googleapis.com/auth/gmail.readonly"

# app -> {"state": str, "ts": float}; single panel process, so in-memory is fine.
_PENDING: dict[str, dict] = {}


def _load_cfg() -> dict:
    return json.loads(CONFIG.read_text())


def _save_cfg(cfg: dict) -> None:
    """Backup + atomic rename, same contract as server.save_config (kept
    local to avoid importing the running server module)."""
    import shutil
    json.dumps(cfg)                    # validates serializability
    shutil.copy2(CONFIG, CONFIG.with_suffix(".json.bak"))
    tmp = CONFIG.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
    tmp.rename(CONFIG)


def _http(method: str, url: str, data: dict | None = None,
          headers: dict | None = None, form: bool = False,
          timeout: int = 10) -> tuple[int, dict]:
    """Tiny JSON/form HTTP client over urllib. Returns (status, parsed_json)."""
    body = None
    headers = dict(headers or {})
    # Cloudflare (Discord) returns 403/1010 for urllib's default User-Agent.
    headers.setdefault("User-Agent",
                       f"DiscordBot (http://127.0.0.1:{PANEL_PORT}, 1.0) Mira-Panel")
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data).encode()
            headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        else:
            body = json.dumps(data).encode()
            headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)[:200]}


# ---------------------------------------------------------------- status

def _spotify_status(cfg: dict) -> dict:
    sp = cfg.get("music", {}).get("spotify", {})
    configured = bool(sp.get("client_id") and sp.get("client_secret"))
    if not configured:
        return {"configured": False, "connected": False,
                "detail": "no app credentials yet"}
    if not SPOTIFY_CACHE.exists():
        return {"configured": True, "connected": False,
                "detail": "credentials saved; account not linked yet"}
    try:
        tok = json.loads(SPOTIFY_CACHE.read_text())
        access = _spotify_refresh(sp, tok)
        if not access:
            return {"configured": True, "connected": False,
                    "detail": "token present but refresh failed (relink)"}
        st, me = _http("GET", "https://api.spotify.com/v1/me",
                       headers={"Authorization": f"Bearer {access}"})
        name = me.get("display_name") or me.get("id", "?")
        return {"configured": True, "connected": st == 200,
                "detail": f"linked as {name}" if st == 200 else f"API error {st}"}
    except Exception as e:
        return {"configured": True, "connected": False, "detail": str(e)[:120]}


def _spotify_refresh(sp: dict, tok: dict) -> str | None:
    if not tok.get("refresh_token"):
        return None
    basic = base64.b64encode(
        f"{sp['client_id']}:{sp['client_secret']}".encode()).decode()
    st, data = _http("POST", "https://accounts.spotify.com/api/token",
                     data={"grant_type": "refresh_token",
                           "refresh_token": tok["refresh_token"]},
                     headers={"Authorization": f"Basic {basic}"}, form=True)
    return data.get("access_token") if st == 200 else None


def _google_status(cfg: dict) -> dict:
    g = cfg.get("integrations", {}).get("google", {})
    configured = bool(g.get("client_id") and g.get("client_secret"))
    if not configured:
        return {"configured": False, "connected": False,
                "detail": "no app credentials yet"}
    if not GOOGLE_TOKEN.exists():
        return {"configured": True, "connected": False,
                "detail": "credentials saved; account not linked yet"}
    try:
        tok = json.loads(GOOGLE_TOKEN.read_text())
        st, data = _http("POST", "https://oauth2.googleapis.com/token",
                         data={"client_id": g["client_id"],
                               "client_secret": g.get("client_secret", ""),
                               "refresh_token": tok.get("refresh_token", ""),
                               "grant_type": "refresh_token"}, form=True)
        if st != 200:
            return {"configured": True, "connected": False,
                    "detail": f"token refresh failed ({data.get('error', st)})"}
        scope = tok.get("scope", "")
        parts = ["calendar"] if "calendar" in scope else []
        if "gmail" in scope:
            parts.append("gmail")
        return {"configured": True, "connected": True,
                "detail": "linked: " + (" + ".join(parts) or "ok")}
    except Exception as e:
        return {"configured": True, "connected": False, "detail": str(e)[:120]}


def _notion_status(cfg: dict) -> dict:
    n = cfg.get("integrations", {}).get("notion", {})
    if not n.get("token"):
        return {"configured": False, "connected": False, "detail": "no token yet"}
    st, me = _http("GET", "https://api.notion.com/v1/users/me",
                   headers={"Authorization": f"Bearer {n['token']}",
                            "Notion-Version": "2022-06-28"})
    if st == 200:
        page = "page set" if n.get("page_id") else "NO notes page set"
        return {"configured": True, "connected": True,
                "detail": f"linked as {me.get('name', 'bot')} · {page}"}
    return {"configured": True, "connected": False,
            "detail": f"token rejected ({me.get('message', st) if me else st})"}


def _discord_app_id(token: str) -> str:
    """The bot's application id is base64 inside the token's first segment —
    lets us build the server-invite link with zero extra questions."""
    try:
        seg = token.split(".")[0]
        seg += "=" * (-len(seg) % 4)
        return base64.b64decode(seg).decode()
    except (binascii.Error, UnicodeDecodeError, IndexError):
        return ""


def _discord_status(cfg: dict) -> dict:
    d = cfg.get("integrations", {}).get("discord", {})
    if not d.get("token"):
        return {"configured": False, "connected": False, "detail": "no bot token yet"}
    st, me = _http("GET", "https://discord.com/api/v10/users/@me",
                   headers={"Authorization": f"Bot {d['token']}"})
    if st == 200:
        return {"configured": True, "connected": True,
                "detail": f"bot {me.get('username', '?')} · "
                          f"{'owner set' if d.get('owner_id') else 'owner: first DM'}",
                "invite": _invite_url(d["token"])}
    return {"configured": True, "connected": False,
            "detail": f"token rejected ({st})"}


def _invite_url(token: str) -> str:
    app_id = _discord_app_id(token)
    if not app_id:
        return ""
    # permissions: view channels + send messages + read history + embed
    return ("https://discord.com/oauth2/authorize?client_id=" + app_id +
            "&scope=bot&permissions=84992")


def _mobile_status(cfg: dict) -> dict:
    """Phone app pairing. 'Connected' means the WebSocket bridge is actually
    listening (i.e. Mira is running with the token in config)."""
    m = cfg.get("integrations", {}).get("mobile", {})
    if not m.get("token"):
        return {"configured": False, "connected": False,
                "detail": "no pairing token yet"}
    port = int(m.get("port") or 8891)
    import socket as _socket
    try:
        with _socket.create_connection(("127.0.0.1", port), timeout=2):
            up = True
    except OSError:
        up = False
    return {"configured": True, "connected": up, "port": port,
            "token_tail": m["token"][-6:],
            "detail": (f"bridge listening on port {port}" if up else
                       "token set; bridge starts with Mira (restart her)")}


def api_apps_status() -> dict:
    cfg = _load_cfg()
    return {
        "spotify": _spotify_status(cfg),
        "google": _google_status(cfg),
        "notion": _notion_status(cfg),
        "discord": _discord_status(cfg),
        "mobile": _mobile_status(cfg),
        "redirects": REDIRECTS,
    }


# ---------------------------------------------------------------- connect

def api_apps_connect(app: str, body: dict) -> dict:
    """Saves credentials from the wizard form. For OAuth apps it returns the
    authorization URL for the browser to open; for token apps it validates
    and enables in one step."""
    cfg = _load_cfg()
    integ = cfg.setdefault("integrations", {})

    if app == "spotify":
        cid = (body.get("client_id") or "").strip()
        sec = (body.get("client_secret") or "").strip()
        if not (cid and sec):
            return {"ok": False, "msg": "client_id and client_secret are required"}
        sp = cfg.setdefault("music", {}).setdefault("spotify", {})
        sp["client_id"], sp["client_secret"] = cid, sec
        sp["redirect_uri"] = REDIRECTS["spotify"]
        cfg["music"]["enabled"] = True
        _save_cfg(cfg)
        return {"ok": True, "auth_url": _auth_url("spotify", cfg)}

    if app == "google":
        cid = (body.get("client_id") or "").strip()
        sec = (body.get("client_secret") or "").strip()
        if not (cid and sec):
            return {"ok": False, "msg": "client_id and client_secret are required"}
        g = integ.setdefault("google", {})
        g["client_id"], g["client_secret"] = cid, sec
        g["gmail_enabled"] = bool(body.get("gmail", True))
        g.setdefault("calendar_id", "primary")
        g["enabled"] = True
        _save_cfg(cfg)
        return {"ok": True, "auth_url": _auth_url("google", cfg)}

    if app == "notion":
        token = (body.get("token") or "").strip()
        if not token:
            return {"ok": False, "msg": "token is required"}
        st, me = _http("GET", "https://api.notion.com/v1/users/me",
                       headers={"Authorization": f"Bearer {token}",
                                "Notion-Version": "2022-06-28"})
        if st != 200:
            return {"ok": False,
                    "msg": f"Notion rejected the token ({me.get('message', st)})"}
        n = integ.setdefault("notion", {})
        n["token"] = token
        page = (body.get("page") or "").strip()
        if page:
            m = re.search(r"([0-9a-f]{32})", page.replace("-", ""))
            if not m:
                return {"ok": False, "msg": "couldn't find a page id in that link"}
            n["page_id"] = m.group(1)
        n["enabled"] = True
        _save_cfg(cfg)
        return {"ok": True,
                "msg": f"Notion linked as “{me.get('name', 'bot')}”. Remember: "
                       "the page must have your integration under Connections."}

    if app == "discord":
        token = (body.get("token") or "").strip()
        if not token:
            return {"ok": False, "msg": "bot token is required"}
        st, me = _http("GET", "https://discord.com/api/v10/users/@me",
                       headers={"Authorization": f"Bot {token}"})
        if st != 200:
            return {"ok": False, "msg": f"Discord rejected the token ({st})"}
        d = integ.setdefault("discord", {})
        d["token"] = token
        owner = (body.get("owner_id") or "").strip()
        if owner:
            d["owner_id"] = owner
        d.setdefault("allowed_users", [])
        d.setdefault("channel_ids", [])
        d["enabled"] = True
        _save_cfg(cfg)
        return {"ok": True, "invite": _invite_url(token),
                "msg": f"Bot “{me.get('username', '?')}” linked. Now invite it "
                       "to your server and enable Message Content Intent."}

    if app == "mobile":
        # No external service: pairing just mints a fresh random token. It is
        # returned ONCE here for the user to copy into the phone; afterwards
        # /api/config only ever shows it redacted.
        m = integ.setdefault("mobile", {})
        m["token"] = secrets.token_urlsafe(24)
        m.setdefault("port", 8891)
        m["enabled"] = True
        _save_cfg(cfg)
        host = _tailscale_ip() or _lan_ip()
        return {"ok": True, "token": m["token"], "port": m["port"],
                "host": host,
                "msg": "Pairing token generated — copy it into the phone app "
                       "now (it won't be shown again). Restart Mira so the "
                       "bridge picks it up."}

    return {"ok": False, "msg": f"unknown app: {app}"}


def _tailscale_ip() -> str:
    """The Jetson's Tailscale IPv4, if the daemon is up (best address for the
    phone to dial: reachable from anywhere, survives LAN changes)."""
    import subprocess
    try:
        p = subprocess.run(["tailscale", "ip", "-4"], capture_output=True,
                           text=True, timeout=4)
        return p.stdout.strip().splitlines()[0] if p.returncode == 0 else ""
    except Exception:
        return ""


def _lan_ip() -> str:
    import socket as _socket
    try:
        with _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return ""


def api_apps_disconnect(app: str) -> dict:
    cfg = _load_cfg()
    if app == "spotify":
        SPOTIFY_CACHE.unlink(missing_ok=True)
        return {"ok": True, "msg": "Spotify token removed (credentials kept)"}
    if app == "google":
        GOOGLE_TOKEN.unlink(missing_ok=True)
        cfg.get("integrations", {}).get("google", {})["enabled"] = False
        _save_cfg(cfg)
        return {"ok": True, "msg": "Google token removed and disabled"}
    if app in ("notion", "discord", "mobile"):
        sec = cfg.get("integrations", {}).get(app, {})
        sec["enabled"] = False
        sec["token"] = ""
        _save_cfg(cfg)
        return {"ok": True, "msg": f"{app} disabled and token cleared"}
    return {"ok": False, "msg": f"unknown app: {app}"}


# ---------------------------------------------------------------- oauth

def _auth_url(app: str, cfg: dict) -> str:
    state = secrets.token_urlsafe(16)
    _PENDING[app] = {"state": state, "ts": time.time()}
    if app == "spotify":
        sp = cfg["music"]["spotify"]
        return "https://accounts.spotify.com/authorize?" + urllib.parse.urlencode({
            "client_id": sp["client_id"], "response_type": "code",
            "redirect_uri": REDIRECTS["spotify"], "scope": SPOTIFY_SCOPE,
            "state": state})
    g = cfg["integrations"]["google"]
    scopes = [GOOGLE_SCOPE_CAL]
    if g.get("gmail_enabled", True):
        scopes.append(GOOGLE_SCOPE_MAIL)
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": g["client_id"], "response_type": "code",
        "redirect_uri": REDIRECTS["google"], "scope": " ".join(scopes),
        "access_type": "offline", "prompt": "consent", "state": state})


def api_oauth_start(app: str) -> dict:
    """Returns the URL the wizard opens in a popup (or an error if creds missing)."""
    cfg = _load_cfg()
    try:
        return {"ok": True, "auth_url": _auth_url(app, cfg)}
    except KeyError:
        return {"ok": False, "msg": "save the app credentials first"}


def oauth_callback(app: str, query: dict) -> tuple[bool, str]:
    """Handles the loopback redirect. Returns (ok, html_message)."""
    code = (query.get("code") or [""])[0]
    state = (query.get("state") or [""])[0]
    pend = _PENDING.get(app)
    if not code:
        return False, "No authorization code in the redirect."
    if not pend or state != pend["state"] or time.time() - pend["ts"] > 600:
        return False, "State mismatch or expired — restart the wizard."
    ok, msg = _exchange(app, code)
    if ok:
        _PENDING.pop(app, None)
    return ok, msg


def api_oauth_paste(app: str, pasted: str) -> dict:
    """Fallback for remote browsers: the user pastes the URL of the tab that
    failed to load (it carries ?code=...&state=...)."""
    try:
        q = urllib.parse.parse_qs(urllib.parse.urlparse(pasted.strip()).query)
    except Exception:
        return {"ok": False, "msg": "that doesn't look like a URL"}
    ok, msg = oauth_callback(app, q)
    return {"ok": ok, "msg": msg}


def _exchange(app: str, code: str) -> tuple[bool, str]:
    cfg = _load_cfg()
    if app == "spotify":
        sp = cfg["music"]["spotify"]
        basic = base64.b64encode(
            f"{sp['client_id']}:{sp['client_secret']}".encode()).decode()
        st, data = _http("POST", "https://accounts.spotify.com/api/token",
                         data={"grant_type": "authorization_code", "code": code,
                               "redirect_uri": REDIRECTS["spotify"]},
                         headers={"Authorization": f"Basic {basic}"}, form=True)
        if st != 200 or "access_token" not in data:
            return False, f"Spotify code exchange failed: {data}"
        # spotipy's cache format, so music.py picks it up untouched.
        tok = {"access_token": data["access_token"],
               "token_type": data.get("token_type", "Bearer"),
               "expires_in": data.get("expires_in", 3600),
               "scope": data.get("scope", SPOTIFY_SCOPE),
               "expires_at": int(time.time()) + int(data.get("expires_in", 3600)),
               "refresh_token": data["refresh_token"]}
        SPOTIFY_CACHE.parent.mkdir(exist_ok=True)
        SPOTIFY_CACHE.write_text(json.dumps(tok))
        SPOTIFY_CACHE.chmod(0o600)
        return True, "Spotify linked! You can close this tab."

    if app == "google":
        g = cfg["integrations"]["google"]
        st, data = _http("POST", "https://oauth2.googleapis.com/token",
                         data={"client_id": g["client_id"],
                               "client_secret": g["client_secret"],
                               "code": code, "grant_type": "authorization_code",
                               "redirect_uri": REDIRECTS["google"]}, form=True)
        if st != 200 or "refresh_token" not in data:
            return False, (f"Google code exchange failed ({st}): "
                           f"{data.get('error_description', data)}")
        tok = {"refresh_token": data["refresh_token"],
               "access_token": data.get("access_token", ""),
               "expires_at": time.time() + int(data.get("expires_in", 3600)),
               "scope": data.get("scope", "")}
        GOOGLE_TOKEN.parent.mkdir(exist_ok=True)
        GOOGLE_TOKEN.write_text(json.dumps(tok, indent=2))
        GOOGLE_TOKEN.chmod(0o600)
        return True, "Google linked! You can close this tab."

    return False, f"unknown app: {app}"


CALLBACK_HTML = """<!doctype html><meta charset="utf-8">
<body style="background:#10141a;color:#dce6f2;font:16px system-ui;
display:grid;place-items:center;height:95vh">
<div style="text-align:center"><div style="font-size:42px">{icon}</div>
<h2>{msg}</h2><p style="color:#8fa1b8">Mira panel</p></div>"""
