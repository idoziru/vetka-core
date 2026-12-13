"""Сборка веб-приложения на фейках для тестов /health и мини-приложения (LOG-26 этап 5: без MCP и OAuth)."""

from __future__ import annotations

from aiohttp.test_utils import TestClient, TestServer

from logbot.miniapp import MiniApp
from logbot.web import make_app


def build(cfg, db, bridge, tg, clock, miniapp=None):
    """miniapp — фабрика () -> MiniApp; без неё /app не подключается. → (app, None): второе место — бывший Deleter
    (удалён в LOG-40), сигнатура сохранена для тестов."""
    mini: MiniApp | None = miniapp() if miniapp else None
    app = make_app(lambda: {"ok": True, "queue": db.queue_len()}, mini)
    return app, None


async def client_for(app) -> TestClient:
    client = TestClient(TestServer(app))
    await client.start_server()
    return client
