import array
import asyncio
import json
import math

import httpx
import pytest

from freefall.audio import speak
from freefall.audio.talk import Talk, addressed
from freefall.mcp import build

RATE = 16000


def tone(ms, amp=9000):
    return array.array("h", (int(amp * math.sin(i * 0.3)) for i in range(RATE * ms // 1000))).tobytes()


class Devices:
    """A microphone fed by the test, and a speaker that takes `play_s` a sentence."""

    def __init__(self, full_duplex=True, play_s=0.0):
        self.full_duplex, self.play_s = full_duplex, play_s
        self.sound: asyncio.Queue[bytes] = asyncio.Queue()
        self.played, self.cut, self.opened, self.closed = [], 0, 0, 0
        self._hush = asyncio.Event()

    async def open(self):
        self.opened += 1

    async def close(self):
        self.closed += 1

    async def microphone(self):
        while True:
            pcm = await self.sound.get()
            for i in range(0, len(pcm), 960):
                yield pcm[i : i + 960], RATE
                await asyncio.sleep(0)

    def hears(self, ms=800):
        self.sound.put_nowait(tone(400, 0) + tone(ms) + tone(1200, 0))

    async def play(self, pcm, rate):
        self._hush.clear()
        self.played.append(pcm)
        try:
            await asyncio.wait_for(self._hush.wait(), self.play_s)
            self.cut += 1
        except TimeoutError:
            pass

    def hush(self):
        self._hush.set()


class STT:
    def __init__(self, *said):
        self.said = list(said)

    async def transcribe(self, pcm, rate):
        return self.said.pop(0)


def sentences(text):
    for s in speak.sentences(text):
        yield s.encode(), RATE


def conversation(body, *said, name="computador", **dev):
    async def run():
        stops = []

        async def on_stop():
            stops.append(True)

        devices = Devices(**dev)
        talk = Talk(on_stop, name=name, devices=devices, stt=STT(*said), synthesize=sentences)
        try:
            await body(talk, devices, stops)
        finally:
            await talk.close()
        assert devices.closed >= 1

    asyncio.run(run())


@pytest.mark.parametrize(
    "text,want",
    [
        ("Computador, abre o terminal.", "abre o terminal."),
        ("Ei, computador! Abre o terminal.", "Abre o terminal."),
        ("Computador.", ""),
        ("Eu comprei um computador novo ontem", None),
        ("Preciso que tu revise isso.", None),
    ],
)
def test_the_name_opens_a_request(text, want):
    assert addressed(text, "Computador") == want


def test_other_talk_in_the_room_never_reaches_the_agent():
    async def body(talk, dev, _):
        await talk.start()
        dev.hears()
        dev.hears()
        assert (await talk.listen(3))["text"] == "abre o terminal"
        assert talk.stt.said == [] and talk.heard.empty()

    conversation(body, "preciso que tu revise isso", "computador, abre o terminal")


def test_after_a_reply_no_name_is_needed():
    async def body(talk, dev, _):
        await talk.say("Qual pasta?")
        assert not (await talk.listen(0.2))["heard"]
        dev.hears()
        assert (await talk.listen(3))["text"] == "a de documentos"

    conversation(body, "a de documentos")


def test_the_follow_up_window_closes():
    now = [0.0]

    async def body(talk, dev, _):
        talk.clock = lambda: now[0]
        await talk.say("Pronto.")
        while not dev.played or talk.speaking:
            await asyncio.sleep(0.01)
        now[0] += 60
        dev.hears()
        while talk.stt.said:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        assert talk.heard.empty()

    conversation(body, "a de documentos")


def test_talking_over_a_reply_cuts_it_and_is_heard():
    async def body(talk, dev, _):
        await talk.say("Primeira frase longa. Segunda frase. Terceira frase.")
        while not dev.played:
            await asyncio.sleep(0.01)
        dev.hears(1500)
        got = await talk.listen(3)
        assert got == {"heard": True, "text": "não, a outra pasta", "stopped": False, "interrupted": True}
        assert dev.cut == 1 and len(dev.played) == 1

    conversation(body, "não, a", "não, a outra pasta", play_s=5)


def test_its_own_voice_leaking_into_the_microphone_is_not_an_interruption():
    async def body(talk, dev, _):
        await talk.say("Abri o navegador e encontrei três resultados.")
        while not dev.played:
            await asyncio.sleep(0.01)
        dev.hears(1500)
        assert not (await talk.listen(0.3))["heard"]
        assert dev.cut == 0 and talk.stt.said == []

    conversation(body, "abri o navegador", "abri o navegador", "abri o navegador encontrei", play_s=0.6)


def test_without_echo_cancelling_it_does_not_listen_to_itself():
    async def body(talk, dev, _):
        await talk.say("Uma frase.")
        while not dev.played:
            await asyncio.sleep(0.01)
        dev.hears(1500)
        await asyncio.sleep(0.2)
        assert dev.cut == 0 and talk.stt.said == ["eco"]

    conversation(body, "eco", play_s=0.6, full_duplex=False)


def test_stop_needs_no_name_and_works_while_the_agent_is_busy():
    async def body(talk, dev, stops):
        await talk.start()
        dev.hears()
        while not stops:
            await asyncio.sleep(0.01)
        assert (await talk.listen(1))["stopped"] is True

    conversation(body, "Pare!")


def test_the_microphone_closes_when_nobody_asks_to_listen():
    now = [0.0]

    async def body(talk, dev, _):
        talk.clock = lambda: now[0]
        await talk.start()
        now[0] = 1000.0
        dev.hears()
        await asyncio.wait_for(talk.tasks[0], 2)
        assert talk.stt.said == ["segredo"]

    conversation(body, "segredo")


def test_only_the_name_waits_for_the_request():
    async def body(talk, dev, _):
        await talk.start()
        dev.hears()
        dev.hears()
        assert (await talk.listen(3))["text"] == "abre o terminal"

    conversation(body, "Computador?", "abre o terminal")


def test_a_reply_is_spoken_as_words():
    assert speak.sentences("**Pronto!** Veja [a pasta](file:///x) 🎉\n- `ls` ok https://a.b/c") == [
        "Pronto!",
        "Veja a pasta",
        "- ls ok",
    ]


def test_an_elevenlabs_voice_and_the_local_one_when_it_fails(monkeypatch, capsys):
    spec, asked = "elevenlabs:abcdefgh1234", []

    def answer(request):
        asked.append(request)
        return httpx.Response(200 if len(asked) == 1 else 401, content=b"\x01\x00" * 50)

    class Local(speak.Voice):
        rate = 16000

        def __init__(self):
            pass

        def speak(self, sentence):
            return sentence.encode()

    monkeypatch.setenv("FREEFALL_VOICE", spec)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    monkeypatch.delenv("FREEFALL_ELEVENLABS_KEY_FILE", raising=False)
    assert "ELEVENLABS_API_KEY" in speak.problem(speak.voice_spec())
    monkeypatch.setenv("ELEVENLABS_API_KEY", "not-a-real-key")
    assert speak.problem(spec) is None
    voice = speak.ElevenLabs(spec, httpx.MockTransport(answer))
    monkeypatch.setattr(speak, "_voices", {spec: voice, speak.DEFAULT_VOICE: Local()})
    monkeypatch.setattr(speak.local_speech, "installed", lambda _: True)
    monkeypatch.setattr(speak.local_speech, "runtime_available", lambda: True)
    monkeypatch.setattr(speak.shutil, "which", lambda _: "/usr/bin/espeak-ng")
    parts = list(speak.synthesize("Pronto. Abri a pasta. Mais alguma coisa?"))
    assert parts == [(b"\x01\x00" * 50, 22050), (b"Abri a pasta.", 16000), (b"Mais alguma coisa?", 16000)]
    assert asked[0].headers["xi-api-key"] == "not-a-real-key" and "abcdefgh1234" in str(asked[0].url)
    assert "not-a-real-key" not in capsys.readouterr().err
    monkeypatch.setenv("FREEFALL_VOICE", "elevenlabs:../x")
    with pytest.raises(speak.LocalSpeechError):
        speak.voice_spec()


def test_tools():
    class Fake:
        def __init__(self):
            self.log = []

        async def say(self, text):
            self.log.append(("say", text))

        async def listen(self, wait_s):
            self.log.append(("listen", wait_s))
            return {"heard": True, "text": "oi", "stopped": False, "interrupted": False}

        async def finish(self):
            self.log.append(("finish",))

        async def close(self):
            pass

    async def run():
        fake = Fake()
        m = build(talk=fake)
        got = await m.call_tool("freefall_listen", {"reply": "Olá", "wait_seconds": 5})
        assert json.loads(got[0].text)["text"] == "oi"
        await m.call_tool("freefall_say", {"text": "Abrindo"})
        await m.call_tool("freefall_hang_up", {})
        assert fake.log == [("say", "Olá"), ("listen", 5.0), ("say", "Abrindo"), ("finish",)]
        names = {t.name for t in await build(http=True).list_tools()}
        assert not names & {"freefall_listen", "freefall_say", "freefall_hang_up"}

    asyncio.run(run())
