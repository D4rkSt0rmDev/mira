"""Discord bridge: talk to Mira by text from anywhere.

Runs inside Mira's own asyncio loop (no extra process). Messages go through
`agent.converse_remote()`, so Discord talks to the SAME Mira: same persona,
same memory, same state — she remembers a Discord chat when you speak to her
by voice later, and vice versa.

Replies when: it's a DM, the bot is @mentioned, or the channel is listed in
`channel_ids`. If `allowed_users` is set, anyone else is politely ignored.
`send_dm()` lets the agent reach out to her person on her own initiative.
"""
from __future__ import annotations

import asyncio

try:
    import discord
except Exception:  # pragma: no cover
    discord = None


class DiscordBridge:
    def __init__(self, cfg: dict, agent):
        self.cfg = cfg or {}
        self.agent = agent
        self.token = (self.cfg.get("token") or "").strip()
        self.allowed = {int(u) for u in self.cfg.get("allowed_users", []) if u}
        self.channels = {int(c) for c in self.cfg.get("channel_ids", []) if c}
        self.owner_id = int(self.cfg.get("owner_id") or 0)
        self.client = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.ready = False

    @property
    def available(self) -> bool:
        return discord is not None and bool(self.token)

    # ------------------------------------------------------------------
    async def run(self) -> None:
        if not self.available:
            if self.token and discord is None:
                print("[DISCORD] discord.py not installed", flush=True)
            return
        intents = discord.Intents.default()
        intents.message_content = True     # must ALSO be enabled in the dev portal
        self.client = discord.Client(intents=intents)
        bridge = self

        @self.client.event
        async def on_ready():
            bridge.ready = True
            u = bridge.client.user
            print(f"[DISCORD] connected as {u} (id {u.id})", flush=True)

        @self.client.event
        async def on_message(message):
            await bridge._on_message(message)

        self.loop = asyncio.get_running_loop()
        try:
            await self.client.start(self.token)
        except asyncio.CancelledError:
            await self.client.close()
            raise
        except Exception as e:
            print(f"[DISCORD] bridge stopped: {e}", flush=True)

    def _wants(self, message) -> bool:
        if message.author.bot:
            return False
        is_dm = message.guild is None
        mentioned = (self.client.user in message.mentions) if message.guild else False
        in_channel = message.channel.id in self.channels
        if not (is_dm or mentioned or in_channel):
            return False
        if self.allowed and message.author.id not in self.allowed:
            return False
        return True

    async def _on_message(self, message) -> None:
        if not self._wants(message):
            return
        # No owner configured: the first person to DM her becomes her person
        # (runtime only; set owner_id in the panel to pin it permanently).
        if not self.owner_id and message.guild is None:
            self.owner_id = message.author.id
            print(f"[DISCORD] adopting {message.author} as owner "
                  f"(id {self.owner_id})", flush=True)
        text = message.content
        if self.client.user:
            text = text.replace(f"<@{self.client.user.id}>", "").strip()
        if not text:
            return
        print(f"[DISCORD 💬] {message.author.display_name}: {text[:120]}", flush=True)
        # Pause autonomous speech and serialize with the mic turn: the Jetson's
        # Ollama can only chew one conversation at a time.
        self.agent.conversing.set()
        try:
            async with message.channel.typing():
                reply = await asyncio.to_thread(
                    self.agent.converse_remote, text,
                    source="discord", who=message.author.display_name)
        except Exception as e:
            print(f"[DISCORD] turn failed: {e}", flush=True)
            reply = self.agent._t("Uy, algo me falló por dentro, perdona.",
                                  "Oops, something glitched inside me, sorry.")
        finally:
            self.agent.conversing.clear()
        for chunk in _split(reply):
            try:
                await message.channel.send(chunk)
            except Exception as e:
                print(f"[DISCORD] send failed: {e}", flush=True)
                break

    # ------------------------------------------------------------------
    def send_dm(self, text: str) -> bool:
        """Thread-safe DM to the owner (used by the `discord_send` tool and
        by Mira's own initiative). Returns False if not connected/configured."""
        if not (self.ready and self.owner_id and self.loop):
            return False

        async def _send():
            user = await self.client.fetch_user(self.owner_id)
            for chunk in _split(text):
                await user.send(chunk)

        try:
            fut = asyncio.run_coroutine_threadsafe(_send(), self.loop)
            fut.result(timeout=15)
            return True
        except Exception as e:
            print(f"[DISCORD] DM failed: {e}", flush=True)
            return False


def _split(text: str, limit: int = 1990) -> list[str]:
    text = (text or "").strip()
    if not text:
        return []
    out = []
    while text:
        out.append(text[:limit])
        text = text[limit:]
    return out
