#!/usr/bin/env python3
"""One-time Spotify authorization for Mira (OAuth).

1) Create an app at https://developer.spotify.com/dashboard and add the Redirect URI
   http://127.0.0.1:8080/callback
2) Put client_id and client_secret in config.json -> music.spotify
3) Run this script: it will give you a URL. Open it, accept, and paste here the URL
   it redirects you to. The token will be saved to data/.spotify_cache.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
SCOPE = ("user-modify-playback-state user-read-playback-state "
         "user-read-currently-playing streaming user-library-read "
         "playlist-read-private playlist-read-collaborative")


def main() -> int:
    sp = CFG.get("music", {}).get("spotify", {})
    cid, sec = sp.get("client_id"), sp.get("client_secret")
    red = sp.get("redirect_uri", "http://127.0.0.1:8080/callback")
    if not cid or not sec:
        print("Missing client_id/client_secret in config.json -> music.spotify")
        return 1
    try:
        from spotipy.oauth2 import SpotifyOAuth
    except Exception as e:
        print("spotipy not installed:", e)
        return 1
    auth = SpotifyOAuth(client_id=cid, client_secret=sec, redirect_uri=red,
                        scope=SCOPE, cache_path=str(ROOT / "data" / ".spotify_cache"),
                        open_browser=False)
    url = auth.get_authorize_url()
    print("\n1) Open this URL in a browser and accept:\n", url)
    print("\n2) It will redirect you to a URL (127.0.0.1...). Copy it whole and paste it:")
    redirected = input("\nRedirect URL> ").strip()
    code = auth.parse_response_code(redirected)
    auth.get_access_token(code, as_dict=False)
    print("\n✅ Authorized. Token saved. You can now ask Mira for music.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
