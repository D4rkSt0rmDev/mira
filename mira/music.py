"""Spotify integration — play music by voice (spotipy / Web API).

When you tell Mira "pon música de X", she searches Spotify and starts playback
on a Spotify Connect device (e.g. the device itself running librespot, or your
phone/PC with Spotify open).

Requires (one time only):
  1. Create an app at https://developer.spotify.com/dashboard
  2. Set client_id/secret/redirect_uri in config.json -> music.spotify
     (or environment variables SPOTIPY_CLIENT_ID / SECRET / REDIRECT_URI)
  3. Authorize once:  python scripts/spotify_login.py
Needs a Spotify Premium account to control playback.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

SCOPE = ("user-modify-playback-state user-read-playback-state "
         "user-read-currently-playing streaming")
# Extra permissions for favorites/playlists (require re-authorizing once).
SCOPE_LIBRARY = (SCOPE + " user-library-read playlist-read-private "
                 "playlist-read-collaborative")


class SpotifyPlayer:
    def __init__(self, cfg, cache_path: Path):
        self.cfg = cfg
        self.enabled = cfg.get("enabled", True)
        self.lang = cfg.get("language", "es")
        self.preferred_device = cfg.get("preferred_device", "Mira") or None
        self.cache_path = Path(cache_path)
        self._sp = None
        self.reason = ""
        if self.enabled:
            self._init()

    def _t(self, es: str, en: str) -> str:
        return en if self.lang == "en" else es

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
            self.reason = self._t("faltan credenciales de Spotify (config music.spotify)",
                                  "missing Spotify credentials (config music.spotify)")
            return
        try:
            import spotipy
            from spotipy.oauth2 import SpotifyOAuth
            # Uses whatever scope the cached token HAS: if it hasn't been
            # re-authorized with user-library-read yet, normal music still
            # works and only favorites/playlists ask for re-authorization.
            probe = SpotifyOAuth(client_id=cid, client_secret=sec,
                                 redirect_uri=red, scope=SCOPE,
                                 cache_path=str(self.cache_path),
                                 open_browser=False)
            token = probe.cache_handler.get_cached_token()
            if not token:
                self.reason = self._t(
                    "Spotify sin autorizar: ejecuta python scripts/spotify_login.py",
                    "Spotify not authorized: run python scripts/spotify_login.py")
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
            self.reason = self._t(f"spotipy no disponible: {e}",
                                  f"spotipy not available: {e}")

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
            # librespot loses its session when the DNS/network blips and the
            # "Mira" device disappears from Spotify Connect. Restarting the
            # service re-announces it in ~5s -> self-healing with no human.
            if self._restart_librespot():
                return self._pick_device(retry=False)
            return None
        if not devs:
            return None
        if self.preferred_device:
            for d in devs:
                if self.preferred_device.lower() in d["name"].lower():
                    return d["id"]
        for d in devs:                       # whichever one is active
            if d.get("is_active"):
                return d["id"]
        return devs[0]["id"]

    def _start_playback(self, dev, **kwargs):
        """start_playback with self-healing for a ZOMBIE device.

        Spotify sometimes still lists "Mira" even though the librespot session
        already died (e.g. after a network blip): _pick_device returns it, but
        play responds with 404 "Not found". In that case librespot is
        restarted, the device is re-picked, and it retries ONCE."""
        try:
            self._sp.start_playback(device_id=dev, **kwargs)
            return dev
        except Exception as e:
            if "404" not in str(e) and \
                    getattr(e, "http_status", None) != 404:
                raise
            print("[MUSIC] zombie device (play->404); repairing...",
                  flush=True)
        no_device = self._t("no hay dispositivo Spotify tras reiniciar librespot",
                            "no Spotify device after restarting librespot")
        if not self._restart_librespot():
            raise RuntimeError(no_device)
        dev = self._pick_device(retry=False)
        if dev is None:
            raise RuntimeError(no_device)
        self._sp.start_playback(device_id=dev, **kwargs)
        return dev

    def _restart_librespot(self) -> bool:
        import subprocess
        import time as _t
        try:
            print("[MUSIC] no devices; restarting librespot...", flush=True)
            subprocess.run(["systemctl", "--user", "restart",
                            "librespot-mira.service"], timeout=15, check=True)
        except Exception as e:
            print(f"[MUSIC] couldn't restart librespot: {e}", flush=True)
            return False
        for _ in range(8):                   # wait for it to re-announce (~5-8s)
            _t.sleep(1.5)
            try:
                if self._sp.devices().get("devices", []):
                    return True
            except Exception:
                pass
        return False

    def play(self, query: str) -> tuple[bool, str]:
        if self._sp is None:
            return False, self.reason or self._t("Spotify no configurado",
                                                  "Spotify not configured")
        query = (query or "").strip()
        sep = " by " if self.lang == "en" else " de "
        try:
            if query:
                # "X <sep> Y": searches candidates and picks the first one whose
                # ARTIST matches Y (a literal search used to bring back the
                # song from a different artist, and Spotify's ranking isn't stable).
                track = None
                if sep in query:
                    name, artist = (s.strip() for s in query.rsplit(sep, 1))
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
                    label = f"{track['name']}{sep}{track['artists'][0]['name']}"
                else:
                    # Last resort: was it an ARTIST (maybe mis-transcribed)?
                    # -> their top tracks. Better than "found nothing".
                    q_art = query.rsplit(sep, 1)[-1] if sep in query else query
                    arts = []
                    try:
                        res = self._sp.search(q=q_art, type="artist", limit=1)
                        arts = res.get("artists", {}).get("items", [])
                    except Exception:
                        pass
                    if not arts:
                        return False, self._t(f"no encontré '{query}' en Spotify",
                                              f"couldn't find '{query}' on Spotify")
                    top = self._sp.artist_top_tracks(arts[0]["id"])
                    uris = [t["uri"] for t in top.get("tracks", [])[:10]]
                    if not uris:
                        return False, self._t(f"no encontré '{query}' en Spotify",
                                              f"couldn't find '{query}' on Spotify")
                    label = self._t(f"lo mejor de {arts[0]['name']}",
                                    f"the best of {arts[0]['name']}")
            else:
                uris = None
                label = self._t("tu música", "your music")
            dev = self._pick_device()
            if dev is None:
                return False, self._t(
                    "no hay ningún dispositivo Spotify activo; abre Spotify o enciende librespot",
                    "no active Spotify device; open Spotify or start librespot")
            if uris:
                self._start_playback(dev, uris=uris)
            else:
                self._start_playback(dev)
            return True, self._t(f"reproduciendo {label}", f"playing {label}")
        except Exception as e:
            msg = str(e)
            if "Premium" in msg or "403" in msg:
                return False, self._t("controlar la reproducción requiere Spotify Premium",
                                      "controlling playback requires Spotify Premium")
            return False, self._t(f"no pude reproducir ({msg[:80]})",
                                  f"couldn't play ({msg[:80]})")

    def pause(self) -> tuple[bool, str]:
        if self._sp is None:
            return False, self.reason or self._t("Spotify no configurado",
                                                  "Spotify not configured")
        try:
            self._sp.pause_playback()
            return True, self._t("música en pausa", "music paused")
        except Exception as e:
            return False, self._t(f"no pude pausar ({str(e)[:60]})",
                                  f"couldn't pause ({str(e)[:60]})")

    def resume(self) -> tuple[bool, str]:
        if self._sp is None:
            return False, self.reason or self._t("Spotify no configurado",
                                                  "Spotify not configured")
        try:
            self._sp.start_playback()
            return True, self._t("sigo la música", "resuming the music")
        except Exception as e:
            return False, self._t(f"no pude reanudar ({str(e)[:60]})",
                                  f"couldn't resume ({str(e)[:60]})")

    def next_track(self) -> tuple[bool, str]:
        if self._sp is None:
            return False, self.reason or self._t("Spotify no configurado",
                                                  "Spotify not configured")
        try:
            self._sp.next_track()
            return True, self._t("siguiente canción", "next track")
        except Exception as e:
            return False, self._t(f"no pude cambiar ({str(e)[:60]})",
                                  f"couldn't skip ({str(e)[:60]})")

    # ------------------------------------------------------------------
    # Status, volume (ducking), shuffle, and recommendation "radio"
    # ------------------------------------------------------------------
    def status(self) -> dict | None:
        """Info about what's playing now (or None)."""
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

    def duck(self, by: int = 20) -> bool:
        """Lowers the music volume BY `by` percent of the current level (so
        Mira can be heard over it). Relative on purpose: an absolute target
        ("set to 25") dropped a quiet 40% listening level barely at all and
        crushed a loud 90% one. Returns whether it ducked."""
        st = self.status()
        if st and st.get("is_playing"):
            # Don't clobber the saved volume if we're already ducked (e.g. two
            # quick turns before the first unduck lands): the first snapshot
            # is the real listening volume.
            if getattr(self, "_duck_prev", None) is None:
                self._duck_prev = st.get("device_volume") or 100
            self._duck_level = max(0, round(self._duck_prev * (1 - by / 100)))
            return self.set_volume(self._duck_level)
        return False

    def unduck(self) -> None:
        """Restores the music volume in a few steps (gentler than a jump)."""
        prev = getattr(self, "_duck_prev", None)
        if prev is None:
            return
        self._duck_prev = None
        low = getattr(self, "_duck_level", 25)
        steps = max(1, int(self.cfg.get("duck_restore_steps", 3)))
        for i in range(1, steps + 1):
            if not self.set_volume(round(low + (prev - low) * i / steps)):
                break
            if i < steps:
                time.sleep(self.cfg.get("duck_restore_step_seconds", 0.4))

    def shuffle(self, on: bool = True) -> bool:
        if self._sp is None:
            return False
        try:
            self._sp.shuffle(on)
            return True
        except Exception:
            return False

    # ------------------------------------------------------------------
    # User library: favorites ("me gusta") and playlists
    # ------------------------------------------------------------------
    def _need_reauth_msg(self) -> str:
        return self._t(
            "aún no tengo permiso para tu biblioteca de Spotify; hay que reautorizarme una vez",
            "I don't have permission for your Spotify library yet; I need to be re-authorized once")

    def play_liked(self) -> tuple[bool, str]:
        """Plays the songs the user marked as 'liked'."""
        if self._sp is None:
            return False, self.reason or self._t("Spotify no configurado",
                                                  "Spotify not configured")
        if not getattr(self, "has_library", False):
            return False, self._need_reauth_msg()
        try:
            import random as _r
            saved = self._sp.current_user_saved_tracks(limit=50)
            uris = [it["track"]["uri"] for it in saved.get("items", [])
                    if it.get("track")]
            if not uris:
                return False, self._t("no encontré canciones con me gusta",
                                      "I couldn't find any liked songs")
            _r.shuffle(uris)
            dev = self._pick_device()
            if dev is None:
                return False, self._t("no hay ningún dispositivo Spotify activo",
                                      "no active Spotify device")
            dev = self._start_playback(dev, uris=uris[:50])
            try:
                self._sp.shuffle(True, device_id=dev)
            except Exception:
                pass
            return True, self._t("poniendo tus favoritos en aleatorio",
                                 "shuffling your liked songs")
        except Exception as e:
            return False, self._t(f"no pude poner tus favoritos ({str(e)[:60]})",
                                  f"couldn't play your liked songs ({str(e)[:60]})")

    def play_playlist(self, name: str = "") -> tuple[bool, str]:
        """Plays a user playlist by name (fuzzy match); with no name,
        the first one in their account."""
        if self._sp is None:
            return False, self.reason or self._t("Spotify no configurado",
                                                  "Spotify not configured")
        if not getattr(self, "has_library", False):
            return False, self._need_reauth_msg()
        try:
            import difflib
            pls = self._sp.current_user_playlists(limit=50).get("items", [])
            pls = [p for p in pls if p]
            if not pls:
                return False, self._t("no encontré playlists en tu cuenta",
                                      "I couldn't find any playlists in your account")
            pick = None
            if name:
                nl = name.lower().strip()
                for p in pls:                       # substring match first
                    if nl in p["name"].lower():
                        pick = p
                        break
                if pick is None:                    # then fuzzy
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
                return False, self._t(f"no encontré una playlist llamada {name}",
                                      f"I couldn't find a playlist called {name}")
            dev = self._pick_device()
            if dev is None:
                return False, self._t("no hay ningún dispositivo Spotify activo",
                                      "no active Spotify device")
            dev = self._start_playback(dev, context_uri=pick["uri"])
            try:
                self._sp.shuffle(True, device_id=dev)
            except Exception:
                pass
            return True, self._t(f"poniendo tu playlist {pick['name']}",
                                 f"playing your playlist {pick['name']}")
        except Exception as e:
            return False, self._t(f"no pude poner la playlist ({str(e)[:60]})",
                                  f"couldn't play the playlist ({str(e)[:60]})")

    def play_radio(self, seed_track_id: str) -> tuple[bool, str]:
        """Plays similar music on shuffle (recommendations; if that fails,
        top tracks of the same artist)."""
        if self._sp is None:
            return False, self.reason or self._t("Spotify no configurado",
                                                  "Spotify not configured")
        uris: list[str] = []
        # 1) Recommendations (best option).
        try:
            rec = self._sp.recommendations(seed_tracks=[seed_track_id], limit=25)
            uris = [t["uri"] for t in rec.get("tracks", [])]
        except Exception:
            uris = []
        # 2) Fallback: top tracks of the song's artist.
        if not uris:
            try:
                tr = self._sp.track(seed_track_id)
                artist_id = tr["artists"][0]["id"]
                top = self._sp.artist_top_tracks(artist_id)
                uris = [t["uri"] for t in top.get("tracks", [])]
            except Exception:
                uris = []
        if not uris:
            return False, self._t("no encontré canciones para el aleatorio",
                                  "I couldn't find any songs to shuffle")
        try:
            dev = self._pick_device()
            dev = self._start_playback(dev, uris=uris)
            try:
                self._sp.shuffle(True, device_id=dev)
            except Exception:
                pass
            return True, self._t("poniendo música parecida en aleatorio",
                                 "shuffling similar music")
        except Exception as e:
            return False, self._t(f"no pude poner el aleatorio ({str(e)[:60]})",
                                  f"couldn't shuffle ({str(e)[:60]})")
