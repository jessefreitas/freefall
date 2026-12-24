"""Open an app, a folder of the user's or a web address on a Linux desktop, at
once: no menu to click through, no shell."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

from ..types import ToolSpec

OPEN = ToolSpec(
    "open",
    "Open an app by its name (Chrome, calculator, files, browser) or a web address (https://...). Much faster than "
    "clicking. The window shows up on the screen a moment later.",
    {"type": "object", "properties": {"what": {"type": "string"}}, "required": ["what"]},
)
DIRS = (
    Path.home() / ".local/share/applications",
    Path("/usr/local/share/applications"),
    Path("/usr/share/applications"),
    Path("/var/lib/snapd/desktop/applications"),
    Path("/var/lib/flatpak/exports/share/applications"),
)
BROWSER = {"browser", "navegador", "web browser", "navegador web", "internet", "navegador da web"}
SITE = re.compile(r"(?:https?://)?(?:[\w-]+\.)+[a-z]{2,}(?::\d+)?(?:[/?#]\S*)?", re.I)
FIELDS = {"Name": 0, "GenericName": 1, "Keywords": 2}


def plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return " ".join(re.findall(r"[a-z0-9]+", text))


def entries(dirs=DIRS) -> dict[str, list[list[str]]]:
    """Desktop id -> its names, its generic names and its keywords, in every
    language. The user's own entry hides the system's with the same id."""
    found: dict[str, list[list[str]]] = {}
    hidden = set()
    desktop = set(os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")) - {""}
    for folder in dirs:
        for path in sorted(folder.glob("*.desktop")) if folder.is_dir() else ():
            if path.name in found or path.name in hidden:
                continue
            names: list[list[str]] = [[], [], []]
            try:
                section = path.read_text("utf-8", "replace").split("[Desktop Entry]", 1)[1].split("\n[", 1)[0]
            except (OSError, IndexError):
                continue
            for line in section.splitlines():
                key, _, value = line.partition("=")
                key = key.strip()
                if key in ("NoDisplay", "Hidden") and value.strip().lower() == "true":
                    hidden.add(path.name)
                elif key in ("OnlyShowIn", "NotShowIn"):
                    if bool(desktop & set(value.strip().split(";"))) == (key == "NotShowIn"):
                        hidden.add(path.name)  # another desktop's own tool
                elif (kind := FIELDS.get(key.split("[")[0])) is not None:
                    names[kind] += [plain(v) for v in value.split(";") if plain(v)]
            if path.name not in hidden:
                found[path.name] = names
    return found


def find(what: str, apps: dict[str, list[list[str]]]) -> str | None:
    """The entry whose name fits best: the same name, then all the words in a
    name, then the generic name or a keyword ("calculadora", "navegador")."""
    want = plain(what)
    if not want:
        return None
    ranked = []
    for app, (names, generic, keywords) in apps.items():
        for rank, hit in enumerate(
            (
                want in names,
                want in generic,
                any(set(want.split()) <= set(n.split()) for n in names),
                any(set(want.split()) <= set(n.split()) for n in generic),
                want in keywords,
                plain(app.removesuffix(".desktop").rsplit(".", 1)[-1]) == want,
            )
        ):
            if hit:
                ranked.append((rank, min(map(len, names), default=99), app))
                break
    return min(ranked)[2] if ranked else None


PLACE = ("DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME")


def session_place() -> dict[str, str] | None:
    """Where the user's own session shows its windows and keeps its files. We may
    have been started from a hidden screen, with a profile of its own."""
    try:
        done = subprocess.run(
            ["systemctl", "--user", "show-environment"], capture_output=True, text=True, timeout=2, check=True
        )
    except (OSError, subprocess.SubprocessError):
        return None
    env = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)
    place = {k: env[k] for k in PLACE if env.get(k)}
    return place if place.keys() & {"DISPLAY", "WAYLAND_DISPLAY"} else None


def clean_env() -> dict[str, str]:
    """What an app gets: neither our keys nor the AppImage's libraries, on the user's own screen."""
    ours = re.compile(r"FREEFALL_|.*(?:_KEY|_TOKEN|_SECRET)$|LD_|PYTHON|APPDIR|APPIMAGE|ARGV0|OWD|SSL_CERT")
    env = {k: v for k, v in os.environ.items() if not ours.match(k)}
    if (place := session_place()) is not None:
        env = {k: v for k, v in env.items() if k not in PLACE} | place
    return env


async def run(*command: str) -> tuple[int, str]:
    p = await asyncio.create_subprocess_exec(
        *command,
        env=clean_env(),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(5):
            out = await p.stdout.readline()
            return await p.wait(), out.decode().strip()
    except TimeoutError:
        return 0, ""  # a scope lives as long as the app: it is running


async def focus_window(app: str, names: list[str] | None = None) -> bool:
    """Bring the just-launched window to the front (X11/XWayland via wmctrl).

    Launching alone left the window behind whatever was open, so callers
    saw "ok" and nothing in front. Polls briefly for a matching window;
    returns False on Wayland-only sessions (no DISPLAY) or no match.
    """
    if not os.environ.get("DISPLAY"):
        return False
    wanted = {plain(x) for x in [app.removesuffix(".desktop").rsplit(".", 1)[-1], *(names or [])] if plain(x)}
    for _ in range(20):  # ~4 s
        try:
            p = await asyncio.create_subprocess_exec(
                "wmctrl", "-l", "-x", env=clean_env(), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
            )
            out, _ = await asyncio.wait_for(p.communicate(), timeout=2)
        except (OSError, TimeoutError):
            return False
        for line in out.decode(errors="replace").splitlines():
            parts = line.split(None, 4)
            if len(parts) < 4:
                continue
            wid, cls = parts[0], parts[3].split(".")[0].lower()
            title = parts[4] if len(parts) > 4 else ""
            if any(w and (w in cls or w in plain(title) or cls in w) for w in wanted):
                try:
                    await asyncio.create_subprocess_exec(
                        "wmctrl", "-i", "-a", wid, env=clean_env(),
                        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                    )
                    return True
                except OSError:
                    return False
        await asyncio.sleep(0.2)
    return False


async def open_it(what: str = "", run=run, dirs=DIRS) -> dict:
    what = what.strip()
    # Its own scope: an app opened by voice stays when Freefall is turned off.
    scope = ("systemd-run", "--user", "--scope", "--collect", "--quiet")
    if SITE.fullmatch(what):
        url = what if "://" in what else f"https://{what}"
        if urlsplit(url).username is not None:
            return {"ok": False, "error": "no sign-in data in an address"}
        code, _ = await run(*scope, "xdg-open", url)
        if code != 0:
            return {"ok": False, "opened": url}
        browser, _ = await run("xdg-settings", "get", "default-web-browser")
        focused = await focus_window(browser) if browser else False
        return {"ok": True, "opened": url, "focused": focused}
    apps = entries(dirs)
    app = None
    if plain(what) in BROWSER:
        _, app = await run("xdg-settings", "get", "default-web-browser")
    app = app or find(what, apps)
    if not app:
        # Many entries carry only the English name: the model knows which one is meant.
        known = sorted({names[0] for names, _, _ in apps.values() if names})
        return {"ok": False, "error": f"no app called {what[:60]!r}; open one of these names", "apps": known[:150]}
    code, _ = await run(*scope, "gtk-launch", app)
    if code != 0:
        return {"ok": False, "opened": app.removesuffix(".desktop")}
    names = apps.get(app, [[], [], []])[0] if app in apps else None
    focused = await focus_window(app, names)
    return {"ok": True, "opened": app.removesuffix(".desktop"), "focused": focused}
