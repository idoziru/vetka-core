"""Лимит человека в «ответах vetka» (LOG-51, пункт 271; LOG-52 — личный 30-дневный период и что происходит, когда лимит
закончился; решения владельца 14.12; раньше — $ и «разговоры», LOG-26 этап 4).

Ответ vetka — сообщение, на которое потрачены деньги ИИ (вызов модели): отклик на запись, ответ в разговоре, итоги,
сообщение первым, если его пишет модель (LOG-89: кроме первых `FIRST_FREE_DAYS` = 30 дней человека — `GuestBudget.free_first`), общий ответ на накопленное. Шаблонные сообщения, расшифровка голоса, лёгкий
слой, план и импорт ответов не тратят. Ответ списывает советчик после доставки (`advisor.Advisor.charge` →
`GuestBudget.charge_answers` → `Limits.charge`), а не `usage.Recorder.on_spend`: туда идут и лёгкий слой, и расшифровка.
- Личный период (LOG-52) — 30 дней от начала периода человека (`control.guest_cycle`: первое согласие, у тех, кто был в
  тесте до LOG-52, — день выкладки; без строки — `Control.cycle_anchor`). Период считается по местным датам в поясе
  человека: `D0` — местная дата якоря, номер периода `k = (сегодня − D0) // 30` (`cycle_of`), лимит обновляется в
  местную полночь даты `D0 + 30(k + 1)` (`renew_day`). Отсюда «через N дней, DD.MM» в текстах и админке
  (`Limits.renew_info`). Учёт по периоду: `cycle_answers`, `cycle_usd`, `cycle_extra`, `cycle_flags`, `promo_cycles`,
  `cycle_promo_draws`; новый период начинается с новых строк сам, ленивого сброса нет.
- В период у человека `ANSWERS_MONTH` = 100 ответов (горячая настройка `settings.guest_month_answers`, имя ключа
  прежнее). Итоги весят по длине периода итогов (`review_weight`): до 7 дней — 1 ответ, до 31 дня — 3, длиннее — 10.
  Итоги идут, если остался хотя бы 1 ответ; вес режется до остатка, остаток не уходит ниже 0 (ответ владельца 2А).
- Скрытый потолок трат на человека — `CAP_MONTH_USD` = $30 за личный период (`settings.guest_cap_usd`, `cycle_usd`).
  Себестоимость в $ по-прежнему идёт и в календарный `guest_spend` (`Limits.add`): на нём общий порог $300, `/spend`,
  `Outliers` и себестоимость. Прибавки растят и ответы, и потолок: $-потолок периода = ответов периода всего × cap /
  норма (`cap_usd`), то есть $0.30 на ответ при умолчаниях.
- Человек видит остаток в процентах: меньшее из остатка ответов и остатка $ (`left_percent`). Достигнут любой из двух
  пределов — `exhausted`, человеку один и тот же текст. Предупреждений два (`GuestLimit.warn_if_low`): на 80 % любого
  предела («осталось 20 %») и когда после списания остался 1 ответ или меньше («последний»; если первым кончится
  $-потолок, его не будет).
- Лимит закончился (`GuestLimit.gate`): вызов модели не идёт (`GuestBudget.reserve`). Текст человека сохраняется без
  отклика, на него сразу 👌, id записи копится в `state.limit_held` ящика; полный текст «лимит закончился, обновится
  через N дней, DD.MM» — один раз за период, на первую запись следующих местных дней — строка «сохранила, отвечу
  DD.MM». Голос не скачивается и не сохраняется, фото, место и стикер тоже — просьба написать словами и дата.
- Лимит обновился (`GuestLimit.loop_spec`, цикл `limit_back`): тем, у кого в прошлом периоде лимит закончился, vetka
  пишет первой в окне 10–22 по местному времени — один общий ответ на накопленное (задача модели `limit_back`, 1 ответ)
  или короткое «Лимит ответов обновился». Захват `cycle_flags.back_at` до отправки: после рестарта не повторяется.
  Ответы вернулись раньше срока (промокод, продление, «Добавить ответов», безлимит), а записи накопились — общий ответ
  сразу (`GuestLimit.back_early`, реестр `Limits.backs`).
- Общий порог на всех — `POOL_WARN_USD` = $300 в календарный месяц (`settings.pool_warn_usd`): никого не останавливает
  (ответ владельца 1Б), только предупреждает админов на 50, 80 и 100 % (`PoolWatch` → `heirs.Notify.deliver`: лента,
  Telegram, почта). От катастрофы защищает бюджет в кабинетах провайдеров ИИ (`openai_api.ModelQuota`).

LOG-45 (доступ, расширенный админом в веб-админке): «Добавить ответов» — прибавка ответов к текущему периоду
(`control.cycle_extra`); «Безлимит» — личный предел не действует ни по ответам, ни по $ (ответы всё равно считаются,
чтобы админ видел трату); `Outliers` — безлимит тратит заметно больше остальных (по календарному месяцу): уведомление
админам, не чаще раза в день UTC на человека; остальных тративших меньше `reports.K_MIN` — текст без медианы.

LOG-50 (промокоды, `promo.py`): N кода — ответы. Ответов периода — норма × (1 + продлений) + прибавка админа +
наибольшая действующая прибавка «в месяц» (`month_answers`; «в месяц» с LOG-52 — M личных периодов, `promo_cycles`).
Сверх них тратится запас кодов вида `stock` (`stock_left`). `charge` раскладывает ответы: часть между обычной нормой и
нормой с прибавкой «в месяц» — на код с наибольшей прибавкой, часть сверх ответов периода — из запасов по порядку
применения; вместе со стоимостью в $ вызова, давшего ответ, — одной транзакцией (`Control.answers_add_promo`, ведомость
`cycle_promo_draws`). При безлимите ведомость не пишется.

`CONVERSATION_USD` ($0.20, оценка цены «разговора», гипотеза Г-10) нужна только разовой миграции LOG-52
(`Control.migrate_cycles`, метка `state.log52_cycles`): ушедшее из кодов и прибавка админа в $ → ответы.

Гонки резервов и ответов в полёте (`jobs.MAX_RUNNING`, отклик «Сразу») дают перерасход на 1–2 ответа и на сумму
вызовов в полёте; остаток ответов ниже 0 не уходит.
"""

from __future__ import annotations

import asyncio
import logging
import math
import statistics
import time
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Callable
from zoneinfo import ZoneInfo

from . import access, memory, reports, texts
from .budget import Budget, BudgetExhausted
from .loops import LoopSpec
from .telegram import TelegramError, buttons, error_note

log = logging.getLogger(__name__)

ANSWERS_MONTH = 100  # ответов vetka за личный период на человека; горячая настройка `settings.guest_month_answers`
CAP_MONTH_USD = 30.0  # скрытый потолок трат на человека за личный период, $; `settings.guest_cap_usd`
POOL_WARN_USD = 300.0  # общий порог на всех в месяц UTC, $: только предупреждение админам; `settings.pool_warn_usd`
FIRST_FREE_DAYS = 30  # LOG-89: окно `GuestBudget.free_first`, дней от `Control.person_start`
ANSWERS_KEY = "guest_month_answers"
CAP_KEY = "guest_cap_usd"
POOL_KEY = "pool_warn_usd"
ANSWERS_RANGE = (1, 2000)  # допустимые значения в админке
CAP_RANGE = (1.0, 500.0)
POOL_RANGE = (1.0, 10000.0)
ADD_RANGE = (1, 1000)  # «Добавить ответов» за раз
POOL_STEPS = (50, 80, 100)  # пороги предупреждения админам, % от `POOL_WARN_USD`
POOL_STATE_KEY = "pool_warn"  # state: {"month": "YYYY-MM", "sent": [50, 80]}
POOL_EVERY = 600.0  # проверка общего порога раз в 10 минут
WEEK_DAYS, MONTH_DAYS = 7, 31  # вес итогов: до 7 дней — 1 ответ, до 31 дня — 3, длиннее — 10
REVIEW_WEIGHTS = (1, 3, 10)
WARN_SHARE = 0.8  # «осталось 20 %»
LAST_LEFT = 1  # LOG-52: «последний ответ» — после списания осталось столько или меньше (но больше 0)
PERIOD_DAYS = 30  # LOG-52: личный период
BACK_HOURS = (10, 22)  # LOG-52: «лимит обновился» — в это окно по местному времени (ответ владельца 2А)
BACK_EVERY = 600.0  # проверка «лимит обновился» раз в 10 минут
BACK_RETRY_S = 3600.0  # провайдер ИИ отказал из-за лимита кабинета — повтор через час
HELD_KEY = "limit_held"  # state ящика: {"ids": [...]} — записи, сохранённые без ответа, пока лимит закончился
BACK_RETRY_KEY = "limit_back_retry"  # state ящика: не раньше этого момента (после отказа кабинета провайдера)
ASK_EVERY = 86400.0  # «Попросить продлить» — раз в сутки
LIMIT_PREFIX = "lim"  # кнопка гостя: lim:ask
EXTEND_PREFIX = "ext"  # кнопка владельца под просьбой: ext:<слово>
CONVERSATION_USD = 0.20  # только для разовой миграции LOG-52 ($ кодов и прибавок → ответы); оценка, не замер (Г-10)
OUTLIER_RATIO = 3.0  # LOG-45: безлимит тратит больше медианы остальных гостей во столько раз…
OUTLIER_EVERY = 3600.0  # …проверка раз в час, уведомление — не чаще раза в день UTC на человека


def month(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m")


def cycle_of(d0: date, today: date) -> int:
    """LOG-52: номер личного 30-дневного периода по местным датам: 0 — первый; до якоря — тоже 0."""
    return max(0, (today - d0).days // PERIOD_DAYS)


def renew_day(d0: date, k: int) -> date:
    """LOG-52: местная дата, в полночь которой период `k` кончается и лимит обновляется."""
    return d0 + timedelta(days=PERIOD_DAYS * (k + 1))


def review_weight(start, end) -> int:
    """Вес итогов в ответах по длине периода (даты включительно): до 7 дней — 1, до 31 дня — 3, длиннее — 10."""
    days = (end - start).days + 1
    if days <= WEEK_DAYS:
        return REVIEW_WEIGHTS[0]
    return REVIEW_WEIGHTS[1] if days <= MONTH_DAYS else REVIEW_WEIGHTS[2]


def percent_left(limit: float, spent: float) -> int:
    """Остаток в процентах для человека: вниз, но пока хоть что-то осталось — не меньше 1 %, чтобы «0 %» не стояло
    без исчерпания."""
    if limit <= 0 or spent >= limit:
        return 0
    if math.isinf(limit):
        return 100
    return max(1, math.floor((limit - spent) / limit * 100 + 1e-9))


def day(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")


def _setting(control, key: str, default, bounds, kind=float):
    value = control.get_setting(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not bounds[0] <= value <= bounds[1]:
        return default  # пусто или испорчено руками — прежнее умолчание
    if kind is int and value != int(value):
        return default
    return kind(value)


def answers_month(control) -> int:
    """Ответов vetka за личный период на человека: `settings.guest_month_answers`, нет — 100."""
    return _setting(control, ANSWERS_KEY, ANSWERS_MONTH, ANSWERS_RANGE, int)


def cap_month(control) -> float:
    """Скрытый потолок трат на человека за личный период, $: `settings.guest_cap_usd`, нет — $30."""
    return _setting(control, CAP_KEY, CAP_MONTH_USD, CAP_RANGE)


def pool_warn(control) -> float:
    """Общий порог предупреждения на всех в месяц, $: `settings.pool_warn_usd`, нет — $300."""
    return _setting(control, POOL_KEY, POOL_WARN_USD, POOL_RANGE)


class LimitReached(BudgetExhausted):
    """Ответы человека кончились (`own`): обработчики `BudgetExhausted` срабатывают как раньше."""

    def __init__(self, spent: float, why: str = "own"):
        super().__init__(spent)
        self.why = why


class Limits:
    """Счёт и состояние лимита поверх `control.db`; один на процесс (`box.Shared.limits`, `access.Desk`). Чтение
    (`answers_*`, `exhausted`, `left_percent`, `view`) строк не создаёт. `tz` — пояс по умолчанию (у человека без
    своего пояса в профиле). `backs` — `GuestLimit` ящиков по uid: досрочный общий ответ на накопленное (LOG-52)."""

    def __init__(self, control, clock: Callable[[], float] = time.time, tz: tzinfo = timezone.utc):
        self.control = control
        self.clock = clock
        self.tz = tz
        self.backs: dict[int, "GuestLimit"] = {}

    def month(self) -> str:
        """Календарный месяц UTC — только для `guest_spend`: общий порог, `/spend`, `Outliers`, себестоимость."""
        return month(self.clock())

    def utc_today(self) -> date:
        """Сегодня по UTC — до какого числа посчитан текущий месяц (подписи админки)."""
        return datetime.fromtimestamp(self.clock(), timezone.utc).date()

    # --- LOG-52: личный период -----------------------------------------------------------------------------------
    def zone(self, uid: int) -> tzinfo:
        """Пояс человека из профиля; нет или неизвестен — пояс по умолчанию."""
        p = self.control.profile(uid)
        if p is not None and p.tz:
            try:
                return ZoneInfo(p.tz)
            except (ValueError, KeyError):
                pass
        return self.tz

    def _dates(self, uid: int) -> tuple[date, date]:
        """(местная дата начала личного периода, местная дата сейчас)."""
        zone = self.zone(uid)
        d0 = datetime.fromtimestamp(self.control.cycle_anchor(uid), zone).date()
        return d0, datetime.fromtimestamp(self.clock(), zone).date()

    def period(self, uid: int) -> int:
        """Номер текущего личного периода человека."""
        return cycle_of(*self._dates(uid))

    def today(self, uid: int) -> str:
        """Местный день человека, YYYY-MM-DD (строка «сохранила, отвечу DD.MM» — раз в местный день)."""
        return self._dates(uid)[1].isoformat()

    def renew_info(self, uid: int) -> tuple[int, str]:
        """Когда лимит обновится: (через сколько дней, не меньше 1; «DD.MM» в поясе человека)."""
        d0, today = self._dates(uid)
        nxt = renew_day(d0, cycle_of(d0, today))
        return max(1, (nxt - today).days), nxt.strftime("%d.%m")

    def renew_texts(self, uid: int) -> dict:
        """Поля текстов про лимит: `days` («12 дней»), `date` («27.12»)."""
        n, when = self.renew_info(uid)
        return {"days": access.days_text(n), "date": when}

    def local_hour(self, uid: int) -> int:
        return datetime.fromtimestamp(self.clock(), self.zone(uid)).hour

    # --- $: себестоимость и скрытый потолок ------------------------------------------------------------------
    def add(self, uid: int, usd: float) -> None:
        """Трата в $ (строка `usage` с ценой): календарный `guest_spend` (общий порог, себестоимость) и личный
        период (скрытый потолок). `GONE_UID` (импорт, голосовой отзыв) — только календарный."""
        if usd and usd > 0:
            self.control.spend_add(uid, self.month(), float(usd))
            if uid:
                self.control.cycle_usd_add(uid, self.period(uid), float(usd))
                self._mark_out(uid)

    def spent(self, uid: int) -> float:
        """$ человека за личный период — для скрытого потолка."""
        return self.control.cycle_usd_of(uid, self.period(uid))

    def pool_spent(self) -> float:
        return self.control.spend_pool(self.month())

    def row(self, uid: int) -> dict:
        """Строка `guest_limit` (создаётся): слово для просьбы продлить и отметка просьбы."""
        return self.control.limit_row(uid, self.month())

    def flags(self, uid: int) -> dict | None:
        """Флаги лимита текущего периода (только чтение); строки нет — None."""
        return self.control.limit_flags(uid, self.period(uid))

    def answers_month(self) -> int:
        return answers_month(self.control)

    def cap_month(self) -> float:
        return cap_month(self.control)

    def pool_warn(self) -> float:
        return pool_warn(self.control)

    def extra(self, uid: int) -> int:
        """LOG-45: прибавка «Добавить ответов» к текущему периоду."""
        return self.control.access_answers(uid, self.period(uid))

    def unlimited(self, uid: int) -> bool:
        """LOG-45: «Безлимит» — личный предел не действует ни по ответам, ни по $."""
        row = self.control.access_row(uid)
        return bool(row is not None and row["unlimited"])

    def extensions(self, uid: int) -> int:
        row = self.flags(uid)
        return int(row["extensions"]) if row is not None else 0

    def base_answers(self, uid: int) -> int:
        """Обычные ответы периода: норма × (1 + продлений) + прибавка админа."""
        return self.answers_month() * (1 + self.extensions(uid)) + self.extra(uid)

    def month_answers(self, uid: int) -> int:
        """Ответы периода без запасов и без учёта безлимита: обычные + наибольшая прибавка «в месяц» по коду."""
        return self.base_answers(uid) + self.month_bonus(uid)

    def answers_spent(self, uid: int) -> int:
        return self.control.answers_of(uid, self.period(uid))

    def answers_allowance(self, uid: int) -> float:
        """Сколько ответов можно в этом периоде всего: ответы периода, остаток запасов и уже ушедшее из них в этом
        периоде (оно сидит в счёте периода). Безлимит — бесконечность."""
        if self.unlimited(uid):
            return math.inf
        return self.month_answers(uid) + self.stock_left(uid) + self.stock_drawn(uid)

    def answers_left(self, uid: int) -> float:
        return max(0, self.answers_allowance(uid) - self.answers_spent(uid))

    def cap_usd(self, uid: int) -> float:
        """Скрытый $-потолок периода: растёт вместе с ответами — cap × (ответов всего / норма). Безлимит — ∞."""
        allowance = self.answers_allowance(uid)
        if math.isinf(allowance):
            return math.inf
        return self.cap_month() * allowance / self.answers_month()

    def over(self, uid: int) -> bool:
        """Упёрся ли человек в любой из двух пределов по счёту (без отметки `blocked_at`)."""
        return not self.unlimited(uid) and (self.answers_left(uid) <= 0 or self.spent(uid) >= self.cap_usd(uid))

    def exhausted(self, uid: int) -> bool:
        """Для человека «лимит закончился»: любой предел по счёту или отметка этого периода (резерв по худшему
        случаю не поместился в $-потолок, `GuestBudget.reserve`). Безлимит — никогда."""
        if self.unlimited(uid):
            return False
        row = self.flags(uid)
        return self.over(uid) or (row is not None and row["blocked_at"] is not None)

    def low(self, uid: int) -> bool:
        """80 % любого из двух пределов — повод для предупреждения «осталось 20 %»."""
        if self.unlimited(uid):
            return False
        return (self.answers_spent(uid) >= WARN_SHARE * self.answers_allowance(uid)
                or self.spent(uid) >= WARN_SHARE * self.cap_usd(uid))

    def left_percent(self, uid: int) -> int:
        """Остаток периода в процентах для человека — меньшее из двух: ответы периода (без ушедшего из запаса — у
        запаса свой процент, `stock_percent`) и скрытый $-потолок. Кончились — 0 %; безлимит здесь не учитывается."""
        if self.exhausted(uid):
            return 0
        by_answers = percent_left(self.month_answers(uid), self.answers_spent(uid) - self.stock_drawn(uid))
        return min(by_answers, percent_left(self.cap_usd(uid), self.spent(uid)))

    def charge(self, uid: int, answers: int, usd: float = 0.0) -> int:
        """Ответ доставлен: списать `answers` (вес режется до остатка, ниже 0 не уходит) с раскладкой по промокодам;
        `usd` — стоимость вызова, давшего ответ, делится между кодами пропорционально. → списано ответов."""
        if answers <= 0:
            return 0
        unlimited = self.unlimited(uid)
        n = int(answers) if unlimited else int(min(answers, self.answers_left(uid)))
        if n <= 0:
            return 0
        k = self.period(uid)
        uses = [] if unlimited else self.control.promo_uses_of(uid)
        draws: list[tuple[int, int]] = []
        if uses:
            before = self.answers_spent(uid)
            after = before + n
            base = self.base_answers(uid)
            code, bonus = self._bonus(uses, k)
            if code is not None:  # часть между обычной нормой и нормой с прибавкой «в месяц»
                draws.append((code, max(0, min(after, base + bonus) - max(before, base))))
            over = after - max(before, base + bonus)  # часть сверх ответов периода — из запасов по порядку
            for code_id, left in self._stocks(uses):
                if over <= 0:
                    break
                take = min(left, over)
                draws.append((code_id, take))
                over -= take
        usd = max(0.0, float(usd or 0.0))
        self.control.answers_add_promo(uid, k, n, [(c, j, round(usd * j / n, 6)) for c, j in draws if j > 0],
                                       self.month())
        self._mark_out(uid)
        return n

    def _mark_out(self, uid: int) -> None:
        """Списание или трата исчерпали период — отметка `blocked_at` периода сразу, а не только в `reserve`: иначе
        человек, у которого лимит кончился на последнем ответе и который потом ничего не присылал, не получит «лимит
        обновился» (`GuestLimit.back_due` смотрит отметки прошлого периода). Возврат ответов её снимает
        (`unblock_if_room`, `_unblock`)."""
        if not self.unlimited(uid) and self.over(uid):
            self.control.limit_block(uid, self.period(uid))

    # --- LOG-50: промокоды в ответах ---------------------------------------------------------------------------
    @staticmethod
    def _bonus(uses: list[dict], k: int) -> tuple[int | None, int]:
        """Действующая в периоде `k` прибавка «в месяц»: (код с наибольшей, её ответы); нет — (None, 0)."""
        best = (None, 0)
        for u in uses:
            if u["kind"] == "monthly" and u["revoked_at"] is None and u.get("from_period") is not None \
                    and u["from_period"] <= k <= u["until_period"] and int(u["convs"]) > best[1]:
                best = (u["code_id"], int(u["convs"]))
        return best

    def _stocks(self, uses: list[dict]) -> list[tuple[int, int]]:
        """Действующие запасы с остатком, по порядку применения: (код, остаток ответов)."""
        drawn = self.control.promo_drawn(uses[0]["uid"]) if uses else {}
        out = []
        for u in uses:
            if u["kind"] == "stock" and u["revoked_at"] is None:
                left = int(u["convs"]) - drawn.get(u["code_id"], 0)
                if left > 0:
                    out.append((u["code_id"], left))
        return out

    def month_bonus(self, uid: int) -> int:
        return self._bonus(self.control.promo_uses_of(uid), self.period(uid))[1]

    def stock_left(self, uid: int) -> int:
        return sum(left for _, left in self._stocks(self.control.promo_uses_of(uid)))

    def stock_drawn(self, uid: int) -> int:
        """Сколько ответов в этом периоде ушло из запасов (в том числе снятых позже): это уже часть счёта периода."""
        stock = {u["code_id"] for u in self.control.promo_uses_of(uid) if u["kind"] == "stock"}
        return sum(v for c, v in self.control.promo_drawn(uid, self.period(uid)).items() if c in stock)

    def stock_percent(self, uid: int) -> int | None:
        """Остаток запаса в процентах от действующих запасов; запаса нет — None."""
        uses = [u for u in self.control.promo_uses_of(uid) if u["kind"] == "stock" and u["revoked_at"] is None]
        total = sum(int(u["convs"]) for u in uses)
        if total <= 0:
            return None
        return percent_left(total, total - self.stock_left(uid))

    # --- состояние ---------------------------------------------------------------------------------------------
    def unblock_if_room(self, uid: int) -> bool:
        """Код или админ добавили ответов: отметка исчерпания и предупреждений снимаются, если для них больше нет
        оснований. → снята ли."""
        row = self.flags(uid)
        if row is None:
            return False
        if (row["blocked_at"] is not None and not self.over(uid)) or (row["warned"] and not self.low(uid)):
            self.control.limit_unblock(uid, self.period(uid))
            return True
        return False

    def mark_notified(self, uid: int) -> bool:
        """Отметки «лимит закончился, полный текст ушёл» этого периода (тексты админки и голосового при
        исчерпании). → первый ли это текст в периоде."""
        k = self.period(uid)
        self.control.limit_block(uid, k)
        return self.control.limit_notify(uid, k, self.today(uid))

    def blocked(self, uid: int) -> bool:
        return self.exhausted(uid)

    def state(self, uid: int) -> str:
        """`unlimited` | `blocked` (лимит закончился) | `warn` (80 %) | `ok`; только чтение."""
        if self.unlimited(uid):
            return "unlimited"
        if self.exhausted(uid):
            return "blocked"
        return "warn" if self.low(uid) else "ok"

    view = state  # админка (этап 8): то же, только чтением

    def usage(self, uid: int) -> dict:
        """Для админки «Люди» (решение владельца 14.12, K_MIN здесь снят): ответы и $ личного периода человека и
        когда лимит обновится (LOG-52)."""
        allowance = self.answers_allowance(uid)
        days, when = self.renew_info(uid)
        d0, today = self._dates(uid)
        nxt = renew_day(d0, cycle_of(d0, today))
        return {"spent": self.answers_spent(uid), "allowance": allowance, "left": self.left_percent(uid),
                "usd": self.spent(uid), "cap": self.cap_usd(uid), "unlimited": self.unlimited(uid),
                "renew_days": days, "renew_date": when,
                "since": (nxt - timedelta(days=PERIOD_DAYS)).strftime("%d.%m"),  # первый и последний день периода
                "till": (nxt - timedelta(days=1)).strftime("%d.%m")}

    def extend(self, uid: int, asked: bool = False) -> bool:
        return self.control.limit_extend(uid, self.period(uid), self.month(), asked)

    def grant(self, uid: int, answers: int, by: int) -> tuple[int, int]:
        """LOG-45 «Добавить ответов»: +`answers` к ответам периода, отметки сняты. → (ответов периода до, после)."""
        before = self.month_answers(uid)
        self.control.access_add_answers(uid, self.period(uid), self.month(), int(answers), by)
        return before, self.month_answers(uid)

    def remove_extra(self, uid: int, by: int) -> tuple[int, int] | None:
        """LOG-45 «Убрать добавленные ответы»: прибавка периода → 0. → (ответов периода до, после); прибавки нет —
        None."""
        before = self.month_answers(uid)
        if self.control.access_remove_answers(uid, self.period(uid), self.month(), by) <= 0:
            return None
        return before, self.month_answers(uid)

    def set_unlimited(self, uid: int, on: bool, by: int) -> bool:
        """LOG-45 «Безлимит» вкл/выкл. → изменился ли флаг."""
        return self.control.access_unlimited(uid, on, by, self.period(uid), self.month())

    async def back_early(self, uid: int) -> bool:
        """LOG-52 (ответ 3А): ответы вернулись раньше срока — общий ответ на накопленное ящиком человека. → ушёл ли
        он (нет ящика, накопленного или ответов — False: вызывающий шлёт прежний текст)."""
        lim = self.backs.get(uid)
        return lim is not None and await lim.back_early()


class GuestBudget(Budget):
    """Бюджет ящика человека: личный период, ответы и скрытый $-потолок — `Limits`. Резерв по худшему случаю. Общего
    потолка здесь нет (ответ владельца 1Б): $300 только предупреждает (`PoolWatch`)."""

    def __init__(self, db, uid: int, limits: Limits, clock: Callable[[], float] = time.time):
        super().__init__(db, timezone.utc, clock, cap=math.inf)
        self.uid = uid
        self.limits = limits
        self.on_block: Callable[[str], None] | None = None  # GuestLimit.blocked_now: текст и метрика фоном
        self.on_charge: Callable[[], None] | None = None  # GuestLimit.warn_if_low: предупреждения 20 % и «последний»
        self.on_held: Callable[[list[int]], None] | None = None  # GuestLimit.hold_many: записи без ответа — в накопленное

    def spent(self, now: float | None = None) -> float:
        return self.limits.spent(self.uid)

    def blocked(self) -> bool:
        """Ранний выход Echo, Proactive и разговора: лимит закончился, вызовов моделей больше не будет."""
        return self.limits.exhausted(self.uid)

    def answers_left(self) -> float:
        return self.limits.answers_left(self.uid)

    def free_first(self) -> bool:
        """LOG-89: True, пока от `Control.person_start` прошло меньше `FIRST_FREE_DAYS` суток, — `Proactive._charge` тогда не списывает ответ.
        Стоимость вызова в $ учитывается как обычно (`Limits.add`), здесь только счёт ответов."""
        start = self.limits.control.person_start(self.uid)
        return start is not None and 0 <= self.limits.clock() - start < FIRST_FREE_DAYS * 86400

    def reserve(self, est: float) -> None:
        """Перед любым вызовом модели: лимит закончился (нет ни одного ответа или $-потолок) — вызов не идёт. Резерв
        по худшему случаю не помещается в $-потолок — отметка «закончился» этого периода и тот же отказ."""
        spent = self.spent()
        if self.limits.exhausted(self.uid) or spent + self._reserved + est > self.limits.cap_usd(self.uid):
            self.limits.control.limit_block(self.uid, self.limits.period(self.uid))
            self._blocked("own")
            raise LimitReached(spent)
        self._reserved += est

    def charge_answers(self, answers: int, usd: float = 0.0) -> int:
        """Ответ vetka доставлен (`advisor.Advisor.charge`) → списано ответов."""
        n = self.limits.charge(self.uid, answers, usd)
        if self.on_charge is not None:
            try:
                self.on_charge()
            except Exception as e:
                log.error("limits: on_charge: %s", type(e).__name__)
        return n

    def held_now(self, ids: list[int]) -> None:
        """Echo: пачка прошла `gate`, пока ответы были, а к отклику лимит закончился (гонка на последнем ответе) — её
        записи в накопленное (общий ответ, когда лимит обновится) и текст «лимит закончился» один раз за период."""
        if self.on_held is not None:
            try:
                self.on_held(ids)
            except Exception as e:
                log.error("limits: on_held: %s", type(e).__name__)
        self._blocked("own")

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
        """«Осталось ответов vetka до 27.12: 92%» — мини-приложение (человеку не $, решение владельца 14.12; LOG-52 —
        до даты обновления личного периода)."""
        from .guest_texts import VY

        when = self.limits.renew_info(self.uid)[1]
        if self.limits.unlimited(self.uid):  # LOG-45: «из ∞» не пишем
            return access.T_SPENT_UNLIMITED.format(date=when)
        return VY["MINIAPP_SPENT"].format(date=when, p=self.limits.left_percent(self.uid))

    def stock_line(self) -> str:
        """LOG-50: строка запаса по промокоду (в процентах); запаса нет или безлимит — пусто."""
        if self.limits.unlimited(self.uid):
            return ""
        p = self.limits.stock_percent(self.uid)
        return "" if p is None else access.T_PROMO_STOCK_LINE.format(p=p)

    def exhausted_text(self, spent: float | None = None) -> str:
        return access.T_LIMIT_REACHED.format(**self.limits.renew_texts(self.uid))


class GuestLimit:
    """Лимит в ящике человека: трата $ после вызова, предупреждения «осталось 20 %» и «последний ответ», текст «лимит
    закончился», вход сообщений при исчерпании (накопленное — `state.limit_held` ящика), «лимит обновился» и общий
    ответ на накопленное (LOG-52), просьба продлить. Тексты человеку — на «вы» (`access.T_LIMIT_*`), владельцу —
    только слово (`texts.LIMIT_ASK`). `db` — `log.db` ящика, `advisor` — его советчик (ставит `box.build_box`)."""

    def __init__(self, uid: int, limits: Limits, tg, persona, metrics=None, clock: Callable[[], float] | None = None,
                 db=None):
        self.uid = uid
        self.limits = limits
        self.control = limits.control
        self.tg = tg
        self.persona = persona
        self.metrics = metrics
        self.clock = clock or limits.clock
        self.db = db
        self.advisor = None
        self._tasks: set[asyncio.Task] = set()
        self._back_lock = asyncio.Lock()
        limits.backs[uid] = self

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

    def renew(self) -> dict:
        """`days` и `date` для текстов: через сколько дней и какого числа лимит обновится (личный период)."""
        return self.limits.renew_texts(self.uid)

    def days(self) -> str:
        """«12 дней» до обновления лимита."""
        return self.renew()["days"]

    def date(self) -> str:
        """«27.12» — когда лимит обновится, в поясе человека."""
        return self.renew()["date"]

    async def _send(self, text: str, markup: dict | None = None) -> bool:
        try:
            await self.tg.send_message(self.uid, text, reply_markup=markup)
            return True
        except TelegramError as e:
            log.warning("limits: send: %s", error_note(e))
            return False

    # --- после траты и ответа ------------------------------------------------------------------------------------
    def after_spend(self, usd: float) -> None:
        """`usage.Recorder.on_spend`: трата строки `usage` → $ месяца и периода; предупреждения — `warn_if_low`."""
        self.limits.add(self.uid, usd)
        self.warn_if_low()

    def warn_if_low(self) -> None:
        """Предупреждения заранее (`GuestBudget.on_charge` и `after_spend`), каждое — один раз за период: после
        списания остался 1 ответ или меньше (но не 0) — «последний ответ» (`T_LIMIT_LAST`, гасит и «20 %»); иначе 80 %
        ответов или скрытого $-потолка — «осталось 20 %» (`T_LIMIT_WARN`). Безлимит и уже закончившийся лимит —
        без них."""
        if self.limits.unlimited(self.uid) or self.limits.exhausted(self.uid):
            return
        k = self.limits.period(self.uid)
        if 0 < self.limits.answers_left(self.uid) <= LAST_LEFT:
            if self.control.limit_warn_last(self.uid, k):
                self._track("limit_warn_last")
                self._bg(self._send(access.T_LIMIT_LAST.format(**self.renew())))
            return
        if self.limits.low(self.uid) and self.control.limit_warn(self.uid, k):
            self._track("limit_warn")
            self._bg(self._send(access.T_LIMIT_WARN.format(**self.renew()), self.markup()))

    def blocked_now(self, why: str) -> None:
        """`GuestBudget.on_block`: вызов не пошёл — текст «лимит закончился» фоном, один раз за период."""
        self._bg(self.notify(why))

    async def notify(self, why: str = "own") -> bool:
        """Полный текст «лимит закончился, обновится через N дней, DD.MM» — один раз за период (в этот местный день
        строки дня уже не будет). → ушёл ли он сейчас."""
        if not self.limits.mark_notified(self.uid):
            return False
        self._track("limit_reached", outcome="own")
        return await self._send(access.T_LIMIT_REACHED.format(**self.renew()), self.markup())

    # --- сообщения при исчерпании --------------------------------------------------------------------------------
    async def gate(self, text: str, voice: bool = False, caption: str = "") -> str:
        """Сообщение человека, когда лимит закончился (LOG-52). → "" — ответы есть, обычный путь; "hold" — текст
        сохранить в дневник без строки «что дальше» и без отклика, сразу 👌 и в накопленное (`hold`); "asked" — то же,
        и кризисный ответ с телефонами дошёл (LOG-65: после этой записи о безопасности больше не спрашивать); "done" —
        обработано, записи нет. `text` — только текст сообщения, `caption` — подпись фото.
        - Голос не скачивается и не сохраняется: `T_LIMIT_VOICE` с датой обновления (если это первое событие
          периода, полный текст потом не повторяется — в этом ответе уже всё есть).
        - Фото, место, стикер не сохраняются: `T_LIMIT_NOT_TEXT` с датой.
        - Команда — полный текст, записи нет.
        - Кризисные слова в тексте или подписи — кризисный ответ без модели; текст при этом сохраняется.
        - Текст: первый в периоде — полный `T_LIMIT_REACHED`; первый в следующие местные дни — строка
          `T_LIMIT_DAY_LINE`; остальные — только 👌."""
        from . import helplines

        if not self.limits.exhausted(self.uid):
            return ""
        if voice:
            self.limits.mark_notified(self.uid)
            await self._send(access.T_LIMIT_VOICE.format(**self.renew()), self.markup())
            return "done"
        command = text.startswith("/")
        saving = bool(text.strip()) and not command
        if memory.crisis_hint(text or caption):
            sent = await self._send(helplines.crisis_fallback(self.persona))
            return ("asked" if sent else "hold") if saving else "done"
        if not saving and not command:  # фото, место, стикер: в дневник сейчас идёт только текст
            await self._send(access.T_LIMIT_NOT_TEXT.format(**self.renew()), self.markup())
            return "done"
        if await self.notify("own"):
            return "hold" if saving else "done"
        if command:
            await self._send(access.T_LIMIT_REACHED.format(**self.renew()), self.markup())
            return "done"
        if self.control.limit_line(self.uid, self.limits.period(self.uid), self.limits.today(self.uid)):
            await self._send(access.T_LIMIT_DAY_LINE.format(**self.renew()), self.markup())
        return "hold"

    def hold(self, eid: int) -> None:
        """Запись сохранена без ответа, пока лимит закончился: в накопленное (`state.limit_held` ящика)."""
        self.hold_many([eid])

    def hold_many(self, eids: list[int]) -> None:
        """`hold` для нескольких записей (`GuestBudget.held_now` — пачка Echo после исчерпания); повторы не копятся."""
        if self.db is None:
            return
        ids = self.held()
        new = [int(e) for e in eids if int(e) not in ids]
        if new:
            self.db.set(HELD_KEY, {"ids": ids + new})

    def held(self) -> list[int]:
        raw = self.db.get(HELD_KEY) if self.db is not None else None
        ids = raw.get("ids") if isinstance(raw, dict) else None
        return [i for i in ids or [] if isinstance(i, int) and not isinstance(i, bool)]

    # --- LOG-52: лимит обновился и общий ответ на накопленное ------------------------------------------------------
    def _held_rows(self) -> tuple[list[dict], int]:
        """Накопленное для общего ответа: записи, которые человек не удалил, с текстом и без кризисных слов (на них уже
        ответили контактами помощи), новые первыми, до `LIMIT_BACK_MAX` по `RELATED_CHARS` знаков. → (записи по
        времени, сколько годных всего)."""
        from .advisor import LIMIT_BACK_MAX, RELATED_CHARS

        rows = []
        for eid in self.held():
            r = self.db.entry(eid)
            text = (r["text"] or "").strip() if r is not None else ""
            if text and not memory.crisis_hint(text):
                rows.append({"entry_id": r["id"], "day": r["day"], "time": r["time"], "created": r["created"],
                             "text": memory._clip(text, RELATED_CHARS)})
        rows.sort(key=lambda r: (r["created"], r["entry_id"]))
        return rows[-LIMIT_BACK_MAX:], len(rows)

    def _quiet(self) -> bool:
        """Режим «Не отвечать» — общего ответа нет, только шаблон."""
        from . import echo

        return echo.mode(self.db) == echo.OFF

    async def _answer(self, header: str) -> str:
        """Общий ответ на накопленное с шапкой `header` (1 ответ). → "answer" — ушёл; "none" — отвечать не на что
        (записей нет, «Не отвечать», нет советчика или лимит снова закончился); "quota" — провайдер ИИ отказал из-за
        лимита кабинета (накопленное ждёт); "error" — модель или Telegram подвели."""
        from .openai_api import ModelQuota

        memory.watch(self.db)
        rows, total = self._held_rows()
        if not rows or self.advisor is None or self._quiet() or self.limits.exhausted(self.uid):
            return "none"
        try:
            await self.advisor.limit_back(rows, total, header)
        except ModelQuota:
            return "quota"
        except Exception as e:
            log.warning("limits: back: %s", type(e).__name__)
            return "error"
        return "answer"

    def _clear(self) -> None:
        if self.db is not None:
            self.db.set(HELD_KEY, {"ids": []})

    async def back(self) -> str:
        """«Лимит обновился» (цикл `limit_back`): шапка `T_LIMIT_RENEWED` и общий ответ на накопленное или только
        шапка. Отказ кабинета провайдера — ничего не уходит, повтор через `BACK_RETRY_S`. → исход для журнала."""
        async with self._back_lock:
            how = await self._answer(access.T_LIMIT_RENEWED)
            if how == "quota":
                self.db.set(BACK_RETRY_KEY, self.clock() + BACK_RETRY_S)
                return how
            if how != "answer":
                await self._send(access.T_LIMIT_RENEWED)
            self._clear()
            self._track("limit_back", outcome=how)
            return how

    async def back_early(self) -> bool:
        """Ответы вернулись раньше срока (ответ владельца 3А): накопленное есть — общий ответ с шапкой
        `T_LIMIT_ADDED_BACK` вместо прежнего текста. → ушёл ли он (False — вызывающий шлёт свой прежний текст)."""
        if self.db is None or not self.held():
            return False
        async with self._back_lock:
            how = await self._answer(access.T_LIMIT_ADDED_BACK)
            if how != "quota":
                self._clear()
            if how == "answer":
                self._track("limit_back", outcome="early")
            return how == "answer"

    def back_soon(self) -> bool:
        """Промокод вернул ответы (ответ 3А): накопленное есть и отвечать можно — общий ответ фоном, после
        подтверждения кода. → будет ли он (тогда подтверждение без «рассказывайте»)."""
        if self.db is None or not self.held() or self._quiet() or self.advisor is None \
                or self.limits.exhausted(self.uid):
            return False
        self._bg(self.back_early())
        return True

    def back_due(self) -> int | None:
        """Пора ли писать «лимит обновился»: период сменился, в прошлом лимит закончился, в этом ещё не писали,
        местный час в окне `BACK_HOURS`, отказ кабинета не ждёт повтора. → номер периода или None."""
        k = self.limits.period(self.uid)
        if k < 1:
            return None
        prev = self.control.limit_flags(self.uid, k - 1)
        if prev is None or (prev["blocked_at"] is None and prev["notified_at"] is None):
            return None
        cur = self.control.limit_flags(self.uid, k)
        if cur is not None and cur["back_at"] is not None:
            return None
        retry = self.db.get(BACK_RETRY_KEY) if self.db is not None else None
        if isinstance(retry, (int, float)) and retry > self.clock():
            return None
        if not BACK_HOURS[0] <= self.limits.local_hour(self.uid) < BACK_HOURS[1]:
            return None
        return k

    async def step(self) -> str:
        """Шаг цикла `limit_back`: захват отметки периода до отправки — после падения между захватом и отправкой
        сообщение теряется, но не дублируется (в журнале тогда есть `limits: back claimed` без `limits: back <исход>`);
        отказ кабинета провайдера снимает захват. → исход ("" — не пора)."""
        if self.db is None:
            return ""
        k = self.back_due()
        if k is None or not self.control.limit_claim_back(self.uid, k):
            return ""
        log.info("limits: back claimed")
        how = await self.back()
        if how == "quota":
            self.control.limit_unclaim_back(self.uid, k)
        log.info("limits: back %s", how)
        return how

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("limit_back", self.step, BACK_EVERY, first_delay=90.0, label="limit back")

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


class PoolWatch:
    """LOG-51 (ответ владельца 1Б): общий порог трат на всех ($300 в календарный месяц UTC, `pool_warn`) только предупреждает админов
    на 50, 80 и 100 % — лента, Telegram, почта (`heirs.Notify.deliver`, вид `pool_warn`); каждый порог — один раз в
    месяц (`state.pool_warn`). Никого не останавливает. В сумму входят и траты импорта и голосового отзыва на
    `GONE_UID` (`spend_pool`)."""

    def __init__(self, limits: Limits, notify, clock: Callable[[], float] | None = None):
        self.limits = limits
        self.control = limits.control
        self.notify = notify
        self.clock = clock or limits.clock

    async def step(self) -> int:
        """→ порог, о котором ушло предупреждение (0 — ни о каком)."""
        m = month(self.clock())
        spent, cap = self.control.spend_pool(m), self.limits.pool_warn()
        st = self.control.get_state(POOL_STATE_KEY)
        sent = list(st.get("sent") or []) if isinstance(st, dict) and st.get("month") == m else []
        crossed = [p for p in POOL_STEPS if spent >= cap * p / 100 and p not in sent]
        if not crossed:
            return 0
        top = max(crossed)
        self.control.set_state(POOL_STATE_KEY, {"month": m, "sent": sorted(set(sent) | set(crossed))})
        await self.notify.deliver("pool_warn", texts.POOL_WARN.format(p=top, spent=spent, cap=cap, month=m))
        log.info("limits: pool warn %s", top)
        return top

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("pool_warn", self.step, POOL_EVERY, first_delay=120.0, label="pool warn")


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
        return max(OUTLIER_RATIO * median, self.limits.cap_month()), median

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
                text = texts.SPEND_OUTLIER_FEW.format(word=word, spent=mine, month=self.limits.cap_month(),
                                                      k=reports.K_MIN)
            else:
                text = texts.SPEND_OUTLIER.format(word=word, spent=mine, median=median, ratio=OUTLIER_RATIO,
                                                  month=self.limits.cap_month())
            await self.notify.deliver("spend_outlier", text, uid=uid)
            log.info("limits: spend outlier")
            sent += 1
        return sent

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("spend_outlier", self.step, OUTLIER_EVERY, first_delay=300.0, label="spend outlier")
