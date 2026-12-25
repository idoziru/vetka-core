"""Готовые вопросы первой: то, что уходит, когда по записям сказать нечего (решения владельца 16.12 и 18.12.2026, SPEC п. 60, 66).

Тексты заранее написаны и проверены, лежат в закрытом `behavior/stock.json` и в зеркало не попадают. Советов, пожеланий и «можно не…» здесь
нет: остались только вопросы. Здесь — только выбор:
- `shortlist` (пока копилка поводов мала — только вопросы, чьи ответы в неё годятся) без модели отбирает до `PAGE * PAGES` вопросов на знакомство (`TEXTS`): только в спокойные дни, один человеку — один раз (`used`,
  `state.proactive.stock`);
- `choose` показывает лёгкой модели последние записи и первый десяток: она берёт один или отказывается от всех, тогда — второй десяток;
- `warm` — вопрос без модели о самом человеке (`WARM`): в трудные дни, после сбоя и когда остальное кончилось. Подряд — вопросы разного вида, тот же
  текст возвращается не раньше чем через `AGAIN` дня. Про сон, еду, отдых и воздух — только если он сам писал об этом в недавних записях (LOG-93).

Порядок вопросов: состояние и тема по словам недавних записей; при равных очках он у каждого человека свой (`seed`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field

from . import behavior, value
from .value import _split

_B = behavior.data("stock.json")
PROMPT = behavior.text("memory/STOCK_PROMPT.md")
TEXTS = tuple(_B["STOCK"])
WARM = tuple(_B["WARM"])
_BODY = _B["body"]
_TOPIC = {k: re.compile(rf"\b(?:{v})", re.I) for k, v in _B["TOPIC_WORDS"].items()}
_ABOUT = {k: re.compile(rf"\b(?:{v})", re.I) for k, v in _B["BODY_WORDS"].items()}
_ASK = {k: re.compile(rf"\b(?:{v}|{_B['ASK_WORDS'].get(k) or v})", re.I) for k, v in _B["BODY_WORDS"].items()}  # как об этом спрашивают
_WITH = re.compile(rf"\b(?:{_B['WITH']})", re.I)
_OTHERS = re.compile(rf"\b(?:{_B['OTHERS']})\b", re.I)
_STATE = {k: re.compile(rf"\b(?:{v})", re.I) for k, v in _B["STATE_WORDS"].items()}
MORNING_UNTIL, EVENING_FROM = 12, 18
KINDS = ("how", "self", "body", "open")  # о самочувствии; о дне и силах; сон, еда, отдых и воздух; приглашение рассказать. Порядок — с чего начинаем
FEW_HOOKS = 5  # тем в копилке (`hooks`) меньше — сначала вопросы, чьи ответы в неё годятся (`bank`)
AGAIN = 4  # дня: раньше тот же вопрос о самом человеке не повторяется
PAGE, PAGES = 10, 2  # сколько текстов модель видит за раз и сколько раз её спрашиваем
ENTRIES, ENTRY_CHARS = 5, 600
MAX_OUTPUT, TIMEOUT = 4000, 45  # с запасом под размышления модели
FORMAT = {"type": "json_schema", "schema": {
    "type": "object", "properties": {"note": {"type": "string"}, "pick": {"type": "string"}},
    "required": ["note", "pick"], "additionalProperties": False}}

log = logging.getLogger(__name__)


@dataclass
class Person:
    """Что о человеке известно сейчас: по нему и выбирается сообщение."""
    hour: int
    hard: bool = False  # осторожный тон
    trouble: bool = False  # в последних записях трудность: не до знакомства
    known: bool = False  # у человека есть записи: общих вопросов о самочувствии и силах ему не задаём (LOG-90 п. 5)
    few: bool = False  # в копилке поводов мало (LOG-93)
    texts: list[str] = field(default_factory=list)  # недавние записи
    today: list[str] = field(default_factory=list)  # из них сегодняшние
    seed: str = ""


def text(item: dict, guest: bool) -> str:
    """Сообщение для гостя — на «вы», для владельца — на «ты», если эти варианты различаются."""
    return item["text"] if guest or not item["ty"] else item["ty"]


def part(hour: int) -> str:
    return "morning" if hour < MORNING_UNTIL else "evening" if hour >= EVENING_FROM else "day"


def _seen(words: dict, texts: list[str]) -> set[str]:
    return {k for k, r in words.items() if any(r.search(t or "") for t in texts)}


def fits(item: dict, who: Person) -> bool:
    """Вопрос на знакомство — только в спокойный день и в своё время суток."""
    return not who.hard and not who.trouble and item["time"] in ("any", part(who.hour))


def score(item: dict, states: set[str], topics: set[str]) -> int:
    return (2 if item["topic"] in topics else 0) - (2 if item["state"] == "calm" and states else 0)


def shortlist(who: Person, used: list[str], ok=lambda text: True) -> list[dict]:
    """Подходящие вопросы, лучшие раньше. `used` — что уже уходило; `ok` — последняя проверка текста."""
    states, topics = _seen(_STATE, who.texts), _seen(_TOPIC, who.texts)
    pool = [x for x in TEXTS if x["id"] not in used and fits(x, who) and ok(x["text"])]
    pool = who.few and [x for x in pool if x.get("bank")] or pool
    return sorted(pool, key=lambda x: (score(x, states, topics), _mix(who, x)), reverse=True)[:PAGE * PAGES]


def _mix(who: Person, item: dict) -> str:
    return hashlib.sha256((who.seed + item["id"]).encode()).hexdigest()


def _body(who: Person, rows, page: list[dict], guest: bool, wishes: str = "") -> str:
    said = "\n\n".join(f"{r['day']} {r['time']}\n{r['text'].strip()[:ENTRY_CHARS]}" for r in rows[-ENTRIES:])
    return (_BODY["hour"].format(hour=who.hour) + wishes + _BODY["entries"] + (said or _BODY["none"]) + _BODY["texts"]
            + "\n".join(f"{x['id']}: {text(x, guest)}" for x in page))


async def choose(advisor, items: list[dict], who: Person, rows) -> dict | None:
    """Какое из сообщений к месту сейчас, решает лёгкая модель по последним записям `rows`. None — никакое или модель не ответила."""
    from .memory import style_block  # поздний импорт: memory тянет value и helps

    m, guest = advisor.models, advisor.persona.guest
    wishes = style_block(advisor.db)
    wishes = wishes and wishes + "\n\n"
    for i in range(0, min(len(items), PAGE * PAGES), PAGE):
        page = items[i:i + PAGE]
        try:
            out = json.loads(await advisor.call(m.light, PROMPT, advisor.persona.fill(_body(who, rows, page, guest, wishes)), MAX_OUTPUT,
                                                m.light_effort, TIMEOUT, output_format=FORMAT, task="stock"))
            pick = out["pick"]
        except Exception as e:  # бюджет, сеть, JSON: обойдёмся простым сообщением
            log.warning("stock: pick: %s", type(e).__name__)
            return None
        item = next((x for x in page if x["id"] == pick), None)
        if item is not None:
            return item
    return None


def warm(who: Person, used: list[str], recent: list[str] | tuple = ()) -> dict:
    """Вопрос без модели о самом человеке. `recent` — тексты сообщений первой за последние `AGAIN` дня, новые раньше (пустой первый — вчера не
    писали). Не бывает ни недавнего текста, ни вопроса того же вида, что вчерашний; вид и текст, которых дольше не было, — раньше.
    Отказать не может: день пустым не остаётся."""
    last = {i: n for n, i in enumerate(used)}
    kind = {k: max([last.get(x["id"], -1) for x in WARM if x["kind"] == k], default=-1) for k in KINDS}
    said, before = {value.plain(t).strip() for t in recent if t}, recent[0] if recent else ""
    asked = next((x["kind"] for x in WARM if before and value.plain(before).strip() in _both(x)), None)
    about = _own(who.texts) - (_own(who.today) & {"sleep"})  # как спал, он сегодня уже написал
    timely = [x for x in WARM if _timely(x, part(who.hour)) and (x["about"] in about if x["kind"] == "body" else x["kind"] == "open" or not who.known)]
    other = [x for x in timely if x["kind"] != asked and not value.same_ask(x["text"], before)]
    pool = [x for x in other if not _both(x) & said] or [x for x in timely if not _both(x) & said] or other or timely
    return min(pool, key=lambda x: (kind[x["kind"]], KINDS.index(x["kind"]), last.get(x["id"], -1), _mix(who, x)))


def his_words(said: str) -> bool:
    """Готовый вопрос, который уходит только по словам самого человека (сон, еда, отдых, воздух)."""
    return any(t and t in value.plain(said) for x in WARM if x["kind"] == "body" for t in _both(x))


def _timely(item: dict, now: str) -> bool:
    time = item.get("time", "any")  # `later` — днём и вечером, `early` — утром и днём
    return time in ("any", now) or time == "later" and now != "morning" or time == "early" and now != "evening"


def _his(text: str) -> list[str]:
    return [s for s in _split(text or "") if not value.kin(s) and not _OTHERS.search(s)]


def _own(texts: list[str]) -> set[str]:
    """О чём из сна, еды, отдыха и воздуха он сам писал. Фраза, где назван кто-то ещё, не в счёт: спал или ел мог не он."""
    said = [s for t in texts for s in _his(t)]
    return {k for k, r in _ABOUT.items() if any(r.search(s) for s in said)}


def uninvited(text: str, texts: list[str]) -> bool:
    """Спрашивает ли текст человека о сне, еде, отдыхе или воздухе, когда сам он об этом не писал (LOG-93). Устал — спросить об отдыхе и сне можно."""
    own = _own(texts)
    if any(_STATE["tired"].search(s) for t in texts for s in _his(t)):
        own |= {"rest", "sleep"}
    alone = _WITH.sub(lambda m: " " if value.kin(m[0]) or _OTHERS.search(m[0]) else m[0], value.plain(text))  # «поесть с мамой» — о нём, «мама поела» — нет
    asked = [s for s in _his(alone) if "?" in s]
    return any(r.search(s) for k, r in _ASK.items() if k not in own for s in asked)


def _both(item: dict) -> set[str]:
    return {value.plain(t).strip() for t in (item["text"], item["ty"]) if t}
