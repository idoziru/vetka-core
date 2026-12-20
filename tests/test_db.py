from logbot.db import Db


def test_wal_and_fts(db: Db):
    assert db.one("PRAGMA journal_mode")[0] == "wal"
    cid = db.ins("INSERT INTO chunks(day, time, text, hash) VALUES(?,?,?,?)", "2026-12-08", "09:14", "Ежик в тумане", "h")
    db.x("INSERT INTO chunks_fts(rowid, text) VALUES(?, ?)", cid, "Ежик в тумане")
    rows = db.q("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ?", '"ежик"*')
    assert [r[0] for r in rows] == [cid]


def test_state_roundtrip(db: Db):
    assert db.get("missing", 5) == 5
    db.set("k", {"a": [1, "б"]})
    assert db.get("k") == {"a": [1, "б"]}


def test_jobs_fifo_and_days(db: Db):
    a = db.add_job("append", {"entry_id": 1}, day="2026-12-08")
    b = db.add_job("mark", {})
    assert [r["id"] for r in db.open_jobs()] == [a, b]
    assert db.days_with_open_jobs() == {"2026-12-08"}
    db.x("UPDATE jobs SET done_at=1 WHERE id=?", a)
    assert db.queue_len() == 1 and db.days_with_open_jobs() == set()


def test_tx_rollback(db: Db):
    try:
        with db.tx():
            db.add_entry(day="2026-12-08", time="09:00", text="x")
            raise RuntimeError
    except RuntimeError:
        pass
    assert db.one("SELECT count(*) FROM entries")[0] == 0


# --- последние разборы и тихие записи (LOG-15) -------------------------------------------

def test_reviews_keep_five(db: Db):
    ids = [db.add_review("2026-12-01", "2026-12-07", f"разбор номер {i} секрет{i}", 100.0 + i) for i in range(6)]
    assert [r["id"] for r in db.recent_reviews()] == ids[:0:-1]  # 6-й вытеснил 1-й
    assert db.review(ids[0]) is None and db.review(ids[5])["html"] == "разбор номер 5 секрет5"
    assert db.one("SELECT count(*) FROM reviews")[0] == 5
    assert "секрет0" not in "\n".join(db.conn.iterdump())
    assert db.review("мусор") is None and db.review(None) is None


def test_secure_delete_on(db: Db):
    assert db.one("PRAGMA secure_delete")[0] == 1


def test_drop_reviews_covering(db: Db):
    a = db.add_review("2026-12-01", "2026-12-07", "неделя", 1.0)
    b = db.add_review("2026-11-10", "2026-12-09", "месяц", 2.0)
    c = db.add_review("2026-12-08", "2026-12-09", "другие дни", 3.0)
    assert db.drop_reviews_covering("2026-12-07") == 2
    assert [r["id"] for r in db.recent_reviews()] == [c]
    assert db.review(a) is None and db.review(b) is None


def test_quiet_column_migrates_old_db(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)  # схема entries до LOG-15: без колонки quiet
    conn.execute("CREATE TABLE entries (id INTEGER PRIMARY KEY, source TEXT NOT NULL DEFAULT 'tg', day TEXT NOT NULL, "
                 "time TEXT NOT NULL, text TEXT NOT NULL DEFAULT '', created REAL NOT NULL)")
    conn.execute("INSERT INTO entries(day, time, text, created) VALUES('2026-12-08', '09:00', 'старая', 1)")
    conn.commit()
    conn.close()
    d = Db(path)
    try:
        assert d.entry(1)["quiet"] == 0 and d.entry(1)["text"] == "старая"
        eid = d.add_entry(day="2026-12-08", time="10:00", text="тихая", quiet=1)
        assert d.entry(eid)["quiet"] == 1
    finally:
        d.close()
    d = Db(path)  # повторное открытие: миграция не падает и ничего не меняет
    try:
        assert [r["quiet"] for r in d.q("SELECT quiet FROM entries ORDER BY id")] == [0, 1]
    finally:
        d.close()


# --- разговор в дневник (LOG-19) ----------------------------------------------------------

def test_migrate_log19_idempotent(tmp_path):
    """Схема до LOG-19 (есть quiet, нет quote_*): колонки добавляются, таблица bot_msgs создаётся, повтор не падает."""
    import sqlite3

    path = tmp_path / "log18.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE entries (id INTEGER PRIMARY KEY, source TEXT NOT NULL DEFAULT 'tg', day TEXT NOT NULL, "
                 "time TEXT NOT NULL, text TEXT NOT NULL DEFAULT '', created REAL NOT NULL, "
                 "quiet INTEGER NOT NULL DEFAULT 0)")
    conn.execute("INSERT INTO entries(day, time, text, created) VALUES('2026-12-08', '09:00', 'старая', 1)")
    conn.commit()
    conn.close()
    for _ in range(2):
        d = Db(path)
        try:
            row = d.entry(1)
            assert row["quote_label"] == "" and row["quote"] == "" and row["text"] == "старая"
            assert d.one("SELECT count(*) FROM bot_msgs")[0] == 0
        finally:
            d.close()
    d = Db(path)
    try:
        eid = d.add_entry(day="2026-12-08", time="10:00", text="ответ", quote_label="Бот (отклик, 09:58)",
                          quote="Что было дальше?")
        assert d.entry(eid)["quote"] == "Что было дальше?"
    finally:
        d.close()


def test_migrate_log22_memory_tables_and_answered(tmp_path):
    """Схема до LOG-22: у bot_msgs нет answered, таблицы карточки добавляются, повтор не падает."""
    import sqlite3

    path = tmp_path / "log21.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE bot_msgs (message_id INTEGER PRIMARY KEY, grp INTEGER NOT NULL, kind TEXT NOT NULL, "
                 "at REAL NOT NULL, marked REAL NOT NULL, text TEXT NOT NULL DEFAULT '', entry_id INTEGER)")
    conn.execute("INSERT INTO bot_msgs VALUES(5, 5, 'echo', 1, 1, 'старый', NULL)")
    conn.commit()
    conn.close()
    for _ in range(2):
        d = Db(path)
        try:
            assert d.one("SELECT answered FROM bot_msgs WHERE message_id=5")[0] == 0
            for table in ("card", "card_wrong"):
                assert d.one(f"SELECT count(*) FROM {table}")[0] == 0
        finally:
            d.close()


def test_migrate_log22_stage2_columns_and_tables(tmp_path):
    """Схема этапа 1 LOG-22: старые таблицы мигрируют в единую карточку и переименовываются в `old_*`, повтор идемпотентен."""
    import sqlite3
    import time

    path = tmp_path / "stage1.db"
    conn = sqlite3.connect(path)
    now = time.time()
    conn.execute("CREATE TABLE threads (id INTEGER PRIMARY KEY, entry_id INTEGER NOT NULL, text TEXT NOT NULL, "
                 "due TEXT, created REAL NOT NULL, closed REAL)")
    conn.execute("CREATE TABLE practices (id INTEGER PRIMARY KEY, entry_id INTEGER NOT NULL, practice TEXT NOT NULL, "
                 "text TEXT NOT NULL, check_day TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'agreed', "
                 "created REAL NOT NULL)")
    conn.execute("CREATE TABLE entries (id INTEGER PRIMARY KEY, source TEXT NOT NULL DEFAULT 'tg', day TEXT NOT NULL, "
                 "time TEXT NOT NULL, text TEXT NOT NULL DEFAULT '', created REAL NOT NULL)")
    conn.execute("INSERT INTO entries(id, day, time, text, created) VALUES(1, '2026-12-10', '09:00', 'запись', ?)", (now,))
    conn.execute("INSERT INTO threads(entry_id, text, created) VALUES(1, 'операция папы', ?)", (now,))
    conn.execute("INSERT INTO practices(entry_id, practice, text, check_day, created) "
                 "VALUES(1, 'дыхание', 'дышать', '2026-12-10', ?)", (now,))
    conn.commit()
    conn.close()
    for _ in range(2):
        d = Db(path)
        try:
            texts_ = {r["text"] for r in d.q("SELECT text FROM card WHERE kind='plan'")}
            assert {"операция папы", "дышать"} <= texts_
            assert d.one("SELECT name FROM sqlite_master WHERE type='table' AND name='old_threads'") is not None
            assert d.one("SELECT name FROM sqlite_master WHERE type='table' AND name='old_practices'") is not None
            assert "voice_s" in {r["name"] for r in d.q("PRAGMA table_info(entries)")}
            for table in ("heavy_entries", "audio_chapters", "life_map", "life_map_days"):
                assert d.one(f"SELECT count(*) FROM {table}")[0] == 0
        finally:
            d.close()


def test_log17_portrait_tables_on_old_db(tmp_path):
    """LOG-85 этап 3: `card`, `card_wrong` и `triage_log` создаются на старой базе, повтор не падает."""
    import sqlite3

    path = tmp_path / "stage2.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE entries (id INTEGER PRIMARY KEY, source TEXT NOT NULL DEFAULT 'tg', day TEXT NOT NULL, "
                 "time TEXT NOT NULL, text TEXT NOT NULL DEFAULT '', created REAL NOT NULL)")
    conn.execute("INSERT INTO entries(day, time, text, created) VALUES('2026-12-10', '09:00', 'запись', 1)")
    conn.commit()
    conn.close()
    for _ in range(2):
        d = Db(path)
        try:
            assert d.one("SELECT text FROM entries")[0] == "запись"
            cols = {r["name"] for r in d.q("PRAGMA table_info(card)")}
            assert {"kind", "person", "text", "reason", "source", "times", "src", "due", "confirmed", "state", "created", "updated"} <= cols
            assert {"kind", "text", "src", "created"} <= {r["name"] for r in d.q("PRAGMA table_info(card_wrong)")}
            assert {"need", "move", "model_move", "reaction", "finding", "finding_ok", "entry_ids"} <= {
                r["name"] for r in d.q("PRAGMA table_info(triage_log)")}
            for table in ("card", "card_wrong", "triage_log"):
                assert d.one(f"SELECT count(*) FROM {table}")[0] == 0
        finally:
            d.close()


def test_usage_table_has_no_text_or_ids(db: Db):
    """LOG-26: таблица расхода по шагам — только метрика: без текста, id записи и id человека."""
    cols = [r["name"] for r in db.q("PRAGMA table_info(usage)")]
    assert cols == ["id", "hour", "task", "model", "input", "cache_write", "cache_read", "output", "usd", "ms",
                    "status"]
    assert not {"text", "entry_id", "entry_ids", "owner_id", "user_id", "chat_id"} & set(cols)
    assert db.one("SELECT name FROM sqlite_master WHERE type='index' AND name='usage_hour'") is not None


def test_schema_tables_kept(tmp_path):
    """LOG-26 этап 5: таблицы удалённых функций остаются в схеме (данные log.db не удаляются), строки живы
    после повторного открытия базы."""
    db = Db(tmp_path / "log.db")
    kept = ("emb", "oauth_clients", "oauth_requests", "oauth_codes", "oauth_tokens", "imported", "audio_chapters",
            "life_map", "life_map_days")
    names = {r[0] for r in db.q("SELECT name FROM sqlite_master WHERE type='table'")}
    assert set(kept) <= names
    db.x("INSERT INTO emb(hash, vec) VALUES('h', x'00')")
    db.x("INSERT INTO life_map(day, decade, sphere) VALUES('2026-12-08', 1990, 'семья')")
    db.close()
    db = Db(tmp_path / "log.db")
    assert db.one("SELECT count(*) FROM emb")[0] == 1 and db.one("SELECT count(*) FROM life_map")[0] == 1
    db.close()
