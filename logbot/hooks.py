"""Копилка поводов: о чём человека можно спросить, когда черновики по свежим записям не прошли (LOG-93, SPEC п. 93).

Лёгкая модель выписывает из каждой записи до `PER_ENTRY` поводов (`read`): вид, тема, о чём, дословный кусок, срок и готовый вопрос. Сервер
сверяет кусок с записью. Отбор — без модели (`alive`): вчерашнее, слова о сне, еде и отдыхе, неделя, то, что повторяется месяцами, год назад.
Что можно именно сейчас (трудные дни, больные темы, просьбы не писать), решает `proactive`.

Запасную фразу по поводу пишет лёгкая модель (`write`), проверяет сильная (`value.choose`). Готовые вопросы сильная модель проверяет заранее,
пачкой (`approve`): они уходят и при сбое модели, и когда месячный потолок `CAP_USD` исчерпан.

Приватность. Поводы лежат только в `log.db` человека: не на Диске, не в мини-приложении, не в журнале и не в админке. Запись удалили — её
поводы удаляет триггер SQLite, какой бы образ ни работал; исправили — поводы стираются, и запись читается заново. «Забыть всё» стирает
копилку, а прежние записи второй раз не разбираются (`forget_all`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import weakref
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from . import behavior, grounds, memory, value
from .loops import LoopSpec
from .openai_api import ModelRefused, ModelSchemaFailed, ModelTruncated

READ_PROMPT = behavior.text("memory/HOOKS_PROMPT.md")
WRITE_PROMPT = behavior.text("memory/HOOK_WRITE_PROMPT.md")
_B = behavior.data("hooks.json")
_ABOUT = {k: re.compile(rf"\b(?:{v})\b", re.I) for k, v in _B["about"].items()}  # о том же другими словами: «не могла уснуть» → «как прошла ночь»
_WHEN = re.compile(rf"\b(?:{_B['when']})\b", re.I)

BODY = ("sleep", "food", "rest")
KINDS = ("fresh", "plan", *BODY, "started", "helps", "joy", "person")
REPEATED = ("joy", "helps", "person")  # что может жить месяцами
SPANS = ("day", "body", "week", "month", "year")  # откуда повод; раньше — важнее
PER_ENTRY = 2
DAY_LIFE, BODY_LIFE, WEEK_LIFE = 3, 3, 14  # дней живёт вчерашнее, слово о сне, еде и отдыхе, начатое и радовавшее
HABIT_DAYS, HABIT_LIFE = 3, 90  # привычка — в стольких разных днях; жива, пока о ней писали не раньше стольких дней назад
HELPS_LIFE = 365  # в трудные дни — и то, что помогало раньше
COOLDOWN = {"body": 3, "week": 14, "month": 30}  # дней об этой же теме снова не пишем; остальное — один раз
HELPS_REST, NEWS_REST = 7, 3  # в трудные дни опору напоминаем чаще; написал о теме снова — ещё раньше
TRIED_REST = 3  # по поводу не вышло годной фразы: столько дней берём другие
READ_DAYS = 400  # старше записи не разбираем: года с запасом хватает на «год назад»
BATCH, BATCH_CHARS, ENTRY_CHARS = 25, 12_000, 3000
KNOWN_TOPICS = 60
MAX_OUTPUT, TIMEOUT = 8000, 60
TEXT_MAX, TOPIC_MAX, QUOTE_MAX, READY_MAX = 160, 40, 120, 330
CAP_USD, STEP_USD = 1.00, 0.06  # потолок месяца на запасные фразы (решение владельца 25.12) и оценка одного вызова проверки
SPEND_TASKS = ("hook:write", "judge:hook")
APPROVE_BATCH, APPROVE_EVERY, READY_LOW = 5, 5 * 86400, 2  # заранее проверяем столько, не чаще и только когда готовых осталось меньше
LOOK_EVERY = 86400  # проверять нечего или готовых хватает — смотрим не чаще раза в день: отбор читает весь дневник
SHOWN_CHARS = 1500  # сколько записи видит автор фразы
CHECK_EVERY, FIRST_DELAY = 600, 300
STATE_KEY = "hooks"

_STR = {"type": "string"}
READ_FORMAT = {"type": "json_schema", "schema": {
    "type": "object", "properties": {"hooks": {"type": "array", "items": {
        "type": "object", "properties": {"entry_id": {"type": "integer"}, "kind": {"type": "string", "enum": list(KINDS)}, "topic": _STR,
                                         "text": _STR, "quote": _STR, "due": _STR, "ready": _STR},
        "required": ["entry_id", "kind", "topic", "text", "quote", "due", "ready"], "additionalProperties": False}}},
    "required": ["hooks"], "additionalProperties": False}}
WRITE_FORMAT = {"type": "json_schema", "schema": {
    "type": "object", "properties": {"drafts": {"type": "array", "items": _STR}}, "required": ["drafts"], "additionalProperties": False}}

UNREADABLE = (ModelRefused, ModelSchemaFailed, ModelTruncated, ValueError, KeyError, TypeError)  # ответ был и оплачен, но поводов из него не взять

log = logging.getLogger(__name__)
_locks: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()  # дневник → замок: фоновый и срочный разбор не платят за одни записи дважды


@dataclass(frozen=True)
class Hook:
    id: int
    entry_id: int
    day: str
    kind: str
    topic: str
    text: str
    quote: str
    due: str | None
    ready: str
    ok: str
    span: str = ""  # откуда повод сейчас (`SPANS`)
    days: int = 1  # в скольких разных днях он об этом писал
    tried: float | None = None

    @property
    def words(self) -> str:
        return f"{self.topic}\n{self.text}\n{self.quote}"


def _key(topic: str) -> str:
    return " ".join((topic or "").lower().replace("ё", "е").split())


# --- разбор записей -----------------------------------------------------------------------------------------------------
def unread(db, today: date, limit: int = BATCH) -> list:
    """Неразобранные записи человека, новые раньше."""
    return db.q("SELECT id, day, time, text, created, source FROM entries WHERE source IN ('tg', 'import') AND trim(text) != '' AND day >= ? "
                "AND id NOT IN (SELECT entry_id FROM hook_read) ORDER BY day DESC, id DESC LIMIT ?",
                (today - timedelta(days=READ_DAYS)).isoformat(), limit)


def _asked(db, row) -> str:
    """На что человек мог отвечать этой записью: без вопроса короткий ответ не понять."""
    if row["source"] != "tg" or len(row["text"]) > 200:
        return ""
    got = db.one("SELECT text FROM bot_msgs WHERE at < ? AND at > ? AND text LIKE '%?%' ORDER BY at DESC LIMIT 1", row["created"], row["created"] - 86400)
    return _B["asked"].format(text=" ".join(got["text"].split())[:300]) if got else ""


def _due(raw: str, day: str) -> str | None:
    try:
        due = date.fromisoformat((raw or "").strip())
    except ValueError:
        return None
    return due.isoformat() if 0 <= (due - date.fromisoformat(day)).days <= 366 else None


def _quote_ok(quote: str, text: str) -> bool:
    """Кусок дословно есть в записи; у записи в пару слов это может быть она вся."""
    return grounds.quoted(quote, text) or len(quote) >= 3 and grounds.flat(quote).strip(" .!?…") == grounds.flat(text).strip(" .!?…")


def _clean(out: dict, rows: dict) -> list[tuple]:
    """Ответ модели → строки таблицы. Выдуманный кусок, чужая запись, лишний повод — мимо."""
    found, per = [], defaultdict(int)
    for x in out["hooks"]:
        row = rows.get(x["entry_id"])
        topic, text, quote, ready = (" ".join(str(x[k]).split()) for k in ("topic", "text", "quote", "ready"))
        if row is None or x["kind"] not in KINDS or not topic or not text or not _quote_ok(quote, row["text"]) or per[row["id"]] >= PER_ENTRY:
            continue
        per[row["id"]] += 1
        ready = "" if len(ready) > READY_MAX or _WHEN.search(ready) else ready  # вопрос уйдёт неизвестно когда
        found.append((row["id"], row["day"], x["kind"], topic[:TOPIC_MAX], text[:TEXT_MAX], quote[:QUOTE_MAX], _due(x["due"], row["day"]), ready))
    return found


async def read(advisor, now: float, limit: int = BATCH) -> int:
    """Разобрать одну пачку записей → сколько прочитано. Сбой модели — исключение, записи остаются неразобранными."""
    async with _locks.setdefault(advisor.db, asyncio.Lock()):
        return await _read(advisor, now, limit)


async def _read(advisor, now: float, limit: int) -> int:
    db, m = advisor.db, advisor.models
    today, gen = datetime.fromtimestamp(now, advisor.cfg.tz).date(), memory.generation(db)
    rows, size = [], 0
    for r in unread(db, today, limit):
        size += min(len(r["text"]), ENTRY_CHARS)
        if rows and size > BATCH_CHARS:
            break
        rows.append(r)
    ask = [r for r in rows if not memory.crisis_hint(r["text"])]
    found = []
    if ask:
        topics = [r["topic"] for r in db.q("SELECT topic, max(id) AS n FROM hooks GROUP BY topic ORDER BY n DESC LIMIT ?", KNOWN_TOPICS)]
        body = _B["known"].format(topics="; ".join(topics) or _B["none"]) + "\n\n".join(
            f"[{r['id']}] {r['day']} {r['time']}\n{_asked(db, r)}{r['text'][:ENTRY_CHARS]}" for r in ask)
        try:
            out = json.loads(await advisor.call(m.light, advisor.persona.fill(READ_PROMPT) + advisor.persona.preamble(), body, MAX_OUTPUT,
                                                m.light_effort, TIMEOUT, output_format=READ_FORMAT, task="hook:read"))
            found = _clean(out, {r["id"]: r for r in ask})
        except UNREADABLE:
            if limit == 1:  # одну эту запись модель прочитать не может: больше её не посылаем, если её не меняли
                db.x("INSERT OR IGNORE INTO hook_read(entry_id) SELECT id FROM entries WHERE id=? AND text=?", ask[0]["id"], ask[0]["text"])
            raise
    if memory.generation(db) != gen:  # пока модель читала, человек что-то забыл: разбор начнётся заново
        return len(rows)
    with db.tx():
        same = {r["id"] for r in rows if (e := db.entry(r["id"])) is not None and e["text"] == r["text"]}  # исправить запись могли и без чистки памяти
        for i in same:
            db.x("INSERT OR IGNORE INTO hook_read(entry_id) VALUES(?)", i)
        for row in found:
            if row[0] in same:
                db.x("INSERT INTO hooks(entry_id, day, kind, topic, text, quote, due, ready) VALUES(?,?,?,?,?,?,?,?)", *row)
    return len(rows)


def forget_all(db) -> None:
    """«Забыть всё»: поводов нет, прежние записи снова не читаем."""
    db.x("DELETE FROM hooks")
    db.x("INSERT OR IGNORE INTO hook_read(entry_id) SELECT id FROM entries")


# --- отбор ------------------------------------------------------------------------------------------------------------------
def _year_ago(day: date, today: date) -> bool:
    """Годовщина записи — сегодня, вчера или завтра; у 29 февраля она 28-го."""
    return any(d == day or (day.month, day.day, d.month, d.day) == (2, 29, 2, 28) and d.year == day.year
               for d in (_back_year(today + timedelta(days=n)) for n in (-1, 0, 1)))


def _back_year(d: date) -> date:
    return date(d.year - 1, 2, 28) if (d.month, d.day) == (2, 29) else d.replace(year=d.year - 1)


def _span(r, age: int, n: int, today: date, hard: bool) -> str | None:
    """Жив ли повод сегодня и откуда он. None — не годится."""
    kind = r["kind"]
    if kind in BODY:  # как он спал сегодня, он уже написал: спросим назавтра
        return "body" if age <= BODY_LIFE and (age or kind != "sleep") else None
    if kind == "plan":
        return "day" if (date.fromisoformat(r["due"]) >= today if r["due"] else age <= DAY_LIFE) else None
    if kind == "fresh" and age <= DAY_LIFE:
        return "day"
    if kind != "fresh" and age <= WEEK_LIFE:
        return "day" if age <= 1 else "week"
    if kind in REPEATED and (n >= HABIT_DAYS and age <= HABIT_LIFE or hard and kind == "helps" and age <= HELPS_LIFE):
        return "month"
    if not hard and _year_ago(date.fromisoformat(r["day"]), today):
        return "year"
    return None


def _rest(r, span: str, last: float, hard: bool, tz) -> int:
    """Сколько дней об этой теме молчим после последнего сообщения о ней."""
    if last and date.fromisoformat(r["day"]) > datetime.fromtimestamp(last, tz).date():
        return NEWS_REST
    return HELPS_REST if hard and r["kind"] == "helps" else COOLDOWN.get(span, WEEK_LIFE)


def alive(db, now: float, today: date, hard: bool = False, tz=None) -> list[Hook]:
    """Поводы, которые годятся сегодня: свежее раньше, недавно использованное не берём, неудачное — в конце. По одному на тему."""
    rows = db.q("SELECT * FROM hooks WHERE day <= ? ORDER BY day DESC, id DESC", today.isoformat())
    days, last_used = defaultdict(set), defaultdict(float)
    for r in rows:
        days[_key(r["topic"])].add(r["day"])
        last_used[_key(r["topic"])] = max(last_used[_key(r["topic"])], r["used"] or 0)
    out, seen = [], set()
    for r in rows:
        key = _key(r["topic"])
        age = (today - date.fromisoformat(r["day"])).days
        span = _span(r, age, len(days[key]), today, hard)
        if span is None or key in seen or r["used"] and span not in COOLDOWN:
            continue
        if last_used[key] and now - last_used[key] < _rest(r, span, last_used[key], hard, tz) * 86400:
            continue
        seen.add(key)
        out.append(Hook(r["id"], r["entry_id"], r["day"], r["kind"], r["topic"], r["text"], r["quote"], r["due"], r["ready"], r["ok"], span,
                        len(days[key]), r["tried"]))
    resting = lambda h: h.tried is not None and now - h.tried < TRIED_REST * 86400  # noqa: E731
    return sorted(out, key=lambda h: (resting(h), SPANS.index(h.span)))  # внутри — новые раньше: порядок строк сохраняется


def mark(db, hook_id: int, now: float, used: bool) -> None:
    db.x(f"UPDATE hooks SET {'used' if used else 'tried'}=? WHERE id=?", now, hook_id)


def count(db) -> int:
    return db.one("SELECT count(DISTINCT topic) AS n FROM hooks")["n"]


def spent(db, now: float, tz) -> float:
    """Сколько ушло на запасные фразы с начала месяца."""
    marks_ = ",".join("?" * len(SPEND_TASKS))
    since = datetime.fromtimestamp(now, tz).strftime("%Y-%m-01T00")
    return db.one(f"SELECT total(usd) AS s FROM usage WHERE task IN ({marks_}) AND hour >= ?", *SPEND_TASKS, since)["s"]


def affordable(db, now: float, tz) -> bool:
    return spent(db, now, tz) + STEP_USD <= CAP_USD


# --- фразы ------------------------------------------------------------------------------------------------------------------
def off(text: str, hook: Hook, source: str) -> str | None:
    """Держится ли фраза на поводе: код причины или None. Чисел и цитат, которых нет в записи, быть не может."""
    if set(re.findall(r"\d+", value.plain(text))) - set(re.findall(r"\d+", source)):
        return "miscounted"
    return grounds.about(value.plain(text), hook.words, source, value.stems, hook.kind in BODY and _ABOUT[hook.kind].search(value.plain(text)) is not None)


def _ago(day: str, today: date) -> str:
    n = (today - date.fromisoformat(day)).days
    return _B["ago"].get(str(n)) or _B["ago"]["n"].format(n=n)


async def write(advisor, hook: Hook, source: str, now: float, hard: bool, recent: tuple[str, ...] = (), wishes: str = "") -> str | None:
    """Две короткие фразы по поводу от лёгкой модели, между ними «===». None — модель не ответила."""
    m, at = advisor.models, datetime.fromtimestamp(now, advisor.cfg.tz)
    body = _B["write"].format(today=f"{at:%Y-%m-%d}", weekday=_B["weekdays"][at.weekday()], hour=at.hour, tone=_B["tone"]["hard" if hard else "calm"],
                              span=_B["span"][hook.span], how=_B["remind"] if hard and hook.kind == "helps" else "", ago=_ago(hook.day, at.date()), due=_B["due"].format(day=hook.due) if hook.due else "",
                              text=hook.text, quote=hook.quote, days=hook.days, source=source[:SHOWN_CHARS], wishes=wishes,
                              recent="\n".join(f"- {t[:200]}" for t in recent) or _B["none"])
    try:
        out = json.loads(await advisor.call(m.light, advisor.persona.fill(WRITE_PROMPT) + advisor.persona.preamble(), advisor.persona.fill(body),
                                            MAX_OUTPUT // 2, m.light_effort, TIMEOUT, output_format=WRITE_FORMAT, task="hook:write"))
        drafts = [d.strip() for d in out["drafts"] if isinstance(d, str) and d.strip()][:2]
    except Exception as e:  # бюджет, сеть, JSON
        log.warning("hooks: write: %s", type(e).__name__)
        return None
    good = [d for d in drafts if (why := off(d, hook, source)) is None or log.info("hooks: draft: %s", why)]
    return "\n===\n".join(good)


async def approve(advisor, items: list[tuple[Hook, str, value.Rules]], hard: bool) -> int:
    """Проверить готовые вопросы одним вызовом сильной модели → сколько прошло. `items` — повод, его запись и правила к нему."""
    db, left = advisor.db, []
    for hook, source, rules in items:
        if off(hook.ready, hook, source) or value.local(value.spoken(hook.ready, rules), rules):
            db.x("UPDATE hooks SET ok='no' WHERE id=?", hook.id)
        else:
            left.append((hook, source, rules))
    if not left:
        return 0
    rules = replace(left[0][2], entries=[s for _, s, _ in left], dated=[_B["for_text"].format(n=n, day=h.day, text=s[:SHOWN_CHARS])
                                                                       for n, (h, s, _) in enumerate(left, 1)])
    got = await value.check(advisor, [value.spoken(h.ready, r) for h, _, r in left], rules)
    if got is None:
        return 0
    n = 0
    for (hook, _, r), data in zip(left, got):
        good = value._verdict(data, r, hook.ready) is None
        db.x("UPDATE hooks SET ok=? WHERE id=?", ("any" if hard else "calm") if good else "no", hook.id)
        n += good
    return n


class Reader:
    """Фоновый разбор: новые записи и, один раз, накопленные. По пачке за шаг."""

    def __init__(self, advisor, budget, clock, prepare=None):
        self.advisor, self.budget, self.clock = advisor, budget, clock
        self.prepare = prepare  # всё разобрано — проверить готовые вопросы заранее (`Proactive.prepare_hooks`)
        self.size = BATCH

    async def tick(self) -> int:
        if getattr(self.budget, "blocked", lambda: False)():
            return 0
        try:
            n = await read(self.advisor, self.clock(), self.size)
            self.size = BATCH
            if n == 0 and self.prepare is not None:
                await self.prepare()
            return n
        except Exception as e:  # бюджет, сеть, оборванный JSON: в следующий раз пачка меньше
            log.warning("hooks: read: %s", type(e).__name__)
            self.size = max(self.size // 5, 1)
            return 0

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("hooks", self.tick, CHECK_EVERY, first_delay=FIRST_DELAY, label="hooks tick")
