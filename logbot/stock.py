"""Запас готовых сообщений первой: то, что уходит, когда по записям сказать нечего (решение владельца 16.12.2026, SPEC п. 60).

Тексты заранее написаны и проверены, лежат в закрытом `behavior/stock.json` и в зеркало не попадают. Здесь — только выбор, в два шага:
- `shortlist` без модели отбирает до `PAGE * PAGES` подходящих, лучшие раньше. Одному человеку один текст второй раз не уходит
  (`used`, `state.proactive.stock`);
- `choose` показывает лёгкой модели последние записи и первый десяток: она берёт один или отказывается от всех, тогда — второй десяток.
Ни один не к месту, модель не ответила или в записях свежая новость — `warm`: простое тёплое сообщение без модели (`WARM`). Эти повторяются,
давние раньше, и кончиться не могут.

Отбор жёсткий: в тяжёлое время — только `hard`, замолчавшему — только `silent`, вопрос — только в очередь вопроса, своё время суток.
Дальше — очки: состояние и тема по словам недавних записей, другой вид пользы, чем в прошлых сообщениях из запаса. При равных очках порядок у
каждого человека свой (`seed`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field

from . import behavior

_B = behavior.data("stock.json")
PROMPT = behavior.text("memory/STOCK_PROMPT.md")
TEXTS = tuple(_B["STOCK"])
WARM = tuple(_B["WARM"])
_BODY = _B["body"]
_TOPIC = {k: re.compile(rf"\b(?:{v})", re.I) for k, v in _B["TOPIC_WORDS"].items()}
_STATE = {k: re.compile(rf"\b(?:{v})", re.I) for k, v in _B["STATE_WORDS"].items()}
LOW = ("anxious", "tired", "sad")  # состояния, о которых сообщение уместно, только если оно видно по записям
MORNING_UNTIL, EVENING_FROM = 12, 18
KIND_BACK = 2  # вид пользы стольких последних сообщений из запаса не повторяется, пока есть другой
PAGE, PAGES = 10, 2  # сколько текстов модель видит за раз и сколько раз её спрашиваем
ENTRIES, ENTRY_CHARS = 5, 600
MAX_OUTPUT, TIMEOUT = 1000, 45
FORMAT = {"type": "json_schema", "schema": {
    "type": "object", "properties": {"note": {"type": "string"}, "pick": {"type": "string"}},
    "required": ["note", "pick"], "additionalProperties": False}}

log = logging.getLogger(__name__)


@dataclass
class Person:
    """Что о человеке известно сейчас: по нему и выбирается сообщение."""
    hour: int
    hard: bool = False  # тяжёлое время
    trouble: bool = False  # в последних записях трудность или недавно было тяжёлое: не до игр
    silent: bool = False  # человек молчит
    ask: bool = False  # подошла очередь вопроса
    texts: list[str] = field(default_factory=list)  # недавние записи
    seed: str = ""


def _by_id(i: str) -> dict | None:
    return next((x for x in TEXTS if x["id"] == i), None)


def text(item: dict, guest: bool) -> str:
    """Сообщение для гостя — на «вы», для владельца — на «ты», если эти варианты различаются."""
    return item["text"] if guest or not item["ty"] else item["ty"]


def part(hour: int) -> str:
    return "morning" if hour < MORNING_UNTIL else "evening" if hour >= EVENING_FROM else "day"


def _seen(words: dict, texts: list[str]) -> set[str]:
    return {k for k, r in words.items() if any(r.search(t or "") for t in texts)}


def _allowed(item: dict, who: Person) -> bool:
    return (item["hard"] or not who.hard) and (item["silent"] or not who.silent) and item["time"] in ("any", part(who.hour))


def fits(item: dict, who: Person) -> bool:
    return (_allowed(item, who) and (item["kind"] != "joy" or who.ask)
            and not (who.trouble and (item["kind"] == "joy" or item["state"] == "calm")))


def score(item: dict, who: Person, states: set[str], topics: set[str], kinds: list[str]) -> int:
    state, topic = item["state"], item["topic"]
    n = 3 if state in states else 1 if state == "any" else -3 if state in LOW and not who.hard else 0
    n += 2 if topic in topics else 1 if topic == "any" else 0
    if item["kind"] == "rest" and not who.hard and not who.trouble and not states:
        n -= 2  # отдых без повода — после остального
    if who.trouble and item["hard"]:
        n += 3
    if state == "calm" and states:
        n -= 2
    return n - (4 if item["kind"] in kinds and not who.hard and not who.trouble else 0)  # в трудное время тихое важнее разного


def shortlist(who: Person, used: list[str], ok=lambda text: True) -> list[dict]:
    """Подходящие сообщения, лучшие раньше. `used` — что уже уходило, старые раньше; `ok` — последняя проверка текста."""
    texts = [] if who.silent else who.texts  # записи замолчавшего старые: о состоянии сейчас они не говорят
    states, topics = _seen(_STATE, texts), _seen(_TOPIC, texts)
    kinds = [x["kind"] for x in map(_by_id, used) if x][-KIND_BACK:]
    pool = [x for x in TEXTS if x["id"] not in used and fits(x, who) and ok(x["text"])]
    return sorted(pool, key=lambda x: (score(x, who, states, topics, kinds), _mix(who, x)), reverse=True)[:PAGE * PAGES]


def _mix(who: Person, item: dict) -> str:
    return hashlib.sha256((who.seed + item["id"]).encode()).hexdigest()


def _body(who: Person, rows, page: list[dict], guest: bool) -> str:
    said = "\n\n".join(f"{r['day']} {r['time']}\n{r['text'].strip()[:ENTRY_CHARS]}" for r in rows[-ENTRIES:])
    return (_BODY["hour"].format(hour=who.hour) + (_BODY["hard"] if who.hard else "") + (_BODY["silent"] if who.silent else "")
            + _BODY["entries"] + (said or _BODY["none"]) + _BODY["texts"]
            + "\n".join(f"{x['id']}: {text(x, guest)}" for x in page))


async def choose(advisor, items: list[dict], who: Person, rows) -> dict | None:
    """Какое из сообщений к месту сейчас, решает лёгкая модель по последним записям `rows`. None — никакое или модель не ответила."""
    m, guest = advisor.models, advisor.persona.guest
    for i in range(0, min(len(items), PAGE * PAGES), PAGE):
        page = items[i:i + PAGE]
        try:
            out = json.loads(await advisor.call(m.light, PROMPT, advisor.persona.fill(_body(who, rows, page, guest)), MAX_OUTPUT,
                                                m.light_effort, TIMEOUT, output_format=FORMAT, task="stock"))
            pick = out["pick"]
        except Exception as e:  # бюджет, сеть, JSON: обойдёмся простым сообщением
            log.warning("stock: pick: %s", type(e).__name__)
            return None
        item = next((x for x in page if x["id"] == pick), None)
        if item is not None:
            return item
    return None


def warm(who: Person, used: list[str], news: dict | None = None) -> dict:
    """Простое сообщение без модели: о свежей новости `news` (`{"kind", "quote"}`) или само по себе. Вопрос — в его очередь.
    Дольше всего не уходившее — первым. Отказать не может: день пустым не остаётся."""
    if news is not None:
        kind = ("ask_" if who.ask else "") + news["kind"]
    else:
        kind = "ask" if who.ask and not who.silent else "say"
    pool = [x for x in WARM if x["kind"] == kind and _allowed(x, who)]
    last = {i: n for n, i in enumerate(used)}
    item = min(pool, key=lambda x: (last.get(x["id"], -1), _mix(who, x)))
    return item if news is None else {**item, **{k: item[k].replace("{quote}", news["quote"]) for k in ("text", "ty")}}
