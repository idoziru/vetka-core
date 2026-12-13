"""Удаление записи по просьбе владельца (мини-приложение, «Удалить последнюю запись»): только после «Да» владельца
в Telegram. Работает, пока владелец пишет через мост Apps Script (LOG-26 этап 5: после `migrate switch` удаления
у владельца нет, как у гостя).

Порядок после «Да»: операция моста `trash_entry` (текст, голос, фото — в обычную корзину Google Диска),
затем чистка локальной копии (`days`, поиск по словам, `files`, `entries`, `media/`, а также
сохранённые разборы `reviews` и шаги `state.step_reminders`, чей период включает день записи — LOG-15,
и тексты `bot_msgs`, привязанные к удалённым записям советчика — LOG-19) и отметка жизни для рубильников.
Мост не ответил или не знает операцию — локально ничего не меняется. «Удалено» владелец видит сразу: копии
в GitHub больше нет (LOG-26 этап 5, решение 12.12), пересобирать нечего.
Сообщения уходят только владельцу; подтверждение — только кнопками (текстовое «да» не принимается), под
предложением подпись `texts.CAPTION_BUTTONS` (LOG-18; при правке после нажатия `Bot._callback` её вырезает).
LOG-22 (SPEC §3): в той же транзакции стирается память советчика удалённых записей (`memory.forget_entries`: нити,
договорённости, семена, сводка, тяжёлые записи, сюжеты, строки прежних аудио-глав), строки прежних эмбеддингов
и клеток карты жизни этого дня (таблицы `emb`, `life_map*` остаются в схеме, модулей у них больше нет — LOG-26
этап 5). Уже отправленные сообщения первым не правятся.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from pathlib import Path
from typing import Callable

from . import diary, marks, memory, reminders, switch, texts
from .bridge import BridgeError
from .db import Db
from .search import Search, index_day
from .telegram import buttons

log = logging.getLogger(__name__)

TTL = 600  # запрос живёт 10 минут
PROPOSAL_KEY = "delete_proposal"
# Предложение — одно сообщение: в него же Bot._callback допишет «→ Шаг 1 из 2…» (лимит Telegram 4096).
PROPOSAL_LIMIT = 3400

_LINK_KIND_RE = re.compile(r"(!?)\[[^\]]*\]\(([^)]+)\)")


def _block_files(day: str, blocks: list[diary.Block]) -> list[str]:
    """Вложения этого дня из ссылок блоков, путь от корня дневника; остальные ссылки отброшены."""
    files = [f"{day[:4]}/{rel}" for b in blocks for rel in diary.links(b.text)]
    return [f for f in dict.fromkeys(files) if diary.day_file(day, f)]


def _json_list(raw) -> list:
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        return []
    return value if isinstance(value, list) else []


def _fit(head: str, body: str) -> str:
    """Заголовок и текст записи в одно сообщение; длинный текст обрезается с пометкой, сколько скрыто."""
    text = f"{head}\n\n{body}\n———"
    if len(text) <= PROPOSAL_LIMIT:
        return text
    kept = body[:PROPOSAL_LIMIT - len(head) - 100].rstrip()  # 100 — запас под пометку
    return f"{head}\n\n{kept}\n" + texts.DELETE_TRUNCATED.format(n=len(body) - len(kept))


def _what(day: str, time_: str | None) -> str:
    return texts.DELETE_WHAT_ENTRY.format(day=day, time=time_) if time_ else texts.DELETE_WHAT_DAY.format(day=day)


class Deleter:
    def __init__(self, db: Db, bridge, search: Search, tg, owner_id: int, media_dir: Path,
                 clock: Callable[[], float] = time.time, lock: asyncio.Lock | None = None):
        self.db = db
        self.bridge = bridge
        self.search = search
        self.tg = tg
        self.owner_id = owner_id
        self.media_dir = Path(media_dir)
        self.clock = clock
        # Общий с Sync замок локальной копии: sync не запишет старый текст дня поверх удаления
        # (чтение моста и запись в days/chunks у него идут под этим же замком).
        self.lock = lock or asyncio.Lock()

    # --- что удаляется -----------------------------------------------------------
    def preview(self, day: str, time_: str | None) -> tuple[list[diary.Block], list[str]]:
        """Блоки из локальной копии и пути вложений от корня дневника (`ГГГГ/ГГГГ-ММ-ДД/ЧЧММ.ogg`)."""
        row = self.db.one("SELECT text FROM days WHERE day=?", day)
        if not row:
            return [], []
        _, removed = diary.cut_blocks(row["text"], time_)
        return removed, _block_files(day, removed)

    def busy(self, day: str) -> bool:
        """По дню есть неотправленные задачи: очередь вернула бы блок на Диск после удаления."""
        return day in self.db.days_with_open_jobs()

    # --- предложение -------------------------------------------------------------
    async def propose(self, day: str, time_: str | None, by: str = "advisor") -> None:
        """Предложение с кнопками «Да/Нет». by="owner" — владелец сам попросил (свои тексты, без «Попроси советчика»).
        Новое предложение заменяет прежнее (одно `PROPOSAL_KEY`)."""
        removed, files = self.preview(day, time_)
        voices = photos = 0
        for b in removed:
            for bang, rel in _LINK_KIND_RE.findall(b.text):
                if not diary.day_file(day, f"{day[:4]}/{rel}"):
                    continue  # веб-ссылка или чужой день: не удаляется и не считается
                if bang:
                    photos += 1
                else:
                    voices += 1
        pid = secrets.token_hex(4)
        self.db.set(PROPOSAL_KEY, {"id": pid, "day": day, "time": time_, "created": self.clock(), "files": files,
                                   "by": by})
        template = texts.DELETE_PROPOSAL_OWNER if by == "owner" else texts.DELETE_PROPOSAL
        head = template.format(what=_what(day, time_), n=len(removed), voices=voices, photos=photos)
        body = "\n\n".join("———\n" + (f"## {b.time}\n" if b.time else "") + b.text for b in removed)
        markup = buttons([(texts.DELETE_YES, f"delete:yes:{pid}"), (texts.DELETE_NO, f"delete:no:{pid}")])
        # подпись после _fit: PROPOSAL_LIMIT оставляет запас и ей, и «→ …» после нажатия
        text = _fit(head, body) + "\n\n" + texts.CAPTION_BUTTONS
        await self.tg.send_message(self.owner_id, text, reply_markup=markup)

    async def on_callback(self, rest: str) -> str:
        """Кнопка `delete:yes|no:<id>`. Владельца проверяет Bot._callback."""
        answer, _, pid = rest.partition(":")
        p = self.db.get(PROPOSAL_KEY)
        if not p or p["id"] != pid:
            return texts.DELETE_NONE
        self.db.set(PROPOSAL_KEY, None)
        if p["created"] + TTL < self.clock():
            return texts.DELETE_EXPIRED
        if answer != "yes":
            return texts.DELETE_REJECTED
        return await self.apply(p)

    # --- удаление ----------------------------------------------------------------
    async def apply(self, p: dict) -> str:
        day, time_, files = p["day"], p.get("time"), p.get("files") or []
        what = _what(day, time_)
        owner = p.get("by") == "owner"
        if self.busy(day):
            return texts.DELETE_BUSY_OWNER if owner else texts.DELETE_BUSY
        async with self.lock:
            # повтор под замком: пока ждали замок, мог прийти ответ советчика на эту реплику (Jobs._save_answer
            # пишет под этим же замком, LOG-19) — его блок очередь дописала бы на Диск после удаления
            if self.busy(day):
                return texts.DELETE_BUSY_OWNER if owner else texts.DELETE_BUSY
            try:
                res = await self.bridge.call("trash_entry", path=diary.day_path(day), time=time_, files=files)
            except BridgeError as e:
                if "unknown op" in str(e):
                    log.warning("delete: bridge has no trash_entry")
                    return texts.DELETE_BRIDGE_OLD
                log.warning("delete: trash_entry failed")
                return texts.DELETE_FAILED_OWNER if owner else texts.DELETE_FAILED
            self._clean_local(day, time_, files, (res or {}).get("trashed") or [])
        now = self.clock()
        # Отметка жизни: после удаления последнего дня last_entry моста может стать раньше,
        # mark(now) не даёт рубильникам (основному и хранителю) сработать раньше срока.
        switch.touch(self.db, now)
        self.db.add_job("mark", {"ts_ms": int(now * 1000)})
        log.info("delete: entry trashed")
        return texts.DELETE_APPLIED.format(what=what)

    def _clean_local(self, day: str, time_: str | None, files: list[str], trashed: list[str]) -> None:
        """Убрать запись из локальной копии. Вложения: снимок `propose`, ответ моста, ссылки блоков,
        вырезанных из текущей `days`, и `attachments` удаляемых строк `entries` — всё через `diary.day_file`,
        поэтому вне папки этого дня (`..`, другой день, веб-ссылка) ничего не стирается."""
        row = self.db.one("SELECT text FROM days WHERE day=?", day)
        rest, cut = diary.cut_blocks(row["text"], time_) if row else ("", [])
        if time_:
            entries = self.db.q("SELECT id, attachments FROM entries WHERE day=? AND time=? AND sent=1", day, time_)
        else:
            entries = self.db.q("SELECT id, attachments FROM entries WHERE day=? AND sent=1", day)
        names = [f"{diary.media_dir(day)}/{a.get('name', '')}" for e in entries
                 for a in _json_list(e["attachments"]) if isinstance(a, dict)]
        candidates = list(files) + [str(t) for t in trashed] + _block_files(day, cut) + names
        files = [f for f in dict.fromkeys(candidates) if diary.day_file(day, f)]
        with self.db.tx():
            if rest.strip():
                self.db.x("UPDATE days SET text=? WHERE day=?", rest, day)
            else:
                self.db.x("DELETE FROM days WHERE day=?", day)
            index_day(self.db, day, rest)
            self.db.x("DELETE FROM emb WHERE hash NOT IN (SELECT hash FROM chunks)")  # прежние эмбеддинги дня
            for path in files:
                self.db.x("DELETE FROM files WHERE path=?", path)
            for e in entries:
                self.db.x("DELETE FROM entries WHERE id=?", e["id"])
            # LOG-19: удаление по времени снимает и реплику, и ответ советчика (та же минута); его текст
            # больше не цитируется как «ответ выше»
            marks.forget_entries(self.db, [e["id"] for e in entries])
            # LOG-22: память советчика (нити, договорённости, семена, сводка) с этими записями
            memory.forget_entries(self.db, [e["id"] for e in entries])
            # строки прежней карты жизни этого дня (модуль удалён на этапе 5, таблицы остались)
            self.db.x("DELETE FROM life_map WHERE day=?", day)
            self.db.x("DELETE FROM life_map_days WHERE day=?", day)
            # сохранённые разборы и шаги, которые могли цитировать запись (LOG-15)
            self.db.drop_reviews_covering(day)
            reminders.drop_covering(self.db, day)
        for path in (self.media_dir / f for f in files):
            try:
                path.unlink(missing_ok=True)
            except OSError as e:
                log.warning("delete: local file: %s", type(e).__name__)
        folder = self.media_dir / diary.media_dir(day)
        try:
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
        except OSError:
            pass
