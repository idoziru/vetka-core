import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from logbot import geo
from logbot import transcribe as transcribe_mod, usage
from logbot.transcribe import TranscribeError, TranscribeTimeout, transcribe
from fakes import run


async def _serve(app, fn):
    server = TestServer(app)
    await server.start_server()
    try:
        async with aiohttp.ClientSession() as s:
            return await fn(str(server.make_url("")).rstrip("/"), s)
    finally:
        await server.close()


def test_transcribe_request_shape(tmp_path):
    seen = {}

    async def handler(request):
        seen["auth"] = request.headers.get("Authorization")
        form = await request.post()
        seen["model"] = form["model"]
        f = form["file"]
        seen["file"] = (f.filename, f.content_type, f.file.read())
        return web.json_response({"text": "Привет"})

    app = web.Application()
    app.router.add_post("/v1/audio/transcriptions", handler)
    voice = tmp_path / "0914.ogg"
    voice.write_bytes(b"OggS-data")
    out = run(_serve(app, lambda api, s: transcribe(s, "KEY", voice, api)))
    assert out == "Привет"
    assert seen == {"auth": "Bearer KEY", "model": "gpt-transcribe",
                    "file": ("0914.ogg", "audio/ogg", b"OggS-data")}


def test_transcribe_streams_open_file(tmp_path, monkeypatch):
    """LOG-26 этап 1: файл уходит открытым (aiohttp читает его кусками), `read_bytes` целиком не вызывается;
    сервер получает тот же multipart, файл закрывается и при ошибке."""
    from pathlib import Path

    def no_read_bytes(self):
        raise AssertionError("read_bytes")

    monkeypatch.setattr(Path, "read_bytes", no_read_bytes)
    seen = {}

    async def handler(request):
        form = await request.post()
        f = form["file"]
        seen["file"] = (f.filename, f.content_type, f.file.read())
        return web.json_response({"text": "ок"}, status=200 if not seen.get("fail") else 500)

    def app():
        a = web.Application()
        a.router.add_post("/v1/audio/transcriptions", handler)
        return a

    voice = tmp_path / "0914.ogg"
    voice.write_bytes(b"OggS" * 50_000)
    assert run(_serve(app(), lambda api, s: transcribe(s, "KEY", voice, api))) == "ок"
    assert seen["file"] == ("0914.ogg", "audio/ogg", b"OggS" * 50_000)
    seen["fail"] = True
    with pytest.raises(TranscribeError):
        run(_serve(app(), lambda api, s: transcribe(s, "KEY", voice, api)))
    with pytest.raises(FileNotFoundError):  # как раньше: нет файла — исключение наружу
        run(_serve(app(), lambda api, s: transcribe(s, "KEY", tmp_path / "missing.ogg", api)))


def test_transcribe_error(tmp_path):
    async def handler(request):
        return web.json_response({"error": {}}, status=500)

    app = web.Application()
    app.router.add_post("/v1/audio/transcriptions", handler)
    voice = tmp_path / "a.ogg"
    voice.write_bytes(b"x")
    with pytest.raises(TranscribeError):
        run(_serve(app, lambda api, s: transcribe(s, "KEY", voice, api)))


def test_transcribe_timeout_is_distinct(tmp_path, monkeypatch):
    """LOG-26: таймаут запроса — `TranscribeTimeout` (он же `TranscribeError` для вызывающих), и строка `usage`
    получает статус timeout, а не error; прочие сбои остаются error."""
    class Hang:
        async def __aenter__(self):
            raise TimeoutError

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(transcribe_mod, "post", lambda *a, **kw: Hang())
    voice = tmp_path / "a.ogg"
    voice.write_bytes(b"x")
    with pytest.raises(TranscribeTimeout) as e:
        run(transcribe(None, "KEY", voice, "http://x"))
    assert isinstance(e.value, TranscribeError)
    assert usage.status_of(e.value) == "timeout"
    assert usage.status_of(TranscribeError("HTTP 500")) == "error"


def test_geo_format_and_request():
    seen = {}

    async def handler(request):
        seen.update(request.query)
        seen["ua"] = request.headers["User-Agent"]
        return web.json_response({"address": {"city": "Лимасол", "road": "улица Анексартисиас", "house_number": "12"}})

    app = web.Application()
    app.router.add_get("/reverse", handler)
    out = run(_serve(app, lambda api, s: geo.reverse(s, 34.68, 33.04, api)))
    assert out == "Лимасол, улица Анексартисиас 12"
    assert seen["accept-language"] == "ru" and seen["ua"] == "log-diary-bot/1.0"


def test_geo_fallback_to_coords():
    async def handler(request):
        return web.Response(status=503)

    app = web.Application()
    app.router.add_get("/reverse", handler)
    assert run(_serve(app, lambda api, s: geo.reverse(s, 34.68, 33.04, api))) == "34.68000, 33.04000"


def test_transcribe_on_usage(tmp_path):
    """LOG-26: `on_usage` получает usage ответа для строки расхода; результат прежний."""
    async def handler(request):
        await request.post()
        return web.json_response({"text": "Привет", "usage": {"input_tokens": 40, "output_tokens": 3}})

    app = web.Application()
    app.router.add_post("/v1/audio/transcriptions", handler)
    voice = tmp_path / "a.ogg"
    voice.write_bytes(b"x")
    got = []
    assert run(_serve(app, lambda api, s: transcribe(s, "KEY", voice, api, on_usage=got.append))) == "Привет"
    assert got == [{"input_tokens": 40, "output_tokens": 3}]


def test_transcribe_quota_is_model_quota(tmp_path):
    """LOG-51: кабинет OpenAI отказал по деньгам — `TranscribeQuota`: для вызывающих та же `TranscribeError`,
    для `alerts` — `ModelQuota`."""
    from logbot.openai_api import ModelQuota

    async def handler(request):
        return web.json_response({"error": {"code": "insufficient_quota", "type": "insufficient_quota",
                                            "message": "quota"}}, status=429)

    app = web.Application()
    app.router.add_post("/v1/audio/transcriptions", handler)
    voice = tmp_path / "a.ogg"
    voice.write_bytes(b"x")
    with pytest.raises(TranscribeError) as e:
        run(_serve(app, lambda api, s: transcribe(s, "KEY", voice, api)))
    assert isinstance(e.value, ModelQuota) and isinstance(e.value, transcribe_mod.TranscribeQuota)
