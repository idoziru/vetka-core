"""Светофоры раздела «Здоровье» веб-админки: правила без сети, баз и текстов.

Каждая функция ниже получает готовые числа и возвращает `Light`: уровень (`ok`, `warn`, `bad`, `none`), ключ текста и
подстановки. Формулировки — в `behavior/admin.json` (`HEALTH_ITEMS`), сбор чисел и вёрстка — в `admin.py`. `none` —
данных нет или они устарели: зелёным такой показатель не бывает. `idle` — данных нет, потому что проверять пока
нечего (задача ждёт первого запуска и не опоздала; к ИИ никто не обращался): на странице он тоже «Нет данных», но на
итог не влияет. `overall` — общий итог: худший из остальных показателей, `none` в нём даёт жёлтый.

Откуда пороги. Взяты из уже действующих проверок: `alerts.EVERY` (сутки) и причины отказа кабинета ИИ, после которых
админу пишут сразу; `box.POLL_DEADLINE` и `box.STUCK_WARN` (приходят в `telegram` аргументами); `heirs.KEEPER_STALE`,
`heirs.CRON_STALE`, `heirs.CLOCK_SKEW`; `mail.STALE_ADMIN`; застрявшая очередь на Диск — тот же порог, после которого
человеку уходит сообщение (его применяет `Box.health`).
Предложены вместе с этим модулем, до него их не было: `FAILS_BAD`, `LATE`, `LONG_STEP`, `POLL_BAD`, `KEEPER_BAD`,
`VOICE_STALE`, `DRIVE_MANY`, `ASK_WARN`, `ASK_BAD`, `COPY_WARN`, `COPY_BAD`, `COPY_CHECK`.

`Watch` — последний удачный и неудачный вызов внешней службы (модель, расшифровка). Хранится в `control.state`, чтобы
после перезапуска светофор не начинал с пустого места. Там только время, счётчик и причина: ни id, ни текста.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from . import alerts, heirs
from .openai_api import ModelQuota, ModelTimeout, ModelUnavailable

log = logging.getLogger(__name__)

OK, WARN, BAD, NONE, IDLE = "ok", "warn", "bad", "none", "idle"
ORDER = {BAD: 0, WARN: 1, NONE: 2, IDLE: 3, OK: 4}  # порядок на странице: сломанное выше всего

FAILS_BAD = 3  # сбоев подряд, после которых это уже не случайность (столько же попыток у расшифровки голоса)
LATE = 120.0  # с: задача должна была начаться и не началась — планировщик стоит
LONG_STEP = 1800.0  # с: один шаг идёт дольше — похоже, завис (самый долгий вызов модели — 5 минут)
POLL_BAD = 300.0  # с без ответа Telegram: люди уже пишут в пустоту
KEEPER_BAD = min(heirs.PERSON_WARN_DAYS) * 86400.0  # с: дольше — пропадёт последнее предупреждение человеку
AI_STALE = float(alerts.EVERY)  # с без обращений к модели: прошлый успех больше ничего не доказывает
VOICE_STALE = 7 * 86400.0  # с без голосовых: их присылают не каждый день
DRIVE_MANY = 3  # застряло столько дневников и не меньше половины всех — дело не в одном человеке
ASK_WARN = 300.0  # с: запись ждёт вызова дольше самого долгого вызова модели или расшифровки
ASK_BAD = FAILS_BAD * ASK_WARN  # с: за это время прошли бы три попытки подряд
COPY_WARN = 3  # интервалов расписания без новой копии: пропущены две подряд, одна бывает из-за обрыва связи
COPY_BAD = 6  # интервалов: пропущены пять подряд; в расписании «раз в 5 минут» это полчаса записей под угрозой
COPY_CHECK = 3 * 120.0  # с: три проверки подряд (`copies.CHECK_EVERY`) не удались — о копиях данных нет
HARD = frozenset({"key", "model", "quota"})  # сами не проходят: сломано с первого отказа (`alerts.reason`)
SAVE_EVERY = 600.0  # с: успехи подряд пишутся в базу не чаще


@dataclass
class Light:
    level: str
    key: str  # вариант текста в `HEALTH_ITEMS[показатель]`
    fields: dict[str, Any] = field(default_factory=dict)  # подстановки; секунды — числом, словами их делает админка


def _num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def reason_of(e: BaseException) -> str:
    """Причина сбоя службы: `quota`, `key`, `model`, `timeout` или `error`."""
    if isinstance(e, ModelQuota):
        return "quota"
    if isinstance(e, ModelUnavailable):
        return e.reason
    return "timeout" if isinstance(e, (ModelTimeout, TimeoutError)) else "error"


class Watch:
    """Следит за вызовами одной службы. `errors` — какие исключения считать её сбоем, `ignore` — тексты ошибок, в
    которых виноват сам запрос (битый файл). Учёт вызов не роняет и ничего в нём не меняет."""

    def __init__(self, control, key: str, errors: type[BaseException], ignore: frozenset[str] = frozenset(),
                 clock: Callable[[], float] = time.time):
        self.control = control
        self.key = key
        self.errors = errors
        self.ignore = ignore
        self.clock = clock
        saved = control.get_state(key)
        self.state: dict = saved if isinstance(saved, dict) else {}
        self._saved_at = 0.0

    def _save(self) -> None:
        try:
            self.control.set_state(self.key, self.state)
            self._saved_at = self.clock()
        except Exception as e:  # учёт не роняет вызов
            log.warning("health: %s: %s", self.key, type(e).__name__)

    def ok(self) -> None:
        was = self.state.get("fails")
        self.state = {"ok_at": self.clock(), "fails": 0, "reason": ""}
        if was or not 0 <= self.clock() - self._saved_at < SAVE_EVERY:
            self._save()

    def fail(self, reason: str) -> None:
        self.state = {**self.state, "fails": int(self.state.get("fails") or 0) + 1, "reason": reason}
        self._save()

    async def run(self, call: Awaitable) -> Any:
        try:
            out = await call
        except self.errors as e:
            if str(e) not in self.ignore:
                self.fail(reason_of(e))
            raise
        self.ok()
        return out


# --- показатели ---------------------------------------------------------------------------------------------------

def access(stopped: bool) -> Light:
    return Light(BAD, "stopped") if stopped else Light(OK, "ok")


def telegram(enabled: bool, live: dict | None, deadline: float, stuck_warn: float, denied: bool = False) -> Light:
    """`live` — `Poller.liveness()`: секунд с запуска (`up`), с последнего ответа (`ok`) и сколько ждёт самое старое
    необработанное сообщение (`stuck`). `denied` — Telegram не принимает токен бота (LOG-62)."""
    if not enabled:
        return Light(BAD, "off")
    if denied:
        return Light(BAD, "token")
    if live is None or live["up"] is None:
        return Light(NONE, "none")
    age = live["ok"]
    f = {"age": live["up"] if age is None else age, "stuck": live["stuck"]}
    if age is None and f["age"] <= deadline:
        return Light(NONE, "none", f)
    if f["age"] > POLL_BAD:
        return Light(BAD, "silent", f)
    if f["age"] > deadline:
        return Light(WARN, "late", f)
    return Light(WARN, "stuck", f) if live["stuck"] >= stuck_warn else Light(OK, "ok", f)


def service(has_key: bool, state: dict | None, now: float, stale: float, asked: float | None = None) -> Light:
    """Служба под `Watch`: ИИ или расшифровка голоса. `asked` — с какого времени чья-то запись ждёт вызова. Удачных
    вызовов давно не было: никто не ждёт — проверять нечего, ждут дольше одного вызова — внимание или сломано."""
    if not has_key:
        return Light(BAD, "no_key")
    st = state if isinstance(state, dict) else {}
    fails, ok_at = st.get("fails") or 0, st.get("ok_at")
    f = {"fails": fails, "reason": st.get("reason") or "—"}
    if fails and st.get("reason") in HARD:
        return Light(BAD, st["reason"], f)
    if fails >= FAILS_BAD:
        return Light(BAD, "failing", f)
    if fails:
        return Light(WARN, "failed", f)
    if _num(ok_at) and 0 <= now - ok_at <= stale:
        return Light(OK, "ok", f)
    if _num(ok_at) and ok_at > now:  # часы переводили: когда был успех, неизвестно
        return Light(NONE, "stale", f)
    if asked is not None and now - asked > ASK_WARN:
        return Light(BAD if now - asked > ASK_BAD else WARN, "waiting", {**f, "age": now - asked})
    return Light(IDLE, "stale" if _num(ok_at) else "none", f)


def asr(on: bool, installed: bool, state: dict | None, now: float, stale: float) -> Light:
    """Своя расшифровка (LOG-677). Хуже «внимания» не бывает: голосовые в это время расшифровывает запасная."""
    if not on:
        return Light(IDLE, "off")
    if not installed:
        return Light(WARN, "missing")
    st = state if isinstance(state, dict) else {}
    fails, ok_at = st.get("fails") or 0, st.get("ok_at")
    f = {"fails": fails, "reason": st.get("reason") or "—"}
    if fails:
        return Light(WARN, "failing" if fails >= FAILS_BAD else "failed", f)
    if _num(ok_at) and 0 <= now - ok_at <= stale:
        return Light(OK, "ok", f)
    return Light(IDLE, "none", f)


def voice(paid: Light, own: Light) -> Light:
    """Расшифровка через OpenAI (`service`). Пока своя работает (`own` зелёный), её поломка людей не касается:
    сломана только запасная."""
    return Light(WARN, "reserve", paid.fields) if paid.level == BAD and own.level == OK and paid.key != "waiting" else paid


def backups(view: dict | None) -> Light:
    """`view` — `copies.Copies.view`; None — копии здесь никто не делает. Копия старая, но процесс запущен недавно
    (машина простаивала) — внимание, пока не подойдёт срок первой новой."""
    if view is None:
        return Light(NONE, "off")
    f = {"age": view["age"], "every": view["every"], "error": view["error"] or "—"}
    if view["checked"] is None:
        return Light(NONE, "unseen" if view["error"] else "none", f)
    if not 0 <= view["checked"] <= COPY_CHECK:
        return Light(NONE, "unseen", f)
    if view["state"] == "lost":
        return Light(BAD, "lost", f)
    warn, bad = COPY_WARN * view["every"], COPY_BAD * view["every"]
    if view["state"] == "missing":
        return Light(BAD, "missing", f) if view["up"] > warn else Light(NONE, "first", f)
    age = view["age"] - view["checked"]  # на момент проверки: копию, сделанную после неё, ещё не видели
    if age < -heirs.CLOCK_SKEW:
        return Light(NONE, "unseen", f)
    if age <= warn:
        return Light(OK, "ok", f)
    if view["up"] <= warn:
        return Light(WARN, "restart", f)
    return Light(BAD if age > bad else WARN, "old", f)


def drive(configured: bool, boxes: list[dict]) -> Light:
    """`boxes` — `Box.health()` каждого дневника: `queue` — записей в очереди, `stuck` — отправка застряла."""
    stuck = sum(bool(b["stuck"]) for b in boxes)
    f = {"boxes": len(boxes), "queue": sum(b["queue"] for b in boxes), "stuck": stuck}
    if not configured:
        return Light(BAD, "off", f)
    if not boxes:
        return Light(NONE, "none", f)
    if stuck >= DRIVE_MANY and stuck * 2 >= len(boxes):
        return Light(BAD, "many", f)
    return Light(WARN, "stuck", f) if stuck else Light(OK, "ok", f)


def keeper(configured: bool, seen: Any, cron_ms: Any, now: float) -> Light:
    """`seen` — когда хранитель отвечал последний раз, `cron_ms` — когда он сам проверял сроки (мс)."""
    if not configured:
        return Light(WARN, "off")
    if not _num(seen) or now - seen < -heirs.CLOCK_SKEW:
        return Light(NONE, "none")
    age = max(0.0, now - seen)
    if age > heirs.KEEPER_STALE:
        return Light(BAD if age > KEEPER_BAD else WARN, "silent", {"age": age})
    if not _num(cron_ms):
        return Light(NONE, "no_cron", {"age": age})
    cron = max(0.0, now - cron_ms / 1000)
    if cron > heirs.CRON_STALE:
        return Light(BAD if cron > KEEPER_BAD else WARN, "cron", {"age": age, "cron": cron})
    return Light(OK, "ok", {"age": age})


def mail(configured: bool | None, stats: dict) -> Light:
    """`stats` — `Control.mail_stats`: не ушло за неделю (`failed`), из них подряд в конце (`streak`), ждут (`waiting`)."""
    if configured is None:
        return Light(NONE, "none", stats)
    if not configured:
        return Light(WARN, "off", stats)
    if stats["streak"] >= FAILS_BAD:
        return Light(BAD, "failing", stats)
    return Light(WARN, "failed", stats) if stats["failed"] else Light(OK, "ok", stats)


def loop(rows: list[dict]) -> Light:
    """Одна фоновая задача: строки `Dispatcher.snapshot` всех дневников с этим именем → худшая из них. Дневник, где
    задача ещё не запускалась, не мешает остальным; не запускалась нигде и не опоздала — ждёт своего срока."""
    f = {"runs": sum(r["runs"] for r in rows), "errors": sum(r["errors"] for r in rows),
         "last": next((r["last_error"] for r in rows if r["fails"]), None)
         or next((r["last_error"] for r in rows if r["last_error"]), None) or "—",
         "due": min(r["due_in"] for r in rows),
         "fails": max(r["fails"] for r in rows)}
    if max(r["late"] for r in rows) > LATE:
        return Light(BAD, "late", f)
    if f["fails"] >= FAILS_BAD:
        return Light(BAD, "failing", f)
    if f["fails"]:
        return Light(WARN, "failed", f)
    if max(r["busy"] for r in rows) > LONG_STEP:
        return Light(WARN, "long", f)
    if not any(r["done"] for r in rows):
        return Light(IDLE, "none", f)
    return Light(OK, "ok", f)


def overall(levels: list[str]) -> str:
    """Общий итог: `bad`, `warn` или `ok`. Показатель без данных — тоже повод посмотреть, кроме `idle`: проверять пока
    нечего. Пустой список — не зелёный."""
    levels = [x for x in levels if x != IDLE]
    if BAD in levels:
        return BAD
    return OK if levels and all(x == OK for x in levels) else WARN
