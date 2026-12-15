"""Строка журнала «HMAC верен, подпись Telegram нет»: причина и бот, без данных человека, не чаще раза в 10 минут."""

import logging

from aiohttp.test_utils import TestClient, TestServer
from aiohttp import web
from fakes import FIRST_NAME, NOW, TOKEN, init_data, run

from logbot import miniapp
from logbot.bots import DAY, VOICE

TOKEN_DAY = "1002:TEST-TOKEN-DAY"


def lines(caplog, *steps) -> list[str]:
    """steps — (сдвиг часов, initData); каждый запрос обязан получить 401."""
    clock = [NOW]
    router = miniapp.MiniAppRouter(lambda uid: None, {VOICE: TOKEN, DAY: TOKEN_DAY}, b"x", clock=lambda: clock[0],
                                   font_bytes={})

    async def go():
        app = web.Application()
        router.add_routes(app)
        async with TestClient(TestServer(app)) as c:
            for delta, raw in steps:
                clock[0] = NOW + delta
                r = await c.post("/app/api/action", json={"init_data": raw, "action": "info"})
                assert r.status == 401 and await r.json() == {"error": "unauthorized"}

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="logbot.miniapp"):
        run(go())
    return [r.getMessage() for r in caplog.records if r.name == "logbot.miniapp"]


def test_line_names_reason_and_bot_only(caplog):
    out = lines(caplog, (0, init_data(uid=222777, signature=None)),
                (0, init_data(uid=222777, token=TOKEN_DAY, signature="A" * 86)))
    head = "miniapp: HMAC верен, подпись Telegram нет: "
    assert out == [head + "нет signature, бот voice, без записи до этого: 0",
                   head + "signature не сошлась, бот day, без записи до этого: 0"]
    for secret in ("222777", FIRST_NAME, "TEST-TOKEN", "AAAA", "1001", "1002", "AAHq"):
        assert secret not in " ".join(out)


def test_line_for_field_with_two_readings(caplog):
    assert "signature не сошлась" in lines(caplog, (0, init_data(uid=222, extra={"start_param": "x\ny"})))[0]


def test_lines_are_rare(caplog):
    raw = init_data(uid=222, signature=None)
    every = miniapp.REFUSED_EVERY
    out = lines(caplog, *[(i, raw) for i in range(50)], (every - 1, raw), (every, raw), (every + 1, raw))
    assert [x.rsplit(" ", 1)[1] for x in out] == ["0", "50"]


def test_garbage_and_good_data_are_silent(caplog):
    """Без верного HMAC — тишина; верные данные человека без ящика и просроченные — тоже."""
    assert lines(caplog, (0, None), (0, ""), (0, "garbage"), (0, "signature=x&hash=y"), (0, init_data(token="OTHER")),
                 (0, init_data(signature=None, tamper={"hash": "0" * 64})), (0, init_data(uid=222)),
                 (0, init_data(uid=222, token=TOKEN_DAY)), (0, init_data(uid=222, auth=NOW - 25 * 3600))) == []
