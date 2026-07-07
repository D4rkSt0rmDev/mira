#!/usr/bin/env python3
"""Panel de control web de Mira — control, diagnóstico, logs y configuración.

Solo stdlib: sin dependencias, sin venv. Corre como servicio de usuario
(mira-panel.service) en el puerto 8888, independiente de mira.service.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

BASE = Path(__file__).resolve().parent.parent  # ~/mira
CONFIG = BASE / "config.json"
PORT = 8888

# Servicios de usuario que el panel puede controlar. Ollama es de sistema
# (requiere sudo), así que solo se muestra su estado.
USER_SERVICES = ["mira.service", "librespot-mira.service", "mira-panel.service"]
ACTIONS = ["start", "stop", "restart"]
LOG_FILES = {"mira": BASE / "logs" / "mira.log",
             "librespot": BASE / "logs" / "librespot.log"}


def sh(cmd: list[str], timeout: int = 10) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except FileNotFoundError:
        return 127, f"comando no encontrado: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "timeout"


def load_config() -> dict:
    return json.loads(CONFIG.read_text())


# ---------------------------------------------------------------- estado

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

    # Ollama + modelos
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags",
                                    timeout=4) as r:
            models = [m["name"] for m in json.load(r).get("models", [])]
        checks.append(_check("Ollama", True, f"responde; modelos: {', '.join(models)}"))
        for key in ("core_model", "embed_model"):
            want = cfg["llm"].get(key, "")
            have = any(m.startswith(want.split(":")[0]) for m in models)
            checks.append(_check(f"Modelo {key}", have, want,
                                 hint=f"ollama pull {want}" if not have else ""))
    except Exception as e:
        checks.append(_check("Ollama", False, f"no responde: {e}",
                             hint="sudo systemctl restart ollama"))

    # Ollama en GPU (gotcha del 2-jul: corría en CPU)
    rc, out = sh(["journalctl", "-u", "ollama", "-n", "400", "--no-pager"], 8)
    if rc == 0 and out:
        gpu = "Orin" in out or "CUDA0" in out
        checks.append(_check("Ollama en GPU", gpu,
                             "iGPU Orin detectada en el journal" if gpu
                             else "sin rastro de CUDA0/Orin en el journal reciente",
                             hint="revisar override igpu.conf y libggml-cuda",
                             warn=not gpu))

    # Audio USB
    _, sinks = sh(["pactl", "list", "short", "sinks"], 5)
    _, sources = sh(["pactl", "list", "short", "sources"], 5)
    sink = cfg["voice"].get("output_sink", "")
    src = cfg["perception"].get("input_source", "")
    checks.append(_check("Altavoz USB (sink)", sink in sinks, sink or "sin configurar",
                         hint="¿dongle USB conectado? pactl list short sinks"))
    checks.append(_check("Micrófono USB (source)", src in sources, src or "sin configurar",
                         hint="¿dongle USB conectado? pactl list short sources"))

    # YOLO engine, voz Piper, venv, token Spotify
    eng = BASE / cfg["perception"].get("yolo_engine", "models/yolo11n.engine")
    checks.append(_check("YOLO TensorRT engine", eng.exists(), str(eng),
                         hint="python scripts/export_yolo.py"))
    piper = BASE / cfg["voice"].get("piper_bin", "piper/piper")
    voice = BASE / cfg["voice"].get("voice_model", "")
    checks.append(_check("Piper + voz", piper.exists() and voice.exists(),
                         f"{piper.name}, {voice.name}"))
    checks.append(_check("venv", (BASE / "venv/bin/python").exists(),
                         "venv/bin/python", hint="./setup.sh"))
    tok = BASE / "data/.spotify_cache"
    checks.append(_check("Token Spotify", tok.exists(), str(tok),
                         hint="python scripts/spotify_login.py"))

    # Swap persistente (gotcha del 2-jul: se perdía al reiniciar)
    m = meminfo()
    swap_gb = m["SwapTotal"] / 1048576
    checks.append(_check("Swap", swap_gb >= 8, f"{swap_gb:.1f} GB en total",
                         hint="revisar /swapfile en /etc/fstab",
                         warn=swap_gb < 8))
    avail_gb = m["MemAvailable"] / 1048576
    checks.append(_check("RAM disponible", avail_gb >= 1.0, f"{avail_gb:.1f} GB libres",
                         hint="cerrar apps o bajar a modelo 1b", warn=avail_gb < 1.0))

    # DNS (gotcha: el DNS del router tumbaba librespot)
    try:
        socket.setdefaulttimeout(4)
        socket.gethostbyname("open.spotify.com")
        checks.append(_check("DNS", True, "open.spotify.com resuelve"))
    except Exception as e:
        checks.append(_check("DNS", False, f"no resuelve: {e}",
                             hint="revisar DNS fijo de la WiFi CLARO_DIAZ"))
    finally:
        socket.setdefaulttimeout(None)

    # numpy 1.26.x en el venv (numpy 2 rompe cv2/TensorRT)
    vpy = BASE / "venv/bin/python"
    if vpy.exists():
        rc, out = sh([str(vpy), "-c", "import numpy; print(numpy.__version__)"], 20)
        ok = rc == 0 and out.startswith("1.26")
        checks.append(_check("numpy 1.26.x (venv)", ok, out.splitlines()[-1] if out else "?",
                             hint="pip install numpy==1.26.4 (2.x rompe cv2/TensorRT)"))

    return checks


# ---------------------------------------------------------------- logs

def api_logs(q: dict) -> dict:
    name = q.get("file", ["mira"])[0]
    path = LOG_FILES.get(name)
    if not path or not path.exists():
        return {"offset": 0, "data": "", "missing": True}
    size = path.stat().st_size
    offset = int(q.get("offset", ["-1"])[0])
    if offset < 0 or offset > size:  # primera carga o log rotado: últimos 64 KB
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
        return {"ok": False, "msg": "parámetros inválidos"}
    rc, out = sh(["pactl", f"set-default-{kind}", name], 6)
    if rc != 0:
        return {"ok": False, "msg": out}
    cfg = load_config()
    if kind == "sink":
        cfg.setdefault("voice", {})["output_sink"] = name
    else:
        cfg.setdefault("perception", {})["input_source"] = name
    save_config(cfg)
    return {"ok": True, "msg": f"{kind} por defecto → {name} "
                              "(guardado; reinicia Mira para aplicar)"}


def api_audio_volume(kind: str, name: str, volume: int) -> dict:
    if kind not in ("sink", "source") or not name:
        return {"ok": False, "msg": "parámetros inválidos"}
    volume = max(0, min(150, int(volume)))
    rc, out = sh(["pactl", f"set-{kind}-volume", name, f"{volume}%"], 6)
    if rc != 0:
        return {"ok": False, "msg": out}
    if kind == "sink":
        cfg = load_config()
        cfg.setdefault("voice", {})["tts_volume"] = volume
        save_config(cfg)
    return {"ok": True, "msg": f"volumen {kind} → {volume}%"}


def api_meta() -> dict:
    personas = sorted(p.stem for p in (BASE / "personas").glob("*.json"))
    voices = sorted(str(p.relative_to(BASE))
                    for p in (BASE / "voices").rglob("*.onnx"))
    return {"personas": personas, "voices": voices, "logs": list(LOG_FILES)}


def save_config(new_cfg: dict) -> None:
    json.dumps(new_cfg)  # valida que sea serializable
    shutil.copy2(CONFIG, CONFIG.with_suffix(".json.bak"))
    tmp = CONFIG.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(new_cfg, indent=2, ensure_ascii=False) + "\n")
    tmp.rename(CONFIG)


# ---------------------------------------------------------------- acciones

def api_service_action(name: str, action: str) -> dict:
    if name not in USER_SERVICES or action not in ACTIONS:
        return {"ok": False, "msg": "servicio o acción no permitidos"}
    rc, out = sh(["systemctl", "--user", action, name], 30)
    return {"ok": rc == 0, "msg": out or f"{action} {name}: ok"}


def api_speak(text: str) -> dict:
    cfg = load_config()
    piper = BASE / cfg["voice"].get("piper_bin", "piper/piper")
    voice = BASE / cfg["voice"].get("voice_model", "")
    sink = cfg["voice"].get("output_sink", "")
    vol = int(cfg["voice"].get("tts_volume", 78) * 65536 / 100)
    if not (piper.exists() and voice.exists()):
        return {"ok": False, "msg": "piper o modelo de voz no encontrados"}
    wav = Path("/tmp/mira-panel-tts.wav")
    p = subprocess.run([str(piper), "-m", str(voice), "-f", str(wav)],
                       input=text, text=True, capture_output=True, timeout=30)
    if p.returncode != 0:
        return {"ok": False, "msg": p.stderr.strip()[-300:]}
    cmd = ["paplay", f"--volume={vol}", str(wav)]
    if sink:
        cmd[1:1] = [f"--device={sink}"]
    rc, out = sh(cmd, 30)
    return {"ok": rc == 0, "msg": out or "reproducido"}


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
            elif url.path == "/api/config":
                self._json(load_config())
            elif url.path == "/api/audio":
                self._json(api_audio())
            else:
                self._json({"error": "no existe"}, 404)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def do_POST(self):
        url = urlparse(self.path)
        try:
            n = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(n) or b"{}")
            if url.path == "/api/service":
                self._json(api_service_action(body.get("name", ""),
                                              body.get("action", "")))
            elif url.path == "/api/config":
                save_config(body)
                self._json({"ok": True,
                            "msg": "guardado (backup en config.json.bak); "
                                   "reinicia Mira para aplicar"})
            elif url.path == "/api/speak":
                self._json(api_speak(str(body.get("text", "Hola, soy Mira."))[:400]))
            elif url.path == "/api/audio_select":
                self._json(api_audio_select(body.get("kind", ""), body.get("name", "")))
            elif url.path == "/api/audio_volume":
                self._json(api_audio_volume(body.get("kind", ""), body.get("name", ""),
                                            body.get("volume", 78)))
            else:
                self._json({"error": "no existe"}, 404)
        except Exception as e:
            self._json({"ok": False, "error": str(e)}, 500)

    def log_message(self, fmt, *args):  # silenciar accesos; errores van a stderr
        pass


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"[panel] http://0.0.0.0:{PORT} (base: {BASE})", flush=True)
    srv.serve_forever()
