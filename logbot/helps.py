"""Что помогает человеку (LOG-58, перенесено на единую карточку LOG-85 этап 3).

Совет в ответ или сообщение первой вставляет сильная модель служебной меткой `{{TIP|что|когда}}`.
`take` вырезает метку до отправки; `offer` заводит строку в `card` (`kind='helps'`, `state='pending'`, `due=check_day`).
Подтверждение: `helped` -> `kind='helps'`, `state='live'`; `not_helped` -> `kind='avoid'`, `state='live'`.
Оба вида удаляются вместе с записями-опорами (`card.forget_entries`) и по «Забыть всё» (`card.forget_all`).
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta

from . import behavior, card, fmt

_C = behavior.data("proactive.json")["CHECK"]
_NAMELESS = re.compile(_C["nameless"], re.I)
_SELF = {"m": re.compile(_C["self_m"], re.I), "f": re.compile(_C["self_f"], re.I)}
_TAIL = re.compile(_C["tail"], re.I)

TIP_RE = re.compile(r"\{\{\s*TIP\s*\|([^|{}]*)\|([^|{}]*)\}\}")
MARK_LEFT = re.compile(r"\{\{\s*TIP\b.*?(?:\}\}|$)", re.S)
TEXT_CHARS = 90
CHECK_AFTER = 60 * 3600
CHECK_DAYS = 3
CHECK_UNTIL_DAYS = 5
OFFER_DAYS = 30
KEEP_NO = 20
KEEP_YES = 12


def _clip(text: str) -> str:
    text = " ".join(str(text or "").split()).strip(" .;,—-")
    return text if len(text) <= TEXT_CHARS else text[:TEXT_CHARS - 1].rstrip() + "…"


def norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", str(text or "").lower().replace("ё", "е")).split())


_LEAD = re.compile(r"^(?:[А-ЯЁ][а-яё]*(?:ть|ти|чь)(?:ся)?|Если|Когда)\b")


def take(html: str) -> tuple[str, tuple[str, str] | None]:
    """Текст модели -> (текст без служебной метки, (что, когда) или None)."""
    tip = None
    for m in TIP_RE.finditer(html or ""):
        what, when = _clip(m.group(1)), _clip(m.group(2))
        what = _LEAD.sub(lambda w: w.group(0).lower(), what)
        if what and not _NAMELESS.search(what):
            tip = (what, when)
    return MARK_LEFT.sub("", TIP_RE.sub("", html or "")).strip(), tip and (fmt.without_colons(tip[0], lambda q: False), tip[1])


def to_person(text: str, gender: str, spare: str) -> str:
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
    wa = {w[:5] for w in norm(a).split() if len(w) >= 4}
    wb = {w[:5] for w in norm(b).split() if len(w) >= 4}
    return norm(a) == norm(b) or bool(wa and wb) and len(wa & wb) >= max(2, 0.6 * min(len(wa), len(wb)))


def _as_help(r) -> dict | None:
    if r is None:
        return None
    meta = card.parse_meta(r["meta"])
    if r["kind"] == "avoid":
        status = "not_helped"
    elif r["state"] == card.PENDING:
        status = "offered"
    else:
        status = "helped"
    return {
        "id": r["id"],
        "entry_id": card.primary_entry_id(r),
        "src": r["src"],
        "text": r["text"],
        "situation": r["reason"],
        "status": status,
        "check_day": r["due"] or "",
        "checked": meta.get("checked"),
        "created": r["created"],
        "updated": r["updated"],
    }


def new(db, tip: tuple[str, str] | None, entry_id: int | None) -> bool:
    if not tip or not isinstance(entry_id, int) or db.one("SELECT 1 FROM entries WHERE id=?", entry_id) is None:
        return False
    existing = db.q("SELECT text FROM card WHERE kind IN ('helps','avoid') AND state IN (?,?,?)", card.LIVE, card.PENDING, card.ARCHIVE)
    if any(same(tip[0], r["text"]) for r in existing):
        return False
    return not card.is_rejected(db, "helps", tip[0])


def offer(db, tip: tuple[str, str] | None, entry_id: int | None, today: date, now: float, src=(), back: bool = True) -> int | None:
    if not new(db, tip, entry_id):
        return None
    src_ids = sorted({entry_id, *(i for i in src if isinstance(i, int) and not isinstance(i, bool))})
    ent = db.one("SELECT day, time FROM entries WHERE id=?", entry_id)
    meta = {
        "from": "helps",
        "composite_src": True,
        "text_eid": entry_id,
        "checked": None if back else now,
        "day": ent["day"] if ent else today.isoformat(),
        "time": ent["time"] if ent else "",
    }
    return card.add(
        db,
        "helps",
        tip[0],
        reason=tip[1],
        source=card.GUESS,  # Suggested by vetka; the suggestion is not the person's own wording.
        src=src_ids,
        due=(today + timedelta(days=CHECK_DAYS)).isoformat(),
        confirmed=today.isoformat(),
        state=card.PENDING,
        meta=meta,
        now=now,
        today=today,
        mark_files=False,
    )


def cancel(db, now: float) -> None:
    """Началось тяжёлое время или кризис: к предложенным советам не возвращаемся."""
    for r in db.q("SELECT id, meta FROM card WHERE kind='helps' AND state=?", card.PENDING):
        meta = card.parse_meta(r["meta"])
        if meta.get("checked") is None:
            meta["checked"] = now
            db.x("UPDATE card SET meta=? WHERE id=?", json.dumps(meta, ensure_ascii=False), r["id"])


def due(db, today: date, now: float):
    lo = (today - timedelta(days=CHECK_UNTIL_DAYS)).isoformat()
    hi = today.isoformat()
    for r in db.q(
        "SELECT * FROM card WHERE kind='helps' AND state=? AND due IS NOT NULL AND due <= ? AND due > ? AND created <= ? ORDER BY id DESC",
        card.PENDING, hi, lo, now - CHECK_AFTER,
    ):
        meta = card.parse_meta(r["meta"])
        if meta.get("checked") is None:
            return _as_help(r)
    return None


def mark_checked(db, hid: int, now: float) -> None:
    r = db.one("SELECT id, meta FROM card WHERE id=? AND kind='helps' AND state=?", hid, card.PENDING)
    if r is None:
        return
    meta = card.parse_meta(r["meta"])
    if meta.get("checked") is None:
        meta["checked"] = now
        db.x("UPDATE card SET meta=? WHERE id=?", json.dumps(meta, ensure_ascii=False), r["id"])


def set_status(db, hid, status: str, now: float, today: date | None = None) -> bool:
    if not isinstance(hid, int) or isinstance(hid, bool) or status not in ("helped", "not_helped"):
        return False
    r = db.one("SELECT * FROM card WHERE id=? AND kind IN ('helps','avoid')", hid)
    if r is None:
        return False
    meta = card.parse_meta(r["meta"])
    if meta.get("checked") is None:
        meta["checked"] = now
    new_kind = "helps" if status == "helped" else "avoid"
    new_source = card.SAID if r["source"] == card.SAID else card.CONFIRMED
    conf_day = (today or date.fromtimestamp(now)).isoformat()
    db.x(
        "UPDATE card SET kind=?, state=?, source=?, due=NULL, confirmed=?, meta=?, updated=? WHERE id=?",
        new_kind, card.LIVE, new_source, conf_day, json.dumps(meta, ensure_ascii=False), now, hid,
    )
    card.mark_card_drive_dirty(db)
    if new_kind == "helps":
        card.mark_portrait_dirty(db)
    return True


def rows(db, status: str, limit: int) -> list:
    if status == "helped":
        got = db.q("SELECT * FROM card WHERE kind='helps' AND state=? ORDER BY updated DESC, id DESC LIMIT ?", card.LIVE, limit)
    elif status == "not_helped":
        got = db.q("SELECT * FROM card WHERE kind='avoid' AND state=? ORDER BY updated DESC, id DESC LIMIT ?", card.LIVE, limit)
    elif status == "offered":
        got = db.q("SELECT * FROM card WHERE kind='helps' AND state=? ORDER BY updated DESC, id DESC LIMIT ?", card.PENDING, limit)
    else:
        return []
    return [_as_help(r) for r in got]


def waiting(db, now: float) -> list:
    got = db.q(
        "SELECT * FROM card WHERE kind='helps' AND state=? AND created > ? ORDER BY id DESC LIMIT 5",
        card.PENDING, now - OFFER_DAYS * 86400,
    )
    return [_as_help(r) for r in got]


def refused(db) -> list[str]:
    return [r["text"] for r in rows(db, "not_helped", KEEP_NO)]


def row(db, hid):
    if not isinstance(hid, int) or isinstance(hid, bool):
        return None
    r = db.one("SELECT * FROM card WHERE id=? AND kind IN ('helps','avoid')", hid)
    return _as_help(r)


def cleanup(db, now: float) -> None:
    db.x("DELETE FROM card WHERE kind='helps' AND state=? AND created < ?", card.PENDING, now - OFFER_DAYS * 86400)


def sources(raw) -> list[int]:
    return card.parse_src(raw)


def forget(db, entry_ids) -> None:
    """Handled by `card.forget_entries`; kept for callers."""
    card.forget_entries(db, entry_ids)
