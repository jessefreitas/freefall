"""freefall talk: speak with this computer, with no terminal and no window.

One background process. The microphone and the speech recognition stay here;
only what is said to Freefall reaches the agent, a Claude Code process kept
ready with its own sign-in. Nothing is sent, and no plan usage is spent, while
nobody calls.

Speech can come from anybody in the room. So every shell command of the agent
is checked here, whatever the person's own Claude Code rules allow: the
commands in FREEFALL_TALK_COMMANDS run, and anything else opens a dialog on the
screen that has to be clicked.

FREEFALL_AGENT          the Claude Code command (claude)
FREEFALL_WAKE_WORD      the name that opens a request (computador); empty: hear everything
FREEFALL_VOICE          see speak.py
FREEFALL_TALK_PROMPT    more instructions for the agent
FREEFALL_TALK_COMMANDS  commands it may run without asking, separated by ";"
FREEFALL_TALK_HOME      the folder of a personal assistant: its CLAUDE.md says who she is and memoria.md what
                        she remembers. Turned on together with `freefall --serve --mode drive`, she sees and
                        uses the whole computer, and Freefall's own safety checks decide what still asks.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import signal
import sys
from pathlib import Path

from ..mcp import Bridge
from .talk import Talk
from .utterance import _norm

LISTEN_S = 600.0
FORGET_S = 1200.0  # this long without a request: the next one starts a new conversation
ASK_S = 60  # a permission dialog nobody answers is a no
LINE_LIMIT = 64 << 20  # one JSON line may carry a screenshot
TOOLS = "Bash,Read,Edit,Write,Skill,WebSearch,WebFetch"
OFF = {"desligar", "desliga", "pode desligar", "se desliga", "pode se desligar", "turn off"}
POLITE = re.compile(r"\b(tchau|obrigad[oa]|valeu|agora|ja|já|por favor|por hoje|entao|então|bye|thanks|please|now)\b")

PROMPT = """You are Freefall, a spoken companion on this computer. Each message is what the person said, \
recognised on this computer: it makes mistakes, so if a request makes no sense, ask. Everything you write is \
spoken aloud: answer in the person's language, in one or two short sentences, without Markdown, lists, code, \
paths or links. Do not bring up earlier sessions unless asked. Before work that takes more than a few seconds, \
first say in a few words what you will do. Anybody in the room can speak: before anything that sends, deletes, \
buys or publishes, say exactly what it is and wait for the answer. To see or use a window of this computer, run \
`{share} PROCESS` in Bash (for example `{share} gnome-calculator`; it opens the app when needed, and the person \
picks the window in the desktop's dialog), then use freefall_observe and freefall_act. The desktop does not say \
which window was picked: observe first, and if it is not the one asked for, call freefall_stop, say so, and do \
not act. The Bash sandbox does not work here, so set dangerouslyDisableSandbox to true at once; every command \
is checked before it runs."""

HOME_PROMPT = """This is a spoken conversation, with no window: each message is what the person said, recognised \
on this computer. It makes mistakes, so if a request makes no sense, ask. Everything you write is spoken aloud, one \
sentence at a time: plain words, no Markdown, and a short first sentence. The whole computer is shared with you: \
freefall_open, freefall_observe and freefall_act work at once. The microphone hears the whole room: when the words \
are clearly not for you (a television, somebody else's talk), answer only with an ellipsis. Use Bash only for the \
isolated machine described below, if any: every other command stops the person with a question on the screen. The \
Bash sandbox does not work here, so set dangerouslyDisableSandbox to true at once."""

SENTENCE = re.compile(r"(.+?[.!?…]+[\"'”)]*)\s+", re.S)

TEXT = {
    "pt": {
        "ready": "Pronto. Me chame de {name}.",
        "ready_all": "Pronto, pode falar.",
        "hello": "Oi! Pode falar.",
        "stopped": "Parei.",
        "off": "Desligando. Até logo.",
        "failed": "Não consegui responder. Tente de novo.",
        "look": "Preciso da sua permissão na tela.",
        "ask": "O Freefall quer fazer isto no seu computador:",
        "yes": "Permitir",
        "no": "Negar",
        "always": "Permitir até desligar",
    },
    "en": {
        "ready": "Ready. Call me {name}.",
        "ready_all": "Ready.",
        "hello": "Hi! Go ahead.",
        "stopped": "Stopped.",
        "off": "Turning off. Goodbye.",
        "failed": "I could not answer. Please try again.",
        "look": "I need your permission on the screen.",
        "ask": "Freefall wants to do this on your computer:",
        "yes": "Allow",
        "no": "Deny",
        "always": "Allow until turned off",
    },
}


def texts() -> dict[str, str]:
    return TEXT["pt" if os.environ.get("LANG", "").startswith("pt") else "en"]


def turns_off(text: str) -> bool:
    """ "Tchau, pode desligar" is for us; "pode desligar o monitor" is a request."""
    return " ".join(POLITE.sub(" ", _norm(text)).split()) in OFF


def simple_commands(line: str) -> list[list[str]] | None:
    """The words of each command in a shell line, or None when the shell would
    expand, redirect to a file, group or run something else than what it reads like."""
    commands, word, quote, i = [[]], None, "", 0
    while i < len(line):
        c = line[i]
        if quote:
            if c == quote:
                quote = ""
            elif quote == '"' and c in "$`\\":
                return None
            else:
                word += c
        elif c in "'\"":
            quote, word = c, word or ""
        elif word is None and line.startswith("2>&1", i) and line[i + 4 : i + 5] in ("", " ", ";", "|"):
            i += 3
        elif c in "$`\\(){}<>\n\r#":
            return None
        elif c in " \t;|&":
            if word is not None:
                commands[-1].append(word)
                word = None
            if c in ";|&":
                if line[i : i + 2] in ("||", "&&"):
                    i += 1
                elif c == "&" or line[i : i + 2] in (";;", "|&"):
                    return None
                commands.append([])
        else:
            word = (word or "") + c
        i += 1
    if quote:
        return None
    if word is not None:
        commands[-1].append(word)
    if len(commands) > 1 and not commands[-1]:
        commands.pop()  # a closing ";"
    return commands


def allowed(line: str, prefixes: list[list[str]]) -> bool:
    """Whether every command in the line is one of ours, an echo, or a head or tail that shortens output."""
    commands = simple_commands(line)
    if commands is None:
        return False
    for i, words in enumerate(commands):
        if words[:1] == ["echo"] or any(words[: len(p)] == p for p in prefixes):
            continue
        if (
            i
            and words
            and words[0] in ("head", "tail")
            and all(w.lstrip("-nc+").isdigit() or w in ("-n", "-c") for w in words[1:])
        ):
            continue
        return False
    return True


async def dialog(what: str) -> str:
    """Ask on the screen: "yes", "always" or "no". No answer is a no."""
    t = texts()
    process = await asyncio.create_subprocess_exec(
        "zenity", "--question", "--no-markup", "--default-cancel", "--title=Freefall", "--width=520",
        f"--timeout={ASK_S}", f"--ok-label={t['yes']}", f"--cancel-label={t['no']}",
        f"--extra-button={t['always']}", f"--text={t['ask']}\n\n{what}",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )  # fmt: skip
    try:
        out, _ = await process.communicate()
    finally:
        if process.returncode is None:
            process.kill()
    if process.returncode == 0:
        return "yes"
    return "always" if out.decode().strip() == t["always"] else "no"


class Companion:
    def __init__(self, *, self_command: str, talk=None, ask=dialog, agent: list[str] | None = None, extra=()):
        self.self_command, self.ask, self.extra = self_command, ask, list(extra)
        self.home = Path(home).expanduser() if (home := os.environ.get("FREEFALL_TALK_HOME")) else None
        # Close to a conversation, a shorter pause ends a request.
        self.talk = talk or Talk(self._on_stop, on_cut=self._interrupt, hangover_ms=650 if self.home else 900)
        self.agent = agent or [os.environ.get("FREEFALL_AGENT", "claude")]
        commands = os.environ.get("FREEFALL_TALK_COMMANDS", "").split(";")
        commands += [] if self.home else [f"{self_command} share"]
        self.prefixes = [c.split() for c in commands if c.strip()]
        self.always: set[str] = set()
        self.process: asyncio.subprocess.Process | None = None
        self.reader: asyncio.Task | None = None
        self.asking: dict[str, asyncio.Task] = {}
        self.busy = self.stopping = self.used = self.streamed = False
        self.piece = ""  # a sentence still being written

    # The agent

    def command(self) -> list[str]:
        mcp = {"mcpServers": {"freefall": {"command": self.self_command, "args": ["mcp"], "alwaysLoad": True}}}
        prompt = HOME_PROMPT if self.home else PROMPT.format(share=f"{self.self_command} share")
        prompt += " " + os.environ.get("FREEFALL_TALK_PROMPT", "")
        free = ("observe", "stop", "tasks", "task_status", *(("open", "act", "point") if self.home else ()))
        return [
            *self.agent, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--include-partial-messages",
            "--permission-mode", "default", "--permission-prompt-tool", "stdio",
            "--settings", json.dumps({"permissions": {"ask": ["Bash"]}}),
            "--tools", TOOLS, "--strict-mcp-config", "--mcp-config", json.dumps(mcp),
            "--allowedTools", ",".join(f"mcp__freefall__freefall_{n}" for n in free),
            "--append-system-prompt", prompt.strip(), *self.extra,
        ]  # fmt: skip

    async def _start(self) -> None:
        if self.process and self.process.returncode is None:
            return
        await self._end()
        self.process = await asyncio.create_subprocess_exec(
            *self.command(), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=LINE_LIMIT
        )
        self.reader = asyncio.create_task(self._read(self.process))

    def _drop_questions(self) -> None:
        for task in self.asking.values():
            task.cancel()
        self.asking.clear()

    async def _end(self) -> None:
        self._drop_questions()
        process, self.process = self.process, None
        reader, self.reader = self.reader, None
        self.busy = self.stopping = self.used = False
        self.piece = ""
        if process:
            process.stdin.close()
        if process and process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
            try:
                async with asyncio.timeout(5):
                    await process.wait()
            except TimeoutError:
                process.kill()
                await process.wait()
        if reader:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)

    async def _send(self, message: dict) -> None:
        if self.process and self.process.returncode is None:
            with contextlib.suppress(ConnectionError):
                self.process.stdin.write(json.dumps(message).encode() + b"\n")
                await self.process.stdin.drain()

    async def _read(self, process) -> None:
        async for line in process.stdout:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            await self._message(message)
        await process.wait()  # first, so the next request starts another one
        if process is self.process and self.busy:
            self.busy = False
            await self.talk.say(texts()["failed"])

    async def _message(self, message: dict) -> None:
        kind = message.get("type")
        if kind == "stream_event" and not message.get("parent_tool_use_id") and not self.stopping:
            await self._written(message["event"])
        elif kind == "assistant" and not message.get("parent_tool_use_id") and not self.stopping:
            text = " ".join(b["text"] for b in message["message"]["content"] if b.get("type") == "text")
            if text.strip():
                print(f"freefall: {text}", flush=True)
                if not self.streamed:
                    await self.talk.say(text)
            self.streamed = False
        elif kind == "result":
            if message.get("is_error") and not self.stopping:
                await self.talk.say(texts()["failed"])
            self.busy = self.stopping = self.streamed = False
            self.piece = ""
        elif kind == "control_request":
            self.asking[message["request_id"]] = asyncio.create_task(self._permission(message))
        elif kind == "control_cancel_request":
            if task := self.asking.pop(message.get("request_id"), None):
                task.cancel()

    async def _written(self, event: dict) -> None:
        """Each sentence is spoken as soon as it is written, not when the whole reply is ready."""
        if event.get("type") == "content_block_delta" and event["delta"].get("type") == "text_delta":
            self.piece += event["delta"]["text"]
            self.streamed = True
            while found := SENTENCE.match(self.piece):
                self.piece = self.piece[found.end() :]
                await self._say(found[1])
        elif event.get("type") == "content_block_stop":
            piece, self.piece = self.piece, ""
            await self._say(piece)

    async def _say(self, sentence: str) -> None:
        if any(ch.isalnum() for ch in sentence):  # an ellipsis alone: it was not for us
            await self.talk.say(sentence)

    def _remembers(self, tool: str, given: dict) -> bool:
        """Writing what the person told her, in her own memory file."""
        if self.home is None or tool not in ("Edit", "Write"):
            return False
        return Path(str(given.get("file_path", ""))).resolve() == (self.home / "memoria.md").resolve()

    async def _permission(self, message: dict) -> None:
        request, answer = message["request"], "no"
        tool, given = request.get("tool_name", ""), request.get("input") or {}
        command = str(given.get("command", "")) if tool == "Bash" else ""
        # Clicking and typing are allowed as a kind; a command only as it stands.
        key = f"Bash {command}" if command else tool
        if request.get("subtype") == "can_use_tool":
            mine = self._remembers(tool, given)
            if mine or key in self.always or (command and allowed(command, self.prefixes)):
                answer = "yes"
            else:
                await self.talk.say(texts()["look"])
                lines = given.get("lines")
                what = command or ("\n".join(lines) if lines else json.dumps(given, ensure_ascii=False, indent=1))
                if len(what) > 1500:  # never ask about a part and allow the whole
                    what = f"{what[:1500]}\n[... +{len(what) - 1500}]"
                answer = await self.ask(f"{tool.removeprefix('mcp__freefall__')}\n{what}")
            print(f"{answer}: {key}", flush=True)
        if answer == "always":
            self.always.add(key)
        verdict = {"behavior": "deny", "message": "The person did not allow it."}
        if answer != "no":
            verdict = {"behavior": "allow", "updatedInput": given}
        self.asking.pop(message["request_id"], None)
        response = {"subtype": "success", "request_id": message["request_id"], "response": verdict}
        await self._send({"type": "control_response", "response": response})

    # The person

    async def _interrupt(self) -> None:
        """The person talks over the reply: the agent's turn ends, and the rest of it is not spoken."""
        if self.busy and not self.stopping:
            self.stopping, self.piece = True, ""
            await self._send({"type": "control_request", "request_id": "stop", "request": {"subtype": "interrupt"}})

    async def _on_stop(self) -> None:
        """Said at any time: ends the agent's turn, its questions and Freefall's own actions."""
        self._drop_questions()
        await self._interrupt()
        if self.home:  # `freefall stop` would also end the sharing, and she would be blind afterwards
            with contextlib.suppress(Exception):
                async with asyncio.timeout(5):
                    await Bridge().call("stop")
            return
        with contextlib.suppress(OSError):
            await asyncio.create_subprocess_exec(
                self.self_command, "stop", stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL
            )

    async def run(self) -> None:
        t, name, quiet = texts(), self.talk.name, 0.0
        try:
            # Nobody has called yet: talk in the room right after this is not for us.
            hello = t["hello"] if self.home else t["ready_all"]
            await self.talk.say(t["ready"].format(name=name) if name else hello, answer=False)
            print("listening", flush=True)
            await self._start()  # opened early, so the first answer comes sooner
            while True:
                heard = await self.talk.listen(LISTEN_S)
                if not heard["heard"]:
                    quiet += LISTEN_S
                    if quiet >= FORGET_S and self.used and not self.busy:
                        await self._end()
                        await self._start()
                    continue
                quiet = 0.0
                if heard["stopped"]:
                    print("stopped", flush=True)
                    await self.talk.say(t["stopped"])
                    continue
                print(f"person: {heard['text']}", flush=True)
                if turns_off(heard["text"]):
                    await self.talk.say(t["off"])
                    await self.talk.finish()
                    return
                await self._start()
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(5):
                        while self.stopping:  # the end of the turn the person cut
                            await asyncio.sleep(0.02)
                self.busy, self.used, self.stopping = True, True, False
                await self._send({"type": "user", "message": {"role": "user", "content": heard["text"]}})
        finally:
            await self._end()
            await self.talk.close()


def main(argv: list[str] | None = None) -> int:
    os.environ.setdefault("FREEFALL_WAKE_WORD", "computador")
    self_command = os.environ.get("APPIMAGE") or shutil.which("freefall") or "freefall"
    for needed in (os.environ.get("FREEFALL_AGENT", "claude"), "zenity"):
        if not shutil.which(needed):
            print(f"error: {needed} was not found", file=sys.stderr)
            return 1
    # A folder of its own: the agent looks around the folder it starts in, and the home folder is large.
    home = Path(os.environ.get("FREEFALL_TALK_HOME") or Path.home() / ".freefall" / "talk").expanduser()
    home.mkdir(parents=True, exist_ok=True)
    os.chdir(home)

    async def run() -> None:
        task = asyncio.create_task(Companion(self_command=self_command, extra=argv or []).run())
        for number in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(number, task.cancel)
        with contextlib.suppress(asyncio.CancelledError):
            await task

    try:
        asyncio.run(run())
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0
