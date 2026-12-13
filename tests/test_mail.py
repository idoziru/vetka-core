"""LOG-38: письма через Resend (`mail.Mailer`, `mail.Queue`) — на фейковом сервере, сеть и реальные письма не нужны."""

import logging

import aiohttp
import pytest
from aiohttp.test_utils import TestServer

from logbot import mail
from logbot.control import MAIL_TRIES, Control
from fakes import Clock, FakeResend, run

KEY = "re_TESTKEY_" + "x" * 24


async def _with_server(fake: FakeResend, body):
    server = TestServer(fake.app())
    await server.start_server()
    try:
        async with aiohttp.ClientSession() as session:
            return await body(session, str(server.make_url("")).rstrip("/"))
    finally:
        await server.close()


def test_send_headers_body_and_accepted():
    fake = FakeResend()

    async def go(session, url):
        m = mail.Mailer(session, KEY, "vetka <noreply@vetka.test>", url)
        return await m.send("near@example.org", "Тема", "Текст", "idem-1")

    assert run(_with_server(fake, go)) == ("accepted", "re_1", None)
    (req,) = fake.requests
    assert req["headers"]["Authorization"] == f"Bearer {KEY}" and req["headers"]["Idempotency-Key"] == "idem-1"
    assert req["body"] == {"from": "vetka <noreply@vetka.test>", "to": ["near@example.org"], "subject": "Тема",
                           "text": "Текст"}


@pytest.mark.parametrize("status,data,want", [
    (201, {"id": "re_x"}, "accepted"), (200, {}, "failed"), (429, {"message": "slow"}, "queued"),
    (500, "oops", "queued"), (503, {}, "queued"), (403, {"message": "domain"}, "failed"), (422, {}, "failed")])
def test_status_classification(status, data, want):
    fake = FakeResend()
    fake.replies.append((status, data))

    async def go(session, url):
        return await mail.Mailer(session, KEY, "a@b.c", url).send("n@example.org", "s", "t", "k")

    got = run(_with_server(fake, go))
    assert got[0] == want and (want == "accepted" or got[2] == f"http_{status}")


def test_network_error_is_queued():
    async def go():
        async with aiohttp.ClientSession() as session:
            return await mail.Mailer(session, KEY, "a@b.c", "http://127.0.0.1:9").send("n@x.org", "s", "t", "k")

    status, rid, err = run(go())
    assert status == "queued" and rid is None and err


def test_not_configured_and_default_api():
    assert mail.API == "https://api.resend.com"
    m = mail.Mailer(None, "", "a@b.c")
    assert not m.configured and m.api == mail.API
    assert not mail.Mailer(None, KEY, "").configured
    assert run(m.send("n@x.org", "s", "t", "k")) == ("queued", None, "not_configured")


def test_queue_held_then_sent_and_failed_callback(tmp_path, caplog):
    c = Control(tmp_path / "control.db")
    fake = FakeResend()
    failed = []

    async def on_failed(row):
        failed.append(row["to_addr"])

    async def go(session, url):
        q = mail.Queue(c, mail.Mailer(session, "", "", url), Clock(), on_failed=on_failed)
        held = await q.add("heir", "near@example.org", "s", "t", "k1", uid=5, case_id=1)
        again = await q.add("heir", "near@example.org", "s", "t", "k1", uid=5, case_id=1)  # тот же ключ
        assert held["status"] == "held" and again["id"] == held["id"] and fake.requests == []
        assert await q.step() == 0  # не настроено — попытки не тратятся
        q.mailer = mail.Mailer(session, KEY, "a@b.c", url)
        assert await q.step() == 1 and c.mail_get(held["id"])["status"] == "accepted"
        fake.replies.extend([(500, {})] * MAIL_TRIES)
        row = await q.add("admin", "adm@example.org", "s", "t", "k2")
        for _ in range(MAIL_TRIES + 2):
            await q.step()
        return c.mail_get(row["id"])

    with caplog.at_level(logging.INFO):
        row = run(_with_server(fake, go))
    assert row["status"] == "failed" and row["tries"] == MAIL_TRIES and failed == ["adm@example.org"]
    assert len(fake.requests) == 1 + MAIL_TRIES
    assert "mail: heir accepted" in caplog.text
    for secret in (KEY, "near@example.org", "adm@example.org"):
        assert secret not in caplog.text
    with pytest.raises(ValueError):
        run(mail.Queue(c, mail.Mailer(None, "", "")).add("spam", "x@y.z", "s", "t", "k3"))
    c.close()


def test_stale_admin_letters_not_sent(tmp_path):
    c = Control(tmp_path / "control.db")
    clock = Clock()
    c.clock = clock
    fake = FakeResend()

    async def go(session, url):
        q = mail.Queue(c, mail.Mailer(session, "", "", url), clock)
        old = await q.add("admin", "adm@example.org", "s", "t", "k1")
        heir = await q.add("heir", "near@example.org", "s", "t", "k2")
        clock.advance(mail.STALE_ADMIN + 1)
        q.mailer = mail.Mailer(session, KEY, "a@b.c", url)
        await q.step()
        return c.mail_get(old["id"]), c.mail_get(heir["id"])

    old, heir = run(_with_server(fake, go))
    assert old["status"] == "failed" and old["error"] == "stale" and heir["status"] == "accepted"
    assert [r["body"]["to"] for r in fake.requests] == [["near@example.org"]]
    c.close()


def test_resend_only_in_mail_module():
    from pathlib import Path

    root = Path(mail.__file__).parent
    hits = [p.name for p in root.glob("*.py") if "api.resend.com" in p.read_text(encoding="utf-8")]
    assert hits == ["mail.py"]
