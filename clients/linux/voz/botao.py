#!/usr/bin/python3
"""Botão do Freefall Voz na barra de cima, ao lado do relógio.

Mostra se a conversa por voz está ligada e liga ou desliga: clique e escolha no
menu, ou clique com o botão do meio do mouse. O estado vem do systemd por
aviso, sem ficar consultando.
"""

import os
import subprocess
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("AyatanaAppIndicator3", "0.1")
from gi.repository import AyatanaAppIndicator3 as Indicador  # noqa: E402
from gi.repository import Gio, GLib, Gtk  # noqa: E402

UNIDADE = "freefall-voz.service"
AQUI = Path(__file__).resolve().parent
FALAR = os.path.expanduser("~/.local/bin/falar")
SYSTEMD, RAIZ = "org.freedesktop.systemd1", "/org/freedesktop/systemd1"


class Botao:
    def __init__(self):
        self.indicador = Indicador.Indicator.new(
            "freefall-voz", str(AQUI / "desligado.svg"), Indicador.IndicatorCategory.APPLICATION_STATUS
        )
        self.indicador.set_title("Freefall Voz")
        self.indicador.set_status(Indicador.IndicatorStatus.ACTIVE)
        menu = Gtk.Menu()
        self.estado = Gtk.MenuItem(sensitive=False)
        self.acao = Gtk.MenuItem()
        self.acao.connect("activate", self.alternar)
        menu.append(self.estado)
        menu.append(self.acao)
        menu.show_all()
        self.indicador.set_menu(menu)
        self.indicador.set_secondary_activate_target(self.acao)

        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.chamar(RAIZ, f"{SYSTEMD}.Manager", "Subscribe", None)
        self.caminho = self.chamar(RAIZ, f"{SYSTEMD}.Manager", "LoadUnit", GLib.Variant("(s)", (UNIDADE,))).unpack()[0]
        self.bus.signal_subscribe(
            SYSTEMD, "org.freedesktop.DBus.Properties", "PropertiesChanged",
            self.caminho, None, Gio.DBusSignalFlags.NONE, lambda *_: self.mostrar(),
        )  # fmt: skip
        self.mostrar()

    def chamar(self, caminho, interface, metodo, dados):
        return self.bus.call_sync(
            SYSTEMD, caminho, interface, metodo, dados, None, Gio.DBusCallFlags.NONE, 5000, None
        )  # fmt: skip

    def mostrar(self):
        dados = GLib.Variant("(ss)", (f"{SYSTEMD}.Unit", "ActiveState"))
        estado = self.chamar(self.caminho, "org.freedesktop.DBus.Properties", "Get", dados).unpack()[0]
        # "activating" é a espera antes de religar depois de uma falha: dá para desligar.
        ligado = estado in ("active", "activating", "reloading")
        texto = "Freefall ligado: ouvindo" if ligado else "Freefall desligado"
        self.indicador.set_icon_full(str(AQUI / ("ligado.svg" if ligado else "desligado.svg")), texto)
        self.estado.set_label(texto)
        self.acao.set_label("Desligar" if ligado else "Ligar")
        self.comando = "desligar" if ligado else "ligar"
        self.acao.set_sensitive(estado != "deactivating")

    def alternar(self, _item):
        subprocess.Popen([FALAR, self.comando], stdout=subprocess.DEVNULL, start_new_session=True)


botao = Botao()
Gtk.main()
