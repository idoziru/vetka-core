"""LOG-48: импорт папки архивом на странице vetka — вложенные папки любой глубины, своя папка vetka пропускается,
повтор без дублей, zip-бомба и пределы, неверный, чужой, просроченный и повторный токен, Origin, размер тела и
потоковое чтение, архив не остаётся на диске и не попадает в снимок, разбор по одному файлу, кнопка мини-приложения."""

from __future__ import annotations

import io
import json
import tarfile
import zipfile
from datetime import datetime, timezone

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from logbot import importer, snapshot
from logbot.importer import Links, ZipPages
from fakes import run
from test_importer import B, Env, make_docx, make_zip

ROUTE = importer.ZIP_ROUTE


class ZipEnv:
    def __init__(self, cfg, tmp_path):
        self.cfg = cfg
        self.e = Env(cfg, tmp_path)
        self.zl = Links.for_zip(b"m" * 32, cfg.public_base)
        self.e.imp.zip_links = self.zl
        self.pages = ZipPages(cfg, self.zl, lambda uid: self.e.imp if uid == cfg.owner_id else None,
                              clock=self.e.clock)
        self.origin = {"Origin": cfg.public_base}

    async def __aenter__(self):
        app = web.Application()
        self.pages.add_routes(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        return self

    async def __aexit__(self, *a):
        await self.client.close()

    def token(self) -> str:
        ok, _, url = self.e.imp.zip_link()
        assert ok and url.startswith(self.cfg.public_base + ROUTE + "?t=")
        return url.split("?t=", 1)[1]

    def alive(self, t: str) -> bool:
        return self.e.imp.token_alive(self.zl.parse(t)[1])

    async def post(self, t: str | None, data, headers: dict | None = None):
        h = dict(self.origin)
        if t is not None:
            h[importer.TOKEN_HEADER] = t
        h.update(headers or {})
        r = await self.client.post(ROUTE, data=data, headers=h)
        return r.status, (await r.json())["text"]

    def tmp_empty(self) -> bool:
        d = self.e.imp.tmp_dir
        return not d.exists() or list(d.iterdir()) == []


TREE = {
    "Дневник/2020/весна/март/2020-03-01.md": "весна двадцатого".encode(),
    "Дневник/2021/2021-01-02.txt": "январь".encode(),
    "Дневник/Работа/Заметки 14 мая 2022.docx": make_docx(["из Google Документа"]),
    "Дневник/Vetka/2024/2024-05-05.md": "файл дня самой vetka".encode(),
    "Дневник/фото/пляж.jpg": b"\xff\xd8",
}


def test_nested_folders_own_folder_skipped_and_repeat_no_duplicates(cfg, tmp_path):
    async def go():
        async with ZipEnv(cfg, tmp_path) as z:
            t = z.token()
            r = await z.client.get(f"{ROUTE}?t={t}")
            html = await r.text()
            assert r.status == 200 and r.headers["Cache-Control"] == "no-store"
            csp = r.headers["Content-Security-Policy"]
            assert "default-src 'none'" in csp and "connect-src 'self'" in csp and "frame-ancestors 'none'" in csp
            assert "https://" not in html.split("<script>")[1]  # страница не тянет сторонних скриптов
            assert importer.TOKEN_HEADER in html and str(importer.UPLOAD_MAX_BYTES) in html
            status, text = await z.post(t, make_zip(TREE))
            assert (status, text) == (200, B["PAGE_STARTED"])
            assert not z.alive(t) and z.tmp_empty()
            assert (await z.post(t, make_zip(TREE)))[0] == 403  # ссылка одноразовая
            return z

    z = run(go())
    z.e.steps(3)
    days = sorted({r["day"] for r in z.e.entries()})
    assert days == ["2020-03-01", "2021-01-02", "2022-05-14"]
    assert all("vetka" not in r["text"] for r in z.e.entries())
    assert z.e.db.one("SELECT source FROM import_runs")["source"] == "archive"
    summary = next(m["text"] for m in z.e.tg.sent if B["SKIP_HEAD"] in m.get("text", ""))
    assert B["SKIP"]["service"].format(n=1) in summary
    assert "Дневник" not in json.dumps(z.e.events, ensure_ascii=False)

    async def again():
        async with z:
            return await z.post(z.token(), make_zip(TREE))

    assert run(again())[0] == 200
    n = len(z.e.entries())
    z.e.steps(3)
    assert len(z.e.entries()) == n == 3  # повтор того же архива ничего не прибавил
    assert B["SKIP"]["duplicate"].format(n=3) in z.e.tg.sent[-1]["text"]


def test_zip_bomb_and_limits_give_link_back(cfg, tmp_path):
    bomb = make_zip({"a/b/c/big.txt": b"0" * (importer.UPLOAD_MAX_UNPACKED + 1)})
    assert len(bomb) < 1_000_000

    async def go():
        async with ZipEnv(cfg, tmp_path) as z:
            t = z.token()
            limit = B["ZPAGE_LIMIT"].format(files=importer.MAX_FILES, mb=importer.UPLOAD_MAX_UNPACKED // 2 ** 20)
            assert await z.post(t, bomb) == (400, limit)
            many = make_zip({f"d{i % 7}/{i}.txt": b"x" for i in range(importer.MAX_FILES + 1)})
            assert await z.post(t, many) == (400, limit)
            junk = make_zip({f"img/{i}.jpg": b"j" for i in range(importer.UPLOAD_MAX_MEMBERS + 1)})
            assert await z.post(t, junk) == (400, limit)
            assert await z.post(t, b"not a zip at all") == (400, B["ZPAGE_BAD"])
            assert await z.post(t, make_zip({"x/photo.jpg": b"j"})) == (400, B["ZPAGE_NOTHING"])
            # ни одна неудача не съела ссылку и не оставила архива или импорта
            assert z.alive(t) and z.tmp_empty() and z.e.imp.active() is None
            assert z.e.db.one("SELECT count(*) AS n FROM import_runs")["n"] == 0
            assert (await z.post(t, make_zip({"2023-01-01.md": b"ok"})))[0] == 200

    run(go())


def test_bomb_midway_drops_run(cfg, tmp_path, monkeypatch):
    """Реально распакованное сверх предела посреди обхода (ложные размеры в архиве): импорт и строки стираются."""
    def lying(path, *a, **k):
        yield {"name": "2023-01-01.md", "text": "первый", "fdate": None, "reason": ""}
        raise importer.ZipRefused("limit")

    monkeypatch.setattr(importer, "iter_archive", lying)

    async def go():
        async with ZipEnv(cfg, tmp_path) as z:
            t = z.token()
            assert (await z.post(t, make_zip({"x.md": b"x"})))[0] == 400
            assert z.e.db.one("SELECT count(*) AS n FROM import_files")["n"] == 0
            assert z.e.imp.active() is None and z.alive(t) and z.tmp_empty()

    run(go())


def test_wrong_foreign_expired_token_origin_and_size(cfg, tmp_path):
    body = make_zip({"2023-01-01.md": b"x"})

    async def go():
        async with ZipEnv(cfg, tmp_path) as z:
            t = z.token()
            expired = B["PAGE_EXPIRED"]
            assert await z.post(None, body) == (403, expired)
            assert await z.post("garbage", body) == (403, expired)
            pick = z.e.links.sign(cfg.owner_id, z.zl.parse(t)[1], z.e.clock() + 100)  # токен страницы Picker
            assert await z.post(pick, body) == (403, expired)
            other = z.zl.sign(cfg.owner_id + 1, "n", z.e.clock() + 100)
            assert await z.post(other, body) == (403, expired)
            assert (await z.client.get(f"{ROUTE}?t={pick}")).status == 403
            # CSRF: чужой или пустой Origin
            for origin in ("https://evil.test", ""):
                assert (await z.post(t, body, {"Origin": origin}))[0] == 403
            # заявленный размер больше предела — 413 до чтения тела, ссылка цела
            r = await z.client.post(ROUTE, data=b"x", headers={
                **z.origin, importer.TOKEN_HEADER: t, "Content-Length": str(importer.UPLOAD_MAX_BYTES + 1),
                "Connection": "close"})
            assert r.status == 413
            # тело без длины (chunked) сверх предела — 413 на счёте байт, временный файл удалён, ссылка цела

            async def stream():
                chunk = b"0" * (1024 * 1024)
                for _ in range(importer.UPLOAD_MAX_BYTES // len(chunk) + 2):
                    yield chunk

            assert await z.post(t, stream()) == (413, B["ZPAGE_BIG"])
            assert z.alive(t) and z.tmp_empty()
            # идёт другой импорт — 409, ссылка цела
            z.e.tg.files["busy"] = make_zip({"2023-02-02.md": b"y"})
            await z.e.imp.on_document({"document": {"file_name": "old.zip", "file_id": "busy", "file_size": 200}})
            assert z.e.imp.active() is not None
            assert await z.post(t, body) == (409, B["PAGE_BUSY"]) and z.alive(t)
            # просроченная
            z.e.clock.advance(importer.TOKEN_TTL + 1)
            assert await z.post(t, body) == (403, expired)
            assert (await z.client.get(f"{ROUTE}?t={t}")).status == 403

    run(go())


def test_one_file_in_memory_at_a_time(cfg, tmp_path):
    """Разбор по файлу: пик памяти Python — порядок одного файла, а не всего распакованного архива."""
    import tracemalloc

    e = Env(cfg, tmp_path)
    size, n = 2 * 1024 * 1024, 45
    members = {f"год{i}/2023-01-{i % 28 + 1:02d} {i}.txt": (b"%d" % (i % 10)) * size for i in range(n)}  # 90 МБ
    p = tmp_path / "big.zip"
    p.write_bytes(make_zip(members))
    tracemalloc.start()
    try:
        out = run(e.imp._import_zip(p, "archive", importer.UPLOAD_MAX_MEMBERS, importer.UPLOAD_MAX_UNPACKED))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert out == "started"
    assert e.db.one("SELECT count(*) AS n FROM import_files")["n"] == n
    assert peak < 0.3 * n * size, peak  # копии одного файла (байты, текст, хеш), а не весь распакованный архив


def test_crash_leftovers_removed(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    e.imp.tmp_dir.mkdir(parents=True, exist_ok=True)
    (e.imp.tmp_dir / "left.zip").write_bytes(b"PK")
    rid = e.db.ins("INSERT INTO import_runs(source, created, state, total, stats) VALUES('archive', 0, 'loading', 0, "
                   "'{}')")
    e.db.ins("INSERT INTO import_files(run_id, name, state, body) VALUES(?, 'a.md', 'read', 'текст')", rid)
    e2 = Env(cfg, tmp_path)  # перезапуск процесса
    assert list(e2.imp.tmp_dir.iterdir()) == []
    assert e2.imp.active() is not None
    run(e2.imp.step())
    assert e2.imp.active() is None and e2.db.one("SELECT count(*) AS n FROM import_files")["n"] == 0


def test_snapshot_skips_import_tmp(tmp_path):
    (tmp_path / "users" / "u" / "import-tmp").mkdir(parents=True)
    (tmp_path / "users" / "u" / "import-tmp" / "a.zip").write_bytes(b"PK")
    (tmp_path / "users" / "u" / "keep.txt").write_text("x")
    files = [p.relative_to(tmp_path).as_posix() for p in snapshot._files(tmp_path, False)]
    assert files == ["users/u/keep.txt"]


def test_chat_zip_skips_vetka_folder_and_keeps_limits(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    assert e.zip_import({"Мой диск/Vetka/2024/2024-05-05.md": b"own", "старое/2019-09-09.md": "старое".encode()})
    e.steps(2)
    assert [r["day"] for r in e.entries()] == ["2019-09-09"]
    assert e.db.one("SELECT source FROM import_runs")["source"] == "zip"


def test_box_miniapp_archive_button(two_boxes, tg):
    import time as time_mod

    from fakes import init_data

    guest = two_boxes.guest
    now = time_mod.time()

    def act(action):
        r = run(guest.miniapp.process({"init_data": init_data(uid=222, auth=now), "action": action}, now))
        return r.status, json.loads(r.body)

    assert act("info")[1]["import_zip_on"] is False
    assert act("import_zip_link")[1]["ok"] is False
    guest.importer.zip_links = Links.for_zip(b"m" * 32, "https://log.test")
    assert act("info")[1]["import_zip_on"] is True
    status, body = act("import_zip_link")
    assert status == 200 and body["ok"] is True and body["url"].startswith("https://log.test/import/zip?t=")
    assert body["expires_in"] == int(importer.TOKEN_TTL) and body["message"] == B["ZLINK_OK"]
    assert guest.importer.token_alive(guest.importer.zip_links.parse(body["url"].split("?t=")[1])[1])


# --- tar и tar.gz (решение владельца 14.12) --------------------------------------------------------------------------

class _Zeros(io.RawIOBase):
    def __init__(self, n: int):
        self.left = n

    def readable(self):
        return True

    def readinto(self, b):
        k = min(len(b), self.left)
        b[:k] = bytes(k)
        self.left -= k
        return k


def make_tar(members: dict[str, bytes], gz: bool = False, extra=None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz" if gz else "w", compresslevel=1) if gz else \
            tarfile.open(fileobj=buf, mode="w") as t:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size, info.mtime = len(data), datetime(2022, 3, 1, tzinfo=timezone.utc).timestamp()
            t.addfile(info, io.BytesIO(data))
        if extra:
            extra(t)
    return buf.getvalue()


def _links(t: tarfile.TarFile) -> None:
    for name, kind in (("Дневник/2001-01-01.md", tarfile.SYMTYPE), ("Дневник/2002-02-02.md", tarfile.LNKTYPE),
                       ("Дневник/2003-03-03.txt", tarfile.CHRTYPE), ("Дневник/2004-04-04.txt", tarfile.FIFOTYPE)):
        info = tarfile.TarInfo(name)
        info.type = kind
        info.linkname = "/etc/passwd"
        t.addfile(info)


@pytest.mark.parametrize("gz", [False, True])
def test_tar_nested_links_and_devices_skipped(cfg, tmp_path, gz):
    tree = {k: v for k, v in TREE.items()}
    data = make_tar(tree, gz=gz, extra=_links)
    p = tmp_path / "a.arc"
    p.write_bytes(data)
    got = importer.read_zip(p)
    assert sorted(g["name"] for g in got) == ["2020-03-01.md", "2021-01-02.txt", "2024-05-05.md",
                                                 "Заметки 14 мая 2022.docx"]
    assert {g["name"]: g["reason"] for g in got}["2024-05-05.md"] == "own"

    async def go():
        async with ZipEnv(cfg, tmp_path) as z:
            assert (await z.post(z.token(), data))[0] == 200
            return z

    z = run(go())
    z.e.steps(3)
    assert sorted({r["day"] for r in z.e.entries()}) == ["2020-03-01", "2021-01-02", "2022-05-14"]
    assert z.tmp_empty()


def test_tar_in_chat(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    data = make_tar({"старое/2019-09-09.md": "старое".encode()}, gz=True)
    e.tg.files["t"] = data
    assert run(e.imp.on_document({"document": {"file_name": "old.tar.gz", "file_id": "t", "file_size": len(data)}}))
    e.steps(2)
    assert [r["day"] for r in e.entries()] == ["2019-09-09"]


def test_tar_limits_and_gzip_bomb(cfg, tmp_path):
    def arc(data):
        p = tmp_path / "x.arc"
        p.write_bytes(data)
        return p

    def reason(p, **k):
        with pytest.raises(importer.ZipRefused) as ei:
            list(importer.iter_archive(p, **k))
        return ei.value.reason

    # заявленный размер подходящих больше предела
    assert reason(arc(make_tar({"a/big.txt": b"0" * 3_000_000}, gz=True)), max_unpacked=1_000_000) == "limit"
    # gzip-бомба из файлов, которые не берём: поток tar режется на 2 × предела, до разбора файлов
    assert reason(arc(make_tar({"a/pic.jpg": b"\0" * 5_000_000}, gz=True)), max_unpacked=1_000_000) == "limit"
    # записей и подходящих файлов больше предела
    many = make_tar({f"d/{i}.txt": b"x" for i in range(30)})
    assert reason(arc(many), max_members=20) == "limit" and reason(arc(many), max_files=20) == "limit"
    # не архив и обрезанный tar.gz
    assert reason(arc(b"just text")) == "bad"
    assert reason(arc(make_tar({"a/2020-01-01.md": b"x" * 100000}, gz=True)[:200])) == "bad"


def test_gzip_bomb_through_page(cfg, tmp_path):
    """tar.gz в сотни килобайт, распаковывающийся больше чем в 2 × 100 МБ: отказ «слишком много», ссылка цела."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=1) as t:
        info = tarfile.TarInfo("a/b/zeros.bin")
        info.size = 2 * importer.UPLOAD_MAX_UNPACKED + 1
        t.addfile(info, _Zeros(info.size))
    bomb = buf.getvalue()
    assert len(bomb) < importer.UPLOAD_MAX_BYTES

    async def go():
        async with ZipEnv(cfg, tmp_path) as z:
            t = z.token()
            status, text = await z.post(t, bomb)
            assert status == 400 and text == B["ZPAGE_LIMIT"].format(
                files=importer.MAX_FILES, mb=importer.UPLOAD_MAX_UNPACKED // 2 ** 20)
            assert z.alive(t) and z.tmp_empty() and z.e.imp.active() is None

    run(go())
