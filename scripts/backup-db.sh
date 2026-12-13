#!/usr/bin/env bash
# Копия базы бота перед выкладкой (LOG-26 этап 1): control.db — через `sqlite3 .backup` (онлайн, бот может
# работать), без CLI sqlite3 — через sqlite3.Connection.backup из .venv (не системный python3, без sudo).
# LOG-40: log.db в корне <data_dir> — прежний ящик владельца (старый режим); он не копируется, ящики людей лежат
# в users/<uuid4>/ и сюда не попадают. Копия проверяется `PRAGMA integrity_check`. Хранятся последние KEEP (10) копий.
# Свободного места должно быть не меньше двух размеров control.db. Любой сбой — код ≠ 0: remote-deploy.sh падает
# до restart.
#
#   bash core/scripts/backup-db.sh <data_dir> <backup_dir> <метка> [python]
#   bash core/scripts/backup-db.sh /home/web/log-data /home/web/log-backups "$(git rev-parse --short HEAD)" .venv/bin/python
set -euo pipefail

data="$1"
bk="$2"
tag="$3"
py="${4:-.venv/bin/python}"
keep="${KEEP:-10}"

if [ ! -f "$data/control.db" ]; then
  echo "control.db нет — бэкап пропущен (первая установка)"
  exit 0
fi
mkdir -p "$bk"
size=$(stat -c %s "$data/control.db" 2>/dev/null || stat -f %z "$data/control.db")
free=$(( $(df -Pk "$bk" | awk 'NR == 2 {print $4}') * 1024 ))
if [ "$free" -lt $(( size * 2 )) ]; then
  echo "мало места для бэкапа: свободно $free байт, нужно $(( size * 2 ))"
  exit 1
fi

ts="$(date -u +%Y%m%d-%H%M%S)-$tag"
for name in control; do
  src="$data/$name.db"
  dst="$bk/$name-$ts.db"
  if command -v sqlite3 >/dev/null 2>&1; then
    sqlite3 "$src" ".backup '$dst'"
  else
    "$py" -I -c 'import sqlite3, sys
s, d = sqlite3.connect(sys.argv[1]), sqlite3.connect(sys.argv[2])
s.backup(d)
d.close()
s.close()' "$src" "$dst"
  fi
  check=$("$py" -I -c 'import sqlite3, sys
print(sqlite3.connect(sys.argv[1]).execute("PRAGMA integrity_check").fetchone()[0])' "$dst")
  if [ "$check" != "ok" ]; then
    echo "копия $name.db не прошла integrity_check"
    exit 1
  fi
  echo "бэкап $name.db: $dst"
  ls -1t "$bk/$name-"*.db | tail -n +$(( keep + 1 )) | while IFS= read -r old; do rm -f -- "$old"; done
done
