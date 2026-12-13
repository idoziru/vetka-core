"""Основной рубильник (SPEC §6): 120 дней без связи → сообщение наследникам в группу log_diary.

Решения принимают чистые функции (`plan`, `in_window`, `next_drill`), побочные действия — `Switch`.
В группу пишет ТОЛЬКО `Switch.fire()`. Отметка о срабатывании ставится до отправки,
поэтому сбой после отправки не даст второго сообщения.

LOG-26 этап 6: `Switch(enabled=…)` — флаг владельца «Оставить дневник близким» (`control.features`, ключ `heirs`).
Выключен — `tick()` ничего не делает: нет предупреждений, учебных тревог и срабатывания. Признак связи (`touch`),
«Я здесь» и отсчёт `last_contact` от флага не зависят. Старая ветка хранителя (`keeper/`) флагом не управляется.
LOG-26 этап 7: `enabled` ложно и после `python -m logbot.migrate keeper on` (`keeper_on_drive`): передачу владельца,
как у гостей, ведёт `heirs.py` по ответам хранителя, а этот рубильник в `log_diary` больше не пишет.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import time
from datetime import datetime
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from . import fmt, texts
from .loops import LoopSpec, run_loop
from .telegram import buttons, split_text

log = logging.getLogger(__name__)

DAY = 86400
DEADLINE_DAYS = 120
WARN_DAYS = (14, 3)
WINDOW_HOURS = (10, 22)
CHECK_EVERY = 30 * 60


def touch(db, ts: float) -> None:
    """Признак связи: сообщение владельца, «Я здесь», отметка моста."""
    if ts > (db.get("last_contact") or 0):
        db.set("last_contact", ts)


def in_window(now: float, tz: ZoneInfo) -> bool:
    h = datetime.fromtimestamp(now, tz).hour
    return WINDOW_HOURS[0] <= h < WINDOW_HOURS[1]


def add_month(dt: datetime) -> datetime:
    y, m = (dt.year + 1, 1) if dt.month == 12 else (dt.year, dt.month + 1)
    for day in (dt.day, 30, 29, 28):
        try:
            return dt.replace(year=y, month=m, day=day)
        except ValueError:
            continue
    raise AssertionError("unreachable")


def next_drill(last_drill: float | None, started: float, tz: ZoneInfo) -> float:
    """Первая учебная тревога — в день запуска после 12:00, дальше раз в календарный месяц."""
    if last_drill is None:
        return datetime.fromtimestamp(started, tz).replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
    return add_month(datetime.fromtimestamp(last_drill, tz)).timestamp()


def days_left(now: float, last_contact: float) -> float:
    return (last_contact + DEADLINE_DAYS * DAY - now) / DAY


def plan(now: float, last_contact: float, st: dict, started: float, tz: ZoneInfo) -> list[str]:
    """Что сделать сейчас: fire | warn3 | warn14 | drill. Вне окна 10–22 — ничего."""
    if not in_window(now, tz):
        return []
    left = days_left(now, last_contact)
    acts: list[str] = []
    if left <= 0:
        if st.get("fired_for") != last_contact:
            acts.append("fire")
    elif left <= WARN_DAYS[1]:
        if st.get("warn3_for") != last_contact:
            acts.append("warn3")
    elif left <= WARN_DAYS[0]:
        if st.get("warn14_for") != last_contact:
            acts.append("warn14")
    if "fire" not in acts and now >= next_drill(st.get("last_drill"), started, tz):
        acts.append("drill")
    return acts


def here_markup() -> dict:
    return buttons([(texts.HERE_BUTTON, "here")])


class Heirs:
    """Текст для наследников: `log-data/heirs_message.md`, меняется только после «Да» владельца."""

    def __init__(self, path: Path, link: str, db, tg, owner_id: int):
        self.path = path
        self.link = link
        self.db = db
        self.tg = tg
        self.owner_id = owner_id

    def raw(self) -> str:
        try:
            return self.path.read_text(encoding="utf-8")
        except FileNotFoundError:  # в тексте по умолчанию срок — из DEADLINE_DAYS
            return texts.DEFAULT_HEIRS_MESSAGE.replace("{days}", str(DEADLINE_DAYS))

    def text(self) -> str:
        return self.raw().replace("{link}", self.link)

    async def propose(self, text: str) -> None:
        pid = secrets.token_hex(4)
        self.db.set("heirs_proposal", {"id": pid, "text": text})
        # подпись (LOG-18) — в последнем куске, над кнопками
        chunks = fmt.split_with_caption(texts.HEIRS_PROPOSAL.format(text=text.strip()), texts.CAPTION_BUTTONS)
        for i, chunk in enumerate(chunks):
            markup = buttons([(texts.HEIRS_YES, f"heirs:yes:{pid}"), (texts.HEIRS_NO, f"heirs:no:{pid}")]) \
                if i == len(chunks) - 1 else None
            await self.tg.send_message(self.owner_id, chunk, reply_markup=markup)

    def decide(self, pid: str | None, yes: bool) -> str:
        p = self.db.get("heirs_proposal")
        if not p or (pid is not None and p["id"] != pid):
            return texts.HEIRS_NONE
        self.db.set("heirs_proposal", None)
        if not yes:
            return texts.HEIRS_REJECTED
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(p["text"].strip() + "\n", encoding="utf-8")
        os.replace(tmp, self.path)
        return texts.HEIRS_APPLIED

    async def on_callback(self, rest: str) -> str:
        answer, _, pid = rest.partition(":")
        return self.decide(pid, answer == "yes")

    async def handle_text(self, text: str) -> bool:
        """Ответ «да»/«нет» текстом, пока ждёт предложение. True — сообщение съедено, это не запись."""
        if not self.db.get("heirs_proposal"):
            return False
        word = text.strip().lower().rstrip(".!")
        if word not in ("да", "нет"):
            return False
        await self.tg.send_message(self.owner_id, self.decide(None, word == "да"))
        return True


class Switch:
    def __init__(self, cfg, db, tg, heirs: Heirs, status: Callable[[], dict],
                 clock: Callable[[], float] = time.time, enabled: Callable[[], bool] = lambda: True):
        self.cfg = cfg
        self.enabled = enabled  # этап 6: флаг «Оставить дневник близким», этап 7: и не `keeper on`; ложно — tick() пуст
        self.db = db
        self.tg = tg
        self.heirs = heirs
        self.status = status
        self.clock = clock

    def last_contact(self) -> float:
        """На пустой БД срок считается от первого запуска, а не от нуля."""
        lc = self.db.get("last_contact")
        if lc is None:
            lc = self.started()
            self.db.set("last_contact", lc)
        return lc

    def started(self) -> float:
        st = self.db.get("switch_started")
        if st is None:
            st = self.clock()
            self.db.set("switch_started", st)
        return st

    def days_left(self) -> int:
        return max(0, int(days_left(self.clock(), self.last_contact())))

    async def tick(self) -> list[str]:
        if not self.enabled():  # этап 6: передача близким выключена человеком
            return []
        now = self.clock()
        lc = self.last_contact()
        st = self.db.get("switch", {}) or {}
        acts = plan(now, lc, st, self.started(), self.cfg.tz)
        for act in acts:
            if act == "fire":
                st["fired_for"] = lc  # до отправки: падение процесса после отправки не даст повтора
                self.db.set("switch", st)
                try:
                    await self.fire()
                except Exception as e:
                    # Telegram явно не принял сообщение — повторим на следующей проверке:
                    # лишнее сообщение в группе лучше, чем ни одного
                    log.error("switch fire failed: %s", type(e).__name__)
                    st.pop("fired_for", None)
                    self.db.set("switch", st)
            elif act in ("warn14", "warn3"):
                # Предупреждение уходит только владельцу, поэтому отметку ставим после доставки:
                # при сбое Telegram следующая проверка повторит его, а не промолчит до срабатывания.
                silent = int((now - lc) / DAY)
                if await self._owner(texts.WARN.format(silent=silent, left=max(1, round(days_left(now, lc)))),
                                     here_markup()):
                    st["warn14_for"] = lc
                    if act == "warn3":
                        st["warn3_for"] = lc
                    self.db.set("switch", st)
            elif act == "drill":
                if await self.drill():  # не дошла — повторим на следующей проверке
                    st["last_drill"] = now
                    self.db.set("switch", st)
        return acts

    async def fire(self) -> None:
        """Настоящее срабатывание. Единственное место, где бот пишет в группу наследников."""
        if not self.cfg.heirs_chat_id:
            await self._owner(texts.FIRED_NO_GROUP)
            return
        for chunk in split_text(self.heirs.text()):
            await self.tg.send_message(self.cfg.heirs_chat_id, chunk)
        log.warning("switch fired")
        await self._owner(texts.FIRED_OWNER)

    async def drill(self) -> bool:
        """Учебная тревога — только владельцу. True, если Telegram принял все части."""
        s = self.status()
        text = texts.DRILL.format(heirs=self.heirs.text().strip(), bridge=s["bridge"], queue=s["queue"],
                                  sync=s["sync"], days=self.days_left())
        chunks = split_text(text)
        for i, chunk in enumerate(chunks):
            if not await self._owner(chunk, here_markup() if i == len(chunks) - 1 else None):
                return False
        return True

    async def _owner(self, text: str, markup: dict | None = None) -> bool:
        """Сообщение владельцу. Ошибку не пробрасывает, а возвращает False."""
        try:
            await self.tg.send_message(self.cfg.owner_id, text, reply_markup=markup)
            return True
        except Exception as e:
            log.warning("switch owner message: %s", type(e).__name__)
            return False

    def loop_spec(self) -> LoopSpec:
        """Проверка рубильника (LOG-26: исполняет `loops.Dispatcher`): сразу после старта, затем раз в `CHECK_EVERY`."""
        return LoopSpec("switch", self.tick, CHECK_EVERY, label="switch tick")

    async def run(self, stop: asyncio.Event) -> None:
        await run_loop(self.loop_spec(), stop)
