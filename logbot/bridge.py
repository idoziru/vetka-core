"""Клиент моста Apps Script (apps-script/Code.gs).

POST JSON на BRIDGE_URL с `secret` в теле (doPost не видит заголовков).
Google отвечает 302 на googleusercontent.com, aiohttp переходит туда GET-запросом.
Адрес моста и тела запросов не логируются.

LOG-26 этап 1: `put_file` собирает тело потоком — тот же JSON, что `call("put_file", base64=…)`, но base64 считается
кусками файла (кратно 3 байтам, склейка без «=» в середине) прямо при отправке, с явным `Content-Length` (без
chunked). Целого файла и целого base64 в памяти нет; Code.gs не меняется. Редирект 302 и разбор ответа — те же.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path

import aiohttp

# trash_entry ждёт блокировку моста и обходит вложения дня; list_dir считает md5 текстов папки (LOG-26 этап 5)
LONG_OPS = {"put_file", "read_range", "changed", "last_entry", "trash_entry", "list_dir", "read_file"}
PUT_FILE_CHUNK = 3 * 16384  # байт файла на кусок тела put_file: кратно 3


class BridgeError(Exception):
    """Мост недоступен или ответил ошибкой. Текст без адреса и секрета."""


class Bridge:
    def __init__(self, session: aiohttp.ClientSession, url: str, secret: str):
        self.session = session
        self.url = url
        self.secret = secret

    @property
    def configured(self) -> bool:
        return bool(self.url and self.secret)

    async def call(self, op: str, **params) -> dict:
        if not self.configured:
            raise BridgeError("bridge not configured")
        body = json.dumps({"secret": self.secret, "op": op, **params}, ensure_ascii=False)
        return await self._post(op, body.encode(), {})

    async def put_file(self, path: str, mime: str, local: Path) -> dict:
        """Файл `local` на Диск (`op: put_file`) потоковым телом. Нет файла — `FileNotFoundError` наружу (до запроса)."""
        if not self.configured:
            raise BridgeError("bridge not configured")
        head = json.dumps({"secret": self.secret, "op": "put_file", "path": path, "mime": mime}, ensure_ascii=False)
        prefix, suffix = (head[:-1] + ', "base64": "').encode(), b'"}'
        f = await asyncio.to_thread(open, local, "rb")
        try:
            size = os.fstat(f.fileno()).st_size
            length = len(prefix) + 4 * ((size + 2) // 3) + len(suffix)

            async def body():
                yield prefix
                while chunk := await asyncio.to_thread(f.read, PUT_FILE_CHUNK):
                    yield base64.b64encode(chunk)
                yield suffix

            return await self._post("put_file", body(), {"Content-Length": str(length)})
        finally:
            f.close()

    async def _post(self, op: str, data, headers: dict) -> dict:
        # put_file с голосом 20 МБ (предел Telegram) шёл через мост 102 с (проверено 9.12) — нужен запас
        timeout = aiohttp.ClientTimeout(total=300 if op in LONG_OPS else 30)
        try:
            async with self.session.post(
                self.url, data=data, timeout=timeout,
                headers={"Content-Type": "application/json", **headers}, allow_redirects=True,
            ) as resp:
                raw = await resp.text()
                status = resp.status
        except (aiohttp.ClientError, TimeoutError) as e:
            raise BridgeError(f"{op}: {type(e).__name__}") from None
        return self._reply(op, status, raw)

    @staticmethod
    def _reply(op: str, status: int, raw: str) -> dict:
        if status != 200:
            raise BridgeError(f"{op}: HTTP {status}")
        try:
            data = json.loads(raw)
        except ValueError:
            raise BridgeError(f"{op}: not JSON") from None
        if not isinstance(data, dict) or not data.get("ok"):
            err = data.get("error") if isinstance(data, dict) else "bad reply"
            raise BridgeError(f"{op}: {str(err)[:200]}")
        return data
