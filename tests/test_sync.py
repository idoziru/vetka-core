from logbot import diary
from logbot.search import Search
from logbot.sync import Sync
from fakes import run


def test_full_then_incremental(db, bridge, clock):
    bridge.files["2026/2026-12-08.md"] = "## 09:00\nморе\n"
    bridge.modified["2026/2026-12-08.md"] = 5000
    bridge.files["Инструкция советчика.md"] = "x"
    bridge.modified["Инструкция советчика.md"] = 5000
    s = Search(db)
    sync = Sync(db, bridge, s, clock)
    assert run(sync.run_once()) == 1
    assert db.one("SELECT text FROM days WHERE day='2026-12-08'")[0] == "## 09:00\nморе\n"
    assert [h["time"] for h in s.words("море")] == ["09:00"]
    assert run(sync.run_once()) == 0  # ничего не менялось — не перечитываем
    bridge.files["2026/2026-12-08.md"] += "\n## 10:00\nгоры\n"
    bridge.modified["2026/2026-12-08.md"] = 90000
    assert run(sync.run_once()) == 1
    assert [h["time"] for h in s.words("горы")] == ["10:00"]
    assert db.get("bridge_ok") is True and db.get("last_sync") == clock()


def test_portrait_file_not_read_as_day(db, bridge, clock):
    """LOG-17: файл портрета в корне папки — не день дневника, в `days` и поиск не попадает."""
    from logbot.portrait import PATH

    bridge.files[PATH] = "# Портрет\n- Похоже, помогает море — [2026-12-08 09:00](2026/2026-12-08.md)\n"
    bridge.modified[PATH] = 5000
    assert diary.day_from_path(PATH) is None
    run(Sync(db, bridge, Search(db), clock).run_once())
    assert db.q("SELECT day FROM days") == []


def test_skips_days_with_unsent_jobs(db, bridge, clock):
    bridge.files["2026/2026-12-08.md"] = "## 09:00\nс Диска\n"
    bridge.modified["2026/2026-12-08.md"] = 5000
    jid = db.add_job("append", {"entry_id": 1}, day="2026-12-08")
    sync = Sync(db, bridge, Search(db), clock)
    run(sync.run_once())
    assert db.one("SELECT count(*) FROM days")[0] == 0
    assert db.get("sync_pending_days") == ["2026-12-08"]
    db.x("UPDATE jobs SET done_at=1 WHERE id=?", jid)
    run(sync.run_once())  # changed() уже ничего не вернёт, но день в списке ожидания
    assert db.one("SELECT text FROM days")[0] == "## 09:00\nс Диска\n"
    assert db.get("sync_pending_days") == []


def test_last_here_updates_contact(db, bridge, clock):
    bridge.last_here_ms = 1_700_000_000_000
    run(Sync(db, bridge, Search(db), clock).run_once())
    assert db.get("last_contact") == 1_700_000_000


def test_bridge_down(db, bridge, clock):
    bridge.down = True
    assert run(Sync(db, bridge, Search(db), clock).run_once()) == 0
    assert db.get("bridge_ok") is False


def test_deleted_day_removed(db, bridge, clock):
    sync = Sync(db, bridge, Search(db), clock)
    bridge.files["2026/2026-12-08.md"] = "## 09:00\nа\n"
    bridge.modified["2026/2026-12-08.md"] = 5000
    run(sync.run_once())
    del bridge.files["2026/2026-12-08.md"]
    bridge.modified["2026/2026-12-08.md"] = 99000
    run(sync.run_once())
    assert db.one("SELECT count(*) FROM days")[0] == 0 and db.one("SELECT count(*) FROM chunks")[0] == 0
    assert diary.day_path("2026-12-08") not in bridge.files


def test_reads_only_really_changed_days(db, bridge, clock):
    """Из ответа changed перечитываются только дни с новым modified_ms; last_entry — каждый прогон."""
    for i, day in enumerate(["2026-12-01", "2026-12-02", "2026-12-03"]):
        bridge.files[diary.day_path(day)] = f"## 09:00\nдень {i}\n"
        bridge.modified[diary.day_path(day)] = 5000 + i
    bridge.files["заметка.md"] = "не день"
    bridge.modified["заметка.md"] = 7000
    sync = Sync(db, bridge, Search(db), clock)
    assert run(sync.run_once()) == 3
    bridge.calls.clear()
    db.set("sync_since_ms", 0)  # changed снова вернёт все файлы
    bridge.modified[diary.day_path("2026-12-02")] = 9000
    bridge.files[diary.day_path("2026-12-02")] = "## 09:00\nправка\n"
    assert run(sync.run_once()) == 1
    assert [op for op, _ in bridge.calls] == ["changed", "read", "last_entry"]
    assert bridge.calls[1][1] == {"path": diary.day_path("2026-12-02")}
    assert db.get("sync_since_ms") == 9000
    bridge.calls.clear()
    run(sync.run_once())
    assert [op for op, _ in bridge.calls] == ["changed", "last_entry"]


def test_busy_day_waits_and_others_read(db, bridge, clock):
    for day in ("2026-12-01", "2026-12-02"):
        bridge.files[diary.day_path(day)] = f"## 09:00\n{day}\n"
        bridge.modified[diary.day_path(day)] = 5000
    db.add_job("append", {"entry_id": 1}, day="2026-12-01")
    assert run(Sync(db, bridge, Search(db), clock).run_once()) == 1
    assert [r["day"] for r in db.q("SELECT day FROM days")] == ["2026-12-02"]
    assert db.get("sync_pending_days") == ["2026-12-01"]


def test_one_select_for_changed_files(db, bridge, clock):
    """modified_ms локальной копии читается одним запросом на прогон, а не по запросу на файл."""
    for i in range(5):
        day = f"2026-12-0{i + 1}"
        bridge.files[diary.day_path(day)] = f"## 09:00\n{i}\n"
        bridge.modified[diary.day_path(day)] = 5000 + i
    sync = Sync(db, bridge, Search(db), clock)
    run(sync.run_once())
    db.set("sync_since_ms", 0)
    stmts = []
    db.conn.set_trace_callback(stmts.append)
    try:
        assert run(sync.run_once()) == 0
    finally:
        db.conn.set_trace_callback(None)
    assert sum("modified_ms FROM days" in s for s in stmts) == 1


def test_bad_changed_item_skipped_others_synced(db, bridge, clock, caplog):
    """Битый элемент ответа changed (нет path/modified_ms, не число) пропускается с предупреждением, без текста дня;
    остальные дни читаются, отметка «Я здесь» доходит до рубильника, мост считается живым."""
    import logging

    bridge.files[diary.day_path("2026-12-08")] = "## 09:00\nтайный текст\n"
    bridge.modified[diary.day_path("2026-12-08")] = 5000
    bridge.last_here_ms = 1_700_000_000_000
    real_call = bridge.call

    async def call(op, **params):
        res = await real_call(op, **params)
        if op == "changed":
            res = {**res, "files": [{"path": diary.day_path("2026-12-07")},
                                    {"path": diary.day_path("2026-12-06"), "modified_ms": None},
                                    {"path": diary.day_path("2026-12-05"), "modified_ms": "abc"},
                                    {"modified_ms": 99_000}, {"path": 5, "modified_ms": 99_000}, "мусор",
                                    *res["files"]]}
        return res

    bridge.call = call
    with caplog.at_level(logging.DEBUG):
        assert run(Sync(db, bridge, Search(db), clock).run_once()) == 1
    assert db.one("SELECT text FROM days WHERE day='2026-12-08'")[0] == "## 09:00\nтайный текст\n"
    assert db.get("bridge_ok") is True and db.get("last_contact") == 1_700_000_000
    assert db.get("sync_since_ms") == 5000  # битый элемент newest не сдвигает
    assert sum(r.levelno == logging.WARNING and "changed item skipped" in r.getMessage()
               for r in caplog.records) == 6
    assert "тайный" not in caplog.text and "мусор" not in caplog.text
