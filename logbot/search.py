"""Поиск по дневнику: по словам (SQLite FTS5).

Индекс строится из локальной копии файлов дней (`days`): один фрагмент — один блок `## HH:MM`.
LOG-26 этап 5 (решение 12.12, LOG-25 п. 2): поиска по смыслу (эмбеддинги OpenAI, numpy) больше нет — у владельца
тот же набор, что у гостей. Таблица `emb` остаётся в схеме `log.db` и больше не пополняется.
"""

from __future__ import annotations

import hashlib
import re

from . import diary
from .db import Db

RESULT_MAX_CHARS = 1500


def norm(text: str) -> str:
    """FTS5 unicode61 не сводит ё к е — сводим сами и в индексе, и в запросе."""
    return text.lower().replace("ё", "е")


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def fts_query(query: str) -> str | None:
    """Слова запроса → префиксы; слово от 5 букв укорачивается на 2 (грубая замена морфологии)."""
    terms = []
    for word in re.findall(r"\w+", norm(query)):
        if len(word) >= 5:
            word = word[:-2]
        terms.append(f'"{word}"*')
    return " ".join(terms) or None


def index_day(db: Db, day: str, text: str) -> None:
    """Пересобрать фрагменты дня в `chunks` и FTS."""
    old = [r["id"] for r in db.q("SELECT id FROM chunks WHERE day=?", day)]
    for cid in old:
        db.x("DELETE FROM chunks_fts WHERE rowid=?", cid)
    db.x("DELETE FROM chunks WHERE day=?", day)
    for block in diary.parse_day(text):
        if not block.text:
            continue
        cid = db.ins("INSERT INTO chunks(day, time, text, hash) VALUES(?,?,?,?)",
                     day, block.time, block.text, text_hash(block.text))
        db.x("INSERT INTO chunks_fts(rowid, text) VALUES(?, ?)", cid, norm(block.text))


def _hit(row) -> dict:
    text = row["text"]
    if len(text) > RESULT_MAX_CHARS:
        text = text[:RESULT_MAX_CHARS] + "…"
    return {"day": row["day"], "time": row["time"], "text": text}


class Search:
    def __init__(self, db: Db):
        self.db = db

    def words(self, query: str, limit: int = 20) -> list[dict]:
        q = fts_query(query)
        if not q:
            return []
        rows = self.db.q(
            "SELECT c.day, c.time, c.text FROM chunks_fts f JOIN chunks c ON c.id = f.rowid "
            "WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts), c.day DESC LIMIT ?", q, limit)
        return [_hit(r) for r in rows]
