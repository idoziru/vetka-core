#!/bin/sh
# Точка входа образа защищённой машины (LOG-26 этап 13). Запускает супервизор `logbot.boot`: аренда, закрытые
# тексты поведения, восстановление снимка, секреты из Secret Manager, затем Caddy, туннель админки и бот.
# На обычном сервере не используется: там бот стартует `python -m logbot.main` из systemd.
set -eu
export VETKA_CONFIDENTIAL=1
export VETKA_TEE_SOCKET=/run/container_launcher/teeserver.sock
umask 077
mkdir -p /run/vetka
cd /app
exec python -m logbot.boot
