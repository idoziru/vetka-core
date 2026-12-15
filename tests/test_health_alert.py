"""LOG-60: красное «Здоровье» → сообщение и письмо админу №1, потом одно о восстановлении. Тексты — заглушки;
формулировки проверяет закрытый `tests/test_admin_texts.py`."""

import asyncio
import json

import pytest

from logbot import admin, alerts, health_alert, mail
from logbot.health import BAD, IDLE, NONE, OK, WARN
from logbot.health_alert import CONFIRM, CONFIRM_AGAIN, EVERY, FIRST_DELAY, HealthAlert
from logbot.openai_api import ModelQuota
from logbot.telegram import Scoped
from fakes import run
from test_admin import GUEST, NOW, OWNER, OWNER_EMAIL, env  # noqa: F401 — фикстура
from test_health import Live, green

URL = "https://admin.test/health-view"


def item(key="drive", level=BAD, why="many", title=None) -> dict:
    return {"id": key, "why": why, "title": title or f"<{key}>", "level": level, "line": f"line-{key}",
            "todo": f"todo-{key}", "details": "секретные подробности", "loop": False}


class FakeMailer:
    def __init__(self):
        self.configured, self.sent, self.result = True, [], ("accepted", "id", None)

    async def send(self, to, subject, text, idem):
        self.sent.append({"to": to, "subject": subject, "text": text, "idem": idem})
        return self.result


class Rig:
    """Сигнал на подставных показателях: `check(...)` — одна проверка через `EVERY`."""

    def __init__(self, env):
        self.env, self.items, self.mailer = env, [], FakeMailer()
        self.queue = mail.Queue(env.control, self.mailer, clock=env.clock)
        self.restart()

    def restart(self):
        tg = Scoped(self.env.tg, lambda: {self.env.control.owner_uid()})
        self.alert = HealthAlert(self.env.control, lambda: self.items, tg, self.queue, URL, clock=self.env.clock)

    def check(self, *items, times=1):
        self.items = list(items)
        for _ in range(times):
            self.env.clock.t += EVERY
            run(self.alert.step())
        return self.count()

    def count(self) -> tuple[int, int]:
        """(сообщений в Telegram, писем)."""
        return len(self.env.tg.sent), len(self.mailer.sent)


@pytest.fixture
def rig(env):
    return Rig(env)


def test_one_message_per_break_and_one_per_fix(rig):
    assert rig.check(item()) == (0, 0)  # одна красная проверка — ещё не поломка
    assert rig.check(item()) == (1, 1)
    assert rig.check(item(), times=500) == (1, 1)  # дальше молчим, и через сутки тоже
    assert rig.check(item(level=OK, why="ok")) == (1, 1)
    assert rig.check(item(level=OK, why="ok")) == (2, 2)
    assert rig.check(item(level=OK, why="ok"), times=500) == (2, 2)
    bad, ok = rig.env.tg.sent
    assert bad["chat_id"] == ok["chat_id"] == OWNER and {m["to"] for m in rig.mailer.sent} == {OWNER_EMAIL}
    for part in ("<drive>", "line-drive", "todo-drive", URL):
        assert part in bad["text"]
    assert "<drive>" in ok["text"] and admin.duration(502 * EVERY) in ok["text"]
    assert [m["text"] for m in rig.mailer.sent] == [bad["text"], ok["text"]]
    assert len({m["idem"] for m in rig.mailer.sent}) == 2


def test_breaks_must_be_in_a_row(rig):
    for level in (OK, WARN, NONE, IDLE):
        rig.check(item())
        assert rig.check(item(level=level)) == (0, 0), level


@pytest.mark.parametrize("level", [WARN, NONE, IDLE])
def test_yellow_and_no_data_are_silent(rig, level):
    assert rig.check(item(level=level), times=10) == (0, 0)


def test_no_data_is_not_a_fix(rig):
    """После перезапуска показатель «ещё не проверяли»: это не починка. И жёлтая задача — тоже: счёт сбоев начался заново."""
    loop = "loop:system:mail"
    rig.check(item(loop), times=2)
    for level in (NONE, IDLE, WARN):
        assert rig.check(item(loop, level), times=5) == (1, 1), level
    assert rig.check(times=5) == (1, 1)  # показателя пока нет вовсе
    assert rig.check(item(loop, OK), times=2) == (2, 2)


@pytest.mark.parametrize("key", sorted(health_alert.YELLOW_IS_FIXED))
def test_mail_and_drive_are_fixed_when_yellow(rig, key):
    rig.check(item(key), times=2)
    assert rig.check(item(key, WARN), times=2) == (2, 2)


def test_second_break_is_reported_and_fix_names_the_rest(rig):
    rig.check(item("drive"), times=2)
    assert rig.check(item("drive"), item("voice"), times=2) == (2, 2)
    assert "<voice>" in rig.env.tg.sent[-1]["text"] and "<drive>" not in rig.env.tg.sent[-1]["text"]
    assert rig.check(item("drive", OK), item("voice"), times=2) == (3, 3)
    text = rig.env.tg.sent[-1]["text"]
    assert health_alert.TEXT["rest"].format(names="<voice>") in text
    rig.check(item("drive", OK), item("voice", OK), times=2)
    assert health_alert.TEXT["rest_none"] in rig.env.tg.sent[-1]["text"]


def test_many_breaks_are_one_message_within_telegram_limit(rig):
    many = [{**item(f"loop:system:n{i}"), "line": "л" * 250, "todo": "т" * 200} for i in range(20)]
    assert rig.check(*many, times=2) == (1, 1)
    text = rig.env.tg.sent[0]["text"]
    assert len(text) < 4096 and admin._T["HEALTH_MORE_BAD"].format(n=18) in text


def test_flapping_is_not_spam(rig):
    """Мигает после первой починки: починкой считаем только час подряд без поломки."""
    rig.check(item(), times=2)
    assert rig.check(item(level=OK), times=2) == (2, 2)
    for _ in range(10):
        rig.check(item(), times=2)
        assert rig.check(item(level=OK), times=CONFIRM_AGAIN - 1) == (3, 3)
    assert rig.check(item(level=OK)) == (4, 4)
    rig.check(item(level=OK), times=int(health_alert.AGAIN / EVERY) + 1)  # спокойные сутки — всё как в первый раз
    rig.check(item(), times=2)
    assert rig.check(item(level=OK), times=CONFIRM) == (6, 6)


# --- перезапуск и запуск после выкладки --------------------------------------------------------------------------------

def test_state_survives_restart(rig):
    rig.check(item(), times=2)
    rig.restart()
    assert rig.check(item(), times=3) == (1, 1)
    rig.restart()
    assert rig.check(item(level=OK), times=2) == (2, 2)
    rig.restart()
    assert rig.check(item(level=OK), times=3) == (2, 2)


def test_unconfirmed_break_is_forgotten_on_restart(rig):
    rig.check(item())
    rig.restart()
    assert rig.check(item()) == (0, 0)


def test_start_is_quiet(rig, monkeypatch):
    """Выкладка: первая проверка — через `FIRST_DELAY`, дальше раз в `EVERY`; сбой проверки задачу не роняет."""
    waits, steps = [], []

    async def wait_for(aw, timeout):
        aw.close()
        waits.append(timeout)
        if len(waits) > 3:
            return
        raise TimeoutError

    async def step():
        steps.append(len(waits))
        raise RuntimeError("x")

    monkeypatch.setattr(health_alert.asyncio, "wait_for", wait_for)
    monkeypatch.setattr(rig.alert, "step", step)
    run(rig.alert.run(asyncio.Event()))
    assert waits == [FIRST_DELAY, EVERY, EVERY, EVERY] and steps == [1, 2, 3]
    assert FIRST_DELAY >= 600  # простой выкладки 3–4 минуты, первая резервная копия — через 5


# --- каналы ------------------------------------------------------------------------------------------------------------

def test_telegram_down_mail_works_and_telegram_catches_up(rig):
    rig.env.tg.down = True
    assert rig.check(item("telegram"), times=4) == (0, 1)
    rig.env.tg.down = False
    assert rig.check(item("telegram")) == (1, 1)
    assert rig.check(item("telegram", OK), times=2) == (2, 2)


def test_fix_goes_only_where_break_was_told(rig):
    rig.env.tg.down = True
    rig.check(item("telegram"), times=2)
    rig.env.tg.down = False
    assert rig.check(item("telegram", OK), times=5) == (0, 2)


def test_mail_down_telegram_works(rig):
    rig.mailer.result = ("failed", None, "http_403")
    assert rig.check(item("mail"), times=10) == (1, 1)  # одна попытка письма: новых строк в очереди не копим
    rig.mailer.configured = False
    rig.restart()
    assert rig.check(item("mail"), item("drive"), times=2) == (2, 1)
    assert not rig.env.control.mail_held()


def test_undelivered_fix_is_retried(rig):
    rig.check(item(), times=2)
    rig.env.tg.down = True
    assert rig.check(item(level=OK), times=3) == (1, 2)
    rig.env.tg.down = False
    assert rig.check(item(level=OK)) == (2, 2)


def test_only_first_admin(rig):
    rig.env.control.conn.execute("INSERT INTO admins(tg_id, email, added_at) VALUES(?, ?, ?)", (GUEST, "b@x.org", NOW))
    rig.check(item(), times=2)
    assert {m["chat_id"] for m in rig.env.tg.sent} == {OWNER} and {m["to"] for m in rig.mailer.sent} == {OWNER_EMAIL}


# --- не повторяем `alerts.py` --------------------------------------------------------------------------------------------

class State:
    def __init__(self, control):
        self.get, self.set = control.get_state, control.set_state


def test_alerts_already_told_telegram(rig):
    """О деньгах ИИ уже написал `alerts.py`: в Telegram не повторяем, письмо уходит; о починке — в оба канала."""
    a = alerts.Alerts(State(rig.env.control), rig.env.tg, OWNER, clock=rig.env.clock)
    assert run(a.notify(ModelQuota(), "echo"))
    assert rig.check(item("ai", why="quota"), times=5) == (1, 1)
    assert rig.check(item("ai", OK, "ok"), times=2) == (2, 2)


def test_alerts_do_not_repeat_us(rig):
    a = alerts.Alerts(State(rig.env.control), rig.env.tg, OWNER, clock=rig.env.clock)
    assert rig.check(item("ai", why="quota"), times=2) == (1, 1)
    assert not run(a.notify(ModelQuota(), "echo"))


def test_old_alert_does_not_hide_new_break(rig):
    rig.env.control.set_state(alerts.STATE_KEY, {"quota": rig.env.clock() - 3600})
    assert rig.check(item("ai", why="quota"), times=2) == (1, 1)
    assert rig.check(item("ai", why="quota"), item("voice", why="quota"), times=2) == (2, 2)


# --- те же показатели, что на странице; приватность --------------------------------------------------------------------

def test_same_items_as_page_and_no_people(rig, env, monkeypatch, caplog):
    caplog.set_level("INFO")
    snap = green(env, monkeypatch)
    rig.alert.items = env.admin.health_items
    assert rig.check(times=3) == (0, 0)
    env.registry.poller = Live(ok=900)
    snap[0].update(fails=3, errors=3, last_error="SecretError")
    page = {i["id"]: i for i in env.admin.health_items()}
    assert rig.check(times=2) == (1, 1)
    text = env.tg.sent[0]["text"]
    for key in ("telegram", "loop:guest:echo"):
        assert page[key]["title"] in text and page[key]["todo"] in text
        assert page[key]["title"] in env.get("/health-view")[1]
    stored = json.dumps(env.control.get_state(health_alert.STATE_KEY))
    for out in (text, stored, caplog.text, rig.mailer.sent[0]["subject"]):
        assert str(GUEST) not in out and str(OWNER) not in out and OWNER_EMAIL not in out and "SecretError" not in out
    assert page["telegram"]["title"] not in stored + caplog.text
