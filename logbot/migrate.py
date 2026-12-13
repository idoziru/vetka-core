"""Перенос архива владельца в папку нового подключения Google `drive.file` (LOG-26 этап 5) и переход владельца
на общую передачу близким через хранителя (этап 7).

Решение владельца (LOG-25 п. 1, 2): у владельца тот же продукт, что у гостей, — архив в папке «Vetka» его Google Диска,
куда бот пишет через `gdrive.Drive`. Старая папка (мост Apps Script, `bridge.py`) при этом не трогается никогда:
migrate ходит в мост только через `ReadOnlyBridge` с белым списком операций чтения (`READ_OPS`), записывающих
методов у неё нет. `drive.file` старый архив не видит, поэтому байты идут через сервер: мост читает, Drive пишет.

Команды (`python -m logbot.migrate <команда>`; на сервере — через `systemd-run --user -p MemoryMax=300M`, README):
- `status` — только чтение: подключён ли Диск владельца, счётчики журнала, итог последней сверки, флаги;
- `copy [--batch N] [--max-files N]` — листинг старой папки (`list_dir`, по одной папке за вызов, с паузой) в журнал
  `control.db` (`migrate_files`), затем копия пачками: `read_file` кусками `CHUNK` во временный `.part` на диске
  (md5 по ходу) → `Drive.put_file(overwrite=True)` потоком → сверка `md5Checksum` копии → `done`. Журнал пишется
  после каждого файла: обрыв процесса ничего не теряет, повтор продолжает с места и не создаёт дублей (файл уже
  есть с тем же md5 — не грузится; другой md5 — перезапись того же fileId). Файлы Google (Docs и т. п.) байтами
  не читаются: `skipped`, отдельная строка отчёта;
- `verify` — свежий листинг обеих сторон без скачивания новой: пути, число, размеры; md5 у текстов (`.md`, `text/*`)
  от моста, а если мост не смог (`md5_err`) — потоково кусками `read_file`; у медиа — md5 из журнала копии против
  `md5Checksum`. Отчёт без содержимого записей и id файлов; итог — `state.migrate_verify`;
- `keeper on|off` (этап 7) — переход владельца со старого рубильника (`Switch` 120/14/3 с группой `log_diary` и
  старая ветка хранителя на мосте) на общую передачу близким через хранителя, как у гостей. `on` — только если заданы
  `KEEPER_URL` и `KEEPER_SIGNAL_SECRET`, хранитель отвечал на сигнал протоколом v2 меньше суток назад
  (`state.keeper_seen`), флаг `heirs` владельца включён и есть хотя бы один подтверждённый адрес почты близкого
  (`control.heirs_ready`, LOG-38: «Старта» близкого больше нет). До `switch` передача владельца по почте не
  работает (дневник ещё на мосте) — команда об этом предупреждает. Двухфазно: сначала
  `POST /owner-legacy {"legacy": false}` — хранитель пишет `legacy=false` в KV и подтверждает ответом; только после
  подтверждения команда ставит `settings.keeper_on_drive` и `state.keeper_legacy`. Нет ответа, 404 (старый
  хранитель) или другой ответ — отказ, локально ничего не меняется. `off` — откат в обратном порядке: сначала
  локальный флаг (старый `Switch` снова работает), потом `legacy: true`; после `switch` (`owner_storage=drive`)
  отказывает. Перезапуск бота не нужен: `Switch` и сигнал читают флаг на каждом шаге;
- `switch` — `settings.owner_storage = drive` только при всех условиях: владелец перешёл на общую передачу
  (`settings.keeper_on_drive`, иначе `R_KEEPER`) и хранитель подтвердил, что старая ветка выключена (`keeper_legacy`
  от `keeper on` и последний ответ на сигнал моложе суток с `legacy=false`, иначе `R_KEEPER_LEGACY`), передача
  владельца готова (LOG-38: флаг `heirs` и подтверждённый адрес, `control.heirs_ready`, иначе `R_HEIRS`: без них после
  switch владелец остался бы без защиты — старый рубильник молчит), бот остановлен (`log-bot` не active),
  Диск подключён, успешная сверка моложе суток, после её начала в старой папке не менялись дни (`.md`), очередь `outbox`
  владельца пуста, а Sync прочитал её последние записи в `days` (`days_stale`: после switch файл дня собирается из
  `days.text`). Остановленный бот — барьер: пока он работает, запись через мост может прийти между проверками и
  рестартом и не попасть ни в сверку, ни в новую папку; при остановленном боте условия проверяются, когда в старую
  папку больше никто не пишет. Порядок: `systemctl --user stop log-bot` → `switch` → `start`;
- `unswitch` — откат: `owner_storage = bridge` без условий.
Флаг читает `box.build_box` при старте процесса: после switch/unswitch нужен (пере)запуск бота (команды его не делают).

Журнал процесса — только имя события и `type(e).__name__`; пути (даты и имена файлов) — только в выводе команды.
Токены и секрет моста не печатаются нигде.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import logging
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from .bridge import Bridge, BridgeError
from .gdrive import Drive, DriveLost

log = logging.getLogger(__name__)

READ_OPS = frozenset({"ping", "list_dir", "read_file", "changed"})
CHUNK = 4 * 1024 * 1024  # байт за один read_file (≈5,3 МБ base64 в ответе моста)
BATCH = 50
BATCH_PAUSE = 2.0  # с между пачками копии
DIR_PAUSE = 0.2  # с между папками листинга
TRIES = 3  # попыток на файл за прогон
VERIFY_TTL = 86400.0  # с: switch принимает сверку не старше суток
CLOCK_SKEW = 120.0  # с: запас на расхождение часов сервера и Google при `changed(since_ms)` после сверки
BOT_UNIT = "log-bot"
BOT_STOPPED = frozenset({"inactive", "failed"})  # ActiveState юнита, при которых бот точно не пишет
SHOW = 50  # путей на вид проблемы в отчёте
GOOGLE_MIME = "application/vnd.google-apps."
KINDS = ("missing", "extra", "size", "hash", "hash_unchecked", "not_copied", "duplicate")

OLD_BRIDGE = "Мост старый: выложи apps-script/deploy.sh (нужны list_dir и read_file)."
NO_DRIVE = "Диск владельца не подключён: отправь боту /drive и пройди экран Google."
NO_BRIDGE = "Мост не настроен: нет BRIDGE_URL или BRIDGE_SECRET."
LOST = "Диск отключён (доступ отозван или истёк): отправь боту /drive и запусти copy ещё раз — продолжит по журналу."
R_KEEPER = ("Хранитель ещё на старой папке: выложи новый хранитель и выполни python -m logbot.migrate keeper on "
            "(README, «Хранитель: выкладка владельцем»). Копия и сверка доступны.")
R_KEEPER_LEGACY = ("Хранитель не подтвердил, что старая ветка выключена: проверь выкладку хранителя и повтори "
                   "migrate keeper on. Нужен и свежий ответ на сигнал бота (migrate status: keeper_reply legacy=False).")
KEEPER_TTL = 86400.0  # с: keeper on и switch принимают ответ хранителя не старше суток
K_CONFIG = "Нет KEEPER_URL или KEEPER_SIGNAL_SECRET в .env: хранитель не настроен."
K_SEEN = ("Хранитель не отвечал на сигнал бота последние сутки: выложи keeper/deploy.sh, задай KEEPER_URL и "
          "KEEPER_SIGNAL_SECRET, перезапусти бота и дождись сигнала (migrate status: keeper_seen).")
K_FLAG = "У владельца выключено «Оставить дневник близким»: включи его в мини-приложении."
K_CONTACT = ("У владельца нет подтверждённого адреса близкого: впиши хотя бы одну почту близкого в мини-приложении и "
             "подтверди список в чате.")
K_NO_CONFIRM = ("Хранитель не подтвердил legacy={want} (нет ответа, старая версия хранителя или другой ответ). "
                "{local}")
K_ON = ("Готово: хранитель подтвердил, что старая ветка выключена, keeper_on_drive=True. Старый рубильник молчит, "
        "передачу ведёт vetka через хранителя; перезапуск не нужен. Внимание: до switch передача по почте не "
        "работает — дневник ещё на мосте, доступ к нему близким не выдать. Дальше: дождись сигнала "
        "(migrate status: keeper_reply legacy=False), потом copy, verify, switch.")
K_OFF_DRIVE = ("keeper off недоступен после migrate switch: старая ветка хранителя считала бы срок по застывшей "
               "старой папке. Сначала migrate unswitch.")
K_OFF = "Готово: старый рубильник снова работает, хранитель подтвердил legacy=True и ведёт старую ветку."
R_VERIFY = "Нет успешной сверки: запусти migrate verify."
R_HEIRS = ("Передача владельца не готова: включи «Оставить дневник близким», впиши хотя бы одну почту близкого в "
           "мини-приложении и подтверди список в чате. Без этого после switch владелец останется без защиты.")
R_STALE = "Сверка старше суток: запусти migrate verify ещё раз."
R_CHANGED = "После начала сверки в старой папке менялись дни: запусти copy и verify ещё раз."
R_RUNNING = ("Бот работает: пока он пишет через мост, запись может не попасть в новую папку. Останови его "
             "(systemctl --user stop log-bot), повтори switch, затем systemctl --user start log-bot.")
R_OUTBOX = "В очереди на Диск владельца есть задачи: дождись, пока очередь опустеет, и повтори."
R_SYNC = ("Локальная копия дней ещё не прочитала последние записи со старой папки: дождись синхронизации "
          "(до 5 минут) и повтори.")
RESTART = "Перезапусти: systemctl --user restart log-bot."
START = "Запусти бота: systemctl --user start log-bot."


async def bot_state() -> str:
    """`ActiveState` юнита бота (`systemctl --user show`); любой сбой — `unknown` (switch тогда отказывает)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "systemctl", "--user", "show", "-p", "ActiveState", "--value", BOT_UNIT,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await proc.communicate()
    except OSError:
        return "unknown"
    return out.decode(errors="replace").strip() if proc.returncode == 0 else "unknown"


class OldBridgeError(Exception):
    """Мост без операций `list_dir`/`read_file`: владелец ещё не выложил новый Code.gs."""


class ReadOnlyBridge:
    """Единственный путь migrate к мосту: только операции чтения. Записывающая операция — `PermissionError` до сети."""

    def __init__(self, bridge):
        self._bridge = bridge

    @property
    def configured(self) -> bool:
        return self._bridge.configured

    async def call(self, op: str, **params) -> dict:
        if op not in READ_OPS:
            raise PermissionError(f"bridge op {op} is not allowed in migrate")
        try:
            return await self._bridge.call(op, **params)
        except BridgeError as e:
            if "unknown op" in str(e):
                raise OldBridgeError(op) from None
            raise


def is_text(path: str, mime: str | None) -> bool:
    return path.endswith(".md") or (mime or "").startswith("text/")


def is_google(mime: str | None) -> bool:
    return (mime or "").startswith(GOOGLE_MIME)


@dataclass
class Ctx:
    """Всё, что нужно командам: `control.db`, мост на чтение, клиент Диска владельца, путь к `log.db`."""
    control: object
    bridge: ReadOnlyBridge
    drive: Drive | None
    uid: int | None
    work_dir: Path  # `.part` копии (`log-data/migrate`)
    db_path: Path
    out: Callable[[str], None] = print
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    pause: float = 1.0  # множитель пауз (тесты — 0)
    bot_state: Callable[[], Awaitable[str]] = bot_state  # ActiveState юнита бота (тесты — подставной)
    # этап 7: POST хранителю (`heirs.keeper_post` с KEEPER_URL и секретом); None — хранитель не настроен
    keeper: Callable[[str, dict], Awaitable[tuple[int, object]]] | None = None

    def connected(self) -> bool:
        return self.drive is not None and self.drive.configured


@dataclass
class Item:
    path: str
    size: int
    mime: str
    modified_ms: int
    md5: str | None = None
    md5_err: bool = False


@dataclass
class Listing:
    files: dict[str, Item] = field(default_factory=dict)
    duplicates: set[str] = field(default_factory=set)


async def walk(ctx: Ctx) -> Listing:
    """Дерево старой папки обходом в ширину: по одной папке за вызов `list_dir`, пауза между папками."""
    out = Listing()
    todo = [""]
    while todo:
        folder = todo.pop(0)
        r = await ctx.bridge.call("list_dir", path=folder)
        if not r.get("exists", True):
            continue
        prefix = folder + "/" if folder else ""
        for f in r.get("files") or []:
            path = prefix + str(f["name"])
            if path in out.files:
                out.duplicates.add(path)
                continue
            out.files[path] = Item(path, int(f.get("size") or 0), str(f.get("mime") or ""),
                                   int(f.get("modified_ms") or 0), f.get("md5"), bool(f.get("md5_err")))
        todo.extend(prefix + str(name) for name in r.get("folders") or [])
        await ctx.sleep(DIR_PAUSE * ctx.pause)
    return out


async def _read_chunks(ctx: Ctx, path: str, size: int, sink: Callable[[bytes], Awaitable[None]]) -> int:
    """`read_file` кусками `CHUNK` → `sink`. → прочитано байт. Файла нет — `BridgeError`."""
    offset = 0
    while offset < size or offset == 0:
        r = await ctx.bridge.call("read_file", path=path, offset=offset, length=CHUNK)
        if not r.get("exists"):
            raise BridgeError("read_file: gone")
        data = base64.b64decode(r.get("data") or "")
        if not data:
            break
        await sink(data)
        offset += len(data)
        size = int(r.get("size") or size)
    return offset


async def stream_md5(ctx: Ctx, path: str, size: int) -> str:
    """md5 файла старой папки потоком (только память куска, на диск ничего не пишется)."""
    h = hashlib.md5()

    async def sink(data: bytes) -> None:
        h.update(data)
    n = await _read_chunks(ctx, path, size, sink)
    if n != size:
        raise BridgeError("read_file: size")
    return h.hexdigest()


# --- copy -----------------------------------------------------------------------------------------------------
async def _copy_one(ctx: Ctx, row) -> bool:
    """Один файл: старая папка → `.part` → новая папка. → скопирован ли (журнал `done`)."""
    part = ctx.work_dir / f"{row['n']}.part"
    h = hashlib.md5()
    f = await asyncio.to_thread(open, part, "wb")
    try:
        async def sink(data: bytes) -> None:
            h.update(data)
            await asyncio.to_thread(f.write, data)
        n = await _read_chunks(ctx, row["path"], int(row["size"] or 0), sink)
    finally:
        f.close()
    try:
        if n != int(row["size"] or 0):
            raise BridgeError("read_file: size")
        md5 = h.hexdigest()
        mime = row["mime"] or "application/octet-stream"
        await ctx.drive.put_file(row["path"], mime, part, overwrite=True, expect_md5=md5)
        meta = await ctx.drive.meta(row["path"])
        if meta is None or meta["md5"] != md5 or meta["size"] != n:
            raise BridgeError("put_file: md5")
        return ctx.control.migrate_done(row["path"], meta["id"], md5)
    finally:
        await asyncio.to_thread(part.unlink, missing_ok=True)


async def copy(ctx: Ctx, batch: int = BATCH, max_files: int | None = None) -> int:
    if not ctx.bridge.configured:
        ctx.out(NO_BRIDGE)
        return 2
    if not ctx.connected():
        ctx.out(NO_DRIVE)
        return 2
    try:
        listing = await walk(ctx)
    except OldBridgeError:
        ctx.out(OLD_BRIDGE)
        return 2
    except BridgeError as e:
        log.warning("migrate: list: %s", type(e).__name__)
        ctx.out(f"Листинг старой папки не удался ({e}). Запусти copy ещё раз.")
        return 1
    before = ctx.control.migrate_counts().get("done", 0)
    for item in listing.files.values():
        ctx.control.migrate_list(item.path, item.mime, item.size, item.md5, item.modified_ms, is_google(item.mime))
    ctx.control.migrate_prune(set(listing.files))
    ctx.control.set_state("migrate_listed_at", ctx.clock())
    ctx.control.migrate_retry_failed()
    await asyncio.to_thread(ctx.work_dir.mkdir, parents=True, exist_ok=True)
    copied = done_now = 0
    lost = False
    while not lost and (max_files is None or copied < max_files):
        limit = batch if max_files is None else min(batch, max_files - copied)
        rows = ctx.control.migrate_todo(limit, TRIES)
        if not rows:
            break
        for row in rows:
            try:
                if await _copy_one(ctx, row):
                    done_now += 1
            except DriveLost:
                lost = True
                break
            except OldBridgeError:
                ctx.out(OLD_BRIDGE)
                return 2
            except (BridgeError, OSError) as e:
                log.warning("migrate: copy: %s", type(e).__name__)
                ctx.control.migrate_fail(row["path"])
                ctx.out(f"сбой: {row['path']} ({type(e).__name__})")
            copied += 1
        await ctx.sleep(BATCH_PAUSE * ctx.pause)
    counts = ctx.control.migrate_counts()
    failed = counts.get("failed", 0)
    ctx.out(f"скопировано {done_now}, уже было {before}, пропущено {counts.get('skipped', 0)} (файлы Google), "
            f"сбоев {failed}, ждут копии {counts.get('listed', 0)}")
    if listing.duplicates:
        ctx.out(f"одинаковые имена в одной папке ({len(listing.duplicates)}): скопирован один файл из каждой пары, "
                "переименуй их в старой папке и запусти copy ещё раз")
    if lost:
        ctx.out(LOST)
    log.info("migrate: copy finished")
    return 0 if not failed and not lost else 1


# --- verify ---------------------------------------------------------------------------------------------------
def _limited(paths: list[str]) -> list[str]:
    paths = sorted(paths)
    return paths[:SHOW] + ([f"и ещё {len(paths) - SHOW}"] if len(paths) > SHOW else [])


async def verify(ctx: Ctx) -> int:
    # Метка сверки — до обхода: switch ищет изменения старой папки с этого момента, и правка, сделанная, пока шёл
    # обход, не проскочит между листингом и меткой.
    started = ctx.clock()
    if not ctx.bridge.configured:
        ctx.out(NO_BRIDGE)
        return 2
    if not ctx.connected():
        ctx.out(NO_DRIVE)
        return 2
    try:
        old = await walk(ctx)
    except OldBridgeError:
        ctx.out(OLD_BRIDGE)
        return 2
    try:
        new = await ctx.drive.listing()
    except DriveLost:
        ctx.out(LOST)
        return 1
    journal = {r["path"]: r for r in ctx.control.migrate_rows()}
    problems: dict[str, list[str]] = {k: [] for k in KINDS}
    skipped = 0
    old_bytes = md_n = media_n = 0
    dup_new = [p for p, v in new.items() if len(v) > 1]
    for path, item in old.files.items():
        if is_google(item.mime):
            skipped += 1
            continue
        old_bytes += item.size
        text = is_text(path, item.mime)
        md_n += path.endswith(".md")
        media_n += not text
        row = journal.get(path)
        if row is None or row["state"] != "done":
            problems["not_copied"].append(path)
        if path not in new:
            problems["missing"].append(path)
            continue
        size, md5_new = new[path][0]
        if size != item.size:
            problems["size"].append(path)
            continue
        if text:
            md5_old = item.md5
            if md5_old is None:
                try:
                    md5_old = await stream_md5(ctx, path, item.size)
                except (BridgeError, OSError) as e:
                    log.warning("migrate: verify hash: %s", type(e).__name__)
                    md5_old = None
            if md5_old is None:
                problems["hash_unchecked"].append(path)
            elif md5_old != md5_new:
                problems["hash"].append(path)
        elif row is not None and row["state"] == "done" and row["md5"] != md5_new:
            problems["hash"].append(path)
    old_paths = {p for p, i in old.files.items() if not is_google(i.mime)}
    problems["extra"] = [p for p in new if p not in old_paths]
    problems["duplicate"] = sorted(set(old.duplicates) | set(dup_new))  # одинаковые имена в одной папке, любая сторона
    ok = not any(problems.values())
    counts = {"old_files": len(old_paths), "old_bytes": old_bytes, "new_files": sum(len(v) for v in new.values()),
              "new_bytes": sum(s for v in new.values() for s, _ in v), "md": md_n, "media": media_n,
              "skipped_google": skipped}
    report = {"ok": ok, "at": started, "counts": counts,
              "problems": {k: {"n": len(v), "paths": _limited(v)} for k, v in problems.items() if v}}
    ctx.control.set_state("migrate_verify", report)
    ctx.out(f"старая папка: {counts['old_files']} файлов, {counts['old_bytes']} байт (.md {md_n}, прочие {media_n}); "
            f"новая: {counts['new_files']} файлов, {counts['new_bytes']} байт")
    if skipped:
        ctx.out(f"пропущены: {skipped} (файлы Google, байтами не копируются — перенеси их руками)")
    for kind, data in report["problems"].items():
        ctx.out(f"{kind}: {data['n']}")
        for p in data["paths"]:
            ctx.out(f"  {p}")
    ctx.out("Сверка пройдена." if ok else "Сверка не пройдена.")
    log.info("migrate: verify %s", "ok" if ok else "failed")
    return 0 if ok else 1


# --- switch / unswitch / status -------------------------------------------------------------------------------
def outbox_open(db_path: Path) -> int:
    """Незавершённые задачи очереди владельца; `log.db` открывается только на чтение."""
    if not db_path.exists():
        return 0
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        return conn.execute("SELECT count(*) FROM jobs WHERE done_at IS NULL").fetchone()[0]
    finally:
        conn.close()


def days_stale(db_path: Path) -> bool:
    """Копия дней (`days`) отстаёт от старой папки: последняя запись очереди позже последнего Sync или Sync отложил
    дни. После switch файл дня на Диске собирается из `days.text` (`outbox.owner_day_text`), поэтому отставшая копия
    потеряла бы в нём блок. `log.db` открывается только на чтение."""
    if not db_path.exists():
        return False
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        state = dict(conn.execute("SELECT key, value FROM state WHERE key IN ('last_sync', 'sync_pending_days')"))
        done = conn.execute("SELECT max(done_at) FROM jobs WHERE kind IN ('append', 'patch_entry')").fetchone()[0]
    finally:
        conn.close()
    if json.loads(state.get("sync_pending_days") or "[]"):
        return True
    last_sync = json.loads(state["last_sync"]) if "last_sync" in state else None
    return done is not None and (last_sync is None or float(last_sync) < float(done))


async def switch(ctx: Ctx) -> int:
    def refuse(text: str) -> int:
        ctx.out(text)
        log.info("migrate: switch refused")
        return 3

    if not ctx.control.get_setting("keeper_on_drive", False):
        return refuse(R_KEEPER)
    if not keeper_confirmed(ctx):
        return refuse(R_KEEPER_LEGACY)
    if ctx.uid is None or not ctx.control.heirs_ready(ctx.uid):
        return refuse(R_HEIRS)
    if await ctx.bot_state() not in BOT_STOPPED:
        return refuse(R_RUNNING)
    if not ctx.connected():
        return refuse(NO_DRIVE)
    last = ctx.control.get_state("migrate_verify") or {}
    if not last.get("ok"):
        return refuse(R_VERIFY)
    if ctx.clock() - float(last.get("at") or 0) > VERIFY_TTL:
        return refuse(R_STALE)
    if not ctx.bridge.configured:
        return refuse(NO_BRIDGE)
    r = await ctx.bridge.call("changed", since_ms=int((float(last["at"]) - CLOCK_SKEW) * 1000))
    if r.get("files"):
        return refuse(R_CHANGED)
    if await asyncio.to_thread(outbox_open, ctx.db_path):
        return refuse(R_OUTBOX)
    if await asyncio.to_thread(days_stale, ctx.db_path):
        return refuse(R_SYNC)
    ctx.control.set_setting("owner_storage", "drive")
    if await ctx.bot_state() not in BOT_STOPPED:  # бот запустили, пока шли проверки: он уже на мосте — откат флага
        ctx.control.set_setting("owner_storage", "bridge")
        return refuse(R_RUNNING)
    ctx.out(f"Переключено: записи владельца пойдут в папку vetka. {START} "
            "Откат: python -m logbot.migrate unswitch")
    log.info("migrate: switched")
    return 0


def keeper_confirmed(ctx: Ctx) -> bool:
    """Хранитель подтвердил `legacy=false`: ответом на `keeper on` и последним ответом на сигнал (не старше суток).
    Сети нет: switch и так требует остановленного бота, проверка читает сохранённые ответы."""
    confirm = ctx.control.get_state("keeper_legacy") or {}
    reply = ctx.control.get_state("keeper_reply") or {}
    at = reply.get("at")
    return (confirm.get("legacy") is False and reply.get("legacy") is False and isinstance(at, (int, float))
            and ctx.clock() - at <= KEEPER_TTL)


async def _owner_legacy(ctx: Ctx, legacy: bool) -> bool:
    """`POST /owner-legacy` → хранитель ответил `{ok, legacy}` с тем же значением."""
    try:
        status, data = await ctx.keeper("/owner-legacy", {"legacy": legacy})
    except Exception as e:
        log.info("migrate: keeper: %s", type(e).__name__)
        return False
    return status == 200 and isinstance(data, dict) and data.get("ok") is True and data.get("legacy") is legacy


async def keeper(ctx: Ctx, mode: str) -> int:
    """`keeper on|off`: двухфазный переход владельца на общую передачу (см. докстринг модуля)."""
    control = ctx.control

    def refuse(text: str) -> int:
        ctx.out(text)
        log.info("migrate: keeper %s refused", mode)
        return 3

    if ctx.keeper is None:
        return refuse(K_CONFIG)
    if mode == "off":
        if control.get_setting("owner_storage", "bridge") == "drive":
            return refuse(K_OFF_DRIVE)
        control.set_setting("keeper_on_drive", False)  # сначала локально: старый Switch снова защищает
        if not await _owner_legacy(ctx, True):
            return refuse(K_NO_CONFIRM.format(want="true", local="Локально старый рубильник уже включён; "
                                                                  "повтори keeper off, когда хранитель ответит."))
        control.set_state("keeper_legacy", {"legacy": True, "at": ctx.clock()})
        ctx.out(K_OFF)
        log.info("migrate: keeper off")
        return 0
    seen = control.get_state("keeper_seen")
    if not isinstance(seen, (int, float)) or ctx.clock() - seen > KEEPER_TTL:
        return refuse(K_SEEN)
    if ctx.uid is None or not control.feature(ctx.uid, "heirs"):
        return refuse(K_FLAG)
    if not control.heirs_ready(ctx.uid):
        return refuse(K_CONTACT)
    if not await _owner_legacy(ctx, False):  # фаза 1: хранитель выключает старую ветку и подтверждает
        return refuse(K_NO_CONFIRM.format(want="false", local="Локально ничего не изменено."))
    control.set_setting("keeper_on_drive", True)  # фаза 2: только после подтверждения
    control.set_state("keeper_legacy", {"legacy": False, "at": ctx.clock()})
    ctx.out(K_ON)
    log.info("migrate: keeper on")
    return 0


async def unswitch(ctx: Ctx) -> int:
    ctx.control.set_setting("owner_storage", "bridge")
    ctx.out(f"Записи владельца снова идут в старую папку через мост. {RESTART} Записи, сделанные на новом Диске "
            "после switch, в старую папку сами не попадут.")
    log.info("migrate: unswitched")
    return 0


async def status(ctx: Ctx) -> int:
    counts = ctx.control.migrate_counts()
    last = ctx.control.get_state("migrate_verify")
    ctx.out(f"Диск владельца: {'подключён' if ctx.connected() else 'не подключён'}")
    ctx.out("журнал копии: " + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "пуст"))
    if last:
        n = {k: v["n"] for k, v in (last.get("problems") or {}).items()}
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(last.get("at") or 0)))
        ctx.out(f"последняя сверка: {'пройдена' if last.get('ok') else 'не пройдена'} ({when})"
                + (f", проблемы {json.dumps(n, ensure_ascii=False)}" if n else ""))
    else:
        ctx.out("сверки ещё не было")
    ctx.out(f"owner_storage={ctx.control.get_setting('owner_storage', 'bridge')}, "
            f"keeper_on_drive={bool(ctx.control.get_setting('keeper_on_drive', False))}")
    seen = ctx.control.get_state("keeper_seen")
    reply = ctx.control.get_state("keeper_reply") or {}
    confirm = ctx.control.get_state("keeper_legacy") or {}

    def when(ts) -> str:
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(float(ts))) if isinstance(ts, (int, float)) else "нет"

    ctx.out(f"keeper_seen={when(seen)}, keeper_reply legacy={reply.get('legacy')}, "
            f"keeper_legacy={confirm.get('legacy')} ({when(confirm.get('at'))})")
    return 0


# --- запуск ---------------------------------------------------------------------------------------------------
async def _main(argv: list[str]) -> int:
    import aiohttp

    from . import gdrive
    from .config import load_config
    from .control import Control

    p = argparse.ArgumentParser(prog="python -m logbot.migrate",
                                description="Перенос архива владельца и переход на хранителя (LOG-26 этапы 5, 7)")
    p.add_argument("command", choices=("status", "copy", "verify", "switch", "unswitch", "keeper"))
    p.add_argument("mode", nargs="?", choices=("on", "off"), help="для keeper: on | off")
    p.add_argument("--batch", type=int, default=BATCH)
    p.add_argument("--max-files", type=int, default=None)
    args = p.parse_args(argv)
    cfg = load_config()
    control = Control(cfg.data_dir / "control.db")
    try:
        async with aiohttp.ClientSession() as session:
            uid = control.owner_uid()
            drive = None
            if uid is not None and cfg.google_client_id and cfg.google_client_secret:
                try:
                    tokens = gdrive.Tokens(cfg, session, control, await gdrive.load_key(cfg))
                except ValueError as e:
                    print(f"Ключ Диска не подходит ({type(e).__name__}).")
                    return 2
                drive = Drive(session, tokens, uid, day_text=_no_day_text)
            post = None
            if cfg.keeper_url and cfg.keeper_signal_secret:
                from .heirs import keeper_post

                async def post(path: str, body: dict):
                    return await keeper_post(session, cfg.keeper_url, cfg.keeper_signal_secret, path, body)
            ctx = Ctx(control, ReadOnlyBridge(Bridge(session, cfg.bridge_url, cfg.bridge_secret)), drive, uid,
                      cfg.data_dir / "migrate", cfg.db_path, keeper=post)
            if args.command == "keeper":
                if args.mode is None:
                    p.error("keeper: нужно on или off")
                return await keeper(ctx, args.mode)
            cmd = {"status": status, "verify": verify, "switch": switch, "unswitch": unswitch}.get(args.command)
            if cmd is not None:
                return await cmd(ctx)
            return await copy(ctx, max(1, args.batch), args.max_files)
    finally:
        control.close()


def _no_day_text(day: str) -> str:
    raise RuntimeError("migrate does not write day files")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    sys.exit(asyncio.run(_main(sys.argv[1:])))


if __name__ == "__main__":
    main()
