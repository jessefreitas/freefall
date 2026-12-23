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
