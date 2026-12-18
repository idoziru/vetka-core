"""Файл портрета для наследников (LOG-17, советчик, этап 3; решения владельца п. 14, ответ 1; SPEC §6).

Портрет — наблюдения бота (`portrait` в `log.db`, пишет `memory.triage`). Наследники получают его отдельным файлом
в корне папки «Vetka» на Диске человека: `PATH` (LOG-40: у всех, не только у владельца). В файле только сами
наблюдения с датой и ссылкой на запись-источник — без стоп-листа, разбора лёгкого слоя и весов ходов. Строки с больными темами тоже идут:
это часть портрета, а не сообщение первым.

Пересборка: любое изменение портрета ставит `state.portrait_file.dirty` (`memory.mark_portrait_dirty`): новое или
уточнённое наблюдение, «Неверно», «Забыть», удаление записи, «Забыть всё». `PortraitFile.step` раз в час: есть
`dirty` и с прошлой записи прошло 24 ч (или файла ещё не было) → задача очереди `put_text` (перезапись файла на
Диске, `outbox._run`), `dirty = false`, `put_at = now`. Пустой портрет → файл с заголовком и «Наблюдений нет»: файл
не удаляется.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable

from . import diary, memory, texts
from .loops import LoopSpec, run_loop

log = logging.getLogger(__name__)

PATH = "Портрет — наблюдения бота, не слова автора.md"
REBUILD_EVERY = 86400  # не чаще раза в сутки
STEP_EVERY = 3600
FIRST_DELAY = 600


def render(db) -> str:
    """Markdown файла: заголовок, пояснение, группы по категориям (`memory.PORTRAIT_CATEGORIES`), строки
    «- текст — [YYYY-MM-DD ЧЧ:ММ](YYYY/YYYY-MM-DD.md)» — от старых к новым."""
    rows = db.q("SELECT category, text, day, time FROM portrait ORDER BY day, time, id")
    out = [texts.PORTRAIT_FILE_HEAD, "", texts.PORTRAIT_FILE_NOTE, ""]
    if not rows:
        return "\n".join(out + [texts.PORTRAIT_FILE_EMPTY, ""])
    for cat in (c for c in memory.PORTRAIT_CATEGORIES if c != memory.STYLE):  # как с ним говорить — для vetka, а не о нём
        lines = [f"- {' '.join(r['text'].split())} — [{r['day']} {r['time']}]({diary.day_path(r['day'])})"
                 for r in rows if r["category"] == cat]
        if lines:
            out += [f"## {texts.PORTRAIT_LABELS[cat]}", "", *lines, ""]
    return "\n".join(out)


class PortraitFile:
    def __init__(self, db, outbox, clock: Callable[[], float] = time.time):
        self.db = db
        self.outbox = outbox
        self.clock = clock

    def step(self) -> bool:
        """→ True, если пересборка поставлена в очередь."""
        st = self.db.get(memory.PORTRAIT_FILE_KEY)
        st = st if isinstance(st, dict) else {}
        if st.get("dirty") is not True:
            return False
        now = self.clock()
        put_at = st.get("put_at")
        if isinstance(put_at, (int, float)) and 0 <= now - put_at < REBUILD_EVERY:
            return False
        with self.db.tx():  # текст и снятие флага — одним снимком: изменение после него снова поставит dirty
            self.outbox.enqueue("put_text", {"path": PATH, "text": render(self.db)})
            self.db.set(memory.PORTRAIT_FILE_KEY, {"dirty": False, "put_at": now})
        return True

    async def _loop_step(self) -> None:
        self.step()

    def loop_spec(self) -> LoopSpec:
        """Файл портрета (LOG-26: исполняет `loops.Dispatcher`): через `FIRST_DELAY`, затем раз в `STEP_EVERY`."""
        return LoopSpec("portrait", self._loop_step, STEP_EVERY, first_delay=FIRST_DELAY, label="portrait step")

    async def run(self, stop: asyncio.Event) -> None:
        await run_loop(self.loop_spec(), stop)
