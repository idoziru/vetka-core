"""Проверка initData мини-приложения Telegram (SPEC §5б) — по документации Telegram Web Apps.

Нужны обе подписи из https://core.telegram.org/bots/webapps, одной мало:
1. `hash` — HMAC-SHA256 с ключом `HMAC("WebAppData", токен бота)`, сравнение `hmac.compare_digest`;
2. `signature` — Ed25519 самого Telegram (раздел «Validating data for Third-Party Use»): строка
   `<bot_id>:WebAppData`, затем все поля, кроме `hash` и `signature`, по алфавиту. Закрытый ключ есть только у
   Telegram, поэтому такую подпись нельзя сделать, зная токен бота. `bot_id` — число из токена: данные, подписанные
   для другого бота, не подходят.
Нет `signature` или она неверна — отказ, по одному `hash` вход не открывается. Открытый ключ — production, константой
в коде: ни настройки, ни переменной среды для него нет; ключ тестовой среды Telegram не принимается.

Срок `auth_date` — 24 часа (и не больше минуты из будущего). Чистые функции без HTTP и состояния: HTTP-обработка —
`miniapp`.
LOG-26 этап 1: `init_data_user` отдаёт `user.id` из подписанной initData — по нему `miniapp.MiniAppRouter` выбирает
ящик человека; `check_init_data` — прежняя проверка «только этот id» (вторая защита внутри ящика).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from typing import Callable
from urllib.parse import parse_qsl

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .bots import VOICE

INIT_DATA_TTL = 24 * 3600
FUTURE_SKEW = 60
# «Telegram provides the following Ed25519 public keys for signature verification» — Production (сверено 16.12.2026)
TELEGRAM_PUBLIC_KEY = bytes.fromhex("e7bf03a2fa4602af4580703d88dda5bb59f32ed8b02a56c187fe7d34caed242d")
_SIGNATURE = re.compile(r"[A-Za-z0-9_-]{86}(?:==)?")  # 64 байта в base64url; Telegram присылает без «==»
_BOT_ID = re.compile(r"[0-9]+")
_KEY = re.compile(r"[A-Za-z0-9_]+")
NO_SIGNATURE, BAD_SIGNATURE = "нет signature", "signature не сошлась"  # причины для журнала (`miniapp`)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def check_init_data(raw, token: str, owner_id: int, now: float) -> int | None:
    """Обе подписи и срок initData; вернуть id владельца или None (любая неясность — None)."""
    if not owner_id:
        return None
    uid = init_data_user(raw, token, now)
    return uid if uid == owner_id else None


def init_data_bot(raw, tokens: "str | dict[str, str]", now: float,
                  refused: Callable[[str, str], None] | None = None) -> tuple[int, str] | None:
    """LOG-62: подпись проверяется токеном каждого включённого бота → (`user.id`, бот, из которого открыто). Строка —
    один токен прежнего бота. `refused(бот, причина)` — HMAC верен, а подписи Telegram нет или она не сошлась."""
    for key, token in ({VOICE: tokens} if isinstance(tokens, str) else tokens).items():
        uid = init_data_user(raw, token, now, (lambda why, bot=key: refused(bot, why)) if refused else None)
        if uid is not None:
            return uid, key
    return None


def _signed_by_telegram(data: dict[str, str], signature: str, token: str) -> bool:
    """Подпись Ed25519 самого Telegram под полями `data` (без `hash` и `signature`) для бота с этим токеном."""
    bot_id = token.partition(":")[0]
    if not _SIGNATURE.fullmatch(signature) or not _BOT_ID.fullmatch(bot_id):
        return False
    check = "\n".join([f"{bot_id}:WebAppData", *(f"{k}={v}" for k, v in sorted(data.items()))])
    sig = base64.urlsafe_b64decode(signature[:86] + "==")
    try:
        Ed25519PublicKey.from_public_bytes(TELEGRAM_PUBLIC_KEY).verify(sig, check.encode())
    except InvalidSignature:
        return False
    return True


def init_data_user(raw, token: str, now: float, refused: Callable[[str], None] | None = None) -> int | None:
    """Обе подписи и срок initData; вернуть `user.id` (целое) или None (любая неясность — None). `refused(причина)` —
    только когда HMAC верен, а подписи Telegram нет или она не сошлась: данных initData в причине нет."""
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
        signature = data.pop("signature", "")  # в строку HMAC входит, в строку Ed25519 — нет
        # Подписаны строки `ключ=значение` через перевод строки. Перевод строки в значении или «=» в имени поля дали бы
        # тем же подписанным байтам второе прочтение с другим `user`; у Telegram таких полей нет
        clear = all(_KEY.fullmatch(k) and not _CONTROL.search(v) for k, v in data.items())
        if not clear or not _signed_by_telegram(data, signature, token):
            if refused is not None:
                refused(BAD_SIGNATURE if signature else NO_SIGNATURE)
            return None
        auth = int(data["auth_date"])
        if not now - INIT_DATA_TTL <= auth <= now + FUTURE_SKEW:
            return None
        uid = json.loads(data["user"])["id"]
        return uid if type(uid) is int else None
    except Exception:
        return None
