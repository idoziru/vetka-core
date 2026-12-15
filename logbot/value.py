"""Проверка пользы перед отправкой (LOG-58): вычеркнуть слова человека — осталось ли новое и полезное, и подошло бы это
кому угодно.

Два слоя. Местный (`local`, без модели) ловит то, что видно по словам: пересказ (много значимых слов записи в ответе),
вопрос там, где он не разрешён, лишнюю длину, совет, который человеку уже не помог; у сообщений первой — ещё и манеру
(`_manner`): событие без слов о событии, план без обращения к человеку, оговорку об исходе, начало и обороты из недавних
сообщений, инструкцию к тому, что и так хорошо, аналитический язык. Образцы слов — данные (`proactive.json`, `CHECK`).
Лёгкая модель (`judge`) решает по смыслу.
Не прошло — одна попытка переписать с названной причиной, снова нет — вызывающий молчит (`improve` → None).
Сообщение первой вместо второго вызова несёт сразу два варианта (`choose`): проверка у каждого та же, а платим за один вызов.

Ещё правила по прочитанным лентам: справка о мире — редко и только если она что-то даёт именно ему (`Rules.fact_ok`, поле
`fact` у лёгкой модели, явные — по словам); тема, о которой первой писали уже дважды без новой записи о ней, — нет
(`Rules.worn`); о том, что человек сам убрал или отложил, и после признания вины — без расспросов (`put_away`, `admits`).
Лишний вопрос сначала просто вычёркивается (`trimmed`): без него текст часто годится, второй вызов не нужен.

Обычный ответ в разговоре (`reply=True`) проверяется щадяще: короткий (`SHORT_REPLY` знаков) без пересказа проходит без
вызова модели — это вопрос или поддержка, задержки и цены нет. Сбой проверки ответ не задерживает: текст считается годным.
Кризис и острое состояние сюда не приходят вовсе (решают `echo`, `jobs`). Ответов человека проверка и переписывание не
тратят, цена вызовов идёт в его $-расход. В журнал — только вид и причина кодом.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Callable

from . import behavior, fmt, helps

_B = behavior.data("memory.json")
_STOP = frozenset(behavior.data("voice_eval.json")["_STOP"])
PROMPT = behavior.text("memory/JUDGE_PROMPT.md")

_FIX = behavior.data("advisor.json")
_C = behavior.data("proactive.json")["CHECK"]
_RE = {k: re.compile(v, re.I) for k, v in _C.items() if isinstance(v, str)}
_TURNS = tuple(re.compile(t, re.I) for t in _C["turns"])
_NOT_VERB = re.compile(rf"(?:{_C['not_verbs']})", re.I)
_THEN = re.compile(r"\bесли\b[^.!?]*?, то ([^.!?:;,]+)", re.I)
_INFINITIVE = re.compile(r"\w{2,}(?:ть|ти|чь|ться|тись|чься)", re.I)
_QUOTED = re.compile(r"«[^«»]*»|\"[^\"]*\"|“[^“”]*”")

log = logging.getLogger(__name__)

RETELL_SHARED = 5  # значимых слов человека в ответе не меньше стольких
RETELL_SHARE = 0.5  # и столько же от значимых слов самого ответа: остального почти нет
SHORT_REPLY = 160  # короткий ответ в разговоре — вопрос или поддержка
JUDGE_MAX_OUTPUT = 1500
JUDGE_TIMEOUT = 30
ENTRY_CHARS = 4000
MAX_CHARS = {"week1": 900, "chapter": 1900, "portrait": 900}  # с запасом к длине из задания
MAX_CHARS_DEFAULT = 480
OWN_FORM = ("event", "return", "week1")  # вопрос о событии или прежнем переживании и письмо недели строятся по-своему: начало с прошлыми не сверяется

TRIM = ("question", "away", "blame")  # лишний здесь только вопрос: вычёркиваем его, остальное проверяем как обычно
TRIM_MIN = 40  # знаков без вопроса, чтобы остаток был сообщением
FACTS = ("none", "his", "aside", "doubtful")  # справка о мире: нет, помогает ему, просто интересная, сомнительная
_SPLIT = re.compile(r"^\s*={3,}\s*$", re.M)

SCHEMA = {
    "type": "object",
    "properties": {"left": {"type": "string"}, "retell": {"type": "boolean"}, "useful": {"type": "boolean"},
                   "generic": {"type": "boolean"}, "fact": {"type": "string", "enum": list(FACTS)}},
    "required": ["left", "retell", "useful", "generic", "fact"],
    "additionalProperties": False,
}
FORMAT = {"type": "json_schema", "schema": SCHEMA}
_WORD = re.compile(r"[а-яa-z0-9]+")


@dataclass
class Rules:
    """Что проверять у этого сообщения: вид, слова человека, можно ли вопрос, что ему уже не помогло."""
    kind: str
    entries: list[str] | str
    ask_ok: bool = True
    reply: bool = False  # обычный ответ в разговоре, а не сообщение первой
    refused: tuple[str, ...] = ()
    recent: tuple[str, ...] = ()  # недавние сообщения первой: их начало и обороты не повторяются
    calm: bool = False  # у человека всё хорошо: совет не к чему
    topic: str = ""  # событие, о котором это сообщение
    heirs: bool = False  # передача близким включена: о них как о читателях говорить можно
    fact_ok: bool = True  # справка о мире сейчас возможна (у первой — не чаще раза в две недели)
    worn: Callable[[str], bool] | None = None  # сообщение о теме, о которой первой уже писали дважды без ответа
    fact: bool = False  # результат проверки: в одобренном тексте есть справка


def fix_hint(why: str, text: str, first: bool = False) -> str:
    """Подсказка второй попытки: чем не годился прошлый вариант и сам этот вариант. `first` — сообщение первой: можно
    и промолчать; на слова человека отвечают всегда."""
    out = _FIX["HINT_REWRITE"].format(why=_FIX["WHY"].get(why, why), text=text)
    return f"{out} {_FIX['HINT_REWRITE_SKIP']}" if first else out


def skipped(html: str | None) -> bool:
    """Модель ответила служебным «нечего сказать» или пусто: такой текст человеку не уходит."""
    text = plain(html or "").rstrip(".").strip()
    return not text or text.upper() == "SKIP"


def stems(text: str) -> set[str]:
    low = (text or "").lower().replace("ё", "е")
    return {w[:5] for w in _WORD.findall(low) if len(w) >= 4 and w not in _STOP}


def plain(html: str) -> str:
    """Текст без разметки и без цитат сервера: цитата с датой — не пересказ."""
    html = re.sub(r"<blockquote>.*?</blockquote>", " ", html or "", flags=re.S)
    return fmt.strip_tags(fmt.sanitize(html)).strip()


def retells(text: str, entries: list[str] | str) -> bool:
    """Больше половины значимых слов сообщения — из одной записи человека."""
    mine = stems(text)
    for entry in [entries] if isinstance(entries, str) else entries:
        shared = mine & stems(entry)
        if len(shared) >= RETELL_SHARED and len(shared) >= RETELL_SHARE * len(mine):
            return True
    return False


def asks(text: str) -> bool:
    """Сообщение заканчивается вопросом: «?» в последнем предложении."""
    return bool(re.search(r"\?[\s»\"”)…!.]*$", plain(text)))


_BLOCKQUOTE = re.compile(r"(<blockquote[^>]*>.*?</blockquote>)", re.S)


def readers(html: str) -> bool:
    """Сказано ли, что записи прочтут близкие или что они останутся после человека. Цитаты его слов не в счёт."""
    return bool(_RE["readers"].search(plain(html)))


def without_readers(html: str) -> str:
    """Текст без предложений о близких как о читателях; цитаты и остальное — как были."""
    if not readers(html):
        return html
    out = []
    for block in _BLOCKQUOTE.split(html):
        if not _BLOCKQUOTE.fullmatch(block):
            lines = [" ".join(s for s in re.split(r"(?<=[.!?…])[ \t]+", line) if not readers(s)) for line in block.split("\n")]
            block = re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
        out.append(block)
    return "".join(out).strip()


def without_questions(html: str) -> str:
    """Текст без вопросительных предложений; цитаты — как были."""
    out = []
    for block in _BLOCKQUOTE.split(html or ""):
        if not _BLOCKQUOTE.fullmatch(block):
            block = "\n".join(" ".join(s for s in re.split(r"(?<=[.!?…])[ \t]+", line) if "?" not in plain(s))
                              for line in block.split("\n"))
        out.append(block)
    return re.sub(r"\n{3,}", "\n\n", "".join(out)).strip()


def thinks(html: str) -> bool:
    """Модель рассуждает о самом тексте вслух («Хм, лучше без цитаты») или оставила разметку вариантов: человеку это не уходит."""
    return bool(_RE["talk"].search(plain(html)))


def hazard(text: str) -> bool:
    """В записи опасное для жизни или здоровья: дымит печь, пахнет газом, боль в груди."""
    return bool(_RE["hazard"].search(text or ""))


def put_away(text: str) -> str:
    """Что человек сам убрал, отложил или не стал открывать: предложение с этим жестом и предложение перед ним. Нет — ""."""
    parts = re.split(r"(?<=[.!?…])\s+", (text or "").strip())
    return "\n".join(" ".join(parts[max(0, i - 1):i + 1]) for i, s in enumerate(parts) if _RE["away"].search(s))


def closed(text: str) -> bool:
    """Запись о том, что закончилось: бывший муж, развод, расставание."""
    return bool(_RE["closed"].search(text or ""))


def admits(text: str) -> bool:
    """Человек признаёт свою вину: отмахнулся, сорвался, накричал, «зря я»."""
    return bool(_RE["blame"].search(text or ""))


def _pries(text: str) -> bool:
    """Есть вопрос, который не предложение помочь («Хотите, подберём слова?»)."""
    return any("?" in s and not _RE["offer"].search(s) for s in re.split(r"(?<=[.!?…])\s+", text))


def names(text: str) -> set[str]:
    """Имена, места и названия: слова с большой буквы не в начале предложения, без последней гласной."""
    out = set()
    for m in re.finditer(r"(?<![.!?…:\n])[ («\"„]([А-ЯЁ][а-яё]{2,}|[А-ЯЁ]{2,})\b", text or ""):
        before = text[:m.start() + 1].rstrip(" («\"„")
        if before and before[-1] not in ".!?…:\n":
            word = m.group(1).lower().replace("ё", "е")
            out.add(re.sub(r"(?<=[аеи])ем$|[аяоеыиуюьй]$", "", word) if len(word) > 2 else word)  # «Сергеем» — «Сергей»
    return {n for n in out if not any(n != k and n.startswith(k) for k in out)}


_ENDING = r"(?:[аяоеыиуюйь]|[оеь]й|[оеа]м|ям|ью|ами|ями|ах|ях|[ео]го|[ео]му|(?:ин|ов|ев)(?:[аыоу]|о[йм]|ы[мх]|ого|ому)?)?"


def named(text: str, name: str) -> bool:
    """Есть ли в тексте это имя (основа из `names`) в любом падеже; с большой буквы, чтобы «ан» от «Аня» не нашлось в «анкете»."""
    stem = re.escape(name[:1].upper() + name[1:])
    return bool(re.search(rf"(?<!\w)(?:{stem}{_ENDING}|{re.escape(name.upper())})(?!\w)", (text or "").replace("ё", "е").replace("Ё", "Е")))


def bare_plan(text: str) -> bool:
    """План «если — то», где вместо обращения к человеку стоит голое действие."""
    for m in _THEN.finditer(_QUOTED.sub(" ", text)):
        for word in re.findall(r"\w+", m.group(1)):
            if _RE["address"].fullmatch(word):
                break
            if _INFINITIVE.fullmatch(word) and not _NOT_VERB.fullmatch(word):
                return True
    return False


def start(text: str) -> str:
    """Начало сообщения: первое слово, а если оно короткий предлог — первые два."""
    words = _WORD.findall(text.lower().replace("ё", "е"))
    return " ".join(words[:1 if words and len(words[0]) > 2 else 2])


def repeats(text: str, recent) -> bool:
    """То же начало или тот же приметный оборот, что в недавних сообщениях первой."""
    old = [plain(r) for r in recent]
    return any(start(text) == start(r) for r in old if r) or \
        any(t.search(text) and any(t.search(r) for r in old) for t in _TURNS)


def undated(text: str) -> str:
    """Название события без «завтра» и «завтрашняя»: спрашиваем о нём уже в другой день."""
    out = " ".join(_RE["relative"].sub(" ", text).split()).strip(" ,.")
    return out[:1].upper() + out[1:] if out else text


def about(text: str, topic: str) -> bool:
    """Есть ли в тексте хоть одно значимое слово события (с точностью до окончания)."""
    def words(s: str) -> list[str]:
        return [w for w in _WORD.findall(s.lower().replace("ё", "е")) if len(w) >= 3 and w not in _STOP]

    def same(a: str, b: str) -> bool:
        n = max(3, min(len(a), len(b)) - 2)
        return a[:n] == b[:n]
    return any(same(a, b) for a in words(text) for b in words(topic))


def _manner(text: str, rules: Rules) -> str | None:
    """Манера сообщения первой: код причины или None."""
    if rules.topic and (not about(text, rules.topic) or _RE["advice"].search(text)):
        return "event"
    if bare_plan(text) or any(not _NOT_VERB.fullmatch(m.group(0).split()[-1]) for m in _RE["bare"].finditer(text)):
        return "address"
    if _RE["hedge"].search(text):
        return "hedge"
    if rules.calm and _RE["recipe"].search(_QUOTED.sub(" ", text)):
        return "recipe"
    if _RE["stiff"].search(text) or _RE["dates"].search(text):
        return "stiff"
    if rules.kind not in OWN_FORM and repeats(text, rules.recent):
        return "repeat"
    return None


def _tact(text: str, rules: Rules) -> str | None:
    """О чём не расспрашиваем и что не повторяем: код причины или None."""
    said = [rules.entries] if isinstance(rules.entries, str) else rules.entries
    if rules.reply:
        words = "\n".join(said)
        if put_away(words) and "?" in text:
            return "away"
        return "blame" if admits(words) and _pries(text) else None
    for entry in said:
        gone = put_away(entry)
        if gone and (len(stems(text) & stems(gone)) >= 2 or any(named(text, n) for n in names(gone))):
            return "away"
    if rules.worn is not None and rules.worn(text):
        return "topic"
    rules.fact = bool(_RE["fact"].search(_QUOTED.sub(" ", text)))
    return "fact" if rules.fact and not rules.fact_ok else None


def trimmed(html: str, rules: Rules, tip=None) -> str:
    """Не годится только из-за вопроса — текст без него, если остаток проходит местную проверку; иначе как был."""
    if local(html, rules, tip) not in TRIM:
        return html
    cut = without_questions(html)
    return cut if len(plain(cut)) >= TRIM_MIN and local(cut, rules, tip) is None else html


def drafts(html: str) -> list[str]:
    """Варианты одного ответа модели (между ними строка «===»), без пустых и SKIP."""
    return [d.strip() for d in _SPLIT.split(html or "") if not skipped(d)]


def local(html: str, rules: Rules, tip=None) -> str | None:
    """Код причины или None: видимое по словам, без модели."""
    text = plain(html)
    if not text:
        return "empty"
    if not rules.heirs and readers(html):
        return "readers"
    if thinks(html):
        return "talk"
    said = text + ("\n" + _words(rules.entries) if rules.reply else "")  # в ответе опасное могло быть только в его словах
    if _RE["hazard"].search(said) and not _RE["hazard_ok"].search(text):
        return "unsafe"
    if not rules.reply and not rules.ask_ok and "?" in text:
        return "question"
    why = _tact(text, rules)
    if why:
        return why
    if not rules.reply and len(text) > MAX_CHARS.get(rules.kind, MAX_CHARS_DEFAULT):
        return "long"
    if tip and any(helps.same(tip[0], r) for r in rules.refused):
        return "rejected"
    if not rules.reply:
        why = _manner(text, rules)
        if why:
            return why
    if rules.kind != "week1" and retells(text, rules.entries):
        return "retell"
    return None


def _words(entries: list[str] | str) -> str:
    return (entries if isinstance(entries, str) else "\n\n".join(entries))[-ENTRY_CHARS:]


async def judge(advisor, html: str, rules: Rules, tip=None) -> str | None:
    """Причина, почему сообщение не годится, или None. Лёгкая модель зовётся, только если местная проверка чиста."""
    why = local(html, rules, tip)
    text = plain(html)
    if why or (rules.reply and len(text) <= SHORT_REPLY):
        return why
    m = advisor.models
    body = (_B["judge.kind"].format(kind="reply" if rules.reply else rules.kind) + "\n\n"
            + advisor.persona.fill(_B["judge.entries"])
            + _words(rules.entries) + "\n\n" + advisor.persona.fill(_B["judge.text"]) + text)
    try:
        out = await advisor.call(m.light, PROMPT, body, JUDGE_MAX_OUTPUT, m.light_effort, JUDGE_TIMEOUT,
                                 output_format=FORMAT, task="judge")
        data = json.loads(out)
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except Exception as e:  # бюджет, сеть, JSON: проверка не мешает ответить
        log.warning("value: judge: %s", type(e).__name__)
        return None
    if not rules.reply:
        fact = data.get("fact")
        if fact == "doubtful":
            return "doubt"
        if fact in ("his", "aside"):
            rules.fact = True
        if rules.fact and (not rules.fact_ok or fact == "aside"):
            return "fact"
    if data.get("retell") is True:
        return "retell"
    if data.get("generic") is True:
        return "generic"
    return None if data.get("useful") is not False else "empty"


async def choose(advisor, html: str, rules: Rules) -> tuple[str | None, tuple[str, str] | None, str]:
    """Первый годный вариант сообщения первой (`drafts`) без новых вызовов сильной модели → (текст или None, совет, исход:
    ok | second | <код причины последнего>)."""
    why = "empty"
    for n, draft in enumerate(drafts(html)):
        text, tip = helps.take(draft)
        text = trimmed(text, rules, tip)
        why = await judge(advisor, text, rules, tip)
        if why is None:
            return text, tip, "second" if n else "ok"
        log.info("value: %s: draft %d: %s", rules.kind, n + 1, why)
    return None, None, why


async def improve(advisor, html: str, rules: Rules, rewrite, must: bool = False) \
        -> tuple[str | None, tuple[str, str] | None, str]:
    """Проверить `html`; не годится — один раз `await rewrite(причина, текст)` и проверить снова.
    → (текст без служебной метки или None, совет, исход: ok | rewritten | <код причины>). `must` — ответить надо в любом
    случае (человек обратился сам): вместо молчания — последний вариант, без совета."""
    text, tip = helps.take(html)
    text = trimmed(text, rules, tip)
    why = await judge(advisor, text, rules, tip)
    if why is None:
        return text, tip, "ok"
    log.info("value: %s: %s", rules.kind, why)
    try:
        again = await rewrite(why, plain(text))
    except Exception as e:  # бюджет, модель: второй попытки нет
        log.warning("value: rewrite: %s", type(e).__name__)
        again = None
    if skipped(again):
        return _last(text, why, rules, must), None, why
    text, tip = helps.take(again)
    text = trimmed(text, rules, tip)
    second = await judge(advisor, text, rules, tip)
    if second is None:
        return text, tip, "rewritten"
    log.info("value: %s: again %s", rules.kind, second)
    return _last(text, second, rules, must), None, second


def _last(text: str, why: str, rules: Rules, must: bool) -> str | None:
    """Годного текста так и нет (в том числе когда вторая попытка не удалась): об опасном и вместо расспроса — короткая
    строка без модели, иначе при `must` — последний вариант, без него — молчание."""
    if why == "unsafe" and rules.reply:
        return _C["hazard_line"]
    if why in ("away", "blame") and must:
        return _C["soft_line"]
    return text if must else None
