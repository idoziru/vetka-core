#!/usr/bin/env bash
# Выкладка моста владельцем под ЛИЧНЫМ Google-аккаунтом (там папка дневника).
# Первый раз создаёт развёртывание и запоминает его id в .deployment-id,
# дальше обновляет то же развёртывание: адрес /exec не меняется.
# Порядок первой выкладки — README, раздел «Мост: выкладка владельцем».
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f .clasp.json ]; then
  echo "Нет apps-script/.clasp.json. Сначала: clasp login (личный аккаунт), затем clasp create --type webapp --title log-bridge --rootDir ." >&2
  exit 1
fi

# clasp create затирает appsscript.json манифестом пустого проекта. Без webapp ANYONE_ANONYMOUS
# и scope drive мост выложится, но бот не достучится до /exec и папка не откроется.
if ! node -e '
  const m = JSON.parse(require("fs").readFileSync("appsscript.json", "utf8"));
  const ok = m.webapp && m.webapp.access === "ANYONE_ANONYMOUS" && m.webapp.executeAs === "USER_DEPLOYING"
    && (m.oauthScopes || []).includes("https://www.googleapis.com/auth/drive")
    && m.timeZone === "Europe/Nicosia";
  process.exit(ok ? 0 : 1);
'; then
  echo "appsscript.json не тот (нет webapp ANYONE_ANONYMOUS/USER_DEPLOYING, scope drive или timeZone). Вернуть: git checkout -- apps-script/appsscript.json" >&2
  exit 1
fi

clasp push -f

if [ -s .deployment-id ]; then
  id="$(cat .deployment-id)"
  clasp deploy -i "$id" -d "log bridge $(date +%F)"
else
  out="$(clasp deploy -d "log bridge $(date +%F)")"
  echo "$out"
  id="$(printf '%s\n' "$out" | grep -oE 'AKfy[A-Za-z0-9_-]+' | head -n1)"
  if [ -z "$id" ]; then
    echo "Не нашёл id развёртывания в выводе clasp. Запишите его в apps-script/.deployment-id вручную." >&2
    exit 1
  fi
  printf '%s\n' "$id" > .deployment-id
fi

echo "Развёртывание: $id"
echo "BRIDGE_URL=https://script.google.com/macros/s/$id/exec  (положить в /home/web/log-secrets/.env, в репозиторий не класть)"
