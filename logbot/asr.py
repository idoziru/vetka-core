"""Своя расшифровка голоса (LOG-677): TinyASR на той же машине, `gpt-transcribe` — запасная.

Считает отдельная программа `vetka-asr` (`core/asr/`, GPL-3.0-or-later; в образе — `/opt/vetka-asr`): один процесс на
файл, поэтому память и сбой чужого кода остаются в нём. Голос программа получает на стандартный ввод, от
пользователя `nobody` (когда бот — root, то есть в образе) и с пустым окружением: ни ключей, ни дневников ей не видно.
Сети программа не касается.

**Кто расшифровывает.** `Asr.pick`: переключатель админки «Расшифровка голоса» (`control.asr_local`, по умолчанию
включён) — сначала TinyASR; пустой ответ, ошибка, таймаут или нет программы — тот же файл уходит в `gpt-transcribe`.
Выключен — сразу `gpt-transcribe`. Пустой текст готовым не считается нигде: `outbox` держит голос и пробует ещё.

**Счёт.** `state.asr_days` в `control.db`: по дням — сколько расшифровано самой vetka, сколько раз понадобилась запасная
и почему, секунды звука и работы; 30 дней, без id и текста. Строка `usage` — на каждую попытку, модель `tinyasr` с $0.
В журнале — только причина перехода на запасную.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Awaitable, Callable

from . import health
from .transcribe import TranscribeEmpty, TranscribeError, TranscribeTimeout

log = logging.getLogger(__name__)

MODEL = "tinyasr"
FREE = {"seconds": 0, "model": MODEL}  # usage своей расшифровки: `openai_api.transcribe_cost` даёт по нему $0
DIR = Path(os.environ.get("VETKA_ASR_DIR") or "/opt/vetka-asr")
PROGRAM = "vetka-asr"
THREADS = 1  # на машине два ядра: второе остаётся боту
SLOTS = 2  # файлов одновременно; остальные ждут
NOBODY = 65534
TIMEOUT_BASE = 30.0  # с: запуск, модель и короткое голосовое
BYTES_PER_S = 4000  # байт голосового на секунду работы; Opus Telegram — 2000–4000 байт на секунду звука
TIMEOUT_MAX = 900.0
DAYS_KEY = "asr_days"
KEEP_DAYS = 30
WHY = ("empty", "error", "timeout", "missing")  # почему понадобилась запасная


@dataclass(frozen=True)
class Reply:
    text: str
    audio_s: float
    took_s: float
    rss_mb: float


def timeout_for(size: int) -> float:
    return min(TIMEOUT_BASE + size / BYTES_PER_S, TIMEOUT_MAX)


def installed() -> bool:
    return (DIR / PROGRAM).is_file()


async def recognize(voice: bytes, timeout: float | None = None, bench: int = 0) -> Reply:
    """Голосовое (Ogg Opus) → ответ программы. `bench` — повторять звук, пока не наберётся столько секунд (замер)."""
    who = {"user": NOBODY, "group": NOBODY, "extra_groups": []} if os.geteuid() == 0 else {}
    try:
        p = await asyncio.create_subprocess_exec(
            "nice", "-n", "10", str(DIR / PROGRAM), str(DIR), str(THREADS), str(bench), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env={"PATH": "/usr/bin:/bin"}, cwd="/", **who)
    except OSError as e:
        raise TranscribeError(f"asr start {type(e).__name__}") from None
    try:
        out, err = await asyncio.wait_for(p.communicate(voice), timeout_for(len(voice)) if timeout is None else timeout)
    except asyncio.TimeoutError:
        raise TranscribeTimeout("asr timeout") from None
    finally:
        if p.returncode is None:
            try:
                p.kill()
            except ProcessLookupError:
                pass
            await p.wait()
    if p.returncode != 0:
        code = err.decode("ascii", "replace").strip()
        raise TranscribeError("asr " + (code if code.isidentifier() and len(code) <= 20 else f"exit {p.returncode}"))
    try:
        d = json.loads(out)
        reply = Reply(str(d["text"]).strip(), float(d["audio_s"]), float(d["took_s"]), float(d["rss_mb"]))
    except (ValueError, KeyError, TypeError):
        raise TranscribeError("asr reply") from None
    return reply


def _why(e: TranscribeError) -> str:
    return "empty" if isinstance(e, TranscribeEmpty) else "timeout" if isinstance(e, TimeoutError) else "error"


class Asr:
    """Одна на процесс (`box.Shared.asr`): очередь к программе, выбор расшифровки, счёт и светофор."""

    def __init__(self, control, voice=None, clock: Callable[[], float] = time.time):
        self.control = control
        self.voice = voice  # health.Watch запасной: удача своей снимает её случайный сбой
        self.clock = clock
        self.watch = health.Watch(control, "health_asr", TranscribeError, ignore=frozenset({"empty"}), clock=clock)
        self._slots = asyncio.Semaphore(SLOTS)

    def on(self) -> bool:
        return self.control.asr_local()

    async def local(self, path: str | Path) -> str:
        """Расшифровать своей программой; пустой ответ — `TranscribeEmpty`."""
        async with self._slots:
            try:
                voice = await asyncio.to_thread(Path(path).read_bytes)
            except OSError as e:
                raise TranscribeError(f"asr read {type(e).__name__}") from None
            reply = await recognize(voice)
        if not reply.text:
            raise TranscribeEmpty("empty")
        self._count("local", audio=reply.audio_s, took=reply.took_s)
        return reply.text

    async def pick(self, local: Callable[[], Awaitable[str]], paid: Callable[[], Awaitable[str]]) -> str:
        """`local` и `paid` — вызовы `Asr.local` и `gpt-transcribe` вместе с учётом расхода вызывающего. Лимит человека
        (`BudgetExhausted` из учёта) — не сбой программы: он идёт наверх, запасная не вызывается."""
        if not self.on():
            text = await paid()
            self._count("direct")
            return text
        if installed():
            try:
                text = await self.watch.run(local())
            except TranscribeError as e:
                why = _why(e)
                log.warning("asr: reserve, %s", "empty" if why == "empty" else e)  # текст ошибки — наши слова, не голос
            else:
                if self.voice is not None and self.voice.state.get("reason") not in health.HARD:
                    self.voice.ok()
                return text
        else:
            why = "missing"
            log.error("asr: reserve, program is missing")
        self._count(why)
        text = await paid()
        if text.strip():
            self._count("saved")
        return text

    # --- счёт ---------------------------------------------------------------------------------------------------------
    def _count(self, what: str, **add: float) -> None:
        try:
            day = datetime.fromtimestamp(self.clock()).strftime("%Y-%m-%d")
            days = self._days()
            row = days.setdefault(day, {})
            row[what] = row.get(what, 0) + 1
            for k, v in add.items():
                row[k] = round(row.get(k, 0.0) + v, 2)
            self.control.set_state(DAYS_KEY, {d: days[d] for d in sorted(days)[-KEEP_DAYS:]})
        except Exception as e:  # учёт не роняет расшифровку
            log.warning("asr: count: %s", type(e).__name__)

    def _days(self) -> dict[str, dict]:
        days = self.control.get_state(DAYS_KEY)
        return days if isinstance(days, dict) else {}

    def totals(self) -> dict[str, float]:
        """Сумма за хранимые дни: `local`, `direct`, причины из `WHY`, `reserve` (их сумма), `saved`, `audio`, `took`."""
        out: dict[str, float] = dict.fromkeys(("local", "direct", *WHY, "saved", "audio", "took"), 0)
        since = datetime.fromtimestamp(self.clock() - KEEP_DAYS * 86400).strftime("%Y-%m-%d")
        for day, row in self._days().items():
            if day > since:
                for k in out:
                    out[k] += row.get(k, 0)
        out["reserve"] = sum(out[k] for k in WHY)
        return out
