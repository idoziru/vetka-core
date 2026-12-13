"""LOG-38: ссылка «Я на связи» из письма-предупреждения (`heirs.Alive`, маршруты `/alive` основного приложения).

GET только показывает страницу (почтовые сканеры открывают ссылки сами), POST продлевает срок как «Я здесь» и сразу
шлёт сигнал хранителю. Повтор, чужой, испорченный, просроченный токен и токен после передачи ничего не меняют."""

import logging
import re

import pytest
from aiohttp.test_utils import TestClient, TestServer

from logbot import heirs
from logbot.web import make_app
from fakes import run
from test_heirs import DAY, GUEST, LIFE, NOW, OWNER, SELF, Env


class AliveEnv(Env):
    def __init__(self, b):
        super().__init__(b)
        self.signals = 0

        async def signal():
            self.signals += 1
            return await self.sig.step()

        self.alive = heirs.Alive(self.control, b.registry.route, clock=self.clock, signal=signal)

    def warn(self, uid=GUEST, step="warn14") -> str:
        """Предупреждение с письмом человеку → токен из ссылки письма."""
        assert run(self.ex.run(uid, step, LIFE)) == "done"
        body = self.letters("person_warn")[-1]["body"]
        return re.search(r"/alive\?t=([\w-]+)", body).group(1)

    def call(self, method, token, **kw):
        async def go():
            client = TestClient(TestServer(make_app(lambda: {"ok": True}, alive=self.alive)))
            await client.start_server()
            try:
                if method == "GET":
                    r = await client.get("/alive", params={"t": token})
                else:
                    r = await client.post("/alive", data={"t": token})
                return r.status, await r.text(), r.headers
            finally:
                await client.close()

        return run(go())


@pytest.fixture
def env(cfg, tg, monkeypatch):
    from fakes import Boxes

    b = Boxes(cfg, tg, monkeypatch)
    e = AliveEnv(b)
    b.guest.db.set("last_contact", NOW - 128 * DAY)
    b.owner.db.set("last_contact", NOW - 128 * DAY)
    e.confirm(GUEST, own=SELF)
    yield e
    b.close()


def _text(key):
    return heirs._M[key]


def test_get_only_shows_page(env):
    token = env.warn()
    lc = env.b.guest.db.get("last_contact")
    status, html, headers = env.call("GET", token)
    assert status == 200 and _text("ALIVE_ASK") in html and 'action="/alive"' in html and token in html
    assert headers["Cache-Control"] == "no-store" and headers["Referrer-Policy"] == "no-referrer"
    assert headers["X-Robots-Tag"] == "noindex"
    env.call("GET", token)
    assert env.b.guest.db.get("last_contact") == lc and env.signals == 0
    assert env.control.alive_peek(token)["used_at"] is None


def test_post_extends_and_signals(env, caplog):
    token = env.warn()
    env.clock.advance(3600)
    with caplog.at_level(logging.INFO):
        status, html, _ = env.call("POST", token)
    assert status == 200 and _text("ALIVE_OK") in html
    assert env.b.guest.db.get("last_contact") == env.clock()
    assert env.signals == 1 and env.posts  # хранителю ушёл сигнал с новым сроком
    p = next(p for p in env.posts[-1][1]["people"] if p["p"] == env.alias(GUEST))
    assert p["last_ms"] == int(env.clock() * 1000)
    assert env.case(GUEST)["state"] == "back" and "back" in env.notices()
    assert "alive: ok" in caplog.text and token not in caplog.text and str(GUEST) not in caplog.text


def test_repeat_foreign_bad_and_expired(env):
    token = env.warn()
    assert _text("ALIVE_OK") in env.call("POST", token)[1]
    lc = env.b.guest.db.get("last_contact")
    env.clock.advance(60)
    assert _text("ALIVE_USED") in env.call("POST", token)[1]  # повтор
    assert _text("ALIVE_USED") in env.call("GET", token)[1]
    assert _text("ALIVE_BAD") in env.call("POST", token[:-2] + "zz")[1]  # испорчен
    assert _text("ALIVE_BAD") in env.call("POST", "x")[1]
    assert _text("ALIVE_BAD") in env.call("GET", "a" * 43)[1]  # чужой (такого нет)
    assert env.b.guest.db.get("last_contact") == lc and env.signals == 1
    token2 = env.warn(step="warn3")
    env.clock.advance(heirs.ALIVE_TTL + 1)
    assert _text("ALIVE_EXPIRED") in env.call("GET", token2)[1]
    assert _text("ALIVE_EXPIRED") in env.call("POST", token2)[1]
    assert env.b.guest.db.get("last_contact") == lc and env.signals == 1


def test_token_of_other_case_expired(env):
    token = env.warn()
    assert run(env.ex.run(GUEST, "warn14", LIFE + 1000)) == "done"  # новый срок — новое дело
    assert _text("ALIVE_EXPIRED") in env.call("POST", token)[1]


def test_after_fire_no_effect(env):
    token = env.warn()
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "done"
    lc = env.b.guest.db.get("last_contact")
    assert _text("ALIVE_FIRED") in env.call("GET", token)[1]
    assert _text("ALIVE_FIRED") in env.call("POST", token)[1]
    assert env.b.guest.db.get("last_contact") == lc and env.signals == 0


def test_forget_erases_tokens(env):
    token = env.warn()
    env.control.erase_request(GUEST)
    env.control.erase_final(GUEST, env.metrics.who(GUEST))
    assert env.control.alive_peek(token) is None
    assert _text("ALIVE_BAD") in env.call("POST", token)[1]


def test_owner_alive_extends_like_guest(env):
    """LOG-40: «Я на связи» владельца продлевает срок в его ящике, как у гостя; задач для старой папки нет."""
    env.confirm(OWNER, own="owner@example.org")
    token = env.warn(OWNER)
    assert _text("ALIVE_OK") in env.call("POST", token)[1]
    assert env.b.owner.db.get("last_contact") == env.clock()
    assert [r[0] for r in env.b.owner.db.conn.execute("SELECT kind FROM jobs")] == []


def test_signal_failure_still_extends(env):
    token = env.warn()

    async def broken():
        raise TimeoutError()

    env.alive.signal = broken
    env.clock.advance(60)
    assert _text("ALIVE_OK") in env.call("POST", token)[1]
    assert env.b.guest.db.get("last_contact") == env.clock()
