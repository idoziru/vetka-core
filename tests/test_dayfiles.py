"""LOG-46: удаление дня через Google Диск — подставной Google (`googlefake.py`), без сети.

Человек удалил файл дня (корзина или навсегда) — день стирается вместе со всем выведенным; сбой Диска (401, 403, 500,
сеть, отключённый Диск) — ничего не стирается; папка «Vetka» в корзине — вопрос в чат, «Да» стирает, «Нет» — нет;
новые записи того же дня ложатся в новый файл без старого текста (и при записи «в пути»); записи, которых ещё не было
в файле, остаются; портрет пересобирается; поиск больше не находит день; повтор безопасен."""

from __future__ import annotations

import json
import logging

from logbot import dayfiles, diary, memory, portrait, reminders
from logbot.dayfiles import DayFiles, DayWatch, purge_day
from logbot.db import Db
from logbot.gdrive import Drive
from logbot.metrics import ANON_WHO
from logbot.outbox import FOLDER_WAIT, Outbox, day_text, save_day_text
from logbot.search import Search
from logbot.telegram import Scoped
from fakes import FakeTelegram, ready_guest, run
from test_gdrive import DAY, GUEST, drive_cfg, genv

DAY2 = "2026-12-09"
DAY3 = "2026-12-10"


class Box:
    """Ящик гостя для удаления дня: очередь на его Диск с хранилищем файлов дней, обход и вопрос, как в `build_box`."""

    def __init__(self, e, cfg, tmp_path, clock, name="g.db"):
        self.e, self.cfg, self.clock = e, cfg, clock
        self.db = Db(tmp_path / name)
        self.store = DayFiles(self.db)
        self.drive = Drive(e.session, e.tokens, GUEST, day_text=lambda d: day_text(self.db, d),
                           on_written=lambda d, t: save_day_text(self.db, d, t), store=self.store)
        self.notes: list[str] = []

        async def notify(text):
            self.notes.append(text)

        self.ob = Outbox(self.db, self.drive, cfg.media_dir, notify, clock=clock)
        self.tg = FakeTelegram()
        self.watch = DayWatch(self.db, self.store, self.drive, self.ob, Scoped(self.tg, {GUEST}), GUEST, clock=clock)
        self.ob.on_folder, self.ob.folder_ok = self.watch.paused, self.watch.kept
        self.ob.on_purged = lambda how, n: e.metrics.track_anon("day_purged")

    def say(self, text: str, time: str = "09:00", day: str = DAY, files=()) -> int:
        eid = self.db.add_entry(day=day, time=time, text=text,
                                attachments=[{"kind": "photo", "name": rel.rsplit("/", 1)[1]} for rel in files])
        self.ob.enqueue_entry(eid, [(rel, rel, "image/jpeg") for rel in files])
        return eid

    async def answer(self, action: str) -> str:
        """Кнопка текущего вопроса (`dq:<action>:<номер>`)."""
        q = self.db.get(dayfiles.QUESTION_KEY) or {}
        return await self.watch.on_answer(f"{action}:{q.get('id')}")

    async def sweep(self) -> None:
        self.clock.advance(dayfiles.SWEEP_GAP + 1)
        await self.watch.step()

    def file(self, day: str = DAY) -> dict:
        return self.e.google.files[self.store.get(day)["file_id"]]

    def live_days(self, day: str = DAY) -> list[bytes]:
        """Содержимое живых (не в корзине) файлов дня с этим именем."""
        g = self.e.google
        return [f["content"] for f in g.files.values() if f["name"] == f"{day}.md" and not g.trashed(f)]

    def purged_events(self) -> int:
        return self.e.control.conn.execute("SELECT count(*) FROM events WHERE who=? AND kind='day_purged'",
                                           (ANON_WHO,)).fetchone()[0]

    def count(self, sql: str, *args) -> int:
        return self.db.one(sql, *args)[0]


async def _box(e, cfg, tmp_path, clock, name="g.db") -> Box:
    ready_guest(e.control, GUEST)
    await e.connect_guest()
    return Box(e, cfg, tmp_path, clock, name)


def _photo(cfg, day: str = DAY, name: str = "0900.jpg") -> str:
    folder = cfg.media_dir / diary.media_dir(day)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(b"\xff\xd8JPEG")
    return f"{diary.media_dir(day)}/{name}"


def _derive(b: Box, eid: int, now: float) -> None:
    """Всё, что выводится из записи: память, портрет, цитаты, разборы, карта жизни, тяжесть, сводка, эмбеддинги."""
    db = b.db
    db.x("INSERT INTO threads(entry_id, text, created) VALUES(?,?,?)", eid, "нить", now)
    db.x("INSERT INTO practices(entry_id, practice, text, check_day, created) VALUES(?,?,?,?,?)",
         eid, "дыхание", "п", DAY2, now)
    db.x("INSERT INTO story_seeds(entry_id, text, created) VALUES(?,?,?)", eid, "семя", now)
    db.x("INSERT INTO heavy_entries(entry_id, severity, created) VALUES(?,?,?)", eid, 2, now)
    db.x("INSERT INTO arcs(entry_id, source, text, created) VALUES(?,?,?,?)", eid, "thread", "сюжет", now)
    db.x("INSERT INTO audio_chapters(entry_id, title, created) VALUES(?,?,?)", eid, "глава", now)
    db.x("INSERT INTO portrait(entry_id, day, time, category, text, created, updated) VALUES(?,?,?,?,?,?,?)",
         eid, DAY, "09:00", "helps", "помогает море", now, now)
    db.x("INSERT INTO portrait_rejected(entry_id, category, text, created) VALUES(?,?,?,?)", eid, "helps", "нет", now)
    db.x("INSERT INTO triage_log(at, mode, entry_ids) VALUES(?,?,?)", now, "batch", json.dumps([eid]))
    db.x("INSERT INTO bot_msgs(message_id, grp, kind, at, marked, text, entry_id) VALUES(?,?,?,?,?,?,?)",
         77, 77, "advice", now, now, "ответ про море", eid)
    db.x("INSERT INTO imported(post_id, entry_id, created) VALUES(?,?,?)", "p1", eid, now)
    db.x("INSERT INTO emb(hash, vec) SELECT hash, x'00' FROM chunks WHERE day=?", DAY)
    db.x("INSERT INTO life_map(day, decade, sphere) VALUES(?,?,?)", DAY, 1990, "семья")
    db.x("INSERT INTO life_map_days(day, done) VALUES(?,?)", DAY, now)
    db.add_review(DAY, DAY2, "<p>разбор про море</p>", now)
    db.add_review(DAY2, DAY3, "<p>другой разбор</p>", now)
    db.set(reminders.STATE_KEY, [{"start": DAY, "end": DAY, "step": "шаг"}, {"start": DAY3, "end": DAY3}])
    db.set(memory.SEVERITY_KEY, {DAY: 2, DAY2: 1})
    db.set(memory.SUMMARY_KEY, {"text": f"{DAY}: море", "entry_ids": [], "updated": now})
    db.set(memory.PORTRAIT_FILE_KEY, {"dirty": False, "put_at": now})


def test_trashed_file_purges_day_and_derived(cfg, tmp_path, clock, caplog):
    """Файл дня в корзине (сам файл): день стирается целиком со всем выведенным; запись, которой ещё не было в файле,
    остаётся и ложится в новый файл; журнал без даты; метрика обезличенная; повтор ничего не меняет."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            b = await _box(e, cfg, tmp_path, clock)
            rel = _photo(cfg)
            e1 = b.say("утро про море", files=[rel])
            e2 = b.say("вечер", "21:00")
            b.say("другой день", day=DAY2)
            await b.ob.step()
            assert [h["day"] for h in Search(b.db).words("море")] == [DAY]
            _derive(b, e1, clock())
            fid = b.store.get(DAY)["file_id"]
            e.google.files[fid]["trashed"] = True  # человек отправил файл дня в корзину
            pending = b.say("после удаления", "22:00")  # ещё не уходила на Диск
            with caplog.at_level(logging.INFO):
                await b.sweep()
            db = b.db
            out = {
                "entries": [r["id"] for r in db.q("SELECT id FROM entries WHERE day=? ORDER BY id", DAY)],
                "days": db.one("SELECT text FROM days WHERE day=?", DAY),
                "chunks": b.count("SELECT count(*) FROM chunks WHERE day=?", DAY),
                "fts": b.count("SELECT count(*) FROM chunks_fts"),
                "search": Search(db).words("море"),
                "tables": {t: b.count(f"SELECT count(*) FROM {t}") for t in (
                    "threads", "practices", "story_seeds", "heavy_entries", "arcs", "audio_chapters", "portrait",
                    "portrait_rejected", "triage_log", "bot_msgs", "imported", "emb", "life_map", "life_map_days")},
                "reviews": [r["start"] for r in db.recent_reviews()],
                "steps": db.get(reminders.STATE_KEY),
                "severity": db.get(memory.SEVERITY_KEY),
                "summary": db.get(memory.SUMMARY_KEY),
                "portrait_state": db.get(memory.PORTRAIT_FILE_KEY),
                "photo": (cfg.media_dir / rel).exists(),
                "files_row": b.count("SELECT count(*) FROM files WHERE path=?", rel),
                "jobs": b.count("SELECT count(*) FROM jobs WHERE day=? AND kind!='append'", DAY),
                "rec": b.store.get(DAY), "gone": b.store.is_gone(fid), "gen": b.store.generation(),
                "events": b.purged_events(),
            }
            pf = portrait.PortraitFile(db, b.ob, clock=clock)
            out["portrait_rebuilt"] = pf.step()
            out["portrait_text"] = portrait.render(db)
            out["again"] = purge_day(db, cfg.media_dir, DAY)  # повтор: стирать нечего, запись в очереди цела
            await b.ob.step()
            out["new_day"] = b.live_days()
            out["old_file"] = e.google.files[fid]["content"].decode()
            out["local_day"] = db.one("SELECT text FROM days WHERE day=?", DAY)["text"]
            out["day2"] = db.one("SELECT text FROM days WHERE day=?", DAY2)["text"]
            await b.sweep()
            out["events_after"] = b.purged_events()
            db.close()
            return out, pending, e1, e2

    out, pending, e1, e2 = run(go())
    assert out["entries"] == [pending] and out["days"] is None and out["chunks"] == 0 and out["search"] == []
    assert out["fts"] == 1  # остался только фрагмент другого дня
    assert all(n == 0 for n in out["tables"].values()), out["tables"]
    assert out["reviews"] == [DAY2] and out["steps"] == [{"start": DAY3, "end": DAY3}]
    assert out["severity"] == {DAY2: 1} and out["summary"] is None
    assert out["portrait_state"] == {"dirty": True} and out["portrait_rebuilt"] is True
    assert DAY not in out["portrait_text"] and "море" not in out["portrait_text"]
    assert out["photo"] is False and out["files_row"] == 0 and out["jobs"] == 0
    assert out["rec"] is None and out["gone"] is True and out["gen"] == 1 and out["events"] == 1
    # новая запись того же дня — в новом файле и только она; старый файл в корзине не тронут
    assert out["new_day"] == ["## 22:00\nпосле удаления\n".encode()]
    assert "утро про море" in out["old_file"] and out["local_day"] == "## 22:00\nпосле удаления\n"
    assert out["day2"] == "## 09:00\nдругой день\n"
    assert out["again"] == 0 and out["events_after"] == 1  # повтор ничего не стирает и не считает
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "drive: day purged (trashed), entries=2" in logs
    assert DAY not in logs and "море" not in logs and "12-08" not in logs


def test_gone_file_purges(cfg, tmp_path, clock, caplog):
    """Файл дня удалён навсегда (404), папка «Vetka» жива: день стирается."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            b = await _box(e, cfg, tmp_path, clock)
            b.say("старое")
            await b.ob.step()
            del e.google.files[b.store.get(DAY)["file_id"]]
            with caplog.at_level(logging.INFO):
                await b.sweep()
            res = b.count("SELECT count(*) FROM entries"), b.store.get(DAY), b.purged_events()
            b.db.close()
            return res

    n, rec, events = run(go())
    assert n == 0 and rec is None and events == 1
    assert "drive: day purged (gone), entries=1" in caplog.text


def _fault(e, how: str) -> None:
    if how == "401":
        e.google.always_401 = True
    elif how in ("403", "500"):
        e.google.meta_status = int(how)
    elif how == "network":
        e.google.meta_drop = True
    else:
        e.control.drive_disconnect(GUEST)


def test_no_purge_on_errors(cfg, tmp_path, clock):
    """401 (повторный), 403, 500, обрыв сети, отключённый Диск: ни обход, ни проверка перед записью не стирают день,
    даже если файл на самом деле в корзине."""
    async def go(how):
        async with genv(drive_cfg(cfg), tmp_path / how) as e:
            b = await _box(e, cfg, tmp_path / how, clock)
            b.say("старое")
            await b.ob.step()
            fid = b.store.get(DAY)["file_id"]
            e.google.files[fid]["trashed"] = True
            _fault(e, how)
            await b.sweep()
            b.say("новое", "10:00")
            await b.ob.step()
            res = ([r["text"] for r in b.db.q("SELECT text FROM entries ORDER BY id")], b.store.get(DAY) is not None,
                   b.store.generation(), b.purged_events())
            b.db.close()
            return res

    for how in ("401", "403", "500", "network", "disconnected"):
        (tmp_path / how).mkdir()
        texts, rec, gen, events = run(go(how))
        assert texts == ["старое", "новое"] and rec and gen == 0 and events == 0, how


def test_no_resurrection_same_day(cfg, tmp_path, clock):
    """Файл удалили (в корзину или навсегда), человек говорит ещё в тот же день: проверка перед записью стирает
    день, новая запись — в новом файле и только она; день в `days` и поиск — тоже без старого текста."""
    async def go(how):
        async with genv(drive_cfg(cfg), tmp_path / how) as e:
            b = await _box(e, cfg, tmp_path / how, clock)
            b.say("старое утро")
            await b.ob.step()
            fid = b.store.get(DAY)["file_id"]
            if how == "trashed":
                e.google.files[fid]["trashed"] = True
            else:
                del e.google.files[fid]
            b.say("новое", "11:00")
            await b.ob.step()
            res = (b.live_days(), b.db.one("SELECT text FROM days WHERE day=?", DAY)["text"],
                   Search(b.db).words("утро"), b.store.get(DAY)["file_id"] != fid, b.db.queue_len())
            b.db.close()
            return res

    for how in ("trashed", "gone"):
        (tmp_path / how).mkdir()
        live, local, hits, new_id, queue = run(go(how))
        assert live == ["## 11:00\nновое\n".encode()] and local == "## 11:00\nновое\n", how
        assert hits == [] and new_id and queue == 0, how


def test_restored_file_not_overwritten(cfg, tmp_path, clock):
    """День стёрт, потом файл восстановили из корзины: новая запись дня не перезаписывает восстановленный файл,
    а ложится в новый (id стёртого файла помнится без даты)."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            b = await _box(e, cfg, tmp_path, clock)
            b.say("старое")
            await b.ob.step()
            fid = b.store.get(DAY)["file_id"]
            e.google.files[fid]["trashed"] = True
            await b.sweep()
            e.google.files[fid]["trashed"] = False  # человек восстановил файл
            b.say("новое", "12:00")
            await b.ob.step()
            res = e.google.files[fid]["content"], sorted(b.live_days()), b.store.get(DAY)["file_id"] != fid
            b.db.close()
            return res

    old, live, new_id = run(go())
    assert old == "## 09:00\nстарое\n".encode() and new_id
    assert live == sorted(["## 09:00\nстарое\n".encode(), "## 12:00\nновое\n".encode()])


def test_write_in_flight_does_not_store_old_text(cfg, tmp_path, clock):
    """Запись файла дня уже ушла с текстом, а день в это время стёрли: старый текст не попадает в `days` и поиск
    (поколение `day_purge_gen`), задача повторится. Запись «в пути» не стёрта: в файле её ещё не было."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            b = await _box(e, cfg, tmp_path, clock)
            b.say("старое")
            await b.ob.step()

            async def purge_now(f):
                e.google.on_upload = None
                purge_day(b.db, cfg.media_dir, DAY)

            e.google.on_upload = purge_now
            b.say("новое", "13:00")
            await b.ob.step()
            res = (b.db.one("SELECT text FROM days WHERE day=?", DAY), Search(b.db).words("старое"),
                   b.db.get("outbox_fails"), [r["text"] for r in b.db.q("SELECT text FROM entries")])
            b.db.close()
            return res

    local, hits, fails, entries = run(go())
    assert local is None and hits == [] and fails == 1 and entries == ["новое"]


def test_folder_trashed_asks_then_yes(cfg, tmp_path, clock):
    """Папка «Vetka» в корзине: молча не стираем — один вопрос в чат с двумя кнопками, не чаще раза в сутки; новые
    файлы ждут (без новой папки и без «очередь застряла»); «Да» стирает дни из папки, потом новая папка и новый файл
    только с новой записью."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            b = await _box(e, cfg, tmp_path, clock)
            b.say("первый день")
            b.say("второй день", day=DAY2)
            await b.ob.step()
            root = e.control.drive_get(GUEST).folder_id
            e.google.files[root]["trashed"] = True
            await b.sweep()
            await b.sweep()  # через час — второй раз не спрашиваем
            asked = list(b.tg.to(GUEST))
            fresh = b.say("третий день", day=DAY3)
            await b.ob.step()
            job = b.db.one("SELECT next_at, attempts FROM jobs WHERE done_at IS NULL ORDER BY id LIMIT 1")
            waited = (job["next_at"] - clock(), job["attempts"], b.db.get("outbox_fails", 0),
                      len([f for f in e.google.folders(GUEST) if not f["trashed"]]),
                      b.count("SELECT count(*) FROM entries"))
            answer = await b.answer("yes")
            after = ([r["id"] for r in b.db.q("SELECT id FROM entries")], b.db.get(dayfiles.QUESTION_KEY),
                     b.purged_events())
            await b.ob.step()
            new_root = e.control.drive_get(GUEST).folder_id
            res = asked, waited, answer, after, fresh, new_root != root, b.live_days(DAY3), b.live_days(DAY), b.notes
            b.db.close()
            return res

    asked, waited, answer, after, fresh, new_folder, day3, day1, notes = run(go())
    assert len(asked) == 1
    keys = [[btn["callback_data"] for btn in row] for row in asked[0]["reply_markup"]["inline_keyboard"]]
    assert keys == [["dq:yes:1", "dq:no:1"]] and asked[0]["text"] == dayfiles.Q_TEXT.format(n=2)
    assert waited == (FOLDER_WAIT, 0, 0, 0, 3)  # ждём без сбоя, новой папки нет, записи целы
    assert answer == dayfiles.A_FORGOT and after == ([fresh], None, 2)
    assert new_folder and day3 == ["## 09:00\nтретий день\n".encode()] and day1 == [] and notes == []


def test_folder_trashed_no_keeps(cfg, tmp_path, clock):
    """Ответ «нет» (`dq:no`): ничего не стирается; записи этих дней идут в свои файлы; новые файлы ждут папку, и
    тогда вопрос повторяется — не раньше чем через сутки. Папку восстановили — всё пишется в неё, вопроса больше нет."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            b = await _box(e, cfg, tmp_path, clock)
            b.say("первый")
            await b.ob.step()
            root = e.control.drive_get(GUEST).folder_id
            e.google.files[root]["trashed"] = True
            await b.sweep()
            answer = await b.answer("no")
            b.say("ещё", "10:00")
            await b.ob.step()
            same_file = b.file()["content"].decode()
            await b.sweep()
            asked_soon = len(b.tg.to(GUEST))
            b.say("новый день", day=DAY2)
            await b.ob.step()  # новый файл в папке в корзине — ждёт
            clock.advance(dayfiles.ASK_EVERY)
            await b.sweep()
            asked_later = len(b.tg.to(GUEST))
            e.google.files[root]["trashed"] = False  # человек восстановил папку
            clock.advance(FOLDER_WAIT + 1)
            await b.ob.step()
            await b.sweep()
            res = (answer, same_file, asked_soon, asked_later, b.count("SELECT count(*) FROM entries"),
                   b.db.queue_len(), e.control.drive_get(GUEST).folder_id == root, b.db.get(dayfiles.QUESTION_KEY),
                   b.purged_events())
            b.db.close()
            return res

    answer, same_file, soon, later, entries, queue, same_root, question, events = run(go())
    assert answer == dayfiles.A_KEPT and same_file == "## 09:00\nпервый\n\n## 10:00\nещё\n"
    assert soon == 1 and later == 2 and entries == 3 and queue == 0 and same_root and question is None
    assert events == 0


def test_answer_without_question_is_stale(cfg, tmp_path, clock):
    """Кнопка без вопроса (уже ответили) — ответ `A_STALE`, ничего не делается; чужие данные — тишина."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            b = await _box(e, cfg, tmp_path, clock)
            res = (await b.watch.on_answer("yes:1"), await b.watch.on_answer("no:1"), await b.watch.on_answer("yes"),
                   await b.watch.on_answer("maybe:1"))
            b.db.close()
            return res

    assert run(go()) == (dayfiles.A_STALE, dayfiles.A_STALE, dayfiles.A_STALE, "")


def test_days_before_log46_are_seeded(cfg, tmp_path, clock):
    """Дни, записанные до сохранения id файлов, привязываются обходом по имени — и тоже стираются по удалению."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            db = Db(tmp_path / "g.db")
            old = e.drive_for(GUEST, db)  # без хранилища: как до LOG-46

            async def notify(text):
                pass

            ob = Outbox(db, old, cfg.media_dir, notify, clock=clock)
            ob.enqueue_entry(db.add_entry(day=DAY, time="09:00", text="давнее"), [])
            await ob.step()
            db.close()
            b = Box(e, cfg, tmp_path, clock)
            await b.sweep()
            seeded = b.store.get(DAY) is not None and b.db.get(dayfiles.SEEDED_KEY)
            b.file()["trashed"] = True
            await b.sweep()
            res = seeded, b.count("SELECT count(*) FROM entries"), b.store.get(DAY)
            b.db.close()
            return res

    seeded, entries, rec = run(go())
    assert seeded is True and entries == 0 and rec is None



def test_year_folder_trashed_asks_and_new_day_goes_live(cfg, tmp_path, clock):
    """В корзину отправили папку года: дни в ней — вопрос, а не молчаливое удаление; запись нового дня ложится в
    новую живую папку года, а не в корзину, и «Да» её не стирает."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            b = await _box(e, cfg, tmp_path, clock)
            b.say("старый день")
            await b.ob.step()
            year = e.google.files[b.file()["parents"][0]]
            year["trashed"] = True
            await b.sweep()
            asked = len(b.tg.to(GUEST))
            b.say("новый день", day=DAY3)
            await b.ob.step()
            new_parent = e.google.files[b.file(DAY3)["parents"][0]]
            answer = await b.answer("yes")
            res = (asked, new_parent["id"] != year["id"], e.google.trashed(new_parent), answer,
                   [r["text"] for r in b.db.q("SELECT text FROM entries")], b.live_days(DAY3))
            b.db.close()
            return res

    asked, new_year, trashed, answer, texts, day3 = run(go())
    assert asked == 1 and new_year and trashed is False and answer == dayfiles.A_FORGOT
    assert texts == ["новый день"] and day3 == ["## 09:00\nновый день\n".encode()]


def test_failed_write_then_trash_keeps_unsent_entry(cfg, tmp_path, clock):
    """Запись дня не дошла до Диска (5xx: `sent_block` есть, `sent=0`), потом человек удалил файл: стирается только
    то, что было в файле; несостоявшаяся запись остаётся и ложится в новый файл (сценарий ревью)."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            b = await _box(e, cfg, tmp_path, clock)
            b.say("старое")
            await b.ob.step()
            fid = b.store.get(DAY)["file_id"]

            async def boom(f):
                raise RuntimeError("500")

            e.google.on_upload = boom
            new = b.say("новое после", "10:00")
            await b.ob.step()
            row = b.db.entry(new)
            before = (row["sent"], row["sent_block"] is not None)
            e.google.on_upload = None
            e.google.files[fid]["trashed"] = True
            await b.sweep()
            left = [r["text"] for r in b.db.q("SELECT text FROM entries")]
            clock.advance(3600)
            await b.ob.step()
            res = before, left, b.live_days(), b.db.queue_len()
            b.db.close()
            return res

    before, left, live, queue = run(go())
    assert before == (0, True) and left == ["новое после"]
    assert live == ["## 10:00\nновое после\n".encode()] and queue == 0


def test_year_folder_no_then_trash_autoempty(cfg, tmp_path, clock):
    """Папка года в корзине, человек ответил «Нет», потом корзина очистилась (файл и папка года — 404, «Vetka» жива):
    это не удаление файла — день не стирается молча, его записи ложатся в новый файл (сценарий ревью)."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            b = await _box(e, cfg, tmp_path, clock)
            b.say("старый день")
            await b.ob.step()
            fid = b.store.get(DAY)["file_id"]
            year = e.google.files[b.file()["parents"][0]]
            year["trashed"] = True
            await b.sweep()
            await b.answer("no")
            del e.google.files[fid]
            del e.google.files[year["id"]]
            await b.sweep()
            left = [r["text"] for r in b.db.q("SELECT text FROM entries")]
            b.say("ещё", "10:00")
            await b.ob.step()
            res = left, b.live_days(), b.purged_events(), len(b.tg.to(GUEST))
            b.db.close()
            return res

    left, live, events, asked = run(go())
    assert left == ["старый день"] and events == 0 and asked == 1
    assert live == ["## 09:00\nстарый день\n\n## 10:00\nещё\n".encode()]


def test_year_folder_deleted_forever_asks(cfg, tmp_path, clock):
    """Папку года стёрли навсегда, минуя корзину (файл и папка — 404): не молча — вопрос; запись дня ждёт ответа."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            b = await _box(e, cfg, tmp_path, clock)
            b.say("день")
            await b.ob.step()
            fid = b.store.get(DAY)["file_id"]
            year = b.file()["parents"][0]
            del e.google.files[fid]
            del e.google.files[year]
            b.say("ещё", "10:00")
            await b.ob.step()  # файла и папки года нет: запись ждёт, обход спрашивает
            await b.sweep()
            res = (b.count("SELECT count(*) FROM entries"), b.db.get("outbox_fails", 0), len(b.tg.to(GUEST)),
                   b.db.get(dayfiles.QUESTION_KEY)["days"])
            answer = await b.answer("yes")
            res += (answer, b.count("SELECT count(*) FROM entries"))
            b.db.close()
            return res

    entries, fails, asked, days, answer, after = run(go())
    assert entries == 2 and fails == 0 and asked == 1 and days == [DAY]
    assert answer == dayfiles.A_FORGOT and after == 1  # «ещё» в файл не уходила — остаётся


def test_moved_file_is_not_deleted(cfg, tmp_path, clock):
    """Файл дня перенесли в общий диск (без `supportsAllDrives` Drive ответил бы 404) или в другую папку: это не
    удаление — день цел, привязка снята, новые записи — в новый файл."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            b = await _box(e, cfg, tmp_path, clock)
            b.say("в общий диск")
            b.say("в другую папку", day=DAY2)
            await b.ob.step()
            shared = b.file()
            shared.update(shared_drive=True, parents=["SHARED"])
            b.file(DAY2)["parents"] = [e.control.drive_get(GUEST).folder_id]
            await b.sweep()
            res = (b.count("SELECT count(*) FROM entries"), b.store.get(DAY), b.store.get(DAY2), b.purged_events(),
                   all(r["query"].get("supportsAllDrives") == "true" for r in e.google.requests
                       if r["method"] == "GET" and r["path"].startswith("/drive/v3/files/")))
            b.db.close()
            return res

    entries, rec1, rec2, events, all_drives = run(go())
    assert entries == 2 and rec1 is None and rec2 is None and events == 0 and all_drives


def test_stale_button_and_yes_skips_moved(cfg, tmp_path, clock):
    """Вопрос задан снова: кнопка прежнего вопроса — ответ `A_STALE`, ничего не стирается. «Да» не стирает день,
    чей файл человек перенёс в другое место."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            b = await _box(e, cfg, tmp_path, clock)
            b.say("первый")
            b.say("второй", day=DAY2)
            await b.ob.step()
            root = e.control.drive_get(GUEST).folder_id
            e.google.files[root]["trashed"] = True
            await b.sweep()
            clock.advance(dayfiles.ASK_EVERY)
            await b.sweep()  # ответа нет — через сутки вопрос снова, с новым номером
            ids = [m["reply_markup"]["inline_keyboard"][0][0]["callback_data"] for m in b.tg.to(GUEST)]
            stale = await b.watch.on_answer("yes:1")
            after_stale = b.count("SELECT count(*) FROM entries")
            b.file(DAY2)["parents"] = ["ELSEWHERE"]  # второй файл человек перенёс из папки
            answer = await b.answer("yes")
            res = (ids, stale, after_stale, answer, [r["text"] for r in b.db.q("SELECT text FROM entries")],
                   b.store.get(DAY2))
            b.db.close()
            return res

    ids, stale, after_stale, answer, left, rec2 = run(go())
    assert ids == ["dq:yes:1", "dq:yes:2"] and stale == dayfiles.A_STALE and after_stale == 2
    assert answer == dayfiles.A_FORGOT and left == ["второй"] and rec2 is None


def test_rate_limit_is_not_a_failure(cfg, tmp_path, clock):
    """Квота Google (429, 403 `rateLimitExceeded`) — не сбой: очередь ждёт без счёта сбоев и «очередь застряла»,
    обход ничего не стирает и продолжится в следующий раз."""
    from logbot.outbox import RATE_WAIT

    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            b = await _box(e, cfg, tmp_path, clock)
            b.say("день")
            await b.ob.step()
            b.file()["trashed"] = True
            out = []
            for status, reason in ((429, ""), (403, "rateLimitExceeded"), (403, "userRateLimitExceeded")):
                e.google.meta_status, e.google.meta_reason = status, reason
                b.say("ещё", "10:00")
                await b.ob.step()
                job = b.db.one("SELECT next_at, attempts FROM jobs WHERE done_at IS NULL ORDER BY id LIMIT 1")
                await b.sweep()
                out.append((job["next_at"] - clock() + dayfiles.SWEEP_GAP + 1, job["attempts"],
                            b.db.get("outbox_fails", 0), b.count("SELECT count(*) FROM entries WHERE text='день'")))
            b.db.close()
            return out

    assert run(go()) == [(RATE_WAIT, 0, 0, 1)] * 3


def test_media_orphans_swept(cfg, tmp_path, clock):
    """Сбой между транзакцией удаления и стиранием файлов: обход убирает вложения без записи — только в
    `media/<год>/<день>/` и только старше часа; вложения живых записей и свежие файлы не трогает."""
    import os

    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            b = await _box(e, cfg, tmp_path, clock)
            kept = _photo(cfg, name="0900.jpg")
            b.say("с фото", files=[kept])
            orphan, fresh = _photo(cfg, name="1000.jpg"), _photo(cfg, name="1100.jpg")
            other = cfg.media_dir / "notes.txt"
            other.write_text("x")
            old = clock() - dayfiles.MEDIA_GRACE - 10
            for p in (kept, orphan):
                os.utime(cfg.media_dir / p, (old, old))
            os.utime(other, (old, old))
            soon = clock() + dayfiles.SWEEP_GAP  # за секунду до обхода
            os.utime(cfg.media_dir / fresh, (soon, soon))
            await b.sweep()
            res = {p: (cfg.media_dir / p).exists() for p in (kept, orphan, fresh)}, other.exists()
            b.db.close()
            return res, kept, orphan, fresh

    (exists, other), kept, orphan, fresh = run(go())
    assert exists == {kept: True, orphan: False, fresh: True} and other


def test_sweep_checks_recent_days_and_a_slice(cfg, tmp_path, clock):
    """Обход: свежие дни — каждый раз, старые — срезом (каждый примерно раз в `SWEEP_SLICE` суток)."""
    import datetime as dt

    db = Db(tmp_path / "s.db")
    store = DayFiles(db)
    today = dt.datetime.fromtimestamp(clock(), dt.timezone.utc).date()
    days = [(today - dt.timedelta(days=n)).isoformat() for n in range(0, 400)]
    for i, d in enumerate(days):
        store.put(d, f"F{i}", "R", "Y")
    watch = DayWatch(db, store, None, None, None, GUEST, clock=clock)
    seen: dict[str, int] = {}
    for _ in range(dayfiles.SWEEP_SLICE):
        for d in watch.due(clock()):
            seen[d] = seen.get(d, 0) + 1
        clock.advance(86400)
    first = watch.due(clock())
    db.close()
    recent = [d for d in days if d >= (today - dt.timedelta(days=dayfiles.SWEEP_RECENT)).isoformat()]
    assert set(seen) == set(days) and all(seen[d] == 1 for d in days if d not in recent)
    assert len(first) < 60
