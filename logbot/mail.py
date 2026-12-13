"""Письма через Resend по HTTP API (LOG-38): близким после передачи, человеку на его почту, администраторам.

`Mailer` — один `POST /emails` (aiohttp, без новых зависимостей): JSON `{"from", "to": [адрес], "subject", "text"}`,
заголовки `Authorization: Bearer <ключ>` и `Idempotency-Key` (повтор того же письма Resend не отправит второй раз),
таймаут 30 с. Ответ 200/201 с `id` → `accepted` (статус доставки — «принято почтовым сервисом»: ключ только на
отправку не читает `GET /emails/{id}`, вебхука нет); 429 и 5xx, сеть и таймаут → `queued` (повтор); прочие 4xx →
`failed`. Ключ (`RESEND_API_KEY`) и отправитель (`MAIL_FROM`) — только из окружения, значений по умолчанию нет:
`configured` ложно, пока их нет. Адрес API — `RESEND_API_URL`, по умолчанию `API` (тесты направляют его на фейк).

`Queue` — очередь `control.mail_out`. `add` пишет письмо с ключом идемпотентности (тот же ключ второй раз письма не
создаёт) и сразу пробует отправить. Почта не настроена — письмо `held`, попытки не тратятся. `step` (цикл `mail` —
`heirs.Post`, раз в
`EVERY`): `held` → `queued`, как только почта настроена (письма админам старше `STALE_ADMIN` — `failed` с
`error='stale'`: их текст уже в ленте админки), затем `queued` с попытками меньше `control.MAIL_TRIES`. После
последней неудачи — `failed` и колбэк `on_failed` (уведомление админам, `heirs.Notify`).

Журнал процесса: только `mail: <вид> <статус>` и тип ошибки. Ключ, адреса, темы и тексты туда не попадают.
"""

from __future__ import annotations

import logging
import time
from typing import Awaitable, Callable

import aiohttp

from .control import MAIL_TRIES

log = logging.getLogger(__name__)

API = "https://api.resend.com"
TIMEOUT = 30.0
EVERY = 300.0  # с: цикл очереди писем
STALE_ADMIN = 7 * 86400.0  # с: письма админам, ждавшие настройки почты дольше, не досылаются
KINDS = frozenset({"heir", "person_warn", "person_fired", "admin"})


class Mailer:
    def __init__(self, session, key: str, sender: str, api: str = ""):
        self.session = session
        self.key = (key or "").strip()
        self.sender = (sender or "").strip()
        self.api = (api or API).rstrip("/")

    @property
    def configured(self) -> bool:
        return bool(self.key and self.sender)

    async def send(self, to: str, subject: str, text: str, idem: str) -> tuple[str, str | None, str | None]:
        """Одно письмо → (`accepted` | `queued` | `failed`, id Resend или None, код ошибки или None)."""
        if not self.configured:
            return "queued", None, "not_configured"
        headers = {"Authorization": f"Bearer {self.key}", "Idempotency-Key": idem, "Content-Type": "application/json"}
        body = {"from": self.sender, "to": [to], "subject": subject, "text": text}
        try:
            async with self.session.post(self.api + "/emails", json=body, headers=headers,
                                         timeout=aiohttp.ClientTimeout(total=TIMEOUT)) as resp:
                status = resp.status
                try:
                    data = await resp.json(content_type=None)
                except ValueError:
                    data = None
        except (aiohttp.ClientError, TimeoutError) as e:
            return "queued", None, type(e).__name__
        if status in (200, 201) and isinstance(data, dict) and isinstance(data.get("id"), str):
            return "accepted", data["id"], None
        if status == 429 or status >= 500:
            return "queued", None, f"http_{status}"
        return "failed", None, f"http_{status}"


class Queue:
    """Очередь писем в `control.mail_out` и цикл `mail`."""

    def __init__(self, control, mailer: Mailer, clock: Callable[[], float] = time.time,
                 on_failed: Callable[[dict], Awaitable[None]] | None = None):
        self.control = control
        self.mailer = mailer
        self.clock = clock
        self.on_failed = on_failed  # heirs.Notify: письмо так и не ушло

    @property
    def configured(self) -> bool:
        return self.mailer.configured

    async def add(self, kind: str, to: str, subject: str, body: str, idem: str, uid: int | None = None,
                  case_id: int | None = None, send: bool = True) -> dict:
        """Письмо в очередь и, если почта настроена, сразу попытка отправки → строка письма (итоговый статус)."""
        if kind not in KINDS:
            raise ValueError(kind)
        row = self.control.mail_add(kind, to, subject, body, idem, "queued" if self.configured else "held",
                                    uid=uid, case_id=case_id)
        if send and row["status"] == "queued" and row["tries"] == 0:
            row = await self._send(row)
        return row

    async def _send(self, row: dict) -> dict:
        status, resend_id, error = await self.mailer.send(row["to_addr"], row["subject"], row["body"],
                                                          row["idem_key"])
        tries = row["tries"] + 1
        if status == "queued" and tries >= MAIL_TRIES:
            status = "failed"
        self.control.mail_set(row["id"], status, tries=tries, resend_id=resend_id, error=error)
        log.info("mail: %s %s", row["kind"], status)
        row = self.control.mail_get(row["id"]) or row
        if status == "failed" and self.on_failed is not None:
            try:
                await self.on_failed(row)
            except Exception as e:
                log.warning("mail: failed notice: %s", type(e).__name__)
        return row

    async def step(self) -> int:
        """Цикл `mail`: досылка `held` после настройки почты и повтор `queued`. → сколько писем принято."""
        if not self.configured:
            return 0
        now = self.clock()
        for row in self.control.mail_held():
            if row["kind"] == "admin" and now - row["created_at"] > STALE_ADMIN:
                self.control.mail_set(row["id"], "failed", error="stale")
            else:
                self.control.mail_set(row["id"], "queued")
        accepted = 0
        for row in self.control.mail_due():
            row = await self._send(row)
            accepted += row["status"] == "accepted"
        return accepted
