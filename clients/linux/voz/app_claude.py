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
CAIXA = ("Prompt",)
janela = None
PERMITIR = ("Permitir", "Allow")
PAPEIS = [Atspi.Role.BUTTON, Atspi.Role.TOGGLE_BUTTON, Atspi.Role.ENTRY]


def escondido(pid):
    """Só a cópia aberta com a marca: nunca apertar um botão do app do dia a dia."""
    try:
        with open(f"/proc/{pid}/cmdline", encoding="utf-8", errors="replace") as f:
            return MARCA in f.read()
    except OSError:
        return False


def paginas(no, fundo=0):
    """As páginas dentro da janela. O app responde na hora o que há nelas; andar por tudo levaria mais de um segundo."""
    if no is None or fundo > 14:
        return
    if no.get_role() == Atspi.Role.DOCUMENT_WEB:
        yield no
        return
    for i in range(min(no.get_child_count(), 40)):
        yield from paginas(no.get_child_at_index(i), fundo + 1)


def copia():
    """A janela da cópia. Guardada: perguntar a todos os programas abertos leva segundos se um deles está ocupado."""
    global janela
    if janela is None or not escondido(janela[0]):
        mesa, janela = Atspi.get_desktop(0), None
        for i in range(mesa.get_child_count()):
            app = mesa.get_child_at_index(i)
            if app and escondido(app.get_process_id()):
                janela = (app.get_process_id(), app)
    return janela and janela[1]


def botoes():
    todos, algum = Atspi.CollectionMatchType.ALL, Atspi.CollectionMatchType.ANY
    regra = Atspi.MatchRule.new(Atspi.StateSet.new([]), todos, {}, todos, PAPEIS, algum, [], todos, False)
    achados = []
    try:
        for pagina in paginas(copia()):
            if lista := pagina.get_collection_iface():
                achados += lista.get_matches(regra, Atspi.CollectionSortOrder.CANONICAL, 0, True)
    except GLib.Error:  # a página mudou no meio da leitura
        pass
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


def acompanhar(escondida):
    """Até a chamada acabar. Uma pergunta numa tela que ninguém vê pararia a conversa calada."""
    faltas, avisado = 0, False
    while faltas < 3:
        time.sleep(2)
        faltas = 0 if achar(ENCERRAR) else faltas + 1
        pergunta = escondida and achar(PERMITIR) is not None
        if pergunta and not avisado:
            print("error: o app pediu uma permissão", file=sys.stderr, flush=True)
            aviso("A assistente parou para pedir permissão", "Para responder: ícone, Preparar a voz do Claude.")
        avisado = pergunta


def chegar(sessao, ate, a_vista):
    """Espera o botão da voz na pasta da assistente.

    O app às vezes perde o endereço enquanto carrega e fica na tela inicial: aí ele é pedido de novo.
    0 pronto; 1 não deu; 3 falta uma resposta que só a pessoa dá, e a janela não está à vista.
    """
    fim, pedido, prontos = time.monotonic() + ate, time.monotonic(), 0
    while time.monotonic() < fim:
        time.sleep(0.4)
        if achar((*ENTRAR, *CONFIAR)):
            if not a_vista:
                print("error: falta uma resposta sua na janela do Claude", file=sys.stderr)
                return 3
            pedido, prontos = time.monotonic(), 0
        elif achar(FALAR):
            prontos += 1
            if prontos == 3:
                return 0
        elif achar(CAIXA) and time.monotonic() > pedido + 5:
            subprocess.Popen(["claude-desktop", MARCA, sessao], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            pedido, prontos = time.monotonic(), 0
        elif a_vista and time.monotonic() > pedido + 20 and copia() is None:
            return 1  # a pessoa fechou a janela
    print("error: o app do Claude não mostrou o botão da voz", file=sys.stderr)
    return 1


def falar():
    if not apertar(FALAR, ENCERRAR, 30):
        print("error: o botão da voz não respondeu", file=sys.stderr)
        return False
    print("listening", flush=True)
    return True


def entrar(sessao):
    """A primeira vez, à vista: login, confiança na pasta e permissões são respostas da pessoa.

    Só vale como pronto depois de uma conversa que começou e foi encerrada por ela.
    """
    if falta := chegar(sessao, 900, True):
        return falta
    subprocess.run(["systemctl", "--user", "start", "freefall-pc.service"], check=False)
    if not falar():
        return 1
    aviso("Fale com ela", "Peça para abrir a calculadora e responda às permissões. Depois, Encerrar chamada.")
    acompanhar(False)
    return 0


def conversar(sessao):
    if falta := chegar(sessao, 60, False):
        return falta
    if not falar():
        return 1
    acompanhar(True)
    return 0


def main(pedido, *resto):
    Atspi.init()
    if pedido == "botoes":
        for no in botoes():
            print(no.get_role_name(), "|", no.get_name())
        return 0
    if pedido == "encerrar":
        return 0 if apertar(ENCERRAR, FALAR, 4) else 1
    return {"entrar": entrar, "conversar": conversar}[pedido](*resto)


if __name__ == "__main__":
    if sys.argv[1:2] not in (["entrar"], ["conversar"], ["encerrar"], ["botoes"]):
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
