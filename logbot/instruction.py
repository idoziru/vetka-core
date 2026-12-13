"""Выкладка файла «Инструкция советчика.md» на Диск владельца (LOG-26 этап 4).

Одноразовая безопасная команда вместо ручной перезаписи мостом:

1. читает файл мостом владельца (`read`); нет файла — записывает;
2. текст уже новый (`NEW_SHA256` — хеш `texts.ADVISOR_INSTRUCTION`) — «уже актуально», код 0;
3. текст не равен ПРЕДЫДУЩЕЙ версии (`PREV_SHA256`) — файл правили руками: «не записываю», код 2, без записи;
4. перед записью читает ещё раз: хеш и `modified_ms` те же, иначе код 2 (файл сменился между чтениями);
5. `put_text`, затем контрольное чтение: хеш должен стать новым, иначе код 3.

`--dry-run` — только сверка, без записи. Адрес моста и секрет не печатаются; ошибки моста — тип и операция.
Условной записи в Apps Script нет, поэтому гонка «прочитали — человек правит — записали» сужена повторным
чтением, но не закрыта. Запускает владелец после выкладки, не workflow:

    cd ~/log && set -a && . ~/log-secrets/.env && set +a && .venv/bin/python -m logbot.instruction push --dry-run
    cd ~/log && set -a && . ~/log-secrets/.env && set +a && .venv/bin/python -m logbot.instruction push
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import sys

import aiohttp

from . import texts
from .bridge import Bridge, BridgeError
from .config import load_config

# Файл в корне папки дневника; его же читает хранитель (до LOG-26 этап 5 константа жила в модуле инструментов MCP)
INSTRUCTIONS_PATH = "Инструкция советчика.md"

# ADVISOR_INSTRUCTION от cdb72e4 до LOG-26 этапа 3 включительно («ты прочитал»)
PREV_SHA256 = "9ab540403602c934189e0875459c4c70c2cca5396fac8835c0b68dd002625d09"

OK, MANUAL, FAILED = 0, 2, 3


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


async def push(bridge, new_text: str, dry_run: bool = False, out=print) -> int:
    """Сверка и запись. Возвращает код выхода: 0 — записано или уже актуально, 2 — правили руками
    (или файл сменился между чтениями), без записи; 3 — контрольное чтение не совпало или мост не ответил."""
    new_sha = sha(new_text)
    try:
        cur = await bridge.call("read", path=INSTRUCTIONS_PATH)
        if cur.get("exists"):
            cur_sha = sha(cur.get("text", ""))
            if cur_sha == new_sha:
                out("Инструкция на Диске уже актуальна, запись не нужна.")
                return OK
            if cur_sha != PREV_SHA256:
                out("Файл на Диске правили руками (не совпадает с прежней версией), не записываю. "
                    "Сверьте и перенесите правки вручную.")
                return MANUAL
            if dry_run:
                out("Файл на Диске — прежняя версия, push заменит его новой. --dry-run: запись не делаю.")
                return OK
            again = await bridge.call("read", path=INSTRUCTIONS_PATH)
            if (not again.get("exists") or sha(again.get("text", "")) != cur_sha
                    or again.get("modified_ms") != cur.get("modified_ms")):
                out("Файл на Диске изменился между чтениями, не записываю. Запустите команду ещё раз.")
                return MANUAL
        elif dry_run:
            out("Файла на Диске нет, push его создаст. --dry-run: запись не делаю.")
            return OK
        await bridge.call("put_text", path=INSTRUCTIONS_PATH, text=new_text)
        check = await bridge.call("read", path=INSTRUCTIONS_PATH)
    except BridgeError as e:
        out(f"Мост не ответил: {e}")
        return FAILED
    if not check.get("exists") or sha(check.get("text", "")) != new_sha:
        out("Записала, но контрольное чтение не совпало с новой версией. Проверьте файл на Диске руками.")
        return FAILED
    out("Инструкция на Диске обновлена, контрольное чтение совпало.")
    return OK


async def _main(dry_run: bool) -> int:
    cfg = load_config()
    async with aiohttp.ClientSession() as session:
        bridge = Bridge(session, cfg.bridge_url, cfg.bridge_secret)
        if not bridge.configured:
            print("Мост владельца не настроен (BRIDGE_URL, BRIDGE_SECRET).")
            return FAILED
        return await push(bridge, texts.ADVISOR_INSTRUCTION, dry_run)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m logbot.instruction")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("push", help="перезаписать инструкцию на Диске, если там прежняя версия")
    p.add_argument("--dry-run", action="store_true", help="только сверка, без записи")
    args = ap.parse_args(argv)
    return asyncio.run(_main(args.dry_run))


if __name__ == "__main__":
    sys.exit(main())
