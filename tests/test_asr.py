"""LOG-677: своя расшифровка — программа, запасная, переключатель и счёт. Программа здесь — скрипт-подмена."""

import asyncio
import os
import time

import pytest

from logbot import asr, health
from logbot.budget import BudgetExhausted
from logbot.control import Control
from logbot.transcribe import TranscribeEmpty, TranscribeError, TranscribeTimeout
from fakes import run

SAY = 'cat >/dev/null; echo \'{"text": " Привет ", "audio_s": 10, "took_s": 2, "rss_mb": 200}\''
NOTHING = 'cat >/dev/null; echo \'{"text": " ", "audio_s": 10, "took_s": 2, "rss_mb": 200}\''


@pytest.fixture
def program(tmp_path, monkeypatch):
    home = tmp_path / "asr"
    home.mkdir()
    monkeypatch.setattr(asr, "DIR", home)

    def put(body: str):
        p = home / asr.PROGRAM
        p.write_text(f"#!/bin/sh\n{body}\n")
        p.chmod(0o755)
        return home
    return put


@pytest.fixture
def own(tmp_path):
    control = Control(tmp_path / "control.db")
    yield asr.Asr(control)
    control.close()


@pytest.fixture
def voice(tmp_path):
    p = tmp_path / "v.ogg"
    p.write_bytes(b"OggS" * 100)
    return p


def pick(own, voice, paid="из OpenAI"):
    """→ (текст, сколько раз звали запасную)."""
    calls = []

    async def reserve():
        calls.append(1)
        if isinstance(paid, Exception):
            raise paid
        return paid
    return run(own.pick(lambda: own.local(voice), reserve)), len(calls)


def test_program_gets_voice_on_stdin_and_no_secrets(program, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    home = program('cat > "$1/got"; env > "$1/env"; echo "$2 $3" > "$1/args"; pwd > "$1/cwd"; ' + SAY)
    reply = run(asr.recognize(b"OggS-data", bench=60))
    assert reply == asr.Reply("Привет", 10.0, 2.0, 200.0)
    assert (home / "got").read_bytes() == b"OggS-data"
    names = {line.split("=")[0] for line in (home / "env").read_text().splitlines()}
    assert names <= {"PATH", "PWD", "SHLVL", "_", "OLDPWD", "__CF_USER_TEXT_ENCODING"}
    assert (home / "args").read_text().split() == [str(asr.THREADS), "60"] and (home / "cwd").read_text().strip() == "/"


@pytest.mark.parametrize("body, said", [
    ("cat >/dev/null; echo cut >&2; exit 2", "asr cut"),
    ("cat >/dev/null; echo 'secret words from voice' >&2; exit 2", "asr exit 2"),  # чужие слова в журнал не попадают
    ("cat >/dev/null; echo не-json", "asr reply"),
    ("cat >/dev/null; echo '{}'", "asr reply"),
    ("exit 3", "asr exit 3"),
])
def test_program_failure(program, body, said):
    program(body)
    with pytest.raises(TranscribeError) as e:
        run(asr.recognize(b"x" * 300_000))
    assert str(e.value) == said


def test_timeout_kills_program(program):
    home = program('echo $$ > "$1/pid"; exec sleep 30')
    t0 = time.monotonic()
    with pytest.raises(TranscribeTimeout):
        run(asr.recognize(b"OggS", timeout=0.5))
    assert time.monotonic() - t0 < 5
    with pytest.raises(ProcessLookupError):
        os.kill(int((home / "pid").read_text()), 0)


def test_cancel_kills_program(program):
    home = program('echo $$ > "$1/pid"; exec sleep 30')

    async def go():
        t = asyncio.create_task(asr.recognize(b"OggS"))
        while not (home / "pid").exists() or not (home / "pid").read_text().strip():
            await asyncio.sleep(0.02)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
    run(go())
    with pytest.raises(ProcessLookupError):
        os.kill(int((home / "pid").read_text()), 0)


def test_timeout_grows_with_file():
    assert asr.timeout_for(0) == asr.TIMEOUT_BASE
    assert asr.timeout_for(4_000_000) == asr.TIMEOUT_MAX > asr.timeout_for(400_000) > asr.TIMEOUT_BASE


def test_own_first_reserve_untouched(program, own, voice):
    program(SAY)
    assert pick(own, voice) == ("Привет", 0)
    t = own.totals()
    assert (t["local"], t["reserve"], t["direct"], t["audio"], t["took"]) == (1, 0, 0, 10, 2)
    assert own.watch.state["fails"] == 0 and own.watch.state["ok_at"]


@pytest.mark.parametrize("why, body", [("empty", NOTHING), ("error", "exit 1"), ("timeout", "exec sleep 30"),
                                       ("missing", None)])
def test_reserve_when_own_did_not_manage(program, own, voice, monkeypatch, caplog, why, body):
    if body is not None:
        program(body)
    monkeypatch.setattr(asr, "timeout_for", lambda size: 0.5)
    assert pick(own, voice) == ("из OpenAI", 1)
    t = own.totals()
    assert (t["local"], t["reserve"], t[why], t["saved"]) == (0, 1, 1, 1)
    assert "asr: reserve" in caplog.text and "OpenAI" not in caplog.text
    # тишина в голосовом — не поломка программы
    assert bool(own.watch.state.get("fails")) is (why in ("error", "timeout"))


def test_both_failed_is_error_and_both_empty_is_empty(program, own, voice):
    program(NOTHING)
    with pytest.raises(TranscribeError):
        pick(own, voice, TranscribeError("HTTP 500"))
    assert pick(own, voice, " ")[0] == " "  # готовым его не считает уже `outbox`
    assert own.totals()["reserve"] == 2 and own.totals()["saved"] == 0


def test_switch_off_goes_straight_to_openai(program, own, voice):
    home = program('touch "$1/called"; ' + SAY)
    assert own.on() and own.control.set_asr_local(False) and not own.control.set_asr_local(False)
    assert pick(own, voice) == ("из OpenAI", 1) and not (home / "called").exists()
    assert own.totals()["direct"] == 1 and own.totals()["reserve"] == 0
    assert own.control.set_asr_local(True) and pick(own, voice) == ("Привет", 0)


def test_person_limit_is_not_a_failure_of_the_program(own, program):
    program(SAY)

    async def limited():
        raise BudgetExhausted(1.0)

    async def reserve():
        raise AssertionError("запасная не нужна")
    with pytest.raises(BudgetExhausted):
        run(own.pick(limited, reserve))
    assert own.totals()["reserve"] == 0 and not own.watch.state.get("fails")


def test_counter_keeps_30_days_and_no_ids(own):
    now = [1_800_000_000.0]
    own.clock = lambda: now[0]
    for _ in range(40):
        own._count("local", audio=1, took=1)
        now[0] += 86400
    now[0] -= 86400
    days = own.control.get_state(asr.DAYS_KEY)
    assert len(days) == asr.KEEP_DAYS and own.totals()["local"] == asr.KEEP_DAYS
    assert {k for d in days.values() for k in d} == {"local", "audio", "took"}


def test_no_more_than_two_programs_at_once(own, voice, monkeypatch):
    live, top = [0], [0]

    async def slow(voice_, timeout=None, bench=0):
        live[0] += 1
        top[0] = max(top[0], live[0])
        await asyncio.sleep(0.02)
        live[0] -= 1
        return asr.Reply("да", 1, 1, 1)
    monkeypatch.setattr(asr, "recognize", slow)

    async def go():
        await asyncio.gather(*(own.local(voice) for _ in range(6)))
    run(go())
    assert top[0] == asr.SLOTS


def test_own_success_clears_accidental_fail_of_reserve(program, own, voice):
    program(SAY)
    own.voice = health.Watch(own.control, "health_voice", TranscribeError)

    async def bad(text):
        raise TranscribeError(text)
    with pytest.raises(TranscribeError):
        run(own.voice.run(bad("HTTP 500")))
    pick(own, voice)
    assert not own.voice.state["fails"]


@pytest.mark.parametrize("on, there, state, want", [
    (False, True, {}, ("idle", "off")),
    (True, False, {}, ("warn", "missing")),
    (True, True, None, ("idle", "none")),
    (True, True, {"ok_at": 990.0, "fails": 0}, ("ok", "ok")),
    (True, True, {"ok_at": 1.0, "fails": 0}, ("idle", "none")),
    (True, True, {"fails": 1, "reason": "x"}, ("warn", "failed")),
    (True, True, {"fails": 50, "reason": "x"}, ("warn", "failing")),
])
def test_light(on, there, state, want):
    light = health.asr(on, there, state, 1000.0, 100.0)
    assert (light.level, light.key) == want


def test_broken_reserve_is_red_only_without_own():
    bad = health.service(True, {"fails": 50, "reason": "HTTP 500"}, 1000.0, 100.0)
    good = health.asr(True, True, {"ok_at": 990.0}, 1000.0, 100.0)
    assert bad.level == health.BAD
    assert health.voice(bad, good).key == "reserve" and health.voice(bad, good).level == health.WARN
    assert health.voice(bad, health.asr(False, True, {}, 1000.0, 100.0)) is bad
