"""Потолок трат на модели $15 в месяц (LOG-22; до него $8) (SPEC §5б): резерв худшей оценки до вызова, списание по `usage` после.

Счёт месяца — по Europe/Nicosia (`cfg.tz`), в `state.openai_spend` (`{"month": "YYYY-MM", "usd": …}`).
В потолок входят все чат-модели (советчик, автоподсказки `hints.py`, сообщения первым) — и OpenAI,
и Claude (LOG-21): ключ `openai_spend` остался прежним, чтобы не обнулить счёт месяца, но это общий счёт.
Лёгкий слой советчика (`memory.triage`, LOG-22) — тоже. Расшифровка голоса — не входит.
Расход по шагам (LOG-26) — таблица `usage`: `Budget.usage` (`usage.Recorder`) пишет строку на каждый вызов
(`usage.spend`); сумма месяца по-прежнему здесь.
LOG-26 этап 4: в ящиках вместо него `limits.GuestBudget` — подкласс с лимитом человека (LOG-51: 100 ответов vetka
в месяц UTC и скрытый потолок $30; общий потолок только предупреждает). LOG-40: так у всех, у админа тоже; `Budget` с потолком $15 остался базовым классом и для ручных прогонов
(`proactive --dry-run`, `voice_eval`).
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import Any, Awaitable, Callable

from . import texts

MONTHLY_CAP_USD = 15.0
SPEND_KEY = "openai_spend"

MONTHS_GEN = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября",
              "октября", "ноября", "декабря")
MONTHS_PREP = ("январе", "феврале", "марте", "апреле", "мае", "июне", "июле", "августе", "сентябре",
               "октябре", "ноябре", "декабре")


class BudgetExhausted(Exception):
    def __init__(self, spent: float):
        super().__init__(f"budget exhausted: {spent:.2f}")
        self.spent = spent


def month_key(now: float, tz) -> str:
    return datetime.fromtimestamp(now, tz).strftime("%Y-%m")


def reset_date(now: float, tz) -> str:
    """«1 января» — когда обнулится счёт."""
    d = datetime.fromtimestamp(now, tz)
    month = 1 if d.month == 12 else d.month + 1
    return f"1 {MONTHS_GEN[month - 1]}"


class Budget:
    """Потолок трат на модели в месяц. reserve/commit атомарны: внутри нет await, цикл событий один."""

    def __init__(self, db, tz, clock: Callable[[], float] = time.time, cap: float = MONTHLY_CAP_USD):
        self.db = db
        self.tz = tz
        self.clock = clock
        self.cap = cap
        self._reserved = 0.0  # вызовы в полёте; после рестарта их нет
        self.usage = None  # usage.Recorder (LOG-26): строки расхода по шагам; None — без телеметрии

    def spent(self, now: float | None = None) -> float:
        st = self.db.get(SPEND_KEY) or {}
        key = month_key(self.clock() if now is None else now, self.tz)
        return float(st.get("usd") or 0.0) if st.get("month") == key else 0.0

    def reserve(self, est: float) -> None:
        spent = self.spent()
        if spent + self._reserved + est > self.cap:
            raise BudgetExhausted(spent)
        self._reserved += est

    def commit(self, est: float, actual: float) -> None:
        self._reserved = max(0.0, self._reserved - est)
        now = self.clock()
        self.db.set(SPEND_KEY, {"month": month_key(now, self.tz), "usd": round(self.spent(now) + actual, 6)})

    async def spend(self, est: float, call: Callable[[], Awaitable[tuple[Any, float | None]]]) -> Any:
        """Резерв → вызов → списание фактической цены (нет usage — списывается резерв).

        Ошибка без оплаты (HTTP-ответ с ошибкой) и отмена задачи (перезапуск, LOG-26) резерв возвращают;
        таймаут — списывает. Отмена при перезапуске раньше списывала весь резерв по худшему случаю — в разы больше
        фактической цены; теперь списывается 0 (допущение: оплаченный, но прерванный запрос занижает счёт).
        """
        self.reserve(est)
        actual = est
        try:
            result, real = await call()
            if real is not None:
                actual = real
            return result
        except asyncio.CancelledError:
            actual = 0.0  # LOG-26: перезапуск во время вызова — резерв возвращается, а не списывается
            raise
        except Exception as e:
            if not getattr(e, "billed", False):
                actual = 0.0
            raise
        finally:
            self.commit(est, actual)

    def spent_line(self, now: float | None = None) -> str:
        """«Осталось ответов vetka в декабре: 92%» — для мини-приложения (человеку не $, решение владельца 14.12)."""
        from .limits import percent_left  # limits импортирует budget: импорт здесь, без цикла

        now = self.clock() if now is None else now
        month = MONTHS_PREP[datetime.fromtimestamp(now, self.tz).month - 1]
        return texts.MINIAPP_SPENT.format(month=month, p=percent_left(self.cap, self.spent(now)))

    def exhausted_text(self, spent: float | None = None) -> str:
        now = self.clock()
        return texts.BUDGET_EXHAUSTED.format(reset=reset_date(now, self.tz))
