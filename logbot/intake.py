"""Приём записей человека ящика (SPEC §2): сообщение → SQLite и `media/` → очередь на Диск → подтверждение.

Голос, фото и место скачиваются и сохраняются здесь; текст — сразу запись. LOG-26 этап 1: голос и фото качаются
потоком прямо в файл `media/` (`Telegram.download_to`: `.part`, затем переименование), байтов целиком в памяти нет. Сначала запись в SQLite и файл
в `media/`, потом задачи очереди (`outbox`), потом подтверждение (`_ack`).
Подтверждение (решение владельца 14.12, было LOG-18): одна короткая строка сразу, не дожидаясь Диска, — запись
получена, что vetka сделает дальше и когда, ждёт ли она чего-то (`_ack_text` по прогнозу пачки `echo.Echo.forecast`:
«отвечу через N минут тишины», режим «Сразу» — «сейчас отвечу», первая запись, режим «Не отвечать», расход,
«сохранила»; режимы — п. 272; дневного предела с LOG-51 нет). Лимит ответов человека закончился (LOG-51, LOG-52) —
текст сохраняется без этой строки: о нём уже сказал `limits.GuestLimit.gate` (`Bot._message`,
`_new_entry(ack=False, echo=False)`), а 👌 ставится сразу, не дожидаясь Диска. Строка текущей
пачки одна: новая запись убирает строку прежней, отклик убирает последнюю и приходит новым сообщением
(`echo.Echo.hold_line`). 👌 ставится, когда запись легла на Диск (`on_sent`). LOG-47 (первая запись без строки)
этим заменён: у первой записи строка тоже есть, отклик на неё гарантирован.
Место, присланное в течение `PLACE_WINDOW` после записи, дописывается к ней.

Ответ на напоминание о шаге (`Bot._quiet`) пишется с `quiet=1`: признаком связи он не считается.

Цитата (LOG-19, `_quote_fields`): у записи-ответа на сообщение бота — метка и весь текст этого сообщения
(`entries.quote_label`/`quote`, из `bot_msgs`; нет строки — та часть, что прислал Telegram, без подписи бота).
Reply на своё сообщение цитаты не получает. Reply на приглашение «Спросить дневник» — метка «Вопрос дневнику»
без текста, на уже сохранённый ответ советчика — «Советчик (ответ выше, ЧЧ:ММ)» без повтора текста.
Реплика в разговоре с советчиком (`Bot._question`) пишется с `ack=False`: без строки подтверждения, только реакция 👀
(ответ советчика начинается с заглушки «⏳ …», она и говорит, что дальше).

Отклик на новую запись (LOG-16, `echo.Echo.note`): текст, голос и фото с подписью запускают отсчёт тишины;
место, фото без подписи и записи из reply советчику, на приглашение «Спросить дневник» или на сам отклик
(LOG-18: ответ на отклик — запись без нового отклика, иначе петля; с LOG-22 он ещё и разговор, `bot._question`)
только сдвигают срок уже идущей пачки. Голосовое от `echo.LONG_VOICE_S` секунд (`voice.duration`) даёт
тишину `echo.SILENCE_LONG` вместо `echo.SILENCE` (LOG-22). Сбой отклика приём записи не ломает.
Длительность голосового пишется в `entries.voice_s` (`voice_seconds`, LOG-22 этап 2); аудио-главы по ней убраны
в LOG-26 этап 5.
Reply на сообщение бота отмечается в журнале пользы (`marks.note_answer`, LOG-22): только счётчик.

`EntryIntake` — примесь к `bot.Bot`, своего `__init__` нет. Пользуется атрибутами и методами, которые задаёт
`Bot`: `cfg`, `db`, `tg`, `t`, `outbox`, `geocode`, `_tasks`, `_react`, `_reply`, `_quiet`, `clock`, `echo`, `status`.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from . import diary, fmt, marks, texts
from . import echo as echo_mod
from .telegram import TelegramError

log = logging.getLogger(__name__)

PLACE_WINDOW = 10 * 60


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

    def _new_entry(self, m: dict, day: str, hm: str, files: list | None = None, ack: bool = True, say: bool = True,
                   echo: bool = True, **fields) -> int:
        """Запись в SQLite и очередь; `ack=False` — без подтверждения (реплика советчику, LOG-19: реакция 👀);
        `say=False` — без строки подтверждения, только 👌 с Диска: о сохранении уже сказал свой ответ
        (`texts.JOB_FULL_SAVED`, `texts.VOICE_QUESTION_FAILED`), два сообщения подряд не нужны. `echo=False` — запись
        в пачку отклика не идёт (LOG-51: ответы кончились, отклика не будет)."""
        if self._quiet(m):
            fields["quiet"] = 1
        fields.update(self._quote_fields(m, day))
        with self.db.tx():
            eid = self.db.add_entry(day=day, time=hm, tg_msg_id=m["message_id"], created=m["date"],
                                    ack_state=("new" if say else "done") if ack else "none", **fields)
            self.outbox.enqueue_entry(eid, files or [])
        self._note_answer(m)
        self._entry_metric(m, fields)
        if echo:
            trigger = self._echo_trigger(m, fields)
            # до подтверждения: строка «что дальше» читает срок пачки (`echo.Echo.forecast`)
            self._echo_note(eid, trigger, echo_mod.wait_for((m.get("voice") or {}).get("duration")))
        if ack and say:
            self._start_ack(eid)
        return eid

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

    def _start_ack(self, eid: int) -> None:
        """Подтверждение записи в фоне (`_ack`); запись должна быть в `ack_state='new'`."""
        task = asyncio.create_task(self._ack(eid))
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

    # --- подтверждения (LOG-18; строка «что дальше» — решение владельца 14.12) -------
    def _ack_text(self) -> tuple[str, bool]:
        """Одна строка сразу после записи: получила, что будет дальше и когда, ждёт ли vetka чего-то → (текст,
        строка ждёт отклика). Вид строки — по прогнозу пачки (`echo.Echo.forecast`): число минут — до срока пачки
        из кода (`echo.SILENCE`, `echo.SILENCE_LONG`); режим «Сразу» — без числа. Отклика нет совсем (нет ключа OpenAI) или прогноз не удался —
        «Записала.» без обещаний. Запись к этому моменту уже в пачке или только сдвинула её срок (`_new_entry`)."""
        if self.echo is None:
            return self.t.ACK_BARE, False
        try:
            kind, minutes = self.echo.forecast()
        except Exception as e:
            log.warning("ack forecast: %s", type(e).__name__)
            return self.t.ACK_BARE, False
        if kind in ("wait", "first"):
            tpl = self.t.ACK_WAIT if kind == "wait" else self.t.ACK_FIRST
            return tpl.format(minutes=minutes_text(minutes)), True
        if kind in ("now", "now_first"):  # режим «Сразу»: ответ без тишины, строку уберёт он
            return (self.t.ACK_NOW if kind == "now" else self.t.ACK_NOW_FIRST), True
        return {"off": self.t.ACK_OFF, "budget": self.t.ACK_BUDGET}.get(kind, self.t.ACK_BARE), kind != "none"

    async def _ack(self, eid: int) -> None:
        """Строка подтверждения сразу, не дожидаясь Диска (`_ack_text`). Строка текущей пачки заменяет прежнюю
        строку этой пачки и уходит, когда придёт отклик (`echo.Echo.hold_line`). 👌 — когда запись легла на Диск
        (`on_sent`); ушла раньше строки — сразу."""
        try:
            row = self.db.entry(eid)
            if row is None or row["ack_state"] != "new":
                return
            text, held = self._ack_text()
            self.db.update_entry(eid, ack_state="done")
            msg = await self.tg.send_message(self.cfg.owner_id, text, reply_to=row["tg_msg_id"])
            self.db.update_entry(eid, ack_msg_id=msg["message_id"])
            if held and self.echo is not None:
                await self.echo.hold_line(msg["message_id"])
            row = self.db.entry(eid)
            if row is not None and row["sent"]:
                await self.tg.set_reaction(self.cfg.owner_id, row["tg_msg_id"], texts.REACTION)
        except Exception as e:
            log.warning("ack %s: %s", eid, type(e).__name__)

    async def on_sent(self, eid: int) -> None:
        """Запись легла на Диск: 👌 на сообщение человека. Только у записей со строкой подтверждения (реплика
        разговора — с 👀, без неё); `waiting` — «✅ Записала…» до выкладки строки «что дальше»: остаётся как есть."""
        row = self.db.entry(eid)
        if not row or row["source"] != "tg" or row["ack_state"] not in ("done", "waiting"):
            return
        if row["ack_state"] == "waiting":
            self.db.update_entry(eid, ack_state="done")
        await self.tg.set_reaction(self.cfg.owner_id, row["tg_msg_id"], texts.REACTION)


def minutes_text(n: int) -> str:
    """«1 минуту», «2 минуты», «5 минут»: формы слова — `texts.ACK_MINUTES`."""
    one, few, many = texts.ACK_MINUTES
    if n % 10 == 1 and n % 100 != 11:
        word = one
    elif 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        word = few
    else:
        word = many
    return f"{n} {word}"
