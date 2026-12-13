"""Признак связи человека и срок передачи (SPEC §6): общие функции для бота, мини-приложения и передачи близким.

`touch` продлевает `last_contact` ящика — сообщение человека, нажатие кнопки, «Я здесь», ссылка «Я на связи».
Срок передачи — `DEADLINE_DAYS` дней тишины; его ведёт хранитель на Cloudflare (`heirs.py`, `keeper/`), здесь только
арифметика и окно 10–22, в котором бот пишет человеку первым.

LOG-40: старый рубильник владельца (`switch.Switch`: сообщение в группу `log_diary`, учебная тревога, текст
наследникам) удалён вместе с модулем `switch.py`; отсюда остались только эти функции.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from . import texts
from .telegram import buttons

DAY = 86400
DEADLINE_DAYS = 120
WARN_DAYS = (14, 3)  # «срок подходит»: с 14 дней до срока сообщения первым и напоминания молчат (`hints.switch_warning`)
WINDOW_HOURS = (10, 22)


def touch(db, ts: float) -> None:
    """Признак связи: сообщение человека, «Я здесь», «Я на связи»."""
    if ts > (db.get("last_contact") or 0):
        db.set("last_contact", ts)


def in_window(now: float, tz: ZoneInfo) -> bool:
    h = datetime.fromtimestamp(now, tz).hour
    return WINDOW_HOURS[0] <= h < WINDOW_HOURS[1]


def days_left(now: float, last_contact: float) -> float:
    return (last_contact + DEADLINE_DAYS * DAY - now) / DAY


def here_markup() -> dict:
    return buttons([(texts.HERE_BUTTON, "here")])
