"""LOG-26 этапы 1–2: общий control.db — люди и ящики, общий стоп, настройки, перенос tg_offset из log.db владельца;
список ников, заявки, профиль гостя (согласие и онбординг), `/forget` и события метрик."""

import re
import sqlite3

import pytest

from logbot import control as control_mod
from logbot.control import CONSENT_VERSION, MAX_PENDING, Control, norm_nick, norm_word, safe_box_dir
from logbot.db import Db
from fakes import Clock, ready_guest


def make(tmp_path, clock=None):
    return Control(tmp_path / "control.db", **({"clock": clock} if clock else {}))


def test_schema_tables(tmp_path):
    c = make(tmp_path)
    names = {r["name"] for r in c.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"people", "invites", "settings", "state", "allow", "applications", "guest_profile", "events",
            "event_who"} <= names
    assert c.conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    c.close()


def test_owner_box_is_data_dir_and_always_admitted(tmp_path):
    c = make(tmp_path)
    c.ensure_owner(111)
    c.ensure_owner(111)  # повтор — та же строка
    (p,) = c.people()
    assert (p.uid, p.role, p.box_dir, p.status) == (111, "owner", ".", "active")
    assert c.admitted(111)
    assert not c.admitted(999) and not c.admitted(None) and not c.admitted("111")


def test_owner_change_deactivates_old(tmp_path):
    c = make(tmp_path)
    c.ensure_owner(111)
    c.ensure_owner(112)
    assert [p.uid for p in c.people()] == [112]
    assert c.person(111).status == "inactive" and not c.admitted(111)


def test_stop_default_on(tmp_path):
    c = make(tmp_path)
    c.ensure_owner(111)
    ready_guest(c, 222)
    c.add_guest(222)
    assert c.stopped() and c.get_setting("stop") is None  # ключа нет — стоп включён
    assert c.admitted(111) and not c.admitted(222)
    c.set_setting("stop", False)
    assert not c.stopped() and c.admitted(222)
    c.set_setting("stop", True)
    assert not c.admitted(222)


def test_guest_dir_uuid(tmp_path):
    c = make(tmp_path)
    for uid in (222, 333):
        ready_guest(c, uid)
    d = c.add_guest(222)
    assert re.fullmatch(r"users/[0-9a-f]{32}", d) and safe_box_dir(d)
    assert c.add_guest(222) == d  # повтор не меняет каталог
    assert c.add_guest(333) != d
    c.ensure_owner(111)
    assert [p.role for p in c.people()] == ["owner", "guest", "guest"]  # владелец первым
    assert c.add_guest(111) == "."  # владелец гостем не становится
    for bad in ("..", "users/../x", "/etc", "users/abc", ""):
        assert not safe_box_dir(bad)


def test_invites_kept_empty(tmp_path):
    """Этап 2: заготовку `invites` заменили `allow` и `applications`; таблица остаётся (схема только растёт) и пуста."""
    c = make(tmp_path)
    c.allow_add("somenick")
    c.apply(5, lambda taken: "кедр")
    assert c.conn.execute("SELECT count(*) FROM invites").fetchone()[0] == 0


def test_state_roundtrip(tmp_path):
    c = make(tmp_path)
    assert c.get_state("tg_offset") is None and c.get_state("x", 5) == 5
    c.set_state("tg_offset", 42)
    c.close()
    assert make(tmp_path).get_state("tg_offset") == 42


def test_offset_migrated_once(tmp_path):
    db = Db(tmp_path / "log.db")
    db.set("tg_offset", 1000)
    c = make(tmp_path)
    assert c.migrate_offset(db) is True
    assert c.get_state("tg_offset") == 1000 and c.get_state("tg_offset_migrated") is True
    assert db.get("tg_offset") == 1000  # ключ в log.db не удаляется: откат читает его


def test_offset_migration_idempotent(tmp_path):
    db = Db(tmp_path / "log.db")
    db.set("tg_offset", 1000)
    c = make(tmp_path)
    c.migrate_offset(db)
    c.set_state("tg_offset", 1005)  # опрос ушёл вперёд
    db.set("tg_offset", 1)  # значение в log.db больше не источник
    assert c.migrate_offset(db) is False
    assert c.get_state("tg_offset") == 1005


def test_offset_migration_empty(tmp_path):
    db = Db(tmp_path / "log.db")
    c = make(tmp_path)
    assert c.migrate_offset(db) is True
    assert c.get_state("tg_offset") is None and c.get_state("tg_offset_migrated") is True
    db.set("tg_offset", 7)  # флаг стоит: повтор ничего не переносит
    assert c.migrate_offset(db) is False and c.get_state("tg_offset") is None


# --- этап 2: допуск, согласие, метрики -----------------------------------------------------------

STAGE1_SCHEMA = """
CREATE TABLE people (uid INTEGER PRIMARY KEY, role TEXT NOT NULL CHECK (role IN ('owner', 'guest')),
    box_dir TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active', created_at REAL NOT NULL);
CREATE TABLE invites (code TEXT PRIMARY KEY, created_at REAL NOT NULL, used_by INTEGER, used_at REAL);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def test_opens_stage1_db(tmp_path):
    """База, созданная схемой этапа 1 (как на проде), открывается новым кодом: данные на месте, новые таблицы
    появились, повторное открытие ничего не меняет."""
    path = tmp_path / "control.db"
    raw = sqlite3.connect(path)
    raw.executescript(STAGE1_SCHEMA)
    raw.execute("INSERT INTO people VALUES(111, 'owner', '.', 'active', 1.0)")
    raw.execute("INSERT INTO state VALUES('tg_offset', '1234')")
    raw.commit()
    raw.close()
    c = Control(path)
    assert c.get_state("tg_offset") == 1234 and [p.uid for p in c.people()] == [111] and c.admitted(111)
    names = {r["name"] for r in c.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"allow", "applications", "guest_profile", "events", "event_who"} <= names
    schema = sorted(tuple(r) for r in c.conn.execute("SELECT name, sql FROM sqlite_master"))
    c.close()
    c = Control(path)
    assert sorted(tuple(r) for r in c.conn.execute("SELECT name, sql FROM sqlite_master")) == schema
    assert c.get_state("tg_offset") == 1234 and c.owner_uid() == 111


def test_norm_nick():
    assert norm_nick("@Some_Nick") == "some_nick" == norm_nick(" some_nick ") == norm_nick("https://t.me/Some_Nick")
    assert norm_nick("t.me/some_nick") == "some_nick"
    for bad in ("", "@abc", "a" * 33, "имя_человека", "some nick", None, 5, "@@somenick"):
        assert norm_nick(bad) is None, bad
    assert norm_word(" «Ёлка» ") == "елка"


def test_allow_bind(tmp_path):
    c = make(tmp_path)
    assert c.allow_add("somenick") == "added" and c.allow_add("somenick") == "exists"
    assert c.allow_bind("somenick", 5) and c.allow_bind("somenick", 5)  # повтор тем же id — True
    assert not c.allow_bind("somenick", 6)  # ник привязан к другому id
    assert not c.allow_bind("missing_nick", 6)
    c.allow_add("othernick")
    assert not c.allow_bind("othernick", 5)  # id уже привязан к другому нику (UNIQUE)
    assert c.allow_remove("somenick") == "bound" and c.allow_remove("othernick") == "removed"
    assert c.allow_remove("othernick") == "missing"
    assert c.conn.execute("SELECT uid FROM allow WHERE nick='somenick'").fetchone()[0] == 5


def test_apply_repeat_limit_unique(tmp_path):
    c = make(tmp_path)
    words = iter(["кедр", "кедр", "мох"])
    created, app = c.apply(1, lambda taken: "кедр")
    assert created and (app.uid, app.word, app.status) == (1, "кедр", "pending")
    assert c.apply(1, lambda taken: "сосна") == (False, app)  # повтор: прежняя заявка, без новой
    created, app2 = c.apply(2, lambda taken: next(words))  # коллизия слова — новая попытка
    assert created and app2.word == "мох"
    for uid in range(3, MAX_PENDING + 1):
        assert c.apply(uid, lambda taken: f"w{uid}")[0]
    assert c.apply(999, lambda taken: "лишнее") == (False, None)  # лимит ожидающих
    c.decide("кедр", "declined")
    assert c.apply(999, lambda taken: "лишнее")[0]  # место освободилось
    assert c.application_by_word("КЕДР").uid == 1 and c.application(5).word == "w5"


def test_apply_word_fn_sees_taken(tmp_path):
    c = make(tmp_path)
    c.apply(1, lambda taken: "кедр")
    seen = []
    c.apply(2, lambda taken: seen.append(set(taken)) or "мох")
    assert seen == [{"кедр"}]


def test_decide_twice(tmp_path):
    c = make(tmp_path)
    c.apply(1, lambda taken: "кедр")
    app = c.decide("Кедр", "approved")
    assert app.status == "approved" and app.decided_at is not None
    assert c.decide("кедр", "approved") is None and c.decide("кедр", "declined") is None
    assert c.decide("нет_такого", "approved") is None
    with pytest.raises(ValueError):
        c.decide("кедр", "pending")
    assert c.application_by_word("кедр").status == "approved"


def test_notified_and_close(tmp_path):
    c = make(tmp_path)
    c.apply(1, lambda taken: "кедр")
    assert [a.uid for a in c.unnotified()] == [1]
    c.mark_notified(1)
    assert c.unnotified() == []
    assert c.close_application(1) and not c.close_application(1)
    assert c.application(1).status == "approved"


def test_profile_steps(tmp_path):
    clock = Clock()
    c = make(tmp_path, clock)
    assert c.admit_guest(5, "nick") and not c.admit_guest(5, "apply")
    p = c.profile(5)
    assert (p.via, p.step, p.consent_version) == ("nick", "consent", None)
    assert not c.advance(5, "country", "name", country="Кипр")  # шаг не тот
    clock.advance(10)
    assert c.accept_consent(5) and not c.accept_consent(5)
    p = c.profile(5)
    assert p.step == "country" and p.consent_version == CONSENT_VERSION and p.consent_at == clock.t
    assert c.advance(5, "country", "name", country="Кипр")
    with pytest.raises(ValueError):
        c.advance(5, "name", "gender", via="apply")
    assert c.profile(5).country == "Кипр" and not c.guest_ready(5)
    assert c.advance(5, "name", "done", name="Аня", gender="f", tz="Asia/Nicosia")
    assert c.guest_ready(5) and not c.reconsent(5)


def test_reconsent_on_new_version(tmp_path, monkeypatch):
    c = make(tmp_path)
    ready_guest(c, 5)
    monkeypatch.setattr(control_mod, "CONSENT_VERSION", "2099-01-01")
    assert not c.guest_ready(5)
    assert c.reconsent(5) and c.profile(5).step == "consent"


def test_admitted_and_add_guest_need_ready_profile(tmp_path):
    c = make(tmp_path)
    c.ensure_owner(111)
    c.set_setting("stop", False)
    c.admit_guest(222, "apply")
    with pytest.raises(ValueError):
        c.add_guest(222)  # без согласия и онбординга ящика нет
    assert c.person(222) is None
    c.accept_consent(222)
    with pytest.raises(ValueError):
        c.add_guest(222)
    c.advance(222, "country", "done", country="Кипр", name="Гость", gender="n", tz="Asia/Nicosia")
    c.add_guest(222)
    assert c.admitted(222)
    c.conn.execute("UPDATE guest_profile SET consent_version='old' WHERE uid=222")
    assert not c.admitted(222)  # ящик есть, согласие старой редакции — не допущен
    assert c.add_guest(111) == "."  # владельцу профиль не нужен


def test_forget(tmp_path):
    c = make(tmp_path)
    c.allow_add("somenick")
    c.allow_bind("somenick", 5)
    c.admit_guest(5, "nick")
    c.apply(5, lambda taken: "кедр")
    c.track_event("who5", "unknown", "start", "{}")
    c.apply(6, lambda taken: "мох")  # чужие строки
    c.track_event("who6", "unknown", "start_apply", "{}")
    c.allow_add("othernick")
    assert c.forget(5, "who5") is True
    assert c.profile(5) is None and c.application(5) is None
    assert c.conn.execute("SELECT count(*) FROM allow WHERE uid=5").fetchone()[0] == 0
    assert c.conn.execute("SELECT count(*) FROM events WHERE who='who5'").fetchone()[0] == 0
    assert c.conn.execute("SELECT count(*) FROM event_who WHERE who='who5'").fetchone()[0] == 0
    assert c.forget(5, "who5") is False  # второй раз стирать нечего
    assert c.application(6).word == "мох" and c.conn.execute("SELECT count(*) FROM events").fetchone()[0] == 1
    assert c.conn.execute("SELECT nick FROM allow").fetchall()[0][0] == "othernick"


def test_track_event_seq_and_day_n(tmp_path):
    clock = Clock()
    c = make(tmp_path, clock)
    assert c.track_event("a", "unknown", "start", "{}") == 1
    clock.advance(86400 * 2 + 5)
    assert c.track_event("a", "day", "consent_ok", "{}") == 2
    assert c.track_event("b", "night", "start", "{}") == 1
    rows = [tuple(r) for r in c.conn.execute("SELECT who, seq, day_n, hour_bucket, kind FROM events ORDER BY who, seq")]
    assert rows == [("a", 1, 0, "unknown", "start"), ("a", 2, 2, "day", "consent_ok"), ("b", 1, 0, "night", "start")]
    with pytest.raises(sqlite3.IntegrityError):
        c.track_event("a", "someday", "x", "{}")  # CHECK hour_bucket
    assert c.conn.execute("SELECT last_seq FROM event_who WHERE who='a'").fetchone()[0] == 2  # откат целиком


# --- этап 3: Google Диск гостя ---------------------------------------------------------------------

STAGE2_SCHEMA_EXTRA = """
CREATE TABLE allow (nick TEXT PRIMARY KEY, uid INTEGER UNIQUE, added_at REAL NOT NULL, bound_at REAL);
CREATE TABLE guest_profile (uid INTEGER PRIMARY KEY, via TEXT NOT NULL, step TEXT NOT NULL, consent_version TEXT,
    consent_at REAL, country TEXT, name TEXT, gender TEXT, tz TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
"""


def test_opens_stage2_db(tmp_path):
    """База этапа 2 (прод) открывается кодом этапа 3: данные на месте, `drive` и `drive_oauth` появились, профиль
    гостя (`step=done`) не меняется."""
    path = tmp_path / "control.db"
    raw = sqlite3.connect(path)
    raw.executescript(STAGE1_SCHEMA + STAGE2_SCHEMA_EXTRA)
    raw.execute("INSERT INTO people VALUES(111, 'owner', '.', 'active', 1.0)")
    raw.execute("INSERT INTO guest_profile VALUES(5, 'nick', 'done', ?, 1.0, 'Кипр', 'Гость', 'n', 'Asia/Nicosia', "
                "1.0, 1.0)", (CONSENT_VERSION,))
    raw.commit()
    raw.close()
    c = Control(path)
    names = {r["name"] for r in c.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"drive", "drive_oauth"} <= names
    assert c.guest_ready(5) and c.profile(5).step == "done" and c.drive_get(5) is None
    c.close()


def test_oauth_nonce_single_use_and_expiry(tmp_path):
    clock = Clock(1000.0)
    c = make(tmp_path, clock)
    c.add_oauth_nonce(5, "n1", 1600.0)
    assert c.oauth_nonce_alive(5, "n1") and not c.oauth_nonce_alive(6, "n1")
    assert c.take_oauth_nonce(6, "n1") is False  # чужой uid
    assert c.take_oauth_nonce(5, "n1") is True
    assert c.take_oauth_nonce(5, "n1") is False and not c.oauth_nonce_alive(5, "n1")  # одноразовый
    c.add_oauth_nonce(5, "n2", 1600.0)
    clock.advance(601)
    assert c.take_oauth_nonce(5, "n2") is False  # срок вышел
    for i in range(8):  # живых на человека не больше MAX_NONCES, просроченные стёрты
        c.add_oauth_nonce(5, f"m{i}", 2000.0 + i)
    left = {r[0] for r in c.conn.execute("SELECT nonce FROM drive_oauth WHERE uid=5")}
    assert left == {f"m{i}" for i in range(8 - control_mod.MAX_NONCES, 8)}


def test_drive_disconnect_once(tmp_path):
    c = make(tmp_path)
    c.drive_connect(5, b"enc", "F1")
    link = c.drive_get(5)
    assert link.connected and link.folder_id == "F1" and link.refresh_enc == b"enc"
    assert c.drive_folder(5, "F2") is True and c.drive_get(5).folder_id == "F2"
    assert c.drive_disconnect(5) is True
    assert c.drive_disconnect(5) is False  # второй раз перехода нет
    link = c.drive_get(5)
    assert not link.connected and link.refresh_enc is None and link.folder_id == "F2"
    assert c.drive_folder(5, "F3") is False
    c.drive_connect(5, b"enc2", "F2")  # переподключение
    assert c.drive_get(5).connected


def test_drive_connect_conditional(tmp_path):
    """Подключённый Диск не перезаписывается; успешное подключение гасит все nonce человека, чужие не трогает."""
    c = make(tmp_path)
    c.add_oauth_nonce(5, "n1", c.clock() + 600)
    c.add_oauth_nonce(6, "m1", c.clock() + 600)
    assert c.drive_connect(5, b"encA", "FA") is True
    assert c.drive_connect(5, b"encB", "FB") is False
    link = c.drive_get(5)
    assert link.refresh_enc == b"encA" and link.folder_id == "FA"
    left = {r[0] for r in c.conn.execute("SELECT nonce FROM drive_oauth")}
    assert left == {"m1"}
    assert c.drive_disconnect(5) is True and c.drive_connect(5, b"encB", "FA") is True


def test_forget_erases_drive(tmp_path):
    c = make(tmp_path)
    c.admit_guest(5, "nick")
    c.drive_connect(5, b"enc", "F1")
    c.add_oauth_nonce(5, "n1", c.clock() + 600)
    c.drive_connect(6, b"other", "F6")
    assert c.forget(5, "who5") is True
    assert c.drive_get(5) is None and c.conn.execute("SELECT count(*) FROM drive_oauth").fetchone()[0] == 0
    assert c.drive_get(6).refresh_enc == b"other"


# --- этап 4: лимит гостя ---------------------------------------------------------------------------

def test_schema_grows_only(tmp_path):
    """Старая база (без таблиц этапа 4) открывается: новые таблицы добавлены, прежние строки целы."""
    c = make(tmp_path)
    c.allow_add("oldnick")
    c.conn.execute("DROP TABLE guest_spend")
    c.conn.execute("DROP TABLE guest_limit")
    c.close()
    c = make(tmp_path)
    names = {r["name"] for r in c.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"guest_spend", "guest_limit"} <= names
    assert c.conn.execute("SELECT nick FROM allow").fetchone()[0] == "oldnick"
    c.close()


def test_forget_erases_limit(tmp_path):
    c = make(tmp_path)
    c.admit_guest(5, "nick")
    c.spend_add(5, "2026-12", 3.0)
    c.spend_add(6, "2026-12", 1.0)
    c.limit_row(5, "2026-12")
    c.limit_word(5, lambda taken: "сосна")
    c.limit_row(6, "2026-12")
    assert c.forget(5, "who5") is True
    assert c.spend_of(5, "2026-12") == 0 and c.uid_by_word("сосна") is None
    assert c.conn.execute("SELECT count(*) FROM guest_limit WHERE uid=5").fetchone()[0] == 0
    assert c.spend_of(6, "2026-12") == 1.0  # чужие строки целы
    c.close()


def test_limit_row_month_switch_keeps_block(tmp_path):
    c = make(tmp_path)
    c.limit_row(5, "2026-12")
    c.limit_extend(5, "2026-12")
    c.limit_warn(5)
    c.limit_block(5)
    r = c.limit_row(5, "2027-01")
    assert (r["extensions"], r["warned"]) == (0, 0) and r["blocked_at"] is not None
    with pytest.raises(ValueError):
        c.limit_row("5", "2027-01")
    c.close()


# --- LOG-26 этап 6: флаги функций ------------------------------------------------------------------------------

def test_features_default_off_guest(tmp_path):
    """Флаг «Оставить дневник близким» по умолчанию выключен у всех, кроме засеянного владельца."""
    c = make(tmp_path)
    ready_guest(c, 222)
    c.add_guest(222)
    assert control_mod.FEATURES == {"heirs": False}
    assert c.feature(222, "heirs") is False and c.flags(222) == {"heirs": False}
    assert c.feature(333, "heirs") is False  # нет человека — тоже значение по умолчанию
    assert c.conn.execute("SELECT count(*) FROM features").fetchone()[0] == 0
    with pytest.raises(KeyError):
        c.feature(222, "nope")
    with pytest.raises(KeyError):
        c.set_feature(222, "nope", True)
    c.close()


def test_set_feature_changed_rowcount(tmp_path):
    clock = Clock(1000.0)
    c = make(tmp_path, clock)
    assert c.set_feature(222, "heirs", False) is False  # совпадает с умолчанием — без записи
    assert c.conn.execute("SELECT count(*) FROM features").fetchone()[0] == 0
    assert c.set_feature(222, "heirs", True) is True and c.feature(222, "heirs") is True
    clock.advance(5)
    assert c.set_feature(222, "heirs", True) is False  # повтор — без записи и без смены времени
    assert c.conn.execute("SELECT updated_at FROM features").fetchone()[0] == 1000.0
    assert c.set_feature(222, "heirs", False) is True and c.feature(222, "heirs") is False
    assert c.conn.execute("SELECT updated_at FROM features").fetchone()[0] == 1005.0
    c.close()


def test_owner_flag_seeded_on(tmp_path):
    """Миграция: у владельца флаг включён — до этапа 6 рубильник у него работал всегда."""
    c = make(tmp_path)
    c.ensure_owner(111)
    assert c.feature(111, "heirs") is True
    c.ensure_owner(111)
    assert c.conn.execute("SELECT count(*) FROM features").fetchone()[0] == 1
    c.close()


def test_owner_flag_seed_keeps_off(tmp_path):
    """Выбор владельца «выкл» повторный старт не сбрасывает."""
    c = make(tmp_path)
    c.ensure_owner(111)
    assert c.set_feature(111, "heirs", False) is True
    c.close()
    c = make(tmp_path)
    c.ensure_owner(111)
    assert c.feature(111, "heirs") is False
    c.close()


def test_forget_clears_features(tmp_path):
    c = make(tmp_path)
    ready_guest(c, 222)
    c.set_feature(222, "heirs", True)
    c.set_feature(333, "heirs", True)
    assert c.forget(222, "who222") is True
    assert c.feature(222, "heirs") is False and c.feature(333, "heirs") is True


def test_schema_grows_old_db_opens(tmp_path):
    """control.db без таблицы features (до этапа 6) открывается: таблица добавляется, данные целы."""
    path = tmp_path / "control.db"
    old = sqlite3.connect(path)
    old.executescript(control_mod.SCHEMA.split("CREATE TABLE IF NOT EXISTS features")[0])
    old.execute("INSERT INTO people(uid, role, box_dir, status, created_at) VALUES(111, 'owner', '.', 'active', 1)")
    old.commit()
    old.close()
    c = Control(path)
    assert c.owner_uid() == 111 and c.feature(111, "heirs") is False  # засев — при ensure_owner
    c.ensure_owner(111)
    assert c.feature(111, "heirs") is True
    c.close()


def test_feature_flags_object(tmp_path):
    c = make(tmp_path)
    f = control_mod.FeatureFlags(c, 222)
    assert f.get() == {"heirs": False} and f.on("heirs") is False
    assert f.set("heirs", True) is True and f.get() == {"heirs": True} and c.feature(223, "heirs") is False
    c.close()


# --- этап 7: близкий человека -------------------------------------------------------------------------------------
def test_heirs_token_one_time(tmp_path):
    c = make(tmp_path)
    token = c.heirs_invite(5)
    assert len(token) >= 22
    row = c.heirs_contact(5)
    assert row["status"] == "pending" and row["contact_id"] is None and row["token_hash"] != token
    assert token not in str(dict(row))  # в базе только хеш
    assert c.heirs_claim(token, 77) == 5
    row = c.heirs_contact(5)
    assert row["status"] == "confirmed" and row["contact_id"] == 77 and row["token_hash"] is None
    assert c.heirs_claim(token, 77) is None and c.heirs_claim(token, 78) is None  # второй раз не работает
    assert c.heirs_contact(5)["contact_id"] == 77
    assert c.heirs_claim("wrong", 77) is None and c.heirs_claim("", 77) is None and c.heirs_claim(None, 77) is None


def test_heirs_token_expired(tmp_path):
    clock = Clock()
    c = make(tmp_path, clock)
    token = c.heirs_invite(5)
    clock.advance(control_mod.HEIRS_INVITE_TTL + 1)
    assert c.heirs_claim(token, 77) is None
    assert c.heirs_contact(5)["status"] == "pending"


def test_heirs_self_invite_refused(tmp_path):
    c = make(tmp_path)
    token = c.heirs_invite(5)
    assert c.heirs_claim(token, 5) is None
    assert c.heirs_claim(token, 6) == 5  # токен не сгорел от попытки самого человека


def test_heirs_reinvite_drops_contact(tmp_path):
    c = make(tmp_path)
    t1 = c.heirs_invite(5)
    assert c.heirs_claim(t1, 77) == 5
    t2 = c.heirs_invite(5)
    row = c.heirs_contact(5)
    assert row["status"] == "pending" and row["contact_id"] is None and t2 != t1
    assert c.heirs_claim(t1, 78) is None and c.heirs_claim(t2, 78) == 5
    assert c.heirs_remove(5) and c.heirs_contact(5) is None and not c.heirs_remove(5)


def test_heirs_forget_person_and_contact(tmp_path):
    c = make(tmp_path)
    for uid, contact in ((5, 77), (6, 88)):
        assert c.heirs_claim(c.heirs_invite(uid), contact) == uid
    assert c.forget(5, "who5")  # человек: строка стёрта
    assert c.heirs_contact(5) is None
    assert c.forget(88, "who88")  # близкий: связь у человека снята, строка осталась
    row = c.heirs_contact(6)
    assert row["status"] == "pending" and row["contact_id"] is None


def test_heirs_active_flag_and_status(tmp_path):
    c = make(tmp_path)
    for uid in (5, 6, 7):
        c.heirs_claim(c.heirs_invite(uid), uid + 100)
    c.heirs_invite(8)  # без «Старта»
    for uid in (5, 6, 8):
        c.set_feature(uid, "heirs", True)
    c.heirs_block(6, 106)
    assert [r["uid"] for r in c.heirs_active()] == [5]  # 6 — близкий заблокировал, 7 — флаг выкл, 8 — нет «Старта»
    assert not c.heirs_block(6, 106) and not c.heirs_block(5, 999)  # чужой id близкого не блокирует


def test_heirs_fire_mark_once(tmp_path):
    c = make(tmp_path)
    c.heirs_claim(c.heirs_invite(5), 77)
    assert c.heirs_fire_mark(5, 1000.0)
    assert not c.heirs_fire_mark(5, 1000.0)
    assert c.heirs_fire_undo(5, 1000.0) and not c.heirs_fire_undo(5, 1000.0)
    assert c.heirs_fire_mark(5, 1000.0)
    c.heirs_invite(9)
    assert not c.heirs_fire_mark(9, 1000.0)  # без подтверждённого близкого отметки нет
    assert c.heirs_warned(5, "warn3", 1000.0, 50.0)
    row = c.heirs_contact(5)
    assert (row["warn14_for"], row["warn3_for"], row["warn3_at"]) == (1000.0, 1000.0, 50.0)
    with pytest.raises(ValueError):
        c.heirs_warned(5, "fire", 1.0, 1.0)


def test_heirs_old_db_opens(tmp_path):
    path = tmp_path / "control.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE features (uid INTEGER NOT NULL, key TEXT NOT NULL, enabled INTEGER NOT NULL, "
                 "updated_at REAL NOT NULL, PRIMARY KEY (uid, key))")
    conn.execute("INSERT INTO features VALUES (1, 'heirs', 1, 0)")
    conn.commit()
    conn.close()
    c = Control(path)
    assert c.feature(1, "heirs") and c.heirs_contact(1) is None and c.heirs_active() == []


# --- LOG-26 этап 8: веб-админка -----------------------------------------------------------------------------------

def test_set_stop_and_ready_guests(tmp_path):
    c = make(tmp_path)
    c.ensure_owner(111)
    assert c.stopped()
    c.set_stop(False)
    assert not c.stopped() and c.get_setting("stop") is False
    c.set_stop(True)
    assert c.stopped()
    ready_guest(c, 222)
    c.admit_guest(333, "apply")  # только согласие впереди — не готов
    ready_guest(c, 444)
    c.conn.execute("UPDATE guest_profile SET consent_version='old' WHERE uid=444")  # старая редакция — не готов
    assert c.ready_guests() == [222]
    c.close()


def test_admin_people_no_ids(tmp_path):
    c = make(tmp_path)
    c.ensure_owner(111)
    c.allow_add("guest_nick")
    c.allow_bind("guest_nick", 222)
    ready_guest(c, 222)
    c.allow_add("later_nick")
    c.apply(333, lambda taken: "кедр")
    c.set_stop(False)
    c.add_guest(222)
    rows = c.admin_people(lambda uid: "warn")
    assert [r["label"] for r in rows] == ["@guest_nick", "@later_nick", "кедр"]
    g, later, word = rows
    assert g == {"label": "@guest_nick", "via": "nick", "app": None, "step": "done", "ready": True,
                 "admitted": True, "box": True, "drive": False, "limit": "warn", "erase_due": None}
    assert later["step"] is None and not later["admitted"] and later["limit"] is None
    assert word["app"] == "pending" and word["via"] == "apply" and word["limit"] is None
    flat = repr(rows)
    assert "222" not in flat and "333" not in flat and "111" not in flat
    c.close()


def test_limit_peek_does_not_write(tmp_path):
    c = make(tmp_path)
    assert c.limit_peek(222) is None
    assert c.conn.execute("SELECT count(*) FROM guest_limit").fetchone()[0] == 0
    c.close()


def test_open_asks_and_spenders(tmp_path):
    c = make(tmp_path)
    c.apply(222, lambda taken: "кедр")
    c.limit_row(222, "2026-12")
    c.limit_row(333, "2026-12")
    c.limit_word(333, lambda taken: "дуб")
    c.limit_ask(222, 0)
    c.limit_ask(333, 0)
    c.limit_row(444, "2026-12")
    assert sorted(c.open_asks()) == ["дуб", "кедр"]
    c.spend_add(222, "2026-12", 1.0)
    c.spend_add(333, "2026-12", 0.0)
    c.spend_add(444, "2026-11", 2.0)
    assert c.spenders("2026-12") == 1
    c.close()


def test_broadcast_log_numbers_only(tmp_path):
    c = make(tmp_path)
    c.broadcast_log("list", 3, 2, 1, 0)
    (row,) = c.broadcasts()
    assert set(row) == {"at", "target", "recipients", "sent", "blocked", "failed"}
    assert (row["target"], row["recipients"], row["sent"], row["blocked"], row["failed"]) == ("list", 3, 2, 1, 0)
    with pytest.raises(sqlite3.IntegrityError):
        c.broadcast_log("nick", 1, 1, 0, 0)
    c.close()


# --- LOG-26 этап 10: удаление человека ------------------------------------------------------------------------

def _all_rows_of(c, uid: int, who: str) -> list[tuple]:
    """Строки, где встречается uid или псевдоним `who`, во всех таблицах схемы (обход `sqlite_master`)."""
    out = []
    for (name,) in c.conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        for row in c.conn.execute(f'SELECT * FROM "{name}"').fetchall():
            if any(v == uid or v == who for v in tuple(row)):
                out.append((name, tuple(row)))
    return out


def _full_guest(c, uid: int, who: str, nick: str, word: str) -> None:
    c.allow_add(nick)
    c.allow_bind(nick, uid)
    ready_guest(c, uid)
    c.apply(uid, lambda taken: word)
    c.add_guest(uid)
    c.drive_connect(uid, b"enc", "F")
    c.add_oauth_nonce(uid, f"n{uid}", c.clock() + 600)
    c.limit_row(uid, "2026-12")
    c.spend_add(uid, "2026-12", 1.5)
    c.spend_add(uid, "2026-11", 0.5)
    c.set_feature(uid, "heirs", True)
    c.heirs_invite(uid)
    c.track_event(who, "unknown", "start", "{}")
    rid = c.feedback_create("вопрос", "all", 2, c.clock() + 7 * 86400)  # этап 12: вопрос и ответ отзыва
    c.feedback_sent(rid, uid, 9000 + uid % 100)
    c.feedback_answer(rid, uid, f"ответ {word}", "2026-12-13")


def test_erase_request_due_cancel_and_ready(tmp_path):
    clock = Clock()
    c = make(tmp_path, clock)
    c.ensure_owner(111)
    c.set_stop(False)
    ready_guest(c, 222)
    c.add_guest(222)
    assert c.admitted(222) and c.ready_guests() == [222]
    due = c.erase_request(222)
    assert due == clock.t + control_mod.ERASE_DELAY == c.erase_due(222)
    assert not c.admitted(222) and not c.guest_ready(222) and c.ready_guests() == []  # допуск снят, данные целы
    assert c.profile(222) is not None and c.person(222) is not None
    clock.advance(100)
    assert c.erase_request(222) == due  # повтор — прежний срок
    assert c.erase_ready(due - 1) == [] and c.erase_ready(due) == [222]
    assert c.erase_cancel(222) is True and c.erase_cancel(222) is False
    assert c.erase_due(222) is None and c.admitted(222)  # отмена возвращает допуск
    assert c.erase_request(111) is None and c.erase_due(111) is None  # владельцу — никогда
    assert c.erase_request("222") is None and c.erase_due("x") is None and c.erase_cancel(None) is False
    c.close()


def test_erase_final_leaves_no_rows(tmp_path):
    c = make(tmp_path)
    c.ensure_owner(111)
    c.set_stop(False)
    _full_guest(c, 222, "who222", "guest_nick", "кедр")
    _full_guest(c, 333, "who333", "other_nick", "мох")
    assert c.heirs_claim(c.heirs_invite(333), 222) == 333  # 222 — близкий у 333
    c.erase_request(222)
    c.erase_request(333)
    assert c.knows(222, "who222") and _all_rows_of(c, 222, "who222")
    before_333 = _all_rows_of(c, 333, "who333")
    assert c.erase_final(222, "who222") is True
    left = _all_rows_of(c, 222, "who222")
    assert left == [], left
    assert not c.knows(222, "who222") and c.person(222) is None
    assert c.erase_final(222, "who222") is False  # повтор — стирать нечего
    row = c.heirs_contact(333)  # чужая связь снята, а не удалена
    assert row is not None and row["status"] == "pending" and row["contact_id"] is None
    assert c.person(333) is not None and c.profile(333) is not None and c.erase_due(333) is not None
    assert len(_all_rows_of(c, 333, "who333")) == len(before_333)
    c.close()


def test_erase_folds_spend_into_pool(tmp_path):
    c = make(tmp_path)
    c.ensure_owner(111)
    for uid in (222, 333):
        _full_guest(c, uid, f"who{uid}", f"nick_{uid}", f"w{uid}")
    pool = c.spend_pool("2026-12")
    assert pool == 3.0 and c.spenders("2026-12") == 2
    c.erase_final(222, "who222")
    assert c.spend_pool("2026-12") == pool and c.spend_pool("2026-11") == 1.0  # пул месяца не освобождается
    assert c.spend_of(222, "2026-12") == 0.0 and c.spend_of(control_mod.GONE_UID, "2026-12") == 1.5
    assert c.spenders("2026-12") == 1  # строка удалённых человеком не считается
    c.erase_final(333, "who333")
    assert c.spend_of(control_mod.GONE_UID, "2026-12") == 3.0 and c.spenders("2026-12") == 0
    c.close()


def test_erase_final_never_owner(tmp_path):
    c = make(tmp_path)
    c.ensure_owner(111)
    c.set_feature(111, "heirs", True)
    c.conn.execute("INSERT INTO deletions(uid, requested_at, due_at) VALUES(111, 0, 0)")  # даже если строка есть
    assert c.erase_final(111, "who111") is False
    assert c.person(111).owner and c.feature(111, "heirs") and c.admitted(111)
    c.close()


def test_knows(tmp_path):
    c = make(tmp_path)
    assert not c.knows(5, "who5") and not c.knows("5", "who5")
    c.track_event("who5", "unknown", "start_stranger", "{}")
    assert c.knows(5, "who5")


def test_admin_people_erase_due(tmp_path):
    clock = Clock()
    c = make(tmp_path, clock)
    c.ensure_owner(111)
    c.apply(333, lambda taken: "кедр")
    due = c.erase_request(333)
    (row,) = c.admin_people()
    assert row["erase_due"] == due and not row["admitted"]
    c.close()


# --- LOG-26 этап 12: запрос отзыва ----------------------------------------------------------------------------

def _fb(tmp_path, clock=None):
    c = make(tmp_path, clock)
    c.ensure_owner(111)
    return c


def test_feedback_create_send_and_find(tmp_path):
    clock = Clock()
    c = _fb(tmp_path, clock)
    rid = c.feedback_create("Как вам?", "all", 2, clock.t + 7 * 86400)
    assert c.feedback_request(rid)["text"] == "Как вам?" and c.feedback_request("1") is None
    c.feedback_sent(rid, 222, 50)
    c.feedback_sent(rid, 222, 51)  # повтор не меняет message_id
    c.feedback_tally(rid, 1, 1, 0)
    assert (c.feedback_request(rid)["sent"], c.feedback_request(rid)["blocked"]) == (1, 1)
    assert c.feedback_find(222, clock.t, reply_to=50)["request_id"] == rid
    assert c.feedback_find(222, clock.t, reply_to=51) is None and c.feedback_find(333, clock.t, reply_to=50) is None
    assert c.feedback_find(222, clock.t) is None  # окна нет, пока не нажата «Ответить»
    assert c.feedback_wait(rid, 222, 60, clock.t + 900) is True
    assert c.feedback_find(222, clock.t)["request_id"] == rid
    assert c.feedback_find(222, clock.t, reply_to=60)["request_id"] == rid  # reply на подсказку
    clock.advance(901)
    assert c.feedback_find(222, clock.t) is None  # окно истекло
    c.close()


def test_feedback_window_one_per_person(tmp_path):
    clock = Clock()
    c = _fb(tmp_path, clock)
    r1 = c.feedback_create("Первый", "all", 1, clock.t + 86400)
    r2 = c.feedback_create("Второй", "all", 1, clock.t + 86400)
    c.feedback_sent(r1, 222, 50)
    c.feedback_sent(r2, 222, 70)
    c.feedback_wait(r1, 222, 51, clock.t + 900)
    c.feedback_wait(r2, 222, 71, clock.t + 900)
    assert c.feedback_find(222, clock.t)["request_id"] == r2
    assert c.feedback_ask_of(r1, 222)["wait_until"] is None
    c.close()


def test_feedback_window_closed_request_and_reply_still_found(tmp_path):
    clock = Clock()
    c = _fb(tmp_path, clock)
    rid = c.feedback_create("Вопрос", "all", 1, clock.t + 100)
    c.feedback_sent(rid, 222, 50)
    c.feedback_wait(rid, 222, 51, clock.t + 900)
    clock.advance(200)  # приём закрыт, окно ещё «живо»
    assert c.feedback_find(222, clock.t) is None
    ask = c.feedback_find(222, clock.t, reply_to=50)
    assert ask is not None and ask["closes_at"] <= clock.t  # reply на закрытый — найден, ответит «не принимаю»
    c.close()


def test_feedback_last_answer_replaces_and_hides_uid(tmp_path):
    c = _fb(tmp_path)
    rid = c.feedback_create("Вопрос", "list", 3, c.clock() + 86400)
    for uid in (222, 333, 444):
        c.feedback_sent(rid, uid, uid)
    assert c.feedback_answer(rid, 222, "первый ответ", "2026-12-13") is True
    assert c.feedback_answer(rid, 222, "второй ответ", "2026-12-14") is False  # замена — не первый
    c.feedback_answer(rid, 333, "ответ 333", "2026-12-13")
    c.feedback_decline(rid, 444)
    answers = c.feedback_answers(rid)
    assert sorted(a["answer"] for a in answers) == ["второй ответ", "ответ 333"]
    assert all(set(a) == {"answer", "answered_on"} for a in answers)
    (row,) = c.feedback_list()
    assert (row["answered"], row["declined"], row["recipients"]) == (2, 1, 3)
    assert c.feedback_answer(rid, 999, "чужой", "2026-12-13") is False  # не адресат — ничего
    c.close()


def test_feedback_decline_keeps_given_answer(tmp_path):
    c = _fb(tmp_path)
    rid = c.feedback_create("Вопрос", "all", 1, c.clock() + 86400)
    c.feedback_sent(rid, 222, 1)
    c.feedback_answer(rid, 222, "ответ", "2026-12-13")
    c.feedback_decline(rid, 222)
    assert c.feedback_ask_of(rid, 222)["status"] == "answered" and len(c.feedback_answers(rid)) == 1
    c.close()


def test_feedback_answers_not_chronological(tmp_path):
    c = _fb(tmp_path)
    rid = c.feedback_create("Вопрос", "all", 40, c.clock() + 86400)
    for uid in range(1000, 1040):
        c.feedback_sent(rid, uid, 1)
        c.feedback_answer(rid, uid, f"a{uid}", "2026-12-13")
    order = [a["answer"] for a in c.feedback_answers(rid)]
    assert sorted(order) == [f"a{u}" for u in range(1000, 1040)] and order != sorted(order)
    c.close()


def test_feedback_answers_hidden_while_erase_pending(tmp_path):
    c = _fb(tmp_path)
    ready_guest(c, 222)
    rid = c.feedback_create("Вопрос", "all", 1, c.clock() + 86400)
    c.feedback_sent(rid, 222, 1)
    c.feedback_answer(rid, 222, "ответ", "2026-12-13")
    c.erase_request(222)
    assert c.feedback_answers(rid) == [] and c.feedback_list()[0]["answered"] == 0
    c.erase_cancel(222)
    assert len(c.feedback_answers(rid)) == 1
    c.close()


def test_feedback_purge_and_delete(tmp_path):
    clock = Clock()
    c = _fb(tmp_path, clock)
    r1 = c.feedback_create("Старый", "all", 1, clock.t + 7 * 86400)
    r2 = c.feedback_create("Новый", "all", 1, clock.t + 7 * 86400)
    for rid in (r1, r2):
        c.feedback_sent(rid, 222, rid)
    c.feedback_answer(r1, 222, "давний ответ", "2026-11-01")
    c.feedback_answer(r2, 222, "свежий ответ", "2026-12-12")
    assert c.feedback_purge(clock.t, "2026-11-13", 30 * 86400) == 1  # очищен только давний ответ
    assert c.feedback_answers(r1) == [] and c.feedback_ask_of(r1, 222)["status"] == "answered"
    assert [a["answer"] for a in c.feedback_answers(r2)] == ["свежий ответ"]
    clock.advance(37 * 86400 + 1)  # 30 суток после закрытия приёма — запросы удаляются целиком
    c.feedback_purge(clock.t, "2026-11-13", 30 * 86400)
    assert c.feedback_list() == [] and c.conn.execute("SELECT count(*) FROM feedback_asks").fetchone()[0] == 0
    r3 = c.feedback_create("Ещё", "all", 1, clock.t + 86400)
    c.feedback_sent(r3, 222, 5)
    assert c.feedback_delete(r3) is True and c.feedback_delete(r3) is False and c.feedback_delete("x") is False
    assert c.feedback_list() == [] and c.feedback_ask_of(r3, 222) is None
    c.close()


def test_feedback_forget_and_knows(tmp_path):
    c = _fb(tmp_path)
    rid = c.feedback_create("Вопрос", "all", 1, c.clock() + 86400)
    c.feedback_sent(rid, 555, 1)
    assert c.knows(555, "who555")  # кроме вопроса о человеке ничего нет — он всё равно «известен»
    c.feedback_answer(rid, 555, "ответ", "2026-12-13")
    assert c.forget(555, "who555") is True
    assert not c.knows(555, "who555") and c.feedback_ask_of(rid, 555) is None
    assert c.feedback_request(rid) is not None  # запрос со счётчиками — агрегат без uid, остаётся
    c.close()


def test_consent_version_unchanged():
    """Этап 12 не меняет редакцию согласия: вопросы владельца уже описаны в политике (§4)."""
    assert control_mod.CONSENT_VERSION == "2026-12-13"
