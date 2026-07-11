#!/usr/bin/env python3
"""Smoke test for the mobile bridge: auth (bad + good), status, one chat turn.

Usage: venv/bin/python scripts/test_mobile_bridge.py [host]
Reads the token from config.json — run it on the Jetson.
"""
import asyncio
import json
import sys
from pathlib import Path

import aiohttp

BASE = Path(__file__).resolve().parent.parent
CFG = json.loads((BASE / "config.json").read_text())
M = CFG["integrations"]["mobile"]
HOST = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
URL = f"ws://{HOST}:{M.get('port', 8891)}/ws"


async def expect(ws, wanted: str) -> dict:
    while True:
        msg = json.loads((await ws.receive(timeout=180)).data)
        print("   <-", msg)
        if msg.get("type") == wanted:
            return msg
        assert msg.get("type") == "typing", f"unexpected: {msg}"


async def main() -> None:
    async with aiohttp.ClientSession() as s:
        print("1) bad token is rejected...")
        async with s.ws_connect(URL) as ws:
            await ws.send_json({"type": "auth", "token": "wrong"})
            msg = await ws.receive(timeout=10)
            data = json.loads(msg.data)
            assert data.get("msg") == "bad token", data
            closed = await ws.receive(timeout=10)
            assert ws.close_code == 4001, ws.close_code
        print("   OK (closed with 4001)")

        print("2) good token, status, chat...")
        async with s.ws_connect(URL) as ws:
            await ws.send_json({"type": "auth", "token": M["token"]})
            ready = await expect(ws, "ready")
            assert ready["persona"], ready

            await ws.send_json({"type": "status"})
            await expect(ws, "status")

            await ws.send_json({"type": "chat", "text": "hi! quick test "
                                "from my phone, say something short"})
            reply = await expect(ws, "reply")
            assert reply["text"].strip(), "empty reply"
        print("\nALL OK")


asyncio.run(main())
