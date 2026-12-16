"""Характеризация клиента Telegram: нарезка текста, клавиатура, ошибки → TelegramError без токена."""

from pathlib import Path

import aiohttp
import pytest
from aiohttp import web

from logbot.telegram import Telegram, TelegramError, buttons, split_text
from aiohttp.test_utils import TestServer
from fakes import run


async def _with_server(app, fn):
    server = TestServer(app)
    await server.start_server()
    try:
        async with aiohttp.ClientSession() as session:
            return await fn(server, session)
    finally:
        await server.close()


def test_split_text_short_and_empty():
    assert split_text("  привет \n") == ["привет"]
    assert split_text("   ") == []
    assert split_text("x" * 4096) == ["x" * 4096]


def test_split_text_by_paragraphs_then_lines_then_hard():
    paras = "\n\n".join(["а" * 30, "б" * 30, "в" * 30])
    assert split_text(paras, 70) == ["а" * 30 + "\n\n" + "б" * 30, "в" * 30]
    lines = "\n".join(["г" * 30, "д" * 30, "е" * 30])  # один абзац длиннее лимита — режется по строкам
    assert split_text(lines, 70) == ["г" * 30 + "\n" + "д" * 30, "е" * 30]
    assert split_text("ж" * 25, 10) == ["ж" * 10, "ж" * 10, "ж" * 5]
    for limit in (10, 70):
        assert all(len(p) <= limit for p in split_text(paras + "\n\n" + "з" * 200, limit))


def test_buttons_layout():
    assert buttons([("Да", "heirs:yes:1"), ("Нет", "heirs:no:1")], [("Ещё", "x")]) == {"inline_keyboard": [
        [{"text": "Да", "callback_data": "heirs:yes:1"}, {"text": "Нет", "callback_data": "heirs:no:1"}],
        [{"text": "Ещё", "callback_data": "x"}]]}


def test_call_drops_none_and_maps_errors():
    calls = []

    async def method(request):
        name = request.match_info["method"]
        calls.append((name, await request.json()))
        if name == "getUpdates":
            return web.json_response({"ok": True, "result": [{"update_id": 1}]})
        if name == "junk":
            return web.Response(text="<html>")
        if name == "editMessageText":
            return web.json_response({"ok": False, "error_code": 400, "description": "message is not modified"})
        return web.json_response({"ok": True, "result": True})

    app = web.Application()
    app.router.add_post("/botTOK/{method}", method)

    async def go(server, session):
        t = Telegram(session, "TOK", api=str(server.make_url("")).rstrip("/"))
        assert await t.get_updates(None) == [{"update_id": 1}]
        assert await t.get_updates(5, timeout=1) == [{"update_id": 1}]
        await t.answer_callback("cb", "")
        await t.answer_callback("cb", "ок")
        errors = []
        for coro in (t.call("junk"), t.edit_message_text(1, 2, "x", parse_mode="HTML")):
            with pytest.raises(TelegramError) as ei:
                await coro
            errors.append(str(ei.value))
        return errors

    errors = run(_with_server(app, go))
    assert calls[0] == ("getUpdates", {"timeout": 50, "allowed_updates": ["message", "callback_query", "message_reaction"]})
    assert calls[1][1]["offset"] == 5 and calls[1][1]["timeout"] == 1
    assert calls[2] == ("answerCallbackQuery", {"callback_query_id": "cb"})  # пустой текст не передаётся
    assert calls[3] == ("answerCallbackQuery", {"callback_query_id": "cb", "text": "ок"})
    assert errors == ["junk: JSONDecodeError", "editMessageText: 400 message is not modified"]
    edit = [p for n, p in calls if n == "editMessageText"][0]
    assert edit == {"chat_id": 1, "message_id": 2, "text": "x", "parse_mode": "HTML",  # без кнопок — их нет в запросе
                    "link_preview_options": {"is_disabled": True}}  # как у sendMessage: ссылка в правке без превью
    assert all("TOK" not in e for e in errors)


def test_network_error_is_telegram_error_without_token(tmp_path):
    tmp = tmp_path

    async def go():
        async with aiohttp.ClientSession() as s:
            t = Telegram(s, "SECRET-TOK", api="http://127.0.0.1:9")  # порт discard: соединение отклонено
            out = []
            for coro in (t.call("sendMessage", chat_id=1, text="x"), t.get_updates(None, timeout=1),
                         t.download_to("F", Path(tmp) / "f.ogg")):
                with pytest.raises(TelegramError) as ei:
                    await coro
                out.append(str(ei.value))
            return out

    out = run(go())
    assert [e.split(":")[0] for e in out] == ["sendMessage", "getUpdates", "getFile"]
    assert all("SECRET-TOK" not in e for e in out)


# --- LOG-26 этап 7: разбор 403 -----------------------------------------------------------------------------------
def _error_server(reply: dict):
    app = web.Application()

    async def method(request):
        return web.json_response(reply)

    app.router.add_post("/botTOK/{method}", method)
    return app


def _raise(reply: dict, coro_of):
    from logbot import telegram as tgm

    caught = []

    async def go(server, session):
        t = Telegram(session, "TOK", api=str(server.make_url("")).rstrip("/"))
        try:
            await coro_of(t)
        except tgm.TelegramError as e:
            caught.append(e)

    run(_with_server(_error_server(reply), go))
    assert len(caught) == 1
    assert "TOK" not in str(caught[0])
    return caught[0]


def test_403_blocked():
    from logbot.telegram import TelegramBlocked

    for coro_of in (lambda t: t.send_message(1, "x"), lambda t: t.send_chat_action(1)):
        e = _raise({"ok": False, "error_code": 403, "description": "Forbidden: bot was blocked by the user"}, coro_of)
        assert isinstance(e, TelegramBlocked) and isinstance(e, TelegramError) and e.code == 403


def test_403_deactivated():
    from logbot.telegram import TelegramBlocked, TelegramDeactivated

    e = _raise({"ok": False, "error_code": 403, "description": "Forbidden: user is deactivated"},
               lambda t: t.send_chat_action(1))
    assert isinstance(e, TelegramDeactivated) and not isinstance(e, TelegramBlocked) and e.code == 403


def test_other_errors_unchanged():
    from logbot.telegram import TelegramBlocked, TelegramDeactivated

    for reply in ({"ok": False, "error_code": 403, "description": "Forbidden: bot can't initiate conversation"},
                  {"ok": False, "error_code": 400, "description": "Bad Request: chat not found"}):
        e = _raise(reply, lambda t: t.send_message(1, "x"))
        assert type(e) is TelegramError and e.code == reply["error_code"]
        assert not isinstance(e, (TelegramBlocked, TelegramDeactivated))
