"""`observe after_act`: the screen as it is some time after the last input, not the newest frame.

The newest frame can be from before the click it should show: captured earlier, or still on its
way while the click ran. A caller that got it saw its own action undone and did it again.
"""

import asyncio
from contextlib import asynccontextmanager
from io import BytesIO

from PIL import Image

from freefall.config import Config
from freefall.server import Hub

from test_server import HEADER, send, until
from ws_test_server import socket_dir, ws_connection


def frame(seq, ts, color):
    buf = BytesIO()
    Image.new("RGB", (128, 96), color).save(buf, "JPEG")
    return HEADER.pack(1, ts, seq) + buf.getvalue()


@asynccontextmanager
async def client():
    hub = Hub(Config(provider="fake", decider="local", stt="fake:search"))
    with socket_dir() as tmp:
        async with ws_connection(hub.websocket, tmp + "/ws") as ws:
            await send(ws, "session.create", mode="background", modes=["dry-run", "background"], target_app="App")
            await until(ws, "session.created")
            await ws.send(frame(17, 0.5, "white"))
            await send(ws, "media.frame.meta", seq=17, display=7, captured=0.5)
            s = next(iter(hub.sessions))
            await s.ring.wait_first()
            yield ws, s


async def click(ws, s, at):
    """One click through `act`, posted by the client at `at` on its clock."""
    work = asyncio.create_task(s.call("act", lines=["click 10 10"]))
    c = (await until(ws, "computer.commands"))["cmds"][0]
    await send(ws, "computer.command.results", results=[dict(cmd_id=c["cmd_id"], at=at, ok=True)])
    await work


def test_a_frame_captured_before_the_wait_is_over_is_not_the_answer():
    async def run():
        async with client() as (ws, s):
            await click(ws, s, at=1.0)
            look = asyncio.create_task(s.call("observe", after_act=0.3))
            await ws.send(frame(18, 1.2, "gray"))  # 0.2 s after the click: the app is still drawing
            await send(ws, "media.frame.meta", seq=18, display=7, captured=1.2)
            await asyncio.sleep(0.1)
            assert not look.done()
            await ws.send(frame(19, 1.4, "black"))
            await asyncio.sleep(0.1)
            assert not look.done()  # its capture time has not arrived yet
            await send(ws, "media.frame.meta", seq=19, display=7, captured=1.4)
            assert (await look)["seq"] == 19

    asyncio.run(run())


def test_a_screen_that_sends_nothing_is_shown_as_it_is(monkeypatch):
    monkeypatch.setattr("freefall.server.session.AFTER_ACT_GRACE_S", 0.1)

    async def run():
        async with client() as (ws, s):
            await click(ws, s, at=1.0)
            assert (await s.call("observe", after_act=0.1))["seq"] == 17

    asyncio.run(run())


def test_a_plain_look_does_not_wait():
    async def run():
        async with client() as (ws, s):
            await click(ws, s, at=1.0)
            async with asyncio.timeout(0.5):
                assert (await s.call("observe"))["seq"] == 17

    asyncio.run(run())
