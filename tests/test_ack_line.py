"""Строка «что дальше» сразу после записи (SPEC п. 46): прогноз пачки `Echo.forecast`, одна строка на пачку
(`Echo.hold_line`), отклик убирает её после отправки. Тексты — заглушки ядра, проверяется устройство."""

from __future__ import annotations

import asyncio
from zoneinfo import ZoneInfo

from logbot import echo, texts
from logbot.bot import Bot
from logbot.budget import Budget
from logbot.echo import Echo
from logbot.outbox import Outbox

from fakes import FakeDrive

TZ = ZoneInfo("Europe/Nicosia")


class Advisor:
    """Отклик без модели: лёгкий слой падает (отвечать), `echo` «отправляет» сообщение."""

    def __init__(self, cfg, db, tg, clock):
        from logbot.advisor import OPENAI_MODELS

        self.cfg, self.db, self.tg, self.clock, self.models = cfg, db, tg, clock, OPENAI_MODELS
        self.t = texts  # тексты владельца
        self.sent = []
        self.returns = lambda: False

    async def call(self, *a, **kw):
        from logbot.openai_api import AdvisorError

        raise AdvisorError("no light layer")

    async def archive_for(self, text, exclude=frozenset()):
        return []

    async def echo(self, rows, *a, **kw):
        self.sent.append([r["id"] for r in rows])
        return [900 + len(self.sent)]


def _env(cfg, db, tg, clock):
    async def notify(_t):
        pass

    ob = Outbox(db, FakeDrive(), cfg.media_dir, notify, clock=clock)
    bot = Bot(cfg, db, tg, ob, lambda: {}, clock=clock)
    adv = Advisor(cfg, db, tg, clock)
    bot.echo = Echo(cfg, db, adv, Budget(db, TZ, clock), clock)
    echo.set_mode(db, echo.WAIT)  # строки «через N минут» — в явно выбранном «Через 2 минуты» (умолчание «Сразу», 14.12)
    return bot, adv


def _text(mid, text, date=1_765_000_000):
    return {"update_id": mid, "message": {"message_id": mid, "date": date, "from": {"id": 111},
                                          "chat": {"id": 111, "type": "private"}, "text": text}}


def _go(bot, *updates):
    async def go():
        for u in updates:
            await bot.handle_update(u)
        await bot.drain()

    asyncio.run(go())


def test_wait_line_then_echo_removes_it(cfg, db, tg, clock):
    bot, adv = _env(cfg, db, tg, clock)
    _go(bot, _text(5, "длинная запись про день"), _text(6, "и ещё одна длинная"))
    wait = texts.ACK_WAIT.format(minutes="2 " + texts.ACK_MINUTES[1])
    lines = [m for m in tg.sent if m["text"] == wait]
    assert [m["reply_to"] for m in lines] == [5, 6]
    assert tg.deleted == [{"chat_id": 111, "message_id": lines[0]["message_id"]}]  # строка одна на пачку
    clock.advance(echo.SILENCE)
    assert asyncio.run(bot.echo.tick()) and len(adv.sent) == 1
    assert [d["message_id"] for d in tg.deleted] == [m["message_id"] for m in lines]
    assert db.get(echo.LINE_KEY) is None and tg.edits == []


def test_forecast_kinds(cfg, db, tg, clock):
    bot, adv = _env(cfg, db, tg, clock)
    assert bot.echo.forecast() == ("none", 0)
    _go(bot, _text(5, "ок"))
    assert bot.echo.forecast() == ("none", 0) and tg.sent[-1]["text"] == texts.ACK_BARE
    _go(bot, _text(6, "длинная запись про день"))
    assert bot.echo.forecast() == ("wait", 2)
    echo.set_mode(db, echo.OFF)
    assert bot.echo.forecast() == ("off", 0)
    echo.set_mode(db, echo.NOW)  # п. 272: «Сразу» — без числа минут
    assert bot.echo.forecast() == ("now", 0)
    echo.set_mode(db, echo.WAIT)
    assert not hasattr(echo, "DAILY_MAX")  # LOG-51: дневного предела откликов нет
    bot.echo.budget.commit(0.0, bot.echo.budget.cap)
    assert bot.echo.forecast() == ("budget", 0)


def test_silent_batch_drops_promise(cfg, db, tg, clock):
    bot, adv = _env(cfg, db, tg, clock)
    _go(bot, _text(5, "длинная запись про день"))
    echo.set_mode(db, echo.OFF)
    clock.advance(echo.SILENCE)
    assert not asyncio.run(bot.echo.tick()) and adv.sent == [] and tg.deleted == []
    assert [e["text"] for e in tg.edits] == [texts.ACK_BARE]


def test_line_without_promise_is_kept(cfg, db, tg, clock):
    bot, adv = _env(cfg, db, tg, clock)
    echo.set_mode(db, echo.OFF)
    _go(bot, _text(5, "длинная запись про день"))
    assert tg.sent[-1]["text"] == texts.ACK_OFF and db.get(echo.LINE_KEY)["promise"] is False
    clock.advance(echo.SILENCE)
    assert not asyncio.run(bot.echo.tick()) and tg.deleted == [] and tg.edits == []
