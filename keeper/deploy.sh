#!/usr/bin/env bash
# Выкладка бота-хранителя владельцем (Cloudflare Workers, бесплатный тариф). Порядок и откат — keeper/README.md.
#   ./deploy.sh                 тесты → проверка входа → KV → deploy → 8 секретов → регистрация вебхука
#   ./deploy.sh heirs <файл>    залить текст наследникам в KV heirs_text (только эта команда его меняет)
# Значения секретов — из keeper/.secrets.env (ИМЯ=значение, права 600, в git не попадает) или с клавиатуры.
# Значения идут в wrangler только через stdin: их нет в аргументах команд и в выводе скрипта.
# Аккаунт Cloudflare и id KV — в deploy/keeper.env закрытой части (CF_ACCOUNT_ID=…, KEEPER_KV_ID=…) или в файле из
# $KEEPER_ENV; в wrangler.toml только плейсхолдеры, wrangler получает временный wrangler.deploy.toml (в .gitignore).
# Тексты хранителя закрыты (LOG-26 этап 11): behavior/keeper.json закрытой части (или файл из $KEEPER_TEXTS_FILE)
# сверяется по sha256 с core/logbot/behavior.lock (или $KEEPER_TEXTS_LOCK) и уходит в Worker переменной KEEPER_TEXTS.
set -euo pipefail
caller_dir="$PWD"
cd "$(dirname "$0")"

if [ -n "${KEEPER_ENV:-}" ]; then
  case "$KEEPER_ENV" in /*) ENV_FILE="$KEEPER_ENV" ;; *) ENV_FILE="$caller_dir/$KEEPER_ENV" ;; esac
else
  ENV_FILE="../../deploy/keeper.env"  # от core/keeper: закрытая часть репозитория бота
fi
CONFIG="wrangler.deploy.toml"
abs_from_caller() { case "$1" in /*) printf '%s' "$1" ;; *) printf '%s' "$caller_dir/$1" ;; esac; }
TEXTS_FILE="../../behavior/keeper.json"  # от core/keeper: закрытая часть репозитория бота
TEXTS_LOCK="../logbot/behavior.lock"
if [ -n "${KEEPER_TEXTS_FILE:-}" ]; then TEXTS_FILE="$(abs_from_caller "$KEEPER_TEXTS_FILE")"; fi
if [ -n "${KEEPER_TEXTS_LOCK:-}" ]; then TEXTS_LOCK="$(abs_from_caller "$KEEPER_TEXTS_LOCK")"; fi
W=(npx --yes wrangler@4.172.0)
WC=("${W[@]}" --config "$CONFIG")
KV_TITLE="log-keeper"
# KEEPER_SIGNAL_SECRET — тот же, что у бота vetka (.env): им подписаны POST /signal и POST /owner-legacy.
SECRETS=(KEEPER_BOT_TOKEN OWNER_TELEGRAM_ID HEIRS_CHAT_ID BRIDGE_URL BRIDGE_SECRET TG_WEBHOOK_SECRET DRIVE_FOLDER_URL
  KEEPER_SIGNAL_SECRET)

usage() {
  echo "Использование: ./deploy.sh  или  ./deploy.sh heirs <файл с текстом наследникам>" >&2
  exit 1
}

env_value() {  # env_value <ИМЯ>: последняя строка ИМЯ=значение из $ENV_FILE
  [ -f "$ENV_FILE" ] || return 0
  sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1 | tr -d '"'"'"' \r'
}

kv_id_in_config() {
  local v
  v="$(env_value KEEPER_KV_ID)"
  if printf '%s' "$v" | grep -qE '^[0-9a-f]{32}$'; then printf '%s\n' "$v"; fi
}

render_config() {  # wrangler.toml с плейсхолдерами → wrangler.deploy.toml со значениями
  local acc kv
  acc="$(env_value CF_ACCOUNT_ID)"
  kv="$(kv_id_in_config)"
  if ! printf '%s' "$acc" | grep -qE '^[0-9a-f]{32}$'; then
    echo "Нет CF_ACCOUNT_ID в $ENV_FILE. Создайте файл со строкой CF_ACCOUNT_ID=<id аккаунта Cloudflare>" \
      "(wrangler whoami) или укажите путь в KEEPER_ENV." >&2
    exit 1
  fi
  sed -e "s/<CF_ACCOUNT_ID>/$acc/" -e "s/<KEEPER_KV_ID>/$kv/" wrangler.toml > "$CONFIG"
  if [ -z "$kv" ]; then  # KV ещё не создан: строки id нет, wrangler её не требует до выкладки
    sed -i.bak '/^id = ""$/d' "$CONFIG" && rm -f "$CONFIG.bak"
  fi
  render_texts >> "$CONFIG"
}

file_sha256() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

render_texts() {  # [vars] KEEPER_TEXTS = "<JSON строкой>" — только если файл совпал с lock
  local want have
  if [ ! -f "$TEXTS_FILE" ] || [ ! -f "$TEXTS_LOCK" ]; then
    echo "Нет текстов хранителя ($TEXTS_FILE) или lock ($TEXTS_LOCK): выкладка идёт из репозитория бота." >&2
    exit 1
  fi
  want="$(awk '$2 == "keeper.json" {print $1}' "$TEXTS_LOCK")"
  have="$(file_sha256 "$TEXTS_FILE")"
  if [ -z "$want" ] || [ "$want" != "$have" ]; then
    echo "Тексты хранителя не совпадают с behavior.lock: python -m logbot.behavior verify." >&2
    exit 1
  fi
  # JSON-строка — допустимая базовая строка TOML (те же экранирования \" \\ \n \uXXXX)
  node -e '
    const s = require("fs").readFileSync(process.argv[1], "utf8");
    JSON.parse(s);
    process.stdout.write("\n[vars]\nKEEPER_TEXTS = " + JSON.stringify(s) + "\n");
  ' "$TEXTS_FILE"
}
trap 'rm -f "$CONFIG"' EXIT

if [ "${1:-}" = "heirs" ]; then
  [ $# -eq 2 ] || usage
  f="$2"
  case "$f" in /*) ;; *) f="$caller_dir/$f" ;; esac
  if [ ! -s "$f" ]; then
    echo "Файл $2 не найден или пуст." >&2
    exit 1
  fi
  if [ -z "$(kv_id_in_config)" ]; then
    echo "В $ENV_FILE нет KEEPER_KV_ID. Сначала выполните ./deploy.sh." >&2
    exit 1
  fi
  render_config
  "${WC[@]}" kv key put heirs_text --path "$f" --binding KEEPER --remote
  echo "Текст наследникам залит в KV heirs_text. {link} хранитель заменит на DRIVE_FOLDER_URL."
  exit 0
fi
[ $# -eq 0 ] || usage

render_config  # без CF_ACCOUNT_ID — подсказка и выход до тестов и входа

echo "1/6 Тесты хранителя"
node --test ./*.test.js

echo "2/6 Вход в Cloudflare"
if ! "${WC[@]}" whoami >/dev/null 2>&1; then
  echo "Не выполнен вход в Cloudflare. Выполните: npx wrangler@4.172.0 login — и запустите скрипт снова." >&2
  exit 1
fi

echo "3/6 Пространство KV"
if [ -z "$(kv_id_in_config)" ]; then
  find_kv() {
    "${WC[@]}" kv namespace list | KV_TITLE="$KV_TITLE" node -e '
      const s = require("fs").readFileSync(0, "utf8");
      const list = JSON.parse(s.slice(s.indexOf("["), s.lastIndexOf("]") + 1));
      const ns = list.find((n) => n.title === process.env.KV_TITLE);
      if (ns) console.log(ns.id);
    '
  }
  id="$(find_kv)"
  if [ -z "$id" ]; then
    "${WC[@]}" kv namespace create "$KV_TITLE" >/dev/null
    id="$(find_kv)"
  fi
  if [ -z "$id" ]; then
    echo "Не удалось создать или найти пространство KV «$KV_TITLE»: wrangler kv namespace list." >&2
    exit 1
  fi
  { grep -v '^KEEPER_KV_ID=' "$ENV_FILE"; printf 'KEEPER_KV_ID=%s\n' "$id"; } > "$ENV_FILE.tmp"
  mv "$ENV_FILE.tmp" "$ENV_FILE"
  render_config
  echo "id пространства KV записан в $ENV_FILE — закоммитьте этот файл в закрытой части (id не секрет)."
fi

echo "4/6 Выкладка Worker"
deploy_out="$("${WC[@]}" deploy 2>&1)" || { printf '%s\n' "$deploy_out" >&2; exit 1; }
printf '%s\n' "$deploy_out"

echo "5/6 Секреты"
value_of() {
  # Последняя строка ИМЯ=значение; кавычки вокруг значения снимаются. Значение уходит только в stdout.
  local v
  v="$(sed -n "s/^$1=//p" .secrets.env | tail -n 1)"
  case "$v" in \"*\") v="${v#\"}"; v="${v%\"}" ;; \'*\') v="${v#\'}"; v="${v%\'}" ;; esac
  printf '%s' "$v"
}
if [ -f .secrets.env ]; then
  chmod 600 .secrets.env
  echo "Значения беру из keeper/.secrets.env"
fi
tg_secret=""
for name in "${SECRETS[@]}"; do
  if [ -f .secrets.env ]; then
    v="$(value_of "$name")"
  else
    read -rs -p "$name (ввод скрыт, пусто — пропустить): " v </dev/tty
    echo
  fi
  if [ -z "$v" ]; then
    if [ "$name" = "HEIRS_CHAT_ID" ]; then
      echo "HEIRS_CHAT_ID пуст — пропускаю: без него при срабатывании хранитель напишет только владельцу."
      continue
    fi
    echo "Нет значения $name. Добавьте его в keeper/.secrets.env и запустите скрипт снова." >&2
    exit 1
  fi
  printf '%s' "$v" | "${WC[@]}" secret put "$name" >/dev/null
  echo "  $name — залит"
  if [ "$name" = "TG_WEBHOOK_SECRET" ]; then tg_secret="$v"; fi
done

echo "6/6 Вебхук Telegram"
url="${KEEPER_URL:-$(printf '%s\n' "$deploy_out" | grep -oE 'https://[A-Za-z0-9.-]+\.workers\.dev' | head -n 1)}"
if [ -z "$url" ]; then
  echo "Не нашёл адрес Worker в выводе deploy. Запустите снова с KEEPER_URL=https://…workers.dev ./deploy.sh" >&2
  exit 1
fi
# Секрет — заголовком через stdin curl (-H @-), чтобы его не было ни в адресе, ни в аргументах.
printf 'X-Keeper-Secret: %s\n' "$tg_secret" | curl -fsS -X POST -H @- "$url/setup"
echo

echo "Готово: $url"
echo "Текст наследникам этот скрипт не трогает. Без него хранитель отправит запасной текст без срока."
echo "Залить текст с сервера: ./deploy.sh heirs <файл> (keeper/README.md)."
