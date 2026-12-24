"""Drive on the whole Linux screen: the gate cannot name what a pixel click
lands on, so the caller says it, the words are scored and the user reads them."""

import asyncio

import pytest
from brain_host import as_brain_host
from test_server import ack, client, frame, send, until

from freefall.mcp import Bridge, build


@pytest.fixture(autouse=True)
def linux_brain(monkeypatch):
    as_brain_host(monkeypatch, "linux")


def drive(**kw):
    return client("drive", platform="linux", drive_consent=True, **kw)


def test_a_click_that_sends_asks_with_its_purpose():
    async def run():
        async with drive() as (ws, s):
            for approved in (False, True):
                work = asyncio.create_task(
                    s.call("act", lines=["click 2 3"], purpose='Gmail:\n press the "Send" button')
                )
                q = await until(ws, "confirm.request")
                assert q["summary"].startswith('Gmail: press the "Send" button: ')
                await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=approved)
                if approved:
                    await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
                    assert await work == ["click 2 3 (ok)"]
                else:
                    assert "denied" in (await work)[0]

    asyncio.run(run())


@pytest.mark.parametrize(
    "purpose",
    [
        "Gmail: aperta o botão Enviar",
        "Arquivos: excluir a pasta",
        "Arquivos: deletar o relatório",
        "Banco: pagar o boleto",
        "Banco: confirmar o Pix",
        "Rede social: postar a foto",
        "Lixeira: esvaziar a lixeira",
    ],
)
def test_portuguese_purposes_ask_too(purpose):
    async def run():
        async with drive() as (ws, s):
            work = asyncio.create_task(s.call("act", lines=["click 2 3"], purpose=purpose))
            q = await until(ws, "confirm.request")
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=False)
            assert "denied" in (await work)[0]

    asyncio.run(run())


def test_an_ordinary_click_runs_and_one_without_a_purpose_does_not():
    async def run():
        async with drive() as (ws, s):
            for purpose in ({}, {"purpose": "  \n "}):
                with pytest.raises(ValueError, match="purpose"):
                    await s.call("act", lines=["click 2 3"], **purpose)
            work = asyncio.create_task(s.call("act", lines=["click 2 3"], purpose="Calculadora: tecla 7"))
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            assert await work == ["click 2 3 (ok)"]

    asyncio.run(run())


def test_the_tool_passes_the_purpose_on():
    calls = []

    class Bridge:
        async def call(self, op, **args):
            calls.append((op, args))
            return ["ok"]

    async def run():
        m = build(Bridge())
        await m.call_tool("freefall_act", {"lines": ["click 2 3"], "purpose": "Calculator: key 7", "look": False})
        await m.call_tool("freefall_act", {"lines": ["click 2 3"], "look": False})

    asyncio.run(run())
    assert calls == [
        ("act", {"lines": ["click 2 3"], "purpose": "Calculator: key 7"}),
        ("act", {"lines": ["click 2 3"]}),
    ]


@pytest.mark.parametrize("back", [True, False])
def test_the_question_itself_over_the_spot_does_not_refuse_the_approved_click(back):
    async def run():
        async with drive() as (ws, s):
            s.display = 7  # as `client` says for its first frame
            work = asyncio.create_task(s.call("act", lines=["click 2 3"], purpose="Files: delete the folder"))
            q = await until(ws, "confirm.request")
            await ws.send(frame(18, "black"))  # the question's window covers the spot
            await asyncio.sleep(1.6)
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=True)
            await asyncio.sleep(0.1)
            # Gone again, or something else is there now.
            await ws.send(frame(19, "white" if back else "red"))
            if back:
                await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            assert await work == ["click 2 3 (ok)" if back else "click 2 3 (error: stale_target)"]

    asyncio.run(run())


def test_without_the_app_the_agent_is_told_so(monkeypatch):
    async def no_screen(self, op, **args):
        raise ModuleNotFoundError("No module named 'Quartz'", name="Quartz")

    monkeypatch.setattr("freefall.mcp.Session.call", no_screen)
    monkeypatch.setattr("freefall.mcp.Bridge.close", lambda self: asyncio.sleep(0))

    async def run():
        with pytest.raises(ValueError, match="not sharing this computer"):
            await Bridge().call("act", lines=["click 2 3"])

    asyncio.run(run())
