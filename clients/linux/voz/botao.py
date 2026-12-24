#!/usr/bin/python3
"""Botão do Freefall na barra de cima, ao lado do relógio.

Liga e desliga a conversa com o PC (clique do meio também) e abre a pasta da
assistente: personalidade, memória e instruções. O estado vem do systemd por aviso, sem ficar consultando.
"""

import os
import subprocess
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("AyatanaAppIndicator3", "0.1")
from gi.repository import AyatanaAppIndicator3 as Indicador  # noqa: E402
from gi.repository import Gio, GLib, Gtk  # noqa: E402

# unidade: (texto ligado, texto desligado, rótulo para ligar, para desligar, comandos do `falar`)
UNIDADES = {
    "freefall-pc.service": (
        "Ligado: ouvindo e usando o PC", "Desligado",
        "Conversar", "Desligar", ("ligar", "desligar"),
    ),
}  # fmt: skip
AQUI = Path(__file__).resolve().parent
FALAR = os.path.expanduser("~/.local/bin/falar")
SYSTEMD, RAIZ = "org.freedesktop.systemd1", "/org/freedesktop/systemd1"


class Botao:
    def __init__(self):
        self.indicador = Indicador.Indicator.new(
            "freefall-voz", str(AQUI / "desligado.svg"), Indicador.IndicatorCategory.APPLICATION_STATUS
        )
        self.indicador.set_title("Freefall")
        self.indicador.set_status(Indicador.IndicatorStatus.ACTIVE)
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.chamar(RAIZ, f"{SYSTEMD}.Manager", "Subscribe", None)
        menu = Gtk.Menu()
        self.itens = {}
        for unidade in UNIDADES:
            estado, acao = Gtk.MenuItem(sensitive=False), Gtk.MenuItem()
            acao.connect("activate", self.alternar, unidade)
            menu.append(estado)
            menu.append(acao)
            caminho = self.chamar(RAIZ, f"{SYSTEMD}.Manager", "LoadUnit", GLib.Variant("(s)", (unidade,))).unpack()[0]
            self.itens[unidade] = (caminho, estado, acao)
            self.bus.signal_subscribe(
                SYSTEMD, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                caminho, None, Gio.DBusSignalFlags.NONE, lambda *_: self.mostrar(),
            )  # fmt: skip
        jeito = Gtk.MenuItem(label="Personalidade e memória…")
        jeito.connect("activate", lambda _: subprocess.Popen(["xdg-open", os.path.expanduser("~/Freefall")]))
        voz = Gtk.MenuItem(label="Entrar na conta da voz do Claude…")
        voz.connect("activate", lambda _: subprocess.Popen([FALAR, "entrar"], start_new_session=True))
        menu.append(Gtk.SeparatorMenuItem())
        menu.append(voz)
        menu.append(jeito)
        menu.show_all()
        self.indicador.set_menu(menu)
        self.indicador.set_secondary_activate_target(self.itens["freefall-pc.service"][2])
        self.mostrar()

    def chamar(self, caminho, interface, metodo, dados):
        return self.bus.call_sync(
            SYSTEMD, caminho, interface, metodo, dados, None, Gio.DBusCallFlags.NONE, 5000, None
        )  # fmt: skip

    def ligado(self, unidade):
        dados = GLib.Variant("(ss)", (f"{SYSTEMD}.Unit", "ActiveState"))
        caminho = self.itens[unidade][0]
        estado = self.chamar(caminho, "org.freedesktop.DBus.Properties", "Get", dados).unpack()[0]
        # "activating" é a espera antes de religar depois de uma falha: dá para desligar.
        return estado in ("active", "activating", "reloading"), estado != "deactivating"

    def mostrar(self):
        textos = []
        for unidade, (_, estado, acao) in self.itens.items():
            sim, nao, ligar, desligar, _comandos = UNIDADES[unidade]
            ligado, pronto = self.ligado(unidade)
            estado.set_label(sim if ligado else nao)
            acao.set_label(desligar if ligado else ligar)
            acao.set_sensitive(pronto)
            textos += [sim] if ligado else []
        icone = "ligado.svg" if textos else "desligado.svg"
        self.indicador.set_icon_full(str(AQUI / icone), ". ".join(textos) or "Freefall desligado")

    def alternar(self, _item, unidade):
        comando = UNIDADES[unidade][4][self.ligado(unidade)[0]]
        subprocess.Popen([FALAR, comando], stdout=subprocess.DEVNULL, start_new_session=True)


botao = Botao()
Gtk.main()
