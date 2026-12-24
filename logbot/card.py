"""Unified person card (LOG-85, Stage 3): single typed table replacing legacy memory lists.

Stores short typed rows (`card`) and user rejections (`card_wrong`):
- kinds: person, joy, drain, decision, plan, helps, avoid, word, unknown, goal, style, trait (LOG-91, `add_trait`);
- sources: said (verified verbatim quote), counted (noticed N times), confirmed (user-confirmed suggestion/practice), guess (never auto-promoted);
- lifecycle: TTL by kind/source -> archive or delete; archive revives on mention (person or >=2 stems) and deletes after 1y;
- close people: max 2 live rows per person, no evaluations/diagnoses, no drain rows targeting a person;
- model context: assembled by code up to 1500 chars (avoid/style first, then topic-relevant, then fresh), never before cache boundary;
- Drive export: opt-in only via explicit consent (`card_drive`), stored outside the Vetka folder so heirs never receive card or facts;
- migration: single transaction from legacy tables -> `card`/`card_wrong` with count + text-fingerprint verification, 14-day `old_*` retention, verified reverse migration (`rollback`/`rollback_boxes`) preserving post-migration edits and deletions without resurrecting erased data, and privacy-safe `verify_boxes` CLI.
"""

from __future__ import annotations

import argparse
from contextlib import nullcontext
import hashlib
import json
import logging
import re
import sqlite3
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from . import behavior, diary, texts, value

_B = behavior.data("memory.json")
log = logging.getLogger(__name__)

# --- schema & constants ------------------------------------------------------------------

KINDS = ("person", "joy", "drain", "decision", "plan", "helps", "avoid", "word", "unknown", "goal", "style", "trait")
TRAIT = "trait"  # LOG-91: what the person keeps doing; hidden (`pending`) until noted on `TRAIT_DAYS` different days
SOURCES = ("said", "counted", "confirmed", "guess")
STATES = ("live", "archive", "pending")
SAID, COUNTED, CONFIRMED, GUESS = SOURCES
LIVE, ARCHIVE, PENDING = STATES

OLD_TABLES = ("portrait", "portrait_rejected", "threads", "practices", "story_seeds", "arcs", "helps")
STASH_TABLE = "card_stash"
STASH_TRIGGERS = ("card_stash_on_entry_delete", "card_stash_on_forget_all")

TEXT_CHARS = 200
REASON_CHARS = 200
PERSON_CHARS = 40
PERSON_MAX_ROWS = 2
CONTEXT_CHARS = 1500
TRIAGE_MAX_ROWS = 30
TRIAGE_MAX_CHARS = 2200
WRONG_MAX_ROWS = 40

GUESS_TTL_DAYS = 60
PLAN_NO_DUE_DAYS = 30
PLAN_AFTER_DUE_DAYS = 7
PLAN_MAX_DAYS = 90
UNKNOWN_TTL_DAYS = 60
PENDING_TTL_DAYS = 30
TRAIT_DAYS = 3             # different entry days before a trait becomes visible
TRAIT_PENDING_DAYS = 60    # hidden trait without a new confirmation -> delete
SHORT_ARCHIVE_DAYS = 180   # joy, drain, helps -> archive
LONG_ARCHIVE_DAYS = 365    # decision, person, word, goal -> archive
ARCHIVE_TTL_DAYS = 365     # archive -> delete
ROLLBACK_DAYS = 14         # old_* tables kept for rollback, then dropped

ARCHIVE_TTL = {
    "joy": SHORT_ARCHIVE_DAYS,
    "drain": SHORT_ARCHIVE_DAYS,
    "helps": SHORT_ARCHIVE_DAYS,
    "decision": LONG_ARCHIVE_DAYS,
    "person": LONG_ARCHIVE_DAYS,
    "word": LONG_ARCHIVE_DAYS,
    "goal": LONG_ARCHIVE_DAYS,
    "trait": LONG_ARCHIVE_DAYS,
}
FOREVER_KINDS = frozenset({"avoid", "style"})
GOAL_CATEGORIES = ("values", "dreams")

MIGRATION_KEY = "card_migration"
OLD_SUMMARY_KEY = "old_memory_summary"
UNDO_KEY = "card_undo"
DRIVE_KEY = "card_drive"          # {"consent": bool, "at": float, "dirty": bool, "put_at": float | None}
PORTRAIT_FILE_KEY = "portrait_file"
UNDO_SECONDS = 60
UNDO_MAX = 20

CARD_PATH = "Карточка vetka.md"

LEGACY_CAT_TO_KIND = {
    "people": "person",
    "helps": "helps",
    "difficult": "drain",
    "sore": "drain",
    "body": "drain",
    "values": "goal",
    "dreams": "goal",
    "unclosed": "unknown",
    "gaps": "unknown",
    "themes": "goal",
    "style": "style",
}
LEGACY_PORTRAIT_CATS = ("difficult", "people", "helps", "values", "themes", "unclosed", "dreams", "sore", "gaps", "body")

EVAL_BAN = re.compile(_B["CARD_EVAL_BAN"], re.I)
SENSITIVE_BAN = re.compile(_B["CARD_SENSITIVE_BAN"] + "|" + _B["FACTS_BAN"], re.I)
KIND_LABELS: dict[str, str] = _B["CARD_KIND_LABELS"]
SOURCE_LABELS: dict[str, str] = _B["CARD_SOURCE_LABELS"]
KIN = _B["KIN"]
_KIN_STEMS = _B["_KIN_STEMS"]
RETURN_THREAD = _B["RETURN_THREAD"]

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS card (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    person TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'said',
    times INTEGER NOT NULL DEFAULT 1,
    src TEXT NOT NULL DEFAULT '[]',
    due TEXT,
    confirmed TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'live',
    meta TEXT NOT NULL DEFAULT '{}',
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS card_state_kind ON card(state, kind);
CREATE TABLE IF NOT EXISTS card_wrong (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    meta TEXT NOT NULL DEFAULT '{}',
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    src TEXT NOT NULL DEFAULT '[]',
    created REAL NOT NULL
);
"""


class MigrationError(RuntimeError):
    """Atomic card migration invariant failed; DB rolled back to legacy tables."""


# --- text & date helpers -----------------------------------------------------------------

def ws(text: Any) -> str:
    return " ".join(str(text or "").split())


def clip(text: Any, limit: int = TEXT_CHARS) -> str:
    s = ws(text)
    return s if len(s) <= limit else s[:limit - 1].rstrip() + "…"


def norm(text: Any) -> str:
    return ws(str(text or "").lower().replace("ё", "е")).strip(" .,!?;:—-«»\"'…")


def norm_words(text: Any) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", str(text or "").lower().replace("ё", "е")).split())


def fingerprint(text: Any) -> str:
    return hashlib.sha256(norm(text).encode("utf-8")).hexdigest()[:16]


_STOP_STEMS = frozenset({
    "похож", "кажет", "помог", "нрави", "любит", "люблю", "бывае", "обычн", "иногд", "всегд",
    "часто", "очень", "прост", "когда", "после", "перед", "через", "котор", "можно", "нужно",
    "хочет", "думае", "говор", "писал", "сказа", "стало", "будет", "этого", "этому", "чтобы",
})


def stems(text: Any) -> set[str]:
    return {w[:5] for w in norm_words(text).split() if len(w) >= 4 and w[:5] not in _STOP_STEMS}


def same_text(a: Any, b: Any) -> bool:
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    wa, wb = stems(na), stems(nb)
    return bool(wa and wb) and len(wa & wb) >= max(2, 0.6 * min(len(wa), len(wb)))


def parse_day(raw: Any) -> date | None:
    try:
        return date.fromisoformat(str(raw or "")[:10])
    except ValueError:
        return None


def parse_src(raw: Any) -> list[int]:
    if isinstance(raw, (list, tuple, set)):
        items = list(raw)
    elif isinstance(raw, str):
        try:
            items = json.loads(raw)
        except ValueError:
            return []
    else:
        return []
    if not isinstance(items, list):
        return []
    return sorted({i for i in items if isinstance(i, int) and not isinstance(i, bool) and i > 0})


def parse_meta(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw:
        try:
            got = json.loads(raw)
            return got if isinstance(got, dict) else {}
        except ValueError:
            return {}
    return {}


def primary_entry_id(row) -> int:
    src = parse_src(row["src"])
    if src:
        return src[-1]
    meta = parse_meta(row["meta"])
    eid = meta.get("entry_id")
    return eid if isinstance(eid, int) and not isinstance(eid, bool) and eid > 0 else 0


def row_day_time(db, row) -> tuple[str, str]:
    meta = parse_meta(row["meta"])
    d, hm = str(meta.get("day") or ""), str(meta.get("time") or "")
    if d:
        return d, hm
    eid = primary_entry_id(row)
    if eid:
        ent = db.one("SELECT day, time FROM entries WHERE id=?", eid)
        if ent is not None:
            return ent["day"], ent["time"]
    return str(row["confirmed"] or ""), ""


def _person_re(person: str) -> re.Pattern | None:
    p = norm(person)
    if not p:
        return None
    base = re.sub(r"[аяоеыиуюьй]$", "", p) if len(p) > 2 else p
    stem = _KIN_STEMS.get(p) or re.escape(base) + r"\w*"
    return re.compile(rf"(?<!\w){stem}", re.I)


def mentions(text: str, people) -> bool:
    t = str(text or "").lower().replace("ё", "е")
    for person in people:
        rx = _person_re(person)
        if rx is not None and rx.search(t):
            return True
    return False


NAME_LEAST, NAME_LIKE = 5, 0.75  # буквы в имени и доля общих: короче («Маша» и «Саша») похожи и разные люди


def near_names(db, text: str) -> list[tuple[str, str]]:
    """Имена в тексте, похожие на имена людей из карточки, но другие: (как в тексте, как в карточке). Голос распознаётся с ошибкой; падеж
    («Ратибору») — не ошибка. Первое слово предложения не в счёт: там с заглавной любое. Один ли это человек, решает автор ответа."""
    known = {w for r in rows(db, kind="person") for w in re.findall(r"\b[А-ЯЁ][а-яё]+", r["person"] or "") if len(w) >= NAME_LEAST}
    out = []
    for w in dict.fromkeys(re.findall(r"(?<=[\w,»)] )[А-ЯЁ][а-яё]+", text or "")):
        if len(w) < NAME_LEAST or any(w.startswith(k[:-1] if k[-1] in "аеийоуыьэюя" else k) for k in known):
            continue
        like = max(known, key=lambda k: SequenceMatcher(None, w.lower(), k.lower()).ratio(), default="")
        if like and SequenceMatcher(None, w.lower(), like.lower()).ratio() >= NAME_LIKE:
            out.append((w, like))
    return out


def is_goal_text(kind: str, text: Any) -> bool:
    return kind == "goal" and str(text or "").lstrip().startswith("«")


def is_return_thread(text: Any) -> bool:
    return str(text or "").strip().lower().startswith(RETURN_THREAD.lower())


def verified_quote(quote: Any, entry_text: Any) -> bool:
    """True iff `quote` appears verbatim in `entry_text` (whitespace & ё normalized, case-insensitive)."""
    q = ws(quote).lower().replace("ё", "е").strip("«»\"„“ ")
    t = ws(entry_text).lower().replace("ё", "е")
    if len(q) < 3 or not t:
        return False
    if q in t:
        return True
    qw = norm_words(q)
    tw = norm_words(t)
    return len(qw) >= 3 and qw in tw


def is_eval_banned(text: Any) -> bool:
    return bool(EVAL_BAN.search(str(text or "")))


def is_sensitive(text: Any) -> bool:
    s = str(text or "")
    return bool(SENSITIVE_BAN.search(s) or value.sick(s))


def source_label(source: str, times: int = 1, vy: bool = True) -> str:
    if source == SAID:
        return SOURCE_LABELS["said_vy" if vy else "said"]
    if source == COUNTED:
        if times <= 1:
            return SOURCE_LABELS["counted_1"]
        return SOURCE_LABELS["counted"].format(n=times)
    if source == CONFIRMED:
        return SOURCE_LABELS["confirmed"]
    return SOURCE_LABELS["guess"]


# --- Drive consent & dirty flags ---------------------------------------------------------

def drive_state(db) -> dict[str, Any]:
    raw = db.get(DRIVE_KEY)
    raw = raw if isinstance(raw, dict) else {}
    return {
        "consent": raw.get("consent") is True,
        "at": raw.get("at") if isinstance(raw.get("at"), (int, float)) else None,
        "dirty": raw.get("dirty") is True,
        "put_at": raw.get("put_at") if isinstance(raw.get("put_at"), (int, float)) else None,
    }


def drive_consent(db) -> bool:
    return drive_state(db)["consent"]


def _scrub_queued_file_text(db, kind: str, path: str) -> None:
    """Keep old queue items usable without retaining a stale personal snapshot."""
    db.x("UPDATE jobs SET payload=json_remove(payload, '$.text') "
         "WHERE kind=? AND json_valid(payload) AND json_extract(payload, '$.path')=?", kind, path)


def set_drive_consent(db, consent: bool, now: float) -> dict[str, Any]:
    st = drive_state(db)
    _scrub_queued_file_text(db, "put_private_text", CARD_PATH)
    new_st = {
        "consent": bool(consent),
        "at": now,
        "dirty": True if consent else False,
        "put_at": None if consent and not st["consent"] else st["put_at"],
    }
    # A previously exported snapshot may still contain a removed row. Schedule
    # its cleanup even when consent is withdrawn before the pending write starts.
    with (nullcontext() if db.conn.in_transaction else db.tx()):
        db.set(DRIVE_KEY, new_st)
        if not consent and db.get("card_export_scrub", False):
            db.set("card_export_inflight", True)
            pending = db.one("SELECT 1 FROM jobs WHERE kind='put_private_text' AND done_at IS NULL "
                             "AND json_valid(payload) AND json_extract(payload, '$.path')=? LIMIT 1", CARD_PATH)
            if pending is None:
                db.add_job("put_private_text", {"path": CARD_PATH, "card_live": True, "vy": db.get("card_export_vy", True)})
    return new_st


def mark_card_drive_dirty(db, immediate: bool = False, removed: bool = False) -> None:
    _scrub_queued_file_text(db, "put_private_text", CARD_PATH)
    st = drive_state(db)
    if not st["consent"]:
        return
    if removed and (db.get("card_exported", False) or db.get("card_export_inflight", False)):
        db.set("card_export_scrub", True)
    if immediate:
        db.set(DRIVE_KEY, {**st, "dirty": True, "put_at": None})
    elif not st["dirty"]:
        db.set(DRIVE_KEY, {**st, "dirty": True})


def mark_portrait_dirty(db, immediate: bool = False) -> None:
    from . import portrait
    _scrub_queued_file_text(db, "put_text", portrait.PATH)
    st = db.get(PORTRAIT_FILE_KEY)
    st = st if isinstance(st, dict) else {}
    if immediate:
        db.set(PORTRAIT_FILE_KEY, {"dirty": True})
    elif st.get("dirty") is not True:
        db.set(PORTRAIT_FILE_KEY, {**st, "dirty": True})


def _is_legacy_portrait_row(kind: str, source: str, meta: dict[str, Any]) -> bool:
    """Whether this card row belongs to the legacy Drive portrait file (before explicit card Drive consent)."""
    return meta.get("old_cat") in LEGACY_PORTRAIT_CATS



# --- rejections (`card_wrong`) -----------------------------------------------------------

def is_rejected(db, kind: str, text: str) -> bool:
    """Check whether `text` was marked 'Это не так' by the user (exact or same-kind stem overlap)."""
    nt = norm(text)
    if not nt:
        return True
    for r in db.q("SELECT kind, text FROM card_wrong"):
        if norm(r["text"]) == nt:
            return True
        if r["kind"] == kind and same_text(r["text"], nt):
            return True
    return False


def wrong_rows(db, limit: int = WRONG_MAX_ROWS) -> list:
    return db.q("SELECT * FROM card_wrong ORDER BY id DESC LIMIT ?", limit)


# --- CRUD --------------------------------------------------------------------------------

def _erase_old_portrait_copy(db, row) -> None:
    """Remove the retained migration copy when its card row is removed."""
    meta = parse_meta(row["meta"])
    old_id = meta.get("old_id")
    if isinstance(old_id, int) and "old_portrait" in _existing_tables(db):
        db.x("DELETE FROM old_portrait WHERE id=?", old_id)


def add(
    db,
    kind: str,
    text: str,
    *,
    person: str = "",
    reason: str = "",
    source: str = SAID,
    times: int = 1,
    src: list[int] | tuple[int, ...] | set[int] = (),
    due: str | None = None,
    confirmed: str | None = None,
    state: str = LIVE,
    meta: dict[str, Any] | None = None,
    replaces: int = 0,
    quote: str = "",
    entry_text: str = "",
    from_model: bool = False,
    now: float | None = None,
    today: date | None = None,
    mark_files: bool = True,
) -> int | None:
    """Insert or update a card row with full code-enforced invariants. Returns row id or None if rejected."""
    if kind not in KINDS or state not in STATES:
        return None
    now_ts = time.time() if now is None else float(now)
    today_d = today or date.fromtimestamp(now_ts)
    conf_day = (parse_day(confirmed) or today_d).isoformat()
    text_clean = clip(text, TEXT_CHARS)
    reason_clean = clip(reason, REASON_CHARS)
    person_clean = clip(person, PERSON_CHARS)
    if not text_clean:
        return None

    m = dict(meta or {})
    src_ids = parse_src(list(src))
    due_d = parse_day(due)
    due_str = due_d.isoformat() if due_d else None

    # 1. Code-enforced source assignment when coming from model output
    src_kind = source if source in SOURCES else GUESS
    if from_model:
        q_ok = bool(quote and entry_text and verified_quote(quote, entry_text))
        text_ok = bool(entry_text and verified_quote(text_clean, entry_text))
        if kind in ("word", "style", "avoid") and q_ok and not text_ok:
            text_clean = clip(quote, TEXT_CHARS)
            text_ok = True
        reason_ok = not reason_clean or verified_quote(reason_clean, entry_text)
        person_ok = not person_clean or verified_quote(person_clean, entry_text)
        if kind == "word" and not (q_ok and text_ok):
            return None
        src_kind = SAID if q_ok and text_ok and reason_ok and person_ok else GUESS

    # 2. Close-people & drain guards
    if kind == "person":
        if is_eval_banned(text_clean) or is_eval_banned(reason_clean):
            return None
    if kind == "drain":
        if is_eval_banned(text_clean):
            return None
        if person_clean:
            if m.get("sore"):
                # Sore topic about a situation (e.g. parent illness): keep safety reference in meta, NOT person column
                m["sore_person"] = person_clean
                person_clean = ""
            else:
                # "Выматывает" is strictly about an activity/situation, never about a person
                return None

    # 3. Sensitive topic guard for guess and counted
    if src_kind in (GUESS, COUNTED) and (is_sensitive(text_clean) or is_sensitive(reason_clean)):
        return None

    # 4. Rejection stop-list check ("Это не так")
    if state != PENDING and is_rejected(db, kind, text_clean):
        return None

    # 5. Track primary text entry_id for safe cascade delete
    if src_ids and "text_eid" not in m:
        m["text_eid"] = src_ids[-1]
    if src_ids and "day" not in m:
        ent = db.one("SELECT day, time FROM entries WHERE id=?", src_ids[-1])
        if ent is not None:
            m["day"], m["time"] = ent["day"], ent["time"]

    displaced = False
    # 6. Explicit replacement check (`replaces`)
    if isinstance(replaces, int) and not isinstance(replaces, bool) and replaces > 0:
        old = db.one("SELECT * FROM card WHERE id=?", replaces)
        if old is not None and old["kind"] == kind and norm(old["person"]) == norm(person_clean):
            # Protect user's explicit goal in quotes from being overwritten by non-goal text
            if is_goal_text(old["kind"], old["text"]) and not is_goal_text(kind, text_clean):
                replaces = 0
            else:
                if _is_legacy_portrait_row(old["kind"], old["source"], parse_meta(old["meta"])):
                    mark_portrait_dirty(db, immediate=True)
                _erase_old_portrait_copy(db, old)
                displaced = True
                if old["source"] == GUESS:
                    if src_kind == SAID:
                        # Confirmed in user's own words -> delete guess, create fresh `said` row
                        db.x("DELETE FROM card WHERE id=?", old["id"])
                    else:
                        # Guess NEVER promotes itself to fact
                        src_kind = GUESS
                        db.x("DELETE FROM card WHERE id=?", old["id"])
                else:
                    # Explicit replacement: delete old row so no duplicate / contradiction stays
                    db.x("DELETE FROM card WHERE id=?", old["id"])

    # 7. Exact duplicate check (merge confirmation without duplicates)
    existing = None
    if state != PENDING:
        for r in db.q("SELECT * FROM card WHERE kind=? AND state IN (?,?)", kind, LIVE, ARCHIVE):
            if (norm(r["person"]) == norm(person_clean) and norm(r["text"]) == norm(text_clean)
                    and ((not m.get("old_cat") and not parse_meta(r["meta"]).get("old_cat"))
                         or (m.get("from") == "import_portrait" and parse_meta(r["meta"]).get("from") == "import_portrait"
                             and m.get("old_cat") == parse_meta(r["meta"]).get("old_cat")
                             and m.get("day") == parse_meta(r["meta"]).get("day")
                             and m.get("time") == parse_meta(r["meta"]).get("time")
                             and src_ids == parse_src(r["src"])))):
                existing = r
                break
    if existing is not None:
        old_src = parse_src(existing["src"])
        merged_src = sorted(set(old_src) | set(src_ids))
        if existing["source"] == GUESS and src_kind == SAID:
            # Guess confirmed by user's own words -> delete old guess, insert brand-new `said` row
            db.x("DELETE FROM card WHERE id=?", existing["id"])
            displaced = True
        else:
            # Confirm existing row; guess NEVER promotes to counted/said!
            keep_src_kind = existing["source"]
            new_times = max(int(existing["times"]), len(merged_src)) if keep_src_kind == COUNTED else int(existing["times"])
            old_meta = parse_meta(existing["meta"])
            old_meta.update({k: v for k, v in m.items() if k not in ("text_eid", "day", "time")})
            db.x(
                "UPDATE card SET reason=?, times=?, src=?, due=COALESCE(?, due), confirmed=?, state=?, meta=?, updated=? WHERE id=?",
                reason_clean or existing["reason"],
                new_times,
                json.dumps(merged_src),
                due_str,
                conf_day,
                LIVE,
                json.dumps(old_meta, ensure_ascii=False),
                now_ts,
                existing["id"],
            )
            if mark_files:
                mark_card_drive_dirty(db)
                if _is_legacy_portrait_row(kind, keep_src_kind, old_meta):
                    mark_portrait_dirty(db)
            return int(existing["id"])

    # 8. Close-person live cap (max 2 live rows per person)
    if kind == "person" and person_clean and state == LIVE:
        same_person = [
            r for r in db.q("SELECT * FROM card WHERE kind='person' AND state=? ORDER BY updated ASC, id ASC", LIVE)
            if norm(r["person"]) == norm(person_clean)
        ]
        if len(same_person) >= PERSON_MAX_ROWS:
            if src_kind == GUESS:
                return None  # do not displace facts with a guess
            for drop in same_person[: len(same_person) - PERSON_MAX_ROWS + 1]:
                # Preserve the observation and its provenance; the cap applies only to live rows.
                db.x("UPDATE card SET state=?, updated=? WHERE id=?", ARCHIVE, now_ts, drop["id"])
                displaced = True

    final_times = max(1, int(times)) if src_kind == COUNTED else 1
    cid = db.ins(
        "INSERT INTO card(kind, person, text, reason, source, times, src, due, confirmed, state, meta, created, updated) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        kind,
        person_clean,
        text_clean,
        reason_clean,
        src_kind,
        final_times,
        json.dumps(src_ids),
        due_str,
        conf_day,
        state,
        json.dumps(m, ensure_ascii=False),
        now_ts,
        now_ts,
    )
    if mark_files and state == LIVE:
        mark_card_drive_dirty(db, immediate=displaced, removed=displaced)
        if _is_legacy_portrait_row(kind, src_kind, m):
            mark_portrait_dirty(db)
    return int(cid)


def trait_rows(db, limit: int = TRIAGE_MAX_ROWS) -> list:
    """Hidden and visible traits for the triage model, so that it can point at the same one again."""
    return db.q("SELECT * FROM card WHERE kind=? AND state IN (?,?) ORDER BY updated DESC, id DESC LIMIT ?", TRAIT, LIVE, PENDING, limit)


def _entry_days(db, ids: list[int]) -> set[str]:
    """Distinct diary days of the supporting entries."""
    return {r["day"] for r in db.q(f"SELECT DISTINCT day FROM entries WHERE id IN ({','.join('?' * len(ids))})", *ids)} if ids else set()


def add_trait(db, text: Any, quote: Any, entry, now: float, today: date, tid: Any = 0) -> int | None:
    """Note a repeated behaviour (LOG-91). Counts different entry days, not mentions: below `TRAIT_DAYS` the row stays hidden.
    The quote must be verbatim; labels, diagnoses, sensitive topics and anything the person marked wrong are refused."""
    from . import explain

    text_clean = clip(text, TEXT_CHARS)
    if not text_clean or not verified_quote(quote, entry["text"]):
        return None
    if is_eval_banned(text_clean) or is_sensitive(text_clean) or explain.label_bad(text_clean, strict=True) or is_rejected(db, TRAIT, text_clean):
        return None
    pool = db.q("SELECT * FROM card WHERE kind=? ORDER BY updated DESC, id DESC", TRAIT)
    old = next((r for r in pool if type(tid) is int and r["id"] == tid), None) or next((r for r in pool if same_text(r["text"], text_clean)), None)
    src = sorted({*(parse_src(old["src"]) if old is not None else []), entry["id"]})
    days = len(_entry_days(db, src))
    state = LIVE if days >= TRAIT_DAYS else PENDING
    if old is None:
        meta = {"day": entry["day"], "time": entry["time"]}
        cid = db.ins("INSERT INTO card(kind, person, text, reason, source, times, src, confirmed, state, meta, created, updated) "
                     "VALUES(?,'',?,'',?,?,?,?,?,?,?,?)", TRAIT, text_clean, COUNTED, days, json.dumps(src), entry["day"], state,
                     json.dumps(meta, ensure_ascii=False), now, now)
    else:
        cid = old["id"]
        db.x("UPDATE card SET times=?, src=?, confirmed=?, state=?, updated=? WHERE id=?", days, json.dumps(src),
             max(str(old["confirmed"]), str(entry["day"])), state, now, cid)
    if state == LIVE:
        mark_card_drive_dirty(db)
    return int(cid)


def get(db, cid: Any):
    if not isinstance(cid, int) or isinstance(cid, bool) or cid <= 0:
        return None
    return db.one("SELECT * FROM card WHERE id=?", cid)


def rows(
    db,
    *,
    kind: str | tuple[str, ...] | None = None,
    state: str | tuple[str, ...] = LIVE,
    first: bool = False,
    since: float | None = None,
    person: str | None = None,
) -> list:
    sql = "SELECT * FROM card WHERE 1=1"
    args: list[Any] = []
    if isinstance(state, str):
        sql += " AND state=?"
        args.append(state)
    elif state:
        sql += f" AND state IN ({','.join('?' * len(state))})"
        args.extend(state)
    if isinstance(kind, str):
        sql += " AND kind=?"
        args.append(kind)
    elif kind:
        sql += f" AND kind IN ({','.join('?' * len(kind))})"
        args.extend(kind)
    if since is not None:
        sql += " AND created >= ?"
        args.append(since)
    got = db.q(sql + " ORDER BY confirmed DESC, updated DESC, id DESC", *args)
    out = []
    np = norm(person) if person else ""
    for r in got:
        if first and parse_meta(r["meta"]).get("sore"):
            continue
        if np and norm(r["person"]) != np:
            continue
        out.append(r)
    return out


def mark_wrong(db, cid: Any, now: float) -> bool:
    """User clicked 'Это не так' or corrected vetka in chat: record in `card_wrong` and delete row."""
    row = get(db, cid)
    if row is None:
        return False
    _erase_old_portrait_copy(db, row)
    db.ins(
        "INSERT INTO card_wrong(kind, text, src, created, meta) VALUES(?,?,?,?,?)",
        row["kind"],
        row["text"],
        row["src"],
        now,
        row["meta"],
    )
    portrait_changed = False
    for candidate in db.q("SELECT * FROM card"):
        if norm(candidate["text"]) != norm(row["text"]) and not (candidate["kind"] == row["kind"] and same_text(candidate["text"], row["text"])):
            continue
        _erase_old_portrait_copy(db, candidate)
        db.x("DELETE FROM card WHERE id=?", candidate["id"])
        portrait_changed |= _is_legacy_portrait_row(candidate["kind"], candidate["source"], parse_meta(candidate["meta"]))
    mark_card_drive_dirty(db, immediate=True, removed=True)
    if portrait_changed:
        mark_portrait_dirty(db, immediate=True)
    return True


def remove(db, cid: Any, now: float | None = None) -> bool:
    """User clicked 'Убрать': delete row; with `now`, hold in `state.card_undo` for 60s Undo."""
    row = get(db, cid)
    if row is None or not db.x("DELETE FROM card WHERE id=?", row["id"]):
        return False
    _erase_old_portrait_copy(db, row)
    if now is not None:
        raw = db.get(UNDO_KEY)
        keep = [r for r in raw if isinstance(r, dict) and r.get("until", 0) > now] if isinstance(raw, list) else []
        db.set(UNDO_KEY, keep[-(UNDO_MAX - 1) :] + [{**dict(row), "until": now + UNDO_SECONDS}])
    mark_card_drive_dirty(db, immediate=True, removed=True)
    if _is_legacy_portrait_row(row["kind"], row["source"], parse_meta(row["meta"])):
        mark_portrait_dirty(db, immediate=True)
    return True


def restore(db, cid: Any, now: float) -> bool:
    """'Вернуть' after 'Убрать' within 60s. Never restores if any source entry was deleted."""
    raw = db.get(UNDO_KEY)
    if not isinstance(raw, list):
        return False
    hit = next((r for r in raw if isinstance(r, dict) and r.get("id") == cid and r.get("until", 0) > now), None)
    if hit is None:
        return False
    src_ids = parse_src(hit.get("src"))
    if src_ids:
        alive = {r["id"] for r in db.q(f"SELECT id FROM entries WHERE id IN ({','.join('?' * len(src_ids))})", *src_ids)}
        if not set(src_ids) <= alive:
            db.set(UNDO_KEY, [r for r in raw if r is not hit])
            return False
    cols = ("id", "kind", "person", "text", "reason", "source", "times", "src", "due", "confirmed", "state", "meta", "created", "updated")
    with db.tx():
        db.set(UNDO_KEY, [r for r in raw if r is not hit])
        db.x(
            f"INSERT OR IGNORE INTO card({', '.join(cols)}) VALUES({','.join('?' * len(cols))})",
            *(hit[c] for c in cols),
        )
    mark_card_drive_dirty(db, immediate=True)
    if _is_legacy_portrait_row(hit["kind"], hit["source"], parse_meta(hit.get("meta"))):
        mark_portrait_dirty(db, immediate=True)
    return True


def revive(db, text: str, today: date, now: float) -> int:
    """Bring archived rows back to live when a new entry mentions the same person or >=2 significant stems."""
    if not (text or "").strip():
        return 0
    entry_stems = stems(text)
    revived = 0
    portrait_changed = False
    for r in db.q("SELECT * FROM card WHERE state=?", ARCHIVE):
        hit = False
        if r["person"] and mentions(text, [r["person"]]):
            hit = True
        elif len(entry_stems & stems(f"{r['text']} {r['reason']}")) >= 2:
            hit = True
        if hit:
            db.x("UPDATE card SET state=?, confirmed=?, updated=? WHERE id=?", LIVE, today.isoformat(), now, r["id"])
            revived += 1
            portrait_changed |= _is_legacy_portrait_row(r["kind"], r["source"], parse_meta(r["meta"]))
    if portrait_changed:
        mark_portrait_dirty(db)
    return revived


# --- lifecycle & deletion ----------------------------------------------------------------

def cleanup(db, now: float, today: date) -> dict[str, int]:
    """Apply TTLs: expire guesses/plans/unknowns/pending, archive stale rows, delete year-old archive, drop old_* after 14d."""
    deleted = archived = dropped_old = 0
    legacy_before = {r["id"]: r for r in db.q("SELECT * FROM card") if parse_meta(r["meta"]).get("old_id")}
    # 1. Guesses live 60 days without confirmation -> DELETE (never archived)
    guess_cut = (today - timedelta(days=GUESS_TTL_DAYS)).isoformat()
    for r in db.q("SELECT id, kind, confirmed, meta FROM card WHERE source=? AND confirmed < ?", GUESS, guess_cut):
        if r["kind"] in FOREVER_KINDS or r["kind"] == "plan" or parse_meta(r["meta"]).get("old_cat"):
            continue
        deleted += db.x("DELETE FROM card WHERE id=?", r["id"])

    # 2. Plans: due + 7d (except return threads, capped at 7d from created), no due -> 30d, hard cap 90d
    plan_due_cut = (today - timedelta(days=PLAN_AFTER_DUE_DAYS)).isoformat()
    plan_nodue_cut = (today - timedelta(days=PLAN_NO_DUE_DAYS)).isoformat()
    for r in db.q("SELECT id, text, due, confirmed, created FROM card WHERE kind='plan'"):
        if is_return_thread(r["text"]):
            if r["created"] < now - PLAN_NO_DUE_DAYS * 86400:
                deleted += db.x("DELETE FROM card WHERE id=?", r["id"])
            continue
        if r["due"]:
            if r["due"] < plan_due_cut or r["created"] < now - PLAN_MAX_DAYS * 86400:
                deleted += db.x("DELETE FROM card WHERE id=?", r["id"])
        else:
            if r["confirmed"] < plan_nodue_cut or r["created"] < now - PLAN_NO_DUE_DAYS * 86400:
                deleted += db.x("DELETE FROM card WHERE id=?", r["id"])

    # 3. Unknown ("чего не знаем"): 60 days or after 1 question -> DELETE
    # Legacy portrait `unclosed`/`gaps` rows follow portrait archive/expiry lifecycle instead.
    unk_cut = (today - timedelta(days=UNKNOWN_TTL_DAYS)).isoformat()
    for r in db.q("SELECT id, confirmed, meta FROM card WHERE kind='unknown'"):
        m = parse_meta(r["meta"])
        if m.get("old_cat") in LEGACY_PORTRAIT_CATS:
            continue
        if r["confirmed"] < unk_cut or m.get("asked") is not None:
            deleted += db.x("DELETE FROM card WHERE id=?", r["id"])

    # 4. Pending offered tips: 30 days -> DELETE
    deleted += db.x("DELETE FROM card WHERE state=? AND kind!=? AND created < ?", PENDING, TRAIT, now - PENDING_TTL_DAYS * 86400)
    deleted += db.x("DELETE FROM card WHERE state=? AND kind=? AND updated < ?", PENDING, TRAIT, now - TRAIT_PENDING_DAYS * 86400)

    # 5. Live rows -> archive after their kind's TTL
    for kind, days in ARCHIVE_TTL.items():
        cut = (today - timedelta(days=days)).isoformat()
        archived += db.x(
            "UPDATE card SET state=?, updated=? WHERE kind=? AND state=? AND confirmed < ?",
            ARCHIVE, now, kind, LIVE, cut,
        )
    legacy_unk_cut = (today - timedelta(days=LONG_ARCHIVE_DAYS)).isoformat()
    for r in db.q("SELECT id, meta FROM card WHERE kind='unknown' AND state=? AND confirmed < ?", LIVE, legacy_unk_cut):
        if parse_meta(r["meta"]).get("old_cat") in LEGACY_PORTRAIT_CATS:
            archived += db.x("UPDATE card SET state=?, updated=? WHERE id=?", ARCHIVE, now, r["id"])

    # 6. Archived rows -> DELETE after 1 year in archive
    deleted += db.x("DELETE FROM card WHERE state=? AND updated < ? AND kind NOT IN (?,?)",
                    ARCHIVE, now - ARCHIVE_TTL_DAYS * 86400, *sorted(FOREVER_KINDS))

    # 7. Expired undo items
    undo = db.get(UNDO_KEY)
    if isinstance(undo, list) and undo:
        keep = [r for r in undo if isinstance(r, dict) and r.get("until", 0) > now]
        if keep != undo:
            db.set(UNDO_KEY, keep)

    # 8. Drop old_* rollback tables after 14 days
    mig = db.get(MIGRATION_KEY)
    if isinstance(mig, dict) and mig.get("ok") and not mig.get("old_purged"):
        purge_at = mig.get("purge_at")
        if isinstance(purge_at, (int, float)) and now >= purge_at:
            dropped_old = drop_old_tables(db)
            db.x("DELETE FROM state WHERE key=?", OLD_SUMMARY_KEY)
            db.set(MIGRATION_KEY, {**mig, "old_purged": True, "old_purged_at": now})

    if deleted:
        remaining = {r["id"] for r in db.q("SELECT id FROM card")}
        for cid, row in legacy_before.items():
            if cid not in remaining:
                _erase_old_portrait_copy(db, row)
    if deleted or archived:
        mark_card_drive_dirty(db, immediate=bool(deleted), removed=bool(deleted or archived))
        mark_portrait_dirty(db, immediate=bool(deleted))
    return {"deleted": deleted, "archived": archived, "dropped_old": dropped_old}


def _existing_tables(db) -> set[str]:
    return {r["name"] for r in db.q("SELECT name FROM sqlite_master WHERE type='table'")}


def drop_old_tables(db) -> int:
    tables = _existing_tables(db)
    n = 0
    for t in OLD_TABLES:
        ot = f"old_{t}"
        if ot in tables:
            db.x(f'DROP TABLE IF EXISTS "{ot}"')
            n += 1
    return n


def forget_entries(db, entry_ids) -> None:
    """Erase card rows, rejections, undo entries, and any old_* rows derived from `entry_ids`. No own tx."""
    gone = {int(i) for i in entry_ids}
    if not gone:
        return
    changed = portrait_changed = False
    for r in db.q("SELECT * FROM card"):
        src = parse_src(r["src"])
        if not (gone & set(src)):
            continue
        meta = parse_meta(r["meta"])
        rem = [i for i in src if i not in gone]
        text_eid = meta.get("text_eid")
        if r["kind"] == TRAIT and rem:  # fewer than three days left -> hidden again
            days = len(_entry_days(db, rem))
            state = PENDING if days < TRAIT_DAYS else r["state"]
            first = db.one("SELECT day, time FROM entries WHERE id=?", rem[0])
            meta.update({"day": first["day"], "time": first["time"]} if first is not None else {})
            db.x("UPDATE card SET src=?, times=?, state=?, meta=? WHERE id=?", json.dumps(rem), max(1, days), state,
                 json.dumps(meta, ensure_ascii=False), r["id"])
            changed = True
            continue
        # Delete if no source remains, or composite_src (helps), or the entry that authored the text was deleted
        if not rem or meta.get("composite_src") or (text_eid in gone) or (src and src[0] in gone and len(src) == 1):
            db.x("DELETE FROM card WHERE id=?", r["id"])
        else:
            new_times = min(int(r["times"]), len(rem)) if r["source"] == COUNTED else int(r["times"])
            db.x("UPDATE card SET src=?, times=? WHERE id=?", json.dumps(rem), max(1, new_times), r["id"])
        changed = True
        if _is_legacy_portrait_row(r["kind"], r["source"], meta):
            portrait_changed = True

    for r in db.q("SELECT id, src FROM card_wrong"):
        if gone & set(parse_src(r["src"])):
            db.x("DELETE FROM card_wrong WHERE id=?", r["id"])

    # Drop matching undo entries
    raw_undo = db.get(UNDO_KEY)
    if isinstance(raw_undo, list):
        keep_u = [u for u in raw_undo if not (isinstance(u, dict) and (gone & set(parse_src(u.get("src")))))]
        if len(keep_u) != len(raw_undo):
            db.set(UNDO_KEY, keep_u)

    # Also scrub any old_* tables still present during 14-day rollback window
    tables = _existing_tables(db)
    for t in OLD_TABLES:
        ot = f"old_{t}"
        if ot not in tables:
            continue
        for eid in gone:
            db.x(f'DELETE FROM "{ot}" WHERE entry_id=?', eid)
        if t == "helps":
            for eid in gone:
                db.x(f'DELETE FROM "{ot}" WHERE EXISTS (SELECT 1 FROM json_each("{ot}".src) WHERE value=?)', eid)
    old_sum = db.get(OLD_SUMMARY_KEY)
    if isinstance(old_sum, dict) and (gone & {i for i in old_sum.get("entry_ids") or [] if isinstance(i, int)}):
        db.x("DELETE FROM state WHERE key=?", OLD_SUMMARY_KEY)

    if changed:
        mark_card_drive_dirty(db, immediate=True, removed=True)
    if portrait_changed:
        mark_portrait_dirty(db, immediate=True)


def forget_day_orphans(db, day: str) -> None:
    """Erase imported portrait rows with no entry_id (`src='[]'`) tied to `day`, and old_* for that day."""
    changed = False
    for r in db.q("SELECT id, src, meta FROM card WHERE src='[]'"):
        if parse_meta(r["meta"]).get("day") == day:
            db.x("DELETE FROM card WHERE id=?", r["id"])
            changed = True
    for r in db.q("SELECT id, src, meta FROM card_wrong WHERE src='[]'"):
        if parse_meta(r["meta"]).get("day") == day:
            db.x("DELETE FROM card_wrong WHERE id=?", r["id"])
    undo = db.get(UNDO_KEY)
    if isinstance(undo, list):
        keep = [r for r in undo if not (isinstance(r, dict) and not parse_src(r.get("src"))
                and parse_meta(r.get("meta")).get("day") == day)]
        if keep != undo:
            db.set(UNDO_KEY, keep)
    tables = _existing_tables(db)
    if "old_portrait" in tables:
        db.x("DELETE FROM old_portrait WHERE entry_id=0 AND day=?", day)
    old_sum = db.get(OLD_SUMMARY_KEY)
    if isinstance(old_sum, dict) and any(ln.startswith(day) for ln in str(old_sum.get("text") or "").splitlines()):
        db.x("DELETE FROM state WHERE key=?", OLD_SUMMARY_KEY)
    if changed:
        mark_card_drive_dirty(db, immediate=True, removed=True)
        mark_portrait_dirty(db, immediate=True)


def forget_all(db) -> None:
    """Erase entire card, rejections, undo, and any old_* tables. No own tx."""
    db.x("DELETE FROM card")
    db.x("DELETE FROM card_wrong")
    db.x("DELETE FROM state WHERE key IN (?,?)", UNDO_KEY, OLD_SUMMARY_KEY)
    tables = _existing_tables(db)
    for t in OLD_TABLES:
        ot = f"old_{t}"
        if ot in tables:
            db.x(f'DELETE FROM "{ot}"')
    mark_card_drive_dirty(db, immediate=True, removed=True)
    mark_portrait_dirty(db, immediate=True)


# --- model context assembly (<= 1500 chars, topic-filtered, cache-safe) ------------------

def _format_context_line(r) -> str:
    label = KIND_LABELS.get(r["kind"], r["kind"])
    who = f" ({r['person']})" if r["person"] else ""
    body = r["text"]
    if r["kind"] == "decision" and r["reason"]:
        body = f"{body} — {_B['CARD_REASON'].format(reason=r['reason'])}"
    elif r["kind"] == "helps" and r["reason"]:
        body = f"{body} ({r['reason']})"
    elif r["kind"] == "plan" and r["due"]:
        body = f"{body} ({r['due']})"
    tags = []
    if r["source"] == GUESS:
        tags.append(_B["CARD_GUESS_NOTE"])
    elif r["source"] == COUNTED and int(r["times"]) > 1:
        tags.append(SOURCE_LABELS["counted"].format(n=int(r["times"])))
    suffix = f" [{'; '.join(tags)}]" if tags else ""
    return f"- {label}{who}: {body}{suffix}"


def _relevance(r, topic: str, topic_stems: set[str]) -> int:
    if not topic:
        return 0
    score = 0
    if r["person"] and mentions(topic, [r["person"]]):
        score += 10
    row_stems = stems(f"{r['text']} {r['reason']} {r['person']}")
    score += len(topic_stems & row_stems) * 3
    return score


def context_block(
    db,
    today: date,
    *,
    topic: str = "",
    first: bool = False,
    now: float | None = None,
    since: float = 0,
    calm: bool = True,
    max_chars: int = CONTEXT_CHARS,
) -> str:
    """Assemble <= 1500-char memory block for the model:
    1. Always `style` and `avoid`.
    2. Rows relevant to `topic` (mentioned person / shared stems).
    3. Open `plan` rows (soonest due first).
    4. Confirmed `facts.sure_lines(db)` (when `now` provided and `since == 0`).
    5. Fresh remaining live rows (`confirmed DESC, updated DESC`).
    Never includes `archive` or `pending` rows; never includes `sore` when `first=True`; never includes `word` when `calm=False`.
    """
    live = [r for r in rows(db, state=LIVE, first=first) if r["kind"] != TRAIT]  # a trait is told only when `explain` says so
    if since:
        new_ids = {r["id"] for r in db.q("SELECT id FROM entries WHERE source='tg' AND created > ?", since)}
        filtered = []
        for r in live:
            if r["kind"] in FOREVER_KINDS:
                filtered.append(r)
            else:
                src = parse_src(r["src"])
                if (src and (set(src) & new_ids)) or (not src and r["created"] > since):
                    filtered.append(r)
        live = filtered

    if not calm:
        live = [r for r in live if r["kind"] != "word"]

    topic_stems = stems(topic) if topic else set()

    always = [r for r in live if r["kind"] in ("style", "avoid")]
    rest = [r for r in live if r["kind"] not in ("style", "avoid")]

    scored = [(r, _relevance(r, topic, topic_stems)) for r in rest]
    relevant = [r for r, sc in sorted((x for x in scored if x[1] > 0), key=lambda x: (-x[1], x[0]["confirmed"], x[0]["updated"]), reverse=False)]
    # Sort relevant properly: highest score first, then newest confirmed/updated
    relevant = [r for r, _ in sorted((x for x in scored if x[1] > 0), key=lambda x: (-x[1], -x[0]["updated"], -x[0]["id"]))]
    rel_ids = {r["id"] for r in relevant}

    plans = sorted(
        [r for r in rest if r["kind"] == "plan" and r["id"] not in rel_ids],
        key=lambda r: (r["due"] is None, r["due"] or "9999-99-99", -r["updated"]),
    )
    plan_ids = {r["id"] for r in plans}
    fresh = [r for r in rest if r["id"] not in rel_ids and r["id"] not in plan_ids]

    ordered = always + relevant + plans + fresh

    head = _B["CARD_CONTEXT_HEAD"]
    out_lines: list[str] = []
    used = len(head)

    # Include confirmed patterns from Stage 2 facts if present
    pattern_lines: list[str] = []
    if now is not None and not since:
        from . import facts
        if sure := facts.sure_lines(db):
            pattern_lines = [f"- {t}" for _, t, _ in sure]

    for r in ordered:
        ln = _format_context_line(r)
        if used + len(ln) + 1 > max_chars:
            if r["kind"] in ("style", "avoid") and not out_lines:
                out_lines.append(ln[: max(0, max_chars - used)])
                used = max_chars
            continue
        out_lines.append(ln)
        used += len(ln) + 1

    if pattern_lines:
        p_head = "\n" + _B["context.patterns"]
        if used + len(p_head) + len(pattern_lines[0]) <= max_chars:
            p_added = []
            p_used = used + len(p_head)
            for pl in pattern_lines:
                if p_used + len(pl) + 1 > max_chars:
                    break
                p_added.append(pl)
                p_used += len(pl) + 1
            if p_added:
                out_lines.append("")
                out_lines.append(_B["context.patterns"].rstrip("\n"))
                out_lines.extend(p_added)

    if not out_lines:
        return ""
    return head + "\n".join(out_lines)


def triage_block(db, topic: str = "", max_rows: int = TRIAGE_MAX_ROWS, max_chars: int = TRIAGE_MAX_CHARS) -> str:
    """Numbered card rows for lightweight triage model (`replaces`, `close_plans`, `card_wrong`, `goal`, `like_help`)."""
    live = [r for r in rows(db, state=LIVE) if r["kind"] != TRAIT]  # traits go to their own block (`trait_rows`)
    if not live:
        return ""
    topic_stems = stems(topic) if topic else set()
    # Prioritize topic-relevant + plans + goals + helps + recent
    ranked = sorted(
        live,
        key=lambda r: (
            -_relevance(r, topic, topic_stems),
            0 if r["kind"] in ("plan", "helps", "goal", "person") else 1,
            -r["updated"],
            -r["id"],
        ),
    )
    out, used = [], 0
    for r in ranked[:max_rows]:
        who = f" ({r['person']})" if r["person"] else ""
        extra = ""
        if r["kind"] == "plan" and r["due"]:
            extra = f" (к {r['due']})"
        elif r["kind"] == "decision" and r["reason"]:
            extra = f" [{r['reason']}]"
        elif r["kind"] == "helps" and r["reason"]:
            extra = f" ({r['reason']})"
        src_tag = f" [{r['source']}]" if r["source"] == GUESS else ""
        ln = _B["CARD_LINE"].format(id=r["id"]) + f"{r['kind']}{who}: {r['text']}{extra}{src_tag} ({r['confirmed']})"
        if used + len(ln) + 1 > max_chars:
            break
        out.append(ln)
        used += len(ln) + 1
    return "\n".join(out)


# --- Mini-App snapshot & Drive rendering -------------------------------------------------

def snapshot(db, today: date, vy: bool = True) -> dict[str, Any]:
    """Unified memory snapshot for Mini-App: `card` (live) and `archive`, plus legacy keys for graceful UI/test compat."""
    def fmt_row(r) -> dict[str, Any]:
        d, hm = row_day_time(db, r)
        src = parse_src(r["src"])
        return {
            "id": r["id"],
            "kind": r["kind"],
            "label": KIND_LABELS.get(r["kind"], r["kind"]),
            "person": r["person"],
            "text": r["text"],
            "reason": r["reason"],
            "source": r["source"],
            "source_label": source_label(r["source"], int(r["times"]), vy=vy),
            "times": int(r["times"]),
            "due": r["due"] or "",
            "confirmed": r["confirmed"],
            "day": d,
            "time": hm,
            "entry_id": primary_entry_id(r),
            "src": src,
            "state": r["state"],
        }

    live_rows = [fmt_row(r) for r in rows(db, state=LIVE)]
    arch_rows = [fmt_row(r) for r in rows(db, state=ARCHIVE)]
    return {
        "card": live_rows,
        "archive": arch_rows,
        "card_drive": drive_consent(db),
    }


def render_markdown(db, vy: bool = True) -> str:
    """Full personal card Markdown for Google Drive (ONLY after explicit user consent, stored OUTSIDE Vetka folder)."""
    live = rows(db, state=LIVE)
    out = [_B["CARD_FILE_HEAD"], "", _B["CARD_FILE_NOTE"], ""]
    if not live:
        return "\n".join(out + [_B["CARD_FILE_EMPTY"], ""])
    for kind in KINDS:
        items = [r for r in live if r["kind"] == kind]
        if not items:
            continue
        out.append(f"## {KIND_LABELS.get(kind, kind)}")
        out.append("")
        for r in sorted(items, key=lambda x: (x["confirmed"], x["id"])):
            d, hm = row_day_time(db, r)
            who = f"{r['person']} — " if r["person"] and not r["text"].lower().startswith(r["person"].lower()) else ""
            txt = " ".join(r["text"].split())
            if r["kind"] == "decision" and r["reason"]:
                txt = f"{txt} ({_B['CARD_REASON'].format(reason=r['reason'])})"
            elif r["kind"] == "plan" and r["due"]:
                txt = f"{txt} ({r['due']})"
            elif r["kind"] == "helps" and r["reason"]:
                txt = f"{txt} ({r['reason']})"
            src_txt = source_label(r["source"], int(r["times"]), vy=vy)
            link = f"[{d} {hm}]({diary.day_path(d)})" if d and hm else (f"[{d}]({diary.day_path(d)})" if d else r["confirmed"])
            out.append(f"- {who}{txt} ({src_txt}, {link})")
        out.append("")
    return "\n".join(out)


def render_legacy_portrait(db) -> str:
    """Legacy portrait Markdown (`portrait.PATH`) rendered strictly from legacy-compatible card rows.
    Never includes facts, style, avoid, plan, word, or guesses."""
    all_live = db.q("SELECT * FROM card WHERE state IN (?,?) ORDER BY confirmed, id", LIVE, ARCHIVE)
    grouped: dict[str, list[str]] = {c: [] for c in LEGACY_PORTRAIT_CATS}
    for r in sorted(all_live, key=lambda row: (*row_day_time(db, row), row["id"])):
        meta = parse_meta(r["meta"])
        if not _is_legacy_portrait_row(r["kind"], r["source"], meta):
            continue
        cat = meta.get("old_cat")
        if cat not in grouped:
            continue
        d, hm = row_day_time(db, r)
        if not d:
            continue
        label_day = f"{d} {hm}".strip()
        original = " ".join(str(meta.get("old_text", r["text"])).split())
        grouped[cat].append(f"- {original} — [{label_day}]({diary.day_path(d)})")

    out = [texts.PORTRAIT_FILE_HEAD, "", texts.PORTRAIT_FILE_NOTE, ""]
    if not any(grouped.values()):
        return "\n".join(out + [texts.PORTRAIT_FILE_EMPTY, ""])
    for cat in LEGACY_PORTRAIT_CATS:
        if grouped[cat]:
            out += [f"## {texts.PORTRAIT_LABELS[cat]}", "", *grouped[cat], ""]
    return "\n".join(out)


# --- migration, rollback & privacy-safe verification -------------------------------------

def has_legacy_tables(db) -> bool:
    return bool((set(OLD_TABLES) | {STASH_TABLE}) & _existing_tables(db))


def has_old_tables(db) -> bool:
    return bool({f"old_{t}" for t in OLD_TABLES} & _existing_tables(db))


def migrate(db, now: float | None = None, today: date | None = None) -> dict[str, Any]:
    """Lossless, idempotent, atomic migration from legacy tables -> `card` + `card_wrong`.
    Verifies per-table count sums and normalized text fingerprints before committing; on any mismatch,
    rolls back cleanly so the box stays on legacy tables.
    Renames legacy tables to `old_*` for 14-day retention. Does NOT touch Drive portrait dirty flag."""
    tables = _existing_tables(db)
    present = [t for t in OLD_TABLES if t in tables]
    has_stash = STASH_TABLE in tables
    if not present and not has_stash:
        return {"status": "noop", "ok": True, "counts": {}}

    now_ts = time.time() if now is None else float(now)
    today_d = today or date.fromtimestamp(now_ts)
    alive_entries = {r["id"] for r in db.q("SELECT id FROM entries")}
    entry_dates = {r["id"]: (r["day"], r["time"]) for r in db.q("SELECT id, day, time FROM entries")}
    entry_texts = {r["id"]: r["text"] for r in db.q("SELECT id, text FROM entries")}

    counts: dict[str, dict[str, int]] = {}
    expected_legacy: dict[int, tuple] = {}
    expected_card_fps: list[str] = []
    expected_wrong_fps: list[str] = []
    seen_card_keys: set[tuple[str, str, str]] = set()
    seen_wrong_keys: set[tuple[str, str]] = set()

    def bucket(name: str) -> dict[str, int]:
        return counts.setdefault(name, {"total": 0, "migrated": 0, "skipped_dup": 0, "skipped_expired": 0, "skipped_orphan": 0, "skipped_closed": 0})

    def insert_card(
        kind: str,
        person: str,
        text: str,
        reason: str,
        source: str,
        times: int,
        src_ids: list[int],
        due: str | None,
        confirmed: str,
        state: str,
        meta: dict[str, Any],
        created: float,
        updated: float,
    ) -> bool:
        t_clean = clip(text, TEXT_CHARS)
        p_clean = clip(person, PERSON_CHARS)
        r_clean = clip(reason, REASON_CHARS)
        key = (kind, norm(p_clean), norm(t_clean))
        if not t_clean or (key in seen_card_keys and meta.get("from") != "portrait"):
            return False
        seen_card_keys.add(key)
        inserted_id = db.ins(
            "INSERT INTO card(kind, person, text, reason, source, times, src, due, confirmed, state, meta, created, updated) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            kind, p_clean, t_clean, r_clean, source, times, json.dumps(src_ids), due, confirmed, state,
            json.dumps(meta, ensure_ascii=False), created, updated,
        )
        if meta.get("from") == "portrait":
            expected_legacy[inserted_id] = (meta["old_id"], meta["old_cat"], meta["old_text"], meta["old_person"], meta["day"], meta["time"], src_ids)
        expected_card_fps.append(fingerprint(t_clean))
        return True

    def insert_wrong(kind: str, text: str, src_ids: list[int], created: float, old_cat: str, old_id: int) -> bool:
        t_clean = clip(text, TEXT_CHARS)
        key = (kind, norm(t_clean))
        if not t_clean:
            return False
        seen_wrong_keys.add(key)
        meta = {"old_cat": old_cat, "old_id": old_id, "old_text": text, "from": "portrait_rejected"}
        db.ins("INSERT INTO card_wrong(kind, text, src, created, meta) VALUES(?,?,?,?,?)", kind, t_clean, json.dumps(src_ids), created, json.dumps(meta, ensure_ascii=False))
        expected_wrong_fps.append(fingerprint(t_clean))
        return True

    with db.tx():
        # Pre-seed already-present card rows if any
        existing_card_fps = Counter(fingerprint(r["text"]) for r in db.q("SELECT text FROM card"))
        existing_wrong_fps = Counter(fingerprint(r["text"]) for r in db.q("SELECT text FROM card_wrong"))
        for r in db.q("SELECT kind, person, text FROM card"):
            seen_card_keys.add((r["kind"], norm(r["person"]), norm(r["text"])))
        for r in db.q("SELECT kind, text FROM card_wrong"):
            seen_wrong_keys.add((r["kind"], norm(r["text"])))

        # 1. portrait -> card
        # Keep newest 2 live per person, older extras -> archive (lossless!)
        person_live_count: dict[str, int] = {}
        for r in db.q("SELECT person FROM card WHERE kind='person' AND state=?", LIVE):
            if (r["person"] or "").strip():
                np = norm(r["person"])
                person_live_count[np] = person_live_count.get(np, 0) + 1
        if "portrait" in present:
            b = bucket("portrait")
            for r in db.q("SELECT * FROM portrait ORDER BY updated DESC, id DESC"):
                b["total"] += 1
                eid = r["entry_id"]
                if eid != 0 and eid not in alive_entries:
                    b["skipped_orphan"] += 1
                    continue
                cat = str(r["category"] or "")
                kind = LEGACY_CAT_TO_KIND.get(cat, "unknown")
                person = str(r["person"] or "")
                text = str(r["text"] or "")
                meta: dict[str, Any] = {"old_cat": cat, "day": str(r["day"] or ""), "time": str(r["time"] or ""), "from": "portrait", "old_text": text, "old_person": person, "old_id": r["id"]}
                if eid == 0:
                    meta["imported_portrait"] = True
                else:
                    meta["text_eid"] = eid
                if cat == "sore":
                    meta["sore"] = True
                    if person:
                        meta["sore_person"] = person
                    person = ""
                elif kind == "drain" and person:
                    meta["sore_person"] = person
                    person = ""

                # Neither a category nor quotation marks prove that the author said it.
                direct = cat == "style" or (cat in GOAL_CATEGORIES and text.lstrip().startswith("«"))
                src_kind = SAID if direct and verified_quote(text, entry_texts.get(eid, "")) else GUESS

                row_state = LIVE
                if kind == "person" and person:
                    np = norm(person)
                    person_live_count[np] = person_live_count.get(np, 0) + 1
                    if person_live_count[np] > PERSON_MAX_ROWS:
                        row_state = ARCHIVE

                conf = (parse_day(r["day"]) or date.fromtimestamp(r["updated"] or now_ts)).isoformat()
                src_ids = [eid] if eid > 0 else []
                if insert_card(kind, person, text, "", src_kind, 1, src_ids, None, conf, row_state, meta, float(r["created"]), float(r["updated"])):
                    b["migrated"] += 1
                else:
                    b["skipped_dup"] += 1

        # 2. portrait_rejected -> card_wrong
        if "portrait_rejected" in present:
            b = bucket("portrait_rejected")
            for r in db.q("SELECT * FROM portrait_rejected ORDER BY id"):
                b["total"] += 1
                eid = r["entry_id"]
                if eid != 0 and eid not in alive_entries:
                    b["skipped_orphan"] += 1
                    continue
                kind = LEGACY_CAT_TO_KIND.get(str(r["category"] or ""), "unknown")
                src_ids = [eid] if eid > 0 else []
                if insert_wrong(kind, str(r["text"] or ""), src_ids, float(r["created"]), str(r["category"] or ""), int(r["id"])):
                    b["migrated"] += 1
                else:
                    b["skipped_dup"] += 1

        # 3. threads -> card (plan)
        if "threads" in present:
            b = bucket("threads")
            cols = {c["name"] for c in db.q("PRAGMA table_info(threads)")}
            plan_due_cut = (today_d - timedelta(days=PLAN_AFTER_DUE_DAYS)).isoformat()
            for r in db.q("SELECT * FROM threads ORDER BY id"):
                b["total"] += 1
                if r["closed"] is not None:
                    b["skipped_closed"] += 1
                    continue
                eid = r["entry_id"]
                if eid not in alive_entries:
                    b["skipped_orphan"] += 1
                    continue
                due = r["due"] if r["due"] else None
                if due and due < plan_due_cut:
                    b["skipped_expired"] += 1
                    continue
                if not due and float(r["created"]) < now_ts - PLAN_NO_DUE_DAYS * 86400:
                    b["skipped_expired"] += 1
                    continue
                d_str, hm_str = entry_dates.get(eid, (today_d.isoformat(), ""))
                meta = {
                    "from": "threads",
                    "text_eid": eid,
                    "day": d_str,
                    "time": hm_str,
                    "important": bool(r["important"]) if "important" in cols else False,
                    "asked": r["asked"] if "asked" in cols else None,
                }
                if insert_card("plan", "", str(r["text"] or ""), "", GUESS, 1, [eid], due, d_str, LIVE, meta, float(r["created"]), float(r["created"])):
                    b["migrated"] += 1
                else:
                    b["skipped_dup"] += 1

        # 4. practices -> card (plan / helps)
        if "practices" in present:
            b = bucket("practices")
            cols = {c["name"] for c in db.q("PRAGMA table_info(practices)")}
            for r in db.q("SELECT * FROM practices ORDER BY id"):
                b["total"] += 1
                st = str(r["status"] or "agreed")
                if st == "dropped":
                    b["skipped_closed"] += 1
                    continue
                eid = r["entry_id"]
                if eid not in alive_entries:
                    b["skipped_orphan"] += 1
                    continue
                d_str, hm_str = entry_dates.get(eid, (today_d.isoformat(), ""))
                if st == "done":
                    meta = {"from": "practices", "text_eid": eid, "day": d_str, "time": hm_str, "practice": r["practice"]}
                    ok = insert_card("helps", "", str(r["text"] or ""), str(r["practice"] or ""), CONFIRMED, 1, [eid], None, d_str, LIVE, meta, float(r["created"]), float(r["created"]))
                else:
                    meta = {
                        "from": "practices",
                        "text_eid": eid,
                        "day": d_str,
                        "time": hm_str,
                        "practice": r["practice"],
                        "checked": r["checked"] if "checked" in cols else None,
                    }
                    ok = insert_card("plan", "", str(r["text"] or ""), str(r["practice"] or ""), GUESS, 1, [eid], r["check_day"], d_str, LIVE, meta, float(r["created"]), float(r["created"]))
                if ok:
                    b["migrated"] += 1
                else:
                    b["skipped_dup"] += 1

        # 5. story_seeds -> card (unknown)
        if "story_seeds" in present:
            b = bucket("story_seeds")
            cols = {c["name"] for c in db.q("PRAGMA table_info(story_seeds)")}
            for r in db.q("SELECT * FROM story_seeds ORDER BY id"):
                b["total"] += 1
                if "asked" in cols and r["asked"] is not None:
                    b["skipped_closed"] += 1
                    continue
                eid = r["entry_id"]
                if eid not in alive_entries:
                    b["skipped_orphan"] += 1
                    continue
                if float(r["created"]) < now_ts - UNKNOWN_TTL_DAYS * 86400:
                    b["skipped_expired"] += 1
                    continue
                d_str, hm_str = entry_dates.get(eid, (today_d.isoformat(), ""))
                meta = {"from": "story_seeds", "text_eid": eid, "day": d_str, "time": hm_str}
                if insert_card("unknown", "", str(r["text"] or ""), "", GUESS, 1, [eid], None, d_str, LIVE, meta, float(r["created"]), float(r["created"])):
                    b["migrated"] += 1
                else:
                    b["skipped_dup"] += 1

        # 6. arcs -> card (unknown)
        if "arcs" in present:
            b = bucket("arcs")
            for r in db.q("SELECT * FROM arcs ORDER BY id"):
                b["total"] += 1
                if r["asked"] is not None or not str(r["text"] or "").strip():
                    b["skipped_closed"] += 1
                    continue
                eid = r["entry_id"]
                if eid not in alive_entries:
                    b["skipped_orphan"] += 1
                    continue
                if float(r["created"]) < now_ts - 35 * 86400:
                    b["skipped_expired"] += 1
                    continue
                # Skip if already migrated as a plan with the same text
                if ("plan", "", norm(r["text"])) in seen_card_keys:
                    b["skipped_dup"] += 1
                    continue
                d_str, hm_str = entry_dates.get(eid, (today_d.isoformat(), ""))
                meta = {"from": "arcs", "text_eid": eid, "day": d_str, "time": hm_str, "important": bool(r["important"])}
                if insert_card("unknown", "", str(r["text"] or ""), "", GUESS, 1, [eid], None, d_str, LIVE, meta, float(r["created"]), float(r["created"])):
                    b["migrated"] += 1
                else:
                    b["skipped_dup"] += 1

        # 7. helps -> card (helps / avoid / pending)
        if "helps" in present:
            b = bucket("helps")
            for r in db.q("SELECT * FROM helps ORDER BY id"):
                b["total"] += 1
                eid = r["entry_id"]
                src_ids = sorted({eid, *parse_src(r["src"])}) if eid > 0 else parse_src(r["src"])
                if not src_ids or not set(src_ids) <= alive_entries:
                    b["skipped_orphan"] += 1
                    continue
                st = str(r["status"] or "offered")
                if st == "offered" and float(r["created"]) < now_ts - PENDING_TTL_DAYS * 86400:
                    b["skipped_expired"] += 1
                    continue
                d_str, hm_str = entry_dates.get(eid, (today_d.isoformat(), ""))
                meta = {"from": "helps", "composite_src": True, "text_eid": eid, "day": d_str, "time": hm_str, "checked": r["checked"]}
                if st == "helped":
                    kind, row_state, due, src_kind = "helps", LIVE, None, CONFIRMED
                elif st == "not_helped":
                    kind, row_state, due, src_kind = "avoid", LIVE, None, CONFIRMED
                else:
                    kind, row_state, due, src_kind = "helps", PENDING, r["check_day"], GUESS
                if insert_card(kind, "", str(r["text"] or ""), str(r["situation"] or ""), src_kind, 1, src_ids, due, d_str, row_state, meta, float(r["created"]), float(r["updated"])):
                    b["migrated"] += 1
                else:
                    b["skipped_dup"] += 1

        # 8. card_stash -> card (card-only rows preserved during reverse migration, never promoted to old_cat)
        if has_stash:
            b = bucket(STASH_TABLE)
            for r in db.q(f'SELECT * FROM "{STASH_TABLE}" ORDER BY updated DESC, id DESC'):
                b["total"] += 1
                src_ids = parse_src(r["src"])
                if any(i not in alive_entries for i in src_ids):
                    b["skipped_orphan"] += 1
                    continue
                kind = str(r["kind"] or "")
                if kind not in KINDS:
                    b["skipped_closed"] += 1
                    continue
                src_kind = str(r["source"] or GUESS)
                if src_kind not in SOURCES:
                    src_kind = GUESS
                row_state = str(r["state"] or LIVE)
                if row_state not in STATES:
                    row_state = LIVE
                person = str(r["person"] or "")
                if kind == "person" and person and row_state == LIVE:
                    np = norm(person)
                    person_live_count[np] = person_live_count.get(np, 0) + 1
                    if person_live_count[np] > PERSON_MAX_ROWS:
                        row_state = ARCHIVE
                meta = parse_meta(r["meta"])
                meta.pop("old_cat", None)
                if insert_card(
                    kind, person, str(r["text"] or ""), str(r["reason"] or ""), src_kind,
                    max(1, int(r["times"])), src_ids, r["due"], str(r["confirmed"] or today_d.isoformat()),
                    row_state, meta, float(r["created"]), float(r["updated"]),
                ):
                    b["migrated"] += 1
                else:
                    b["skipped_dup"] += 1

        # --- Verification BEFORE commit -----------------------------------------
        for cid, expected in expected_legacy.items():
            migrated = db.one("SELECT meta, src FROM card WHERE id=?", cid)
            if migrated is None:
                raise MigrationError("legacy portrait verification failed")
            m = parse_meta(migrated["meta"])
            actual = (m.get("old_id"), m.get("old_cat"), m.get("old_text"), m.get("old_person"), m.get("day"), m.get("time"), parse_src(migrated["src"]))
            if actual != expected:
                raise MigrationError("legacy portrait verification failed")

        for tname, c in counts.items():
            parts = c["migrated"] + c["skipped_dup"] + c["skipped_expired"] + c["skipped_orphan"] + c["skipped_closed"]
            if parts != c["total"]:
                raise MigrationError(f"count mismatch in {tname}: {parts} != {c['total']}")

        after_card_fps = Counter(fingerprint(r["text"]) for r in db.q("SELECT text FROM card"))
        after_wrong_fps = Counter(fingerprint(r["text"]) for r in db.q("SELECT text FROM card_wrong"))
        if after_card_fps != existing_card_fps + Counter(expected_card_fps):
            raise MigrationError("card text fingerprint mismatch")
        if after_wrong_fps != existing_wrong_fps + Counter(expected_wrong_fps):
            raise MigrationError("card_wrong text fingerprint mismatch")

        # --- Rename legacy tables to old_* for 14-day rollback ------------------
        for trig in STASH_TRIGGERS:
            db.x(f'DROP TRIGGER IF EXISTS "{trig}"')
        if has_stash:
            db.x(f'DROP TABLE IF EXISTS "{STASH_TABLE}"')
        for t in present:
            ot = f"old_{t}"
            if ot in tables:
                db.x(f'DROP TABLE IF EXISTS "{ot}"')
            db.x(f'ALTER TABLE "{t}" RENAME TO "{ot}"')

        # Move state.memory_summary -> state.old_memory_summary for rollback
        old_sum = db.get("memory_summary")
        if old_sum is not None:
            db.set(OLD_SUMMARY_KEY, old_sum)
            db.x("DELETE FROM state WHERE key='memory_summary'")

        info = {
            "ok": True,
            "at": now_ts,
            "purge_at": now_ts + ROLLBACK_DAYS * 86400,
            "old_purged": False,
            "counts": counts,
        }
        db.set(MIGRATION_KEY, info)
    return {"status": "migrated", **info}


_ALL_LEGACY_PORTRAIT_CATS = frozenset(LEGACY_PORTRAIT_CATS) | {"style"}
_KIND_TO_LEGACY_CAT = {
    "person": "people",
    "joy": "helps",
    "drain": "difficult",
    "decision": "values",
    "goal": "values",
    "word": "themes",
    "style": "style",
    "helps": "helps",
    "avoid": "helps",
    "plan": "unclosed",
    "unknown": "unclosed",
}

_LEGACY_DDL = (
    """CREATE TABLE IF NOT EXISTS portrait (
        id INTEGER PRIMARY KEY,
        entry_id INTEGER NOT NULL,
        day TEXT NOT NULL,
        time TEXT NOT NULL,
        category TEXT NOT NULL,
        person TEXT NOT NULL DEFAULT '',
        text TEXT NOT NULL,
        created REAL NOT NULL,
        updated REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS portrait_rejected (
        id INTEGER PRIMARY KEY,
        entry_id INTEGER NOT NULL,
        category TEXT NOT NULL,
        text TEXT NOT NULL,
        created REAL NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS threads (
        id INTEGER PRIMARY KEY,
        entry_id INTEGER NOT NULL,
        text TEXT NOT NULL,
        due TEXT,
        created REAL NOT NULL,
        closed REAL,
        important INTEGER NOT NULL DEFAULT 0,
        asked REAL
    )""",
    """CREATE TABLE IF NOT EXISTS practices (
        id INTEGER PRIMARY KEY,
        entry_id INTEGER NOT NULL,
        practice TEXT NOT NULL,
        text TEXT NOT NULL,
        check_day TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'agreed',
        created REAL NOT NULL,
        checked REAL
    )""",
    """CREATE TABLE IF NOT EXISTS story_seeds (
        id INTEGER PRIMARY KEY,
        entry_id INTEGER NOT NULL,
        text TEXT NOT NULL,
        created REAL NOT NULL,
        asked REAL
    )""",
    """CREATE TABLE IF NOT EXISTS arcs (
        id INTEGER PRIMARY KEY,
        entry_id INTEGER NOT NULL,
        source TEXT NOT NULL,
        text TEXT NOT NULL,
        important INTEGER NOT NULL DEFAULT 0,
        created REAL NOT NULL,
        asked REAL
    )""",
    """CREATE TABLE IF NOT EXISTS helps (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        entry_id INTEGER NOT NULL,
        src TEXT NOT NULL DEFAULT '[]',
        text TEXT NOT NULL,
        situation TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'offered',
        check_day TEXT NOT NULL,
        checked REAL,
        created REAL NOT NULL,
        updated REAL NOT NULL
    )""",
    f"""CREATE TABLE IF NOT EXISTS {STASH_TABLE} (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL,
        person TEXT NOT NULL DEFAULT '',
        text TEXT NOT NULL,
        reason TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT 'said',
        times INTEGER NOT NULL DEFAULT 1,
        src TEXT NOT NULL DEFAULT '[]',
        due TEXT,
        confirmed TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'live',
        meta TEXT NOT NULL DEFAULT '{{}}',
        created REAL NOT NULL,
        updated REAL NOT NULL
    )""",
)


def _restored_text(row, meta: dict[str, Any]) -> str:
    old_text = meta.get("old_text")
    if isinstance(old_text, str) and old_text and row["text"] == clip(old_text, TEXT_CHARS):
        return old_text
    return str(row["text"] or "")


def _restored_person(row, meta: dict[str, Any]) -> str:
    if row["person"]:
        return str(row["person"])
    if meta.get("sore_person"):
        return str(meta["sore_person"])
    if isinstance(meta.get("old_person"), str) and meta.get("old_person"):
        return str(meta["old_person"])
    return ""


def rollback(db) -> dict[str, Any]:
    """Verified atomic reverse migration from `card`/`card_wrong` back to the 7 legacy tables.

    Reconstructs legacy tables strictly from the current `card` and `card_wrong` state so that:
    - all post-migration additions and edits are preserved;
    - rows/entries deleted after migration are NEVER resurrected from `old_*`;
    - counts, text fingerprints, and entry_id referential integrity are verified before commit;
    - on any mismatch, the transaction rolls back cleanly leaving `card` intact.
    """
    tables = _existing_tables(db)
    has_card = "card" in tables and "card_wrong" in tables
    legacy = [t for t in OLD_TABLES if t in tables]
    if not has_card and legacy:
        return {"status": "noop", "ok": True, "counts": {}}
    if not has_card:
        raise MigrationError("rollback unavailable: card tables missing")
    if legacy:
        raise MigrationError("rollback unavailable: both card and legacy tables exist")

    alive_entries = {r["id"] for r in db.q("SELECT id FROM entries")} if "entries" in tables else set()
    counts: dict[str, int] = {
        "portrait": 0,
        "portrait_rejected": 0,
        "threads": 0,
        "practices": 0,
        "story_seeds": 0,
        "arcs": 0,
        "helps": 0,
        "card_stash": 0,
        "skipped_orphan": 0,
        "wrong_skipped_orphan": 0,
    }
    expected_fps: list[str] = []
    expected_wrong_fps: list[str] = []

    with db.tx():
        card_rows = db.q("SELECT * FROM card ORDER BY id")
        wrong_list = db.q("SELECT * FROM card_wrong ORDER BY id")
        for stmt in _LEGACY_DDL:
            db.x(stmt)
        if "entries" in tables:
            db.x(
                f"CREATE TRIGGER IF NOT EXISTS {STASH_TRIGGERS[0]} "
                f"AFTER DELETE ON entries BEGIN "
                f"DELETE FROM {STASH_TABLE} WHERE EXISTS ("
                f"SELECT 1 FROM json_each({STASH_TABLE}.src) WHERE value = OLD.id) "
                f"OR ({STASH_TABLE}.src = '[]' AND json_extract({STASH_TABLE}.meta, '$.day') = OLD.day); END"
            )
        if "state" in tables:
            db.x("INSERT OR IGNORE INTO state(key, value) VALUES('move_weights', '{}')")
            db.x(
                f"CREATE TRIGGER IF NOT EXISTS {STASH_TRIGGERS[1]} "
                f"AFTER DELETE ON state WHEN OLD.key = 'move_weights' BEGIN "
                f"DELETE FROM {STASH_TABLE}; END"
            )

        for r in card_rows:
            meta = parse_meta(r["meta"])
            src_ids = parse_src(r["src"])
            if any(i not in alive_entries for i in src_ids):
                counts["skipped_orphan"] += 1
                continue
            eid = src_ids[-1] if src_ids else 0
            d, hm = row_day_time(db, r)
            kind = r["kind"]
            state = r["state"]
            old_cat = meta.get("old_cat")
            created = float(r["created"])
            updated = float(r["updated"])

            if kind == "helps" and state == PENDING:
                txt = str(r["text"] or "")
                db.ins(
                    "INSERT INTO helps(entry_id, src, text, situation, status, check_day, checked, created, updated) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    eid, json.dumps(src_ids), txt, str(r["reason"] or ""), "offered", r["due"] or d,
                    meta.get("checked"), created, updated,
                )
                counts["helps"] += 1
                expected_fps.append(fingerprint(txt))
            elif kind == "avoid":
                txt = str(r["text"] or "")
                checked = meta.get("checked") if meta.get("checked") is not None else updated
                db.ins(
                    "INSERT INTO helps(entry_id, src, text, situation, status, check_day, checked, created, updated) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    eid, json.dumps(src_ids), txt, str(r["reason"] or ""), "not_helped", d,
                    checked, created, updated,
                )
                counts["helps"] += 1
                expected_fps.append(fingerprint(txt))
            elif kind == "helps":
                if old_cat in _ALL_LEGACY_PORTRAIT_CATS:
                    txt = _restored_text(r, meta)
                    db.ins(
                        "INSERT INTO portrait(entry_id, day, time, category, person, text, created, updated) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        eid, d, hm, old_cat, _restored_person(r, meta), txt, created, updated,
                    )
                    counts["portrait"] += 1
                    expected_fps.append(fingerprint(txt))
                elif meta.get("from") == "practices" and meta.get("practice"):
                    txt = str(r["text"] or "")
                    checked = meta.get("checked") if meta.get("checked") is not None else updated
                    db.ins(
                        "INSERT INTO practices(entry_id, practice, text, check_day, status, created, checked) "
                        "VALUES(?,?,?,?,?,?,?)",
                        eid, str(meta["practice"]), txt, d, "done", created, checked,
                    )
                    counts["practices"] += 1
                    expected_fps.append(fingerprint(txt))
                else:
                    txt = str(r["text"] or "")
                    checked = meta.get("checked") if meta.get("checked") is not None else updated
                    db.ins(
                        "INSERT INTO helps(entry_id, src, text, situation, status, check_day, checked, created, updated) "
                        "VALUES(?,?,?,?,?,?,?,?,?)",
                        eid, json.dumps(src_ids), txt, str(r["reason"] or ""), "helped", d,
                        checked, created, updated,
                    )
                    counts["helps"] += 1
                    expected_fps.append(fingerprint(txt))
            elif kind == "plan":
                if meta.get("from") == "practices" or meta.get("practice"):
                    txt = str(r["text"] or "")
                    practice = str(meta.get("practice") or r["reason"] or "практика")
                    db.ins(
                        "INSERT INTO practices(entry_id, practice, text, check_day, status, created, checked) "
                        "VALUES(?,?,?,?,?,?,?)",
                        eid, practice, txt, r["due"] or d, "agreed", created, meta.get("checked"),
                    )
                    counts["practices"] += 1
                    expected_fps.append(fingerprint(txt))
                else:
                    txt = str(r["text"] or "")
                    db.ins(
                        "INSERT INTO threads(entry_id, text, due, created, closed, important, asked) "
                        "VALUES(?,?,?,?,?,?,?)",
                        eid, txt, r["due"], created, None, 1 if meta.get("important") else 0, meta.get("asked"),
                    )
                    counts["threads"] += 1
                    expected_fps.append(fingerprint(txt))
            elif kind == "unknown":
                if old_cat in _ALL_LEGACY_PORTRAIT_CATS:
                    txt = _restored_text(r, meta)
                    db.ins(
                        "INSERT INTO portrait(entry_id, day, time, category, person, text, created, updated) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        eid, d, hm, old_cat, _restored_person(r, meta), txt, created, updated,
                    )
                    counts["portrait"] += 1
                    expected_fps.append(fingerprint(txt))
                elif meta.get("from") == "arcs":
                    txt = str(r["text"] or "")
                    db.ins(
                        "INSERT INTO arcs(entry_id, source, text, important, created, asked) "
                        "VALUES(?,?,?,?,?,?)",
                        eid, "thread", txt, 1 if meta.get("important") else 0, created, meta.get("asked"),
                    )
                    counts["arcs"] += 1
                    expected_fps.append(fingerprint(txt))
                else:
                    txt = str(r["text"] or "")
                    db.ins(
                        "INSERT INTO story_seeds(entry_id, text, created, asked) VALUES(?,?,?,?)",
                        eid, txt, created, meta.get("asked"),
                    )
                    counts["story_seeds"] += 1
                    expected_fps.append(fingerprint(txt))
            elif old_cat in _ALL_LEGACY_PORTRAIT_CATS or kind == "style":
                cat = old_cat if old_cat in _ALL_LEGACY_PORTRAIT_CATS else "style"
                txt = _restored_text(r, meta)
                db.ins(
                    "INSERT INTO portrait(entry_id, day, time, category, person, text, created, updated) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    eid, d, hm, cat, _restored_person(r, meta), txt, created, updated,
                )
                counts["portrait"] += 1
                expected_fps.append(fingerprint(txt))
            else:
                # Card-only rows (no legacy portrait category) NEVER enter `portrait` / Drive heirs file;
                # keep them inert in `card_stash` (scrubbed automatically by SQLite triggers on entry delete / forget_all)
                # and restore them on re-migration without adding `old_cat`.
                txt = str(r["text"] or "")
                db.ins(
                    f"INSERT INTO {STASH_TABLE}(kind, person, text, reason, source, times, src, due, confirmed, state, meta, created, updated) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    kind, str(r["person"] or ""), txt, str(r["reason"] or ""), str(r["source"] or GUESS),
                    max(1, int(r["times"])), json.dumps(src_ids), r["due"], str(r["confirmed"] or d),
                    str(r["state"] or LIVE), r["meta"], created, updated,
                )
                counts["card_stash"] += 1
                expected_fps.append(fingerprint(txt))

        for r in wrong_list:
            meta = parse_meta(r["meta"])
            src_ids = parse_src(r["src"])
            if any(i not in alive_entries for i in src_ids):
                counts["wrong_skipped_orphan"] += 1
                continue
            eid = src_ids[-1] if src_ids else 0
            old_cat = meta.get("old_cat")
            cat = old_cat if old_cat in _ALL_LEGACY_PORTRAIT_CATS else _KIND_TO_LEGACY_CAT.get(r["kind"], "unclosed")
            txt = _restored_text(r, meta)
            db.ins(
                "INSERT INTO portrait_rejected(entry_id, category, text, created) VALUES(?,?,?,?)",
                eid, cat, txt, float(r["created"]),
            )
            counts["portrait_rejected"] += 1
            expected_wrong_fps.append(fingerprint(txt))

        # --- Verification BEFORE commit -----------------------------------------
        restored_total = sum(counts[t] for t in ("portrait", "threads", "practices", "story_seeds", "arcs", "helps", "card_stash"))
        if restored_total + counts["skipped_orphan"] != len(card_rows):
            raise MigrationError("reverse migration count mismatch")
        if counts["portrait_rejected"] + counts["wrong_skipped_orphan"] != len(wrong_list):
            raise MigrationError("reverse migration rejection count mismatch")

        actual_fps: list[str] = []
        for t in ("portrait", "threads", "practices", "story_seeds", "arcs", "helps"):
            for r in db.q(f'SELECT entry_id, text FROM "{t}"'):
                if r["entry_id"] > 0 and r["entry_id"] not in alive_entries:
                    raise MigrationError(f"reverse migration dangling entry_id in {t}")
                actual_fps.append(fingerprint(r["text"]))
        for r in db.q("SELECT src FROM helps"):
            if any(i not in alive_entries for i in parse_src(r["src"])):
                raise MigrationError("reverse migration dangling src in helps")
        for r in db.q(f'SELECT src, text FROM "{STASH_TABLE}"'):
            if any(i not in alive_entries for i in parse_src(r["src"])):
                raise MigrationError("reverse migration dangling src in card_stash")
            actual_fps.append(fingerprint(r["text"]))
        actual_wrong_fps = []
        for r in db.q("SELECT entry_id, text FROM portrait_rejected"):
            if r["entry_id"] > 0 and r["entry_id"] not in alive_entries:
                raise MigrationError("reverse migration dangling entry_id in portrait_rejected")
            actual_wrong_fps.append(fingerprint(r["text"]))

        if Counter(actual_fps) != Counter(expected_fps):
            raise MigrationError("reverse migration text fingerprint mismatch")
        if Counter(actual_wrong_fps) != Counter(expected_wrong_fps):
            raise MigrationError("reverse migration rejection fingerprint mismatch")

        # Drop old_* and card tables only after all invariants passed
        had_old_portrait = "old_portrait" in tables and bool(db.one("SELECT 1 FROM old_portrait LIMIT 1"))
        drop_old_tables(db)
        db.x("DROP TABLE card")
        db.x("DROP TABLE card_wrong")

        old_sum = db.get(OLD_SUMMARY_KEY)
        if isinstance(old_sum, dict):
            eids = [i for i in (old_sum.get("entry_ids") or []) if isinstance(i, int) and not isinstance(i, bool)]
            if eids and set(eids) <= alive_entries:
                db.set("memory_summary", old_sum)
        db.x("DELETE FROM state WHERE key IN (?,?,?)", OLD_SUMMARY_KEY, MIGRATION_KEY, UNDO_KEY)
        if counts["portrait"] > 0 or had_old_portrait or db.get(PORTRAIT_FILE_KEY) is not None:
            db.set(PORTRAIT_FILE_KEY, {"dirty": True})

    return {"status": "rolled_back", "ok": True, "counts": counts}


def verify_box(db) -> dict[str, Any]:
    """Read-only structural and fingerprint verification of one box. Returns ONLY booleans and counts (NO user text)."""
    tables = _existing_tables(db)
    legacy = sorted(t for t in (*OLD_TABLES, STASH_TABLE) if t in tables)
    old_present = sorted(f"old_{t}" for t in OLD_TABLES if f"old_{t}" in tables)
    has_card = "card" in tables and "card_wrong" in tables
    if not has_card:
        return {"ok": False, "has_card": False, "legacy_tables": len(legacy), "old_tables": len(old_present)}

    alive = {r["id"] for r in db.q("SELECT id FROM entries")} if "entries" in tables else set()
    live_n = arch_n = pend_n = dangling = bad_kind = bad_source = bad_state = over_len = drain_person = 0
    person_counts: dict[str, int] = {}

    for r in db.q("SELECT kind, person, text, source, src, state FROM card"):
        st = r["state"]
        if st == LIVE:
            live_n += 1
        elif st == ARCHIVE:
            arch_n += 1
        elif st == PENDING:
            pend_n += 1
        else:
            bad_state += 1
        if r["kind"] not in KINDS:
            bad_kind += 1
        if r["source"] not in SOURCES:
            bad_source += 1
        if len(r["text"] or "") > TEXT_CHARS:
            over_len += 1
        if r["kind"] == "drain" and (r["person"] or "").strip():
            drain_person += 1
        if r["kind"] == "person" and st == LIVE and (r["person"] or "").strip():
            np = norm(r["person"])
            person_counts[np] = person_counts.get(np, 0) + 1
        src_ids = parse_src(r["src"])
        if any(i not in alive for i in src_ids):
            dangling += 1

    person_over = sum(1 for c in person_counts.values() if c > PERSON_MAX_ROWS)
    wrong_n = int(db.one("SELECT count(*) AS n FROM card_wrong")["n"])

    mig = db.get(MIGRATION_KEY) if "state" in tables else None
    mig_counts_ok = True
    if isinstance(mig, dict) and isinstance(mig.get("counts"), dict):
        for c in mig["counts"].values():
            if not isinstance(c, dict):
                mig_counts_ok = False
                break
            s = sum(int(c.get(k, 0)) for k in ("migrated", "skipped_dup", "skipped_expired", "skipped_orphan", "skipped_closed"))
            if s != int(c.get("total", -1)):
                mig_counts_ok = False

    ok = (
        not legacy
        and dangling == 0
        and bad_kind == 0
        and bad_source == 0
        and bad_state == 0
        and over_len == 0
        and person_over == 0
        and drain_person == 0
        and mig_counts_ok
    )
    return {
        "ok": ok,
        "has_card": True,
        "legacy_tables": len(legacy),
        "old_tables": len(old_present),
        "card_live": live_n,
        "card_archive": arch_n,
        "card_pending": pend_n,
        "card_wrong": wrong_n,
        "dangling_src": dangling,
        "bad_kind": bad_kind,
        "bad_source": bad_source,
        "bad_state": bad_state,
        "over_len": over_len,
        "person_over_limit": person_over,
        "drain_with_person": drain_person,
        "migration_counts_ok": mig_counts_ok,
    }


def _iter_box_dbs(data_dir: Path) -> list[Path]:
    paths: list[Path] = []
    root_db = data_dir / "log.db"
    if root_db.is_file():
        paths.append(root_db)
    users_dir = data_dir / "users"
    if users_dir.is_dir():
        for p in sorted(users_dir.glob("*/log.db")):
            if p.is_file():
                paths.append(p)
    return paths


class _ReadOnlyDb:
    """Minimal read-only SQLite wrapper for self-check without opening WAL writes or running migrations."""

    def __init__(self, path: Path):
        self.conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        self.conn.row_factory = sqlite3.Row

    def q(self, sql: str, *args: Any):
        return self.conn.execute(sql, args).fetchall()

    def one(self, sql: str, *args: Any):
        return self.conn.execute(sql, args).fetchone()

    def get(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM state WHERE key=?", key)
        return json.loads(row["value"]) if row else default

    def close(self) -> None:
        self.conn.close()


def verify_boxes(data_dir: Path | str) -> dict[str, Any]:
    """Privacy-safe self-check across all user boxes on a live machine.
    Reads ONLY structural counts and invariants (ZERO entry text, ZERO card text, ZERO uids/paths).
    Suppresses numeric breakdown when fewer than 3 boxes exist (k-anonymity)."""
    paths = _iter_box_dbs(Path(data_dir))
    results = []
    for p in paths:
        rdb = _ReadOnlyDb(p)
        try:
            results.append(verify_box(rdb))
        finally:
            rdb.close()
    all_ok = all(r["ok"] for r in results)
    if len(results) < 3:
        return {"ok": all_ok, "boxes_lt_3": True}
    keys = (
        "legacy_tables", "old_tables", "card_live", "card_archive", "card_pending", "card_wrong",
        "dangling_src", "bad_kind", "bad_source", "bad_state", "over_len", "person_over_limit", "drain_with_person",
    )
    totals = {k: sum(int(r.get(k, 0)) for r in results) for k in keys}
    return {
        "ok": all_ok,
        "boxes": len(results),
        "boxes_ok": sum(1 for r in results if r["ok"]),
        "boxes_failed": sum(1 for r in results if not r["ok"]),
        "totals": totals,
    }


class _RawTx:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self

    def __exit__(self, exc, *_):
        self.conn.execute("ROLLBACK" if exc else "COMMIT")


class _WritableRawDb:
    """Minimal writable SQLite wrapper that never runs `Db._migrate()` (used for reverse migration)."""

    def __init__(self, path: Path):
        self.conn = sqlite3.connect(str(path), isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA secure_delete=ON")

    def q(self, sql: str, *args: Any):
        return self.conn.execute(sql, args).fetchall()

    def one(self, sql: str, *args: Any):
        return self.conn.execute(sql, args).fetchone()

    def x(self, sql: str, *args: Any) -> int:
        return self.conn.execute(sql, args).rowcount

    def ins(self, sql: str, *args: Any) -> int:
        return self.conn.execute(sql, args).lastrowid

    def tx(self):
        return _RawTx(self.conn)

    def get(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM state WHERE key=?", key)
        return json.loads(row["value"]) if row else default

    def set(self, key: str, value: Any) -> None:
        self.x(
            "INSERT INTO state(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            key, json.dumps(value, ensure_ascii=False),
        )

    def close(self) -> None:
        self.conn.close()


def rollback_boxes(data_dir: Path | str) -> dict[str, Any]:
    """Privacy-safe reverse migration across all boxes in `data_dir` (ZERO user text, ZERO uids/paths)."""
    paths = _iter_box_dbs(Path(data_dir))
    results: list[dict[str, Any]] = []
    for p in paths:
        wdb = _WritableRawDb(p)
        try:
            res = rollback(wdb)
            results.append(res)
        except MigrationError:
            results.append({"ok": False, "status": "failed", "counts": {}})
        finally:
            wdb.close()
    all_ok = all(r.get("ok") for r in results)
    if len(results) < 3:
        return {"ok": all_ok, "boxes_lt_3": True}
    keys = ("portrait", "portrait_rejected", "threads", "practices", "story_seeds", "arcs", "helps", "card_stash", "skipped_orphan", "wrong_skipped_orphan")
    totals = {k: sum(int(r.get("counts", {}).get(k, 0)) for r in results) for k in keys}
    return {
        "ok": all_ok,
        "boxes": len(results),
        "boxes_ok": sum(1 for r in results if r.get("ok")),
        "boxes_failed": sum(1 for r in results if not r.get("ok")),
        "totals": totals,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m logbot.card", description="Verify or rollback person card migration.")
    ap.add_argument("cmd", choices=("verify", "rollback"))
    ap.add_argument("data_dir", type=Path)
    args = ap.parse_args(argv)
    if args.cmd == "verify":
        rep = verify_boxes(args.data_dir)
        print(json.dumps(rep, ensure_ascii=False))
        return 0 if rep["ok"] else 1
    rep = rollback_boxes(args.data_dir)
    print(json.dumps(rep, ensure_ascii=False))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
