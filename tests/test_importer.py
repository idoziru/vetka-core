"""LOG-39: импорт старого дневника — даты, чтение txt/md/docx/Google Doc, страница выбора и её токен, zip и его
пределы, запись в дни без перезаписи и без дублей, портрет и служебные файлы, прогресс правкой, расходы вне лимита,
обработка только наблюдениями, удаление дня и записей, метрики без имён."""

from __future__ import annotations

import asyncio
import io
import json
import shutil
import subprocess
import zipfile
from datetime import date, datetime
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from logbot import dayfiles, diary, importer, memory, texts, usage as usage_mod
from logbot.control import GONE_UID, Control
from logbot.db import Db
from logbot.importer import ImportBudget, Importer, Links, Pages
from logbot.limits import GuestBudget, LimitReached, Limits
from logbot.metrics import Metrics
from logbot.outbox import Outbox, day_text
from logbot.usage import Recorder
from fakes import TZ, Clock, FakeDrive, FakeTelegram, ready_guest, run
from googlefake import FakeGoogle

B = importer._B
TODAY = date(2026, 12, 13)
NOW = datetime(2026, 12, 13, 14, 5, tzinfo=TZ).timestamp()
DOCX = importer.DOCX_MIME
GDOC = importer.GDOC_MIME


# --- даты ----------------------------------------------------------------------------------------------------------

def test_dates_from_name():
    assert importer.parse_date("2023-05-14.md", TODAY) == date(2023, 5, 14)
    assert importer.parse_date("дневник 14.05.2023.txt", TODAY) == date(2023, 5, 14)
    assert importer.parse_date("14 мая 2023.docx", TODAY) == date(2023, 5, 14)
    assert importer.parse_date("notes.txt", TODAY) is None
    assert importer.parse_date("2027-01-01.md", TODAY) is None  # будущее не принимается
    assert importer.parse_date("1899-12-31.md", TODAY) is None  # раньше 1900 — тоже
    assert importer.parse_date("2023-02-30.md", TODAY) is None  # не дата


def test_heads_split_days_and_preamble():
    text = "Вступление\n# 14 мая 2023\nутро\n## 15.05.2023, понедельник\nвечер\n2023-05-16\nещё\n2099-01-01\nбудущее"
    days = importer.split_days(text, TODAY)
    assert [d for d, _ in days] == [date(2023, 5, 14), date(2023, 5, 15), date(2023, 5, 16)]
    assert days[0][1] == "Вступление\nутро"  # текст до первого заголовка — в первый день
    assert "2099-01-01\nбудущее" in days[2][1]  # дата в будущем — не заголовок, остаётся текстом
    assert importer.head_date("Встретились 14.05.2023 у моря", TODAY) is None  # дата в середине фразы — не заголовок
    assert importer.split_days("просто текст", TODAY) == []


def test_classify_order():
    assert importer.classify("2023-05-14.md", "текст 01.01.2020\nещё", None, TODAY)["day"] == "2023-05-14"
    heads = importer.classify("notes.md", "# 2023-05-14\nа\n# 2023-05-15\nб", None, TODAY)
    assert heads["mode"] == "heads" and heads["state"] == "read"
    approx = importer.classify("notes.md", "без дат", date(2022, 3, 1), TODAY)
    assert approx == {"state": "wait", "kind": "text", "mode": "file", "day": "2022-03-01"}
    assert importer.classify("notes.md", "без дат", date(2030, 1, 1), TODAY)["day"] == TODAY.isoformat()
    assert importer.classify(importer.INSTRUCTION_NAME, "что угодно", None, TODAY)["reason"] == "service"
    assert importer.classify("a.md", "  \n", None, TODAY)["reason"] == "empty"


# --- чтение файлов --------------------------------------------------------------------------------------------------

def make_docx(paragraphs: list[str], created: str | None = "2021-04-02T08:00:00Z") -> bytes:
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", f'<?xml version="1.0"?><w:document xmlns:w="{w}"><w:body>{body}'
                                        "</w:body></w:document>")
        if created:
            z.writestr("docProps/core.xml", '<?xml version="1.0"?><cp:coreProperties '
                       'xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                       'xmlns:dcterms="http://purl.org/dc/terms/">'
                       f"<dcterms:created>{created}</dcterms:created></cp:coreProperties>")
    return buf.getvalue()


def test_docx_and_md_decode():
    text, created = importer.docx_text(make_docx(["Первый абзац", "Второй"]))
    assert text == "Первый абзац\nВторой" and created == date(2021, 4, 2)
    assert importer.decode("# Заголовок\r\nтекст".encode("utf-8-sig")) == "# Заголовок\nтекст"
    assert importer.decode("по-старому".encode("cp1251")) == "по-старому"
    with pytest.raises(ValueError):
        importer.docx_text(b"not a zip")


def test_drive_reads_picked_md_docx_gdoc(cfg, tmp_path):
    """Файлы, выбранные в Picker, читаются по токену человека: md и docx — скачиванием, Google Документ — экспортом
    в text/plain; файл, не выбранный этим человеком (другой аккаунт), — 404 → None."""
    from logbot import gdrive
    from test_gdrive import GUEST, genv

    cfg.drive_token_key = "ab" * 32

    async def go():
        async with genv(cfg, tmp_path) as e:
            ready_guest(e.control, GUEST)
            assert (await e.connect_guest())[0] == 200
            md = e.google.add_picked(GUEST, "2023-05-14.md", "text/markdown", "# день\nтекст".encode())
            dx = e.google.add_picked(GUEST, "старое.docx", DOCX, make_docx(["абзац"]))
            gd = e.google.add_picked(GUEST, "Дневник", GDOC, "строка из гугл-дока".encode())
            other = e.google.add_picked(GUEST + 1, "чужой.md", "text/markdown", b"x")
            drive = gdrive.Drive(e.session, e.tokens, GUEST, day_text=lambda d: "")
            meta = await drive.picked_meta(md)
            assert meta["name"] == "2023-05-14.md" and meta["mimeType"] == "text/markdown"
            assert await drive.picked_body(md, "text/markdown", 1000) == "# день\nтекст".encode()
            assert importer.docx_text(await drive.picked_body(dx, DOCX, 10_000))[0] == "абзац"
            assert (await drive.picked_body(gd, GDOC, 1000)).decode() == "строка из гугл-дока"
            assert await drive.picked_meta(other) is None and await drive.picked_body(other, "text/plain", 10) is None
            with pytest.raises(gdrive.DriveError):
                await drive.picked_body(md, "text/markdown", 3)  # больше потолка — дальше не читается
            reads = e.google.content_reads()
            assert reads and all(r["path"].split("/")[4] in (md, dx, gd, other) for r in reads)
            assert any(r["path"].endswith("/export") for r in reads)

    run(go())


# --- харнесс ящика --------------------------------------------------------------------------------------------------

class PickDrive:
    """Диск человека для импорта: выбранные файлы {id: (имя, mime, байты, modifiedTime)}."""

    def __init__(self, files: dict | None = None):
        self.files = files or {}
        self.configured = True
        self.reads: list[str] = []
        self.parents: dict[str, list[str]] = {}
        self.broken: set[str] = set()  # id, на которых picked_meta падает исключением
        self.metas: list[str] = []

    async def picked_meta(self, fid):
        self.metas.append(fid)
        if fid in self.broken:
            raise RuntimeError("poison")
        if fid not in self.files:
            return None
        name, mime, data, mod = self.files[fid]
        return {"id": fid, "name": name, "mimeType": mime, "modifiedTime": mod, "size": str(len(data)),
                "parents": self.parents.get(fid, ["root"])}

    async def picked_body(self, fid, mime, limit):
        self.reads.append(fid)
        return self.files[fid][2] if fid in self.files else None


class FakeAdvisor:
    """Лёгкий слой и «что я заметила»: ответы по очереди; вызовы пишутся."""

    def __init__(self, db, cfg, clock, tg):
        self.db, self.cfg, self.clock, self.tg = db, cfg, clock, tg
        self.models = type("M", (), {"light": "light", "light_effort": "low"})()
        self.persona = memory.OWNER
        self.calls: list[str] = []
        self.notices: list[list] = []
        self.fail = False
        self.pool = False  # общий потолок отказывает (LimitReached pool) — и разбору, и «что я заметила»

    async def call(self, model, instructions, text, max_output, effort, timeout=None, output_format=None,
                   task="other", cache=False):
        self.calls.append(task)
        if self.pool:
            raise LimitReached(0.0, "pool")
        if self.fail:
            raise RuntimeError("model down")
        ids = [int(x) for x in __import__("re").findall(r"\[id (\d+)\]", text)] or \
            [r["id"] for r in self.db.q("SELECT id FROM entries ORDER BY id")]
        return json.dumps({"reply": True, "why": "normal", "severity": 3, "crisis": False,
                           "threads": [{"entry_id": ids[0], "text": "давняя нить"}], "close_threads": [],
                           "practices": [], "story_seeds": [{"entry_id": ids[0], "text": "семя"}],
                           "practice_updates": [], "summary": "сводка из старого",
                           "observations": [{"entry_id": ids[0], "category": "helps", "text": "помогает море"}]})

    async def import_notice(self, days, max_chars):
        if self.pool:
            raise LimitReached(0.0, "pool")
        self.notices.append(days)
        await self.tg.send_message(self.cfg.owner_id, "что я заметила")
        return [1]


class Env:
    def __init__(self, cfg, tmp_path, files: dict | None = None, advisor: bool = False, track=None):
        self.cfg = cfg
        self.clock = Clock(NOW)
        self.db = Db(cfg.db_path)
        self.tg = FakeTelegram()
        self.store = FakeDrive()

        async def notify(text):
            pass

        self.outbox = Outbox(self.db, self.store, cfg.media_dir, notify, clock=self.clock)
        self.drive = PickDrive(files)
        self.advisor = FakeAdvisor(self.db, cfg, self.clock, self.tg) if advisor else None
        self.links = Links(b"m" * 32, "https://log.test")
        self.events: list[tuple[str, dict]] = []
        self.imp = Importer(cfg, self.db, self.tg, self.outbox, self.drive, self.advisor, self.links,
                            track=track or (lambda kind, **p: self.events.append((kind, p))), clock=self.clock)

    def steps(self, n: int = 10) -> None:
        async def go():
            for _ in range(n):
                await self.imp.step()
                self.clock.advance(importer.PROCESS_EVERY + 1)
        run(go())

    def flush(self) -> None:
        run(self.outbox.step())

    def entries(self, day: str | None = None):
        if day:
            return self.db.q("SELECT * FROM entries WHERE day=? ORDER BY id", day)
        return self.db.q("SELECT * FROM entries ORDER BY id")

    def zip_import(self, members: dict[str, bytes], fid: str = "z1") -> bool:
        data = make_zip(members)
        self.tg.files[fid] = data
        m = {"chat": {"id": self.cfg.owner_id}, "document": {"file_name": "old.zip", "file_id": fid,
                                                             "file_size": len(data)}}
        return run(self.imp.on_document(m))


def make_zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            info = zipfile.ZipInfo(name, date_time=(2022, 3, 1, 10, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return buf.getvalue()


# --- запись ---------------------------------------------------------------------------------------------------------

def test_append_to_existing_day_no_overwrite_no_duplicates(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    eid = e.db.add_entry(source="tg", day="2023-05-14", time="10:00", text="живая запись того дня")
    e.outbox.enqueue_entry(eid, [])
    e.flush()
    before = e.store.files[diary.day_path("2023-05-14")]
    assert e.zip_import({"2023-05-14.md": "старый текст".encode(), "notes/a.txt": "# 2023-05-15\nвторой день".encode()})
    e.steps(2)
    e.flush()
    rows = e.entries("2023-05-14")
    assert [r["source"] for r in rows] == ["tg", "import"] and rows[0]["text"] == "живая запись того дня"
    assert rows[1]["text"] == B["LINE"].format(name="2023-05-14.md") + "\nстарый текст"
    text = e.store.files[diary.day_path("2023-05-14")]
    assert text.startswith(before) and "старый текст" in text  # дописано в конец, прежнее не тронуто
    assert e.entries("2023-05-15")[0]["text"].endswith("второй день")
    # повтор того же архива — пропуск «уже были», дублей нет
    n = len(e.entries())
    assert e.zip_import({"2023-05-14.md": "старый текст".encode(), "notes/a.txt": "# 2023-05-15\nвторой день".encode()})
    e.steps(2)
    assert len(e.entries()) == n
    assert B["SKIP"]["duplicate"].format(n=2) in e.tg.sent[-1]["text"]
    assert e.db.one("SELECT count(*) AS n FROM import_files WHERE body IS NOT NULL")["n"] == 0  # копий не храним


def test_vetka_day_file_keeps_block_times(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    e.zip_import({"2024-01-02.md": "## 09:15\nутро\n\n## 21:40\nвечер".encode()})
    e.steps(2)
    assert [(r["time"], r["text"].split("\n", 1)[1]) for r in e.entries()] == [("09:15", "утро"), ("21:40", "вечер")]


def test_no_reply_per_entry_progress_by_edit(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    files = {f"2023-01-{d:02d}.txt": f"день {d}".encode() for d in range(1, 11)}
    e.zip_import(files)
    e.steps(2)
    e.flush()
    sent = [m["text"] for m in e.tg.sent]
    assert len(sent) == 2  # прогресс и итог — без ответа на каждую запись
    assert sent[0] == B["PROGRESS"].format(done=10, total=10, no_date=0, failed=0)
    assert sent[1].startswith(B["SUMMARY"].format(days=10, first="01.01.2023", last="10.01.2023"))
    assert e.tg.reactions == []
    assert all(not r["ack_msg_id"] for r in e.entries())


def test_progress_is_edited(cfg, tmp_path):
    files = {f"id{n:012d}": (f"2023-02-{n:02d}.md", "text/markdown", f"т{n}".encode(), "2023-02-28T00:00:00Z")
             for n in range(1, 26)}
    e = Env(cfg, tmp_path, files)
    status, _ = run(e.imp.start_drive(list(files)))
    assert status == 200
    first = e.tg.sent[0]
    assert first["text"] == B["PROGRESS"].format(done=0, total=25, no_date=0, failed=0)
    e.steps(1)  # READ_PER_STEP = 20 за шаг
    assert e.tg.edits and e.tg.edits[0]["message_id"] == first["message_id"]
    assert e.tg.edits[0]["text"] == B["PROGRESS"].format(done=20, total=25, no_date=0, failed=0)
    e.steps(2)
    assert e.tg.edits[-1]["text"] == B["PROGRESS"].format(done=25, total=25, no_date=0, failed=0)
    assert len(e.entries()) == 25 and len(e.tg.sent) == 2


def test_no_date_question_keep_and_own(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    e.zip_import({"a.txt": "без даты один".encode(), "b.md": "без даты два".encode(), "2023-03-03.md": b"x"})
    e.steps(1)
    ask = e.tg.sent[-1]
    assert ask["text"] == B["ASK"].format(n=2)
    run_id = e.imp.active()["id"]
    cb = [b["callback_data"] for row in ask["reply_markup"]["inline_keyboard"] for b in row]
    assert cb == [f"imp:keep:{run_id}", f"imp:own:{run_id}"]
    assert len(e.entries()) == 1  # файл с датой уже записан
    assert run(e.imp.on_answer(f"own:{run_id}")) == B["A_OWN"]
    assert run(e.imp.on_text("31.12.2099")) is True and e.tg.sent[-1]["text"] == B["DATE_BAD"]
    assert run(e.imp.on_text("просто запись")) is False  # не дата — обычная запись
    assert run(e.imp.on_text("01.02.2020")) is True
    e.steps(1)
    rows = e.entries("2020-02-01")
    assert len(rows) == 2 and rows[0]["text"].startswith(B["LINE"].format(name="a.txt"))
    assert run(e.imp.on_answer(f"keep:{run_id}")) == B["A_STALE"]  # вопрос прошлого импорта


def test_keep_file_date_marks_approx(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    e.zip_import({"note.docx": make_docx(["из ворда"], created="2019-07-08T00:00:00Z")})
    e.steps(1)
    rid = e.imp.active()["id"]
    assert run(e.imp.on_answer(f"keep:{rid}")) == B["A_KEEP"]
    e.steps(1)
    (row,) = e.entries()
    assert row["day"] == "2019-07-08" and row["text"] == B["LINE_APPROX"].format(name="note.docx") + "\nиз ворда"


def test_unanswered_question_keeps_file_date(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    e.zip_import({"x.txt": "без даты".encode()})
    e.steps(1)
    e.clock.advance(importer.ASK_TTL + 1)
    e.steps(2)
    assert e.entries()[0]["day"] == "2022-03-01"  # время файла в архиве


def test_portrait_moves_and_instruction_skipped(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    src = e.db.add_entry(source="tg", day="2023-04-01", time="08:00", text="запись")
    portrait_file = "\n".join([
        texts.PORTRAIT_FILE_HEAD, "", texts.PORTRAIT_FILE_NOTE, "",
        f"## {texts.PORTRAIT_LABELS['helps']}", "",
        "- помогают долгие прогулки — [2023-04-01 08:00](2023/2023-04-01.md)",
        "- без записи-источника — [2022-01-05 12:00](2022/2022-01-05.md)", "",
        f"## {texts.PORTRAIT_LABELS['people']}", "",
        "- из будущего — [2099-01-01 10:00](2099/2099-01-01.md)", ""])
    e.zip_import({"Портрет (так видела vetka, до 2026-12-01).md": portrait_file.encode(),
                  importer.INSTRUCTION_NAME: "служебное".encode()})
    e.steps(2)
    rows = e.db.q("SELECT entry_id, day, time, category, text FROM portrait ORDER BY id")
    assert [(r["entry_id"], r["day"], r["time"], r["category"], r["text"]) for r in rows] == [
        (src, "2023-04-01", "08:00", "helps", "помогают долгие прогулки"),
        (0, "2022-01-05", "12:00", "helps", "без записи-источника")]
    assert [r["source"] for r in e.entries()] == ["tg"]  # портрет и инструкция — не дни
    summary = e.tg.sent[-1]["text"]
    assert B["PORTRAIT_DONE"].format(n=2) in summary and B["SKIP"]["service"].format(n=1) in summary
    # повтор не удваивает портрет
    e.zip_import({"Портрет (так видела vetka, до 2026-12-02).md": portrait_file.encode()})
    e.steps(2)
    assert e.db.one("SELECT count(*) AS n FROM portrait")["n"] == 2


# --- zip -----------------------------------------------------------------------------------------------------------

def test_zip_limits_bomb_paths(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    bomb = make_zip({"big.txt": b"0" * (importer.ZIP_MAX_UNPACKED + 1)})
    assert len(bomb) < 1_000_000  # сжатый — маленький
    p = tmp_path / "bomb.zip"
    p.write_bytes(bomb)
    with pytest.raises(importer.ZipRefused) as ei:
        importer.read_zip(p)
    assert ei.value.reason == "limit"
    many = tmp_path / "many.zip"
    many.write_bytes(make_zip({f"{i}.txt": b"x" for i in range(importer.ZIP_MAX_MEMBERS + 1)}))
    with pytest.raises(importer.ZipRefused):
        importer.read_zip(many)
    trav = tmp_path / "trav.zip"
    trav.write_bytes(make_zip({"../../evil/2023-05-14.txt": b"x", "/abs/2023-05-15.md": b"y",
                               "__MACOSX/._2023-05-16.txt": b"z", "pic.jpg": b"j"}))
    got = importer.read_zip(trav)
    assert sorted(g["name"] for g in got) == ["2023-05-14.txt", "2023-05-15.md"]
    assert not (tmp_path.parent / "evil").exists()
    # через чат: лимит — короткий отказ, во временной папке ничего не остаётся
    assert e.zip_import({"big.txt": b"0" * (importer.ZIP_MAX_UNPACKED + 1)})
    assert e.tg.sent[-1]["text"] == B["ZIP_LIMIT"].format(files=importer.ZIP_MAX_MEMBERS,
                                                          mb=importer.ZIP_MAX_UNPACKED // (1024 * 1024))
    assert list(e.imp.tmp_dir.iterdir()) == []
    assert e.zip_import({"photo.jpg": b"j"}) and e.tg.sent[-1]["text"] == B["ZIP_NOTHING"]
    e.tg.files["bad"] = b"not a zip"
    assert run(e.imp.on_document({"document": {"file_name": "x.zip", "file_id": "bad", "file_size": 9}}))
    assert e.tg.sent[-1]["text"] == B["ZIP_BAD"]
    big = {"document": {"file_name": "x.zip", "file_id": "nope", "file_size": importer.ZIP_MAX_BYTES + 1}}
    assert run(e.imp.on_document(big)) and e.tg.sent[-1]["text"] == B["ZIP_BIG"]
    assert run(e.imp.on_document({"document": {"file_name": "x.pdf", "file_id": "p"}})) is False
    assert e.entries() == [] and e.imp.active() is None


# --- страница выбора и её токен -------------------------------------------------------------------------------------

class PageEnv:
    def __init__(self, cfg, tmp_path):
        cfg.picker_api_key = "BROWSER-KEY"
        cfg.google_client_id = "424242-abc.apps.googleusercontent.com"
        files = {f"id{n:012d}": (f"2023-06-{n:02d}.md", "text/markdown", b"t", "2023-06-30T00:00:00Z")
                 for n in range(1, 4)}
        self.e = Env(cfg, tmp_path, files)
        self.ids = list(files)
        self.pages = Pages(cfg, self.e.links, lambda uid: self.e.imp if uid == cfg.owner_id else None,
                           clock=self.e.clock)

    async def __aenter__(self):
        app = web.Application()
        self.pages.add_routes(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        return self

    async def __aexit__(self, *a):
        await self.client.close()

    def token(self) -> str:
        return self.e.imp.issue().split("?t=", 1)[1]


def test_page_token_single_use_foreign_expired(cfg, tmp_path):
    async def go():
        async with PageEnv(cfg, tmp_path) as p:
            t = p.token()
            r = await p.client.get(f"/import/pick?t={t}")
            html = await r.text()
            assert r.status == 200 and "BROWSER-KEY" in html and '"appId": "424242"' in html
            assert importer.SCOPE in html and "drive.file" in html and r.headers["Cache-Control"] == "no-store"
            assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
            assert (await p.client.post("/import/pick", json={"t": t, "ids": p.ids})).status == 200
            r2 = await p.client.post("/import/pick", json={"t": t, "ids": p.ids})  # второй раз — нет
            assert r2.status == 403 and (await r2.json())["text"] == B["PAGE_EXPIRED"]
            assert (await p.client.get(f"/import/pick?t={t}")).status == 403
            # чужой: подпись другим ключом, uid другого человека
            alien = Links(b"x" * 32, "https://log.test").sign(cfg.owner_id, "n", p.e.clock() + 100)
            assert (await p.client.post("/import/pick", json={"t": alien, "ids": p.ids})).status == 403
            other = p.e.links.sign(cfg.owner_id + 1, "n", p.e.clock() + 100)
            assert (await p.client.post("/import/pick", json={"t": other, "ids": p.ids})).status == 403
            # просроченный
            t3 = p.token()
            p.e.clock.advance(importer.TOKEN_TTL + 1)
            assert (await p.client.post("/import/pick", json={"t": t3, "ids": p.ids})).status == 403
            assert p.e.db.one("SELECT count(*) AS n FROM import_runs")["n"] == 1

    run(go())


def test_server_refuses_and_keeps_no_browser_token(cfg, tmp_path):
    secret = "ya29.BROWSER-ACCESS-TOKEN"

    async def go():
        async with PageEnv(cfg, tmp_path) as p:
            t = p.token()
            for body in ({"t": t, "ids": p.ids, "access_token": secret}, {"t": t, "ids": p.ids, "names": ["a"]},
                         {"t": t, "ids": ["short"]}, {"t": t, "ids": []}, {"t": t}):
                r = await p.client.post("/import/pick", json=body)
                assert r.status == 400, body
            assert p.e.imp.token_alive(t and p.e.links.parse(t)[1])  # отказ не гасит ссылку
            r = await p.client.post("/import/pick", json={"t": t, "ids": p.ids + [p.ids[0]]})
            assert r.status == 200 and (await r.json())["text"] == B["PAGE_STARTED"]
            return p

    p = run(go())
    p.e.steps(2)
    assert len(p.e.entries()) == 3 and p.e.drive.reads == p.ids  # каждый файл прочитан сервером один раз
    p.e.db.close()
    raw = b"".join(f.read_bytes() for f in cfg.data_dir.glob("log.db*"))
    assert secret.encode() not in raw


def test_none_readable_message(cfg, tmp_path):
    e = Env(cfg, tmp_path, {})
    run(e.imp.start_drive(["id000000000001", "id000000000002"]))
    e.steps(2)
    assert e.tg.sent[-1]["text"] == B["NONE_READABLE"] and e.entries() == []
    assert e.imp.active() is None


# --- обработка, расходы и метрики -------------------------------------------------------------------------------------

def test_processing_only_observations_then_notice(cfg, tmp_path):
    e = Env(cfg, tmp_path, advisor=True)
    e.zip_import({f"2023-07-{d:02d}.md": f"день {d}".encode() for d in range(1, 8)})
    e.steps(1)
    assert e.imp.active()["state"] == "process" and B["PROCESSING"] in e.tg.sent[-1]["text"]
    e.steps(8)
    assert e.advisor.calls.count("triage:import") == 2  # 7 дней пачками по BATCH_DAYS = 5
    assert e.db.q("SELECT * FROM threads") == [] and e.db.q("SELECT * FROM story_seeds") == []
    assert e.db.get(memory.SUMMARY_KEY) is None and e.db.get(memory.SEVERITY_KEY) in (None, {})
    assert e.db.one("SELECT count(*) AS n FROM portrait")["n"] == 1  # «помогает море» — один раз
    assert len(e.advisor.notices) == 1 and e.advisor.notices[0][0][0] == "2023-07-01"
    assert e.imp.active() is None and e.tg.sent[-1]["text"] == "что я заметила"


def test_processing_rate_limited(cfg, tmp_path):
    e = Env(cfg, tmp_path, advisor=True)
    e.zip_import({f"2023-08-{d:02d}.md": b"x" for d in range(1, 21)})

    async def go():
        await e.imp.step()  # запись
        await e.imp.step()  # первая пачка
        await e.imp.step()  # рано: PROCESS_EVERY ещё не прошёл
    run(go())
    assert e.advisor.calls.count("triage:import") == 1
    assert importer.PROCESS_EVERY == 3600 * importer.BATCH_DAYS / importer.DAYS_PER_HOUR


def test_import_costs_not_in_guest_limit(cfg, tmp_path):
    control = Control(tmp_path / "control.db")
    limits = Limits(control)
    db = Db(tmp_path / "g.db")
    uid = 222
    guest = GuestBudget(db, uid, limits)
    spent: list[float] = []
    guest.usage = Recorder(db, TZ)
    guest.usage.on_spend = lambda usd: (spent.append(usd), limits.add(uid, usd))
    free = Recorder(db, TZ)
    costs: list[tuple[str, float]] = []
    free.on_cost = lambda task, usd: costs.append((task, usd))
    paid = {"on": False}
    budget = ImportBudget(guest, lambda: paid["on"], free)

    async def call():
        async def go():
            return ("ok", {"input_tokens": 1}), 0.5
        return await usage_mod.spend(budget, "triage:import", "m", 0.5, go, lambda r: r[1])

    assert run(call())[0] == "ok"
    assert spent == [] and limits.spent(uid) == 0 and costs == [("triage:import", 0.5)]
    assert db.one("SELECT task, usd FROM usage")["task"] == "triage:import"
    # мимо личного лимита, но в общий потолок гостей — обезличенной строкой, как голос обратной связи
    assert control.spend_of(GONE_UID, limits.month()) == 0.5 and limits.pool_spent() == 0.5
    limits.add(uid, 30)  # трата выше личного лимита месяца ($20)
    assert run(call())[0] == "ok" and spent == []  # без флага импорт всё равно идёт
    assert not limits.blocked(uid) and not budget.paused()
    limits.add(777, limits.pool_month())  # общий потолок исчерпан другими гостями
    assert budget.paused()
    with pytest.raises(LimitReached) as ei:
        run(call())
    assert ei.value.why == "pool" and not limits.blocked(uid)  # без блока человека
    paid["on"] = True  # settings.import_paid — расходы как обычные
    with pytest.raises(LimitReached):
        run(call())
    assert control.import_paid() is False
    control.set_setting("import_paid", True)
    assert control.import_paid() is True
    db.close()
    control.close()


def test_metrics_without_names(cfg, tmp_path):
    control = Control(tmp_path / "control.db")
    m = Metrics(control, b"k" * 32)
    e = Env(cfg, tmp_path, track=lambda kind, **p: m.track(cfg.owner_id, kind, **p))
    e.zip_import({"Мой секретный дневник 2023-05-14.md": "тайна".encode()})
    e.steps(2)
    rows = control.conn.execute("SELECT kind, props FROM events").fetchall()
    assert [(r["kind"], json.loads(r["props"])) for r in rows] == [
        ("import_started", {}), ("import_done", {"files": 1, "days": 1})]
    assert "секрет" not in json.dumps([dict(r) for r in rows], ensure_ascii=False)
    control.close()


# --- удаление ------------------------------------------------------------------------------------------------------

def test_purge_day_and_forget_entries_clear_import_rows(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    e.zip_import({"2023-05-14.md": b"a", "2023-05-15.md": b"b",
                  "Портрет (так видела vetka, до 2026-12-01).md": "\n".join([
                      texts.PORTRAIT_FILE_HEAD, f"## {texts.PORTRAIT_LABELS['helps']}",
                      "- наблюдение дня — [2023-05-14 09:00](2023/2023-05-14.md)"]).encode()})
    e.steps(2)
    e.flush()
    assert e.db.one("SELECT entry_id FROM portrait")["entry_id"] > 0  # источник — запись импорта того дня
    dayfiles.purge_day(e.db, cfg.media_dir, "2023-05-14")
    assert e.db.q("SELECT day FROM import_entries") and \
        [r["day"] for r in e.db.q("SELECT day FROM import_entries")] == ["2023-05-15"]
    names = [r["name"] for r in e.db.q("SELECT name FROM import_files WHERE kind='text'")]
    assert names == ["2023-05-15.md"]  # файл стёртого дня забыт: повторный импорт снова создаст день
    assert e.db.q("SELECT * FROM portrait") == []
    # повтор — день возвращается
    e.zip_import({"2023-05-14.md": b"a"})
    e.steps(2)
    assert len(e.entries("2023-05-14")) == 1
    memory.forget_entries(e.db, [r["id"] for r in e.entries("2023-05-15")])
    assert [r["day"] for r in e.db.q("SELECT day FROM import_entries")] == ["2023-05-14"]


def test_purge_day_removes_portrait_without_source(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    e.zip_import({"Портрет (так видела vetka, до 2026-12-01).md": "\n".join([
        texts.PORTRAIT_FILE_HEAD, f"## {texts.PORTRAIT_LABELS['helps']}",
        "- старое — [2021-01-01 09:00](2021/2021-01-01.md)"]).encode()})
    e.steps(2)
    assert e.db.one("SELECT entry_id FROM portrait")["entry_id"] == 0
    dayfiles.purge_day(e.db, cfg.media_dir, "2021-01-01")
    assert e.db.q("SELECT * FROM portrait") == []


def test_schema_only_grows():
    from logbot import db as db_mod

    for table in ("import_runs", "import_files", "import_entries", "import_tokens"):
        assert f"CREATE TABLE IF NOT EXISTS {table} (" in db_mod.SCHEMA
    src = Path(importer.__file__).read_text()
    assert "ALTER TABLE" not in src and "DROP TABLE" not in src


# --- в ящике: zip в чат и кнопка мини-приложения --------------------------------------------------------------------

def test_box_zip_in_chat_and_miniapp_button(two_boxes, tg):
    import time as time_mod

    from fakes import init_data, msg

    guest, own = two_boxes.guest, two_boxes.owner
    data = make_zip({"2023-05-14.md": "старое".encode()})
    tg.files["zipid"] = data
    doc = {"file_name": "old.zip", "file_id": "zipid", "file_size": len(data), "mime_type": "application/zip"}
    run(guest.bot.handle_update(msg(7, sender=222, chat_id=222, document=doc)))
    run(guest.importer.step())
    rows = guest.db.q("SELECT day, source FROM entries")
    assert [(r["day"], r["source"]) for r in rows] == [("2023-05-14", "import")]
    assert own.db.q("SELECT * FROM entries") == [] and tg.to(own.uid) == []
    assert all(m["text"] != guest.bot.t.UNSUPPORTED for m in tg.to(222))
    now = time_mod.time()

    def act(action):
        r = run(guest.miniapp.process({"init_data": init_data(uid=222, auth=now), "action": action}, now))
        return r.status, json.loads(r.body)

    assert act("info")[1]["import_on"] is False  # Picker не настроен — кнопки нет
    status, body = act("import_link")
    assert status == 200 and body["ok"] is False and body["message"] == B["LINK_OFF"]
    guest.importer.links = Links(b"m" * 32, "https://log.test")
    assert act("info")[1]["import_on"] is True
    status, body = act("import_link")
    assert body["ok"] is True and body["url"].startswith("https://log.test/import/pick?t=")
    assert guest.importer.token_alive(guest.importer.links.parse(body["url"].split("?t=")[1])[1])
    # мини-приложение берёт ссылку заранее (openLink — только синхронно по нажатию): срок в ответе, каждая
    # повторная просьба — новая рабочая ссылка, прежняя действует до своего срока
    assert body["expires_in"] == int(importer.TOKEN_TTL)
    first = body["url"]
    second = act("import_link")[1]["url"]
    nonce = lambda url: guest.importer.links.parse(url.split("?t=")[1])[1]  # noqa: E731
    assert second != first and guest.importer.token_alive(nonce(first)) and guest.importer.token_alive(nonce(second))
    assert "expires_in" not in act("info")[1]



# --- ревью: бомбы, тексты пропущенных, свои файлы, ссылка, гонка даты, «ядовитые» файлы, пояс, потолок ----------------

def docx_bomb(mb: int = 49) -> bytes:
    """docx в десятки килобайт с word/document.xml на `mb` МБ."""
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        with z.open("word/document.xml", "w") as f:
            f.write(f'<?xml version="1.0"?><w:document xmlns:w="{w}"><w:body><w:p><w:r><w:t>'.encode())
            chunk = b"a" * (1024 * 1024)
            for _ in range(mb):
                f.write(chunk)
            f.write(b"</w:t></w:r></w:p></w:body></w:document>")
    return buf.getvalue()


def _cheap(fn):
    """→ (результат, секунды, пик памяти Python в байтах)."""
    import time
    import tracemalloc

    tracemalloc.start()
    t0 = time.perf_counter()
    try:
        out = fn()
    finally:
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
    return out, time.perf_counter() - t0, peak


def test_docx_bomb_skipped_from_drive_and_zip(cfg, tmp_path):
    bomb = docx_bomb()
    assert len(bomb) < 200_000
    with pytest.raises(importer.TooBig):
        importer.docx_text(bomb)
    # с Диска: пропуск «слишком большие», мало памяти и времени
    e = Env(cfg, tmp_path, {"bomb000000001": ("старое.docx", DOCX, bomb, "2023-01-01T00:00:00Z"),
                            "fine000000001": ("2023-05-14.md", "text/markdown", b"ok", "2023-05-14T00:00:00Z")})
    run(e.imp.start_drive(["bomb000000001", "fine000000001"]))
    _, secs, peak = _cheap(lambda: e.steps(1))
    assert secs < 2 and peak < 64 * 1024 * 1024
    row = e.db.one("SELECT state, reason, body FROM import_files WHERE drive_id='bomb000000001'")
    assert (row["state"], row["reason"], row["body"]) == ("skipped", "big", None)
    assert len(e.entries()) == 1 and B["SKIP"]["big"].format(n=1) in e.tg.sent[-1]["text"]
    e.db.close()
    # в zip: пропускается файл, а не весь архив; распакованный XML вычитается из общего предела
    p = tmp_path / "b.zip"
    p.write_bytes(make_zip({"bomb.docx": bomb, "2023-05-15.md": b"x"}))
    got, secs, peak = _cheap(lambda: importer.read_zip(p))
    assert secs < 2 and peak < 64 * 1024 * 1024
    assert {g["name"]: g["reason"] for g in got} == {"bomb.docx": "big", "2023-05-15.md": ""}
    _, _, used = importer._docx(make_docx(["абзац"]), importer.DOCX_XML_MAX)
    assert used > len("абзац")  # столько вычитается из предела архива


def test_skipped_files_keep_no_text(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    e.zip_import({"2023-05-14.md": "день".encode(), "a.txt": "без даты".encode(),
                  importer.INSTRUCTION_NAME: "служебное".encode(), "2023-05-16.md": "   ".encode(),
                  "huge.txt": ("й" * (importer.TEXT_MAX_CHARS + 1)).encode()})
    rows = e.db.q("SELECT state, reason, body FROM import_files")
    assert {r["state"] for r in rows if r["body"] is not None} == {"read", "wait"}
    assert {r["reason"] for r in rows if r["state"] == "skipped"} == {"big", "service", "empty"}
    e.steps(1)
    run(e.imp.on_answer(f"keep:{e.imp.active()['id']}"))
    e.steps(2)
    assert e.db.one("SELECT count(*) AS n FROM import_files WHERE body IS NOT NULL")["n"] == 0


def test_own_vetka_files_not_imported_again(cfg, tmp_path):
    from logbot import portrait as portrait_mod

    day = "# 14 мая 2023\n\n## 10:00\nзапись того дня\n"
    e = Env(cfg, tmp_path, {
        "dayfile000001": ("2023-05-14.md", "text/markdown", day.encode(), "2023-05-14T10:00:00Z"),
        "goneday000001": ("2023-05-13.md", "text/markdown", b"x", "2023-05-13T10:00:00Z"),
        "portrait00001": (portrait_mod.PATH, "text/markdown", "# Портрет\n".encode(), "2023-05-14T10:00:00Z"),
        "other00000001": ("2023-05-12.md", "text/markdown", b"x", "2023-05-12T10:00:00Z"),
        "mine000000001": ("2023-06-01.md", "text/markdown", "старое".encode(), "2023-06-01T10:00:00Z")})
    e.db.add_entry(source="tg", day="2023-05-14", time="10:00", text="запись того дня")
    e.db.x("INSERT INTO day_files(day, file_id, folder_id, created, parent_id) VALUES(?,?,?,?,?)",
           "2023-05-14", "dayfile000001", "vetkaroot0001", 1.0, "year2023f0001")
    e.db.x("INSERT INTO day_files_gone(file_id) VALUES(?)", "goneday000001")
    e.drive.parents = {"portrait00001": ["vetkaroot0001"], "other00000001": ["year2023f0001"]}
    run(e.imp.start_drive(["dayfile000001", "goneday000001", "portrait00001", "other00000001", "mine000000001"]))
    e.steps(2)
    assert [r["text"] for r in e.entries("2023-05-14")] == ["запись того дня"]  # день не изменился
    assert e.entries("2023-05-13") == [] and e.entries("2023-05-12") == []
    assert len(e.entries("2023-06-01")) == 1
    assert e.db.one("SELECT count(*) AS n FROM import_files WHERE reason='own'")["n"] == 4
    assert e.drive.reads == ["mine000000001"]  # свои файлы не скачиваются
    assert B["SKIP"]["service"].format(n=4) in e.tg.sent[-1]["text"]


def test_drive_own_ids_root_and_known_paths():
    from logbot import gdrive

    class Tokens:
        cfg = type("C", (), {"google_api": "https://g"})()

        def folder(self, uid):
            return "root0000001"

    d = gdrive.Drive(None, Tokens(), 1, day_text=lambda day: "")
    d._ids["Портрет.md"] = ("portr000001", "")
    assert d.own_ids() == {"root0000001", "portr000001"}


def test_link_kept_on_busy_and_no_drive(cfg, tmp_path):
    async def go():
        async with PageEnv(cfg, tmp_path) as p:
            t = p.token()
            nonce = p.e.links.parse(t)[1]
            await p.e.imp.start_drive(p.ids[:1])  # идёт другой импорт
            r = await p.client.post("/import/pick", json={"t": t, "ids": p.ids})
            assert r.status == 409 and p.e.imp.token_alive(nonce)
            p.e.db.x("UPDATE import_runs SET state='done'")
            p.e.drive.configured = False
            r = await p.client.post("/import/pick", json={"t": t, "ids": p.ids})
            assert r.status == 503 and p.e.imp.token_alive(nonce)
            p.e.drive.configured = True
            assert (await p.client.post("/import/pick", json={"t": t, "ids": p.ids})).status == 200
            assert not p.e.imp.token_alive(nonce)
            p.e.db.x("UPDATE import_runs SET state='done'")
            assert (await p.client.post("/import/pick", json={"t": t, "ids": p.ids})).status == 403

    run(go())


def test_own_date_after_ask_ttl_no_second_summary(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    e.zip_import({"x.txt": "без даты".encode()})
    e.steps(1)
    rid = e.imp.active()["id"]
    run(e.imp.on_answer(f"own:{rid}"))

    async def race():
        await e.imp.lock.acquire()  # шаг держит замок и закрывает вопрос по ASK_TTL
        task = asyncio.create_task(e.imp.on_text("01.02.2020"))
        await asyncio.sleep(0)
        e.imp._keep(rid)
        await e.imp._write(e.imp.active())
        e.imp.lock.release()
        return await task

    assert run(race()) is False
    e.steps(2)
    head = B["SUMMARY"].split("{")[0]
    assert sum(1 for m in e.tg.sent if m["text"].startswith(head)) == 1
    assert [r["day"] for r in e.entries()] == ["2022-03-01"]


def test_poison_files_do_not_block_import(cfg, tmp_path):
    e = Env(cfg, tmp_path)
    e.zip_import({"2023-05-14.md": b"a", "2023-05-15.md": b"b"})
    orig = e.imp._write_file

    def write(f):
        if f["name"] == "2023-05-15.md":
            raise RuntimeError("poison")
        return orig(f)

    e.imp._write_file = write
    e.steps(importer.TRIES + 1)
    row = e.db.one("SELECT state, reason, body FROM import_files WHERE name='2023-05-15.md'")
    assert (row["state"], row["reason"], row["body"]) == ("failed", "error", None)
    assert [r["day"] for r in e.entries()] == ["2023-05-14"] and e.imp.active() is None
    assert B["SKIP"]["error"].format(n=1) in e.tg.sent[-1]["text"]
    # чтение с Диска: исключение на одном файле — после TRIES попыток failed, остальные читаются
    e.drive.files = {"good000000001": ("2023-06-14.md", "text/markdown", b"a", "2023-06-14T00:00:00Z")}
    e.drive.broken = {"poison0000001"}
    run(e.imp.start_drive(["poison0000001", "good000000001"]))
    e.steps(importer.TRIES + 1)
    assert e.drive.metas.count("poison0000001") == importer.TRIES
    assert e.db.one("SELECT reason FROM import_files WHERE drive_id='poison0000001'")["reason"] == "error"
    assert len(e.entries("2023-06-14")) == 1 and e.imp.active() is None


def test_file_date_in_person_timezone(cfg, tmp_path):
    e = Env(cfg, tmp_path, {"late000000001": ("note.md", "text/markdown", "без даты".encode(),
                                              "2022-02-28T22:30:00Z")})  # в Никосии уже 1 марта
    fields = run(e.imp._read_one("late000000001"))
    assert fields["state"] == "wait" and fields["day"] == "2022-03-01"


def test_processing_pauses_when_guest_pool_is_full(cfg, tmp_path):
    e = Env(cfg, tmp_path, advisor=True)
    pool = {"full": False}
    e.advisor.budget = type("B", (), {"paused": lambda self: pool["full"]})()
    e.zip_import({f"2023-07-{d:02d}.md": f"день {d}".encode() for d in range(1, 4)})
    e.steps(1)
    assert e.imp.active()["state"] == "process"
    sent = len(e.tg.sent)
    pool["full"] = True
    e.steps(5)
    assert e.advisor.calls == [] and len(e.tg.sent) == sent  # пауза без сообщений
    assert e.imp.active()["state"] == "process"
    pool["full"] = False  # 1-е число: потолок снова свободен
    e.steps(5)
    assert e.advisor.calls.count("triage:import") == 1 and e.tg.sent[-1]["text"] == "что я заметила"
    assert e.imp.active() is None


def test_pool_refusal_is_pause_not_failure(cfg, tmp_path):
    e = Env(cfg, tmp_path, advisor=True)
    e.zip_import({f"2023-07-{d:02d}.md": f"день {d}".encode() for d in range(1, 4)})
    e.steps(1)
    e.advisor.pool = True
    e.steps(importer.TRIES + 2)  # разбор: отказ потолка — пачка не помечена, попытка не потрачена
    assert e.imp.active()["state"] == "process"
    assert e.db.one("SELECT count(*) AS n FROM import_entries WHERE processed IS NOT NULL")["n"] == 0
    assert int(e.imp._stats(e.imp.active()).get("fails") or 0) == 0
    e.advisor.pool = False
    e.steps(1)  # пачка разобрана, следующий шаг — «что я заметила»
    assert e.db.one("SELECT count(*) AS n FROM import_entries WHERE processed IS NULL")["n"] == 0
    e.advisor.pool = True
    e.steps(importer.TRIES + 2)  # сообщение не теряется
    assert e.imp.active()["state"] == "notice" and e.advisor.notices == []
    assert int(e.imp._stats(e.imp.active()).get("notice_fails") or 0) == 0
    e.advisor.pool = False
    e.steps(1)
    assert len(e.advisor.notices) == 1 and e.imp.active() is None


def test_import_pauses_at_pool_share(cfg, tmp_path):
    clock = Clock(NOW)
    control = Control(tmp_path / "control.db")
    limits = Limits(control, clock=clock)
    db = Db(tmp_path / "g.db")
    guest = GuestBudget(db, 222, limits, clock=clock)
    guest.usage = Recorder(db, TZ)
    budget = ImportBudget(guest, lambda: False, Recorder(db, TZ))
    edge = importer.IMPORT_POOL_SHARE * limits.pool_month()
    assert edge == 80.0

    async def call(est):
        async def go():
            return ("ok", {}), 0.0
        return await usage_mod.spend(budget, "triage:import", "m", est, go, lambda r: r[1])

    limits.add(777, edge - 0.1)  # другие гости потратили 79.9
    assert not budget.paused() and run(call(0.1))[0] == "ok"  # ровно до границы — можно
    with pytest.raises(LimitReached) as ei:
        run(call(0.2))  # за границу — нет, и дальше пауза
    assert ei.value.why == "pool" and budget.paused()
    fresh = ImportBudget(guest, lambda: False, Recorder(db, TZ))
    assert not fresh.paused()
    limits.add(777, 0.1)  # ровно 80 %
    assert fresh.paused() and not limits.pool_full()  # гостям потолок ещё открыт
    clock.advance(40 * 86400)  # новый месяц UTC
    assert not budget.paused() and not fresh.paused()
    db.close()
    control.close()


PICKER_HARNESS = r"""
const vm = require('vm');
const html = require('fs').readFileSync(0, 'utf8');
const code = html.split('<script>')[1].split('</script>')[0];
const els = {};
const el = () => ({ textContent: '', disabled: false, hidden: false });
const asked = [], posts = [];
let answer = true, cb = null;
const google = { picker: { Action: { PICKED: 'picked' }, ViewId: {}, Feature: {},
  DocsView: class { setIncludeFolders() { return this; } setSelectFolderEnabled() { return this; } setMimeTypes() { return this; } },
  PickerBuilder: class { constructor() { const s = this; ['setDeveloperKey', 'setAppId', 'setOAuthToken', 'addView',
    'enableFeature', 'setMaxItems'].forEach(m => { s[m] = () => s; }); }
    setCallback(f) { cb = f; return this; } build() { return { setVisible() {} }; } } } };
const ctx = { document: { getElementById: id => (els[id] = els[id] || el()), title: '' },
  history: { replaceState() {} }, location: { pathname: '/import/pick' }, google,
  window: { confirm: q => { asked.push(q); return answer; } }, JSON,
  fetch: (url, opt) => { posts.push(JSON.parse(opt.body).ids); return Promise.resolve({ ok: true, json: async () => ({ text: 'ok' }) }); } };
vm.createContext(ctx);
vm.runInContext(code, ctx);
vm.runInContext('token = "t"; pick();', ctx);
const doc = n => ({ action: 'picked', docs: [...Array(n)].map((_, i) => ({ id: 'f' + i, mimeType: 'text/plain' })) });
(async () => {
  answer = false; await cb(doc(2));
  answer = true;
  for (const n of [1, 3, 5, 11, 21]) await cb(doc(n));
  process.stdout.write(JSON.stringify({ asked, posts: posts.map(p => p.length) }));
})();
"""


@pytest.mark.skipif(not shutil.which("node"), reason="нет node")
def test_picker_page_confirms_before_import():
    """LOG-49: страница выбора спрашивает «Перенести N файлов?» с правильной формой числа; «Отмена» — запроса нет."""
    out = json.loads(subprocess.run(["node", "-e", PICKER_HARNESS], input=importer.page("k", "1-x.apps", "tok"),
                                    capture_output=True, text=True, check=True, timeout=30).stdout)
    assert out["asked"] == ["stub-confirm-few 2", "stub-confirm-one 1", "stub-confirm-few 3", "stub-confirm-many 5",
                            "stub-confirm-many 11", "stub-confirm-one 21"]
    assert out["posts"] == [1, 3, 5, 11, 21]  # на «Отмену» (2 файла) запроса нет
