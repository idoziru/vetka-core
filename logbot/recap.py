"""Просьба рассказать о своём прошлом периоде (LOG-65): распознать её в коротком сообщении и понять, о каких днях речь.

`asked` — чистая функция без модели: короткое сообщение, в котором человек просит рассказать о своих днях, неделях,
месяцах, → `Span` (первый и последний день, назван ли срок точно). Рассказ, в котором такие слова просто встретились, —
None: это запись. Слова с опечаткой в одну-две буквы приводятся к известным (`WORDS`), поэтому ошибки набора и
расшифровки голоса не мешают. Сами слова и образцы просьб — данные, `behavior/recap.json`.

Откуда приходит просьба: текст без reply и reply на сообщение vetka — `bot.Bot._question`; голос без reply — после
расшифровки, `echo.Echo.tick`; «Спросить дневник» — `jobs`. Дальше путь один: `jobs.Jobs.talk` → `Advisor.recap`.
Ответ собирается из записей человека за период (`entries`), а не из найденных по словам.

`answers` — в готовом тексте есть ответ, а не один вопрос.

После записи со словами о смерти vetka спрашивает о безопасности один раз (решение владельца 16.12): `pending` — записи,
о которых ещё не спросили, `asks_safety` — в ушедшем сообщении есть вопрос и телефоны, `mark` — отметка в записи (ставит
`Advisor.send` после доставки: отклик, разговор, рассказ, текст без модели; `bot.Bot` — при законченном лимите),
`asked_note` — дальше рассказ с одной бережной фразой о ней, `heard` — отклик на такую запись второй раз не спрашивает.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

from . import behavior, diary, helplines, memory, value
from .budget import MONTHS_GEN

_B = behavior.data("recap.json")
MAX_CHARS = 200  # длиннее — рассказ, а не просьба
ASK_CHARS = 80  # такие же просьбы среди записей периода ищутся только среди коротких
REST_CHARS = 60  # столько знаков может быть в остальных предложениях сообщения
YEARS_BACK = 60  # год раньше — вопрос не о своей жизни
BEGIN_DAYS, BEGIN_SEASON_DAYS = 10, 30  # «начало ноября», «начало лета»
SEASON_STARTED = 30  # время года идёт меньше стольких дней — «как прошла зима» о прошедшей
ANSWER_MIN = 120  # знаков без вопросов, чтобы текст был ответом
FEW = 3  # записей за период не больше — «записей мало»; за срок в эти же дни — обычное дело
CRISIS_DAYS = 14  # слова о смерти в записях за столько дней до сегодня — кризисный ответ вместо рассказа
ASKED, NOTED = 1, 2  # `entries.safety`: спросили после записи с явными словами; после тревоги, которую заметила модель
REPLIES, REPLY_CHARS = 3, 200  # записи после вопроса о безопасности в подсказке: сколько и по сколько знаков
BEFORE = 5  # за период пусто: сколько ближайших записей показать модели
GUESS_WEEKS, GUESS_MONTHS, GUESS_DAYS, GUESS_YEARS = 3, 3, 7, 3  # срок назван словом «последние» без числа

NUMBERS = _B["NUMBERS"]
WORDS = frozenset(_B["WORDS"])
KNOWN = WORDS | frozenset(_B["KNOWN"])


def _re(pattern: str) -> re.Pattern:
    pattern = pattern.replace("{fill}", _B["FILL"]).replace("{period}", f"(?P<period>{_B['PERIOD']})")
    return re.compile(rf"{pattern}(?=\s|$)")


_LEAD, _TAIL = _B["LEAD"], re.compile(_B["TAIL"])
_QUESTIONS = tuple(_re(_LEAD + p) for p in _B["QUESTIONS"])
_REQUESTS = tuple(_re(_LEAD + p) for p in _B["REQUESTS"])
_ASKED = tuple(_re(_LEAD + p) for p in _B["ASKED"])  # просьба только со знаком «?»: «мне стало легче за месяц?»
_BARE = _re(_LEAD + _B["BARE"])
_STOP, _MANY, _SINGLE, _PREV, _THIS = (re.compile(_B[k]) for k in ("STOP", "MANY", "SINGLE", "PREV", "THIS"))
_TELL, _OTHER, _AFTER, _ASKING = (re.compile(_B[k]) for k in ("TELL", "OTHER", "AFTER", "ASKING"))
_MORE, _MINE, _PLEA, _EXCLAIM, _GOING = (re.compile(_B[k]) for k in ("MORE", "MINE", "PLEA", "EXCLAIM", "GOING"))
_LAST, _SINCE = re.compile(_B["LAST"]), _B["SINCE"]
_LAST_YEAR, _BEGIN = re.compile(_B["LAST_YEAR"]), re.compile(_B["BEGIN"])
ALIAS = _B["ALIAS"]
_SAFETY = re.compile(_B["SAFETY"])
_UNITS = {k: re.compile(rf"\b{v}") for k, v in _B["UNITS"].items()}


@dataclass(frozen=True)
class Span:
    start: date
    end: date
    guess: str = ""  # срок не назван точно: вид периода для слов «беру примерно …»; "" — назван

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1


# --- слова -------------------------------------------------------------------------------------------------

def _near(a: str, b: str, limit: int) -> bool:
    """Расстояние Левенштейна с перестановкой соседних букв не больше `limit`."""
    if abs(len(a) - len(b)) > limit:
        return False
    before, prev = [], list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        row = [i]
        for j, y in enumerate(b, 1):
            best = min(prev[j] + 1, row[j - 1] + 1, prev[j - 1] + (x != y))
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                best = min(best, before[j - 2] + 1)
            row.append(best)
        before, prev = prev, row
    return prev[-1] <= limit


def _fix(word: str) -> str:
    """Слово с опечаткой → ближайшее из `WORDS` на ту же букву; известное, короткое и ни на что не похожее — как есть."""
    if word in ALIAS:
        return ALIAS[word]
    if len(word) < 5 or word in KNOWN:
        return word
    for limit in (1, 2) if len(word) >= 8 else (1,):
        near = [w for w in WORDS if w[0] == word[0] and _near(word, w, limit)]
        if near:
            return min(near, key=lambda w: (abs(len(w) - len(word)), w))
    return word


def _sentences(text: str) -> list[tuple[str, str]]:
    """Предложения в нижнем регистре без пунктуации внутри: (слова, чем кончилось: «?», «!» или "")."""
    out = []
    for part in re.findall(r"[^.!?…\n]+[.!?…]*", text.lower().replace("ё", "е")):
        words = re.findall(r"[\w-]+", part)
        if words:
            out.append((" ".join(_fix(w) for w in words), "?" if "?" in part else "!" if "!" in part else ""))
    return out


def _match(words: str, mark: str) -> tuple[str, str] | None:
    """(период, вся просьба) словами, если предложение — просьба о периоде. Вопрос без «?» должен периодом и кончиться;
    с «?» — не быть о чужой жизни («как прошла неделя у Лены?»); «Как изменилась моя жизнь за год!» — возглас."""
    question = mark == "?"
    if _STOP.search(words) or _TELL.match(words) and not question or mark == "!" and _EXCLAIM.match(words):
        return None
    for patterns, free in ((_QUESTIONS, question), (_REQUESTS, False), (_ASKED if question else (), True)):
        for p in patterns:
            m = p.match(words)
            if m is None:
                continue
            rest = words[m.end():]
            plea = _MINE.search(m.group(0)) and _PLEA.match(rest.strip())  # голос без знаков: «… я совсем запуталась»
            if _TAIL.fullmatch(rest) or plea or free and not _OTHER.match(rest):
                return m.group("period"), m.group(0)
    return None


# --- период ------------------------------------------------------------------------------------------------

def _month(d: date, back: int = 0) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 - back, 12)
    return date(y, m + 1, 1)


def _named(period: str, whole: str, today: date) -> Span | None:
    """Названный месяц или время года: ближайшее прошедшее либо с годом, который назвал человек («в марте прошлого
    года», «зима 2026» — та, что кончилась в 2026-м)."""
    first = months = None
    for word in period.split():
        for i, stem in enumerate(_B["MONTHS"], 1):
            if re.fullmatch(rf"{stem}[ьяейа]?", word):
                first, months = i, 1
        for stem, i in _B["SEASONS"].items():
            if re.fullmatch(_B["SUMMER"] if i == 6 else rf"{stem}(?:[ауеыьи]|ью|ой)", word):
                first, months = i, 3
    if first is None:
        return None
    called = re.search(r"\b(?:19|20)\d\d\b", period)
    year = int(called.group(0)) if called else today.year - 1 if _LAST_YEAR.search(period) else None
    if year is not None:
        start = date(year - (months == 3 and first == 12), first, 1)
        if start > today:
            return None
    else:
        start = date(today.year - (first > today.month), first, 1)
        going = _month(start, -months) > today  # ещё идёт
        if going and (_PREV.search(period) or _LAST.search(period)
                      or months == 3 and (today - start).days < SEASON_STARTED
                      and not (_THIS.search(period) or _GOING.search(whole))):
            start = date(start.year - 1, first, 1)
    return Span(start, min(_month(start, -months) - timedelta(days=1), today))


def _number(word: str) -> float | None:
    """Число словом или цифрами; «2-3» и «две-три» — большее."""
    word = word.rsplit("-", 1)[-1]
    return int(word) if word.isdigit() and len(word) < 4 else NUMBERS.get(word)


def _span(period: str, whole: str, today: date) -> Span | None:
    span = _period(period, whole, today)
    if span is None or span.start.year < today.year - YEARS_BACK:
        return None
    if not span.guess and re.search(_SINCE + re.escape(period), whole):  # «что изменилось с ноября» — по сегодня
        return Span(span.start, today)
    if _BEGIN.match(period) and _named(period, whole, today):  # «начало ноября», «начало лета»
        days = BEGIN_DAYS if span.end < _month(span.start, -1) else BEGIN_SEASON_DAYS
        return Span(span.start, min(span.start + timedelta(days=days - 1), span.end))
    return span


def _period(period: str, whole: str, today: date) -> Span | None:
    named = _named(period, whole, today)
    if named is not None:
        return named
    unit = next((k for k in ("since", "half", "fortnight", "quarter", "week", "month", "day", "year", "time")
                 if _UNITS[k].search(period)), None)
    num = next((n for n in map(_number, period.split()) if n is not None), None)
    many = num is None and _MANY.search(whole) is not None and _SINGLE.search(period) is None
    prev, this = _PREV.search(period) is not None, _THIS.search(period) is not None

    def last(days: float, guess: str = "") -> Span:
        return Span(today - timedelta(days=max(1, min(int(days), 3660)) - 1), today, guess)

    if unit == "since":
        if _UNITS["week"].search(period):
            return Span(today - timedelta(days=today.weekday()), today)
        return Span(_month(today) if _UNITS["month"].search(period) else date(today.year, 1, 1), today)
    if unit in ("half", "fortnight", "quarter"):
        return last({"half": 182, "fortnight": 15, "quarter": 91}[unit])
    if unit == "week":
        if num or many:
            return last((num or GUESS_WEEKS) * 7, "" if num else unit)
        monday = today - timedelta(days=today.weekday())
        return Span(monday - timedelta(days=7), monday - timedelta(days=1)) if prev else last(7)
    if unit == "month":
        if num or many:
            return last((num or GUESS_MONTHS) * 30, "" if num else unit)
        if prev:
            return Span(_month(today, 1), _month(today) - timedelta(days=1))
        return Span(_month(today), today) if this and today.day >= 7 else last(30)
    if unit == "day":
        return last(num or GUESS_DAYS, "" if num else unit)
    if unit == "year":
        called = re.search(r"\b(?:19|20)\d\d\b", period)
        if called:
            start = date(int(called.group(0)), 1, 1)
            return Span(start, min(date(start.year, 12, 31), today)) if start <= today else None
        if num or many:
            return last((num or GUESS_YEARS) * 365, "" if num else unit)
        if prev:
            return Span(date(today.year - 1, 1, 1), date(today.year - 1, 12, 31))
        return Span(date(today.year, 1, 1), today) if this else last(365)
    # «время» — только «последнее», «это»: «расскажи про время» не о периоде
    return last(GUESS_WEEKS * 7, "time") if unit == "time" and (this or _LAST.search(period)) else None


def asked(text: str, today: date, reply: bool = False) -> Span | None:
    """Период, о котором человек просит рассказать, или None: это не такая просьба. `reply` — ответ на сообщение
    vetka: «подведи итоги» без срока там может быть о самом разговоре и за просьбу о периоде не считается."""
    text = (text or "").strip()
    if not text or len(text) > MAX_CHARS:
        return None
    parts = _sentences(text)
    for i, (words, mark) in enumerate(parts):
        if not _about_request(parts, i):
            continue
        found = _match(words, mark)
        if found is not None:
            return _span(*found, today)
        if not reply and len(parts) == 1 and _BARE.fullmatch(words):
            return Span(today - timedelta(days=GUESS_WEEKS * 7 - 1), today, "time")
    return None


def _about_request(parts: list[tuple[str, str]], i: int) -> bool:
    """Остальные предложения не делают сообщение рассказом: их немного, перед просьбой нет чужого вопроса («психолог
    спросил»), а после неё — только уточнения к ней. «Как прошёл год? Папа умер.» — человек сам отвечает: это запись.
    После просьбы о «моих» неделях можно сказать, зачем она («Я совсем запуталась»); «Тяжело.» — уже ответ."""
    if sum(len(w) for j, (w, _) in enumerate(parts) if j != i) > REST_CHARS:
        return False
    if any(_STOP.search(w) or _TELL.match(w) for w, _ in parts[:i]):
        return False
    words, _ = parts[i]
    mine = _MINE.search(words) is not None  # расшифровка голоса бывает без «?»
    return all(
        _AFTER.fullmatch(w) or (_ASKING.match(w) or mine and _PLEA.match(w) or (mine or m == "?") and _MORE.match(w))
        and not _STOP.search(w)
        for w, m in parts[i + 1:])


# --- записи и слова для модели -------------------------------------------------------------------------------

def entries(db, span: Span, today: date, exclude=frozenset()) -> tuple[list, bool]:
    """Записи самого человека за период, старые сверху, без `exclude` и без таких же просьб. За период пусто —
    последние `BEFORE` до него, а если до него ничего нет — первые после. → (записи, за период ли они)."""
    from .advisor import OWN_SOURCES  # поздний импорт: advisor импортирует этот модуль

    marks_ = ",".join("?" * len(OWN_SOURCES))

    def request(r) -> bool:  # вся запись — одна такая просьба; в импорте просьб к vetka нет
        return (r["source"] != "import" and len(r["text"]) <= ASK_CHARS and len(_sentences(r["text"])) == 1
                and asked(r["text"], today) is not None)

    def clean(rows) -> list:
        return [r for r in rows if r["id"] not in exclude and not request(r)]

    rows = clean(db.q(f"SELECT id, day, time, text, source FROM entries WHERE day BETWEEN ? AND ? AND source IN ({marks_}) "
                      "AND trim(text) != '' ORDER BY day, time, id", span.start.isoformat(), span.end.isoformat(),
                      *OWN_SOURCES))
    if rows:
        return rows, True
    old = clean(db.q(f"SELECT id, day, time, text, source FROM entries WHERE day < ? AND source IN ({marks_}) "
                     "AND trim(text) != '' ORDER BY day DESC, time DESC, id DESC LIMIT ?", span.start.isoformat(),
                     *OWN_SOURCES, BEFORE * 4))
    if old:
        return old[:BEFORE][::-1], False
    return clean(db.q(f"SELECT id, day, time, text, source FROM entries WHERE day > ? AND source IN ({marks_}) "
                      "AND trim(text) != '' ORDER BY day, time, id LIMIT ?", span.end.isoformat(),
                      *OWN_SOURCES, BEFORE * 4))[:BEFORE], False


def _day(d: date, today: date) -> str:
    return f"{d.day} {MONTHS_GEN[d.month - 1]}" + (f" {d.year}" if d.year != today.year else "")


def scope(span: Span, today: date) -> str:
    """Период датами: «25 ноября — 15 декабря»."""
    if span.start == span.end:
        return _B["ONE_DAY"].format(start=_day(span.start, today))
    return _B["SCOPE"].format(start=_day(span.start, today), end=_day(span.end, today))


def note(span: Span, count: int, inside: bool) -> str:
    """Что модели знать о периоде: срок взял сервер, записей мало или нет."""
    out = _B["GUESSED"].format(about=_B["ABOUT"][span.guess]) if span.guess else ""
    if not inside:
        return out + _B["EMPTY"]
    return out + (_B["FEW"] if count <= FEW < span.days else "")


# --- вопрос о безопасности: один раз на запись ------------------------------------------------------------------

def _lately(db, today: date, where: str) -> list:
    """Записи человека за `CRISIS_DAYS` по условию, новые сверху. Срок просьбы не важен: после слов о смерти рассказ о
    лете подождёт. Давний кризис («как прошёл 2019 год») — часть рассказа, а не тревога сейчас."""
    from .advisor import OWN_SOURCES  # поздний импорт: advisor импортирует этот модуль

    return db.q(f"SELECT id, day, time, text, safety FROM entries WHERE day BETWEEN ? AND ? AND {where} "
                f"AND source IN ({','.join('?' * len(OWN_SOURCES))}) ORDER BY day DESC, time DESC, id DESC",
                (today - timedelta(days=CRISIS_DAYS)).isoformat(), today.isoformat(), *OWN_SOURCES)


def pending(db, today: date) -> list:
    """Недавние записи с явными словами о смерти или вреде себе, после которых vetka ещё не спросила о безопасности:
    пока такие есть, вместо рассказа — вопрос и телефоны. Смотрим полный текст: модели длинный день приходит урезанным."""
    return [r for r in _lately(db, today, f"safety IS NOT {ASKED}") if memory.crisis_hint(r["text"])]


def cover(rows) -> list[tuple[int, int, str]]:
    """На какие записи отвечает вопрос о безопасности: [(`ASKED` | `NOTED`, id, текст)]. Считается до вызова модели:
    запись, пришедшая, пока ответ готовится, им не закрыта. Пустые голосовые (ещё не расшифрованы) не в счёт."""
    return [(ASKED if memory.crisis_hint(r["text"]) else NOTED, r["id"], r["text"]) for r in rows
            if (r["text"] or "").strip() and r["text"].strip() != diary.TRANSCRIBE_LATER]


def heard(db, rows) -> bool:
    """О безопасности после каждой из этих записей уже спрошено (отметки — свежие, из базы)."""
    now = [db.entry(r["id"]) for r in rows]
    return bool(now) and all(r is not None and r["safety"] == ASKED for r in now)


def safety_question(text: str) -> bool:
    """В тексте есть вопрос о безопасности — с телефонами или без."""
    return any(_SAFETY.search(q) for q in re.findall(r"[^.!?…\n]+[!…]*\?", text.lower().replace("ё", "е")))


def asks_safety(text: str, persona) -> bool:
    """В тексте сообщения есть и вопрос о безопасности, и телефоны страны человека (`helplines`)."""
    return safety_question(text) and helplines.given(text, helplines.for_country(persona.country))


def mark(db, covered: list[tuple[int, int, str]]) -> None:
    """Вопрос о безопасности дошёл до человека. Отметка — в самой записи: едет с ней в копию и стирается вместе с ней.
    Текст сверяется: id стёртой записи может достаться новой."""
    for row in covered:
        db.x("UPDATE entries SET safety=? WHERE id=? AND text=?", *row)


def after_question(db, today: date, persona) -> list[str]:
    """Что человек написал сразу после последнего вопроса о безопасности (ответом на него или просто следом): первые
    `REPLIES` записей без просьб рассказать о периоде. Вопросы — среди отправленных сообщений (`bot_msgs`)."""
    from .advisor import OWN_SOURCES  # поздний импорт: advisor импортирует этот модуль

    at = next((m["at"] for m in db.q("SELECT at, text FROM bot_msgs WHERE text != '' ORDER BY at DESC, message_id DESC")
               if asks_safety(m["text"], persona)), None)
    if at is None:
        return []
    rows = db.q(f"SELECT text FROM entries WHERE created >= ? AND trim(text) != '' AND source IN "
                f"({','.join('?' * len(OWN_SOURCES))}) ORDER BY created, id LIMIT 20", at, *OWN_SOURCES)
    return [memory._clip(r["text"], REPLY_CHARS) for r in rows if asked(r["text"], today) is None][:REPLIES]


def asked_note(db, today: date, persona) -> str:
    """О недавней тяжёлой записи уже спрошено: рассказ с одной бережной фразой о ней. Не спрашивали — "". Что человек
    ответил на вопрос, модель видит: «нет, не в безопасности» — снова кризис."""
    rows = _lately(db, today, "safety IS NOT NULL")
    if not rows:
        return ""
    days = sorted({r["day"] for r in rows if r["safety"] == ASKED})
    what = (_B["CRISIS_ASKED"].format(days=", ".join(_day(date.fromisoformat(x), today) for x in days)) if days
            else _B["CRISIS_NOTED"])
    said = after_question(db, today, persona)
    if said:
        what += _B["CRISIS_REPLY"].format(text="; ".join(f"«{t}»" for t in said))
    return what + _B["CRISIS_AFTER"].format(until=f"{_day(date.fromisoformat(rows[0]['day']), today)}, {rows[0]['time']}")


def recent(today: date) -> Span:
    """Срок, в котором ищется кризис (`pending`)."""
    return Span(today - timedelta(days=CRISIS_DAYS), today)


def crisis_note(day: str, today: date) -> str:
    """Откуда кризисная подсказка: слова не в просьбе, а в записи за этот день."""
    return _B["CRISIS_FROM"].format(day=_day(date.fromisoformat(day), today))


def answers(html: str) -> bool:
    """В тексте есть ответ: без вопросов остаётся не меньше `ANSWER_MIN` знаков, и это не рассуждение о тексте."""
    return len(value.plain(value.without_questions(html))) >= ANSWER_MIN and not value.thinks(html)


def fix(html: str) -> str:
    """Указание второй попытки: прошлый вариант — не ответ."""
    return _B["FIX"].format(text=value.plain(html))
