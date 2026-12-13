import json
import logging
import os
import socket

import aiohttp
import pytest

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


# --- LOG-26 этап 13: /attestation ---------------------------------------------------------------------------------

def _attest(cfg, db, bridge, tg, clock, queries):
    from logbot import tee
    from teefake import FakeCloud, FakeLauncher
    app, _ = build(cfg, db, bridge, tg, clock)
    keys = tee.KeyProject("key-proj-test", "123")

    async def go():
        launcher, cloud = FakeLauncher(), FakeCloud(keys)
        sock = await launcher.start()
        ep = await cloud.start()
        os.environ["VETKA_TEE_SOCKET"] = sock
        c = await client_for(app)
        try:
            out = []
            for q in queries:
                r = await c.get("/attestation" + q)
                out.append((r.status, await r.json()))
            return out, launcher, cloud, ep
        finally:
            os.environ.pop("VETKA_TEE_SOCKET", None)
            await c.close()
            await launcher.close()
            await cloud.close()

    return go


def test_attestation_off_without_env(cfg, db, bridge, tg, clock, monkeypatch):
    """На обычном сервере (нет VETKA_TEE_SOCKET) — честное «не в защищённой машине», без сети."""
    monkeypatch.delenv("VETKA_TEE_SOCKET", raising=False)
    app, _ = build(cfg, db, bridge, tg, clock)

    async def go():
        c = await client_for(app)
        try:
            r = await c.get("/attestation?nonce=" + "a" * 32)
            return r.status, await r.json()
        finally:
            await c.close()

    status, body = run(go())
    assert status == 200 and body == {"confidential": False, "detail": "не в защищённой машине"}


def test_attestation_nonce_checked(cfg, db, bridge, tg, clock):
    out, launcher, _, _ = run(_attest(cfg, db, bridge, tg, clock,
                                      ["", "?nonce=xyz", "?nonce=" + "a" * 15, "?nonce=" + "a" * 65,
                                       "?nonce=" + "A" * 32, "?nonce=" + "0f" * 16])())
    assert [s for s, _ in out] == [400, 400, 400, 400, 400, 200]
    assert len(launcher.requests) == 1


def test_attestation_ignores_audience_param(cfg, db, bridge, tg, clock):
    from logbot import tee
    from teefake import claims_of
    nonce = "0f" * 16
    out, launcher, _, _ = run(_attest(cfg, db, bridge, tg, clock,
                                      [f"?nonce={nonce}&audience=https://sts.googleapis.com",
                                       f"?nonce={nonce}&aud=https://sts.googleapis.com"])())
    for status, body in out:
        assert status == 200 and body["audience"] == tee.VERIFY_AUDIENCE
        assert claims_of(body["token"])["aud"] == tee.VERIFY_AUDIENCE
        assert claims_of(body["token"])["eat_nonce"] == [nonce]
    assert {r["audience"] for r in launcher.requests} == {tee.VERIFY_AUDIENCE}


def test_attestation_token_not_exchangeable(cfg, db, bridge, tg, clock, tmp_path):
    """Фейковый STS, как Google, принимает только аудитории провайдера: токен из /attestation получает отказ,
    а рабочий токен той же заглушки launcher меняется на access token."""
    from logbot import tee
    out, launcher, cloud, ep = run(_attest(cfg, db, bridge, tg, clock, ["?nonce=" + "0f" * 16])())
    token = out[0][1]["token"]
    public = tmp_path / "public-token"
    public.write_text(token)

    async def exchange(token_file):
        await cloud.start()
        ep2 = tee.Endpoints(*(str(cloud.server.make_url("")).rstrip("/"),) * 4)
        try:
            async with aiohttp.ClientSession() as s:
                return await tee.Google(s, cloud.keys, ep2, token_file=token_file).secret("x")
        finally:
            await cloud.close()

    with pytest.raises(tee.TeeError):  # sts_token не примет чужую аудиторию даже из файла
        run(exchange(str(public)))
    # прямой обмен в STS (как попробует владелец в П5) — тоже отказ
    async def direct():
        await cloud.start()
        base = str(cloud.server.make_url("")).rstrip("/")
        try:
            async with aiohttp.ClientSession() as s:
                body = {"grantType": "urn:ietf:params:oauth:grant-type:token-exchange", "audience": cloud.keys.provider,
                        "scope": "https://www.googleapis.com/auth/cloud-platform",
                        "requestedTokenType": "urn:ietf:params:oauth:token-type:access_token",
                        "subjectToken": token, "subjectTokenType": "urn:ietf:params:oauth:token-type:jwt"}
                async with s.post(base + "/v1/token", json=body) as r:
                    return r.status, await r.json()
        finally:
            await cloud.close()

    status, body = run(direct())
    assert status == 400 and body["error"] == "invalid_grant"
    assert run(exchange(launcher.token_file)) is None  # рабочий токен: обмен прошёл, секрета просто нет
    assert [e["ok"] for e in cloud.exchanges] == [False, True]


def test_attestation_never_returns_runtime_token(cfg, db, bridge, tg, clock):
    out, launcher, cloud, _ = run(_attest(cfg, db, bridge, tg, clock, ["?nonce=" + "0f" * 16])())
    text = json.dumps(out)
    assert launcher.runtime not in text and "AT-" not in text
    assert set(out[0][1]) == {"confidential", "audience", "token"}


def test_attestation_rate_limited(cfg, db, bridge, tg, clock):
    from logbot import web as w
    out, _, _, _ = run(_attest(cfg, db, bridge, tg, clock, ["?nonce=" + "0f" * 16] * (w.ATTEST_PER_MINUTE + 1))())
    assert [s for s, _ in out][-2:] == [200, 429]
