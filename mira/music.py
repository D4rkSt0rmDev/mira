"""Integración con Spotify — reproducir música por voz (spotipy / Web API).

Cuando le dices a Mira "pon música de X", busca en Spotify y arranca la
reproducción en un dispositivo Spotify Connect (p. ej. el propio equipo con
librespot, o tu móvil/PC con Spotify abierto).

Requiere (una sola vez):
  1. Crear una app en https://developer.spotify.com/dashboard
  2. Poner client_id/secret/redirect_uri en config.json -> music.spotify
     (o variables de entorno SPOTIPY_CLIENT_ID / SECRET / REDIRECT_URI)
  3. Autorizar una vez:  python scripts/spotify_login.py
Necesita cuenta Spotify Premium para controlar la reproducción.
"""
from __future__ import annotations

import os
from pathlib import Path

SCOPE = ("user-modify-playback-state user-read-playback-state "
         "user-read-currently-playing streaming")
# Permisos extra para favoritos/playlists (requieren reautorizar una vez).
SCOPE_LIBRARY = (SCOPE + " user-library-read playlist-read-private "
                 "playlist-read-collaborative")


class SpotifyPlayer:
    def __init__(self, cfg, cache_path: Path):
        self.cfg = cfg
        self.enabled = cfg.get("enabled", True)
        self.preferred_device = cfg.get("preferred_device", "Mira") or None
        self.cache_path = Path(cache_path)
        self._sp = None
        self.reason = ""
        if self.enabled:
            self._init()

    def _creds(self):
        sp = self.cfg.get("spotify", {})
        get = sp.get if hasattr(sp, "get") else (lambda k, d=None: d)
        cid = os.environ.get("SPOTIPY_CLIENT_ID") or get("client_id", "")
        sec = os.environ.get("SPOTIPY_CLIENT_SECRET") or get("client_secret", "")
        red = (os.environ.get("SPOTIPY_REDIRECT_URI")
               or get("redirect_uri", "http://127.0.0.1:8080/callback"))
        return cid, sec, red

    def _init(self) -> None:
        cid, sec, red = self._creds()
        if not cid or not sec:
            self.reason = "faltan credenciales de Spotify (config music.spotify)"
            return
        try:
            import spotipy
            from spotipy.oauth2 import SpotifyOAuth
            # Usa el scope que TENGA el token cacheado: si aún no se reautorizó
            # con user-library-read, la música normal sigue funcionando y solo
            # favoritos/playlists piden la reautorización.
            probe = SpotifyOAuth(client_id=cid, client_secret=sec,
                                 redirect_uri=red, scope=SCOPE,
                                 cache_path=str(self.cache_path),
                                 open_browser=False)
            token = probe.cache_handler.get_cached_token()
            if not token:
                self.reason = ("Spotify sin autorizar: ejecuta "
                               "python scripts/spotify_login.py")
                return
            cached_scope = token.get("scope", SCOPE) or SCOPE
            self.has_library = "user-library-read" in cached_scope
            auth = SpotifyOAuth(client_id=cid, client_secret=sec,
                                redirect_uri=red, scope=cached_scope,
                                cache_path=str(self.cache_path),
                                open_browser=False)
            self._sp = spotipy.Spotify(auth_manager=auth)
            self.reason = "ok"
        except Exception as e:
            self.reason = f"spotipy no disponible: {e}"

    @property
    def available(self) -> bool:
        return self._sp is not None

    # ------------------------------------------------------------------
    def _pick_device(self, retry: bool = True):
        try:
            devs = self._sp.devices().get("devices", [])
        except Exception:
            devs = []
        if not devs and retry:
            # librespot pierde la sesión cuando el DNS/red parpadea y el
            # dispositivo "Mira" desaparece de Spotify Connect. Reiniciar el
            # servicio lo re-anuncia en ~5s -> auto-reparación sin humano.
            if self._restart_librespot():
                return self._pick_device(retry=False)
            return None
        if not devs:
            return None
        if self.preferred_device:
            for d in devs:
                if self.preferred_device.lower() in d["name"].lower():
                    return d["id"]
        for d in devs:                       # el que esté activo
            if d.get("is_active"):
                return d["id"]
        return devs[0]["id"]

    def _start_playback(self, dev, **kwargs):
        """start_playback con auto-reparación de dispositivo ZOMBI.

        Spotify a veces sigue listando "Mira" aunque la sesión librespot ya
        murió (p. ej. tras un parpadeo de red): _pick_device lo devuelve, pero
        el play responde 404 "Not found". En ese caso se reinicia librespot,
        se re-elige dispositivo y se reintenta UNA vez."""
        try:
            self._sp.start_playback(device_id=dev, **kwargs)
            return dev
        except Exception as e:
            if "404" not in str(e) and \
                    getattr(e, "http_status", None) != 404:
                raise
            print("[MUSIC] dispositivo zombi (play->404); reparando...",
                  flush=True)
        if not self._restart_librespot():
            raise RuntimeError("no hay dispositivo Spotify tras reiniciar "
                               "librespot")
        dev = self._pick_device(retry=False)
        if dev is None:
            raise RuntimeError("no hay dispositivo Spotify tras reiniciar "
                               "librespot")
        self._sp.start_playback(device_id=dev, **kwargs)
        return dev

    def _restart_librespot(self) -> bool:
        import subprocess
        import time as _t
        try:
            print("[MUSIC] sin dispositivos; reiniciando librespot...", flush=True)
            subprocess.run(["systemctl", "--user", "restart",
                            "librespot-mira.service"], timeout=15, check=True)
        except Exception as e:
            print(f"[MUSIC] no pude reiniciar librespot: {e}", flush=True)
            return False
        for _ in range(8):                   # espera a que se re-anuncie (~5-8s)
            _t.sleep(1.5)
            try:
                if self._sp.devices().get("devices", []):
                    return True
            except Exception:
                pass
        return False

    def play(self, query: str) -> tuple[bool, str]:
        if self._sp is None:
            return False, self.reason or "Spotify no configurado"
        query = (query or "").strip()
        try:
            if query:
                # "X de Y": busca candidatos y elige el primero cuyo ARTISTA
                # coincida con Y (la búsqueda literal solía traer la canción
                # de otro artista, y el ranking de Spotify no es estable).
                track = None
                if " de " in query:
                    name, artist = (s.strip() for s in query.rsplit(" de ", 1))
                    try:
                        res = self._sp.search(q=f"{name} {artist}",
                                              type="track", limit=5)
                        cands = res.get("tracks", {}).get("items", [])
                    except Exception:
                        cands = []
                    al = artist.lower()
                    for t in cands:
                        artists = " ".join(a["name"].lower()
                                           for a in t.get("artists", []))
                        if al in artists or artists in al:
                            track = t
                            break
                if track is None:
                    res = self._sp.search(q=query, type="track", limit=1)
                    items = res.get("tracks", {}).get("items", [])
                    track = items[0] if items else None
                if track is not None:
                    uris = [track["uri"]]
                    label = f"{track['name']} de {track['artists'][0]['name']}"
                else:
                    # Último recurso: ¿era un ARTISTA (quizá mal transcrito)?
                    # -> sus canciones top. Mejor que "no encontré nada".
                    q_art = query.rsplit(" de ", 1)[-1] if " de " in query else query
                    arts = []
                    try:
                        res = self._sp.search(q=q_art, type="artist", limit=1)
                        arts = res.get("artists", {}).get("items", [])
                    except Exception:
                        pass
                    if not arts:
                        return False, f"no encontré '{query}' en Spotify"
                    top = self._sp.artist_top_tracks(arts[0]["id"])
                    uris = [t["uri"] for t in top.get("tracks", [])[:10]]
                    if not uris:
                        return False, f"no encontré '{query}' en Spotify"
                    label = f"lo mejor de {arts[0]['name']}"
            else:
                uris = None
                label = "tu música"
            dev = self._pick_device()
            if dev is None:
                return False, ("no hay ningún dispositivo Spotify activo; abre "
                               "Spotify o enciende librespot")
            if uris:
                self._start_playback(dev, uris=uris)
            else:
                self._start_playback(dev)
            return True, f"reproduciendo {label}"
        except Exception as e:
            msg = str(e)
            if "Premium" in msg or "403" in msg:
                return False, "controlar la reproducción requiere Spotify Premium"
            return False, f"no pude reproducir ({msg[:80]})"

    def pause(self) -> tuple[bool, str]:
        if self._sp is None:
            return False, self.reason or "Spotify no configurado"
        try:
            self._sp.pause_playback()
            return True, "música en pausa"
        except Exception as e:
            return False, f"no pude pausar ({str(e)[:60]})"

    def resume(self) -> tuple[bool, str]:
        if self._sp is None:
            return False, self.reason or "Spotify no configurado"
        try:
            self._sp.start_playback()
            return True, "sigo la música"
        except Exception as e:
            return False, f"no pude reanudar ({str(e)[:60]})"

    def next_track(self) -> tuple[bool, str]:
        if self._sp is None:
            return False, self.reason or "Spotify no configurado"
        try:
            self._sp.next_track()
            return True, "siguiente canción"
        except Exception as e:
            return False, f"no pude cambiar ({str(e)[:60]})"

    # ------------------------------------------------------------------
    # Estado, volumen (ducking), shuffle y "radio" de recomendaciones
    # ------------------------------------------------------------------
    def status(self) -> dict | None:
        """Info de lo que suena ahora (o None)."""
        if self._sp is None:
            return None
        try:
            cur = self._sp.current_playback()
        except Exception:
            return None
        if not cur or not cur.get("item"):
            return None
        it = cur["item"]
        dur = it.get("duration_ms") or 1
        prog = cur.get("progress_ms") or 0
        return {
            "id": it.get("id"),
            "name": it.get("name", "?"),
            "artist": (it.get("artists") or [{}])[0].get("name", "?"),
            "album": (it.get("album") or {}).get("name", ""),
            "year": ((it.get("album") or {}).get("release_date", "") or "")[:4],
            "duration_ms": dur,
            "progress_ms": prog,
            "progress_frac": prog / dur,
            "is_playing": cur.get("is_playing", False),
            "device_volume": (cur.get("device") or {}).get("volume_percent"),
        }

    def set_volume(self, pct: int) -> bool:
        if self._sp is None:
            return False
        try:
            self._sp.volume(max(0, min(100, int(pct))))
            return True
        except Exception:
            return False

    def duck(self, to: int = 25) -> bool:
        """Baja el volumen de la música (para oír a Mira). Devuelve si duckeó."""
        st = self.status()
        if st and st.get("is_playing"):
            self._duck_prev = st.get("device_volume")
            if self._duck_prev is None:
                self._duck_prev = 100
            return self.set_volume(to)
        return False

    def unduck(self) -> None:
        prev = getattr(self, "_duck_prev", None)
        if prev is not None:
            self.set_volume(prev)
            self._duck_prev = None

    def shuffle(self, on: bool = True) -> bool:
        if self._sp is None:
            return False
        try:
            self._sp.shuffle(on)
            return True
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Biblioteca del usuario: favoritos ("me gusta") y playlists
    # ------------------------------------------------------------------
    _NEED_REAUTH = ("aún no tengo permiso para tu biblioteca de Spotify; "
                    "hay que reautorizarme una vez")

    def play_liked(self) -> tuple[bool, str]:
        """Reproduce las canciones que el usuario marcó con 'me gusta'."""
        if self._sp is None:
            return False, self.reason or "Spotify no configurado"
        if not getattr(self, "has_library", False):
            return False, self._NEED_REAUTH
        try:
            import random as _r
            saved = self._sp.current_user_saved_tracks(limit=50)
            uris = [it["track"]["uri"] for it in saved.get("items", [])
                    if it.get("track")]
            if not uris:
                return False, "no encontré canciones con me gusta"
            _r.shuffle(uris)
            dev = self._pick_device()
            if dev is None:
                return False, "no hay ningún dispositivo Spotify activo"
            dev = self._start_playback(dev, uris=uris[:50])
            try:
                self._sp.shuffle(True, device_id=dev)
            except Exception:
                pass
            return True, "poniendo tus favoritos en aleatorio"
        except Exception as e:
            return False, f"no pude poner tus favoritos ({str(e)[:60]})"

    def play_playlist(self, name: str = "") -> tuple[bool, str]:
        """Reproduce una playlist del usuario por nombre (difuso); sin nombre,
        la primera de su cuenta."""
        if self._sp is None:
            return False, self.reason or "Spotify no configurado"
        if not getattr(self, "has_library", False):
            return False, self._NEED_REAUTH
        try:
            import difflib
            pls = self._sp.current_user_playlists(limit=50).get("items", [])
            pls = [p for p in pls if p]
            if not pls:
                return False, "no encontré playlists en tu cuenta"
            pick = None
            if name:
                nl = name.lower().strip()
                for p in pls:                       # subcadena primero
                    if nl in p["name"].lower():
                        pick = p
                        break
                if pick is None:                    # luego difuso
                    scored = sorted(
                        pls, key=lambda p: difflib.SequenceMatcher(
                            None, nl, p["name"].lower()).ratio(), reverse=True)
                    best = scored[0]
                    if difflib.SequenceMatcher(
                            None, nl, best["name"].lower()).ratio() >= 0.5:
                        pick = best
            else:
                pick = pls[0]
            if pick is None:
                return False, f"no encontré una playlist llamada {name}"
            dev = self._pick_device()
            if dev is None:
                return False, "no hay ningún dispositivo Spotify activo"
            dev = self._start_playback(dev, context_uri=pick["uri"])
            try:
                self._sp.shuffle(True, device_id=dev)
            except Exception:
                pass
            return True, f"poniendo tu playlist {pick['name']}"
        except Exception as e:
            return False, f"no pude poner la playlist ({str(e)[:60]})"

    def play_radio(self, seed_track_id: str) -> tuple[bool, str]:
        """Reproduce música parecida en aleatorio (recomendaciones; si falla,
        top del mismo artista)."""
        if self._sp is None:
            return False, self.reason or "Spotify no configurado"
        uris: list[str] = []
        # 1) Recomendaciones (mejor opción).
        try:
            rec = self._sp.recommendations(seed_tracks=[seed_track_id], limit=25)
            uris = [t["uri"] for t in rec.get("tracks", [])]
        except Exception:
            uris = []
        # 2) Fallback: top tracks del artista de la canción.
        if not uris:
            try:
                tr = self._sp.track(seed_track_id)
                artist_id = tr["artists"][0]["id"]
                top = self._sp.artist_top_tracks(artist_id)
                uris = [t["uri"] for t in top.get("tracks", [])]
            except Exception:
                uris = []
        if not uris:
            return False, "no encontré canciones para el aleatorio"
        try:
            dev = self._pick_device()
            dev = self._start_playback(dev, uris=uris)
            try:
                self._sp.shuffle(True, device_id=dev)
            except Exception:
                pass
            return True, "poniendo música parecida en aleatorio"
        except Exception as e:
            return False, f"no pude poner el aleatorio ({str(e)[:60]})"
