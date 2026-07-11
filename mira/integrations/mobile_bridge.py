"""Mobile bridge: talk to Mira by text from her companion phone app.

Runs inside Mira's own asyncio loop (no extra process), exactly like the
Discord bridge. Messages go through `agent.converse_remote()`, so the phone
talks to the SAME Mira: same persona, same memory, same state — she remembers
a phone chat when you speak to her by voice later, and vice versa.

Transport: a WebSocket server (aiohttp, already in the venv via discord.py)
on `integrations.mobile.port` (default 8891). The phone reaches it over
Tailscale; nothing is exposed to the public internet.

Protocol (JSON messages):
  phone -> {"type": "auth",   "token": "..."}        first message, mandatory
  Mira  -> {"type": "ready",  "name": ..., "persona": ..., "language": ...}
  phone -> {"type": "chat",   "text": "..."}
  Mira  -> {"type": "typing"}                        turn accepted, thinking
  Mira  -> {"type": "reply",  "text": "..."}
  phone -> {"type": "status"}
  Mira  -> {"type": "status", "persona": ..., "mood": ..., "drives": {...}}
  Mira  -> {"type": "error",  "msg": "..."}          bad auth / bad payload

The token is generated once in the panel (Apps tab → Mobile) and pasted into
the app on first pairing — same storage pattern as the Discord bot token.
"""
from __future__ import annotations

import asyncio
import json
import secrets

try:
    from aiohttp import web, WSMsgType
except Exception:  # pragma: no cover
    web = None


class MobileBridge:
    def __init__(self, cfg: dict, agent):
        self.cfg = cfg or {}
        self.agent = agent
        self.token = (self.cfg.get("token") or "").strip()
        self.port = int(self.cfg.get("port") or 8891)
        self.clients: set = set()

    @property
    def available(self) -> bool:
        return web is not None and bool(self.token)

    # ------------------------------------------------------------------
    async def run(self) -> None:
        if not self.available:
            return
        app = web.Application()
        app.router.add_get("/ws", self._handle_ws)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "0.0.0.0", self.port)
        try:
            await site.start()
            print(f"[MOBILE] bridge listening on ws://0.0.0.0:{self.port}/ws",
                  flush=True)
            while True:
                await asyncio.sleep(3600)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"[MOBILE] bridge stopped: {e}", flush=True)
        finally:
            await runner.cleanup()

    # ------------------------------------------------------------------
    async def _handle_ws(self, request) -> "web.WebSocketResponse":
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)

        # First message MUST be the auth handshake.
        if not await self._authenticate(ws):
            return ws

        self.clients.add(ws)
        await ws.send_json({"type": "ready", "name": self.agent.name,
                            "persona": self.agent.persona.key,
                            "language": self.agent.lang})
        print(f"[MOBILE] phone connected ({request.remote})", flush=True)
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except Exception:
                    await ws.send_json({"type": "error", "msg": "bad json"})
                    continue
                await self._dispatch(ws, data)
        finally:
            self.clients.discard(ws)
            print("[MOBILE] phone disconnected", flush=True)
        return ws

    async def _authenticate(self, ws) -> bool:
        try:
            msg = await ws.receive(timeout=10)
        except asyncio.TimeoutError:
            await ws.close(code=4001, message=b"auth timeout")
            return False
        if msg.type != WSMsgType.TEXT:
            await ws.close(code=4001, message=b"auth required")
            return False
        try:
            data = json.loads(msg.data)
            given = str(data.get("token", ""))
            ok = (data.get("type") == "auth"
                  and secrets.compare_digest(given, self.token))
        except Exception:
            ok = False
        if not ok:
            await ws.send_json({"type": "error", "msg": "bad token"})
            await ws.close(code=4001, message=b"bad token")
            return False
        return True

    # ------------------------------------------------------------------
    async def _dispatch(self, ws, data: dict) -> None:
        kind = data.get("type", "")

        if kind == "chat":
            text = str(data.get("text", "")).strip()[:2000]
            if not text:
                await ws.send_json({"type": "error", "msg": "empty message"})
                return
            print(f"[MOBILE 💬] {text[:120]}", flush=True)
            await ws.send_json({"type": "typing"})
            # Pause autonomous speech and serialize with the mic turn: the
            # Jetson's Ollama can only chew one conversation at a time.
            self.agent.conversing.set()
            try:
                reply = await asyncio.to_thread(
                    self.agent.converse_remote, text,
                    source="mobile", who=self.agent.user_key)
            except Exception as e:
                print(f"[MOBILE] turn failed: {e}", flush=True)
                reply = self.agent._t(
                    "Uy, algo me falló por dentro, perdona.",
                    "Oops, something glitched inside me, sorry.")
            finally:
                self.agent.conversing.clear()
            await ws.send_json({"type": "reply", "text": reply})
            return

        if kind == "status":
            st = self.agent.state
            await ws.send_json({
                "type": "status",
                "persona": self.agent.persona.key,
                "language": self.agent.lang,
                "mood": st.mood_descriptor(self.agent.lang),
                "drives": {"curiosity": round(st.curiosity, 2),
                           "boredom": round(st.boredom, 2),
                           "social": round(st.social_need, 2),
                           "energy": round(st.energy, 2)},
            })
            return

        if kind == "say":
            # Speak out loud at home with her REAL current voice (the panel's
            # /api/speak is always Piper; this goes through the live engine).
            text = str(data.get("text", "")).strip()[:400]
            if text:
                await asyncio.to_thread(self.agent.voice.say, text)
            await ws.send_json({"type": "said", "ok": bool(text)})
            return

        if kind == "ping":
            await ws.send_json({"type": "pong"})
            return

        await ws.send_json({"type": "error", "msg": f"unknown type: {kind}"})
