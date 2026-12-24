#!/usr/bin/env bash
# Instala o Freefall Voz para este usuário: comando `falar`, serviço, botão ao lado do relógio e ícone no menu.
set -euo pipefail
cd "$(dirname "$0")"
D=~/.local/share/freefall/voz; U=~/.config/systemd/user; A=~/.local/share/applications; I=~/.local/share/icons/hicolor/scalable/apps
mkdir -p "$D" "$U" "$A" "$I" ~/.local/bin
install -m 755 falar ~/.local/bin/falar
install -m 755 botao.py app_claude.py "$D/"
install -m 644 ligado.svg desligado.svg "$D/"
rm -f "$D"/voz_claude.py "$D"/botao-falar.png "$D"/botao-encerrar.png # a versão que abria o app do Claude
install -m 644 freefall-voz.service freefall-pc.service freefall-voz-botao.service "$U/"
sed "s|@HOME@|$HOME|" freefall-voz.desktop >"$A/freefall-voz.desktop"
install -m 644 ../packaging/freefall.svg "$I/freefall-voz.svg"
install -D -m 600 assistente/abertura.md ~/Freefall/abertura.md
# Só uma proposta: vale quando a própria pessoa a copia para .claude/settings.local.json.
install -m 600 assistente/permissoes.json ~/Freefall/permissoes.json
# A casa da assistente é de quem usa: nunca sobrescreve o que já está lá.
mkdir -p ~/Freefall
for f in CLAUDE.md memoria.md .claude/settings.json; do
	[ -e ~/Freefall/$f ] || install -D -m 600 "assistente/$f" ~/Freefall/$f
done
systemctl --user daemon-reload
systemctl --user enable -q freefall-voz-botao.service
systemctl --user restart freefall-voz-botao.service
