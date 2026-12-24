"""Два повода написать первой по LOG-90 (SPEC п. 90): наутро после тяжёлого вечера и расхождение двух записей.

Оба зовёт `proactive.Proactive._tick`; расписание, тишина и «одно сообщение в день» — его.
"""

from __future__ import annotations

import json
import logging
import re

from . import explain, fmt, life, marks, memory, value, warm
from .advisor import plain_text
from .telegram import error_note
from .telegram import TelegramBlocked, TelegramDeactivated

log = logging.getLogger(__name__)

MORNING_KEY = "morning_check"  # {"day": вечер, о котором спросили, "ids": его записи, "at"}: первой к ним не возвращаемся
MORNING_UNTIL = 13  # «наутро» — до этого часа
EVENING_BEFORE, NIGHT_AFTER = 7 * 3600, 5 * 3600  # вечер: с 17:00 вчера до 05:00 сегодня
CONTRAST_KEY, CONTRAST_TRY_KEY = "contrast_at", "contrast_try"
CONTRAST_EVERY = 7 * life.DAY  # не чаще раза в неделю
CONTRAST_DAYS = 30
CONTRAST_CALM = 3 * life.DAY  # столько после тяжёлой записи не сравниваем
CONTRAST_CHARS = 30  # записи короче сравнивать не по чему
CONTRAST_MAX_OUTPUT, CONTRAST_TIMEOUT = 4000, 45
CONTRAST_FORMAT = {"type": "json_schema", "schema": {
    "type": "object", "properties": {"found": {"type": "boolean"}, "first": {"type": "integer"}, "first_quote": {"type": "string"},
                                     "second": {"type": "integer"}, "second_quote": {"type": "string"}, "text": {"type": "string"}},
    "required": ["found", "first", "first_quote", "second", "second_quote", "text"], "additionalProperties": False}}


def asked_about(db) -> set[int]:
    """Записи вечера, о котором наутро уже спросили: сама vetka к ним не возвращается."""
    got = db.get(MORNING_KEY)
    return set(got["ids"]) if isinstance(got, dict) and isinstance(got.get("ids"), list) else set()


def _say(p, now: float, kind: str, html: str, sources: list[int]):
    """Отправить сообщение первой этого модуля. Отметка — до отправки: сбой Telegram не даст серии."""
    def go(s):
        s["sent"] = [*s["sent"], {"kind": kind, "at": now, "over": False, "q": value.asks(html), "way": "light"}]

    p._update(go)

    async def send() -> str | None:
        try:
            ids = await fmt.send_html(p.tg, p.cfg.owner_id, fmt.html_caption(html, p.t.CAPTION_PROACTIVE))
        except Exception as e:
            log.warning("proactive %s: send: %s", kind, error_note(e))
            if isinstance(e, (TelegramBlocked, TelegramDeactivated)):
                p._update(lambda s: s.update(blocked_at=now))
            return None
        with p.db.tx():
            marks.mark_sent(p.db, ids, now)  # reply — разговор с советчиком
            marks.remember(p.db, ids, f"pro_{kind}", plain_text(html), now, now, sources)  # и без Reply — нить (`warm.thread`)
        return kind

    return send()


def _triaged_calm(db, row) -> bool:
    """Лёгкий слой разобрал запись и тяжести в этот день не нашёл (0)."""
    seen = db.one("SELECT 1 FROM triage_log WHERE mode IN ('batch', 'talk') AND EXISTS "
                  "(SELECT 1 FROM json_each(entry_ids) WHERE value = ?)", row["id"])
    return seen is not None and not memory._severity(db).get(row["day"])


_NOT_GOOD = re.compile(r"\b(?:не|нет|ни|ничего|без|но|хотя|зато)\b", re.I)


def _said_good(text: str) -> bool:
    """Хорошее названо прямо: в этом же предложении нет ни отрицания, ни «но» («не очень хорошо», «он доволен, а я нет»)."""
    return any(warm.found("good", s) and not _NOT_GOOD.search(s) for s in value._split(text or ""))


def _good_yesterday(p, day: str, heavy: set[int]):
    """Повод спросить о хорошем из вчерашнего дня (LOG-92) или None: спокойная запись, где хорошее он назвал сам."""
    from .proactive import Cand  # proactive импортирует этот модуль

    rows = [r for r in p.db.q("SELECT * FROM entries WHERE source='tg' AND day=? ORDER BY created", day)
            if r["id"] not in heavy and _said_good(r["text"]) and value.past_ok(r["text"])]
    return Cand("line", rows[-1]["id"], data={"entries": rows[-3:], "good": True, "ask": True}) if rows else None


async def morning(p, now: float, st: dict) -> str | None:
    """Наутро после тяжёлого вечера — один раз спросить: о хорошем из вчерашнего (LOG-92), не нашлось или была потеря — о нём самом. Тяжёлый
    вечер определяют отметки лёгкого слоя, а не слова в записи: тяжесть 2+, потеря или, когда в словах слёзы и страх, `hard` при чтении
    записи. Рядом с кризисом молчим: действуют кризисные правила."""
    if p._local(now).hour >= MORNING_UNTIL:
        return None
    start = p._day_start(now)
    day = p._local(start - 1).date().isoformat()
    got = p.db.get(MORNING_KEY)
    if isinstance(got, dict) and got.get("day") == day:
        return None
    if p.db.one("SELECT 1 FROM entries WHERE source='tg' AND created >= ?", start + NIGHT_AFTER) is not None:
        return None  # сегодня он уже пишет
    rows = p.db.q("SELECT id, day, text FROM entries WHERE source='tg' AND created >= ? AND created < ? AND trim(text) != ''",
                  start - EVENING_BEFORE, start + NIGHT_AFTER)
    if not rows or p._crisis_near(now) or any(memory.crisis_hint(r["text"]) for r in rows) or not p._room(st, now, firm=True):
        return None
    ids = [r["id"] for r in rows]
    heavy = {r["entry_id"] for r in p.db.q("SELECT entry_id FROM heavy_entries WHERE severity >= 2")}
    # слёзы и страх при тяжести 1 или без разбора — повод прочитать запись, а не спросить: решает отметка модели
    cued = {r["id"] for r in rows if warm.found("evening_cue", r["text"]) and not _triaged_calm(p.db, r)}
    # после спокойного вечера модель не зовётся: читаем его, только если он уже отмечен, в словах может быть потеря или есть такой повод
    if not (heavy | set(st["mood"]["loss"])) & set(ids) and not cued and not any(value.loss(r["text"]) for r in rows):
        return None
    if st["news"]["top"] < max(ids) and not await p._read_news(now):  # сначала прочитать вечер: там отметка потери
        p._failed_call(now)  # пауза `ERROR_WAIT`: не звать модель на каждой проверке
        return None
    st = p.state()
    if not (heavy | set(st["mood"]["loss"]) | cued & set(st["mood"]["hard"])) & set(ids):
        return None
    mourning = any(value.own_death(r["text"]) or value.fresh_loss(r["text"]) for r in rows)
    mark = {"day": day, "ids": ids, "at": now}
    sad = heavy | set(st["mood"]["loss"]) | set(st["mood"]["hard"])
    lost = mourning or set(st["mood"]["loss"]) & set(ids) or explain.lost(p.db, now, now - memory.FRAME["loss_days"] * 86400)
    if not lost and (good := _good_yesterday(p, day, sad)) is not None:
        html, _ = await p.compose(good, now)
        if p.quiet_reason(p.clock(), p.state()) is not None:
            return None
        if html is not None and value.asks(html) and p._may_send(good, html):
            p.db.set(MORNING_KEY, mark)
            return good.kind if await p._send(good, html) else None
    care = p._cand_care(now, p._day(now), st)  # потом его словами (`care`): о смерти, вопрос о нём самом
    if care is None and mourning:
        return None  # о смерти первой говорит только `care`, и своё время у него впереди
    if care is not None:
        care.data["ask"] = True
        html, _ = await p.compose(care, now)
        if p.quiet_reason(p.clock(), p.state()) is not None:
            return None
        if html is not None and p._may_send(care, html) and (value.asks(html) or mourning):
            p.db.set(MORNING_KEY, mark)
            return care.kind if await p._send(care, html) else None
    p.db.set(MORNING_KEY, mark)
    return await _say(p, now, "morning", fmt.esc(p.t.MORNING), ids)


async def contrast(p, now: float, st: dict) -> str | None:
    """Расхождение двух записей (LOG-90, особое правило: тут хватает пары записей, а не трёх случаев): не чаще раза в
    неделю, с «могу ошибаться», без упрёка; не в кризис, потерю и тяжёлые дни. Цитаты сверяет сервер, текст — сильная проверка."""
    last = p.db.get(CONTRAST_KEY)
    today = p._day(now).isoformat()
    if isinstance(last, (int, float)) and now - last < CONTRAST_EVERY or p.db.get(CONTRAST_TRY_KEY) == today:
        return None
    if p.hard(st) or p._crisis_near(now) or p._moment(None, now, st) is not None or not p._room(st, now):
        return None
    if p.budget.spent() > p.budget.cap * 0.8 or p.db.one("SELECT 1 FROM heavy_entries WHERE created >= ?", now - CONTRAST_CALM):
        return None
    heavy = {r["entry_id"] for r in p.db.q("SELECT entry_id FROM heavy_entries")}
    rows = [r for r in p._fresh(p._said(now - CONTRAST_DAYS * life.DAY, limit=40))
            if r["id"] not in heavy and len(r["text"].strip()) >= CONTRAST_CHARS
            and not (value.loss(r["text"]) or value.grave(r["text"]) or value.sick(r["text"]) or memory.crisis_hint(r["text"]))]
    if len({r["day"] for r in rows}) < 2 or now - rows[-1]["created"] > CONTRAST_CALM:
        return None
    p.db.set(CONTRAST_TRY_KEY, today)
    adv = p.advisor
    body = "\n\n".join(f"[{r['id']}] {r['day']}\n{r['text'][:600]}" for r in rows)
    prompt = warm.CONTRAST_PROMPT.replace("{you}", "вы" if p.persona.guest else "ты")
    try:
        out = json.loads(await adv.call(adv.models.light, prompt, body, CONTRAST_MAX_OUTPUT, adv.models.light_effort,
                                        CONTRAST_TIMEOUT, output_format=CONTRAST_FORMAT, task="contrast"))
        if not out["found"]:
            return None
        pair = [(next(r for r in rows if r["id"] == out[k]), " ".join(str(out[f"{k}_quote"]).split())) for k in ("first", "second")]
        text = str(out["text"]).strip()
    except Exception as e:  # бюджет, сеть, JSON, чужой номер записи
        log.warning("proactive contrast: %s", type(e).__name__)
        return None
    (a, qa), (b, qb) = pair
    if a["day"] == b["day"] or any(len(q) < 8 or q not in " ".join(r["text"].split()) for r, q in pair) or not value.doubts(text):
        return None
    html = fmt.esc(text)
    rules = value.Rules("contrast", [a["text"], b["text"]], heirs=p._heirs())
    why = await value.judge(adv, html, rules)
    if why is not None or p.quiet_reason(p.clock(), p.state()) is not None:
        log.info("proactive contrast: %s", why or "quiet")
        return None
    p.db.set(CONTRAST_KEY, now)
    return await _say(p, now, "contrast", html, [a["id"], b["id"]])
