"""Заглушки защищённой машины для тестов LOG-26 этапа 13: launcher на Unix-сокете, Google (STS, Secret Manager,
Cloud Storage, KMS) на aiohttp и хранилище в памяти для снимков и супервизора.

Фейковый STS повторяет правило Google: токен аттестации меняется на access token, только если его `aud` есть в
списке разрешённых аудиторий провайдера (`allowed`), иначе — 400 `invalid_grant`. Токены launcher — JWT без
подписи с `aud` и `eat_nonce`: подпись здесь не нужна, проверяется только аудитория.
"""

from __future__ import annotations

import base64
import itertools
import json
import os
import tempfile
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from logbot import tee

_RSA = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUBLIC_PEM = _RSA.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def make_jwt(claims: dict) -> str:
    return ".".join((_b64(b'{"alg":"none"}'), _b64(json.dumps(claims).encode()), _b64(b"sig")))


def claims_of(token: str) -> dict:
    part = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


def sock_dir() -> str:
    """Короткий каталог для Unix-сокета: у macOS предел длины пути ~104 байта."""
    return tempfile.mkdtemp(prefix="vt", dir="/tmp" if os.path.isdir("/tmp") else None)


class FakeLauncher:
    """Сокет `POST /v1/token` (проверочный токен) и файл рабочего токена с `aud` STS, как у настоящего launcher."""

    def __init__(self):
        self.requests: list[dict] = []
        self.status = 200
        self.runner: web.AppRunner | None = None
        d = Path(sock_dir())
        self.path = str(d / "tee.sock")
        self.token_file = str(d / "attestation_verifier_claims_token")
        self.runtime = make_jwt({"aud": tee.STS_AUDIENCE, "swname": "CONFIDENTIAL_SPACE", "kind": "runtime"})
        Path(self.token_file).write_text(self.runtime)

    async def token(self, request: web.Request):
        body = await request.json()
        self.requests.append(body)
        if self.status != 200:
            return web.Response(status=self.status, text="fail")
        n = len(self.requests)
        return web.Response(text=make_jwt({"aud": body["audience"], "eat_nonce": body.get("nonces") or [],
                                           "swname": "CONFIDENTIAL_SPACE", "n": n}))

    async def start(self) -> str:
        app = web.Application()
        app.router.add_post("/v1/token", self.token)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        await web.UnixSite(self.runner, self.path).start()
        return self.path

    async def close(self) -> None:
        if self.runner is not None:
            await self.runner.cleanup()


class FakeCloud:
    """STS, Secret Manager, GCS (с generation и `ifGenerationMatch`) и KMS одного ключевого проекта."""

    def __init__(self, keys: tee.KeyProject):
        self.keys = keys
        self.allowed = [tee.STS_AUDIENCE]  # allowed-audiences провайдера пула
        self.secrets: dict[str, str] = {}
        self.objects: dict[str, tuple[bytes, int]] = {}
        self.costs: bytes | None = None  # LOG-78: файл с суммами счёта в отдельном бакете
        self._gen = itertools.count(1)
        self._at = itertools.count(1)
        self.access: set[str] = set()
        self.exchanges: list[dict] = []  # {aud, ok}
        self.requests: list[str] = []
        self.secret_status = 200
        self._kms = AESGCM(AESGCM.generate_key(256))
        self.server: TestServer | None = None

    # --- запуск ---
    def app(self) -> web.Application:
        app = web.Application(client_max_size=256 * 1024 * 1024)
        app.router.add_post("/v1/token", self.sts)
        app.router.add_get("/v1/projects/{p}/secrets/{rest:.+}", self.secret)
        app.router.add_get("/storage/v1/b/{b}/o", self.list)
        app.router.add_get("/storage/v1/b/{b}/o/{name:.+}", self.get)
        app.router.add_delete("/storage/v1/b/{b}/o/{name:.+}", self.delete)
        app.router.add_post("/upload/storage/v1/b/{b}/o", self.put)
        app.router.add_post("/v1/{path:.+}", self.kms)
        return app

    async def start(self) -> tee.Endpoints:
        self.server = TestServer(self.app())
        await self.server.start_server()
        base = str(self.server.make_url("")).rstrip("/")
        return tee.Endpoints(sts=base, secrets=base, storage=base, kms=base)

    async def close(self) -> None:
        if self.server is not None:
            await self.server.close()

    def _authed(self, request: web.Request) -> bool:
        self.requests.append(request.path)
        auth = request.headers.get("Authorization", "")
        return auth.startswith("Bearer ") and auth[7:] in self.access

    # --- STS ---
    async def sts(self, request: web.Request):
        body = await request.json()
        aud = claims_of(body["subjectToken"]).get("aud")
        ok = (aud in self.allowed and body.get("audience") == self.keys.provider
              and body.get("subjectTokenType") == "urn:ietf:params:oauth:token-type:jwt")
        self.exchanges.append({"aud": aud, "ok": ok})
        if not ok:
            return web.json_response({"error": "invalid_grant", "error_description": "audience mismatch"}, status=400)
        at = f"AT-{next(self._at)}"
        self.access.add(at)
        return web.json_response({"access_token": at, "expires_in": 3600, "token_type": "Bearer"})

    # --- Secret Manager ---
    async def secret(self, request: web.Request):
        if not self._authed(request):
            return web.json_response({}, status=401)
        if self.secret_status != 200:
            return web.json_response({}, status=self.secret_status)
        name = request.match_info["rest"].split("/")[0]
        if request.match_info["p"] != self.keys.project or name not in self.secrets:
            return web.json_response({}, status=404)
        data = base64.b64encode(self.secrets[name].encode()).decode()
        return web.json_response({"name": name, "payload": {"data": data}})

    # --- GCS ---
    def _bucket_ok(self, request) -> bool:
        return request.match_info["b"] == self.keys.bucket

    async def get(self, request: web.Request):
        if self._authed(request) and (request.match_info["b"], request.match_info["name"]) == (self.keys.costs_bucket, tee.COSTS_OBJECT):
            return web.Response(status=404) if self.costs is None else web.Response(body=self.costs)
        if not self._authed(request) or not self._bucket_ok(request):
            return web.json_response({}, status=403)
        got = self.objects.get(request.match_info["name"])
        if got is None:
            return web.json_response({}, status=404)
        return web.Response(body=got[0], headers={"x-goog-generation": str(got[1])})

    async def put(self, request: web.Request):
        if not self._authed(request) or not self._bucket_ok(request):
            return web.json_response({}, status=403)
        name = request.query["name"]
        cur = self.objects.get(name)
        if "ifGenerationMatch" in request.query:
            want = int(request.query["ifGenerationMatch"])
            if (cur[1] if cur else 0) != want:
                return web.json_response({}, status=412)
        gen = next(self._gen)
        self.objects[name] = (await request.read(), gen)
        return web.json_response({"name": name, "generation": str(gen)})

    async def delete(self, request: web.Request):
        if not self._authed(request) or not self._bucket_ok(request):
            return web.json_response({}, status=403)
        if self.objects.pop(request.match_info["name"], None) is None:
            return web.json_response({}, status=404)
        return web.Response(status=204)

    async def list(self, request: web.Request):
        if not self._authed(request) or not self._bucket_ok(request):
            return web.json_response({}, status=403)
        prefix = request.query.get("prefix", "")
        return web.json_response({"items": [{"name": n} for n in sorted(self.objects) if n.startswith(prefix)]})

    # --- KMS ---
    async def kms(self, request: web.Request):
        if not self._authed(request):
            return web.json_response({}, status=401)
        path, body = request.match_info["path"], await request.json()
        if path == self.keys.key(tee.SNAPSHOT_KEY) + ":encrypt":
            nonce = os.urandom(12)
            ct = nonce + self._kms.encrypt(nonce, base64.b64decode(body["plaintext"]), None)
            return web.json_response({"ciphertext": base64.b64encode(ct).decode()})
        if path == self.keys.key(tee.SNAPSHOT_KEY) + ":decrypt":
            raw = base64.b64decode(body["ciphertext"])
            try:
                pt = self._kms.decrypt(raw[:12], raw[12:], None)
            except Exception:
                return web.json_response({}, status=400)
            return web.json_response({"plaintext": base64.b64encode(pt).decode()})
        if path == f"{self.keys.key(tee.IMPORT_KEY)}/cryptoKeyVersions/1:asymmetricDecrypt":
            pt = _RSA.decrypt(base64.b64decode(body["ciphertext"]),
                              padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
            return web.json_response({"plaintext": base64.b64encode(pt).decode()})
        return web.json_response({}, status=404)


class MemStore:
    """Хранилище в памяти с интерфейсом `tee.Google` (без сети) — для снимков и супервизора."""

    def __init__(self):
        self.objects: dict[str, tuple[bytes, int]] = {}
        self.secrets: dict[str, str] = {}
        self._gen = itertools.count(1)
        self._kms = AESGCM(AESGCM.generate_key(256))
        self.puts: list[str] = []

    async def get(self, name):
        return self.objects.get(name)

    async def put(self, name, data, if_generation=None):
        cur = self.objects.get(name)
        if if_generation is not None and (cur[1] if cur else 0) != if_generation:
            raise tee.Conflict("412")
        gen = next(self._gen)
        self.objects[name] = (bytes(data), gen)
        self.puts.append(name)
        return gen

    async def delete(self, name):
        self.objects.pop(name, None)

    async def list(self, prefix):
        return sorted(n for n in self.objects if n.startswith(prefix))

    async def secret(self, name):
        return self.secrets.get(name)

    async def wrap(self, dek):
        nonce = os.urandom(12)
        return nonce + self._kms.encrypt(nonce, dek, None)

    async def unwrap(self, wrapped):
        return self._kms.decrypt(wrapped[:12], wrapped[12:], None)

    async def unwrap_import(self, wrapped):
        return _RSA.decrypt(wrapped, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(),
                                                  label=None))
