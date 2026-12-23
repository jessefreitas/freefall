#!/usr/bin/python3
"""Liga e desliga a conversa por voz do app do Claude, apertando o botão dele.

O app não tem atalho nem comando para isso. O botão é achado pelo nome, na
acessibilidade, e o app só mostra os nomes quando é aberto com
--force-renderer-accessibility e ACCESSIBILITY_ENABLED=1 (os dois foram testados
juntos). Sem isso, um aviso diz o que fazer.
"""

import subprocess
import sys
import time

LIGAR = ("falar com o claude", "talk to claude")
DESLIGAR = ("encerrar chamada", "encerrar a chamada", "end call")
APP = ["env", "ACCESSIBILITY_ENABLED=1", "claude-desktop", "--force-renderer-accessibility"]


def aviso(titulo, texto=""):
    subprocess.run(["notify-send", "-a", "Freefall", "-i", "freefall-voz", titulo, texto], check=False)
    print(titulo, texto)


def achar(raiz, nomes, limite=20000):
    """O botão com um destes nomes, e se o app mostra alguma coisa além das janelas."""
    fila, vistos = [raiz], 0
    while fila and vistos < limite:
        no = fila.pop()
        vistos += 1
        try:
            if "button" in no.get_role_name() and (no.get_name() or "").strip().lower().startswith(nomes):
                return no, True
            fila += [f for i in range(min(no.get_child_count(), 500)) if (f := no.get_child_at_index(i))]
        except Exception:  # o item sumiu enquanto era lido
            continue
    return None, vistos > 20


def app_do_claude(atspi):
    area = atspi.get_desktop(0)
    for i in range(area.get_child_count()):
        app = area.get_child_at_index(i)
        if app and (app.get_name() or "").lower() in ("claude-desktop", "claude"):
            return app
    return None


def main(pedido):
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    Atspi.set_timeout(1500, 3000)
    app = app_do_claude(Atspi)
    if app is None:
        if pedido == "desligar":
            return 0
        subprocess.Popen(APP, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    nomes = LIGAR if pedido == "ligar" else DESLIGAR
    visivel = False
    for _ in range(3 if app else 40):
        app = app_do_claude(Atspi)
        if app:
            botao, visivel = achar(app, nomes)
            if botao and botao.do_action(0):
                return 0
        time.sleep(0.5)
    if pedido == "desligar":
        if visivel:  # os botões aparecem e nenhum é o de encerrar: não há chamada
            return 0
        aviso("Se a voz do Claude ainda estiver ligada", "encerre a chamada no app dele.")
    elif visivel:
        aviso("Falta ligar a voz", "Abra uma sessão no app do Claude e clique em Falar com o Claude.")
    else:
        aviso(
            "Falta ligar a voz",
            "Clique em Falar com o Claude. Para o ícone fazer isso, saia do app por completo e ligue por aqui.",
        )
    return 1


if __name__ == "__main__":
    if sys.argv[1:] not in (["ligar"], ["desligar"]):
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1]))
