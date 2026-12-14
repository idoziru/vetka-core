"""Промокоды (LOG-50): админ заводит код в веб-админке, человек вводит его и получает ответы vetka (LOG-51).

Два вида (`kind`):
- `stock` — разовая прибавка N ответов без срока. Сначала у человека идут ответы периода, а когда они кончились,
  тратится прибавка; неистраченное переходит на следующие периоды. Учёт — ведомость `control.cycle_promo_draws`
  (ответы и их себестоимость в $, `limits.Limits.charge`);
- `monthly` — +N к лимиту каждого личного 30-дневного периода человека (LOG-52, ответ владельца 1А), M периодов
  подряд начиная с периода применения (`control.promo_cycles`; с новым периодом прибавка снова полная). Несколько
  таких кодов не суммируются: берётся max по N. Месяцы UTC в `promo_uses` — только история применения.
N хранится целым числом в `promo_uses.convs`: правка кода уже применённое не меняет. С LOG-51 лимит считается в
ответах, поэтому N — это ответы vetka как есть, без перевода в $ (прежняя `usd_of` убрана).

Код — 3–12 знаков `[a-z0-9а-я]` после `norm` (регистр не важен, «ё» = «е»). Случайный код (`generate`) — 8 знаков
из алфавита без похожих 0/O и 1/I. Ссылку `t.me/…?start=p_<код>` даёт только код из латиницы и цифр (`linkable`):
Telegram не пропустит кириллицу в `start`, такой код вводят словом в чате или в мини-приложении.

Порядок проверок `Promo.apply`: предел неудачных попыток за сутки UTC (`TRIES_DAY`, только ссылка и мини-приложение),
код найден, этот человек его уже применял (`already`, после «Снять у всех» — `revoked`), код выключен (`off`), срок
применения прошёл (`expired`, последний день UTC включительно), код только для новых, а человек уже сделал первую
запись (`not_new`), предел применений (`used_up` — проверяется в транзакции `Control.promo_apply`). Успех — вид кода;
отметка «ответы кончились» снимается, если ответов снова хватает; метрика `promo_applied` (код, вид, путь) по псевдониму.

Человек, которого ещё не пустили в тест, код из ссылки не применяет: код ждёт в `promo_pending` (`hold`) и
применяется, когда шлюз допускает человека (`take_pending`). Тексты ответа человеку — `access.promo_text`.
"""

from __future__ import annotations

import re
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from .control import FOREVER_PERIOD

STOCK, MONTHLY = "stock", "monthly"
KINDS = (STOCK, MONTHLY)
ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # без 0/O и 1/I
GEN_LEN = 8
CODE = re.compile(r"[a-z0-9а-я]{3,12}")
LINKABLE = re.compile(r"[A-Za-z0-9]{3,12}")
FOREVER = "9999-12"  # until_month у прибавки без срока
TRIES_DAY = 10  # неудачных попыток за сутки UTC по ссылке и в мини-приложении
CONVS_RANGE = (1, 1000)  # ответов в коде, для формы админки
MONTHS_RANGE = (1, 24)
VIA = frozenset({"link", "chat", "app", "pending"})
LINK_PREFIX = "p_"  # deep link `start=p_<код>` и часть `__p_<код>` в ссылке заявки


def norm(text) -> str | None:
    """Код для сравнения: без пробелов по краям, нижний регистр, «ё» → «е»; не похоже на код — None."""
    if not isinstance(text, str):
        return None
    s = text.strip().casefold().replace("ё", "е")
    return s if CODE.fullmatch(s) else None


def linkable(code: str) -> bool:
    """Можно ли передать код в deep link Telegram: только латиница и цифры."""
    return isinstance(code, str) and bool(LINKABLE.fullmatch(code))


def generate(taken: Callable[[str], bool], tries: int = 20) -> str:
    """Случайный код (`secrets`) из `ALPHABET`; `taken(norm)` — занят ли такой. Свободного нет — `RuntimeError`."""
    for _ in range(tries):
        code = "".join(secrets.choice(ALPHABET) for _ in range(GEN_LEN))
        if not taken(code.lower()):
            return code
    raise RuntimeError("no free code")


def month_of(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m")


def day_of(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")


def add_months(month: str, n: int) -> str:
    """`2026-12` + 1 → `2027-01`."""
    y, m = int(month[:4]), int(month[5:7])
    total = y * 12 + (m - 1) + n
    return f"{total // 12:04d}-{total % 12 + 1:02d}"


@dataclass(frozen=True)
class Result:
    """Итог попытки: `status` — вид кода при успехе (`stock` | `monthly`), иначе `already` | `revoked` | `off` |
    `expired` | `not_new` | `used_up` | `unknown` | `try_later`; `code` — строка `promo_codes`, если код найден."""
    status: str
    code: dict | None = None

    @property
    def ok(self) -> bool:
        return self.status in KINDS


class Promo:
    """Проверка и применение кодов поверх `control.db`; один на процесс или на шлюз — состояния в памяти нет."""

    def __init__(self, control, limits, metrics=None, clock: Callable[[], float] = time.time):
        self.control = control
        self.limits = limits
        self.metrics = metrics
        self.clock = clock

    def find(self, text) -> dict | None:
        return self.control.promo_by_norm(norm(text))

    def is_new(self, uid: int) -> bool:
        """Новый человек: ещё не допущен или (при метриках) ещё не сделал первой записи."""
        if not self.control.guest_ready(uid):
            return True
        return self.metrics is not None and not self.control.life_started(self.metrics.who(uid))

    def _refusal(self, uid: int, row: dict) -> str | None:
        use = self.control.promo_use(row["id"], uid)
        if use is not None:
            return "revoked" if use["revoked_at"] is not None else "already"
        if not row["active"]:
            return "off"
        if row["until_day"] and day_of(self.clock()) > row["until_day"]:
            return "expired"
        if row["new_only"] and not self.is_new(uid):
            return "not_new"
        return None

    def tries_left(self, uid: int) -> bool:
        return self.control.promo_tries(uid, day_of(self.clock())) < TRIES_DAY

    def apply(self, uid: int, text, via: str, guard: bool = True) -> Result:
        """Код из текста → итог. `guard` — считать неудачные попытки (ссылка и мини-приложение; слово в чате
        сюда приходит, только если код найден)."""
        if guard and not self.tries_left(uid):
            return Result("try_later")
        row = self.find(text)
        if row is None:
            if guard:
                self.control.promo_try_fail(uid, day_of(self.clock()))
            return Result("unknown")
        return self.apply_row(uid, row, via)

    def apply_row(self, uid: int, row: dict, via: str) -> Result:
        refusal = self._refusal(uid, row)
        if refusal is not None:
            return Result(refusal, row)
        month = month_of(self.clock())
        span = max(1, int(row["months"]))
        until = FOREVER if row["kind"] == STOCK else add_months(month, span - 1)
        k = self.limits.period(uid)  # LOG-52: срок «в месяц» — в личных периодах человека
        until_k = FOREVER_PERIOD if row["kind"] == STOCK else k + span - 1
        out = self.control.promo_apply(row["id"], uid, row["kind"], int(row["convs"]), month, until,
                                       via if via in VIA else "chat", k, until_k)
        if out != "ok":
            return Result(out, row)
        self.limits.unblock_if_room(uid)
        if self.metrics is not None:
            self.metrics.track(uid, "promo_applied", code=row["norm"], type=row["kind"], via=via)
        return Result(row["kind"], row)

    def hold(self, uid: int, text) -> dict | None:
        """Код из ссылки человека, которого ещё не пустили: найден — ждёт допуска (`promo_pending`). → строка кода."""
        if not self.tries_left(uid):
            return None
        row = self.find(text)
        if row is None:
            self.control.promo_try_fail(uid, day_of(self.clock()))
            return None
        self.control.promo_pending_set(uid, row["id"])
        return row

    def take_pending(self, uid: int) -> Result | None:
        """Человека допустили: ждавший код применяется (ответ — тот же, что при вводе). Ждавшего нет — None."""
        code_id = self.control.promo_pending_take(uid)
        row = self.control.promo_get(code_id) if code_id is not None else None
        return self.apply_row(uid, row, "pending") if row is not None else None

    def revoke_all(self, code_id: int) -> list[int]:
        """«Снять у всех»: остаток кода у применивших больше не действует, код выключен. → uid для сообщений."""
        return self.control.promo_revoke(code_id)
