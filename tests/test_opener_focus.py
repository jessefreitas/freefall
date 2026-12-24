import asyncio

import pytest

from freefall.cli import _key_vendor
from freefall.config import Config
from freefall.decide import get_decider
from freefall.live import opener


def test_the_default_decider_is_claude_and_can_be_built(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    spec = Config().decider
    assert _key_vendor(spec) == "anthropic"
    assert get_decider(spec, Config()) is not None


@pytest.fixture
def screen(monkeypatch, tmp_path):
    """A pretend X11 screen: `lists` is what each look shows, the last one stays."""
    (tmp_path / "calc.desktop").write_text("[Desktop Entry]\nName=Calculator\nStartupWMClass=Gnome-Calc\n")
    state = {"lists": [""], "raised": [], "dirs": (tmp_path,)}

    async def wmctrl(*args):
        if args[0] == "-l":
            return state["lists"].pop(0) if len(state["lists"]) > 1 else state["lists"][0]
        state["raised"].append(args[-1])
        return ""

    async def sleep(_):
        state["slept"] = state.get("slept", 0) + 1

    monkeypatch.setattr(opener, "wmctrl", wmctrl)
    monkeypatch.setattr(opener.asyncio, "sleep", sleep)
    return state


def open_calculator(screen, code=0):
    async def run(*command):
        return code, ""

    return asyncio.run(opener.open_it("Calculator", run=run, dirs=screen["dirs"]))


CALC = "0x01  0 gnome-calc.Gnome-Calc host Calculator\n"
CALC_2 = "0x02  0 gnome-calc.Gnome-Calc host Calculator\n"
PAGE = "0x09  0 brave.Brave-browser host Calculator online\n"


def test_an_open_app_is_raised(screen):
    screen["lists"] = [CALC + PAGE]
    assert open_calculator(screen) == {"ok": True, "opened": "calc", "focused": True}
    assert screen["raised"] == ["0x01"]


def test_the_new_window_of_an_open_app_is_the_one_raised(screen):
    screen["lists"] = [CALC, CALC_2 + CALC]
    assert open_calculator(screen)["focused"] is True
    assert screen["raised"] == ["0x02"]


def test_another_window_with_the_name_in_its_title_is_left_alone(screen):
    screen["lists"] = [PAGE]
    assert open_calculator(screen)["focused"] is False
    assert screen["raised"] == [] and "slept" not in screen  # nothing to wait for


def test_nothing_is_raised_when_the_launch_fails(screen):
    screen["lists"] = [CALC]
    assert open_calculator(screen, code=1) == {"ok": False, "opened": "calc"}
    assert screen["raised"] == []


def test_classes_with_dots_match(screen):
    screen["lists"] = ["0x07  0 org.gnome.Files.org.gnome.Files host Home\n"]
    assert asyncio.run(opener.windows(opener.window_classes("org.gnome.Files.desktop", ()))) == ["0x07"]


def test_no_screen_is_no_error(monkeypatch):
    monkeypatch.setattr(opener, "clean_env", lambda: {})
    assert asyncio.run(opener.wmctrl("-l", "-x")) is None
