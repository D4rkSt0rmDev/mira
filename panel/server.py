#!/usr/bin/env python3
"""Mira's web control panel — control, diagnostics, logs, and configuration.

stdlib only: no dependencies, no venv. Runs as a user service
(mira-panel.service) on port 8888, independent of mira.service.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import apps as apps_mod   # app-connection wizards (same folder)

BASE = Path(__file__).resolve().parent.parent  # ~/mira
CONFIG = BASE / "config.json"
PORT = 8888

# User services the panel can control. Ollama is a system service
# (requires sudo), so only its status is shown.
USER_SERVICES = ["mira.service", "librespot-mira.service", "mira-panel.service"]
ACTIONS = ["start", "stop", "restart"]
LOG_FILES = {"mira": BASE / "logs" / "mira.log",
             "librespot": BASE / "logs" / "librespot.log"}


def sh(cmd: list[str], timeout: int = 10) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except FileNotFoundError:
        return 127, f"command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "timeout"


def load_config() -> dict:
    return json.loads(CONFIG.read_text())


# ---------------------------------------------------------------- status

def service_state(name: str, system: bool = False) -> dict:
    scope = [] if system else ["--user"]
    rc, active = sh(["systemctl", *scope, "is-active", name], 5)
    _, enabled = sh(["systemctl", *scope, "is-enabled", name], 5)
    since = ""
    rc2, out = sh(["systemctl", *scope, "show", name,
                   "--property=ActiveEnterTimestamp"], 5)
    if rc2 == 0 and "=" in out:
        since = out.split("=", 1)[1].strip()
    return {"name": name, "active": active, "enabled": enabled,
            "since": since, "system": system}


def meminfo() -> dict:
    vals = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        k, v = line.split(":", 1)
        vals[k] = int(v.split()[0])  # kB
    return vals


def temps() -> dict:
    out = {}
    for zone in sorted(Path("/sys/class/thermal").glob("thermal_zone*")):
        try:
            t = int((zone / "temp").read_text()) / 1000.0
            name = (zone / "type").read_text().strip()
            if t > -20:
                out[name] = round(t, 1)
        except Exception:
            pass
    return out


def api_status() -> dict:
    m = meminfo()
    st = os.statvfs("/")
    load = Path("/proc/loadavg").read_text().split()[:3]
    services = [service_state(s) for s in USER_SERVICES]
    services.append(service_state("ollama.service", system=True))
    return {
        "services": services,
        "mem": {"total": m["MemTotal"], "available": m["MemAvailable"],
                "swap_total": m["SwapTotal"],
                "swap_used": m["SwapTotal"] - m["SwapFree"]},
        "disk": {"total": st.f_blocks * st.f_frsize,
                 "free": st.f_bavail * st.f_frsize},
        "load": load,
        "temps": temps(),
        "hostname": socket.gethostname(),
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


# ---------------------------------------------------------------- doctor

def _check(name: str, ok: bool, detail: str, hint: str = "",
           warn: bool = False) -> dict:
    level = "ok" if ok else ("warn" if warn else "fail")
    return {"name": name, "level": level, "detail": detail, "hint": hint}


def api_doctor() -> list[dict]:
    cfg = load_config()
    checks = []

    # Ollama + models
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags",
                                    timeout=4) as r:
            models = [m["name"] for m in json.load(r).get("models", [])]
        checks.append(_check("Ollama", True, f"responding; models: {', '.join(models)}"))
        for key in ("core_model", "embed_model"):
            want = cfg["llm"].get(key, "")
            have = any(m.startswith(want.split(":")[0]) for m in models)
            checks.append(_check(f"Model {key}", have, want,
                                 hint=f"ollama pull {want}" if not have else ""))
    except Exception as e:
        checks.append(_check("Ollama", False, f"not responding: {e}",
                             hint="sudo systemctl restart ollama"))

    # Ollama on GPU (Jul-2 gotcha: it was running on CPU)
    rc, out = sh(["journalctl", "-u", "ollama", "-n", "400", "--no-pager"], 8)
    if rc == 0 and out:
        gpu = "Orin" in out or "CUDA0" in out
        checks.append(_check("Ollama on GPU", gpu,
                             "Orin iGPU detected in the journal" if gpu
                             else "no trace of CUDA0/Orin in the recent journal",
                             hint="check the igpu.conf override and libggml-cuda",
                             warn=not gpu))

    # USB audio
    _, sinks = sh(["pactl", "list", "short", "sinks"], 5)
    _, sources = sh(["pactl", "list", "short", "sources"], 5)
    sink = cfg["voice"].get("output_sink", "")
    src = cfg["perception"].get("input_source", "")
    checks.append(_check("USB speaker (sink)", sink in sinks, sink or "not configured",
                         hint="is the USB dongle plugged in? pactl list short sinks"))
    checks.append(_check("USB microphone (source)", src in sources, src or "not configured",
                         hint="is the USB dongle plugged in? pactl list short sources"))

    # YOLO engine, Piper voice, venv, Spotify token
    eng = BASE / cfg["perception"].get("yolo_engine", "models/yolo11n.engine")
    checks.append(_check("YOLO TensorRT engine", eng.exists(), str(eng),
                         hint="python scripts/export_yolo.py"))
    piper = BASE / cfg["voice"].get("piper_bin", "piper/piper")
    voice = BASE / cfg["voice"].get("voice_model", "")
    checks.append(_check("Piper + voice", piper.exists() and voice.exists(),
                         f"{piper.name}, {voice.name}"))
    checks.append(_check("venv", (BASE / "venv/bin/python").exists(),
                         "venv/bin/python", hint="./setup.sh"))
    tok = BASE / "data/.spotify_cache"
    checks.append(_check("Spotify token", tok.exists(), str(tok),
                         hint="connect it in the Apps tab"))

    # App integrations (only flagged as warnings: they're optional)
    integ = cfg.get("integrations", {})
    g = integ.get("google", {})
    if g.get("enabled"):
        gt = BASE / "data/.google_token.json"
        checks.append(_check("Google token", gt.exists(),
                             str(gt) if gt.exists() else "enabled but not linked",
                             hint="Apps tab → Google → Connect", warn=True))
    n = integ.get("notion", {})
    if n.get("enabled"):
        checks.append(_check("Notion", bool(n.get("token")),
                             "token set" + ("" if n.get("page_id")
                                            else " · notes page NOT set"),
                             hint="Apps tab → Notion", warn=True))
    d = integ.get("discord", {})
    if d.get("enabled"):
        vpy2 = BASE / "venv/bin/python"
        rc, out = sh([str(vpy2), "-c", "import discord; print(discord.__version__)"], 20)
        checks.append(_check("Discord bridge", rc == 0 and bool(d.get("token")),
                             f"discord.py {out.strip()}" if rc == 0
                             else "discord.py not importable in the venv",
                             hint="venv/bin/pip install 'discord.py>=2.3'",
                             warn=True))

    # Persistent swap (Jul-2 gotcha: it was lost on reboot)
    m = meminfo()
    swap_gb = m["SwapTotal"] / 1048576
    checks.append(_check("Swap", swap_gb >= 8, f"{swap_gb:.1f} GB total",
                         hint="check /swapfile in /etc/fstab",
                         warn=swap_gb < 8))
    avail_gb = m["MemAvailable"] / 1048576
    checks.append(_check("Available RAM", avail_gb >= 1.0, f"{avail_gb:.1f} GB free",
                         hint="close apps or downgrade to the 1b model", warn=avail_gb < 1.0))

    # DNS (gotcha: the router's DNS was taking librespot down)
    try:
        socket.setdefaulttimeout(4)
        socket.gethostbyname("open.spotify.com")
        checks.append(_check("DNS", True, "open.spotify.com resolves"))
    except Exception as e:
        checks.append(_check("DNS", False, f"doesn't resolve: {e}",
                             hint="check the fixed DNS on the CLARO_DIAZ WiFi"))
    finally:
        socket.setdefaulttimeout(None)

    # numpy 1.26.x in the venv (numpy 2 breaks cv2/TensorRT)
    vpy = BASE / "venv/bin/python"
    if vpy.exists():
        rc, out = sh([str(vpy), "-c", "import numpy; print(numpy.__version__)"], 20)
        ok = rc == 0 and out.startswith("1.26")
        checks.append(_check("numpy 1.26.x (venv)", ok, out.splitlines()[-1] if out else "?",
                             hint="pip install numpy==1.26.4 (2.x breaks cv2/TensorRT)"))

    return checks


# ---------------------------------------------------------------- logs

def api_logs(q: dict) -> dict:
    name = q.get("file", ["mira"])[0]
    path = LOG_FILES.get(name)
    if not path or not path.exists():
        return {"offset": 0, "data": "", "missing": True}
    size = path.stat().st_size
    offset = int(q.get("offset", ["-1"])[0])
    if offset < 0 or offset > size:  # first load or rotated log: last 64 KB
        offset = max(0, size - 65536)
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read(262144)
    return {"offset": offset + len(data),
            "data": data.decode("utf-8", errors="replace")}


# ---------------------------------------------------------------- meta / config

def _pactl_json(kind: str) -> list[dict]:
    rc, out = sh(["pactl", "-f", "json", "list", kind], 6)
    if rc != 0 or not out:
        return []
    try:
        return json.loads(out)
    except Exception:
        return []


def _device_list(kind: str) -> list[dict]:
    out = []
    for it in _pactl_json(kind):
        name = it.get("name", "")
        if name.endswith(".monitor"):
            continue   # loopback monitor of a sink, not a real mic/speaker
        vol = it.get("volume") or {}
        pct = 0
        if vol:
            first = next(iter(vol.values()))
            pct = int(str(first.get("value_percent", "0%")).rstrip("%") or 0)
        out.append({"name": name, "description": it.get("description", name),
                    "mute": bool(it.get("mute", False)), "volume": pct})
    return out


def api_audio() -> dict:
    """Pulse sinks/sources with friendly names, for the desktop app + panel."""
    cfg = load_config()
    default_sink = sh(["pactl", "get-default-sink"], 4)[1]
    default_source = sh(["pactl", "get-default-source"], 4)[1]
    return {
        "sinks": _device_list("sinks"),
        "sources": _device_list("sources"),
        "default_sink": default_sink,
        "default_source": default_source,
        "configured_sink": cfg.get("voice", {}).get("output_sink", ""),
        "configured_source": cfg.get("perception", {}).get("input_source", ""),
    }


def api_audio_select(kind: str, name: str) -> dict:
    """Sets a device as the Pulse default AND writes it into config.json,
    so Mira (voice.output_sink / perception.input_source) picks it up too."""
    if kind not in ("sink", "source") or not name:
        return {"ok": False, "msg": "invalid parameters"}
    rc, out = sh(["pactl", f"set-default-{kind}", name], 6)
    if rc != 0:
        return {"ok": False, "msg": out}
    cfg = load_config()
    if kind == "sink":
        cfg.setdefault("voice", {})["output_sink"] = name
    else:
        cfg.setdefault("perception", {})["input_source"] = name
    save_config(cfg)
    return {"ok": True, "msg": f"default {kind} → {name} "
                              "(saved; restart Mira to apply)"}


def api_audio_volume(kind: str, name: str, volume: int) -> dict:
    if kind not in ("sink", "source") or not name:
        return {"ok": False, "msg": "invalid parameters"}
    volume = max(0, min(150, int(volume)))
    rc, out = sh(["pactl", f"set-{kind}-volume", name, f"{volume}%"], 6)
    if rc != 0:
        return {"ok": False, "msg": out}
    if kind == "sink":
        cfg = load_config()
        cfg.setdefault("voice", {})["tts_volume"] = volume
        save_config(cfg)
    return {"ok": True, "msg": f"{kind} volume → {volume}%"}


def api_meta() -> dict:
    personas = sorted(p.stem for p in (BASE / "personas").glob("*.json"))
    voices = sorted(str(p.relative_to(BASE))
                    for p in (BASE / "voices").rglob("*.onnx"))
    return {"personas": personas, "voices": voices, "logs": list(LOG_FILES)}


def api_personas() -> dict:
    """Installed personas with enough detail for a picker UI (panel/phone).
    Language overlays (companera.en.json) are folded into their base key."""
    cfg = load_config()
    active = cfg.get("persona", "bmo")
    out = []
    for p in sorted((BASE / "personas").glob("*.json")):
        if p.stem.endswith(".en") or p.stem.endswith(".es"):
            continue   # language overlay of another persona, not a choice
        try:
            d = json.loads(p.read_text() or "{}")
        except Exception:
            continue
        pkg = d.get("_package", {})
        desc = (d.get("character_block") or "").strip()
        desc = desc.replace("{name}", cfg.get("agent_name", "Mira"))
        # First non-heading line of the character block reads like a summary.
        lines = [ln.strip() for ln in desc.splitlines()
                 if ln.strip() and not ln.startswith("#")]
        if p.stem == "bmo" and not d:   # empty overlay = pure built-in default
            lines = ["The playful built-in default personality."]
        out.append({"key": p.stem,
                    "name": pkg.get("name") or p.stem.replace("_", " ").title()
                    .replace("Bmo", "BMO"),
                    "desc": (lines[0][:140] if lines else ""),
                    "trust": pkg.get("trust_level", ""),
                    "version": pkg.get("version", ""),
                    "active": p.stem == active})
    if not any(e["key"] == "bmo" for e in out):   # bmo.json may be missing
        out.insert(0, {"key": "bmo", "name": "BMO", "trust": "",
                       "desc": "The playful built-in default personality.",
                       "version": "", "active": active == "bmo"})
    return {"personas": out, "active": active}


def api_persona_set(key: str) -> dict:
    """Switch the active persona and restart Mira so it takes effect (the
    persona is baked into the agent at startup; there's no hot reload)."""
    key = (key or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", key or ""):
        return {"ok": False, "msg": "invalid persona key"}
    if key != "bmo" and not (BASE / "personas" / f"{key}.json").exists():
        return {"ok": False, "msg": f"persona '{key}' is not installed"}
    cfg = load_config()
    if cfg.get("persona") == key:
        return {"ok": True, "restarted": False, "msg": f"'{key}' is already active"}
    cfg["persona"] = key
    save_config(cfg)
    rc, _ = sh(["systemctl", "--user", "is-active", "mira.service"], 5)
    if rc == 0:   # only bounce the agent if it was actually running
        sh(["systemctl", "--user", "restart", "mira.service"], 30)
        return {"ok": True, "restarted": True,
                "msg": f"persona → {key}; Mira is restarting (chat will "
                       "reconnect in ~1 min)"}
    return {"ok": True, "restarted": False,
            "msg": f"persona → {key}; will apply when Mira starts"}


# Keys whose values must never leave the panel in plaintext.
_SECRET_KEYS = ("token", "client_secret", "secret")
_REDACTED = "***"


def _redact(node):
    """Deep-copies a config tree masking secret-named leaves."""
    if isinstance(node, dict):
        return {k: (_REDACTED if k in _SECRET_KEYS and isinstance(v, str) and v
                    else _redact(v)) for k, v in node.items()}
    if isinstance(node, list):
        return [_redact(v) for v in node]
    return node


def _unredact(new, old):
    """Restores secrets a client round-tripped as '***' so a config save
    based on the redacted GET body never wipes real credentials."""
    if isinstance(new, dict) and isinstance(old, dict):
        return {k: (old.get(k) if v == _REDACTED and k in _SECRET_KEYS
                    else _unredact(v, old.get(k))) for k, v in new.items()}
    return new


def save_config(new_cfg: dict) -> None:
    json.dumps(new_cfg)  # validates that it's serializable
    shutil.copy2(CONFIG, CONFIG.with_suffix(".json.bak"))
    tmp = CONFIG.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(new_cfg, indent=2, ensure_ascii=False) + "\n")
    tmp.rename(CONFIG)


# ---------------------------------------------------------------- actions

def api_service_action(name: str, action: str) -> dict:
    if name not in USER_SERVICES or action not in ACTIONS:
        return {"ok": False, "msg": "service or action not allowed"}
    rc, out = sh(["systemctl", "--user", action, name], 30)
    return {"ok": rc == 0, "msg": out or f"{action} {name}: ok"}


def api_speak(text: str) -> dict:
    cfg = load_config()
    piper = BASE / cfg["voice"].get("piper_bin", "piper/piper")
    voice = BASE / cfg["voice"].get("voice_model", "")
    sink = cfg["voice"].get("output_sink", "")
    vol = int(cfg["voice"].get("tts_volume", 78) * 65536 / 100)
    if not (piper.exists() and voice.exists()):
        return {"ok": False, "msg": "piper or voice model not found"}
    wav = Path("/tmp/mira-panel-tts.wav")
    p = subprocess.run([str(piper), "-m", str(voice), "-f", str(wav)],
                       input=text, text=True, capture_output=True, timeout=30)
    if p.returncode != 0:
        return {"ok": False, "msg": p.stderr.strip()[-300:]}
    cmd = ["paplay", f"--volume={vol}", str(wav)]
    if sink:
        cmd[1:1] = [f"--device={sink}"]
    rc, out = sh(cmd, 30)
    return {"ok": rc == 0, "msg": out or "played"}


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode())

    def _authed(self) -> bool:
        """Write routes stay open for home clients (loopback + private LAN,
        today's behavior for the browser panel and the desktop app) but
        require `Authorization: Bearer <integrations.mobile.token>` from
        anywhere else — e.g. the phone app coming in over Tailscale, whose
        100.64.0.0/10 range is deliberately NOT in the trusted list."""
        try:
            import ipaddress
            ip = ipaddress.ip_address(self.client_address[0])
            home = ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12",
                    "192.168.0.0/16")
            if any(ip in ipaddress.ip_network(n) for n in home):
                return True
        except ValueError:
            pass
        token = (load_config().get("integrations", {})
                 .get("mobile", {}).get("token", ""))
        if not token:
            return False   # no token yet -> nothing non-local may write
        header = self.headers.get("Authorization", "")
        given = header[7:] if header.startswith("Bearer ") else ""
        import secrets as _secrets
        return _secrets.compare_digest(given, token)

    def do_GET(self):
        url = urlparse(self.path)
        q = parse_qs(url.query)
        try:
            if url.path in ("/", "/index.html"):
                html = (Path(__file__).parent / "index.html").read_bytes()
                self._send(200, html, "text/html")
            elif url.path == "/api/status":
                self._json(api_status())
            elif url.path == "/api/doctor":
                self._json(api_doctor())
            elif url.path == "/api/logs":
                self._json(api_logs(q))
            elif url.path == "/api/meta":
                self._json(api_meta())
            elif url.path == "/api/personas":
                self._json(api_personas())
            elif url.path == "/api/config":
                self._json(_redact(load_config()))
            elif url.path == "/api/audio":
                self._json(api_audio())
            elif url.path == "/api/apps":
                self._json(apps_mod.api_apps_status())
            elif url.path.startswith("/oauth/") and url.path.endswith("/callback"):
                app = url.path.split("/")[2]
                ok, msg = apps_mod.oauth_callback(app, q)
                html = apps_mod.CALLBACK_HTML.format(
                    icon="✅" if ok else "❌", msg=msg)
                self._send(200, html.encode(), "text/html")
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def do_POST(self):
        url = urlparse(self.path)
        try:
            if not self._authed():
                self._json({"ok": False, "error": "unauthorized"}, 401)
                return
            n = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(n) or b"{}")
            if url.path == "/api/service":
                self._json(api_service_action(body.get("name", ""),
                                              body.get("action", "")))
            elif url.path == "/api/persona":
                self._json(api_persona_set(body.get("key", "")))
            elif url.path == "/api/config":
                save_config(_unredact(body, load_config()))
                self._json({"ok": True,
                            "msg": "saved (backup at config.json.bak); "
                                   "restart Mira to apply"})
            elif url.path == "/api/speak":
                self._json(api_speak(str(body.get("text", "Hola, soy Mira."))[:400]))
            elif url.path == "/api/audio_select":
                self._json(api_audio_select(body.get("kind", ""), body.get("name", "")))
            elif url.path == "/api/audio_volume":
                self._json(api_audio_volume(body.get("kind", ""), body.get("name", ""),
                                            body.get("volume", 78)))
            elif url.path == "/api/apps/connect":
                self._json(apps_mod.api_apps_connect(body.get("app", ""), body))
            elif url.path == "/api/apps/oauth_start":
                self._json(apps_mod.api_oauth_start(body.get("app", "")))
            elif url.path == "/api/apps/oauth_paste":
                self._json(apps_mod.api_oauth_paste(body.get("app", ""),
                                                    body.get("url", "")))
            elif url.path == "/api/apps/disconnect":
                self._json(apps_mod.api_apps_disconnect(body.get("app", "")))
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:
            self._json({"ok": False, "error": str(e)}, 500)

    def log_message(self, fmt, *args):  # silence access logs; errors go to stderr
        pass


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"[panel] http://0.0.0.0:{PORT} (base: {BASE})", flush=True)
    srv.serve_forever()
