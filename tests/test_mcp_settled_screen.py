"""freefall_act and freefall_open answer with the screen once it stopped changing.

A caller that got a half-drawn screen looked again, and each look is a whole turn of its
model: seconds. So the tool waits, for as long as the screen moves and no longer.
"""

import asyncio
import json

import pytest

from freefall import mcp
from freefall.live import opener
from freefall.mcp import build


def frame(seq, size=1000):
    return {"seq": seq, "jpeg": "x" * size, "label": "Listening", "mode": "drive", "tasks": []}


@pytest.fixture
def clock(monkeypatch):
    """Time that only passes when the tool sleeps."""
    now = [0.0]

    async def sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr(mcp.asyncio, "sleep", sleep)
    monkeypatch.setattr(mcp.time, "monotonic", lambda: now[0])
    return now


class Bridge:
    """`looks` is what each observe shows; the last one stays."""

    def __init__(self, looks, opened=None):
        self.looks, self.opened, self.calls = list(looks), opened or {"ok": True, "opened": "calc"}, []
        self.asked = []

    async def call(self, op, **args):
        self.calls.append(op)
        self.asked.append(args)
        if op == "observe":
            return dict(self.looks.pop(0) if len(self.looks) > 1 else self.looks[0])
        return self.opened if op == "open" else ["click 2 3 (ok)"]


def call(bridge, tool, **args):
    async def run():
        result = await build(bridge).call_tool(tool, args)
        return result[0] if isinstance(result, tuple) else result

    return asyncio.run(run())


def shown(blocks):
    """The frame number of the picture in the answer."""
    assert blocks[-1].type == "image"
    return json.loads(blocks[-2].text)["seq"]


def test_a_click_that_moves_nothing_is_answered_at_once(clock):
    bridge = Bridge([frame(1), frame(2, 1001)])
    blocks = call(bridge, "freefall_act", lines=["click 2 3"], purpose="Calculator: key 7")
    assert blocks[0].text == "click 2 3 (ok)" and shown(blocks) == 2
    assert bridge.calls == ["observe", "act", "observe"] and clock[0] == 0


def test_the_look_after_an_action_is_at_a_frame_from_after_it(clock):
    """The newest frame may be from before the click: the brain is asked for one from after (first day
    by voice: seven clicks on the calculator, and the picture in the answer still showed it empty)."""
    bridge = Bridge([frame(1), frame(2, 1001)])
    call(bridge, "freefall_act", lines=["click 2 3"], purpose="Calculator: key 7")
    assert bridge.asked[0] == {} and bridge.asked[2] == {"after_act": mcp.SETTLE_S}


def test_a_page_that_loads_is_shown_once_it_rests(clock):
    bridge = Bridge([frame(1), frame(2, 2000), frame(3, 3000), frame(4, 3001)])
    assert shown(call(bridge, "freefall_act", lines=["click 2 3"], purpose="Chrome: open the link")) == 4


def test_no_new_frame_means_the_screen_is_still(clock):
    bridge = Bridge([frame(1), frame(2, 2000)])
    assert shown(call(bridge, "freefall_act", lines=["click 2 3"], purpose="Calculator: key 7")) == 2
    assert mcp.FRAME_S <= clock[0] < mcp.SETTLE_MAX_S


def test_a_screen_that_never_rests_is_shown_anyway(clock):
    bridge = Bridge([frame(n, 1000 * n) for n in range(1, 60)])
    call(bridge, "freefall_act", lines=["click 2 3"], purpose="Video: play")
    assert clock[0] <= mcp.SETTLE_MAX_S + 0.2


def test_the_picture_can_be_left_out(clock):
    bridge = Bridge([frame(1)])
    call(bridge, "freefall_act", lines=["click 2 3"], purpose="Calculator: key 7", look=False)
    assert bridge.calls == ["act"]


def test_open_answers_with_the_window_on_the_screen(clock):
    """The window is not there yet at the first look: the tool waits for it."""
    bridge = Bridge([frame(1), frame(1), frame(1), frame(2, 4000), frame(3, 4001)])
    blocks = call(bridge, "freefall_open", what="calculator")
    assert json.loads(blocks[0].text) == {"ok": True, "opened": "calc"} and shown(blocks) == 3
    assert all(asked == {} or "what" in asked for asked in bridge.asked)  # no input was sent: nothing to wait past


def test_open_gives_up_on_a_window_that_never_shows(clock):
    bridge = Bridge([frame(1)])
    assert shown(call(bridge, "freefall_open", what="calculator")) == 1
    assert clock[0] <= mcp.OPEN_MAX_S + 0.2


def test_an_unknown_app_gets_the_names_and_no_picture(clock):
    bridge = Bridge([frame(1)], opened={"ok": False, "error": "no app called 'x'", "apps": ["calculator"]})
    blocks = call(bridge, "freefall_open", what="x")
    assert all(b.type == "text" for b in blocks) and "calculator" in blocks[0].text


@pytest.fixture
def browsers(tmp_path, monkeypatch):
    for name, program in (("brave", "brave-browser-stable"), ("chrome", "google-chrome-stable")):
        (tmp_path / f"{name}.desktop").write_text(f"[Desktop Entry]\nName={name.title()}\nExec=/usr/bin/{program} %U\n")
    (tmp_path / "odd.desktop").write_text("[Desktop Entry]\nName=Odd\nExec=env X=1 /opt/odd/browser %u\n")
    profiles = tmp_path / ".config/google-chrome"
    profiles.mkdir(parents=True)
    (profiles / "Local State").write_text(
        json.dumps({"profile": {"last_used": "Profile 3", "info_cache": {"Default": {}, "Profile 3": {}}}})
    )

    async def no_windows(*args):
        return None

    monkeypatch.setattr(opener, "wmctrl", no_windows)
    return tmp_path


def opened(browsers, what, default):
    ran = []

    async def run(*command):
        ran.append(command)
        return 0, default if command[0] == "xdg-settings" else ""

    result = asyncio.run(opener.open_it(what, run, (browsers,), browsers))
    assert result["ok"]
    return ran[-1][5:]  # after the systemd-run scope


def test_a_site_opens_in_a_window_of_its_own(browsers):
    """A tab in a browser window that is behind another shows nothing."""
    assert opened(browsers, "cardgames.io/checkers", "brave.desktop") == (
        "/usr/bin/brave-browser-stable",
        "--new-window",
        "https://cardgames.io/checkers",
    )


def test_a_browser_with_several_profiles_opens_on_the_one_used_last(browsers):
    """Not on the profile picker."""
    assert opened(browsers, "example.com", "chrome.desktop") == (
        "/usr/bin/google-chrome-stable",
        "--profile-directory=Profile 3",
        "--new-window",
        "https://example.com",
    )
    chrome = ("/usr/bin/google-chrome-stable", "--profile-directory=Profile 3")
    assert opened(browsers, "chrome", "brave.desktop") == chrome


def test_an_unknown_browser_gets_the_link_the_usual_way(browsers):
    assert opened(browsers, "example.com", "odd.desktop") == ("xdg-open", "https://example.com")
    assert opened(browsers, "brave", "odd.desktop") == ("gtk-launch", "brave.desktop")
