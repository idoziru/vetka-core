"""LOG-26 этап 11: шлюз допуска пишет только через `Addressed` — человеку, чей апдейт, OAuth-колбэк или заявка
сейчас обрабатывается, и владельцу. Третьему — `ForeignChat`, и в клиент ничего не уходит."""

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from fakes import Clock, FakeTelegram, ready_guest, run
from logbot import access
from logbot.access import Desk, Gate
from logbot.control import Control
from logbot.limits import Limits
from logbot.metrics import Metrics
from logbot.telegram import Addressed, ForeignChat, Telegram

OWNER, A, B = 111, 500, 600
TZ = ZoneInfo("Europe/Nicosia")


class Env:
    def __init__(self, tmp_path):
        self.clock = Clock(datetime(2026, 12, 13, 14, 5, tzinfo=TZ).timestamp())
        self.tg = FakeTelegram()
        self.control = Control(tmp_path / "control.db", clock=self.clock)
        self.control.admins_seed(OWNER, "")  # LOG-40: OWNER_TELEGRAM_ID — только роль админа
        self.metrics = Metrics(self.control, b"k" * 32, clock=self.clock)
        self.gate = Gate(Addressed(self.tg, self.control.owner_uid), self.control, TZ, self.metrics, clock=self.clock)
        self.desk = Desk(self.gate, Limits(self.control, clock=self.clock))
        self.n = 0

    def msg(self, uid, text, username=None) -> dict:
        self.n += 1
        frm = {"id": uid, "is_bot": False, "first_name": "X"}
        if username:
            frm["username"] = username
        return {"update_id": self.n, "message": {"message_id": self.n, "date": int(self.clock.t), "from": frm,
                                                  "chat": {"id": uid, "type": "private"}, "text": text}}

    def chats(self) -> list[int]:
        return [m["chat_id"] for m in self.tg.sent]

    def owner_word(self) -> str:
        data = self.tg.sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        assert self.tg.sent[-1]["chat_id"] == OWNER and data.startswith("apl:a:")
        return data[len("apl:a:"):]


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.control.close()


def test_gate_rejects_raw_client(tmp_path):
    c = Control(tmp_path / "control.db")
    with pytest.raises(TypeError):
        Gate(FakeTelegram(), c, TZ)
    with pytest.raises(TypeError):
        Gate(Telegram(None, "TEST-TOKEN"), c, TZ)
    c.close()


def test_update_from_a_cannot_reach_b(env, monkeypatch):
    """Ответ отправителю проходит, попытка написать другому — `ForeignChat` и ни одного вызова клиента."""
    seen = []

    async def handler(m):
        await env.gate._send(A, "to-a")
        try:
            await env.gate._send(B, "to-b")
        except ForeignChat:
            seen.append("blocked")

    monkeypatch.setattr(env.gate, "_message", handler)
    run(env.gate.handle(env.msg(A, "/start")))
    assert seen == ["blocked"] and env.chats() == [A]


def test_real_start_answers_only_sender(env):
    run(env.gate.handle(env.msg(A, "/start")))
    assert env.chats() == [A]


def test_parallel_updates_do_not_share_addressee(env, monkeypatch):
    blocked = []

    async def handler(m):
        me = m["from"]["id"]
        other = B if me == A else A
        await asyncio.sleep(0.01)
        await env.gate._send(me, "mine")
        await asyncio.sleep(0.01)
        try:
            await env.gate._send(other, "theirs")
        except ForeignChat:
            blocked.append(me)

    monkeypatch.setattr(env.gate, "_message", handler)

    async def both():
        await asyncio.gather(env.gate.handle(env.msg(A, "x")), env.gate.handle(env.msg(B, "y")))

    run(both())
    assert sorted(blocked) == [A, B] and sorted(env.chats()) == [A, B]


def test_application_notifies_owner_only(env):
    """Заявка: заявителю — ответ, владельцу — уведомление (`flush_notifications` без адресата)."""
    run(env.gate.handle(env.msg(A, "/start apply")))
    assert set(env.chats()) == {A, OWNER}


def test_flush_notifications_only_owner(env, monkeypatch):
    run(env.gate.handle(env.msg(A, "/start apply")))
    env.control.conn.execute("UPDATE applications SET notified_at=NULL")
    env.control.conn.commit()
    env.tg.sent.clear()
    run(env.gate.flush_notifications())  # вне апдейта: адресата нет, разрешён только владелец
    assert env.chats() == [OWNER]
    # шлюз ошибся адресатом уведомления (подменён uid владельца) — отправка блокируется, заявка ждёт следующей попытки
    monkeypatch.setattr(env.control, "owner_uid", lambda: B)
    env.control.conn.execute("UPDATE applications SET notified_at=NULL")
    env.control.conn.commit()
    run(env.gate.flush_notifications())
    assert env.chats() == [OWNER] and len(env.control.unnotified()) == 1


def test_approve_and_decline_write_applicant(env):
    run(env.gate.handle(env.msg(A, "/start apply")))
    word_a = env.owner_word()
    run(env.gate.handle(env.msg(B, "/start apply")))
    word_b = env.owner_word()
    env.tg.sent.clear()
    run(env.desk.approve(word_a))  # команда владельца вне апдейта шлюза
    assert set(env.chats()) == {A}
    env.tg.sent.clear()
    run(env.desk.decline(word_b))
    assert env.chats() == [B]


def test_extend_writes_guest(env):
    ready_guest(env.control, A)
    env.control.allow_add("guestnick")
    env.control.allow_bind("guestnick", A)
    run(env.desk.extend("@guestnick"))
    assert env.chats() == [A]


def test_drive_callbacks_write_own_uid(env):
    """Отложенный OAuth-колбэк и потеря доступа вне апдейта пишут ровно своему uid."""
    from logbot import gdrive
    from logbot.config import Config

    cfg = Config(public_host="log.test:9443", google_client_id="cid", google_client_secret="sec")
    tokens = gdrive.Tokens(cfg, None, env.control, b"m" * 32, env.metrics, env.clock)
    connect = gdrive.Connect(cfg, None, env.control, tokens, env.metrics, env.clock, master=b"m" * 32)
    env.gate = Gate(Addressed(env.tg, env.control.owner_uid), env.control, TZ, env.metrics, clock=env.clock,
                    drive=connect)
    ready_guest(env.control, A)
    run(env.gate.drive_result(A, "denied"))
    run(env.gate.drive_lost(A))
    assert env.chats() == [A, A]
    n = len(env.chats())
    run(env.gate.drive_result(OWNER, "failed"))  # LOG-40: админ без пути гостя — Диск ему не предлагается
    assert len(env.chats()) == n
    ready_guest(env.control, OWNER)  # прошёл путь гостя — тот же текст гостя, только ему
    run(env.gate.drive_result(OWNER, "failed"))
    assert env.chats()[-1] == OWNER and env.tg.sent[-1]["text"] == access.T_DRIVE_FAILED


def test_send_failure_is_soft(env):
    """`ForeignChat` — подкласс `TelegramError`: `_try_send` вне блока к гостю вернёт False, а не уронит шлюз."""
    assert run(env.gate._try_send(A, "x")) is False and env.tg.sent == []
    assert access.Gate is Gate
