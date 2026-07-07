#!/usr/bin/env python3
"""Autorización única de Spotify para Mira (OAuth).

1) Crea una app en https://developer.spotify.com/dashboard y añade la Redirect URI
   http://127.0.0.1:8080/callback
2) Pon client_id y client_secret en config.json -> music.spotify
3) Ejecuta este script: te dará una URL. Ábrela, acepta, y pega aquí la URL a la
   que te redirige. Se guardará el token en data/.spotify_cache.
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
        print("Faltan client_id/client_secret en config.json -> music.spotify")
        return 1
    try:
        from spotipy.oauth2 import SpotifyOAuth
    except Exception as e:
        print("spotipy no instalado:", e)
        return 1
    auth = SpotifyOAuth(client_id=cid, client_secret=sec, redirect_uri=red,
                        scope=SCOPE, cache_path=str(ROOT / "data" / ".spotify_cache"),
                        open_browser=False)
    url = auth.get_authorize_url()
    print("\n1) Abre esta URL en un navegador y acepta:\n", url)
    print("\n2) Te redirigirá a una URL (127.0.0.1...). Cópiala entera y pégala:")
    redirected = input("\nURL de redirección> ").strip()
    code = auth.parse_response_code(redirected)
    auth.get_access_token(code, as_dict=False)
    print("\n✅ Autorizado. Token guardado. Ya puedes pedirle música a Mira.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
