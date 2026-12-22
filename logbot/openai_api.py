"""OpenAI: модели, тарифы, транспорт и вызовы советчика (Responses API) — SPEC §5б.

`post` — единственное место с адресом, ключом и таймаутом запроса к OpenAI. Ошибки переводит
вызывающий, и у каждого своя семантика: `respond` различает `ModelUnavailable`, `ModelQuota`
(LOG-51: кабинет отказал по деньгам) и `ModelTimeout` (таймаут, `billed=True`: запрос мог быть оплачен), `hints.ask_model` бросает `HintError` (таймаут — `HintTimeout`),
`transcribe.transcribe` — `TranscribeError`. Озвучки (TTS) и эмбеддингов нет с LOG-26 этапа 5 (решение 12.12).

Ни запросы, ни ответы не логируются. Тарифы — константы с запасом: OpenAI поменяет цены — поправить `PRICES`.

Здесь же общее для обоих поставщиков советчика (LOG-21): исключения, набор моделей `Models`, цена `cost`
и оценка `estimate` (модели Claude считает `claude_api`), `raise_for_stop` — отказ и обрезка ответа Claude.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import aiohttp

DEFAULT_API = "https://api.openai.com"

STRONG_MODEL = "gpt-5.6-terra"  # разбор, совет, вопрос, продолжение (открыта ключу, проверено 10.12)
LIGHT_MODEL = "gpt-5-nano"  # темы и мелочи

# $ за 1M токенов (вход, выход), с запасом над прайсом: terra $2/$12 (+25 %), nano $0.05/$0.40.
PRICES = {STRONG_MODEL: (2.5, 15.0), LIGHT_MODEL: (0.10, 0.50)}
# LOG-26 этап 4: расшифровка — в лимите гостя $20 (LOG-40: у всех, у админа-пользователя тоже).
# Источник: https://developers.openai.com/api/docs/pricing (проверено 2026-12-13): gpt-transcribe — $0.0045 за минуту;
# если API вернёт токены аудио, считаем по тарифу gpt-4o-transcribe ($2.50 / $10.00 за 1M).
TRANSCRIBE_USD_PER_MIN = 0.0045
TRANSCRIBE_TOKEN_PRICES = (2.5, 10.0)

MODEL_TIMEOUT = 300  # по умолчанию; советчик передаёт свой таймаут (`advisor.timeout_for`: 120 или 300 с)


@dataclass(frozen=True)
class Models:
    """Модели советчика у одного поставщика: сильная (задачи `advisor.TASKS`) и лёгкая («в этот день»),
    глубина рассуждения и лимит выхода по задаче."""

    provider: str  # "openai" | "claude"
    strong: str
    light: str
    effort: dict
    max_output: dict
    light_effort: str
    light_max_output: int
    first: str = ""  # LOG-58: модель сообщений первой (`proactive_*`); пусто — та же сильная

    def for_task(self, task: str) -> str:
        """Модель текста по задаче: сообщения первой — своя (`first`), остальное — сильная."""
        return self.first if self.first and task.startswith("proactive_") else self.strong


class AdvisorError(Exception):
    """Сбой вызова модели. billed — запрос мог быть оплачен (таймаут), резерв не возвращается."""

    def __init__(self, message: str, billed: bool = False):
        super().__init__(message)
        self.billed = billed


class ModelTimeout(AdvisorError):
    """Модель не ответила за `seconds` секунд. Запрос мог быть оплачен (`billed=True`)."""

    def __init__(self, seconds: float):
        super().__init__("TimeoutError", billed=True)
        self.seconds = seconds


class ModelUnavailable(AdvisorError):
    """Модель не открыта ключу (403/404, model_not_found) или ключ не подошёл (`reason="key"`, 401 у Claude).
    Отката на другую модель и другого поставщика нет."""

    def __init__(self, model: str, provider: str = "openai", reason: str = "model"):
        super().__init__(f"model unavailable: {model}")
        self.model = model
        self.provider = provider
        self.reason = reason  # "model" | "key"


class ModelQuota(AdvisorError):
    """Кабинет поставщика отказал из-за баланса или лимита трат (LOG-51): запись уже сохранена, ответ — позже.
    OpenAI — 429 с `insufficient_quota` или `credit_balance_exhausted`; Claude — см. `claude_api.quota`.
    Обычный 429 (частота запросов) остаётся `AdvisorError`."""

    def __init__(self, provider: str = "openai"):
        super().__init__(f"quota: {provider}")
        self.provider = provider


class ModelRefused(AdvisorError):
    """Claude отказался отвечать (`stop_reason: refusal`, HTTP 200). Вызов оплачен по `usage`."""

    def __init__(self, category: str | None = None):
        super().__init__("refusal")
        self.category = category


class ModelTruncated(AdvisorError):
    """Ответ упёрся в `max_tokens` и оборвался: обрезанный HTML владельцу не уходит. Вызов оплачен."""

    def __init__(self):
        super().__init__("max_tokens")


class ModelSchemaFailed(AdvisorError):
    """Ответ Claude не сошёлся со схемой (`stop_reason: schema_enforcement_failed`, HTTP 200): разбирать его нельзя.
    Вызов оплачен по `usage`; повтор может пройти."""

    def __init__(self):
        super().__init__("schema_enforcement_failed")


def raise_for_stop(usage: dict | None) -> None:
    """Отказ, обрезка и несошедшаяся схема по `stop_reason`, который кладёт в usage `claude_api.respond`. У OpenAI его нет."""
    reason = usage.get("stop_reason") if isinstance(usage, dict) else None
    if reason == "refusal":
        details = usage.get("stop_details")
        raise ModelRefused(details.get("category") if isinstance(details, dict) else None)
    if reason == "max_tokens":
        raise ModelTruncated()
    if reason == "schema_enforcement_failed":
        raise ModelSchemaFailed()


# --- цены ------------------------------------------------------------------------------

def _claude(model: str):
    """Модуль `claude_api` для моделей Claude, иначе None. Импорт поздний: `claude_api` берёт отсюда исключения."""
    if not model.startswith("claude-"):
        return None
    from . import claude_api
    return claude_api


def cost(model: str, usage: dict | None) -> float | None:
    """Цена вызова по `usage` (Responses API, chat completions или Claude). Нет usage — None."""
    if _claude(model):
        return _claude(model).cost(model, usage)
    if not isinstance(usage, dict):
        return None
    tin = usage.get("input_tokens", usage.get("prompt_tokens"))
    tout = usage.get("output_tokens", usage.get("completion_tokens"))
    if not isinstance(tin, (int, float)) or not isinstance(tout, (int, float)):
        return None
    pin, pout = PRICES[model]
    return (tin * pin + tout * pout) / 1_000_000


def estimate(model: str, chars: int, max_output: int) -> float:
    """Худшая цена: знак — полтокена (для русского с запасом) плюс весь лимит выхода. Claude — `claude_api.estimate`."""
    if _claude(model):
        return _claude(model).estimate(model, chars, max_output)
    pin, pout = PRICES[model]
    return (math.ceil(chars / 2) * pin + max_output * pout) / 1_000_000


def transcribe_estimate(size_bytes: int) -> float:
    """Худшая цена расшифровки до вызова: длительность по размеру файла `bytes / 1000` с — не меньше чем вдвое больше
    настоящей у голосовых Telegram (Opus 16–32 кбит/с), минимум минута."""
    return max(size_bytes / 1000 / 60, 1.0) * TRANSCRIBE_USD_PER_MIN


def transcribe_cost(usage: dict | None, est: float) -> float:
    """Цена расшифровки по `usage` ответа: секунды (`seconds`) или токены аудио; без usage — оценка `est`."""
    if isinstance(usage, dict):
        sec = usage.get("seconds")
        if isinstance(sec, (int, float)) and not isinstance(sec, bool):
            return sec / 60 * TRANSCRIBE_USD_PER_MIN
        tin, tout = usage.get("input_tokens"), usage.get("output_tokens")
        if isinstance(tin, (int, float)) and isinstance(tout, (int, float)):
            pin, pout = TRANSCRIBE_TOKEN_PRICES
            return (tin * pin + tout * pout) / 1_000_000
    return est


# --- транспорт -------------------------------------------------------------------------

def post(session: aiohttp.ClientSession, api: str, path: str, api_key: str, timeout: float, **kw):
    """POST на `{api}{path}` с ключом и общим таймаутом; использовать как `async with post(...) as resp`.

    `kw` — тело запроса (`json=` или `data=`). Исключения aiohttp и TimeoutError не перехватываются.
    """
    return session.post(f"{api}{path}", headers={"Authorization": f"Bearer {api_key}"},
                        timeout=aiohttp.ClientTimeout(total=timeout), **kw)


async def _error_code(resp: aiohttp.ClientResponse) -> str:
    try:
        data = await resp.json(content_type=None)
        err = data.get("error") or {}
        return f"{err.get('code') or ''} {err.get('type') or ''} {err.get('message') or ''}".lower()
    except Exception:
        return ""


def _denied(status: int, info: str) -> bool:
    return status in (403, 404) or "model_not_found" in info or "does not have access" in info


def quota(status: int, info: str) -> bool:
    """Отказ OpenAI по деньгам кабинета (LOG-51): 429 с `insufficient_quota` или `credit_balance_exhausted`."""
    return status == 429 and ("insufficient_quota" in info or "credit_balance_exhausted" in info)


# --- вызовы советчика ------------------------------------------------------------------

async def respond(session: aiohttp.ClientSession, api_key: str, model: str, instructions: str, text: str,
                  max_output_tokens: int, effort: str, api: str = DEFAULT_API,
                  timeout: float = MODEL_TIMEOUT, output_format: dict | None = None) -> tuple[str, dict | None]:
    """Один вызов Responses API → (текст, usage). Пустой текст не ошибка здесь: usage уже оплачен.
    Не ответила за `timeout` секунд — `ModelTimeout`.

    `output_format` — структурированный вывод в форме Claude (`{"type": "json_schema", "schema": …}`, LOG-22):
    здесь он становится `text.format` (strict json_schema), ответ — JSON строкой, как у `claude_api.respond`.

    Ни запрос, ни ответ не логируются; `store: false` — OpenAI не хранит ответ у себя.
    """
    body = {"model": model, "instructions": instructions, "input": text, "max_output_tokens": max_output_tokens,
            "reasoning": {"effort": effort}, "store": False}
    if output_format is not None:
        body["text"] = {"format": {"type": "json_schema", "name": output_format.get("name", "result"),
                                   "schema": output_format["schema"], "strict": True}}
    try:
        async with post(session, api, "/v1/responses", api_key, timeout, json=body) as resp:
            if resp.status != 200:
                info = await _error_code(resp)
                if _denied(resp.status, info):
                    raise ModelUnavailable(model)
                if quota(resp.status, info):
                    raise ModelQuota()
                raise AdvisorError(f"HTTP {resp.status}")
            data = await resp.json(content_type=None)
    except TimeoutError:
        raise ModelTimeout(timeout) from None
    except (aiohttp.ClientError, ValueError) as e:
        raise AdvisorError(type(e).__name__) from None
    parts = []
    for item in data.get("output") or []:
        if isinstance(item, dict) and item.get("type") == "message":
            for c in item.get("content") or []:
                if isinstance(c, dict) and c.get("type") == "output_text":
                    parts.append(str(c.get("text") or ""))
    return "".join(parts).strip(), data.get("usage")
