"""Microphone and speaker of a Linux desktop, through the sound server's own
tools (parec and pacat: PipeWire or PulseAudio), so no build-time library."""

from __future__ import annotations

import asyncio
import os
import shutil

RATE = 16000
CHUNK_BYTES = RATE * 30 // 1000 * 2
_SOURCE, _SINK = "freefall_mic", "freefall_voice"


def problem() -> str | None:
    missing = [t for t in ("parec", "pacat", "pactl") if not shutil.which(t)]
    if missing:
        return f"Talking needs {', '.join(missing)}. Install it, for example: sudo apt install pulseaudio-utils"
    return None


async def _pactl(*args: str) -> str:
    p = await asyncio.create_subprocess_exec(
        "pactl", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )
    out, _ = await p.communicate()
    return out.decode().strip() if p.returncode == 0 else ""


class Devices:
    """The default microphone and speaker, with the sound server's echo
    canceller between them when it has one: then Freefall can hear you while
    it talks. The user's default devices are never changed."""

    def __init__(self):
        self.module = self.source = self.sink = ""
        self.player: asyncio.subprocess.Process | None = None

    @property
    def full_duplex(self) -> bool:
        return bool(self.module)

    async def open(self) -> None:
        for line in (await _pactl("list", "short", "modules")).splitlines():
            if f"source_name={_SOURCE}" in line:  # left by a run that was killed
                await _pactl("unload-module", line.split()[0])
        source = os.environ.get("FREEFALL_MICROPHONE") or await _pactl("get-default-source")
        sink = os.environ.get("FREEFALL_SPEAKER") or await _pactl("get-default-sink")
        self.source, self.sink = source, sink
        if source and sink:
            self.module = await _pactl(
                "load-module",
                "module-echo-cancel",
                "aec_method=webrtc",
                f"source_name={_SOURCE}",
                f"sink_name={_SINK}",
                f"source_master={source}",
                f"sink_master={sink}",
            )

    async def close(self) -> None:
        self.hush()
        module, self.module = self.module, ""
        if module:
            await _pactl("unload-module", module)

    async def microphone(self):
        device = _SOURCE if self.module else self.source
        p = await asyncio.create_subprocess_exec(
            "parec",
            *([f"--device={device}"] if device else []),
            "--raw",
            "--format=s16le",
            f"--rate={RATE}",
            "--channels=1",
            "--latency-msec=30",
            "--client-name=Freefall",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            while True:
                try:
                    yield await p.stdout.readexactly(CHUNK_BYTES), RATE
                except asyncio.IncompleteReadError:
                    return
        finally:
            if p.returncode is None:
                p.kill()
            await p.wait()

    async def play(self, pcm: bytes, rate: int) -> None:
        """Returns when it was heard, or at once after hush()."""
        device = _SINK if self.module else self.sink
        p = self.player = await asyncio.create_subprocess_exec(
            "pacat",
            "--playback",
            *([f"--device={device}"] if device else []),
            "--raw",
            "--format=s16le",
            f"--rate={rate}",
            "--channels=1",
            "--latency-msec=60",
            "--client-name=Freefall",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await p.communicate(pcm)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            if p.returncode is None:
                p.kill()
                await p.wait()

    async def stream(self, rate: int) -> asyncio.subprocess.Process:
        """A player that stays open, for a voice that comes in pieces: write
        PCM16 to its stdin. hush() ends it at once."""
        device = _SINK if self.module else self.sink
        self.player = await asyncio.create_subprocess_exec(
            "pacat",
            "--playback",
            *([f"--device={device}"] if device else []),
            "--raw",
            "--format=s16le",
            f"--rate={rate}",
            "--channels=1",
            "--latency-msec=60",
            "--client-name=Freefall",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        return self.player

    def hush(self) -> None:
        if self.player is not None and self.player.returncode is None:
            self.player.kill()
