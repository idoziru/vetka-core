"""Очередь отправки на Диск через мост.

Запись сначала лежит в SQLite и `media/`, потом уходит задачами в строгом порядке FIFO:
`put_file` (вложение), `append` (блок записи), `patch_entry` (дописать место или расшифровку),
`put_text_if_absent` (инструкция советчика), `put_text` (файл портрета для наследников с перезаписью, LOG-17,
`portrait.py`), `mark` (отметка «Я здесь»).

Ошибка — пауза от 30 с с удвоением до 1 ч, порядок сохраняется, ничего не выбрасывается.
Повтор после потерянного ответа не создаёт дублей: перед повтором `append` читаем файл дня.
Голосовая запись ждёт расшифровку до 3 попыток, потом уходит со строкой «Расшифровка позже.»,
а текст дописывается задачей `patch_entry`, когда расшифровка получится.
LOG-26 этап 3: та же очередь у гостя пишет через `gdrive.Drive` (интерфейс моста) на его Google Диск. Ящик
с `keep_voice=False` (гость, обещание политики) не выгружает голос и не ссылается на него в блоке, а файл голоса
стирает с сервера сразу после успешной расшифровки (`voice_path` = NULL); пока расшифровка не удалась, файл лежит —
без него нечего повторять. `day_text` — текст файла дня из локальной ячейки (зеркало для `gdrive.Drive`).
LOG-26 этап 5: владелец после `migrate switch` пишет через тот же `gdrive.Drive`, но текст дня — `owner_day_text`:
база — `days.text` (копия файла со старой папки: импорт WordPress и ручные правки), к ней дописываются только ещё не
отправленные блоки, а блок с открытой задачей `patch_entry` заменяется новым. После записи `days.text` обновляется
(`save_day_text`), и следующий день собирается от актуальной базы. У гостя `day_text` прежний.
Тихая запись (`entries.quiet = 1`: ответ на напоминание о шаге и ответ советчика в разговоре, LOG-19) уходит
`append` и `patch` с `quiet: true`.
LOG-26 этап 4 (голос гостя, `keep_voice=False`): файл голоса стирается ДО отметки «расшифровано» — сначала
`unlink`, потом одна правка `text, tr_state='done', voice_path=NULL`; сбой удаления оставляет `voice_path`, и его
подбирает `sweep_voice` на каждом шаге очереди. Голос, который не расшифровался за сутки (`VOICE_TTL`), удаляется,
запись получает `tr_state='expired'` («Голосовое не расшифровано и удалено.»), человеку уходит одно сообщение.
Сиротские `media/**/*.ogg` старше суток без ссылки в `entries` стираются там же. Лимит гостя
(`BudgetExhausted`/`limits.LimitReached` из `transcribe`) не считается сбоем расшифровки: попытки не растут,
`TRANSCRIBE_FAILED` не шлётся, повтор через `LIMIT_RETRY`. У владельца (`keep_voice=True`) всё по-прежнему.
Метку и цитату сообщения бота (`entries.quote_label`/`quote`, LOG-19) и блок советчика (`source='advisor'`)
размечает `diary.render_entry`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Awaitable, Callable

from . import diary, texts
from .bridge import BridgeError
from .budget import BudgetExhausted
from .db import Db
from .loops import Kick, LoopSpec, run_loop
from .search import index_day

log = logging.getLogger(__name__)

BACKOFF_START = 30.0
BACKOFF_MAX = 3600.0
FAILS_BEFORE_ALERT = 10
TRANSCRIBE_WAIT_ATTEMPTS = 3
VOICE_TTL = 86400.0  # LOG-26 этап 4: голос гостя на сервере не дольше суток, даже если расшифровка не удалась
LIMIT_RETRY = 600.0  # лимит гостя исчерпан: следующая попытка расшифровки через 10 мин (после /extend пройдёт)
EXPIRED_TEXT = "Голосовое не расшифровано и удалено."

Notify = Callable[[str], Awaitable[None]]


def backoff(attempts: int) -> float:
    """Пауза после `attempts`-й неудачи подряд: 30, 60, 120 … до 3600 с."""
    return min(BACKOFF_START * 2 ** max(attempts - 1, 0), BACKOFF_MAX)


def enqueue_entry(db: Db, entry_id: int, files: list[tuple[str, str, str]]) -> None:
    """Задачи записи: put_file для каждого вложения [(путь на Диске, путь от media/, mime)], затем append."""
    row = db.entry(entry_id)
    for path, local, mime in files:
        db.add_job("put_file", {"path": path, "local": local, "mime": mime}, day=row["day"])
    db.add_job("append", {"entry_id": entry_id}, day=row["day"])


def entry_from_row(row, keep_voice: bool = True) -> diary.Entry:
    """`keep_voice=False` (гость): голос остаётся во вложениях записи в базе, но в блок на Диске ссылка не идёт."""
    text = row["text"]
    if not text and row["tr_state"] == "pending":
        text = diary.TRANSCRIBE_LATER
    elif not text and row["tr_state"] == "expired":  # LOG-26 этап 4: голос гостя удалён без расшифровки
        text = EXPIRED_TEXT
    atts = [diary.Attachment(a["kind"], a["name"]) for a in json.loads(row["attachments"])
            if keep_voice or a["kind"] != "voice"]
    return diary.Entry(row["day"], row["time"], text, row["place"], atts, quote_label=row["quote_label"],
                       quote=row["quote"], advisor=row["source"] == "advisor")


def render_row(row, keep_voice: bool = True) -> str:
    return diary.render_entry(entry_from_row(row, keep_voice))


def day_text(db: Db, day: str, keep_voice: bool = True) -> str:
    """Файл дня целиком из локальной ячейки: блоки записей, которые уже отправлялись (`sent_block` не NULL),
    по `id`, склейка как у `append_` в Code.gs. Только чтение `log.db` (LOG-26 этап 3, `gdrive.Drive`)."""
    text = ""
    for row in db.q("SELECT * FROM entries WHERE day=? AND sent_block IS NOT NULL ORDER BY id", day):
        block = render_row(row, keep_voice)
        text = (text.rstrip("\n") + "\n\n" + block) if text else block
    return text


def owner_day_text(db: Db, day: str) -> str:
    """Файл дня владельца на новом Диске (LOG-26 этап 5): `days.text` плюс записи ящика.

    - запись ещё не отправлена (`sent=0`, `sent_block` — блок в пути): дописывается, если её блока в базе нет;
    - у записи открыт `patch_entry` и прежний блок есть в базе: он заменяется новым (место, расшифровка);
    - остальное в базе не трогается: блок, который владелец правил руками в старой папке, не дублируется.
    Только чтение `log.db`."""
    row = db.one("SELECT text FROM days WHERE day=?", day)
    text = row["text"] if row is not None else ""
    patching = {r["entry_id"] for r in db.q(
        "SELECT json_extract(payload, '$.entry_id') AS entry_id FROM jobs "
        "WHERE kind='patch_entry' AND done_at IS NULL AND day=?", day)}
    for r in db.q("SELECT * FROM entries WHERE day=? AND sent_block IS NOT NULL ORDER BY id", day):
        old = r["sent_block"]
        if r["sent"]:
            new = render_row(r)
            if r["id"] in patching and new != old and old in text:
                text = text.replace(old, new, 1)
            continue
        if old not in text:
            text = (text.rstrip("\n") + "\n\n" + old) if text else old
    return text


def save_day_text(db: Db, day: str, text: str) -> None:
    """После записи файла дня на Диск владельца: локальная копия дня и поиск по словам — то, что записано (Sync у
    владельца на Диске нет)."""
    with db.tx():
        db.x("INSERT INTO days(day, text, modified_ms) VALUES(?,?,0) "
             "ON CONFLICT(day) DO UPDATE SET text=excluded.text", day, text)
        index_day(db, day, text)


def _quiet(row) -> dict:
    """Тихая запись (ответ на напоминание о шаге, ответ советчика — LOG-19): мост не засчитает её хранителю как признак жизни.

    У обычных записей параметров вызова не прибавляется.
    """
    return {"quiet": True} if row["quiet"] else {}


async def unlink_voice(voice_path: str | Path | None) -> bool:
    """Стереть файл голоса гостя (privacy.html). True — файла больше нет; сбой — False, в журнал только тип."""
    if not voice_path:
        return True
    try:
        await asyncio.to_thread(Path(voice_path).unlink, missing_ok=True)
    except OSError as e:
        log.warning("voice unlink: %s", type(e).__name__)
        return False
    return True


class Outbox:
    def __init__(self, db: Db, bridge, media_dir, notify: Notify,
                 transcribe: Callable[[str], Awaitable[str]] | None = None,
                 clock: Callable[[], float] = time.time, keep_voice: bool = True, t=texts):
        self.db = db
        self.t = t  # LOG-26 этап 4: тексты человека ящика (`texts.view`), у гостя — про его Google Диск
        self.keep_voice = keep_voice  # False у гостя: голос не на Диск и стирается после расшифровки
        self.bridge = bridge
        self.media_dir = media_dir
        self.notify = notify
        self.transcribe = transcribe
        self.clock = clock
        self.on_sent: Callable[[int], Awaitable[None]] | None = None
        self.lock = asyncio.Lock()
        self.kick = Kick()  # LOG-26: под диспетчером `set()` запускает шаг очереди сразу
        # LOG-26 этап 4: гость заблокирован лимитом (`GuestBudget.blocked`) — другой текст об удалённом голосе
        self.blocked: Callable[[], bool] = lambda: False

    # --- постановка задач ---------------------------------------------------
    def enqueue_entry(self, entry_id: int, files: list[tuple[str, str, str]]) -> None:
        enqueue_entry(self.db, entry_id, files)
        self.kick.set()

    def enqueue_patch(self, entry_id: int) -> None:
        row = self.db.entry(entry_id)
        self.db.add_job("patch_entry", {"entry_id": entry_id}, day=row["day"])
        self.kick.set()

    def enqueue(self, kind: str, payload: dict) -> None:
        self.db.add_job(kind, payload)
        self.kick.set()

    # --- исполнитель --------------------------------------------------------
    async def step(self) -> None:
        """Расшифровки, у которых подошёл срок, затем задачи по порядку до первой неготовой."""
        async with self.lock:
            await self._transcribe_due()
            if not self.keep_voice:
                await self.sweep_voice(self.clock())
            if not self.bridge.configured:
                return  # мост ещё не выложен: задачи копятся
            while True:
                jobs = self.db.open_jobs()
                if not jobs:
                    return
                job = jobs[0]
                now = self.clock()
                if job["next_at"] > now or not self._ready(job):
                    return
                try:
                    sent_entry = await self._run(job)
                except BridgeError as e:
                    self._failed(job, str(e))
                    await self._maybe_alert()
                    return
                self.db.x("UPDATE jobs SET done_at=?, error=NULL WHERE id=?", now, job["id"])
                await self._recovered()
                if sent_entry is not None and self.on_sent:
                    try:
                        await self.on_sent(sent_entry)
                    except Exception as e:  # ответ в Telegram не должен ломать очередь
                        log.warning("on_sent: %s", type(e).__name__)

    def _ready(self, job) -> bool:
        if job["kind"] != "append":
            return True
        row = self.db.entry(json.loads(job["payload"])["entry_id"])
        return not (row and row["tr_state"] == "pending" and row["tr_attempts"] < TRANSCRIBE_WAIT_ATTEMPTS)

    def _failed(self, job, error: str) -> None:
        attempts = job["attempts"] + 1
        self.db.x("UPDATE jobs SET attempts=?, next_at=?, error=? WHERE id=?",
                  attempts, self.clock() + backoff(attempts), error[:300], job["id"])
        self.db.set("outbox_fails", self.db.get("outbox_fails", 0) + 1)
        log.warning("job %s %s failed (%s)", job["id"], job["kind"], attempts)

    async def _maybe_alert(self) -> None:
        fails = self.db.get("outbox_fails", 0)
        if fails >= FAILS_BEFORE_ALERT and not self.db.get("outbox_alerted", False):
            self.db.set("outbox_alerted", True)
            await self._notify(self.t.QUEUE_STUCK.format(n=fails))

    async def _recovered(self) -> None:
        alerted = self.db.get("outbox_alerted", False)
        self.db.set("outbox_fails", 0)
        if alerted:
            self.db.set("outbox_alerted", False)
            await self._notify(self.t.QUEUE_RECOVERED)

    async def _notify(self, text: str) -> None:
        try:
            await self.notify(text)
        except Exception as e:
            log.warning("notify: %s", type(e).__name__)

    async def _run(self, job) -> int | None:
        p = json.loads(job["payload"])
        kind = job["kind"]
        if kind == "put_file":
            try:  # LOG-26: тело потоком (`Bridge.put_file`), файл и base64 целиком в память не грузятся
                res = await self.bridge.put_file(p["path"], p["mime"], self.media_dir / p["local"])
            except FileNotFoundError:
                log.error("put_file: local file missing, job %s skipped", job["id"])
                return None
            self.db.x("INSERT OR REPLACE INTO files(path, file_id, url) VALUES(?,?,?)",
                      p["path"], res.get("id"), res.get("url"))
            return None
        if kind == "append":
            return await self._append(p["entry_id"])
        if kind == "patch_entry":
            await self._patch(p["entry_id"])
            return None
        if kind == "put_text_if_absent":
            await self.bridge.call("put_text", path=p["path"], text=p["text"], if_absent=True)
            return None
        if kind == "put_text":  # LOG-17: файл портрета — перезапись целиком
            await self.bridge.call("put_text", path=p["path"], text=p["text"])
            return None
        if kind == "mark":
            await self.bridge.call("mark", ts_ms=p["ts_ms"])
            return None
        log.error("unknown job kind %s, skipped", kind)
        return None

    async def _append(self, entry_id: int) -> int | None:
        row = self.db.entry(entry_id)
        path = diary.day_path(row["day"])
        block = render_row(row, self.keep_voice)
        if row["sent_block"]:
            # попытка уже была, ответ мог потеряться после записи: проверяем, есть ли блок на Диске
            cur = await self.bridge.call("read", path=path)
            if cur.get("exists") and row["sent_block"] in cur.get("text", ""):
                block = row["sent_block"]
                self._mark_sent(entry_id, block)
                return entry_id
        self.db.update_entry(entry_id, sent_block=block)  # что пытались отправить
        await self.bridge.call("append", path=path, text=block, **_quiet(row))
        self._mark_sent(entry_id, block)
        return entry_id

    def _mark_sent(self, entry_id: int, block: str) -> None:
        self.db.update_entry(entry_id, sent=1, sent_block=block)
        # место или расшифровка могли прийти, пока блок был в пути
        if render_row(self.db.entry(entry_id), self.keep_voice) != block:
            self.enqueue_patch(entry_id)

    async def _patch(self, entry_id: int) -> None:
        row = self.db.entry(entry_id)
        old, new = row["sent_block"], render_row(row, self.keep_voice)
        if not row["sent"] or old == new:
            return
        path = diary.day_path(row["day"])
        res = await self.bridge.call("patch", path=path, find=old, replace=new, **_quiet(row))
        if not res.get("found"):
            cur = await self.bridge.call("read", path=path)
            if new not in cur.get("text", ""):
                # блок правили руками на Диске: не трогаем правку владельца
                log.warning("patch_entry %s: block not found, skipped", entry_id)
                return
        self.db.update_entry(entry_id, sent_block=new)

    async def _transcribe_due(self) -> None:
        now = self.clock()
        rows = self.db.q(
            "SELECT * FROM entries WHERE tr_state='pending' AND tr_next_at<=? ORDER BY id", now)
        for row in rows:
            try:
                if self.transcribe is None:
                    raise RuntimeError("no transcriber")
                text = await self.transcribe(row["voice_path"])
            except BudgetExhausted:  # LOG-26 этап 4: лимит гостя — не сбой, гость уже получил текст лимита
                self.db.update_entry(row["id"], tr_next_at=now + LIMIT_RETRY)
                continue
            except Exception as e:
                attempts = row["tr_attempts"] + 1
                self.db.update_entry(row["id"], tr_attempts=attempts, tr_next_at=now + backoff(attempts))
                log.warning("transcribe entry %s failed: %s", row["id"], type(e).__name__)
                if not row["tr_notified"]:
                    self.db.update_entry(row["id"], tr_notified=1)
                    await self._notify(texts.TRANSCRIBE_FAILED)
                continue
            fields = {"text": text.strip(), "tr_state": "done"}
            if not self.keep_voice and await unlink_voice(row["voice_path"]):
                fields["voice_path"] = None  # сначала файл, потом одна правка; сбой — подметёт sweep_voice
            self.db.update_entry(row["id"], **fields)
            entry = self.db.entry(row["id"])
            if entry and entry["sent"]:  # запись могли удалить (propose_delete), пока шла расшифровка
                self.enqueue_patch(row["id"])

    async def sweep_voice(self, now: float) -> None:
        """Голос гостя (`keep_voice=False`) не живёт на сервере дольше суток (LOG-26 этап 4):
        1) расшифрованный, но не удалённый (сбой `unlink`) — повтор удаления;
        2) не расшифрованный за `VOICE_TTL` — удалить, `tr_state='expired'`, патч блока, одно сообщение человеку;
        3) сиротские `media/**/*.ogg` старше суток без ссылки в `entries`."""
        for row in self.db.q("SELECT id, voice_path FROM entries WHERE tr_state='done' AND voice_path IS NOT NULL"):
            if await unlink_voice(row["voice_path"]):
                self.db.update_entry(row["id"], voice_path=None)
        expired = self.db.q("SELECT * FROM entries WHERE tr_state='pending' AND created<? ORDER BY id", now - VOICE_TTL)
        for row in expired:
            if not await unlink_voice(row["voice_path"]):
                continue  # повтор на следующем шаге
            self.db.update_entry(row["id"], tr_state="expired", voice_path=None)
            if row["sent"]:
                self.enqueue_patch(row["id"])
            from . import access  # тексты гостя на «вы» живут в access (шлюз импортирует control, не outbox)
            await self._notify(access.T_VOICE_EXPIRED_LIMIT if self.blocked() else access.T_VOICE_EXPIRED)
        await asyncio.to_thread(self._sweep_orphans, now)

    def _sweep_orphans(self, now: float) -> None:
        media = Path(self.media_dir)
        if not media.is_dir():
            return
        known = {r["voice_path"] for r in self.db.q("SELECT voice_path FROM entries WHERE voice_path IS NOT NULL")}
        for f in media.rglob("*.ogg"):
            try:
                if str(f) not in known and f.stat().st_mtime < now - VOICE_TTL:
                    f.unlink(missing_ok=True)
            except OSError as e:
                log.warning("voice orphan: %s", type(e).__name__)

    def next_delay(self, cap: float = 60.0) -> float:
        now = self.clock()
        times = [cap]
        head = self.db.one("SELECT next_at FROM jobs WHERE done_at IS NULL ORDER BY id LIMIT 1")
        if head and self.bridge.configured:
            times.append(head["next_at"] - now)
        tr = self.db.one("SELECT min(tr_next_at) AS t FROM entries WHERE tr_state='pending'")
        if tr and tr["t"] is not None:
            times.append(tr["t"] - now)
        return max(0.5, min(times))

    def loop_spec(self) -> LoopSpec:
        """Очередь (LOG-26: исполняет `loops.Dispatcher`): сразу после старта, затем через `next_delay()`
        или сразу по `kick`."""
        return LoopSpec("outbox", self.step, self.next_delay, kick=self.kick, label="outbox step")

    async def run(self, stop: asyncio.Event) -> None:
        await run_loop(self.loop_spec(), stop)

    async def wait_sent(self, entry_id: int, timeout: float) -> bool:
        """Подтолкнуть очередь и подождать, пока запись уйдёт на Диск."""
        self.kick.set()
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            row = self.db.entry(entry_id)
            if row and row["sent"]:
                return True
            await asyncio.sleep(0.2)
        row = self.db.entry(entry_id)
        return bool(row and row["sent"])
