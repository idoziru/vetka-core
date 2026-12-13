from datetime import datetime
from zoneinfo import ZoneInfo

from logbot import switch, texts
from logbot.switch import DAY, Heirs, Switch, next_drill, plan
from fakes import run

TZ = ZoneInfo("Europe/Nicosia")
DRILL_HEAD = texts.DRILL.split("{", 1)[0]  # начало учебной тревоги до первой подстановки


def ts(*a):
    return datetime(*a, tzinfo=TZ).timestamp()


START = ts(2026, 12, 1, 9, 0)  # запуск до 12:00, учебная тревога в этот день в 12:00


def test_window():
    assert switch.in_window(ts(2026, 12, 9, 10, 0), TZ)
    assert switch.in_window(ts(2026, 12, 9, 21, 59), TZ)
    assert not switch.in_window(ts(2026, 12, 9, 22, 0), TZ)
    assert not switch.in_window(ts(2026, 12, 9, 9, 59), TZ)


def p(now, lc, st):
    """plan без учебной тревоги — для проверок срока."""
    return [a for a in plan(now, lc, st, START, TZ) if a != "drill"]


def test_day_119_and_120():
    lc = ts(2026, 12, 1, 15, 0)
    st = {"warn14_for": lc, "warn3_for": lc, "last_drill": lc}
    assert p(lc + 119 * DAY, lc, st) == []
    assert p(lc + 120 * DAY, lc, st) == ["fire"]
    assert p(lc + 120 * DAY, lc, {**st, "fired_for": lc}) == []


def test_night_deadline_moves_to_10():
    lc = ts(2026, 11, 1, 23, 30)  # +120 дней — 1 марта, оба конца зимой: без перехода на летнее время
    st = {"warn14_for": lc, "warn3_for": lc, "last_drill": lc}
    night = lc + 120 * DAY + 60  # 23:31 — вне окна
    assert plan(night, lc, st, START, TZ) == []
    morning = ts(2027, 3, 2, 10, 0)
    assert morning > night and plan(morning, lc, st, START, TZ) == ["fire"]
    assert plan(ts(2027, 3, 2, 9, 59), lc, st, START, TZ) == []


def test_warnings_once_each():
    lc = ts(2026, 12, 1, 12, 0)
    st = {"last_drill": lc}
    assert p(lc + 105 * DAY, lc, st) == []
    assert p(lc + 106 * DAY, lc, st) == ["warn14"]
    st["warn14_for"] = lc
    assert p(lc + 108 * DAY, lc, st) == []
    assert p(lc + 117 * DAY, lc, st) == ["warn3"]
    st["warn3_for"] = lc
    assert p(lc + 118 * DAY, lc, st) == []
    lc2 = lc + 113 * DAY  # владелец вернулся: предупреждения снова возможны
    assert p(lc2 + 106 * DAY, lc2, st) == ["warn14"]


def test_drill_schedule():
    assert next_drill(None, START, TZ) == ts(2026, 12, 1, 12, 0)
    late = ts(2026, 12, 1, 23, 0)
    assert next_drill(None, late, TZ) == ts(2026, 12, 1, 12, 0)  # просрочена — уйдёт в 10:00 следующего дня
    assert next_drill(ts(2027, 1, 31, 12, 0), START, TZ) == ts(2027, 2, 28, 12, 0)
    assert next_drill(ts(2026, 12, 15, 10, 30), START, TZ) == ts(2027, 1, 15, 10, 30)


class FakeClock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


def make(cfg, db, tg, now):
    clock = FakeClock(now)
    heirs = Heirs(cfg.heirs_path, cfg.drive_folder_url, db, tg, cfg.owner_id)
    sw = Switch(cfg, db, tg, heirs, lambda: {"bridge": "ok", "queue": 0, "sync": "5 мин назад"}, clock)
    return sw, clock


def test_first_start_empty_state_no_group(cfg, db, tg):
    now = ts(2026, 12, 9, 15, 0)
    sw, clock = make(cfg, db, tg, now)
    acts = run(sw.tick())
    assert db.get("last_contact") == now  # срок от старта, а не от нуля
    assert "fire" not in acts and tg.to(cfg.heirs_chat_id) == []
    assert sw.days_left() == 120


def test_drill_never_to_group(cfg, db, tg):
    sw, clock = make(cfg, db, tg, ts(2026, 12, 9, 13, 0))
    assert run(sw.tick()) == ["drill"]
    assert tg.to(cfg.heirs_chat_id) == []
    msg = tg.to(cfg.owner_id)[-1]
    assert msg["text"].startswith(DRILL_HEAD) and cfg.drive_folder_url in msg["text"]
    assert msg["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "here"
    clock.t += DAY
    assert run(sw.tick()) == []  # следующая — через месяц


def test_fire_once(cfg, db, tg):
    lc = ts(2026, 10, 1, 12, 0)
    db.set("last_contact", lc)
    db.set("switch_started", lc)
    db.set("switch", {"warn14_for": lc, "warn3_for": lc, "last_drill": ts(2027, 1, 20, 12, 0)})
    sw, clock = make(cfg, db, tg, lc + 120 * DAY + 3600)
    assert run(sw.tick()) == ["fire"]
    group = tg.to(cfg.heirs_chat_id)
    assert len(group) == 1 and cfg.drive_folder_url in group[0]["text"]
    want = texts.DEFAULT_HEIRS_MESSAGE.format(days=120, link=cfg.drive_folder_url)  # текст по умолчанию
    assert group[0]["text"] == want.strip() or group[0]["text"] == want
    # рестарт процесса: новый объект, то же состояние
    sw2, _ = make(cfg, db, tg, clock.t + 3600)
    assert run(sw2.tick()) == []
    assert len(tg.to(cfg.heirs_chat_id)) == 1
    assert tg.to(cfg.owner_id)[-1]["text"] == texts.FIRED_OWNER


def test_fire_retries_if_telegram_refused(cfg, db, tg):
    lc = ts(2026, 10, 1, 12, 0)
    db.set("last_contact", lc)
    db.set("switch_started", lc)
    db.set("switch", {"warn14_for": lc, "warn3_for": lc, "last_drill": ts(2027, 1, 20, 12, 0)})
    sw, clock = make(cfg, db, tg, lc + 120 * DAY + 3600)
    orig = tg.send_message

    async def broken(chat_id, text, **kw):
        if chat_id == cfg.heirs_chat_id:
            raise RuntimeError("network")
        return await orig(chat_id, text, **kw)

    tg.send_message = broken
    run(sw.tick())
    tg.send_message = orig
    clock.t += 1800
    assert run(sw.tick()) == ["fire"] and len(tg.to(cfg.heirs_chat_id)) == 1


def test_no_group_configured(cfg, db, tg):
    cfg.heirs_chat_id = None
    lc = ts(2026, 10, 1, 12, 0)
    db.set("last_contact", lc)
    db.set("switch", {"warn14_for": lc, "warn3_for": lc, "last_drill": ts(2027, 1, 20, 12, 0)})
    sw, _ = make(cfg, db, tg, lc + 121 * DAY)
    run(sw.tick())
    assert [m["chat_id"] for m in tg.sent] == [cfg.owner_id]
    assert tg.sent[0]["text"] == texts.FIRED_NO_GROUP


def test_touch_only_moves_forward(db):
    switch.touch(db, 100)
    switch.touch(db, 50)
    assert db.get("last_contact") == 100


def test_heirs_change_needs_yes(cfg, db, tg):
    heirs = Heirs(cfg.heirs_path, cfg.drive_folder_url, db, tg, cfg.owner_id)
    assert "{link}" not in heirs.text() and cfg.drive_folder_url in heirs.text()
    run(heirs.propose("Новый текст {link}"))
    msg = tg.sent[-1]
    assert msg["chat_id"] == cfg.owner_id and "Новый текст" in msg["text"]
    yes_data = msg["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    assert not cfg.heirs_path.exists()
    assert run(heirs.on_callback("no:" + yes_data.split(":")[2])) == texts.HEIRS_REJECTED
    assert not cfg.heirs_path.exists()
    run(heirs.propose("Второй {link}"))
    pid = tg.sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"].split(":")[2]
    assert run(heirs.on_callback("yes:wrongid")) == texts.HEIRS_NONE
    assert run(heirs.on_callback("yes:" + pid)) == texts.HEIRS_APPLIED
    assert heirs.text() == f"Второй {cfg.drive_folder_url}\n"
    assert run(heirs.on_callback("yes:" + pid)) == texts.HEIRS_NONE


def test_heirs_text_answer(cfg, db, tg):
    heirs = Heirs(cfg.heirs_path, cfg.drive_folder_url, db, tg, cfg.owner_id)
    assert run(heirs.handle_text("да")) is False  # нет предложения — это обычная запись
    run(heirs.propose("Т"))
    assert run(heirs.handle_text("Просто запись")) is False
    assert run(heirs.handle_text("Да!")) is True
    assert cfg.heirs_path.read_text() == "Т\n"


def _flaky_owner(tg, cfg, fail_times):
    orig = tg.send_message
    left = {"n": fail_times}

    async def flaky(chat_id, text, **kw):
        if chat_id == cfg.owner_id and left["n"] > 0:
            left["n"] -= 1
            raise RuntimeError("502")
        return await orig(chat_id, text, **kw)

    tg.send_message = flaky


def test_warn3_retried_after_telegram_failure(cfg, db, tg):
    lc = ts(2026, 10, 1, 12, 0)
    db.set("last_contact", lc)
    db.set("switch_started", lc)
    db.set("switch", {"warn14_for": lc, "last_drill": ts(2027, 1, 25, 12, 0)})
    sw, clock = make(cfg, db, tg, lc + 117 * DAY + 3600)
    _flaky_owner(tg, cfg, 1)
    assert run(sw.tick()) == ["warn3"]
    assert tg.to(cfg.owner_id) == [] and "warn3_for" not in db.get("switch")
    clock.t += 1800
    assert run(sw.tick()) == ["warn3"]
    assert len(tg.to(cfg.owner_id)) == 1 and db.get("switch")["warn3_for"] == lc
    clock.t += 1800
    assert run(sw.tick()) == []
    assert tg.to(cfg.heirs_chat_id) == []


def test_drill_retried_after_telegram_failure(cfg, db, tg):
    sw, clock = make(cfg, db, tg, ts(2026, 12, 9, 13, 0))
    _flaky_owner(tg, cfg, 1)
    assert run(sw.tick()) == ["drill"]
    assert db.get("switch", {}).get("last_drill") is None
    clock.t += 1800
    assert run(sw.tick()) == ["drill"]
    assert tg.to(cfg.owner_id)[-1]["text"].startswith(DRILL_HEAD)
    assert tg.to(cfg.heirs_chat_id) == []
    clock.t += 1800
    assert run(sw.tick()) == []


def test_heirs_proposal_caption_in_last_chunk(cfg, db, tg):
    """LOG-18: «Ответь кнопкой ниже» — в последнем куске вместе с кнопками, каждый кусок ≤ 4096."""
    heirs = Heirs(cfg.heirs_path, cfg.drive_folder_url, db, tg, cfg.owner_id)
    run(heirs.propose("Короткий {link}"))
    assert tg.sent[-1]["text"] == texts.HEIRS_PROPOSAL.format(text="Короткий {link}") + "\n\n" + texts.CAPTION_BUTTONS
    tg.sent.clear()
    run(heirs.propose(("Абзац текста наследникам. " * 40 + "\n\n") * 8 + "{link}"))
    parts = tg.sent
    assert len(parts) >= 2 and all(len(p["text"]) <= 4096 for p in parts)
    assert parts[-1]["text"].endswith("\n\n" + texts.CAPTION_BUTTONS) and parts[-1]["reply_markup"] is not None
    assert all(texts.CAPTION_BUTTONS not in p["text"] and p["reply_markup"] is None for p in parts[:-1])


# --- LOG-26 этап 6: флаг «Оставить дневник близким» управляет рубильником -------------------------------------------

def _overdue(cfg, db, tg, enabled):
    lc = ts(2026, 10, 1, 12, 0)
    db.set("last_contact", lc)
    db.set("switch_started", lc)
    clock = FakeClock(lc + 120 * DAY + 3600)
    heirs = Heirs(cfg.heirs_path, cfg.drive_folder_url, db, tg, cfg.owner_id)
    sw = Switch(cfg, db, tg, heirs, lambda: {"bridge": "ok", "queue": 0, "sync": "5 мин назад"}, clock,
                enabled=enabled)
    return sw, clock, lc


def test_tick_off_no_warn_drill_fire(cfg, db, tg):
    """Флаг выключен: срок прошёл и учебная тревога должна быть — но ничего не уходит ни владельцу, ни в группу."""
    sw, clock, lc = _overdue(cfg, db, tg, lambda: False)
    assert run(sw.tick()) == []
    assert tg.sent == [] and db.get("switch") is None
    clock.t = lc + 108 * DAY + 3600  # окно предупреждения за 14 дней — тоже тишина
    assert run(sw.tick()) == [] and tg.sent == []


def test_tick_on_unchanged(cfg, db, tg):
    sw, _, _ = _overdue(cfg, db, tg, lambda: True)
    assert "fire" in run(sw.tick()) and len(tg.to(cfg.heirs_chat_id)) == 1


def test_touch_and_here_work_when_off(cfg, db, tg):
    """При выключенном флаге признак связи и отсчёт работают: включили снова — срок от последней связи."""
    state = {"on": False}
    sw, clock, lc = _overdue(cfg, db, tg, lambda: state["on"])
    switch.touch(db, clock.t)
    assert sw.last_contact() == clock.t and sw.days_left() == 120
    state["on"] = True
    assert "fire" not in run(sw.tick()) and tg.to(cfg.heirs_chat_id) == []


# --- LOG-26 этап 7: старый рубильник владельца до и после `migrate keeper on` -------------------------------------
def _old_silence(two_boxes):
    sw = two_boxes.owner.switch
    now = ts(2027, 3, 1, 12, 0)
    sw.clock = FakeClock(now)
    two_boxes.owner.db.set("switch_started", now - 200 * DAY)
    two_boxes.owner.db.set("last_contact", now - 130 * DAY)
    two_boxes.owner.db.set("switch", {"last_drill": now})
    return sw


def test_switch_works_until_keeper_on(two_boxes):
    sw = _old_silence(two_boxes)
    assert sw.enabled() is True
    assert run(sw.tick()) == ["fire"]
    assert two_boxes.tg.to(two_boxes.cfg.heirs_chat_id)  # прежнее поведение: сообщение в группу


def test_switch_silent_after_keeper_on(two_boxes):
    sw = _old_silence(two_boxes)
    two_boxes.control.set_setting("keeper_on_drive", True)
    assert sw.enabled() is False and run(sw.tick()) == []
    assert two_boxes.tg.to(two_boxes.cfg.heirs_chat_id) == [] and two_boxes.tg.sent == []
