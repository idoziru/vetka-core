"""Запрос обратной связи из веб-админки (LOG-26 этап 12): вопрос гостям, их ответ голосом или текстом — владельцу без ника.

Путь. Владелец пишет вопрос в админке (`admin.py`, раздел «Отзывы»: предпросмотр и одноразовое подтверждение, как у
рассылки), адресаты — допущенные гости (`Control.ready_guests`: без владельца и ожидающих удаления). `send_questions`
шлёт каждому вопрос через клиент рассылки (`box.broadcast_client`) с двумя кнопками: «Ответить голосом» (`fb:a:<N>`)
и «Не хочу отвечать» (`fb:n:<N>`), и сразу пишет `message_id` вопроса в `control.db` (`feedback_asks`).

Ответ. «Ответить» присылает подсказку с ForceReply и открывает окно `ANSWER_WINDOW` (15 минут): ответом считается
следующий голос или текст без команды. Reply на вопрос или подсказку — ответ в любое время, пока запрос принимает
ответы (`ACCEPT_DAYS`, 7 суток); позже — «уже не принимаю». Последний ответ заменяет прежний. Окно одно на человека.

Перехват. `claims(upd)` решает синхронно и только чтением `control.db`, чей это апдейт; `box.Poller.accept` зовёт его
до выбора ящика и кладёт такой апдейт в свою очередь `poll:feedback`. Поэтому ответ никогда не доходит до бота ящика:
он не становится записью дневника, не уходит в очередь на Диск, в отклик, память советчика и портрет. У этого модуля
нет импортов дневника, базы ящика, очереди, Диска, памяти и портрета (AST-тест). Ожидающий удаления
(сообщения идут в шлюз, к экрану удаления) не перехватывается; команды (`/forget`, `/sos`, `/start`) — никогда.

Голос. Проверки по порядку: приём не закрыт → общий стоп (расшифровки нет, вежливая просьба ответить текстом) →
длина не больше `VOICE_MAX` → есть ключ OpenAI → общий пул гостей не исчерпан с учётом худшей цены. Файл качается
во временный `tmp_dir/<случайное>.ogg` вне ящиков и удаляется в `finally`, остатки после падения процесса стираются при
старте. Расшифровка та же (`asr.Asr.pick`: своя, запасная — `gpt-transcribe`). Платит общий пул гостей: трата пишется
обезличенной строкой `guest_spend(uid=GONE_UID)` — пул учитывает её, а личный лимит гостя не тратится (вопрос задал
админ). Строка `usage` с задачей `feedback_transcribe` пишется, только если передан `record_usage` (LOG-40: `main.run`
его не передаёт — ящика владельца нет; цена всё равно идёт в пул).

Хранение. Ответ — текстом в `control.db` с датой до дня в поясе владельца и случайным порядком; uid нужен только для
замены и стирания (`Control.erase_final` стирает строки человека). Цикл `feedback` (метка `system`, раз в час)
очищает ответы старше `KEEP_DAYS` дней и удаляет запросы через `KEEP_DAYS` суток после закрытия приёма.

Владелец. После каждого сохранённого ответа — короткое уведомление без текста, ника и id: «ответ на запрос №N».
Отказ уведомления не даёт. Само уведомление идёт через `Addressed` вне блока `to()`: туда разрешён только владелец.

Тексты гостю — `behavior/feedback.json` (на «вы», vetka о себе в женском роде). Метрики — только обезличенные
(`Metrics.track_anon`): `feedback_sent` на доставленный вопрос, `feedback_answered` на первый ответ. Журнал —
`feedback: answer saved | declined | voice refused <причина> | transcribe <тип ошибки> | send <тип ошибки>`, без uid,
номера запроса и текста.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path
from typing import Awaitable, Callable
from zoneinfo import ZoneInfo

from . import behavior, openai_api, transcribe as transcribe_mod
from .access import Gate, command
from .control import GONE_UID, Control
from .erase import day_text
from .loops import LoopSpec
from .money import ai_sink
from .telegram import Addressed, TelegramBlocked, TelegramDeactivated, TelegramError, buttons, error_note
from .usage import provider_of, status_of

_B = behavior.data("feedback.json")

log = logging.getLogger(__name__)

PREFIX = "fb"  # кнопки под вопросом: fb:a:<N> — ответить, fb:n:<N> — не хочу отвечать
ANSWER_WINDOW = 15 * 60  # с: окно ответа после «Ответить» без reply
ACCEPT_DAYS = 7  # сутки приёма ответов от отправки запроса
KEEP_DAYS = 30  # дней хранения ответа; запрос со строками — столько же суток после закрытия приёма
VOICE_MAX = 600  # с: голос длиннее не скачивается
ANSWER_MAX = 4000  # знаков ответа (текст и расшифровка)
VOICE_BYTES_PER_S = 4000  # оценка размера голоса без `file_size`: Opus до 32 кбит/с
PURGE_EVERY = 3600.0  # с между шагами очистки
LAST_KEY = "feedback_last_update"  # control.db: последний апдейт, обработанный очередью `poll:feedback`

T_FB_QUESTION = _B["T_FB_QUESTION"]
T_FB_BTN_ANSWER = _B["T_FB_BTN_ANSWER"]
T_FB_BTN_DECLINE = _B["T_FB_BTN_DECLINE"]
T_FB_PROMPT = _B["T_FB_PROMPT"]
T_FB_PLACEHOLDER = _B["T_FB_PLACEHOLDER"]
T_FB_THANKS = _B["T_FB_THANKS"]
T_FB_DECLINED = _B["T_FB_DECLINED"]
T_FB_CLOSED = _B["T_FB_CLOSED"]
T_FB_VOICE_STOPPED = _B["T_FB_VOICE_STOPPED"]
T_FB_VOICE_LONG = _B["T_FB_VOICE_LONG"]
T_FB_VOICE_FAILED = _B["T_FB_VOICE_FAILED"]
T_FB_VOICE_OR_TEXT = _B["T_FB_VOICE_OR_TEXT"]
OWNER_NOTIFY = _B["OWNER_NOTIFY"]

# Вопрос владельца вместе с обвязкой `T_FB_QUESTION` — одно сообщение Telegram (до 4096 знаков)
QUESTION_MAX = 4096 - len(T_FB_QUESTION.replace("{text}", ""))


def question_text(text: str) -> str:
    """Вопрос так, как его увидит гость (и предпросмотр в админке)."""
    return T_FB_QUESTION.format(text=text)


def question_buttons(request_id: int) -> dict:
    return buttons([(T_FB_BTN_ANSWER, f"{PREFIX}:a:{request_id}"), (T_FB_BTN_DECLINE, f"{PREFIX}:n:{request_id}")])


def clean_answer(s: str) -> str:
    """Ответ гостя: без управляющих символов (кроме перевода строки), без краевых пробелов, до `ANSWER_MAX`."""
    s = "".join(ch for ch in s if ch == "\n" or unicodedata.category(ch)[0] != "C")
    return s.strip()[:ANSWER_MAX].strip()


async def send_questions(client, control: Control, request_id: int, uids: list[int], text: str, metrics=None,
                         pause: float = 0.0) -> tuple[int, int, int]:
    """Вопрос каждому адресату через клиент рассылки (`box.broadcast_client`); `message_id` доставленного — сразу в
    `control.db`. → (доставлено, заблокировали, ошибки). Остаток после рестарта не досылается, как у рассылки."""
    sent = blocked = failed = 0
    body, kb = question_text(text), question_buttons(request_id)
    for i, uid in enumerate(uids):
        if i and pause:
            await asyncio.sleep(pause)
        try:
            msg = await client.send_message(uid, body, reply_markup=kb)
        except (TelegramBlocked, TelegramDeactivated):
            blocked += 1
            continue
        except TelegramError as e:
            log.warning("feedback: send: %s", error_note(e))
            failed += 1
            continue
        mid = msg.get("message_id") if isinstance(msg, dict) else None
        if type(mid) is int:
            control.feedback_sent(request_id, uid, mid)
        sent += 1
        if metrics is not None:
            metrics.track_anon("feedback_sent")
    control.feedback_tally(request_id, sent, blocked, failed)
    return sent, blocked, failed


class Feedback:
    """Перехват и обработка ответов на запрос отзыва. Состояние — только в `control.db`: рестарт ничего не теряет."""

    def __init__(self, tg, control: Control, limits, transcribe: Callable[..., Awaitable[str]] | None = None,
                 record_usage: Callable[..., None] | None = None, metrics=None, tmp_dir: Path | None = None,
                 owner_tz: ZoneInfo | None = None, clock: Callable[[], float] = time.time):
        # как `access.Gate`: адресат — отправитель апдейта (`to(uid)`), вне блока — только владелец
        if not isinstance(tg, Addressed):
            raise TypeError("Feedback: нужен telegram.Addressed")
        self.tg = tg
        self.control = control
        self.limits = limits
        self.transcribe = transcribe  # (path, on_usage) → текст; None — нет OPENAI_API_KEY
        self.record_usage = record_usage  # Recorder.record; LOG-40: `main.run` не передаёт
        self.metrics = metrics
        self.tmp_dir = tmp_dir
        self.owner_tz = owner_tz or ZoneInfo("UTC")
        self.clock = clock
        if tmp_dir is not None:
            tmp_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            for p in tmp_dir.iterdir():  # остатки после падения посреди расшифровки
                if p.is_file():
                    p.unlink(missing_ok=True)

    # --- перехват ------------------------------------------------------------------------------------------------
    def claims(self, upd: dict) -> bool:
        """Апдейт — ответ на запрос отзыва (или кнопка под вопросом). Только чтение `control.db`; сбой — False."""
        try:
            return self._claims(upd)
        except Exception as e:
            log.error("feedback: claims %s", type(e).__name__)
            return False

    def _claims(self, upd: dict) -> bool:
        if not isinstance(upd, dict) or not Gate.accept(upd):
            return False
        obj = upd.get("callback_query") or upd.get("message")
        uid = obj["from"]["id"]  # LOG-40: админ-пользователь отвечает на вопросы, как любой гость
        if "callback_query" in upd:
            return (obj.get("data") or "").startswith(PREFIX + ":")
        if self.control.erase_due(uid) is not None:
            return False  # ожидающий удаления: шлюз покажет экран удаления
        text = obj.get("text")
        if isinstance(text, str) and command(text.strip()).startswith("/"):
            return False
        reply = (obj.get("reply_to_message") or {}).get("message_id")
        if reply is not None:
            return self.control.feedback_find(uid, self.clock(), reply_to=reply) is not None
        if not (obj.get("voice") or isinstance(text, str)):
            return False
        return self.control.feedback_find(uid, self.clock()) is not None

    # --- обработка -----------------------------------------------------------------------------------------------
    async def handle(self, upd: dict) -> None:
        obj = upd.get("callback_query") or upd.get("message") or {}
        uid = (obj.get("from") or {}).get("id")
        notify = None
        with self.tg.to(uid):  # адресат — отправитель апдейта (`claims`: личный чат с ним)
            if "callback_query" in upd:
                await self._callback(uid, obj)
            else:
                notify = await self._message(uid, obj)
        if notify is not None:
            await self._notify_owner(notify)

    def _closed(self, ask: dict | None, uid: int) -> bool:
        return ask is None or ask["closes_at"] <= self.clock() or self.control.erase_due(uid) is not None

    def _guest_date(self, uid: int, ts: float) -> str:
        p = self.control.profile(uid)
        try:
            tz = ZoneInfo(p.tz) if p is not None and p.tz else self.owner_tz
        except (ValueError, KeyError):
            tz = self.owner_tz
        return day_text(ts, tz)

    async def _send(self, uid: int, text: str, **kw) -> dict | None:
        try:
            return await self.tg.send_message(uid, text, **kw)
        except TelegramError as e:
            log.warning("feedback: send: %s", error_note(e))
            return None

    async def _callback(self, uid: int, cq: dict) -> None:
        parts = (cq.get("data") or "").split(":")
        rid = int(parts[2]) if len(parts) == 3 and parts[2].isdigit() else None
        ask = self.control.feedback_ask_of(rid, uid) if parts[1:2] in (["a"], ["n"]) else None
        note = ""
        if self._closed(ask, uid):
            note = T_FB_CLOSED
        elif parts[1] == "a":
            prompt = await self._send(uid, T_FB_PROMPT.format(minutes=ANSWER_WINDOW // 60,
                                                              date=self._guest_date(uid, ask["closes_at"])),
                                      reply_markup={"force_reply": True, "input_field_placeholder": T_FB_PLACEHOLDER},
                                      reply_to=ask["message_id"])
            pid = prompt.get("message_id") if isinstance(prompt, dict) else None
            self.control.feedback_wait(rid, uid, pid if type(pid) is int else None, self.clock() + ANSWER_WINDOW)
        else:
            self.control.feedback_decline(rid, uid)
            log.info("feedback: declined")
            await self._send(uid, T_FB_DECLINED.format(date=self._guest_date(uid, ask["closes_at"])),
                             reply_to=ask["message_id"])
        try:
            await self.tg.answer_callback(cq.get("id"), note)
        except TelegramError as e:
            log.warning("feedback: callback %s", type(e).__name__)

    async def _message(self, uid: int, m: dict) -> int | None:
        """Ответ гостя → номер запроса, если ответ сохранён (для уведомления владельцу); иначе None."""
        now = self.clock()
        reply = (m.get("reply_to_message") or {}).get("message_id")
        ask = self.control.feedback_find(uid, now, reply_to=reply) if reply is not None \
            else self.control.feedback_find(uid, now)
        if self._closed(ask, uid):
            await self._send(uid, T_FB_CLOSED)
            return None
        if m.get("voice"):
            answer = await self._voice(uid, m["voice"])
        elif isinstance(m.get("text"), str):
            answer = clean_answer(m["text"])
            if not answer:
                await self._send(uid, T_FB_VOICE_OR_TEXT)
        else:
            await self._send(uid, T_FB_VOICE_OR_TEXT)
            answer = None
        if not answer:
            return None
        rid = ask["request_id"]
        day = datetime.fromtimestamp(now, self.owner_tz).strftime("%Y-%m-%d")
        first = self.control.feedback_answer(rid, uid, answer, day)
        log.info("feedback: answer saved")
        if first and self.metrics is not None:
            self.metrics.track_anon("feedback_answered")
        await self._send(uid, T_FB_THANKS, reply_to=m.get("message_id"))
        return rid

    async def _voice(self, uid: int, voice: dict) -> str | None:
        """Голос → расшифровка; отказ (стоп, длина, ключ, сбой) — текст гостю и None. Общий порог трат голос
        не останавливает (LOG-51: он только предупреждает админов), трата идёт в общую сумму месяца."""
        duration = voice.get("duration") if isinstance(voice.get("duration"), (int, float)) else 0
        size = voice.get("file_size") if type(voice.get("file_size")) is int else int(duration) * VOICE_BYTES_PER_S
        est = openai_api.transcribe_estimate(size)
        if self.control.stopped():
            why, text = "stopped", T_FB_VOICE_STOPPED
        elif duration > VOICE_MAX:
            why, text = "long", T_FB_VOICE_LONG.format(minutes=VOICE_MAX // 60)
        elif self.transcribe is None or self.tmp_dir is None or not isinstance(voice.get("file_id"), str):
            why, text = "no_key", T_FB_VOICE_FAILED
        else:
            why = text = None
        if why is not None:
            log.info("feedback: voice refused %s", why)
            await self._send(uid, text)
            return None
        answer = await self._transcribe(voice["file_id"], est)
        if not answer:
            await self._send(uid, T_FB_VOICE_FAILED)
        return answer

    async def _transcribe(self, file_id: str, est: float) -> str | None:
        """Скачать во временный файл, расшифровать, удалить файл в любом исходе. Трата — пулу гостей
        (`GONE_UID`), строка `usage` — владельцу, в любом исходе."""
        path = self.tmp_dir / f"{secrets.token_hex(16)}.ogg"
        got: dict = {}
        t0 = time.monotonic()
        exc: BaseException | None = None
        text = None
        try:
            await self.tg.download_to(file_id, path)
            text = await self.transcribe(path, lambda u: got.update(usage=u, called=True))
            got["called"] = True  # ответ пришёл: без usage цена — оценка `est`
        except BaseException as e:
            exc = e
            if not isinstance(e, Exception):
                raise
            log.warning("feedback: transcribe %s", type(e).__name__)
        finally:
            path.unlink(missing_ok=True)
            path.with_suffix(".part").unlink(missing_ok=True)
            usd = openai_api.transcribe_cost(got.get("usage"), est) if got.get("called") else 0.0
            model = (got.get("usage") or {}).get("model") or transcribe_mod.MODEL  # LOG-677: своя называет себя
            if usd:
                self.limits.add(GONE_UID, usd)
                ai_sink(self.limits, "people")(provider_of(model), usd)  # LOG-78
            if self.record_usage is not None and (got.get("called") or exc is not None):
                self.record_usage("feedback_transcribe", model, got.get("usage"), usd,
                                  (time.monotonic() - t0) * 1000, status_of(exc))
        return clean_answer(text) if isinstance(text, str) else None

    async def _notify_owner(self, request_id: int) -> None:
        """Владельцу — только номер запроса: без текста, ника и id (вне блока `to()` разрешён только он)."""
        owner = self.control.owner_uid()
        if owner is None:
            return
        try:
            await self.tg.send_message(owner, OWNER_NOTIFY.format(n=request_id))
        except TelegramError as e:
            log.warning("feedback: notify %s", type(e).__name__)

    # --- сроки хранения --------------------------------------------------------------------------------------------
    async def purge(self) -> int:
        now = self.clock()
        before = (datetime.fromtimestamp(now, self.owner_tz) - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
        return self.control.feedback_purge(now, before, KEEP_DAYS * 86400)

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("feedback", self.purge, PURGE_EVERY, first_delay=60.0, label="feedback purge")
