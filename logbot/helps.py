"""Что помогает человеку (LOG-58): совет без просьбы → через несколько дней один вопрос, пригодилось ли → помогло / нет.

Совет в ответ или сообщение первой вставляет сильная модель, а серверу сообщает о нём служебной меткой
`{{TIP|что|когда}}` отдельной строкой (`TIP_RE`). `take` вырезает метку из текста до отправки — человек её не видит; после
доставки `offer` заводит строку таблицы `helps`. Возврат — один раз и только внутри сообщения дня, строкой с кнопками
(`proactive._tip`, SPEC п. 62): со дня `check_day`, не дольше `CHECK_UNTIL_DAYS` дней. `checked` — больше не спрашиваем: уже спросили,
возврат не ставился (`back=False`: совет дан в тяжёлый день) или его отменило тяжёлое время (`cancel`).

Статусы: `offered` → `helped` (запомнить, напомнить в похожей ситуации, показать в «Что мне помогает») или `not_helped`
(больше не предлагать: список идёт и моделям, и проверке пользы). Без ответа предложенный совет живёт `OFFER_DAYS`.
Производное от записи: стирается вместе с ней (`memory.ENTRY_TABLES`), по «Забыть всё» и построчно в мини-приложении.
Тексты советов в журнал и метрики не идут.
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta

from . import behavior, fmt

_C = behavior.data("proactive.json")["CHECK"]
_NAMELESS = re.compile(_C["nameless"], re.I)  # человек без имени: через месяц непонятно, о ком совет
_SELF = {"m": re.compile(_C["self_m"], re.I), "f": re.compile(_C["self_f"], re.I)}
_TAIL = re.compile(_C["tail"], re.I)

TIP_RE = re.compile(r"\{\{\s*TIP\s*\|([^|{}]*)\|([^|{}]*)\}\}")
MARK_LEFT = re.compile(r"\{\{\s*TIP\b.*?(?:\}\}|$)", re.S)  # испорченная метка человеку не показывается
TEXT_CHARS = 90
CHECK_AFTER = 60 * 3600  # вернуться к совету — не раньше
CHECK_DAYS = 3  # спросить через несколько дней…
CHECK_UNTIL_DAYS = 5  # …и за столько дней: позже человек уже не помнит, о чём речь
OFFER_DAYS = 30
KEEP_NO = 20  # «не помогло» в заданиях моделей
KEEP_YES = 12


def _clip(text: str) -> str:
    text = " ".join(str(text or "").split()).strip(" .;,—-")
    return text if len(text) <= TEXT_CHARS else text[:TEXT_CHARS - 1].rstrip() + "…"


def norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", str(text or "").lower().replace("ё", "е")).split())


_LEAD = re.compile(r"^(?:[А-ЯЁ][а-яё]*(?:ть|ти|чь)(?:ся)?|Если|Когда)\b")


def take(html: str) -> tuple[str, tuple[str, str] | None]:
    """Текст модели → (текст без служебной метки, (что, когда) или None). Меток несколько — берётся последняя."""
    tip = None
    for m in TIP_RE.finditer(html or ""):
        what, when = _clip(m.group(1)), _clip(m.group(2))
        what = _LEAD.sub(lambda w: w.group(0).lower(), what)  # встаёт в середину фразы: «Я предлагала вам кивнуть…»
        if what and not _NAMELESS.search(what):
            tip = (what, when)
    return MARK_LEFT.sub("", TIP_RE.sub("", html or "")).strip(), tip and (fmt.without_colons(tip[0], lambda q: False), tip[1])  # «пригодилось ли …» спросит это же словами vetka


def to_person(text: str, gender: str, spare: str) -> str:
    """Договорённость, записанная о человеке в третьем лице, — текстом, который можно показать ему самому: остаётся часть до
    оборота, где о нём сказано со стороны; целой части нет — `spare` (название практики). Чей это «его», по словам не видно,
    поэтому отрезается и чужое: лучше короче, чем мимо."""
    text = " ".join(str(text or "").split()).strip(" .;,")
    marks = [_SELF[g] for g in ("m", "f") if gender not in ("m", "f") or g == gender]
    if not any(r.search(text) for r in marks):
        return text or spare
    head = ""
    for part in text.split(","):
        if any(r.search(part) for r in marks):
            break
        head = f"{head},{part}" if head else part
    head = _TAIL.sub("", head).strip(" .;,—-")
    return head if len(head.split()) >= 2 else spare


def same(a: str, b: str) -> bool:
    """Тот же совет другими словами того же корня: половина и больше значимых слов совпали."""
    wa = {w[:5] for w in norm(a).split() if len(w) >= 4}
    wb = {w[:5] for w in norm(b).split() if len(w) >= 4}
    return norm(a) == norm(b) or bool(wa and wb) and len(wa & wb) >= max(2, 0.6 * min(len(wa), len(wb)))


def new(db, tip: tuple[str, str] | None, entry_id: int | None) -> bool:
    """Заведётся ли строка совета: запись-источник на месте, а такого совета ещё не было. О повторе второй раз не спрашиваем."""
    return bool(tip) and isinstance(entry_id, int) and db.one("SELECT 1 FROM entries WHERE id=?", entry_id) is not None and \
        not any(same(tip[0], r["text"]) for r in db.q("SELECT text FROM helps"))


def offer(db, tip: tuple[str, str] | None, entry_id: int | None, today: date, now: float, src=(), back: bool = True) -> int | None:
    """Совет доставлен: строка `offered`; `src` — все записи, из которых он собран; `back=False` — возврата не будет. Не новый — None."""
    if not new(db, tip, entry_id):
        return None
    return db.ins("INSERT INTO helps(entry_id, src, text, situation, check_day, checked, created, updated) VALUES(?,?,?,?,?,?,?,?)",
                  entry_id, json.dumps(sorted({entry_id, *src})), tip[0], tip[1], (today + timedelta(days=CHECK_DAYS)).isoformat(),
                  None if back else now, now, now)


def cancel(db, now: float) -> None:
    """Началось тяжёлое время или кризис: к предложенному раньше не возвращаемся, и потом тоже."""
    db.x("UPDATE helps SET checked=? WHERE status='offered' AND checked IS NULL", now)


def due(db, today: date, now: float):
    """Совет, о котором пора спросить, пригодился ли: со дня `check_day` и `CHECK_UNTIL_DAYS` дней, но не раньше
    `CHECK_AFTER` после самого совета."""
    return db.one("SELECT * FROM helps WHERE status='offered' AND checked IS NULL AND check_day <= ? AND check_day > ? "
                  "AND created <= ? ORDER BY id DESC LIMIT 1", today.isoformat(),
                  (today - timedelta(days=CHECK_UNTIL_DAYS)).isoformat(), now - CHECK_AFTER)


def mark_checked(db, hid: int, now: float) -> None:
    db.x("UPDATE helps SET checked=? WHERE id=? AND checked IS NULL", now, hid)


def set_status(db, hid, status: str, now: float) -> bool:
    if not isinstance(hid, int) or isinstance(hid, bool) or status not in ("helped", "not_helped"):
        return False
    return bool(db.x("UPDATE helps SET status=?, checked=COALESCE(checked, ?), updated=? WHERE id=?", status, now, now,
                     hid))


def rows(db, status: str, limit: int) -> list:
    return db.q("SELECT * FROM helps WHERE status=? ORDER BY updated DESC, id DESC LIMIT ?", status, limit)


def waiting(db, now: float) -> list:
    """Советы без ответа: по ним лёгкий слой узнаёт «помогло» в словах человека."""
    return db.q("SELECT * FROM helps WHERE status='offered' AND created > ? ORDER BY id DESC LIMIT 5",
                now - OFFER_DAYS * 86400)


def refused(db) -> list[str]:
    return [r["text"] for r in rows(db, "not_helped", KEEP_NO)]


def row(db, hid):
    return db.one("SELECT * FROM helps WHERE id=?", hid) if isinstance(hid, int) and not isinstance(hid, bool) else None


def cleanup(db, now: float) -> None:
    """Совет без ответа живёт `OFFER_DAYS`. «Помогло» и «не помогло» срока не имеют. Без своей транзакции."""
    db.x("DELETE FROM helps WHERE status='offered' AND created < ?", now - OFFER_DAYS * 86400)


def sources(raw) -> list[int]:
    """`helps.src` → id записей повода; мусор — пусто."""
    try:
        ids = json.loads(raw) if isinstance(raw, str) else []
    except ValueError:
        return []
    return [i for i in ids if isinstance(i, int) and not isinstance(i, bool)] if isinstance(ids, list) else []


def forget(db, entry_ids) -> None:
    """Удалены записи: стереть и советы, в чей повод они входили (`src`). Без своей транзакции."""
    for eid in entry_ids:
        db.x("DELETE FROM helps WHERE EXISTS (SELECT 1 FROM json_each(helps.src) WHERE value=?)", int(eid))
