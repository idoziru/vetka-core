"""Бот Telegram ящика: маршрутизация сообщений, кнопки, вопросы советчику.

LOG-26 этап 1: long polling общий на процесс (`box.Poller`), он раскладывает апдейты по ящикам людей. `Bot` — часть
ящика: внутри него апдейты идут по одному (воркер ящика), `cfg.owner_id` — id человека этого ящика.
Обрабатывается только человек ящика в личном чате (`is_owner_private`); всё остальное, в том числе группа, молча
пропускается.
Приём записи (SQLite и `media/` → очередь на Диск → подтверждение по ситуации, LOG-18) — `intake.EntryIntake`,
примесь к `Bot`.

Разговор (SPEC §5б): reply на сообщение советчика (`marks.is_advisor_msg`) — продолжение разговора,
reply на приглашение «Спросить дневник» (`marks.is_invite`) — новый вопрос дневнику. С LOG-19 реплика владельца
ещё и запись в дневник (с цитатой сообщения бота, без «✅ Сохранила…»), а ответ советчика сохраняет `jobs`.
Всё без reply (и reply на подсказки, «В этот день», «✍️ Ответить в дневник», отклик и прочие сообщения бота) — запись;
у reply перед словами владельца стоит текст сообщения бота с меткой «Бот (…)» (`intake._quote_fields`).
Reply на напоминание о шаге (`marks.is_step_msg`, LOG-15) — тоже запись, но тихая: `life.touch` не вызывается,
запись помечается `entries.quiet = 1` и срок передачи не продлевает (SPEC §6).
Голосовая реплика сохраняется в `media/`, как обычное голосовое, и расшифровывается сразу один раз (запись
с готовым текстом, `tr_state='done'`); не вышло — голос остаётся записью, и его расшифрует очередь.
Действия с моделью идут через реестр задач `jobs.Jobs` (заглушка, защита от повтора, «Повторить»).
Отклик на новую запись (LOG-16) — `echo.Echo` (атрибут `echo`, задаёт `main`): reply-вопросы советчику
до приёма записи не доходят и отклика не вызывают. Reply на отклик (`marks.is_echo_msg`) с LOG-22 — тоже
продолжение разговора с советчиком (решение владельца п. 1, вместо правила LOG-18 «запись без нового отклика»):
реплика — запись, ответ советчика — задача `followup`; новый отклик reply по-прежнему не запускает
(`intake._echo_trigger`). Защита от петли: бот отвечает только человеку ящика и один раз на реплику (`jobs.job_key`).
Подпись бота внизу сообщения (LOG-18, `texts.CAPTION_*`) вырезается (`fmt.strip_caption`) из текста, который
уходит модели в контекст (reply советчику, раздел, шаг), и при правке сообщения после нажатия кнопки.

Кнопки: обработчик из `callbacks` получает остаток `callback_data` и его ответ дописывается в сообщение
(кнопки исчезают). Обработчик из `msg_callbacks` получает ещё и само сообщение и его не правит: так
кнопки под разбором оставляют HTML разбора и кнопки на месте — разделы (`sec`, LOG-14), «✍️ Ответить
в дневник» (`dia`), «⏰ Напомнить о шаге» (`stp`) и «🔁 Повторить» под ошибкой (`rt`); старая «🔊 Озвучить» (`say`) с LOG-26
этапа 5 отвечает `FEATURE_OFF`.
«✍️ Ответить в дневник» (LOG-19) запоминает для приглашения текст разбора (по rid из `dia:<rid>`, иначе из
`bot_msgs` или нажатого сообщения): у записи-ответа цитата «Бот (разбор, ЧЧ:ММ)» — сам разбор, а не приглашение.
LOG-22 этап 2 (SPEC §5б, проводит `main.run`): `callbacks["pace"]` — «Пока не пишите» под сообщением первой
(`proactive.Proactive.on_pace`), `on_reaction` — реакция под ним, `msg_callbacks["story"]` — «🔄 Другой вопрос» под вопросом-историей
(`Proactive.other_question` сам правит сообщение новым вопросом). У голосовой реплики советчику пишется `voice_s`.
LOG-17 (советчик, этап 3): `msg_callbacks["src"]` — «📖 Запись …» под находкой присылает запись-источник
(`memory.send_source`), сообщение с находкой и кнопка остаются.
LOG-26 этап 2: команды админа (`OWNER_COMMANDS`: `/invite`, `/uninvite`, `/approve`, `/decline`, `/applications`,
`/extend`) перехватываются до `/start`, вопросов советчику, `text_hooks` и записи — такой текст никогда не становится
записью дневника и не уходит к моделям; в ящике ответ — `UNSUPPORTED`. LOG-40: у действующего админа их раньше ящика
забирает `access.DeskChat` (`box.Poller`), так что до ящика они доходят только от не-админа.
LOG-50: промокод (`on_promo`, `access.promo_hook`) — ссылка `/start p_<код>` или текст из одного слова, совпавшего с
кодом, — перехватывается после команд и до импорта, шлюза лимита, `/start`, вопросов советчику, `text_hooks` и
записи: человек с закончившимися разговорами тоже может ввести код, а сам код не становится записью и не уходит к
моделям. Голос и подпись к фото кодом не считаются.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Awaitable, Callable

from . import advisor as advisor_mod
from . import bots, diary, facts, fmt, marks, memory, life, recap, texts
from .persona import OWNER
from .db import Db
from .intake import EntryIntake, voice_seconds
from .jobs import PERIOD_KINDS, RETRY_PREFIX
from . import outbox as outbox_mod
from .outbox import Outbox
from .telegram import TelegramError

log = logging.getLogger(__name__)

QUESTION_REACTION = "👀"
# п. 273: короткая просьба об идеях для разговора без reply («о чём поговорить?», «подкинь тему») — сразу разговор
# с темами из памяти, а не запись с откликом через 2 минуты. Длинный текст — рассказ, а не просьба: запись.
TOPICS_MAX_CHARS = 80
_TOPICS_RE = re.compile(
    r"о\s+ч[её]м\s+(?:бы\s+)?(?:нам\s+|мне\s+)?(?:по)?(?:говорить|говорим|рассказать|расскажу|написать|напишу)"
    r"|(?:предложи|подкинь|подскажи|дай|придумай)(?:те)?\s+(?:мне\s+)?(?:какую-нибудь\s+|пару\s+)?(?:тем[уы]|иде[юи])"
    r"|иде[июя]\s+(?:для|о\s+ч[её]м)\s+(?:разговора|поговорить|рассказать)"
    r"|тем[уы]\s+для\s+разговора")


def asks_topics(text: str) -> bool:
    """Короткий текст — просьба об идеях, о чём поговорить (п. 273)."""
    t = " ".join((text or "").lower().split())
    return 0 < len(t) <= TOPICS_MAX_CHARS and _TOPICS_RE.search(t) is not None


# LOG-53: прямая просьба об идеях, совете или темах в коротком ответе на сообщение vetka («собери, предложи»,
# «о чём с папой поговорить?», «что ему сказать?») — ответ по существу (`memory.HINT_IDEAS`), без хода лёгкого слоя.
# В reply и отдельным сообщением (решение владельца 14.12): слова — повелительные («предложи», а не «предложил»).
IDEAS_MAX_CHARS = 200
_IDEAS_RE = re.compile(
    r"\b(?:предложи|собери|подскажи|посоветуй|подкинь|придумай|накидай|подбери)(?:те)?\b"
    r"|\bдай(?:те)?\s+(?:мне\s+)?(?:пару\s+|несколько\s+|какие-нибудь\s+|какой-нибудь\s+)?(?:совет|иде|тем|вариант)"
    r"|\bо\s+ч[её]м\s+(?:бы\s+)?(?:мне\s+|нам\s+)?со?\s+\w+[^.!?\n]*(?:\?|говорить)"
    r"|\bч[её]м\s+(?:бы\s+)?(?:мне\s+|нам\s+)?(?:с|со)\s+\w+\s+заняться"
    r"|\bчто\s+(?:бы\s+)?(?:мне\s+)?(?:ему\s+|ей\s+|им\s+)?(?:сказать|спросить|обсудить|подарить|посоветуешь|посоветуете"
    r"|предложишь|предложите)\b"
    r"|\bкакие\s+(?:есть\s+)?(?:темы|идеи|варианты)\b|\bесть\s+(?:какие-нибудь\s+)?идеи\b"
    r"|\bкак\s+(?:мне\s+)?(?:начать|завести)\s+разговор|\bкак\s+(?:мне\s+)?(?:сблизиться|наладить)"
    r"|\bнуж(?:ен|ны)\s+(?:совет|идеи)\b|\bтем[уы]\s+для\s+разговора\b")


def asks_ideas(text: str) -> bool:
    """Короткий текст — прямая просьба об идеях, совете или темах (LOG-53)."""
    t = " ".join((text or "").lower().split())
    return 0 < len(t) <= IDEAS_MAX_CHARS and _IDEAS_RE.search(t) is not None


MAX_QUESTION = 2000  # как у вопроса из мини-приложения

OWNER_COMMANDS = ("/invite", "/uninvite", "/approve", "/decline", "/applications",  # LOG-26 этап 2, access.Desk
                  "/extend")  # LOG-26 этап 4: продление лимита гостя
BOX_COMMANDS = ("/sos",)  # LOG-26 этап 4: команды каждого ящика; обработчик — box.build_box

Callback = Callable[[str], Awaitable[str]]
MsgCallback = Callable[[str, dict], Awaitable[str]]


def is_owner_private(obj: dict, owner_id: int) -> bool:
    """Сообщение или нажатие кнопки владельца в личном чате с ботом. LOG-26: внутри ящика `owner_id` — id
    человека этого ящика."""
    sender = (obj.get("from") or {}).get("id")
    chat = obj.get("chat") or (obj.get("message") or {}).get("chat") or {}
    return bool(owner_id) and sender == owner_id and chat.get("type") == "private" and chat.get("id") == owner_id


class Bot(EntryIntake):
    """Кнопки, маршрутизация сообщений и вопросы советчику; приём записей — `EntryIntake`. Апдейты подаёт
    `box.Poller` (`handle_update`), по одному внутри ящика."""

    def __init__(self, cfg, db: Db, tg, outbox: Outbox,
                 status: Callable[[], dict], clock: Callable[[], float] = time.time,
                 advisor=None, transcribe: Callable[[str], Awaitable[str]] | None = None, jobs=None,
                 reminders=None):
        self.cfg = cfg
        self.t = texts.view(getattr(cfg, "persona", None) or OWNER)  # LOG-26 этап 4: гостю — на «вы»
        self.db = db
        self.tg = tg
        self.outbox = outbox
        self.status = status
        self.clock = clock
        self.callbacks: dict[str, Callback] = {"here": self._here}
        self.msg_callbacks: dict[str, MsgCallback] = {
            advisor_mod.SECTION_PREFIX: self._section, "dia": self._diary_invite, "say": self._say,
            "stp": self._step, RETRY_PREFIX: self._retry, memory.SOURCE_PREFIX: self._source}
        self.text_hooks: list[Callable[[str], Awaitable[bool]]] = []
        # LOG-39: документ в чате (zip старого дневника) → `importer.Importer.on_document`; False — не его документ
        self.on_document: Callable[[dict], Awaitable[bool]] | None = None
        self.commands: dict[str, Callback] = {}  # /sos (box.build_box); команды админа — в access.DeskChat (LOG-40)
        self._tasks: set[asyncio.Task] = set()
        self.advisor = advisor  # advisor.Advisor, если есть ключ OpenAI
        self.jobs = jobs  # jobs.Jobs (есть вместе с advisor): reply советчику, на приглашение, кнопки под разбором
        self.reminders = reminders  # reminders.Reminders: «⏰ Напомнить о шаге»
        self.echo = None  # echo.Echo: отклик на новую запись (LOG-16), есть вместе с advisor
        self.limit = None  # limits.GuestLimit (LOG-26 этап 4): лимит гостя; у владельца None
        self.on_entry: Callable[[str], None] | None = None  # LOG-44: метрика записи (`metrics.Metrics.entry`)
        self.on_reaction: Callable[[int], Awaitable[None]] | None = None  # 👍 под сообщением первой (`Proactive.on_reaction`)
        self.on_promo: Callable[[str], Awaitable[str | None]] | None = None  # LOG-50: `access.promo_hook`
        self.hello = ""  # LOG-62: «мы уже знакомы» — знакомому человеку в новом боте (`box.build_box`)
        self.transcribe = transcribe  # путь .ogg → текст
        outbox.on_sent = self.on_sent

    # --- апдейты ---------------------------------------------------------------
    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    async def handle_update(self, upd: dict) -> None:
        if "callback_query" in upd:
            await self._callback(upd["callback_query"])
        elif "message" in upd:
            await self._message(upd["message"])
        elif "message_reaction" in upd:
            await self._reaction(upd["message_reaction"])

    async def _reaction(self, r: dict) -> None:
        """Реакция человека на сообщение: важна только под сообщением первой (`Proactive.on_reaction`). Снятая — не ответ."""
        if self.on_reaction is None or not r.get("new_reaction") or \
                not is_owner_private({"from": r.get("user"), "chat": r.get("chat")}, self.cfg.owner_id):
            return
        await self.on_reaction(r.get("message_id"))

    # --- кнопки ----------------------------------------------------------------
    async def _callback(self, cq: dict) -> None:
        msg = cq.get("message") or {}
        if not is_owner_private({"from": cq.get("from"), "chat": msg.get("chat")}, self.cfg.owner_id):
            return
        life.touch(self.db, self.clock())
        prefix, _, rest = (cq.get("data") or "").partition(":")
        msg_handler = self.msg_callbacks.get(prefix)
        answer, edit = "", False
        try:
            if msg_handler:  # сообщение не правится: разметка и кнопки остаются
                answer = await msg_handler(rest, msg)
            else:
                handler = self.callbacks.get(prefix)
                answer = await handler(rest) if handler else ""
                edit = True
        except Exception as e:
            # действие могло частично выполниться: сообщение и кнопки не трогаем, текст нейтральный
            log.error("callback %s: %s", prefix, type(e).__name__)
            answer, edit = self.t.CALLBACK_FAILED, False
        finally:  # нажатие всегда получает ответ, иначе у кнопки остаются «часики»
            await self._answer_callback(cq["id"], answer)
        if edit and answer and msg.get("message_id"):
            try:  # убрать кнопки, чтобы не нажать второй раз; подпись «Ответь кнопкой ниже» без кнопок не нужна
                await self.tg.edit_message_text(self.cfg.owner_id, msg["message_id"],
                                                fmt.strip_caption(msg.get("text") or "") + f"\n\n→ {answer}")
            except TelegramError:
                pass

    async def _answer_callback(self, callback_id: str, answer: str) -> None:
        try:
            await self.tg.answer_callback(callback_id, answer)
        except TelegramError as e:
            log.warning("answerCallbackQuery: %s", e)

    async def _here(self, _rest: str) -> str:
        life.touch(self.db, self.clock())  # LOG-40: отметки в старой папке нет ни у кого
        return texts.HERE_THANKS

    def _started(self, status: str, kind: str, ok: str) -> str:
        """Ответ на нажатие по итогу `Jobs.start`."""
        if status == "started":
            return ok
        if status == "duplicate":
            return texts.JOB_DUPLICATE_REVIEW if kind in PERIOD_KINDS else texts.JOB_DUPLICATE
        return self.t.JOB_FULL

    async def _section(self, rest: str, msg: dict) -> str:
        """Кнопка раздела под разбором → советчик в фоне подробно о пункте; ответ — reply на разбор."""
        parsed = advisor_mod.parse_section(rest)
        if parsed is None:
            return ""
        if self.jobs is None:
            return self.t.ADVISOR_OFF
        review = fmt.strip_caption(msg.get("text") or "")
        if not review.strip() or not msg.get("message_id"):
            return self.t.SECTION_GONE
        n, start, end = parsed
        status, _ = await self.jobs.start("section", {"n": n, "start": start.isoformat(), "end": end.isoformat(),
                                                      "review": review[:advisor_mod.CONTEXT_REPLY_CHARS]},
                                          reply_to=msg["message_id"])
        return self._started(status, "section", texts.SECTION_STARTED.format(n=n))

    async def _diary_invite(self, rest: str, msg: dict) -> str:
        """«✍️ Ответить в дневник»: приглашение без пометки маршрута — reply на него обычная запись (продлевает
        рубильник). Для цитаты (LOG-19) приглашению запоминается текст разбора: из `reviews` по rid (`dia:<rid>`),
        иначе весь текст нажатого сообщения из `bot_msgs`, иначе его видимый текст без подписи."""
        sent = await self.tg.send_message(self.cfg.owner_id, self.t.DIARY_INVITE)
        now = self.clock()
        row = self.db.review(rest) if rest else None
        if row is not None:
            text, at = advisor_mod.plain_text(row["html"]), row["created"]
        else:
            q = marks.quote_for(self.db, msg.get("message_id"), now)
            if q is not None and q.text:
                text, at = q.text, q.at
            else:
                text, at = fmt.strip_caption(msg.get("text") or "").strip(), msg.get("date") or now
        if text:
            marks.remember(self.db, [sent["message_id"]], "review", text, at, now)
        return texts.DIARY_INVITE_SENT

    async def _say(self, rest: str, msg: dict) -> str:
        """Старая кнопка «🔊 Озвучить» под разбором: озвучки нет с LOG-26 этапа 5 — честный ответ, без модели."""
        return self.t.FEATURE_OFF

    async def _step(self, rest: str, msg: dict) -> str:
        """«⏰ Напомнить о шаге»: через 7 дней «Неделю назад ты собирался: …»."""
        if self.reminders is None:
            return self.t.ADVISOR_OFF
        return self.reminders.add(rest, fmt.strip_caption(msg.get("text") or ""))

    async def _source(self, rest: str, msg: dict) -> str:
        """«📖 Запись …» под находкой (LOG-17 п. 7): запись-источник в чат reply на её сообщение; кнопки остаются."""
        ok = rest.isdigit() and await memory.send_source(self.db, self.tg, self.cfg.owner_id, int(rest))
        return texts.SOURCE_SENT if ok else texts.SOURCE_GONE

    async def _retry(self, rest: str, msg: dict) -> str:
        """«🔁 Повторить» под «⚠️ …»: та же задача, сообщение ошибки снова становится заглушкой."""
        if self.jobs is None:
            return self.t.ADVISOR_OFF
        return await self.jobs.retry(rest, msg.get("message_id"))

    # --- сообщения -------------------------------------------------------------
    def _quiet(self, m: dict) -> bool:
        """Reply на напоминание о шаге: запись есть, признака связи нет (ни основному рубильнику, ни хранителю)."""
        rt_id = (m.get("reply_to_message") or {}).get("message_id")
        return rt_id is not None and marks.is_step_msg(self.db, rt_id, self.clock())

    async def _message(self, m: dict) -> None:
        if not is_owner_private(m, self.cfg.owner_id):
            return
        if not self._quiet(m):  # узкое исключение: всё остальное от владельца — признак связи, как раньше
            life.touch(self.db, self.clock())
        text = (m.get("text") or "").strip()
        if text.startswith("/status"):
            await self._reply(m, self._status_text())
            return
        if text.startswith("/"):
            parts = text.split(maxsplit=1)
            cmd = parts[0].split("@", 1)[0].lower()
            # никогда не запись: ник из /invite не должен попасть в дневник и к моделям; /sos — до записи и вопросов
            if cmd in OWNER_COMMANDS + BOX_COMMANDS:
                await self._command(m, cmd, parts[1].strip() if len(parts) > 1 else "")
                return
        # LOG-50: промокод — до лимита (вернёт ответы тому, у кого они кончились) и до записи
        if text and self.on_promo is not None:
            answer = await self.on_promo(text)
            if answer:
                await self._reply(m, answer)
                return
        # LOG-62: знакомый человек открыл второго бота — вместо заявки, согласия и Диска одна строка
        word, _, rest = text.partition(" ")
        if self.hello and word.partition("@")[0] == "/start" and (bots.arrived() or rest.strip() == bots.MOVE):
            await self._reply(m, self.hello)
            return
        # LOG-39: zip старого дневника — импорт, не запись; до лимита: расходы импорта в лимит не идут
        if m.get("document") and self.on_document is not None and await self.on_document(m):
            return
        # LOG-51, LOG-52: лимит закончился — к моделям ничего не идёт; в дневник идёт только текст сообщения (без строки
        # «что дальше» и без отклика — о нём сказал `gate`), на него сразу 👌, и он ждёт общего ответа, когда лимит
        # обновится; голос не скачивается и не сохраняется, фото и место не сохраняются — `gate` просит написать словами
        gated = ""
        if self.limit is not None:
            gated = await self.limit.gate(text, voice=bool(m.get("voice")), caption=(m.get("caption") or "").strip())
        if gated == "done":
            return
        if text.startswith("/start") or text.startswith("/help"):  # LOG-90: знакомому на /start — приглашение рассказать
            await self._reply(m, self.t.START_AGAIN if text.startswith("/start") else self.t.UNSUPPORTED)
            return
        # LOG-85 этап 3: факты по дням — только по прямой просьбе человека («что ты отмечаешь по дням?»), без модели
        if text and not m.get("reply_to_message") and facts.asks_day_facts(text):
            persona = getattr(self.cfg, "persona", None) or OWNER
            await self._reply(m, facts.format_day_facts(self.db, vy=persona.guest))
            return
        when = diary.local_dt(m["date"], self.cfg.tz)
        day, hm = diary.day_str(when), diary.hhmm(when)
        if gated in ("hold", "asked"):
            # без строки подтверждения и без 👌 с Диска (`ack=False`): 👌 — сразу, Диск может быть недоступен
            eid = self._new_entry(m, day, hm, ack=False, echo=False, text=text)
            await self._react(m)
            self.limit.hold(eid)
            if gated == "asked":
                recap.mark(self.db, recap.cover([self.db.entry(eid)]))
            return
        # до text_hooks: «да» в ответ советчику — реплика ему, а не ответ на предложение текста наследникам
        if await self._question(m, text, day, hm):
            return
        if text:
            for hook in self.text_hooks:
                if await hook(text):
                    return
        if m.get("voice"):
            await self._voice(m, day, hm)
        elif m.get("photo"):
            await self._photo(m, day, hm)
        elif m.get("location") or m.get("venue"):
            # решение владельца 16.12: точка на карте — не запись, координаты не хранятся и никуда не уходят. Сдвиги живой
            # геопозиции приходят как `edited_message`: их бот не запрашивает и не разбирает, ответ один на всю трансляцию
            await self._reply(m, self.t.PLACE_IN_WORDS)
        elif text:
            self._new_entry(m, day, hm, text=text)
        else:
            await self._reply(m, self.t.UNSUPPORTED)

    async def _command(self, m: dict, cmd: str, rest: str) -> None:
        handler = self.commands.get(cmd)
        if handler is None:
            await self._reply(m, self.t.UNSUPPORTED)
            return
        markup = None
        try:
            answer = await handler(rest)
            if isinstance(answer, tuple):  # ответ с кнопкой
                answer, markup = answer
        except Exception as e:
            log.error("command %s: %s", cmd, type(e).__name__)
            answer = self.t.CALLBACK_FAILED
        await self._reply(m, answer, markup)

    # --- вопросы советчику ------------------------------------------------------
    async def _question(self, m: dict, text: str, day: str, hm: str) -> bool:
        """Reply советчику или на приглашение «Спросить дневник» → советчик в фоне. True — сообщение обработано.

        LOG-19: реплика сохраняется записью всегда — и когда вопрос ушёл советчику (без «✅ Сохранила…», реакция 👀,
        `entry_id` в параметрах задачи: ответ советчика `jobs` сохранит отдельной записью), и когда не ушёл
        (три задачи в работе, тот же вопрос уже готовится, расшифровка не удалась). Отклик реплика не запускает
        (`intake._echo_trigger`), рубильник продлён ещё в `_message`.
        LOG-22: reply на отклик (`echo_msgs`) — тоже разговор с советчиком, как reply на его сообщение. В параметрах
        задачи `talk_to` — id сообщения бота, на которое ответили: по нему `jobs._followup` считает обмены."""
        jobs = self.jobs
        if jobs is None:
            return False
        rt = m.get("reply_to_message")
        # п. 273: «о чём поговорить?» без reply — темы из памяти сразу; LOG-53: и прямая просьба об идеях («о чём с
        # папой поговорить?») — `ideas` ставится ниже
        topics = not rt and (asks_topics(text) or asks_ideas(text))
        # LOG-65: «как прошли мои последние недели?» без reply — тоже разговор, а не запись с откликом; голос без reply
        # разберёт `echo.Echo.tick`, когда его расшифруют
        today = diary.local_dt(m["date"], self.cfg.tz).date()
        period = (not rt and bool(m.get("text")) and not memory.crisis_hint(text)
                  and recap.asked(text, today) is not None)
        if not rt and not topics and not period:
            return False  # без reply — запись
        now = self.clock()
        rt = rt or {}
        to_advisor = topics or period or (marks.is_advisor_msg(self.db, rt.get("message_id"), now)
                                or marks.is_echo_msg(self.db, rt.get("message_id"), now))
        if not (to_advisor or marks.is_invite(self.db, rt.get("message_id"), now)):
            return False
        if not text and not m.get("voice"):
            return False  # фото в ответ советчику или на приглашение — обычная запись; прочее — как без reply
        fields: dict = {"text": text}
        files: list = []
        path = None
        if m.get("voice"):
            saved = await self._save_download(m, m["voice"]["file_id"], day, hm, "ogg")
            if saved is None:
                return True  # «не получилось скачать, пришли ещё раз»: повтор reply — тоже вопрос
            name, path = saved
            rel = f"{diary.media_dir(day)}/{name}"
            fields = {"attachments": [{"kind": "voice", "name": name}], "voice_path": str(path),
                      "tr_state": "pending", "voice_s": voice_seconds(m)}
            files = []  # голос не уходит на Диск (LOG-26; LOG-40 — у всех, и у владельца)
        if jobs.full():  # до расшифровки: реплика — обычная запись (голос расшифрует очередь), вопроса нет
            self._new_entry(m, day, hm, files=files, say=False, echo=not period, **fields)
            await self._reply(m, self.t.JOB_FULL_SAVED)
            return True
        if path is not None:
            text = await self._transcribe_saved(path)
            if text is None:  # расшифровка не удалась: голос уже лежит в media/, становится записью
                self._new_entry(m, day, hm, files=files, say=False, **fields)
                await self._reply(m, self.t.VOICE_QUESTION_FAILED)
                return True
            fields.update(text=text, tr_state="done")  # расшифровано один раз: очередь не платит второй раз
            # голос стирается с сервера сразу после расшифровки (LOG-26 этап 3, LOG-40 — у всех); сбой удаления не
            # роняет реплику — `voice_path` остаётся, и его подметёт `Outbox.sweep_voice` (этап 4)
            if await outbox_mod.unlink_voice(path):
                fields["voice_path"] = None
        # LOG-65: ответ о периоде даёт разговор; в пачке отклика та же просьба получила бы второй ответ (`Echo._recap`)
        eid = self._new_entry(m, day, hm, files=files, ack=False, echo=not period, **fields)
        if period:
            kind, params = "followup", {"context": "", "reply": text, "entry_id": eid}
        elif topics:
            kind, params = "followup", {"context": memory.TOPICS_SELF_CONTEXT, "reply": text, "entry_id": eid,
                                        "topics": True}
            if asks_ideas(text):
                params["ideas"] = True
        elif to_advisor:
            context = fmt.strip_caption(rt.get("text") or rt.get("caption") or "")[:advisor_mod.CONTEXT_REPLY_CHARS]
            kind, params = "followup", {"context": context, "reply": text, "entry_id": eid,
                                        "talk_to": rt.get("message_id")}
            if asks_ideas(text):  # LOG-53: просьба — ответ по существу, без хода лёгкого слоя
                params["ideas"] = True
        else:
            kind, params = "ask", {"question": text[:MAX_QUESTION], "entry_id": eid}
        status, _ = await jobs.start(kind, params, reply_to=m["message_id"])
        if status != "started":  # тот же вопрос уже готовится или задач в работе три (заняли, пока шла расшифровка)
            # ответа на реплику не будет: она — обычная запись; о ней говорит этот ответ, строки подтверждения нет
            await self._reply(m, self.t.JOB_FULL_SAVED if status == "full" else self._started(status, kind, ""))
            self.db.update_entry(eid, ack_state="done")  # 👌, когда ляжет на Диск (`on_sent`)
            if self.db.entry(eid)["sent"]:
                await self._react(m)
            return True
        await self._react(m, QUESTION_REACTION)
        return True

    async def _transcribe_saved(self, path) -> str | None:
        """Расшифровать голосовую реплику из `media/` (LOG-19: файл остаётся, это вложение записи)."""
        if self.transcribe is None:
            return None
        try:
            text = (await self.transcribe(str(path))).strip()
        except Exception as e:
            log.warning("voice question: %s", type(e).__name__)
            return None
        return text or None

    def _status_text(self) -> str:
        s = self.status()
        return self.t.STATUS.format(queue=s["queue"], drive=s["drive"])

    # --- ответы в чат -------------------------------------------------------------
    async def _react(self, m: dict, emoji: str = texts.REACTION) -> None:
        try:
            await self.tg.set_reaction(self.cfg.owner_id, m["message_id"], emoji)
        except TelegramError as e:
            log.warning("reaction: %s", e)

    async def _reply(self, m: dict, text: str, markup: dict | None = None) -> None:
        try:
            await self.tg.send_message(self.cfg.owner_id, text, reply_markup=markup, reply_to=m.get("message_id"))
        except TelegramError as e:
            log.warning("reply: %s", e)
