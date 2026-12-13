import json

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from logbot.bridge import Bridge, BridgeError
from logbot.telegram import Telegram, TelegramError
from fakes import run


async def _with_server(app, fn):
    server = TestServer(app)
    await server.start_server()
    try:
        async with aiohttp.ClientSession() as session:
            return await fn(server, session)
    finally:
        await server.close()


def _bridge_app(seen):
    async def exec_(request):
        seen["post"] = await request.json()
        seen["headers"] = dict(request.headers)
        raise web.HTTPFound("/echo?user_content_key=abc")

    async def echo(request):
        seen["echo_method"] = request.method
        if seen["post"]["op"] == "bad":
            return web.json_response({"ok": False, "error": "forbidden"})
        if seen["post"]["op"] == "html":
            return web.Response(text="<html>error</html>")
        return web.json_response({"ok": True, "op": seen["post"]["op"]})

    app = web.Application()
    app.router.add_post("/exec", exec_)
    app.router.add_route("*", "/echo", echo)
    return app


def test_secret_in_body_and_redirect_to_get():
    seen = {}

    async def go(server, session):
        b = Bridge(session, str(server.make_url("/exec")), "S3CRET")
        return await b.call("ping", x=1)

    out = run(_with_server(_bridge_app(seen), go))
    assert out == {"ok": True, "op": "ping"}
    assert seen["post"] == {"secret": "S3CRET", "op": "ping", "x": 1}
    assert "S3CRET" not in json.dumps(seen["headers"])
    assert seen["echo_method"] == "GET"


@pytest.mark.parametrize("op", ["bad", "html"])
def test_errors_become_bridge_error(op):
    seen = {}

    async def go(server, session):
        b = Bridge(session, str(server.make_url("/exec")), "S3CRET")
        with pytest.raises(BridgeError) as ei:
            await b.call(op)
        return str(ei.value)

    msg = run(_with_server(_bridge_app(seen), go))
    assert "S3CRET" not in msg and "/exec" not in msg


def test_not_configured():
    async def go():
        async with aiohttp.ClientSession() as s:
            b = Bridge(s, "", "")
            assert not b.configured
            with pytest.raises(BridgeError):
                await b.call("ping")

    run(go())


def test_telegram_client_calls(tmp_path):
    calls = []

    async def method(request):
        name = request.match_info["method"]
        body = await request.json()
        calls.append((name, body))
        if name == "getFile":
            return web.json_response({"ok": True, "result": {"file_path": "voice/1.oga"}})
        if name == "fail":
            return web.json_response({"ok": False, "error_code": 400, "description": "Bad"})
        return web.json_response({"ok": True, "result": {"message_id": 7}})

    async def file_(request):
        return web.Response(body=b"OGG")

    app = web.Application()
    app.router.add_post("/botTOK/{method}", method)
    app.router.add_get("/file/botTOK/voice/1.oga", file_)

    async def go(server, session):
        t = Telegram(session, "TOK", api=str(server.make_url("")).rstrip("/"))
        assert (await t.send_message(1, "hi", reply_to=5))["message_id"] == 7
        await t.set_reaction(1, 5, "👌")
        assert await t.download_to("F", tmp_path / "f.ogg") == 3 and (tmp_path / "f.ogg").read_bytes() == b"OGG"
        with pytest.raises(TelegramError) as ei:
            await t.call("fail")
        assert "TOK" not in str(ei.value)

    run(_with_server(app, go))
    names = [c[0] for c in calls]
    assert names == ["sendMessage", "setMessageReaction", "getFile", "fail"]
    assert calls[0][1]["reply_parameters"]["message_id"] == 5
    assert calls[1][1]["reaction"] == [{"type": "emoji", "emoji": "👌"}]


def test_trash_entry_gets_long_timeout():
    # мост ждёт свою блокировку до 30 с (идёт put_file) и обходит вложения дня: 30 с клиента мало
    from logbot.bridge import LONG_OPS
    assert "trash_entry" in LONG_OPS


# --- LOG-26 этап 1: put_file потоковым телом ------------------------------------------------

def _put_file_app(seen, redirect=True):
    async def exec_(request):
        raw = await request.read()
        seen["raw"] = raw
        seen["headers"] = dict(request.headers)
        seen["post"] = json.loads(raw)
        if redirect:
            raise web.HTTPFound("/echo")
        return web.json_response({"ok": True, "id": "F1", "url": "u"})

    async def echo(request):
        seen["echo_method"] = request.method
        seen["echo_body"] = await request.read()
        return web.json_response({"ok": True, "id": "F1", "url": "u"})

    app = web.Application(client_max_size=64 * 1024 * 1024)
    app.router.add_post("/exec", exec_)
    app.router.add_route("*", "/echo", echo)
    return app


@pytest.mark.parametrize("size", [0, 1, 2, 3, 3 * 16384, 3 * 16384 + 1, 200_000])
def test_put_file_streamed_body_equals_old_json(tmp_path, size):
    """Тело `put_file` — тот же JSON, что прежний `call("put_file", base64=…)`: разбор JSON на сервере даёт те же
    поля; `Content-Length` верный и явный (без chunked); 302 → GET без тела, как у `call`."""
    import base64
    import os

    data = os.urandom(size)
    local = tmp_path / "0914.ogg"
    local.write_bytes(data)
    seen = {}

    async def go(server, session):
        b = Bridge(session, str(server.make_url("/exec")), "S3CRET")
        return await b.put_file("2026/2026-12-08/0914.ogg", "audio/ogg", local)

    out = run(_with_server(_put_file_app(seen), go))
    assert out == {"ok": True, "id": "F1", "url": "u"}
    old = {"secret": "S3CRET", "op": "put_file", "path": "2026/2026-12-08/0914.ogg", "mime": "audio/ogg",
           "base64": base64.b64encode(data).decode()}
    assert seen["post"] == old
    assert int(seen["headers"]["Content-Length"]) == len(seen["raw"])
    assert "chunked" not in seen["headers"].get("Transfer-Encoding", "")
    assert seen["headers"]["Content-Type"] == "application/json"
    assert seen["echo_method"] == "GET" and seen["echo_body"] == b""


def test_put_file_non_ascii_path_and_errors(tmp_path):
    local = tmp_path / "a.jpg"
    local.write_bytes(b"\xff\xd8JPEG")
    seen = {}

    async def go(server, session):
        b = Bridge(session, str(server.make_url("/exec")), "S3CRET")
        res = await b.put_file("2026/Портрет.jpg", "image/jpeg", local)
        with pytest.raises(FileNotFoundError):
            await b.put_file("x", "audio/ogg", tmp_path / "missing.ogg")
        with pytest.raises(BridgeError):
            await Bridge(session, "", "").put_file("x", "audio/ogg", local)
        return res

    assert run(_with_server(_put_file_app(seen, redirect=False), go))["ok"]
    assert seen["post"]["path"] == "2026/Портрет.jpg" and int(seen["headers"]["Content-Length"]) == len(seen["raw"])


def test_put_file_bridge_error_reply(tmp_path):
    local = tmp_path / "a.ogg"
    local.write_bytes(b"x" * 10)

    async def exec_(request):
        await request.read()
        return web.json_response({"ok": False, "error": "quota"})

    app = web.Application()
    app.router.add_post("/exec", exec_)

    async def go(server, session):
        with pytest.raises(BridgeError) as ei:
            await Bridge(session, str(server.make_url("/exec")), "S3CRET").put_file("p", "audio/ogg", local)
        return str(ei.value)

    msg = run(_with_server(app, go))
    assert msg == "put_file: quota" and "S3CRET" not in msg


def test_put_file_reads_in_chunks(tmp_path, monkeypatch):
    """Файл читается кусками `PUT_FILE_CHUNK`, а не целиком."""
    from logbot import bridge as bridge_mod

    local = tmp_path / "big.ogg"
    local.write_bytes(b"z" * (bridge_mod.PUT_FILE_CHUNK * 3 + 5))
    sizes = []
    real_open = open

    class Spy:
        def __init__(self, f):
            self.f = f

        def read(self, n=-1):
            sizes.append(n)
            return self.f.read(n)

        def fileno(self):
            return self.f.fileno()

        def close(self):
            self.f.close()

    monkeypatch.setattr("builtins.open", lambda p, m="r", *a, **k: Spy(real_open(p, m, *a, **k))
                        if str(p) == str(local) else real_open(p, m, *a, **k))
    seen = {}

    async def go(server, session):
        return await Bridge(session, str(server.make_url("/exec")), "S").put_file("p", "audio/ogg", local)

    run(_with_server(_put_file_app(seen, redirect=False), go))
    assert sizes and all(n == bridge_mod.PUT_FILE_CHUNK for n in sizes) and len(sizes) == 5


# --- LOG-26 этап 1: скачивание из Telegram потоком ----------------------------------------------

def _tg_file_app(body: bytes, cut: bool = False, status: int = 200):
    async def method(request):
        return web.json_response({"ok": True, "result": {"file_path": "voice/1.oga"}})

    async def file_(request):
        if status != 200:
            return web.Response(status=status)
        resp = web.StreamResponse(headers={"Content-Length": str(len(body) + (100 if cut else 0))})
        await resp.prepare(request)
        for i in range(0, len(body), 10_000):
            await resp.write(body[i:i + 10_000])
        if cut:  # обрыв на середине: соединение закрывается раньше обещанной длины
            request.transport.close()
            return resp
        await resp.write_eof()
        return resp

    app = web.Application()
    app.router.add_post("/botTOK/{method}", method)
    app.router.add_get("/file/botTOK/voice/1.oga", file_)
    return app


def test_download_to_writes_part_then_replaces(tmp_path, monkeypatch):
    from logbot import telegram as tg_mod

    body = bytes(range(256)) * 1000  # 256 000 байт: несколько чанков
    dest = tmp_path / "0914.ogg"
    writes = []
    real_replace = type(dest).replace

    def spy_replace(self, target):
        writes.append((self.name, self.exists(), type(dest)(target).exists()))
        return real_replace(self, target)

    monkeypatch.setattr(type(dest), "replace", spy_replace)

    async def go(server, session):
        t = Telegram(session, "TOK", api=str(server.make_url("")).rstrip("/"))
        return await t.download_to("F", dest)

    assert run(_with_server(_tg_file_app(body), go)) == len(body)
    assert dest.read_bytes() == body and not (tmp_path / "0914.part").exists()
    assert writes == [("0914.part", True, False)]  # до переименования файла под именем записи нет
    assert tg_mod.DOWNLOAD_CHUNK == 64 * 1024


@pytest.mark.parametrize("cut,status", [(True, 200), (False, 404)])
def test_download_to_failure_removes_part(tmp_path, cut, status):
    dest = tmp_path / "0914.ogg"

    async def go(server, session):
        t = Telegram(session, "TOK", api=str(server.make_url("")).rstrip("/"))
        with pytest.raises(TelegramError) as ei:
            await t.download_to("F", dest)
        return str(ei.value)

    msg = run(_with_server(_tg_file_app(b"x" * 50_000, cut=cut, status=status), go))
    assert msg.startswith("download:") and "TOK" not in msg
    assert list(tmp_path.iterdir()) == []  # ни .part, ни файла записи


def test_send_voice_from_path(tmp_path):
    seen = {}

    async def method(request):
        form = await request.post()
        seen["voice"] = form["voice"].file.read()
        seen["chat_id"] = form["chat_id"]
        return web.json_response({"ok": True, "result": {"message_id": 9}})

    app = web.Application()
    app.router.add_post("/botTOK/sendVoice", method)
    voice = tmp_path / "0914.ogg"
    voice.write_bytes(b"OggS-chapter")

    async def go(server, session):
        t = Telegram(session, "TOK", api=str(server.make_url("")).rstrip("/"))
        return await t.send_voice(111, voice)

    assert run(_with_server(app, go)) == {"message_id": 9}
    assert seen == {"voice": b"OggS-chapter", "chat_id": "111"}
