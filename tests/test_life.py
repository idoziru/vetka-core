"""Признак связи и срок передачи (`life.py`, LOG-40: остаток прежнего `switch.py` без старого рубильника)."""

from datetime import datetime
from zoneinfo import ZoneInfo

from logbot import life, texts

TZ = ZoneInfo("Europe/Nicosia")


def ts(*a):
    return datetime(*a, tzinfo=TZ).timestamp()


def test_window():
    assert life.in_window(ts(2026, 12, 9, 10, 0), TZ)
    assert life.in_window(ts(2026, 12, 9, 21, 59), TZ)
    assert not life.in_window(ts(2026, 12, 9, 22, 0), TZ)
    assert not life.in_window(ts(2026, 12, 9, 9, 59), TZ)


def test_touch_only_moves_forward(db):
    life.touch(db, 100)
    life.touch(db, 50)
    assert db.get("last_contact") == 100


def test_days_left_from_last_contact():
    lc = ts(2026, 12, 1, 15, 0)
    assert life.days_left(lc, lc) == life.DEADLINE_DAYS == 120
    assert life.days_left(lc + 119 * life.DAY, lc) == 1
    assert life.days_left(lc + 120 * life.DAY, lc) == 0


def test_here_markup():
    assert life.here_markup() == {"inline_keyboard": [[{"text": texts.HERE_BUTTON, "callback_data": "here"}]]}


def test_old_switch_gone():
    """LOG-40: старого рубильника (группа наследников, учебная тревога, текст наследникам) в коде нет."""
    import importlib.util

    assert importlib.util.find_spec("logbot.switch") is None
    for name in ("Switch", "Heirs", "plan", "next_drill", "fire"):
        assert not hasattr(life, name)
