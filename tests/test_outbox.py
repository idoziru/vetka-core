import json

from logbot import diary, texts
from logbot.outbox import Outbox, backoff
from fakes import run


def make(db, bridge, cfg, clock, transcribe=None):
    notes = []

    async def notify(text):
        notes.append(text)

    ob = Outbox(db, bridge, cfg.media_dir, notify, transcribe=transcribe, clock=clock)
    return ob, notes


def add_text(db, ob, time, text, day="2026-12-08"):
    eid = db.add_entry(day=day, time=time, text=text)
    ob.enqueue_entry(eid, [])
    return eid


def test_fifo_order(db, bridge, cfg, clock):
    ob, _ = make(db, bridge, cfg, clock)
    add_text(db, ob, "09:00", "раз")
    add_text(db, ob, "09:05", "два")
    ob.enqueue("mark", {"ts_ms": 5})
    run(ob.step())
    assert [c[0] for c in bridge.calls] == ["append", "append", "mark"]
    assert bridge.files["2026/2026-12-08.md"] == "## 09:00\nраз\n\n## 09:05\nдва\n"
    assert db.queue_len() == 0


def test_backoff_growth():
    assert [backoff(n) for n in (1, 2, 3, 7, 8, 20)] == [30, 60, 120, 1920, 3600, 3600]


def test_failure_keeps_order_and_backs_off(db, bridge, cfg, clock):
    ob, _ = make(db, bridge, cfg, clock)
    a = add_text(db, ob, "09:00", "раз")
    add_text(db, ob, "09:05", "два")
    bridge.down = True
    run(ob.step())
    head = db.open_jobs()[0]
    assert head["attempts"] == 1 and head["next_at"] == clock() + 30
    bridge.down = False
    run(ob.step())  # пауза ещё не вышла
    assert db.queue_len() == 2
    clock.advance(31)
    run(ob.step())
    assert db.queue_len() == 0 and db.entry(a)["sent"] == 1
    assert bridge.files["2026/2026-12-08.md"].index("раз") < bridge.files["2026/2026-12-08.md"].index("два")


def test_no_bridge_accumulates(db, cfg, clock):
    class NoBridge:
        configured = False

        async def call(self, *a, **k):
            raise AssertionError("must not call")

    ob, _ = make(db, NoBridge(), cfg, clock)
    add_text(db, ob, "09:00", "раз")
    run(ob.step())
    assert db.queue_len() == 1


def test_lost_response_no_duplicate(db, bridge, cfg, clock):
    ob, _ = make(db, bridge, cfg, clock)
    eid = add_text(db, ob, "09:00", "раз")
    bridge.lose_response_once.add("append")
    run(ob.step())
    assert db.queue_len() == 1 and db.entry(eid)["sent"] == 0
    clock.advance(60)
    run(ob.step())
    assert bridge.files["2026/2026-12-08.md"].count("раз") == 1
    assert db.entry(eid)["sent"] == 1 and db.queue_len() == 0


def test_patch_after_append(db, bridge, cfg, clock):
    ob, _ = make(db, bridge, cfg, clock)
    a = add_text(db, ob, "09:00", "раз")
    add_text(db, ob, "09:05", "два")
    run(ob.step())
    db.update_entry(a, place="Лимасол")
    ob.enqueue_patch(a)
    run(ob.step())
    assert bridge.files["2026/2026-12-08.md"] == "## 09:00\nраз\nМесто: Лимасол\n\n## 09:05\nдва\n"
    assert db.entry(a)["sent_block"].endswith("Место: Лимасол\n")


def test_patch_skips_hand_edited_block(db, bridge, cfg, clock):
    ob, _ = make(db, bridge, cfg, clock)
    a = add_text(db, ob, "09:00", "раз")
    run(ob.step())
    bridge.files["2026/2026-12-08.md"] = "## 09:00\nраз, поправил руками\n"
    db.update_entry(a, place="Пафос")
    ob.enqueue_patch(a)
    run(ob.step())
    assert bridge.files["2026/2026-12-08.md"] == "## 09:00\nраз, поправил руками\n"
    assert db.queue_len() == 0


def test_place_arrived_while_in_flight(db, bridge, cfg, clock):
    ob, _ = make(db, bridge, cfg, clock)
    eid = add_text(db, ob, "09:00", "раз")
    orig = bridge._do

    def do(op, p):
        if op == "append":
            db.update_entry(eid, place="Ларнака")  # место пришло, пока блок в пути
        return orig(op, p)

    bridge._do = do
    run(ob.step())
    bridge._do = orig
    run(ob.step())
    assert bridge.files["2026/2026-12-08.md"] == "## 09:00\nраз\nМесто: Ларнака\n"


def test_one_alert_after_10_failures(db, bridge, cfg, clock):
    ob, notes = make(db, bridge, cfg, clock)
    add_text(db, ob, "09:00", "раз")
    bridge.down = True
    for _ in range(12):
        run(ob.step())
        clock.advance(4000)
    assert notes.count(texts.QUEUE_STUCK.format(n=10)) == 1 and len(notes) == 1
    bridge.down = False
    run(ob.step())
    assert notes[-1] == texts.QUEUE_RECOVERED


def test_put_file_then_append(db, bridge, cfg, clock):
    ob, _ = make(db, bridge, cfg, clock)
    (cfg.media_dir / "2026/2026-12-08").mkdir(parents=True)
    (cfg.media_dir / "2026/2026-12-08/0900.jpg").write_bytes(b"JPG")
    eid = db.add_entry(day="2026-12-08", time="09:00", text="кот",
                       attachments=[{"kind": "photo", "name": "0900.jpg"}])
    ob.enqueue_entry(eid, [("2026/2026-12-08/0900.jpg", "2026/2026-12-08/0900.jpg", "image/jpeg")])
    run(ob.step())
    assert [c[0] for c in bridge.calls] == ["put_file", "append"]
    assert bridge.blobs["2026/2026-12-08/0900.jpg"] == b"JPG"
    assert db.one("SELECT url FROM files")[0].endswith("0900.jpg")
    assert "![фото](2026-12-08/0900.jpg)" in bridge.files["2026/2026-12-08.md"]


def test_put_file_missing_local_skipped(db, bridge, cfg, clock):
    """Локального файла нет: put_file пропускается без вызова моста и без ошибки, очередь идёт дальше."""
    ob, _ = make(db, bridge, cfg, clock)
    eid = db.add_entry(day="2026-12-08", time="09:00", text="кот",
                       attachments=[{"kind": "photo", "name": "0900.jpg"}])
    ob.enqueue_entry(eid, [("2026/2026-12-08/0900.jpg", "2026/2026-12-08/0900.jpg", "image/jpeg")])
    run(ob.step())
    assert [c[0] for c in bridge.calls] == ["append"]
    assert "2026/2026-12-08/0900.jpg" not in bridge.blobs
    assert db.queue_len() == 0 and db.entry(eid)["sent"] == 1
    assert db.get("outbox_fails", 0) == 0


def test_waits_for_transcription_then_patches(db, bridge, cfg, clock):
    outcomes = ["fail", "fail", "fail", "Привет из голоса"]

    async def transcribe(path):
        r = outcomes.pop(0)
        if r == "fail":
            raise RuntimeError("api")
        return r

    ob, notes = make(db, bridge, cfg, clock, transcribe)
    eid = db.add_entry(day="2026-12-08", time="09:00", voice_path="x.ogg", tr_state="pending",
                       attachments=[{"kind": "voice", "name": "0900.ogg"}])
    ob.enqueue_entry(eid, [])
    add_text(db, ob, "09:01", "после голоса")
    run(ob.step())
    assert bridge.calls == [] and notes == [texts.TRANSCRIBE_FAILED]
    clock.advance(30); run(ob.step())
    clock.advance(60); run(ob.step())  # третья неудача: блок уходит без текста
    text = bridge.files["2026/2026-12-08.md"]
    assert text.startswith("## 09:00\n" + diary.TRANSCRIBE_LATER) and "после голоса" in text
    assert notes == [texts.TRANSCRIBE_FAILED]
    clock.advance(120); run(ob.step())
    text = bridge.files["2026/2026-12-08.md"]
    assert "## 09:00\nПривет из голоса\n[голос](2026-12-08/0900.ogg)" in text
    assert diary.TRANSCRIBE_LATER not in text


def test_on_sent_called(db, bridge, cfg, clock):
    ob, _ = make(db, bridge, cfg, clock)
    got = []

    async def on_sent(eid):
        got.append(eid)

    ob.on_sent = on_sent
    eid = add_text(db, ob, "09:00", "раз")
    run(ob.step())
    assert got == [eid]
    assert json.loads(db.q("SELECT payload FROM jobs")[0][0]) == {"entry_id": eid}


def test_entry_deleted_during_transcription(db, bridge, cfg, clock):
    """Голосовую удалили (propose_delete), пока шла расшифровка: без TypeError, патча нет."""
    eid = db.add_entry(day="2026-12-08", time="09:00", voice_path="x.ogg", tr_state="pending", sent=1,
                       attachments=[{"kind": "voice", "name": "0900.ogg"}])

    async def transcribe(path):
        db.x("DELETE FROM entries WHERE id=?", eid)
        return "текст"

    ob, notes = make(db, bridge, cfg, clock, transcribe)
    run(ob.step())
    assert db.entry(eid) is None and db.open_jobs() == [] and notes == []


def test_instruction_put_on_empty_drive_matches_texts(db, bridge, cfg, clock):
    """Инструкция советчика на пустом Диске — ровно texts.ADVISOR_INSTRUCTION; ручной файл не затирается."""
    ob, _ = make(db, bridge, cfg, clock)
    ob.enqueue("put_text_if_absent", {"path": "Инструкция советчика.md", "text": texts.ADVISOR_INSTRUCTION})
    run(ob.step())
    assert bridge.files["Инструкция советчика.md"] == texts.ADVISOR_INSTRUCTION
    bridge.files["Инструкция советчика.md"] = "Правка владельца"
    ob.enqueue("put_text_if_absent", {"path": "Инструкция советчика.md", "text": texts.ADVISOR_INSTRUCTION})
    run(ob.step())
    assert bridge.files["Инструкция советчика.md"] == "Правка владельца"


def test_put_text_overwrites(db, bridge, cfg, clock):
    """LOG-17: файл портрета перезаписывается целиком (в отличие от инструкции советчика)."""
    ob, _ = make(db, bridge, cfg, clock)
    bridge.files["Портрет.md"] = "старое"
    ob.enqueue("put_text", {"path": "Портрет.md", "text": "новое"})
    run(ob.step())
    assert bridge.files["Портрет.md"] == "новое" and db.open_jobs() == []


# --- тихая запись для хранителя (LOG-15) --------------------------------------------------

def test_quiet_entry_append_and_patch_quiet(db, bridge, cfg, clock):
    ob, _ = make(db, bridge, cfg, clock)
    eid = db.add_entry(day="2026-12-08", time="09:00", text="", tr_state="pending", tr_attempts=3,
                       voice_path="x.ogg", quiet=1)
    ob.enqueue_entry(eid, [])
    run(ob.step())
    db.update_entry(eid, text="расшифровка", tr_state="done")
    ob.enqueue_patch(eid)
    run(ob.step())
    assert [(op, p.get("quiet")) for op, p in bridge.calls] == [("append", True), ("patch", True)]
    assert "расшифровка" in bridge.files["2026/2026-12-08.md"]
    assert run(bridge.call("last_entry"))["last_modified_ms"] == 0  # хранителю тихая запись не видна


def test_normal_entry_no_quiet_param(db, bridge, cfg, clock):
    ob, _ = make(db, bridge, cfg, clock)
    eid = add_text(db, ob, "09:00", "обычная")
    run(ob.step())
    db.update_entry(eid, place="Лимасол")
    ob.enqueue_patch(eid)
    run(ob.step())
    assert [(op, "quiet" in p) for op, p in bridge.calls] == [("append", False), ("patch", False)]
    assert run(bridge.call("last_entry"))["last_modified_ms"] == bridge.modified["2026/2026-12-08.md"]


# --- разговор (LOG-19) ---------------------------------------------------------------------

def test_conversation_rendered_and_advisor_quiet(db, bridge, cfg, clock):
    """Реплика с цитатой — обычная запись (хранитель её видит), ответ советчика — тихий блок с тем же временем."""
    ob, _ = make(db, bridge, cfg, clock)
    eid = db.add_entry(day="2026-12-10", time="14:32", text="а почему?", quote_label="Бот (разбор, 14:30)",
                       quote="Разбор недели")
    ob.enqueue_entry(eid, [])
    run(ob.step())
    seen = run(bridge.call("last_entry"))["last_modified_ms"]
    assert seen == bridge.modified["2026/2026-12-10.md"]
    aid = db.add_entry(source="advisor", day="2026-12-10", time="14:32", text="Потому что так.", quiet=1)
    ob.enqueue_entry(aid, [])
    run(ob.step())
    assert bridge.files["2026/2026-12-10.md"] == (
        "## 14:32\nБот (разбор, 14:30):\n> Разбор недели\nЯ:\nа почему?\n\n"
        "## 14:32\nСоветчик:\n> Потому что так.\n")
    assert [(op, p.get("quiet")) for op, p in bridge.calls if op == "append"] == [("append", None), ("append", True)]
    assert run(bridge.call("last_entry"))["last_modified_ms"] == seen  # ответ советчика не признак жизни


def test_place_patched_into_conversation_block(db, bridge, cfg, clock):
    ob, _ = make(db, bridge, cfg, clock)
    eid = db.add_entry(day="2026-12-10", time="14:32", text="ответ", quote_label="Бот (отклик, 14:30)",
                       quote="Как ты?")
    ob.enqueue_entry(eid, [])
    run(ob.step())
    db.update_entry(eid, place="Лимасол")
    ob.enqueue_patch(eid)
    run(ob.step())
    assert bridge.files["2026/2026-12-10.md"] == (
        "## 14:32\nБот (отклик, 14:30):\n> Как ты?\nЯ:\nответ\nМесто: Лимасол\n")


# --- LOG-26 этап 4: голос гостя (keep_voice=False) не живёт на сервере дольше суток ---------------------

def guest_make(db, bridge, cfg, clock, transcribe=None):
    notes = []

    async def notify(text):
        notes.append(text)

    ob = Outbox(db, bridge, cfg.media_dir, notify, transcribe=transcribe, clock=clock, keep_voice=False)
    return ob, notes


def add_voice(db, cfg, clock, name="v.ogg", created=None, sent=0):
    path = cfg.media_dir / name
    path.write_bytes(b"OggS")
    eid = db.add_entry(day="2026-12-08", time="09:00", text="", voice_path=str(path), tr_state="pending",
                       created=clock() if created is None else created, sent=sent,
                       attachments=[{"kind": "voice", "name": name}])
    return eid, path


def test_guest_voice_unlinked_before_done(db, bridge, cfg, clock):
    """Файл стёрт до отметки «расшифровано»: в момент записи `done` файла уже нет; одна правка с voice_path=NULL."""
    seen = {}

    async def transcribe(p):
        return "текст голоса"

    ob, _ = guest_make(db, bridge, cfg, clock, transcribe)
    eid, path = add_voice(db, cfg, clock)
    orig = db.update_entry

    def spy(entry_id, **fields):
        if fields.get("tr_state") == "done":
            seen["exists"] = path.exists()
            seen["fields"] = dict(fields)
        orig(entry_id, **fields)

    db.update_entry = spy
    run(ob.step())
    assert seen == {"exists": False, "fields": {"text": "текст голоса", "tr_state": "done", "voice_path": None}}
    assert db.entry(eid)["voice_path"] is None and not path.exists()


def test_guest_voice_unlink_error_swept_later(db, bridge, cfg, clock, monkeypatch):
    from pathlib import Path

    async def transcribe(p):
        return "текст"

    ob, _ = guest_make(db, bridge, cfg, clock, transcribe)
    eid, path = add_voice(db, cfg, clock)
    real = Path.unlink
    fail = {"n": 1}

    def unlink(self, missing_ok=False):
        if self == path and fail["n"]:
            fail["n"] -= 1
            raise PermissionError("denied")
        return real(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    run(ob.step())  # расшифровка — ок, удаление — сбой (и повтор подметания в том же шаге уже успешен)
    row = db.entry(eid)
    assert row["tr_state"] == "done" and row["text"] == "текст"
    assert row["voice_path"] is None and not path.exists()


def test_guest_voice_unlink_error_keeps_path(db, bridge, cfg, clock, monkeypatch):
    from pathlib import Path

    async def transcribe(p):
        return "текст"

    ob, _ = guest_make(db, bridge, cfg, clock, transcribe)
    eid, path = add_voice(db, cfg, clock)
    real = Path.unlink
    monkeypatch.setattr(Path, "unlink", lambda self, missing_ok=False: (_ for _ in ()).throw(PermissionError())
                        if self == path else real(self, missing_ok=missing_ok))
    run(ob.step())
    assert db.entry(eid)["voice_path"] == str(path) and db.entry(eid)["tr_state"] == "done"
    monkeypatch.setattr(Path, "unlink", real)
    run(ob.step())
    assert db.entry(eid)["voice_path"] is None and not path.exists()


def test_guest_voice_24h_limit(db, bridge, cfg, clock):
    from logbot import access

    async def transcribe(p):
        raise RuntimeError("down")

    ob, notes = guest_make(db, bridge, cfg, clock, transcribe)
    eid, path = add_voice(db, cfg, clock, created=clock() - 86400 - 1, sent=1)
    db.update_entry(eid, sent_block="## 09:00\n" + diary.TRANSCRIBE_LATER + "\n")
    run(ob.step())
    row = db.entry(eid)
    assert row["tr_state"] == "expired" and row["voice_path"] is None and not path.exists()
    assert notes.count(access.T_VOICE_EXPIRED) == 1
    assert "Голосовое не расшифровано и удалено." in bridge.files.get("2026/2026-12-08.md", "") or \
        any(c[0] == "patch" for c in bridge.calls)
    run(ob.step())  # второй раз не пишет
    assert notes.count(access.T_VOICE_EXPIRED) == 1
    # заблокированный лимитом гость получает другой текст
    eid2, _ = add_voice(db, cfg, clock, name="w.ogg", created=clock() - 86400 - 1)
    ob.blocked = lambda: True
    run(ob.step())
    assert notes[-1] == access.T_VOICE_EXPIRED_LIMIT and db.entry(eid2)["tr_state"] == "expired"


def test_guest_orphan_ogg_swept(db, bridge, cfg, clock):
    import os

    ob, _ = guest_make(db, bridge, cfg, clock)
    old = cfg.media_dir / "2026" / "old.ogg"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"OggS")
    fresh = cfg.media_dir / "2026" / "fresh.ogg"
    fresh.write_bytes(b"OggS")
    os.utime(old, (clock() - 86400 - 5, clock() - 86400 - 5))
    os.utime(fresh, (clock(), clock()))
    linked, lpath = add_voice(db, cfg, clock, name="linked.ogg")
    os.utime(lpath, (clock() - 86400 - 5, clock() - 86400 - 5))
    run(ob.sweep_voice(clock()))
    assert not old.exists() and fresh.exists() and lpath.exists()


def test_guest_transcribe_limit_not_failure(db, bridge, cfg, clock):
    from logbot.limits import LimitReached
    from logbot.outbox import LIMIT_RETRY

    async def transcribe(p):
        raise LimitReached(20.0, "own")

    ob, notes = guest_make(db, bridge, cfg, clock, transcribe)
    eid, path = add_voice(db, cfg, clock)
    run(ob.step())
    row = db.entry(eid)
    assert row["tr_attempts"] == 0 and row["tr_next_at"] == clock() + LIMIT_RETRY and path.exists()
    assert notes == []


def test_owner_voice_unchanged(db, bridge, cfg, clock):
    async def transcribe(p):
        return "текст"

    ob, notes = make(db, bridge, cfg, clock, transcribe)
    eid, path = add_voice(db, cfg, clock, created=clock() - 10 * 86400)
    run(ob.step())
    row = db.entry(eid)
    assert row["tr_state"] == "done" and row["voice_path"] == str(path) and path.exists()
    old = cfg.media_dir / "x.ogg"
    old.write_bytes(b"OggS")
    run(ob.step())
    assert old.exists()  # у владельца подметания нет
