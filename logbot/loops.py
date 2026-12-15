"""Фоновые циклы ящиков (LOG-26 этап 1): одна спецификация цикла на модуль и один диспетчер на процесс.

Каждый модуль с фоновой работой (`sync`, `switch`, `delete`, `echo`, `reminders`, `proactive`, `portrait`,
`outbox`) отдаёт `loop_spec()`: шаг, первую задержку, интервал (число или функция, у outbox — `next_delay`) и, у outbox,
`Kick`. Это единственный источник сроков. Его исполняют два места:
- `Dispatcher` — в проде: одна задача-планировщик на все ящики. Созревший шаг запускается отдельной короткой задачей,
  поэтому длинный шаг (sync, `put_file`, модель) не сдвигает сроки соседей. Пока предыдущий запуск той же пары
  (ящик, цикл) не кончился, новый не стартует. Исключение шага пишется в журнал без id человека
  (`box owner|guest: <цикл>: TypeName`) и не трогает остальные циклы;
- `run_loop` — прежний однозадачный цикл `run(stop)` модулей (тесты и ручной запуск): первая задержка, шаг в
  try/except, ожидание `stop` (или `Kick` у outbox) не дольше интервала.

`Kick` — замена `asyncio.Event` у `Outbox.kick`: тот же интерфейс (`set/clear/is_set/wait`), а `set()` под
диспетчером ещё и делает цикл своего ящика созревшим немедленно, так что `wait_sent` и подталкивание после записи
работают без задержки, как раньше. `set()` во время идущего шага запускает следующий шаг сразу после него.

LOG-26 этап 8: `Dispatcher.snapshot()` — состояние циклов для веб-админки (запуски, ошибки, тип последней ошибки);
поведение диспетчера от этого не меняется. Для светофоров «Здоровья» (`health.loop`) там же: сбоев подряд, сколько
секунд идёт шаг, на сколько опоздал запуск и кончался ли хоть один шаг.

LOG-26 этап 10 (удаление человека): у цикла ящика гостя есть ключ `key` (uid), он не выводится ни в журнал, ни в
`snapshot()`. `Dispatcher.remove(key)` снимает все циклы одного ящика без рестарта: убирает их из расписания и
отменяет идущие шаги. Цикл стирателя (`erase`, метка `system`) регистрируется без ключа.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

log = logging.getLogger(__name__)

INTERVAL_FALLBACK = 60.0  # интервал, если функция интервала сама упала


class Kick:
    """Подталкивание цикла: `asyncio.Event` плюс уведомление диспетчера."""

    def __init__(self) -> None:
        self._event = asyncio.Event()
        self._on_set: Callable[[], None] | None = None

    def bind(self, on_set: Callable[[], None]) -> None:
        self._on_set = on_set

    def set(self) -> None:
        self._event.set()
        if self._on_set is not None:
            self._on_set()

    def clear(self) -> None:
        self._event.clear()

    def is_set(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> bool:
        return await self._event.wait()


class UidLocks:
    """LOG-38: замок на человека, один набор на процесс. Передача близким (`heirs.Executor`: выдача и отзыв доступа)
    и стирание (`erase.Eraser`) одного человека не идут одновременно: стирание ждёт выдачу и наоборот."""

    def __init__(self) -> None:
        self._locks: dict[int, asyncio.Lock] = {}

    def __call__(self, uid: int) -> asyncio.Lock:
        lock = self._locks.get(uid)
        if lock is None:
            lock = self._locks[uid] = asyncio.Lock()
        return lock


@dataclass
class LoopSpec:
    name: str  # имя цикла в журнале диспетчера: sync, outbox, …
    step: Callable[[], Awaitable[object]]
    interval: Callable[[], float] | float
    first_delay: float = 0.0
    kick: Kick | None = None
    label: str = ""  # прежняя метка ошибки `run(stop)` («switch tick», «lifemap step»); пусто — `name`

    def next_interval(self) -> float:
        return float(self.interval() if callable(self.interval) else self.interval)


async def run_loop(spec: LoopSpec, stop: asyncio.Event) -> None:
    """Однозадачный исполнитель спецификации — поведение прежних `run(stop)` модулей."""
    if spec.first_delay > 0:
        try:
            await asyncio.wait_for(stop.wait(), spec.first_delay)
        except TimeoutError:
            pass
    while not stop.is_set():
        try:
            await spec.step()
        except Exception as e:
            log.error("%s: %s", spec.label or spec.name, type(e).__name__)
        try:
            await asyncio.wait_for(spec.kick.wait() if spec.kick else stop.wait(), spec.next_interval())
        except TimeoutError:
            pass
        if spec.kick:
            spec.kick.clear()


@dataclass(eq=False)
class _Loop:
    label: str
    spec: LoopSpec
    due: float
    task: asyncio.Task | None = None
    kicked: bool = False
    runs: int = field(default=0)
    errors: int = 0  # этап 8: только для снимка в админке
    last_error: str = ""  # имя типа последнего исключения шага
    fails: int = 0  # сбоев подряд: удачный шаг обнуляет
    done: bool = False  # хоть один шаг кончился
    started: float = 0.0  # когда начался идущий шаг
    key: object = None  # этап 10: uid ящика гостя для `Dispatcher.remove`; в журнал и снимок не идёт


class Dispatcher:
    """Один планировщик фоновых циклов всех ящиков. Шаги идут короткими задачами, сроки — по `loop_spec`."""

    def __init__(self) -> None:
        self._loops: list[_Loop] = []
        self._wake = asyncio.Event()

    @staticmethod
    def _now() -> float:
        return time.monotonic()  # те же часы, что у цикла событий asyncio; регистрация возможна и до его запуска

    def add(self, label: str, spec: LoopSpec, now: float | None = None, key: object = None) -> None:
        """Зарегистрировать цикл ящика (`label` — owner | guest | keeper | system, без id). Первый шаг — через
        `first_delay`. `key` (этап 10) — по нему `remove` снимет циклы одного ящика."""
        lp = _Loop(label, spec, (self._now() if now is None else now) + spec.first_delay, key=key)
        if spec.kick is not None:
            spec.kick.bind(lambda: self._kicked(lp))
        self._loops.append(lp)
        self._wake.set()

    async def remove(self, key: object) -> int:
        """Снять все циклы с ключом `key` (этап 10: ящик стираемого гостя) и отменить их идущие шаги. Без ключа
        (`None`) ничего не снимается. → сколько циклов снято; повтор — 0."""
        if key is None:
            return 0
        gone = [lp for lp in self._loops if lp.key == key]
        if not gone:
            return 0
        self._loops = [lp for lp in self._loops if lp.key != key]
        running = [lp.task for lp in gone if lp.task is not None]
        for lp in gone:
            if lp.spec.kick is not None:
                lp.spec.kick.bind(lambda: None)
        for t in running:
            t.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        self._wake.set()
        return len(gone)

    def names(self) -> list[tuple[str, str]]:
        return [(lp.label, lp.spec.name) for lp in self._loops]

    def snapshot(self) -> list[dict]:
        """Состояние циклов для веб-админки (LOG-26 этап 8): метка (owner | guest), имя, запусков, идёт ли шаг,
        через сколько секунд следующий, сколько ошибок и тип последней; `fails` — ошибок подряд, `done` — кончался ли
        хоть один шаг, `busy` — сколько секунд идёт шаг, `late` — на сколько секунд опоздал запуск. Без id людей."""
        now = self._now()
        return [{"label": lp.label, "name": lp.spec.name, "runs": lp.runs, "running": lp.task is not None,
                 "due_in": max(0, round(lp.due - now)), "errors": lp.errors, "last_error": lp.last_error,
                 "fails": lp.fails, "done": lp.done,
                 "busy": max(0, round(now - lp.started)) if lp.task is not None else 0,
                 "late": max(0, round(now - lp.due)) if lp.task is None else 0}
                for lp in self._loops]

    def _kicked(self, lp: _Loop) -> None:
        if lp.task is not None:
            lp.kicked = True  # шаг идёт: следующий — сразу после него
        else:
            lp.due = min(lp.due, self._now())
        self._wake.set()

    def _start(self, lp: _Loop) -> None:
        if lp.spec.kick is not None:
            lp.spec.kick.clear()
        lp.runs += 1
        lp.started = self._now()
        lp.task = asyncio.create_task(self._step(lp), name=f"{lp.label}:{lp.spec.name}")

    async def _step(self, lp: _Loop) -> None:
        try:
            await lp.spec.step()
            lp.fails = 0
        except Exception as e:
            lp.errors += 1
            lp.fails += 1
            lp.last_error = type(e).__name__
            log.error("box %s: %s: %s", lp.label, lp.spec.name, type(e).__name__)
        finally:
            try:
                interval = lp.spec.next_interval()
            except Exception as e:
                log.error("box %s: %s interval: %s", lp.label, lp.spec.name, type(e).__name__)
                interval = INTERVAL_FALLBACK
            now = self._now()
            lp.due = now if lp.kicked else now + interval
            lp.kicked = False
            lp.done = True
            lp.task = None
            self._wake.set()

    async def run(self, stop: asyncio.Event) -> None:
        async def relay() -> None:
            await stop.wait()
            self._wake.set()

        relay_task = asyncio.create_task(relay())
        try:
            while not stop.is_set():
                self._wake.clear()
                now = self._now()
                for lp in self._loops:
                    if lp.task is None and lp.due <= now:
                        self._start(lp)
                idle = [lp.due for lp in self._loops if lp.task is None]
                timeout = max(0.0, min(idle) - now) if idle else None
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout)
                except TimeoutError:
                    pass
        finally:
            relay_task.cancel()
            running = [lp.task for lp in self._loops if lp.task is not None]
            for t in running:
                t.cancel()
            await asyncio.gather(relay_task, *running, return_exceptions=True)
