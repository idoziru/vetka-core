"""Первые дни нового участника (LOG-47, решения владельца 14.12.2026): vetka сама ведёт человека до привычки.

Онбординг до первого разговора короткий (`access.py`: согласие → имя → Google Диск → `T_GO` с тремя темами). Этот
модуль ящика делает остальное, без кнопок там, где можно просто ответить:

1. **До первой записи** (Диск подключён, записей нет): напоминания на 1-й, 3-й и 7-й день (`NUDGE_DAYS`) в обычное
   время человека — в тот час, когда он подключил Диск (`start`). В каждом одна-две лёгкие темы вопросом
   (`NUDGE_1/3/7`). Первая запись их прекращает. Пропущенные (рестарт, ночь) не догоняются серией: уходит одно,
   самое позднее из наступивших. Пока записей нет, сообщения первым (`proactive.py`) молчат (`holds`).
2. **Первая неделя после первой записи** (`FIRST_WEEK`):
   - возврат к вчерашнему незакрытому — обычный повод `event` планировщика (`proactive.py`), отдельно не делается;
   - одна возможность к месту: после `TIP_AFTER` записей — «ответьте, если нужны идеи, о чём поговорить» (`TIP_ASK`,
     п. 273): сообщение помечено как сообщение советчика видом `marks.TOPICS_INVITE_KIND`, reply на него — разговор,
     в котором vetka предлагает 2–3 темы из памяти (`jobs.Jobs.talk`), без отсылок в «Меню»;
   - после `HINT_SILENCE` тишины — подсказка из трёх тем (`HINT_INTRO` + три из `TOPICS`, ещё не показанных);
   - с 5-го по 7-й день — «чего не хватает» (`ASK_MISSING`, кнопка «Ответить голосом»): ответ идёт путём запроса
     отзыва (`feedback.py`) — в `control.db` без ника, мимо ящика, в записи и память не попадает. Один общий запрос
     на месяц (`control` state `newcomer_feedback`), чтобы номер запроса не выдавал человека;
   - на 7-й день — первое «что я заметила», если записей хотя бы `FIRST_NOTE_MIN`: повод `portrait` планировщика
     (`Proactive._cand_portrait` ждёт `first_note_due`), текст пишет модель.
3. **Цифровое посмертие** — одно спокойное сообщение (`LEGACY_ONCE`) через `LEGACY_AFTER` после первой записи, если
   дней с записями не меньше `LEGACY_MIN_DAYS`. Без повторов.
4. **Отложенные вопросы** (служебные, только пока человек сам недавно писал — `ACTIVE_WINDOW`, не в день первой
   записи и не больше одного в день): уточнить угаданный пояс одной кнопкой (`TZ_CHECK`, есть отметка
   `Control.tz_guessed`), страну через `COUNTRY_FROM` (`COUNTRY_ASK`; при первом /sos — сразу, под общими
   контактами, `sos`), род — когда человек впервые рассказал о ком-то другом: в портрете первое наблюдение с `person` (`GENDER_ASK`).
   Ответы — кнопками `nc:` (страна «Другая» — следующим коротким текстом, `on_text`) — пишутся в `guest_profile`;
   ящик подхватывает новый пояс и персону сразу (`on_profile`).

Лимиты: сообщения первым из пп. 1–3 считаются вместе с поводами планировщика: в первую неделю не больше
`WEEK1_MAX` за 7 суток (`week_max`), потом общий `proactive.WEEK_MAX`, и не больше одного в местный день. Окно 10–22
и час не раньше обычного (`_hour`). Молчание человека снижает частоту, как решено раньше: подсказка — одна на период
тишины, вопрос и посмертие — по разу. Служебные вопросы п. 4 и `TIP_ASK` идут в ответ на активность человека и в
лимит не входят. Лимит гостя исчерпан — модуль молчит.

Существующие люди: состояние появляется при первом шаге. Если записи уже есть, всё одноразовое (возможность,
вопрос, посмертие) отмечается сделанным — им ничего из пп. 1–3 не приходит; вопросы п. 4 задаются, только если
поля профиля пусты (до LOG-47 онбординг их спрашивал).

Состояние `state.newcomer` в `log.db` ящика — только время и отметки, без текстов: `{"start", "first_at",
"nudges": [дни], "sent": [время], "shown": [номера тем], "tip", "hint_at", "ask", "legacy", "q_day", "tz_asked",
"country_asked", "gender_asked", "country_wait"}`. В журнал — только вид шага и тип ошибки.
"""

from __future__ import annotations

import logging
import statistics
import time
from datetime import datetime
from typing import Callable
from zoneinfo import ZoneInfo

from . import behavior, life, marks
from .access import COUNTRIES, COUNTRY_MAX, GENDERS, OTHER_COUNTRY, RU_ZONES, WORLD_ZONES, clean_text, utc_offset
from .loops import LoopSpec
from .telegram import TelegramError, buttons

_B = behavior.data("newcomer.json")

log = logging.getLogger(__name__)

STATE_KEY = "newcomer"
PREFIX = "nc"
FEEDBACK_KEY = "newcomer_feedback"  # control.db: общий запрос «чего не хватает» на месяц {"month", "id"}
CHECK_EVERY = 600
FIRST_DELAY = 90
DAY = 86400
NUDGE_DAYS = (1, 3, 7)
FIRST_WEEK = 7 * DAY
WEEK1_MAX = 4  # сообщений первым за 7 суток в первую неделю (вместе с поводами планировщика)
DAY_MAX = 1
TIP_AFTER = 3  # записей до «о прошлых разговорах можно спросить»
HINT_SILENCE = 3 * DAY
ASK_FROM, ASK_TO = 5 * DAY, 8 * DAY  # «чего не хватает» — с 5-го по 7-й день после первой записи
FIRST_NOTE_AFTER = 7 * DAY  # первое «что я заметила»
FIRST_NOTE_MIN = 2  # записей до первого «что я заметила»
LEGACY_AFTER = 14 * DAY
LEGACY_MIN_DAYS = 4  # дней с записями до сообщения о цифровом посмертии
ACTIVE_WINDOW = 2 * 3600  # служебный вопрос — только если человек писал не раньше стольких секунд назад
ACTIVE_PAUSE = 180  # и не прямо сейчас: отклик на запись уходит раньше вопроса
TZ_FROM = DAY  # уточнить пояс — не в день первой записи
COUNTRY_FROM = 2 * DAY
COUNTRY_WAIT = 600  # «Другая»: ждём название страны текстом
FEEDBACK_ACCEPT = 8 * DAY  # приём ответов после конца месяца запроса

TOPICS = _B["TOPICS"]
GO_TOPICS = (0, 1, 4)  # темы, которые уже есть в `access.T_GO` (тест сверяет)
NUDGE_TOPICS = {1: (9,), 3: (5,), 7: (3, 7)}  # темы напоминаний (тест сверяет)
NUDGES = {1: _B["NUDGE_1"], 3: _B["NUDGE_3"], 7: _B["NUDGE_7"]}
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
            "shown": [i for i in raw.get("shown") or [] if isinstance(i, int) and 0 <= i < len(TOPICS)],
            "tip": raw.get("tip") is True, "hint_at": num("hint_at"), "ask": raw.get("ask") is True,
            "legacy": raw.get("legacy") is True, "q_day": raw.get("q_day") if isinstance(raw.get("q_day"), str) else None,
            "tz_asked": num("tz_asked"), "country_asked": num("country_asked"), "gender_asked": num("gender_asked"),
            "country_wait": num("country_wait")}


def pick_topics(shown: list[int], n: int = 3) -> list[int]:
    """Номера `n` тем, которых человек ещё не видел; все видел — по кругу с начала."""
    fresh = [i for i in range(len(TOPICS)) if i not in shown]
    if len(fresh) < n:
        fresh += [i for i in range(len(TOPICS)) if i not in fresh]
    return fresh[:n]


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

    def first_at(self) -> float | None:
        row = self.db.one("SELECT min(created) AS t FROM entries WHERE source='tg'")
        return row["t"] if row is not None and row["t"] is not None else None

    def week_max(self, now: float, base: int) -> int:
        """Потолок сообщений первым за 7 суток: в первую неделю после первой записи (и до неё) — `WEEK1_MAX`."""
        first = self.first_at()
        if first is None or now - first < FIRST_WEEK:
            return min(base, WEEK1_MAX)
        return base

    def sent_times(self) -> list[float]:
        return list(self.state()["sent"])

    def first_note_due(self, now: float) -> bool:
        """Первое «что я заметила» (повод `portrait` планировщика): не раньше 7-го дня и при двух записях."""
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
        due = [d for d in NUDGE_DAYS if d not in st["nudges"] and now >= st["start"] + d * DAY]
        if not due or not self._cold_ok(now, st, self._start_hour(st)):
            return None
        day = due[-1]
        if not await self._send(NUDGES[day]):
            return None

        def go(s):
            s["nudges"] = sorted(set(s["nudges"]) | set(due))  # пропущенные раньше не догоняются
            s["sent"] = self._keep(s["sent"], now) + [now]
            s["shown"] = sorted(set(s["shown"]) | set(NUDGE_TOPICS[day]))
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

    def _hour(self, created: list[float]) -> int:
        """Обычный час человека: медиана часов его записей (последние 20), в окне 10–21."""
        h = int(statistics.median_low(self._local(t).hour for t in created[-20:])) if created else 20
        return min(max(h, life.WINDOW_HOURS[0]), life.WINDOW_HOURS[1] - 1)

    def _counts(self, st: dict, now: float) -> tuple[int, int]:
        times = list(st["sent"])
        if self.proactive is not None:
            times += [x["at"] for x in self.proactive.state()["sent"] if not x.get("over")]
        today = self._day(now)
        return sum(now - t < 7 * DAY for t in times), sum(self._day(t) == today for t in times)

    def _cold_ok(self, now: float, st: dict, hour: int) -> bool:
        """Можно ли сейчас написать первым: окно 10–22, час не раньше обычного, лимиты недели и дня."""
        if not life.in_window(now, self.cfg.tz) or self._local(now).hour < hour:
            return False
        week, day = self._counts(st, now)
        base = 5
        if self.proactive is not None:
            from .proactive import WEEK_MAX
            base = WEEK_MAX
        return week < self.week_max(now, base) and day < DAY_MAX

    # --- сообщения первым первой недели и потом ---------------------------------------------------------------
    async def _cold(self, now: float, st: dict, created: list[float]) -> str | None:
        first, last = created[0], created[-1]
        kind = text = markup = None
        if now - first < FIRST_WEEK and now - last >= HINT_SILENCE and (st["hint_at"] is None or st["hint_at"] < last):
            picks = pick_topics(st["shown"] + list(GO_TOPICS))
            kind, text = "hint", _B["HINT_INTRO"] + "\n\n" + "\n".join("— " + TOPICS[i] for i in picks)
        elif not st["ask"] and ASK_FROM <= now - first < ASK_TO:
            kind = "ask"
        elif (not st["legacy"] and now - first >= LEGACY_AFTER
              and len({self._day(t) for t in created}) >= LEGACY_MIN_DAYS):
            kind, text = "legacy", _B["LEGACY_ONCE"]
        if kind is None or not self._cold_ok(now, st, self._hour(created)):
            return None
        if kind == "ask":
            ok = await self._ask_missing(now)
        else:
            ok = await self._send(text, markup)

        def go(s):
            if kind == "hint":
                s["hint_at"] = now
                s["shown"] = sorted(set(s["shown"]) | set(picks))
            elif kind == "ask":
                s["ask"] = True  # и при сбое: вопрос «чего не хватает» не повторяется
            elif kind == "legacy":
                s["legacy"] = True
            if ok:
                s["sent"] = self._keep(s["sent"], now) + [now]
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
            log.warning("newcomer: send %s", type(e).__name__)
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
        from . import echo  # поздний импорт: echo тяжёлый, а модуль нужен только здесь

        if echo.load(self.db.get(echo.STATE_KEY))["ids"]:
            return None  # сначала отклик на запись
        p = self.control.profile(self.uid)
        if p is None:
            return None
        first = created[0]
        if not st["tip"] and len(created) >= TIP_AFTER:
            kind = "tip"
            ok = await self._send(_B["TIP_ASK"], kind=marks.TOPICS_INVITE_KIND)
        elif st["tz_asked"] is None and self.control.tz_guessed(self.uid) and now - first >= TZ_FROM:
            kind = "tz"
            ok = await self._send(_B["TZ_CHECK"].format(time=self._now_text(p.tz)),
                                  buttons([(_B["B_TZ_YES"], f"{PREFIX}:tz:y"), (_B["B_TZ_NO"], f"{PREFIX}:tz:n")]))
        elif st["country_asked"] is None and not p.country and now - first >= COUNTRY_FROM:
            kind = "country"
            ok = await self._send(_B["COUNTRY_ASK"], self.country_markup())
        elif (st["gender_asked"] is None and not p.gender
              and self.db.one("SELECT 1 FROM portrait WHERE person != '' LIMIT 1") is not None):
            kind = "gender"
            ok = await self._send(_B["GENDER_ASK"],
                                  buttons([(label, f"{PREFIX}:g:{g}") for g, label in GENDERS.items()]))
        else:
            return None

        def go(s):
            s["q_day"] = self._day(now)
            if kind == "tip":
                s["tip"] = True
            else:
                s[f"{kind}_asked"] = now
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
            log.warning("newcomer: send %s", type(e).__name__)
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
        if kind == "tz":
            return await self._on_tz(arg)
        if kind == "c":
            return await self._on_country(arg)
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
        """Текст после «Другая» (страна): короткая строка в течение `COUNTRY_WAIT` — название страны, не запись."""
        until = self.state()["country_wait"]
        if until is None or self.clock() > until or "\n" in text or text.startswith("/"):
            return False
        country = clean_text(text, COUNTRY_MAX)
        if not country or len(text) > COUNTRY_MAX:
            return False
        await self._set_country(country)
        return True

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("newcomer", self.tick, CHECK_EVERY, first_delay=FIRST_DELAY, label="newcomer tick")
