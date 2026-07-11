"""Google OAuth2 for a "Desktop app" client (loopback flow) + token refresh.

Mirrors the Spotify pattern: a one-time interactive auth (scripts/google_auth.py)
stores a refresh token in data/.google_token.json; at runtime this module only
refreshes access tokens (no browser ever needed again).

Hand-rolled on `requests` to avoid the google-api-python-client dependency
tree on the Jetson: the three endpoints we need are plain REST.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import requests

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"

SCOPE_CALENDAR = "https://www.googleapis.com/auth/calendar.events"
SCOPE_GMAIL = "https://www.googleapis.com/auth/gmail.readonly"


class GoogleAuth:
    """Loads the stored token and refreshes it on demand."""

    def __init__(self, client_id: str, client_secret: str, token_path: Path):
        self.client_id = client_id
        self.client_secret = client_secret
        self.token_path = Path(token_path)
        self._tok: dict = {}
        if self.token_path.exists():
            try:
                self._tok = json.loads(self.token_path.read_text())
            except Exception:
                self._tok = {}

    @property
    def authorized(self) -> bool:
        return bool(self.client_id and self._tok.get("refresh_token"))

    def scopes(self) -> list[str]:
        return (self._tok.get("scope") or "").split()

    def access_token(self) -> str | None:
        """Valid access token, refreshing if it expires within 2 minutes."""
        if not self.authorized:
            return None
        if self._tok.get("access_token") and \
                time.time() < self._tok.get("expires_at", 0) - 120:
            return self._tok["access_token"]
        try:
            r = requests.post(TOKEN_URL, data={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": self._tok["refresh_token"],
                "grant_type": "refresh_token",
            }, timeout=10)
            r.raise_for_status()
            data = r.json()
        except Exception as e:
            print(f"[GOOGLE] token refresh failed: {e}", flush=True)
            return None
        self._tok["access_token"] = data["access_token"]
        self._tok["expires_at"] = time.time() + int(data.get("expires_in", 3600))
        self._save()
        return self._tok["access_token"]

    def headers(self) -> dict | None:
        tok = self.access_token()
        return {"Authorization": f"Bearer {tok}"} if tok else None

    def _save(self) -> None:
        try:
            self.token_path.parent.mkdir(parents=True, exist_ok=True)
            self.token_path.write_text(json.dumps(self._tok, indent=2))
            self.token_path.chmod(0o600)
        except Exception as e:
            print(f"[GOOGLE] couldn't save token: {e}", flush=True)

    # ------------------------------------------------------------------
    # One-time interactive flow (used by scripts/google_auth.py)
    # ------------------------------------------------------------------
    def interactive_auth(self, scopes: list[str], port: int = 8123) -> bool:
        """Loopback OAuth: local HTTP server catches the redirect code.
        Must run on a machine where a browser can reach 127.0.0.1:<port>
        (the Jetson desktop, or through `ssh -L <port>:127.0.0.1:<port>`)."""
        import http.server
        import threading
        import urllib.parse
        import webbrowser

        redirect = f"http://127.0.0.1:{port}"
        params = {
            "client_id": self.client_id,
            "redirect_uri": redirect,
            "response_type": "code",
            "scope": " ".join(scopes),
            "access_type": "offline",     # -> refresh_token
            "prompt": "consent",          # force refresh_token even if re-authing
        }
        url = AUTH_URL + "?" + urllib.parse.urlencode(params)
        code_box: list[str] = []
        done = threading.Event()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                qs = urllib.parse.parse_qs(
                    urllib.parse.urlparse(self.path).query)
                if "code" in qs:
                    code_box.append(qs["code"][0])
                    body = b"<h2>Mira is connected to Google. You can close this tab.</h2>"
                else:
                    body = b"<h2>No code received. Try again.</h2>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(body)
                done.set()

            def log_message(self, *a):  # silence request logging
                pass

        srv = http.server.HTTPServer(("127.0.0.1", port), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        print("\nOpen this URL in a browser (on the Jetson, or with the SSH "
              "port forward active):\n\n" + url + "\n", flush=True)
        try:
            webbrowser.open(url)
        except Exception:
            pass
        done.wait(timeout=300)
        srv.shutdown()
        if not code_box:
            print("[GOOGLE] no authorization code received (timeout)", flush=True)
            return False
        try:
            r = requests.post(TOKEN_URL, data={
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "code": code_box[0],
                "redirect_uri": redirect,
                "grant_type": "authorization_code",
            }, timeout=15)
            r.raise_for_status()
            data = r.json()
        except Exception as e:
            print(f"[GOOGLE] code exchange failed: {e}", flush=True)
            return False
        if "refresh_token" not in data:
            print("[GOOGLE] no refresh_token in response (revoke access at "
                  "myaccount.google.com/permissions and retry)", flush=True)
            return False
        self._tok = {
            "refresh_token": data["refresh_token"],
            "access_token": data.get("access_token", ""),
            "expires_at": time.time() + int(data.get("expires_in", 3600)),
            "scope": data.get("scope", " ".join(scopes)),
        }
        self._save()
        return True
