"""LOG-38: журнал действий — только дописывание, белые списки, цепочка хешей."""

import logging
import sqlite3

import pytest

from logbot import journal as journal_mod
from logbot.control import Control
from logbot.journal import GENESIS, Journal
from fakes import Clock, run


@pytest.fixture
def j(tmp_path):
    c = Control(tmp_path / "control.db")
    yield Journal(c.conn, Clock())
    c.close()


def test_append_and_chain(j):
    assert j.head() == (0, GENESIS)
    assert j.append("admin:1", "login") == 1
    assert j.append("vetka", "heirs_fired", "case:12") == 2
    assert j.append("admin:2", "view", "people") == 3
    rows = j.rows()
    assert [r["n"] for r in rows] == [3, 2, 1] and rows[1]["obj"] == "case:12"
    prev = j.conn.execute("SELECT prev FROM admin_journal WHERE n=1").fetchone()[0]
    assert prev == GENESIS
    ok, bad, n, h = j.verify()
    assert ok and bad is None and n == 3 and h == rows[0]["hash"] and len(h) == 64


@pytest.mark.parametrize("actor,action,obj", [
    ("admin:x", "login", ""), ("777", "login", ""), ("owner", "login", ""), ("admin:1 ", "login", ""),
    ("admin:1", "drop_table", ""), ("admin:1", "login", "near@example.org"), ("admin:1", "view", "uid:12a"), ("admin:1", "view", "case:" + "9" * 10),
    ("admin:1", "view", "Section"), ("admin:1", "view", "a" * 41), ("admin:1", "view", "people:x"),
    ("admin:1", "view", 5),
    # LOG-45: «слово:было>стало» — только у действий с доступом, без ника, почты и uid
    ("admin:1", "view", "кедр:20>30"), ("admin:1", "extend", "@nick:20>30"), ("admin:1", "extend", "кедр:20"),
    ("admin:1", "extend", "кедр:20>30>40"), ("admin:1", "unlimited_on", "кедр:yes"),
    ("admin:1", "extend", "a@b.org:1>2"), ("admin:1", "extend", "кедр:20>30 ")])
def test_whitelists_refuse_personal_data(j, actor, action, obj):
    with pytest.raises(ValueError):
        j.append(actor, action, obj)
    assert j.head()[0] == 0


def test_update_and_delete_refused(j):
    j.append("admin:1", "login")
    for sql in ("UPDATE admin_journal SET obj='x' WHERE n=1", "DELETE FROM admin_journal WHERE n=1"):
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            j.conn.execute(sql)
    assert j.verify()[0]


def test_verify_finds_tampering_and_cut(j):
    for i in range(4):
        j.append("admin:1", "view", f"section_{'abcd'[i]}")
    j.conn.execute("DROP TRIGGER admin_journal_no_update")  # в обход триггеров: так может только владелец файла
    j.conn.execute("UPDATE admin_journal SET obj='other' WHERE n=2")
    ok, bad, n, _ = j.verify()
    assert not ok and bad == 2 and n == 4
    j.conn.execute("UPDATE admin_journal SET obj='section_b' WHERE n=2")
    assert j.verify()[0]
    j.conn.execute("DROP TRIGGER admin_journal_no_delete")
    head = j.head()
    j.conn.execute("DELETE FROM admin_journal WHERE n=4")  # отрезанный хвост виден только по голове
    assert j.verify()[0] and j.head() != head


def test_head_logged_daily(j, caplog):
    j.append("admin:1", "login")
    with caplog.at_level(logging.INFO):
        run(j.log_head())
    n, h = j.head()
    assert f"journal: head {n} {h[:12]}" in caplog.text
    spec = j.loop_spec()
    assert spec.name == "journal" and spec.next_interval() == journal_mod.HEAD_EVERY == 86400


def test_reopen_keeps_triggers(tmp_path):
    c = Control(tmp_path / "control.db")
    Journal(c.conn).append("vetka", "mail_failed", "case:1")
    c.close()
    c = Control(tmp_path / "control.db")  # повторное открытие: CREATE IF NOT EXISTS, журнал цел
    j = Journal(c.conn)
    assert j.head()[0] == 1 and j.verify()[0]
    with pytest.raises(sqlite3.DatabaseError):
        c.conn.execute("DELETE FROM admin_journal")
    c.close()


def test_access_objects(j):
    """LOG-45: «Добавить разговоров» и «Безлимит» — слово человека и было → стало."""
    assert j.append("admin:1", "extend", "кедр:20>30.5") == 1
    assert j.append("admin:2", "unlimited_on", "можжевельник12:off>on") == 2
    assert j.append("admin:2", "unlimited_off", "word001:on>off") == 3
    assert j.append("admin:1", "extend") == 4  # прежняя форма без объекта тоже годится
    assert j.append("admin:1", "extra_removed", "кедр:30>20") == 5  # «Убрать добавленные разговоры»
    assert j.verify()[0]


def test_promo_obj(j):
    """LOG-50: действия с промокодами пишут только `promo:<код>`; заметка, uid и код в чужом действии — отказ."""
    assert j.append("admin:1", "promo_create", "promo:abc234xy") == 1
    assert j.append("admin:1", "promo_edit", "promo:кедр") == 2
    for action in ("promo_off", "promo_on", "promo_revoke"):
        j.append("admin:1", action, "promo:abc234xy")
    for bad in ("promo:abc 234", "promo:abc234xy блогер Маша", "promo:ab", "promo:222333444555666", "promo:a-b-c"):
        with pytest.raises(ValueError):
            j.append("admin:1", "promo_create", bad)
    with pytest.raises(ValueError):
        j.append("admin:1", "extend", "promo:кедр")  # шаблон промокода — только у промо-действий
    with pytest.raises(ValueError):
        j.append("admin:1", "promo_create", "кедр:20>30")
    assert j.verify()[0]
