#!/usr/bin/env python3
"""Servidor del avatar VRM de Mira — stdlib puro (como el panel).

  - HTTP  :8890  → sirve el renderer web (static/) y un stream SSE en /events.
  - UDP   :8890  → recibe eventos JSON de Mira (mira/avatar_client.py),
                   fire-and-forget, un datagrama = un evento.

Eventos (dicts JSON): {"t": tipo, ...}
  status   {"t":"status","v":"idle|listening|thinking|speaking|music|warmup"}
  mouth    {"t":"mouth","v":0..1}          (≈50 Hz mientras habla; no se guarda)
  speak    {"t":"speak","v":"start|end","text":...}
  emotion  {"t":"emotion","valence":-1..1,"arousal":0..1}
  gesture  {"t":"gesture","v":"wave|nod|shake"}
  heard    {"t":"heard","text":...} · said {"t":"said","text":...}
  song     {"t":"song","name":...}  ("" = sin música)

El estado no-efímero se guarda y se manda como snapshot al conectarse un
cliente SSE, para que el avatar aparezca ya en el estado correcto.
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

# Tipos efímeros: se retransmiten pero no forman parte del snapshot.
# ("freeze" es el modo afinado del renderer: congelar pose para capturas)
EPHEMERAL = {"mouth", "gesture", "speak", "freeze"}


class Bus:
    """Estado actual + broadcast a los clientes SSE conectados."""

    def __init__(self):
        self._lock = threading.Lock()
        self._clients: list[queue.Queue] = []
        self.state: dict[str, dict] = {}          # tipo -> último evento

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
                pass                              # cliente lento: pierde frames


BUS = Bus()


def udp_listener() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((HOST, PORT))
    print(f"[AVATAR] UDP escuchando en :{PORT}", flush=True)
    while True:
        try:
            data, _ = sock.recvfrom(8192)
            BUS.publish(json.loads(data.decode("utf-8", "ignore")))
        except Exception:
            pass                                  # datagrama malformado: ignorar


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):            # silencio (systemd journal)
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
        # Inyector para pruebas: curl -d '{"t":"gesture","v":"wave"}' :8890/emit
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
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"[AVATAR] http://0.0.0.0:{PORT} (renderer) — modelo: "
          f"{'OK' if (ROOT / 'model/mira.vrm').exists() else 'FALTA static/model/mira.vrm'}",
          flush=True)
    BUS.publish({"t": "status", "v": "idle"})
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
