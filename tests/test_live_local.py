"""Live mode through this computer's own microphone and speaker: the talk, the
name and memory, and opening apps. Offline: fake model, fake sound server."""

import asyncio
import functools
import json
import stat

import pytest

from freefall.audio import live_local
from freefall.audio.live_local import LiveAudio
from freefall.config import Config
from freefall.live import opener
from freefall.live.base import LiveEvent
from freefall.live.opener import clean_env, entries, find, open_it
from freefall.live.persona import Persona
from freefall.server.session import Session


def in_loop(f):
    @functools.wraps(f)
    def test(*args, **kw):
        asyncio.run(f(*args, **kw))

    return test


class Pipe:
    def __init__(self):
        self.got = b""

    def write(self, pcm):
        self.got += pcm

    async def drain(self):
        await asyncio.sleep(0)


class Player:
    def __init__(self):
        self.stdin, self.returncode = Pipe(), None


class Sound:
    full_duplex = True

    def __init__(self, heard=()):
        self.heard, self.players, self.hushed, self.closed = list(heard), [], 0, False

    async def open(self):
        pass

    async def close(self):
        self.closed = True

    async def microphone(self):
        while True:
            yield (self.heard.pop(0) if self.heard else b"\0" * 960), 16000
            await asyncio.sleep(0.005)

    async def stream(self, rate):
        assert rate == 24000
        self.players.append(Player())
        return self.players[-1]

    def hush(self):
        self.hushed += 1


async def until(check, s=3):
    async with asyncio.timeout(s):
        while not check():
            await asyncio.sleep(0.01)


@pytest.fixture
def talk(monkeypatch, tmp_path):
    monkeypatch.setattr(live_local, "problem", lambda: None)
    session = Session(Config(live_provider="fake:demo", grounder=""))
    session.local, session.mode = True, "drive"
    audio = LiveAudio(session, devices=Sound(), persona=Persona(tmp_path / "me.json"))
    session.live_audio = audio
    return session, audio


@in_loop
async def test_it_hears_speaks_and_goes_quiet_when_talked_over(talk):
    s, audio = talk
    s.live_audio_task = asyncio.create_task(audio.run())
    await until(lambda: s.live is not None)
    live = s.live
    await until(lambda: live.metrics.audio_s > 0.05)
    assert live.persona is audio.persona and live.opener is open_it

    await live._on_event(LiveEvent("audio_out", audio=b"\1\0" * 2400))
    await until(lambda: audio.devices.players and len(audio.devices.players[0].stdin.got) == 4800)
    await live._on_event(LiveEvent("interrupted"))
    assert audio.devices.hushed == 1 and audio.voice.empty()
    await live._on_event(LiveEvent("audio_out", audio=b"\2\0" * 10))
    await until(lambda: len(audio.devices.players) == 2)  # the next reply is heard again

    await s.close()
    assert audio.devices.closed and s.live is None


@in_loop
async def test_a_dropped_connection_starts_again(talk):
    s, audio = talk
    s.live_audio_task = asyncio.create_task(audio.run())
    await until(lambda: s.live is not None)
    first = s.live
    await s.live_stop(disconnected=True)
    await until(lambda: s.live is not None and s.live is not first)
    await s.close()


@in_loop
async def test_without_a_key_it_stops_trying_and_says_why(talk, monkeypatch, capsys):
    s, audio = talk
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    s.cfg.live_provider = "gemini-live:gemini-live-1"
    real = asyncio.sleep
    monkeypatch.setattr(live_local.asyncio, "sleep", lambda t: real(0))
    await asyncio.wait_for(audio.run(), 5)
    assert "live: off (" in capsys.readouterr().err and s.live is None


@in_loop
async def test_only_the_app_that_started_the_brain_opens_the_microphone(monkeypatch):
    monkeypatch.setenv("FREEFALL_LIVE_LOCAL", "1")
    s = Session(Config(live_provider="fake:demo"))
    s.platform = "linux"
    s.live_here()
    assert s.live_audio is None


def test_names_and_notes_are_kept_for_the_next_talk(tmp_path):
    p = Persona(tmp_path / "x" / "me.json")
    first = p.prompt()
    assert "ask early what to call them" in first and "ask what they would like to call you" in first
    assert p.remember("your_name", "Prime")["ok"] and p.remember("person_name", "Ana")["ok"]
    for i in range(50):
        p.remember("note", f"note {i}")
    p.remember("forget", "note 49")
    again = Persona(p.path)
    text = again.prompt()
    assert "Who you are: Prime" in text and "called Ana" in text and "ask early" not in text
    assert "- note 48" in text and "note 49" not in text and "- note 3\n" not in text
    assert stat.S_IMODE(p.path.stat().st_mode) == 0o600
    assert not p.remember("system", "x")["ok"] and not p.remember("note", "  ")["ok"]
    p.path.write_text("not json")
    assert p.load()["notes"] == []
    p.path.write_text(json.dumps(["a"]))
    assert p.load()["your_name"] == ""


@pytest.fixture
def apps(tmp_path):
    def app(name, *lines):
        (tmp_path / f"{name}.desktop").write_text(
            "[Desktop Entry]\n" + "\n".join(lines) + "\n[Desktop Action x]\nName=Other\n"
        )

    app("google-chrome", "Name=Google Chrome", "GenericName=Web Browser", "GenericName[pt_BR]=Navegador da Internet")
    app("org.gnome.Calculator", "Name=Calculator", "Name[pt_BR]=Calculadora", "Keywords=math;")
    app("chrome-app", "Name=Google Chrome Remote Desktop")
    app("kde-only", "Name=Tuner", "OnlyShowIn=KDE;")
    app("hidden", "Name=Secret", "NoDisplay=true")
    return [tmp_path]


def test_an_app_is_found_by_the_name_people_say(apps, monkeypatch):
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "ubuntu:GNOME")
    e = entries(apps)
    assert find("Chrome", e) == "google-chrome.desktop"
    assert find("calculadora", e) == "org.gnome.Calculator.desktop"
    assert find("Navegador da Internet", e) == "google-chrome.desktop"
    assert find("tuner", e) is None
    assert find("secret", e) is None and find("other", e) is None and find("  ", e) is None


@in_loop
async def test_open_runs_only_an_installed_app_or_a_web_address(apps, monkeypatch):
    ran = []

    async def no_windows(*args):
        return ""

    monkeypatch.setattr(opener, "wmctrl", no_windows)  # never the real screen

    async def run(*command):
        ran.append(command)
        return (0, "google-chrome.desktop") if command[0] == "xdg-settings" else (0, "")

    assert (await open_it("navegador", run, apps))["opened"] == "google-chrome"
    assert ran[-1][-2:] == ("gtk-launch", "google-chrome.desktop")
    assert (await open_it("youtube.com", run, apps))["opened"] == "https://youtube.com"
    assert ran[-1][-2:] == ("xdg-open", "https://youtube.com")
    ran.clear()
    assert "calculator" in (await open_it("calculette", run, apps))["apps"]
    for bad in ("file:///etc/passwd", "javascript:alert(1)", "https://a:b@x.com", "rm -rf /", "--help", ""):
        assert not (await open_it(bad, run, apps))["ok"], bad
    assert ran == []


def test_an_app_gets_none_of_our_keys(monkeypatch):
    for k in ("GEMINI_API_KEY", "FREEFALL_PROVIDER", "LD_LIBRARY_PATH", "PYTHONHOME", "APPDIR"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    env = clean_env()
    assert env["WAYLAND_DISPLAY"] == "wayland-0" and not {"GEMINI_API_KEY", "LD_LIBRARY_PATH", "APPDIR"} & set(env)


@in_loop
async def test_opening_needs_drive(talk):
    s, audio = talk
    s.live_audio_task = asyncio.create_task(audio.run())
    await until(lambda: s.live is not None)
    s.mode = "guide"
    assert not (await s.live.tool_open("calculator"))["ok"]
    assert opener.OPEN.name == "open"
    await s.close()


@in_loop
async def test_another_agent_opens_apps_only_while_the_whole_computer_is_shared(monkeypatch):
    opened = []

    async def open_it(what):
        opened.append(what)
        return {"ok": True}

    monkeypatch.setattr(opener, "open_it", open_it)
    s = Session(Config())
    s.platform, s.mode = "linux", "background"
    with pytest.raises(ValueError):
        await s.call("open", what="Chrome")
    assert opened == []
    monkeypatch.setattr(s, "validate_mode", lambda mode: None)
    s.mode = "drive"
    assert await s.call("open", what="Chrome") == {"ok": True} and opened == ["Chrome"]


def test_an_app_opens_on_the_users_screen_even_when_we_run_on_a_hidden_one(monkeypatch):
    from freefall.live import opener

    monkeypatch.setenv("DISPLAY", ":77")
    monkeypatch.setenv("XDG_CONFIG_HOME", "/hidden/config")
    monkeypatch.setattr(opener, "session_place", lambda: {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"})
    env = opener.clean_env()
    assert (env["DISPLAY"], env["WAYLAND_DISPLAY"]) == (":0", "wayland-0") and "XDG_CONFIG_HOME" not in env
    monkeypatch.setattr(opener, "session_place", lambda: None)
    assert opener.clean_env()["DISPLAY"] == ":77"
