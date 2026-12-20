"""Факты дня и закономерности счётом (LOG-85, этап 2; SPEC п. 86).

**Факт** — то, что человек сам назвал о своём дне: сон, силы, настроение, занятие, кто был рядом. Отмечает лёгкая модель коротким
отдельным вызовом (`read`), код сверяет дословный кусок с записью (`checked`): нет его там, рядом слова о здоровье или алкоголе
(`BAN`), запись о беде — факта нет. Вид и значение — только из закрытого списка.

**Закономерность** считает код. Пары заданы заранее (`PAIRS`): других не ищем, иначе совпадение найдётся всегда. День «с занятием» —
занятие названо и исход известен; день «без него» — исход известен, а занятие не названо; день без записи не считается вовсе.

**Порог и поведение** — только здесь, в `Policy` (решение владельца 19.12). Осторожно (`MAYBE`): от 3 случаев, вдвое чаще, чем в другие
дни; не чаще раза в неделю, с оговоркой. Уверенно (`SURE`): случайное совпадение маловероятно, точный тест Фишера, 0,3 %. Сказанное
осторожно проверяется дальше: подтвердилось — говорим второй раз, уже уверенно; разошлось (`GONE`) или человек поправил (`CLOSED`) —
больше не говорим. Другим ответам видно только подтверждённое (`sure_lines`).

**Сроки.** Факт с днём, куском и ссылкой — `Policy.fact_days`, потом только счёт по месяцам (`fact_months`): номер пары и числа, без слов
записи; имена людей в счёт не идут и стираются вместе с фактом. Счёт живёт `Policy.months`.

**Удаление.** Удалили запись — её фактов нет, счёт месяца, куда она входила, стирается целиком, пара, которая на ней держалась, тоже.
«Забыть всё» — всё. Близким, на Диск и в журнал ничего не идёт.

Прошлое (`Facts.tick`): записи последних `fact_days` дней, которые ещё не разобраны, — понемногу, раз в час.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from math import comb
from typing import Callable

from . import behavior, memory, value
from .loops import LoopSpec

_B = behavior.data("memory.json")
PROMPT = behavior.text("memory/FACTS_PROMPT.md")
BAN = re.compile(_B["FACTS_BAN"], re.I)
BARE_ASLEEP = re.compile(_B["FACTS_BARE_ASLEEP"], re.I)
GOOD_SLEEP_QUAL = re.compile(_B["FACTS_GOOD_SLEEP_QUAL"], re.I)
DOING_NAMES, WHAT = _B["FACTS_DOING"], _B["FACTS_WHAT"]
ASK_DAY_FACTS_RE = re.compile(_B["FACTS_ASK_RE"], re.I)
KIND_LABELS: dict[str, str] = _B["FACTS_KIND_LABELS"]
VAL_LABELS: dict[str, str] = _B["FACTS_VAL_LABELS"]

log = logging.getLogger(__name__)

OUTCOMES = {"sleep": ("good", "bad"), "energy": ("good", "bad"), "mood": ("good", "bad", "even")}
DOING = ("sport", "walk", "nature", "late_work", "screen", "reading", "music", "hobby")
KINDS = (*OUTCOMES, "doing", "person")
MAYBE, SURE, CLOSED, GONE = "maybe", "sure", "closed", "gone"  # сказано осторожно | уверенно | человек поправил | разошлось


@dataclass(frozen=True)
class Policy:
    """Всё, что решает, говорить ли и как уверенно. Меняется только здесь."""
    cases: int = 3  # осторожно: случаев не меньше
    ratio: float = 2.0  # и во столько раз чаще, чем в другие дни
    share: float = 0.6  # и хотя бы в такой доле дней с занятием
    others: int = 5  # других дней с известным исходом не меньше
    sure: float = 0.003  # уверенно: вероятность такого расклада при полной случайности
    maybe_every: int = 7 * 86400  # осторожное — не чаще
    any_every: int = 12 * 3600  # и вообще не больше одного за полдня
    fact_days: int = 120
    months: int = 12


POLICY = Policy()


@dataclass(frozen=True)
class Pair:
    """Занятие → исход: через `after` дней, значение `good` исхода `kind`. Сон относится к вечеру, с которого ночь началась."""
    doing: str
    kind: str
    good: str = "good"
    after: int = 0

    @property
    def key(self) -> str:
        return f"{self.doing}:{self.kind}:{self.good}:{self.after}"


# 12 самых понятных пар. О здоровье, еде и алкоголе пар нет; человек — только рядом с хорошим днём (тесты это держат)
PAIRS = (Pair("sport", "sleep"), Pair("walk", "sleep"), Pair("reading", "sleep"), Pair("late_work", "sleep", "bad"),
         Pair("screen", "sleep", "bad"), Pair("sport", "mood"), Pair("walk", "mood"), Pair("nature", "mood"), Pair("music", "mood"),
         Pair("hobby", "mood"), Pair("late_work", "energy", "bad", 1), Pair("person", "mood"))
BY_KEY = {p.key: p for p in PAIRS}

SOURCES = ("tg", "wp", "import")
QUOTE_WORDS, QUOTE_CHARS, NAME_CHARS = 12, 120, 40
PER_ENTRY = 8
ENTRY_CHARS = 4000
MAX_OUTPUT, TIMEOUT = 4000, 60
BATCH, CHECK_EVERY, FIRST_DELAY, TRIES = 10, 3600, 420, 3  # прошлое: записей за раз, как часто, попыток на запись
DAYTIME = (6, 20)  # о плохом сне и усталости говорим в эти часы
FRESH = 600  # запись моложе разбирает сам ответ
ROWS_MAX, ROW_CHARS = 6, 220
STATE_KEY = "facts"  # {"folded": последний день, уже ушедший в счёт по месяцам}

FORMAT = {"type": "json_schema", "schema": {
    "type": "object", "properties": {"facts": {"type": "array", "items": {
        "type": "object", "properties": {"entry_id": {"type": "integer"}, "kind": {"type": "string", "enum": list(KINDS)},
                                         "value": {"type": "string"}, "back": {"type": "integer", "enum": [0, 1]},
                                         "quote": {"type": "string"}},
        "required": ["entry_id", "kind", "value", "back", "quote"], "additionalProperties": False}}},
    "required": ["facts"], "additionalProperties": False}}


# --- факты ---------------------------------------------------------------------------------------------------------------

def banned(sentence: str) -> bool:
    """В предложении речь о здоровье, теле, лекарствах или алкоголе: из него не берём даже сон и силы."""
    return bool(BAN.search(sentence) or value.sick(sentence))


def checked(item, rows: dict[int, dict]) -> tuple[int, str, str, str, str] | None:
    """Ответ модели → (запись, день, вид, значение, кусок) или None, если в записи этого нет или об этом не помним."""
    if not isinstance(item, dict) or item.get("kind") not in KINDS or item.get("back") not in (0, 1):
        return None
    row, kind = rows.get(item.get("entry_id")), item["kind"]
    val, quote = str(item.get("value") or "").strip(), " ".join(str(item.get("quote") or "").split())
    if row is None or not quote or len(quote) > QUOTE_CHARS or len(quote.split()) > QUOTE_WORDS:
        return None
    if kind in OUTCOMES and val not in OUTCOMES[kind] or kind == "doing" and val not in DOING:
        return None
    text = " ".join(row["text"].split())
    if quote not in text or any(banned(s) for s in value._split(text) if quote in s or s in quote):
        return None
    sentences = value._split(text)
    for i, sentence in enumerate(sentences):
        if kind in OUTCOMES and quote in sentence and i and banned(sentences[i - 1]) and re.match(
            r"(?i)^\s*(?:и\s+)?(?:поэтому|потому|из-за этого|от этого|после этого|благодаря этому|так что|после неё|после нее|после него|после них|от него|от неё|от нее|от них|с него|с неё|с нее|наконец-то)\b", sentence
        ):
            return None
    if kind == "sleep" and val == "good" and BARE_ASLEEP.search(quote) and not GOOD_SLEEP_QUAL.search(quote):
        return None
    if kind == "person" and (not _called(val, quote) or banned(val)):
        return None
    day = date.fromisoformat(row["day"]) - timedelta(days=item["back"])
    return row["id"], day.isoformat(), kind, val.lower() if kind == "person" and val.islower() else val, quote


def _called(name: str, quote: str) -> bool:
    """Имя или «кем приходится» стоит в самом куске, хотя бы в другом падеже."""
    words = re.findall(r"\w+", quote.lower().replace("ё", "е"))
    mine = re.findall(r"\w+", name.lower().replace("ё", "е"))
    return 0 < len(name) <= NAME_CHARS and 0 < len(mine) <= 2 and all(
        any(w[:n] == m[:n] for w in words for n in [max(2, len(m) - 2)]) for m in mine)


def _hard(text: str) -> bool:
    """О беде, потере и кризисе фактов не собираем: такие дни в сравнения не идут."""
    return memory.crisis_hint(text) or value.loss(text) or value.own_death(text)


async def read(advisor, rows: list) -> int:
    """Отметить факты в записях `rows`; уже разобранные пропускаются. → сколько записано. Ошибки не пробрасываются."""
    db = advisor.db
    rows = [r for r in rows if r is not None and r["source"] in SOURCES and (r["text"] or "").strip()
            and db.one("SELECT 1 FROM fact_reads WHERE entry_id=? AND done=1", r["id"]) is None]
    left = {r["id"]: r for r in rows if not _hard(r["text"])}
    gen, out = memory.generation(db), []
    if left:
        m = advisor.models
        body = "\n\n".join(_B["entry"].format(id=r["id"], day=r["day"], time=r["time"], text=r["text"].strip()[:ENTRY_CHARS])
                           for r in left.values())
        try:
            got = json.loads(await advisor.call(m.light, PROMPT, body, MAX_OUTPUT, m.light_effort, TIMEOUT, output_format=FORMAT,
                                                task="facts"))
            out = [f for f in (checked(x, left) for x in got["facts"]) if f is not None]
        except Exception as e:  # бюджет, сеть, JSON: запись возьмёт `Facts.tick`
            log.warning("facts: %s", type(e).__name__)
            with db.tx():
                if memory.generation(db) == gen:
                    for i in left:
                        db.x("INSERT INTO fact_reads(entry_id, tries) VALUES(?,1) ON CONFLICT(entry_id) DO UPDATE SET tries=tries+1", i)
            return 0
    n = 0
    with db.tx():
        if memory.generation(db) != gen:
            return 0  # пока модель читала, человек что-то удалил
        for r in rows:
            db.x("INSERT INTO fact_reads(entry_id, done) VALUES(?,1) ON CONFLICT(entry_id) DO UPDATE SET done=1", r["id"])
        taken: dict[int, int] = {}
        for eid, day, kind, val, quote in out:
            taken[eid] = taken.get(eid, 0) + 1
            if taken[eid] <= PER_ENTRY and day > _folded(db):
                n += db.x("INSERT OR IGNORE INTO facts(entry_id, day, kind, value, quote, created) VALUES(?,?,?,?,?,?)", eid, day, kind, val,
                          quote, advisor.clock())
        _settle(db)
    return n


# --- счёт ----------------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Count:
    """Сколько раз исход был в дни с занятием (`hit` из `n`) и в другие дни (`base` из `m`); `ids` — записи случаев, `today` — день последнего."""
    hit: int = 0
    n: int = 0
    base: int = 0
    m: int = 0
    ids: tuple[int, ...] = ()
    last: str = ""


@dataclass(frozen=True)
class Finding:
    id: int  # строка `pairs`: номер стоит в кнопке «Не так»
    pair: Pair
    name: str  # имя человека у пары `person`
    level: str  # MAYBE | SURE
    count: Count
    said: bool  # осторожно уже говорили

    @property
    def good(self) -> bool:
        return self.pair.good == "good"


def _folded(db) -> str:
    raw = db.get(STATE_KEY)
    return raw.get("folded") or "" if isinstance(raw, dict) else ""


def _days(db) -> dict[str, dict]:
    """День → занятия, люди, исходы {вид: {значение}} и записи каждого факта."""
    out: dict[str, dict] = {}
    for r in db.q("SELECT entry_id, day, kind, value FROM facts"):
        d = out.setdefault(r["day"], {"doing": {}, "person": {}, **{k: {} for k in OUTCOMES}})
        d[r["kind"]].setdefault(r["value"], set()).add(r["entry_id"])
    return out


def _outcome(days: dict, day: str, pair: Pair) -> tuple[bool | None, set]:
    """(исход как в паре?, записи). Не сказал или сказал разное — None: день для счёта неизвестен."""
    at = (date.fromisoformat(day) + timedelta(days=pair.after)).isoformat() if pair.after else day
    got = days.get(at, {}).get(pair.kind) or {}
    return (None, set()) if len(got) != 1 else (pair.good in got, next(iter(got.values())))


def _unit(days: dict, day: str, pair: Pair, name: str = "") -> tuple[bool, bool, set] | None:
    """День для счёта: (занятие было, исход такой, записи) или None."""
    hit, ids = _outcome(days, day, pair)
    if hit is None:
        return None
    did = days.get(day, {}).get("person" if pair.doing == "person" else "doing", {}).get(name if pair.doing == "person" else pair.doing)
    return bool(did), hit, ids | (did or set())


def count(days: dict, pair: Pair, name: str = "", months=()) -> Count:
    """Факты по дням и прежний счёт по месяцам → `Count`."""
    hit = n = base = m = 0
    ids, last = set(), ""
    starts = set(days) | {(date.fromisoformat(d) - timedelta(days=pair.after)).isoformat() for d in days} if pair.after else days
    for day in starts:
        unit = _unit(days, day, pair, name)
        if unit is None:
            continue
        did, ok, src = unit
        if did:
            n, hit = n + 1, hit + ok
            if ok:
                ids |= src
                last = max(last, day)
        else:
            m, base = m + 1, base + ok
    for r in months:
        hit, n, base, m = hit + r["hit"], n + r["n"], base + r["base"], m + r["m"]
    return Count(hit, n, base, m, tuple(sorted(ids)), last)


def chance(c: Count) -> float:
    """Вероятность, что при полной случайности случаев набралось бы не меньше (точный тест Фишера, одна сторона)."""
    total = c.hit + c.base
    return sum(comb(c.n, i) * comb(c.m, total - i) for i in range(c.hit, min(c.n, total) + 1)) / comb(c.n + c.m, total) if c.n and c.m else 1.0


def level(c: Count, p: Policy = POLICY) -> str | None:
    if c.hit < p.cases or c.m < p.others or c.hit < p.share * c.n or c.hit * c.m < p.ratio * c.base * c.n:
        return None
    return SURE if chance(c) <= p.sure else MAYBE


def _top_person(days: dict) -> str:
    """Один человек, чаще всех названный рядом: проверять каждого — значит искать совпадения перебором."""
    seen: dict[str, int] = {}
    for d in days.values():
        for name in d["person"]:
            seen[name] = seen.get(name, 0) + 1
    return max(seen, key=lambda k: (seen[k], k), default="")


def _counts(db) -> dict[str, tuple[Pair, str, Count]]:
    """Ключ строки `pairs` → пара, имя, счёт."""
    days, out = _days(db), {}
    months: dict[str, list] = {}
    for r in db.q("SELECT * FROM fact_months"):
        months.setdefault(r["pair"], []).append(r)
    for pair in PAIRS:
        name = _top_person(days) if pair.doing == "person" else ""
        if pair.doing != "person" or name:
            out[pair.key + (f":{name}" if name else "")] = (pair, name, count(days, pair, name, months.get(pair.key, ())))
    for r in db.q("SELECT pair FROM pairs"):  # о ком уже говорили, того проверяем и дальше
        key, _, name = r["pair"].partition(":good:0:")
        if name and r["pair"] not in out and key == "person:mood":
            pair = BY_KEY["person:mood:good:0"]
            out[r["pair"]] = (pair, name, count(days, pair, name))
    return out


def _settle(db) -> None:
    """Сказанное раньше сверяется с новыми днями: перестало держаться — больше об этом ни слова. Без своей транзакции."""
    told = {r["pair"]: r for r in db.q("SELECT * FROM pairs WHERE status IN (?,?)", MAYBE, SURE)}
    if told:
        counts = _counts(db)
        for key, r in told.items():
            c = counts[key][2] if key in counts else Count()
            if c.n > r["n"] and level(c) is None:
                db.x("UPDATE pairs SET status=? WHERE id=?", GONE, r["id"])


def findings(db) -> list[Finding]:
    """Всё, что сейчас проходит порог и не закрыто; подтверждённое и частое — первым. Людей с больной темой нет."""
    rows = {r["pair"]: r for r in db.q("SELECT * FROM pairs")}
    sore = memory.sore_people(db)
    out = []
    for key, (pair, name, c) in _counts(db).items():
        r, how = rows.get(key), level(c)
        if how is None or r is not None and r["status"] in (CLOSED, GONE) or name and memory.mentions(name, sore):
            continue
        if r is None:
            db.x("INSERT OR IGNORE INTO pairs(pair, status, n, src) VALUES(?,'',0,'[]')", key)
            r = db.one("SELECT * FROM pairs WHERE pair=?", key)
        out.append(Finding(r["id"], pair, name, how, c, r["status"] == MAYBE))
    return sorted(out, key=lambda f: (f.level != SURE, -f.count.hit, f.id))


def _untold(db, now: float, p: Policy = POLICY) -> list[Finding]:
    """О чём ещё можно сказать: осторожное — раз и не чаще раза в неделю, уверенное — раз, и после осторожного — только при новых случаях."""
    got = findings(db)  # заводит строки новых пар
    rows = {r["id"]: r for r in db.q("SELECT * FROM pairs")}
    times = [(r["status"], r["told_at"]) for r in rows.values() if r["told_at"]]
    if any(now - at < p.any_every for _, at in times):
        return []
    soft = all(now - at >= p.maybe_every for _, at in times)
    return [f for f in got if f.level == SURE and rows[f.id]["status"] != SURE and f.count.n > rows[f.id]["n"]
            or f.level == MAYBE and not f.said and rows[f.id]["status"] == "" and soft]


def related(db, now: float, entry_ids, hour: int = 12) -> Finding | None:
    """Закономерность к месту в ответе на эти записи: в них есть её занятие, человек или исход. О плохом — только днём: ночью изменить
    уже ничего нельзя, а тревоги перед сном прибавится."""
    ids = set(entry_ids)
    mine = {(r["kind"], r["value"]) for r in db.q("SELECT entry_id, kind, value FROM facts") if r["entry_id"] in ids}
    for f in _untold(db, now) if mine else ():
        if not f.good and not DAYTIME[0] <= hour < DAYTIME[1]:
            continue
        if ("person", f.name) in mine or ("doing", f.pair.doing) in mine or (f.pair.kind, f.pair.good) in mine:
            return f
    return None


def candidate(db, now: float) -> Finding | None:
    """Для сообщения первой: то, о чём ещё не сказали в ответах."""
    return next(iter(_untold(db, now)), None)


def get(db, pid) -> Finding | None:
    return next((f for f in findings(db) if f.id == pid), None)


# --- слова ---------------------------------------------------------------------------------------------------------------

def what(f: Finding, fill: Callable[[str], str] = str) -> str:
    """Что с чем совпало. `fill` — шаблон по человеку (`Persona.fill`): только к нашим словам, имя из записей подставляется после."""
    return fill(WHAT["person" if f.name else f"{f.pair.kind}_{f.pair.good}"]).replace("{doing}", f.name or DOING_NAMES[f.pair.doing])


def rows_of(db, f: Finding) -> list:
    """Записи последних случаев, старые сверху."""
    if not f.count.ids:
        return []
    marks_ = ",".join("?" * len(f.count.ids))
    return db.q(f"SELECT id, day, time, text, created FROM entries WHERE id IN ({marks_}) ORDER BY day DESC, time DESC LIMIT ?", *f.count.ids,
                ROWS_MAX)[::-1]


def hint(db, f: Finding, fill: Callable[[str], str] = str) -> str:
    """Подсказка автору: что совпало, посчитанные числа, сами записи и насколько уверенно об этом говорить."""
    rows = "\n".join(f"  {r['day']}: {memory._clip(r['text'], ROW_CHARS)}" for r in rows_of(db, f))
    out = fill(_B[f"HINT_FACTS.{f.level}"])
    for k, v in {"again": _B["HINT_FACTS.again"] if f.said else "", "what": what(f, fill), "hit": f.count.hit, "n": f.count.n, "base": f.count.base,
                 "m": f.count.m, "rows": rows}.items():
        out = out.replace("{" + k + "}", str(v))
    return out + (fill(_B["HINT_FACTS.person"]) if f.name else "")


def sure_lines(db) -> list[tuple[int, str, bool]]:
    """Подтверждённое, о котором уже сказали: (номер, что, хорошее ли). Осторожное сюда не попадает: другие ответы на нём не строятся."""
    told = {r["id"] for r in db.q("SELECT id FROM pairs WHERE status=?", SURE)}
    return [(f.id, what(f), f.good) for f in findings(db) if f.id in told and f.level == SURE]


def told_lines(db) -> list[tuple[int, str]]:
    """Всё, что сказали: лёгкий слой узнаёт по номерам «это не так»."""
    told = {r["id"] for r in db.q("SELECT id FROM pairs WHERE status IN (?,?)", MAYBE, SURE)}
    return [(f.id, what(f)) for f in findings(db) if f.id in told]


_SAID = re.compile(r"похоже|совпаден|\bраз(?:а|у)?\b|\bдн(?:я|ей|и)\b|чаще|кажд", re.I)


def said(db, f: Finding, text: str) -> bool:
    """Есть ли закономерность в ушедшем тексте: автор мог решить, что она не к месту."""
    quotes = " ".join(r["quote"] for r in db.q("SELECT entry_id, kind, quote FROM facts") if r["entry_id"] in set(f.count.ids)
                      and r["kind"] in ("doing", "person"))
    return bool(_SAID.search(text) and value.stems(text) & value.stems(f"{quotes} {DOING_NAMES.get(f.pair.doing, '')} {f.name}"))


def mark_told(db, f: Finding, now: float) -> None:
    db.x("UPDATE pairs SET status=?, n=?, told_at=?, src=? WHERE id=?", f.level, f.count.n, now, json.dumps(list(f.count.ids)), f.id)


def wrong(db, pid) -> bool:
    """«Это не так»: об этой паре больше никогда."""
    return isinstance(pid, int) and not isinstance(pid, bool) and bool(db.x("UPDATE pairs SET status=? WHERE id=?", CLOSED, pid))


# --- сроки и удаление ----------------------------------------------------------------------------------------------------

def fold(db, today: date, p: Policy = POLICY) -> int:
    """Факты старше срока → счёт по месяцам, сами факты стираются. → сколько дней свёрнуто."""
    edge = (today - timedelta(days=p.fact_days)).isoformat()
    with db.tx():
        days, done = _days(db), _folded(db)
        old = sorted(d for d in days if done < d < edge)
        for day in old:
            for pair in PAIRS:
                unit = _unit(days, day, pair) if pair.doing != "person" else None
                if unit is None:
                    continue
                did, ok, _ = unit
                src = {i for d in (day, (date.fromisoformat(day) + timedelta(days=pair.after)).isoformat()) for v in days.get(d, {}).values()
                       for ids in v.values() for i in ids}
                row = db.one("SELECT * FROM fact_months WHERE month=? AND pair=?", day[:7], pair.key)
                was = [row["hit"], row["n"], row["base"], row["m"], json.loads(row["src"])] if row else [0, 0, 0, 0, []]
                at = 0 if did else 2
                was[at], was[at + 1] = was[at] + ok, was[at + 1] + 1
                db.x("INSERT OR REPLACE INTO fact_months(month, pair, hit, n, base, m, src) VALUES(?,?,?,?,?,?,?)", day[:7], pair.key, *was[:4],
                     json.dumps(sorted({*was[4], *src})))
        if old:
            db.set(STATE_KEY, {"folded": old[-1]})
        db.x("DELETE FROM facts WHERE day < ?", edge)
        y, m = divmod(today.year * 12 + today.month - 1 - p.months, 12)
        db.x("DELETE FROM fact_months WHERE month < ?", f"{y}-{m + 1:02d}")
        db.x("DELETE FROM fact_reads WHERE entry_id NOT IN (SELECT id FROM entries)")
    return len(old)


def forget(db, entry_ids) -> None:
    """Удалены записи: нет ни их фактов, ни счёта, куда они вошли, ни пары, которая на них держалась. Без своей транзакции."""
    gone = {int(i) for i in entry_ids}
    for i in gone:
        db.x("DELETE FROM facts WHERE entry_id=?", i)
        db.x("DELETE FROM fact_reads WHERE entry_id=?", i)
    for table in ("fact_months", "pairs"):
        for r in db.q(f"SELECT rowid AS id, * FROM {table}"):
            if gone & set(json.loads(r["src"])) or table == "pairs" and r["status"] == "":
                if table == "pairs" and r["status"] == CLOSED and not r["pair"].startswith("person:"):
                    db.x("UPDATE pairs SET src='[]' WHERE id=?", r["id"])  # «это не так» — его решение, слов записи в нём нет
                else:
                    db.x(f"DELETE FROM {table} WHERE rowid=?", r["id"])


def forget_all(db) -> None:
    """«Забыть всё»: заново — только из записей, появившихся после. Без своей транзакции."""
    for table in ("facts", "fact_months", "pairs"):
        db.x(f"DELETE FROM {table}")
    db.x("INSERT OR REPLACE INTO fact_reads(entry_id, done) SELECT id, 1 FROM entries")


# --- просмотр по просьбе человека (LOG-85 этап 3) ------------------------------------------------------------------------

ASK_FACTS_MAX_CHARS = 100


def asks_day_facts(text: str) -> bool:
    """Короткая прямая просьба показать факты по дням («что ты отмечаешь по дням?»)."""
    t = " ".join((text or "").lower().split())
    return 0 < len(t) <= ASK_FACTS_MAX_CHARS and ASK_DAY_FACTS_RE.search(t) is not None


def format_day_facts(db, vy: bool = True, limit_days: int = 30, limit_months: int = 20) -> str:
    """Факты по дням и свёрнутый счёт по месяцам — текстом без двоеточий (voice.md)."""
    rows = db.q("SELECT day, kind, value, quote FROM facts ORDER BY day DESC, id ASC")
    months = db.q("SELECT month, pair, hit, n, base, m FROM fact_months ORDER BY month DESC, pair ASC")
    if not rows and not months:
        return _B["FACTS_EMPTY_VY" if vy else "FACTS_EMPTY"]
    parts = [_B["FACTS_HEAD_VY" if vy else "FACTS_HEAD"]]
    if rows:
        by_day: dict[str, list[str]] = {}
        for r in rows:
            k_lbl = KIND_LABELS.get(r["kind"], r["kind"])
            if r["kind"] == "doing":
                v_lbl = DOING_NAMES.get(r["value"], r["value"]).split(":", 1)[0].strip()
            else:
                v_lbl = VAL_LABELS.get(r["value"], r["value"])
            q = " ".join(str(r["quote"] or "").split())
            item = f"{k_lbl} {v_lbl} («{q}»)" if q else f"{k_lbl} {v_lbl}"
            by_day.setdefault(r["day"], []).append(item)
        lines = [f"{day} — {', '.join(items)}" for day, items in list(by_day.items())[:limit_days]]
        parts.append("\n".join(lines))
    if months:
        m_lines = []
        for r in months[:limit_months]:
            pair_obj = BY_KEY.get(r["pair"])
            d_lbl = DOING_NAMES.get(pair_obj.doing, pair_obj.doing).split(":", 1)[0].strip() if pair_obj else r["pair"]
            k_lbl = KIND_LABELS.get(pair_obj.kind, "") if pair_obj else ""
            v_lbl = VAL_LABELS.get(pair_obj.good, "") if pair_obj else ""
            m_lines.append(f"{r['month']} — {d_lbl}, {k_lbl} {v_lbl}, {r['hit']} из {r['n']} (в другие дни {r['base']} из {r['m']})")
        parts.append(_B["FACTS_MONTHS_HEAD"] + "\n" + "\n".join(m_lines))
    return "\n\n".join(parts)


# --- прошлое -------------------------------------------------------------------------------------------------------------

class Facts:
    """Раз в час: записи последних `fact_days` дней без разбора — по `BATCH` за раз, и сроки."""

    def __init__(self, cfg, db, advisor, budget, clock: Callable[[], float] = time.time):
        self.cfg, self.db, self.advisor, self.budget, self.clock = cfg, db, advisor, budget, clock

    def waiting(self) -> list:
        now = self.clock()
        edge = (datetime.fromtimestamp(now, self.cfg.tz).date() - timedelta(days=POLICY.fact_days)).isoformat()
        return self.db.q("SELECT e.* FROM entries e LEFT JOIN fact_reads f ON f.entry_id = e.id WHERE e.source IN ('tg','wp','import') "
                         "AND e.day >= ? AND e.created < ? AND trim(e.text) != '' AND (e.tr_state IS NULL OR e.tr_state != 'pending') "
                         "AND coalesce(f.done, 0) = 0 AND coalesce(f.tries, 0) < ? ORDER BY e.day DESC, e.id DESC LIMIT ?",
                         edge, now - FRESH, TRIES, BATCH)

    async def tick(self) -> int:
        from .echo import BUDGET_SHARE

        fold(self.db, datetime.fromtimestamp(self.clock(), self.cfg.tz).date())
        if getattr(self.budget, "blocked", lambda: False)() or self.budget.spent() > self.budget.cap * BUDGET_SHARE:
            return 0
        rows = self.waiting()
        if not rows:
            return 0
        n = await read(self.advisor, rows)
        log.info("facts: %d entries, %d facts", len(rows), n)
        return n

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("facts", self.tick, CHECK_EVERY, first_delay=FIRST_DELAY, label="facts tick")
