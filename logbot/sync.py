"""Синхронизация с Диска: раз в 5 минут перечитать изменённые файлы дней, обновить индекс поиска по словам.

Дни с неотправленными задачами пропускаются (локальная правда для них ещё не на Диске)
и перечитываются, когда очередь по ним опустеет. Заодно читается отметка «Я здесь» из моста.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Callable

from . import diary, switch
from .bridge import BridgeError
from .db import Db
from .loops import LoopSpec, run_loop
from .search import Search, index_day

log = logging.getLogger(__name__)

INTERVAL = 5 * 60
OVERLAP_MS = 60_000


class Sync:
    def __init__(self, db: Db, bridge, search: Search, clock: Callable[[], float] = time.time,
                 lock: asyncio.Lock | None = None):
        self.db = db
        self.bridge = bridge
        self.search = search
        self.clock = clock
        # Общий с Deleter замок: ответ `read`, начатый до удаления, не запишет удалённый текст обратно.
        self.lock = lock or asyncio.Lock()

    async def run_once(self) -> int:
        """Вернуть число обновлённых дней."""
        if not self.bridge.configured:
            return 0
        try:
            updated = await self._pull()
            le = await self.bridge.call("last_entry")
        except BridgeError as e:
            self.db.set("bridge_ok", False)
            log.warning("sync: %s", e)
            return 0
        if le.get("last_here_ms"):
            switch.touch(self.db, le["last_here_ms"] / 1000)
        self.db.set("bridge_ok", True)
        self.db.set("last_sync", self.clock())
        if updated:  # строки прежних эмбеддингов изменённых дней (таблица осталась, LOG-26 этап 5)
            self.db.x("DELETE FROM emb WHERE hash NOT IN (SELECT hash FROM chunks)")
        return updated

    async def _pull(self) -> int:
        since = self.db.get("sync_since_ms", 0)
        res = await self.bridge.call("changed", since_ms=max(0, since - OVERLAP_MS) if since else 0)
        busy = self.db.days_with_open_jobs()
        pending = set(self.db.get("sync_pending_days", []))
        files: list[tuple[str, int]] = []
        for f in res.get("files", []):
            # Битый элемент (не объект, нет path/modified_ms, не число) пропускается, а не роняет прогон:
            # иначе не дойдёт и отметка «Я здесь». В журнал — только тип ошибки и день, без содержимого.
            day = None
            try:
                day = diary.day_from_path(f["path"])
                if day:
                    files.append((day, int(f["modified_ms"])))
            except (KeyError, TypeError, ValueError, OverflowError) as e:
                log.warning("sync: changed item skipped (%s%s)", type(e).__name__, f", {day}" if day else "")
        known = self._modified({day for day, _ in files})
        newest = since
        updated = 0
        for day, ms in files:
            newest = max(newest, ms)
            if day in busy:
                pending.add(day)
                continue
            if known.get(day) == ms:
                continue
            await self._read_day(day)
            pending.discard(day)
            updated += 1
        for day in sorted(pending - busy):
            await self._read_day(day)
            pending.discard(day)
            updated += 1
        self.db.set("sync_pending_days", sorted(pending))
        self.db.set("sync_since_ms", newest)
        return updated

    def _modified(self, days: set[str]) -> dict[str, int]:
        """modified_ms локальной копии для дней из ответа `changed` — одним запросом, а не по запросу на файл.

        Снимок до чтения дней: если день удалили (`Deleter`) во время прогона, он уже совпадает с Диском.
        """
        if not days:
            return {}
        rows = self.db.q("SELECT day, modified_ms FROM days WHERE day IN (SELECT value FROM json_each(?))",
                         json.dumps(sorted(days)))
        return {r["day"]: r["modified_ms"] for r in rows}

    async def _read_day(self, day: str) -> None:
        async with self.lock:
            await self._read_day_locked(day)

    async def _read_day_locked(self, day: str) -> None:
        r = await self.bridge.call("read", path=diary.day_path(day))
        with self.db.tx():
            if not r.get("exists"):
                self.db.x("DELETE FROM days WHERE day=?", day)
                index_day(self.db, day, "")
                return
            self.db.x("INSERT INTO days(day, text, modified_ms) VALUES(?,?,?) "
                      "ON CONFLICT(day) DO UPDATE SET text=excluded.text, modified_ms=excluded.modified_ms",
                      day, r["text"], int(r.get("modified_ms") or 0))
            index_day(self.db, day, r["text"])

    def loop_spec(self) -> LoopSpec:
        """Цикл синхронизации (LOG-26: исполняет `loops.Dispatcher`): сразу после старта, затем раз в `INTERVAL`."""
        return LoopSpec("sync", self.run_once, INTERVAL, label="sync")

    async def run(self, stop: asyncio.Event) -> None:
        await run_loop(self.loop_spec(), stop)
