"""Сообщения владельцу об ошибках Claude в автоматических сценариях (LOG-21, SPEC §5б).

Отклик на запись (`echo`), «в этот день» (`advisor.summarize`) и темы (`hints._pick`) при ошибке модели
сами ничего не показывают: отклик молчит, строки «о чём было» и темы модели заменяются запасным путём.
С Claude битый ключ, закрытая модель или отказ так остались бы незамеченными, поэтому о них — одно сообщение
в личку владельца: строка сценария (`texts.ALERT_WHERE`) и тот же текст, что у задачи (`owner_text`).
Не чаще раза в `EVERY` на причину (`state.claude_alerts` — `{причина: время}`), без кнопки «Повторить»:
повтор платного отклика запрещён (LOG-16), а темы и «в этот день» уже доставлены без модели.

С LOG-51 сюда же отказ кабинета по деньгам (`ModelQuota`, у Claude и OpenAI): причина "quota".
Остальные ошибки (5xx, обычный 429, сеть, таймаут, обрезка, бюджет) и ошибки OpenAI — только в журнал, как раньше.
Сам сценарий модуль не меняет; сбой отправки — в журнал, наружу не поднимается. В группу ничего не шлётся.
"""

from __future__ import annotations

import logging
import time
from typing import Callable

from . import texts
from .openai_api import ModelQuota, ModelRefused, ModelUnavailable

log = logging.getLogger(__name__)

STATE_KEY = "claude_alerts"
EVERY = 24 * 3600


def reason(e: BaseException) -> str | None:
    """Причина, о которой стоит сказать владельцу: "key" | "model" | "refused" | "quota"; остальное — None.
    "quota" (LOG-51) — у обоих поставщиков: кабинет отказал по деньгам, люди ждут ответа «позже»."""
    if isinstance(e, ModelQuota):
        return "quota"
    if isinstance(e, ModelRefused):
        return "refused"
    if isinstance(e, ModelUnavailable) and e.provider == "claude":
        return e.reason
    return None


def owner_text(e: BaseException) -> str | None:
    """Текст ошибки Claude владельцу (без «⚠️»): общий у задач (`jobs.error_text`) и сообщений здесь."""
    r = reason(e)
    if r == "key":
        return texts.CLAUDE_KEY_INVALID
    if r == "model":
        return texts.CLAUDE_MODEL_UNAVAILABLE.format(model=e.model)
    if r == "refused":
        return texts.CLAUDE_REFUSED
    if r == "quota":
        return texts.CLAUDE_QUOTA
    return None


class Alerts:
    def __init__(self, db, tg, owner_id: int, clock: Callable[[], float] = time.time):
        self.db = db
        self.tg = tg
        self.owner_id = owner_id
        self.clock = clock

    async def notify(self, e: BaseException, where: str) -> bool:
        """Сообщить об ошибке `e` сценария `where` ("echo" | "hints"). True — сообщение ушло."""
        r = reason(e)
        if r is None:
            return False
        now = self.clock()
        sent = self.db.get(STATE_KEY)
        sent = sent if isinstance(sent, dict) else {}
        last = sent.get(r)
        if isinstance(last, (int, float)) and 0 <= now - last < EVERY:
            return False
        try:
            await self.tg.send_message(self.owner_id, texts.ALERT_WHERE[where] + "\n\n" + owner_text(e))
        except Exception as exc:
            log.warning("alerts: %s", type(exc).__name__)
            return False
        self.db.set(STATE_KEY, {**sent, r: now})
        return True
