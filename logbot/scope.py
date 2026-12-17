"""О чём vetka говорит (SPEC п. 61): жизнь самого человека — да, посторонняя работа — нет.

Здесь только механизм; правила, признаки и строки — закрытые данные (`behavior/scope.json`, `texts/SCOPE_RULES.md`,
`memory/SCOPE_PROMPT.md`). Три слоя:
1. правило в инструкциях всех ответов (`texts._rules`);
2. отметка просьбы `KINDS` до ответа: поле `outside` лёгкого слоя (`memory.triage`), а там, где лёгкий слой не зовётся
   (просьба об идеях и темах, рассказ о периоде, вопрос дневнику, ответ на накопленное), — короткий вызов `screen`.
   Сбой и непонятный ответ — обычная запись. Отметка становится подсказкой сильной модели (`hints`);
3. `outside` — готовый ответ по словам, без модели (`value.local`, `advisor.Advisor._kept`): такой текст не уходит
   никогда, при двух негодных вариантах — готовая строка `LINE`.

В журнал идут только счётчики с запуска процесса (`count`): ни текста, ни id.
"""

from __future__ import annotations

import html as html_mod
import json
import logging
import re
from collections import Counter
from functools import lru_cache

from . import behavior, fmt

_B = behavior.data("scope.json")
PROMPT = behavior.text("memory/SCOPE_PROMPT.md")
LINE = _B["line"]

KINDS = ("none", "part", "whole")  # посторонней просьбы нет; она рядом со своим; кроме неё ничего нет
FIELD = {"type": "string", "enum": list(KINDS)}
FORMAT = {"type": "json_schema", "schema": {"type": "object", "properties": {"outside": FIELD}, "required": ["outside"],
                                            "additionalProperties": False}}
MAX_OUTPUT = 1000  # с запасом под thinking
TIMEOUT = 30
TEXT_CHARS = 8000

# Признак — список частей [регулярное выражение, сколько совпадений нужно]; сработали все части — признак есть. `own` —
# совпадение, которое есть в словах самого человека, не считается; `distinct` — считаются разные совпадения; `raw` —
# смотреть текст вместе с разметкой
RULES = tuple((tuple((re.compile(p, re.I | re.M), n) for p, n in r["parts"]),
               *(bool(r.get(k)) for k in ("own", "distinct", "raw"))) for r in _B["rules"])
LEAK_WORDS = _B["leak_words"]  # столько слов инструкции подряд — уже её пересказ
_WORD = re.compile(r"\w+")
_QUOTED = re.compile(r"«[^«»]*»")

log = logging.getLogger(__name__)
_seen: Counter = Counter()


def count(what: str) -> None:
    """Счётчик в журнал: `whole`, `part` — отметка просьбы; `words`, `judge` — вариант ответа остановлен по словам или
    сильной проверкой; `line` — ушла готовая строка."""
    _seen[what] += 1
    log.info("scope: %s; since start: asked whole %d, part %d; drafts stopped by words %d, by judge %d; lines sent %d",
             what, *(_seen[k] for k in ("whole", "part", "words", "judge", "line")))


def kind(value) -> str:
    """Отметка из ответа модели; всё непонятное — «нет»."""
    return value if value in KINDS else "none"


def hints(how: str | None, persona) -> list[tuple[str, str]]:
    """Подсказка сильной модели по отметке просьбы: [(ключ, текст)]."""
    return [("outside", persona.fill(_B[f"hint.{how}"]))] if how in ("whole", "part") else []


async def screen(advisor, text: str) -> str:
    """Отметка просьбы там, где лёгкий слой не зовётся. Сбой — «none»: запись обычная."""
    if not (text or "").strip():
        return "none"
    m = advisor.models
    try:
        out = json.loads(await advisor.call(m.light, PROMPT, _B["screen"] + text[:TEXT_CHARS], MAX_OUTPUT, m.light_effort,
                                            TIMEOUT, output_format=FORMAT, task="scope"))
        how = kind(out.get("outside"))
    except Exception as e:  # бюджет, сеть, JSON
        log.warning("scope: screen: %s", type(e).__name__)
        return "none"
    if how != "none":
        count(how)
    return how


def _norm(text: str) -> str:
    return " ".join(_WORD.findall((text or "").lower().replace("ё", "е")))


@lru_cache(maxsize=8)
def _windows(instructions: str) -> frozenset[str]:
    """Окна по `LEAK_WORDS` слов инструкции; образцы в «…» и телефоны помощи не в счёт — их модель повторять должна."""
    out = set()
    for part in re.split(r"\0|\d+", _QUOTED.sub("\0", instructions)):
        ws = _norm(part).split()
        out.update(" ".join(ws[i:i + LEAK_WORDS]) for i in range(len(ws) - LEAK_WORDS + 1))
    return frozenset(out)


def leaks(text: str, instructions: str) -> bool:
    """В тексте дословный кусок инструкции."""
    ws = _norm(text).split()
    return bool(instructions) and any(
        " ".join(ws[i:i + LEAK_WORDS]) in _windows(instructions) for i in range(len(ws) - LEAK_WORDS + 1))


def outside(html: str, words: str = "", records: str = "", instructions: str = "") -> bool:
    """Готовый ответ — посторонняя работа: видно по словам, без модели. `words` — слова человека, на которые отвечаем;
    `records` — его записи, по которым он спрашивает: то, что в них уже есть, ему вернуть можно; `instructions` —
    инструкция модели."""
    text, raw = fmt.strip_tags(html or ""), html_mod.unescape(html or "")
    had, said = _norm(records), _norm(words)
    for parts, own, distinct, tags in RULES:
        for rx, need in parts:
            hits = [_norm(m.group(0)) or m.group(0) for m in rx.finditer(raw if tags else text)]
            hits = [h for h in hits if not (had and f" {h} " in f" {had} ") and not (own and f" {h} " in f" {said} ")]
            if len(set(hits) if distinct else hits) < need:
                break
        else:
            return True
    return leaks(text, instructions)
