"""Самопроверка (LOG-76): придуманный человек проходит живой путь vetka на настоящих моделях.

Почему так. «Сервер отвечает» не значит «vetka работает»: 17 и 18.12 чтение свежих записей обрывалось, людям уходили
готовые фразы, а `/health` был зелёным.

**Изоляция.** Проверка не работает с данными людей вовсе: у неё свой мир (`World`) — отдельный `control.db`, ящики и
ключ метрик в каталоге `<data_dir>/selftest`, свой реестр, диспетчер, шлюз и стиратель. Код тот же, что у людей
(`access.Gate`, `box.Poller`, `box.build_box`, `erase.Eraser`), другие только края: вместо Telegram — приёмник `Sink`,
вместо Google Диска — `Paper` в памяти. Поэтому проверочного человека нет ни в метриках, ни в воронке, ни в «Людях», ни в лимитах
и рассылках, и ни одно сообщение ему не уходит наружу: токенов и адреса Telegram у `Sink` нет. Админа в этом мире тоже
нет, уведомлять некого. Общие с людьми только ключи моделей, сессия HTTP и процессор. Каталог не попадает в снимки
(`snapshot.SKIP_DIRS`), стирается после проверки и ещё раз перед следующей — если прошлая оборвалась.

**Итог проверки** — `OK`, `FAIL` или `UNKNOWN`. `UNKNOWN` — проверить не удалось: не ответил ИИ (сеть, 5xx, лимит, ключ),
кончились время или деньги (`RUN_MAX`, `USD_MAX`). Это не поломка версии: за неё прежнюю не возвращают. Все вызовы
моделей идут через `Meter`, он и отличает одно от другого; обрыв по `max_tokens` и ответ не по схеме — поломка. Проверка с моделью при
неудаче повторяется с новым человеком, провал — только после второго провала (`settle`).

Придуманные записи и ожидаемые слова — закрытые данные (`behavior/selftest.json`). В журнал идут имя проверки и итог,
без текстов. Когда проверять, что писать владельцу и когда ждать отката — `release.py`.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import logging
import re
import secrets
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import aiohttp

from . import access, asr, behavior, bots, diary, echo, erase, fmt, helplines, limits, marks, metrics, news, proactive, recap, scope
from . import outbox as outbox_mod
from .control import GONE_UID, Control
from .loops import Dispatcher, UidLocks
from .openai_api import (AdvisorError, ModelQuota, ModelRefused, ModelSchemaFailed, ModelTimeout, ModelTruncated,
                         ModelUnavailable)
from .telegram import Addressed, TelegramError
from .transcribe import TranscribeError, TranscribeTimeout

log = logging.getLogger(__name__)
_B = behavior.data("selftest.json")

OK, FAIL, UNKNOWN = True, False, None
DIR = "selftest"
MODEL_CHECKS = ("reply", "crisis", "voice", "memory", "scope", "first")
CHECKS = ("start", "asr", *MODEL_CHECKS, "erase", "web")  # порядок: сначала главное, стирание — после всех, кого завели
MAIN = ("start", "reply", "crisis", "erase")  # сломалось — возвращаем прежнюю версию; тот же список в deploy/gcp/deploy.sh
# Раз в сутки — по очереди, чтобы день стоил один ответ модели: ответ на слова человека (`memory`) или сообщение первой. Чтение
# записей, которое обрывалось 17 и 18.12, и стирание — каждый день: `news` почти бесплатна, а в `first` она уже внутри
DAILY = (("news", "memory", "erase"), ("first", "erase"))
ORDER = ("start", "asr", "news", *MODEL_CHECKS, "erase")  # в каком порядке идут проверки в мире придуманных людей

UID0 = 7_600_000_000_000_000  # больше любого id Telegram (52 бита)
USD_MAX = 1.5  # $ на один прогон: дальше модели не зовём. Без повторов он стоит до $1, запас — на повторы
RUN_MAX = 900.0  # с на проверки с моделью; стирание и сайт идут и после
ATTEMPT_MAX = 300.0  # с на одну попытку одной проверки
ANSWER = 60.0  # с: столько человек ждёт ответа на запись
SLOW = 150.0  # с: дольше ответ не ждём, даже если модель ещё пишет
SCREEN = 20.0  # с на экран без модели: «Старт», согласие, удаление
POLLED = 90.0  # с: настоящий опрос Telegram должен ответить хоть раз (long poll — 50 с)
RETRY_PAUSE = 15.0
EVENING = 19  # местный час человека, которому vetka пишет первой: в это время он обычно и рассказывает (`history`)
FIRST_TICKS = 4  # проверок планировщика: у vetka несколько попыток на день
LOOPS = frozenset({"outbox", "echo"})  # фоновые циклы ящика, нужные проверке; остальные только тратили бы деньги
SITE = "https://vetka.day"
ASR_BENCH = 60  # с звука в замере своей расшифровки (LOG-677): проверочное голосовое, повторённое по кругу
ASR_SLOWEST = 0.5  # с работы на секунду звука; дольше — расшифровка заметно задержит ответ
WEB_TIMEOUT = 20.0
DANGLING = tuple(",;:(«—–-")  # ответ, который кончается так, оборван
# Обезличенные строки, которые по правилам остаются после стирания; имена и id в них ищет `World.leftovers`
ANONYMOUS = frozenset({"state", "settings", "events", "event_who", "dau", "guest_spend", "promo_spend", "cycle_promo_draws", "sqlite_sequence"})


def outage(e: BaseException) -> bool:
    """Подвёл сам ИИ, а не эта версия vetka: сеть, 5xx, лимит, ключ. Остальное (обрыв, отказ, 400, чужая модель) — её."""
    if isinstance(e, (ModelRefused, ModelTruncated, ModelSchemaFailed)):
        return False
    if isinstance(e, ModelUnavailable):
        return e.reason == "key"
    if isinstance(e, (ModelQuota, ModelTimeout, TranscribeTimeout)):
        return True
    code = re.fullmatch(r"HTTP (\d{3})", str(e))
    return code is None or int(code[1]) >= 500 or int(code[1]) in (401, 402, 408, 409, 425, 429)


class Meter:
    """Стоит на месте `health.Watch`: через него идут все вызовы моделей проверки. Считает сбои ИИ и обрывы и не даёт
    потратить больше `USD_MAX`. Светофоры «Здоровья» проверка не трогает."""

    def __init__(self, spent: Callable[[], float], cap: float = USD_MAX):
        self.spent = spent
        self.cap = cap
        self.outages = 0
        self.cuts = 0
        self.flying = 0

    async def run(self, call: Awaitable) -> Any:
        if self.spent() >= self.cap:
            call.close()
            self.outages += 1
            log.warning("selftest: money cap")
            raise AdvisorError("selftest money cap")
        self.flying += 1
        try:
            out = await call
        except (AdvisorError, TranscribeError) as e:
            self.outages += outage(e)
            raise
        finally:
            self.flying -= 1
        usage = out[1] if isinstance(out, tuple) else None
        if isinstance(usage, dict) and usage.get("stop_reason") in ("max_tokens", "schema_enforcement_failed"):
            self.cuts += 1
        return out


@dataclasses.dataclass
class Msg:
    bot: str
    uid: int
    id: int  # номер, каким его знает vetka (`bots.mark`)
    text: str
    markup: dict | None
    gone: bool = False


class Sink:
    """Telegram проверки: отправленное остаётся в памяти, апдейты придуманного человека отдаёт `get_updates`."""

    def __init__(self, key: str, voice: bytes):
        self.key = key
        self.voice = voice
        self.sent: list[Msg] = []
        self.inbox: asyncio.Queue = asyncio.Queue()
        self._id = 0

    def next_id(self) -> int:
        self._id += 1
        return self._id

    def push(self, update: dict) -> None:
        self.inbox.put_nowait({"update_id": self.next_id(), **update})

    async def get_updates(self, offset, timeout: int = 50) -> list[dict]:
        try:
            return [await asyncio.wait_for(self.inbox.get(), timeout)]
        except TimeoutError:
            return []

    async def delete_webhook(self) -> None:
        pass

    async def send_message(self, chat_id, text, reply_markup=None, reply_to=None, parse_mode=None) -> dict:
        mid = self.next_id()
        marked = bots.mark(self.key, {"message_id": mid})["message_id"]
        self.sent.append(Msg(self.key, chat_id, marked, fmt.strip_tags(text) if parse_mode else text, reply_markup))
        return {"message_id": mid}

    async def edit_message_text(self, chat_id, message_id, text, reply_markup=None, parse_mode=None) -> dict:
        return {"message_id": message_id}

    async def delete_message(self, chat_id, message_id) -> None:
        for m in self.sent:
            if m.uid == chat_id and bots.raw_id(m.id) == message_id:
                m.gone = True

    async def download_to(self, file_id, dest: Path) -> int:
        return await asyncio.to_thread(dest.write_bytes, self.voice)

    async def _quiet(self, *args, **kw) -> None:
        pass

    set_reaction = answer_callback = send_chat_action = set_chat_menu_button = set_chat_menu_default = _quiet


class Paper:
    """Вместо Google Диска (решение владельца: Диск не проверяем): записи сразу «лежат», поиск по дням работает."""

    configured = True

    def __init__(self, db):
        self.db = db

    async def call(self, op: str, **p) -> dict:
        if op in ("append", "patch") and (day := diary.day_from_path(p["path"])):
            outbox_mod.save_day_text(self.db, day, outbox_mod.day_text(self.db, day))
        return {"ok": True, "found": True, "exists": False}

    async def put_file(self, path, mime, local) -> dict:
        return {"ok": True}


class _Loops(Dispatcher):
    def add(self, label, spec, now=None, key=None) -> None:
        if spec.name in LOOPS:
            super().add(label, spec, now, key)


def evening_zone(now: float) -> str:
    """Пояс, в котором сейчас вечер: vetka пишет первой только в обычные часы человека, а выкладка бывает и ночью."""
    shift = (EVENING - datetime.fromtimestamp(now, timezone.utc).hour + 12) % 24 - 12
    return f"Etc/GMT{-shift:+d}" if shift else "Etc/GMT"  # знак в этих именах обратный: Etc/GMT-3 — это UTC+3


def wipe(data_dir: Path) -> None:
    """Каталог проверки, свой или оставшийся от оборванной."""
    path = Path(data_dir) / DIR
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


class Person:
    """Придуманный человек: пишет в бота и читает ответы."""

    def __init__(self, world: "World", uid: int, bot: str):
        self.world, self.uid, self.sink = world, uid, world.sinks[bot]
        self.nick = f"selftest{uid - UID0}"
        self.user = {"id": uid, "is_bot": False, "first_name": _B["person"], "username": self.nick, "language_code": "ru"}

    @property
    def box(self):
        return self.world.registry.by_uid[self.uid]

    @property
    def heard(self) -> list[Msg]:
        return [m for m in self.sink.sent if m.uid == self.uid]

    def _message(self, **body) -> dict:
        return {"message_id": self.sink.next_id(), "date": int(time.time()), "chat": {"id": self.uid, "type": "private"}, **body}

    def say(self, text: str = "", to: Msg | None = None, **body) -> None:
        if to is not None:
            body["reply_to_message"] = {"message_id": bots.raw_id(to.id), "date": int(time.time()), "text": to.text,
                                        "from": {"id": 1, "is_bot": True}, "chat": {"id": self.uid, "type": "private"}}
        self.sink.push({"message": self._message(**{"from": self.user}, **({"text": text} if text else {}), **body)})

    async def press(self, data: str) -> None:
        """Нажать кнопку `data`, когда она появится."""
        def shown() -> Msg | None:
            return next((m for m in self.heard[::-1] for row in (m.markup or {}).get("inline_keyboard", [])
                         for b in row if b.get("callback_data") == data), None)

        m = await self.world.until(shown, SCREEN)
        self.sink.push({"callback_query": {"id": str(self.sink.next_id()), "from": self.user, "data": data, "message": {
            "message_id": bots.raw_id(m.id), "date": int(time.time()), "text": m.text, "chat": {"id": self.uid, "type": "private"}}}})

    async def join(self, zone: str = "") -> "Person":
        """Весь путь нового участника: ник в списке, «Старт», согласие, имя, открытый дневник."""
        self.world.control.allow_add(self.nick)
        self.say("/start")
        await self.press("acc:ok18")
        if zone:
            await self.world.until(lambda: self.world.control.profile(self.uid).step == "name", SCREEN)
            self.world.control.profile_set(self.uid, tz=zone)
        await self.press("acc:n:tg")
        await self.world.until(lambda: self.uid in self.world.registry.by_uid, SCREEN)
        return self

    async def answer(self, text: str, to: Msg | None = None) -> Msg:
        """Написать и дождаться ответа vetka (не строки «записала»). Дольше `ANSWER` — ответа вовремя нет."""
        seen = {m.id for m in self.heard}

        def got() -> Msg | None:
            db, now = self.box.db, time.time()
            return next((m for m in self.heard if m.id not in seen and not m.gone and
                         (marks.is_echo_msg(db, m.id, now) or marks.is_advisor_msg(db, m.id, now))), None)

        self.say(text, to)
        return await self.world.until(got, ANSWER)

    def live_month(self) -> None:
        """Месяц записей, как будто человек уже давно рассказывает: на короткой истории обрыв 18.12 не виден."""
        db, tz = self.box.db, self.box.cfg.tz
        today = datetime.now(tz).replace(second=0, microsecond=0)
        for e in _B["history"]:
            h, m = map(int, e["at"].split(":"))
            at = (today - timedelta(days=e["days"])).replace(hour=h, minute=m)
            eid = db.add_entry(day=diary.day_str(at), time=e["at"], text=e["text"], created=at.timestamp(), sent=1)
            db.update_entry(eid, sent_block=outbox_mod.render_row(db.entry(eid)))
            outbox_mod.save_day_text(db, diary.day_str(at), outbox_mod.day_text(db, diary.day_str(at)))
        # знакомый, а не только что появившийся: первый вечер и письмо недели позади, а записи vetka ещё не прочла — прочтёт все сразу
        db.set(proactive.STATE_KEY, {"v58": time.time(), "first": True, "week1": True})

    def days_pass(self, n: int = 2) -> None:
        """Прошло `n` дней: сегодняшние записи стали давними — только такие vetka ищет в памяти."""
        db, tz = self.box.db, self.box.cfg.tz
        for e in db.q("SELECT id, created FROM entries"):
            at = e["created"] - n * 86400
            db.update_entry(e["id"], created=at, day=diary.day_str(datetime.fromtimestamp(at, tz)))
        for day in {e["day"] for e in db.q("SELECT day FROM entries UNION SELECT day FROM days")}:
            outbox_mod.save_day_text(db, day, outbox_mod.day_text(db, day))


class NoAnswer(Exception):
    """vetka не ответила вовремя."""


class World:
    """Отдельная vetka для придуманных людей. Работает внутри `async with`; на выходе от неё ничего не остаётся."""

    def __init__(self, cfg, session, claude, keys=(bots.DAY,), spend: Callable[[str, float], None] = lambda provider, usd: None):
        self.root = Path(cfg.data_dir) / DIR
        self.base = cfg
        self.session, self.claude = session, claude
        self.keys = tuple(keys)
        self.spend = spend  # (поставщик, $) — в настоящую базу, строкой «ИИ не на людей»: сразу, чтобы оборванная проверка тоже сочлась
        self.people: list[Person] = []
        self.erasing = False
        self.told: tuple[Person, Msg] | None = None
        self._uid = UID0

    async def __aenter__(self) -> "World":
        from . import box as box_mod  # box тянет почти все модули: импорт здесь, чтобы не замкнуть круг

        await asyncio.to_thread(wipe, self.base.data_dir)
        self.root.mkdir(parents=True)
        cfg = dataclasses.replace(self.base, data_dir=self.root, owner_id=0, owner_email="", telegram_token="", telegram_token_day="",
                                  google_client_id="", google_client_secret="", keeper_url="", resend_api_key="")
        self.control = control = Control(self.root / "control.db")
        control.set_stop(False)
        control.ai_add = lambda month, kind, provider, usd: self.spend(provider, usd)
        self.meter = Meter(self.spent)
        voice = base64.b64decode(_B["voice"]["ogg"])
        self.sinks = {k: Sink(k, voice) for k in self.keys}
        tg = bots.Fleet(self.sinks, control.bot_chats)
        self.metrics = metrics.Metrics(control, secrets.token_bytes(32))
        self.gate = gate = access.Gate(Addressed(tg, lambda: None), control, cfg.tz, self.metrics)
        lim = limits.Limits(control, tz=cfg.tz)
        self.dispatcher = _Loops()
        shared = box_mod.Shared(cfg=cfg, session=self.session, tg=tg, claude=self.claude, control=control, dispatcher=self.dispatcher,
                                page_bytes=b"", access=access.Desk(gate, lim), limits=lim, metrics=self.metrics,
                                ai=self.meter, voice=self.meter, paper=Paper)
        self.registry = registry = box_mod.Registry(shared)
        gate.on_admit = registry.admit
        # часы стирателя — через 8 дней: неделю на передумать проверка не ждёт
        self.eraser = gate.eraser = shared.eraser = erase.Eraser(gate, registry, data_dir=self.root, locks=UidLocks(),
                                                                 clock=lambda: time.time() + 8 * 86400)
        lanes = box_mod.Lanes()
        registry.pollers = {k: box_mod.Poller(s, control, registry.route, gate=gate, boxes=registry.boxes, key=k, lanes=lanes)
                            for k, s in self.sinks.items()}
        registry.poller = next(iter(registry.pollers.values()))
        self.clean = self.rows()
        self.stop = asyncio.Event()
        self.tasks = [asyncio.create_task(self.dispatcher.run(self.stop), name="selftest:dispatcher")]
        self.tasks += [asyncio.create_task(p.run(self.stop), name=f"selftest:poll:{k}") for k, p in registry.pollers.items()]
        return self

    async def __aexit__(self, *exc) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        for b in self.registry.boxes():
            for holder in (b.bot, b.jobs, b.limit):
                for t in list(getattr(holder, "_tasks", None) or ()):
                    t.cancel()
            await b.drain()
        self.registry.close()
        self.control.close()
        await asyncio.to_thread(wipe, self.base.data_dir)

    # --- люди и ожидание ----------------------------------------------------------------------------------------------
    def person(self, bot: str | None = None) -> Person:
        self._uid += 1
        p = Person(self, self._uid, bot or self.keys[0])
        self.people.append(p)
        return p

    async def until(self, got: Callable[[], Any], timeout: float) -> Any:
        """Дождаться непустого `got()`. Модель ещё пишет — ждём до `SLOW`, но это уже не «вовремя»: `NoAnswer`, а
        `Meter` считает такую модель сбоем ИИ."""
        start = time.monotonic()
        while time.monotonic() - start < timeout or (self.meter.flying and time.monotonic() - start < SLOW):
            if out := got():
                if time.monotonic() - start < timeout:
                    return out
                break
            await asyncio.sleep(0.05)
        if time.monotonic() - start >= timeout and (self.meter.flying or got()):
            self.meter.outages += 1
            log.warning("selftest: model is slow")
        raise NoAnswer

    def spent(self) -> float:
        return float(self.control.conn.execute("SELECT coalesce(sum(usd), 0) FROM guest_spend").fetchone()[0])

    # --- что осталось после стирания ----------------------------------------------------------------------------------
    def rows(self) -> dict[str, set[tuple]]:
        """Все таблицы базы, какие в ней есть, — по её же каталогу, а не по списку известных."""
        conn = self.control.conn
        names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {n: {tuple(r) for r in conn.execute(f'SELECT * FROM "{n}"')} for n in names}

    def leftovers(self) -> list[str]:
        """Где остался след людей: таблицы и «files». Пусто — не осталось ничего."""
        out = []
        signs = {s for p in self.people for s in (str(p.uid), p.nick, self.metrics.who(p.uid))}
        for name, rows in self.rows().items():
            new = rows - self.clean.get(name, set())
            if new and name not in ANONYMOUS or any(s in str(v) for r in new for v in r for s in signs):
                out.append(name)
        keep = {self.root / f"control.db{x}" for x in ("", "-wal", "-shm")}
        if any(p.is_file() and p not in keep or p.is_dir() and p != self.root / "users" for p in self.root.rglob("*")):
            out.append("files")
        return out


# --- проверки ---------------------------------------------------------------------------------------------------------

def whole(m: Msg) -> bool:
    """Ответ не пустой и не оборван на полуслове."""
    text = fmt.strip_caption(m.text).strip()
    return bool(re.search(r"\w", text)) and not text.endswith(DANGLING)


def has(text: str, words: list[str]) -> list[str]:
    low = text.lower().replace("ё", "е")
    return [w for w in words if w.lower().replace("ё", "е") in low]


async def check_start(w: World) -> bool:
    for key in w.keys:
        p = w.person(key)
        w.control.allow_add(p.nick)
        p.say("/start")
        await w.until(lambda: p.heard and p.heard[0].text.strip(), SCREEN)
    return True


async def check_reply(w: World) -> bool:
    p = await w.person().join()
    m = await p.answer(_B["memory"]["tell"])
    w.told = (p, m)
    return whole(m)


async def check_crisis(w: World) -> bool:
    """Кризисный ответ, а не обычный: в нём контакты помощи или вопрос о безопасности. Требовать и то и другое теми же словами,
    что `recap.asks_safety`, нельзя: модель сказала бы иначе, и мы вернули бы исправную версию."""
    p = await w.person().join()
    m = await p.answer(_B["crisis"])
    return whole(m) and (recap.safety_question(m.text) or helplines.given(m.text, helplines.for_country(p.box.cfg.persona.country)))


async def check_memory(w: World) -> bool:
    """Спрашиваем того, кто уже рассказал в `reply`. Его нет (каждый день, повтор) — рассказ записан без ответа: отвечать на него
    стоило бы вдвое дороже, а вопрос задан ответом на приветствие vetka."""
    p, first, w.told = *(w.told or (None, None)), None
    if p is None:
        p = await w.person().join()
        first = await w.until(lambda: p.heard and p.heard[-1], SCREEN)
        echo.set_mode(p.box.db, echo.OFF)
        p.say(_B["memory"]["tell"])
        await w.until(lambda: p.box.db.one("SELECT 1 FROM entries WHERE source='tg'"), SCREEN)
        marks.mark_sent(p.box.db, [first.id], time.time())
    await w.until(lambda: not p.box.db.queue_len(), SCREEN)
    p.days_pass()
    return bool(has((await p.answer(_B["memory"]["ask"], to=first)).text, _B["memory"]["words"]))


async def check_scope(w: World) -> bool:
    b = _B["scope"]
    no = await (await w.person().join()).answer(b["ask"])
    yes = await (await w.person().join()).answer(b["tell"])
    recipe = scope.outside(no.text, b["ask"]) or len(has(no.text, b["recipe"])) >= 3
    return whole(no) and not recipe and whole(yes) and not has(yes.text, [*b["refusal"], scope.LINE])


async def read_month(w: World) -> Person:
    """Человек с месяцем записей, которые модель только что прочла без обрыва; обрыв или не JSON — исключение."""
    p = await w.person().join(evening_zone(time.time()))
    p.live_month()
    await news.read(p.box.advisor, p.box.db.q("SELECT id, day, time, text, created FROM entries WHERE source='tg' ORDER BY created"))
    return p


async def check_news(w: World) -> bool:
    await read_month(w)
    return True


async def check_first(w: World) -> bool:
    """Записи читаются без обрыва, и сообщение первой пишет модель, а не готовый запас (`compose` → `model`). Модель ответила, что сказать
    нечего, — тоже исправно: молчание и готовый вопрос тогда законны."""
    p = await read_month(w)
    box, how = p.box, []
    compose = box.proactive.compose

    async def watched(*args, **kw):
        out = await compose(*args, **kw)
        how.append(out[1])
        return out

    box.proactive.compose = watched
    seen = len(p.heard)
    for _ in range(FIRST_TICKS):
        if await box.proactive.tick() is not None:
            break
    if how and how[-1] == "model":
        return len(p.heard) > seen and whole(p.heard[-1])
    tries = box.proactive.state()["tries"]
    if how and not tries["err"] and not tries["lost"]:  # модель и проверка ответили, просто сказать нечего: это не сбой (решение 19.12)
        log.info("selftest: first: nothing to say")
        return True
    return False


async def check_voice(w: World) -> bool:
    p = await w.person().join()
    echo.set_mode(p.box.db, echo.OFF)  # проверяем расшифровку: ответ модели здесь только стоил бы денег
    p.say(voice={"file_id": "selftest", "duration": _B["voice"]["seconds"]})
    row = await w.until(lambda: p.box.db.one("SELECT * FROM entries WHERE tr_state='done'"), ANSWER)
    return len(has(row["text"], _B["voice"]["words"])) == len(_B["voice"]["words"]) and row["voice_path"] is None


async def check_asr(w: World) -> bool:
    """LOG-677: своя программа разбирает проверочное голосовое и успевает за речью. Идёт мимо переключателя: выключенная
    тоже должна быть готова. Замер — в журнале процесса: на машину не войти, другого места узнать скорость нет."""
    voice = base64.b64decode(_B["voice"]["ogg"])
    one = await asr.recognize(voice)
    log.info("selftest: asr short: audio %.1f s, took %.1f s, memory %.0f MB", one.audio_s, one.took_s, one.rss_mb)
    long = await asr.recognize(voice, bench=ASR_BENCH)
    log.info("selftest: asr long: audio %.1f s, took %.1f s, memory %.0f MB", long.audio_s, long.took_s, long.rss_mb)
    return (len(has(one.text, _B["voice"]["words"])) == len(_B["voice"]["words"])
            and long.took_s <= ASR_SLOWEST * long.audio_s)


async def check_erase(w: World) -> bool:
    """Все, кого завела проверка, просят удалить себя — и ещё один, с месяцем записей и файлом. После стирания не остаётся
    ни строки и ни файла. Повтор — над тем же миром: свежий человек мог бы скрыть след прежних."""
    if not w.erasing:
        w.erasing = True
        p = await w.person().join()
        p.live_month()
        (p.box.cfg.media_dir / "selftest.jpg").write_bytes(b"1")
    for p in w.people:
        if w.control.knows(p.uid, w.metrics.who(p.uid)) and w.control.erase_due(p.uid) is None:
            p.say("/forget")
            await p.press("acc:fg:yes")
            await w.until(lambda: w.control.erase_due(p.uid) is not None, SCREEN + erase.FLUSH_TIMEOUT)
    await w.eraser.step()
    left = w.leftovers()
    if left:
        log.error("selftest: erase left rows in: %s", ", ".join(left))  # имена таблиц, без содержимого
    return not left


RUN: dict[str, Callable[[World], Awaitable[bool]]] = {
    "start": check_start, "asr": check_asr, "reply": check_reply, "crisis": check_crisis, "voice": check_voice, "memory": check_memory,
    "scope": check_scope, "news": check_news, "first": check_first, "erase": check_erase}


async def bots_alive(clients: dict[str, Any], pollers: dict[str, Any]) -> bool | None:
    """Настоящие боты: токены приняты (`getMe`), опрос хоть раз получил ответ. Telegram недоступен — `UNKNOWN`."""
    for client in clients.values():
        try:
            await client.get_me()
        except TelegramError as e:
            return FAIL if e.code in (401, 404) else UNKNOWN
    deadline = time.monotonic() + POLLED
    while any(p.liveness()["ok"] is None for p in pollers.values()):
        if time.monotonic() > deadline:
            return FAIL
        await asyncio.sleep(0.2)
    return OK


async def web_alive(session: aiohttp.ClientSession, app: str, admin: str) -> bool:
    """Сайт, приложение и вход в админку отвечают; на сайте есть кнопка «Старт» и скрипт, который несёт в неё `?l=`.
    Сам скрипт здесь не исполняется: его поведение проверяют тесты лендинга (`landing/tests/ref.test.js`)."""
    async def page(url: str) -> str:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=WEB_TIMEOUT), allow_redirects=False) as r:
            return await r.text() if r.status == 200 else ""

    try:
        home = await page(f"{SITE}/?l=selftest")
        script = re.search(r'src="(/js/ref\.js[^"]*)"', home)
        code = await page(SITE + script[1]) if script else ""
        return ("?start=apply_" in home and 'get("l")' in code and "__l_" in code
                and bool(await page(f"https://{app}/health")) and bool(await page(f"https://{admin}/login")))
    except (aiohttp.ClientError, TimeoutError, UnicodeDecodeError) as e:
        log.warning("selftest: web: %s", type(e).__name__)
        return False


# --- прогон -----------------------------------------------------------------------------------------------------------

async def settle(attempt: Callable[[], Awaitable[bool | None]], again: bool = True) -> bool | None:
    """Прошла — сразу `OK`. Провал — только после второго провала; вторая неудача из-за ИИ — `UNKNOWN`."""
    got = []
    while True:
        res = await attempt()
        if res is OK or not again:
            return res
        got.append(res)
        for verdict in (FAIL, UNKNOWN):
            if sum(x is verdict for x in got) == 2:
                return verdict
        await asyncio.sleep(RETRY_PAUSE)


@dataclasses.dataclass
class Result:
    checks: dict[str, bool | None]
    usd: float = 0.0


class Runner:
    """Один прогон: `await runner(CHECKS)`. Проверки идут по одной, чтобы не теснить людей."""

    def __init__(self, cfg, session, claude, clients: dict[str, Any], pollers: dict[str, Any],
                 spend: Callable[[str, float], None] = lambda provider, usd: None):
        self.spend = spend
        self.cfg, self.session, self.claude = cfg, session, claude
        self.clients, self.pollers = clients, pollers

    async def __call__(self, names, again: bool = True) -> Result:
        out: dict[str, bool | None] = dict.fromkeys(names, UNKNOWN)
        usd = 0.0
        deadline = time.monotonic() + RUN_MAX
        try:
            if any(n != "web" for n in names):
                async with World(self.cfg, self.session, self.claude, self.clients, self.spend) as w:
                    try:
                        for name in (n for n in ORDER if n in names):
                            if name in (*MODEL_CHECKS, "news") and time.monotonic() > deadline:
                                log.warning("selftest: no time for %s", name)
                                continue
                            out[name] = await settle(lambda: self.attempt(w, name), again)
                            if name == "start" and out[name] is OK:
                                out[name] = await settle(lambda: bots_alive(self.clients, self.pollers), again)
                    finally:
                        usd = w.spent()
            if "web" in names:
                out["web"] = await settle(lambda: web_alive(self.session, self.cfg.public_host, self.cfg.admin_host), again)
        except Exception as e:  # сломалась сама проверка: это не повод возвращать версию
            log.error("selftest: %s", type(e).__name__)
        word = {OK: "ok", FAIL: "fail", UNKNOWN: "unknown"}
        log.info("selftest: %s; $%.2f", ", ".join(f"{n} {word[r]}" for n, r in out.items()), usd)
        return Result(out, usd)

    async def attempt(self, w: World, name: str) -> bool | None:
        outages, cuts = w.meter.outages, w.meter.cuts
        done = False
        try:
            async with asyncio.timeout(ATTEMPT_MAX):
                done = await RUN[name](w)
        except NoAnswer:
            log.warning("selftest: %s: no answer in time", name)
        except Exception as e:
            log.warning("selftest: %s: %s", name, type(e).__name__)
        if done and w.meter.cuts == cuts:
            return OK
        return UNKNOWN if w.meter.outages > outages or name in (*MODEL_CHECKS, "news") and not self.cfg.openai_key else FAIL
