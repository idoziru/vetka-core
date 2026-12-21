"""Первые дни нового участника (LOG-47, решения владельца 14.12.2026): vetka сама ведёт человека до привычки.

Онбординг до первого разговора короткий (`access.py`: согласие → имя → Google Диск → `T_GO` с тремя темами). Этот
модуль ящика делает остальное, без кнопок там, где можно просто ответить:

1. **До первой записи** (Диск подключён, записей нет): приглашение через `NUDGE_FIRST` = 2 часа (LOG-58: в окне 10–22, поздно
   — утром, и тогда оно же заменяет напоминание первого дня), потом напоминания на 1-й, 3-й и 7-й день (`NUDGE_DAYS`) в
   обычное время человека — в тот час, когда он подключил Диск (`start`). Вопросом кончается только одно из них
   (`NUDGE_ASKING`). Первая запись их прекращает. Пропущенные (рестарт, ночь) не догоняются серией: уходит одно,
   самое позднее из наступивших. Пока записей нет, сообщения первым (`proactive.py`) молчат (`holds`).
2. **Первая неделя после первой записи** (`FIRST_WEEK`):
   - возврат к вчерашнему незакрытому — обычный повод `event` планировщика (`proactive.py`), отдельно не делается;
   - одна возможность к месту: после `TIP_AFTER` записей — «ответьте, если нужны идеи, о чём поговорить» (`TIP_ASK`,
     п. 273): сообщение помечено как сообщение советчика видом `marks.TOPICS_INVITE_KIND`, reply на него — разговор,
     в котором vetka предлагает 2–3 темы из памяти (`jobs.Jobs.talk`), без отсылок в «Меню»;
   - тишину ведёт планировщик (повод `quiet`, LOG-58): подсказки из трёх тем здесь больше нет;
   - на 9–10-й день — «чего не хватает» (`ASK_MISSING`, кнопка «Ответить голосом»; кто в эти дни рассказывает сам, получит
     вопрос до 12-го): ответ идёт путём запроса
     отзыва (`feedback.py`) — в `control.db` без ника, мимо ящика, в записи и память не попадает. Один общий запрос
     на месяц (`control` state `newcomer_feedback`), чтобы номер запроса не выдавал человека;
   - на 7-й день — письмо недели планировщика (`week1`); отчёт о портрете — не раньше 30-го дня (`first_note_due`).
3. **Цифровое посмертие** — одно спокойное сообщение (`LEGACY_ONCE`) через `LEGACY_AFTER` после первой записи, если
   дней с записями не меньше `LEGACY_MIN_DAYS`. Без повторов.
4. **Отложенные вопросы** (служебные, только пока человек сам недавно писал — `ACTIVE_WINDOW`, не в день первой
   записи и не больше одного в день): уточнить угаданный пояс одной кнопкой (`TZ_CHECK`, есть отметка
   `Control.tz_guessed` и время записей явно с ним не сходится — `rhythm.tz_mismatch`, LOG-58), страну через `COUNTRY_FROM` (`COUNTRY_ASK`; при первом /sos — сразу, под общими
   контактами, `sos`), род — когда человек впервые рассказал о ком-то другом: в портрете первое наблюдение с `person` (`GENDER_ASK`).
   Ответы — кнопками `nc:` (страна «Другая» — следующим коротким текстом, `on_text`) — пишутся в `guest_profile`;
   ящик подхватывает новый пояс и персону сразу (`on_profile`).

5. **LOG-89, первые 21 день** (`first21.py`): на 2–5-й день — вопрос об удобном времени (`TIME_ASK`; короткий ответ с понятным часом
   в течение суток — его время, `on_text`, не запись), на 3–7-й — предложение вечернего вопроса с кнопками «Давайте» / «Не надо»
   (`nc:ev:y|n`). Оба — служебные вопросы п. 4 и идут раньше них; по разу, и при сбое отправки не повторяются.

Лимиты: сообщения первым из пп. 1–3 считаются вместе с поводами планировщика, и можно ли сейчас написать, решает он же
(`Proactive.cold_ok`: окна человека, одно в день, очередь вопроса). Вопрос и посмертие — по разу. Служебные вопросы п. 4 и `TIP_ASK` идут вслед за записью человека, входят в
то же одно в день и приходят не чаще раза в три дня (`Proactive.service_ok`). Лимит гостя исчерпан — модуль молчит.

Существующие люди: состояние появляется при первом шаге. Если записи уже есть, всё одноразовое (возможность,
вопрос, посмертие) отмечается сделанным — им ничего из пп. 1–3 не приходит; вопросы п. 4 задаются, только если
поля профиля пусты (до LOG-47 онбординг их спрашивал).

Состояние `state.newcomer` в `log.db` ящика — только время и отметки, без текстов: `{"start", "first_at",
"nudges": [дни], "sent": [время], "asked": [время тех, что кончались вопросом], "tip", "ask", "legacy", "q_day", "tz_asked",
"country_asked", "gender_asked", "country_wait"}`. В журнал — только вид шага и тип ошибки.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Callable
from zoneinfo import ZoneInfo

from . import behavior, first21, life, marks, rhythm
from .access import COUNTRIES, COUNTRY_MAX, GENDERS, OTHER_COUNTRY, RU_ZONES, WORLD_ZONES, clean_text, utc_offset
from .loops import LoopSpec
from .telegram import TelegramError, buttons, error_note

_B = behavior.data("newcomer.json")

log = logging.getLogger(__name__)

STATE_KEY = "newcomer"
PREFIX = "nc"
FEEDBACK_KEY = "newcomer_feedback"  # control.db: общий запрос «чего не хватает» на месяц {"month", "id"}
CHECK_EVERY = 600
FIRST_DELAY = 90
DAY = 86400
NUDGE_DAYS = (0, 1, 3, 7)
NUDGE_FIRST = 2 * 3600  # LOG-58: подключился и молчит — приглашение через два часа
NUDGE_ASKING = (1,)  # напоминания, которые кончаются вопросом (тест сверяет)
FIRST_WEEK = 7 * DAY
WEEK_MAX, DAY_MAX = 3, 1  # без планировщика (ящик без советчика): тот же общий потолок
TIP_AFTER = 3  # записей до «о прошлых разговорах можно спросить»
ASK_FROM, ASK_TO = 8 * DAY, 12 * DAY  # «чего не хватает» — с 9-го дня (первый день — день первой записи)
FIRST_NOTE_AFTER = 30 * DAY  # первый отчёт о портрете: на 7-й день — письмо недели (LOG-58)
FIRST_NOTE_MIN = 2  # записей до первого отчёта
LEGACY_AFTER = 14 * DAY
LEGACY_MIN_DAYS = 4  # дней с записями до сообщения о цифровом посмертии
ACTIVE_WINDOW = 2 * 3600  # служебный вопрос — только если человек писал не раньше стольких секунд назад
ACTIVE_PAUSE = 180  # и не прямо сейчас: отклик на запись уходит раньше вопроса
TZ_FROM = DAY  # уточнить пояс — не в день первой записи
COUNTRY_FROM = 2 * DAY
COUNTRY_WAIT = 600  # «Другая»: ждём название страны текстом
FEEDBACK_ACCEPT = 8 * DAY  # приём ответов после конца месяца запроса

TOPICS = _B["TOPICS"]
NUDGE_TOPICS = {1: (9,), 3: (5,), 7: (3,)}  # темы напоминаний (тест сверяет)
NUDGES = {0: _B["NUDGE_0"], 1: _B["NUDGE_1"], 3: _B["NUDGE_3"], 7: _B["NUDGE_7"]}
ZONES = RU_ZONES + WORLD_ZONES  # выбор пояса после «Нет, другое время»


def load(raw) -> dict:
    """`state.newcomer` → словарь с проверенными типами; мусор читается мягко."""
    raw = raw if isinstance(raw, dict) else {}

    def num(k):
        v = raw.get(k)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    return {"start": num("start"), "first_at": num("first_at"),
            "nudges": [d for d in raw.get("nudges") or [] if d in NUDGE_DAYS],
            "sent": [float(x) for x in raw.get("sent") or [] if isinstance(x, (int, float))],
            "asked": [float(x) for x in raw.get("asked") or [] if isinstance(x, (int, float))],
            "tip": raw.get("tip") is True, "ask": raw.get("ask") is True,
            "legacy": raw.get("legacy") is True, "q_day": raw.get("q_day") if isinstance(raw.get("q_day"), str) else None,
            "tz_asked": num("tz_asked"), "country_asked": num("country_asked"), "gender_asked": num("gender_asked"),
            "country_wait": num("country_wait")}


class Newcomer:
    def __init__(self, cfg, db, tg, control, uid: int, drive_ok: Callable[[], bool], budget=None, proactive=None,
                 track: Callable[..., None] | None = None, on_profile: Callable[[], None] | None = None,
                 clock: Callable[[], float] = time.time):
        self.cfg = cfg
        self.db = db
        self.tg = tg
        self.control = control
        self.uid = uid
        self.drive_ok = drive_ok
        self.budget = budget
        self.proactive = proactive
        self.track = track
        self.on_profile = on_profile
        self.clock = clock

    # --- state ------------------------------------------------------------------------------------------------
    def state(self) -> dict:
        return load(self.db.get(STATE_KEY))

    def _update(self, fn: Callable[[dict], None]) -> dict:
        st = self.state()
        fn(st)
        self.db.set(STATE_KEY, st)
        return st

    def _metric(self, step: str) -> None:
        if self.track is not None:
            try:
                self.track("newcomer", step=step)
            except Exception as e:
                log.warning("newcomer: metric %s", type(e).__name__)

    def _entries(self) -> list[float]:
        return [r["created"] for r in self.db.q("SELECT created FROM entries WHERE source='tg' ORDER BY created")]

    def _local(self, ts: float) -> datetime:
        return datetime.fromtimestamp(ts, self.cfg.tz)

    def _day(self, ts: float) -> str:
        return self._local(ts).date().isoformat()

    # --- для планировщика (proactive.py) ----------------------------------------------------------------------
    def holds(self, now: float) -> bool:
        """Первой записи ещё нет: сообщения первым планировщика молчат, пишут только напоминания этого модуля."""
        return self.db.one("SELECT 1 FROM entries WHERE source='tg' LIMIT 1") is None

    def sent_times(self) -> list[float]:
        return list(self.state()["sent"])

    def asked_times(self) -> list[float]:
        """Сообщения первым, которые кончались вопросом (LOG-58: не больше одного из трёх)."""
        return list(self.state()["asked"])

    def first_note_due(self, now: float) -> bool:
        """Первый отчёт о портрете (повод `portrait` планировщика): не раньше 30-го дня и при двух записях."""
        created = self._entries()
        return len(created) >= FIRST_NOTE_MIN and now - created[0] >= FIRST_NOTE_AFTER

    # --- шаг ------------------------------------------------------------------------------------------------------
    async def tick(self) -> str | None:
        """Одна проверка. → вид отправленного сообщения или None."""
        now = self.clock()
        if getattr(self.budget, "blocked", lambda: False)():  # лимит гостя — тихо
            return None
        created = self._entries()
        st = self.state()
        if created and st["first_at"] is None:
            first = created[0]

            def go(s):
                s["first_at"] = first
                if s["start"] is None and now - first > FIRST_WEEK:  # человек был до LOG-47: одноразовое сделано
                    s["tip"] = s["ask"] = s["legacy"] = True
            st = self._update(go)
        if not created:
            return await self._before_first(now, st)
        kind = await self._service(now, st, created)
        if kind is not None:
            return kind
        return await self._cold(now, self.state(), created)

    async def _before_first(self, now: float, st: dict) -> str | None:
        if st["start"] is None:
            if self.drive_ok():  # все шаги пройдены: отсчёт напоминаний — с этого момента
                self._update(lambda s: s.__setitem__("start", now))
            return None
        due = [d for d in NUDGE_DAYS if d not in st["nudges"] and now >= st["start"] + (d * DAY or NUDGE_FIRST)
               and (d > 0 or now < st["start"] + DAY)]  # приглашение первых часов позже суток уже не к месту
        if not due or not self._nudge_ok(now, st, life.WINDOW_HOURS[0] if due == [0] else self._start_hour(st)):
            return None
        day = due[-1]
        if day == 0 and self._day(now) != self._day(st["start"]):
            due = [0, 1]  # подключился поздно вечером: утреннее приглашение заменяет напоминание первого дня
        if not await self._send(NUDGES[day]):
            return None

        def go(s):
            s["nudges"] = sorted(set(s["nudges"]) | set(due))  # пропущенные раньше не догоняются
            s["sent"] = self._keep(s["sent"], now) + [now]
            if day in NUDGE_ASKING:
                s["asked"] = self._keep(s["asked"], now) + [now]
        self._update(go)
        self._metric(f"nudge{day}")
        return f"nudge{day}"

    # --- лимиты ---------------------------------------------------------------------------------------------------
    @staticmethod
    def _keep(sent: list[float], now: float) -> list[float]:
        return [t for t in sent if now - t < 30 * DAY]

    def _start_hour(self, st: dict) -> int:
        h = self._local(st["start"]).hour if st["start"] is not None else 20
        return min(max(h, life.WINDOW_HOURS[0]), life.WINDOW_HOURS[1] - 1)

    def _nudge_ok(self, now: float, st: dict, hour: int) -> bool:
        """Напоминание до первой записи: окно 10–22, не раньше `hour`, три в неделю и одно в день. Планировщик в это время
        молчит (`holds`), поэтому считаются только свои."""
        if not life.in_window(now, self.cfg.tz) or self._local(now).hour < hour:
            return False
        today = self._day(now)
        return sum(now - t < 7 * DAY for t in st["sent"]) < WEEK_MAX and \
            sum(self._day(t) == today for t in st["sent"]) < DAY_MAX

    def _cold_ok(self, now: float, st: dict, created: list[float], ask: bool) -> bool:
        """Можно ли сейчас написать первой: решает планировщик; без него (ящик без советчика) — лимиты и окна человека."""
        if self.proactive is not None:
            return self.proactive.cold_ok(now, ask)
        return self._nudge_ok(now, st, 0) and self._day(created[-1]) != self._day(now) and \
            rhythm.in_window(now, self.cfg.tz, rhythm.windows(created, self.cfg.tz, now, st["sent"]))

    def _service_ok(self, now: float, st: dict, ask: bool) -> bool:
        """Место служебному сообщению в общем лимите; без планировщика — те же потолки по своим сообщениям."""
        if self.proactive is not None:
            return self.proactive.service_ok(now, ask)
        today = self._day(now)
        return sum(now - t < 7 * DAY for t in st["sent"]) < WEEK_MAX - 1 and all(self._day(t) != today for t in st["sent"])

    # --- сообщения первым первой недели и потом ---------------------------------------------------------------
    async def _cold(self, now: float, st: dict, created: list[float]) -> str | None:
        first = created[0]
        kind = None
        if not st["ask"] and ASK_FROM <= now - first < ASK_TO:
            kind = "ask"
        elif (not st["legacy"] and not self.control.feature(self.uid, "heirs") and now - first >= LEGACY_AFTER
              and len({self._day(t) for t in created}) >= LEGACY_MIN_DAYS):
            kind = "legacy"
        if kind is None or not self._cold_ok(now, st, created, ask=kind == "ask"):
            return None
        ok = await (self._ask_missing(now) if kind == "ask" else self._send(_B["LEGACY_ONCE"]))

        def go(s):
            s[kind] = True  # и при сбое: не повторяется
            if ok:
                s["sent"] = self._keep(s["sent"], now) + [now]
                if kind == "ask":
                    s["asked"] = self._keep(s["asked"], now) + [now]
        self._update(go)
        if ok:
            self._metric(kind)
            return kind
        return None

    async def _ask_missing(self, now: float) -> bool:
        """«Чего не хватает»: вопрос с кнопкой «Ответить голосом» по общему запросу месяца (`feedback.py`)."""
        req = self._feedback_request(now)
        try:
            msg = await self.tg.send_message(self.uid, _B["ASK_MISSING"],
                                             reply_markup=buttons([(_B["B_ANSWER"], f"fb:a:{req}")]))
        except TelegramError as e:
            log.warning("newcomer: send: %s", error_note(e))
            return False
        mid = msg.get("message_id") if isinstance(msg, dict) else None
        if type(mid) is int:
            self.control.feedback_sent(req, self.uid, mid)
            self.control.feedback_bump(req)
        return True

    def _feedback_request(self, now: float) -> int:
        """Номер общего запроса «чего не хватает» на текущий месяц (по UTC); нет или закрыт — новый."""
        month = datetime.fromtimestamp(now, ZoneInfo("UTC")).strftime("%Y-%m")
        cur = self.control.get_state(FEEDBACK_KEY)
        if isinstance(cur, dict) and cur.get("month") == month:
            req = self.control.feedback_request(cur.get("id"))
            if req is not None and req["closes_at"] > now + ASK_TO:
                return req["id"]
        y, m = (int(x) for x in month.split("-"))
        nxt = datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=ZoneInfo("UTC")).timestamp()
        req = self.control.feedback_create(_B["ASK_MISSING"], "list", 0, max(nxt, now) + FEEDBACK_ACCEPT)
        self.control.set_state(FEEDBACK_KEY, {"month": month, "id": req})
        return req

    # --- служебные вопросы (в ответ на активность человека) ---------------------------------------------------
    async def _service(self, now: float, st: dict, created: list[float]) -> str | None:
        last = created[-1]
        if not ACTIVE_PAUSE <= now - last <= ACTIVE_WINDOW or st["q_day"] == self._day(now):
            return None
        if self._day(last) != self._day(now):
            return None  # вечером место дня занято, а в полночь освободилось: ночью не пишем, дождёмся новой записи
        from . import echo  # поздний импорт: echo тяжёлый, а модуль нужен только здесь

        if echo.load(self.db.get(echo.STATE_KEY))["ids"]:
            return None  # сначала отклик на запись
        p = self.control.profile(self.uid)
        if p is None or not self._service_ok(now, st, ask=False):
            return None
        first = created[0]
        ask = self._service_ok(now, st, ask=True)  # вопросом кончается не больше одного из трёх, и служебным тоже
        f21, n = first21.state(self.db), (self._local(now).date() - self._local(first).date()).days
        if ask and f21["time_at"] is None and first21.TIME_DAY[0] <= n <= first21.TIME_DAY[1]:  # LOG-89: удобное время
            kind = "time"
            ok = await self._send(first21._B["TIME_ASK"])
        elif ask and f21["evening_at"] is None and first21.EVENING_DAY[0] <= n <= first21.EVENING_DAY[1]:  # LOG-89: вечерний вопрос
            kind = "evening"
            ok = await self._send(first21._B["EVENING_OFFER"], buttons([(first21._B["B_EVENING_YES"], f"{PREFIX}:ev:y"),
                                                                       (first21._B["B_EVENING_NO"], f"{PREFIX}:ev:n")]))
        elif not st["tip"] and len(created) >= TIP_AFTER:
            kind = "tip"
            ok = await self._send(_B["TIP_ASK"], kind=marks.TOPICS_INVITE_KIND)
        elif ask and st["tz_asked"] is None and self.control.tz_guessed(self.uid) and now - first >= TZ_FROM \
                and rhythm.tz_mismatch(created, self.cfg.tz):
            kind = "tz"
            ok = await self._send(_B["TZ_CHECK"].format(time=self._now_text(p.tz)),
                                  buttons([(_B["B_TZ_YES"], f"{PREFIX}:tz:y"), (_B["B_TZ_NO"], f"{PREFIX}:tz:n")]))
        elif ask and st["country_asked"] is None and not p.country and now - first >= COUNTRY_FROM:
            kind = "country"
            ok = await self._send(_B["COUNTRY_ASK"], self.country_markup())
        elif (ask and st["gender_asked"] is None and not p.gender
              and self.db.one("SELECT 1 FROM card WHERE person != '' AND state='live' LIMIT 1") is not None):
            kind = "gender"
            ok = await self._send(_B["GENDER_ASK"],
                                  buttons([(label, f"{PREFIX}:g:{g}") for g, label in GENDERS.items()]))
        else:
            return None

        if kind in ("time", "evening"):  # и при сбое: не повторяется
            first21.update(self.db, lambda f: f.__setitem__(f"{kind}_at", now))

        def go(s):
            s["q_day"] = self._day(now)
            if kind == "tip":
                s["tip"] = True
            elif kind not in ("time", "evening"):
                s[f"{kind}_asked"] = now
            if ok:
                s["sent"] = self._keep(s["sent"], now) + [now]
                if kind != "tip":
                    s["asked"] = self._keep(s["asked"], now) + [now]
        self._update(go)
        if ok:
            self._metric(f"ask_{kind}")
            return kind
        return None

    def _now_text(self, zone: str | None) -> str:
        try:
            tz = ZoneInfo(zone) if zone else self.cfg.tz
        except (ValueError, KeyError):
            tz = self.cfg.tz
        return datetime.fromtimestamp(self.clock(), tz).strftime("%H:%M")

    @staticmethod
    def country_markup() -> dict:
        codes = list(COUNTRIES.items())
        rows = [[(name, f"{PREFIX}:c:{code}") for code, (name, _) in codes[i:i + 2]] for i in range(0, len(codes), 2)]
        rows.append([(OTHER_COUNTRY, f"{PREFIX}:c:other")])
        return buttons(*rows)

    async def _send(self, text: str, markup: dict | None = None, kind: str | None = None) -> bool:
        """`kind` — сообщение ждёт ответа как реплики советчику (п. 273): id помечается в `marks`, текст — в `bot_msgs`."""
        try:
            msg = await self.tg.send_message(self.uid, text, reply_markup=markup)
        except TelegramError as e:
            log.warning("newcomer: send: %s", error_note(e))
            return False
        mid = (msg or {}).get("message_id") if isinstance(msg, dict) else None
        if kind is not None and mid is not None:
            now = self.clock()
            try:
                with self.db.tx():
                    marks.mark_sent(self.db, [mid], now)
                    marks.remember(self.db, [mid], kind, text, now, now)
            except Exception as e:  # сообщение ушло; без пометки reply станет обычной записью
                log.warning("newcomer: mark %s", type(e).__name__)
        return True

    # --- /sos, кнопки и текст -------------------------------------------------------------------------------------
    def sos_tail(self) -> tuple[str, dict] | None:
        """/sos без известной страны (LOG-47): строка и кнопки стран под общими контактами. Страна есть — None."""
        p = self.control.profile(self.uid)
        if p is None or p.country:
            return None
        self._update(lambda s: s.__setitem__("country_asked", s["country_asked"] or self.clock()))
        return _B["SOS_COUNTRY_TAIL"], self.country_markup()

    def _changed(self) -> None:
        if self.on_profile is not None:
            try:
                self.on_profile()
            except Exception as e:
                log.warning("newcomer: profile %s", type(e).__name__)

    async def on_answer(self, rest: str) -> str:
        """Кнопки `nc:`: пояс (`tz:y` | `tz:n` | `tz:<номер>`), страна (`c:<код>` | `c:other`), род (`g:<m|f|n>`).
        → подпись выбора (её бот допишет к сообщению и уберёт кнопки)."""
        kind, _, arg = rest.partition(":")
        if self.proactive is not None:
            self.proactive.heard(self.clock())
        if kind == "tz":
            return await self._on_tz(arg)
        if kind == "c":
            return await self._on_country(arg)
        if kind == "ev" and arg in ("y", "n"):  # LOG-89: вечерний вопрос — согласие кнопкой
            first21.update(self.db, lambda f: f.__setitem__("evening", "yes" if arg == "y" else "no"))
            self._metric(f"evening_{'yes' if arg == 'y' else 'no'}")
            return first21._B["B_EVENING_YES" if arg == "y" else "B_EVENING_NO"]
        if kind == "g" and arg in GENDERS:
            self.control.profile_set(self.uid, gender=arg)
            self._changed()
            self._metric("gender")
            await self._send(_B["GENDER_DONE"])
            return GENDERS[arg]
        return ""

    async def _on_tz(self, arg: str) -> str:
        now = self.clock()
        if arg == "y":
            self.control.tz_confirm(self.uid)
            self._metric("tz_ok")
            return _B["B_TZ_YES"]
        if arg == "n":
            items = [(f"{city}, {utc_offset(zone, now)}", f"{PREFIX}:tz:{i}") for i, (zone, city) in enumerate(ZONES)]
            await self._send(_B["TZ_PICK"], buttons(*[items[i:i + 2] for i in range(0, len(items), 2)]))
            return _B["B_TZ_NO"]
        if arg.isdigit() and int(arg) < len(ZONES):
            zone, city = ZONES[int(arg)]
            self.control.tz_confirm(self.uid, zone)
            self._changed()
            self._metric("tz_pick")
            await self._send(_B["TZ_DONE"].format(time=self._now_text(zone)))
            return city
        return ""

    async def _on_country(self, arg: str) -> str:
        if arg == "other":
            self._update(lambda s: s.__setitem__("country_wait", self.clock() + COUNTRY_WAIT))
            await self._send(_B["COUNTRY_TEXT"])
            return OTHER_COUNTRY
        entry = COUNTRIES.get(arg)
        if entry is None:
            return ""
        await self._set_country(entry[0], entry[1])
        return entry[0]

    async def _set_country(self, name: str, zones: tuple = ()) -> None:
        self.control.profile_set(self.uid, country=name)
        if len(zones) == 1 and self.control.tz_guessed(self.uid):  # у страны один пояс — он точнее угаданного
            self.control.tz_confirm(self.uid, zones[0][0])
        self._update(lambda s: s.__setitem__("country_wait", None))
        self._changed()
        self._metric("country")
        await self._send(_B["COUNTRY_DONE"])

    async def on_text(self, text: str) -> bool:
        """Текст после «Другая» (страна): короткая строка в течение `COUNTRY_WAIT` — название страны, не запись. LOG-89: короткий ответ
        в течение суток после вопроса об удобном времени, в котором понятен час, — его время, тоже не запись."""
        if await self._on_time(text):
            return True
        until = self.state()["country_wait"]
        if until is None or self.clock() > until or "\n" in text or text.startswith("/"):
            return False
        country = clean_text(text, COUNTRY_MAX)
        if not country or len(text) > COUNTRY_MAX:
            return False
        await self._set_country(country)
        return True

    async def _on_time(self, text: str) -> bool:
        f21, now = first21.state(self.db), self.clock()
        if f21["time_at"] is None or f21["hour"] is not None or not 0 <= now - f21["time_at"] <= first21.TIME_WAIT:
            return False
        if len(text) > first21.TIME_SHORT or "\n" in text or text.startswith("/"):
            return False
        from . import echo, memory, value  # поздний импорт: тяжёлые модули

        if memory.crisis_hint(text) or echo.heavy_short(text) or value.grave(text) or value.loss(text):
            return False  # это запись, ей нужен ответ, а не «договорились»
        hour = first21.hour_of(text) if first21.time_only(text) else None
        if hour is None:
            return False
        first21.update(self.db, lambda f: f.__setitem__("hour", hour))
        self._metric("time_set")
        await self._send(first21._B["TIME_DONE"].format(time=f"{hour}:00"))
        return True

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("newcomer", self.tick, CHECK_EVERY, first_delay=FIRST_DELAY, label="newcomer tick")
