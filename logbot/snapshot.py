"""Зашифрованные снимки данных защищённой машины (LOG-26 этап 13): упаковка, шифрование, восстановление, аренда.

Постоянного диска у машины нет: данные живут в tmpfs, а долговременно — снимками в бакете ключевого проекта.
Снимок — tar.gz каталога состояния (базы SQLite копируются через backup API, WAL-файлы не берутся), зашифрованный
AES-256-GCM случайным ключом (DEK) на каждый снимок; DEK обёрнут ключом Cloud KMS `snapshot`. Расшифровать снимок
может только машина с разрешённым отпечатком (права на KMS выдаются по аттестации, `tee.py`).

Формат объекта: `MAGIC (8 байт) | длина обёрнутого DEK (4 байта, big-endian) | обёрнутый DEK | nonce (12) |
шифротекст с тегом`; MAGIC — ещё и associated data AES-GCM. Однократный перенос с прежнего сервера — тот же формат
с MAGIC `VETKA-I1`, DEK обёрнут открытым ключом KMS `import` (RSA-OAEP-3072-SHA256), без файлов `*.key`.

Распаковка безопасна: только обычные файлы и каталоги, без абсолютных путей, `..`, ссылок и устройств; после
распаковки каждая база проходит `PRAGMA integrity_check`.

Аренда (`Lease`): объект `lease.json` с `ifGenerationMatch` — вторая копия машины не стартует, пока аренда свежая.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import secrets
import shutil
import sqlite3
import struct
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .tee import Conflict

log = logging.getLogger("logbot.snapshot")

MAGIC = b"VETKA-S1"
MAGIC_IMPORT = b"VETKA-I1"
PREFIX = "snapshots/"
LATEST = "snapshots/latest.json"
IMPORT = "import/log-data.enc"
LEASE = "lease.json"
KEEP = 48  # 4 часа снимков при интервале 5 минут; удалённые версии бакет держит ещё 7 дней (lifecycle)
SKIP_DIRS = {"feedback-tmp", "import-tmp", "selftest"}  # временное: голос отзывов, архивы импорта (LOG-48), проверка (LOG-76)
SKIP_SUFFIXES = (".db-wal", ".db-shm", ".db-journal")


class SnapshotError(RuntimeError):
    """Снимок не собрать, не расшифровать или не распаковать. Текст — без содержимого данных."""


# --- упаковка -----------------------------------------------------------------------------------------------------

def _files(root: Path, drop_keys: bool) -> list[Path]:
    out = []
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts) or p.is_symlink() or not p.is_file():
            continue
        if p.name.endswith(SKIP_SUFFIXES) or (drop_keys and p.suffix == ".key"):
            continue
        out.append(p)
    return out


def pack(root: Path, drop_keys: bool = False) -> bytes:
    """tar.gz каталога: базы `*.db` — копией через `Connection.backup` (целостна при работающем боте)."""
    buf = io.BytesIO()
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for p in _files(root, drop_keys):
            rel = p.relative_to(root).as_posix()
            src = p
            if p.suffix == ".db":
                src = Path(tmp) / "copy.db"
                src.unlink(missing_ok=True)
                a, b = sqlite3.connect(p), sqlite3.connect(src)
                try:
                    a.backup(b)
                finally:
                    b.close()
                    a.close()
            info = tar.gettarinfo(str(src), arcname=rel)
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mode = 0o600
            with open(src, "rb") as f:
                tar.addfile(info, f)
    return buf.getvalue()


def _check_member(m: tarfile.TarInfo) -> None:
    name = PurePosixPath(m.name)
    if name.is_absolute() or ".." in name.parts or not m.name or m.name.startswith("/"):
        raise SnapshotError("недопустимый путь в снимке")
    if not (m.isfile() or m.isdir()):
        raise SnapshotError("в снимке ссылка или устройство")


def unpack(blob: bytes, dest: Path, drop_keys: bool = False) -> int:
    """Распаковка tar (tar.gz) в `dest` после проверки всех путей; базы проверяются `integrity_check`. → число файлов."""
    dest.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:*") as tar:
            members = tar.getmembers()
            for m in members:
                _check_member(m)
            keep = [m for m in members if not (drop_keys and m.isfile() and m.name.endswith(".key"))]
            tar.extractall(dest, members=keep, filter="data")
    except (tarfile.TarError, OSError, EOFError) as e:
        raise SnapshotError(f"снимок не распаковать: {type(e).__name__}") from None
    for db in dest.rglob("*.db"):
        con = sqlite3.connect(db)
        try:
            ok = con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        except sqlite3.DatabaseError:
            ok = False
        finally:
            con.close()
        if not ok:
            raise SnapshotError("база не прошла integrity_check")  # без пути: в нём псевдоним каталога человека
    return sum(1 for m in keep if m.isfile())


# --- шифрование ---------------------------------------------------------------------------------------------------

def _frame(magic: bytes, wrapped: bytes, nonce: bytes, ct: bytes) -> bytes:
    return magic + struct.pack(">I", len(wrapped)) + wrapped + nonce + ct


def _unframe(blob: bytes, magic: bytes) -> tuple[bytes, bytes, bytes]:
    if not blob.startswith(magic) or len(blob) < len(magic) + 4:
        raise SnapshotError("не снимок vetka")
    n = struct.unpack(">I", blob[len(magic):len(magic) + 4])[0]
    start = len(magic) + 4
    wrapped, nonce, ct = blob[start:start + n], blob[start + n:start + n + 12], blob[start + n + 12:]
    if len(wrapped) != n or len(nonce) != 12 or len(ct) < 16:
        raise SnapshotError("снимок обрезан")
    return wrapped, nonce, ct


async def seal(plain: bytes, wrap) -> bytes:
    """AES-256-GCM случайным DEK; DEK оборачивает `wrap` (KMS `snapshot`)."""
    dek, nonce = AESGCM.generate_key(256), os.urandom(12)
    ct = AESGCM(dek).encrypt(nonce, plain, MAGIC)
    return _frame(MAGIC, await wrap(dek), nonce, ct)


async def open_sealed(blob: bytes, unwrap, magic: bytes = MAGIC) -> bytes:
    wrapped, nonce, ct = _unframe(blob, magic)
    dek = await unwrap(wrapped)
    try:
        return AESGCM(dek).decrypt(nonce, ct, magic)
    except Exception:  # InvalidTag и неверная длина ключа — одинаково «испорчен»
        raise SnapshotError("снимок испорчен или ключ не тот") from None


def seal_for_import(plain: bytes, public_pem: bytes) -> bytes:
    """Перенос с прежнего сервера: DEK обёрнут открытым ключом KMS `import` (RSA-OAEP-3072-SHA256)."""
    pub = serialization.load_pem_public_key(public_pem)
    dek, nonce = AESGCM.generate_key(256), os.urandom(12)
    wrapped = pub.encrypt(dek, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    return _frame(MAGIC_IMPORT, wrapped, nonce, AESGCM(dek).encrypt(nonce, plain, MAGIC_IMPORT))


# --- аренда -------------------------------------------------------------------------------------------------------

class LeaseBusy(RuntimeError):
    """Аренду держит другая копия машины, и она не истекла за отведённое время."""


class LeaseLost(RuntimeError):
    """Аренду перехватили: эта копия больше не единственная и должна остановиться без снимка."""


class Lease:
    def __init__(self, store, ttl: float = 180, clock=time.time, sleep=asyncio.sleep):
        self.store = store  # tee.Google или заглушка: get/put
        self.ttl = ttl
        self.clock = clock
        self.sleep = sleep
        self.holder = secrets.token_hex(8)
        self.generation: int | None = None

    def _body(self, expires: float) -> bytes:
        return json.dumps({"holder": self.holder, "expires": expires}).encode()

    async def acquire(self, wait: float = 240) -> None:
        deadline = self.clock() + wait
        while True:
            got = await self.store.get(LEASE)
            gen, holder, expires = 0, "", 0.0
            if got is not None:
                raw, gen = got
                try:
                    cur = json.loads(raw)
                    holder, expires = str(cur.get("holder", "")), float(cur.get("expires", 0))
                except (ValueError, TypeError, AttributeError):
                    pass
            if got is None or holder == self.holder or expires <= self.clock():
                try:
                    self.generation = await self.store.put(LEASE, self._body(self.clock() + self.ttl), gen)
                    return
                except Conflict:
                    continue  # кто-то успел раньше — перечитать
            if self.clock() >= deadline:
                raise LeaseBusy("аренда занята другой копией")
            await self.sleep(min(10.0, max(1.0, expires - self.clock())))

    async def renew(self) -> None:
        try:
            self.generation = await self.store.put(LEASE, self._body(self.clock() + self.ttl), self.generation)
        except Conflict:
            raise LeaseLost("аренду перехватили") from None

    async def release(self) -> None:
        try:
            await self.store.put(LEASE, json.dumps({"holder": "", "expires": 0}).encode(), self.generation)
        except Conflict:
            pass


# --- снимки в бакете ----------------------------------------------------------------------------------------------

class Snapshots:
    def __init__(self, store, keep: int = KEEP, now=lambda: datetime.now(timezone.utc)):
        self.store = store  # tee.Google или заглушка: get/put/delete/list/wrap/unwrap/unwrap_import
        self.keep = keep
        self.now = now
        self.saved = 0

    async def save(self, root: Path) -> str:
        """Снимок каталога → `snapshots/<время>.enc` → `latest.json`; старые сверх `keep` удаляются."""
        plain = await asyncio.to_thread(pack, root)
        blob = await seal(plain, self.store.wrap)
        name = f"{PREFIX}{self.now().strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}.enc"
        await self.store.put(name, blob)
        got = await self.store.get(LATEST)
        await self.store.put(LATEST, json.dumps({"object": name}).encode(), got[1] if got else 0)
        self.saved += 1
        if self.saved == 1:
            for obj in await self.store.list("import/"):  # перенос выполнен: копия прежнего сервера больше не нужна
                await self.store.delete(obj)
        old = [o for o in await self.store.list(PREFIX) if o.endswith(".enc") and o != name]
        for obj in old[:max(0, len(old) - (self.keep - 1))]:
            await self.store.delete(obj)
        log.info("snapshot: saved, %d KiB", len(blob) // 1024)
        return name

    async def restore(self, root: Path, data_subdir: str = "data") -> str:
        """Последний снимок в `root`; если снимков нет — однократный перенос в `root/data_subdir` без `*.key`.
        → «snapshot», «import» или «empty»."""
        got = await self.store.get(LATEST)
        if got is not None:
            name = json.loads(got[0])["object"]
            obj = await self.store.get(name)
            if obj is None:
                raise SnapshotError("latest.json указывает на пропавший снимок")
            plain = await open_sealed(obj[0], self.store.unwrap)
            n = await asyncio.to_thread(unpack, plain, root)
            log.info("restore: snapshot, %d files", n)
            return "snapshot"
        obj = await self.store.get(IMPORT)
        if obj is not None:
            plain = await open_sealed(obj[0], self.store.unwrap_import, MAGIC_IMPORT)
            n = await asyncio.to_thread(unpack, plain, root / data_subdir, True)
            log.info("restore: import, %d files", n)
            return "import"
        log.info("restore: empty")
        return "empty"


def wipe(root: Path) -> None:
    """Очистить каталог состояния перед восстановлением (после неудачной попытки в том же контейнере)."""
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
