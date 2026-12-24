#!/usr/bin/python3
"""O app do Claude numa tela que ninguém vê, só para usar a voz dele.

É uma cópia separada do app do dia a dia: perfil próprio, login próprio (uma
vez) e uma tela virtual. Os botões são achados pelo nome, na árvore de
acessibilidade, então tema, tamanho e posição não importam.

  app_claude.py entrar      a primeira vez, à vista: login, confiança e permissões são da pessoa
  app_claude.py conversar   aperta o botão da voz, confere que a chamada começou e fica até ela acabar
  app_claude.py encerrar    encerra a chamada
  app_claude.py botoes      lista o que há na tela (diagnóstico)
"""

import subprocess
import sys
import time

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi, GLib  # noqa: E402

MARCA = "--freefall-voz"
FALAR = ("Falar com o Claude", "Talk to Claude")
ENCERRAR = ("Encerrar chamada", "End call")
ENTRAR = ("Continuar com", "Continue with", "Começar", "Get started")
CONFIAR = ("Confiar no espaço de trabalho", "Trust workspace", "Trust this workspace")
PERMITIR = ("Permitir", "Allow")
PAPEIS = ("button", "push button", "toggle button", "link", "entry")


def escondido(pid):
    """Só a cópia aberta com a marca: nunca apertar um botão do app do dia a dia."""
    try:
        with open(f"/proc/{pid}/cmdline", encoding="utf-8", errors="replace") as f:
            return MARCA in f.read()
    except OSError:
        return False


def andar(no, fundo=0):
    if no is None or fundo > 80:
        return
    yield no
    for i in range(min(no.get_child_count(), 400)):
        yield from andar(no.get_child_at_index(i), fundo + 1)


def botoes():
    mesa, achados = Atspi.get_desktop(0), []
    for i in range(mesa.get_child_count()):
        try:
            app = mesa.get_child_at_index(i)
            if app and escondido(app.get_process_id()):
                achados += [n for n in andar(app) if n.get_role_name() in PAPEIS]
        except GLib.Error:  # a página mudou no meio da leitura
            continue
    return achados


def achar(nomes):
    for no in botoes():
        try:
            if any((no.get_name() or "").startswith(nome) for nome in nomes):
                return no
        except GLib.Error:
            continue
    return None


def esperar(nomes, ate):
    fim = time.monotonic() + ate
    while time.monotonic() < fim:
        if no := achar(nomes):
            return no
        time.sleep(0.3)
    return None


def apertar(nomes, depois, ate):
    """Aperta e confere: uma página que ainda está abrindo mostra o botão antes de obedecer a ele."""
    fim = time.monotonic() + ate
    while time.monotonic() < fim:
        if no := achar(nomes):
            Atspi.Action.do_action(no, 0)
            if esperar(depois, 3):
                return True
        time.sleep(0.3)
    return False


def aviso(titulo, texto):
    subprocess.run(["notify-send", "-a", "Freefall", "-i", "freefall-voz", titulo, texto], check=False)


def aberto():
    mesa = Atspi.get_desktop(0)
    return any(
        (a := mesa.get_child_at_index(i)) and escondido(a.get_process_id()) for i in range(mesa.get_child_count())
    )


def acompanhar():
    """Até a chamada acabar. Uma pergunta numa tela que ninguém vê pararia a conversa calada."""
    faltas, avisado = 0, False
    while faltas < 3:
        time.sleep(2)
        faltas = 0 if achar(ENCERRAR) else faltas + 1
        pergunta = achar(PERMITIR) is not None
        if pergunta and not avisado:
            print("error: o app pediu uma permissão", file=sys.stderr, flush=True)
            aviso("A assistente parou para pedir permissão", "Para responder: ícone, Preparar a voz do Claude.")
        avisado = pergunta


def entrar(sessao):
    """A primeira vez, à vista: login, confiança na pasta e permissões são respostas da pessoa.

    Só vale como pronto depois de uma conversa que começou e foi encerrada por ela.
    """
    fim, prontos, fora, pedido = time.monotonic() + 900, 0, 0, False
    time.sleep(4)
    while time.monotonic() < fim and aberto():
        time.sleep(1)
        prontos = prontos + 1 if achar(FALAR) and not achar(CONFIAR) else 0
        fora = 0 if achar(ENTRAR) or len(botoes()) < 9 else fora + 1
        if fora == 4 and not pedido and not achar(FALAR):  # acabou de entrar: agora a pasta da assistente
            subprocess.Popen(["claude-desktop", MARCA, sessao], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            pedido = True
        if prontos == 3:
            subprocess.run(["systemctl", "--user", "start", "freefall-pc.service"], check=False)
            if not apertar(FALAR, ENCERRAR, 30):
                return 1
            aviso("Fale com ela", "Peça para abrir a calculadora e responda às permissões. Depois, Encerrar chamada.")
            faltas = 0
            while faltas < 3:
                time.sleep(1)
                faltas = 0 if achar(ENCERRAR) else faltas + 1
            return 0
    return 1


def main(pedido, *resto):
    Atspi.init()
    if pedido == "botoes":
        for no in botoes():
            print(no.get_role_name(), "|", no.get_name())
        return 0
    if pedido == "entrar":
        return entrar(*resto)
    if pedido == "encerrar":
        return 0 if apertar(ENCERRAR, FALAR, 4) else 1
    achado = esperar((*FALAR, *ENTRAR, *CONFIAR), 60)
    if achado is None:
        print("error: o app do Claude não abriu", file=sys.stderr)
        return 1
    if any((achado.get_name() or "").startswith(n) for n in ENTRAR):
        print("error: falta entrar na conta do Claude (falar entrar)", file=sys.stderr)
        return 3
    if esperar(CONFIAR, 2):
        print("error: falta dizer se a pasta da assistente é de confiança (falar entrar)", file=sys.stderr)
        return 3
    if not apertar(FALAR, ENCERRAR, 30):
        print("error: o botão da voz não respondeu", file=sys.stderr)
        return 1
    print("listening", flush=True)
    acompanhar()
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] not in (["entrar"], ["conversar"], ["encerrar"], ["botoes"]):
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
