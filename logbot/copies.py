"""Когда сделана последняя удачная резервная копия — для раздела «Здоровье» веб-админки. Только чтение.

Копии делает супервизор (`boot.py`, `snapshot.Snapshots.save`): объект `snapshots/<время>-<hex>.enc`, и лишь после его
удачной записи — указатель `snapshots/latest.json`. Поэтому здесь проверяется результат в бакете, а не то, что
супервизор пытался: указатель читается, объект, на который он указывает, есть в списке, время берётся из имени объекта.
Сам снимок не скачивается и не расшифровывается; в журнал — только тип ошибки.

Доступ — тот же, что у супервизора того же контейнера (`tee.Google`); новых прав не нужно. Вне защищённой машины
снимков нет: `from_env` → None. Проверка идёт циклом диспетчера, страница админки берёт готовое из памяти (`view`).
"""

from __future__ import annotations

import calendar
import json
import logging
import os
import re
import time
from typing import Callable

from . import snapshot, tee
from .loops import LoopSpec

log = logging.getLogger(__name__)

CHECK_EVERY = 120.0  # с: чаще, чем появляются копии, — новую видно сразу
FIRST_DELAY = 5.0
NAME = re.compile(re.escape(snapshot.PREFIX) + r"(\d{8}T\d{6}Z)-[0-9a-f]+\.enc")


class Copies:
    """`state` — исход последней состоявшейся проверки: `found` | `missing` (копий нет) | `lost` (указатель есть, копии
    нет); None — ещё не было. Сбой проверки его не меняет: `view` показывает, сколько времени назад он получен."""

    def __init__(self, store, every: float, clock: Callable[[], float] = time.time):
        self.store = store  # tee.Google или заглушка: get/list
        self.every = every  # с: как часто супервизор делает копии
        self.clock = clock
        self.started = clock()
        self.state: str | None = None
        self.copy_at: float | None = None
        self.checked_at: float | None = None
        self.error = ""

    async def step(self) -> None:
        try:
            self.state, self.copy_at = await self._look()
        except Exception as e:  # не узнали — это не «копии нет»; повтор на следующем шаге
            log.warning("copies: %s", type(e).__name__)
            self.error = type(e).__name__
            return
        self.error, self.checked_at = "", self.clock()

    async def _look(self) -> tuple[str, float | None]:
        got = await self.store.get(snapshot.LATEST)
        if got is None:
            return "missing", None
        name = json.loads(got[0])["object"]
        at = calendar.timegm(time.strptime(NAME.fullmatch(name).group(1), "%Y%m%dT%H%M%SZ"))
        return ("found" if name in await self.store.list(snapshot.PREFIX) else "lost"), float(at)

    def view(self) -> dict:
        """Для `health.backups`: исход проверки, сколько секунд назад она была, время копии, расписание, секунд с
        запуска."""
        now = self.clock()
        return {"state": self.state, "checked": None if self.checked_at is None else now - self.checked_at,
                "age": None if self.copy_at is None else now - self.copy_at, "every": self.every,
                "up": now - self.started, "error": self.error}

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("copies", self.step, CHECK_EVERY, first_delay=FIRST_DELAY)


def from_env(session, env: dict[str, str] | None = None) -> Copies | None:
    """Проверка копий защищённой машины; вне её или без настроек ключевого проекта — None."""
    env = dict(os.environ if env is None else env)
    if env.get("VETKA_CONFIDENTIAL") != "1":
        return None
    try:
        keys = tee.KeyProject.from_env(env)
        every = max(0.01, float(env.get("VETKA_SNAPSHOT_MINUTES") or 5)) * 60  # как в `boot.Boot`
    except (tee.TeeError, ValueError) as e:
        log.error("copies: not configured: %s", type(e).__name__)
        return None
    return Copies(tee.Google(session, keys), every)
