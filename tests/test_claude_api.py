"""Claude (LOG-21): вызов через официальный SDK на локальном сервере Messages API (SSE) — форма запроса,
сборка текста, usage с фактической моделью, перевод ошибок, без повторов SDK и без отката на OpenAI."""

import asyncio
import json
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from logbot import claude_api
from logbot.openai_api import (AdvisorError, ModelRefused, ModelSchemaFailed, ModelTimeout, ModelTruncated,
                               ModelUnavailable,                               raise_for_stop)
from fakes import run

USAGE = {"input_tokens": 1200, "output_tokens": 300, "cache_creation_input_tokens": 0,
         "cache_read_input_tokens": 5000}


def sse(blocks, model=claude_api.STRONG_MODEL, stop_reason="end_turn", usage=USAGE, stop_details=None) -> bytes:
    """Ответ Messages API стримом: блоки [(type, text)], thinking — пустой (display omitted)."""
    events = [("message_start", {"type": "message_start", "message": {
        "id": "msg_1", "type": "message", "role": "assistant", "model": model, "content": [],
        "stop_reason": None, "stop_sequence": None,
        "usage": {"input_tokens": usage["input_tokens"], "output_tokens": 1,
                  "cache_creation_input_tokens": usage["cache_creation_input_tokens"],
                  "cache_read_input_tokens": usage["cache_read_input_tokens"]}}})]
    for i, (kind, text) in enumerate(blocks):
        if kind == "thinking":
            block = {"type": "thinking", "thinking": "", "signature": ""}
            events += [("content_block_start", {"type": "content_block_start", "index": i, "content_block": block}),
                       ("content_block_delta", {"type": "content_block_delta", "index": i,
                                                "delta": {"type": "signature_delta", "signature": "sig"}})]
        else:
            events += [("content_block_start", {"type": "content_block_start", "index": i,
                                                "content_block": {"type": "text", "text": ""}}),
                       ("content_block_delta", {"type": "content_block_delta", "index": i,
                                                "delta": {"type": "text_delta", "text": text}})]
        events.append(("content_block_stop", {"type": "content_block_stop", "index": i}))
    events += [("message_delta", {"type": "message_delta",
                                  "delta": {"stop_reason": stop_reason, "stop_sequence": None,
                                            "stop_details": stop_details},
                                  "usage": {"output_tokens": usage["output_tokens"]}}),
               ("message_stop", {"type": "message_stop"})]
    return "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in events).encode()


class Api:
    """Локальный Messages API: пишет запросы, отвечает по очереди из `replies` (bytes — SSE, (код, тело) — ошибка)."""

    def __init__(self, *replies, delay: float = 0.0):
        self.replies = list(replies)
        self.delay = delay
        self.requests = []

    async def handler(self, request):
        self.requests.append({"body": await request.json(), "headers": request.headers.copy()})
        if self.delay:
            await asyncio.sleep(self.delay)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, tuple):
            status, body = reply
            return web.json_response(body, status=status)
        return web.Response(body=reply, content_type="text/event-stream")

    async def call(self, fn):
        app = web.Application()
        app.router.add_post("/v1/messages", self.handler)
        server = TestServer(app)
        await server.start_server()
        claude = claude_api.client("TEST-ANTHROPIC-KEY", str(server.make_url("")).rstrip("/"))
        try:
            return await fn(claude)
        finally:
            await claude.close()
            await server.close()


def respond(api, model=claude_api.STRONG_MODEL, **kw):
    return run(api.call(lambda c: claude_api.respond(c, model, "ИНСТРУКЦИЯ", "задание", 8000, "medium", **kw)))


def err(kind, message="x"):
    return {"type": "error", "error": {"type": kind, "message": message}}


# --- форма запроса ---------------------------------------------------------------------

def test_strong_request_shape_cache_effort_fallback():
    api = Api(sse([("thinking", ""), ("text", "<b>Ответ</b>"), ("text", " дальше")]))
    text, usage = respond(api, common="ИНСТР")
    body, headers = api.requests[0]["body"], api.requests[0]["headers"]
    assert body["model"] == "claude-opus-5-6" and body["max_tokens"] == 8000 and body["stream"] is True
    assert body["system"] == [{"type": "text", "text": "ИНСТР", "cache_control": {"type": "ephemeral", "ttl": "1h"}},
                              {"type": "text", "text": "УКЦИЯ"}]
    assert body["messages"] == [{"role": "user", "content": "задание"}]
    assert body["output_config"] == {"effort": "medium"}
    assert body["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in headers["anthropic-beta"]
    for banned in ("temperature", "top_p", "top_k", "thinking", "tool_choice", "tools"):
        assert banned not in body
    assert "TEST-ANTHROPIC-KEY" in (headers.get("x-api-key", "") + headers.get("Authorization", ""))
    # thinking-блок первым не мешает: текст — только из text-блоков
    assert text == "<b>Ответ</b> дальше"
    assert usage["model"] == "claude-opus-5-6" and usage["stop_reason"] == "end_turn"
    assert usage["cache_read_input_tokens"] == 5000 and usage["output_tokens"] == 300


def test_cache_control_only_when_asked():
    """Кэш — только у названного общего начала; если названное началом не является, весь запрос идёт без кэша."""
    for kw in ({}, {"common": "ДРУГОЕ"}):
        api = Api(sse([("text", "ok")]))
        respond(api, **kw)
        assert api.requests[0]["body"]["system"] == [{"type": "text", "text": "ИНСТРУКЦИЯ"}]


def test_light_request_no_fallback_and_format():
    fmt_ = {"type": "json_schema", "schema": {"type": "object"}}
    api = Api(sse([("text", "{}")], model=claude_api.LIGHT_MODEL))
    run(api.call(lambda c: claude_api.respond(c, claude_api.LIGHT_MODEL, "s", "u", 4000, "low", output_format=fmt_)))
    body, headers = api.requests[0]["body"], api.requests[0]["headers"]
    assert body["model"] == "claude-haiku-5-5" and body["output_config"] == {"effort": "low", "format": fmt_}
    assert "fallbacks" not in body and "server-side-fallback" not in headers.get("anthropic-beta", "")


def test_effort_and_limits_by_task():
    assert {k: v for k, v in claude_api.EFFORT.items() if not k.startswith("proactive_")} == {
        "review": "high", "advice": "medium", "ask": "medium", "followup": "medium", "section": "medium",
        "echo": "medium", "import_notice": "medium", "limit_back": "medium",
        "recap": "medium"}  # LOG-39, LOG-52, LOG-65
    assert claude_api.LIGHT_EFFORT == "low" and claude_api.MODELS.provider == "claude"
    assert set(claude_api.MAX_OUTPUT) == set(claude_api.EFFORT)
    assert claude_api.MAX_OUTPUT["review"] == 32000 and claude_api.MAX_OUTPUT["echo"] >= 8000
    assert claude_api.LIGHT_MAX_OUTPUT >= 4000 and claude_api.HINT_MAX_OUTPUT >= 4000


def test_proactive_keys_present():
    """LOG-22 этап 2: у каждого задания сообщений первым есть effort и лимит на Claude — нет KeyError."""
    from logbot import advisor

    tasks = {k for k in advisor.TASKS if k.startswith("proactive_")}
    assert tasks == set(claude_api.PROACTIVE_TASKS) and len(tasks) == 16  # LOG-89: письмо на 21-й день
    assert tasks <= set(claude_api.EFFORT) and tasks <= set(claude_api.MAX_OUTPUT)
    assert claude_api.MAX_OUTPUT["proactive_chapter"] == 12000 and claude_api.EFFORT["proactive_story"] == "medium"
    assert set(advisor.TASKS) == set(claude_api.EFFORT) == set(claude_api.MAX_OUTPUT)


def test_fallback_model_in_usage():
    """Серверный fallback ответил другой моделью — usage несёт фактическую, цена по ней."""
    api = Api(sse([("text", "ok")], model="claude-opus-4-8"))
    _, usage = respond(api)
    assert usage["model"] == "claude-opus-4-8"
    assert claude_api.cost(claude_api.STRONG_MODEL, usage) == pytest.approx(
        (1200 * 5 + 5000 * 0.5 + 300 * 25) / 1e6, abs=1e-9)


# --- отказ и обрезка -----------------------------------------------------------------------

def test_refusal_and_max_tokens_go_to_caller():
    api = Api(sse([], stop_reason="refusal", stop_details={"type": "refusal", "category": "cyber",
                                                           "explanation": None}))
    text, usage = respond(api)
    assert text == "" and usage["stop_reason"] == "refusal"
    with pytest.raises(ModelRefused) as e:
        raise_for_stop(usage)
    assert e.value.category == "cyber" and isinstance(e.value, AdvisorError)
    api = Api(sse([("text", "<b>оборв")], stop_reason="max_tokens"))
    with pytest.raises(ModelTruncated):
        raise_for_stop(respond(api)[1])
    raise_for_stop({"input_tokens": 1, "output_tokens": 1})  # usage OpenAI — без stop_reason


def test_schema_enforcement_failed_is_a_failed_answer():
    """5.6: ответ не сошёлся со схемой — 200 и обрывок JSON. Разбирать нельзя; вызов оплачен, SDK сам не повторяет."""
    api = Api(sse([("text", '{"texts": [')], stop_reason="schema_enforcement_failed"))
    _, usage = respond(api, output_format={"type": "json_schema", "schema": {"type": "object"}})
    assert usage["stop_reason"] == "schema_enforcement_failed" and len(api.requests) == 1
    with pytest.raises(ModelSchemaFailed) as e:
        raise_for_stop(usage)
    assert isinstance(e.value, AdvisorError) and claude_api.cost(claude_api.STRONG_MODEL, usage) > 0


@pytest.mark.parametrize("model", ["claude-opus-5-6", "claude-sonnet-5-6", "claude-opus-5-5", "claude-sonnet-5-5"])
def test_fallback_for_both_generations(model):
    api = Api(sse([("text", "ok")], model=model))
    respond(api, model)
    assert api.requests[0]["body"]["fallbacks"] == "default"
    assert model in claude_api.PRICES


# --- ошибки ------------------------------------------------------------------------------

@pytest.mark.parametrize("status,kind,reason", [
    (401, "authentication_error", "key"),
    (403, "permission_error", "model"),
    (404, "not_found_error", "model"),
])
def test_denied_is_model_unavailable(status, kind, reason):
    api = Api((status, err(kind)))
    with pytest.raises(ModelUnavailable) as e:
        respond(api)
    assert (e.value.provider, e.value.reason, e.value.model) == ("claude", reason, "claude-opus-5-6")
    assert e.value.billed is False and len(api.requests) == 1


@pytest.mark.parametrize("status,kind", [(500, "api_error"), (529, "overloaded_error"), (429, "rate_limit_error"),
                                         (400, "invalid_request_error")])
def test_other_http_errors_not_retried(status, kind):
    api = Api((status, err(kind)), sse([("text", "второй раз")]))
    with pytest.raises(AdvisorError) as e:
        respond(api)
    assert not isinstance(e.value, ModelUnavailable) and str(e.value) == f"HTTP {status}"
    assert e.value.billed is False
    assert len(api.requests) == 1  # max_retries=0: SDK сам не повторяет


def test_timeout_is_billed_model_timeout():
    api = Api(sse([("text", "поздно")]), delay=1.0)
    with pytest.raises(ModelTimeout) as e:
        respond(api, timeout=0.2)
    assert e.value.seconds == 0.2 and e.value.billed is True and len(api.requests) == 1


def test_connection_error():
    async def go():
        claude = claude_api.client("K", "http://127.0.0.1:9")  # порт discard: соединения нет
        try:
            return await claude_api.respond(claude, claude_api.STRONG_MODEL, "i", "t", 10, "low", timeout=5)
        finally:
            await claude.close()

    with pytest.raises(AdvisorError) as e:
        run(go())
    assert e.value.billed is False and not isinstance(e.value, ModelTimeout)


def test_client_no_retries_and_lazy_sdk():
    import sys
    import subprocess

    c = claude_api.client("K", "http://127.0.0.1:9")
    assert c.max_retries == 0
    run(c.close())
    # сам модуль SDK не тянет: без ключа память не растёт
    code = "import sys, logbot.claude_api, logbot.advisor, logbot.hints, logbot.main; print('anthropic' in sys.modules)"
    root = str(Path(__file__).resolve().parents[1])
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         cwd=root).stdout.strip()
    assert out == "False"


# --- цены ------------------------------------------------------------------------------

def test_prices_from_brief():
    assert claude_api.PRICES["claude-opus-5-6"] == (4.00, 20.00, 0.20)
    assert claude_api.PRICES["claude-haiku-5-5"] == (0.10, 0.50, 0.01)
    assert claude_api.HAIKU_LONG == (0.50, 2.50, 0.05) and claude_api.CACHE_WRITE == 1.25


# --- LOG-51: отказ кабинета по деньгам — ModelQuota ---------------------------------------------------------------

@pytest.mark.parametrize("status,body", [
    (402, err("billing_error", "payment required")),
    (400, err("invalid_request_error", "Your credit balance is too low to access the Anthropic API.")),
    (400, err("invalid_request_error", "You have reached your API usage limits. You will regain access on 2027-01-01.")),
    (429, {"type": "error", "error": {"type": "rate_limit_error", "message": "spend limit",
                                      "details": {"error_code": "enforced_spend_limit_reached"}}}),
])
def test_quota_is_model_quota(status, body):
    from logbot.openai_api import ModelQuota

    api = Api((status, body), sse([("text", "второй раз")]))
    with pytest.raises(ModelQuota) as e:
        respond(api)
    assert e.value.provider == "claude" and e.value.billed is False and len(api.requests) == 1


def test_plain_rate_limit_is_not_quota():
    from logbot.openai_api import ModelQuota

    assert not claude_api.quota(429, err("rate_limit_error", "Number of request tokens has exceeded your limit"))
    assert not claude_api.quota(400, err("invalid_request_error", "max_tokens too large"))
    assert claude_api.quota(402, None)
    api = Api((429, err("rate_limit_error")))
    with pytest.raises(AdvisorError) as e:
        respond(api)
    assert not isinstance(e.value, ModelQuota)


def _openai(status, body):
    """`openai_api.respond` на локальном сервере Responses API с одним ответом-ошибкой."""
    import aiohttp

    from logbot import openai_api

    async def handler(request):
        return web.json_response(body, status=status)

    async def go():
        app = web.Application()
        app.router.add_post("/v1/responses", handler)
        server = TestServer(app)
        await server.start_server()
        try:
            async with aiohttp.ClientSession() as s:
                return await openai_api.respond(s, "KEY", openai_api.STRONG_MODEL, "i", "t", 100, "low",
                                                api=str(server.make_url("")).rstrip("/"))
        finally:
            await server.close()

    return run(go())


@pytest.mark.parametrize("code,kind", [("insufficient_quota", "insufficient_quota"),
                                       ("credit_balance_exhausted", "invalid_request_error"),
                                       (None, "insufficient_quota")])
def test_openai_quota_is_model_quota(code, kind):
    from logbot.openai_api import ModelQuota

    with pytest.raises(ModelQuota) as e:
        _openai(429, {"error": {"code": code, "type": kind, "message": "You exceeded your current quota"}})
    assert e.value.provider == "openai"


def test_openai_rate_limit_is_not_quota():
    from logbot.openai_api import ModelQuota

    with pytest.raises(AdvisorError) as e:
        _openai(429, {"error": {"code": "rate_limit_exceeded", "type": "requests", "message": "Rate limit reached"}})
    assert not isinstance(e.value, ModelQuota) and str(e.value) == "HTTP 429"
