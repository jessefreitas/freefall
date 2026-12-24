#!/usr/bin/python3
"""Liga e desliga a conversa por voz do app do Claude, clicando no botão dele.

O app não tem atalho nem comando para isso, e só mostra os nomes dos botões à
acessibilidade se for reaberto, o que derrubaria as sessões em andamento. Então
uma sessão nova é aberta pelo link do app, e o Freefall, já autorizado, acha o
botão pela imagem e clica. Funciona com o app em português e no tema escuro;
fora disso, um aviso pede o clique.
"""

import base64
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote

import numpy as np
from PIL import Image

AQUI = Path(__file__).resolve().parent
FREEFALL = os.path.expanduser("~/.local/bin/freefall")
# A pasta traz a personalidade, a memória e as instruções da assistente.
CASA = Path.home() / "Freefall"
SESSAO_NOVA = f"claude://code/new?folder={quote(str(CASA))}&source=desktop_action"
CERTEZA = 0.85  # o botão certo dá 0,88 a 1,00; o resto da tela, até 0,74


def aviso(titulo, texto=""):
    subprocess.run(["notify-send", "-a", "Freefall", "-i", "freefall-voz", titulo, texto], check=False)
    print(titulo, texto)


def abrir(*link):
    subprocess.Popen(
        ["claude-desktop", *link], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True
    )


def achar(tela, botao):
    """Centro do ponto da tela mais parecido com o botão, e a nota de 0 a 1."""
    i, t = np.asarray(tela.convert("L"), float), np.asarray(botao.convert("L"), float)
    (h, w), t = t.shape, t - t.mean()
    alto, largo = i.shape[0] - h + 1, i.shape[1] - w + 1
    igual = np.fft.irfft2(np.fft.rfft2(i) * np.conj(np.fft.rfft2(t, i.shape)), i.shape)[:alto, :largo]

    def soma(a):
        z = np.pad(a.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
        return z[h:, w:] - z[:-h, w:] - z[h:, :-w] + z[:-h, :-w]

    contraste = soma(i * i) - soma(i) ** 2 / (h * w)
    nota = igual / np.sqrt(np.maximum(contraste, 2000) * (t * t).sum())
    y, x = np.unravel_index(nota.argmax(), nota.shape)
    return int(x), int(y), float(nota[y, x])


class Freefall:
    """As ferramentas do Freefall, pelo mesmo caminho que o Claude usa."""

    def __init__(self):
        self.p = subprocess.Popen(
            [FREEFALL, "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
        )
        self.n = 0
        cliente = {"name": "voz-claude", "version": "1"}
        self.pedir("initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo=cliente)
        self.enviar(method="notifications/initialized")

    def enviar(self, **dados):
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **dados}) + "\n")
        self.p.stdin.flush()

    def pedir(self, metodo, **params):
        self.n += 1
        self.enviar(id=self.n, method=metodo, params=params)
        for linha in self.p.stdout:
            r = json.loads(linha)
            if r.get("id") == self.n:
                if "error" in r or r["result"].get("isError"):
                    raise RuntimeError(str(r)[:300])
                return r["result"]
        raise RuntimeError("o Freefall fechou")

    def tela(self):
        partes = self.pedir("tools/call", name="freefall_observe", arguments={})["content"]
        return Image.open(io.BytesIO(base64.b64decode(next(p["data"] for p in partes if p["type"] == "image"))))

    def clicar(self, x, y, para):
        dados = {"lines": [f"click {x} {y}"], "purpose": para}
        r = self.pedir("tools/call", name="freefall_act", arguments=dados)
        return "(ok)" in r["content"][0]["text"]


def apertar(f, imagem, onde, para, ate, demora=None):
    """Procura o botão até `ate` segundos, clica e confere que ele sumiu.

    Uma página que ainda está abrindo mostra o botão antes de obedecer a ele. Os
    dois botões trocam de lugar com a chamada: se este continua lá, não valeu.
    `demora` é chamada uma vez se em 8 segundos o botão ainda não apareceu.
    """
    botao, inicio = Image.open(AQUI / imagem), time.monotonic()
    while time.monotonic() < inicio + ate:
        if demora and time.monotonic() > inicio + 8:
            demora()
            demora = None
        x, y, nota = achar(f.tela(), botao)
        if nota >= CERTEZA and f.clicar(x + onde[0], y + onde[1], para):
            for _ in range(6):
                time.sleep(0.5)
                if achar(f.tela(), botao)[2] < CERTEZA:
                    return True
        time.sleep(0.4)
    return False


def esperando():
    aviso("Ainda ligando a voz", "Se o app do Claude mostrar uma pergunta, responda nela. Eu continuo em seguida.")


def ligado():
    return (
        subprocess.run(["systemctl", "--user", "is-active", "-q", "freefall-pc.service"], check=False).returncode == 0
    )


def main(pedido):
    try:
        if pedido == "ligar":
            abrir(SESSAO_NOVA)
            # Espera longa: o app pode estar fechado, ou perguntando se a pasta é de confiança. Quem responde é a pessoa.
            para = "App do Claude: botão Falar com o Claude"
            if apertar(Freefall(), "botao-falar.png", (36, 10), para, 90, esperando):
                aviso("Pode falar com o Claude", "Para parar: o ícone na barra de cima.")
                return 0
        else:
            f = Freefall()
            para = "App do Claude: botão Encerrar chamada"
            if apertar(f, "botao-encerrar.png", (44, 8), para, 0.5):
                return 0
            abrir()  # traz a janela do app para a frente
            if apertar(f, "botao-encerrar.png", (44, 8), para, 2.5):
                return 0
    except (OSError, RuntimeError, ValueError, StopIteration) as erro:
        print(erro, file=sys.stderr)
    if pedido == "ligar" and not ligado():
        return 1  # a pessoa desligou no meio
    if pedido == "ligar":
        aviso("Falta ligar a voz", "Clique em Falar com o Claude, no app dele.")
    else:
        aviso("Se a voz do Claude ainda estiver ligada", "clique em Encerrar chamada, no app dele.")
    return 1


if __name__ == "__main__":
    if sys.argv[1:] not in (["ligar"], ["desligar"]):
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1]))
