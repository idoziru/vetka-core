"""Что было после запуска (LOG-76): новая версия, откат или просто перезапуск; самопроверка; одно сообщение владельцу.

**Версия** — хеш кода и набора текстов (`code_version`), её digest самому процессу не нужен. `state.release` в
`control.db` помнит прошлую: другая — обновление, предыдущая перед ней — откат, та же — перезапуск. Отметку времени
остановки ставит `stopped`, поэтому известно, сколько vetka молчала; после падения отметки нет, и о времени не пишем.

**Сообщение одно на запуск** и уходит после проверок. Исключение — сломалось главное (`selftest.MAIN`) у новой версии.
Прежнюю возвращает `deploy/gcp/deploy.sh`: он ждёт `/selftest`. Новая версия запоминает, что сломано, и молчит
`ROLLBACK_WAIT`: если её остановили, об откате напишет уже прежняя. Не остановили (например, уснул компьютер, с которого
выкладывали) — новая сама пишет, что прежняя не вернулась. Прежняя версия старше самопроверки написать не сумеет,
поэтому при первой такой выкладке сообщение уходит сразу.

**Каждый день** в `DAILY_AT` — короткая проверка, наборы `selftest.DAILY` через день. Итог — в журнал, владельцу пишем только о провале, который
повторился через `DAILY_AGAIN`.

`/selftest` отдаёт имена проверок и да/нет (`null` — проверить не удалось) и больше ничего; запустить проверку снаружи нельзя:
маршрут только читает готовый итог. Процесс, который падает по кругу, не тратит деньги и не пишет каждый раз: больше
`STARTS_MAX` запусков одной версии в час — без проверок и сообщений.

«Что нового» — строка `new` в `behavior/release.json`: её меняет тот, кто выкладывает, в том же PR. Не поменял — владелец
увидит, что строку не записали, а не старую новость. Расход проверок — `money_ai` вида `self` (`selftest.World`), отдельно от людей."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from . import behavior, selftest
from .selftest import CHECKS, DAILY, FAIL, MAIN, OK, UNKNOWN
from .telegram import error_note

log = logging.getLogger(__name__)
_B = behavior.data("selftest.json")
NAMES, TEXT = _B["names"], _B["report"]

KEY = "release"
FIRST_DELAY = 20.0  # с после старта: сначала сообщения, которые люди прислали за простой
ROLLBACK_WAIT = 900.0  # с: за это время deploy.sh успевает вернуть прежнюю версию
DAILY_AT = 5  # час UTC: 08:00 по Москве
DAILY_AGAIN = 600.0
STARTS_MAX = 3  # запусков одной версии в час с проверкой
LONG_SILENCE = 480.0  # с: обычная выкладка — 3–4 минуты
SEND_TRIES = 3
SEND_PAUSE = 20.0
UPDATE, ROLLBACK, RESTART = "update", "rollback", "restart"


def code_version() -> str:
    """Хеш всего, из чего собрана версия: код ядра со страницами, `behavior.lock`, зависимости."""
    here = Path(__file__).resolve().parent
    files = [p for p in here.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    files += [p for p in (here.parent / "requirements.lock", here.parent / "deploy" / "Caddyfile.tee") if p.is_file()]
    h = hashlib.sha256()
    for p in sorted(files):
        h.update(p.relative_to(here.parent).as_posix().encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()[:16]


def whats_new() -> str:
    """Строка того, кто выкладывает. Не константа модуля: она меняется с каждой выкладкой, и сверять её с baseline незачем."""
    return behavior.data("release.json")["new"].strip()


def ago(seconds: float) -> str:
    """«3 мин 20 с» или «45 с»."""
    m, s = divmod(int(seconds), 60)
    return TEXT["minutes"].format(m=m, s=s) if m else TEXT["seconds"].format(s=s)


def names(checks: dict, verdict, among=CHECKS) -> list[str]:
    return [n for n in among if n in checks and checks[n] is verdict]


def _said(what: list[str]) -> str:
    return ", ".join(NAMES[n] for n in what)


class Release:
    """`tg` — `telegram.Scoped` только на админа №1; `run` — задача процесса; `public` — для `/selftest`."""

    def __init__(self, control, runner: Callable[..., Awaitable[selftest.Result]], tg, version: str,
                 clock: Callable[[], float] = time.time):
        self.control = control
        self.runner = runner
        self.tg = tg
        self.clock = clock
        self.done: dict[str, bool | None] | None = None
        self.state = self._enter(version)

    # --- что за запуск ------------------------------------------------------------------------------------------------
    def _enter(self, version: str) -> dict:
        now = self.clock()
        old = self.control.get_state(KEY)
        old = old if isinstance(old, dict) else {}
        st = {"version": version, "prev": old.get("prev"), "kind": RESTART, "told": False, "silence": None, "failed": [],
              "news": old.get("news"), "starts": [now]}
        pending = old.get("told") is False
        if old.get("version") != version:
            st["kind"] = ROLLBACK if old.get("prev") == version and old.get("kind") != ROLLBACK else UPDATE
            st["prev"] = old.get("version")
            if st["kind"] == ROLLBACK:
                st["failed"] = old.get("failed") or []
        else:
            st["starts"] = [t for t in old.get("starts") or [] if 0 <= now - t < 3600] + [now]
        if old.get("version") == version and pending:  # прошлый запуск этой же версии не успел написать: повод прежний
            st["kind"], st["failed"] = old["kind"], old.get("failed") or []
        gap = now - old["stopped_at"] if old.get("stopped_at") else None
        if gap is not None and gap >= 0:
            st["silence"] = gap + ((old.get("silence") or 0) if pending else 0)
        self.control.set_state(KEY, st)
        return st

    def _save(self, **fields: Any) -> None:
        self.state.update(fields)
        self.control.set_state(KEY, self.state)

    def stopped(self) -> None:
        """Процесс останавливают: с этой секунды vetka молчит."""
        self._save(stopped_at=self.clock())

    def public(self) -> dict[str, bool | None] | None:
        """Итог проверки после запуска; None — ещё идёт."""
        return self.done

    # --- проверки -----------------------------------------------------------------------------------------------------
    async def _check(self, which, again: bool = True) -> dict[str, bool | None]:
        return (await self.runner(which, again)).checks

    async def after_start(self) -> None:
        if len(self.state["starts"]) > STARTS_MAX:
            log.warning("release: %d starts in an hour, no checks", len(self.state["starts"]))
            self.done = dict.fromkeys(CHECKS, UNKNOWN)
            return
        checks = await self._check(CHECKS)
        broken = names(checks, FAIL, MAIN)
        waits = bool(broken) and self.state["kind"] == UPDATE
        if waits:
            self._save(failed=broken)  # до ответа `/selftest`: после него машину остановят, и память понадобится прежней версии
        self.done = checks
        if waits and self.state["prev"]:
            await asyncio.sleep(ROLLBACK_WAIT)
            await self._tell(self.text(checks, stuck=True))
        else:
            await self._tell(self.text(checks))

    async def daily(self) -> None:
        checks = await self._check(DAILY[int(self.clock() // 86400) % len(DAILY)], again=False)
        bad = names(checks, FAIL)
        if not bad:
            return
        await asyncio.sleep(DAILY_AGAIN)
        bad = names(await self._check(tuple(bad), again=False), FAIL)
        if bad:
            await self._deliver(TEXT["daily"].format(names=_said(bad)))

    def until_daily(self) -> float:
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        at = now.replace(hour=DAILY_AT, minute=0, second=0, microsecond=0)
        return ((at if at > now else at + timedelta(days=1)) - now).total_seconds()

    async def run(self) -> None:
        await asyncio.sleep(FIRST_DELAY)
        step = self.after_start
        while True:
            try:
                await step()
            except Exception as e:  # самопроверка не роняет vetka
                log.error("release: %s", type(e).__name__)
                self.done = self.done or dict.fromkeys(CHECKS, UNKNOWN)
            step = self.daily
            await asyncio.sleep(self.until_daily())

    # --- сообщение ----------------------------------------------------------------------------------------------------
    def text(self, checks: dict[str, bool | None], stuck: bool = False) -> str:
        st, kind = self.state, self.state["kind"]
        out = [TEXT[kind]]
        if kind == UPDATE:
            new = whats_new()
            out.append(TEXT["news"].format(news=new) if new and new != st["news"] else TEXT["no_news"])
        if kind == ROLLBACK and st["failed"]:
            out.append(TEXT["rollback_why"].format(names=_said(st["failed"])))
        if st["silence"] is not None:
            out.append(TEXT["silent"].format(time=ago(st["silence"])))
            if kind == RESTART and st["silence"] > LONG_SILENCE:
                out.append(TEXT["long"])
        out.append(TEXT["checks"].format(ok=len(names(checks, OK)), all=len(checks)))
        main = names(checks, FAIL, MAIN)
        rest = [n for n in names(checks, FAIL) if n not in main]
        if main and kind == UPDATE:
            out.append(TEXT["main_stuck" if stuck else "main_wait"].format(names=_said(main)))
            if rest:
                out.append(TEXT["also"].format(names=_said(rest)))
        elif main or rest:
            out.append(TEXT["fail" if kind == UPDATE else "fail_restart"].format(names=_said(main + rest)))
        if unknown := names(checks, UNKNOWN):
            out.append(TEXT["unknown"].format(names=_said(unknown)))
        return " ".join(out)

    async def _tell(self, text: str) -> None:
        await self._deliver(text)
        self._save(told=True, **({"news": whats_new()} if self.state["kind"] == UPDATE else {}))

    async def _deliver(self, text: str) -> bool:
        """Повтор — только после ясного отказа Telegram (429, 5xx): после обрыва связи сообщение могло дойти."""
        for n in range(SEND_TRIES):
            try:
                await self.tg.send_message(self.control.owner_uid(), text)
                return True
            except Exception as e:
                log.warning("release: send: %s", error_note(e))
                code = getattr(e, "code", None)
                if n + 1 == SEND_TRIES or code is None or not (code == 429 or code >= 500):
                    return False
                await asyncio.sleep(SEND_PAUSE)
        return False
