"""Очередь отправки на Google Диск человека (`gdrive.Drive`).

Запись сначала лежит в SQLite и `media/`, потом уходит задачами в строгом порядке FIFO:
`put_file` (вложение), `append` (блок записи), `patch_entry` (дописать расшифровку),
`put_text` (файл портрета для близких с перезаписью, LOG-17, `portrait.py`).

Ошибка — пауза от 30 с с удвоением до 1 ч, порядок сохраняется, ничего не выбрасывается. Диск не подключён
(`configured` ложно) — задачи копятся. Голосовая запись ждёт расшифровку до 3 попыток, потом уходит со строкой
«Расшифровка позже.», а текст дописывается задачей `patch_entry`, когда расшифровка получится.
`day_text` — текст файла дня из локальной ячейки (зеркало для `gdrive.Drive`); после записи файла дня `save_day_text`
кладёт его в `days` (локальная копия дня и поиск по словам, LOG-40: у всех, кто пишет на Диск).
Тихая запись (`entries.quiet = 1`: ответ на напоминание о шаге и ответ советчика в разговоре, LOG-19) уходит
обычными `append` и `patch`: параметр `quiet` нужен был только мосту старого хранителя и убран в LOG-40.

Голос (LOG-26 этапы 3–4; LOG-40 — у всех, и у владельца): голос не выгружается на Диск и не упоминается в блоке, файл
голоса стирается ДО отметки «расшифровано» — сначала `unlink`, потом одна правка `text, tr_state='done',
voice_path=NULL`; сбой удаления оставляет `voice_path`, и его подбирает `sweep_voice` на каждом шаге очереди. Голос,
который не расшифровался за сутки (`VOICE_TTL`), удаляется, запись получает `tr_state='expired'` («Голосовое не
расшифровано и удалено.»), человеку уходит одно сообщение. Сиротские `media/**/*.ogg` старше суток без ссылки в
`entries` стираются там же. Лимит гостя (`BudgetExhausted`/`limits.LimitReached` из `transcribe`) не считается сбоем
расшифровки: попытки не растут, `TRANSCRIBE_FAILED` не шлётся, повтор через `LIMIT_RETRY`.
Пустой текст (LOG-677) — такая же неудача, как ошибка: голос не стирается; после `EMPTY_TRIES` пустых ответов ждём срока.
LOG-40: мост Apps Script, отметка «Я здесь» в старой папке (`mark`) и инструкция советчика (`put_text_if_absent`)
удалены; задача неизвестного вида пропускается с записью в журнал.
Метку и цитату сообщения бота (`entries.quote_label`/`quote`, LOG-19) и блок советчика (`source='advisor'`)
размечает `diary.render_entry`.

LOG-46 (удаление дня, `dayfiles.py`): перед задачами `append` и `patch_entry` очередь спрашивает Диск, что с файлом
дня (`Drive.day_state`, если клиент это умеет). Человек удалил файл (`trashed`/`gone`) — день стирается тут же, под
замком очереди (`purge`), и задача продолжается: запись, которой ещё не было в файле, ложится в новый файл. Файл в
корзине вместе с папкой (`folder`) и ответа «Нет» на вопрос ещё нет — задача ждёт (`gdrive.FolderTrashed`): пауза
`FOLDER_WAIT`, без счёта сбоев и без «очередь застряла», а `on_folder` будит обход дней и вопрос человеку. Так же
ждёт `lost` (файла нет вместе с папкой года или корзину с папкой очистили); после ответа «Нет» такой день пишется в
новый файл. `moved` — привязка дня к файлу снимается (`Drive.forget_day`), день пишется в новый файл текущей папки.
Квота Google (`gdrive.RateLimited`: 429, 403 `rateLimitExceeded`) — не сбой: пауза `RATE_WAIT` без счёта сбоев.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Awaitable, Callable

from . import diary, texts
from .budget import BudgetExhausted
from .dayfiles import purge_day
from .db import Db
from .gdrive import DriveError, FolderTrashed, RateLimited
from .loops import Kick, LoopSpec, run_loop
from .search import index_day
from .transcribe import TranscribeEmpty

log = logging.getLogger(__name__)

BACKOFF_START = 30.0
BACKOFF_MAX = 3600.0
FAILS_BEFORE_ALERT = 10
TRANSCRIBE_WAIT_ATTEMPTS = 3
VOICE_TTL = 86400.0  # LOG-26 этап 4: голос гостя на сервере не дольше суток, даже если расшифровка не удалась
EMPTY_TRIES = 3  # LOG-677: столько раз слушаем голосовое, в котором не нашлось слов
LIMIT_RETRY = 600.0  # лимит гостя исчерпан: следующая попытка расшифровки через 10 мин (после /extend пройдёт)
EXPIRED_TEXT = "Голосовое не расшифровано и удалено."
FOLDER_WAIT = 600.0  # LOG-46: с между попытками, пока папка «Vetka» в корзине и ответа человека нет
RATE_WAIT = 300.0  # LOG-46: с до следующей попытки после ответа Google о квоте (429, 403 rateLimitExceeded)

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


def entry_from_row(row) -> diary.Entry:
    """Голос остаётся во вложениях записи в базе, но в блок на Диске ссылка не идёт (LOG-26, LOG-40)."""
    text = row["text"]
    if not text and row["tr_state"] == "pending":
        text = diary.TRANSCRIBE_LATER
    elif not text and row["tr_state"] == "expired":  # LOG-26 этап 4: голос гостя удалён без расшифровки
        text = EXPIRED_TEXT
    atts = [diary.Attachment(a["kind"], a["name"]) for a in json.loads(row["attachments"])
            if a["kind"] != "voice"]
    return diary.Entry(row["day"], row["time"], text, row["place"], atts, quote_label=row["quote_label"],
                       quote=row["quote"], advisor=row["source"] == "advisor")


def render_row(row) -> str:
    return diary.render_entry(entry_from_row(row))


def day_text(db: Db, day: str) -> str:
    """Файл дня целиком из локальной ячейки: блоки записей, которые уже отправлялись (`sent_block` не NULL),
    по `id`, через одну пустую строку. Только чтение `log.db` (LOG-26 этап 3, `gdrive.Drive`)."""
    text = ""
    for row in db.q("SELECT * FROM entries WHERE day=? AND sent_block IS NOT NULL ORDER BY id", day):
        block = render_row(row)
        text = (text.rstrip("\n") + "\n\n" + block) if text else block
    return text


def save_day_text(db: Db, day: str, text: str) -> None:
    """После записи файла дня на Диск (`gdrive.Drive.on_written`): локальная копия дня и поиск по словам — то, что
    записано. LOG-40: у всех ящиков — из `days` читают разбор, советчик, поиск и серия дней мини-приложения."""
    with db.tx():
        db.x("INSERT INTO days(day, text, modified_ms) VALUES(?,?,0) "
             "ON CONFLICT(day) DO UPDATE SET text=excluded.text", day, text)
        index_day(db, day, text)


async def unlink_voice(voice_path: str | Path | None) -> bool:
    """Стереть файл голоса (privacy.html). True — файла больше нет; сбой — False, в журнал только тип."""
    if not voice_path:
        return True
    try:
        await asyncio.to_thread(Path(voice_path).unlink, missing_ok=True)
    except OSError as e:
        log.warning("voice unlink: %s", type(e).__name__)
        return False
    return True


class Outbox:
    def __init__(self, db: Db, drive, media_dir, notify: Notify,
                 transcribe: Callable[[str], Awaitable[str]] | None = None,
                 clock: Callable[[], float] = time.time, t=texts):
        self.db = db
        self.t = t  # LOG-26 этап 4: тексты человека ящика (`texts.view`), у гостя — про его Google Диск
        self.drive = drive  # gdrive.Drive человека ящика или gdrive.NoDrive (ключей Google нет)
        self.media_dir = media_dir
        self.notify = notify
        self.transcribe = transcribe
        self.clock = clock
        self.on_sent: Callable[[int], Awaitable[None]] | None = None
        self.on_transcribed: Callable[[], None] | None = None  # п. 272: подтолкнуть отклик (`echo.Echo.kick`)
        self.lock = asyncio.Lock()
        self.kick = Kick()  # LOG-26: под диспетчером `set()` запускает шаг очереди сразу
        # LOG-26 этап 4: гость заблокирован лимитом (`GuestBudget.blocked`) — другой текст об удалённом голосе
        self.blocked: Callable[[], bool] = lambda: False
        # LOG-46 (`dayfiles.DayWatch`): стёрт день (вид, записей) → метрика; запись ждёт папку в корзине → обход;
        # человек ответил «нет» на вопрос про этот день → пишем в его файл, не ждём
        self.on_purged: Callable[[str, int], None] | None = None
        self.on_folder: Callable[[], None] | None = None
        self.folder_ok: Callable[[str], bool] = lambda day: False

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
            await self.sweep_voice(self.clock())
            if not self.drive.configured:
                return  # Диск не подключён: задачи копятся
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
                except FolderTrashed:  # LOG-46: ждём ответа человека или восстановления папки — это не сбой
                    self.db.x("UPDATE jobs SET next_at=? WHERE id=?", self.clock() + FOLDER_WAIT, job["id"])
                    if self.on_folder is not None:
                        self.on_folder()
                    return
                except RateLimited:  # квота Google — подождать, это не сбой очереди
                    self.db.x("UPDATE jobs SET next_at=? WHERE id=?", self.clock() + RATE_WAIT, job["id"])
                    log.warning("job %s %s: rate limited", job["id"], job["kind"])
                    return
                except DriveError as e:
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
            try:  # LOG-26: тело потоком (`Drive.put_file`), файл целиком в память не грузится
                res = await self.drive.put_file(p["path"], p["mime"], self.media_dir / p["local"])
            except FileNotFoundError:
                log.error("put_file: local file missing, job %s skipped", job["id"])
                return None
            self.db.x("INSERT OR REPLACE INTO files(path, file_id, url) VALUES(?,?,?)",
                      p["path"], res.get("id"), res.get("url"))
            return None
        if kind in ("append", "patch_entry"):
            row = self.db.entry(p["entry_id"])
            if row is None:
                return None  # запись стёрта (удалённый день)
            await self._check_day(row["day"])
            if self.db.entry(p["entry_id"]) is None:
                return None  # день стёрт только что: записи уже не было в файле
            if kind == "append":
                return await self._append(p["entry_id"])
            await self._patch(p["entry_id"])
            return None
        if kind == "put_text":  # LOG-17: файл портрета — перезапись целиком
            from . import portrait
            if p["path"] != portrait.PATH:
                await self.drive.call("put_text", path=p["path"], text=p["text"])
                return None
            while True:
                text = portrait.render(self.db)
                await self.drive.call("put_text", path=p["path"], text=text)
                if text == portrait.render(self.db):
                    return None
        if kind == "put_private_text":  # LOG-85: карточка только с действующим согласием
            from . import card, portrait
            # A request already in flight cannot be recalled. Persist the repair obligation before
            # sending, so a crash or network failure cannot lose the subsequent cleanup.
            key = "card_export_inflight"
            if not card.drive_consent(self.db) and not self.db.get(key, False):
                return None
            self.db.set(key, True)
            while True:
                consent = card.drive_consent(self.db)
                text = portrait.render_card(self.db, vy=p.get("vy", True)) if consent else ""
                await self.drive.call("put_private_text", path=p["path"], text=text)
                if text:
                    self.db.set("card_exported", True)
                    self.db.set("card_export_vy", p.get("vy", True))
                current_consent = card.drive_consent(self.db)
                current = portrait.render_card(self.db, vy=p.get("vy", True)) if current_consent else ""
                if consent == current_consent and text == current:
                    self.db.set(key, False)
                    self.db.set("card_export_scrub", False)
                    return None
        log.error("unknown job kind %s, skipped", kind)
        return None

    async def _check_day(self, day: str) -> None:
        """LOG-46: файл дня перед записью. Удалён человеком — день стирается здесь же (под замком очереди). Папка в
        корзине (`folder`, `lost`) без ответа «Нет» — `FolderTrashed` (задача ждёт); после «Нет» `lost` пишется в
        новый файл. Сбой Диска — `DriveError`: ничего не стирается."""
        probe = getattr(self.drive, "day_state", None)
        if probe is None:
            return
        state = await probe(day)
        if state in ("trashed", "gone"):
            self.purge(day, state)
        elif state in ("folder", "lost") and not self.folder_ok(day):
            raise FolderTrashed("day in trashed folder")
        elif state in ("moved", "lost"):
            self.drive.forget_day(day)

    def purge(self, day: str, how: str) -> int:
        """LOG-46: стереть день, удалённый на Диске (`dayfiles.purge_day`). Вызывающий держит `self.lock`.
        В журнал — вид и число записей, без даты."""
        n = purge_day(self.db, self.media_dir, day)
        log.info("drive: day purged (%s), entries=%s", how, n)
        if self.on_purged is not None:
            try:
                self.on_purged(how, n)
            except Exception as e:  # метрика не ломает очередь
                log.warning("on_purged: %s", type(e).__name__)
        return n

    async def _append(self, entry_id: int) -> int | None:
        row = self.db.entry(entry_id)
        path = diary.day_path(row["day"])
        block = render_row(row)
        if row["sent_block"]:
            # попытка уже была, ответ мог потеряться после записи: проверяем, есть ли блок на Диске
            cur = await self.drive.call("read", path=path)
            if cur.get("exists") and row["sent_block"] in cur.get("text", ""):
                block = row["sent_block"]
                self._mark_sent(entry_id, block)
                return entry_id
        self.db.update_entry(entry_id, sent_block=block)  # что пытались отправить
        await self.drive.call("append", path=path, text=block)
        self._mark_sent(entry_id, block)
        return entry_id

    def _mark_sent(self, entry_id: int, block: str) -> None:
        self.db.update_entry(entry_id, sent=1, sent_block=block)
        # расшифровка могла прийти, пока блок был в пути
        if render_row(self.db.entry(entry_id)) != block:
            self.enqueue_patch(entry_id)

    async def _patch(self, entry_id: int) -> None:
        row = self.db.entry(entry_id)
        old, new = row["sent_block"], render_row(row)
        if not row["sent"] or old == new:
            return
        path = diary.day_path(row["day"])
        res = await self.drive.call("patch", path=path, find=old, replace=new)
        if not res.get("found"):
            cur = await self.drive.call("read", path=path)
            if new not in cur.get("text", ""):
                # блока нет в файле дня: не трогаем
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
                if not text.strip():  # LOG-677: пустой ответ — не расшифровка, голос остаётся
                    raise TranscribeEmpty("empty")
            except BudgetExhausted:  # LOG-26 этап 4: лимит гостя — не сбой, гость уже получил текст лимита
                self.db.update_entry(row["id"], tr_next_at=now + LIMIT_RETRY)
                continue
            except Exception as e:
                attempts = row["tr_attempts"] + 1
                pause = backoff(attempts)
                if isinstance(e, TranscribeEmpty) and attempts >= EMPTY_TRIES:
                    pause = VOICE_TTL  # слов не нашли обе: больше не платим, через сутки голос уберёт `sweep_voice`
                self.db.update_entry(row["id"], tr_attempts=attempts, tr_next_at=now + pause)
                log.warning("transcribe entry %s failed: %s", row["id"], type(e).__name__)
                if not row["tr_notified"]:
                    self.db.update_entry(row["id"], tr_notified=1)
                    await self._notify(texts.TRANSCRIBE_FAILED)
                continue
            fields = {"text": text.strip(), "tr_state": "done"}
            if await unlink_voice(row["voice_path"]):
                fields["voice_path"] = None  # сначала файл, потом одна правка; сбой — подметёт sweep_voice
            self.db.update_entry(row["id"], **fields)
            entry = self.db.entry(row["id"])
            if entry and entry["sent"]:  # запись могли удалить (propose_delete), пока шла расшифровка
                self.enqueue_patch(row["id"])
            if self.on_transcribed is not None:  # режим «Сразу»: отклик не ждёт следующей проверки срока
                self.on_transcribed()

    async def sweep_voice(self, now: float) -> None:
        """Голос не живёт на сервере дольше суток (LOG-26 этап 4, LOG-40 — у всех):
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
        if head and self.drive.configured:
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
