"""HTTP на 127.0.0.1:8787 (снаружи — Caddy): /health, мини-приложение (/app), Google Диск (/google/start,
/google/callback — LOG-26 этапы 3 и 5, `gdrive.Connect`). MCP и OAuth для ChatGPT удалены (LOG-26 этап 5, решение
12.12): `/mcp`, `/oauth/*` и `/.well-known/*` отвечают 404.

Свой журнал запросов: метод, путь без query, статус, время. Заголовки и query (code и state Google) не пишутся;
тело запроса (initData мини-приложения) — тоже.
"""

from __future__ import annotations

import logging
import time
from typing import Callable

from aiohttp import web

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


def make_app(health: Callable[[], dict], miniapp=None, drive=None) -> web.Application:
    app = web.Application(middlewares=[log_requests], client_max_size=1024 * 1024)

    async def health_handler(_request):
        return web.json_response(health())

    app.router.add_get("/health", health_handler)
    if miniapp is not None:
        miniapp.add_routes(app)
    if drive is not None:
        drive.add_routes(app)
    return app


async def start(app: web.Application, host: str, port: int) -> web.AppRunner:
    runner = web.AppRunner(app, access_log=None)  # журнал aiohttp пишет query — выключен
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    return runner
