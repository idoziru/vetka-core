"""Проверка входа через Telegram Login Widget (LOG-26 этап 8, веб-админка) — по документации Telegram.

Отличие от initData мини-приложения (`initdata.py`): секрет — `SHA256(токен бота)`, а не `HMAC("WebAppData", токен)`.
`data_check_string` — все поля, кроме `hash`, в виде `key=value`, по алфавиту, через `\\n`; подпись — hex
HMAC-SHA256. Сравнение `hmac.compare_digest`. Срок `auth_date` — `LOGIN_TTL` (10 минут, и не больше минуты из
будущего): Login Widget подписывает каждый вход заново, длинный срок открывал бы повтор перехваченных полей.
Повтор ключа, не скаляр в значении, нет `hash`, не целый `id` — отказ. Чистая функция без HTTP и состояния:
кто владелец, решает вызывающий (`admin.py` сверяет id с `control.owner_uid()`).
"""

from __future__ import annotations

import hashlib
import hmac

LOGIN_TTL = 600
FUTURE_SKEW = 60


def _str(value) -> str | None:
    """Значение поля как его подписал Telegram: строки как есть, целые — десятичной записью; прочее — None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    return value if isinstance(value, str) else None


def check_login(fields, token: str, now: float) -> int | None:
    """Подпись и срок полей Login Widget → `id` (целое) или None (любая неясность — None).

    `fields` — список пар (ключ, значение) из JSON (повтор ключа виден только в парах) или словарь."""
    try:
        if not token:
            return None
        pairs = list(fields.items()) if isinstance(fields, dict) else list(fields)
        data: dict[str, str] = {}
        for key, value in pairs:
            text = _str(value)
            if not isinstance(key, str) or text is None or key in data:
                return None  # не скаляр или повтор ключа
            data[key] = text
        got = data.pop("hash", "")
        if not got:
            return None
        check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
        secret = hashlib.sha256(token.encode()).digest()
        want = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(want.encode(), got.encode()):
            return None
        auth = int(data["auth_date"])
        if not now - LOGIN_TTL <= auth <= now + FUTURE_SKEW:
            return None
        return _uid(data.get("id"))
    except Exception:
        return None


def _uid(raw: str | None) -> int | None:
    """`id` из подписанных полей: только десятичное целое без знака и пробелов."""
    if raw is None or not raw.isdigit() or not raw.isascii():
        return None
    return int(raw)
