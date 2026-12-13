"""Подставной Google для входа в админку (LOG-41): token endpoint и JWKS в памяти, ключ RSA создаётся на месте.

Сети нет: `FakeOidc.fetch` подменяет HTTP у `oidc.GoogleLogin`. Endpoint токена проверяет то же, что Google: код
одноразовый, client id и секрет, redirect URI и PKCE (`sha256(code_verifier)` = `code_challenge` с экрана входа).
"""

from __future__ import annotations

import base64
import hashlib
import itertools
import json
from urllib.parse import parse_qs, urlsplit

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

CLIENT_ID = "test-client.apps.example"
CLIENT_SECRET = "test-client-secret"
AUTH_URL = "https://accounts.test/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.test/token"
JWKS_URL = "https://oauth2.test/oauth2/v3/certs"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def new_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


class FakeOidc:
    def __init__(self, clock):
        self.clock = clock
        self.key, self.kid = new_key(), "kid-1"
        self.published = {self.kid: self.key}  # что отдаёт JWKS
        self._n = itertools.count(1)
        self.codes: dict[str, dict] = {}  # код → {claims, challenge, redirect, header, key}
        self.token_calls: list[dict] = []
        self.jwks_calls = 0
        self.token_status = 200
        self.jwks_status = 200  # 5xx — Google не отдаёт ключи

    # --- подпись -----------------------------------------------------------------------------------------------
    def sign(self, claims: dict, key=None, header: dict | None = None) -> str:
        head = header if header is not None else {"alg": "RS256", "kid": self.kid, "typ": "JWT"}
        signing = b64(json.dumps(head).encode()) + "." + b64(json.dumps(claims).encode())
        sig = (key or self.key).sign(signing.encode(), padding.PKCS1v15(), hashes.SHA256())
        return signing + "." + b64(sig)

    def claims(self, auth: dict, email: str, **over) -> dict:
        now = int(self.clock())
        out = {"iss": "https://accounts.google.com", "aud": auth.get("client_id", CLIENT_ID), "azp": CLIENT_ID,
               "sub": "1000" + str(next(self._n)), "email": email, "email_verified": True,
               "nonce": auth.get("nonce", ""), "iat": now, "exp": now + 3600}
        out.update(over)
        return {k: v for k, v in out.items() if v is not ...}

    def issue(self, auth: dict, email: str, *, key=None, header: dict | None = None, token: str | None = None,
              **over) -> str:
        """Человек прошёл экран Google с параметрами `auth` → код. `over` — подмена полей id_token (`...` — убрать
        поле), `key`/`header` — чужой ключ или заголовок, `token` — готовая строка вместо id_token."""
        code = f"code-{next(self._n)}"
        self.codes[code] = {"token": token or self.sign(self.claims(auth, email, **over), key, header),
                            "challenge": auth.get("code_challenge"), "redirect": auth.get("redirect_uri")}
        return code

    # --- HTTP ---------------------------------------------------------------------------------------------------
    def jwk(self, kid: str, key) -> dict:
        nums = key.public_key().public_numbers()
        return {"kty": "RSA", "alg": "RS256", "use": "sig", "kid": kid,
                "n": b64(nums.n.to_bytes((nums.n.bit_length() + 7) // 8, "big")),
                "e": b64(nums.e.to_bytes((nums.e.bit_length() + 7) // 8, "big"))}

    async def fetch(self, method: str, url: str, data: dict | None):
        if method == "GET" and url == JWKS_URL:
            self.jwks_calls += 1
            if self.jwks_status != 200:
                return self.jwks_status, {}, {}
            return 200, {"keys": [self.jwk(k, v) for k, v in self.published.items()]}, \
                {"Cache-Control": "public, max-age=19000, must-revalidate"}
        if method == "POST" and url == TOKEN_URL:
            self.token_calls.append(dict(data or {}))
            if self.token_status != 200:
                return self.token_status, {"error": "server_error"}, {}
            got = self.codes.pop((data or {}).get("code", ""), None)  # код одноразовый
            verifier = (data or {}).get("code_verifier", "")
            if (got is None or data.get("grant_type") != "authorization_code" or data.get("client_id") != CLIENT_ID
                    or data.get("client_secret") != CLIENT_SECRET or data.get("redirect_uri") != got["redirect"]
                    or b64(hashlib.sha256(verifier.encode()).digest()) != got["challenge"]):
                return 400, {"error": "invalid_grant"}, {}
            return 200, {"access_token": "at-x", "id_token": got["token"], "token_type": "Bearer"}, {}
        return 404, {}, {}
