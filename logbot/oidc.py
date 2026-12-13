"""Вход в веб-админку через Google (LOG-41): OpenID Connect, authorization code flow с PKCE.

Клиент OAuth — тот же, что у Диска (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`), scope только `openid email`
(несекретные области: проверка приложения Google для них не нужна). Redirect URI — `Config.admin_google_redirect`
(`https://<ADMIN_HOST>/login/google/callback`), его нужно добавить к клиенту в Google Cloud (README).

Поток (`admin.py` держит cookie и решает, кого пускать; здесь — только Google):
1. `auth_url(state, nonce, challenge)` — экран Google: `response_type=code`, `scope=openid email`, `state`, `nonce`,
   `code_challenge` (S256), `prompt=select_account`;
2. `exchange(code, verifier)` меняет `code` на токены на `google_token_url` (с `client_secret` и `code_verifier`) и
   отдаёт `id_token`; access-токен не нужен и нигде не хранится;
3. `verify(id_token, nonce)` проверяет id_token сам, без сторонних библиотек JWT: только `RS256`, подпись — ключом
   из JWKS Google (`google_jwks_url`, кэш по `Cache-Control: max-age`, неизвестный `kid` или истёкший срок — обновление, не чаще
   раза в `JWKS_MIN_REFRESH` с; Google не отвечает — прежние ключи ещё `JWKS_STALE_MAX` (сутки) после срока, дальше
   отказ), `aud` — наш client id (при списке — ещё `azp`), `iss` — из `ISSUERS`, `exp` и `iat`
   с допуском `SKEW`, `nonce` — тот, что лежит в cookie браузера, `email_verified` — истина. Итог — почта в нижнем
   регистре.

Любой отказ — `LoginError` с кодом причины (`exchange`, `bad_token`, `aud`, `iss`, `expired`, `nonce`, `unverified`);
код идёт в журнал админки, а токены, `code`, почта и тела ответов Google — никуда: ни в журнал процесса, ни в текст
исключения, ни на страницу.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import math
import re
import time
from typing import Awaitable, Callable
from urllib.parse import urlencode

import aiohttp
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicNumbers

log = logging.getLogger(__name__)

SCOPE = "openid email"
ISSUERS = frozenset({"https://accounts.google.com", "accounts.google.com"})
SKEW = 120  # с: допуск часов для exp и iat
JWKS_TTL = 3600  # с: срок кэша ключей без Cache-Control
JWKS_TTL_RANGE = (300, 86400)
JWKS_MIN_REFRESH = 60.0  # с: перезапрос ключей (неизвестный kid, срок, сбой Google) — не чаще раза в минуту
JWKS_STALE_MAX = 86400.0  # с: сколько после срока кэша ещё принимать прежние ключи, если Google не отвечает
TIMEOUT = 15.0
TOKEN_MAX = 16 * 1024  # знаков: длиннее id_token Google не бывает
_MAX_AGE = re.compile(r"max-age=(\d+)")

# (метод, адрес, form-данные или None) → (статус, JSON-объект или {}, заголовки)
Fetch = Callable[[str, str, dict | None], Awaitable[tuple[int, dict, dict]]]


class LoginError(Exception):
    """Отказ во входе; `reason` — короткий код для журнала админки (`journal.OBJ`)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    if not isinstance(text, str) or not re.fullmatch(r"[A-Za-z0-9_\-]*", text):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def challenge(verifier: str) -> str:
    """PKCE S256: base64url(sha256(verifier)) без `=`."""
    return _b64(hashlib.sha256(verifier.encode()).digest())


def session_fetch(session: aiohttp.ClientSession) -> Fetch:
    """`Fetch` поверх общей aiohttp-сессии процесса. Сеть и таймаут — `LoginError("exchange")` без адреса и тела."""
    async def fetch(method: str, url: str, data: dict | None) -> tuple[int, dict, dict]:
        try:
            async with session.request(method, url, data=data, allow_redirects=False,
                                       timeout=aiohttp.ClientTimeout(total=TIMEOUT)) as resp:
                status, headers, raw = resp.status, dict(resp.headers), await resp.read()
        except (aiohttp.ClientError, TimeoutError) as e:
            log.warning("oidc: %s %s", method, type(e).__name__)
            raise LoginError("exchange") from None
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {}
        return status, body if isinstance(body, dict) else {}, headers
    return fetch


class Jwks:
    """Открытые ключи Google по `kid` с кэшем. Ключи — только RSA для подписи (`use` пусто или `sig`, `alg` пусто
    или `RS256`)."""

    def __init__(self, fetch: Fetch, url: str, clock: Callable[[], float] = time.time):
        self.fetch, self.url, self.clock = fetch, url, clock
        self._keys: dict[str, object] = {}
        self._until = 0.0
        self._fetched_at: float | None = None
        self._lock = asyncio.Lock()

    async def key(self, kid: str):
        """Ключ по `kid` или None. Устарели ключи или `kid` неизвестен — перезапрос, но не чаще раза в
        `JWKS_MIN_REFRESH` с (и при сбоях Google). Не обновились — устаревшие ключи действуют ещё не больше
        `JWKS_STALE_MAX` с после срока, дальше — None (вход закрыт, пока Google не ответит)."""
        now = self.clock()
        if kid in self._keys and now < self._until:
            return self._keys[kid]
        async with self._lock:
            now = self.clock()
            if ((now >= self._until or kid not in self._keys)
                    and (self._fetched_at is None or now - self._fetched_at >= JWKS_MIN_REFRESH)):
                await self._refresh(now)
            if now >= self._until + JWKS_STALE_MAX:
                return None
        return self._keys.get(kid)

    async def _refresh(self, now: float) -> None:
        self._fetched_at = now
        status, body, headers = await self.fetch("GET", self.url, None)
        if status != 200 or not isinstance(body.get("keys"), list):
            log.warning("oidc: jwks HTTP %s", status)
            return
        keys = {}
        for k in body["keys"]:
            try:
                if (not isinstance(k, dict) or k.get("kty") != "RSA" or k.get("use", "sig") != "sig"
                        or k.get("alg", "RS256") != "RS256" or not isinstance(k.get("kid"), str)):
                    continue
                n = int.from_bytes(_unb64(k["n"]), "big")
                e = int.from_bytes(_unb64(k["e"]), "big")
                keys[k["kid"]] = RSAPublicNumbers(e, n).public_key()
            except (KeyError, TypeError, ValueError):
                continue
        ttl = JWKS_TTL
        ages = _MAX_AGE.findall(str({k.lower(): v for k, v in headers.items()}.get("cache-control", "")))
        if ages:
            ttl = min(max(int(ages[0]), JWKS_TTL_RANGE[0]), JWKS_TTL_RANGE[1])
        self._keys, self._until = keys, now + ttl


class GoogleLogin:
    """Вход через Google для админки: адрес экрана Google, обмен `code` и проверка id_token."""

    def __init__(self, cfg, fetch: Fetch, clock: Callable[[], float] = time.time):
        self.client_id = cfg.google_client_id
        self.client_secret = cfg.google_client_secret
        self.redirect = cfg.admin_google_redirect
        self.auth_endpoint = cfg.google_auth_url
        self.token_endpoint = cfg.google_token_url
        self.fetch = fetch
        self.clock = clock
        self.jwks = Jwks(fetch, cfg.google_jwks_url, clock)

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def auth_url(self, state: str, nonce: str, code_challenge: str) -> str:
        return self.auth_endpoint + "?" + urlencode({
            "client_id": self.client_id, "redirect_uri": self.redirect, "response_type": "code", "scope": SCOPE,
            "state": state, "nonce": nonce, "code_challenge": code_challenge, "code_challenge_method": "S256",
            "prompt": "select_account"})

    async def exchange(self, code: str, verifier: str) -> str:
        """`code` → id_token. Не 200 или нет id_token — `LoginError("exchange")`."""
        status, body, _ = await self.fetch("POST", self.token_endpoint, {
            "grant_type": "authorization_code", "code": code, "client_id": self.client_id,
            "client_secret": self.client_secret, "redirect_uri": self.redirect, "code_verifier": verifier})
        token = body.get("id_token")
        if status != 200 or not isinstance(token, str) or not token:
            log.info("oidc: exchange HTTP %s", status)
            raise LoginError("exchange")
        return token

    async def verify(self, token: str, nonce: str) -> str:
        """id_token → почта (нижний регистр). Отказ — `LoginError` с причиной."""
        try:
            if not isinstance(token, str) or len(token) > TOKEN_MAX:
                raise ValueError("bad token")
            head_s, body_s, sig_s = token.split(".")
            header = json.loads(_unb64(head_s))
            claims = json.loads(_unb64(body_s))
            sig = _unb64(sig_s)
        except (ValueError, RecursionError):  # в том числе UnicodeDecodeError и глубокая вложенность JSON
            raise LoginError("bad_token") from None
        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise LoginError("bad_token")
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise LoginError("bad_token")  # `none`, HS256 и прочее — отказ до поиска ключа
        key = await self.jwks.key(header["kid"])
        if key is None:
            raise LoginError("bad_token")
        try:
            key.verify(sig, f"{head_s}.{body_s}".encode(), padding.PKCS1v15(), hashes.SHA256())
        except InvalidSignature:
            raise LoginError("bad_token") from None
        if claims.get("iss") not in ISSUERS:
            raise LoginError("iss")
        aud = claims.get("aud")
        if isinstance(aud, list):
            if self.client_id not in aud or (len(aud) > 1 and claims.get("azp") != self.client_id):
                raise LoginError("aud")
        elif aud != self.client_id:
            raise LoginError("aud")
        now = self.clock()
        exp, iat = claims.get("exp"), claims.get("iat")
        try:
            if (not isinstance(exp, (int, float)) or isinstance(exp, bool) or not isinstance(iat, (int, float))
                    or isinstance(iat, bool) or not math.isfinite(exp) or not math.isfinite(iat)):
                raise ValueError("bad time")
        except (ValueError, OverflowError):  # NaN, Infinity и целые вне float
            raise LoginError("bad_token") from None
        if now > exp + SKEW or iat > now + SKEW:
            raise LoginError("expired")
        got = claims.get("nonce")
        if not isinstance(got, str) or not nonce or not hmac.compare_digest(got.encode(), nonce.encode()):
            raise LoginError("nonce")
        if claims.get("email_verified") not in (True, "true"):
            raise LoginError("unverified")
        email = claims.get("email")
        if not isinstance(email, str) or "@" not in email:
            raise LoginError("unverified")
        return email.strip().lower()
