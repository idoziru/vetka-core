"""Проверка initData мини-приложения Telegram (SPEC §5б) — по документации Telegram Web Apps.

HMAC-SHA256 с ключом `HMAC("WebAppData", токен бота)`, сравнение `hmac.compare_digest`, срок `auth_date`
24 часа (и не больше минуты из будущего). Чистые функции без HTTP и состояния: HTTP-обработка — `miniapp`.
LOG-26 этап 1: `init_data_user` отдаёт `user.id` из подписанной initData — по нему `miniapp.MiniAppRouter` выбирает
ящик человека; `check_init_data` — прежняя проверка «только этот id» (вторая защита внутри ящика).
"""

from __future__ import annotations

import hashlib
import hmac
import json
from urllib.parse import parse_qsl

from .bots import VOICE

INIT_DATA_TTL = 24 * 3600
FUTURE_SKEW = 60


def check_init_data(raw, token: str, owner_id: int, now: float) -> int | None:
    """Подпись и срок initData; вернуть id владельца или None (любая неясность — None)."""
    if not owner_id:
        return None
    uid = init_data_user(raw, token, now)
    return uid if uid == owner_id else None


def init_data_bot(raw, tokens: "str | dict[str, str]", now: float) -> tuple[int, str] | None:
    """LOG-62: подпись проверяется токеном каждого включённого бота → (`user.id`, бот, из которого открыто). Строка —
    один токен прежнего бота."""
    for key, token in ({VOICE: tokens} if isinstance(tokens, str) else tokens).items():
        uid = init_data_user(raw, token, now)
        if uid is not None:
            return uid, key
    return None


def init_data_user(raw, token: str, now: float) -> int | None:
    """Подпись и срок initData; вернуть `user.id` (целое) или None (любая неясность — None)."""
    try:
        if not isinstance(raw, str) or not raw or not token:
            return None
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True)
        data = dict(pairs)
        if len(data) != len(pairs):
            return None  # повтор ключа
        got = data.pop("hash", "")
        if not got:
            return None
        check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
        secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
        want = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(want.encode(), got.encode()):
            return None
        auth = int(data["auth_date"])
        if not now - INIT_DATA_TTL <= auth <= now + FUTURE_SKEW:
            return None
        uid = json.loads(data["user"])["id"]
        return uid if type(uid) is int else None
    except Exception:
        return None
