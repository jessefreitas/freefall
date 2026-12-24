"""Spoken replies. By default a Piper voice on this computer, run by ONNX
Runtime, with espeak-ng (the system package) turning words into phonemes: no
key, no network. `elevenlabs:<voice id>` sends the words of each reply to
ElevenLabs instead, and the local voice takes over when that fails."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Iterator

import httpx

from . import local_speech
from .local_speech import LocalSpeechError

DEFAULT_VOICE = "piper:pt-br-cadu"
_ELEVENLABS = re.compile(r"elevenlabs:([A-Za-z0-9]{8,40})")
_CLAUSE = re.compile(r"[^.!?;:,\n]+[.!?;:,]*")


def voice_spec() -> str:
    spec = os.environ.get("FREEFALL_VOICE") or DEFAULT_VOICE
    if spec not in local_speech.VOICES and not _ELEVENLABS.fullmatch(spec):
        names = ", ".join([*local_speech.VOICES, "elevenlabs:<voice id>"])
        raise LocalSpeechError(f"Unknown voice {spec}. Voices: {names}")
    return spec


def problem(spec: str) -> str | None:
    """Why this voice cannot speak now and what to do about it, or None."""
    if _ELEVENLABS.fullmatch(spec):
        try:
            _elevenlabs_key()
        except LocalSpeechError as exc:
            return str(exc)
        return None
    if not local_speech.runtime_available():
        return local_speech.NO_RUNTIME
    if not local_speech.installed(spec):
        return f"The voice {spec} is not downloaded. Run: freefall speech-model install {spec}"
    if not shutil.which("espeak-ng"):
        return "Spoken replies need espeak-ng. Install it, for example: sudo apt install espeak-ng"
    return None


def speakable(text: str) -> str:
    """The words of a reply: no Markdown marks, code fences, emoji or raw links."""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[*_`#>|~]+", " ", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) not in ("So", "Cs", "Cf", "Co"))
    return re.sub(r"[ \t]+", " ", text).strip()


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", speakable(text))
    return [p.strip() for p in parts if any(ch.isalnum() for ch in p)]


class Voice:
    def __init__(self, spec: str):
        import numpy as np
        import onnxruntime as ort

        if why := problem(spec):
            raise LocalSpeechError(why)
        folder = local_speech.model_dir(spec)
        config = json.loads((folder / "voice.json").read_text(encoding="utf-8"))
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = min(local_speech.THREADS, os.cpu_count() or 1)
        opts.log_severity_level = 3
        self.np = np
        self.rate = int(config["audio"]["sample_rate"])
        self.ids = config["phoneme_id_map"]
        self.language = config["espeak"]["voice"]
        i = config["inference"]
        self.scales = np.array([i["noise_scale"], i["length_scale"], i["noise_w"]], np.float32)
        self.session = ort.InferenceSession(str(folder / "voice.onnx"), opts, providers=["CPUExecutionProvider"])

    def phonemes(self, sentence: str) -> str:
        """espeak-ng drops punctuation, which the voice needs for its pauses, so each clause goes alone."""
        out = []
        for clause in _CLAUSE.findall(sentence):
            words = clause.rstrip(".!?;:,")
            if not any(ch.isalnum() for ch in words):
                continue
            ipa = subprocess.run(
                ["espeak-ng", "-q", "--ipa", "-v", self.language, "--stdin"],
                input=words,
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            ).stdout
            # "(en)" marks a switch of language inside the text: not a sound.
            ipa = " ".join(re.sub(r"\([a-z-]+\)", "", ipa).split())
            out.append(ipa + clause[len(words) :][:1])
        return unicodedata.normalize("NFD", " ".join(out))

    def speak(self, sentence: str) -> bytes:
        """Mono PCM16 at `rate`."""
        np, ids = self.np, [*self.ids["^"], *self.ids["_"]]
        for ch in self.phonemes(sentence):
            if ch in self.ids:
                ids += [*self.ids[ch], *self.ids["_"]]
        ids += self.ids["$"]
        audio = self.session.run(
            None,
            {
                "input": np.array([ids], np.int64),
                "input_lengths": np.array([len(ids)], np.int64),
                "scales": self.scales,
            },
        )[0].squeeze()
        peak = max(0.01, float(np.abs(audio).max()))
        return (audio / peak * 0.8 * 32767).astype(np.int16).tobytes()


def _elevenlabs_key() -> str:
    key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    path = os.environ.get("FREEFALL_ELEVENLABS_KEY_FILE", "")
    if not key and path:
        try:
            key = Path(path).expanduser().read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            raise LocalSpeechError("The file in FREEFALL_ELEVENLABS_KEY_FILE cannot be read.") from None
    if not key:
        raise LocalSpeechError("An ElevenLabs voice needs ELEVENLABS_API_KEY or FREEFALL_ELEVENLABS_KEY_FILE.")
    return key


class ElevenLabs:
    rate = 22050

    def __init__(self, spec: str, transport: httpx.BaseTransport | None = None):
        self.model = os.environ.get("FREEFALL_ELEVENLABS_MODEL") or "eleven_v4"
        self.path = f"/v1/text-to-speech/{spec.partition(':')[2]}"
        self.http = httpx.Client(
            base_url="https://api.elevenlabs.io",
            headers={"xi-api-key": _elevenlabs_key()},
            timeout=httpx.Timeout(12, connect=4),
            transport=transport,
        )

    def speak(self, sentence: str) -> bytes:
        try:
            r = self.http.post(
                self.path,
                params={"output_format": f"pcm_{self.rate}"},
                json={"text": sentence, "model_id": self.model, "language_code": "pt"},
            )
        except httpx.HTTPError as exc:
            raise LocalSpeechError(f"ElevenLabs did not answer ({type(exc).__name__}).") from None
        if r.status_code != 200:
            raise LocalSpeechError(f"ElevenLabs refused the request (HTTP {r.status_code}).")
        return r.content[: len(r.content) // 2 * 2]


_voices: dict[str, Voice | ElevenLabs] = {}
_lock = threading.Lock()


def load(spec: str | None = None) -> Voice | ElevenLabs:
    with _lock:
        spec = spec or voice_spec()
        if spec not in _voices:
            _voices[spec] = ElevenLabs(spec) if _ELEVENLABS.fullmatch(spec) else Voice(spec)
        return _voices[spec]


def synthesize(text: str) -> Iterator[tuple[bytes, int]]:
    """(PCM16, rate) one sentence at a time, so the first is heard while the rest is made."""
    voice, lines = load(), sentences(text)
    ahead = ThreadPoolExecutor(1)  # makes the next sentence while one is heard
    try:
        job = ahead.submit(voice.speak, lines[0]) if lines else None
        for i, line in enumerate(lines):
            try:
                pcm = job.result()
            except LocalSpeechError as exc:
                if isinstance(voice, Voice) or problem(DEFAULT_VOICE):
                    raise
                print(f"{exc} Using the local voice.", file=sys.stderr, flush=True)
                voice = load(DEFAULT_VOICE)
                pcm = voice.speak(line)
            rate = voice.rate
            if i + 1 < len(lines):
                job = ahead.submit(voice.speak, lines[i + 1])
            yield pcm, rate
    finally:
        ahead.shutdown(wait=False, cancel_futures=True)
