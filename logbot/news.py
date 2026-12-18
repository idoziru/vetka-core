"""Что видно по новым записям: свежая новость — хорошее или перемена — и не трудное ли сейчас время (SPEC п. 60, 66).

С новости начинается день: сообщение первой — сначала о ней (`proactive`). Отметка `hard` или `loss` у записи включает осторожный тон,
`calm` — разговор о другом, `better` (стало лучше) не делает ни того, ни другого. Решает лёгкая модель, один раз на запись; сервер проверяет,
что названный ею кусок дословно есть в этой записи. В состоянии (`state.proactive`: `news`, `mood`) лежат id записей, границы куска и
отпечатки, самого текста нет: запись удалили или исправили — новости нет.
"""

from __future__ import annotations

import hashlib
import json
import logging

from . import behavior

PROMPT = behavior.text("memory/NEWS_PROMPT.md")
KINDS = ("good", "change", "none")
MARKS = ("calm", "hard", "loss", "better")
QUOTE_MIN, QUOTE_MAX = 4, 80
ENTRY_CHARS, EARLIER_CHARS = 3000, 600
# Размышления лёгкой модели входят в тот же лимит, а отметка нужна на каждую из полусотни записей: на тысяче ответ обрывался
MAX_OUTPUT, TIMEOUT = 8000, 60
FORMAT = {"type": "json_schema", "schema": {
    "type": "object", "properties": {
        "marks": {"type": "array", "items": {
            "type": "object", "properties": {"entry_id": {"type": "integer"}, "mark": {"type": "string", "enum": list(MARKS)}},
            "required": ["entry_id", "mark"], "additionalProperties": False}},
        "kind": {"type": "string", "enum": list(KINDS)}, "entry_id": {"type": "integer"}, "quote": {"type": "string"}},
    "required": ["marks", "kind", "entry_id", "quote"], "additionalProperties": False}}
_EARLIER = behavior.data("proactive.json")["news.earlier"]
_EDGES = " \t\n.,;:!?…«»\"„“—–-"

log = logging.getLogger(__name__)


def mark_sum(text: str) -> str:
    """Отпечаток записи: исправили — прежняя отметка не в счёт."""
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _find(rows, out: dict) -> dict | None:
    """Ответ модели → новость для состояния. None — новости нет или её слов нет в записи."""
    quote = str(out.get("quote") or "").strip(_EDGES)
    row = next((r for r in rows if r["id"] == out.get("entry_id")), None)
    if out.get("kind") not in KINDS[:-1] or row is None or not QUOTE_MIN <= len(quote) <= QUOTE_MAX:
        return None
    at = row["text"].find(quote)
    if at < 0 or "\n" in quote or any(c in quote for c in "«»"):
        return None
    return {"id": row["id"], "kind": out["kind"], "from": at, "to": at + len(quote), "sum": mark_sum(quote)}


def _body(rows, limit: int) -> str:
    return "\n\n".join(f"[{r['id']}] {r['day']} {r['time']}\n{r['text'][:limit]}" for r in rows)


async def read(advisor, rows, earlier=()) -> tuple[dict | None, dict[int, str]]:
    """Новость в записях `rows` (или None) и отметка каждой записи, включая прежние `earlier`: {id: calm | hard | loss | better}. Запись без
    отметки — `hard`: сомнение — это осторожный тон. Сбой модели — исключение: вызывающий попробует в другой раз."""
    m = advisor.models
    body = (_EARLIER + _body(earlier, EARLIER_CHARS) + "\n\n===\n\n" if earlier else "") + _body(rows, ENTRY_CHARS)
    out = json.loads(await advisor.call(m.light, PROMPT, body, MAX_OUTPUT, m.light_effort, TIMEOUT, output_format=FORMAT, task="news"))
    said = {x["entry_id"]: x["mark"] for x in out["marks"]}
    return _find(rows, out), {r["id"]: said.get(r["id"], "hard") for r in (*earlier, *rows)}


def quote(db, found: dict) -> str | None:
    """Слова новости из самой записи. None — запись удалена или изменилась."""
    row = db.entry(found["id"])
    text = ((row["text"] if row else "") or "")[found["from"]:found["to"]]
    return text if text and mark_sum(text) == found["sum"] else None
