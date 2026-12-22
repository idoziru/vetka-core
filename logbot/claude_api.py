"""Claude (Anthropic API, официальный SDK `anthropic`): модели, тарифы, клиент и вызов советчика — SPEC §5б, LOG-21.

Включается в `main` только при обоих ключах (`ANTHROPIC_API_KEY` и `OPENAI_API_KEY`): сильные задачи советчика
(разбор, совет, вопрос, продолжение, подробности, отклик) идут в `STRONG_MODEL`, сообщения первой — в `FIRST_MODEL`,
лёгкие (темы, лёгкий слой) — в `LIGHT_MODEL`. Расшифровка остаётся на OpenAI. На OpenAI при ошибке Claude бот сам
не переключается: ошибка переводится в исключения `openai_api` и доходит до владельца понятным текстом.

Память: `anthropic` импортируется только в `client()` и `respond()` — без ключа SDK не грузится (~60 МБ RSS).
Клиент один на процесс (`main`), без повторов SDK (`max_retries=0`): повтор — только кнопкой владельца, иначе
резерв бюджета и тексты «не ответил за N минут» врут. Общий срок вызова — `asyncio.wait_for`.

Вызов всегда стримингом (`stream` + `get_final_message`): `max_tokens` до 32 000, а thinking у Opus 5.6
не выключается и тратит тот же лимит. `temperature`, `thinking`, prefill и `tool_choice` не передаются.
Инструкция — system-блок; LOG-85: у сильной модели блоков два — общее начало `common`, одинаковое у всех людей, с
`cache_control` на час, и раздел о человеке без кэша. Кэш общий на кабинет, поэтому его держат тёплым все люди вместе: чтение стоит
0.05× входа, запись на час — 2×. Почему час, а не 5 минут, — расчёт в docs/architecture.md. Haiku идёт без кэша: экономить там нечего.
У Opus и Sonnet серверный fallback (`fallbacks="default"`): отказ модели повторяется на другой модели Claude
в том же вызове; цена — по фактической модели ответа. У Haiku 5.5 серверного fallback нет.
Серверный fallback не срабатывает на `stop_reason: schema_enforcement_failed` (ответ не сошёлся со схемой, 5.6): такой
ответ оплачен, но неудачный (`ModelSchemaFailed`), и каждый вызывающий идёт своим запасным путём, как при отказе.
Opus 5.6 требует у кабинета хранения данных 30 дней: без него Messages API отвечает 400.

Ни запросы, ни ответы, ни ключ не логируются.
"""

from __future__ import annotations

import asyncio
import logging

from .openai_api import (MODEL_TIMEOUT, AdvisorError, ModelQuota, ModelTimeout, ModelUnavailable, Models)

log = logging.getLogger(__name__)

DEFAULT_API = "https://api.anthropic.com"

STRONG_MODEL = "claude-opus-5-6"  # разбор, совет, вопрос, продолжение, подробности, отклик
# Сообщения первой (решение владельца 15.12, LOG-58): отдельная настройка, ответы от неё не зависят. Меняется этой
# строкой; у новой модели должны быть цена в `PRICES` и, если он у неё есть, серверный fallback в `FALLBACK_MODELS`
FIRST_MODEL = "claude-opus-5-6"
LIGHT_MODEL = "claude-haiku-5-5"  # лёгкий слой (подсказки тем выключены)
FALLBACK_BETA = "server-side-fallback-2026-07-01"
FALLBACK_MODELS = {STRONG_MODEL, FIRST_MODEL, "claude-sonnet-5-6", "claude-opus-5-5", "claude-sonnet-5-5"}  # у Haiku 5.5 серверного fallback нет

# $ за 1M токенов (вход, выход, чтение кэша); запись в кэш — вход × CACHE_WRITE (5 минут) или × CACHE_WRITE_1H (час), thinking — как выход.
# Прайс Anthropic на 2026-12-22 (platform.claude.com, «Prompt caching»): Opus 5.6 и 5.5 — $4/$20, cache read $0.20;
# Sonnet 5.6 и 5.5 — $2/$10, cache read $0.10; Haiku 5.5 $0.10/$0.50, cache read 0.1× входа. Строки 5.5 остаются: по ним
# считаются прошлые расходы и ответы серверного fallback. Opus 5, Opus 4.8 и Sonnet 5 — тоже цели fallback.
PRICES = {
    STRONG_MODEL: (4.00, 20.00, 0.20),
    "claude-sonnet-5-6": (2.00, 10.00, 0.10),
    LIGHT_MODEL: (0.10, 0.50, 0.01),
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-opus-5": (5.00, 25.00, 0.50),
    "claude-opus-4-8": (5.00, 25.00, 0.50),
    "claude-sonnet-5": (2.00, 10.00, 0.20),
}
HAIKU_LONG = (0.50, 2.50, 0.05)  # Haiku 5.5, промпт длиннее HAIKU_LONG_FROM токенов
HAIKU_LONG_FROM = 100_000
CACHE_WRITE = 1.25
CACHE_WRITE_1H = 2.0
CACHE_TTL = "1h"  # прайс и сроки: platform.claude.com/docs/en/build-with-claude/prompt-caching, сверено 2026-12-19
# Минимум кэшируемого префикса Opus 5.6 и Haiku 5.5 — 512 токенов (скилл claude-api, shared/prompt-caching.md;
# platform.claude.com/docs/en/build-with-claude/prompt-caching, сверено 2026-12-22). Префикс короче кэшируется молча
# с cache_creation_input_tokens = 0. Здесь — только для теста длины кэшируемой инструкции, вызов не меняет.
CACHE_MIN_TOKENS = 512

# Глубина (output_config.effort): у Opus 5.6 по умолчанию medium — задаём явно. Разбор — high,
# остальное на ступень выше прежнего low у OpenAI. Лимиты с запасом под thinking (он входит в max_tokens).
EFFORT = {"review": "high", "advice": "medium", "ask": "medium", "followup": "medium", "section": "medium",
          "echo": "medium"}
MAX_OUTPUT = {"review": 32000, "advice": 12000, "ask": 16000, "followup": 12000, "section": 16000, "echo": 8000}
# Сообщения первым (LOG-22 этап 2, proactive.py): те же ключи, что `advisor.TASKS["proactive_*"]`
PROACTIVE_TASKS = ("proactive_event", "proactive_story", "proactive_chapter",
                   # LOG-17 (советчик, этап 3): находка недели, «сказать близким», отчёт о портрете
                   "proactive_finding", "proactive_close", "proactive_portrait",
                   # LOG-58
                   "proactive_first", "proactive_now", "proactive_week1", "proactive_week3", "proactive_insight",
                   # LOG-75
                   "proactive_care", "proactive_last", "proactive_past", "proactive_line",
                   "proactive_back")
EFFORT.update({k: "medium" for k in PROACTIVE_TASKS})
MAX_OUTPUT.update({**{k: 8000 for k in PROACTIVE_TASKS}, "proactive_chapter": 12000})
EFFORT["import_notice"], MAX_OUTPUT["import_notice"] = "medium", 8000  # LOG-39: «что я заметила» после импорта
EFFORT["limit_back"], MAX_OUTPUT["limit_back"] = "medium", 8000  # LOG-52: общий ответ на накопленное, как отклик
EFFORT["recap"], MAX_OUTPUT["recap"] = "medium", 12000  # LOG-65: рассказ о периоде по просьбе
LIGHT_EFFORT = "low"
LIGHT_MAX_OUTPUT = 4000  # был у «В этот день»; с LOG-26 этап 5 поле Models.light_max_output не читается
HINT_MAX_OUTPUT = 4000  # темы

MODELS = Models("claude", STRONG_MODEL, LIGHT_MODEL, EFFORT, MAX_OUTPUT, LIGHT_EFFORT, LIGHT_MAX_OUTPUT,
                first=FIRST_MODEL)


# --- цены ------------------------------------------------------------------------------

def _rates(model: str, prompt_tokens: float) -> tuple[float, float, float]:
    """(вход, выход, чтение кэша) за 1M. Неизвестная модель (fallback) — максимум по каждой ставке:
    бюджет не занижается."""
    if model == LIGHT_MODEL and prompt_tokens > HAIKU_LONG_FROM:
        return HAIKU_LONG
    if model in PRICES:
        return PRICES[model]
    log.warning("claude: no price for %s, max rates", model)
    rows = list(PRICES.values()) + [HAIKU_LONG]
    return max(r[0] for r in rows), max(r[1] for r in rows), max(r[2] for r in rows)


def cost(model: str, usage: dict | None) -> float | None:
    """Цена по `usage` Messages API: вход, запись и чтение кэша, выход (с thinking). Модель — фактическая
    (`usage["model"]`, её кладёт `respond`), иначе запрошенная. Нет usage — None."""
    if not isinstance(usage, dict):
        return None
    tin, tout = usage.get("input_tokens"), usage.get("output_tokens")
    if not isinstance(tin, (int, float)) or not isinstance(tout, (int, float)):
        return None
    cw = usage.get("cache_creation_input_tokens") or 0
    by_ttl = usage.get("cache_creation")
    hour = min((by_ttl.get("ephemeral_1h_input_tokens") or 0) if isinstance(by_ttl, dict) else 0, cw)
    cr = usage.get("cache_read_input_tokens") or 0
    pin, pout, pcache = _rates(usage.get("model") or model, tin + cw + cr)
    return (tin * pin + (cw - hour) * pin * CACHE_WRITE + hour * pin * CACHE_WRITE_1H + cr * pcache + tout * pout) / 1_000_000


def estimate(model: str, chars: int, max_output: int) -> float:
    """Худшая цена: знак — токен (токенизатор Claude на русском плотнее, чем «полтокена» у OpenAI),
    весь вход без кэша и весь лимит выхода."""
    pin, pout, _ = _rates(model, chars)
    return (chars * pin + max_output * pout) / 1_000_000


# --- клиент и вызов --------------------------------------------------------------------

def client(api_key: str, base_url: str = DEFAULT_API):
    """`AsyncAnthropic` без повторов SDK. Создаётся один раз на процесс; здесь же — единственный импорт SDK."""
    import anthropic

    return anthropic.AsyncAnthropic(api_key=api_key, base_url=base_url, max_retries=0)


# LOG-51: признаки отказа Anthropic по деньгам кабинета (сверено с docs.claude.com/en/api/errors 14.12):
# 402 billing_error; 400 «credit balance is too low» / «reached your API usage limits»; 429 с
# `error.details.error_code = enforced_spend_limit_reached` (месячный потолок трат). Обычный 429 — не сюда.
QUOTA_PHRASES = ("credit balance", "usage limit")


def quota(status: int, body, message: str = "") -> bool:
    """Отказ Claude из-за баланса или лимита трат кабинета → `ModelQuota` (LOG-51)."""
    err = body.get("error") if isinstance(body, dict) else None
    err = err if isinstance(err, dict) else {}
    details = err.get("details") if isinstance(err.get("details"), dict) else {}
    if status == 402 or err.get("type") == "billing_error":
        return True
    if status == 429:
        return details.get("error_code") == "enforced_spend_limit_reached"
    text = f"{err.get('message') or ''} {message}".lower()
    return status == 400 and any(p in text for p in QUOTA_PHRASES)


async def respond(claude, model: str, instructions: str, text: str, max_tokens: int, effort: str,
                  timeout: float = MODEL_TIMEOUT, output_format: dict | None = None,
                  common: str = "") -> tuple[str, dict]:
    """Один вызов Messages API → (текст, usage). usage — поля SDK плюс `model` (фактическая модель ответа)
    и `stop_reason`/`stop_details`: отказ, обрезку и несошедшуюся схему проверяет вызывающий после списания (`raise_for_stop`).

    `common` — начало `instructions`, одинаковое у всех людей: только оно и ложится в кэш (`cache_control`). Не начало — кэша нет.
    Ошибки: 401 — `ModelUnavailable(reason="key")`, 403/404 — `ModelUnavailable(reason="model")`,
    отказ по деньгам кабинета — `ModelQuota` (`quota`, LOG-51),
    срок вышел — `ModelTimeout` (billed), остальные HTTP и сеть — `AdvisorError`.
    """
    import anthropic

    output_config: dict = {"effort": effort}
    if output_format is not None:
        output_config["format"] = output_format
    system = [{"type": "text", "text": instructions}]
    if common and instructions.startswith(common):
        system = [{"type": "text", "text": common, "cache_control": {"type": "ephemeral", "ttl": CACHE_TTL}}]
        if rest := instructions[len(common):].strip():
            system.append({"type": "text", "text": rest})
    elif common:
        log.error("claude: common part is not a prefix, no cache")
    kw = dict(model=model, max_tokens=max_tokens, output_config=output_config, timeout=timeout,
              system=system, messages=[{"role": "user", "content": text}])
    if model in FALLBACK_MODELS:
        manager = claude.beta.messages.stream(**kw, betas=[FALLBACK_BETA], fallbacks="default")
    else:
        manager = claude.messages.stream(**kw)

    async def final():
        async with manager as stream:
            return await stream.get_final_message()

    try:
        msg = await asyncio.wait_for(final(), timeout)
    except (TimeoutError, anthropic.APITimeoutError):
        raise ModelTimeout(timeout) from None
    except anthropic.AuthenticationError:
        raise ModelUnavailable(model, provider="claude", reason="key") from None
    except (anthropic.PermissionDeniedError, anthropic.NotFoundError):
        raise ModelUnavailable(model, provider="claude", reason="model") from None
    except anthropic.APIStatusError as e:
        if quota(e.status_code, getattr(e, "body", None), str(e)):
            raise ModelQuota("claude") from None
        raise AdvisorError(f"HTTP {e.status_code}") from None
    except anthropic.APIError as e:  # сеть, разрыв стрима, неразборчивый ответ
        raise AdvisorError(type(e).__name__) from None
    out = "".join(b.text for b in msg.content if getattr(b, "type", None) == "text").strip()
    usage = msg.usage.model_dump()
    usage["model"] = msg.model
    usage["stop_reason"] = msg.stop_reason
    details = getattr(msg, "stop_details", None)
    usage["stop_details"] = details.model_dump() if details is not None else None
    if msg.model != model:
        log.info("claude: %s answered by %s", model, msg.model)
    return out, usage
