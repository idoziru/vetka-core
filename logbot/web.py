"""HTTP на 127.0.0.1:8787 (снаружи — Caddy): /health, мини-приложение (/app), Google Диск (/google/start,
/google/callback — LOG-26 этапы 3 и 5, `gdrive.Connect`). MCP и OAuth для ChatGPT удалены (LOG-26 этап 5, решение
12.12): `/mcp`, `/oauth/*` и `/.well-known/*` отвечают 404.

Свой журнал запросов: метод, путь без query, статус, время. Заголовки и query (code и state Google) не пишутся;
тело запроса (initData мини-приложения) — тоже.

LOG-26 этап 13: `/attestation?nonce=<16–64 hex>` — проверочный токен аттестации защищённой машины (`tee.verify_token`,
аудитория зашита и из запроса не берётся). Без `VETKA_TEE_SOCKET` (обычный сервер) маршрут честно отвечает
`{"confidential": false}` и в сеть не ходит. Рабочий токен машины и access token этот маршрут не видит.

LOG-76: `/selftest` — итог самопроверки после запуска для deploy.sh (`release.Release.public`): только имена и да/нет.

LOG-38: `/alive` (GET — страница с кнопкой, POST — «Я на связи»; `heirs.Alive`) — ссылка из письма-предупреждения.
"""

from __future__ import annotations

import logging
import os
import re
import time
from typing import Callable

from aiohttp import web

from . import tee

access_log = logging.getLogger("logbot.access")


@web.middleware
async def log_requests(request: web.Request, handler):
    start = time.monotonic()
    status = 500
    try:
        resp = await handler(request)
        status = resp.status
        return resp
    except web.HTTPException as e:
        status = e.status
        raise
    finally:
        access_log.info("%s %s %s %.0fms", request.method, request.path, status, (time.monotonic() - start) * 1000)


NONCE = re.compile(r"^[0-9a-f]{16,64}$")
ATTEST_PER_MINUTE = 30


def attestation_handler(clock=time.monotonic):
    """`/attestation`: только проверочный токен с аудиторией `tee.VERIFY_AUDIENCE`; не чаще 30 раз в минуту."""
    recent: list[float] = []

    async def handler(request: web.Request):
        sock = os.environ.get("VETKA_TEE_SOCKET")
        if not sock:
            return web.json_response({"confidential": False, "detail": "не в защищённой машине"})
        nonce = request.query.get("nonce", "")
        if not NONCE.match(nonce):
            return web.json_response({"error": "nonce: 16–64 строчных hex-знака"}, status=400)
        now = clock()
        recent[:] = [t for t in recent if now - t < 60]
        if len(recent) >= ATTEST_PER_MINUTE:
            return web.json_response({"error": "слишком часто"}, status=429)
        recent.append(now)
        try:
            token = await tee.verify_token(nonce, sock)
        except tee.TeeError as e:
            access_log.error("attestation: %s", e)
            return web.json_response({"confidential": True, "error": "launcher недоступен"}, status=503)
        return web.json_response({"confidential": True, "audience": tee.VERIFY_AUDIENCE, "token": token})

    return handler


def make_app(health: Callable[[], dict], miniapp=None, drive=None, alive=None,
             selftest: Callable[[], dict | None] | None = None) -> web.Application:
    app = web.Application(middlewares=[log_requests], client_max_size=1024 * 1024)

    async def health_handler(_request):
        return web.json_response(health())

    app.router.add_get("/health", health_handler)
    app.router.add_get("/attestation", attestation_handler())
    if selftest is not None:  # LOG-76: имена проверок и да/нет, проверку не запускает; 202 — ещё идёт
        async def selftest_handler(_request):
            got = selftest()
            return web.json_response(got or {}, status=202 if got is None else 200, headers={"Cache-Control": "no-store"})

        app.router.add_get("/selftest", selftest_handler)
    if miniapp is not None:
        miniapp.add_routes(app)
    if drive is not None:
        drive.add_routes(app)
    if alive is not None:  # LOG-38: ссылка «Я на связи» из письма (`heirs.Alive`)
        alive.add_routes(app)
    return app


async def start(app: web.Application, host: str, port: int) -> web.AppRunner:
    runner = web.AppRunner(app, access_log=None)  # журнал aiohttp пишет query — выключен
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    return runner
