"""Темы «о чём рассказать» (SPEC §5а): три темы владельцу в личку — по кнопке «Тема для рассказа» (LOG-20).

LOG-22 этап 2 (решение владельца п. 12): автоподсказка «3 дня без записей → три темы» убрана — её место занял
еженедельный вопрос-история планировщика сообщений первым (`proactive.py`). Кнопка в мини-приложении осталась
(`jobs._topics` → `Hints.send_hint`), тем по-прежнему три. Отсюда же планировщик берёт обычный час владельца
(`usual_hour`) и признак предупреждения рубильника (`switch_warning`).

Решения принимают чистые функции (время — аргументом), побочные действия — `Hints`.
Темы придумывает модель по последним записям и фрагментам архива: Claude Haiku (`ask_claude`, есть
ANTHROPIC_API_KEY, LOG-21) или OpenAI (`ask_model`, `HINT_MODEL`).
В БД остаются только тексты отправленных тем (`hint_topics`); остальной ответ модели и флаг бережности живут
только в памяти. `state.hints` (время прошлой автоподсказки) больше не пишется.

Подсказка не признак связи: модуль не сдвигает `last_contact`, не пишет на Диск,
пишет только владельцу. Ответ владельца — обычная запись, она продлевает срок передачи как всегда.
Под темами бот дописывает подпись `texts.CAPTION_HINT` (LOG-18).
Текст тем без подписи 30 дней лежит в `bot_msgs` (LOG-19): reply на подсказку — запись с цитатой «Бот (три темы…)».
Темы не строятся на словах бота и советчика: записи `source='advisor'` и цитаты в недавние записи и крючки
(`diary.owner_text`) не попадают.

Тем всегда три (LOG-20): не хватило свежих от модели — добор из стартового списка `STARTER_TOPICS`,
модель недоступна (сбой, бюджет) — все три оттуда же. Отказа «тем не набралось» нет.
Ключ, доступ к модели или отказ Claude — ещё и сообщение владельцу (`alerts`, раз в сутки на причину).

Живая проверка: `python -m logbot.hints --send-test` — одна подсказка владельцу; темы записываются,
`last_contact` не меняется. На проде без согласия владельца не запускать: тестовых сообщений владельцу нет.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import statistics
import time
from datetime import datetime
from typing import Awaitable, Callable
from zoneinfo import ZoneInfo

import aiohttp

from . import claude_api, diary, fmt, marks, memory, life, texts, value
from . import usage as usage_mod
from .openai_api import (DEFAULT_API, LIGHT_MODEL, AdvisorError, ModelSchemaFailed, ModelTimeout, ModelTruncated,
                         ModelUnavailable, cost,
                         estimate, post, raise_for_stop)
from .search import norm
from . import behavior

_B = behavior.data("hints.json")  # LOG-26 этап 11: тексты поведения — в закрытом behavior/

log = logging.getLogger(__name__)

HINT_MODEL = LIGHT_MODEL  # лёгкая модель; с 10.12 ключу открыты и сильные (openai_api.STRONG_MODEL)
MAX_COMPLETION_TOKENS = 2500  # рассуждающая модель: запас под reasoning, иначе ответ пустой
MODEL_TIMEOUT = 60

FALLBACK_HOUR = 20  # пока записей мало — 20:00 по Никосии
HOUR_MIN_ENTRIES = 5
HOUR_LAST_ENTRIES = 20
HOUR_LOOKBACK_DAYS = 60
HOUR_RANGE = (life.WINDOW_HOURS[0], life.WINDOW_HOURS[1] - 1)  # чтобы отправка попала в окно 10–22

TOPICS_PER_HINT = 3
CANDIDATES = 6
ARCHIVE_HITS_TOLD = 2  # столько и больше записей нашлось по ключевым словам — тема уже рассказана
TOPIC_MAX_CHARS = 200

RECENT_ENTRIES = 5
RECENT_CHARS = 600
HOOKS = 3
HOOK_CHARS = 400
USED_TOPICS = 60

HINT_DIRECTIONS = _B["HINT_DIRECTIONS"]

# Стартовый список владельца (LOG-20): добор, когда модель дала меньше трёх свежих тем, и замена модели
# при её сбое. Порядок чередует направления; light — годится для бережного режима (LOG-12).
STARTER_TOPICS = _B["STARTER_TOPICS"]

# Тяжёлые записи без ответа модели (LOG-12, LOG-20): по корням слов — только для запасного пути.
HEAVY_ROOTS = _B["HEAVY_ROOTS"]

RETRY_NOTE = _B["RETRY_NOTE"]

INSTRUCTION = behavior.text("hints/INSTRUCTION.md")


# Structured outputs для Claude (LOG-21): та же форма, что просит INSTRUCTION; разбор — тот же parse_reply.
TOPICS_SCHEMA = {
    "type": "object",
    "properties": {
        "gentle": {"type": "boolean"},
        "topics": {"type": "array", "items": {
            "type": "object",
            "properties": {"text": {"type": "string"}, "keywords": {"type": "array", "items": {"type": "string"}}},
            "required": ["text", "keywords"],
            "additionalProperties": False,
        }},
    },
    "required": ["gentle", "topics"],
    "additionalProperties": False,
}


class HintError(Exception):
    pass


class HintTimeout(HintError, TimeoutError):
    """Таймаут вызова модели. Остаётся `HintError` для вызывающих, а `TimeoutError` нужен телеметрии:
    `usage.status_of` пишет такую строку `usage` со статусом timeout, а не error (LOG-26)."""


# --- чистые функции ------------------------------------------------------------

def usual_hour(created: list[float], tz: ZoneInfo) -> int:
    """Медиана местного часа последних записей; мало данных — 20. Всегда внутри окна 10–22."""
    if len(created) < HOUR_MIN_ENTRIES:
        return FALLBACK_HOUR
    hour = int(statistics.median_low(datetime.fromtimestamp(t, tz).hour for t in created))
    return min(max(hour, HOUR_RANGE[0]), HOUR_RANGE[1])


def switch_warning(now: float, last_contact: float | None, switch_state: dict) -> bool:
    """Основной рубильник уже предупреждает (или вот-вот начнёт) — сообщения первым молчат."""
    if last_contact is None:
        return False
    return (life.days_left(now, last_contact) <= life.WARN_DAYS[0]
            or switch_state.get("warn14_for") == last_contact)


def norm_topic(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", norm(text)).split())


def fresh_topics(candidates: list[dict], stored: set[str],
                 archive_hits: Callable[[list[str]], int]) -> tuple[list[dict], list[dict]]:
    """Делит кандидатов на новые и отброшенные: уже предлагали, нашлось в архиве или тема — для близких как читателей
    (темы нужны самому человеку, при любой передаче)."""
    seen = set(stored)
    ok, bad = [], []
    for c in candidates:
        key = norm_topic(c["text"])
        if not key or key in seen or value.readers(c["text"]) or archive_hits(c["keywords"] or [c["text"]]) >= ARCHIVE_HITS_TOLD:
            bad.append(c)
            continue
        seen.add(key)
        ok.append(c)
    return ok, bad


def heavy(recent: list[str]) -> bool:
    """Грубая замена флага модели для запасного пути: есть ли в последних записях тяжёлое."""
    text = norm(" ".join(recent))
    return any(r in text for r in HEAVY_ROOTS)


def starter_fill(need: int, taken: list[str], last_sent: dict[str, float], gentle: bool) -> list[str]:
    """`need` тем из стартового списка: давно не предлагавшиеся первыми, никогда не предлагавшиеся — раньше всех.

    Повторы разрешены (если весь список уже был, берутся самые давние); темы, уже взятые
    в эту подсказку (`taken`), не дублируются. В бережном режиме — только лёгкие.
    """
    skip = {norm_topic(t) for t in taken}
    pool = [(i, t) for i, (t, light) in enumerate(STARTER_TOPICS)
            if (light or not gentle) and norm_topic(t) not in skip]
    pool.sort(key=lambda it: (last_sent.get(norm_topic(it[1]), float("-inf")), it[0]))
    return [t for _, t in pool[:need]]


def build_prompt(recent: list[str], hooks: list[str], used: list[str], retry: bool = False) -> list[dict]:
    """В модель — только нужное для подбора: несколько последних записей, зацепки и прошлые темы."""
    def cut(t: str, n: int) -> str:
        t = t.strip()
        return t if len(t) <= n else t[:n] + "…"

    parts = [_B["prompt.recent"]]
    parts += [f"- {cut(t, RECENT_CHARS)}" for t in recent[:RECENT_ENTRIES]] or [_B["prompt.none"]]
    parts.append(_B["prompt.hooks"])
    parts += [f"- {cut(t, HOOK_CHARS)}" for t in hooks[:HOOKS]] or [_B["prompt.none"]]
    parts.append(_B["prompt.used"])
    parts += [f"- {t}" for t in used[-USED_TOPICS:]] or [_B["prompt.nothing"]]
    if retry:
        parts.append(RETRY_NOTE)
    system = INSTRUCTION.format(n=CANDIDATES, directions="; ".join(HINT_DIRECTIONS))
    return [{"role": "system", "content": system}, {"role": "user", "content": "\n".join(parts)}]


def parse_reply(content: str) -> tuple[bool, list[dict]]:
    """JSON модели → (бережно, [{text, keywords}]). Лишние поля отбрасываются."""
    try:
        data = json.loads(content)
    except (TypeError, ValueError):
        raise HintError("reply is not JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("topics"), list):
        raise HintError("no topics in reply")
    topics = []
    for t in data["topics"]:
        if not isinstance(t, dict) or not isinstance(t.get("text"), str) or not t["text"].strip():
            continue
        kws = t.get("keywords")
        kws = [k for k in kws if isinstance(k, str) and k.strip()] if isinstance(kws, list) else []
        topics.append({"text": " ".join(t["text"].split())[:TOPIC_MAX_CHARS], "keywords": kws[:3]})
    return data.get("gentle") is True, topics


def render(topics: list[str], gentle: bool, template: str | None = None) -> str:
    lines = "\n".join(f"{i}. {t}" for i, t in enumerate(topics, 1))
    return (template or (texts.HINT_GENTLE if gentle else texts.HINT)).format(topics=lines)


async def ask_model(session: aiohttp.ClientSession, api_key: str, messages: list[dict],
                    api: str = DEFAULT_API, budget=None, rec=None) -> tuple[bool, list[dict]]:
    """Один вызов chat completions. Ответ нигде не сохраняется и не логируется.

    `budget` (budget.Budget) — вызов идёт в потолок $15: резерв до вызова, цена по `usage` после;
    бюджет кончился — BudgetExhausted, вызова нет. Строка расхода — `usage` с задачей `hints` (LOG-26).
    Без бюджета (`--send-test`) строку пишет `rec` (`usage.Recorder`) вне потолка; без обоих — только вызов.
    """
    body = {"model": HINT_MODEL, "messages": messages, "max_completion_tokens": MAX_COMPLETION_TOKENS,
            "reasoning_effort": "low", "response_format": {"type": "json_object"}}

    async def call():
        try:
            async with post(session, api, "/v1/chat/completions", api_key, MODEL_TIMEOUT, json=body) as resp:
                if resp.status != 200:
                    raise HintError(f"HTTP {resp.status}")
                data = await resp.json(content_type=None)
        except TimeoutError as e:  # и aiohttp.ServerTimeoutError: он же ClientError — ловится раньше общей ветки
            raise HintTimeout(type(e).__name__) from None
        except (aiohttp.ClientError, ValueError) as e:
            raise HintError(type(e).__name__) from None
        return data, cost(HINT_MODEL, data.get("usage") if isinstance(data, dict) else None)

    if budget is None:
        data = await usage_mod.metered(rec, "hints", HINT_MODEL, call,
                                       lambda d: d.get("usage") if isinstance(d, dict) else None)
    else:
        chars = sum(len(str(m.get("content") or "")) for m in messages)
        data = await usage_mod.spend(budget, "hints", HINT_MODEL, estimate(HINT_MODEL, chars, MAX_COMPLETION_TOKENS),
                                     call, lambda d: d.get("usage") if isinstance(d, dict) else None)
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise HintError("no content in reply") from None
    return parse_reply(content)


async def ask_claude(claude, messages: list[dict], budget=None, rec=None) -> tuple[bool, list[dict]]:
    """Один вызов Claude Haiku (`claude_api.respond`, JSON по `TOPICS_SCHEMA`). Ответ не сохраняется и не логируется.

    Ключ, доступ к модели (`ModelUnavailable`) и отказ (`ModelRefused`) пробрасываются как есть: о них
    `Hints._pick` скажет владельцу. Остальное (5xx, 429, сеть, таймаут, обрезка, несошедшаяся схема) — `HintError`; таймаут —
    его подкласс `HintTimeout`, чтобы строка `usage` получила статус timeout (LOG-26).
    `budget` и `rec` — как у `ask_model`; таймаут оставляет резерв списанным (`billed`).
    """
    system, user = messages[0]["content"], messages[1]["content"]
    model = claude_api.LIGHT_MODEL
    fmt_ = {"type": "json_schema", "schema": TOPICS_SCHEMA}

    async def call():
        try:
            out = await claude_api.respond(claude, model, system, user, claude_api.HINT_MAX_OUTPUT,
                                           claude_api.LIGHT_EFFORT, timeout=MODEL_TIMEOUT, output_format=fmt_)
        except ModelUnavailable:
            raise
        except AdvisorError as e:
            err = (HintTimeout if isinstance(e, ModelTimeout) else HintError)(str(e))
            err.billed = e.billed
            raise err from None
        return out, cost(model, out[1])

    if budget is None:
        content, usage = await usage_mod.metered(rec, "hints", model, call, lambda r: r[1])
    else:
        chars = sum(len(str(m.get("content") or "")) for m in messages)
        content, usage = await usage_mod.spend(budget, "hints", model,
                                               claude_api.estimate(model, chars, claude_api.HINT_MAX_OUTPUT), call,
                                               lambda r: r[1])
    try:
        raise_for_stop(usage)
    except (ModelTruncated, ModelSchemaFailed) as e:
        raise HintError(str(e)) from None
    return parse_reply(content)


# --- побочные действия -----------------------------------------------------------

Ask = Callable[[list[dict]], Awaitable[tuple[bool, list[dict]]]]


class Hints:
    def __init__(self, cfg, db, tg, idx, ask: Ask, clock: Callable[[], float] = time.time, alerts=None):
        self.cfg = cfg
        self.db = db
        self.tg = tg
        self.idx = idx
        self.ask = ask
        self.clock = clock
        self.alerts = alerts  # alerts.Alerts (только при Claude); None — сбой модели только в журнал

    def _archive_hits(self, keywords: list[str]) -> int:
        """Сколько разных фрагментов архива нашлось хотя бы по одному ключевому слову (ИЛИ).

        Слова ищутся по отдельности: одна строка «бабушка деревня» в FTS5 — это И, и тема,
        о которой рассказывали без одного из слов, прошла бы фильтр.
        """
        found: set[tuple] = set()
        for kw in keywords:
            for hit in self.idx.words(kw, limit=ARCHIVE_HITS_TOLD):
                found.add((hit.get("day"), hit.get("time"), hit.get("text")))
            if len(found) >= ARCHIVE_HITS_TOLD:
                break
        return len(found)

    async def _pick(self) -> tuple[list[str], bool]:
        """Всегда три темы (LOG-20). Сначала модель: свежие темы, прошедшие оба фильтра; не хватило —
        ровно один повторный запрос с просьбой о других темах. Не хватило и тогда или модель недоступна
        (сбой, бюджет) — добор из `STARTER_TOPICS`, давно не предлагавшиеся первыми.
        """
        stored_rows = self.db.q("SELECT text, max(sent_at) AS at FROM hint_topics GROUP BY text ORDER BY min(id)")
        stored = {norm_topic(r["text"]) for r in stored_rows}
        last_sent: dict[str, float] = {}
        for r in stored_rows:
            k = norm_topic(r["text"])
            last_sent[k] = max(last_sent.get(k, 0.0), r["at"])
        used = [r["text"] for r in stored_rows]
        recent = [r["text"] for r in self.db.q(
            "SELECT text FROM entries WHERE text != '' AND source != 'advisor' ORDER BY created DESC LIMIT ?",
            RECENT_ENTRIES)]
        hooks = [t for t in (diary.owner_text(r["text"]) for r in self.db.q(
            "SELECT text FROM chunks ORDER BY random() LIMIT ?", HOOKS)) if t]
        kept: list[dict] = []
        rejected: list[dict] = []
        gentle = False
        for attempt in range(2):
            try:
                g, candidates = await self.ask(build_prompt(recent, hooks, used + [c["text"] for c in kept + rejected],
                                                            retry=attempt > 0))
            except asyncio.CancelledError:
                raise
            except Exception as e:  # сбой, бюджет, ответ не JSON — темы всё равно будут из списка
                log.info("hints: model unavailable (%s), starter topics", type(e).__name__)
                if self.alerts is not None:
                    await self.alerts.notify(e, "hints")
                break
            gentle = gentle or g
            # уже взятые и отброшенные по архиву — тоже «не предлагать», даже с другими ключевыми словами
            ok, bad = fresh_topics(candidates, stored | {norm_topic(c["text"]) for c in kept + rejected},
                                   self._archive_hits)
            kept += ok
            rejected += bad
            if len(kept) >= TOPICS_PER_HINT:
                break
        topics = [c["text"] for c in kept[:TOPICS_PER_HINT]]
        if len(topics) < TOPICS_PER_HINT:
            log.info("hints: %d fresh topics, starter list fills the rest", len(topics))
            # темы списка модель не видела: тяжёлые записи — только лёгкие, даже если модель не отметила
            gentle = gentle or heavy(recent)
            topics += starter_fill(TOPICS_PER_HINT - len(topics), topics, last_sent, gentle)
        return topics, gentle

    async def send_hint(self, template: str | None = None, stub: fmt.Stub | None = None) -> dict:
        """Подобрать три темы и отправить владельцу; темы записываются в `hint_topics`.

        `template` — свой текст сообщения с `{topics}`. `stub` — заглушка задачи «Тема для рассказа» (LOG-15):
        темы приходят новым сообщением, заглушка удаляется.
        """
        memory.watch(self.db)
        topics, gentle = await self._pick()
        memory.still(self.db)
        body = render(topics, gentle, template)
        text = body + "\n\n" + texts.CAPTION_HINT  # три короткие темы: ≤ 4096
        if stub is None:
            msg = await self.tg.send_message(self.cfg.owner_id, text)
        else:
            msg = {"message_id": await fmt.deliver_text(self.tg, self.cfg.owner_id, text, stub)}
        now = self.clock()
        with self.db.tx():
            marks.remember(self.db, [msg["message_id"]], "hint", body, now, now)
            for t in topics:
                self.db.ins("INSERT INTO hint_topics(text, sent_at) VALUES(?, ?)", t, now)
        return msg


# --- живая проверка ---------------------------------------------------------------

async def _send_test(cfg) -> int:
    from .db import Db
    from .search import Search
    from .telegram import Scoped, Telegram

    db = Db(cfg.db_path)  # LOG-40: `cfg` — ящик человека (`box.cli_config`), не корневой `data_dir/log.db`
    rec = usage_mod.Recorder(db, cfg.tz)  # LOG-26: строка usage `hints` в его ящике
    claude = claude_api.client(cfg.anthropic_key, cfg.anthropic_api) if cfg.anthropic_key else None  # как в main
    try:
        async with aiohttp.ClientSession() as session:
            async def ask(messages):
                if claude is not None:
                    return await ask_claude(claude, messages, rec=rec)
                return await ask_model(session, cfg.openai_key, messages, cfg.openai_api, rec=rec)

            # LOG-26 этап 11: CLI пишет только в чат человека ящика
            tg = Scoped(Telegram(session, cfg.telegram_token, cfg.telegram_api), {cfg.owner_id})
            hints = Hints(cfg, db, tg, Search(db), ask)
            msg = await hints.send_hint()
    finally:
        db.close()
        if claude is not None:
            await claude.close()
    if msg is None:
        print("ничего не отправлено")
        return 1
    print(f"отправлено человеку ящика, message_id={msg.get('message_id')}")
    return 0


def main(argv: list[str] | None = None) -> None:
    from .config import load_config

    ap = argparse.ArgumentParser(prog="python -m logbot.hints", description="Подсказки «о чём рассказать».")
    ap.add_argument("--send-test", action="store_true",
                    help="отправить одну подсказку человеку сейчас (не для прода без его согласия)")
    ap.add_argument("--uid", required=False, help="чей ящик: Telegram id, слово заявки или @ник (LOG-40)")
    args = ap.parse_args(argv)
    if not args.send_test or not args.uid:
        ap.print_help()
        return
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    cfg = load_config()
    if not cfg.telegram_token or not cfg.owner_id or not cfg.openai_key:
        raise SystemExit("Нужны TELEGRAM_BOT_TOKEN, OWNER_TELEGRAM_ID и OPENAI_API_KEY в окружении")
    from .box import cli_config

    raise SystemExit(asyncio.run(_send_test(cli_config(cfg, args.uid))))


if __name__ == "__main__":
    main()
