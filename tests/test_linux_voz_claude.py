"""The top bar icon presses the Claude app's voice button by its picture, and
only a button that went away counts as pressed."""

import importlib.util
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
from PIL import Image  # noqa: E402

VOZ = Path(__file__).parents[1] / "clients/linux/voz"
spec = importlib.util.spec_from_file_location("voz_claude", VOZ / "voz_claude.py")
voz = importlib.util.module_from_spec(spec)
spec.loader.exec_module(voz)


class Screen:
    """The app: `works` is the click that takes effect (a page still loading ignores the ones before)."""

    def __init__(self, works, at=(300, 200)):
        self.works, self.at, self.clicks = works, at, []

    def tela(self):
        pressed = len(self.clicks) >= self.works
        img = Image.new("L", (640, 400), 32)
        img.paste(Image.open(VOZ / ("botao-encerrar.png" if pressed else "botao-falar.png")), self.at)
        return img

    def clicar(self, x, y, para):
        self.clicks.append((x, y))
        return True


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(voz.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    monkeypatch.setattr(voz.time, "monotonic", lambda: now[0])


def test_a_click_that_did_nothing_is_tried_again():
    s = Screen(works=2)
    assert voz.apertar(s, "botao-falar.png", (36, 10), "x", 40)
    assert s.clicks == [(336, 210), (336, 210)]


def test_a_button_that_stays_is_not_reported_as_pressed():
    assert not voz.apertar(Screen(works=99), "botao-falar.png", (36, 10), "x", 12)


def test_nothing_is_clicked_when_the_button_is_not_there():
    s = Screen(works=0)  # the call is open: only the other button is on the screen
    assert not voz.apertar(s, "botao-falar.png", (36, 10), "x", 5)
    assert s.clicks == []


def test_a_slow_start_warns_the_person_once():
    warned = []
    assert not voz.apertar(Screen(works=0), "botao-falar.png", (36, 10), "x", 20, lambda: warned.append(1))
    assert warned == [1]


def test_turning_it_off_midway_is_not_reported_as_a_failure(monkeypatch):
    said = []
    monkeypatch.setattr(voz, "abrir", lambda *link: None)
    monkeypatch.setattr(voz, "Freefall", lambda: None)
    monkeypatch.setattr(voz, "apertar", lambda *a: False)
    monkeypatch.setattr(voz, "aviso", lambda *a: said.append(a))
    monkeypatch.setattr(voz, "ligado", lambda: False)
    assert voz.main("ligar") == 1 and said == []
    monkeypatch.setattr(voz, "ligado", lambda: True)
    assert voz.main("ligar") == 1 and len(said) == 1
