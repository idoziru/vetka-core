"""Сводки недель и месяцев (LOG-58): в фоне перечитать несколько записей сразу и сложить из них короткие строки со ссылками.

Масштабы: `week` (прошедшая неделя, из записей), `month` (из сводок недель), `quarter` (три последних прошедших месяца) и `year`
(двенадцать) — из сводок месяцев. Крупное собирается из сводок меньшего, а не из записей. Запуск — только когда появилось новое:
сводка помнит id прочитанных записей (`digests.src`), пересобирается, когда их состав изменился. Импорт старого дневника входит на
общих правах: его недели собираются понемногу (`CALLS_PER_TICK`). Читает сводки пока только этот модуль; закономерности ищет не
модель, а счёт (`facts.py`, LOG-85).

Производное от записей: удаление любой прочитанной записи стирает сводку (`forget`), «Забыть всё» — все, и заново они собираются
только из записей, появившихся после (`state.lookback.floor`).

Состояние `state.lookback` — без текстов: `{"floor": id, "tries": {единица: n}}`.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable

from . import behavior, echo, memory
from .loops import LoopSpec

_B = behavior.data("memory.json")
PROMPT = behavior.text("memory/LOOKBACK_PROMPT.md")
SCALES = _B["LOOKBACK_SCALES"]

log = logging.getLogger(__name__)

STATE_KEY = "lookback"
SOURCES = ("tg", "wp", "import")
CHECK_EVERY = 3600
FIRST_DELAY = 300
CALLS_PER_TICK = 4
TRIES = 2  # неразборчивый ответ: та же единица — не больше стольких раз
CALL_TRIES = 24  # вызов не удался (сеть, лимит): попытка раз в час, через сутки единица уступает место следующим
TRIES_KEEP = 1500
MATERIAL_CHARS = 24_000
MAX_OUTPUT = 4000
TIMEOUT = 90
LINE_CHARS, LINES_MAX = 220, 10
WEEK_MIN_DAYS = 2
MONTH_MIN_WEEKS = 2
MONTHS = {"quarter": (3, 2), "year": (12, 6)}  # сколько месяцев в окне и скольких сводок достаточно

SCHEMA = {
    "type": "object",
    "properties": {
        "lines": {"type": "array", "items": {
            "type": "object",
            "properties": {"text": {"type": "string"}, "ids": {"type": "array", "items": {"type": "integer"}}},
            "required": ["text", "ids"], "additionalProperties": False}},
    },
    "required": ["lines"],
    "additionalProperties": False,
}
FORMAT = {"type": "json_schema", "schema": SCHEMA}


@dataclass
class Unit:
    """Что перечитать: масштаб, границы, материал для модели и id всех записей, из которых он собран."""
    scale: str
    start: date
    end: date
    material: str
    src: list[int]


def _ids(raw) -> list[int]:
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    return [i for i in value if isinstance(i, int) and not isinstance(i, bool)] if isinstance(value, list) else []


def load(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}

    def num(key):
        v = raw.get(key)
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0

    tries = raw.get("tries")
    return {"floor": int(num("floor")),
            "tries": {k: v for k, v in tries.items() if isinstance(v, int)} if isinstance(tries, dict) else {}}


# --- что перечитать ------------------------------------------------------------------------------------------

def _entries(db, start: date, end: date, floor: int) -> list:
    marks_ = ",".join("?" * len(SOURCES))
    return db.q(f"SELECT id, day, time, text FROM entries WHERE day BETWEEN ? AND ? AND id > ? "
                f"AND source IN ({marks_}) AND trim(text) != '' ORDER BY day, time, id",
                start.isoformat(), end.isoformat(), floor, *SOURCES)


def _entry_unit(scale: str, start: date, end: date, rows: list) -> Unit:
    from .advisor import fit_texts

    bodies = fit_texts([r["text"].strip() for r in rows], MATERIAL_CHARS)
    return Unit(scale, start, end, "\n\n".join(_B["entry"].format(id=r["id"], day=r["day"], time=r["time"], text=t)
                                               for r, t in zip(rows, bodies)), [r["id"] for r in rows])


def _digest_unit(scale: str, start: date, end: date, digests: list) -> Unit:
    """Материал из сводок меньшего масштаба: строки с опорами, чтобы вывод ссылался на записи, а не на сводку."""
    parts, src = [], set()
    for d in digests:
        src.update(_ids(d["src"]))
        lines = json.loads(d["lines"])
        parts.append(f"{d['start']} — {d['end']}\n" + "\n".join(
            f"- {ln['text']} " + " ".join(f"[{i}]" for i in ln["ids"]) for ln in lines))
    return Unit(scale, start, end, "\n\n".join(parts)[:MATERIAL_CHARS], sorted(src))


def _month_start(d: date, back: int = 0) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 - back, 12)
    return date(y, m + 1, 1)


def _wanted(db, st: dict, scale: str, start: date, src: list[int]) -> bool:
    """Сводки нет или записи под ней сменились, и прошлые попытки не исчерпаны."""
    key = f"{scale}:{start}:{len(src)}"
    if st["tries"].get(key, 0) >= TRIES or st["tries"].get(key + "!", 0) >= CALL_TRIES:
        return False
    row = db.one("SELECT src FROM digests WHERE scale=? AND start=?", scale, start.isoformat())
    return row is None or _ids(row["src"]) != src


def next_unit(db, now: float, tz, st: dict) -> Unit | None:
    """Что перечитать сейчас: недели от свежих к старым, месяцы, окна месяцев. Нечего — None."""
    today = datetime.fromtimestamp(now, tz).date()
    floor = st["floor"]
    this_week = today - timedelta(days=today.weekday())
    weeks: dict[date, list] = {}
    marks_ = ",".join("?" * len(SOURCES))
    for r in db.q(f"SELECT id, day FROM entries WHERE id > ? AND source IN ({marks_}) AND trim(text) != '' "
                  "ORDER BY day, time, id", floor, *SOURCES):
        try:
            d = date.fromisoformat(r["day"])
        except ValueError:
            continue
        weeks.setdefault(d - timedelta(days=d.weekday()), []).append(r)
    for start in sorted((w for w in weeks if w < this_week), reverse=True):
        rows = weeks[start]
        if len({r["day"] for r in rows}) >= WEEK_MIN_DAYS and _wanted(db, st, "week", start, [r["id"] for r in rows]):
            end = start + timedelta(days=6)
            return _entry_unit("week", start, end, _entries(db, start, end, floor))
    months: dict[date, list] = {}
    for d in db.q("SELECT * FROM digests WHERE scale='week' ORDER BY start"):
        months.setdefault(_month_start(date.fromisoformat(d["start"])), []).append(d)
    this_month = _month_start(today)
    for start in sorted((m for m, ds in months.items() if m < this_month and len(ds) >= MONTH_MIN_WEEKS), reverse=True):
        unit = _digest_unit("month", start, _month_start(start, -1) - timedelta(days=1), months[start])
        if _wanted(db, st, "month", start, unit.src):
            return unit
    for scale, (span, need) in MONTHS.items():
        start = _month_start(today, span)
        rows = db.q("SELECT * FROM digests WHERE scale='month' AND start >= ? ORDER BY start", start.isoformat())
        unit = _digest_unit(scale, start, this_month - timedelta(days=1), rows) if len(rows) >= need else None
        if unit is not None and _wanted(db, st, scale, start, unit.src):
            return unit
    return None


# --- проверка ответа модели ---------------------------------------------------------------------------------------

def _lines(raw, src: set[int]) -> list[dict]:
    out = []
    for ln in raw if isinstance(raw, list) else []:
        text = memory._clip(ln.get("text"), LINE_CHARS) if isinstance(ln, dict) else ""
        ids = [i for i in _ids(ln.get("ids")) if i in src] if text else []
        if text and ids:
            out.append({"text": text, "ids": ids})
    return out[:LINES_MAX]


# --- удаление ---------------------------------------------------------------------------------------------------------------

def forget(db, entry_ids) -> None:
    """Удалены записи: сводки, которые их читали, стираются. Без своей транзакции."""
    gone = {int(i) for i in entry_ids}
    for r in db.q("SELECT id, src FROM digests"):
        if gone & set(_ids(r["src"])):
            db.x("DELETE FROM digests WHERE id=?", r["id"])


def forget_all(db) -> None:
    """«Забыть всё»: сводок нет, заново — только из записей, появившихся после. Без своей транзакции."""
    db.x("DELETE FROM digests")
    top = db.one("SELECT max(id) AS id FROM entries")["id"] or 0
    db.set(STATE_KEY, {"floor": top})


# --- шаг ---------------------------------------------------------------------------------------------------------------

class Lookback:
    def __init__(self, cfg, db, advisor, budget, clock: Callable[[], float] = time.time):
        self.cfg = cfg
        self.db = db
        self.advisor = advisor
        self.budget = budget
        self.clock = clock

    def _update(self, **fields) -> None:
        self.db.set(STATE_KEY, {**load(self.db.get(STATE_KEY)), **fields})

    async def tick(self) -> int:
        """Одна проверка. → сколько единиц перечитано."""
        if getattr(self.budget, "blocked", lambda: False)() or \
                self.budget.spent() > self.budget.cap * echo.BUDGET_SHARE:
            return 0
        done = 0
        while done < CALLS_PER_TICK:
            if echo.load(self.db.get(echo.STATE_KEY))["ids"]:
                break  # человек пишет: сначала отклик
            unit = next_unit(self.db, self.clock(), self.cfg.tz, load(self.db.get(STATE_KEY)))
            if unit is None:
                break
            if await self.read(unit) is None:
                break  # провайдер не отвечает: следующие единицы подождут часа
            done += 1
        return done

    def _tried(self, unit: Unit, mark: str | None) -> None:
        """Счёт неудач единицы: «» — неразборчивый ответ, «!» — вызов не удался, None — прочитана, счёт снят."""
        key = f"{unit.scale}:{unit.start}:{len(unit.src)}"
        tries = load(self.db.get(STATE_KEY))["tries"]
        if mark is None:
            tries = {k: v for k, v in tries.items() if k not in (key, key + "!")}
        else:
            tries[key + mark] = tries.get(key + mark, 0) + 1
        self._update(tries=dict(list(tries.items())[-TRIES_KEEP:]))

    async def read(self, unit: Unit) -> bool | None:
        """Перечитать единицу: сводка и выводы одной транзакцией. Неразборчивый ответ — False, вызов не удался — None;
        текст ошибки не журналируется."""
        now = self.clock()
        gen = memory.generation(self.db)
        m = self.advisor.models
        try:
            out = await self.advisor.call(m.light, PROMPT, self._body(unit), MAX_OUTPUT, m.light_effort, TIMEOUT,
                                          output_format=FORMAT, task=f"lookback:{unit.scale}")
        except Exception as e:
            log.warning("lookback: %s: %s", unit.scale, type(e).__name__)
            self._tried(unit, "!")
            return None
        try:
            data = json.loads(out)
            if not isinstance(data, dict):
                raise ValueError("not an object")
        except ValueError as e:
            log.warning("lookback: %s: %s", unit.scale, type(e).__name__)
            self._tried(unit, "")
            return False
        src = set(unit.src)
        with self.db.tx():
            if memory.generation(self.db) != gen:
                return False  # записи удалили или память забыли, пока модель читала
            if unit.scale in MONTHS:
                self.db.x("DELETE FROM digests WHERE scale=?", unit.scale)  # окно сдвинулось: прежнее не нужно
            self.db.x("INSERT OR REPLACE INTO digests(scale, start, end, lines, src, created) VALUES(?,?,?,?,?,?)",
                      unit.scale, unit.start.isoformat(), unit.end.isoformat(),
                      json.dumps(_lines(data.get("lines"), src), ensure_ascii=False), json.dumps(unit.src), now)
        self._tried(unit, None)
        log.info("lookback: %s", unit.scale)
        return True

    def _body(self, unit: Unit) -> str:
        return _B["lookback.head"].format(scale=SCALES[unit.scale], start=unit.start.isoformat(),
                                          end=unit.end.isoformat()) + "\n\n" + unit.material

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("lookback", self.tick, CHECK_EVERY, first_delay=FIRST_DELAY, label="lookback tick")
