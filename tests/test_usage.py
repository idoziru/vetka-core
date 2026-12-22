"""Расход по шагам (LOG-26 этап 0): разбор usage обоих поставщиков, статусы, запись без падений, префикс eval:."""

import asyncio
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from logbot import usage
from logbot.budget import Budget, BudgetExhausted
from logbot.openai_api import AdvisorError, ModelRefused, ModelSchemaFailed, ModelTimeout, ModelTruncated
from fakes import Clock, run

TZ = ZoneInfo("Europe/Nicosia")
NOW = datetime(2026, 12, 10, 12, 30, tzinfo=TZ).timestamp()


def test_tokens_claude_responses_chat_and_missing():
    assert usage.tokens({"input_tokens": 10, "cache_creation_input_tokens": 500, "cache_read_input_tokens": 0,
                         "output_tokens": 7, "model": "claude-opus-5-5"}) == (10, 500, 0, 7)
    assert usage.tokens({"input_tokens": 100, "input_tokens_details": {"cached_tokens": 40},
                         "output_tokens": 5}) == (60, None, 40, 5)  # Responses: кэш внутри input_tokens
    assert usage.tokens({"prompt_tokens": 30, "completion_tokens": 3}) == (30, None, None, 3)
    assert usage.tokens({"prompt_tokens": 12, "total_tokens": 12}) == (12, None, None, None)  # эмбеддинги
    assert usage.tokens(None) == (None, None, None, None)
    assert usage.tokens({"input_tokens": "x", "output_tokens": True}) == (None, None, None, None)


def test_status_of():
    assert usage.status_of(None) == "ok"
    assert usage.status_of(None, {"stop_reason": "refusal"}) == "refused"
    assert usage.status_of(None, {"stop_reason": "max_tokens"}) == "truncated"
    assert usage.status_of(asyncio.CancelledError()) == "cancelled"
    assert usage.status_of(BudgetExhausted(1.0)) == "budget"
    assert usage.status_of(ModelTimeout(5)) == "timeout"
    assert usage.status_of(ModelRefused()) == "refused"
    assert usage.status_of(ModelTruncated()) == "truncated"
    assert usage.status_of(None, {"stop_reason": "schema_enforcement_failed"}) == "error"
    assert usage.status_of(ModelSchemaFailed()) == "error"
    assert usage.status_of(AdvisorError("x")) == "error" and usage.status_of(ValueError()) == "error"


def test_record_row_and_prefix(db):
    rec = usage.Recorder(db, TZ, prefix="eval:", clock=Clock(NOW))
    rec.record("echo", "claude-opus-5-5", {"input_tokens": 9, "output_tokens": 2}, 0.0123456789, 812.7, "ok")
    (r,) = db.q("SELECT * FROM usage")
    assert dict(r) == {"id": r["id"], "hour": "2026-12-10T12", "task": "eval:echo", "model": "claude-opus-5-5",
                       "input": 9, "cache_write": None, "cache_read": None, "output": 2, "usd": 0.012346,
                       "ms": 812, "status": "ok"}


def test_record_failure_only_logged(db, caplog):
    db.x("DROP TABLE usage")
    with caplog.at_level(logging.WARNING):
        usage.Recorder(db, TZ).record("echo", "m", None, None, 1, "ok")
    assert "usage: record failed" in caplog.text


def test_spend_without_recorder_is_plain_budget(db):
    budget = Budget(db, TZ, Clock(NOW))

    async def call():
        return "ok", 0.5

    assert run(usage.spend(budget, "echo", "m", 1.0, call)) == "ok"
    assert budget.spent() == pytest.approx(0.5) and db.one("SELECT count(*) FROM usage")[0] == 0


def test_spend_records_charged_amount(db):
    """$ строки — сколько списал бюджет: без usage — резерв, оплаченный таймаут — резерв, ошибка без оплаты — 0."""
    budget = Budget(db, TZ, Clock(NOW))
    budget.usage = usage.Recorder(db, TZ, clock=Clock(NOW))

    async def no_usage():
        return "ok", None

    async def timeout():
        raise ModelTimeout(5)

    async def http():
        raise AdvisorError("HTTP 500")

    run(usage.spend(budget, "a", "m", 0.2, no_usage))
    for fn in (timeout, http):
        with pytest.raises(AdvisorError):
            run(usage.spend(budget, "b", "m", 0.3, fn))
    rows = [(r["status"], r["usd"]) for r in db.q("SELECT status, usd FROM usage ORDER BY id")]
    assert rows == [("ok", 0.2), ("timeout", 0.3), ("error", 0.0)]
    assert budget.spent() == pytest.approx(0.5)
