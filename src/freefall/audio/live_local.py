"""Live mode on a Linux desktop: the brain hears the microphone and plays the
model's voice itself, so the talk goes on while Freefall works. The client
only shares the screen and acts."""

from __future__ import annotations

import asyncio
import contextlib
import sys

from ..live.agent import OUT_RATE
from ..live.base import resample_pcm16
from ..live.persona import Persona
from .devices import Devices, problem

IN_RATE = 24_000  # what LiveAgent.feed_audio takes
TRIES = 4
HELLO = "[Freefall note] The person just turned you on. Greet them now, in one short sentence."


def log(text: str) -> None:
    print(f"live: {text}", file=sys.stderr, flush=True)


class LiveAudio:
    def __init__(self, session, devices=None, persona=None):
        self.s = session
        self.devices = devices or Devices()
        self.persona = persona or Persona()
        self.voice: asyncio.Queue[bytes] = asyncio.Queue()
        self.player = None

    def play(self, pcm: bytes) -> None:
        self.voice.put_nowait(pcm)

    def hush(self) -> None:
        """The person talked over the voice: drop what was not heard yet."""
        while not self.voice.empty():
            self.voice.get_nowait()
        self.player = None
        self.devices.hush()

    async def run(self) -> None:
        if why := problem():
            return log(f"off ({why})")
        await self.devices.open()
        pumps = [asyncio.create_task(self._hear()), asyncio.create_task(self._speak())]
        try:
            await self._keep_live()
        finally:
            for t in pumps:
                t.cancel()
            await asyncio.gather(*pumps, return_exceptions=True)
            await self.devices.close()

    async def _keep_live(self) -> None:
        """Start Live, and start it again when the service drops the connection."""
        failed, greeted = 0, False
        while True:
            if self.s.live is None:
                try:
                    await self.s.live_start(speak=True)
                except Exception as exc:
                    failed += 1
                    log(f"off ({exc})" if failed == TRIES else f"trying again ({exc})")
                    if failed == TRIES:
                        return
                    await asyncio.sleep(2**failed)
                    continue
                if self.s.live is None:
                    return log("off (refused)")
                failed = 0
                log(f"listening with {self.s.live.backend.name}")
                if not greeted:
                    greeted = True
                    with contextlib.suppress(Exception):  # a greeting is not worth the call
                        await self.s.live.backend.send_text(HELLO)
            await asyncio.sleep(0.5)

    async def _hear(self) -> None:
        while True:
            async for pcm, rate in self.devices.microphone():
                live = self.s.live
                # Without echo cancelling it would hear and answer itself.
                if live is None or (not self.devices.full_duplex and self.s.clock.now() < live.playing_until):
                    continue
                live.feed_audio(resample_pcm16(pcm, rate, IN_RATE))
            await asyncio.sleep(1)  # the microphone went away: try the default one again

    async def _speak(self) -> None:
        while True:
            pcm = await self.voice.get()
            if self.player is None or self.player.returncode is not None:
                self.player = await self.devices.stream(OUT_RATE)
            try:
                self.player.stdin.write(pcm)
                await self.player.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, AttributeError):
                self.player = None  # hushed while it was writing
