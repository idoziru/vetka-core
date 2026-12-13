import logging
import socket

import aiohttp

from logbot import web as web_mod

from fakes import run
from webenv import build, client_for


def test_health_no_secrets(cfg, db, bridge, tg, clock):
    cfg.anthropic_key = "TEST-ANTHROPIC-KEY"  # LOG-21: ключ Claude тоже не утекает
    app, _ = build(cfg, db, bridge, tg, clock)

    async def go():
        c = await client_for(app)
        try:
            r = await c.get("/health")
            return r.status, await r.text()
        finally:
            await c.close()

    status, text = run(go())
    assert status == 200 and '"ok": true' in text
    for secret in (cfg.bridge_secret, cfg.telegram_token, cfg.openai_key,
                   cfg.anthropic_key, str(cfg.data_dir)):
        assert secret not in text


def test_access_log_has_no_secrets(cfg, db, bridge, tg, clock, caplog):
    """Сервер запускается так же, как в проде (web.start), и журнал не содержит query и заголовков."""
    app, _ = build(cfg, db, bridge, tg, clock)

    async def go():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        runner = await web_mod.start(app, "127.0.0.1", port)
        base = f"http://127.0.0.1:{port}"
        try:
            async with aiohttp.ClientSession() as c:
                await c.get(base + "/health?rid=SECRET-RID")
                await c.get(base + "/app?code_challenge=SECRET-CHALLENGE",
                            headers={"Authorization": "Bearer SECRET-TOKEN"})
        finally:
            await runner.cleanup()

    with caplog.at_level(logging.DEBUG):
        run(go())
    log_text = "\n".join(r.getMessage() for r in caplog.records)
    assert "GET /health 200" in log_text and "GET /app 404" in log_text
    for secret in ("SECRET-RID", "SECRET-CHALLENGE", "SECRET-TOKEN", "Bearer"):
        assert secret not in log_text


def test_access_log_unknown_path_and_error(cfg, db, bridge, tg, clock, caplog):
    """404 (HTTPException) и упавший обработчик тоже попадают в журнал со статусом."""
    app, _ = build(cfg, db, bridge, tg, clock)

    async def boom(_request):
        raise RuntimeError("x")

    app.router.add_get("/boom", boom)

    async def go():
        c = await client_for(app)
        try:
            return (await c.get("/nope?secret=1")).status, (await c.get("/boom")).status
        finally:
            await c.close()

    with caplog.at_level(logging.INFO, logger="logbot.access"):
        assert run(go()) == (404, 500)
    log_text = "\n".join(r.getMessage() for r in caplog.records if r.name == "logbot.access")
    assert "GET /nope 404" in log_text and "GET /boom 500" in log_text and "secret" not in log_text


def test_google_callback_logged_without_query(cfg, db, bridge, tg, clock, caplog):
    """LOG-26 этап 3: `/google/*` подключаются через `make_app(drive=)`; журнал — путь и статус, без code и state."""
    from logbot import gdrive
    from logbot.control import Control
    from logbot.web import make_app

    control = Control(cfg.data_dir / "control.db")
    cfg.google_client_id, cfg.google_client_secret = "cid", "SECRET-google"
    tokens = gdrive.Tokens(cfg, None, control, b"m" * 32)
    drive = gdrive.Connect(cfg, None, control, tokens, master=b"m" * 32)
    app = make_app(lambda: {"ok": True}, None, drive=drive)

    async def go():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        runner = await web_mod.start(app, "127.0.0.1", port)
        try:
            async with aiohttp.ClientSession() as c:
                r = await c.get(f"http://127.0.0.1:{port}/google/callback?state=SECRET-STATE&code=SECRET-CODE")
                return r.status
        finally:
            await runner.cleanup()

    with caplog.at_level(logging.DEBUG):
        assert run(go()) == 400
    control.close()
    log_text = "\n".join(r.getMessage() for r in caplog.records)
    assert "GET /google/callback 400" in log_text
    for secret in ("SECRET-STATE", "SECRET-CODE", "SECRET-google", "state=", "code="):
        assert secret not in log_text


def test_removed_routes_404(cfg, db, bridge, tg, clock):
    """LOG-26 этап 5 (решение 12.12): MCP и OAuth для ChatGPT удалены — их адреса отвечают 404."""
    app, _ = build(cfg, db, bridge, tg, clock)
    paths = ("/mcp", "/oauth/authorize", "/oauth/token", "/oauth/register", "/oauth/authorize/status",
             "/.well-known/oauth-authorization-server", "/.well-known/oauth-protected-resource")

    async def go():
        c = await client_for(app)
        try:
            return [((await c.get(p)).status, (await c.post(p, json={})).status) for p in paths]
        finally:
            await c.close()

    assert run(go()) == [(404, 404)] * len(paths)
