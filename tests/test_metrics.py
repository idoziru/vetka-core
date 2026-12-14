"""LOG-26 этап 2: метрики LOG-33 — ключ псевдонимов, HMAC вместо id, белый список, hour_bucket, без дат."""

import json
import logging
import stat
from datetime import datetime
from zoneinfo import ZoneInfo

from logbot import metrics
from logbot.config import Config, load_config
from logbot.control import Control
from fakes import Clock, ready_guest, run


def make(tmp_path, clock=None):
    clock = clock or Clock()
    c = Control(tmp_path / "control.db", clock=clock)
    return c, metrics.Metrics(c, b"k" * 32, clock=clock)


def events(c):
    return [(r["who"], r["seq"], r["kind"], json.loads(r["props"]), r["hour_bucket"])
            for r in c.conn.execute("SELECT * FROM events ORDER BY who, seq")]


def test_load_key_env_and_file(tmp_path):
    cfg = Config(data_dir=tmp_path, metrics_key="from-env")
    assert run(metrics.load_key(cfg)) == b"from-env"
    assert not cfg.metrics_key_path.exists()
    cfg = Config(data_dir=tmp_path)
    key = run(metrics.load_key(cfg))
    path = cfg.metrics_key_path
    assert len(key) == 64 and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert run(metrics.load_key(cfg)) == key  # повтор читает тот же
    # содержимое файла, перенесённое в .env, даёт тот же ключ
    assert run(metrics.load_key(Config(data_dir=tmp_path, metrics_key=path.read_text()))) == key
    assert not list(tmp_path.glob("*.tmp"))


def test_config_reads_metrics_key(tmp_path):
    assert load_config({"METRICS_KEY": "abc", "LOG_DATA_DIR": str(tmp_path)}).metrics_key == "abc"
    assert load_config({"LOG_DATA_DIR": str(tmp_path)}).metrics_key_path == tmp_path / "metrics.key"


def test_who_is_hmac_not_uid(tmp_path):
    c, m = make(tmp_path)
    who = m.who(123456789)
    assert len(who) == 16 and "123456789" not in who and who == m.who(123456789)
    assert who != metrics.Metrics(c, b"x" * 32).who(123456789)  # без ключа из id не вывести
    assert who != m.who(123456788)


def test_props_whitelist(tmp_path, caplog):
    c, m = make(tmp_path)
    with caplog.at_level(logging.INFO):
        m.track(5, "start_apply", src="hero", outcome="new", name="Иван", nick="@somenick")
        m.track(5, "start_apply", src="@nick", outcome="Ivan Petrov")
        m.track(5, "onboarding_step", step="country", decision=True)
        m.track(5, "consent_ok", via=3)
    rows = events(c)
    assert [r[3] for r in rows] == [{"src": "hero", "outcome": "new"}, {}, {"step": "country", "decision": True},
                                    {"via": 3}]
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "metrics: dropped" in logs and "Иван" not in logs and "nick" not in logs


def test_unknown_kind_dropped(tmp_path):
    c, m = make(tmp_path)
    m.track(5, "entry_saved")
    m.track(5, "Иван")
    assert events(c) == []


def test_seq_and_day_n(tmp_path):
    clock = Clock()
    c, m = make(tmp_path, clock)
    m.track(5, "start")
    clock.advance(86400 * 3)
    m.track(5, "consent_shown")
    m.track(6, "start")
    rows = [tuple(r) for r in c.conn.execute("SELECT seq, day_n FROM events WHERE who=? ORDER BY seq", (m.who(5),))]
    assert rows == [(1, 0), (2, 3)]


def test_hour_bucket_guest_tz(tmp_path):
    clock = Clock(datetime(2026, 12, 13, 23, 30, tzinfo=ZoneInfo("UTC")).timestamp())
    c, m = make(tmp_path, clock)
    m.track(5, "start")  # профиля нет
    ready_guest(c, 5)
    c.conn.execute("UPDATE guest_profile SET tz='Asia/Tokyo'")  # 08:30 по Токио
    m.track(5, "onboarding_done")
    c.conn.execute("UPDATE guest_profile SET tz='America/New_York'")  # 18:30 по Нью-Йорку
    m.track(5, "start")
    c.conn.execute("UPDATE guest_profile SET tz='Bad/Zone'")
    m.track(5, "start")
    assert [r[4] for r in events(c)] == ["unknown", "morning", "evening", "unknown"]
    assert [metrics.bucket(h) for h in (0, 5, 6, 12, 18, 23)] == ["night", "night", "morning", "day", "evening",
                                                                 "evening"]


def test_no_calendar_date(tmp_path):
    c, m = make(tmp_path)
    m.track(5, "start_apply", src="none", outcome="new")
    cols = [r[1] for r in c.conn.execute("PRAGMA table_info(events)")]
    assert cols == ["who", "seq", "day_n", "hour_bucket", "kind", "props"]
    row = c.conn.execute("SELECT * FROM events").fetchone()
    assert "2025" not in repr(tuple(row)) and "2026" not in repr(tuple(row)) and "5" != row["who"]


def test_track_never_raises(tmp_path, caplog):
    c, m = make(tmp_path)
    c.conn.execute("DROP TABLE events")
    with caplog.at_level(logging.INFO):
        m.track(5, "start")
    assert "metrics: OperationalError" in "\n".join(r.getMessage() for r in caplog.records)
    assert m.forget(5) == m.who(5)


def test_drive_kinds_whitelisted(tmp_path):
    """LOG-26 этап 3: события воронки «Диск» в белом списке; причина — `outcome`, источник ссылки — `via`."""
    c, m = make(tmp_path)
    assert {"drive_connect_start", "drive_connected", "drive_failed"} <= metrics.KINDS
    m.track(5, "drive_connect_start", via="onboarding")
    m.track(5, "drive_failed", outcome="folder")
    m.track(5, "drive_connected")
    m.track(5, "drive_failed", outcome="ya29.secret-token")  # не перечисление — значение отброшено
    assert [(r[2], r[3]) for r in events(c)] == [("drive_connect_start", {"via": "onboarding"}),
                                                  ("drive_failed", {"outcome": "folder"}),
                                                  ("drive_connected", {}), ("drive_failed", {})]
    assert metrics._file_key is metrics.file_key


def test_stage4_kinds_whitelisted(tmp_path):
    """LOG-26 этап 4: /sos и лимит гостя — новые виды; props только `via`/`outcome` из перечислений."""
    c, m = make(tmp_path)
    assert {"sos_open", "limit_warn", "limit_reached", "limit_extended"} <= metrics.KINDS
    m.track(5, "sos_open", via="gate")
    m.track(5, "limit_warn")
    m.track(5, "limit_reached", outcome="pool")
    m.track(5, "limit_extended", via="nick", country="de", usd="20")  # лишние ключи отброшены
    m.track(5, "limit_reached", outcome="20.5 usd")  # не перечисление — значение отброшено
    assert [(r[2], r[3]) for r in events(c)] == [("sos_open", {"via": "gate"}), ("limit_warn", {}),
                                                  ("limit_reached", {"outcome": "pool"}),
                                                  ("limit_extended", {"via": "nick"}), ("limit_reached", {})]


def test_stage6_kinds(tmp_path):
    """LOG-26 этап 6: события мини-приложения и передачи близким — в белом списке, без props."""
    assert {"app_open", "heirs_on", "heirs_off"} <= metrics.KINDS
    c, m = make(tmp_path)
    for kind in ("app_open", "heirs_on", "heirs_off"):
        m.track(222, kind)
    assert [(k, p) for _, _, k, p, _ in events(c)] == [("app_open", {}), ("heirs_on", {}), ("heirs_off", {})]
    c.close()


def test_stage7_kinds(tmp_path):
    """LOG-26 этап 7: события передачи близким — в белом списке; шаг предупреждения — `step`, без id и ссылок."""
    kinds = ("heirs_contact_added", "heirs_contact_confirmed", "heirs_warning", "heirs_fired")
    assert set(kinds) <= metrics.KINDS
    c, m = make(tmp_path)
    m.track(222, "heirs_contact_added")
    m.track(222, "heirs_contact_confirmed")
    m.track(222, "heirs_warning", step="warn14")
    m.track(222, "heirs_fired", link="https://drive.google.com/x", contact=777)  # лишнее отбрасывается
    assert [(k, p) for _, _, k, p, _ in events(c)] == [
        ("heirs_contact_added", {}), ("heirs_contact_confirmed", {}), ("heirs_warning", {"step": "warn14"}),
        ("heirs_fired", {})]
    c.close()


def test_delete_done_anonymous(tmp_path):
    """LOG-26 этап 10: `delete_requested` — на псевдоним человека, `delete_done` — обезличенно (`ANON_WHO`)."""
    c, m = make(tmp_path)
    assert {"delete_requested", "delete_done"} <= metrics.KINDS
    m.track(5, "delete_requested")
    m.track_anon("delete_done")
    m.track_anon("not_a_kind")
    rows = events(c)
    assert rows == [(metrics.ANON_WHO, 1, "delete_done", {}, "unknown"), (m.who(5), 1, "delete_requested", {}, "unknown")] \
        or sorted(rows) == sorted([(metrics.ANON_WHO, 1, "delete_done", {}, "unknown"),
                                   (m.who(5), 1, "delete_requested", {}, "unknown")])
    assert not all(ch in "0123456789abcdef" for ch in metrics.ANON_WHO)  # не совпадёт с HMAC-псевдонимом


def test_feedback_events_anonymous(tmp_path):
    """LOG-26 этап 12: `feedback_sent` и `feedback_answered` — только обезличенно, без псевдонима, части суток и props;
    отчёты их не считают."""
    from logbot import reports

    c, m = make(tmp_path)
    assert {"feedback_sent", "feedback_answered"} <= metrics.KINDS
    m.track_anon("feedback_sent")
    m.track_anon("feedback_answered")
    assert events(c) == [(metrics.ANON_WHO, 1, "feedback_sent", {}, "unknown"),
                         (metrics.ANON_WHO, 2, "feedback_answered", {}, "unknown")]
    assert reports.csv_text(c.events()) is None  # участников нет — выгрузки нет
    c.close()


def test_access_kinds_log43():
    """LOG-45: доступ, расширенный админом, — свои имена событий, без props."""
    assert {"access_extended", "access_unlimited_on", "access_unlimited_off", "access_extra_removed"} <= metrics.KINDS


def test_day_purged_only_anonymous(tmp_path):
    """LOG-46: удаление дня через Диск — `day_purged`, только обезличенно (`ANON_WHO`, без props и части суток)."""
    assert "day_purged" in metrics.KINDS
    c = Control(tmp_path / "control.db")
    metrics.Metrics(c, b"k" * 32).track_anon("day_purged")
    rows = c.conn.execute("SELECT who, hour_bucket, kind, props FROM events").fetchall()
    assert [tuple(r) for r in rows] == [(metrics.ANON_WHO, "unknown", "day_purged", "{}")]
    c.close()


def test_promo_applied_props(tmp_path):
    """LOG-50: кириллица — только в значении `code` (промокод), в остальных props по-прежнему нет."""
    c, m = make(tmp_path)
    m.track(5, "promo_applied", code="кедр", type="stock", via="chat")
    m.track(5, "promo_applied", code="Иван Петров", type="stock", via="Иван")
    m.track(5, "start_apply", src="кедр", outcome="new")
    assert [r[3] for r in events(c)] == [{"code": "кедр", "type": "stock", "via": "chat"}, {"type": "stock"},
                                         {"outcome": "new"}]
