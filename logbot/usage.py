"""Расход по шагам (LOG-26 этап 0): строка в таблице `usage` на каждый вызов модели — Claude и OpenAI, включая
расшифровку голоса (эмбеддингов и озвучки нет с LOG-26 этап 5).

Строка: час (`YYYY-MM-DDTHH` по `cfg.tz`), задача, модель, вход без кэша, запись в кэш, чтение кэша, выход (токены),
$, мс, статус (`ok | error | timeout | cancelled | refused | truncated | budget | empty`). Ни текста, ни id записи, ни id
человека: только метрика цены по шагам. LOG-63: админам видна лишь сумма всех дневников по дням, при трёх тративших и
больше (`box.Registry.spend_days`). Таблица не идёт на Диск, хранится 30 дней, как `triage_log`
(`memory` чистит её вместе с ним).

`Recorder` висит на `budget.Budget.usage`: у всех потребителей бюджета (советчик, лёгкий слой, автоподсказки,
сообщения первым, `voice_eval`) он есть без новой цепочки параметров. `spend` — `Budget.spend` плюс запись строки.
Расшифровка и эмбеддинги в потолок $15 не входят (SPEC §5б): их пишет `main` через `Recorder.record` без бюджета.
LOG-26 этап 4: у гостя расшифровка и эмбеддинги идут через `spend` с ценой (`box.metered`), а `Recorder.on_spend`
прибавляет $ каждой строки (кроме `eval:`) к счётчику месяца гостя в `control.db` (`limits.GuestLimit.after_spend`).
Живая проверка `hints --send-test` тоже идёт мимо потолка, как до LOG-26: её пишет `metered`.
`voice_eval` и `proactive --dry-run` пишут с префиксом задачи `eval:` — чтобы прогоны не искажали метрику.

Запись не роняет вызов: любая ошибка INSERT только в журнал. INSERT — одна синхронная операция без `await`.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime
from typing import Any, Awaitable, Callable

log = logging.getLogger(__name__)

KEEP_DAYS = 30  # как triage_log
STATUSES = ("ok", "error", "timeout", "cancelled", "refused", "truncated", "budget", "empty")


# LOG-85: на что ушли деньги — ответ на слова человека или сообщение первой; остальные задачи — ни то ни другое
REPLY_TASKS = ("echo", "followup", "recap", "limit_back", "triage:batch", "triage:talk", "judge:reply", "judge:delivery", "scope", "facts")
FIRST_TASKS = ("judge:first", "judge:hook", "hook:read", "hook:write", "plan", "stock", "news", "weekly")  # и все `proactive_*`
REPLY_KINDS = ("echo", "followup")  # виды сообщений в `bot_msgs`; сообщения первой — `pro_*`


def group_of(task: str) -> str | None:
    return "reply" if task in REPLY_TASKS else "first" if task in FIRST_TASKS or task.startswith("proactive_") else None


def provider_of(model: str) -> str:
    """Чей это вызов, по имени модели: `anthropic` у Claude, остальное — `openai` (LOG-78). Своя расшифровка (`tinyasr`,
    LOG-677) стоит $0 и в сверку со счетами не попадает."""
    return "anthropic" if str(model).startswith("claude") else "openai"


def _int(v) -> int | None:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def tokens(usage: dict | None) -> tuple[int | None, int | None, int | None, int | None]:
    """usage ответа → (вход без кэша, запись в кэш, чтение кэша, выход). Чего нет — None.

    Claude (Messages): `input_tokens` — уже без кэша, `cache_creation_input_tokens`, `cache_read_input_tokens`,
    `output_tokens`. OpenAI Responses: `input_tokens` включает `input_tokens_details.cached_tokens` — вычитается.
    Chat completions и эмбеддинги: `prompt_tokens` (+ `prompt_tokens_details.cached_tokens`), `completion_tokens`.
    Расшифровка (`gpt-transcribe`): `input_tokens`/`output_tokens`, если API их вернул."""
    if not isinstance(usage, dict):
        return None, None, None, None
    if "cache_creation_input_tokens" in usage or "cache_read_input_tokens" in usage:  # Claude
        return (_int(usage.get("input_tokens")), _int(usage.get("cache_creation_input_tokens")),
                _int(usage.get("cache_read_input_tokens")), _int(usage.get("output_tokens")))
    if "input_tokens" in usage:  # Responses, расшифровка
        details = usage.get("input_tokens_details")
        cached = _int(details.get("cached_tokens")) if isinstance(details, dict) else None
        tin = _int(usage.get("input_tokens"))
        if tin is not None and cached:
            tin -= cached
        return tin, None, cached, _int(usage.get("output_tokens"))
    details = usage.get("prompt_tokens_details")
    cached = _int(details.get("cached_tokens")) if isinstance(details, dict) else None
    tin = _int(usage.get("prompt_tokens"))
    if tin is not None and cached:
        tin -= cached
    return tin, None, cached, _int(usage.get("completion_tokens"))


def status_of(exc: BaseException | None, usage: dict | None = None) -> str:
    """Исключение (или его нет) → статус строки. Без исключения отказ, обрезку и несошедшуюся схему Claude видно по `stop_reason`:
    `raise_for_stop` срабатывает уже после записи."""
    from .budget import BudgetExhausted
    from .openai_api import ModelRefused, ModelTimeout, ModelTruncated
    from .transcribe import TranscribeEmpty

    if exc is None:
        reason = usage.get("stop_reason") if isinstance(usage, dict) else None
        return {"refusal": "refused", "max_tokens": "truncated", "schema_enforcement_failed": "error"}.get(reason, "ok")
    if isinstance(exc, asyncio.CancelledError):
        return "cancelled"
    if isinstance(exc, BudgetExhausted):
        return "budget"
    if isinstance(exc, TranscribeEmpty):  # LOG-677: своя расшифровка не нашла слов
        return "empty"
    if isinstance(exc, ModelTimeout):
        return "timeout"
    if isinstance(exc, ModelRefused):
        return "refused"
    if isinstance(exc, ModelTruncated):
        return "truncated"
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "timeout"
    return "error"


class Recorder:
    """Пишет строки `usage`. `prefix` — к имени задачи (`eval:` у прогонов `voice_eval` и dry-run)."""

    def __init__(self, db, tz, prefix: str = "", clock: Callable[[], float] = time.time):
        self.db = db
        self.tz = tz
        self.prefix = prefix
        self.clock = clock
        self.on_spend: Callable[[float], None] | None = None  # LOG-26 этап 4: трата строки → лимит гостя
        self.on_cost: Callable[[str, float], None] | None = None  # LOG-44: (задача, $) → себестоимость человека
        self.on_provider: Callable[[str, float], None] | None = None  # LOG-78: (поставщик, $) → `money.ai_sink`

    def record(self, task: str, model: str, usage: dict | None, usd: float | None, ms: float, status: str) -> None:
        try:
            tin, cw, cr, tout = tokens(usage)
            hour = datetime.fromtimestamp(self.clock(), self.tz).strftime("%Y-%m-%dT%H")
            self.db.ins("INSERT INTO usage(hour, task, model, input, cache_write, cache_read, output, usd, ms, status) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?)", hour, self.prefix + task, model, tin, cw, cr, tout,
                        None if usd is None else round(float(usd), 6), int(ms), status)
        except Exception as e:  # телеметрия не роняет вызов модели
            log.warning("usage: record failed: %s", type(e).__name__)
        if self.on_spend is not None and usd and not self.prefix:  # строки eval: в лимит гостя не идут
            try:
                self.on_spend(float(usd))
            except Exception as e:
                log.error("usage: on_spend: %s", type(e).__name__)
        if self.on_cost is not None and usd and not self.prefix:
            try:
                self.on_cost(task, float(usd))
            except Exception as e:
                log.error("usage: on_cost: %s", type(e).__name__)
        if self.on_provider is not None and usd and not self.prefix:
            try:
                self.on_provider(provider_of(model), float(usd))
            except Exception as e:
                log.error("usage: on_provider: %s", type(e).__name__)


async def spend(budget, task: str, model: str, est: float, call: Callable[[], Awaitable[tuple[Any, float | None]]],
                usage_of: Callable[[Any], dict | None] = lambda result: None) -> Any:
    """`budget.spend(est, call)` и строка `usage` в любом исходе, в том числе при отмене и нехватке бюджета.

    `usage_of(result)` достаёт usage ответа из результата `call`. Модель строки — фактическая (`usage["model"]`,
    серверный fallback Claude), иначе запрошенная. $ — сколько списал бюджет: цена по usage, без usage — резерв;
    ошибка без оплаты и отмена — 0, нехватка бюджета — NULL (вызова не было)."""
    rec = getattr(budget, "usage", None)
    box: dict = {}

    async def go():
        result, real = await call()
        box["usage"], box["real"] = usage_of(result), real
        return result, real

    t0 = time.monotonic()
    exc: BaseException | None = None
    try:
        return await budget.spend(est, go)
    except BaseException as e:
        exc = e
        raise
    finally:
        if rec is not None:
            usage = box.get("usage")
            status = status_of(exc, usage)
            if status == "budget":
                usd = None
            elif box.get("real") is not None:
                usd = box["real"]
            elif status == "cancelled" or (exc is not None and not getattr(exc, "billed", False)):
                usd = 0.0
            else:
                usd = est
            real_model = usage.get("model") if isinstance(usage, dict) else None
            rec.record(task, real_model or model, usage, usd, (time.monotonic() - t0) * 1000, status)


async def metered(rec, task: str, model: str, call: Callable[[], Awaitable[tuple[Any, float | None]]],
                  usage_of: Callable[[Any], dict | None] = lambda result: None) -> Any:
    """Вызов вне бюджета и строка `usage` в любом исходе (`rec` — `Recorder`; None — только вызов).

    Для живой проверки `hints --send-test`: до LOG-26 она в потолок $15 не шла и не идёт, но расход виден.
    $ — цена по usage ответа; ответа нет (ошибка, отмена) — NULL: цена неизвестна, бюджет ничего не списывал."""
    if rec is None:
        return (await call())[0]
    box: dict = {}
    t0 = time.monotonic()
    exc: BaseException | None = None
    try:
        result, real = await call()
        box["usage"], box["real"] = usage_of(result), real
        return result
    except BaseException as e:
        exc = e
        raise
    finally:
        usage = box.get("usage")
        real_model = usage.get("model") if isinstance(usage, dict) else None
        rec.record(task, real_model or model, usage, box.get("real"), (time.monotonic() - t0) * 1000,
                   status_of(exc, usage))
