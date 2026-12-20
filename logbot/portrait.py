"""Файлы памяти на Google Диске (LOG-17 + LOG-85 этап 3).

1. Прежний файл портрета (`PATH`, в папке «Vetka»): до отдельного «да» человека на карточку остаётся в прежнем
   формате и собирается ТОЛЬКО из прежних совместимых видов (`card.render_legacy_portrait`), без фактов дня,
   без планов, без просьб, без «не подходит», без «его слов» и без догадок. При переносе таблиц флаг `dirty`
   не ставится — существующий файл на Диске без изменений не перезаписывается.
2. Личная карточка (`card.CARD_PATH`): выгружается на Google Диск ТОЛЬКО после явного согласия человека («да»,
   `card.drive_consent(db) == True`), задачей `put_private_text` в корень Диска — ВНЕ папки «Vetka», чтобы
   близким («Цифровое посмертие») карточка и факты дня не передавались никогда.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable

from . import card, memory
from .loops import LoopSpec, run_loop

log = logging.getLogger(__name__)

PATH = "Портрет — наблюдения бота, не слова автора.md"
CARD_PATH = card.CARD_PATH
REBUILD_EVERY = 86400  # не чаще раза в сутки
STEP_EVERY = 60
FIRST_DELAY = 600


def render(db) -> str:
    """Markdown прежнего файла портрета — только из прежних видов, без полной карточки и фактов."""
    return card.render_legacy_portrait(db)


def render_card(db, vy: bool = True) -> str:
    """Markdown полной личной карточки (выгружается только с явного согласия «да» и вне папки «Vetka»)."""
    return card.render_markdown(db, vy=vy)


class PortraitFile:
    def __init__(self, db, outbox, clock: Callable[[], float] = time.time, vy: bool = True):
        self.db = db
        self.outbox = outbox
        self.clock = clock
        self.vy = vy

    def step(self) -> bool:
        """→ True, если поставлена пересборка портрета или (при согласии «да») личной карточки."""
        did = False
        now = self.clock()

        st = self.db.get(memory.PORTRAIT_FILE_KEY)
        st = st if isinstance(st, dict) else {}
        if st.get("dirty") is True:
            put_at = st.get("put_at")
            if not (isinstance(put_at, (int, float)) and 0 <= now - put_at < REBUILD_EVERY):
                with self.db.tx():
                    self.outbox.enqueue("put_text", {"path": PATH, "portrait_live": True})
                    self.db.set(memory.PORTRAIT_FILE_KEY, {"dirty": False, "put_at": now})
                did = True

        cst = card.drive_state(self.db)
        if cst["consent"] and cst["dirty"]:
            c_put = cst["put_at"]
            if not (isinstance(c_put, (int, float)) and 0 <= now - c_put < REBUILD_EVERY):
                with self.db.tx():
                    self.outbox.enqueue("put_private_text", {"path": CARD_PATH, "card_live": True, "vy": self.vy})
                    self.db.set(card.DRIVE_KEY, {**cst, "dirty": False, "put_at": now})
                did = True

        return did

    async def _loop_step(self) -> None:
        self.step()

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("portrait", self._loop_step, STEP_EVERY, first_delay=FIRST_DELAY, label="portrait step")

    async def run(self, stop: asyncio.Event) -> None:
        await run_loop(self.loop_spec(), stop)
