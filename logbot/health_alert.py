"""Сигнал админу №1, когда «Здоровье» краснеет (LOG-60): сообщение в Telegram и письмо, потом одно о восстановлении.

Показатели — те же, что на странице: `items` — это `admin.Admin.health_items`, своих правил и текстов о поломке здесь
нет. Шлём только об устойчивом «Сломано»: `CONFIRM` проверок подряд. Жёлтое и «нет данных» не шлём, но и починкой
«нет данных» не считаем: после перезапуска показатель молчит, а не выздоровел (`_fixed`).

Ложная тревога при запуске. Первая проверка — через `FIRST_DELAY` после старта: за это время разбирается накопленное
за простой. Неподтверждённые красные проверки прежнего запуска не считаются.

Спам. О поломке одного показателя — одно сообщение, о починке — одно. Сломался снова в течение `AGAIN` — починкой
считаем только `CONFIRM_AGAIN` хороших проверок подряд, поэтому мигающий показатель не шлёт пару сообщений каждые
несколько минут.

Каналы независимы: у показателя хранится, в какие каналы о нём сказано (`told`). Не ушло в Telegram — письмо уходит, а
Telegram пробуем на следующей проверке. О починке пишем только туда, где сказали о поломке. Письмо, принятое в
`mail.Queue`, считается отправленным: повторы — её дело.

О деньгах, ключе и модели ИИ в Telegram сразу пишет `alerts.py`. Если он об этой поломке уже написал, здесь уходит
только письмо; если первым написал этот модуль, он ставит отметку `alerts.py`, и тот не повторяет.

Состояние — `state.health_alert` в `control.db`: ключ показателя → счётчики, время и каналы. Текстов, имён и id людей
нет ни в нём, ни в журнале, ни в сообщениях. Процесс, который не запустился, отсюда написать не может: это видит
внешняя проверка `/health` (README, «Наблюдаемость»).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable

from . import alerts, behavior, health
from .admin import duration
from .heirs import idem

log = logging.getLogger(__name__)
_T = behavior.data("admin.json")
TEXT = _T["HEALTH_ALERT"]

STATE_KEY = "health_alert"
EVERY = 180.0  # с между проверками
FIRST_DELAY = 600.0  # с после старта до первой проверки
CONFIRM = 2  # проверок подряд: столько красных — сломано, столько хороших — починилось
AGAIN = 86400.0  # с: поломка того же показателя после починки — повторная
CONFIRM_AGAIN = 20  # хороших проверок подряд после повторной поломки (час)
NAMES_MAX = 2  # названий в первой строке, как в итоге на странице
ITEMS_MAX = 5  # поломок с пояснением в одном сообщении: предел Telegram — 4096 знаков
YELLOW_IS_FIXED = frozenset({"mail", "drive"})  # жёлтые днями, хотя уже работают: письмо недельной давности, один Диск
TG, MAIL = "tg", "mail"


def _fixed(item: dict) -> bool:
    """Показатель точно снова работает. Жёлтый у остальных после перезапуска означает «ещё не знаем»."""
    return item["level"] == health.OK or item["level"] == health.WARN and item["id"] in YELLOW_IS_FIXED


def _names(items: list[dict]) -> str:
    more = len(items) - NAMES_MAX
    return ", ".join(i["title"] for i in items[:NAMES_MAX]) + (_T["HEALTH_MORE_BAD"].format(n=more) if more > 0 else "")


class HealthAlert:
    """`items` — показатели «Здоровья», `tg` — `telegram.Scoped` только на админа №1, `queue` — `mail.Queue`."""

    def __init__(self, control, items: Callable[[], list[dict]], tg, queue, url: str,
                 clock: Callable[[], float] = time.time):
        self.control = control
        self.items = items
        self.tg = tg
        self.queue = queue
        self.url = url
        self.clock = clock
        saved = control.get_state(STATE_KEY)
        self.state: dict[str, dict[str, Any]] = saved if isinstance(saved, dict) else {}
        for rec in self.state.values():
            if not rec["told"]:
                rec["bad"] = 0

    async def step(self) -> None:
        now = self.clock()
        items = {i["id"]: i for i in self.items()}
        self._count(items, now)
        broken = [i for key, i in items.items() if self._rec(key)["bad"] >= CONFIRM]
        fixed = [i for key, i in items.items() if self._is_back(self._rec(key), now)]
        for channel in (TG, MAIL):
            fresh = [i for i in broken if channel not in self.state[i["id"]]["told"]]
            if channel == TG:
                known = [i for i in fresh if self._alerted(i)]
                self._told(known, TG)
                fresh = [i for i in fresh if i not in known]
            if fresh and await self._send(channel, "bad", fresh, self._bad_text(fresh)):
                self._told(fresh, channel)
                if channel == TG:
                    self._mark_alerts(fresh, now)
            back = [i for i in fixed if channel in self.state[i["id"]]["told"]]
            if back and await self._send(channel, "ok", back, self._ok_text(back, broken, now)):
                for i in back:
                    self.state[i["id"]]["told"].remove(channel)
                    self.state[i["id"]]["closed"] = now
        self.state = {k: r for k, r in self.state.items()
                      if r["told"] or r["bad"] or now - (r["closed"] or 0.0) < AGAIN}
        if self.state != self.control.get_state(STATE_KEY, {}):
            self.control.set_state(STATE_KEY, self.state)

    # --- учёт -------------------------------------------------------------------------------------------------------
    def _rec(self, key: str) -> dict:
        return self.state.get(key) or {"bad": 0, "good": 0, "since": 0.0, "told": [], "closed": None}

    def _count(self, items: dict[str, dict], now: float) -> None:
        for key, item in items.items():
            rec = self._rec(key)
            if item["level"] == health.BAD:
                if not rec["bad"] and not rec["told"]:
                    rec["since"] = now
                rec["bad"], rec["good"] = rec["bad"] + 1, 0
                self.state[key] = rec
            elif key in self.state:
                rec["bad"], rec["good"] = 0, rec["good"] + 1 if _fixed(item) else 0

    @staticmethod
    def _is_back(rec: dict, now: float) -> bool:
        again = rec["closed"] is not None and 0 <= rec["since"] - rec["closed"] < AGAIN
        return bool(rec["told"]) and rec["good"] >= (CONFIRM_AGAIN if again else CONFIRM)

    def _told(self, items: list[dict], channel: str) -> None:
        for i in items:
            self.state[i["id"]]["told"].append(channel)

    # --- `alerts.py`: деньги, ключ и модель ИИ ------------------------------------------------------------------------
    def _alerts_state(self) -> dict:
        sent = self.control.get_state(alerts.STATE_KEY)
        return sent if isinstance(sent, dict) else {}

    def _alerted(self, item: dict) -> bool:
        """`alerts.py` уже написал об этой же поломке. Он пишет сразу при сбое, а мы замечаем на ближайшей проверке."""
        if item["id"] != "ai" or item["why"] not in health.HARD:
            return False
        at = self._alerts_state().get(item["why"])
        return isinstance(at, (int, float)) and at >= self.state["ai"]["since"] - FIRST_DELAY - EVERY

    def _mark_alerts(self, items: list[dict], now: float) -> None:
        for i in items:
            if i["id"] == "ai" and i["why"] in health.HARD:
                self.control.set_state(alerts.STATE_KEY, {**self._alerts_state(), i["why"]: now})

    # --- тексты и отправка ------------------------------------------------------------------------------------------
    def _bad_text(self, items: list[dict]) -> str:
        blocks = [TEXT["item"].format(title=i["title"], line=i["line"], todo=i["todo"]) for i in items[:ITEMS_MAX]]
        return TEXT["bad"].format(names=_names(items), items="\n\n".join(blocks), url=self.url)

    def _ok_text(self, items: list[dict], broken: list[dict], now: float) -> str:
        blocks = [TEXT["ok_item"].format(title=i["title"], age=duration(now - self.state[i["id"]]["since"]))
                  for i in items]
        rest = TEXT["rest"].format(names=_names(broken)) if broken else TEXT["rest_none"]
        return TEXT["ok"].format(items="\n".join(blocks), rest=rest)

    async def _send(self, channel: str, kind: str, items: list[dict], text: str) -> bool:
        """Одно сообщение в один канал → ушло ли. Сбой — в журнал, наружу не поднимается."""
        admin = next(iter(self.control.admins(active_only=True)), None)
        if admin is None:
            return False
        try:
            if channel == TG:
                await self.tg.send_message(admin["tg_id"], text)
            elif self.queue.configured and admin["email"]:
                await self.queue.add("admin", admin["email"], TEXT["subject_" + kind].format(names=_names(items)), text,
                                     idem("health", kind, self.clock(), *(i["id"] for i in items)))
            else:
                return False
        except Exception as e:
            log.warning("health alert: %s: %s", channel, type(e).__name__)
            return False
        log.info("health alert: %s %s", channel, kind)
        return True

    async def run(self, stop: asyncio.Event) -> None:
        """Своя задача, а не цикл `Dispatcher`: вставший диспетчер — одна из поломок, о которых надо сказать."""
        delay = FIRST_DELAY
        while True:
            try:
                await asyncio.wait_for(stop.wait(), delay)
                return
            except TimeoutError:
                delay = EVERY
            try:
                await self.step()
            except Exception as e:
                log.error("health alert: %s", type(e).__name__)
