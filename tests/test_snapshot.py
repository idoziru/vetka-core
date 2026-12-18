"""LOG-26 этап 13: снимки защищённой машины — круг снимок→восстановление с базами в WAL, порча шифротекста,
опасные пути в tar, перенос с прежнего сервера без `*.key`, аренда и ротация."""

import io
import json
import sqlite3
import tarfile

import pytest

from logbot import snapshot as snap

from fakes import run
from teefake import PUBLIC_PEM, MemStore


def _wal_db(path, rows):
    c = sqlite3.connect(path)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA wal_autocheckpoint=0")
    c.execute("CREATE TABLE t(k TEXT PRIMARY KEY, v TEXT)")
    c.executemany("INSERT INTO t VALUES(?, ?)", [(f"k{i}", "v" * 50) for i in range(rows)])
    c.commit()
    return c  # открыто: записи лежат в -wal, файл базы без них


def _state(root):
    data = root / "data"
    (data / "users" / "ab").mkdir(parents=True)
    (data / "users" / "ab" / "note.txt").write_text("заметка")
    (data / "drive.key").write_text("00" * 32)
    (data / "feedback-tmp").mkdir()
    (data / "feedback-tmp" / "voice.ogg").write_bytes(b"x")
    (data / "selftest").mkdir()  # LOG-76: мир проверочного человека
    (data / "selftest" / "control.db").write_bytes(b"x")
    con = _wal_db(data / "log.db", 300)
    (root / "caddy").mkdir()
    (root / "caddy" / "cert.pem").write_text("cert")
    return con


def test_roundtrip_wal_db(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    con = _state(src)
    assert (src / "data" / "log.db-wal").stat().st_size > 0
    store = MemStore()

    async def go():
        s = snap.Snapshots(store)
        name = await s.save(src)
        assert await s.restore(dst) == "snapshot"
        return name

    name = run(go())
    con.close()
    assert json.loads(store.objects[snap.LATEST][0])["object"] == name
    assert store.objects[name][0].startswith(snap.MAGIC) and b"v" * 50 not in store.objects[name][0]
    c = sqlite3.connect(dst / "data" / "log.db")
    assert c.execute("SELECT count(*) FROM t").fetchone()[0] == 300
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    c.close()
    assert (dst / "data" / "users" / "ab" / "note.txt").read_text() == "заметка"
    assert (dst / "data" / "drive.key").exists()  # ключи живут только в снимках (Д6)
    assert (dst / "caddy" / "cert.pem").exists()
    assert not (dst / "data" / "selftest").exists()
    assert not (dst / "data" / "feedback-tmp").exists() and not (dst / "data" / "log.db-wal").exists()


def test_corrupt_ciphertext_refused(tmp_path):
    _state(tmp_path / "src").close()
    store = MemStore()

    async def go():
        s = snap.Snapshots(store)
        name = await s.save(tmp_path / "src")
        blob, gen = store.objects[name]
        store.objects[name] = (blob[:-5] + bytes(5), gen)
        await s.restore(tmp_path / "dst")

    with pytest.raises(snap.SnapshotError, match="испорчен"):
        run(go())


def _tar(add) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        add(t)
    return buf.getvalue()


def _file(t, name, data=b"x"):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    t.addfile(info, io.BytesIO(data))


def _link(t, name, target, kind=tarfile.SYMTYPE):
    info = tarfile.TarInfo(name)
    info.type, info.linkname = kind, target
    t.addfile(info)


@pytest.mark.parametrize("add", [
    lambda t: _file(t, "../escape.txt"),
    lambda t: _file(t, "data/../../escape.txt"),
    lambda t: _file(t, "/abs.txt"),
    lambda t: _link(t, "data/link", "/etc/passwd"),
    lambda t: _link(t, "data/hard", "data/x", tarfile.LNKTYPE),
])
def test_unsafe_tar_refused(tmp_path, add):
    with pytest.raises(snap.SnapshotError):
        snap.unpack(_tar(add), tmp_path / "out")
    assert not (tmp_path / "escape.txt").exists()


def test_broken_db_refused(tmp_path):
    blob = _tar(lambda t: _file(t, "data/log.db", b"SQLite format 3\x00" + b"\xff" * 200))
    with pytest.raises(snap.SnapshotError, match="integrity_check"):
        snap.unpack(blob, tmp_path / "out")


def test_import_without_keys(tmp_path):
    do = tmp_path / "log-data"
    do.mkdir()
    (do / "metrics.key").write_text("k")
    (do / "admin.key").write_text("k")
    c = sqlite3.connect(do / "control.db")
    c.execute("CREATE TABLE x(a)")
    c.commit()
    c.close()
    store = MemStore()
    store.objects[snap.IMPORT] = (snap.seal_for_import(snap.pack(do), PUBLIC_PEM), 1)

    async def go():
        s = snap.Snapshots(store)
        mode = await s.restore(tmp_path / "state")
        await s.save(tmp_path / "state")  # первый снимок удаляет копию переноса
        return mode

    assert run(go()) == "import"
    data = tmp_path / "state" / "data"
    assert (data / "control.db").exists() and not list(data.glob("*.key"))
    assert snap.IMPORT not in store.objects


def test_pack_can_drop_keys(tmp_path):
    (tmp_path / "a.key").write_text("k")
    (tmp_path / "b.txt").write_text("b")
    with tarfile.open(fileobj=io.BytesIO(snap.pack(tmp_path, drop_keys=True))) as t:
        assert t.getnames() == ["b.txt"]


def test_rotation_keeps_last(tmp_path):
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "f").write_text("1")
    store = MemStore()
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 12, 13, tzinfo=timezone.utc)
    ticks = iter(range(100))

    async def go():
        s = snap.Snapshots(store, keep=3, now=lambda: t0 + timedelta(minutes=next(ticks)))
        names = [await s.save(tmp_path / "s") for _ in range(5)]
        return names

    names = run(go())
    kept = sorted(n for n in store.objects if n.endswith(".enc"))
    assert kept == names[-3:]
    assert json.loads(store.objects[snap.LATEST][0])["object"] == names[-1]


def test_lease_second_copy_waits_and_stale_taken(tmp_path):
    store = MemStore()
    now = [1000.0]
    clock = lambda: now[0]  # noqa: E731

    async def sleep(s):
        now[0] += s

    async def go():
        a = snap.Lease(store, ttl=180, clock=clock, sleep=sleep)
        b = snap.Lease(store, ttl=180, clock=clock, sleep=sleep)
        await a.acquire()
        with pytest.raises(snap.LeaseBusy):
            await b.acquire(wait=0)
        await b.acquire(wait=400)  # ждёт срока чужой аренды и перехватывает устаревшую
        assert json.loads(store.objects[snap.LEASE][0])["holder"] == b.holder
        with pytest.raises(snap.LeaseLost):
            await a.renew()
        await b.renew()

    run(go())
