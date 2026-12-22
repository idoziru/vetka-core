"""Что vetka делает в живом разговоре (LOG-90, SPEC п. 90): как не расспрашивать в горе, держать нить без Reply и не отвечать пустым.

Здесь только признаки ситуаций и чистые правила над базой и текстом; отправляют `echo.Echo`, `jobs.Jobs.talk`, `advisor.Advisor` и
`proactive.Proactive`. Регулярки и подсказки автору текста — в закрытом `behavior/warm.json`, готовые фразы — в `texts`.
"""

from __future__ import annotations

import re

from . import behavior, fmt, value

_B = behavior.data("warm.json")
_RE = {k: re.compile(v, re.I) for k, v in _B.items() if isinstance(v, str) and k not in ("_comment", "contrast_prompt")}
HINTS: dict[str, str] = _B["hints"]
_KEEP_PHRASES = frozenset(_B["keep_phrases"])  # только эти фразы целиком получают готовый ответ
CONTRAST_PROMPT: str = _B["contrast_prompt"]

HEAVY_HOURS = _B["heavy_hours"]  # столько после тяжёлой записи разговор считается тяжёлым
HEAVY_ASKED_MAX = 2  # в горе и тяжёлом разговоре — не больше стольких вопросов подряд
ASKED_WINDOW = 86400  # вопросы старше не считаются
THREAD_SECONDS = 3600  # столько секунд после сообщения vetka новая запись — ещё тот же разговор
THREAD_KINDS = ("echo", "followup", "answer")  # и сообщения первой (`pro_…`)
THREAD_REPLICAS = 6  # реплик нити перед моделью — потолок цены и смешения тем
THREAD_CHARS = 700  # и знаков в каждой
CONFESSION_SEVERITY = 1  # тяжесть лёгкого слоя, с которой на признание шаг обязателен («заметно тяжело»)
STORY_CHARS = value.STORY_CHARS  # такая запись — рассказ: «Записала.» на неё не весь ответ
KEEP_SPOKE = 150  # столько знаков за `KEEP_WINDOW` — человек уже выговорился
KEEP_WINDOW = 7200
KEEP_WAIT = 120  # с: сколько ждать, пока запись ляжет на Диск
_WARM_CHARS = 30  # остаток после вычёркивания короче — вместо него готовая фраза


def _low(text) -> str:
    return str(text or "").replace("ё", "е").replace("Ё", "Е")


def found(key: str, text) -> bool:
    """Есть ли признак `key` в тексте. ё и е не различаются: ищем и в тексте как он есть, и без ё."""
    raw = str(text or "")
    return bool(_RE[key].search(raw) or _RE[key].search(_low(raw)))


def apology(text: str) -> bool:
    return len((text or "").strip()) <= 60 and found("apology", (text or "").strip())


def asks_previous(text: str) -> bool:
    return len((text or "").strip()) <= 120 and found("previous", (text or "").strip())


def heavy_talk(db, words: str, frame: value.Frame, now: float) -> bool:
    """Горе или тяжёлый разговор: по рамке ответа, по словам или по тяжёлой записи за последние `HEAVY_HOURS` часов."""
    if frame.heavy or frame.still or value.loss(words) or value.grave(words):
        return True
    return db.one("SELECT 1 FROM heavy_entries WHERE created >= ? AND created <= ? AND severity >= 2", now - HEAVY_HOURS * 3600,
                  now) is not None


def recall_helps(db, now: float) -> bool:
    """Человек сам говорил, что воспоминания ему помогают (за последние 90 дней)."""
    rows = db.q("SELECT text FROM entries WHERE source='tg' AND created >= ? AND text != ''", now - 90 * 86400)
    return any(found("recall_helps", r["text"]) for r in rows)


def _messages(db, since: float, until: float) -> list:
    marks = ",".join("?" * len(THREAD_KINDS))
    return db.q(f"SELECT message_id, grp, kind, at, text FROM bot_msgs WHERE text != '' AND at >= ? AND at <= ? "
                f"AND (kind IN ({marks}) OR kind LIKE 'pro\\_%' ESCAPE '\\') ORDER BY at, message_id", since, until, *THREAD_KINDS)


def asked(db, now: float) -> int:
    """Сколько последних сообщений vetka подряд кончались вопросом — с Reply и без него, за сутки."""
    said: dict = {}
    for r in _messages(db, now - ASKED_WINDOW, now):
        said[r["grp"]] = r["text"]  # части одного сообщения — одна реплика, спрашивает последняя
    return value.asked_run(list(said.values()))


def thread(db, rows: list):
    """Сообщение vetka, разговор с которым продолжают записи `rows` без Reply: последнее не раньше часа до них. Нет — None."""
    first = min(r["created"] for r in rows)
    got = _messages(db, first - THREAD_SECONDS, first)
    return got[-1] if got else None


def keep_asked(text: str) -> bool:
    """Отдельным предложением сказана одна из явных фраз «это должно сохраниться». Любое продолжение («…в прошлом»,
    «…в секрете») — уже не она: о таком судит модель."""
    if "?" in text:  # на вопрос отвечает модель
        return False
    return any(" ".join(re.findall(r"\w+", _low(part).lower())) in _KEEP_PHRASES for part in re.split(r"[.!…\n]+", text))


def kept(db, rows: list, text: str) -> str:
    """«Это должно сохраниться» от того, кто уже выговорился (LOG-90 п. 10): "" — не тот случай, "unsent" — запись ещё не на
    Диске и говорить, что она там, нельзя, "saved" — всё рассказанное на Диске."""
    if not keep_asked(text):
        return ""
    last = max(r["created"] for r in rows)
    story = db.q("SELECT text, sent FROM entries WHERE source='tg' AND created >= ? AND created <= ? AND text != ''",
                 min(r["created"] for r in rows) - KEEP_WINDOW, last)
    if sum(len(r["text"].strip()) for r in story) < KEEP_SPOKE:
        return ""
    return "saved" if all(r["sent"] for r in story) else "unsent"


def kept_answer(db, rows: list, t) -> str:
    """Готовый ответ «уже на Диске»; фото предлагаем, только когда о нём сказано, а снимка нет."""
    story = db.q("SELECT text, attachments FROM entries WHERE source='tg' AND created >= ? AND created <= ?",
                 min(r["created"] for r in rows) - KEEP_WINDOW, max(r["created"] for r in rows))
    if any(found("photo", r["text"]) for r in story) and not any('"photo"' in (r["attachments"] or "") for r in story):
        return f"{t.KEEP_SAVED}\n\n{t.KEEP_PHOTO}"
    return t.KEEP_SAVED


def clip(history: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [(who, text if len(text) <= THREAD_CHARS else text[-THREAD_CHARS:] if who == "vetka" else text[:THREAD_CHARS])
            for who, text in history[-THREAD_REPLICAS:]]


def hint(key: str, persona) -> tuple[str, str]:
    return key, persona.fill(HINTS[key])


def reply_hints(db, words: str, frame: value.Frame, asked_: int, now: float, persona,
                severity: int = 0) -> tuple[list[tuple[str, str]], dict]:
    """Подсказки к ответу и то, что потом проверить и поправить (`value.Rules`, `tame`). Не для кризиса."""
    heavy = heavy_talk(db, words, frame, now)
    hints: list[tuple[str, str]] = []
    rules: dict = {}
    if heavy:
        rules["ask_cap"] = HEAVY_ASKED_MAX
        helped = recall_helps(db, now)
        rules["no_recall"] = not helped
        hints.append(hint("recall_ok" if helped else "heavy_talk", persona))
    capped = heavy and asked_ >= HEAVY_ASKED_MAX
    if capped:
        hints.append(hint("ask_cap", persona))
    loss = frame.still or value.loss(words)
    if found("confession", words) and not loss and not capped:
        hints.append(hint("confession", persona))  # признак широкий, тяжело ли это — решает модель
        if severity >= CONFESSION_SEVERITY:  # готовую фразу код дописывает только по отметке лёгкого слоя
            rules["open_step"] = True
    if found("dunno_why", words) and not loss and not capped:
        rules["guess_why"] = True
        hints.append(hint("dunno_why", persona))
    return hints, rules


def lacks(text: str, rules: value.Rules) -> str | None:
    """Чего не хватает ответу: догадки с оговоркой на «не знаю почему», вопроса или шага на признание. Код причины `value`."""
    if rules.guess_why and not value.doubts(text):
        return "guess"
    if rules.open_step and not value.asks(text) and not value.acts(text):
        return "open"
    return None


def tame(html: str, rules: value.Rules, t) -> str:
    """Последнее слово за кодом, что бы ни ответила модель: в тяжёлом разговоре без лишнего вопроса и без просьбы вспомнить
    хорошее; на признание — вопрос или шаг."""
    out = html
    if rules.no_recall and found("recall_ask", value.plain(out)):
        out = value.without(out, lambda s: found("recall_ask", value.plain(s)))
    if rules.asked >= rules.ask_cap and rules.ask_cap < value.ASKED_MAX and value.asks(out):
        out = value.without_questions(out)
    if out != html and len(value.plain(out)) < _WARM_CHARS:
        return fmt.esc(t.HEAVY_QUIET)
    if rules.open_step and not value.asks(out) and not value.acts(out):
        out = f"{out.rstrip()}\n\n{fmt.esc(t.FEAR_STEP)}"
    return out
