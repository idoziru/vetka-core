"""LOG-26 этап 13: `tee.py` на заглушках — два токена launcher с зашитыми аудиториями, обмен в STS, Secret Manager,
Cloud Storage с `ifGenerationMatch`, KMS; значения токенов и секретов не попадают в журнал."""

import logging
import subprocess
import sys
from pathlib import Path

import aiohttp
import pytest

from logbot import tee

from fakes import run
from teefake import FakeCloud, FakeLauncher, claims_of

KEYS = tee.KeyProject("key-proj-test", "123")


async def _env():
    launcher, cloud = FakeLauncher(), FakeCloud(KEYS)
    await launcher.start()
    endpoints = await cloud.start()
    return launcher, cloud, launcher.token_file, endpoints


def test_audiences_fixed_and_distinct():
    async def go():
        launcher = FakeLauncher()
        sock = await launcher.start()
        try:
            runtime = await tee.sts_token(launcher.token_file)
            check = await tee.verify_token("ab" * 16, sock)
        finally:
            await launcher.close()
        return launcher.requests, runtime, check

    reqs, runtime, check = run(go())
    assert tee.VERIFY_AUDIENCE != tee.STS_AUDIENCE == "https://sts.googleapis.com"
    # рабочий токен — файл launcher, проверочный — единственный запрос к сокету и только с VERIFY_AUDIENCE
    assert reqs == [{"audience": tee.VERIFY_AUDIENCE, "token_type": "OIDC", "nonces": ["ab" * 16]}]
    assert claims_of(runtime)["aud"] == tee.STS_AUDIENCE and claims_of(check)["aud"] == tee.VERIFY_AUDIENCE


def test_runtime_token_with_other_audience_refused(tmp_path):
    from teefake import make_jwt
    f = tmp_path / "t"
    f.write_text(make_jwt({"aud": tee.VERIFY_AUDIENCE}))
    with pytest.raises(tee.TeeError, match="audience"):
        run(tee.sts_token(str(f)))
    with pytest.raises(tee.TeeError):
        run(tee.sts_token(str(tmp_path / "missing")))


def test_names_derived_from_one_project():
    k = tee.KeyProject.from_env({"VETKA_KEY_PROJECT": "kp", "VETKA_KEY_PROJECT_NUMBER": "42"})
    assert k.bucket == "kp-vetka" and k.region == "europe-west1"
    assert k.provider == ("//iam.googleapis.com/projects/42/locations/global/workloadIdentityPools/vetka-pool"
                          "/providers/attestation-verifier")
    assert k.key("snapshot") == "projects/kp/locations/europe-west1/keyRings/vetka/cryptoKeys/snapshot"
    for env in ({}, {"VETKA_KEY_PROJECT": "kp"}, {"VETKA_KEY_PROJECT": "kp", "VETKA_KEY_PROJECT_NUMBER": "x"}):
        with pytest.raises(tee.TeeError):
            tee.KeyProject.from_env(env)


def test_exchange_and_apis():
    async def go():
        launcher, cloud, sock, ep = await _env()
        cloud.secrets["telegram-bot-token"] = "SECRET-TG-VALUE"
        try:
            async with aiohttp.ClientSession() as s:
                g = tee.Google(s, KEYS, ep, token_file=sock)
                assert await g.secret("telegram-bot-token") == "SECRET-TG-VALUE"
                assert await g.secret("tunnel-token") is None
                gen = await g.put("a/b.bin", b"one", 0)
                with pytest.raises(tee.Conflict):
                    await g.put("a/b.bin", b"two", 0)
                gen2 = await g.put("a/b.bin", b"two", gen)
                assert await g.get("a/b.bin") == (b"two", gen2)
                assert await g.list("a/") == ["a/b.bin"]
                await g.delete("a/b.bin")
                assert await g.get("a/b.bin") is None
                wrapped = await g.wrap(b"k" * 32)
                assert wrapped != b"k" * 32 and await g.unwrap(wrapped) == b"k" * 32
        finally:
            await launcher.close()
            await cloud.close()
        return launcher, cloud

    launcher, cloud = run(go())
    # один обмен на всё время жизни access token; рабочий токен — с аудиторией STS, к сокету запросов нет
    assert [e["aud"] for e in cloud.exchanges] == [tee.STS_AUDIENCE] and cloud.exchanges[0]["ok"]
    assert launcher.requests == []


def test_no_secret_in_logs(caplog):
    async def go():
        launcher, cloud, sock, ep = await _env()
        cloud.secrets["openai-api-key"] = "SECRET-OPENAI-VALUE"
        errors = []
        try:
            async with aiohttp.ClientSession() as s:
                g = tee.Google(s, KEYS, ep, token_file=sock)
                await g.secret("openai-api-key")
                cloud.secret_status = 403
                try:
                    await g.secret("openai-api-key")
                except tee.TeeError as e:
                    errors.append(str(e))
                Path(launcher.token_file).unlink()
                g2 = tee.Google(s, KEYS, ep, token_file=launcher.token_file)
                try:
                    await g2.secret("openai-api-key")
                except tee.TeeError as e:
                    errors.append(str(e))
                logging.getLogger("logbot.tee").error("%s", errors)
        finally:
            await launcher.close()
            await cloud.close()
        return errors, cloud

    with caplog.at_level(logging.DEBUG):
        errors, cloud = run(go())
    assert errors == ["secret openai-api-key: HTTP 403", "runtime token: FileNotFoundError"]
    text = "\n".join(r.getMessage() for r in caplog.records) + "\n".join(errors)
    for secret in ("SECRET-OPENAI-VALUE", *cloud.access, "eyJ"):
        assert secret not in text


def test_new_modules_do_not_import_texts():
    """`tee`, `snapshot` и `boot` грузятся без закрытых текстов: boot ставит их на место до импорта бота."""
    core = Path(__file__).resolve().parents[1]
    code = ("import sys, logbot.tee, logbot.snapshot, logbot.boot, logbot.web;"
            "print(sorted(m for m in sys.modules if m in ('logbot.config','logbot.persona','logbot.texts',"
            "'logbot.main','logbot.guest_texts')))")
    out = subprocess.run([sys.executable, "-c", code], cwd=core, capture_output=True, text=True,
                         env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(core),
                              "VETKA_BEHAVIOR_DIR": "/nonexistent", "VETKA_BEHAVIOR_LOCK": "/nonexistent"})
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"
