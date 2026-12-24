import asyncio
import sys

import pytest

from freefall.audio import companion
from freefall.audio.companion import Companion, allowed

# Stands in for `claude -p --input-format stream-json`: answers what it is told, or asks to run it.
AGENT = """
import json, sys
def out(**m): print(json.dumps(m), flush=True)
def says(t): out(type="assistant", message={"content": [{"type": "text", "text": t}]})
for line in sys.stdin:
    m = json.loads(line)
    if m["type"] == "user":
        text = m["message"]["content"]
        if text.startswith("run "):
            out(type="control_request", request_id=text, request={"subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": text[4:]}})
        elif text == "work":
            says("working")
        elif text == "crash":
            sys.exit(3)
        else:
            says("you said " + text); out(type="result", is_error=False)
    elif m["type"] == "control_response":
        says(m["response"]["response"]["behavior"]); out(type="result", is_error=False)
    elif m["type"] == "control_request":
        says("late words"); out(type="result", is_error=True)
"""


class Talk:
    name = "computador"

    def __init__(self):
        self.heard, self.said, self.closed = asyncio.Queue(), asyncio.Queue(), 0

    async def say(self, text, *, answer=True):
        self.said.put_nowait(text)

    async def listen(self, wait_s):
        try:
            async with asyncio.timeout(wait_s):
                return await self.heard.get()
        except TimeoutError:
            return {"heard": False, "text": "", "stopped": False, "interrupted": False}

    async def finish(self):
        pass

    async def close(self):
        self.closed += 1

    def hears(self, text, stopped=False):
        self.heard.put_nowait({"heard": True, "text": text, "stopped": stopped, "interrupted": False})

    async def next(self):
        async with asyncio.timeout(10):
            return await self.said.get()


def session(body, monkeypatch, answer="no"):
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    monkeypatch.setenv("FREEFALL_TALK_COMMANDS", "vm view;vm send")

    async def run():
        asked = []

        async def ask(what):
            asked.append(what)
            return answer

        talk = Talk()
        c = Companion(self_command="true", talk=talk, ask=ask, agent=[sys.executable, "-c", AGENT])
        task = asyncio.create_task(c.run())
        assert await talk.next() == "Ready. Call me computador."
        await body(c, talk, asked)
        if not task.done():
            talk.hears("Turn off.")
            assert await talk.next() == "Turning off. Goodbye."
        async with asyncio.timeout(10):
            await task
        assert talk.closed and c.process is None

    asyncio.run(run())


def test_a_request_is_answered_aloud_by_one_agent_process(monkeypatch):
    async def body(c, talk, asked):
        talk.hears("hello")
        assert await talk.next() == "you said hello"
        first = c.process
        talk.hears("again")
        assert await talk.next() == "you said again"
        assert c.process is first

    session(body, monkeypatch)


def test_our_commands_run_and_others_are_asked_on_the_screen(monkeypatch):
    async def body(c, talk, asked):
        talk.hears("run vm view claude 2>&1 | head -20")
        assert await talk.next() == "allow"
        assert asked == []
        talk.hears("run ssh server")
        assert await talk.next() == "I need your permission on the screen."
        assert await talk.next() == "deny"
        assert asked == ["Bash\nssh server"]

    session(body, monkeypatch)


def test_always_covers_that_command_only(monkeypatch):
    async def body(c, talk, asked):
        for command, dialogs in (("ls a", 1), ("ls a", 1), ("ls b", 2)):
            talk.hears(f"run {command}")
            while await talk.next() != "allow":
                pass
            assert len(asked) == dialogs

    session(body, monkeypatch, answer="always")


def test_stop_ends_the_turn_and_drops_what_it_still_says(monkeypatch):
    async def body(c, talk, asked):
        talk.hears("work")
        assert await talk.next() == "working"
        await c._on_stop()
        talk.hears("stop", stopped=True)
        assert await talk.next() == "Stopped."
        while c.busy:
            await asyncio.sleep(0.01)
        await c._on_stop()  # with nothing running it must not silence the next answer
        talk.hears("hello")
        assert await talk.next() == "you said hello"

    session(body, monkeypatch)


def test_a_dead_agent_is_said_and_started_again(monkeypatch):
    async def body(c, talk, asked):
        talk.hears("crash")
        assert await talk.next() == "I could not answer. Please try again."
        talk.hears("hello")
        assert await talk.next() == "you said hello"

    session(body, monkeypatch)


def test_after_a_quiet_while_the_next_request_starts_a_new_conversation(monkeypatch):
    monkeypatch.setattr(companion, "LISTEN_S", 0.05)
    monkeypatch.setattr(companion, "FORGET_S", 0.1)

    async def body(c, talk, asked):
        talk.hears("hello")
        assert await talk.next() == "you said hello"
        first = c.process
        async with asyncio.timeout(10):
            while c.process in (first, None):
                await asyncio.sleep(0.01)
        second = c.process
        await asyncio.sleep(0.3)
        assert c.process is second  # a conversation nobody used is not replaced again
        talk.hears("again")
        assert await talk.next() == "you said again"

    session(body, monkeypatch)


OURS = [["vm", "view"], ["vm", "send"]]


@pytest.mark.parametrize(
    "line",
    [
        "vm view claude",
        "vm view claude 2>&1 | head -c 3000; echo; echo ---; vm send --help",
        "vm view claude 2>&1 | tail -n 40; vm send claude --help 2>&1 | head -n 40",
        """vm send claude --json '{"command":"echo $((40+25)); rm -rf x > y","timeout":10}'""",
        'vm send claude --json "a; b | c" && vm view claude;',
    ],
)
def test_allowed(line):
    assert allowed(line, OURS)


@pytest.mark.parametrize(
    "line",
    [
        "",
        "ssh server",
        "vm destroy claude",
        "vmx view",
        "vm view claude; ssh server",
        "vm view claude && ssh server",
        "vm view claude | sh",
        "vm view claude & ssh server",
        "vm view claude\nssh server",
        "vm view $(ssh server)",
        "vm view `ssh server`",
        'vm view "$(ssh server)"',
        "vm view <(ssh server)",
        "vm view claude > ~/.bashrc",
        "vm view claude 2>&1x",
        "vm view 'a' '; ssh server",
        r"vm view \'; ssh server; vm view \'",
        r'vm view "\"; ssh server; vm view \""',
        "PATH=/tmp vm view claude",
        "echo x > ~/.bashrc",
        "echo $(ssh server)",
        "head -n 5 /etc/passwd",
        "vm view claude | head /etc/passwd",
        "{ vm view claude; }",
    ],
)
def test_not_allowed(line):
    assert not allowed(line, OURS)


# Writes its reply in pieces, as `--include-partial-messages` does, and never ends a "long" one by itself.
WRITER = """
import json, sys
def out(**m): print(json.dumps(m), flush=True)
def writes(*pieces):
    for p in pieces: out(type="stream_event", event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": p}})
def ends(text, **result):
    out(type="stream_event", event={"type": "content_block_stop"})
    out(type="assistant", message={"content": [{"type": "text", "text": text}]}); out(type="result", **result)
for line in sys.stdin:
    m = json.loads(line)
    if m["type"] == "user":
        text = m["message"]["content"]
        if text == "long":
            writes("Once upon a time. ", "There was")
        elif text == "television":
            writes("…"); ends("…", is_error=False)
        else:
            writes("Hi, ", "there! How a", "re you?"); ends("Hi, there! How are you?", is_error=False)
    elif m["type"] == "control_request":
        writes(" a sea. The end. "); ends("", is_error=True)
"""


def writer(body, monkeypatch):
    monkeypatch.setenv("LANG", "en_US.UTF-8")

    async def run():
        talk = Talk()
        c = Companion(self_command="true", talk=talk, agent=[sys.executable, "-c", WRITER])
        task = asyncio.create_task(c.run())
        await talk.next()
        try:
            await body(c, talk)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_each_sentence_is_spoken_as_it_is_written_and_only_once(monkeypatch):
    async def body(c, talk):
        talk.hears("hello")
        assert [await talk.next(), await talk.next()] == ["Hi, there!", "How are you?"]
        talk.hears("television")  # an ellipsis: not for us, nothing is said
        talk.hears("again")
        assert await talk.next() == "Hi, there!"

    writer(body, monkeypatch)


def test_the_rest_of_a_reply_the_person_cut_is_not_spoken(monkeypatch):
    async def body(c, talk):
        talk.hears("long")
        assert await talk.next() == "Once upon a time."
        await c._interrupt()
        talk.hears("hello")
        assert await talk.next() == "Hi, there!"

    writer(body, monkeypatch)


def test_the_assistant_writes_her_memory_without_asking_and_nothing_else(monkeypatch, tmp_path):
    monkeypatch.setenv("FREEFALL_TALK_HOME", str(tmp_path))
    c = Companion(self_command="freefall", talk=Talk())
    assert c._remembers("Edit", {"file_path": str(tmp_path / "memoria.md")})
    assert not c._remembers("Edit", {"file_path": str(tmp_path / "CLAUDE.md")})
    assert not c._remembers("Write", {"file_path": str(tmp_path / "memoria.md" / ".." / ".." / "x")})
    assert not c._remembers("Bash", {"file_path": str(tmp_path / "memoria.md")})
    allowed_tools = c.command()[c.command().index("--allowedTools") + 1]
    assert "freefall_open" in allowed_tools and "Bash" not in allowed_tools and "set_mode" not in allowed_tools


@pytest.mark.parametrize(
    "text, off",
    [
        ("Tchau, pode desligar.", True),
        ("Pode se desligar agora, por favor.", True),
        ("Desligar", True),
        ("Pode desligar o monitor", False),
        ("Tchau", False),
        ("Obrigado", False),
    ],
)
def test_turning_off_by_voice(text, off):
    assert companion.turns_off(text) is off
