"""Расшифровка голоса через API OpenAI (`gpt-transcribe`). С LOG-677 — запасная: первой идёт своя (`asr.py`).

Файл Ogg Opus из Telegram уходит как есть, с именем `.ogg`, без перекодирования (проверено 9.12).
LOG-26 этап 1: файл идёт в multipart открытым, aiohttp читает его кусками — целиком в память он не загружается.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Callable

import aiohttp

from .openai_api import DEFAULT_API, ModelQuota, _error_code, post, quota

MODEL = "gpt-transcribe"


class TranscribeError(Exception):
    pass


class TranscribeQuota(TranscribeError, ModelQuota):
    """Кабинет OpenAI отказал по деньгам (LOG-51, `openai_api.quota`). Для вызывающих — обычная `TranscribeError`."""


class TranscribeTimeout(TranscribeError, TimeoutError):
    """Таймаут запроса. Остаётся `TranscribeError` для вызывающих, а `TimeoutError` нужен телеметрии:
    `usage.status_of` пишет такую строку `usage` со статусом timeout, а не error (LOG-26)."""


class TranscribeEmpty(TranscribeError):
    """Ответ без текста (LOG-677): расшифровкой не считается, голос не стирается."""


async def transcribe(session: aiohttp.ClientSession, api_key: str, path: Path,
                     api: str = DEFAULT_API, on_usage: Callable[[dict | None], None] | None = None) -> str:
    """Файл → текст. `on_usage` (LOG-26) получает `usage` ответа (или None), если API его вернул: строка расхода."""
    if not api_key:
        raise TranscribeError("no OPENAI_API_KEY")
    form = aiohttp.FormData()
    form.add_field("model", MODEL)
    form.add_field("response_format", "json")
    f = await asyncio.to_thread(open, path, "rb")  # до 20 МБ: открытие не держит цикл событий, чтение — кусками
    form.add_field("file", f, filename=path.stem + ".ogg", content_type="audio/ogg")
    try:
        async with post(session, api, "/v1/audio/transcriptions", api_key, 300, data=form) as resp:
            if resp.status != 200:
                if quota(resp.status, await _error_code(resp)):
                    raise TranscribeQuota()
                raise TranscribeError(f"HTTP {resp.status}")
            data = await resp.json(content_type=None)
    except TimeoutError as e:  # и aiohttp.ServerTimeoutError: он же ClientError — ловится раньше общей ветки
        raise TranscribeTimeout(type(e).__name__) from None
    except (aiohttp.ClientError, ValueError) as e:
        raise TranscribeError(type(e).__name__) from None
    finally:
        f.close()
    if on_usage is not None:
        on_usage(data.get("usage") if isinstance(data, dict) else None)
    text = data.get("text")
    if not isinstance(text, str):
        raise TranscribeError("no text in reply")
    return text
