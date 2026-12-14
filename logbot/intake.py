"""Приём записей человека ящика (SPEC §2): сообщение → SQLite и `media/` → очередь на Диск → подтверждение.

Голос, фото и место скачиваются и сохраняются здесь; текст — сразу запись. LOG-26 этап 1: голос и фото качаются
потоком прямо в файл `media/` (`Telegram.download_to`: `.part`, затем переименование), байтов целиком в памяти нет. Сначала запись в SQLite и файл
в `media/`, потом задачи очереди (`outbox`), потом подтверждение (LOG-18, `_ack_text`): реакция и ответ, если
запись ушла на Диск за `ACK_WAIT` секунд, иначе «✅ Записала. Сохранится в архив…» (`texts.ACK_QUEUED`),
которое после отправки правится на текст обычного случая (`on_sent`).
Подтверждение собирается из строк по ситуации: «✅ Сохранила в дневник.»; у голоса — что расшифровка будет
сама; отклик (только если он сейчас правда придёт) или «Разбор можно получить в меню» (отклик выключен
в приложении). LOG-40: строки «до передачи N дн.» нет ни у кого — старый рубильник владельца удалён, срок передачи
ведёт хранитель. Фото без подписи и место — только «✅ Сохранила в дневник».
Место, присланное в течение `PLACE_WINDOW` после записи, дописывается к ней.

Ответ на напоминание о шаге (`Bot._quiet`) пишется с `quiet=1`: признаком связи он не считается.

Цитата (LOG-19, `_quote_fields`): у записи-ответа на сообщение бота — метка и весь текст этого сообщения
(`entries.quote_label`/`quote`, из `bot_msgs`; нет строки — та часть, что прислал Telegram, без подписи бота).
Reply на своё сообщение цитаты не получает. Reply на приглашение «Спросить дневник» — метка «Вопрос дневнику»
без текста, на уже сохранённый ответ советчика — «Советчик (ответ выше, ЧЧ:ММ)» без повтора текста.
Реплика в разговоре с советчиком (`Bot._question`) пишется с `ack=False`: без «✅ Сохранила…», только реакция 👀.

Отклик на новую запись (LOG-16, `echo.Echo.note`): текст, голос и фото с подписью запускают отсчёт тишины;
место, фото без подписи и записи из reply советчику, на приглашение «Спросить дневник» или на сам отклик
(LOG-18: ответ на отклик — запись без нового отклика, иначе петля; с LOG-22 он ещё и разговор, `bot._question`)
только сдвигают срок уже идущей пачки. Голосовое от `echo.LONG_VOICE_S` секунд (`voice.duration`) даёт
тишину `echo.SILENCE_LONG` вместо `echo.SILENCE` (LOG-22). Сбой отклика приём записи не ломает.
Длительность голосового пишется в `entries.voice_s` (`voice_seconds`, LOG-22 этап 2); аудио-главы по ней убраны
в LOG-26 этап 5.
Reply на сообщение бота отмечается в журнале пользы (`marks.note_answer`, LOG-22): только счётчик.

`EntryIntake` — примесь к `bot.Bot`, своего `__init__` нет. Пользуется атрибутами и методами, которые задаёт
`Bot`: `cfg`, `db`, `tg`, `outbox`, `geocode`, `ack_wait`, `_tasks`, `_first_acks`, `_react`, `_reply`, `_quiet`, `clock`, `echo`,
`status`, `_ack_triggers`.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from . import diary, fmt, marks, texts
from . import echo as echo_mod
from .telegram import TelegramError

log = logging.getLogger(__name__)

PLACE_WINDOW = 10 * 60
ACK_WAIT = 8.0


def voice_seconds(m: dict) -> int | None:
    """Длительность голосового из Telegram (`voice.duration`), с — для аудио-глав (LOG-22 этап 2)."""
    d = (m.get("voice") or {}).get("duration")
    return d if isinstance(d, int) and not isinstance(d, bool) and d >= 0 else None


class EntryIntake:
    """Голос, фото, место и текст владельца → запись, задачи очереди и подтверждение."""

    # --- приём ------------------------------------------------------------------
    def _reserve_media(self, day: str, hm: str, ext: str) -> tuple[str, Path]:
        """Имя и путь вложения в `media/` (вызывается в потоке). Имя выбирается по уже лежащим файлам: это безопасно,
        потому что внутри ящика обновления обрабатываются последовательно (воркер ящика в `box.Poller`), а у разных
        ящиков свои `media/` — два сохранения в одну папку одновременно не идут."""
        folder = self.cfg.media_dir / diary.media_dir(day)
        folder.mkdir(parents=True, exist_ok=True)
        name = diary.attachment_name(hm, ext, {p.name for p in folder.iterdir()})
        return name, folder / name

    async def _save_download(self, m: dict, file_id: str, day: str, hm: str, ext: str) -> tuple[str, Path] | None:
        """Файл из Telegram прямо в `media/` потоком (LOG-26: `Telegram.download_to`, байтов целиком в памяти нет).
        3 попытки; не вышло — «не получилось скачать» и None."""
        name, path = await asyncio.to_thread(self._reserve_media, day, hm, ext)
        for attempt in range(3):
            try:
                await self.tg.download_to(file_id, path)
                return name, path
            except TelegramError as e:
                log.warning("download: %s", e)
                await asyncio.sleep(2 * (attempt + 1))
        await self._reply(m, self.t.DOWNLOAD_FAILED)
        return None

    async def _voice(self, m: dict, day: str, hm: str) -> None:
        saved = await self._save_download(m, m["voice"]["file_id"], day, hm, "ogg")
        if saved is None:
            return
        name, path = saved
        rel = f"{diary.media_dir(day)}/{name}"
        self._new_entry(m, day, hm, attachments=[{"kind": "voice", "name": name}],
                        files=[],  # голос не уходит на Диск и стирается после расшифровки (LOG-26, LOG-40: у всех)
                        voice_path=str(path), tr_state="pending", voice_s=voice_seconds(m))

    async def _photo(self, m: dict, day: str, hm: str) -> None:
        best = max(m["photo"], key=lambda p: (p.get("file_size") or 0, p.get("width", 0) * p.get("height", 0)))
        saved = await self._save_download(m, best["file_id"], day, hm, "jpg")
        if saved is None:
            return
        name, _ = saved
        rel = f"{diary.media_dir(day)}/{name}"
        self._new_entry(m, day, hm, text=(m.get("caption") or "").strip(),
                        attachments=[{"kind": "photo", "name": name}], files=[(rel, rel, "image/jpeg")])

    async def _location(self, m: dict, day: str, hm: str) -> None:
        loc = m["location"]
        place = await self.geocode(loc["latitude"], loc["longitude"])
        last = self.db.one("SELECT * FROM entries WHERE source='tg' ORDER BY created DESC, id DESC LIMIT 1")
        if last and not last["place"] and 0 <= m["date"] - last["created"] <= PLACE_WINDOW:
            self.db.update_entry(last["id"], place=place)
            if last["sent"]:
                self.outbox.enqueue_patch(last["id"])
            await self._react(m)
            await self._reply(m, texts.PLACE_ADDED.format(time=last["time"]))
            self._echo_note(last["id"], trigger=False)  # место к записи только сдвигает срок отклика
            return
        self._new_entry(m, day, hm, place=place)

    def _new_entry(self, m: dict, day: str, hm: str, files: list | None = None, ack: bool = True, **fields) -> int:
        """Запись в SQLite и очередь; `ack=False` — без подтверждения (реплика советчику, LOG-19)."""
        if self._quiet(m):
            fields["quiet"] = 1
        fields.update(self._quote_fields(m, day))
        with self.db.tx():
            eid = self.db.add_entry(day=day, time=hm, tg_msg_id=m["message_id"], created=m["date"],
                                    ack_state="new" if ack else "none", **fields)
            self.outbox.enqueue_entry(eid, files or [])
        self._note_answer(m)
        self._entry_metric(m, fields)
        trigger = self._echo_trigger(m, fields)
        if ack:
            if self._first_entry(eid):  # LOG-47: на первую запись — только обычный ответ, без «✅ Сохранила…»
                self._first_acks.add(eid)
            self._start_ack(eid, trigger)
        self._echo_note(eid, trigger, echo_mod.wait_for((m.get("voice") or {}).get("duration")))
        return eid

    def _first_entry(self, eid: int) -> bool:
        """LOG-47: запись — первая запись человека в чате (других записей из Telegram нет). Только у человека ящика
        (гостевая персона — у всех с LOG-40); персона прежнего владельца (CLI, старые тесты) — как раньше."""
        if not getattr(getattr(self.cfg, "persona", None), "guest", False):
            return False
        row = self.db.one("SELECT 1 FROM entries WHERE source='tg' AND id != ? LIMIT 1", eid)
        return row is None

    def _entry_metric(self, m: dict, fields: dict) -> None:
        """LOG-44: запись человека — метрика первой записи и активности (`Bot.on_entry`, вид записи без текста)."""
        on_entry = getattr(self, "on_entry", None)
        if on_entry is None:
            return
        if m.get("voice"):
            via = "voice"
        elif m.get("photo"):
            via = "photo"
        elif fields.get("place") is not None:
            via = "place"
        else:
            via = "text"
        try:
            on_entry(via)
        except Exception as e:
            log.warning("entry metric: %s", type(e).__name__)

    def _note_answer(self, m: dict) -> None:
        """Журнал пользы (LOG-22): владелец ответил на сообщение бота. Сбой приём записи не ломает."""
        rt = m.get("reply_to_message")
        if not rt or (rt.get("from") or {}).get("id") == self.cfg.owner_id:
            return
        try:
            marks.note_answer(self.db, rt.get("message_id"), self.clock())
        except Exception as e:
            log.warning("note answer: %s", type(e).__name__)

    def _start_ack(self, eid: int, trigger: bool = False) -> None:
        """Подтверждение записи в фоне (`_ack`); запись должна быть в `ack_state='new'`."""
        task = asyncio.create_task(self._ack(eid, trigger))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # --- цитата сообщения бота (LOG-19) -----------------------------------------
    def _quote_fields(self, m: dict, day: str) -> dict:
        """Метка и цитата для записи-ответа на сообщение бота; без reply или reply на своё сообщение — {}."""
        rt = m.get("reply_to_message")
        if not rt:
            return {}
        if (rt.get("from") or {}).get("id") == self.cfg.owner_id:
            return {}
        now = self.clock()
        rt_id = rt.get("message_id")
        rt_text = fmt.strip_caption((rt.get("text") or rt.get("caption") or "").strip()).strip()
        q = marks.quote_for(self.db, rt_id, now)
        if q is not None and q.kind == marks.STUB_KIND:
            if rt_text == q.text:  # заглушка «⏳ …» ещё ждёт ответа: её текст не цитируется (п. 2)
                return {}
            q = None  # заглушку заменил текст без своей цитаты (ошибка, «тем нет») — цитата из reply
        if (q is not None and q.kind == "ask_invite") or marks.is_invite(self.db, rt_id, now):
            return {"quote_label": diary.ASK_LABEL, "quote": ""}
        if q is not None and q.entry_id is not None:
            saved = self.db.entry(q.entry_id)
            if saved is not None:  # ответ советчика уже в дневнике: ссылка без повтора текста
                return {"quote_label": diary.answer_above_label(saved["day"], saved["time"], day), "quote": ""}
        if q is not None and q.text:
            return {"quote_label": diary.bot_label(q.kind, q.at, day, self.cfg.tz), "quote": q.text}
        return {"quote_label": diary.bot_label(q.kind if q else "", q.at if q else rt.get("date") or now,
                                               day, self.cfg.tz), "quote": rt_text}

    # --- отклик на новую запись (LOG-16) ----------------------------------------
    def _echo_trigger(self, m: dict, fields: dict) -> bool:
        """Запись вызывает отклик: есть текст или голос ждёт расшифровки, и это не ответ советчику
        или на приглашение «Спросить дневник» (фото, место, нерасшифрованный голосовой вопрос) и не ответ
        на сам отклик (LOG-18: новый отклик на него запустил бы петлю; с LOG-22 на него отвечает разговор) и не ответ
        на заглушку «⏳ …», пока советчик готовит ответ (LOG-19)."""
        rt = m.get("reply_to_message") or {}
        rt_id = rt.get("message_id")
        if rt_id is not None:
            now = self.clock()
            if (marks.is_advisor_msg(self.db, rt_id, now) or marks.is_invite(self.db, rt_id, now)
                    or marks.is_echo_msg(self.db, rt_id, now)):
                return False
            rt_text = fmt.strip_caption((rt.get("text") or rt.get("caption") or "").strip())
            if marks.is_waiting_stub(self.db, rt_id, rt_text, now):
                return False
        return bool((fields.get("text") or "").strip()) or fields.get("tr_state") == "pending"

    def _echo_note(self, eid: int, trigger: bool, wait: float = echo_mod.SILENCE) -> None:
        if self.echo is None:
            return
        try:
            self.echo.note(eid, trigger, wait)
        except Exception as e:
            log.warning("echo note %s: %s", eid, type(e).__name__)

    # --- подтверждения (LOG-18) -------------------------------------------------
    def _echo_line(self, trigger: bool) -> str | None:
        """Строка про отклик: обещание «отвечу, если будет что сказать» (LOG-22: без пересказа и без «всегда») —
        только если отклик сейчас может прийти (ключ OpenAI есть, выключатель включён, расход не выше
        `echo.BUDGET_SHARE` потолка, дневной лимит не выбран, запись его запускает); выключен в приложении —
        «Разбор можно получить в меню»; иначе строки нет. Это оценка на сейчас: выключатель и расход могут
        поменяться до срока пачки."""
        if not trigger or self.echo is None:
            return None
        if not echo_mod.is_on(self.db):
            return texts.ACK_REVIEWS
        budget = self.echo.budget
        if budget.spent() > budget.cap * echo_mod.BUDGET_SHARE or not self.echo.can_reply_today():
            return None
        return self.t.ACK_ECHO

    def _ack_text(self, row, trigger: bool) -> str:
        """Подтверждение по ситуации: строки `texts.ACK_*` по одной на строку. Строка, которую не удалось
        честно вычислить (сбой чтения расхода или статуса), пропускается, подтверждение всё равно уходит."""
        kinds = {a.get("kind") for a in json.loads(row["attachments"] or "[]")}
        voice = "voice" in kinds
        if not voice and not (row["text"] or "").strip():
            return texts.ACK_SAVED_BARE  # фото без подписи или место
        lines = [texts.ACK_SAVED]
        if voice:  # расшифровка идёт сама: очередь ждёт её до отправки, неудача — повтор (outbox)
            lines.append(texts.ACK_VOICE)
        try:
            line = self._echo_line(trigger)
        except Exception as e:
            log.warning("ack echo line: %s", type(e).__name__)
            line = None
        if line:
            lines.append(line)
        return "\n".join(lines)

    async def _ack(self, eid: int, trigger: bool = False) -> None:
        """Подтверждение по ситуации, если запись успела уйти; иначе «✅ Записала…», которое правится после
        отправки. `trigger` — запись запускает отклик (`_echo_trigger`); для правки он ждёт в `_ack_triggers`."""
        try:
            await self.outbox.wait_sent(eid, self.ack_wait)
            row = self.db.entry(eid)
            if row["ack_state"] != "new":
                return
            if eid in self._first_acks:  # LOG-47: первая запись — реакция, а ответом будет отклик vetka
                self._first_acks.discard(eid)
                self.db.update_entry(eid, ack_state="done")
                await self.tg.set_reaction(self.cfg.owner_id, row["tg_msg_id"], texts.REACTION)
                return
            if row["sent"]:
                self.db.update_entry(eid, ack_state="done")
                await self.tg.set_reaction(self.cfg.owner_id, row["tg_msg_id"], texts.REACTION)
                await self.tg.send_message(self.cfg.owner_id, self._ack_text(row, trigger), reply_to=row["tg_msg_id"])
                return
            self._ack_triggers[eid] = trigger
            msg = await self.tg.send_message(self.cfg.owner_id, texts.ACK_QUEUED, reply_to=row["tg_msg_id"])
            self.db.update_entry(eid, ack_state="waiting", ack_msg_id=msg["message_id"])
            if self.db.entry(eid)["sent"]:  # ушла, пока отправляли «Записала…»
                await self.on_sent(eid)
        except Exception as e:
            log.warning("ack %s: %s", eid, type(e).__name__)

    async def on_sent(self, eid: int) -> None:
        """Запись ушла после «✅ Записала…»: правка на текст обычного случая, пересчитанный сейчас (выключатель,
        расход и N на момент отправки). Флага отклика после рестарта нет — строка про отклик не показывается."""
        row = self.db.entry(eid)
        if not row or row["source"] != "tg" or row["ack_state"] != "waiting":
            return
        self.db.update_entry(eid, ack_state="done")
        trigger = self._ack_triggers.pop(eid, False)
        await self.tg.edit_message_text(self.cfg.owner_id, row["ack_msg_id"], self._ack_text(row, trigger))
        await self.tg.set_reaction(self.cfg.owner_id, row["tg_msg_id"], texts.REACTION)
