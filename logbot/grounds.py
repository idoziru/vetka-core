"""Опора сообщения первой на запись человека (LOG-75, SPEC п. 66): модель называет запись и дословный кусок, сервер сверяет.

Две служебные строки в ответе модели, человек их не видит (`take`):
- `{{REF|номер записи|дословный кусок}}` — на чём держится текст. Кусок должен быть в этой записи, а в тексте должно быть хоть одно его
  значимое слово: иначе сообщение можно отправить кому угодно;
- `{{COUNT|что|сколько|с|по}}` — число в тексте («трижды», «ни разу»). «Что» — начало слова из записей (несколько — через /) или `NIGHT`:
  записи после полуночи. Сервер считает сам: сколько таких записей и дней в этом сроке.
`check` — код причины отказа или None. Чистые функции: записи и даты аргументами.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from . import behavior

_C = behavior.data("proactive.json")["CHECK"]
_SAID = re.compile(_C["said"], re.I)
_COUNTS = tuple((re.compile(p, re.I), n) for p, n in _C["counts"])
_NUMBERS = {w: n for w, n in _C["numbers"]}

REF_RE = re.compile(r"\{\{\s*REF\s*\|\s*\[?(\d+)\]?\s*\|([^|{}]*)\}\}")
COUNT_RE = re.compile(r"\{\{\s*COUNT\s*\|([^|{}]*)\|\s*(\d+)\s*\|\s*([\d-]+)\s*\|\s*([\d-]+)\s*\}\}")
LEFT_RE = re.compile(r"\{\{\s*(?:REF|COUNT)\b.*?(?:\}\}|$)", re.S)  # испорченная метка человеку не показывается
QUOTE_WORDS, QUOTE_CHARS = 2, 8  # короче — не опора
NIGHT = "NIGHT"
NIGHT_HOURS = range(0, 5)
EVERY, ALMOST = 0.9, 0.6  # доля дней срока для «каждый день» и «почти каждый день»


@dataclass(frozen=True)
class Marks:
    refs: tuple[tuple[int, str], ...] = ()
    counts: tuple[tuple[str, int, str, str], ...] = ()


def take(html: str) -> tuple[str, Marks]:
    """Текст модели → (текст без служебных строк, что в них названо)."""
    refs = tuple((int(m.group(1)), m.group(2).strip()) for m in REF_RE.finditer(html or ""))
    counts = tuple((m.group(1).strip(), int(m.group(2)), m.group(3), m.group(4)) for m in COUNT_RE.finditer(html or ""))
    return LEFT_RE.sub("", COUNT_RE.sub("", REF_RE.sub("", html or ""))).strip(), Marks(refs, counts)


def flat(text: str) -> str:
    """Для сверки кусков: без регистра, «ё», видов кавычек и тире и лишних пробелов."""
    text = re.sub(r"[«»„“”\"]", "\"", (text or "").lower().replace("ё", "е"))
    return " ".join(re.sub(r"[—–]", "-", text).split())


def quoted(quote: str, source: str) -> bool:
    q = flat(quote).strip(" .,;:!?…\"-")
    return len(q) >= QUOTE_CHARS and len(q.split()) >= QUOTE_WORDS and re.search(rf"(?<!\w){re.escape(q)}(?!\w)", flat(source)) is not None


def _in(text: str, sources) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(flat(text).strip(' .,;:!?…'))}(?!\w)", flat(s)) for s in sources)


def measure(what: str, since: str, until: str, rows) -> tuple[int, int, int, int] | None:
    """(записей с этим, дней с этим, дней в сроке, записей в сроке). None — срок или слово негодные. `rows` — строки `day`, `time`, `text`."""
    try:
        a, b = date.fromisoformat(since), date.fromisoformat(until)
    except ValueError:
        return None
    inside = [r for r in rows if since <= r["day"] <= until]
    if b < a or not inside:
        return None
    if what == NIGHT:
        hit = [r for r in inside if (r["time"] or "")[:2].isdigit() and int(r["time"][:2]) in NIGHT_HOURS]
    else:
        stems = [flat(w) for w in what.split("/") if len(w.strip()) >= 3]
        if not stems:
            return None
        rx = re.compile("|".join(rf"(?<!\w){re.escape(s)}" for s in stems))
        hit = [r for r in inside if rx.search(flat(r["text"]))]
    return len(hit), len({r["day"] for r in hit}), (b - a).days + 1, len(inside)


def _claims(text: str, sources) -> list:
    """Числа в тексте, которых нет в словах самого человека: число, «every» или «almost»."""
    out = []
    for rx, n in _COUNTS:
        for m in rx.finditer(text):
            if _in(m.group(0), sources):
                continue
            word = m.groupdict().get("n") or m.groupdict().get("f")
            out.append(n if word is None else int(word) if word.isdigit() else _NUMBERS.get(word.lower(), -1))
        text = rx.sub(" ", text)  # «почти каждый день» — не ещё и «каждый день»
    return out


def _counted(claim, marks: Marks, rows) -> bool:
    for what, said, since, until in marks.counts:
        got = measure(what, since, until, rows)
        if got is None:
            continue
        hits, days, span, _ = got
        if said not in (hits, days):
            continue
        if claim == "every" and days >= EVERY * span or claim == "almost" and days >= ALMOST * span or claim == "some" and hits >= 2 or claim == said:
            return True
    return False


def check(text: str, marks: Marks, sources: dict[int, str], rows, stems, least: int = 1) -> str | None:
    """`sources` — записи повода {номер: текст}; `rows` — все записи человека для пересчёта; `stems` — `value.stems`; `least` — от скольких
    случаев о повторе вообще говорят."""
    claims = _claims(text, sources.values())
    if any(isinstance(c, int) and 0 < c < least for c in claims):
        return "few"
    if not marks.refs and claims and any(what == NIGHT for what, *_ in marks.counts):  # опора — сами посчитанные ночи: записей о них в поводе нет
        return None if all(_counted(c, marks, rows) for c in claims) else "miscounted"
    if not marks.refs or not all(i in sources and quoted(q, sources[i]) for i, q in marks.refs):
        return "ungrounded"
    if not stems(text) & set().union(*(stems(q) for _, q in marks.refs)):
        return "generic"
    if any(not _in(m.group("q"), sources.values()) for m in _SAID.finditer(text)):
        return "misquoted"
    return None if all(_counted(c, marks, rows) for c in claims) else "miscounted"


def about(text: str, matter: str, source: str, stems, named: bool = False) -> str | None:
    """Текст о поводе, который назвал сервер (LOG-93): есть ли в нём слово самого дела, и нет ли чисел и цитат, которых в записи нет.
    `named` — дело названо другими словами."""
    if not named and not stems(text) & stems(matter):
        return "generic"
    if any(not _in(m.group("q"), [source]) for m in _SAID.finditer(text)):
        return "misquoted"
    return "miscounted" if _claims(text, [source]) else None
