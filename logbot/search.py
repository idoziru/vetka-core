"""Поиск по дневнику: по словам (SQLite FTS5).

Индекс строится из локальной копии файлов дней (`days`): один фрагмент — один блок `## HH:MM`.
`words` — все слова запроса в одном фрагменте (вопрос к дневнику). `related` (LOG-53) — записи по теме реплики:
любое слово запроса без служебных, формы слов грубо через префикс, близкие слова о родных («папа» = «папой» = «отец»).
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


# LOG-53: служебные и слишком общие слова реплики — не тема (сравнение после `norm`, до обрезки окончаний)
STOP_WORDS = frozenset("""
это этот эта эти этим этого тот та те того тому так как что чтобы чем чего кто кого кому где куда тут там здесь
меня мне мной тебя тебе тобой его ему ей ее ней него ним них нас нам вас вам они она оно мой моя мое мои моих твой
твоя свой своя свои свою сам сама сами себя себе весь вся все всех всем был была было были быть буду будет будем
есть очень просто еще уже вот вообще тоже также только даже когда если может можно надо нужно какой какая какие
каких сейчас сегодня вчера завтра потом тогда опять снова хочу хотел хотела хочется думаю знаю знаешь сказать
говорить поговорить поговорим собери соберите предложи предложите подскажи подскажите посоветуй посоветуйте подкинь
подкиньте давай давайте ладно спасибо пожалуйста ничего что-то кто-то какой-то вместе между после перед через
""".split())
# LOG-53: близкие слова о родных — слово, начинающееся с любого префикса группы, ищется всеми префиксами группы
KIN_GROUPS = (("пап", "отец", "отц"), ("мам", "мать", "матер"), ("бабушк", "бабул"), ("дедушк", "дед"))
RELATED_TERMS_MAX = 40


def related_query(query: str) -> str | None:
    """Запрос FTS5 «любое слово»: без служебных слов и слов короче 3 букв; окончания срезаются (от 6 букв — 2,
    4–5 букв — 1); слово о родных — все префиксы своей группы `KIN_GROUPS`. Нет слов — None."""
    terms: list[str] = []
    for word in re.findall(r"\w+", norm(query)):
        if word in STOP_WORDS or len(word) < 3 or word.isdigit():
            continue
        group = next((g for g in KIN_GROUPS if word.startswith(g)), None)
        if group is not None:
            new = list(group)
        elif len(word) == 3:
            continue
        else:
            new = [word[:-2] if len(word) >= 6 else word[:-1]]
        for t in new:
            if t not in terms:
                terms.append(t)
    terms = terms[:RELATED_TERMS_MAX]
    return " OR ".join(f'"{t}"*' for t in terms) or None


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

    def related(self, query: str, limit: int = 20) -> list[dict]:
        """LOG-53: фрагменты по теме — любое слово запроса (`related_query`), самые подходящие первыми."""
        q = related_query(query)
        if not q:
            return []
        rows = self.db.q(
            "SELECT c.day, c.time, c.text FROM chunks_fts f JOIN chunks c ON c.id = f.rowid "
            "WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts), c.day DESC LIMIT ?", q, limit)
        return [_hit(r) for r in rows]
