"""LOG-26 этап 13: `scripts/verify-attestation.py` — подпись, проверочная аудитория, nonce, production-образ, digest.
Ключ и JWKS — свои (`--jwks`), сеть не нужна."""

import base64
import json
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from logbot import tee

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify-attestation.py"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
NONCE = "0f" * 16
DIGEST = "sha256:" + "ab" * 32
NOW = 1_800_000_000


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _int(n: int) -> str:
    return _b64(n.to_bytes((n.bit_length() + 7) // 8, "big"))


def token(key=KEY, **over) -> str:
    claims = {"iss": "https://confidentialcomputing.googleapis.com", "aud": tee.VERIFY_AUDIENCE, "exp": NOW + 3600,
              "eat_nonce": [NONCE], "swname": "CONFIDENTIAL_SPACE", "dbgstat": "disabled-since-boot",
              "submods": {"confidential_space": {"support_attributes": ["LATEST", "STABLE", "USABLE"]},
                          "container": {"image_digest": DIGEST}, "gce": {"project_id": "vm-proj"}}}
    claims.update(over)
    head = _b64(json.dumps({"alg": "RS256", "kid": "k1", "typ": "JWT"}).encode())
    body = _b64(json.dumps(claims).encode())
    sig = key.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{body}.{_b64(sig)}"


def check(tmp_path, tok, *extra):
    pub = KEY.public_key().public_numbers()
    jwks = tmp_path / "jwks.json"
    jwks.write_text(json.dumps({"keys": [{"kty": "RSA", "kid": "k1", "alg": "RS256", "n": _int(pub.n),
                                          "e": _int(pub.e)}]}))
    att = tmp_path / "att.json"
    att.write_text(json.dumps({"confidential": True, "audience": tee.VERIFY_AUDIENCE, "token": tok}))
    return subprocess.run([sys.executable, str(SCRIPT), str(att), "--nonce", NONCE, "--jwks", str(jwks),
                           "--now", str(NOW), *extra], capture_output=True, text=True)


def test_constant_matches_core():
    assert f'VERIFY_AUDIENCE = "{tee.VERIFY_AUDIENCE}"' in SCRIPT.read_text()


def test_good_token(tmp_path):
    r = check(tmp_path, token(), "--digest", DIGEST)
    assert r.returncode == 0, r.stdout + r.stderr
    assert DIGEST in r.stdout


@pytest.mark.parametrize("over, why", [
    ({"aud": tee.STS_AUDIENCE}, "аудитория"),
    ({"eat_nonce": ["11" * 16]}, "nonce"),
    ({"dbgstat": "enabled"}, "отладочный"),
    ({"swname": "GCE"}, "Confidential Space"),
    ({"exp": NOW - 1}, "срок"),
    ({"iss": "https://evil.example"}, "издатель"),
    ({"submods": {"confidential_space": {"support_attributes": ["LATEST"]}, "container": {"image_digest": DIGEST}}},
     "STABLE"),
])
def test_bad_claims_refused(tmp_path, over, why):
    r = check(tmp_path, token(**over))
    assert r.returncode == 1 and why in r.stdout, r.stdout


def test_wrong_digest_and_signature(tmp_path):
    r = check(tmp_path, token(), "--digest", "sha256:" + "cd" * 32)
    assert r.returncode == 1 and "другой образ" in r.stdout
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    r = check(tmp_path, token(key=other))
    assert r.returncode == 1 and "подпись" in r.stdout
