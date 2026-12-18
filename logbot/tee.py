"""Защищённая машина Google Confidential Space (LOG-26 этап 13): токены аттестации и доступ к ключевому проекту.

Работает только внутри образа (`boot.py` запускает entrypoint, `VETKA_CONFIDENTIAL=1`); на обычном сервере модуль
не вызывается, кроме `verify_token` из `/attestation`, и то лишь при заданном `VETKA_TEE_SOCKET`.

Два токена аттестации launcher с разной аудиторией:
- рабочий — `sts_token()`: файл, который launcher сам обновляет раз в час (`TOKEN_FILE`, `aud = STS_AUDIENCE`,
  документированный путь для обмена в STS). Его меняет STS на access token федеративного принципала пула, а с ним
  машина читает секреты, расшифровывает ключом KMS и пишет снимки в бакет. Рабочий токен и access token живут
  только в памяти этого модуля: не пишутся в журнал и файлы и не уходят ни в один HTTP-ответ;
- проверочный — `verify_token(nonce)`: отдельный запрос к launcher (Unix-сокет `VETKA_TEE_SOCKET`,
  `POST /v1/token`) с `aud = VERIFY_AUDIENCE`. Его отдаёт `/attestation` любому для проверки отпечатка. Этой
  аудитории нет в списке провайдера пула, поэтому STS такой токен не примет.
Аудитория у каждой функции зашита; общей функции «токен с аудиторией из аргумента» снаружи модуля нет.

Имена ресурсов ключевого проекта выводятся по фиксированным шаблонам из одного `VETKA_KEY_PROJECT` (и его номера
`VETKA_KEY_PROJECT_NUMBER`): пул `vetka-pool`, провайдер `attestation-verifier`, keyring `vetka`, ключи `snapshot`
и `import`, бакет `<проект>-vetka`, а для сумм счёта Google — `<проект>-costs` (LOG-78, только чтение одного файла). Смешать бакет одного проекта и ключи другого через окружение нельзя.

Только aiohttp и cryptography (через `snapshot.py`), без клиентских библиотек Google. Модуль не импортирует
`config` и модули с текстами поведения. В журнал — тип ошибки, имя ресурса и HTTP-код, без значений.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import aiohttp

log = logging.getLogger("logbot.tee")

STS_AUDIENCE = "https://sts.googleapis.com"
VERIFY_AUDIENCE = "https://vetka.invalid/attestation-check"
DEFAULT_SOCKET = "/run/container_launcher/teeserver.sock"
TOKEN_FILE = "/run/container_launcher/attestation_verifier_claims_token"
POOL = "vetka-pool"
PROVIDER = "attestation-verifier"
KEYRING = "vetka"
SNAPSHOT_KEY = "snapshot"
IMPORT_KEY = "import"
IMPORT_KEY_VERSION = "1"
DEFAULT_REGION = "europe-west1"
COSTS_OBJECT = "costs-" + "0" * 12 + ".json"  # LOG-78: `EXPORT DATA` в `costs-*.json`; строка одна, поэтому файл один

# Секрет Secret Manager → переменная окружения. `tunnel-token` получает только cloudflared, не бот.
SECRETS = {
    "telegram-bot-token": "TELEGRAM_BOT_TOKEN",
    "telegram-bot-token-day": "TELEGRAM_BOT_TOKEN_DAY",  # LOG-62: второй бот (@vetka_day_bot), без него работает один
    "openai-api-key": "OPENAI_API_KEY",
    "anthropic-api-key": "ANTHROPIC_API_KEY",
    "keeper-signal-secret": "KEEPER_SIGNAL_SECRET",
    "google-client-id": "GOOGLE_CLIENT_ID",
    "google-client-secret": "GOOGLE_CLIENT_SECRET",
    "tunnel-token": "TUNNEL_TOKEN",
    "resend-api-key": "RESEND_API_KEY",  # LOG-38: письма близким и админам, ключ только на отправку
}

_GRANT = "urn:ietf:params:oauth:grant-type:token-exchange"
_JWT = "urn:ietf:params:oauth:token-type:jwt"
_ACCESS = "urn:ietf:params:oauth:token-type:access_token"
_SCOPE = "https://www.googleapis.com/auth/cloud-platform"


class TeeError(RuntimeError):
    """Сбой launcher, STS или API ключевого проекта. Текст — без значений токенов и секретов. `status` — код HTTP
    отказа Secret Manager (остальные сбои — None)."""

    def __init__(self, text: str, status: int | None = None):
        super().__init__(text)
        self.status = status


class Conflict(TeeError):
    """GCS отказал по `ifGenerationMatch` (412): объект изменил кто-то другой."""


# --- launcher: два токена с зашитой аудиторией ------------------------------------------------------------------

def socket_path() -> str:
    return os.environ.get("VETKA_TEE_SOCKET") or DEFAULT_SOCKET


async def _launcher_token(sock: str, audience: str, nonces: list[str]) -> str:
    body = {"audience": audience, "token_type": "OIDC", "nonces": nonces}
    try:
        async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=sock)) as s:
            async with s.post("http://localhost/v1/token", json=body,
                              timeout=aiohttp.ClientTimeout(total=20)) as r:
                text = await r.text()
                if r.status != 200:
                    raise TeeError(f"launcher token: HTTP {r.status}")
    except (aiohttp.ClientError, OSError, TimeoutError) as e:
        raise TeeError(f"launcher token: {type(e).__name__}") from None
    token = text.strip()
    if token.count(".") != 2:
        raise TeeError("launcher token: not a JWT")
    return token


async def verify_token(nonce: str, sock: str | None = None) -> str:
    """Проверочный токен для `/attestation`: аудитория всегда `VERIFY_AUDIENCE`, nonce клиента — в `eat_nonce`."""
    return await _launcher_token(sock or socket_path(), VERIFY_AUDIENCE, [nonce])


def _aud(token: str) -> str | list | None:
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))).get("aud")
    except (IndexError, ValueError, AttributeError):
        return None


async def sts_token(token_file: str | None = None) -> str:
    """Рабочий токен для обмена в STS — файл launcher с `aud = STS_AUDIENCE`. Наружу модуля не отдаётся."""
    path = token_file or TOKEN_FILE
    try:
        token = (await asyncio.to_thread(Path(path).read_text, encoding="ascii")).strip()
    except (OSError, UnicodeError) as e:
        raise TeeError(f"runtime token: {type(e).__name__}") from None
    aud = _aud(token)
    if aud != STS_AUDIENCE and not (isinstance(aud, list) and STS_AUDIENCE in aud):
        raise TeeError("runtime token: unexpected audience")
    return token


# --- ключевой проект ----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class KeyProject:
    project: str
    number: str
    region: str = DEFAULT_REGION

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "KeyProject":
        env = dict(os.environ if env is None else env)
        project = (env.get("VETKA_KEY_PROJECT") or "").strip()
        number = (env.get("VETKA_KEY_PROJECT_NUMBER") or "").strip()
        if not project or not number.isdigit():
            raise TeeError("нужны VETKA_KEY_PROJECT и VETKA_KEY_PROJECT_NUMBER")
        return cls(project, number, (env.get("VETKA_GCP_REGION") or DEFAULT_REGION).strip())

    @property
    def bucket(self) -> str:
        return f"{self.project}-vetka"

    @property
    def provider(self) -> str:
        return (f"//iam.googleapis.com/projects/{self.number}/locations/global/workloadIdentityPools/{POOL}"
                f"/providers/{PROVIDER}")

    @property
    def costs_bucket(self) -> str:
        """LOG-78: отдельный бакет, в нём только суммы счёта Google по месяцам и сервисам; машина его читает."""
        return f"{self.project}-costs"

    def key(self, name: str) -> str:
        return f"projects/{self.project}/locations/{self.region}/keyRings/{KEYRING}/cryptoKeys/{name}"


@dataclass(frozen=True)
class Endpoints:
    """Адреса API; тесты направляют их на заглушку, в машине — умолчания Google."""
    sts: str = "https://sts.googleapis.com"
    secrets: str = "https://secretmanager.googleapis.com"
    storage: str = "https://storage.googleapis.com"
    kms: str = "https://cloudkms.googleapis.com"


class Google:
    """Secret Manager, GCS и KMS ключевого проекта от имени федеративного принципала пула (по аттестации)."""

    def __init__(self, session: aiohttp.ClientSession, keys: KeyProject, endpoints: Endpoints = Endpoints(),
                 token_file: str | None = None, clock=time.time):
        self.session = session
        self.keys = keys
        self.api = endpoints
        self.token_file = token_file
        self.clock = clock
        self._access = ""
        self._expires = 0.0

    async def _token(self) -> str:
        if self._access and self.clock() < self._expires - 60:
            return self._access
        subject = await sts_token(self.token_file)
        body = {"grantType": _GRANT, "audience": self.keys.provider, "scope": _SCOPE,
                "requestedTokenType": _ACCESS, "subjectToken": subject, "subjectTokenType": _JWT}
        status, data = await self._json("POST", f"{self.api.sts}/v1/token", "sts", json=body, auth=False)
        if status != 200 or not isinstance(data, dict) or not data.get("access_token"):
            raise TeeError(f"sts: HTTP {status}")
        self._access = data["access_token"]
        self._expires = self.clock() + float(data.get("expires_in") or 3600)
        return self._access

    async def _request(self, method: str, url: str, what: str, auth: bool = True, **kw):
        headers = dict(kw.pop("headers", {}))
        if auth:
            headers["Authorization"] = f"Bearer {await self._token()}"
        try:
            async with self.session.request(method, url, headers=headers, timeout=aiohttp.ClientTimeout(total=120),
                                            **kw) as r:
                return r.status, dict(r.headers), await r.read()
        except (aiohttp.ClientError, OSError, TimeoutError) as e:
            raise TeeError(f"{what}: {type(e).__name__}") from None

    async def _json(self, method: str, url: str, what: str, auth: bool = True, **kw):
        status, _, raw = await self._request(method, url, what, auth=auth, **kw)
        try:
            return status, json.loads(raw) if raw else None
        except ValueError:
            return status, None

    # Secret Manager
    async def secret(self, name: str) -> str | None:
        """Последняя версия секрета; нет секрета или версий — None."""
        url = f"{self.api.secrets}/v1/projects/{self.keys.project}/secrets/{name}/versions/latest:access"
        status, data = await self._json("GET", url, f"secret {name}")
        if status in (404, 400) or (status == 200 and not data):
            return None
        if status != 200:
            raise TeeError(f"secret {name}: HTTP {status}", status)
        try:
            return base64.b64decode(data["payload"]["data"]).decode("utf-8")
        except (KeyError, TypeError, ValueError):
            raise TeeError(f"secret {name}: bad payload") from None

    # Cloud Storage
    def _obj(self, name: str) -> str:
        return f"{self.api.storage}/storage/v1/b/{self.keys.bucket}/o/{quote(name, safe='')}"

    async def get(self, name: str) -> tuple[bytes, int] | None:
        """Объект и его generation; нет объекта — None."""
        status, headers, raw = await self._request("GET", self._obj(name), f"gcs get {name}", params={"alt": "media"})
        if status == 404:
            return None
        if status != 200:
            raise TeeError(f"gcs get {name}: HTTP {status}")
        return raw, int(headers.get("x-goog-generation") or headers.get("X-Goog-Generation") or 0)

    async def costs(self) -> bytes | None:
        """LOG-78: файл с суммами счёта Google (`deploy/gcp/billing-export.sh`); выгрузка не настроена — None."""
        url = f"{self.api.storage}/storage/v1/b/{self.keys.costs_bucket}/o/{COSTS_OBJECT}"
        status, _, raw = await self._request("GET", url, "gcs get costs", params={"alt": "media"})
        if status == 404:
            return None
        if status != 200:
            raise TeeError(f"gcs get costs: HTTP {status}")
        return raw

    async def put(self, name: str, data: bytes, if_generation: int | None = None) -> int:
        """Запись объекта; `if_generation=0` — только если объекта нет. 412 — `Conflict`. → новая generation."""
        params = {"uploadType": "media", "name": name}
        if if_generation is not None:
            params["ifGenerationMatch"] = str(if_generation)
        url = f"{self.api.storage}/upload/storage/v1/b/{self.keys.bucket}/o"
        status, data_ = await self._json("POST", url, f"gcs put {name}", params=params, data=data,
                                         headers={"Content-Type": "application/octet-stream"})
        if status == 412:
            raise Conflict(f"gcs put {name}: HTTP 412")
        if status != 200 or not isinstance(data_, dict):
            raise TeeError(f"gcs put {name}: HTTP {status}")
        return int(data_.get("generation") or 0)

    async def delete(self, name: str) -> None:
        status, _, _ = await self._request("DELETE", self._obj(name), f"gcs delete {name}")
        if status not in (200, 204, 404):
            raise TeeError(f"gcs delete {name}: HTTP {status}")

    async def list(self, prefix: str) -> list[str]:
        out: list[str] = []
        token = ""
        while True:
            params = {"prefix": prefix, "fields": "items(name),nextPageToken"}
            if token:
                params["pageToken"] = token
            status, data = await self._json("GET", f"{self.api.storage}/storage/v1/b/{self.keys.bucket}/o",
                                            f"gcs list {prefix}", params=params)
            if status != 200 or not isinstance(data, dict):
                raise TeeError(f"gcs list {prefix}: HTTP {status}")
            out += [i["name"] for i in data.get("items") or []]
            token = data.get("nextPageToken") or ""
            if not token:
                return sorted(out)

    # Cloud KMS
    async def _kms(self, path: str, field: str, value: bytes, out: str, what: str) -> bytes:
        body = {field: base64.b64encode(value).decode()}
        status, data = await self._json("POST", f"{self.api.kms}/v1/{path}", what, json=body)
        if status != 200 or not isinstance(data, dict) or out not in data:
            raise TeeError(f"{what}: HTTP {status}")
        return base64.b64decode(data[out])

    async def wrap(self, dek: bytes) -> bytes:
        return await self._kms(self.keys.key(SNAPSHOT_KEY) + ":encrypt", "plaintext", dek, "ciphertext",
                               "kms encrypt")

    async def unwrap(self, wrapped: bytes) -> bytes:
        return await self._kms(self.keys.key(SNAPSHOT_KEY) + ":decrypt", "ciphertext", wrapped, "plaintext",
                               "kms decrypt")

    async def unwrap_import(self, wrapped: bytes) -> bytes:
        path = f"{self.keys.key(IMPORT_KEY)}/cryptoKeyVersions/{IMPORT_KEY_VERSION}:asymmetricDecrypt"
        return await self._kms(path, "ciphertext", wrapped, "plaintext", "kms asymmetricDecrypt")
