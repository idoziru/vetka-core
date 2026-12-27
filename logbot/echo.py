"""Отклик советчика на новую запись (LOG-16, SPEC §5б): по умолчанию сразу (решение владельца 14.12); в режиме
«Через 2 минуты» — 2 минуты тишины после записей → один отклик на все; «Не отвечать» — без отклика; см. «Режим отклика».

LOG-22 (решения владельца п. 11, 15, 17): перед откликом лёгкий слой (`memory.triage`: Haiku, без ключа Anthropic —
gpt-5-nano) решает, отвечать ли, и обновляет память (нити, договорённости, тяжесть, семена, сводку). Отклик молчит
на бытовые записи и на «не отвечай» / «просто в архив» (поле `reply` и страховка `memory.asked_silence`), а после
голосового от `LONG_VOICE_S` секунд ждёт `SILENCE_LONG` вместо `SILENCE`. Дневного предела откликов нет (LOG-51,
решение владельца 14.12: был «не больше 4 в день»; прежний `state.echo_daily` больше не читается). Сбой лёгкого слоя —
отвечать (при сомнении отвечает). Кризис (`crisis` или `memory.crisis_hint`) отвечает в обход молчания и порога
`BUDGET_SHARE`; при исчерпанном
потолке или ошибке сильной модели — фиксированный `texts.CRISIS_FALLBACK` без модели, не чаще раза в
`CRISIS_FALLBACK_EVERY` (`state.crisis_fallback_at`). Лёгкий слой работает до 100 % потолка, выше 80 % молчат
только некризисные отклики. Сводка и открытые нити (`memory.context_block`) идут в задание отклика.

Запись из Telegram (`intake.EntryIntake._new_entry`) вызывает `Echo.note`: текст, голос и фото с подписью
кладут id в пачку и сдвигают срок на `SILENCE`; фото без подписи, а также записи, получившиеся из
reply советчику, на приглашение «Спросить дневник» или на сам отклик, только сдвигают срок уже идущей пачки
(сами отклик не вызывают). Фоновый цикл (`Echo.run`, раз в `CHECK_EVERY`) по сроку решает (`decide`): ждать,
тихо пропустить или отправить. Нерасшифрованный голос ждётся до `VOICE_WAIT` от срока; потом — отклик на то,
что есть, а нет текста — тишина. Отклик шлёт `Advisor.echo` с подписью «↩️ Ответь… продолжим разговор» и
пометкой `state.echo_msgs` (LOG-18): reply на него — запись в дневник (продлевает рубильник), новый отклик она не
запускает, а с LOG-22 продолжает разговор с советчиком (`bot._question` → `jobs._followup`).

LOG-22 этап 2 (ответ владельца 4): память пишется всегда. Режим «Не отвечать» гасит только
сам отклик: `note` копит пачку при любом режиме, `tick` прогоняет лёгкий слой, а при режиме `OFF` снимает
пачку без сильной модели; кризис в этом режиме получает фиксированный `texts.CRISIS_FALLBACK` (безопасность
важнее настройки).

Режим отклика (решение владельца 14.12, п. 272; заменил выключатель `state.echo_on`) — `state.echo_mode`,
`mode`: `WAIT` «Через 2 минуты» — тишина `SILENCE` / `SILENCE_LONG` перед откликом; `NOW` «Сразу» (по умолчанию) —
срок пачки равен времени записи, `note` подталкивает цикл (`kick`), а запись, пришедшая, пока отклик готовится, его
отменяет: `tick` перед сильной моделью и перед отправкой (`Advisor.echo(ready=…)`) проверяет, не выросла ли пачка, и
тогда не шлёт и не снимает её — следующий шаг сразу отвечает одним откликом на всё; `OFF` «Не отвечать». Нет ключа
режима — по прежнему выключателю `state.echo_on`: выключен → `OFF`, иначе `NOW`. Решение владельца 14.12:
умолчание «Сразу» вместо «Через 2 минуты»; `state.echo_mode` пишет только выбор человека в мини-приложении, поэтому
выбравшие «Через 2 минуты» сами его сохраняют, а остальные без записи в базу получают «Сразу».

Первая запись после вопроса-истории (`proactive.take_deeper`, 24 ч) получает в отклик подсказку
`memory.HINT_DEEPER`: один вопрос вглубь. Пока ждёт пачка (`state.echo.ids`), сообщения первым (`proactive.py`) ждут
её разбора.

LOG-17 (советчик, этап 3): лёгкий слой получает ещё портрет и до 5 фрагментов архива (`Advisor.archive_for`, записи
старше недели без самой пачки) и отдаёт нужду, ход и проверенную находку; сильная модель получает их подсказками
(`memory.move_hints`), ход пишется под id отклика (`memory.note_move`: reply на отклик — реакция на этот ход), а отклик
с находкой становится корнем разговора, в котором находок больше не будет (`Advisor.echo`).

LOG-26 этап 0: пачка короче `SHORT_ENTRY_CHARS` знаков без кризисных корней (`is_short`) снимается молча, без лёгкого
слоя, поиска по архиву и сильной модели: на «ок» и «спасибо» вызов Haiku и Opus не окупается. Короткая запись о
тяжёлом состоянии («мне плохо», «тяжело») сюда не попадает (`heavy_short`, решение владельца 13.12).

Расход (SPEC §5б): лёгкий слой и сильная модель в общий потолок $15. Потрачено больше `BUDGET_SHARE` потолка, лимит
исчерпан — отклик не шлётся и не повторяется. Сбой, который может пройти сам (`retriable`), — одна повторная попытка
через `ERROR_RETRY_S` (`state.echo_retry`), потом пачка снимается: в журнал — только тип ошибки.
Решено отвечать — ответ уходит, даже если проверка забраковала оба варианта (`value._softest`). Ответа не будет —
обещание в строке подтверждения меняется на «Записала.» (`_silent`). Чем кончилась пачка — одной строкой в журнале.
Ключ, доступ к модели или отказ Claude — ещё и сообщение владельцу (`alerts`, раз в сутки на причину, LOG-21).
Рубильник (SPEC §6): отклик не признак связи (отметку связи модуль не ставит) и разрешён во время
предупреждений. Окно 10–22 не действует: это ответ на только что присланное.

LOG-51: отклик — ответ vetka, он тратит 1 ответ из лимита человека (`Advisor.echo` → `Advisor.charge` после
отправки); отменённый отклик режима «Сразу» и молчание тратят только $. Провайдер ИИ отказал из-за лимита кабинета
(`openai_api.ModelQuota`) — пачка не снимается: срок переносится на `QUOTA_RETRY_S`, человеку один раз на пачку
`ECHO_LATER` («запись сохранила, отвечу позже»; `state.echo_later` — последняя запись пачки, о которой сказали).

LOG-65: просьба рассказать о своём периоде, сказанная голосом без reply («как прошли мои последние недели?»), — не
запись, на которую нужен отклик: `tick` отдаёт её разговору (`_recap`), в любом режиме, даже «Не отвечать».

LOG-47: пачка с первой записью человека (`_has_first`) получает отклик всегда — это и есть «обычный ответ» на
первый разговор (подтверждения «✅ Сохранила…» у первой записи нет, `intake`); режим «Не отвечать» и порог 80 % действуют.

Состояние (SPEC §5) — `state.echo` `{"ids", "due", "last_id", "seen_id"}`: только id записей и время, без
текстов. `last_id` — последняя запись, на которую отклик реально ушёл (пишет только `_sent`); `seen_id` —
до какой записи пачки уже разобраны отправкой или тихим пропуском, всегда `seen_id >= last_id`. Новая
запись с id не больше `seen_id` — id, выданный заново после удаления последних записей: `note` опускает оба
знака ниже неё и берёт её в пачку. Пачка остаётся в state, пока отклик не отправлен: рестарт посреди вызова модели не
теряет отклик, а просрочка больше `STALE_AFTER` пропускается молча. `state.echo_mode` — режим из
мини-приложения (смена режима пачку не снимает). Решения — чистые функции (время аргументом),
побочные действия — `Echo`.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import replace
from datetime import datetime
from typing import Awaitable, Callable

from . import explain, facts, first21, fmt, helplines, helps, memory, recap, scope, texts, value, warm
from .openai_api import AdvisorError, ModelQuota, ModelRefused, ModelUnavailable
from .persona import OWNER
from .loops import Kick, LoopSpec, run_loop
from .marks import mark_echo
from .telegram import ForeignChat, TelegramBlocked, TelegramDeactivated, TelegramError
from . import behavior

_B = behavior.data("echo.json")  # LOG-26 этап 11: тексты поведения — в закрытом behavior/

log = logging.getLogger(__name__)

SILENCE = 120  # с тишины после последней записи
SILENCE_LONG = 300  # с тишины после длинного голосового (LOG-22, п. 11)
LONG_VOICE_S = 60  # голосовое от стольких секунд — длинное
CRISIS_FALLBACK_EVERY = 6 * 3600  # с между запасными кризисными текстами без модели
CRISIS_FALLBACK_KEY = "crisis_fallback_at"
VOICE_WAIT = 600  # с от срока: сколько ещё ждать расшифровку голоса
STALE_AFTER = 1800  # с от срока: позже (например, после долгого рестарта) отклик не шлётся
BUDGET_SHARE = 0.8  # потрачено больше этой доли потолка — отклики молчат, остаток разборам
CHECK_EVERY = 15  # с между проверками срока
SHORT_ENTRY_CHARS = 15  # LOG-26: пачка короче — молчание без лёгкого слоя и сильной модели (`is_short`)
# LOG-26 (решение владельца 13.12): короткая запись о тяжёлом состоянии не молчит — корни с начала слова, поэтому
# «неплохо» не считается; кризисные корни (`memory.CRISIS_ROOTS`) работают как раньше
HEAVY_SHORT_ROOTS = _B["HEAVY_SHORT_ROOTS"]
_HEAVY_SHORT_RE = re.compile(r"(?<![а-я])(?:" + "|".join(re.escape(r) for r in HEAVY_SHORT_ROOTS) + ")")
QUOTA_RETRY_S = 3600  # LOG-51: провайдер ИИ отказал из-за лимита кабинета — повтор отклика через час
ERROR_RETRY_S = 60  # сбой модели или Telegram — одна повторная попытка через столько секунд
RETRY_KEY = "echo_retry"  # id последней записи пачки, которой эта попытка уже дана
LATER_KEY = "echo_later"  # LOG-51: id последней записи пачки, которой уже ушло «отвечу позже»
STATE_KEY = "echo"
ON_KEY = "echo_on"  # прежний выключатель (до п. 272): читается, только пока нет `MODE_KEY`
MODE_KEY = "echo_mode"
WAIT, NOW, OFF = "wait", "now", "off"  # «Через 2 минуты», «Сразу», «Не отвечать»
MODES = (NOW, WAIT, OFF)  # порядок вариантов в «Настройках» (решение владельца 14.12): «Сразу» первым
LINE_KEY = "ack_line"  # строка подтверждения пачки: {"msg": id сообщения, "eid": запись пачки, "promise": обещан ли ответ}
FAILED_KEY = "echo_failed"  # LOG-90: id последней записи пачки, ответ на которую обещан, но не вышел


# --- чистые функции ----------------------------------------------------------------

def mode(db) -> str:
    """Режим отклика: `NOW`, `WAIT` или `OFF`. Нет ключа — по прежнему выключателю: выключен → `OFF`, иначе `NOW`
    (умолчание «Сразу» — решение владельца 14.12)."""
    m = db.get(MODE_KEY)
    if m in MODES:
        return m
    return OFF if db.get(ON_KEY) is False else NOW


def is_on(db) -> bool:
    """Отклик не выключен (режим не `OFF`)."""
    return mode(db) != OFF


def load(raw) -> dict:
    """`state.echo` → {"ids", "due", "last_id", "seen_id"}. Мусор и старый state без `seen_id` читаются мягко."""
    raw = raw if isinstance(raw, dict) else {}
    ids = [i for i in raw.get("ids") or [] if isinstance(i, int) and not isinstance(i, bool)]
    due = raw.get("due")
    last_id = raw.get("last_id") if isinstance(raw.get("last_id"), int) else 0
    seen_id = raw.get("seen_id") if isinstance(raw.get("seen_id"), int) else last_id
    return {"ids": ids, "due": float(due) if isinstance(due, (int, float)) else None,
            "last_id": last_id, "seen_id": max(seen_id, last_id)}


def wait_for(voice_seconds) -> int:
    """Тишина до отклика после записи: голосовое от `LONG_VOICE_S` секунд — `SILENCE_LONG`, иначе `SILENCE`
    (режим `NOW` её не ждёт: `Echo.note`)."""
    ok = isinstance(voice_seconds, (int, float)) and not isinstance(voice_seconds, bool)
    return SILENCE_LONG if ok and voice_seconds >= LONG_VOICE_S else SILENCE


def route(info: dict | None, text: str) -> tuple[bool, bool]:
    """Решение по пачке без учёта потолка → (отвечать, кризис).

    Кризис — по корням слов (`memory.crisis_hint`) или по лёгкому слою; он всегда даёт ответ. Иначе молчим, если
    лёгкий слой сказал «не отвечать» или в записи просьба не отвечать. Опасное («печка дымит») лёгкий слой бытовым не
    сочтёт: ответ будет (`value.hazard`, LOG-58); на постороннюю просьбу, просьбу о деле и вопрос о самой vetka — тоже (SPEC п. 61, 63). Сбой лёгкого слоя (`info is None`) —
    отвечать (п. 11). Тем же решением пользуется живой прогон эталонов (`voice_eval`)."""
    crisis = memory.crisis_hint(text) or bool(info and info["crisis"])
    silent = (info is not None and not info["reply"] and info.get("outside") in (None, "none", "part")
              and not value.hazard(text)) or memory.asked_silence(text)
    return crisis or not silent, crisis


def retriable(e: Exception) -> bool:
    """Сбой, который может пройти сам: сеть, таймаут, перегрузка модели, Telegram. Лимит, ключ, отказ модели, блокировка
    бота и ошибки в коде повтором не лечатся."""
    return isinstance(e, (AdvisorError, TelegramError)) and not isinstance(
        e, (ModelUnavailable, ModelRefused, TelegramBlocked, TelegramDeactivated, ForeignChat))


def is_short(text: str) -> bool:
    """LOG-26 этап 0: пачка короче `SHORT_ENTRY_CHARS` знаков без кризисных корней — молчание без вызовов модели
    (ни лёгкого слоя, ни поиска по архиву, ни отклика). Только для пачки отклика: в разговоре (`jobs.talk`) короткая
    реплика по-прежнему идёт в лёгкий слой — от `reaction=short` зависят тихое закрытие и отступ (LOG-23).
    Короткая запись о тяжёлом состоянии («мне плохо», «тяжело», «устала от всего») — не короткая: отклик как на
    обычную запись (`heavy_short`). Вопрос («Что ты умеешь?») — тоже: на него vetka отвечает (SPEC п. 63)."""
    text = text or ""
    return len(text.strip()) < SHORT_ENTRY_CHARS and not re.search(r"\w.*\?", text) and not memory.crisis_hint(text) \
        and not heavy_short(text)


def heavy_short(text: str) -> bool:
    """Признак тяжёлого состояния по корням `HEAVY_SHORT_ROOTS` (с начала слова, ё = е)."""
    return bool(_HEAVY_SHORT_RE.search((text or "").lower().replace("ё", "е")))


def decide(now: float, st: dict, rows: list) -> str:
    """"wait" | "skip" | "send" по сроку пачки и её существующим записям (удалённых в `rows` нет)."""
    due = st.get("due")
    if not rows or due is None:
        return "skip"
    if now < due:
        return "wait"
    if now > due + STALE_AFTER:
        return "skip"
    if any(r["tr_state"] == "pending" for r in rows) and now < due + VOICE_WAIT:
        return "wait"
    if not any((r["text"] or "").strip() for r in rows):
        return "skip"
    return "send"


def _without(st: dict, ids: list[int], sent: bool) -> dict:
    """Снять пачку `ids`: записи, пришедшие позже, остаются со своим сроком. `last_id` — только при отправке."""
    rest = [i for i in st["ids"] if i not in ids]
    top = max(ids, default=0)
    return {"ids": rest, "due": st["due"] if rest else None,
            "last_id": max(st["last_id"], top) if sent else st["last_id"],
            "seen_id": max(st["seen_id"], top)}


def ceil_minutes(seconds: float) -> int:
    """Секунды до срока → целые минуты вверх, не меньше 1: строка подтверждения называет число из кода."""
    return max(1, -int(-max(0.0, seconds) // 60))


def set_mode(db, how: str) -> None:
    """Режим из мини-приложения (`MODES`). Пачку не трогает (этап 2 LOG-22): лёгкий слой разберёт её и в режиме
    `OFF`, а сам отклик решается в `Echo.tick` по режиму на момент разбора."""
    if how not in MODES:
        raise ValueError(how)
    db.set(MODE_KEY, how)


# --- отклик ------------------------------------------------------------------------

class Echo:
    def __init__(self, cfg, db, advisor, budget, clock: Callable[[], float] = time.time, alerts=None):
        self.cfg = cfg
        self.db = db
        self.advisor = advisor
        self.budget = budget
        self.clock = clock
        self.alerts = alerts  # alerts.Alerts (только при Claude); None — ошибки только в журнал
        self.persona = getattr(cfg, "persona", None) or OWNER  # LOG-26 этап 4: подсказки и кризис по человеку
        # LOG-65: просьба рассказать о периоде голосом — ответ в разговоре (`jobs.Jobs.recap_entry`), а не отклик
        self.recap: Callable[[dict], Awaitable[str]] | None = None
        self.kick = Kick()  # режим `NOW`: запись и расшифровка голоса запускают шаг сразу (`loops.Dispatcher`)

    def _state(self) -> dict:
        return load(self.db.get(STATE_KEY))

    def note(self, eid: int, trigger: bool, wait: float = SILENCE) -> None:
        """Новая запись: `trigger` — в пачку и срок заново; иначе только срок заново, если пачка уже есть.

        Срок — `clock() + wait`, но не раньше уже назначенного: короткая запись после длинного голосового
        (`wait_for`, LOG-22) не сокращает его 5 минут. Режим `NOW`: `wait` — 0, цикл подталкивается (`kick`).

        С `trigger=True` вызывается только для только что созданной записи (`intake._new_entry`). Её id не
        больше `seen_id` лишь тогда, когда SQLite выдал id заново: `entries.id` без AUTOINCREMENT, и после
        удаления последних записей новая получает max(id)+1. Все записи с id ≥ `eid` к этому моменту удалены,
        поэтому водяные знаки опускаются до `eid - 1`, а удалённые id уходят из пачки.
        """
        if mode(self.db) == NOW:
            wait = 0
        st = self._state()
        if trigger:
            if eid <= st["seen_id"]:
                st["ids"] = [i for i in st["ids"] if i < eid]
                st["seen_id"] = eid - 1
                st["last_id"] = min(st["last_id"], eid - 1)
            if eid not in st["ids"]:
                st["ids"].append(eid)
        if not st["ids"]:
            return
        st["due"] = max(self.clock() + wait, st["due"] or 0)
        self.db.set(STATE_KEY, st)
        if wait <= 0:
            self.kick.set()

    def asked(self) -> float | None:
        """«Здоровье»: с какого времени пачка ждёт модель. None — ждать нечего: пачки нет, срок не подошёл, ещё не
        расшифрован голос или кончился лимит человека."""
        st = self._state()
        rows = [r for r in (self.db.entry(i) for i in st["ids"]) if r is not None]
        if decide(self.clock(), st, rows) != "send" or any(r["tr_state"] == "pending" for r in rows):
            return None
        return None if getattr(self.budget, "blocked", lambda: False)() else st["due"]

    def _grew(self, ids: list[int]) -> bool:
        """Режим `NOW`: пока готовился отклик на `ids`, в пачку пришла новая запись — отклик отменяется, следующий
        шаг ответит на всё сразу (решение владельца 14.12, п. 272)."""
        if mode(self.db) != NOW:
            return False
        grew = any(i not in ids for i in self._state()["ids"])
        if grew:
            self.kick.set()
        return grew

    def _drop(self, ids: list[int]) -> None:
        """Пачка разобрана без отклика: `seen_id` вперёд, `last_id` прежний."""
        self.db.set(STATE_KEY, _without(self._state(), ids, sent=False))
        self._forget_retry()

    async def _silent(self, ids: list[int], why: str, failed: bool = False) -> None:
        """Ответа на пачку не будет: снять её, обещание в строке заменить на «Записала.», а если ответ не вышел по сбою
        (`failed`) — на прямое «не получилось» (LOG-90 п. 6); в журнал — только причина."""
        log.info("echo: %d entries, no reply: %s", len(ids), why)
        if failed:
            self.db.set(FAILED_KEY, max(ids))
        self._drop(ids)
        await self._release_line(ids, failed=failed)

    def _retry(self, ids: list[int]) -> bool:
        """Сбой: первый раз — пачка остаётся, срок +`ERROR_RETRY_S`. False — попытка уже была (запись не участвует
        больше чем в двух платных вызовах подряд)."""
        told = self.db.get(RETRY_KEY)
        if isinstance(told, int) and told >= min(ids):
            return False
        self.db.set(RETRY_KEY, max(ids))
        st = self._state()
        st["due"] = self.clock() + ERROR_RETRY_S
        self.db.set(STATE_KEY, st)
        return True

    def _forget_retry(self) -> None:
        if self.db.get(RETRY_KEY) is not None:
            self.db.set(RETRY_KEY, None)

    def _sent(self, ids: list[int]) -> None:
        """Отклик ушёл: единственное место, где пишется `last_id`."""
        self.db.set(STATE_KEY, _without(self._state(), ids, sent=True))
        self._forget_retry()

    async def _later(self, ids: list[int], rows: list) -> None:
        """LOG-51: провайдер ИИ отказал из-за лимита кабинета — пачка остаётся, срок +`QUOTA_RETRY_S`; человеку один
        раз на пачку «запись сохранила, отвечу позже» (reply на последнюю запись)."""
        st = self._state()
        st["due"] = self.clock() + QUOTA_RETRY_S
        self.db.set(STATE_KEY, st)
        top = max(ids)
        told = self.db.get(LATER_KEY)
        if isinstance(told, int) and told >= top:
            return
        self.db.set(LATER_KEY, top)  # до отправки: сбой Telegram не даст серии
        try:
            await self.advisor.tg.send_message(self.cfg.owner_id, self.advisor.t.ECHO_LATER,
                                               reply_to=rows[-1]["tg_msg_id"])
        except Exception as e:
            log.warning("echo: later: %s", type(e).__name__)

    def _has_first(self, rows: list) -> bool:
        """LOG-47: в пачке первая запись человека из Telegram — отклик без молчания лёгкого слоя, порога короткой
        записи (порог 80 % потолка и режим «Не отвечать» действуют). Только у гостевой персоны, как в
        `intake._first_entry`."""
        if not self.persona.guest:
            return False
        row = self.db.one("SELECT min(id) AS id FROM entries WHERE source='tg'")
        return row is not None and row["id"] is not None and any(r["id"] == row["id"] for r in rows)

    # --- строка подтверждения: что будет дальше (решение владельца 14.12) -------------------------------------
    def forecast(self) -> tuple[str, int]:
        """Что будет с текущей пачкой, для строки подтверждения записи (`intake._ack_text`) → (вид, минуты).

        Вид: "wait" — отклик, скорее всего, придёт через `минуты` тишины (лёгкий слой может промолчать);
        "first" — в пачке первая запись человека, отклик придёт (`_has_first`); "now", "now_first" — то же в режиме
        `NOW`, без тишины (минуты 0); "off" — режим «Не отвечать»;
        "budget" — потрачено больше `BUDGET_SHARE` потолка или ответы кончились (LOG-51: дневного предела нет);
        "none" — пачки нет или она короткая (`is_short`): отклика не будет. Порядок проверок — как в `tick`.
        Это оценка на сейчас: режим, расход и пачка могут измениться до срока."""
        st = self._state()
        if not st["ids"] or st["due"] is None:
            return "none", 0
        rows = [r for r in (self.db.entry(i) for i in st["ids"]) if r is not None]
        if not rows:
            return "none", 0
        first = self._has_first(rows)
        pending_voice = any(r["tr_state"] == "pending" for r in rows)
        text = "\n".join(r["text"] or "" for r in rows)
        if not first and not pending_voice and is_short(text) and not warm.apology(text) \
                and not self._answers(warm.thread(self.db, rows), text) and explain.answer(self.db, text, self.clock()) != "yes":
            return "none", 0
        if not first and not pending_voice and is_short(text) and explain.answer(self.db, text, self.clock()) == "no":
            return "none", 0
        how = mode(self.db)
        if how == OFF:
            return "off", 0
        if getattr(self.budget, "blocked", lambda: False)() or self.budget.spent() > self.budget.cap * BUDGET_SHARE:
            return "budget", 0
        if how == NOW:
            return ("now_first" if first else "now"), 0
        return ("first" if first else "wait"), ceil_minutes(st["due"] - self.clock())

    async def hold_line(self, msg_id: int, promise: bool = True) -> None:
        """Новая строка подтверждения текущей пачки: прежняя строка той же пачки удаляется (в чате остаётся одна —
        у последней записи), новая запоминается, чтобы её убрал отклик. `promise` — в строке обещан ответ. Пачки уже
        нет (разобрана, пока строка отправлялась) — строка сразу как после разбора: ответ ушёл — удаляется, нет —
        обещание заменяется."""
        st = self._state()
        old = self.db.get(LINE_KEY)
        if isinstance(old, dict) and old.get("eid") in st["ids"] and old.get("msg") != msg_id:
            await self._delete(old.get("msg"))
        if st["ids"]:
            self.db.set(LINE_KEY, {"msg": msg_id, "eid": max(st["ids"]), "promise": promise})
        elif st["last_id"] and st["last_id"] == st["seen_id"]:
            await self._delete(msg_id)
        elif promise:
            await self._bare(msg_id, failed=self.db.get(FAILED_KEY) == st["seen_id"])

    async def _release_line(self, ids: list[int], delete: bool = False, failed: bool = False) -> None:
        """Пачка `ids` разобрана: строка её подтверждения больше не ждёт. `delete` — отклик ушёл новым сообщением
        (не правкой: правка в Telegram не приходит уведомлением), строку «отвечу через …» убираем. Ответа не будет —
        обещание в строке меняется на `ACK_BARE`, а строки без обещания («Не отвечать», лимит) остаются. Строку
        записи, пришедшей во время вызова модели (она не в `ids`), не трогаем."""
        line = self.db.get(LINE_KEY)
        if not isinstance(line, dict) or line.get("eid") not in ids:
            return
        self.db.set(LINE_KEY, None)
        if delete:
            await self._delete(line.get("msg"))
        elif line.get("promise", True):
            await self._bare(line.get("msg"), failed=failed)

    async def _bare(self, msg_id, failed: bool = False) -> None:
        """Строка с обещанием ответа → «Записала.» или `ACK_FAILED`; правка не удалась — строка удаляется."""
        if not isinstance(msg_id, int) or isinstance(msg_id, bool):
            return
        try:
            line = self.advisor.t.ACK_FAILED if failed else self.advisor.t.ACK_BARE
            await self.advisor.tg.edit_message_text(self.cfg.owner_id, msg_id, line)
        except Exception as e:
            log.warning("echo: edit ack line: %s", type(e).__name__)
            await self._delete(msg_id)

    async def _delete(self, msg_id) -> None:
        if not isinstance(msg_id, int) or isinstance(msg_id, bool):
            return
        try:
            await self.advisor.tg.delete_message(self.cfg.owner_id, msg_id)
        except Exception as e:  # строку могли удалить руками; отклик от этого не зависит
            log.warning("echo: delete ack line: %s", type(e).__name__)

    @staticmethod
    def _answers(live, text: str) -> bool:
        """Запись похожа на ответ: последнее сообщение нити спрашивало, а человек не закрыл тему и не отмахнулся, или он поправил имя
        (LOG-92): «записала» на такое не ответ."""
        return bool(live is not None and (value.asks(live["text"]) or warm.found("renames", text)) and not value.bare_ack(text) and not value.closes(text)
                    and not memory.asked_silence(text))

    async def _fixed(self, ids: list[int], rows: list, text: str, why: str) -> bool:
        """LOG-90: готовый ответ без модели (извинение, «уже на Диске»). Отправка — как у отклика."""
        try:
            sent = await self.advisor.send(fmt.esc(text), reply_to=rows[-1]["tg_msg_id"], mark=False, kind="echo", fixed=True)
        except Exception as e:
            log.warning("echo: %s: %s", why, type(e).__name__)
            await self._silent(ids, "error", failed=True)
            return False
        mark_echo(self.db, sent, self.clock())
        self._sent(ids)
        log.info("echo: %d entries, %s", len(ids), why)
        await self._release_line(ids, delete=True)
        return True

    async def _keep(self, st: dict, ids: list[int], rows: list, text: str) -> str:
        """«Это должно сохраниться» (LOG-90 п. 10) → "" (не наш случай), "wait" (запись ещё не на Диске), "unsent" (так и
        не легла: говорить, что она там, нельзя) или "sent"/"failed" (ответили готовым)."""
        if memory.crisis_hint(text) or not is_on(self.db):
            return ""
        state = warm.kept(self.db, rows, text)
        if state == "unsent" and self.clock() < st["due"] + warm.KEEP_WAIT:
            return "wait"
        if state != "saved":
            return state
        said = warm.kept_answer(self.db, rows, self.advisor.t)
        return "sent" if await self._fixed(ids, rows, said, "kept on drive") else "failed"

    async def _crisis_fallback(self, rows: list) -> bool:
        """Кризис, а сильная модель недоступна (потолок, ошибка): фиксированный текст без модели и без бюджета,
        не чаще раза в `CRISIS_FALLBACK_EVERY`. Отправка — как у отклика: reply на него — разговор."""
        if recap.heard(self.db, rows):
            await self._release_line([r["id"] for r in rows], delete=True)
            return True
        now = self.clock()
        last = self.db.get(CRISIS_FALLBACK_KEY)
        if isinstance(last, (int, float)) and 0 <= now - last < CRISIS_FALLBACK_EVERY:
            return False
        self.db.set(CRISIS_FALLBACK_KEY, now)  # до отправки: сбой Telegram не даст серии
        try:
            ids = await self.advisor.send(helplines.crisis_fallback(self.persona), reply_to=rows[-1]["tg_msg_id"],
                                          mark=False, kind="echo", covers=recap.cover(rows), speech=False, fixed=True)
        except Exception as e:
            log.warning("echo: crisis fallback: %s", type(e).__name__)
            return False
        mark_echo(self.db, ids, now)
        log.info("echo: crisis text sent")
        await self._release_line([r["id"] for r in rows], delete=True)
        return True

    async def tick(self) -> bool:
        """Одна проверка срока. True — отклик ушёл. Ошибки и лимит — тип ошибки в журнале, ошибки Claude
        о ключе, доступе и отказе — ещё и `alerts`."""
        st = self._state()
        if not st["ids"]:
            return False
        ids = list(st["ids"])
        memory.watch(self.db)  # LOG-85: стёрли что-то, пока готовится ответ, — он не уйдёт
        rows = [r for r in (self.db.entry(i) for i in ids) if r is not None]
        verdict = decide(self.clock(), st, rows)
        if verdict == "wait":
            return False
        if verdict == "skip":
            await self._silent(ids, "no text or too late", failed=bool(rows))
            return False
        rows = sorted(rows, key=lambda r: (r["created"], r["id"]))
        text = "\n".join(r["text"] or "" for r in rows)
        if await self._recap(rows):
            return False
        if warm.apology(text) and not memory.crisis_hint(text) and is_on(self.db) \
                and not getattr(self.budget, "blocked", lambda: False)():
            return await self._fixed(ids, rows, self.advisor.t.SORRY, "apology")
        kept = await self._keep(st, ids, rows, text)
        if kept in ("wait", "sent", "failed"):
            return kept == "sent"
        previous = None  # LOG-90 п. 6: «послушай предыдущее сообщение» — прошлая запись этого чата идёт в ответ первой
        if len(rows) == 1 and warm.asks_previous(text):
            previous = self.db.one("SELECT * FROM entries WHERE source='tg' AND id < ? ORDER BY id DESC LIMIT 1", rows[0]["id"])
        if previous is not None and not (previous["text"] or "").strip():  # без слов: более старую вместо неё не берём
            if previous["tr_state"] == "pending" and self.clock() < st["due"] + VOICE_WAIT:
                return False
            if is_on(self.db):
                return await self._fixed(ids, rows, self.advisor.t.PREVIOUS_UNHEARD, "previous unheard")
            previous = None
        if previous is not None:
            rows = [previous, *rows]
            text = "\n".join(r["text"] or "" for r in rows)
        first = self._has_first(rows)  # LOG-47: на первую запись человека vetka отвечает всегда
        now0 = self.clock()
        sess = memory.active_session(self.db, now0)
        paused = None if sess else memory.paused_session(self.db, now0)
        wants_more = bool(paused and value.wants_more(text) and not memory.asked_silence(text))
        closed = bool(sess and value.closes(text))
        if sess and (memory.asked_silence(text) or closed):
            memory.session_close(self.db, now0)
            sess = None
        owed = "" if closed else (memory.session_owed(self.db, sess, now0) if sess else memory.promised_last(self.db, rows, now0))
        if closed and len(text.strip()) <= 30 and not memory.crisis_hint(text) and not heavy_short(text) and "?" not in text:
            await self._silent(ids, "session closed")
            return False
        live = None if sess else warm.thread(self.db, rows)  # LOG-90 п. 2: нить без Reply
        answering = self._answers(live, text)
        said = explain.answer(self.db, text, now0)  # LOG-91: «да» на готовую строку вместо объяснения
        explain.heard(self.db, text, now0)
        if said == "no":
            explain.drop_retry(self.db)
            if is_short(text) and "?" not in text and not memory.crisis_hint(text) and not heavy_short(text):
                await self._silent(ids, "explanation not wanted")
                return False
        if is_short(text) and not first and not owed and not sess and not wants_more and not answering and said != "yes":  # LOG-26: «ок», «спасибо», «👍» — без лёгкого слоя, архива и сильной модели
            if paused and (value.closes(text) or value.bare_ack(text)):
                memory.session_close(self.db, now0)
            await self._silent(ids, "short batch")
            return False
        info = None
        if getattr(self.budget, "blocked", lambda: False)():  # LOG-26 этап 4: лимит гостя — без моделей
            self._drop(ids)
            held = getattr(self.budget, "held_now", None)  # LOG-52: строка `ACK_BUDGET` обещала ответ, когда лимит
            if held is not None:  # обновится, — пачка в накопленное (кризисные записи `GuestLimit` отсеет сам)
                held([r["id"] for r in rows])
            if not (memory.crisis_hint(text) and await self._crisis_fallback(rows)):
                await self._silent(ids, "limit reached")
            return False
        spent = self.budget.spent()  # порог 80 % — по расходу до этой пачки: лёгкий слой его не сдвигает
        if spent < self.budget.cap:  # лёгкий слой — до 100 % потолка: память и кризис (LOG-22)
            archive = await self.advisor.archive_for(text, {r["id"] for r in rows})  # LOG-17: находки
            info, _ = await asyncio.gather(memory.triage(self.advisor, rows, archive=archive), facts.read(self.advisor, rows))
            if self._grew(ids):  # режим `NOW`: до сильной модели — заново, вместе с новой записью
                return False
        reply, crisis = route(info, text)
        if sess and memory.asked_silence(text):
            memory.session_close(self.db, self.clock())
            sess = None
        story = len(text.strip()) >= warm.STORY_CHARS and not memory.asked_silence(text)  # LOG-90 п. 6: на рассказ отвечаем
        reply = reply or first or story or answering or said == "yes" or previous is not None or wants_more or bool(sess and not memory.asked_silence(text)) or bool(
            owed and not memory.asked_silence(text) and memory.promised_last(self.db, rows, self.clock(), memory.OWED_SOON))
        if crisis and recap.heard(self.db, rows):  # LOG-65: пока пачка ждала, о безопасности уже спросил рассказ о периоде
            log.info("echo: %d entries, no reply: safety already asked", len(ids))
            self._drop(ids)
            await self._release_line(ids, delete=True)
            return False
        if not is_on(self.db):  # этап 2: память разобрана, режим «Не отвечать»; кризис — фиксированный текст без модели
            self._drop(ids)
            if not (crisis and await self._crisis_fallback(rows)):
                await self._silent(ids, "replies are off")
            return False
        if not crisis:
            if spent > self.budget.cap * BUDGET_SHARE:
                await self._silent(ids, f"spent over {BUDGET_SHARE:.0%} of cap", failed=story)
                return False
            if not reply:
                await self._silent(ids, f"silent ({info['why'] if info else 'asked'})")
                return False
        now = self.clock()
        about, alone = scope.about(info["outside"] if info and not crisis else None)  # SPEC п. 63
        hints, single = [] if alone else memory.server_hints(self.db, now, self.cfg.tz, crisis, self.persona), False
        doubted, pattern, seen = False, None, ""
        sess_ctx, sess_hist, sess_asked, session_step, must_deliver, ask_last = "", [], 0, False, False, False
        root, n, soft = "", 0, {}
        about_him = explain.Plan(ban="crisis" if crisis else "", entries=tuple(ids))  # LOG-91: объяснение о самом человеке
        if live is not None and sess is None:
            root, n, _ = memory.talk_turn(self.db, live["message_id"])
        if alone:
            frame = value.Frame()
        elif not crisis:
            from .proactive import take_deeper  # поздний импорт: proactive импортирует этот модуль

            deeper = not sess and not (info and info.get("outside") in scope.REFUSED) and take_deeper(self.db, now)
            frame = memory.frame(self.db, info, text, now, self.cfg.tz, back=self.advisor.returns(), short=not deeper)
            # Блокер 4: кризис/потеря, явная просьба просто выговориться или новый прямой вопрос не наследуют прежнюю серию
            heavy_vent = bool(info and info.get("need") == "vent" and int(info.get("severity") or 0) >= 2)
            diverted = bool(sess and not value.wants_now(text) and (
                heavy_vent or value.asks_vent(text) or value.interrupts_session(text) or value.asks_help(text)))
            if frame.still or diverted:
                if sess:
                    memory.session_close(self.db, now)
                    sess = None
                owed = ""
            if (owed or sess or wants_more) and frame.size == "small":
                frame = replace(frame, size="day")
            hints += memory.style_hints(info, self.persona)
            doubted = memory.doubted(self.db)
            pattern = None if deeper or owed or sess or wants_more or frame.heavy or frame.angry or frame.still or value.grave(text) else facts.related(
                self.db, now, ids, datetime.fromtimestamp(now, self.cfg.tz).hour)
            if pattern is not None and (frame.joy or frame.size == "small"):  # в радости и на спокойную запись — только о хорошем
                pattern = pattern if pattern.good else None
                frame = replace(frame, size="day") if pattern is not None else frame
            # SPEC п. 80: первый ответ на запись; вопрос о прошлом, обещанное, активная сессия и специалист важнее
            about_him = explain.plan(self.db, text, info, frame, now, self.cfg.tz, entries=ids, busy=bool(owed or sess or wants_more),
                                     said=said)
            if about_him.mode:
                pattern = None
            frame = replace(frame, guess=not (owed or sess or live or wants_more or deeper or hints or pattern) and memory.may_guess(info, text, frame))
            hints += memory.move_hints(self.db, info, now, frame, persona=self.persona)  # LOG-17: нужда, ход, находка
            if deeper and not frame.still:  # первая запись после вопроса-истории: один вопрос вглубь (п. 12)
                hints.append(("deeper", self.persona.fill(memory.HINT_DEEPER)))
            frame = replace(frame, guess=frame.guess and not any(k.startswith("like_help") for k, _ in hints))
            single = frame.guess and memory.single(self.db, rows)
            if frame.guess:
                hints.append(memory.guess_hint(single, int(rows[-1]["created"]), self.persona, doubted))
            if pattern is not None:
                seen = facts.hint(self.db, pattern, self.persona.fill)
                hints = [h for h in hints if h[0] not in ("move", "need_ask", "tip_joy")] + [("pattern", seen)]
            if value.tired(text) and pattern is None and not (sess or frame.still or frame.heavy or frame.size == "small" or value.grave(text)):
                hints.append(("tired", self.persona.fill(memory.tired_hint(self.db, now))))
            mine = first21.echo_hints(self.db, text, now, self.cfg.tz,  # LOG-89: первые недели — пара слов, ночь, его же хорошее
                                      calm=not (frame.still or frame.heavy or value.grave(text) or value.loss(text) or heavy_short(text)),
                                      quiet=bool(sess or owed or wants_more or deeper), persona=self.persona)
            if any(k == "f21_good" for k, _ in mine):
                hints = [h for h in hints if h[0] != "tired"]  # его собственное хорошее точнее общей радости
            hints += mine
            if sess is not None:
                sess_ctx, prior = memory.session_context(self.db, sess, now)
                sess_hist = [*prior, ("vetka", sess_ctx)] if sess_ctx else prior
                sess_asked = max(value.asked_run([t for who, t in sess_hist if who == "vetka"]), int(sess.get("asked", 0)))
                if closed:
                    memory.session_close(self.db, now)
                    sess = None
                elif owed:
                    must_deliver, ask_last, _ = memory.session_plan(sess, sess_ctx, text, sess_asked)
                    if about_him.mode:  # LOG-91: попросил объяснить посреди разговора — объяснение и сразу обещанное
                        must_deliver, ask_last = True, False
                    if must_deliver:
                        memory.session_force(self.db, sess)
                    session_step = not must_deliver
                    hints = [h for h in hints if h[0].partition(":")[0] not in memory.OWED_DROP]
                    if must_deliver:
                        tpl = memory.HINT_OWED_UNKNOWN if value.unknown(text) else memory.HINT_OWED_NOW if value.wants_now(text) else memory.HINT_OWED
                        hints = memory._drop_back(hints, self.persona)
                        hints.append(("owed", self.persona.fill(tpl).replace("{text}", owed)))
                        hints.append(("session_choice", self.persona.fill(memory.HINT_SESSION_CHOICE)))
                        hints.append(("ask_enough", self.persona.fill(memory.HINT_ASK_ENOUGH)))
                        sess_asked = max(sess_asked, value.ASKED_MAX)
                    else:
                        hints.append(("session_step", self.persona.fill(memory.HINT_SESSION_STEP).format(
                            turn=int(sess.get("turns", 1)) + 1, text=owed)))
                        if ask_last:
                            hints.append(("ask_last", self.persona.fill(memory.HINT_ASK_LAST)))
            elif wants_more and not frame.still:
                hints = [h for h in hints if h[0].partition(":")[0] not in memory.OWED_DROP]
                hints.append(("session_new", self.persona.fill(memory.HINT_SESSION_NEW)))
            elif owed:
                if value.wants_now(text):
                    must_deliver = True
                    hints = memory._drop_back([h for h in hints if h[0].partition(":")[0] not in memory.OWED_DROP], self.persona)
                    hints.append(("owed", self.persona.fill(memory.HINT_OWED_NOW).replace("{text}", owed)))
                    hints.append(("session_choice", self.persona.fill(memory.HINT_SESSION_CHOICE)))
                    hints.append(("ask_enough", self.persona.fill(memory.HINT_ASK_ENOUGH)))
                    sess_asked = value.ASKED_MAX
                else:
                    hints.append(("owed", self.persona.fill(memory.HINT_OWED_ENTRY).replace("{text}", owed)))
            if live is not None and sess is None:
                sess_hist = warm.clip([*memory.talk_history(self.db, root, live["message_id"], now), ("vetka", live["text"])])
                sess_ctx = "" if owed else sess_hist[-1][1]  # обещанное за ответ проверка судит как для новой записи
                hints.append(warm.hint("thread", self.persona))
            if previous is not None:
                hints.append(warm.hint("previous", self.persona))
            if kept == "unsent":
                hints.append(warm.hint("keep_unsent", self.persona))
            elif not kept and warm.found("keep", text):
                hints.append(warm.hint("keep_maybe", self.persona))
            said_run = warm.asked(self.db, now)  # LOG-90 п. 1: сколько уже спрашивали подряд, с Reply и без
            more, soft = warm.reply_hints(self.db, text, frame, said_run, now, self.persona,
                                          severity=int(info.get("severity") or 0) if info else 0)
            hints += more
            if soft or about_him.mode:
                sess_asked = max(sess_asked, said_run)
            if soft.get("guess_why"):
                doubted = False  # здесь «могу ошибаться» нужно и второй раз подряд
                frame = replace(frame, guess=False)
                hints = [h for h in hints if h[0] != "guess"]
            past = explain.records(self.db, about_him, await self.advisor.own_records(about_him), now) if about_him.mode else ""  # LOG-92
            hints, soft = explain.hints(hints, soft, about_him, self.persona, max(sess_asked, said_run), bool(owed), past)
            about_him = explain.tip_due(about_him, hints)
            if about_him.mode:
                doubted, single = False, False
            frame = replace(memory.settle(explain.shape(frame, about_him), hints), about=bool(about))
        else:
            frame = value.Frame()
            if sess or paused:
                memory.session_close(self.db, now)
                sess = None
            helps.cancel(self.db, now)  # кризис увидели и без лёгкого слоя: к предложенному раньше не возвращаемся
        explain.note_plan(about_him)
        finding = info.get("finding") if info and any(k == "finding" for k, _ in hints) else None
        delivery_meta, explain_meta = {}, {}
        try:
            calm = not crisis and not (frame.heavy or frame.still)
            sent = await self.advisor.echo(rows, memory.context_block(self.db, memory.local_day(now, self.cfg.tz),
                                                                      now=now, topic=text, calm=calm),
                                           memory.hints_text(hints), finding=finding,
                                           ready=lambda: not self._grew(ids), check=not crisis, crisis=crisis, frame=frame,
                                           about=about, alone=alone, owed="" if crisis or alone else owed, single=single, doubted=doubted, pattern=seen,
                                           history=sess_hist, context=sess_ctx, asked=sess_asked, session_step=session_step,
                                           must_deliver=must_deliver, ask_last=ask_last, delivery_meta=delivery_meta, soft=soft,
                                           delivery_promise=owed if sess else "", explain_meta=explain_meta)
        except ModelQuota as e:  # LOG-51: кабинет провайдера упёрся в лимит — запись сохранена, ответ позже
            log.warning("echo: provider quota")
            if crisis:  # кризису — фиксированный текст сейчас, а не «отвечу позже»
                self._drop(ids)
                if not await self._crisis_fallback(rows):
                    await self._silent(ids, "provider quota", failed=True)
            else:
                await self._later(ids, rows)
            if self.alerts is not None:
                await self.alerts.notify(e, "echo")
            return False
        except Exception as e:  # BudgetExhausted, ошибка модели или Telegram: платный вызов повторяется не больше раза
            log.warning("echo: %s", type(e).__name__)
            if not crisis and retriable(e) and self._retry(ids):
                log.info("echo: %d entries, retry in %d s", len(ids), ERROR_RETRY_S)
                return False  # строка «сейчас отвечу» пока правда
            self._drop(ids)  # до сообщения: отмена посреди него не вернёт пачку к повтору
            if crisis and await self._crisis_fallback(rows):
                return False
            await self._silent(ids, "error", failed=True)
            if self.alerts is not None:
                await self.alerts.notify(e, "echo")
            return False
        if sent is None:  # режим `NOW`: пачка выросла, пока готовился ответ — не шлём и не снимаем
            return False
        if not sent:
            await self._silent(ids, "no text", failed=True)
            return False
        memory.hints_sent(self.db, hints, now)
        first21.hints_sent(self.db, hints, now)
        sent_text = memory.sent_text(self.db, sent)
        explain.note_sent(self.db, about_him, sent, sent_text, text, now, failed=explain_meta.get("failed") is True,
                          given=explain_meta.get("given") is True)
        if pattern is not None and any(k == "pattern" for k, _ in hints) and facts.said(self.db, pattern, sent_text):
            facts.mark_told(self.db, pattern, now)
        if sess is None and not alone:  # LOG-90: отклик — тоже обмен нити: следующая запись и Reply его продолжат
            talk_to = live["message_id"] if live is not None else None
            if not crisis and not frame.still and not wants_more and not about_him.mode and value.owes(sent_text):  # короткая сессия — своя нить
                root, n, talk_to = "", 0, None
            root = root or str(sent[0])
            for r in rows[:-1]:
                memory.talk_log(self.db, root, talk_to, r["id"], [])
            memory.talk_log(self.db, root, talk_to, rows[-1]["id"], sent)
            memory.talk_register(self.db, root, n, sent, False, now)
        if not crisis and not alone:
            if sess is not None:
                delivered = delivery_meta.get("confirmed") is True
                current = memory.active_session(self.db, self.clock(), sess["root"])
                if current is not None and current.get("last_msg") == sess.get("last_msg"):
                    memory.talk_log(self.db, sess["root"], sess["last_msg"], rows[-1]["id"], sent)
                    memory.talk_register(self.db, sess["root"], int(sess.get("turns", 1)), sent, False, now)
                    memory.session_advance(self.db, sess["root"], sent, rows[-1]["id"], sent_text, delivered=delivered, now=now,
                                           expected_last=sess.get("last_msg"))
            elif not frame.still and not wants_more and not about_him.mode and value.owes(sent_text):
                memory.session_start(self.db, root, sent, rows[-1]["id"], sent_text, now)
            elif paused:
                memory.session_close(self.db, now)
        memory.note_move(self.db, sent, info.get("move") if info and not crisis and not alone else None, now)
        self._sent(ids)
        log.info("echo: %d entries, reply sent", len(ids))
        await self._release_line(ids, delete=True)
        return True

    async def _recap(self, rows: list) -> bool:
        """LOG-65: в пачке просьба рассказать о периоде (голос без reply; текст до пачки не доходит) — она уходит в
        разговор, остальные записи пачки ждут своего отклика. Лимит человека кончился — как раньше; в пачке кризис —
        тоже: он не ждёт ни рассказа, ни свободной задачи. True — шаг закончен."""
        if self.recap is None or getattr(self.budget, "blocked", lambda: False)():
            return False
        if any(memory.crisis_hint(r["text"]) for r in rows):
            return False
        today = datetime.fromtimestamp(self.clock(), self.cfg.tz).date()
        row = next((r for r in rows if recap.asked(r["text"], today)), None)
        if row is None:
            return False
        if await self.recap(row) != "full":  # три задачи в работе — пачка подождёт следующей проверки
            self._drop([row["id"]])
            line, left = self.db.get(LINE_KEY), self._state()["ids"]
            if left and isinstance(line, dict) and line.get("eid") == row["id"]:
                self.db.set(LINE_KEY, {**line, "eid": max(left)})  # строка «отвечу через …» — теперь об оставшихся
            else:
                await self._release_line([row["id"]], delete=True)
        return True

    async def _loop_step(self) -> None:
        try:
            memory.cleanup(self.db, self.clock(), self.cfg.tz)  # сроки памяти (LOG-22), не чаще раза в час
        except Exception as e:
            log.error("memory cleanup: %s", type(e).__name__)
        await self.tick()

    def loop_spec(self) -> LoopSpec:
        """Сроки памяти и отклик (LOG-26: исполняет `loops.Dispatcher`): сразу после старта, затем раз в `CHECK_EVERY`
        или сразу по `kick` (режим `NOW`)."""
        return LoopSpec("echo", self._loop_step, CHECK_EVERY, kick=self.kick, label="echo tick")

    async def run(self, stop: asyncio.Event) -> None:
        await run_loop(self.loop_spec(), stop)
