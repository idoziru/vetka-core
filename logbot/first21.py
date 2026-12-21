"""LOG-89 (21.12.2026): шаги первых трёх недель знакомства.

Здесь — общее состояние новых шагов и чистые правила; кто что отправляет, решают `newcomer.py` (служебные вопросы),
`proactive.py` (сообщения первой) и `echo.py` (подсказки к ответу):

- **time** — на второй день один вопрос об удобном времени (`newcomer`). Ответ текстом в течение `TIME_WAIT`: в нём
  названо время (`hour_of`) — vetka пишет первой в этот час (`pref_hour`, окно `Proactive.windows`). Не ответил или
  время не понять — подбирает сама, как раньше, и больше не спрашивает.
- **evening** — на 3–5-й день предложение вечернего вопроса с кнопками «Давайте» / «Не надо» (`newcomer`). Согласился —
  в день, когда сказать нечего (`Proactive._hush`), вечером приходит готовый вопрос, что за день было хорошего
  (`EVENING_FROM` и позже) и кнопка отказа под ним; отказ словами в ответ на него ловит `stops`. Нет согласия
  — всё как сейчас.
- **goodback** — со второй недели в обычный трудный день (не кризис, не потеря, не тяжёлое) ответ может вернуть его же
  хорошее из ответов на вечерний вопрос (`answers`, ids записей за `GOOD_DAYS`), не чаще раза в неделю.
- **short** — на 2–4-й день один раз в ответе на «нечего рассказать» или очень короткую запись: хватит пары слов.
- **night** — со второй недели в ответе на ночь без сна из-за мыслей: можно написать и ночью; не чаще раза в неделю.
- **room** — на третьей неделе тому, кто говорит почти каждый день (`ROOM_DAYS` из 7), vetka пишет на час позже, а
  если он уже написал сегодня сам, сообщения дня нет (`Proactive`).
- **wrote_first** — метрика: в первые 21 день человек написал в этот день раньше vetka (`Proactive`, событие `wrote_first`).

Состояние `state.first21` в `log.db` ящика — только числа, метки дней и id записей, без текстов: {"hour", "time_at",
"evening", "evening_at", "ev_q": [время вопросов], "answers": [id записей], "short_at", "night_at", "good_at", "wf_day",
"room_day"}. Удаление записи само выкидывает её id из выборки (`evening_answers` читает только живые записи); «Забыть всё»
очищает `answers` (`forget`).
"""

from __future__ import annotations

import re

from . import behavior

_B = behavior.data("first21.json")

STATE_KEY = "first21"
PREFIX = "ev"  # кнопка «Не спрашивать» под вечерним вопросом
DAY = 86400

TIME_DAY = (1, 4)  # вопрос об удобном времени — со второго дня (0 — день первой записи), не позже пятого
TIME_WAIT = DAY  # ответ на него ждём сутки
TIME_SHORT = 60  # такой короткий ответ — ответ о времени, а не запись: в дневник не идёт
EVENING_DAY = (2, 9)  # предложение вечернего вопроса — с третьего дня; служебные идут раз в три дня, поэтому окно до десятого
EVENING_FROM = 19  # вечерний вопрос — не раньше этого часа по его времени
EVENING_WAIT = 3 * 3600  # первая запись в течение стольких секунд после вечернего вопроса — ответ на него
STOP_WAIT = 24 * 3600  # отказ словами ловим сутки после вопроса
GOOD_DAYS = 14  # хорошее из ответов за столько последних дней
GOOD_MIN = 3  # ответов на вечерний вопрос, чтобы было из чего вернуть
SHORT_DAY = (1, 3)  # «хватит пары слов» — 2–4-й день
SHORT_WORDS = 6  # очень короткая запись
STOP_WORDS = 4  # отказ от вечернего вопроса — короткий ответ, а не запись, которая начинается со «хватит»
LATER_DAY = 7  # goodback и night — со второй недели
WEEK = 7 * DAY
ROOM_DAY = (14, 20)  # третья неделя
ROOM_DAYS = 5  # из последних 7 дней с его записями — «почти каждый день»
ROOM_SHIFT = 1  # часов позже обычного
FIRST21 = 20  # последний день первых 21 (0 — день первой записи)
ANSWERS_KEEP = 40


def load(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}

    def num(k):
        v = raw.get(k)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    hour = raw.get("hour")
    return {
        "hour": hour if type(hour) is int and 0 <= hour < 24 else None,
        "time_at": num("time_at"),
        "evening": raw.get("evening") if raw.get("evening") in ("yes", "no") else None,
        "evening_at": num("evening_at"),
        "ev_q": [float(t) for t in raw.get("ev_q") or [] if isinstance(t, (int, float))][-ANSWERS_KEEP:],
        "ev_n": raw.get("ev_n") if type(raw.get("ev_n")) is int and raw.get("ev_n") >= 0 else len(raw.get("ev_q") or []),
        "answers": [i for i in raw.get("answers") or [] if type(i) is int][-ANSWERS_KEEP:],
        "short_at": num("short_at"),
        "night_at": num("night_at"),
        "good_at": num("good_at"),
        "wf_day": raw.get("wf_day") if isinstance(raw.get("wf_day"), str) else None,
        "room_day": raw.get("room_day") if isinstance(raw.get("room_day"), str) else None,
    }


def state(db) -> dict:
    return load(db.get(STATE_KEY))


def update(db, fn) -> dict:
    st = state(db)
    fn(st)
    db.set(STATE_KEY, st)
    return st


def forget_entries(db, ids) -> None:
    """Удалённые записи: их id больше не ответы на вечерний вопрос (id в SQLite может достаться новой записи)."""
    gone = {int(i) for i in ids}
    st = db.get(STATE_KEY)
    if isinstance(st, dict) and gone & set(st.get("answers") or []):
        db.set(STATE_KEY, {**st, "answers": [i for i in st["answers"] if i not in gone]})


def forget(db) -> None:
    """«Забыть всё»: ответы на вечерний вопрос больше не помним (сами записи остаются у человека)."""
    st = db.get(STATE_KEY)
    if isinstance(st, dict) and st.get("answers"):
        db.set(STATE_KEY, {**st, "answers": []})


# --- time: час из ответа ---------------------------------------------------------------------------------------------
_R = _B["re"]  # слова и корни — в закрытом behavior/ (LOG-26 этап 11)
_WORDS = dict(_R["hour_words"])
_PARTS = tuple((re.compile(p), h) for p, h in _R["day_parts"])
_CLOCK = re.compile(r"(?<!\d)([01]?\d|2[0-3])[:.]([0-5]\d)(?!\d)")  # 21:30, 9.15
_AT = re.compile(r"\b(?:" + _R["at"] + r")\s+(\d{1,2}|" + "|".join(_WORDS) + r")\b")  # «в 9», «около девяти»
_MORNING, _EVENING = re.compile(_R["morning"]), re.compile(_R["evening"])
_TIME_WORD = re.compile(r"(?:" + _R["time_words"] + r")")


def time_only(text: str) -> bool:
    """В тексте нет ничего, кроме слов о времени: «после ужина», «наверное в 9 вечера». «Купила 2 кофе», «утром поругались» — запись."""
    words = re.findall(r"[\w:.-]+", (text or "").lower().replace("ё", "е"))
    return bool(words) and all(_TIME_WORD.fullmatch(w.strip(".-")) for w in words if w.strip(".-"))


def hour_of(text: str) -> int | None:
    """Час, который человек назвал для разговора, внутри 10–21: «после ужина» → 20, «в 9 вечера» → 21, «21:30» → 21.
    Только явно названное время: часы с минутами, «в N» или «около N», часть дня. Голое число («2 кофе», «3 дня») — не время.
    Без утра час до 10 — вечер («в девять» → 21). Ничего не понятно — None."""
    t = (text or "").lower().replace("ё", "е")
    m, a = _CLOCK.search(t), _AT.search(t)
    h = int(m.group(1)) if m else (int(a.group(1)) if a.group(1).isdigit() else _WORDS[a.group(1)]) if a else None
    if h is not None and h > 23:
        h = None
    if h is not None:
        if h < 10 and not _MORNING.search(t) or h <= 9 and _EVENING.search(t):
            h += 12
        return min(max(h, 10), 21)
    for pat, hour in _PARTS:
        if pat.search(t):
            return hour
    return None


# --- echo: о чём ответ ----------------------------------------------------------------------------------------------
_NIGHT, _THOUGHTS, _BAD_DAY, _STOP, _NOTHING = (re.compile(_R[k]) for k in ("night", "thoughts", "bad_day", "stop", "nothing"))


def night(text: str) -> bool:
    """Ночь без сна из-за мыслей: «полночи прокручивала ссору», «не могла уснуть, всё думала»."""
    t = (text or "").lower().replace("ё", "е")
    return bool(_NIGHT.search(t) and _THOUGHTS.search(t))


def bad_day(text: str) -> bool:
    """Трудный, но обычный день: «день ужасный, всё из рук валится»."""
    return bool(_BAD_DAY.search((text or "").lower().replace("ё", "е")))


def stops(text: str) -> bool:
    """Ответ на вечерний вопрос — отказ от него: короткое «хватит», «не надо», «не спрашивайте» (до `STOP_WORDS` слов), а не
    «Хватит ли мне сил» или «Не нужно было вставать»."""
    t = " ".join((text or "").lower().replace("ё", "е").replace(",", " ").strip(" .!…").split())
    return 0 < len(t.split()) <= STOP_WORDS and "?" not in (text or "") and bool(_STOP.fullmatch(t))


def short(text: str) -> bool:
    """Очень короткая запись или «рассказывать нечего»."""
    return 0 < len((text or "").split()) <= SHORT_WORDS or bool(_NOTHING.search((text or "").lower().replace("ё", "е")))


def day_n(db, now: float, tz) -> int:
    """Который день знакомства: 0 — день первой записи; записей нет — −1 (как `Proactive.day_n`)."""
    from datetime import datetime

    first = db.one("SELECT min(created) AS t FROM entries WHERE source='tg'")["t"]
    return -1 if first is None else (datetime.fromtimestamp(now, tz).date() - datetime.fromtimestamp(first, tz).date()).days


def evening_answers(db, st: dict, now: float) -> list[str]:
    """Ответы на вечерний вопрос за `GOOD_DAYS`, старые сверху: только живые записи (удалённая из выборки выпадает сама)."""
    ids = st["answers"]
    if not ids:
        return []
    rows = db.q(f"SELECT id, text FROM entries WHERE source='tg' AND id IN ({','.join('?' * len(ids))}) AND created >= ? ORDER BY created",
                *ids, now - GOOD_DAYS * DAY)
    return [" ".join((r["text"] or "").split())[:200] for r in rows if good_answer(db, r["id"], r["text"])]


def good_answer(db, eid: int, text: str) -> bool:
    """Годится ли запись как «его хорошее»: не кризис, не потеря и не болезнь, не тяжёлая запись, не отказ и не пустая."""
    from . import memory, value  # поздний импорт: тяжёлые модули

    t = (text or "").strip()
    return bool(t) and not (memory.crisis_hint(t) or value.loss(t) or value.grave(t) or stops(t)
                            or db.one("SELECT 1 FROM heavy_entries WHERE entry_id=?", eid) is not None)


def echo_hints(db, text: str, now: float, tz, calm: bool, quiet: bool, persona) -> list[tuple[str, str]]:
    """Подсказки ответу на запись (`echo.py`). `calm` — обычная запись: не кризис, не потеря и не болезнь, не тяжёлое, не «просто
    побудь рядом»; `quiet` — сейчас другое важнее (идёт разговор, обещанный результат, вопрос вглубь). Каждая — по своему сроку."""
    if not calm or quiet:
        return []
    n, st, out = day_n(db, now, tz), state(db), []
    from . import value  # поздний импорт: value тяжёлый

    asked_today = st["time_at"] is not None and day_n(db, st["time_at"], tz) == n  # в день вопроса о времени его концовка уже звучала
    if SHORT_DAY[0] <= n <= SHORT_DAY[1] and st["short_at"] is None and not asked_today and (value.nothing_to_tell(text) or short(text)):
        out.append(("f21_short", persona.fill(_B["HINT_SHORT"])))
    if n >= LATER_DAY and night(text) and (st["night_at"] is None or now - st["night_at"] >= WEEK):
        out.append(("f21_night", persona.fill(_B["HINT_NIGHT"])))
    if n >= LATER_DAY and (bad_day(text) or value.tired(text)) and (st["good_at"] is None or now - st["good_at"] >= WEEK) \
            and not _heavy_lately(db, now, tz):
        good = evening_answers(db, st, now)
        if len(good) >= GOOD_MIN:
            out.append(("f21_good", persona.fill(_B["HINT_GOOD"]).replace("{items}", "\n".join(f"- {t}" for t in good))))
    return out


def _heavy_lately(db, now: float, tz) -> bool:
    """Последние три дня были тяжёлыми (тяжесть 2–3 у лёгкого слоя): «вспомни хорошее» не к месту, даже если сегодня слова обычные."""
    from datetime import datetime, timedelta

    from . import memory

    today = datetime.fromtimestamp(now, tz).date()
    days = {(today - timedelta(days=k)).isoformat() for k in range(3)}
    return any(int(v or 0) >= 2 for d, v in memory._severity(db).items() if d in days)


def hints_sent(db, hints: list[tuple[str, str]], now: float) -> None:
    """Ответ с подсказкой ушёл: «хватит пары слов» — больше никогда, ночь и хорошее — не раньше чем через неделю."""
    keys = {k for k, _ in hints}
    got = {f"{k}_at": now for k in ("short", "night", "good") if f"f21_{k}" in keys}
    if got:
        update(db, lambda st: st.update(got))
