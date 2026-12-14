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
  гостей прекращаются до 1-го числа UTC (LOG-40: у админа-пользователя тоже — особого потолка владельца нет).
- `GuestBudget` — подкласс `Budget` в каждом ящике, его `cap`
  бесконечен, чтобы пороги 80 % откликов и сообщений первым не срабатывали раньше лимита.
- После блока: записи не принимаются (`GuestLimit.gate` в `Bot._message`), на сообщение — короткий ответ (полный
  текст не чаще раза в сутки), кризисные слова — кризисный ответ без модели с контактами страны. `/sos` и «Попросить
  продлить» работают.

LOG-45 (доступ, расширенный админом в веб-админке; `control.guest_access`):
- «Добавить разговоров» — прибавка в $ к лимиту текущего месяца UTC: лимит месяца — `guest_month` × (1 + продлений)
  + прибавка (`month_limit`); с нового месяца прибавка не действует. Админ видит $ и примерное число разговоров
  (`conversations`: $ / `CONVERSATION_USD`). Цена разговора — постоянная оценка, а не замер: в `control.db` нет
  счёта разговоров, а таблицы `usage` лежат в ящиках, которые админка не читает.
- «Безлимит» — личный лимит не действует (`allowance` бесконечен, предупреждения 80 % и блока по лимиту нет), общий
  потолок гостей действует как у всех. Выключили — снова `month_limit`.
- `Outliers` (цикл `spend_outlier`, раз в час): у человека с безлимитом трата месяца UTC больше
  `max(OUTLIER_RATIO × медиана трат остальных гостей с тратой в этом месяце, guest_month)` — админам уведомление
  (лента, Telegram, почта — `heirs.Notify.deliver`), не чаще раза в день UTC на человека. Остальных тративших
  меньше `reports.K_MIN` — текст без медианы и порога (`SPEND_OUTLIER_FEW`): только трата и обычный лимит.

LOG-50 (промокоды, `promo.py`): лимит месяца — `guest_month` × (1 + продлений) + прибавка админа + наибольшая
действующая прибавка «в месяц» (`month_bonus`). Сверх него человек тратит запас кодов вида `stock` (`stock_left`:
сумма запасов минус уже ушедшее из них за все месяцы). Граница траты месяца (`allowance`) — лимит месяца, остаток
запаса и то, что из запаса ушло в этом месяце (оно уже сидит в трате месяца). `add` раскладывает трату: часть между
обычным лимитом и лимитом с прибавкой «в месяц» — на код с наибольшей прибавкой, часть сверх лимита месяца — из
запасов по порядку применения; всё одной транзакцией (`Control.spend_add_promo`). При безлимите ведомость не пишется:
запас не тратится. Человеку — проценты: месяц (`left_percent`, без ушедшего из запаса) и запас (`stock_percent`).
Общий потолок гостей действует как раньше.

Гонка резервов между ящиками для потолка $100 не закрыта: у каждого ящика свой резерв, перерасход — не больше
суммы вызовов в полёте у разных гостей (центы при 5–10 людях).
"""

from __future__ import annotations

import asyncio
import logging
import math
import statistics
import time
from datetime import datetime, timezone
from typing import Callable

from . import access, memory, reports, texts
from .budget import Budget, BudgetExhausted
from .loops import LoopSpec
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
CONVERSATION_USD = 0.20  # LOG-45: оценка цены одного разговора для «≈ N разговоров» в админке (не замер)
ADD_RANGE = (1.0, 200.0)  # LOG-45: допустимая прибавка «Добавить разговоров» за раз, $
OUTLIER_RATIO = 3.0  # LOG-45: безлимит тратит больше медианы остальных гостей во столько раз…
OUTLIER_EVERY = 3600.0  # …проверка раз в час, уведомление — не чаще раза в день UTC на человека


def month(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m")


def _use_usd(use: dict) -> float:
    """Строка `promo_uses` → её $ для счёта лимита; N переводит `promo.usd_of`."""
    from .promo import usd_of

    return usd_of(use["convs"])


def conversations(usd: float) -> int:
    """$ → примерное число разговоров по оценке `CONVERSATION_USD` (для админки)."""
    return int(round(max(0.0, usd) / CONVERSATION_USD))


def conversations_left(usd: float) -> int:
    """Остаток в $ → число разговоров по оценке `CONVERSATION_USD`, с округлением вниз (LOG-45: сообщение человеку)."""
    return max(0, math.floor(usd / CONVERSATION_USD + 1e-9))


def percent_left(limit: float, spent: float) -> int:
    """Остаток лимита месяца в процентах для человека (решение владельца 14.12: человеку — не $, а сколько
    разговоров осталось). Вниз, но пока хоть что-то осталось — не меньше 1 %, чтобы «0 %» не стояло без блока."""
    if limit <= 0 or spent >= limit:
        return 0
    return max(1, math.floor((limit - spent) / limit * 100 + 1e-9))


def day(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")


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
        """Трата месяца; LOG-50 — с раскладкой по промокодам (шапка модуля)."""
        if not usd or usd <= 0:
            return
        uses = self.control.promo_uses_of(uid)
        if not uses or self.unlimited(uid):
            self.control.spend_add(uid, self.month(), float(usd))
            return
        before = self.spent(uid)
        after = before + float(usd)
        base = self.base_limit(uid)
        code, bonus = self._bonus(uses)
        draws: list[tuple[int, float]] = []
        if code is not None:  # часть между обычным лимитом и лимитом с прибавкой «в месяц»
            draws.append((code, max(0.0, min(after, base + bonus) - max(before, base))))
        over = after - max(before, base + bonus)  # часть сверх лимита месяца — из запасов по порядку
        for code_id, left in self._stocks(uses):
            if over <= 0:
                break
            take = min(left, over)
            draws.append((code_id, take))
            over -= take
        self.control.spend_add_promo(uid, self.month(), float(usd), draws)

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

    def extra(self, uid: int) -> float:
        """LOG-45: прибавка «Добавить разговоров» к лимиту текущего месяца, $."""
        row = self.control.access_row(uid)
        return float(row["extra_usd"]) if row is not None and row["extra_month"] == self.month() else 0.0

    def unlimited(self, uid: int) -> bool:
        """LOG-45: «Безлимит» — личный лимит не действует, общий потолок гостей действует."""
        row = self.control.access_row(uid)
        return bool(row is not None and row["unlimited"])

    def base_limit(self, uid: int) -> float:
        """Обычный лимит месяца: `guest_month` × (1 + продлений) + прибавка месяца от админа."""
        return self.guest_month() * (1 + self.row(uid)["extensions"]) + self.extra(uid)

    def month_limit(self, uid: int) -> float:
        """Лимит месяца без учёта безлимита: обычный + наибольшая прибавка «в месяц» по промокоду (LOG-50)."""
        return self.base_limit(uid) + self.month_bonus(uid)

    def allowance(self, uid: int) -> float:
        if self.unlimited(uid):
            return math.inf
        return self.month_limit(uid) + self.stock_left(uid) + self.stock_drawn(uid)

    # --- LOG-50: промокоды ---------------------------------------------------------------------------
    def _bonus(self, uses: list[dict]) -> tuple[int | None, float]:
        """Действующая в этом месяце прибавка «в месяц»: (код с наибольшей, её $); нет — (None, 0)."""
        m, best = self.month(), (None, 0.0)
        for u in uses:
            if u["kind"] == "monthly" and u["revoked_at"] is None and u["from_month"] <= m <= u["until_month"] \
                    and _use_usd(u) > best[1]:
                best = (u["code_id"], _use_usd(u))
        return best

    def _stocks(self, uses: list[dict]) -> list[tuple[int, float]]:
        """Действующие запасы с остатком, по порядку применения: (код, остаток $)."""
        drawn = self.control.promo_drawn(uses[0]["uid"]) if uses else {}
        out = []
        for u in uses:
            if u["kind"] == "stock" and u["revoked_at"] is None:
                left = round(_use_usd(u) - drawn.get(u["code_id"], 0.0), 6)
                if left > 0:
                    out.append((u["code_id"], left))
        return out

    def month_bonus(self, uid: int) -> float:
        return self._bonus(self.control.promo_uses_of(uid))[1]

    def stock_left(self, uid: int) -> float:
        return sum(left for _, left in self._stocks(self.control.promo_uses_of(uid)))

    def stock_drawn(self, uid: int) -> float:
        """Сколько в этом месяце ушло из запасов (в том числе снятых позже): это уже часть траты месяца."""
        stock = {u["code_id"] for u in self.control.promo_uses_of(uid) if u["kind"] == "stock"}
        return sum(v for c, v in self.control.promo_drawn(uid, self.month()).items() if c in stock)

    def stock_percent(self, uid: int) -> int | None:
        """Остаток запаса в процентах от действующих запасов; запаса нет — None."""
        uses = [u for u in self.control.promo_uses_of(uid) if u["kind"] == "stock" and u["revoked_at"] is None]
        total = sum(_use_usd(u) for u in uses)
        if total <= 0:
            return None
        return percent_left(total, total - self.stock_left(uid))

    def unblock_if_room(self, uid: int) -> bool:
        """Код добавил разговоров: блок и отметка 80 % снимаются, если их больше нет оснований. → снят ли."""
        row = self.row(uid)
        spent, allowance = self.spent(uid), self.allowance(uid)
        if (row["blocked_at"] is not None and spent < allowance) or (row["warned"] and spent < WARN_SHARE * allowance):
            self.control.limit_unblock(uid)
            return True
        return False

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
        if self.unlimited(uid):
            return "unlimited"  # LOG-45
        ext = row["extensions"] if row is not None and row["month"] == self.month() else 0
        cap = (self.guest_month() * (1 + ext) + self.extra(uid) + self.month_bonus(uid) + self.stock_left(uid)
               + self.stock_drawn(uid))
        return "warn" if self.spent(uid) >= WARN_SHARE * cap else "ok"

    def extend(self, uid: int, asked: bool = False) -> bool:
        return self.control.limit_extend(uid, self.month(), asked)

    def grant(self, uid: int, usd: float, by: int) -> tuple[float, float]:
        """LOG-45 «Добавить разговоров»: +`usd` к лимиту месяца, блок снимается. → (лимит месяца до, после)."""
        before = self.month_limit(uid)
        self.control.access_add(uid, self.month(), usd, by)
        return before, self.month_limit(uid)

    def remove_extra(self, uid: int, by: int) -> tuple[float, float] | None:
        """LOG-45 «Убрать добавленные разговоры»: прибавка месяца → 0. → (лимит месяца до, после); прибавки нет —
        None."""
        before = self.month_limit(uid)
        if self.control.access_remove(uid, self.month(), by) <= 0:
            return None
        return before, self.month_limit(uid)

    def left_percent(self, uid: int) -> int:
        """Остаток лимита месяца в процентах (`percent_left`); блок — 0 %; безлимит здесь не учитывается. LOG-50:
        ушедшее из запаса промокода в трату месяца не считается — у запаса свой процент (`stock_percent`)."""
        if self.blocked(uid):
            return 0
        return percent_left(self.month_limit(uid), self.spent(uid) - self.stock_drawn(uid))

    def set_unlimited(self, uid: int, on: bool, by: int) -> bool:
        """LOG-45 «Безлимит» вкл/выкл. → изменился ли флаг."""
        return self.control.access_unlimited(uid, on, by, self.month())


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
        if self.limits.unlimited(self.uid):  # LOG-45: «из $inf» не пишем
            return access.T_SPENT_UNLIMITED.format(month=m)
        return VY["MINIAPP_SPENT"].format(month=m, p=self.limits.left_percent(self.uid))  # человеку — %, не $

    def stock_line(self) -> str:
        """LOG-50: строка запаса по промокоду (в процентах); запаса нет или безлимит — пусто."""
        if self.limits.unlimited(self.uid):
            return ""
        p = self.limits.stock_percent(self.uid)
        return "" if p is None else access.T_PROMO_STOCK_LINE.format(p=p)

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


class Outliers:
    """LOG-45: предупреждение админам, если человек с безлимитом тратит заметно больше остальных гостей. Правило —
    в шапке модуля; уведомление через `heirs.Notify.deliver` (лента, Telegram админам через `Scoped`, почта)."""

    def __init__(self, limits: Limits, notify, clock: Callable[[], float] = time.time):
        self.limits = limits
        self.control = limits.control
        self.notify = notify
        self.clock = clock

    def threshold(self, uid: int, spends: dict[int, float]) -> tuple[float, float]:
        """→ (порог, медиана трат остальных гостей с тратой в этом месяце; нет таких — 0)."""
        others = [v for u, v in spends.items() if u != uid]
        median = statistics.median(others) if others else 0.0
        return max(OUTLIER_RATIO * median, self.limits.guest_month()), median

    async def step(self) -> int:
        spends = self.control.spends(self.limits.month())
        today, sent = day(self.clock()), 0
        for uid in self.control.unlimited_uids():
            mine = spends.get(uid, 0.0)
            limit, median = self.threshold(uid, spends)
            if mine <= limit or self.control.erase_due(uid) is not None:
                continue
            if not self.control.access_outlier_mark(uid, today):
                continue  # сегодня уже предупреждали
            self.limits.row(uid)
            word = self.control.limit_word(uid, access.new_word)
            if len(spends) - (uid in spends) < reports.K_MIN:
                # остальных меньше K_MIN: медиана и порог выше обычного лимита выдали бы траты конкретных людей
                text = texts.SPEND_OUTLIER_FEW.format(word=word, spent=mine, month=self.limits.guest_month(),
                                                      k=reports.K_MIN)
            else:
                text = texts.SPEND_OUTLIER.format(word=word, spent=mine, median=median, ratio=OUTLIER_RATIO,
                                                  month=self.limits.guest_month())
            await self.notify.deliver("spend_outlier", text, uid=uid)
            log.info("limits: spend outlier")
            sent += 1
        return sent

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("spend_outlier", self.step, OUTLIER_EVERY, first_delay=300.0, label="spend outlier")
