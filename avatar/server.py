#!/usr/bin/env python3
"""Mira's VRM avatar server — pure stdlib (like the panel).

  - HTTP  :8890  → serves the web renderer (static/) and an SSE stream at /events.
  - UDP   :8890  → receives JSON events from Mira (mira/avatar_client.py),
                   fire-and-forget, one datagram = one event.

Events (JSON dicts): {"t": type, ...}
  status   {"t":"status","v":"idle|listening|thinking|speaking|music|warmup"}
  mouth    {"t":"mouth","v":0..1}          (≈50 Hz while speaking; not persisted)
  speak    {"t":"speak","v":"start|end","text":...}
  emotion  {"t":"emotion","valence":-1..1,"arousal":0..1}
  gesture  {"t":"gesture","v":"wave|nod|shake"}
  heard    {"t":"heard","text":...} · said {"t":"said","text":...}
  song     {"t":"song","name":...}  ("" = no music)

Music pump (generated HERE, not by Mira): while a song is active, a thread
taps the PulseAudio sink monitor with `parec`, measures the music's energy
and detects onsets, and emits:
  musicRms {"t":"musicRms","v":0..1}   (~12 Hz, dance intensity)
  beat     {"t":"beat","v":0..1}       (one per detected onset)
  tempo    {"t":"tempo","bpm":N}       (estimated BPM, every few seconds)

Non-ephemeral state is stored and sent as a snapshot when an SSE client
connects, so the avatar already shows up in the right state.
"""
from __future__ import annotations

import json
import queue
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = "0.0.0.0"
PORT = 8890
ROOT = Path(__file__).resolve().parent / "static"

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".vrm": "model/gltf-binary",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}

# Ephemeral types: relayed but not part of the snapshot.
# ("freeze" is the renderer's tuning mode: freeze the pose for captures)
EPHEMERAL = {"mouth", "gesture", "speak", "freeze", "musicRms", "beat", "tempo"}


class Bus:
    """Current state + broadcast to connected SSE clients."""

    def __init__(self):
        self._lock = threading.Lock()
        self._clients: list[queue.Queue] = []
        self.state: dict[str, dict] = {}          # type -> last event

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=512)
        with self._lock:
            self._clients.append(q)
            snapshot = list(self.state.values())
        for ev in snapshot:
            q.put(ev)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._clients:
                self._clients.remove(q)

    def publish(self, ev: dict) -> None:
        t = ev.get("t")
        if not isinstance(t, str):
            return
        with self._lock:
            if t not in EPHEMERAL:
                self.state[t] = ev
            clients = list(self._clients)
        for q in clients:
            try:
                q.put_nowait(ev)
            except queue.Full:
                pass                              # slow client: drops frames


BUS = Bus()


def _output_sink() -> str:
    """Sink the music plays through (voice.output_sink in ../config.json)."""
    try:
        cfg = json.loads((Path(__file__).resolve().parent.parent
                          / "config.json").read_text())
        return cfg.get("voice", {}).get("output_sink", "") or "@DEFAULT_SINK@"
    except Exception:
        return "@DEFAULT_SINK@"


def music_pump() -> None:
    """Taps the sink monitor and turns the music into dance-driving events.

    Runs `parec` only while a song is active (BUS.state["song"]), reads
    8 kHz mono s16 in 50 ms chunks and emits:
      - musicRms every ~4th chunk (intensity envelope, adaptively normalized)
      - beat on onsets (RMS jumps over its own smoothed envelope)
      - tempo every ~4 s from the median inter-onset interval, folded into
        the 70-180 BPM range (good enough to phase-lock the groove).
    If parec is missing or the monitor fails it just retries with a backoff:
    the avatar falls back to its internal clock and keeps dancing.
    """
    import audioop
    import statistics
    import subprocess

    monitor = _output_sink() + ".monitor"
    chunk = 800                       # 400 samples = 50 ms @ 8 kHz s16 mono
    while True:
        song = BUS.state.get("song", {}).get("name")
        if not song:
            time.sleep(1.0)
            continue
        try:
            proc = subprocess.Popen(
                ["parec", "--device", monitor, "--format=s16le", "--rate=8000",
                 "--channels=1", "--raw", "--latency-msec=100"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            print("[AVATAR] parec not found; music pump disabled", flush=True)
            return
        print(f"[AVATAR] music pump on {monitor}", flush=True)
        env = peak = 0.02             # smoothed envelope / adaptive peak
        env2 = 0.0                    # published intensity (fast attack, slow release)
        prev = 0.0                    # previous chunk's RMS (attack detection)
        last_beat = 0.0
        onsets: list[float] = []
        n = 0
        try:
            while True:
                data = proc.stdout.read(chunk)
                if not data:
                    break
                if not BUS.state.get("song", {}).get("name"):
                    break             # song over: stop tapping the monitor
                rms = audioop.rms(data, 2) / 32768.0
                peak = max(peak * 0.9995, rms, 0.02)
                n += 1
                # AUDIO time, not wall time: parec delivers in bursts, so
                # consecutive chunks can arrive with ~0 s between them and a
                # wall-clock cooldown swallows every beat in the burst.
                at = n * 0.05
                # Published intensity is an ENVELOPE (fast attack, slow
                # release): the raw 50 ms RMS swings 0..1 between chunks and
                # made the dance amplitude flicker.
                env2 += (rms - env2) * (0.5 if rms > env2 else 0.06)
                if n % 4 == 0:        # ~5 Hz is plenty for an intensity envelope
                    BUS.publish({"t": "musicRms",
                                 "v": round(min(1.0, env2 / peak), 3)})
                # Onset = sharp RISE: clearly louder than the previous chunk
                # and above the slow envelope (comparing only against the
                # envelope missed most kicks: it stays high between beats).
                if (rms > 0.03 and rms > prev * 1.5 and rms > env * 1.1
                        and at - last_beat > 0.24):
                    last_beat = at
                    BUS.publish({"t": "beat",
                                 "v": round(min(1.0, rms / peak), 3)})
                    onsets.append(at)
                    onsets = onsets[-24:]
                prev = rms
                env += (rms - env) * 0.08
                # Tempo on its own clock (~4 s), from inter-onset gaps folded
                # into the 70-180 BPM range.
                if n % 80 == 0 and len(onsets) >= 8:
                    gaps = [b - a for a, b in zip(onsets, onsets[1:])
                            if 0.24 < b - a < 2.0]
                    if len(gaps) >= 4:
                        bpm = 60.0 / statistics.median(gaps)
                        while bpm < 70:
                            bpm *= 2
                        while bpm > 180:
                            bpm /= 2
                        BUS.publish({"t": "tempo", "bpm": round(bpm)})
        except Exception:
            pass
        finally:
            proc.kill()
            try:
                proc.wait(timeout=3)  # reap: kill() alone leaves a zombie
            except Exception:
                pass
        time.sleep(1.5)               # backoff, then re-check for a song


def udp_listener() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((HOST, PORT))
    print(f"[AVATAR] UDP listening on :{PORT}", flush=True)
    while True:
        try:
            data, _ = sock.recvfrom(8192)
            BUS.publish(json.loads(data.decode("utf-8", "ignore")))
        except Exception:
            pass                                  # malformed datagram: ignore


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):            # silence (systemd journal)
        pass

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/events":
            return self._sse()
        if path == "/state":
            body = json.dumps(BUS.state).encode()
            return self._send(200, "application/json", body)
        if path == "/":
            path = "/index.html"
        f = (ROOT / path.lstrip("/")).resolve()
        if not str(f).startswith(str(ROOT)) or not f.is_file():
            return self._send(404, "text/plain", b"404")
        mime = MIME.get(f.suffix, "application/octet-stream")
        data = f.read_bytes()
        self._send(200, mime, data)

    def do_POST(self):
        # Test injector: curl -d '{"t":"gesture","v":"wave"}' :8890/emit
        if self.path != "/emit":
            return self._send(404, "text/plain", b"404")
        try:
            n = int(self.headers.get("Content-Length", 0))
            BUS.publish(json.loads(self.rfile.read(n)))
            self._send(200, "application/json", b'{"ok":true}')
        except Exception as e:
            self._send(400, "application/json",
                       json.dumps({"error": str(e)}).encode())

    def _send(self, code: int, mime: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _sse(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        q = BUS.subscribe()
        try:
            while True:
                try:
                    ev = q.get(timeout=15.0)
                    payload = f"data: {json.dumps(ev)}\n\n"
                except queue.Empty:
                    payload = ": ping\n\n"        # keepalive
                self.wfile.write(payload.encode())
                self.wfile.flush()
        except Exception:
            pass
        finally:
            BUS.unsubscribe(q)


def main() -> None:
    threading.Thread(target=udp_listener, daemon=True).start()
    threading.Thread(target=music_pump, daemon=True).start()
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"[AVATAR] http://0.0.0.0:{PORT} (renderer) — model: "
          f"{'OK' if (ROOT / 'model/mira.vrm').exists() else 'MISSING static/model/mira.vrm'}",
          flush=True)
    BUS.publish({"t": "status", "v": "idle"})
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
