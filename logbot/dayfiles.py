"""Удаление дня через Google Диск (LOG-46, решение владельца 13.12): человек удалил файл дня — vetka забывает день.

Лендинг обещает: любой день можно удалить, удалив его файл на Google Диске. Здесь это становится правдой.

Файлы дней (`DayFiles`, таблицы `day_files` и `day_files_gone` в `log.db`). `gdrive.Drive` записывает файл дня по
сохранённому id, а не по имени: при первой записи дня файл находится по имени или создаётся, и его id с id папки
«Vetka» ложится в `day_files`. Дни, записанные до LOG-46, привязываются один раз (`DayWatch`, `Drive.seed_days`:
поиск по имени в живой папке, без создания папок). id файла стёртого дня остаётся в `day_files_gone` без даты:
файл, восстановленный из корзины после удаления дня, бот находит по имени, но не перезаписывает — новые записи
этого дня ложатся в новый файл.

Проверка файла (`Drive.day_state`: метаданные файла, папки «Vetka» и папки года одним токеном, подряд, с
`supportsAllDrives` — файл в общем диске не выглядит удалённым):
- `trashed` — человек сам отправил файл в корзину (`explicitlyTrashed`), папка «Vetka» жива и текущая;
- `gone` — файла нет (404, удалён навсегда), папка «Vetka» жива и текущая, папка года жива;
- `folder` — файл в корзине вместе с папкой (сам файл не удаляли: в корзине «Vetka» или папка года);
- `lost` — файла нет вместе с папкой года (её корзину очистили или её стёрли навсегда) или нет файла в «Vetka» из
  корзины: это не удаление файла человеком — как `folder`, вопрос; после «нет» день пишется в новый файл;
- `moved` — файл жив, но не в своей папке года (перенесли, в том числе в общий диск), или папки «Vetka» нет либо она
  уже не текущая (папку удалили навсегда, Диск подключили заново): ничего не стирается, привязка снимается, день
  пишется в новый файл в текущей папке;
- `alive`, `none` — файл на месте или о нём ничего не известно.
401, 403, 5xx, сеть, отключённый Диск (`DriveLost`, `DriveError`) — исключение: ничего не стирается. Квота Google
(`RateLimited`: 429, 403 `rateLimitExceeded`) — тоже ничего; очередь ждёт без счёта сбоев, обход продолжится завтра.

Когда проверяется: перед каждой записью файла дня (`outbox.Outbox`, задачи `append` и `patch_entry`, под замком
очереди) и в ежедневном обходе (`DayWatch.step`): дни за последние `SWEEP_RECENT` суток и дни из вопроса — каждый
раз, остальные — срезом, примерно раз в `SWEEP_SLICE` суток каждый (удаление старого дня замечается при следующей
записи в него или до ~30 суток спустя). Первый обход ящика — через `FIRST_DELAY` и случайную долю часа. Обход идёт
без замка очереди, а найденный удалённый день проверяется ещё раз под замком и стирается в той же операции.
`changes.list` не используется: для `drive.file` нельзя проверить без живого Google, сообщает ли он об удалении в
корзину и навсегда и о файлах в удалённой папке; `files.get` по известному id отвечает на это прямо (`trashed`,
`explicitlyTrashed`, `parents`, 404). Цена — два-три запроса метаданных на проверяемый файл дня.

Удаление дня (`purge_day`, одна транзакция): записи дня, которые точно были в файле (`sent=1` и нет открытой задачи
`append`), и всё, что
из них выведено — тексты бота для цитаты (`marks.forget_entries`), память советчика и портрет
(`memory.forget_entries`: нити, договорённости, семена, тяжёлые записи, сюжеты, аудио-главы, портрет и стоп-лист,
разбор лёгкого слоя, сводка), `days`, `chunks`/`chunks_fts` и осиротевшие `emb`, разборы и шаги разборов, чей период
включает день (`Db.drop_reviews_covering`, `reminders.drop_covering`), строки карты жизни дня, ключ дня в
`state.severity_days`, сводка, если в ней есть строка этого дня, `imported`, LOG-39 — строки импорта этих записей,
файлы импорта без оставшихся записей и строки портрета дня без записи-источника, задачи очереди этих записей и их вложений,
строки `files` и локальные файлы вложений и голоса. Портрет пересобирается при следующем шаге `PortraitFile` (без
суточной паузы): файл близким перепишется без наблюдений и ссылок этого дня. Записи, которые ещё не уходили на
Диск или чья запись не прошла (`sent=0`, открытая задача `append`), остаются и ложатся в новый файл. Не трогаются:
`hint_topics` (темы подсказок не привязаны к записям, автоподсказок нет с LOG-26 этапа 5), `usage` (без текста и id),
`bot_msgs` без привязки к записи, ключи
`state` с id сообщений и задач (`echo`, `advisor_msgs`, `talk`, `letters`, `proactive` и т. п.: записей по ним
больше нет, они истекают своими сроками). Каждое удаление увеличивает `state.day_purge_gen`: запись файла дня,
начатая до удаления, не кладёт старый текст в `days` (`gdrive.Drive.call`).

Папка в корзине (`folder`, `lost`) — молча не стирается. Человеку один спокойный вопрос в его чат (`Scoped` ящика) с
кнопками «да» / «нет» (`dq:yes:<номер>` / `dq:no:<номер>`, тексты — `behavior/gdrive.json`), не чаще раза в сутки.
Кнопка прежнего вопроса (номер не совпал или вопроса уже нет) ничего не делает, ответ — `A_STALE`. Пока ответа нет,
запись этих дней и новых файлов в папке в корзине ждёт (`gdrive.FolderTrashed`, очередь не считает это сбоем). «Да» —
каждый день из вопроса проверяется ещё раз: файл не на месте — день стирается, файл перенесён (`moved`) — нет; сбой
Диска — стирается то, что проверилось, остальное спросим снова. Когда в папке в корзине не осталось известных дней,
следующая запись создаёт новую папку «Vetka». «Нет» — ничего не стирается; эти дни пишутся в свои файлы (в корзине их
видно после восстановления), а если файла уже нет (`lost`) — в новый; если запись новых файлов всё ещё ждёт папку,
вопрос повторится не раньше чем через сутки.

Уборка (`sweep_media`, в каждом обходе): вложения в `media/<год>/<день>/` ящика старше `MEDIA_GRACE` без строки в
`entries`, `files` и открытых `put_file` — остаток сбоя между транзакцией `purge_day` и удалением файлов.

Журнал: `drive: day purged (trashed|gone|folder), entries=N` — без даты и текста. Метрика — обезличенное
`day_purged` (`metrics.track_anon`, без псевдонима и props).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import random
import re
import time
from pathlib import Path
from typing import Callable

from . import behavior, diary, marks, memory, reminders
from .gdrive import DriveError, RateLimited
from .loops import Kick, LoopSpec
from .search import index_day
from .telegram import buttons

_B = behavior.data("gdrive.json")  # тексты вопроса — в закрытом behavior/

log = logging.getLogger(__name__)

PREFIX = "dq"  # кнопки вопроса о папке в корзине: dq:yes / dq:no
GEN_KEY = "day_purge_gen"  # растёт при каждом удалении дня
QUESTION_KEY = "day_question"  # {"at", "days", "answer": None | "no", "answered"}
PAUSED_KEY = "day_paused_at"  # когда запись в последний раз ждала папку в корзине
SEEDED_KEY = "day_files_seeded"  # дни до LOG-46 привязаны к файлам
SWEEP_KEY = "day_sweep_at"
SWEEP_EVERY = 86400.0  # с: обход известных файлов дней
SWEEP_GAP = 3600.0  # с: подталкивание (папка в корзине) запускает обход не чаще
ASK_EVERY = 86400.0  # с: вопрос о папке в корзине — не чаще раза в сутки
FIRST_DELAY = 900.0
PURGE = frozenset({"trashed", "gone"})
ASKED = frozenset({"folder", "lost"})  # о таких днях спрашиваем; «да» стирает их и `PURGE`
ASK_N_KEY = "day_question_n"  # номер последнего вопроса: старая кнопка не отвечает на новый вопрос
SWEEP_RECENT = 30  # дней: свежие дни проверяются каждый обход
SWEEP_SLICE = 30  # остальные — по срезу: каждый день примерно раз в `SWEEP_SLICE` суток
SWEEP_JITTER = 3600.0  # с: случайная прибавка к первому обходу ящика (ящики не идут к Google разом)
MEDIA_GRACE = 3600.0  # с: вложение моложе часа не убирается — оно может ждать своей записи
_YEAR = re.compile(r"\d{4}")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")

Q_TEXT = _B["DAY_Q"]
B_FORGET = _B["B_DAY_FORGET"]
B_KEEP = _B["B_DAY_KEEP"]
A_FORGOT = _B["DAY_FORGOT"]
A_KEPT = _B["DAY_KEPT"]
A_RETRY = _B["DAY_RETRY"]
A_STALE = _B["DAY_STALE"]


class DayFiles:
    """Файлы дней на Диске в `log.db` ящика (`gdrive.Drive` пишет и читает, `purge_day` стирает)."""

    def __init__(self, db):
        self.db = db

    def get(self, day: str):
        return self.db.one("SELECT file_id, folder_id, parent_id FROM day_files WHERE day=?", day)

    def put(self, day: str, file_id: str, folder_id: str, parent_id: str = "") -> None:
        self.db.x("INSERT INTO day_files(day, file_id, folder_id, created, parent_id) VALUES(?,?,?,?,?) "
                  "ON CONFLICT(day) DO UPDATE SET file_id=excluded.file_id, folder_id=excluded.folder_id, "
                  "parent_id=excluded.parent_id", day, file_id, folder_id or "", time.time(), parent_id or "")

    def drop(self, day: str) -> None:
        self.db.x("DELETE FROM day_files WHERE day=?", day)

    def days(self) -> list[str]:
        return [r["day"] for r in self.db.q("SELECT day FROM day_files ORDER BY day")]

    def holds(self, folder_id: str) -> bool:
        """В папке «Vetka» есть известные дни: папку в корзине нельзя молча заменить новой."""
        return self.db.one("SELECT 1 FROM day_files WHERE folder_id=? LIMIT 1", folder_id) is not None

    def is_gone(self, file_id: str) -> bool:
        return self.db.one("SELECT 1 FROM day_files_gone WHERE file_id=?", file_id) is not None

    def generation(self) -> int:
        g = self.db.get(GEN_KEY)
        return g if isinstance(g, int) and not isinstance(g, bool) else 0


def _media_names(row) -> list[str]:
    """Имена вложений записи без путей: имя с `/`, `\\` или с точкой в начале не трогаем."""
    try:
        items = json.loads(row["attachments"] or "[]")
    except ValueError:
        return []
    out = []
    for a in items if isinstance(items, list) else []:
        name = str(a.get("name") or "") if isinstance(a, dict) else ""
        if name and "/" not in name and "\\" not in name and not name.startswith("."):
            out.append(name)
    return out


def _open_appends(db, day: str) -> set[int]:
    """id записей дня с открытой задачей `append`: их в файле ещё нет (запись на Диск не прошла или не начиналась)."""
    out = set()
    for job in db.q("SELECT payload FROM jobs WHERE day=? AND kind='append' AND done_at IS NULL", day):
        try:
            out.add(int(json.loads(job["payload"]).get("entry_id")))
        except (ValueError, TypeError, AttributeError):
            continue
    return out


def sweep_media(db, media_dir, now: float) -> int:
    """Вложения в `media/` ящика без строки в `entries` и `files` — остаток сбоя между транзакцией `purge_day` и
    удалением файлов. Только `media/<ГГГГ>/<ГГГГ-ММ-ДД>/<имя>` и только старше `MEDIA_GRACE`: свежий файл может
    ждать своей записи (`intake` сохраняет файл до записи). → сколько удалено. Вызывается в потоке."""
    base = Path(media_dir)
    if not base.is_dir():
        return 0
    known: set[str] = set()
    for r in db.q("SELECT day, attachments, voice_path FROM entries"):
        known.update(f"{diary.media_dir(r['day'])}/{n}" for n in _media_names(r))
        if r["voice_path"]:
            known.add(str(r["voice_path"]))
    known.update(r["path"] for r in db.q("SELECT path FROM files"))
    for job in db.q("SELECT payload FROM jobs WHERE kind='put_file' AND done_at IS NULL"):
        try:
            known.add(str(json.loads(job["payload"]).get("local")))
        except (ValueError, AttributeError):
            continue
    removed = 0
    for year in base.iterdir():
        if not (year.is_dir() and _YEAR.fullmatch(year.name)):
            continue
        for folder in year.iterdir():
            if not (folder.is_dir() and _DAY.fullmatch(folder.name) and folder.name[:4] == year.name):
                continue
            for f in folder.iterdir():
                rel = f"{year.name}/{folder.name}/{f.name}"
                try:
                    if f.name.startswith(".") or not f.is_file() or rel in known or str(f) in known or \
                            f.stat().st_mtime > now - MEDIA_GRACE:
                        continue
                    f.unlink()
                    removed += 1
                except OSError as e:
                    log.warning("drive: media sweep: %s", type(e).__name__)
    if removed:
        log.info("drive: media orphans removed=%s", removed)
    return removed


def purge_day(db, media_dir, day: str) -> int:
    """Стереть день, удалённый на Диске (см. модульный докстринг). Одна транзакция; локальные файлы — после неё.
    → сколько записей стёрто. Повтор безопасен: второй вызов стирает 0 записей."""
    pending = _open_appends(db, day)
    rows = [r for r in db.q("SELECT id, attachments, voice_path FROM entries WHERE day=? AND sent=1", day)
            if r["id"] not in pending]
    ids = [r["id"] for r in rows]
    folder = diary.media_dir(day)
    paths = [f"{folder}/{n}" for r in rows for n in _media_names(r)]
    voices = [r["voice_path"] for r in rows if r["voice_path"]]
    gone = {str(i) for i in ids}
    with db.tx():
        rec = db.one("SELECT file_id FROM day_files WHERE day=?", day)
        if rec is not None:
            db.x("INSERT OR IGNORE INTO day_files_gone(file_id) VALUES(?)", rec["file_id"])
            db.x("DELETE FROM day_files WHERE day=?", day)
        for job in db.q("SELECT id, kind, payload FROM jobs WHERE day=?", day):
            try:
                p = json.loads(job["payload"])
            except ValueError:
                continue
            if (job["kind"] in ("append", "patch_entry") and str(p.get("entry_id")) in gone) or \
                    (job["kind"] == "put_file" and p.get("path") in paths):
                db.x("DELETE FROM jobs WHERE id=?", job["id"])
        for eid in ids:
            db.x("DELETE FROM entries WHERE id=?", eid)
            db.x("DELETE FROM imported WHERE entry_id=?", eid)
        for path in paths:
            db.x("DELETE FROM files WHERE path=?", path)
        marks.forget_entries(db, ids)
        memory.forget_entries(db, ids)
        db.x("DELETE FROM days WHERE day=?", day)
        index_day(db, day, "")
        db.x("DELETE FROM emb WHERE hash NOT IN (SELECT hash FROM chunks)")
        db.drop_reviews_covering(day)
        reminders.drop_covering(db, day)
        db.x("DELETE FROM life_map WHERE day=?", day)
        db.x("DELETE FROM life_map_days WHERE day=?", day)
        # LOG-39: файлы импорта, от которых не осталось записей (повторный импорт снова создаст день), и строки
        # портрета, перенесённые из старого файла портрета с этим днём без записи-источника
        db.x("DELETE FROM import_files WHERE kind='text' AND state='done' AND entries > 0 AND NOT EXISTS "
             "(SELECT 1 FROM import_entries i WHERE i.file_id = import_files.id)")
        if db.x("DELETE FROM portrait WHERE entry_id=0 AND day=?", day):
            db.set(memory.PORTRAIT_FILE_KEY, {"dirty": True})
        sev = db.get(memory.SEVERITY_KEY)
        if isinstance(sev, dict) and day in sev:
            db.set(memory.SEVERITY_KEY, {k: v for k, v in sev.items() if k != day})
        s = db.get(memory.SUMMARY_KEY)
        if isinstance(s, dict) and any(line.startswith(day) for line in str(s.get("text") or "").splitlines()):
            db.x("DELETE FROM state WHERE key=?", memory.SUMMARY_KEY)
        if ids:  # файл близким — при следующем шаге `PortraitFile`, без суточной паузы
            db.set(memory.PORTRAIT_FILE_KEY, {"dirty": True})
        g = db.get(GEN_KEY)
        db.set(GEN_KEY, (g if isinstance(g, int) and not isinstance(g, bool) else 0) + 1)
    base = Path(media_dir)
    for f in [base / p for p in paths] + [Path(v) for v in voices]:
        try:
            f.unlink(missing_ok=True)
        except OSError as e:
            log.warning("drive: purge file: %s", type(e).__name__)
    try:
        d = base / folder
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()
    except OSError:
        pass
    return len(ids)


class DayWatch:
    """Ежедневный обход файлов дней и вопрос о папке в корзине (см. модульный докстринг). Шлёт только человеку
    ящика: `tg` — `Scoped` ящика."""

    def __init__(self, db, store: DayFiles, drive, outbox, tg, chat_id: int,
                 clock: Callable[[], float] = time.time):
        self.db = db
        self.store = store
        self.drive = drive
        self.outbox = outbox
        self.tg = tg
        self.chat_id = chat_id
        self.clock = clock
        self.kick = Kick()

    # --- для очереди ------------------------------------------------------------------------------------------
    def kept(self, day: str) -> bool:
        """Человек ответил «нет», и день был в вопросе: пишем в его файл (или в новый, если файла уже нет)."""
        q = self._question()
        return q is not None and q.get("answer") == "no" and day in (q.get("days") or [])

    def paused(self) -> None:
        """Очередь ждёт папку в корзине (`outbox.on_folder`): обход и, если пора, вопрос."""
        self.db.set(PAUSED_KEY, self.clock())
        self.kick.set()

    def _question(self) -> dict | None:
        q = self.db.get(QUESTION_KEY)
        return q if isinstance(q, dict) else None

    # --- обход ------------------------------------------------------------------------------------------------
    def due(self, now: float) -> list[str]:
        """Дни этого обхода: свежие (за `SWEEP_RECENT` дней) — всегда, остальные — срезом, примерно раз в
        `SWEEP_SLICE` суток каждый. Удаление старого дня замечается при следующей записи этого дня или до
        `SWEEP_SLICE` суток спустя; дни из вопроса проверяются каждый раз."""
        today = dt.datetime.fromtimestamp(now, dt.timezone.utc).date()
        cut = (today - dt.timedelta(days=SWEEP_RECENT)).isoformat()
        asked = set((self._question() or {}).get("days") or [])
        out = []
        for day in self.store.days():
            try:
                n = dt.date.fromisoformat(day).toordinal()
            except ValueError:
                continue
            if day >= cut or day in asked or n % SWEEP_SLICE == today.toordinal() % SWEEP_SLICE:
                out.append(day)
        return out

    async def step(self) -> None:
        now = self.clock()
        last = self.db.get(SWEEP_KEY)
        if isinstance(last, (int, float)) and 0 <= now - last < SWEEP_GAP:
            return
        self.db.set(SWEEP_KEY, now)
        media = getattr(self.outbox, "media_dir", None)
        if media is not None:
            try:
                await asyncio.to_thread(sweep_media, self.db, media, now)
            except Exception as e:  # уборка не мешает обходу
                log.warning("drive: media sweep: %s", type(e).__name__)
        probe = getattr(self.drive, "day_state", None)
        if probe is None or not self.drive.configured:
            return
        folder: list[str] = []
        try:
            if self.db.get(SEEDED_KEY) is not True:
                days = [r["day"] for r in self.db.q("SELECT DISTINCT day FROM entries WHERE sent=1 ORDER BY day")]
                if await self.drive.seed_days(days):
                    self.db.set(SEEDED_KEY, True)
            for day in self.due(now):
                state = await probe(day)
                if state in PURGE:
                    async with self.outbox.lock:  # запись этого дня не идёт; проверка и удаление — одна операция
                        state = await probe(day)
                        if state in PURGE:
                            self.outbox.purge(day, state)
                if state == "lost" and self.kept(day):
                    self.store.drop(day)  # файла нет, человек сказал «нет»: день пишется в новый файл
                elif state in ASKED:
                    folder.append(day)
                elif state == "moved":
                    self.store.drop(day)
        except RateLimited:
            log.warning("drive: day sweep: rate limited")  # остальное — в следующий обход
            return
        except DriveError as e:
            log.warning("drive: day sweep: %s", type(e).__name__)
            return
        await self._ask(folder)

    async def _ask(self, days: list[str]) -> None:
        q = self._question()
        if not days:
            if q is not None:
                self.db.x("DELETE FROM state WHERE key=?", QUESTION_KEY)
            return
        now = self.clock()
        if q is not None:
            if 0 <= now - float(q.get("at") or 0) < ASK_EVERY:
                return
            paused = self.db.get(PAUSED_KEY)
            waiting = isinstance(paused, (int, float)) and paused > float(q.get("answered") or 0)
            if q.get("answer") == "no" and set(days) <= set(q.get("days") or []) and not waiting:
                return
        n = self.db.get(ASK_N_KEY)
        qid = (n if isinstance(n, int) and not isinstance(n, bool) else 0) + 1
        try:
            await self.tg.send_message(self.chat_id, Q_TEXT.format(n=len(days)), reply_markup=buttons(
                [(B_FORGET, f"{PREFIX}:yes:{qid}"), (B_KEEP, f"{PREFIX}:no:{qid}")]))
        except Exception as e:  # вопрос повторится при следующем обходе
            log.warning("drive: day question: %s", type(e).__name__)
            return
        self.db.set(ASK_N_KEY, qid)
        self.db.set(QUESTION_KEY, {"id": qid, "at": now, "days": sorted(days), "answer": None})
        log.info("drive: day question")

    # --- ответ ------------------------------------------------------------------------------------------------
    async def on_answer(self, rest: str) -> str:
        """Кнопки вопроса (`bot.callbacks["dq"]`, `yes:<номер>` / `no:<номер>`): ответ дописывается в сообщение,
        кнопки исчезают. Кнопка прежнего вопроса (номер не совпал или вопроса уже нет) ничего не делает."""
        action, _, qid = rest.partition(":")
        if action not in ("yes", "no"):
            return ""
        q = self._question()
        if q is None or not qid or qid != str(q.get("id")):
            return A_STALE
        if action == "no":
            self.db.set(QUESTION_KEY, {**q, "answer": "no", "answered": self.clock()})
            self._resume()
            return A_KEPT
        probe = getattr(self.drive, "day_state", None)
        if probe is None:
            return ""
        failed = 0
        async with self.outbox.lock:
            for day in q.get("days") or []:
                try:
                    state = await probe(day)
                except DriveError as e:
                    log.warning("drive: day answer: %s", type(e).__name__)
                    failed += 1
                    continue
                if state in PURGE or state in ASKED:
                    self.outbox.purge(day, state if state in PURGE else "folder")
                elif state == "moved":  # файл в другом месте или Диск подключён заново: не стираем
                    self.store.drop(day)
        if failed:
            self.db.set(QUESTION_KEY, {**q, "at": self.clock(), "days": [d for d in q.get("days") or []
                                                                        if self.store.get(d) is not None]})
            self._resume()
            return A_RETRY
        self.db.x("DELETE FROM state WHERE key=?", QUESTION_KEY)
        self._resume()
        return A_FORGOT

    def _resume(self) -> None:
        """Ответ получен: задачи, ждавшие папку, пробуют сразу."""
        self.db.x("UPDATE jobs SET next_at=0 WHERE done_at IS NULL")
        self.outbox.kick.set()

    def loop_spec(self) -> LoopSpec:
        """Обход файлов дней (исполняет `loops.Dispatcher`): через `FIRST_DELAY` и случайную долю часа, затем раз
        в сутки или по `kick`."""
        return LoopSpec("day_files", self.step, SWEEP_EVERY,
                        first_delay=FIRST_DELAY + random.uniform(0, SWEEP_JITTER), kick=self.kick,
                        label="day files step")
