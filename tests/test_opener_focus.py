import asyncio
from pathlib import Path

from freefall.config import Config
from freefall.live import opener


def test_default_decider_is_claude_not_openai():
    assert Config().decider == "anthropic:claude-haiku-5-5"
    assert Config().provider.startswith("anthropic") or "claude" in Config().provider


def test_open_focuses_window(monkeypatch):
    seen = {}

    async def fake_run(*command, **kw):
        seen["launch"] = command
        return 0, ""

    async def fake_focus(app, names=None):
        seen["focus"] = (app, names)
        return True

    monkeypatch.setattr(opener, "focus_window", fake_focus)
    result = asyncio.run(opener.open_it("calculator", run=fake_run, dirs=(Path("/nonexistent"),)))
    # No desktop entries in the fake dir: focus must not be claimed.
    assert result["ok"] is False


def test_open_with_entry_focuses(monkeypatch, tmp_path):
    entry = tmp_path / "org.gnomeCalculator.desktop"
    entry.write_text(
        "[Desktop Entry]\nName=Calculator\nGenericName=Calculator\n"
        "Exec=gnome-calculator\nType=Application\n"
    )

    async def fake_run(*command, **kw):
        return 0, ""

    async def fake_focus(app, names=None):
        return True

    monkeypatch.setattr(opener, "focus_window", fake_focus)
    result = asyncio.run(opener.open_it("Calculator", run=fake_run, dirs=(tmp_path,)))
    assert result == {"ok": True, "opened": "org.gnomeCalculator", "focused": True}
