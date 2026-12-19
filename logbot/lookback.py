"""Взгляд со стороны (LOG-58): в фоне перечитать несколько записей сразу — последние дни, неделю, месяц, несколько месяцев,
год — и заметить то, чего изнутри одной ситуации не видно.

Масштабы: `days` (последние 7 дней, только выводы), `week` (прошедшая неделя, из записей), `month` (из сводок недель),
`quarter` (три последних прошедших месяца) и `year` (двенадцать) — из сводок месяцев. Крупное собирается из сводок меньшего, а
не из записей. Запуск — только когда появилось новое: сводка помнит id прочитанных записей (`digests.src`), пересобирается, когда
их состав изменился. Импорт старого дневника входит на общих правах: его недели собираются понемногу (`CALLS_PER_TICK`).

Всё делает лёгкая модель (`memory/LOOKBACK_PROMPT.md`, ответ JSON), поэтому взгляд со стороны почти ничего не стоит; сам
текст человеку пишет сильная модель и видит записи-опоры целиком (`proactive`, повод `insight`).

Сервер проверяет каждый вывод (`verify`): вид из `KINDS`, опоры — только из прочитанных записей, за разные дни (повтор — не
меньше трёх), не повтор уже известного и не то, что человек поправил (`status='wrong'`), без кризисных слов. Выводы о давних
неделях и месяцах не сохраняются (`FRESH_DAYS`): сводка нужна крупным масштабам, а новостью они уже не будут.

Где живут выводы: сильные (`_strong`) — повод написать первой, внутри общих лимитов и не чаще раза в неделю; от `STRONG_TALK`
— блок «Что ты помнишь» в обычном разговоре (`best`). Близким и в портрет не идут, в журнале — только масштаб и числа.
Производное от записей: удаление любой прочитанной записи стирает сводку и вывод (`forget`), «Забыть всё» — все, и заново они
собираются только из записей, появившихся после (`state.lookback.floor`).

Состояние `state.lookback` — без текстов: `{"floor": id, "days_at": время, "days_id": id, "tries": {единица: n}}`.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable

from . import behavior, echo, helps, memory, value
from .loops import LoopSpec

_B = behavior.data("memory.json")
PROMPT = behavior.text("memory/LOOKBACK_PROMPT.md")
SCALES = _B["LOOKBACK_SCALES"]
SPANS = _B["SPANS"]

log = logging.getLogger(__name__)

STATE_KEY = "lookback"
KINDS = ("repeat", "change", "gives", "takes", "helped", "gap", "forgotten")
MIN_CASES = 3  # о закономерности говорим от стольких разных дней
MIN_DAYS = {"repeat": MIN_CASES, "gives": MIN_CASES, "takes": MIN_CASES, "helped": MIN_CASES}  # разных дней в опорах; прочим видам хватает двух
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
LINE_CHARS, LINES_MAX, INSIGHTS_MAX = 220, 10, 2
TEXT_CHARS = 260
DAYS_SPAN = 21  # за неделю три случая почти не набираются (SPEC п. 83)
DAYS_EVERY = 86400  # «последние дни» — не чаще: о закономерности говорим сразу, как нашлась (SPEC п. 83)
DAYS_MIN_ENTRIES = 3
WEEK_MIN_DAYS = 2
MONTH_MIN_WEEKS = 2
MONTHS = {"quarter": (3, 2), "year": (12, 6)}  # сколько месяцев в окне и скольких сводок достаточно
FRESH_DAYS = {"days": 7, "week": 21, "month": 62, "quarter": 400, "year": 800}  # вывод старше по концу периода не новость
LIVE_DAYS = {"days": 30, "week": 45, "month": 100, "quarter": 200, "year": 400}
STRONG, STRONG_TALK = 3, 2
WIDE_KINDS = ("repeat", "gives", "takes", "helped", "gap")
WIDE_DAYS = 3  # вывод этих видов, подтверждённый записями за столько разных дней, силён и при оценке модели 2
CONTEXT_MAX = 4
KNOWN_MAX = 20

SCHEMA = {
    "type": "object",
    "properties": {
        "lines": {"type": "array", "items": {
            "type": "object",
            "properties": {"text": {"type": "string"}, "ids": {"type": "array", "items": {"type": "integer"}}},
            "required": ["text", "ids"], "additionalProperties": False}},
        "insights": {"type": "array", "items": {
            "type": "object",
            "properties": {"kind": {"type": "string", "enum": list(KINDS)}, "text": {"type": "string"},
                           "ids": {"type": "array", "items": {"type": "integer"}},
                           "strength": {"type": "integer", "enum": [1, 2, 3]}},
            "required": ["kind", "text", "ids", "strength"], "additionalProperties": False}},
    },
    "required": ["lines", "insights"],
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
    return {"floor": int(num("floor")), "days_at": num("days_at"), "days_id": int(num("days_id")),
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
    """Что перечитать сейчас: последние дни, потом недели от свежих к старым, месяцы, окна месяцев. Нечего — None."""
    today = datetime.fromtimestamp(now, tz).date()
    floor = st["floor"]
    top = db.one("SELECT max(id) AS id FROM entries WHERE source='tg'")["id"] or 0
    if now - st["days_at"] >= DAYS_EVERY and top > st["days_id"]:
        start = today - timedelta(days=DAYS_SPAN - 1)
        rows = _entries(db, start, today, floor)
        if len(rows) >= DAYS_MIN_ENTRIES and len({r["day"] for r in rows}) >= 2:
            return _entry_unit("days", start, today, rows)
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

def _days(db, ids: list[int]) -> set[str]:
    if not ids:
        return set()
    marks_ = ",".join("?" * len(ids))
    return {r["day"] for r in db.q(f"SELECT DISTINCT day FROM entries WHERE id IN ({marks_})", *ids)}


def verify(db, item, src: set[int]) -> dict | None:
    """Вывод модели → проверенный или None: вид, текст, опоры из прочитанного за разные дни, не известное и не
    отвергнутое, без кризисных слов."""
    if not isinstance(item, dict) or item.get("kind") not in KINDS:
        return None
    text = memory._clip(item.get("text"), TEXT_CHARS)
    ids = sorted({i for i in _ids(item.get("ids")) if i in src})
    strength = item.get("strength")
    if not text or strength not in (1, 2, 3) or len(_days(db, ids)) < MIN_DAYS.get(item["kind"], 2):
        return None
    if memory.crisis_hint(text) or any(helps.same(text, r["text"]) for r in db.q("SELECT text FROM insights")):
        return None
    return {"kind": item["kind"], "text": text, "ids": ids, "strength": strength}


def _lines(raw, src: set[int]) -> list[dict]:
    out = []
    for ln in raw if isinstance(raw, list) else []:
        text = memory._clip(ln.get("text"), LINE_CHARS) if isinstance(ln, dict) else ""
        ids = [i for i in _ids(ln.get("ids")) if i in src] if text else []
        if text and ids:
            out.append({"text": text, "ids": ids})
    return out[:LINES_MAX]


# --- память: что видит разговор и планировщик ------------------------------------------------------------------------

def _live(db, now: float) -> list:
    return [r for r in db.q("SELECT * FROM insights WHERE status='live' ORDER BY strength DESC, created DESC")
            if now - r["created"] < LIVE_DAYS.get(r["scale"], 30) * 86400]


def best(db, now: float, first: bool = False) -> list:
    """Выводы для обычного разговора; `first` — для сообщения первым: не о людях с больной темой."""
    sore = memory.sore_people(db) if first else set()
    return [r for r in _live(db, now) if r["strength"] >= STRONG_TALK and not memory.mentions(r["text"], sore)][:CONTEXT_MAX]


def candidate(db, now: float):
    """Сильный вывод, о котором человеку ещё не говорили, не о людях с больной темой. Нет — None."""
    sore = memory.sore_people(db)
    told_ = [value.stems(r["text"]) for r in db.q("SELECT text FROM insights WHERE sent > ?", now - SAME_EVERY)]
    return next((r for r in _live(db, now) if r["sent"] is None and _strong(db, r) and not memory.mentions(r["text"], sore)
                 and not any(len(value.stems(r["text"]) & t) >= SAME_WORDS for t in told_)), None)


def _strong(db, r) -> bool:
    """Сильный по оценке модели или видный за много разных дней: одной оценке модели верить нельзя — она осторожничает."""
    if len(_days(db, _ids(r["refs"]))) < MIN_CASES:
        return False  # о закономерности — от трёх разных дней
    return r["strength"] >= STRONG or (r["strength"] >= STRONG_TALK and r["kind"] in WIDE_KINDS
                                       and len(_days(db, _ids(r["refs"]))) >= WIDE_DAYS)


OTHER_MAX = 4  # записей о том же вне опор — автору на сверку
RELATED_WORDS = 2  # столько общих значимых слов у записи и вывода (или его опор), чтобы сказать о нём в ответе
SAME_EVERY, SAME_WORDS = 14 * 86400, 3  # о том же самом другими словами — не раньше
TELL_EVERY = 12 * 3600  # две закономерности в один день не говорим


def related(db, now: float, words: str, tired: bool = False):
    """Закономерность к месту в ответе на запись `words`: видна за три разных дня и больше, о ней ещё не говорили, она о том же (или человек
    устал, а вывод — о том, что даёт ему силы). Нет — None."""
    if db.one("SELECT 1 FROM insights WHERE sent > ?", now - TELL_EVERY) is not None:
        return None
    mine, sore = value.stems(words), memory.sore_people(db)
    for r in _live(db, now):
        ids = _ids(r["refs"])
        if r["sent"] is not None or r["strength"] < STRONG_TALK or r["kind"] not in WIDE_KINDS or len(_days(db, ids)) < MIN_CASES \
                or memory.mentions(r["text"], sore) or value.grave(r["text"]) or value.raw(r["text"]):
            continue
        if len(mine & value.stems(r["text"])) >= RELATED_WORDS or tired and r["kind"] in ("gives", "helped"):
            return r
    return None


def hint(db, r) -> str:
    """Подсказка автору ответа: вывод, сколько раз это было (посчитано по записям) и сами записи-опоры."""
    ids = _ids(r["refs"])
    rows = db.q(f"SELECT day, text FROM entries WHERE id IN ({','.join('?' * len(ids))}) ORDER BY day", *ids)
    about = value.stems(r["text"])
    other = [x for x in db.q("SELECT id, day, text FROM entries WHERE day BETWEEN ? AND ? AND source IN ('tg','wp') ORDER BY day", rows[0]["day"], rows[-1]["day"])
             if x["id"] not in ids and len(about & value.stems(x["text"])) >= RELATED_WORDS][:OTHER_MAX] if rows else []
    return (_B["HINT_PATTERN"].replace("{text}", r["text"]).replace("{n}", str(len({x["day"] for x in rows})))
            .replace("{rows}", "\n".join(
                [f"  {x['day']}: {memory._clip(x['text'], LINE_CHARS)}" for x in rows]
                + [_B["HINT_PATTERN.other"].format(day=x["day"], text=memory._clip(x["text"], LINE_CHARS)) for x in other])))


def told(db, r, ids: list[int], now: float) -> None:
    """В ушедшем ответе есть этот вывод — второй раз о нём не говорим."""
    got = db.one(f"SELECT text FROM bot_msgs WHERE message_id IN ({','.join('?' * len(ids))}) LIMIT 1", *ids) if ids else None
    if got is not None and len(value.stems(got["text"]) & value.stems(r["text"])) >= RELATED_WORDS + 1:
        mark_sent(db, r["id"], now)


def mark_sent(db, iid: int, now: float) -> None:
    db.x("UPDATE insights SET sent=? WHERE id=?", now, iid)


def wrong(db, iid) -> bool:
    """Человек поправил вывод: больше не используется и заново не выводится."""
    if not isinstance(iid, int) or isinstance(iid, bool):
        return False
    return bool(db.x("UPDATE insights SET status='wrong' WHERE id=? AND status='live'", iid))


def forget(db, entry_ids) -> None:
    """Удалены записи: сводки и выводы, которые их читали, стираются. Без своей транзакции."""
    gone = {int(i) for i in entry_ids}
    for table in ("digests", "insights"):
        for r in db.q(f"SELECT id, src FROM {table}"):
            if gone & set(_ids(r["src"])):
                db.x(f"DELETE FROM {table} WHERE id=?", r["id"])


def forget_all(db) -> None:
    """«Забыть всё»: сводок и выводов нет, заново — только из записей, появившихся после. Без своей транзакции."""
    db.x("DELETE FROM digests")
    db.x("DELETE FROM insights")
    top = db.one("SELECT max(id) AS id FROM entries")["id"] or 0
    db.set(STATE_KEY, {"floor": top, "days_id": top})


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
        if unit.scale == "days":
            return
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
        if unit.scale == "days":  # отметка до вызова: сбой не повторяется каждый час
            top = self.db.one("SELECT max(id) AS id FROM entries WHERE source='tg'")["id"] or 0
            self._update(days_at=now, days_id=top)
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
        found = 0
        with self.db.tx():
            if memory.generation(self.db) != gen:
                return False  # записи удалили или память забыли, пока модель читала
            if unit.scale != "days":
                if unit.scale in MONTHS:
                    self.db.x("DELETE FROM digests WHERE scale=?", unit.scale)  # окно сдвинулось: прежнее не нужно
                self.db.x("INSERT OR REPLACE INTO digests(scale, start, end, lines, src, created) VALUES(?,?,?,?,?,?)",
                          unit.scale, unit.start.isoformat(), unit.end.isoformat(),
                          json.dumps(_lines(data.get("lines"), src), ensure_ascii=False), json.dumps(unit.src), now)
            today = datetime.fromtimestamp(now, self.cfg.tz).date()
            if (today - unit.end).days <= FRESH_DAYS[unit.scale]:
                items = data.get("insights") if isinstance(data.get("insights"), list) else []
                for item in items[:INSIGHTS_MAX]:
                    ok = verify(self.db, item, src)
                    if ok is None:
                        continue
                    self.db.ins("INSERT INTO insights(scale, kind, text, refs, src, strength, created) "
                                "VALUES(?,?,?,?,?,?,?)", unit.scale, ok["kind"], ok["text"], json.dumps(ok["ids"]),
                                json.dumps(unit.src), ok["strength"], now)
                    found += 1
        self._tried(unit, None)
        log.info("lookback: %s: %d insights", unit.scale, found)
        return True

    def _body(self, unit: Unit) -> str:
        parts = [_B["lookback.head"].format(scale=SCALES[unit.scale], start=unit.start.isoformat(),
                                            end=unit.end.isoformat())]
        for status, key in (("live", "lookback.known"), ("wrong", "lookback.rejected")):
            rows = self.db.q("SELECT text FROM insights WHERE status=? ORDER BY created DESC LIMIT ?", status, KNOWN_MAX)
            if rows:
                parts.append(self.advisor.persona.fill(_B[key]) + "\n".join(f"- {r['text']}" for r in rows))
        return "\n\n".join(parts) + "\n\n" + unit.material

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("lookback", self.tick, CHECK_EVERY, first_delay=FIRST_DELAY, label="lookback tick")
