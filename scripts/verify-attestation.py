#!/usr/bin/env python3
"""Проверка ответа `/attestation` защищённой машины vetka (LOG-26 этап 13). Нужны только Python 3 и cryptography.

    nonce=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
    curl -fsS "https://<адрес бота>/attestation?nonce=$nonce" > att.json
    python3 verify-attestation.py att.json --nonce "$nonce" [--digest sha256:<digest из сборки vetka-core>]

Что проверяется: подпись токена ключом сервиса аттестации Google (JWKS из
https://confidentialcomputing.googleapis.com/.well-known/openid-configuration), издатель, аудитория — ровно
проверочная `https://vetka.invalid/attestation-check` (токен с другой аудиторией — отказ: такой мог бы годиться для
обмена на доступ к ключам), срок, ваш nonce в `eat_nonce`, `swname = CONFIDENTIAL_SPACE`, production-образ
(`dbgstat = disabled-since-boot`, `STABLE` в `support_attributes`) и digest запущенного образа. Без `--digest`
скрипт печатает digest — сравните его с digest публичной сборки (`gh attestation verify`, README «Как проверить
отпечаток»).

Код 0 — всё сошлось, 1 — проверка не прошла (печатается причина), 2 — ошибка запуска.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
import time
import urllib.request

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

ISSUER = "https://confidentialcomputing.googleapis.com"
DISCOVERY = ISSUER + "/.well-known/openid-configuration"
VERIFY_AUDIENCE = "https://vetka.invalid/attestation-check"  # то же, что logbot.tee.VERIFY_AUDIENCE


class Failed(Exception):
    pass


def _b64(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _int(part: str) -> int:
    return int.from_bytes(_b64(part), "big")


def load_jwks(path: str | None) -> dict:
    if path:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    with urllib.request.urlopen(DISCOVERY, timeout=20) as r:
        uri = json.load(r)["jwks_uri"]
    with urllib.request.urlopen(uri, timeout=20) as r:
        return json.load(r)


def verify(token: str, jwks: dict, nonce: str, digest: str | None, now: float) -> dict:
    try:
        head_b, body_b, sig_b = token.split(".")
        head, claims = json.loads(_b64(head_b)), json.loads(_b64(body_b))
    except ValueError:
        raise Failed("это не JWT") from None
    if head.get("alg") != "RS256":
        raise Failed(f"алгоритм подписи не RS256: {head.get('alg')}")
    keys = [k for k in jwks.get("keys", []) if k.get("kid") == head.get("kid") and k.get("kty") == "RSA"]
    if not keys:
        raise Failed("ключ подписи не найден в JWKS Google")
    pub = rsa.RSAPublicNumbers(_int(keys[0]["e"]), _int(keys[0]["n"])).public_key()
    try:
        pub.verify(_b64(sig_b), f"{head_b}.{body_b}".encode(), padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature:
        raise Failed("подпись не сходится") from None
    if claims.get("iss") != ISSUER:
        raise Failed("издатель не сервис аттестации Google")
    aud = claims.get("aud")
    if aud != VERIFY_AUDIENCE and aud != [VERIFY_AUDIENCE]:
        raise Failed(f"аудитория не проверочная: {aud}")
    if float(claims.get("exp", 0)) < now:
        raise Failed("срок токена истёк")
    nonces = claims.get("eat_nonce")
    nonces = [nonces] if isinstance(nonces, str) else (nonces or [])
    if nonce not in nonces:
        raise Failed("в токене нет вашего nonce — ответ мог быть записан раньше")
    if claims.get("swname") != "CONFIDENTIAL_SPACE":
        raise Failed("машина не Confidential Space")
    if claims.get("dbgstat") != "disabled-since-boot":
        raise Failed("образ машины отладочный: оператор может войти внутрь")
    support = ((claims.get("submods") or {}).get("confidential_space") or {}).get("support_attributes") or []
    if "STABLE" not in support:
        raise Failed("образ Confidential Space не STABLE")
    got = ((claims.get("submods") or {}).get("container") or {}).get("image_digest")
    if not got:
        raise Failed("в токене нет digest образа")
    if digest and got != digest:
        raise Failed(f"запущен другой образ: {got}")
    return claims


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Проверка ответа /attestation защищённой машины vetka")
    p.add_argument("source", help="файл с ответом /attestation (JSON) или с самим токеном; - — stdin")
    p.add_argument("--nonce", required=True, help="nonce, который вы передали в запросе")
    p.add_argument("--digest", help="ожидаемый digest образа sha256:…")
    p.add_argument("--jwks", help="JWKS из файла вместо загрузки с Google (для проверки без сети)")
    p.add_argument("--now", type=float, help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    try:
        raw = sys.stdin.read() if a.source == "-" else open(a.source, encoding="utf-8").read()
        raw = raw.strip()
        token = json.loads(raw)["token"] if raw.startswith("{") else raw
        jwks = load_jwks(a.jwks)
    except (OSError, ValueError, KeyError) as e:
        print(f"ошибка запуска: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    try:
        claims = verify(token, jwks, a.nonce, a.digest, a.now if a.now is not None else time.time())
    except Failed as e:
        print(f"НЕ ПРОШЛО: {e}")
        return 1
    gce = (claims.get("submods") or {}).get("gce") or {}
    print("ok: подпись Google, проверочная аудитория, ваш nonce, production Confidential Space")
    print(f"image_digest: {claims['submods']['container']['image_digest']}")
    print(f"project_id: {gce.get('project_id', '?')}  instance: {gce.get('instance_name', gce.get('instance_id', '?'))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
