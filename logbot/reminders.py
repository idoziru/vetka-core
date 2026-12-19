"""Напоминание о шаге (LOG-15, SPEC §5б, §6): «⏰ Напомнить о шаге» под разбором → через 7 дней
«Неделю назад ты собирался: <шаг>. Получилось?».

Шаг — строка «Шаг: …» сохранённого разбора (`fmt.step_line`); разбора уже нет — из текста нажатого сообщения.
Повторное нажатие дубля не создаёт: по id разбора, а у вытесненного разбора — по тексту шага.
Хранится в `state.step_reminders` до отправки, не больше 5 одновременно и не дольше срока + 14 дней:
неотправленное к этому сроку удаляется молча. Удаление записи стирает шаги, чей период её включает (`drop_covering`).

Отправка — как у подсказок (SPEC §6): в окне 10–22 по Europe/Nicosia, не раньше срока, и молчит, пока основной
рубильник предупреждает (`hints.switch_warning`): напоминание откладывается, а не теряется. Само напоминание
не признак связи. Reply на него — запись, но тихая (`marks.mark_step` → `Bot._quiet`): не продлевает ни основной
рубильник, ни хранителя. Внизу подпись `texts.CAPTION_STEP` (LOG-18). Текст напоминания 30 дней лежит
в `bot_msgs` (LOG-19): у записи-ответа цитата «Бот (напоминание о шаге…)». Решения — чистые функции (время аргументом), побочные действия — `Reminders`.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from datetime import datetime
from typing import Callable

from . import fmt, marks, life, texts
from .hints import switch_warning
from .loops import LoopSpec, run_loop
from .persona import OWNER

log = logging.getLogger(__name__)

STATE_KEY = "step_reminders"
DELAY = 7 * 86400
EXPIRE_AFTER = 14 * 86400
MAX_ITEMS = 5
FIRST_DELAY = 120
CHECK_EVERY = 30 * 60
ANSWER_STEP_CHARS = 120  # ответ на нажатие (всплывашка Telegram) — до 200 знаков
# разбора уже нет, период неизвестен: такой шаг стирается удалением любой записи
ANY_START, ANY_END = "0000-01-01", "9999-12-31"


def due_now(now: float, item: dict, warning: bool, tz) -> bool:
    return now >= item["due"] and life.in_window(now, tz) and not warning


def expired(now: float, item: dict) -> bool:
    return now > item["due"] + EXPIRE_AFTER


def drop_covering(db, day: str) -> None:
    """Удалить шаги разборов, чей период включает день (вызывается внутри транзакции удаления записи)."""
    items = db.get(STATE_KEY) or []
    kept = [i for i in items if not (i.get("start", ANY_START) <= day <= i.get("end", ANY_END))]
    if kept != items:
        db.set(STATE_KEY, kept)


class Reminders:
    def __init__(self, cfg, db, tg, clock: Callable[[], float] = time.time):
        self.cfg = cfg
        self.t = texts.view(getattr(cfg, "persona", None) or OWNER)  # LOG-26 этап 4: гостю — на «вы»
        self.db = db
        self.tg = tg
        self.clock = clock

    def _items(self) -> list[dict]:
        items = self.db.get(STATE_KEY)
        return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []

    def add(self, rid: str, message_text: str = "") -> str:
        """Кнопка под разбором → ответ на нажатие («Напомню 17.12: …» или «В разборе нет шага.»)."""
        row = self.db.review(rid)
        if row is not None:
            step, start, end, rid_val = fmt.step_line(row["html"]), row["start"], row["end"], row["id"]
        else:
            step, start, end, rid_val = fmt.step_line(fmt.esc(message_text)), ANY_START, ANY_END, None
        if not step:
            return texts.STEP_NONE
        now = self.clock()
        items = [i for i in self._items() if not expired(now, i)]
        # разбор сохранён — дубль по его id; вытеснен — по тексту шага (тот же шаг, нажатый повторно)
        same = next((i for i in items if (i.get("rid") == rid_val if rid_val is not None
                                          else i.get("step") == step)), None)
        if same is None:
            same = {"id": secrets.token_hex(4), "rid": rid_val, "step": step, "start": start, "end": end,
                    "due": now + DELAY, "created": now}
            items = (items + [same])[-MAX_ITEMS:]
            self.db.set(STATE_KEY, items)
        date = datetime.fromtimestamp(same["due"], self.cfg.tz).strftime("%d.%m")
        short = same["step"] if len(same["step"]) <= ANSWER_STEP_CHARS else same["step"][:ANSWER_STEP_CHARS] + "…"
        return texts.STEP_ADDED.format(date=date, step=short)

    async def tick(self) -> bool:
        """Отправить одно подошедшее напоминание. True — ушло. Сбой Telegram — повтор на следующей проверке."""
        try:
            now = self.clock()
            items = self._items()
            kept = [i for i in items if not expired(now, i)]
            if kept != items:
                self.db.set(STATE_KEY, kept)
            warning = switch_warning(now, self.db.get("last_contact"), self.db.get("switch") or {})
            item = next((i for i in kept if due_now(now, i, warning, self.cfg.tz)), None)
            if item is None:
                return False
            body = self.t.STEP_REMINDER.format(step=item["step"][:1].upper() + item["step"][1:])
            msg = await self.tg.send_message(self.cfg.owner_id, body + "\n\n" + self.t.CAPTION_STEP)  # шаг ≤ 300 знаков
            now = self.clock()
            marks.mark_step(self.db, [msg["message_id"]], now)
            marks.remember(self.db, [msg["message_id"]], "step", body, now, now)
            self.db.set(STATE_KEY, [i for i in self._items() if i.get("id") != item["id"]])
            return True
        except Exception as e:
            log.warning("reminders: %s", type(e).__name__)
            return False

    def loop_spec(self) -> LoopSpec:
        """Напоминания о шаге (LOG-26: исполняет `loops.Dispatcher`): через `FIRST_DELAY`, затем раз в `CHECK_EVERY`."""
        return LoopSpec("reminders", self.tick, CHECK_EVERY, first_delay=FIRST_DELAY, label="reminders tick")

    async def run(self, stop: asyncio.Event) -> None:
        await run_loop(self.loop_spec(), stop)
