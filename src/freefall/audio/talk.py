"""A spoken conversation with the agent that drives Freefall over MCP.

The microphone stays open while the conversation lasts, so you can interrupt a
reply or say "stop" while the agent works. Speech becomes text on this
computer. With a name set (FREEFALL_WAKE_WORD), only what starts with the name,
or follows a reply closely, reaches the agent; the rest is dropped here.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import time
from typing import Awaitable, Callable

from . import local_speech, speak
from .devices import Devices
from .devices import problem as device_problem
from .utterance import _norm, clean_transcript, heard_speech, is_stop
from .vad import EnergyVAD

HANGOVER_MS = 900  # one whole request, so allow a pause to think
EARLY_S = 0.3  # this much silence is worth a transcription: most of the time the request ended there
MAX_UTTERANCE_S = 60.0
FOLLOW_UP_S = 12.0  # after a reply, no name is needed for this long
BARGE_IN_S = 0.7  # speech over a reply this long is worth a look
IDLE_S = 180.0  # nobody asked to listen for this long: close the microphone


def addressed(text: str, name: str) -> str | None:
    """The request without the name ("" for the name alone), or None when it is not for us."""
    words, wanted = text.split(), _norm(name).split()
    if not wanted:
        return text
    plain = [_norm(w) for w in words]
    for i in range(min(3, len(words))):  # "ei, computador, ..."
        if plain[i : i + len(wanted)] == wanted:
            return " ".join(words[i + len(wanted) :]).lstrip(" ,.!?-")
    return None


def is_echo(text: str, reply: str) -> bool:
    """Whether what was heard during a reply is the reply itself, leaking into the microphone."""
    words, spoken = _norm(text).split(), set(_norm(reply).split())
    return not words or sum(w in spoken for w in words) >= 0.6 * len(words)


class Talk:
    def __init__(
        self,
        on_stop: Callable[[], Awaitable[object]],
        *,
        on_cut: Callable[[], Awaitable[object]] | None = None,
        name: str | None = None,
        hangover_ms: int = HANGOVER_MS,
        devices=None,
        stt=None,
        synthesize=speak.synthesize,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.on_stop, self.on_cut, self.hangover_ms = on_stop, on_cut, hangover_ms
        self.name = os.environ.get("FREEFALL_WAKE_WORD", "") if name is None else name
        self.devices, self.stt, self.synthesize, self.clock = devices, stt, synthesize, clock
        self.heard: asyncio.Queue[dict] = asyncio.Queue()
        self.replies: asyncio.Queue[tuple] = asyncio.Queue()
        self.making = asyncio.Semaphore(2)  # sentences made at a time, ahead of the one heard
        self.speaking = False
        self.interrupted = False
        self.reply = ""  # what was spoken last, for telling an echo
        self.answering = True  # whether it answers somebody
        self.open_until = 0.0  # the follow-up window
        self.wanted_at = 0.0  # when the agent last asked to listen
        self.waiting = 0
        self.tasks: list[asyncio.Task] = []
        self._starting = asyncio.Lock()

    async def start(self) -> None:
        async with self._starting:
            if self.tasks and not any(t.done() for t in self.tasks):
                return
            await self._shutdown()
            if self.stt is None:
                spec = local_speech.downloaded()
                why = device_problem() or (None if spec else local_speech.problem("parakeet:v3"))
                why = why or speak.problem(speak.voice_spec())
                if why:
                    raise local_speech.LocalSpeechError(why)
                self.stt = local_speech.LocalTranscription(spec)
                # Both before the microphone opens, so no words are lost.
                await asyncio.gather(self.stt.warm(), asyncio.to_thread(speak.load))
            if self.devices is None:
                self.devices = Devices()
            await self.devices.open()
            self.wanted_at = self.clock()
            self.tasks = [asyncio.create_task(self._hear()), asyncio.create_task(self._speak())]

    async def _shutdown(self) -> None:
        tasks, self.tasks = self.tasks, []
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.devices is not None:
            await self.devices.close()
        self.speaking = False

    async def close(self) -> None:
        async with self._starting:
            await self._shutdown()

    async def finish(self) -> None:
        while self.tasks and not self.tasks[1].done() and (self.speaking or not self.replies.empty()):
            await asyncio.sleep(0.05)
        await self.close()

    async def say(self, text: str, *, answer: bool = True) -> None:
        """Queue a spoken line and return at once. After an answer, no name is needed for a while."""
        if speak.speakable(text):
            await self.start()
            self.interrupted = False
            parts = self.synthesize(text)
            self.replies.put_nowait((text, answer, parts, asyncio.create_task(self._make(parts))))

    async def _make(self, parts):
        async with self.making:
            return await asyncio.to_thread(next, parts, None)

    async def listen(self, wait_s: float) -> dict:
        """The next thing said to us. Waiting starts when the reply was heard."""
        await self.start()
        self.waiting += 1
        try:
            while True:
                try:
                    return self.heard.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                self.wanted_at = self.clock()
                if self.tasks[0].done():
                    raise local_speech.LocalSpeechError("The microphone stopped. Check it in the sound settings.")
                if self.speaking or not self.replies.empty():
                    await asyncio.sleep(0.05)
                    continue
                before = self.clock()
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(min(0.5, wait_s)):
                        return await self.heard.get()
                wait_s -= self.clock() - before
                if wait_s <= 0:
                    return {"heard": False, "text": "", "stopped": False, "interrupted": False}
        finally:
            self.waiting -= 1
            self.wanted_at = self.clock()

    def _hush(self) -> bool:
        """Stop talking now. True when that cut a reply short."""
        cut = self.speaking or not self.replies.empty()
        self.interrupted = True
        while not self.replies.empty():
            self.replies.get_nowait()[3].cancel()
        self.devices.hush()
        return cut

    async def _speak(self) -> None:
        while True:
            text, answer, parts, first = await self.replies.get()
            # A reply comes in sentences: the echo of the one before may still be in the room.
            self.reply = f"{self.reply} {text}"[-300:] if self.answering and answer else text
            self.speaking, self.interrupted, self.answering = True, False, answer
            try:
                part = await first
                while part is not None and not self.interrupted:
                    await self.devices.play(*part)
                    part = await self._make(parts)
            except Exception as exc:  # a reply that cannot be spoken must not end the conversation
                print(f"spoken reply failed: {type(exc).__name__}", file=sys.stderr, flush=True)
            finally:
                self.speaking = False
                if answer:
                    self.open_until = self.clock() + FOLLOW_UP_S

    async def _hear(self) -> None:
        vad, cut, over_reply, follow_up, next_look, early = None, False, False, False, 0.0, None
        async with contextlib.aclosing(self.devices.microphone()) as source:
            async for pcm, rate in source:
                if not self.waiting and self.clock() - self.wanted_at > IDLE_S:
                    return
                if self.speaking and not self.devices.full_duplex:
                    vad = None  # without echo cancelling we would hear ourselves
                    continue
                if vad is None:
                    vad = EnergyVAD(rate=rate, hangover_ms=self.hangover_ms, max_utterance_s=MAX_UTTERANCE_S)
                for event in vad.feed(pcm, emit_speech=False):
                    if event.kind == "start":
                        cut, over_reply, next_look, early, spoken = False, self.speaking, BARGE_IN_S, None, 0.0
                        follow_up = self.clock() < self.open_until or (self.speaking and self.answering)
                    elif heard_speech(event.pcm, rate):
                        said = early[1] if early and early[0] == spoken else self.stt.transcribe(event.pcm, rate)
                        early = None
                        await self._understood(said, cut, over_reply, follow_up)
                spoken = vad.voiced_s()
                if vad.silent_s() >= EARLY_S and not (early and early[0] == spoken):
                    early = (spoken, asyncio.create_task(self.stt.transcribe(vad.utterance(), rate)))
                # The echo canceller lets some of a reply through, mostly at its
                # start, so the words decide whether somebody is talking over it.
                if self.speaking and not cut and vad.voiced_s() >= next_look > 0:
                    next_look = vad.voiced_s() + BARGE_IN_S
                    text = clean_transcript(await self.stt.transcribe(vad.utterance(), rate))
                    if not is_echo(text, self.reply):
                        cut = self._hush()
                        if self.on_cut:
                            await self.on_cut()

    async def _understood(self, said: Awaitable[str], cut: bool, over_reply: bool, follow_up: bool) -> None:
        text = clean_transcript(await said)
        if not text or (over_reply and not cut and is_echo(text, self.reply)):
            return
        named = addressed(text, self.name)
        if is_stop(named or text):
            self._hush()
            await self.on_stop()
            self.heard.put_nowait({"heard": True, "text": text, "stopped": True, "interrupted": cut})
            return
        if named is None and not follow_up:
            return  # not for us: never leaves this function
        if named == "":  # only the name: the request comes next
            self.open_until = self.clock() + FOLLOW_UP_S
            return
        self.open_until = self.clock() + FOLLOW_UP_S
        self.heard.put_nowait({"heard": True, "text": named or text, "stopped": False, "interrupted": cut})
