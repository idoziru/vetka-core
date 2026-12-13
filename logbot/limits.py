"""Лимит гостя и общий потолок гостей (LOG-26 этап 4; решения владельца 2026-12-12, LOG-27-answers п. 5).

- У гостя $20 в календарный месяц UTC (`GUEST_MONTH_USD`) на всё, что пишет таблица `usage` его ящика: чат-модели,
  лёгкий слой и расшифровку. Счётчик — `control.guest_spend` (переживает 30-дневную чистку `usage`,
  не зависит от пояса ящика). Строки `eval:` не считаются.
- На 80 % (`WARN_SHARE`) — одно предупреждение на уровне лимита с кнопкой «Попросить продлить».
- Вызов, чей резерв по худшему случаю не помещается в остаток, не идёт: гость блокируется («демо-доступ закончился»,
  `guest_limit.blocked_at`). Блок липкий: держится и в новом месяце, пока владелец не продлит (`/extend`). Продление
  даёт ещё $20 до конца месяца: лимит месяца — 20 × (1 + продлений); с нового месяца — снова $20. Состояние лимита
  только чтением (`Limits.view`) — для админки: строка лимита при этом не создаётся.
- LOG-26 этап 8: обе суммы — горячие настройки `control.db` (`settings.guest_month_usd`, `settings.pool_month_usd`),
  их меняет владелец в веб-админке без рестарта; нет ключа или значение вне диапазона — прежние $20 и $100.
- Общий потолок гостей $100 в месяц (`POOL_MONTH_USD`): сумма трат всех гостей. Исчерпан — вызовы моделей у всех
  гостей прекращаются до 1-го числа UTC, владелец не затронут (его ящик пишет только в свой `log.db`).
- Потолок владельца $15 и его резерв не меняются: `GuestBudget` — подкласс `Budget` только в ящике гостя, его `cap`
  бесконечен, чтобы пороги 80 % откликов и сообщений первым не срабатывали раньше лимита.
- После блока: записи не принимаются (`GuestLimit.gate` в `Bot._message`), на сообщение — короткий ответ (полный
  текст не чаще раза в сутки), кризисные слова — кризисный ответ без модели с контактами страны. `/sos` и «Попросить
  продлить» работают.

Гонка резервов между ящиками для потолка $100 не закрыта: у каждого ящика свой резерв, перерасход — не больше
суммы вызовов в полёте у разных гостей (центы при 5–10 людях).
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from datetime import datetime, timezone
from typing import Callable

from . import access, memory, texts
from .budget import Budget, BudgetExhausted
from .telegram import TelegramError, buttons

log = logging.getLogger(__name__)

GUEST_MONTH_USD = 20.0  # умолчание лимита гостя; с этапа 8 — `settings.guest_month_usd` (`guest_month`)
POOL_MONTH_USD = 100.0  # умолчание потолка гостей; с этапа 8 — `settings.pool_month_usd` (`pool_month`)
GUEST_KEY = "guest_month_usd"
POOL_KEY = "pool_month_usd"
GUEST_RANGE = (1.0, 200.0)  # допустимые значения в админке, $
POOL_RANGE = (1.0, 1000.0)
WARN_SHARE = 0.8
SHORT_EVERY = 86400.0  # полный текст лимита в ответ на сообщение — раз в сутки
ASK_EVERY = 86400.0  # «Попросить продлить» — раз в сутки
LIMIT_PREFIX = "lim"  # кнопка гостя: lim:ask
EXTEND_PREFIX = "ext"  # кнопка владельца под просьбой: ext:<слово>


def month(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m")


def _setting(control, key: str, default: float, bounds: tuple[float, float]) -> float:
    value = control.get_setting(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not bounds[0] <= value <= bounds[1]:
        return default  # пусто или испорчено руками — прежнее умолчание
    return float(value)


def guest_month(control) -> float:
    """Лимит гостя на месяц, $ (LOG-26 этап 8): горячая настройка `settings.guest_month_usd`, нет — $20."""
    return _setting(control, GUEST_KEY, GUEST_MONTH_USD, GUEST_RANGE)


def pool_month(control) -> float:
    """Общий потолок гостей на месяц, $ (LOG-26 этап 8): `settings.pool_month_usd`, нет — $100."""
    return _setting(control, POOL_KEY, POOL_MONTH_USD, POOL_RANGE)


class LimitReached(BudgetExhausted):
    """Лимит гостя (`own`) или общий потолок гостей (`pool`): обработчики `BudgetExhausted` срабатывают как раньше."""

    def __init__(self, spent: float, why: str):
        super().__init__(spent)
        self.why = why


class Limits:
    """Счёт и состояние лимитов поверх `control.db`; один на процесс (`box.Shared.limits`)."""

    def __init__(self, control, clock: Callable[[], float] = time.time):
        self.control = control
        self.clock = clock

    def month(self) -> str:
        return month(self.clock())

    def add(self, uid: int, usd: float) -> None:
        if usd and usd > 0:
            self.control.spend_add(uid, self.month(), float(usd))

    def spent(self, uid: int) -> float:
        return self.control.spend_of(uid, self.month())

    def pool_spent(self) -> float:
        return self.control.spend_pool(self.month())

    def row(self, uid: int) -> dict:
        return self.control.limit_row(uid, self.month())

    def guest_month(self) -> float:
        return guest_month(self.control)

    def pool_month(self) -> float:
        return pool_month(self.control)

    def allowance(self, uid: int) -> float:
        return self.guest_month() * (1 + self.row(uid)["extensions"])

    def blocked(self, uid: int) -> bool:
        return self.row(uid)["blocked_at"] is not None

    def pool_full(self) -> bool:
        return self.pool_spent() >= self.pool_month()

    def state(self, uid: int) -> str:
        """`blocked` | `pool` | `warn` | `ok`."""
        if self.blocked(uid):
            return "blocked"
        if self.pool_full():
            return "pool"
        return "warn" if self.spent(uid) >= WARN_SHARE * self.allowance(uid) else "ok"

    def view(self, uid: int) -> str:
        """То же, что `state`, только чтением (админка, этап 8): строка лимита не создаётся и не сдвигается на новый
        месяц. `blocked` | `pool` | `warn` | `ok`."""
        row = self.control.limit_peek(uid)
        if row is not None and row["blocked_at"] is not None:
            return "blocked"
        if self.pool_full():
            return "pool"
        ext = row["extensions"] if row is not None and row["month"] == self.month() else 0
        return "warn" if self.spent(uid) >= WARN_SHARE * self.guest_month() * (1 + ext) else "ok"

    def extend(self, uid: int, asked: bool = False) -> bool:
        return self.control.limit_extend(uid, self.month(), asked)


class GuestBudget(Budget):
    """Бюджет ящика гостя: месяц UTC, лимит — `Limits.allowance`, плюс общий потолок. Резерв по худшему случаю."""

    def __init__(self, db, uid: int, limits: Limits, clock: Callable[[], float] = time.time):
        super().__init__(db, timezone.utc, clock, cap=math.inf)
        self.uid = uid
        self.limits = limits
        self.on_block: Callable[[str], None] | None = None  # GuestLimit.blocked_now: текст и метрика фоном

    def spent(self, now: float | None = None) -> float:
        return self.limits.spent(self.uid)

    def blocked(self) -> bool:
        """Ранний выход Echo, Proactive и разговора: вызовов моделей больше не будет."""
        return self.limits.blocked(self.uid) or self.limits.pool_full()

    def reserve(self, est: float) -> None:
        spent = self.spent()
        if self.limits.blocked(self.uid):
            raise LimitReached(spent, "own")
        if spent + self._reserved + est > self.limits.allowance(self.uid):
            self.limits.control.limit_block(self.uid)
            self._blocked("own")
            raise LimitReached(spent, "own")
        if self.limits.pool_spent() + self._reserved + est > self.limits.pool_month():
            self._blocked("pool")
            raise LimitReached(spent, "pool")
        self._reserved += est

    def _blocked(self, why: str) -> None:
        if self.on_block is not None:
            try:
                self.on_block(why)
            except Exception as e:
                log.error("limits: on_block: %s", type(e).__name__)

    def commit(self, est: float, actual: float) -> None:
        """Резерв снимается; трату считает `usage.Recorder.on_spend` (строка `usage` с ценой)."""
        self._reserved = max(0.0, self._reserved - est)

    def spent_line(self, now: float | None = None) -> str:
        from .budget import MONTHS_PREP
        from .guest_texts import VY

        now = self.clock() if now is None else now
        m = MONTHS_PREP[datetime.fromtimestamp(now, timezone.utc).month - 1]
        return VY["MINIAPP_SPENT"].format(month=m, spent=self.spent(), cap=self.limits.allowance(self.uid))

    def exhausted_text(self, spent: float | None = None) -> str:
        return access.T_LIMIT_REACHED


class GuestLimit:
    """Лимит в ящике гостя: трата после вызова, предупреждение, текст блока, вход сообщений при блоке, просьба
    продлить. Тексты гостю — на «вы» (`access.T_LIMIT_*`), владельцу — только слово (`texts.LIMIT_ASK`)."""

    def __init__(self, uid: int, limits: Limits, tg, persona, metrics=None):
        self.uid = uid
        self.limits = limits
        self.control = limits.control
        self.tg = tg
        self.persona = persona
        self.metrics = metrics
        self._tasks: set[asyncio.Task] = set()

    def _track(self, kind: str, **props) -> None:
        if self.metrics is not None:
            self.metrics.track(self.uid, kind, **props)

    def _bg(self, coro) -> None:
        try:
            task = asyncio.get_running_loop().create_task(coro)
        except RuntimeError:  # вне цикла событий (синхронный тест) — не отправляем
            coro.close()
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    @staticmethod
    def markup() -> dict:
        return buttons([(access.B_LIMIT_ASK, f"{LIMIT_PREFIX}:ask")])

    async def _send(self, text: str, markup: dict | None = None) -> bool:
        try:
            await self.tg.send_message(self.uid, text, reply_markup=markup)
            return True
        except TelegramError as e:
            log.warning("limits: send: %s", type(e).__name__)
            return False

    # --- после траты ---------------------------------------------------------------------------------
    def after_spend(self, usd: float) -> None:
        """`usage.Recorder.on_spend`: трата строки `usage` → счётчик месяца; 80 % — одно предупреждение."""
        self.limits.add(self.uid, usd)
        row = self.limits.row(self.uid)
        if row["blocked_at"] is None and not row["warned"] \
                and self.limits.spent(self.uid) >= WARN_SHARE * self.limits.allowance(self.uid) \
                and self.control.limit_warn(self.uid):
            self._track("limit_warn")
            self._bg(self._send(access.T_LIMIT_WARN, self.markup()))

    def blocked_now(self, why: str) -> None:
        """`GuestBudget.on_block`: вызов не пошёл — текст блока фоном, один раз (на блок или на месяц потолка)."""
        self._bg(self.notify(why))

    async def notify(self, why: str) -> bool:
        if why == "own":
            first = self.control.limit_notify(self.uid)
        else:
            self.limits.row(self.uid)
            first = self.control.limit_pool_notify(self.uid, self.limits.month())
        if not first:
            return False
        self._track("limit_reached", outcome=why)
        self.control.limit_short(self.uid, 0)  # полный текст только что ушёл: следующий — через сутки
        return await self._send(access.T_LIMIT_REACHED, self.markup())

    # --- сообщения при блоке ---------------------------------------------------------------------------
    async def gate(self, text: str) -> bool:
        """Сообщение гостя при блоке или исчерпанном потолке. True — обработано: запись не создаётся, голос не
        скачивается, к моделям ничего не идёт. Кризисные слова — кризисный ответ без модели."""
        from . import helplines

        st = self.limits.state(self.uid)
        if st not in ("blocked", "pool"):
            return False
        if memory.crisis_hint(text):
            await self._send(helplines.crisis_fallback(self.persona))
            return True
        why = "own" if st == "blocked" else "pool"
        if await self.notify(why):
            return True
        if self.control.limit_short(self.uid, SHORT_EVERY):
            await self._send(access.T_LIMIT_REACHED, self.markup())
        else:
            await self._send(access.T_LIMIT_SHORT, self.markup())
        return True

    # --- «Попросить продлить» ------------------------------------------------------------------------
    async def on_ask(self, rest: str) -> str:
        """Кнопка гостя `lim:ask`: владельцу «Слово … просит продлить» с кнопкой «Продлить», не чаще раза в сутки."""
        if rest != "ask":
            return ""
        self.limits.row(self.uid)
        if not self.control.limit_ask(self.uid, ASK_EVERY):
            return access.T_LIMIT_ASKED_ALREADY
        at = self.limits.row(self.uid)["ask_at"]
        word = self.control.limit_word(self.uid, access.new_word)
        owner = self.control.owner_uid()
        sent = False
        if owner is not None:
            try:
                await self.tg.send_message(owner, texts.LIMIT_ASK.format(word=word), reply_markup=buttons(
                    [(texts.LIMIT_ASK_BUTTON, f"{EXTEND_PREFIX}:{word}")]))
                sent = True
            except TelegramError as e:
                log.warning("limits: ask: %s", type(e).__name__)
        if not sent:  # просьба не дошла: отметку откатить (повтор сразу), гостю — честный текст и новая кнопка
            self.control.limit_ask_undo(self.uid, at)
            await self._send(access.T_LIMIT_ASK_FAILED, self.markup())
            return access.T_LIMIT_ASK_FAILED
        return access.T_LIMIT_ASKED
