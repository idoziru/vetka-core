"""Сборка веб-приложения на фейках для тестов /health и мини-приложения (LOG-26 этап 5: без MCP и OAuth)."""

from __future__ import annotations

from aiohttp.test_utils import TestClient, TestServer

from logbot.delete import Deleter
from logbot.miniapp import MiniApp
from logbot.search import Search
from logbot.web import make_app


def build(cfg, db, bridge, tg, clock, miniapp=None):
    """miniapp — фабрика (deleter) -> MiniApp; без неё /app не подключается. → (app, deleter)."""
    deleter = Deleter(db, bridge, Search(db), tg, cfg.owner_id, cfg.media_dir, clock)
    mini: MiniApp | None = miniapp(deleter) if miniapp else None
    app = make_app(lambda: {"ok": True, "queue": db.queue_len(), "last_sync_age_s": None}, mini)
    return app, deleter


async def client_for(app) -> TestClient:
    client = TestClient(TestServer(app))
    await client.start_server()
    return client
