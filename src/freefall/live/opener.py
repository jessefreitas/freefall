"""Open an app, a folder of the user's or a web address on a Linux desktop, at
once: no menu to click through, no shell."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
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
# Browsers that open a window of their own when asked (--new-window), by program name, and where
# the ones with a profile picker keep their profiles.
BROWSERS = {
    "google-chrome": ".config/google-chrome",
    "google-chrome-stable": ".config/google-chrome",
    "chromium": ".config/chromium",
    "chromium-browser": ".config/chromium",
    "brave": ".config/BraveSoftware/Brave-Browser",
    "brave-browser": ".config/BraveSoftware/Brave-Browser",
    "brave-browser-stable": ".config/BraveSoftware/Brave-Browser",
    "microsoft-edge": ".config/microsoft-edge",
    "microsoft-edge-stable": ".config/microsoft-edge",
    "vivaldi": ".config/vivaldi",
    "vivaldi-stable": ".config/vivaldi",
    "firefox": None,
    "firefox-esr": None,
    "librewolf": None,
}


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


async def wmctrl(*args: str) -> str | None:
    """What wmctrl prints, or None: not installed, no X11 screen, or refused."""
    env = clean_env()
    if not env.get("DISPLAY"):
        return None
    try:
        p = await asyncio.create_subprocess_exec(
            "wmctrl", *args, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )
    except OSError:
        return None
    try:
        async with asyncio.timeout(2):
            out, _ = await p.communicate()
    except TimeoutError:
        p.kill()
        await p.wait()
        return None
    return out.decode(errors="replace") if p.returncode == 0 else None


def window_classes(app: str, dirs=DIRS) -> set[str]:
    """The window classes an app's entry stands for: what it declares, or its id."""
    name = app.removesuffix(".desktop").lower()
    classes = {name, name.rsplit(".", 1)[-1]}
    for folder in dirs:
        try:
            text = (folder / app).read_text("utf-8", "replace")
        except OSError:
            continue
        if found := re.search(r"^StartupWMClass\s*=\s*(\S.*?)\s*$", text, re.M):
            classes.add(found[1].lower())
        break
    return classes


async def windows(classes: set[str]) -> list[str]:
    """The ids of the open windows of these classes. By class and never by title:
    a page about the calculator is not the calculator."""
    ids = []
    for line in (await wmctrl("-l", "-x") or "").splitlines():
        parts = line.split(None, 3)
        if len(parts) > 2:
            shown = parts[2].lower()  # "instance.Class", and either may have dots
            if any(shown.startswith(f"{c}.") or shown.endswith(f".{c}") for c in classes):
                ids.append(parts[0])
    return ids


async def focus_window(classes: set[str], before: list[str]) -> bool:
    """Bring an app that was already open to the front; True only if it was asked to.

    The desktop itself shows a new window in front. An app that was running may
    answer in a window left behind, so its new window, or else its latest one, is
    raised. Only X11 windows can be: GNOME lets nobody raise a Wayland one, and
    then there is nothing to wait for.
    """
    if not before:
        return False
    new: list[str] = []
    for _ in range(5):  # ~1 s for a running app to open another window
        await asyncio.sleep(0.2)
        now = await windows(classes)
        if new := [w for w in now if w not in before]:
            break
    target = (new or now or [None])[-1]
    return target is not None and await wmctrl("-i", "-a", target) is not None


def browser_command(app: str, dirs=DIRS, home: Path | None = None) -> tuple[list[str], bool] | None:
    """How to start a known browser by itself, and whether a profile was named.

    A link handed to a browser that is already open lands in a tab of a window that may be behind
    another, or on another screen: nothing shows. Its own new window comes to the front. And a
    browser with several profiles opens on a picker: the profile used last is named, as a person
    would pick it."""
    for folder in dirs:
        try:
            text = (folder / app).read_text("utf-8", "replace")
        except OSError:
            continue
        try:
            found = re.search(r"^Exec\s*=\s*(.+)$", text, re.M)
            words = [w for w in shlex.split(found[1]) if not w.startswith("%")] if found else []
        except ValueError:
            return None
        if not words or Path(words[0]).name not in BROWSERS:
            return None
        profiles = BROWSERS[Path(words[0]).name]
        try:
            state = json.loads(((home or Path.home()) / profiles / "Local State").read_text("utf-8"))["profile"]
            last = state["last_used"]
            if len(state["info_cache"]) > 1 and re.fullmatch(r"[\w ]+", last):
                return [*words, f"--profile-directory={last}"], True
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return words, False
    return None


async def launch(run, command, opened: str, app: str, dirs) -> dict:
    classes = window_classes(app, dirs) if app else set()
    before = await windows(classes) if classes else []
    code, _ = await run(*command)
    if code != 0:
        return {"ok": False, "opened": opened}
    return {"ok": True, "opened": opened, "focused": await focus_window(classes, before)}


async def open_it(what: str = "", run=run, dirs=DIRS, home: Path | None = None) -> dict:
    what = what.strip()
    # Its own scope: an app opened by voice stays when Freefall is turned off.
    scope = ("systemd-run", "--user", "--scope", "--collect", "--quiet")
    if SITE.fullmatch(what):
        url = what if "://" in what else f"https://{what}"
        if urlsplit(url).username is not None:
            return {"ok": False, "error": "no sign-in data in an address"}
        _, browser = await run("xdg-settings", "get", "default-web-browser")
        own = browser_command(browser, dirs, home) if browser else None
        command = (*own[0], "--new-window", url) if own else ("xdg-open", url)
        return await launch(run, (*scope, *command), url, browser, dirs)
    apps = entries(dirs)
    app = None
    if plain(what) in BROWSER:
        _, app = await run("xdg-settings", "get", "default-web-browser")
    app = app or find(what, apps)
    if not app:
        # Many entries carry only the English name: the model knows which one is meant.
        known = sorted({names[0] for names, _, _ in apps.values() if names})
        return {"ok": False, "error": f"no app called {what[:60]!r}; open one of these names", "apps": known[:150]}
    own = browser_command(app, dirs, home)
    command = own[0] if own and own[1] else ("gtk-launch", app)
    return await launch(run, (*scope, *command), app.removesuffix(".desktop"), app, dirs)
