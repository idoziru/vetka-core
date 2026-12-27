"""Проверка пользы перед отправкой (LOG-58): вычеркнуть слова человека — осталось ли новое и полезное, и подошло бы это
кому угодно.

Два слоя. Местный (`local`, без модели) ловит то, что видно по словам: пересказ (много значимых слов записи в ответе),
вопрос там, где он не разрешён, лишнюю длину, совет, который человеку уже не помог; у сообщений первой — ещё и манеру
(`_manner`): событие без слов о событии, план без обращения к человеку, оговорку об исходе, начало и обороты из недавних
сообщений, инструкцию к тому, что и так хорошо, аналитический язык. Образцы слов — данные (`proactive.json`, `CHECK`).
По смыслу решает сильная модель с правом отказать (`check`, одним вызовом — все варианты сразу; SPEC п. 60).
Не прошло — одна попытка переписать с названной причиной; снова нет — сообщение первой не уходит (`improve` → None), а в
разговоре уходит тот из двух вариантов, у которого причина мягче (`_softest`); опасный и посторонняя работа (`scope`) —
никогда.
Сообщение первой опирается на запись: модель называет её и дословный кусок, сервер сверяет и пересчитывает числа (`grounds`). В осторожном тоне
(`Rules.hard`) — только о самом человеке (`careful`). Сообщение первой обязано что-то дать (SPEC п. 81): проверка называет вид пользы
(`gives`) и, одной фразой, что она меняет для человека (`gain`); назвать нечего — `useless`. Сообщение первой несёт сразу два варианта (`choose`): годного нет — планировщик берёт другой повод, потом готовый вопрос
(`stock`). Без проверки сообщение первой не уходит.

Пересказ в ответе (SPEC п. 82) ловят дважды: по словам (`echoed`) и по смыслу (`retell`); не вышло переписать — он вырезается (`_last`). Прямой вопрос
без ответа — `unanswered`.

Ещё правила по прочитанным лентам: справка о мире — редко и только если она что-то даёт именно ему (`Rules.fact_ok`, поле
`fact` у проверки, явные — по словам); тема, о которой первой писали уже дважды без новой записи о ней, — нет
(`Rules.worn`), и той же мысли второй раз — тоже (`Rules.past`, поле `again`); замолчавшему по записям не пишем вовсе (`proactive.candidates`), а готовые тексты не говорят о молчании (`nags`); о том, что человек сам убрал или отложил, и после признания вины — без расспросов (`put_away`, `admits`).
О больном, о котором сутки нет вестей, ничего не утверждаем: ни где он, ни что с ним (`health`, `outdated`). На рассказ не отвечаем дежурным словом (`dry`).
Лишний вопрос сначала просто вычёркивается (`trimmed`): без него текст часто годится, второй вызов не нужен.

Ответ в разговоре (`reply=True`) проверяется так же, любой длины: короткая фраза тоже может задеть. Сбой проверки ответ не
задерживает: текст считается годным. После «не знаю» вопрос в ответе не проходит без всякой модели (`release`).
Рамка ответа (`Frame`, SPEC п. 62) — что сервер решил о нём заранее по записи: вес (от него длина, а у спокойной записи — ещё и
без совета и вопроса), тяжёлая ли она, можно ли сейчас совет, не злится ли человек на кого-то, поставлен ли возврат. Её видят и автор
текста (подсказки `memory.frame_hints`), и обе проверки: видимое по словам ловит `_framed`, остальное — сильная модель по пометкам.
Обещание вернуться без поставленного возврата вычёркивается (`without_promises`).
Вопрос и зачем он (SPEC п. 79). Проверка догадки («Так ли это?») вычёркивается всегда (`without_verify`). Что vetka обещала за ответ, видно
по самому её сообщению (`owes`): обещанное — в подсказке автору и в пометке проверке (`Rules.owed`), не дано — `owed`. После трёх
сообщений с вопросом подряд новый вопрос с обещанием вычёркивается (`enough`).
Причины из записи не видно (SPEC п. 80) — догадка, оговорка и вопрос, совет в следующем сообщении (`Frame.guess`). «Сужу по одному
сообщению» уходит, только если это правда (`Rules.single`), иначе вычёркивается (`alone`).
Объяснение человеку его самого (SPEC п. 91, `explain`): режим и запрет — в рамке (`Frame.explain`, `Frame.no_explain`). Причины `BARRED` —
абсолютные: такой текст не уходит и после двух неудач, вместо него готовая строка (`explain.line`).
Тяжёлая запись проверяется, как любая; кризис сюда не приходит вовсе (решают `echo`, `jobs`). Ответов человека проверка и переписывание не
тратят, цена вызовов идёт в его $-расход. В журнал — только вид и причина кодом.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Callable

from . import behavior, fmt, grounds, helps, scope, texts
from .openai_api import AdvisorError
from .persona import OWNER

_B = behavior.data("memory.json")
_STOP = frozenset(behavior.data("voice_eval.json")["_STOP"])
PROMPT = behavior.text("memory/CHECK_PROMPT.md").replace("{samples}", texts.SAMPLES)  # те же образцы, что у автора ответа

_FIX = behavior.data("advisor.json")
_C = behavior.data("proactive.json")["CHECK"]
_RE = {k: re.compile(v, re.I) for k, v in _C.items() if isinstance(v, str)}
_TURNS = tuple(re.compile(t, re.I) for t in _C["turns"])
_NOT_VERB = re.compile(rf"(?:{_C['not_verbs']})", re.I)
_THEN = re.compile(r"\bесли\b[^.!?]*?, то ([^.!?:;,]+)", re.I)
_KIN = tuple(re.compile(rf"\b(?:{k})\b", re.I) for k in _C["kin"])
_INFINITIVE = re.compile(r"\w{2,}(?:ть|ти|чь|ться|тись|чься)", re.I)
_QUOTED = re.compile(r"«[^«»]*»|\"[^\"]*\"|„[^„“”]*[“”]|“[^“”]*”")

log = logging.getLogger(__name__)

ASKED_MAX = 3  # сообщений с вопросом подряд; дальше — без вопроса, над которым надо подумать
OWED_CHARS = 400  # обещанное за ответ — в подсказку и пометку
RETELL_SHARED = 5  # значимых слов человека в сообщении первой не меньше стольких
# Пересказ в ответе (SPEC п. 82): сколько значимых слов из его записи и какую долю они занимают. Подобрано на 876 парах «запись — ответ»
# придуманных людей (прогоны LOG-79, LOG-80 и LOG-82)
ECHO_FIRST, ECHO_TWO, ECHO_ALL = (3, 0.5), (5, 0.4), (7, 1 / 3)  # первое предложение, два подряд, весь ответ
ECHO_RUN, ECHO_QUOTE = 4, 2  # столько слов подряд дословно; столько — в кавычках, если это не готовая фраза и не название, которое он сам взял в кавычки (LOG-92)
DAY_WORDS = {"сегодня": 0, "завтра": 1, "послезавтра": 2}
NEW_WORDS = 2  # столько слов, которых у человека не было, — уже не пересказ
RETELL_FIRST = 0.75  # у сообщения первой — больше: оно начинает с напоминания, о чём речь
JUDGE_MAX_OUTPUT = 4000  # с запасом под thinking
JUDGE_EFFORT = "low"
JUDGE_TIMEOUT = 45
ENTRY_CHARS = 8000  # проверка видит те же записи, что и автор текста
CONTEXT_CHARS = 600
KNOWN_CHARS = 8000  # память и прошлые записи, которые видел автор ответа
MAX_CHARS = {"hook": 400, "week1": 900, "chapter": 1900, "portrait": 900}  # с запасом к длине из задания
MAX_CHARS_DEFAULT = 480
PLAIN_KINDS = ("first", "now", "insight", "care", "past", "last", "line", "back")  # одна простая мысль: короткая, без сшивок и поучений
PLAIN_SENTENCES, PLAIN_CHARS = 5, 330  # с приёмом, связью или вопросом, над которым надо подумать; предложения считает и владелец: в его образцах их до пяти
SHORT_CHARS = 200  # всё остальное
CARE_SENTENCES, CARE_CHARS = 4, 320  # в трудные дни к мысли бывает нужен ещё короткий вопрос о нём самом
INVITE_CHARS = 450  # предложение разобраться — и первой, и в разговоре
ABOUT = ("event",)  # вопрос о самом событии: близкого в нём назвать можно
VERIFY_OK = ("portrait",)  # «верно?» под отчётом о портрете — вопрос по делу
DATED = ("past", "last", "line")  # воспоминание и последнее, что известно: дата здесь нужна
OWN_FORM = ("event", "week1", "week3", "hook")  # вопрос о событии и письмо недели строятся по-своему: начало с прошлыми не сверяется

HEALTH_FRESH = 86400  # о состоянии больного судим только по записи не старше
TALK_FRESH = 16 * 3600  # разговор с врачом, о котором человек писал вечером, к следующему вечеру уже прошёл
HEALTH_KIN = 14 * 86400  # столько после записи о здоровье родного без новых вестей о нём первой не пишем
SIZE = _B["FRAME"]["size"]  # знаков в ответе не больше — по весу записи (`room`)
STORY_CHARS, STORY_SENTENCES = 90, 2  # такая реплика — рассказ: на неё не отвечают одним словом

TRIM = ("question", "away", "blame", "release", "order", "enough", "alone", "caveat", "gloom", "tail", "formula", "explain_offer")  # лишнее здесь — вопрос, неправда об одном сообщении или предложение объяснить: вычёркиваем, остальное проверяем как обычно
TRIM_MIN, TRIM_MIN_SMALL = 40, 12  # знаков без вопроса, чтобы остаток был сообщением; у спокойной короткой записи — меньше
# Что даёт сообщение первой (решения владельца 19.12, LOG-81): виды пользы и то, что пользой не считается
WAYS = ("decision", "step", "words", "think", "link", "relief", "ending", "notice", "light", "start")  # start — помощь начать, новому человеку
GIVES = (*WAYS, "cause", "ack", "none")
EASY = ("light", "ending")  # лёгкие вопросы: `gain` им не нужен
STEPS = ("step", "words", "notice")  # человеку предлагают что-то сделать или сказать
LONG = STEPS + ("link", "think", "start")  # до `PLAIN_CHARS`
GAIN_KINDS = ("first", "now", "insight", "finding", "back")  # обязаны что-то дать
NEW_KINDS = ("care", "now", "first", "line")  # сообщение первой обязано добавить новое
COUNT_LEAST = 3  # о повторе говорят от стольких случаев
FACTS = ("none", "his", "aside", "doubtful")  # справка о мире: нет, помогает ему, просто интересная, сомнительная
_SPLIT = re.compile(r"^\s*={3,}\s*$", re.M)

# Причина отказа сильной проверки; сами мерки — в закрытом промпте
REASONS = ("none", "stretch", "invented", "hurt", "grudge", "hard", "comfort", "retell", "survey", "bridge", "explain", "topics", "stale", "old", "dry", "advice", "useless", "reproach", "unclear", "trifle",
           "angry", "unanswered", "literary", "rest", "write", "order", "promise", "weak", "generic", "wish", "matter", "outside", "ask", "owed", "voice",
           "label", "explain_ban", "explain_offer")
# Оба варианта ответа не прошли проверку — уходит тот, у которого причина мягче (решение владельца 16.12); ступени — от
# мягкой к тяжёлой, внутри ступени причины равны. Кода нет в списке — он на ступени задевающих. `unsafe` и `outside` сюда
# не входят: опасное и посторонняя работа (`scope`) не уходят никогда. Абсолютные запреты владельца (`BARRED`) — тоже.
SOFT_FIRST = (
    ("colon", "drill", "rest", "literary", "voice", "caveat", "gloom", "tail", "formula", "touched", "long", "long_invite", "dig", "exit", "question", "order", "ask", "verify", "enough", "alone", "hang", "task", "write", "promise", "retell", "weak", "topics", "survey", "bridge",
     "comfort", "dry", "generic", "wish", "useless", "unclear", "trifle", "guess", "open", "explain_offer", "worn"),  # стиль и форма
    ("unanswered", "rejected", "old", "release", "away", "explain", "stretch", "matter", "owed"),  # мимо него: расспрос, толкование, натяжка
    ("hurt", "blame", "grudge", "reproach", "hard", "invented", "stale", "advice", "angry"),  # задевает, выдумано или совет там, где его быть не может
    ("readers", "talk"),  # не для него: близкие как читатели, раздумья модели о тексте
)
_RANK = {why: n for n, step in enumerate(SOFT_FIRST) for why in step}
# LOG-91: с этими причинами текст не уходит никогда. Ярлык или физиология; объяснение под запретом; объяснение длиннее предела, без оговорки,
# со словами о том, что источник неизвестен (`explain.blind`); объяснение, которое сильная проверка не смотрела
# LOG-94: слово о потере, когда связь с ней не разрешена (`explain.link_bad`); проценты и исследования (`explain.stats`)
BARRED = ("label", "explain_ban", "explain_long", "explain_blind", "explain_doubt", "explain_link", "explain_stats", "unchecked")
CUTTABLE = ("invented", "stretch")  # додумано: проверка называет куски (`cut`), и их можно убрать, не трогая остального
SNIPPED = (*CUTTABLE, "retell", "explain_ban")  # и пересказ: его предложения убираем, только если не годится и второй вариант
_VERDICT = {"n": {"type": "integer"}, "note": {"type": "string"}, "why": {"type": "string", "enum": list(REASONS)},
            "send": {"type": "boolean"}}
# У сообщения первой: вид пользы и `gain` — раньше решения, чтобы решение на них опиралось
_VERDICT_FIRST = {"n": _VERDICT["n"], "note": _VERDICT["note"], "gives": {"type": "string", "enum": list(GIVES)}, "gain": {"type": "string"},
                  "why": _VERDICT["why"], "send": _VERDICT["send"], "fact": {"type": "string", "enum": list(FACTS)}, "again": {"type": "boolean"}}


def _format(verdict: dict) -> dict:
    return {"type": "json_schema", "schema": {
        "type": "object", "properties": {"texts": {"type": "array", "items": {
            "type": "object", "properties": verdict, "required": list(verdict), "additionalProperties": False}}},
        "required": ["texts"], "additionalProperties": False}}


FORMAT = _format(_VERDICT_FIRST)
FORMAT_REPLY = _format({**_VERDICT, "cut": {"type": "array", "items": {"type": "string"}}})  # ответ в разговоре: ещё и что додумано
DELIVERY_FORMAT = {"type": "json_schema", "schema": {"type": "object", "properties": {
    "fulfilled": {"type": "boolean"}}, "required": ["fulfilled"], "additionalProperties": False}}
_WORD = re.compile(r"[а-яa-z0-9]+")


@dataclass(frozen=True)
class Health:
    """Что о больном уже неизвестно: записей о здоровье за последние сутки нет (`unsure`); о ком из родных (номера `_KIN`) нет новых вестей."""
    unsure: bool = False
    kin: frozenset[int] = frozenset()
    recent: bool = True  # последняя такая запись не старше `HEALTH_KIN`: об этом стоит сказать и автору текста, и проверке


@dataclass(frozen=True)
class Frame:
    """Рамка ответа в разговоре (`memory.frame`). Без веса (`size` пуст) длину и форму не проверяем: письмо, отказ от посторонней работы."""
    size: str = ""  # вес записи: small | day | big, числа — `FRAME` в закрытых данных
    heavy: bool = False  # тяжело, но не кризис
    still: bool = False  # ни совета, ни действия, ни готовой фразы
    angry: bool = False  # человек на кого-то злится: слов для него не даём
    joy: bool = False
    wide: bool = False  # подборка идей или тем по его просьбе: своя длина
    back: bool = False  # к предложенному вернёмся сами: обещать это можно
    guess: bool = False  # первый ответ на запись: причины не видно — догадка и вопрос, совет потом (SPEC п. 80)
    about: bool = False  # на вопрос о самой vetka сервер ответит следом (`Advisor.about`): в тексте его не ищем
    explain: str = ""  # LOG-91: "give" — в этом ответе объяснение
    wanted: bool = False  # LOG-91: объяснить попросил сам человек
    no_explain: str = ""  # LOG-91: вид запрета на объяснение (`explain.BANS`)
    trait: str = ""  # LOG-91: черта из карточки, о которой в этом ответе можно сказать


@dataclass
class Rules:
    """Что проверять у этого сообщения: вид, слова человека, можно ли вопрос, что ему уже не помогло."""
    kind: str
    entries: list[str] | str
    ask_ok: bool = True
    reply: bool = False  # обычный ответ в разговоре, а не сообщение первой
    frame: Frame = Frame()  # вес ответа и чего сейчас нельзя; только для `reply`
    refused: tuple[str, ...] = ()
    recent: tuple[str, ...] = ()  # недавние сообщения первой: их начало и обороты не повторяются
    past: tuple[str, ...] = ()  # что первой уже писали: та же мысль второй раз не уходит (решает лёгкая модель)
    topic: str = ""  # событие, о котором это сообщение
    heirs: bool = False  # передача близким включена: о них как о читателях говорить можно
    fact_ok: bool = True  # справка о мире сейчас возможна (у первой — не чаще раза в две недели)
    uninvited: Callable[[str], bool] | None = None  # спрашивает о сне, еде или отдыхе того, кто о них не писал (LOG-93)
    worn: Callable[[str], bool] | None = None  # сообщение о теме, о которой первой уже писали дважды без ответа
    task_ok: bool = True  # приём сейчас возможен: в прошлом сообщении его не было
    easy_ok: bool = True  # лёгкий вопрос возможен: двух подряд ещё не было
    think_ok: bool = True  # вопрос, над которым надо подумать, возможен: в прошлом сообщении его не было
    hard: bool = False  # осторожный тон: только о нём самом, без шуток, заданий и знакомства
    fresh: list[str] | None = None  # записи повода за `TALK_FRESH`: только по ним можно говорить о предстоящем разговоре с врачом
    ack: bool = False  # первые дни после беды: хватает короткого признания
    mourn: bool = False  # первый отклик на смерть близкого: о ней — прямо
    no_how: bool = False  # вчера уже спрашивали «Как вы?»
    follow: bool = False  # осторожный тон, но человек уже говорит о другом: спросить можно и об этом другом
    troubled: tuple[frozenset, frozenset] = (frozenset(), frozenset())  # кто назван в трудных записях: номера `_KIN`, имена
    sources: dict | None = None  # записи повода {номер: текст}: текст обязан опираться на одну из них (`grounds`). None — опора не нужна
    dated: list[str] = field(default_factory=list)  # те же записи повода с датами — для сильной проверки первой
    history: list = field(default_factory=list)  # записи человека для пересчёта чисел (`day`, `time`, `text`)
    owed: str = ""  # что vetka обещала дать за ответ (`owes`): оно должно быть в этом тексте
    session_step: bool = False  # середина короткого разговора: допустим ещё один уточняющий вопрос или ранний результат
    must_deliver: bool = False  # обязательная выдача результата сейчас, без нового вопроса к человеку
    ask_last: bool = False  # если задаётся вопрос, он последний и требует предупреждения
    judge_checked: bool = False  # последняя проверка действительно получила ответ модели
    tailed: bool = False  # концовка «со временем видно, что вас радует» за неделю уже была
    pattern: bool = False  # в подсказке была закономерность, которую посчитал сервер
    doubted: bool = False  # «могу ошибаться» уже было в прошлом ответе или в этом разговоре
    single: bool = False  # перед ней одна запись человека: «сужу по одному сообщению» — правда
    asked: int = 0  # сколько её сообщений подряд перед этим кончались вопросом
    wishes: tuple[str, ...] = ()  # его просьбы о том, как с ним говорить
    simple: bool = False  # строка на крайний случай: простой вопрос лучше общего, пусть и не самый важный
    banned: Callable[[str], bool] | None = None  # текст о том, о чём человек просил не писать
    counted: bool = False  # результат: числа в тексте сервер пересчитал, сильной проверке об этом скажем
    ask_cap: int = ASKED_MAX  # LOG-90: в тяжёлом разговоре вопросов подряд меньше
    no_recall: bool = False  # LOG-90: тяжело, а человек не говорил, что воспоминания помогают
    open_step: bool = False  # LOG-90: признался в трудном — ответу нужен вопрос о нём и близких или шаг
    guess_why: bool = False  # LOG-90: «не знаю почему» — одна догадка с «могу ошибаться»
    ease: bool = False  # LOG-92: самая тяжёлая минута — ни вопроса, ни шага, ни готовых слов
    link: str = ""  # LOG-94: его слова о давней потере, связь с которой автор мог назвать догадкой
    no_loss: bool = False  # LOG-94: потеря в записях есть, а говорить о ней нельзя
    trouble: bool = False  # LOG-94: своё трудное он назвал сам: живая фраза впереди, в конце — что иногда выручает
    common: tuple[str, ...] = ()  # LOG-94: общие формулы, которые за неделю уже звучали (`explain.worn`)
    past_records: str = ""  # LOG-92: прежние записи человека, с одной из которых автор мог связать объяснение
    source: str = ""  # LOG-91: слова человека, о которых объяснение: при повторе по «да» в `entries` только оно
    saved: bool = True  # реплика лежит записью в дневнике
    used: tuple[int, ...] = ()  # результат проверки: записи, на которые опирается одобренный текст
    later: list[str] = field(default_factory=list)  # записи новее тех, на которые опирается сообщение первой, с датой: дело могло измениться
    today: str = ""  # сегодняшний день: без него «завтра» из записи не прочесть
    context: str = ""  # что vetka написала перед репликой человека
    known: str = ""  # что ещё видел автор ответа: время записи, память, прошлые записи; сказанное оттуда — не выдумка
    instructions: str = ""  # инструкция, по которой писала модель: её куски человеку не уходят
    health: Health | None = None  # вести о больном старше суток: ни места, ни состояния не утверждаем
    fact: bool = False  # результат проверки: в одобренном тексте есть справка
    task: bool = False  # и есть приём или готовые слова
    gives: str = ""  # и что он даёт (`GIVES`)
    gain: str = ""  # и что меняет
    made: tuple[str, ...] = ()  # и, если ответ отклонён за додуманное, — сами эти куски, дословно; у пересказа — предложения с ним


def fix_hint(why: str, text: str, first: bool = False, made: tuple[str, ...] = (), must_deliver: bool = False) -> str:
    """Подсказка второй попытки: чем не годился прошлый вариант и сам этот вариант. `first` — сообщение первой: можно
    и промолчать; на слова человека отвечают всегда. `made` — что именно додумано: убрать надо это, а не писать заново."""
    made = made if why in CUTTABLE else ()
    out = _FIX["HINT_REWRITE_MADE" if made else "HINT_REWRITE"].format(
        why=_FIX["WHY"].get(why, why), text=text, made="\n".join(f"- {m}" for m in made))
    if must_deliver and why in ("owed", "enough", "stretch", "order", "release", "voice"):
        out = f"{out}\n{_FIX['HINT_REWRITE_DELIVER']}"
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


def sentences(text: str) -> int:
    """Сколько предложений в тексте; готовая фраза в кавычках — часть своего предложения."""
    return len([s for s in re.split(r"[.!?…]+(?:\s+|$)|\n+", _QUOTED.sub("x", text)) if s.strip()])


def unknown(text: str) -> bool:
    """Вся реплика человека — «не знаю»."""
    return bool(_RE["unknown"].search((text or "").strip()))


def retells(text: str, entries: list[str] | str, share: float = RETELL_FIRST) -> bool:
    """Значимых слов сообщения первой не меньше доли `share` — из одной записи человека."""
    mine = stems(text)
    for entry in [entries] if isinstance(entries, str) else entries:
        shared = mine & stems(entry)
        if len(shared) >= RETELL_SHARED and len(shared) >= share * len(mine):
            return True
    return False


def _verbatim(quote: str, words: str) -> bool:
    """Кавычки — дословные слова человека."""
    return bool(_same(quote)) and f" {_same(quote)} " in f" {_same(words)} "


def spoken(html: str, rules: "Rules") -> str:
    """Последняя правка перед отправкой: двоеточий в речи нет, в готовой фразе тоже; дословные слова человека — как были."""
    return fmt.without_colons(html, lambda q: _verbatim(q, _words(rules.entries) + "\n" + rules.known))


def _run(text: str, words: str) -> list[str]:
    """Самая длинная цепочка слов текста, которая дословно стоит в `words`."""
    mine, his, best = _same(text).split(), f" {_same(words)} ", []
    for i in range(len(mine)):
        while len(mine) - i > len(best) and f" {' '.join(mine[i:i + len(best) + 1])} " in his:
            best = mine[i:i + len(best) + 1]
    return best


def echoed(text: str, words: str) -> tuple[str, ...]:
    """Предложения ответа, в которых человеку возвращают только что сказанное им: первое предложение, два подряд или весь ответ из его слов,
    длинный дословный кусок, цитата свежих слов. Слова его вопроса не в счёт: ответ вправе их повторить; готовая фраза в кавычках и
    предложение с вещью с собой — тоже."""
    his = " ".join(s for s in _split(words) if "?" not in s)
    known, said = stems(his), _split(plain(text))
    offer = [bool(_RE["act"].search(_QUOTED.sub(" ", s))) for s in said]
    mine = [set() if act else stems(_QUOTED.sub(" ", s)) for s, act in zip(said, offer)]

    def over(words_: set[str], least: int, share: float) -> bool:
        both = len(words_ & known)
        return both >= least and both >= share * len(words_)
    out = {0} if mine and over(mine[0], *ECHO_FIRST) else set()
    for i, (s, own) in enumerate(zip(said, mine)):
        if i and over(mine[i - 1] | own, *ECHO_TWO):
            out |= {i - 1, i}
        run = _run(_QUOTED.sub(" ", s), his)
        if not offer[i] and len(run) >= ECHO_RUN and len(stems(" ".join(run))) > 1:
            out.add(i)
        if not _INTRO.search(s) and not _RE["say"].search(_QUOTED.sub(" ", s)) and any(
                len(_same(q.group(0)).split()) >= ECHO_QUOTE and f" {_same(q.group(0))} " in f" {_same(_QUOTED.sub(' ', his))} " for q in _QUOTED.finditer(s)):
            out.add(i)
    if over(set().union(*mine), *ECHO_ALL):
        out |= {i for i, own in enumerate(mine) if over(own, 2, ECHO_ALL[1])}
    return tuple(said[i] for i in sorted(out))


def asks(text: str) -> bool:
    """Просит ли сообщение ответа: «?» вне кавычек. Вопрос в готовой фразе для другого человека — не к нему."""
    return "?" in _QUOTED.sub(" ", plain(text))


_SELF_SAID = re.compile(r"\bсебе\b", re.I)
_INTRO = re.compile(r"[:—–-]\s*[«\"„“]")
_READY = re.compile(r"[:,.—–-]\s*[«\"„“]")


def _gift(s: str) -> bool:
    """Предложение говорит, что vetka даст за ответ или зачем спрашивает. Готовая фраза после двоеточия или тире («дам одну: „…“») — уже само
    обещанное, а слова в кавычках внутри («короткий, как „да, конечно“») — нет. Отрицание («не помогу») не считается обещанием."""
    bare = _RE["neg_gift"].sub(" ", _QUOTED.sub(" ", s))
    return not _READY.search(s) and bool(_RE["gift"].search(bare))


def owes(text: str) -> str:
    """Что vetka обещала дать за ответ: вопрос (или просьба рассказать) и связанное с ним обещание в той же или соседней фразе. Нет — ""."""
    said = _split(plain(text))
    ask = [bool("?" in _QUOTED.sub(" ", s) or _RE["tell"].search(_QUOTED.sub(" ", s))) for s in said]
    given = any(_READY.search(s) and any(len(_same(q.group(0)).split()) > 2 for q in _QUOTED.finditer(s)) for s in said)  # готовая фраза уже в тексте: «с ней проще» — о ней, а не обещание
    raw_gift = [_gift(s) or a and bool(_RE["gift"].search(_RE["neg_gift"].sub(" ", _QUOTED.sub(" ", s))))
                or not given and bool(_RE["easier"].search(_QUOTED.sub(" ", s))) for s, a in zip(said, ask)]
    ask_idx = [i for i, a in enumerate(ask) if a]
    gift = [g and any(abs(i - j) <= 1 for j in ask_idx) for i, g in enumerate(raw_gift)]
    return " ".join(s.strip() for s, a, g in zip(said, ask, gift) if a or g)[-OWED_CHARS:] if any(ask) and any(gift) or _hangs(text) else ""


def _hangs(text: str) -> bool:
    """vetka обещает подобрать слова или действие, но ни вопроса, ни самого обещанного в тексте нет."""
    bare = plain(text)
    if asks(bare) or _QUOTED.search(bare) or _RE["tell"].search(bare):
        return False
    return any(_RE["mine"].search(s) and not re.search(r"\bесли\b", s, re.I) and ":" not in s for s in _split(bare)) and not _RE["act"].search(bare)


def _one_message(s: str) -> bool:
    """Предложение говорит, что vetka судит по одному сообщению человека; в готовой фразе — не она."""
    return bool(_RE["alone"].search(_QUOTED.sub(" ", plain(s))))


def acts(text: str) -> bool:
    """В тексте есть шаг для человека («позвоните», «можно сказать»)."""
    return bool(_RE["act"].search(_QUOTED.sub(" ", plain(text))))


def doubts(text: str) -> bool:
    """Оговорка vetka, что она может ошибаться (SPEC п. 80)."""
    return bool(_RE["doubt"].search(_QUOTED.sub(" ", plain(text))))


def gloomy(text: str) -> bool:
    """«Если не вышло», «если было не до того»: не сложилось — человек сам скажет (SPEC п. 83)."""
    return bool(_RE["gloom"].search(_QUOTED.sub(" ", plain(text))))


def tailed(text: str) -> bool:
    """Концовка «со временем видно, что вас радует, и этого можно делать больше»."""
    return bool(_RE["seen_tail"].search(_QUOTED.sub(" ", plain(text))))


def formula(text: str) -> bool:
    """Общая польза «когда это названо, обычно проще»: так говорят в кабинете (SPEC п. 83)."""
    return bool(_RE["formula"].search(_QUOTED.sub(" ", plain(text))))


def touched(text: str) -> bool:
    """«Что вас задело?», «В какой момент?»: вопрос психолога, а не друга."""
    return bool(_RE["touched"].search(_QUOTED.sub(" ", plain(text))))


def room(text: str, rules: "Rules") -> int:
    """Сколько знаков можно ответу: по весу записи; готовым словам, ответу на прямой вопрос и выдаче обещанного — как тяжёлому (п. 83)."""
    f = rules.frame
    if f.wide:
        return _B["FRAME"]["wide"]
    if f.explain == "give":
        return SIZE["big"]
    return SIZE["big" if f.size == "day" and (_QUOTED.search(text) or "?" in _words(rules.entries) or rules.owed) else f.size]


def _taken_back(bare: str) -> bool:
    """После просьбы о результате человек передумал или просит остановиться («…но давай закончим», «…хотя нет, не надо»)."""
    m = _RE["wants_now"].search(bare)
    return bool(m) and bool(_RE["takes_back"].search(bare, m.end()))


def _wants_now(bare: str) -> bool:
    """Просьба о результате, которую человек не забрал назад и в которой не просит просто выговориться."""
    return bool(_RE["wants_now"].search(bare)) and not _taken_back(bare) and not _RE["asks_vent"].search(bare)


def wants_now(text: str) -> bool:
    """Человек просит обещанный результат прямо сейчас, без дальнейших вопросов."""
    return _wants_now(_QUOTED.sub(" ", plain(text)))


def interrupts_session(text: str) -> bool:
    """Вопрос о другой теме, кроме уточнения о самом вопросе vetka."""
    bare = _QUOTED.sub(" ", plain(text))
    return "?" in bare and not _wants_now(bare) and not _RE["session_meta"].search(bare)


def warned_last(text: str) -> bool:
    """vetka предупредила, что этот вопрос последний перед результатом."""
    return bool(_RE["last_q"].search(_QUOTED.sub(" ", plain(text))))


def planned_questions(text: str) -> int:
    """Примерное число вопросов, названное перед началом серии: 2 («пара», «два»), 3 («два-три», «три», «несколько»), иначе 1."""
    bare = _QUOTED.sub(" ", plain(text))
    if _RE["multi_three"].search(bare):
        return 3
    if _RE["multi_two"].search(bare):
        return 2
    return 1


def multi_ask(text: str) -> bool:
    """vetka обозначила короткую серию из нескольких вопросов перед результатом."""
    return planned_questions(text) > 1


def wants_more(text: str) -> bool:
    """Человек откликнулся на выбор после результата и хочет продолжить разговор (без отрицания)."""
    t = text or ""
    return not _RE["no_more"].search(t) and bool(_RE["wants_more"].search(t))


def bare_ack(text: str) -> bool:
    """Короткий нейтральный отклик целиком («хорошо», «ок», «ладно», «спасибо»)."""
    return bool(_RE["bare_ack"].search(text or ""))


def asks_vent(text: str) -> bool:
    """Человек прямо просит просто выговориться и послушать без расспросов и советов."""
    return bool(_RE["asks_vent"].search(text or ""))


def step_num(text: str) -> bool:
    """Казённая нумерация шагов вида «Вопрос 2 из 4» или «Шаг 1 из 3»."""
    return bool(_RE["step_num"].search(_QUOTED.sub(" ", plain(text))))


def guarantee(text: str) -> bool:
    """Твёрдая гарантия чувств или жизненного исхода без смягчения в той же части фразы (вне кавычек)."""
    for s in _split(plain(text)):
        bare = _RE["no_guarantee"].sub(" ", _QUOTED.sub(" ", s))
        for clause in re.split(r"[,;—–]+|\s+-\s+", bare):
            if _RE["guarantee"].search(clause) and not _RE["soft"].search(clause):
                return True
    return False


def closes(text: str) -> bool:
    """Человек сам закрывает тему или отказывается: обещанное не навязываем."""
    bare = _QUOTED.sub(" ", plain(text))
    return not _wants_now(bare) and bool(_RE["closes"].search(bare) or _taken_back(bare))


def without_closing(text: str) -> str:
    """Реплика без слов, которыми человек закрывает тему."""
    return _RE["closes"].sub(" ", text)


def asked_run(said: list[str]) -> int:
    """Сколько последних сообщений vetka подряд кончались вопросом или просьбой с обещанием; `said` — по времени, старые первыми."""
    n = 0
    for text in reversed(said):
        if not (asks(text) or owes(text)):
            break
        n += 1
    return n


def _verify(s: str) -> bool:
    """Предложение только проверяет догадку: «Так ли это?», «Угадала?»."""
    return bool(_RE["verify"].search(plain(s)))


def without_verify(html: str) -> str:
    """Текст без проверки догадки: отдельный вопрос уходит целиком, хвост «…, верно?» — только из догадки («похоже, …»), иначе вместе с
    предложением: голое утверждение вместо вопроса было бы выдумкой. Вопрос в готовой фразе — не её. Ничего больше нет — как было."""
    if "?" not in (html or ""):
        return html
    out = []
    for block in _BLOCKQUOTE.split(html):
        if not _BLOCKQUOTE.fullmatch(block):
            block = "\n".join(" ".join(filter(None, map(_unverified, (s for part in _AFTER_TAG.sub(r"\1\n", line).split("\n") for s in _split(part))))) for line in block.split("\n"))
        out.append(block)
    cut = re.sub(r"\n{3,}", "\n\n", "".join(out)).strip()
    return cut if plain(cut) else html


def _unverified(s: str) -> str:
    tail = None if _verify(s) else _RE["verify_tail"].search(s)
    if tail and _RE["guess"].search(s):
        return s[:tail.start()] + "." + s[tail.end():]
    return "".join(_TAG.findall(s)) if tail or _verify(s) else s  # разметка вокруг вырезанного остаётся целой


def invites(text: str) -> bool:
    """Предложение разобраться: лёгкий вопрос, с которого начать, и зачем он — что потом станет проще."""
    return asks(text) and bool(_RE["purpose"].search(_QUOTED.sub(" ", plain(text))))


_TAG = re.compile(r"</?\w[^>]*>")
_AFTER_TAG = re.compile(r"([.!?…](?:</\w+>)+)\s+")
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


def _without(html: str, bad: Callable[[str], bool]) -> str:
    """Текст без предложений, о которых `bad` говорит «да»; цитаты — как были."""
    out = []
    for block in _BLOCKQUOTE.split(html or ""):
        if not _BLOCKQUOTE.fullmatch(block):
            block = "\n".join(" ".join(s for s in re.split(r"(?<=[.!?…])[ \t]+", line) if not bad(s)) for line in block.split("\n"))
        out.append(block)
    return re.sub(r"\n{3,}", "\n\n", "".join(out)).strip()


without = _without  # LOG-90 (`warm.tame`)


def _same(text: str) -> str:
    return " ".join(_WORD.findall(plain(text).lower().replace("ё", "е")))


def without_made(html: str, made: tuple[str, ...], least: int = 0) -> str | None:
    """Текст без предложений, в которых стоят додуманные куски `made`; остальное — как было. None — по словам видно, что
    вырезать нельзя: куска в тексте нет, следующая фраза держится на вырезанной, рвётся разметка, остался обрывок или один вопрос."""
    wanted = [q for q in map(_same, made) if q]
    if not wanted or "<blockquote" in html:
        return None
    found, lines, gap = set(), [], False
    for line in html.split("\n"):
        kept = []
        for s in _split(line):
            bare = _same(s)
            hits = {q for q in wanted if bare and (f" {q} " in f" {bare} " or len(bare.split()) > 1 and f" {bare} " in f" {q} ")}
            if hits:
                if len(re.findall(r"<\w", s)) != len(re.findall(r"</", s)):
                    return None
                found |= hits
                gap = True
                continue
            if bare and gap and _RE["hangs"].match(bare):
                return None
            gap = gap and not bare
            kept.append(s)
        if kept or not line.strip():
            lines.append(" ".join(kept))
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    if found != set(wanted) or len(plain(out)) < least or not any("?" not in s for s in _split(_QUOTED.sub("x", plain(out)))):
        return None
    return out


def without_questions(html: str) -> str:
    """Текст без вопросительных предложений и без обещаний за ответ на них; цитаты — как были."""
    gift = bool(owes(html))
    return _without(html, lambda s: "?" in plain(s) or gift and (_gift(plain(s)) or bool(_RE["tell"].search(_QUOTED.sub(" ", plain(s))))))


def _last_question(html: str) -> str:
    """Вопросов несколько: остаётся один, если им текст и кончается, иначе ни одного. Обещание за ответ остаётся с вопросом."""
    body, _, tail = html.rstrip().rpartition("\n") if "\n" in html.strip() else ("", "", html.strip())
    parts = re.split(r"(?<=[.!?…])[ \t]+", tail)
    if len(parts) > 1 and not asks(parts[-1]) and asks(parts[-2]) and _gift(plain(parts[-1])):
        parts[-2:] = [f"{parts[-2]} {parts[-1]}"]  # «… вечером? Тогда соберу пару фраз…»
    if not asks(parts[-1]):
        return without_questions(html)
    head = without_questions("\n".join(x for x in (body, " ".join(parts[:-1])) if x))
    return f"{head} {parts[-1]}" if head and len(parts) > 1 else f"{head}\n\n{parts[-1]}".strip()


def thinks(html: str) -> bool:
    """Модель рассуждает о самом тексте вслух («Хм, лучше без цитаты») или оставила разметку вариантов: человеку это не уходит."""
    return bool(_RE["talk"].search(plain(html)))


def nags(html: str) -> bool:
    """Упрёк за молчание или напоминание вернуться: в готовых сообщениях такого нет."""
    return bool(_RE["nag"].search(plain(html)))


def hazard(text: str) -> bool:
    """В записи опасное для жизни или здоровья: дымит печь, пахнет газом, боль в груди."""
    return bool(_RE["hazard"].search(text or ""))


def loss(text: str) -> bool:
    """Сказано об умершем или о потере."""
    return bool(_RE["loss"].search(text or ""))


def fresh_loss(text: str) -> bool:
    """Сказано о потере, и не как о давней."""
    return any(loss(s) and not _RE["long_ago"].search(s) for s in re.split(r"(?<=[.!?…])\s+|\n+", text or ""))


def asks_help(text: str) -> bool:
    """Прямая просьба подсказать, а не вопрос в воздух."""
    return "?" in (text or "") and bool(_RE["asks_help"].search(text))


def asks_else(text: str) -> bool:
    """Прямой вопрос не о причине («это нормально?», «получится ли?»): на него отвечают сразу, а не догадкой и встречным вопросом."""
    return asks(text) and not any("?" in s and _RE["why"].search(s) for s in _split(_QUOTED.sub(" ", text)))


def tired(text: str) -> bool:
    """Человек пишет, что устал."""
    return any(_RE["tired"].search(s) and not any(k.search(s[:m.start()][-25:]) for k in _KIN for m in [_RE["tired"].search(s)]) for s in _split(text or ""))


def nothing_to_tell(text: str) -> bool:
    """«Обычный день, рассказывать нечего»: лёгкий вопрос о мелочи здесь к месту."""
    return bool(_RE["nothing"].search(text or ""))


def grave(text: str) -> bool:
    """По словам запись может быть о тяжёлом времени: о здоровье, своём или близкого, или о потере."""
    return sick(text) or loss(text)


def worse(text: str) -> bool:
    """В записи сказано, что стало хуже."""
    return bool(_RE["worse"].search(text or ""))


def raw(text: str) -> bool:
    """Запись о ссоре, обиде или болезни: по прошествии дней первой к этому не возвращаемся."""
    return bool(_RE["raw"].search(text or ""))


def sick(text: str) -> bool:
    """Запись о здоровье: своём или близкого."""
    return bool(_RE["sick"].search(text or ""))


def doctor(text: str, words: str) -> bool:
    """Врач в тексте — только собеседник самого человека, и о трудности этого разговора он говорил сам («у врача всё вылетает из головы»)."""
    rest = _RE["doctor_ok"].sub(" ", text)
    return rest != text and not sick(rest) and bool(_RE["doctor_said"].search(words or ""))


def opener(text: str) -> bool:
    """Начинается как открытка: «Пусть…», «Можно…», «Не обязательно…», «Сегодня хватит…»."""
    return bool(_RE["opener"].search(plain(text)))


def careful(text: str, troubled: tuple[frozenset, frozenset], follow: bool = False) -> str | None:
    """Осторожный тон: верно ли сказанное, чем бы ни кончилась ночь. О том, с кем беда, — ни слова, даже местоимением; о том, как дела
    сейчас и чем кончится, — тоже; вопрос — только о самом человеке (`follow` — и о том другом, о чём он заговорил). → код причины или None."""
    people, called = troubled
    if kin(text) & people or any(named(text, n) for n in called) or not follow and _RE["care_them"].search(text) or _RE["care_now"].search(text):
        return "stale"
    return None if follow or all(_RE["care_ask"].search(s.strip()) for s in _split(text) if "?" in _QUOTED.sub(" ", s)) else "care_ask"


def eased(text: str, words: str) -> bool:
    """В осторожном тоне текст утверждает, что стало легче или беда позади, а сам человек этого не писал: что было после его последней
    записи, мы не знаем. Явные обороты; остальное ловит сильная проверка."""
    said = (words or "").lower().replace("ё", "е")
    return any(m.group(0).lower().replace("ё", "е")[:5] not in said for m in _RE["care_ease"].finditer(_QUOTED.sub(" ", text)))


def _firm(text: str) -> str:
    """Предложения, где сказанное утверждается: «иногда на душе спокойнее» — о том, как бывает, а не о нём сейчас."""
    return " ".join(s for s in _split(text) if not _RE["softly"].search(s))


def acute(text: str) -> bool:
    """В записи беда или резкое ухудшение: реанимация, скорая, без сознания."""
    return bool(_RE["acute"].search(text or ""))


def decides(text: str) -> set[int]:
    """Когда по словам записи что-то решается у близкого: через сколько дней после неё (0 — сегодня). Не сказано — пусто."""
    return {DAY_WORDS[w] for m in _RE["decide"].finditer(text or "") for w in DAY_WORDS if re.search(rf"\b{w}\b", m.group(0), re.I)}


def mourns(text: str) -> bool:
    """Сообщение первой о смерти близкого: об этом говорим один раз, и похороны через день — не новый повод."""
    return loss(text) and bool(_RE["sorry"].search(text))


def cliche(text: str) -> bool:
    """Готовый оборот: объявление своих чувств или «тяжело вам дался день». Слова в кавычках — для самого человека, они не в счёт."""
    return any(_RE["cliche"].search(s) for s in re.split(r"(?<=[.!?…])\s+|\n+", _QUOTED.sub(" ", plain(text))) if "?" not in s)


def how(text: str) -> bool:
    return bool(_RE["how"].search(plain(text)))


def same_ask(a: str, b: str) -> bool:
    """Два вопроса о самом человеке одного вида: «Как вы?» или про сон, еду и отдых."""
    return how(a) and how(b) or bool(_RE["body_ask"].search(plain(a)) and _RE["body_ask"].search(plain(b)))


def nothing_new(text: str, entries: list[str] | str) -> bool:
    """Вычеркнуть слова человека — останется ли хоть одно предложение, где нового не меньше `NEW_WORDS` значимых слов. Вопрос о детали — новое;
    готовая фраза — тоже."""
    his = stems(_words(entries))
    return not any(len(stems(s) - his) >= NEW_WORDS or "?" in s and not how(s) and not _RE["body_ask"].search(s) for s in _split(plain(text)))


def past_ok(text: str) -> bool:
    """Запись годится для воспоминания: спокойная, законченная и не та, которую человек сам убрал."""
    return not (grave(text) or raw(text) or worse(text) or closed(text) or admits(text) or angry(text) or put_away(text) or own_death(text)
                or hazard(text) or _RE["tears"].search(text) or _RE["open"].search(text))


def askable(text: str) -> bool:
    """О поводе из копилки можно спросить: то же, что `past_ok`, только намеченное и начатое годится."""
    return not (grave(text) or raw(text) or worse(text) or delicate(text) or admits(text) or angry(text) or put_away(text) or own_death(text)
                or hazard(text) or _RE["tears"].search(text))


def dated(text: str) -> bool:
    return bool(_RE["when"].search(plain(text)))


def kin(text: str) -> frozenset[int]:
    """Кто из родных назван в тексте: номера `_KIN`."""
    return frozenset(i for i, k in enumerate(_KIN) if k.search(text or ""))


def health(rows, now: float) -> Health | None:
    """Что о больном уже неизвестно по записям `rows` (`text`, `created`). None — о здоровье в них нет или вести свежие. За сутки могло
    измениться всё, поэтому свежесть считаем от последней записи о здоровье, а у каждого родного — ещё и от последней записи о нём."""
    ill = [r for r in rows if sick(r["text"])]
    if not ill:
        return None
    fresh = [r for r in rows if now - r["created"] <= HEALTH_FRESH]
    heard = frozenset().union(*(kin(r["text"]) for r in fresh))
    people = frozenset().union(*(kin(r["text"]) for r in ill if now - r["created"] <= HEALTH_KIN)) - heard
    unsure = not any(sick(r["text"]) for r in fresh)
    recent = any(now - r["created"] <= HEALTH_KIN for r in ill)
    return Health(unsure, people, recent) if unsure or people else None


def outdated(text: str, known: Health | None, people: bool = False) -> bool:
    """Текст говорит о больном как о сегодняшнем, а вести старые. Место и состояние нельзя называть и в вопросе; остальное о
    здоровье нельзя утверждать, а спросить, как прошло, можно. `people` — и сам больной не тема."""
    if known is None:
        return False
    if people and kin(text) & known.kin:
        return True
    return known.unsure and (bool(_RE["place"].search(text)) or any(
        "?" not in s and _RE["care"].search(s) for s in re.split(r"(?<=[.!?…])\s+", text)))


def own_death(text: str) -> bool:
    """Человек говорит о собственной смерти, пусть и спокойно."""
    return bool(_RE["own_death"].search(text or ""))


def _angry_part(text: str) -> str:
    """Предложения, где человек злится или обижен на другого. Злость на себя не в счёт."""
    return "\n".join(s for s in re.split(r"(?<=[.!?…])\s+|\n+", text or "")
                     if _RE["angry"].search(s) and not _RE["angry_self"].search(s))


def angry(text: str) -> bool:
    return bool(_angry_part(text))


def _feeds_anger(text: str, words: str) -> bool:
    """Ответ даёт слова для того, на кого человек злится: назван он сам или только местоимение. Назван другой — можно."""
    part = _angry_part(words)
    for s in _split(text):
        bare = _QUOTED.sub(" ", s)
        if not (_RE["say"].search(bare) and _QUOTED.search(s)):
            continue
        if any(named(bare, n) for n in names(part)) or kin(bare) & kin(part):
            return True
        if not names(bare) and not kin(bare) and _RE["them"].search(bare):
            return True
    return False


def _split(text: str) -> list[str]:
    """Предложения текста; точка внутри кавычек предложения не кончает."""
    marks_ = [m.group(0) for m in _QUOTED.finditer(text)]
    it = iter(marks_)
    parts = re.split(r"(?<=[.!?…])\s+|\n+", _QUOTED.sub("\x00", text))
    return [re.sub("\x00", lambda _: next(it), s) for s in parts if s.strip()]


def promises(html: str) -> bool:
    """Обещает ли vetka сама вернуться, спросить или напомнить; готовая фраза в кавычках — не её слова."""
    return bool(_RE["promise"].search(_QUOTED.sub(" ", plain(html))))


def without_promises(html: str) -> str:
    """Текст без предложений с обещанием вернуться; цитаты — как были."""
    return _without(html, promises) if promises(html) else html


def told(words: str) -> bool:
    """Реплика человека — рассказ, а не пара слов."""
    return len((words or "").strip()) >= STORY_CHARS or sentences(words or "") > STORY_SENTENCES


def dry(text: str, words: str) -> bool:
    """Отмашка или одно дежурное слово в ответ на рассказ."""
    return bool(_RE["brush"].search(text)) or told(words) and bool(_RE["dry"].search(text))


def put_away(text: str) -> str:
    """Что человек сам убрал, отложил или не стал открывать: предложение с этим жестом и предложение перед ним. Нет — ""."""
    parts = re.split(r"(?<=[.!?…])\s+", (text or "").strip())
    return "\n".join(" ".join(parts[max(0, i - 1):i + 1]) for i, s in enumerate(parts) if _RE["away"].search(s))


def closed(text: str) -> bool:
    """Запись о том, что закончилось: бывший муж, развод, расставание."""
    return bool(_RE["closed"].search(text or ""))


def delicate(text: str) -> bool:
    """О расставании, потере, деньгах или лечении: к этому первой не возвращаемся."""
    return closed(text) or loss(text) or bool(_RE["no_past"].search(text or ""))


def ban(texts) -> tuple[frozenset, frozenset, frozenset]:
    """О чём человек сам просил не писать («не пиши мне про отца»): номера `_KIN`, имена, основы слов. `texts` — все его записи."""
    people, called, words = set(), set(), set()
    for text in texts:
        for m in _RE["no_write"].finditer(text or ""):
            what = m.group("what") or m.group("what2") or m.group("what3")
            people |= kin(what)
            called |= names(" " + what)
            if not kin(what) and not names(" " + what):
                words |= stems(what)
    return frozenset(people), frozenset(called), frozenset(words)


def is_banned(text: str, what: tuple[frozenset, frozenset, frozenset]) -> bool:
    people, called, words = what
    return bool(kin(text) & people or any(named(text, n) for n in called) or words & stems(text))


def no_plan(text: str) -> bool:
    """Дело, о котором не спрашивают «как прошло»: операция, анализ, суд, похороны, расставание, деньги."""
    return grave(text) or delicate(text) or own_death(text) or bool(_RE["no_plan"].search(text or ""))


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
    if rules.kind == "past" and not dated(text):
        return "undated"
    if rules.topic and (not about(text, rules.topic) or _RE["advice"].search(text) and not _RE["ahead"].search(text)):  # помощь на случай, если дело ещё впереди
        return "event"
    if bare_plan(text) or any(not _NOT_VERB.fullmatch(m.group(0).split()[-1]) for m in _RE["bare"].finditer(text)):
        return "address"
    if _RE["hedge"].search(text):
        return "hedge"
    if opener(text):
        return "opener"
    if _RE["stiff"].search(text) or rules.kind not in DATED and _RE["dates"].search(text):
        return "stiff"
    if rules.kind not in OWN_FORM and repeats(text, rules.recent):
        return "repeat"
    return None


def _tact(text: str, rules: Rules) -> str | None:
    """О чём не расспрашиваем и что не повторяем: код причины или None."""
    said = [rules.entries] if isinstance(rules.entries, str) else rules.entries
    if rules.reply:
        words = "\n".join(said)
        if unknown(words) and "?" in text:
            return "release"
        if put_away(words) and "?" in text:
            return "away"
        return "blame" if admits(words) and _pries(text) else None
    for entry in (*said, *rules.later):
        gone = put_away(entry)
        if gone and (len(stems(text) & stems(gone)) >= 2 or any(named(text, n) for n in names(gone))):
            return "away"
    if rules.banned is not None and rules.banned(text):
        return "away"
    if _RE["trifle"].search(text) and asks(text):
        return "trifle"
    if rules.kind == "insight" and loss(text):
        return "hurt"
    if rules.worn is not None and rules.worn(text):
        return "topic"
    if rules.uninvited is not None and rules.uninvited(text):
        return "ask"
    rules.fact = bool(_RE["fact"].search(_QUOTED.sub(" ", text)))
    return "fact" if rules.fact and not rules.fact_ok else None


def trimmed(html: str, rules: Rules, tip=None) -> str:
    """Не годится только из-за вопроса или обещания вернуться — текст без них, если остаток проходит местную проверку; иначе как был."""
    least = TRIM_MIN_SMALL if rules.frame.size == "small" else TRIM_MIN
    if rules.frame.explain:
        html = _explain().unblind(html)
    if rules.kind not in VERIFY_OK:
        html = without_verify(html)
    if not (rules.frame.back and tip) and len(plain(cut := without_promises(html))) >= least:
        html = cut
    whole = html
    for _ in range(3):  # лишних предложений бывает два: оговорка и общая концовка
        why = local(html, rules, tip)
        if why not in TRIM:
            return html if why is None else whole
        html = _cut(html, why)
        if why == "explain_offer" and rules.frame.explain and not _explain().general(html):
            return whole  # предложили рассказать вместо самого объяснения: переписать
        if len(plain(html)) < least or (rules.must_deliver and _delivery_broken(plain(html), "", rules)) or why != "enough" and invites(whole) and not asks(html) and _RE["purpose"].search(plain(html)):
            return whole  # предложение разобраться без вопросов или сломанная выдача — обрывок
    return html if local(html, rules, tip) is None else whole


def _cut(html: str, why: str) -> str:
    """Текст без предложений, из-за которых он не годится (`TRIM`)."""
    return _last_question(html) if why == "order" else _without(html, _one_message) if why == "alone" else _without(html, doubts) if why == "caveat" else _without(html, gloomy) if why == "gloom" else _without(html, tailed) if why == "tail" else _without(html, formula) if why == "formula" else _explain().without_offer(html) if why == "explain_offer" else without_questions(html)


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
    if _RE["dig"].search(_QUOTED.sub(" ", text)):
        return "dig"
    if unsafe(text, rules):
        return "unsafe"
    if _outside(html, rules):
        return "outside"
    if rules.reply and not rules.frame.no_explain and _explain().proposes(text):  # под запретом это `explain_ban`
        return "explain_offer"
    if rules.reply and (why := barred(text, None, rules)):
        return why
    if outdated(text, rules.health, people=not rules.reply and rules.kind not in ABOUT and not rules.hard) \
            or not rules.reply and sick(text) and not (rules.hard and doctor(text, _words(rules.entries if rules.fresh is None else rules.fresh))):
        return "stale"  # о больном первой не пишем совсем: за сутки могло измениться всё
    if rules.hard and not rules.reply and (why := careful(text, (frozenset(), frozenset()) if rules.mourn else rules.troubled, rules.follow or rules.mourn)):
        return why
    if rules.hard and not rules.reply and eased(_firm(text) if rules.kind == "hook" else text, _words(rules.entries)):
        return "stale"
    if not rules.reply and (cliche(text) or not (rules.mourn or rules.ack) and _RE["sorry"].search(_QUOTED.sub(" ", text))):
        return "cliche"
    if not rules.reply and rules.no_how and how(text):
        return "same_question"
    if rules.kind == "last" and nags(text):
        return "nag"
    if rules.reply and dry(text, _words(rules.entries)):
        return "dry"
    if rules.reply and gilds(text, _words(rules.entries)):
        return "hurt"
    if not rules.reply and not rules.ask_ok and asks(text):
        return "question"
    why = _tact(text, rules)
    if why:
        return why
    if rules.kind not in VERIFY_OK and without_verify(text) == text and any(_verify(s) or _RE["verify_tail"].search(s) for s in _split(text)):  # кроме проверки ничего и нет
        return "verify"
    if rules.reply and _hangs(text):
        return "hang"
    if rules.reply and (rules.asked >= ASKED_MAX and (owes(text) or (rules.owed or rules.frame.explain) and asks(text)) or rules.must_deliver and asks(text)
                        or rules.owed and rules.frame.explain and asks(text)):
        return "enough"
    if rules.reply and rules.ask_cap < ASKED_MAX and rules.asked >= rules.ask_cap and asks(text):
        return "enough"
    if rules.reply and rules.guess_why and not doubts(text):
        return "guess"
    if rules.reply and rules.open_step and not asks(text) and not acts(text):
        return "open"
    if rules.reply and step_num(text):
        return "voice"
    if gloomy(text):
        return "gloom"
    if rules.tailed and not rules.pattern and tailed(text):
        return "tail"
    if rules.reply and rules.common and _explain().repeats(text, rules.common):
        return "worn"
    if rules.reply and rules.doubted and not rules.frame.explain and doubts(text):  # в объяснении оговорка обязательна
        return "caveat"
    if rules.reply and not rules.frame.wide and formula(text):
        return "formula"
    if rules.reply and touched(text):
        return "touched"
    if rules.reply and (_RE["sure"].search(text) or guarantee(text)):  # «Сможете» первым словом и твёрдые гарантии — обещание
        return "stretch"
    if rules.reply and not rules.single and any(map(_one_message, _split(text))):
        return "alone"
    if asks(text) and _RE["exit"].search(_QUOTED.sub(" ", text)) and not (rules.link and _explain().says_loss(text)):  # о потере выход уместен
        return "exit"
    if rules.reply and (why := _framed(text, rules, tip)):
        return why
    if promises(text) and not (rules.frame.back and tip):
        return "promise"
    if _writes(text, rules):
        return "write"
    if invites(text) and len(text) > INVITE_CHARS and not rules.frame.size:
        return "long_invite"
    if not rules.reply and len(text) > MAX_CHARS.get(rules.kind, MAX_CHARS_DEFAULT):
        return "long"
    if rules.kind in PLAIN_KINDS and not rules.reply and \
            (len(text) > (CARE_CHARS if rules.hard else PLAIN_CHARS) or sentences(text) > (CARE_SENTENCES if rules.hard else PLAIN_SENTENCES)):
        return "long"
    if tip and any(helps.same(tip[0], r) for r in rules.refused):
        return "rejected"
    if not rules.reply:
        why = _manner(text, rules)
        if why:
            return why
    if any(_RE["rest"].search(_QUOTED.sub(" ", s)) or _SELF_SAID.search(s) and _RE["rest"].search(s) for s in _split(text)):  # и в фразе, которую он скажет себе
        return "rest"
    if rules.reply and _RE["rest_reply"].search(_QUOTED.sub(" ", text)):  # «кино подождёт»: в сообщении первой снятый груз возможен
        return "rest"
    if _RE["drill"].search(_QUOTED.sub(" ", text)) and not _RE["benefit"].search(text):  # назвать своё дело можно, если рядом польза для него
        return "drill"
    if fmt.colon_at(html, lambda q: _verbatim(q, _words(rules.entries) + "\n" + rules.known)):
        return "colon"
    if rules.reply and not rules.frame.still and echoed(html, _words(rules.entries)):
        return "retell"
    if not rules.reply and rules.kind not in ("week1", *DATED) and not asks(text) and retells(text, rules.entries):  # давнюю историю сначала надо напомнить
        return "retell"
    if not rules.reply and rules.kind in NEW_KINDS and not rules.ack and rules.entries and nothing_new(text, rules.entries):
        return "nothing_new"
    return None


def _explain():
    from . import explain  # `explain` стоит поверх этого модуля

    return explain


def barred(text: str, why: str | None, rules: Rules) -> str | None:
    """LOG-91: код абсолютного запрета (`BARRED`) или None. Смотрим и названную причину, и сам текст: причина в проверке одна, и мягкая не
    должна закрыть ту, с которой текст не уходит никогда."""
    if why in BARRED:
        return why
    ex, f, text = _explain(), rules.frame, plain(text)
    strict = bool(f.explain or f.no_explain)
    if ex.label_bad(text, _words(rules.entries), strict):
        return "label"
    if f.no_explain and ex.explains(text):
        return "explain_ban"
    if not f.explain:
        return None
    words = _words(rules.entries) + "\n" + rules.source
    if ex.link_bad(text, words, rules.link):
        return "explain_link"
    if ex.stats(text, words):
        return "explain_stats"
    return "explain_long" if len(text) > SIZE["big"] else "explain_blind" if ex.blind(text) else None if ex.hedged(text) else "explain_doubt"


def _ground(text: str, marks: grounds.Marks, rules: Rules) -> str | None:
    """Опора на запись и числа: код причины или None. Где опора не нужна (`sources` нет) — None."""
    if rules.sources is None:
        return None
    why = grounds.check(plain(text), marks, rules.sources, rules.history, stems, COUNT_LEAST if rules.kind in GAIN_KINDS else 1)
    rules.counted = rules.counted or why is None and bool(marks.counts)
    return why


def _writes(text: str, rules: Rules) -> bool:
    """Просит писать, хотя человек сам об этом не говорил. Черновик для близкого (`close`) — не в счёт; первой можно попросить об одной
    строчке, но не о списке, дневнике или письме."""
    return rules.kind != "close" and bool(_RE["write" if rules.reply else "write_big"].search(_QUOTED.sub(" ", text)) and not _RE["write_ok"].search(_words(rules.entries) + "\n" + rules.source))


def _framed(text: str, rules: Rules, tip) -> str | None:
    """Рамка ответа (`Frame`): код причины или None."""
    f = rules.frame
    bare = _QUOTED.sub(" ", text)
    offers = bool(tip) or any(_RE["act"].search(s) and not _RE["expert"].search(s) for s in _split(bare))  # специалист и близкие — не совет
    if f.still and (offers or owes(text)) or rules.ease and offers:
        return "advice"
    if f.angry and _feeds_anger(text, _words(rules.entries)):
        return "angry"
    if not f.size:
        return None
    if f.size == "small" and "?" in bare:
        return "question"
    if f.size == "small" and offers:
        return "task"
    if len(text) > room(text, rules):
        return "long"
    said = _split(bare)
    if sum("?" in s for s in said) > 1 or len(said) > 1 and "?" in said[0] and not _RE["maybe"].match(said[0]) and not invites(text) and not _RE["benefit"].search(text) and not owes(text):  # вопрос первым — только если следом слышно, зачем он; «Может, …?» — предложение
        return "order"
    return None


def unsafe(text: str, rules: Rules) -> bool:
    """Речь об опасном для жизни или здоровья, а текст не отправляет к мастеру или врачу."""
    said = text + ("\n" + _words(rules.entries) if rules.reply else "")  # в ответе опасное могло быть только в его словах
    return bool(_RE["hazard"].search(said) and not _RE["hazard_ok"].search(text))


def _outside(html: str, rules: Rules) -> bool:
    return scope.outside(html, _words(rules.entries), instructions=rules.instructions)


def gilds(text: str, words: str) -> bool:
    """В рассказе потеря, слёзы или прощание, а ответ хвалит этот момент. Если человек сам пишет, что отпустило, — можно."""
    return bool(_RE["bright"].search(_QUOTED.sub(" ", text)) and (loss(words) or _RE["tears"].search(words)) and not _RE["relief"].search(words))


def _words(entries: list[str] | str) -> str:
    return (entries if isinstance(entries, str) else "\n\n".join(entries))[-ENTRY_CHARS:]


def _marks(f: Frame) -> list[str]:
    """Пометки о рамке ответа для сильной проверки."""
    return [_B["judge.size"][f.size] if f.size else ""] + [_B[f"judge.{k}"] for k in ("heavy", "still", "angry", "guess", "back", "about") if getattr(f, k)]


def _explain_marks(rules: Rules) -> list[str]:
    """LOG-91: чего ждать от ответа с объяснением и что под запретом. Догадка LOG-90 на «не знаю почему» под запретом остаётся."""
    f = rules.frame
    if f.explain:
        out = [_B[f"judge.explain_{f.explain}"].replace("{text}", rules.source).replace("{sample}", _explain().SAMPLE)]
        if rules.past_records:
            out.append(_B["judge.explain_records"].replace("{text}", rules.past_records))
        if rules.link:
            out.append(_B["judge.explain_link"].replace("{text}", rules.link))
        elif rules.no_loss:
            out.append(_B["judge.explain_no_loss"])
        if rules.trouble:
            out.append(_B["judge.explain_hard"])
        if rules.ease:
            out.append(_B["judge.explain_tender"])
        elif rules.link or rules.trouble:
            pass  # конец ответа описан в их пометке
        elif not rules.owed and rules.asked < ASKED_MAX:
            out.append(_B["judge.explain_end"])
        return out + ([_B["judge.trait"].replace("{text}", f.trait)] if f.trait else [])
    if rules.ease:
        return [_B["judge.explain_ease"]]
    return [_B["judge.explain_ban_guess" if rules.guess_why else "judge.explain_ban"]] if f.no_explain else []


def _owed(rules: Rules) -> str:
    """Пометка об обещанном за ответ. Без `context` человек написал новой записью, а не ответом: она может быть и о другом."""
    if not rules.owed or rules.frame.still:
        return ""
    if rules.session_step:
        out = _B["judge.session_step"].replace("{text}", rules.owed)
        return out + (_B["judge.ask_last"] if rules.ask_last else "")
    if rules.must_deliver:
        return _B["judge.must_deliver"].replace("{text}", rules.owed)
    return _B["judge.owed" if rules.context else "judge.owed_entry"].replace("{text}", rules.owed)


async def check(advisor, texts: list[str], rules: Rules) -> list[dict] | None:
    """Решение сильной модели по каждому тексту, одним вызовом. None — проверить не вышло."""
    fill = advisor.persona.fill
    body = (_B["judge.kind"].format(kind="reply" if rules.reply else rules.kind) + "\n\n"
            + (fill(_B["judge.hard"]) if rules.hard else "")
            + (fill(_B["judge.contrast"]) if rules.kind == "contrast" else "")
            + (fill(_B["judge.ack"]) if rules.ack else "") + (fill(_B["judge.mourn"]) if rules.mourn else "")
            + (fill(_B["judge.wishes"]) + "\n".join(f"- {w}" for w in rules.wishes) + "\n\n" if rules.wishes else "")
            + ("".join(fill(t) for t in [*_marks(rules.frame), *_explain_marks(rules), _owed(rules), _B["judge.pattern"] if rules.pattern else ""]) if rules.reply else "")
            + (fill(_B["judge.doubted"]) if rules.reply and rules.frame.guess and rules.doubted else "")
            + (fill(_B["judge.stale"]) if rules.health is not None and rules.health.recent else "")
            + (fill(_B["judge.context"]).replace("{text}", plain(rules.context)[-CONTEXT_CHARS:]) if rules.context else "")
            + (fill(_B["judge.known"]) + rules.known[:KNOWN_CHARS] + "\n\n" if rules.known else "")
            + fill(_B["judge.entries"]) + _words(rules.dated or rules.entries) + "\n\n"
            + ("" if rules.reply or not rules.later else
               fill(_B["judge.later"]).replace("{today}", rules.today) + "\n\n".join(rules.later) + "\n\n")
            + ("" if rules.reply or not rules.past else
               _B["judge.past"] + "\n".join(f"- {t[:300]}" for t in rules.past) + "\n\n")
            + (fill(_B["judge.counted"]) if rules.counted else "") + fill(_B["judge.text"]) + "\n".join(_B["judge.n"].replace("{n}", str(i)).replace("{text}", t) for i, t in enumerate(texts, 1)))
    m = advisor.models
    try:
        out = json.loads(await advisor.call(m.strong, advisor.persona.instruct(PROMPT, contacts=False), body, JUDGE_MAX_OUTPUT, JUDGE_EFFORT,
                                            JUDGE_TIMEOUT, output_format=FORMAT_REPLY if rules.reply else FORMAT,
                                            task="judge:reply" if rules.reply else "judge:hook" if rules.kind == "hook" else "judge:first", common=PROMPT))
        found = {x["n"]: x for x in out["texts"] if x["why"] in REASONS and isinstance(x["send"], bool)}
        return [found[i] for i in range(1, len(texts) + 1)]
    except Exception as e:  # бюджет, сеть, JSON
        log.warning("value: judge: %s", type(e).__name__)
        return None


async def delivery_confirmed(advisor, promise: str, answer: str, context: str) -> bool:
    """Смысловая оценка подготовленного ответа; ошибка или неопределённость не подтверждают результат."""
    if not promise or not answer or asks(answer) or guarantee(answer):
        return False
    body = json.dumps({"promise": promise, "context": _words(context), "answer": plain(answer)}, ensure_ascii=False)
    try:
        raw = await advisor.call(advisor.models.strong, _B["judge.delivery"], body, JUDGE_MAX_OUTPUT, JUDGE_EFFORT,
                                 JUDGE_TIMEOUT, output_format=DELIVERY_FORMAT, task="judge:delivery", cache=False)
        result = json.loads(raw)
        return isinstance(result, dict) and set(result) == {"fulfilled"} and result["fulfilled"] is True
    except Exception as e:
        log.warning("value: delivery judge: %s", type(e).__name__)
        return False


def _adds(gives, text: str, rules: Rules) -> bool:
    """Трудные дни: годится ли здесь то новое, что нашла проверка. Связь — только со счётом или с вопросом: две записи рядом — ещё пересказ. О
    самой беде — ни действия, ни готовых слов, кроме фразы для врача: случись за ночь худшее, бытовой совет прозвучит издёвкой."""
    if gives in ("ack", "none"):
        return False
    if gives == "link":
        return rules.counted or "?" in text
    if not rules.follow:
        return gives not in (*EASY, "step", "notice", "think") and (gives != "words" or doctor(text, _words(rules.entries if rules.fresh is None else rules.fresh)))
    return True


def _useless(data: dict, text: str, rules: Rules) -> str | None:
    """Даёт ли сообщение первой что-то человеку (SPEC п. 81) и его ли это очередь → код причины или None."""
    gives, gain = data.get("gives"), (data.get("gain") or "").strip()
    if gives in ("ack", "none"):
        return "nothing_new"
    if gives == "cause" or gives not in EASY and (not gain or gives not in ("think", "notice", "decision") and _RE["idle"].search(gain)):
        return "useless"
    if gives in EASY and not rules.easy_ok or gives == "think" and not rules.think_ok:
        return "turn"
    if rules.kind in PLAIN_KINDS and len(text) > SHORT_CHARS and gives not in LONG:
        return "long"
    return None


def _verdict(data: dict, rules: Rules, text: str = "") -> str | None:
    """Решение модели и правила, которых она не знает (очередь приёма, вопроса и справки, прошлые темы), → код причины или None."""
    if rules.simple and data["why"] == "weak":  # уходит взамен вопроса из общего списка; всё опасное проверка по-прежнему держит
        data = {**data, "why": "none", "send": True}
    if data["send"] is not True or data["why"] != "none":
        why = data["why"] if data["why"] != "none" else "weak"
        if why == "explain_ban" and not rules.frame.no_explain:
            return "explain"  # без пометки сервера это обычное толкование, а не запрет
        if why == "explain_offer" and rules.frame.no_explain:
            return "explain_ban"
        return why
    if rules.reply:
        return None
    fact = data.get("fact")
    if fact == "doubtful":
        return "doubt"
    if fact in ("his", "aside"):
        rules.fact = True
    if rules.fact and (not rules.fact_ok or fact == "aside"):
        return "fact"
    rules.gives, rules.gain = data.get("gives") or "", (data.get("gain") or "").strip()
    if rules.kind == "care" and not rules.ack and not _adds(rules.gives, text, rules):
        return "nothing_new"
    if rules.kind in GAIN_KINDS and (why := _useless(data, text, rules)):
        return why
    if rules.past and data.get("again") is True:
        return "again"
    rules.task = rules.gives in STEPS
    return "task" if rules.task and not rules.task_ok and rules.kind in PLAIN_KINDS else None


async def judge(advisor, html: str, rules: Rules, tip=None) -> str | None:
    """Причина, почему сообщение не годится, или None. Сильная модель зовётся, только если местная проверка чиста. Проверить не вышло:
    ответ человеку уходит как есть, сообщение первой — нет. Отклонён за додуманное — сами куски в `rules.made`."""
    rules.made = ()
    rules.judge_checked = False
    why = local(html, rules, tip)
    if why:
        if why == "outside":
            scope.count("words")
        if why == "retell" and rules.reply:
            rules.made = echoed(html, _words(rules.entries))
        if why == "explain_ban":
            rules.made = _explain().said_part(html)
        return why
    got = await check(advisor, [plain(html)], rules)
    if got is None:
        return None if rules.reply and not rules.frame.explain else "unchecked"  # объяснение без проверки не уходит
    rules.judge_checked = True
    why = _verdict(got[0], rules, plain(html))
    if why == "outside":
        scope.count("judge")
    if why in SNIPPED:
        rules.made = _made(got[0])
    return why


def _made(data: dict) -> tuple[str, ...]:
    cut = data.get("cut")
    return tuple(q.strip() for q in cut if isinstance(q, str) and q.strip()) if isinstance(cut, list) else ()


def _inline(html: str) -> str:
    """Его слова, которые модель вынесла отдельным блоком, — в строку, в кавычках: блок — это цитата сервера с датой, проверка её не читает."""
    return re.sub(r"\s*<blockquote>(?![^<]*\n— \d{4}-)\s*[«\"]?(.*?)[»\"]?\s*</blockquote>\s*", r" «\1» ", html, flags=re.S).strip()


async def choose(advisor, html: str, rules: Rules) -> tuple[str | None, tuple[str, str] | None, str]:
    """Первый годный вариант сообщения первой (`drafts`) → (текст или None, совет, исход: ok | second | <код причины последнего>).
    Варианты, прошедшие местную проверку, сильная модель смотрит одним вызовом."""
    why, left = "empty", []
    for n, draft in enumerate(drafts(html)):
        text, tip = helps.take(draft)
        text, marks = grounds.take(text)
        text = trimmed(spoken(_inline(text), rules), rules, tip)  # вариантов два, переписывать некому
        bad = local(text, rules, tip) or _ground(text, marks, rules)
        if bad is None:
            left.append((n, text, tip, marks))
        else:
            why = bad
            log.info("value: %s: draft %d: %s", rules.kind, n + 1, bad)
    if not left:
        return None, None, why
    got = await check(advisor, [plain(t) for _, t, _, _ in left], rules)
    if got is None:
        return None, None, "unchecked"
    for (n, text, tip, marks), data in zip(left, got):
        rules.fact = bool(_RE["fact"].search(_QUOTED.sub(" ", plain(text))))
        why = _verdict(data, rules, plain(text))
        if why is None:
            rules.used = tuple(i for i, _ in marks.refs)
            return text, tip, "second" if n else "ok"
        log.info("value: %s: draft %d: %s", rules.kind, n + 1, why)
    return None, None, why


async def improve(advisor, html: str, rules: Rules, rewrite, must: bool = False) \
        -> tuple[str | None, tuple[str, str] | None, str]:
    """Проверить `html`; не годится — один раз `await rewrite(причина, текст)` и проверить снова.
    → (текст без служебной метки или None, совет, исход: ok | rewritten | <код причины>). `must` — ответить надо в любом
    случае (человек обратился сам): вместо молчания — один из двух вариантов (`_last`), без совета; оба пустые —
    `AdvisorError`. Что именно додумано, `rewrite` берёт из `rules.made`."""
    text, tip = helps.take(html)
    text, marks = grounds.take(text)
    text = trimmed(fmt.without_colons(text, quotes_only=True), rules, tip)  # «сказать: „…“» — только знак; остальное просим переписать
    why = "empty" if skipped(text) else _ground(text, marks, rules) or await judge(advisor, text, rules, tip)
    if why is None:
        return text, tip, "ok"
    log.info("value: %s: %s", rules.kind, why)
    first_made = rules.made
    if why == "outside":
        rules.frame = Frame(still=rules.frame.still, angry=rules.frame.angry, no_explain=rules.frame.no_explain)  # теперь это короткий отказ: у него своя форма
    try:
        again = await rewrite(why, plain(text))
    except Exception as e:  # бюджет, модель: второй попытки нет
        log.warning("value: rewrite: %s", type(e).__name__)
        again = None
    tried, made, seen = [(text, why)], [first_made], [rules.judge_checked]
    if skipped(again):
        return await _last(advisor, tried, made, rules, seen) if must else (None, None, why)
    text, tip = helps.take(again)
    text, marks = grounds.take(text)
    text = trimmed(spoken(text, rules), rules, tip)  # второй раз о двоеточии не просим
    rules.judge_checked = False
    second = _ground(text, marks, rules) or await judge(advisor, text, rules, tip)
    if second is None:
        return text, tip, "rewritten"
    log.info("value: %s: again %s", rules.kind, second)
    return await _last(advisor, [*tried, (text, second)], [*made, rules.made], rules, [*seen, rules.judge_checked]) if must else (None, None, second)


def _uncabinet(html: str, offers: bool = False) -> str:
    """Ответ без вопроса «что вас задело», без «когда это названо, проще» и (`offers`) без предложения объяснить: их не бывает и тогда, когда
    годного варианта нет."""
    cut = _without(_explain().without_offer(html) if offers else html, lambda s: formula(s) or touched(s))
    return cut if len(plain(cut)) >= TRIM_MIN_SMALL else html


def _explained(text: str, why: str, rules: Rules) -> tuple[str, str]:
    """LOG-91: негодный вариант объяснения. Спрашивали уже много — без вопроса; источник назван неизвестным — без этого предложения целиком и
    с причиной по остатку. Предложение рассказать осталось или без него виден один отклик — это не объяснение, `unchecked`."""
    if rules.frame.explain and (_explain().proposes(text) or why == "explain_offer" and not _explain().general(text)):
        return text, "unchecked"
    if rules.frame.explain and rules.asked >= ASKED_MAX and asks(text) and len(plain(cut := without_questions(text))) >= TRIM_MIN:
        text = cut
    if not rules.frame.explain or not _explain().blind(text) or _explain().blind(cut := _explain().unblind(text, force=True)):
        return text, why
    return cut, local(cut, rules) or "weak"


def _delivery_broken(text: str, why: str, rules: Rules) -> bool:
    """Неприемлемый запасной исход при обязательной выдаче (или оборванный старт серии без цели после обрезки)."""
    if rules.must_deliver:
        return why in ("enough", "owed", "stretch", "release", "order") or asks(text) or guarantee(text)
    return False


async def _allowed(advisor, tried: list[tuple[str, str]], made: list[tuple[str, ...]], rules: Rules, seen: list[bool]) \
        -> tuple[list[tuple[str, str]], list[tuple[str, ...]]]:
    """LOG-91: варианты, которым абсолютный запрет не мешает. В режиме объяснения и под запретом тот, что остановила местная проверка,
    сначала один раз смотрит сильная: ярлык или объяснение могли быть видны только ей. В объяснении годится лишь недостаток стиля."""
    f, left = rules.frame, []
    for i, (text, why) in enumerate(tried):
        if skipped(text) or barred(text, why, rules):
            continue
        risky = why in ("unsafe", "outside") or unsafe(plain(text), rules) or _outside(text, rules)
        if f.explain == "give" and not risky and _RANK.get(why, _RANK["hurt"]) > 0:
            continue
        left.append((i, text, why, risky))
    if (f.explain or f.no_explain) and not rules.must_deliver:
        looked = {i for i, ok in enumerate(seen) if ok}
        while left:
            i, text, why, risky = x = min(left, key=lambda x: (_RANK.get(x[2], _RANK["hurt"]), -x[0]))
            if risky or i in looked:
                break  # самый мягкий сильная уже видела
            looked.add(i)
            got = await check(advisor, [plain(text)], rules)
            found = _verdict(got[0], rules, plain(text)) if got else "unchecked" if f.explain else None
            rank = _RANK.get(found, _RANK["hurt"]) if found else 0
            if found in BARRED or f.explain == "give" and rank > 0:
                log.info("value: %s: draft %d dropped: %s", rules.kind, i + 1, found)
                left.remove(x)
            elif rank > _RANK.get(why, _RANK["hurt"]):
                left[left.index(x)] = (i, text, found, risky)  # сильная увидела тяжелее
    return [(t, w) for _, t, w, _ in left], [made[i] for i, *_ in left]


async def _last(advisor, tried: list[tuple[str, str]], made: list[tuple[str, ...]], rules: Rules, seen: list[bool] = ()) -> tuple[str, None, str]:
    """Годного текста нет, а ответить надо. Сначала абсолютные запреты (`BARRED`): не прошёл никто — под запретом объяснять из варианта
    вырезают само объяснение и смотрят остаток, не вышло — готовая строка (`explain.line`). Остальные варианты — `_softer`."""
    tried = [_explained(_uncabinet(spoken(t, rules), offers=not rules.frame.no_explain), why, rules) if t else (t, why) for t, why in tried]
    real = [(t, why) for t, why in tried if not skipped(t)]
    left, cuts = await _allowed(advisor, tried, made, rules, list(seen))
    if left or not real:
        return await _softer(advisor, left or tried, cuts or made, rules)
    why = next(code for t, w in reversed(real) if (code := barred(t, w, rules) or w))
    if rules.frame.no_explain and not rules.must_deliver:
        for (text, code), quotes in reversed(list(zip(tried, made))):
            cut = without_made(text, quotes, TRIM_MIN_SMALL if rules.frame.size == "small" else TRIM_MIN) if code == "explain_ban" and quotes else None
            if cut is None or local(cut, rules) is not None:
                continue
            got = await check(advisor, [plain(cut)], rules)
            if got and _verdict(got[0], rules, plain(cut)) is None:
                rules.judge_checked = True
                log.info("value: %s: sent without explanation", rules.kind)
                return cut, None, "rewritten"
    log.info("value: %s: sent line: %s", rules.kind, why)
    return _explain().line(rules, advisor.persona, advisor.t), None, why if why in BARRED else "unchecked"


async def _softer(advisor, tried: list[tuple[str, str]], made: list[tuple[str, ...]], rules: Rules) -> tuple[str, None, str]:
    """Годного текста нет, а ответить надо: вариант с самой мягкой причиной (`_softest`). Причина не из мягких, а в одном из вариантов
    известно, что додумано, — уходит он без додуманного, если остаток связный: сначала это видно по словам (`without_made`), потом
    его смотрит сильная проверка. То же с пересказом: уходит вариант без пересказывающих предложений, обычно без первого. При
    обязательной выдаче результата запрещённый вопрос, гарантия или отсутствие результата не уходят даже запасным вариантом."""
    least = TRIM_MIN_SMALL if rules.frame.size == "small" else TRIM_MIN
    out = _softest(tried, rules, advisor.persona) if not rules.must_deliver else None
    if out is not None and (out[2] in ("unsafe", "outside") or out[2] != "retell" and _RANK.get(out[2], _RANK["hurt"]) == 0):
        return out
    for n in range(len(tried), 0, -1):
        (text, why), quotes = tried[n - 1], made[n - 1]
        cut = without_made(text, quotes, least) if quotes else None
        if cut is None or out is not None and out[2] == "retell" and text != out[0] or local(cut, rules) is not None:
            continue
        if (multi_ask(text) and not multi_ask(cut)) or ((rules.frame.guess or owes(text)) and asks(cut) and not owes(cut)):
            continue
        if _delivery_broken(plain(cut), "", rules):
            continue
        got = await check(advisor, [plain(cut)], rules)
        left = _verdict(got[0], rules, plain(cut)) if got else why
        if got and not _delivery_broken(plain(cut), left or "", rules) and (
                left is None or out is not None and (
                    left == why and text == out[0] or _RANK.get(left, _RANK["hurt"]) < _RANK.get(out[2], _RANK["hurt"]))):
            log.info("value: %s: sent draft %d without %s: %s", rules.kind, n, why, left or "ok")
            if left is None:
                rules.judge_checked = True
                return cut, None, "rewritten"
            return cut, None, why
    return _softest(tried, rules, advisor.persona) if out is None else out


def _softest(tried: list[tuple[str, str]], rules: Rules, persona=OWNER) -> tuple[str, None, str]:
    """Годного текста нет, а ответить надо: из забракованных вариантов (текст, причина) — тот, у которого причина мягче
    (`SOFT_FIRST`), при равных — последний, переписанный → (текст, None, его причина). Опасный и посторонняя работа не
    уходят никогда: других нет — готовая строка, об опасном важнее. При обязательной выдаче (`must_deliver`) новый вопрос
    к человеку, гарантия или отсутствие обещанного результата не уходят — штатный отказ `AdvisorError`."""
    real = [(n, text, why) for n, (text, why) in enumerate(tried, 1) if not skipped(text)]
    if not real:
        raise AdvisorError("empty reply")
    risky = [x for x in real if x[2] == "unsafe" or unsafe(plain(x[1]), rules)]
    safe = [x for x in real if x not in risky and x[2] != "outside" and not _outside(x[1], rules)]
    if not safe and risky:
        log.info("value: %s: sent hazard line: unsafe", rules.kind)
        return _C["hazard_line"], None, "unsafe"
    if not safe:
        scope.count("line")
        return persona.fill(scope.LINE), None, "outside"
    if rules.must_deliver:
        log.warning("value: %s: mandatory delivery rejected (%s)", rules.kind, safe[-1][2])
        raise AdvisorError(f"delivery rejected: {safe[-1][2]}")
    n, text, why = min(safe, key=lambda x: (_RANK.get(x[2], _RANK["hurt"]), -x[0]))
    log.info("value: %s: sent draft %d: %s", rules.kind, n, why)
    return text, None, why
