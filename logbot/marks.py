"""Пометки id сообщений в state (SPEC §5б): по ним решается маршрут reply владельца. Reply на сообщение
советчика или приглашение «Спросить дневник» — вопрос советчику и одновременно запись в дневник с цитатой
(LOG-19, вариант Б; отменяет LOG-13 «разговор в дневник не сохраняется»).

`state.advisor_msgs` — id сообщений советчика, `state.ask_invites` — id приглашений «Спросить дневник»,
`state.step_msgs` — id напоминаний о шаге (LOG-15): reply на них — запись, но не признак связи.
Приглашение подобрать темы (`TOPICS_INVITE_KIND`, п. 273) помечается как сообщение советчика и запоминается в
`bot_msgs` своим видом: reply на него — разговор, где сервер просит 2–3 темы из памяти (`jobs.Jobs.talk`).
`state.echo_msgs` — id частей отклика на новую запись (LOG-18): reply на них — запись (продлевает рубильник),
которая новый отклик не запускает (`intake._echo_trigger`), иначе петля. С LOG-22 такой reply ещё и продолжение
разговора с советчиком (`bot._question` → задача `followup`), как reply на сообщение советчика.
Журнал пользы (LOG-22, п. 15): `remember` считает отправленные сообщения по виду, `note_answer` — первый reply
владельца на сообщение (`bot_msgs.answered`), всё в `state.usefulness` без текстов. Этап 2: виды сообщений первым
`pro_*` (`proactive.py`) и счётчик доведённых практик `practices_done` (`memory._apply_practice_updates`).
Значение ключа — `{"<message_id>": время}`; пометки старше 30 дней удаляются при следующей пометке.
В этих ключах лежат только id сообщений и время пометки, без текстов: они решают маршрут reply.

Тексты сообщений бота (LOG-19, решение владельца: отход от «в state только id») — таблица `bot_msgs`,
а не `state`: только ради цитаты в записи, когда владелец ответит. `remember` пишет все части одного сообщения
(`grp` — id первой части, полный текст — в её строке), вид (разбор, отклик…) и время отправки; строки старше
30 дней удаляются при каждой записи и при старте (`cleanup`). `quote_for` по id любой части отдаёт весь текст.
`link_entry` привязывает части ответа советчика к его записи в дневнике (цитата «ответ выше» без повтора текста),
`forget_entries` стирает их вместе с удалённой записью. `mark_stub` запоминает заглушку задачи «⏳ …» видом `stub`:
reply на неё, пока она ждёт ответа, — запись без цитаты и без отклика (`is_waiting_stub`); ответ советчика
перезаписывает строку своим видом и текстом. Сама таблица не уходит ни на Диск, ни в копии,
ни в OpenAI, ни в журнал; текст, на который владелец ответил, становится частью записи (`entries.quote`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

ADVISOR_MSGS_KEY = "advisor_msgs"
ADVISOR_MSGS_TTL = 30 * 86400
ASK_INVITES_KEY = "ask_invites"
STEP_MSGS_KEY = "step_msgs"
ECHO_MSGS_KEY = "echo_msgs"
IDEAS_MSGS_KEY = "ideas_msgs"  # LOG-53: id ответов на прямую просьбу об идеях; reply на них — продолжение просьбы
BOT_MSGS_TTL = ADVISOR_MSGS_TTL
STUB_KIND = "stub"  # заглушка задачи «⏳ …» (LOG-19): не цитируется
# п. 273: приглашение «ответьте, если нужны идеи, о чём поговорить» (`newcomer.TIP_ASK`): reply — разговор с темами
TOPICS_INVITE_KIND = "topics_invite"
# Журнал пользы (LOG-22, п. 15): сколько сообщений бота каждого вида ушло и на сколько владелец ответил
USEFUL_KEY = "usefulness"
USEFUL_KINDS = ("echo", "followup", "review", "chatgpt", "advice", "answer", "section", "hint", "onthisday", "step",
                # LOG-22 этап 2: сообщения первым (proactive.py)
                "pro_event", "pro_heavy", "pro_practice", "pro_onthisday", "pro_story", "pro_return", "pro_chapter",
                # LOG-17 (советчик, этап 3)
                "pro_finding", "pro_close", "pro_portrait",
                # LOG-58
                "pro_first", "pro_now", "pro_week1", "pro_week3", "pro_evening", "pro_insight", "pro_quiet", "pro_tip", "pro_thought", "pro_stock",
                # LOG-75: продолжение трудного разговора, последнее перед молчанием, давняя история
                "pro_care", "pro_last", "pro_past", "pro_line", "pro_back",
                "pro_hook")  # LOG-93: повод из копилки


def mark(db, key: str, ids: list[int], now: float) -> None:
    """Запомнить id сообщений под ключом state (id → время). Старше 30 дней — удаляются."""
    st = {k: v for k, v in (db.get(key) or {}).items() if now - v <= ADVISOR_MSGS_TTL}
    for mid in ids:
        st[str(mid)] = now
    db.set(key, st)


def is_marked(db, key: str, message_id: Any, now: float) -> bool:
    ts = (db.get(key) or {}).get(str(message_id))
    return ts is not None and now - ts <= ADVISOR_MSGS_TTL


def mark_sent(db, ids: list[int], now: float) -> None:
    """Запомнить id сообщений советчика: reply на них — вопрос советчику с их текстом как контекстом, а реплика
    владельца сохраняется записью в дневник с цитатой этого сообщения (LOG-19)."""
    mark(db, ADVISOR_MSGS_KEY, ids, now)


def is_advisor_msg(db, message_id: Any, now: float) -> bool:
    return is_marked(db, ADVISOR_MSGS_KEY, message_id, now)


def mark_invite(db, ids: list[int], now: float) -> None:
    """Запомнить id приглашения «Спросить дневник» (reply на него — новый вопрос дневнику, без контекста)."""
    mark(db, ASK_INVITES_KEY, ids, now)


def is_invite(db, message_id: Any, now: float) -> bool:
    return is_marked(db, ASK_INVITES_KEY, message_id, now)


def mark_step(db, ids: list[int], now: float) -> None:
    """Запомнить id напоминания о шаге: reply на него — запись без продления рубильников (`entries.quiet`)."""
    mark(db, STEP_MSGS_KEY, ids, now)


def is_step_msg(db, message_id: Any, now: float) -> bool:
    return is_marked(db, STEP_MSGS_KEY, message_id, now)


def mark_echo(db, ids: list[int], now: float) -> None:
    """Запомнить id частей отклика (LOG-18): reply на них — запись без нового отклика; с LOG-22 — и разговор."""
    mark(db, ECHO_MSGS_KEY, ids, now)


def is_echo_msg(db, message_id: Any, now: float) -> bool:
    return is_marked(db, ECHO_MSGS_KEY, message_id, now)


# --- тексты сообщений бота для цитаты (LOG-19) ------------------------------------------------

@dataclass(frozen=True)
class Quote:
    kind: str  # stub | review | chatgpt | advice | answer | section | followup | echo | hint | onthisday | step | ask_invite
    # | topics_invite (п. 273)
    # | pro_event | pro_heavy | pro_practice | pro_onthisday | pro_story | pro_return | pro_chapter (LOG-22 этап 2)
    # | pro_finding | pro_close | pro_portrait | letter (LOG-17)
    at: float  # когда бот отправил сообщение
    text: str  # весь текст сообщения (все части), без подписи бота и без заглушки
    entry_id: int | None  # запись советчика с этим текстом, если ответ уже в дневнике


def cleanup(db, now: float) -> None:
    """Удалить тексты старше 30 дней. Без своей транзакции: вызывается и внутри чужой."""
    db.x("DELETE FROM bot_msgs WHERE marked < ?", now - BOT_MSGS_TTL)


def remember(db, ids: list[int], kind: str, text: str, at: float, now: float, src: list[int] = ()) -> None:
    """Запомнить сообщение бота из частей `ids`: весь текст — в строке первой части, у остальных — пусто.
    `src` (LOG-58) — записи, по которым написано сообщение первой: удаление любой стирает и этот текст.

    Повтор того же id (сообщение ошибки снова стало заглушкой после «Повторить») перезаписывает строку. Без своей транзакции."""
    ids = [int(i) for i in ids if i is not None]
    if not ids:
        return
    grp = ids[0]
    for mid in ids:
        db.x("INSERT OR REPLACE INTO bot_msgs(message_id, grp, kind, at, marked, text, entry_id, src) "
             "VALUES(?,?,?,?,?,?,NULL,?)", mid, grp, kind, at, now, text.strip() if mid == grp else "",
             json.dumps(list(src)) if src else "")
    cleanup(db, now)
    if kind in USEFUL_KINDS:
        _bump(db, "sent", kind)


# --- журнал пользы (LOG-22) ------------------------------------------------------------------

def load_usefulness(db) -> dict:
    """`state.usefulness` → {"sent": {вид: n}, "answered": {вид: n}, "practices_agreed": n, "practices_done": n};
    мусор — пусто. `practices_done` (этап 2) растёт, когда лёгкий слой отметил договорённость `done`."""
    raw = db.get(USEFUL_KEY)
    raw = raw if isinstance(raw, dict) else {}
    out = {k: {kk: vv for kk, vv in (raw.get(k) or {}).items() if isinstance(vv, int)}
           for k in ("sent", "answered") if isinstance(raw.get(k) or {}, dict)}
    out.setdefault("sent", {})
    out.setdefault("answered", {})
    for key in ("practices_agreed", "practices_done"):
        n = raw.get(key)
        out[key] = n if isinstance(n, int) and not isinstance(n, bool) else 0
    return out


def _bump(db, field: str, kind: str) -> None:
    st = load_usefulness(db)
    st[field][kind] = st[field].get(kind, 0) + 1
    db.set(USEFUL_KEY, st)


def note_answer(db, message_id: Any, now: float) -> None:
    """Владелец ответил reply на сообщение бота: «получил ответ» +1 для его вида, один раз на сообщение.
    Только счётчики, без текстов. Без своей транзакции."""
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        return
    part = db.one("SELECT grp FROM bot_msgs WHERE message_id=? AND marked >= ?", mid, now - BOT_MSGS_TTL)
    if part is None:
        return
    row = db.one("SELECT kind, answered FROM bot_msgs WHERE message_id=?", part["grp"])
    if row is None or row["answered"] or row["kind"] not in USEFUL_KINDS:
        return
    db.x("UPDATE bot_msgs SET answered=1 WHERE message_id=?", part["grp"])
    _bump(db, "answered", row["kind"])


def quote_for(db, message_id: Any, now: float) -> Quote | None:
    """Текст сообщения бота по id любой его части; нет строки или старше 30 дней — None."""
    try:
        mid = int(message_id)
    except (TypeError, ValueError):
        return None
    part = db.one("SELECT grp FROM bot_msgs WHERE message_id=? AND marked >= ?", mid, now - BOT_MSGS_TTL)
    if part is None:
        return None
    row = db.one("SELECT * FROM bot_msgs WHERE message_id=?", part["grp"])
    if row is None:
        return None
    return Quote(row["kind"], row["at"], row["text"], row["entry_id"])


def mark_stub(db, ids: list[int], text: str, now: float) -> None:
    """Запомнить заглушку задачи с её текстом: пока сообщение не сменилось, reply на него — не ответ боту."""
    remember(db, ids, STUB_KIND, text, now, now)


def is_waiting_stub(db, message_id: Any, text: str, now: float) -> bool:
    """Сообщение — заглушка, которую ещё не заменили ответом: `text` (текст сообщения из reply) совпадает с ней."""
    q = quote_for(db, message_id, now)
    return q is not None and q.kind == STUB_KIND and text.strip() == q.text


def link_entry(db, ids: list[int], entry_id: int) -> None:
    """Части ответа советчика `ids` сохранены в дневник записью `entry_id`. Без своей транзакции."""
    for mid in ids:
        db.x("UPDATE bot_msgs SET entry_id=? WHERE message_id=?", entry_id, mid)


def forget_entries(db, entry_ids: list[int]) -> None:
    """Удалены записи: строки, привязанные к ним, стираются, а у всех остальных сообщений vetka стирается текст (LOG-85). О
    какой записи было сказано в ответе, по его строке не видно, а модель эти тексты перечитывает. Без своей транзакции."""
    for eid in entry_ids:
        db.x("DELETE FROM bot_msgs WHERE entry_id=?", eid)
        db.x("DELETE FROM bot_msgs WHERE src != '' AND EXISTS (SELECT 1 FROM json_each(bot_msgs.src) WHERE value=?)", eid)
    if entry_ids:
        forget_all(db)


def forget_all(db) -> None:
    """«Забыть всё»: тексты прошлых сообщений пересказывают жизнь человека, а модель их перечитывает. Остаются вид, время и пометка
    об ответе — по ним считается ритм; цитату при reply даёт сам Telegram. Заглушка задачи личного не содержит. Без своей транзакции."""
    db.x("UPDATE bot_msgs SET text='', src='' WHERE kind != ?", STUB_KIND)
