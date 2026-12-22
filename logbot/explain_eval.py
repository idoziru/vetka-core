"""Эталоны объяснения о самом человеке (LOG-91): одна придуманная запись — настоящий путь `echo.Echo.tick` без Telegram и сети.

Модуль зовут `voice_eval --only explain` и `scripts/compare_explain.py`. Скрипт загружает этот файл и поверх прежней версии `logbot`, поэтому
здесь только то, что есть в обеих: `Db`, `memory.triage`, `Echo`. Нового модуля `explain` здесь не касаемся: объяснение видно по
`state.explain`, а не по словам.

Записи `setup` проходят лёгкий слой, как обычные записи в свой день, но отклика на них нет.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import echo, memory
from .db import Db

NOW = datetime(2026, 12, 21, 19, 0, tzinfo=ZoneInfo("Europe/Nicosia")).timestamp()  # часы неподвижны: от них зависят задания модели
LONG_AGO = 40  # дней назад лежит нейтральная запись: иначе эталон был бы первой записью человека
PATH = Path(__file__).resolve().parents[2] / "tests" / "data" / "voice_explain.json"


def load(path: Path = PATH) -> list[dict]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


class Clock:
    def __init__(self, now: float):
        self.t = now

    def __call__(self) -> float:
        return self.t


class Outbox:
    """Вместо Telegram: сообщения остаются здесь; другой вызов — ошибка."""

    def __init__(self):
        self.said: dict[int, str] = {}
        self._next = 1000

    async def send_message(self, chat_id, text, **kw):
        self._next += 1
        self.said[self._next] = text
        return {"message_id": self._next}

    async def edit_message_text(self, chat_id, message_id, text, **kw):
        self.said[message_id] = text
        return {"message_id": message_id}

    async def delete_message(self, chat_id, message_id):
        self.said.pop(message_id, None)

    async def send_chat_action(self, *a, **kw):
        return None


def _add(db, text: str, at: float, tz) -> int:
    when = datetime.fromtimestamp(at, tz)
    return db.add_entry(day=when.strftime("%Y-%m-%d"), time=when.strftime("%H:%M"), text=text, created=at, source="tg")


def explained(db) -> bool:
    st = db.get("explain")
    return bool(isinstance(st, dict) and st.get("given"))


async def play(g: dict, make_advisor, now: float = NOW) -> dict:
    """Один эталон на пустой памяти → {"id", "turns": [{"me", "vetka": [...]}], "explained", "traits"}. `make_advisor(db, tg, clock)`."""
    db, tg, clock = Db(":memory:"), Outbox(), Clock(now)
    try:
        adv = make_advisor(db, tg, clock)
        tz = adv.cfg.tz
        _add(db, "—", now - LONG_AGO * 86400, tz)
        for s in g.get("setup") or []:
            when = datetime.fromtimestamp(now, tz) - timedelta(days=s["days_ago"])
            clock.t = when.timestamp()
            await memory.triage(adv, [db.entry(_add(db, s["text"], clock.t, tz))])
        clock.t = now
        bot = echo.Echo(adv.cfg, db, adv, adv.budget, clock)
        turns = [await _turn(bot, db, tg, clock, g["text"], tz)]
        traits = [r["text"] for r in db.q("SELECT text FROM card WHERE kind='trait' AND state='live' ORDER BY id")]
        return {"id": g["id"], "turns": turns, "explained": explained(db), "traits": traits}
    finally:
        db.close()


async def _turn(bot, db, tg, clock, text: str, tz) -> dict:
    before = set(tg.said)
    bot.note(_add(db, text, clock.t, tz), True)
    clock.t += 5
    await bot.tick()
    return {"me": text, "vetka": [t for i, t in sorted(tg.said.items()) if i not in before]}
