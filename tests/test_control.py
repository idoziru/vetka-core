"""LOG-26 этапы 1–2: общий control.db — люди и ящики, общий стоп, настройки, разовая уборка прежнего владельца (LOG-40);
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


def _legacy_owner(c, uid=111):
    """Состояние прода до LOG-40: строка владельца с ящиком «.», его Диск, nonce OAuth, флаг и ключи старого режима."""
    c.conn.execute("INSERT INTO people(uid, role, box_dir, status, created_at) VALUES(?, 'owner', '.', 'active', 1)",
                   (uid,))
    c.conn.execute("INSERT INTO features(uid, key, enabled, updated_at) VALUES(?, 'heirs', 1, 1)", (uid,))
    c.conn.execute("INSERT INTO drive(uid, status, refresh_enc, folder_id, updated_at) "
                   "VALUES(?, 'connected', x'00', 'F', 1)", (uid,))
    c.add_oauth_nonce(uid, "n1", 10**10)
    c.set_setting("owner_storage", "vetka")
    c.set_setting("keeper_on_drive", True)
    for key in ("tg_offset_migrated", "migrate_listed_at", "migrate_verify", "keeper_legacy"):
        c.set_state(key, 1)
    c.conn.execute("INSERT INTO migrate_files(path, state) VALUES('2026/01.md', 'done')")


def test_drop_legacy_owner_removes_rows_keeps_admins(tmp_path):
    """LOG-40: разовая уборка удаляет строку владельца и всё о нём по uid, ключи старого режима и журнал переноса;
    `admins`, `admin_journal`, чужие строки, `tg_offset` и файлы в data_dir не трогает; повтор ничего не делает."""
    c = make(tmp_path)
    c.admins_seed(111, "o@example.org")
    c.conn.execute("INSERT INTO admin_journal(at, actor, action, obj, prev, hash) VALUES(1, 'admin:1', 'x', '', '', 'h')")
    _legacy_owner(c)
    ready_guest(c, 222)
    c.add_guest(222)
    c.set_state("tg_offset", 77)
    old = tmp_path / "log.db"
    old.write_bytes(b"old")
    assert c.drop_legacy_owner() is True
    assert c.person(111) is None and c.person(222) is not None
    for table in ("features", "drive", "drive_oauth"):
        assert c.conn.execute(f"SELECT count(*) FROM {table} WHERE uid=111").fetchone()[0] == 0
    assert c.get_setting("owner_storage") is None and c.get_setting("keeper_on_drive") is None
    assert all(c.get_state(k) is None for k in ("tg_offset_migrated", "migrate_listed_at", "migrate_verify",
                                                "keeper_legacy"))
    assert c.conn.execute("SELECT count(*) FROM migrate_files").fetchone()[0] == 0
    assert c.get_state("tg_offset") == 77
    assert [a["tg_id"] for a in c.admins()] == [111] and c.owner_uid() == 111
    assert c.conn.execute("SELECT count(*) FROM admin_journal").fetchone()[0] == 1
    assert old.read_bytes() == b"old"
    assert c.drop_legacy_owner() is False  # идемпотентно
    c.close()


def test_drop_legacy_owner_nothing_to_do(tmp_path):
    c = make(tmp_path)
    c.admins_seed(111, "")
    ready_guest(c, 111)
    c.add_guest(111)  # админ, прошедший путь гостя: его строку уборка не трогает
    assert c.drop_legacy_owner() is False
    assert c.person(111).role == "guest" and c.admitted(111) is False  # общий стоп
    c.close()


def test_admin_is_not_a_user(tmp_path):
    """LOG-40: OWNER_TELEGRAM_ID даёт только роль админа: без пути гостя он не допущен и ящика у него нет."""
    c = make(tmp_path)
    c.admins_seed(111, "")
    c.set_setting("stop", False)
    assert c.owner_uid() == 111 and c.people() == [] and not c.admitted(111)
    ready_guest(c, 111)
    assert c.ready_guests() == [111]  # без исключения для админа
    c.add_guest(111)
    assert c.admitted(111) and c.person(111).role == "guest"
    assert not c.admitted(999) and not c.admitted(None) and not c.admitted("111")
    c.close()


def test_stop_default_on(tmp_path):
    c = make(tmp_path)
    c.admins_seed(111, "")
    ready_guest(c, 222)
    c.add_guest(222)
    assert c.stopped() and c.get_setting("stop") is None  # ключа нет — стоп включён
    assert not c.admitted(111) and not c.admitted(222)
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
    assert [p.role for p in c.people()] == ["guest", "guest"]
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
    assert c.get_state("tg_offset") == 1234 and [p.uid for p in c.people()] == [111]
    assert not c.admitted(111)  # LOG-40: строка прежнего владельца не допускается, её уберёт drop_legacy_owner
    names = {r["name"] for r in c.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"allow", "applications", "guest_profile", "events", "event_who"} <= names
    schema = sorted(tuple(r) for r in c.conn.execute("SELECT name, sql FROM sqlite_master"))
    c.close()
    c = Control(path)
    assert sorted(tuple(r) for r in c.conn.execute("SELECT name, sql FROM sqlite_master")) == schema
    assert c.get_state("tg_offset") == 1234 and c.owner_uid() is None  # админ — только из admins
    assert c.drop_legacy_owner() is True and c.people() == [] and c.get_state("tg_offset") == 1234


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
    assert not c.advance(5, "name", "done", name="Аня")  # шаг не тот
    clock.advance(10)
    assert c.accept_consent(5, adult=True) and not c.accept_consent(5, adult=True)
    p = c.profile(5)
    assert p.step == "name" and p.consent_version == CONSENT_VERSION and p.consent_at == clock.t  # LOG-47: сразу имя
    with pytest.raises(ValueError):
        c.advance(5, "name", "done", via="apply")
    assert not c.guest_ready(5)
    assert c.advance(5, "name", "done", name="Аня", tz="Asia/Nicosia")
    assert c.profile(5).country is None and c.profile(5).gender is None  # страну и род vetka спросит позже
    assert c.profile_set(5, country="Кипр", gender="f") and c.profile(5).country == "Кипр"
    with pytest.raises(ValueError):
        c.profile_set(5, step="consent")
    assert not c.tz_guessed(5)
    c.tz_guess_mark(5)
    assert c.tz_guessed(5) and c.knows(5, "w")
    assert c.tz_confirm(5) and not c.tz_guessed(5) and c.profile(5).tz == "Asia/Nicosia"
    c.tz_guess_mark(5)
    assert c.tz_confirm(5, "Europe/Moscow") and c.profile(5).tz == "Europe/Moscow" and not c.tz_guessed(5)
    c.tz_guess_mark(5)
    assert c.guest_ready(5) and not c.reconsent(5)
    assert c.forget(5, "w") and not c.tz_guessed(5) and not c.knows(5, "w")  # LOG-47: отметка стирается с человеком


def test_consent_needs_adult_and_stores_only_flag(tmp_path):
    """LOG-42: без явного «мне есть 18» (`adult is True`) согласие не записывается — ни версия, ни отметка; с ним —
    отметка `consent_age` с редакцией согласия и временем. Возраста и даты рождения в схеме нет; `forget` стирает
    отметку, `knows` её видит."""
    clock = Clock()
    c = make(tmp_path, clock)
    c.admit_guest(5, "apply")
    for adult in (False, None, 1, "yes"):
        assert c.accept_consent(5, adult=adult) is False
    p = c.profile(5)
    assert (p.step, p.consent_version, p.consent_at) == ("consent", None, None) and c.consent_age(5) is None
    with pytest.raises(TypeError):
        c.accept_consent(5)  # подтверждение — обязательный аргумент
    clock.advance(10)
    assert c.accept_consent(5, adult=True) and not c.accept_consent(5, adult=True)
    assert c.consent_age(5) == CONSENT_VERSION == c.profile(5).consent_version
    row = c.conn.execute("SELECT * FROM consent_age WHERE uid=5").fetchone()
    assert tuple(row) == (5, CONSENT_VERSION, clock.t)
    cols = {t: [r["name"] for r in c.conn.execute(f"PRAGMA table_info({t})")] for t in ("consent_age", "guest_profile")}
    assert cols["consent_age"] == ["uid", "consent_version", "at"]
    assert not [n for n in sum(cols.values(), []) if "age" in n and n != "consent_age" or "birth" in n or "born" in n]
    assert c.consent_age(6) is None and c.consent_age("5") is None
    c.conn.execute("DELETE FROM guest_profile WHERE uid=5")
    assert c.knows(5, "w5") and c.forget(5, "w5") and c.consent_age(5) is None and not c.knows(5, "w5")
    c.close()


def test_reconsent_on_new_version(tmp_path, monkeypatch):
    c = make(tmp_path)
    ready_guest(c, 5)
    monkeypatch.setattr(control_mod, "CONSENT_VERSION", "2099-01-01")
    assert not c.guest_ready(5)
    assert c.reconsent(5) and c.profile(5).step == "consent"


def test_admitted_and_add_guest_need_ready_profile(tmp_path):
    c = make(tmp_path)
    c.admins_seed(111, "")
    c.set_setting("stop", False)
    c.admit_guest(222, "apply")
    with pytest.raises(ValueError):
        c.add_guest(222)  # без согласия и онбординга ящика нет
    assert c.person(222) is None
    c.accept_consent(222, adult=True)
    with pytest.raises(ValueError):
        c.add_guest(222)
    c.advance(222, "name", "done", country="Кипр", name="Гость", gender="n", tz="Asia/Nicosia")
    c.add_guest(222)
    assert c.admitted(222)
    c.conn.execute("UPDATE guest_profile SET consent_version='old' WHERE uid=222")
    assert not c.admitted(222)  # ящик есть, согласие старой редакции — не допущен
    with pytest.raises(ValueError):
        c.add_guest(111)  # LOG-40: админу без пути гостя ящика нет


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


def test_limit_flags_per_period(tmp_path):
    """LOG-52: продления и отметки лимита живут в периоде (`cycle_flags`) — новый период начинается чистым, блок не
    липкий; строка `guest_limit` хранит только слово и просьбу."""
    c = make(tmp_path)
    c.limit_row(5, "2026-12")
    assert c.limit_ask(5, 86400)
    assert c.limit_extend(5, 0, "2026-12")
    assert c.limit_warn(5, 0) and not c.limit_warn(5, 0)
    assert c.limit_block(5, 0) and c.limit_notify(5, 0, "2026-12-13") and not c.limit_notify(5, 0, "2026-12-13")
    assert not c.limit_line(5, 0, "2026-12-13")  # в день полного текста строки нет
    assert c.limit_line(5, 0, "2026-12-14") and not c.limit_line(5, 0, "2026-12-14")
    r = c.limit_flags(5, 0)
    assert (r["extensions"], r["warned"]) == (1, 1) and r["blocked_at"] is not None
    assert c.limit_flags(5, 1) is None
    assert c.limit_claim_back(5, 1) and not c.limit_claim_back(5, 1)
    assert c.limit_unclaim_back(5, 1) and c.limit_claim_back(5, 1)
    assert c.limit_row(5, "2027-01")["ask_at"] is None  # продление закрыло просьбу
    with pytest.raises(ValueError):
        c.limit_row("5", "2027-01")
    c.close()


def test_migrate_cycles_once(tmp_path):
    """LOG-52, разовый перевод: якорь «день выкладки» всем людям и профилям с согласием (новым — первое согласие),
    «в месяц» → оставшиеся календарные месяцы, запас — без срока, ушедшее из кодов → период −1, прибавка админа
    месяца → период 0; одной транзакцией с меткой, повтор ничего не меняет."""
    c = make(tmp_path)
    now = 1_800_000_000.0
    c.conn.execute("INSERT INTO people(uid, role, box_dir, created_at) VALUES(5, 'guest', 'users/a', 1)")
    c.conn.execute("INSERT INTO guest_profile(uid, via, step, consent_at, created_at, updated_at) "
                   "VALUES(6, 'nick', 'done', 2, 2, 2)")
    c.conn.execute("INSERT INTO guest_profile(uid, via, step, created_at, updated_at) VALUES(7, 'nick', 'consent', 3, 3)")
    stock = c.promo_create("S5X", "s5x", "", "stock", 10, 0, None, None, False, 1)
    month = c.promo_create("M5X", "m5x", "", "monthly", 20, 3, None, None, False, 1)
    gone = c.promo_create("G5X", "g5x", "", "monthly", 20, 1, None, None, False, 1)
    c.conn.execute("INSERT INTO promo_uses(code_id, uid, kind, convs, from_month, until_month, via, at) "
                   "VALUES(?, 5, 'stock', 10, '2026-11', '9999-12', 'chat', 1)", (stock,))
    c.conn.execute("INSERT INTO promo_uses(code_id, uid, kind, convs, from_month, until_month, via, at) "
                   "VALUES(?, 5, 'monthly', 20, '2026-11', '2027-01', 'chat', 1)", (month,))
    c.conn.execute("INSERT INTO promo_uses(code_id, uid, kind, convs, from_month, until_month, via, at) "
                   "VALUES(?, 6, 'monthly', 20, '2026-11', '2026-11', 'chat', 1)", (gone,))
    c.conn.execute("INSERT INTO promo_spend(code_id, uid, month, usd) VALUES(?, 5, '2026-11', 0.5)", (stock,))
    c.conn.execute("INSERT INTO promo_spend(code_id, uid, month, usd) VALUES(?, 5, '2026-12', 0.11)", (stock,))
    c.conn.execute("INSERT INTO guest_access(uid, extra_usd, extra_month) VALUES(5, 2.5, '2026-12')")
    c.conn.execute("INSERT INTO guest_access(uid, extra_usd, extra_month) VALUES(6, 1.0, '2026-11')")
    out = c.migrate_cycles(now, "2026-12", 0.20)
    assert out == {"month": "2026-12", "people": 2, "codes": 3, "draws": 2, "extras": 1}
    assert c.cycle_anchor(5) == now and c.cycle_anchor(6) == now and c.cycle_anchor(7) == 3  # 7 без согласия
    cycles = {r["code_id"]: (r["from_period"], r["until_period"]) for r in c.promo_uses_of(5) + c.promo_uses_of(6)}
    assert cycles == {stock: (0, control_mod.FOREVER_PERIOD), month: (0, 1), gone: (0, -1)}  # дек. и янв.; истёк
    assert c.promo_drawn(5) == {stock: 4}  # $0.61 / 0.2 = 3.05 → 4, период −1
    assert c.promo_draws_by_code("2026-11") == {stock: (3, 0.5)}  # /promo — по месяцу, в сумме те же 4
    assert c.promo_draws_by_code("2026-12") == {stock: (1, 0.11)}
    assert c.promo_drawn(5, 0) == {} and c.answers_of(5, 0) == 0
    assert c.access_answers(5, 0) == 13 and c.access_answers(6, 0) == 0  # $2.5 / 0.2 = 12.5 → 13; ноябрь — нет
    assert c.get_state(control_mod.CYCLES_MIGRATED) == out
    c.conn.execute("INSERT INTO people(uid, role, box_dir, created_at) VALUES(8, 'guest', 'users/b', 4)")
    assert c.migrate_cycles(now + 1, "2026-12", 0.20) is None and c.cycle_anchor(8) == 4
    assert c.promo_drawn(5) == {stock: 4}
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


def test_owner_flag_not_seeded(tmp_path):
    """LOG-40: флаг `heirs` владельцу не засевается — передачу он включает сам, как гость; выбор старт не трогает."""
    c = make(tmp_path)
    c.admins_seed(111, "")
    assert c.feature(111, "heirs") is False
    assert c.conn.execute("SELECT count(*) FROM features").fetchone()[0] == 0
    assert c.set_feature(111, "heirs", True) is True
    c.close()
    c = make(tmp_path)
    c.admins_seed(111, "")
    assert c.feature(111, "heirs") is True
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
    assert c.owner_uid() is None and c.feature(111, "heirs") is False
    c.admins_seed(111, "")
    assert c.owner_uid() == 111 and c.feature(111, "heirs") is False  # LOG-40: засева нет
    c.close()


def test_feature_flags_object(tmp_path):
    c = make(tmp_path)
    f = control_mod.FeatureFlags(c, 222)
    assert f.get() == {"heirs": False} and f.on("heirs") is False
    assert f.set("heirs", True) is True and f.get() == {"heirs": True} and c.feature(223, "heirs") is False
    c.close()


# --- LOG-38: адреса близких, дела передачи, письма, админы ------------------------------------------------------
def _emails(c, uid, emails, own=None):
    return c.heirs_apply(uid, c.heirs_propose(uid, emails, own))


def test_heirs_propose_apply_discard(tmp_path):
    clock = Clock()
    c = make(tmp_path, clock)
    pid = c.heirs_propose(5, ["a@x.org", "b@x.org"], "me@x.org")
    assert c.heirs_emails(5) == [] and c.heirs_pending(5)["emails"] == ["a@x.org", "b@x.org"]
    assert c.heirs_pending(6, pid) is None  # чужое предложение не видно
    assert not c.heirs_apply(6, pid)
    assert c.heirs_apply(5, pid) and not c.heirs_apply(5, pid)  # повтор кнопки
    assert c.heirs_emails(5) == ["a@x.org", "b@x.org"]
    own = c.heirs_self(5)
    assert own["email"] == "me@x.org" and own["confirmed_at"] == clock()
    pid2 = c.heirs_propose(5, ["c@x.org"], None)
    assert c.heirs_discard(5, pid2) and c.heirs_emails(5) == ["a@x.org", "b@x.org"]
    assert _emails(c, 5, [], None) and c.heirs_emails(5) == [] and c.heirs_self(5)["email"] is None
    c.close()


def test_heirs_limit_five(tmp_path):
    c = make(tmp_path)
    assert control_mod.MAX_HEIRS == 5
    with pytest.raises(ValueError):
        c.heirs_propose(5, [f"a{i}@x.org" for i in range(6)], None)
    assert _emails(c, 5, [f"a{i}@x.org" for i in range(5)])
    assert len(c.heirs_emails(5)) == 5
    c.close()


def test_heirs_ready_and_active(tmp_path):
    c = make(tmp_path)
    for uid in (5, 6, 7):
        _emails(c, uid, [f"n{uid}@x.org"])
    c.heirs_propose(8, ["n8@x.org"], None)  # не подтверждён
    for uid in (5, 6, 8):
        c.set_feature(uid, "heirs", True)
    assert [c.heirs_ready(u) for u in (5, 6, 7, 8)] == [True, True, False, False]
    assert [r["uid"] for r in c.heirs_active()] == [5, 6]
    assert c.heirs_active()[0]["case_id"] is None
    c.close()


def test_heirs_case_marks_and_new_life(tmp_path):
    c = make(tmp_path)
    _emails(c, 5, ["n@x.org"])
    c.set_feature(5, "heirs", True)
    case = c.heirs_case_for(5, 1000.0)
    assert c.heirs_case_for(5, 1000.0)["id"] == case["id"]
    cid = case["id"]
    assert c.heirs_fire_mark(cid, 1000.0) and not c.heirs_fire_mark(cid, 1000.0)
    assert c.heirs_fire_undo(cid, 1000.0) and not c.heirs_fire_undo(cid, 1000.0)
    # warn30 — своя таблица: отметка один раз, ни `state`, ни `warned_at` (админов не касается)
    assert c.heirs_case_warned(cid, "warn30", 1000.0, 40.0) and not c.heirs_case_warned(cid, "warn30", 1000.0, 41.0)
    row = c.heirs_case(5)
    assert (row["state"], row["warned_at"], row["warn14_for"]) == ("quiet", None, None)
    assert c.heirs_active()[0]["warn30_for"] == 1000.0
    assert c.heirs_case_warned(cid, "warn3", 1000.0, 50.0)
    row = c.heirs_case(5)
    assert (row["warn14_for"], row["warn3_for"], row["warn3_at"], row["state"]) == (1000.0, 1000.0, 50.0, "warned")
    with pytest.raises(ValueError):
        c.heirs_case_warned(cid, "fire", 1.0, 1.0)
    assert c.heirs_case_back(cid) and not c.heirs_case_back(cid)
    c.heirs_grant_pending(cid, "n@x.org")  # намерение до запроса к Google: не выдано, писем нет
    g = c.heirs_grants(cid)["n@x.org"]
    assert (g["permission_id"], g["error"]) == (None, "grant_pending") and list(c.heirs_grants_unsent(cid)) == ["n@x.org"]
    c.heirs_grant_set(cid, "n@x.org", "perm1", False)
    c.heirs_grant_error(cid, "n@x.org", "revoke_failed")
    c.heirs_grant_pending(cid, "n@x.org")  # повторная выдача после неудавшегося отзыва сохраняет id
    g = c.heirs_grants(cid)["n@x.org"]
    assert (g["permission_id"], g["error"]) == ("perm1", "grant_pending")
    assert [r["email"] for r in c.heirs_revoke_pending()] == ["n@x.org"]
    c.heirs_grant_set(cid, "n@x.org", "perm1", False)
    assert c.heirs_grants(cid)["n@x.org"]["error"] is None and c.heirs_revoke_pending() == []
    c.heirs_case_blocked(cid, 70.0)
    new = c.heirs_case_for(5, 2000.0)  # новый срок — новое дело, выдачи прежнего стёрты, блокировка перенесена
    assert new["id"] != cid and new["warn14_for"] is None and new["person_blocked_at"] == 70.0
    assert c.heirs_active()[0]["warn30_for"] is None  # отметка warn30 прежнего срока стёрта вместе с делом
    assert c.conn.execute("SELECT count(*) FROM heirs_warn30").fetchone()[0] == 0
    assert c.heirs_grants(cid) == {} and c.heirs_case_uid(new["id"]) == 5
    assert c.heirs_case_state(new["id"], "need_switch") and not c.heirs_case_state(new["id"], "need_switch")
    assert c.heirs_case_state(new["id"], "fired") and c.heirs_case(5)["fired_at"] is not None
    assert not c.heirs_fire_mark(new["id"], 2000.0)  # после передачи отметки нет
    c.close()


def test_mail_queue_rows_idempotent(tmp_path):
    c = make(tmp_path)
    a = c.mail_add("heir", "n@x.org", "s", "b", "key1", "queued", uid=5, case_id=1)
    b = c.mail_add("heir", "n@x.org", "s2", "b2", "key1", "queued", uid=5, case_id=1)
    assert a["id"] == b["id"] and b["subject"] == "s"
    c.mail_set(a["id"], "accepted", tries=1, resend_id="re1")
    assert c.mail_get(a["id"])["status"] == "accepted" and c.mail_due() == []
    c.mail_add("admin", "adm@x.org", "s", "b", "key2", "held")
    assert [r["idem_key"] for r in c.mail_held()] == ["key2"]
    assert set(c.mail_of_case(1)) == {"n@x.org"}
    with pytest.raises(ValueError):
        c.mail_add("heir", "n@x.org", "s", "b", "key3", "sent")  # статус вне CHECK
    c.close()


def test_admins_seed_add_remove_last(tmp_path):
    c = make(tmp_path)
    assert c.admins_seed(111, "") is None
    assert c.admins()[0]["email"] is None and c.admin_tg_ids() == {111}
    assert c.admins_seed(111, " Owner@X.org ") == 1  # дозаполнение пустой почты
    assert c.admins_seed(111, "owner@x.org") is None  # та же почта — без изменений и без записи в журнал
    # LOG-41: OWNER_EMAIL главнее базы — другая почта заменяет прежнюю (восстановление входа), пустая не стирает
    assert c.admins_seed(111, "other@x.org") == 1 and c.admin_by_tg(111)["email"] == "other@x.org"
    assert c.admins_seed(111, "") is None and c.admin_by_tg(111)["email"] == "other@x.org"
    assert c.admins_seed(111, "owner@x.org") == 1
    assert c.admin_by_tg(111)["email"] == "owner@x.org" and len(c.admins()) == 1
    assert c.admin_by_email(" OWNER@x.org ")["id"] == 1 and c.admin_by_email("other@x.org") is None
    assert c.admin_by_email("") is None and c.admin_by_email(None) is None
    c.admins_seed(None, "x@x.org")
    assert len(c.admins()) == 1
    assert c.admin_remove(1) == "last" and c.admin_by_tg(111) is not None
    n = c.admin_add(222, "two@x.org", 1)
    assert n == 2 and c.admin_add(222, None, 1) is None and c.admin_tg_ids() == {111, 222}
    assert c.admin_remove(1) == "removed" and c.admin_remove(1) == "missing" and c.admin_remove(2) == "last"
    assert c.admin_by_tg(111) is None and c.admin_get(1)["removed_at"] is not None
    assert c.admins_seed(111, "new@x.org") is None  # снятого засев не возвращает и почту ему не меняет
    assert c.admin_tg_ids() == {222} and c.admin_get(1)["email"] == "owner@x.org"
    assert c.admin_by_email("owner@x.org") is None  # снятый админ по почте не находится
    c.close()


def test_alive_token_hash_only_and_one_time(tmp_path):
    c = make(tmp_path)
    c.alive_add("tok-" + "x" * 30, 5, 1, 100.0)
    assert "tok-" not in str(c.conn.execute("SELECT * FROM alive_tokens").fetchall())
    assert c.alive_peek("tok-" + "x" * 30)["uid"] == 5 and c.alive_peek("other") is None
    assert c.alive_use("tok-" + "x" * 30, 50.0) is not None
    assert c.alive_use("tok-" + "x" * 30, 51.0) is None  # повтор
    c.alive_add("late-" + "x" * 30, 5, 1, 100.0)
    assert c.alive_use("late-" + "x" * 30, 101.0) is None  # просрочен
    c.close()


def test_journal_untouched_by_forget(tmp_path):
    from logbot.journal import Journal

    c = make(tmp_path)
    j = Journal(c.conn)
    _emails(c, 5, ["n@x.org"], "me@x.org")
    cid = c.heirs_case_for(5, 1.0)["id"]
    assert c.heirs_case_warned(cid, "warn30", 1.0, 1.0)
    j.append("vetka", "heirs_due", f"case:{cid}")
    c.notice_add("due", "текст", uid=5, case_id=cid)
    c.alive_add("tok-" + "x" * 30, 5, cid, 100.0)
    c.mail_add("heir", "n@x.org", "s", "b", "k", "held", uid=5, case_id=cid)
    assert c.forget(5, "who5")
    for table in ("heirs_emails", "heirs_self", "heirs_pending", "heirs_case", "heirs_warn30", "heirs_grants",
                  "mail_out", "admin_notices", "alive_tokens"):
        assert c.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0, table
    assert j.head()[0] == 1 and j.verify()[0]
    c.close()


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
    c.admins_seed(111, "")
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
    c.admins_seed(111, "")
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
                 "admitted": True, "box": True, "drive": False, "limit": "warn", "unlimited": False,
                 "undelivered": None, "ask": False, "extra": False, "usage": None, "erase_due": None}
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
    c.heirs_apply(uid, c.heirs_propose(uid, [f"n{uid}@x.org"], f"me{uid}@x.org"))  # LOG-38: адреса и своя почта
    case = c.heirs_case_for(uid, 1000.0)
    c.heirs_grant_pending(case["id"], f"n{uid}@x.org")
    c.heirs_grant_set(case["id"], f"n{uid}@x.org", "perm", False)
    c.mail_add("heir", f"n{uid}@x.org", "s", "b", f"k{uid}", "held", uid=uid, case_id=case["id"])
    c.notice_add("due", "текст", uid=uid, case_id=case["id"])
    c.alive_add(f"tok{uid}-" + "x" * 30, uid, case["id"], c.clock() + 100)
    c.heirs_propose(uid, [f"p{uid}@x.org"], None)
    c.track_event(who, "unknown", "start", "{}")
    rid = c.feedback_create("вопрос", "all", 2, c.clock() + 7 * 86400)  # этап 12: вопрос и ответ отзыва
    c.feedback_sent(rid, uid, 9000 + uid % 100)
    c.feedback_answer(rid, uid, f"ответ {word}", "2026-12-13")
    c.access_add_answers(uid, 0, "2026-12", 25, 1)  # LOG-45: прибавка и безлимит от админа (LOG-52: в периоде)
    c.access_unlimited(uid, True, 1, 0, "2026-12")
    c.access_notice_set(uid, "extend", False)
    cid = c.promo_create(f"P{uid}X", f"p{uid}x", "", "stock", 10, 0, None, None, False, 1)  # LOG-50: промокод
    c.promo_apply(cid, uid, "stock", 10, "2026-12", "9999-12", "chat")
    c.answers_add_promo(uid, 0, 3, [(cid, 2, 0.5)], "2026-12")  # LOG-51, LOG-52: ответы периода и ведомость кода
    c.cycle_usd_add(uid, 0, 1.5)  # LOG-52: $ периода и флаги лимита
    c.limit_extend(uid, 0, "2026-12")
    c.limit_block(uid, 0)
    c.limit_claim_back(uid, 1)
    c.promo_pending_set(uid, cid)
    c.promo_try_fail(uid, "2026-12-14")


def test_erase_request_due_cancel_and_ready(tmp_path):
    clock = Clock()
    c = make(tmp_path, clock)
    c.admins_seed(111, "")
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
    assert c.erase_request(111) is not None  # LOG-40: админ стирает свои данные, как гость
    assert [a["tg_id"] for a in c.admins()] == [111]  # роль админа остаётся
    assert c.erase_request("222") is None and c.erase_due("x") is None and c.erase_cancel(None) is False
    c.close()


def test_erase_final_leaves_no_rows(tmp_path):
    c = make(tmp_path)
    c.admins_seed(111, "")
    c.set_stop(False)
    _full_guest(c, 222, "who222", "guest_nick", "кедр")
    _full_guest(c, 333, "who333", "other_nick", "мох")
    c.conn.execute("INSERT INTO heirs_contact(uid, contact_id, status, created_at, confirmed_at, updated_at) "
                   "VALUES(333, 222, 'confirmed', 1, 1, 1)")  # этап 7: 222 — прежний близкий у 333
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
    c.admins_seed(111, "")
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


def test_erase_keeps_promo_spend_anonymous(tmp_path):
    """LOG-50: стирание человека переписывает его расход по коду на `GONE_UID` — расход кода не теряется."""
    c = make(tmp_path)
    c.admins_seed(111, "")
    for uid in (222, 333):
        _full_guest(c, uid, f"who{uid}", f"nick_{uid}", f"w{uid}")
    cid = c.promo_by_norm("p222x")["id"]
    assert c.promo_draws_by_code("2026-12")[cid] == (2, 0.5) and c.promo_drawn(222) == {cid: 2}
    c.erase_final(222, "who222")
    assert c.promo_draws_by_code("2026-12")[cid] == (2, 0.5) and c.promo_drawn(222) == {}
    assert c.promo_drawn(control_mod.GONE_UID) == {cid: 2}
    assert c.answers_of(222, 0) == 0 and c.cycle_usd_of(222, 0) == 0.0  # счёт ответов и $ человека стёрт
    assert c.promo_uses_of(222) == [] and c.promo_pending_take(222) is None and c.promo_tries(222, "2026-12-14") == 0
    assert c.promo_get(cid)["uses"] == 1  # счёт применений без uid остаётся
    assert c.promo_uses_of(333) and c.promo_tries(333, "2026-12-14") == 1
    c.close()


def test_erase_final_never_legacy_owner(tmp_path):
    """Строку прежнего владельца (до уборки LOG-40) стирание не трогает; админ-гость стирается, роль админа — нет."""
    c = make(tmp_path)
    c.conn.execute("INSERT INTO people(uid, role, box_dir, status, created_at) VALUES(110, 'owner', '.', 'active', 1)")
    c.conn.execute("INSERT INTO deletions(uid, requested_at, due_at) VALUES(110, 0, 0)")
    assert c.erase_request(110) is None and c.erase_final(110, "who110") is False and c.person(110) is not None
    c.admins_seed(111, "")
    ready_guest(c, 111)
    c.add_guest(111)
    c.erase_request(111)
    assert c.erase_final(111, "who111") is True
    assert c.person(111) is None and c.owner_uid() == 111
    c.close()


def test_knows(tmp_path):
    c = make(tmp_path)
    assert not c.knows(5, "who5") and not c.knows("5", "who5")
    c.track_event("who5", "unknown", "start_stranger", "{}")
    assert c.knows(5, "who5")


def test_admin_people_erase_due(tmp_path):
    clock = Clock()
    c = make(tmp_path, clock)
    c.admins_seed(111, "")
    c.apply(333, lambda taken: "кедр")
    due = c.erase_request(333)
    (row,) = c.admin_people()
    assert row["erase_due"] == due and not row["admitted"]
    c.close()


# --- LOG-26 этап 12: запрос отзыва ----------------------------------------------------------------------------

def _fb(tmp_path, clock=None):
    c = make(tmp_path, clock)
    c.admins_seed(111, "")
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
    """LOG-38 меняет редакцию согласия: адреса близких, Resend, что видят админы (правки /privacy — `_todo`).
    LOG-42: только 18+, подтверждение возраста вместе с согласием — редакция 2026-12-15."""
    assert control_mod.CONSENT_VERSION == "2026-12-15"


def test_guest_access_erased_with_person(tmp_path):
    """LOG-45: прибавка и безлимит от админа — одна строка на человека; `knows` её видит, `forget` стирает; схема
    только растёт (CREATE IF NOT EXISTS)."""
    c = make(tmp_path)
    assert "CREATE TABLE IF NOT EXISTS guest_access" in control_mod.SCHEMA
    assert "CREATE TABLE IF NOT EXISTS cycle_extra" in control_mod.SCHEMA
    assert c.access_add_answers(5, 0, "2026-12", 50, 1) == (0, 50)
    assert c.access_add_answers(5, 0, "2026-12", 10, 2) == (50, 60)
    assert c.access_add_answers(5, 1, "2027-01", 5, 2) == (0, 5)  # прибавка прошлого периода не переносится
    assert c.access_answers(5, 0) == 60 and c.access_remove_answers(5, 1, "2027-01", 1) == 5
    assert c.access_answers(5, 1) == 0
    assert c.access_unlimited(5, True, 1, 1, "2027-01") and not c.access_unlimited(5, True, 1, 1, "2027-01")
    assert c.unlimited_uids() == [5]
    assert c.access_outlier_mark(5, "2027-01-02") and not c.access_outlier_mark(5, "2027-01-02")
    assert c.access_outlier_mark(5, "2027-01-03")
    c.conn.execute("DELETE FROM guest_limit WHERE uid=5")
    assert c.knows(5, "w5")
    assert c.forget(5, "w5") and c.access_row(5) is None and not c.knows(5, "w5") and c.unlimited_uids() == []
    c.close()


def test_access_notice_mark(tmp_path):
    """LOG-45: недоставленное сообщение о доступе помечено со временем, удачная отправка снимает пометку;
    `knows` видит строку, `forget` стирает; схема только растёт."""
    c = make(tmp_path)
    assert "CREATE TABLE IF NOT EXISTS access_notice" in control_mod.SCHEMA
    assert c.access_undelivered(5) is None
    c.access_notice_set(5, "extend", False)
    assert abs(c.access_undelivered(5) - c.clock()) < 60
    assert c.knows(5, "w5")
    c.access_notice_set(5, "unlimited_on", True)
    assert c.access_undelivered(5) is None
    c.access_notice_set(5, "unlimited_off", False)
    assert c.forget(5, "w5") and c.access_undelivered(5) is None and not c.knows(5, "w5")
    c.close()


# --- LOG-51: ответы vetka и разовая миграция ------------------------------------------------------------------

def test_cycle_tables_grow_only(tmp_path):
    """LOG-52: учёт по личному периоду — новые таблицы, схема только растёт (без ALTER)."""
    for t in ("guest_cycle", "cycle_answers", "cycle_usd", "cycle_extra", "cycle_flags", "promo_cycles",
              "cycle_promo_draws"):
        assert f"CREATE TABLE IF NOT EXISTS {t}" in control_mod.SCHEMA
    assert "ALTER TABLE" not in control_mod.SCHEMA
