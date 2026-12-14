"""Сообщения первым (LOG-22 этап 2, решения владельца п. 4–7, 12, 13; SPEC §5б): один планировщик на все поводы.

Поводы (`KINDS`, приоритет `PRIORITY` — решение п. 6):
- `event` — незакрытая нить: в день `due + 1`, а нить без срока (важная или нет) — на следующий день после записи;
  `important` решает только выход сверх лимита (`over`) и порядок;
- `heavy` — через 24–48 ч после последней тяжёлой записи серии (`heavy_entries`), один раз;
- `practice` — договорённость `agreed` в день `check_day`: фиксированная фраза владельца `texts.PRACTICE_CHECK`;
- `story` — вопрос-история раз в неделю в постоянный слот (день недели и час, `state.proactive.slot`); источник:
  текущая нить или сюжет до 14 дней (LOG-17, только спокойно) → вопрос наследия раз в месяц (прошло `LEGACY_EVERY`
  = 30 дней) → вопрос «о себе» раз в месяц (LOG-17) → мост к прошлому (семя старше `BRIDGE_AFTER_DAYS`, без тяжёлых записей за 2 дня и
  открытой нити) → свежее семя →
  стартовый список `texts.STORY_STARTERS`. Кнопка «Другой вопрос» (`other_question`) — до `STORY_OTHER_MAX` замен;
- `return` — сюжет (`arcs`) с 14 по 28 день: важный → тяжёлый → прочие, внутри — самый старый, один раз;
- `chapter` — глава прошлого месяца с 1-го по 7-е число, если в нём от `CHAPTER_MIN_DAYS` дней с записями.
Итога недели, годовщин и ежедневного чек-ина нет (не-цели).

LOG-17 (советчик, этап 3): ещё три вида — `finding` (находка недели: раз в 7 дней, от открытых нитей и сюжетов до 35
дней; архив не моложе 30 дней и лёгкий слой с высоким порогом, `memory.pick_weekly_finding`; сильной нет — ничего),
`close` («сказать близким»: незакрытое с человеком из портрета, не из больных тем, одному человеку раз в 14 дней;
reply ведёт к черновику с кнопками в `jobs.Jobs.talk`) и `portrait` (отчёт о портрете раз в 30 дней, если за 30 дней
что-то добавилось; выше 80 % и при сбое модели — `texts.PORTRAIT_REPORT`). Порядок — `PRIORITY`. Перед сильной моделью
каждый повод проходит `memory.plan_proactive` (нужда, ход, больная тема; `practice` — план без вызова, выше 80 % —
план по умолчанию), ход уходит в задание и пишется под id сообщения (`memory.note_move`); больная тема у `SORE_SKIP`
снимает повод на день. Пропуск без ответа за 24 ч — вес хода вниз (`memory.react`). Вопрос-история: текущая
нить (только спокойно) → наследие → «о себе» (`texts.SELF_QUESTIONS`, раз в 30 дней) → мост → семя → стартовый
список; раз в 30 дней, если голосовых записей меньше половины, — `texts.VOICE_ASK`.

Лимиты (п. 6): `WEEK_MAX` за скользящие 7 суток и `DAY_MAX` за местный день; вопрос по важной нити (`threads.important`)
идёт сверх лимита и в счётчики не входит (`over`). Выше `BUDGET_SHARE` потолка молчит всё, кроме важного события.
Откат (п. 7, `state.proactive.types`): через 24 ч после отправки — вердикт (`answered`: reply на сообщение или любая
запись владельца за 24 ч, ответ владельца 1); 2 без ответа подряд — интервал вида вдвое (`factor`), 3 — вид замолкает
(`muted`) и бот один раз пишет `texts.PRO_MUTED`. Раз в 30 дней опрос «Чаще / Как сейчас / Реже» (`pace:*`,
`on_pace`): «Чаще» снимает откат и молчание, «Реже» удваивает общий множитель `pace` (до ×4). Служебные сообщения
(молчание, опрос) и напоминания о шаге (`reminders.py`) в лимит не входят.

Когда: окно 10–22, не раньше обычного часа владельца (`hints.usual_hour`); пока рубильник предупреждает
(`hints.switch_warning`), молчит всё. Сообщение первым не признак связи (SPEC §6): `life.touch` не вызывается.
Пока ждёт пачка отклика (`state.echo.ids`), повод не выбирается: сначала лёгкий слой обновит память
(«если человек уже написал сам — не спрашивать»). Ещё защиты: сильная модель видит записи после повода и
отвечает `SKIP`, если исход уже известен (повод снимается); запасной текст без модели у `event` и `heavy` уходит, только
если после повода записей нет. И последняя: пока модель пишет текст (десятки секунд), владелец мог написать сам — после
`compose` у `event`, `heavy` и `return` снова проверяются новые записи с начала шага и пачка отклика; если они есть,
повод в этот шаг не уходит и не помечается, а вернётся в следующий уже после разбора пачки.

Тексты: сильная модель (`claude-opus-5-5`, без ключа Anthropic — `gpt-5.6-terra`) по `advisor.TASKS["proactive_*"]`
через `Advisor.compose_proactive` (общий потолок $15). Ошибка модели — запасной текст вида, у `return` и `chapter`
его нет: повод снимается. Отправка — `fmt.send_html` с подписью `texts.CAPTION_PROACTIVE`; id — в `advisor_msgs`
(reply — разговор с советчиком, `jobs.Jobs.talk`), текст — в `bot_msgs` видом `pro_<повод>` (цитата и журнал пользы).
LOG-51: отправленный текст модели — ответ vetka, 1 ответ из лимита человека (`Advisor.charge` после отправки, и у
«Другой вопрос», если его написала модель); запасной текст, SKIP и отказ лимита ответов не тратят.
Отметка повода и лимита ставится до отправки: сбой Telegram не даёт серии. После вопроса-истории первый рассказ
(reply или запись за 24 ч) получает один вопрос вглубь (`take_deeper` → `memory.HINT_DEEPER`).

Состояние `state.proactive` (владелец — этот модуль; только id, время и счётчики, без текстов):
`{"sent": [{"kind", "at", "over"}], "pending": [{"kind", "msg", "at"}], "types": {вид: {"miss", "factor", "muted",
"notice", "last_at"}}, "slot": {"weekday", "hour"}, "pace", "pace_at", "legacy_at", "legacy_n", "starter_n",
"chapter_month", "skip": {вид: день}, "deeper": {"msg", "at", "used"}, "other": {"<msg>": n}, "migrated",
"self_at", "self_n", "voice_at", "finding_at", "close": {"<msg>": человек}, "return_wait": {"<нить>": день},
"return_at": {"<нить>": время}}`
(LOG-17: у `pending` ещё `move`).
Меняется только короткими синхронными правками (`_update`): между чтением и записью нет `await`, поэтому нажатия
кнопок и отклик не теряются.

LOG-26 этап 5: «В этот день» (`onthisday`) и пробелы карты жизни (`lifemap.gaps`) убраны вместе с модулями. Старое
состояние читается мягко: отправки и ожидания вида `onthisday` отбрасываются `load`, `skip` прежнего вида и
`map_n` — при следующей записи.

LOG-23 (зачем спрашиваю): у вопроса-истории в поводе строка «Источник для половины фразы» (`STORY_WHY`), без
упрёка. Нить возврата («Вернуться к разговору о …», `memory.is_return_thread`) — повод `event` в общем лимите:
не «ровно вчера», а со дня после записи (или с `due`) и дальше, пока нить жива, и только когда люди из её текста не в
`memory.hot_people`. Наступило ли его условие, решает модель; её SKIP, ошибка и нехватка бюджета нить не снимают, а
откладывают на завтра (`state.proactive.return_wait`), запасного текста у неё нет. LOG-26 этап 0: без пустых
вызовов сильной модели — нить возврата проверяется, только если после записи нити и после момента прошлой проверки
(`return_at`) появилась новая запись владельца (`_has_new_entries`); исключение — первый день после `due` (условие по сроку).
Оценка цены до вызова (`SYSTEM_CHARS`) — по длине короткой серверной инструкции, которую получают сообщения первым.

LOG-47 (первые дни, `newcomer.py`): ящик ставит `self.newcomer`. Пока первой записи нет, планировщик молчит
(`Newcomer.holds`: пишут только напоминания 1/3/7 дня). В первую неделю после первой записи потолок — `WEEK1_MAX` = 4
за 7 суток (`Newcomer.week_max`), и сообщения первым модуля (`Newcomer.sent_times`) считаются вместе с поводами
планировщика; общий `WEEK_MAX` = 5 остаётся. Первый отчёт о портрете — первое «что я заметила»: не раньше 7-го дня после
первой записи и при двух записях (`Newcomer.first_note_due`), с поводом `body.portrait_first`.

Проверка на проде без Telegram: `python -m logbot.proactive --dry-run [--no-model]` — кандидаты, лимиты и (без
`--no-model`) тексты; state, `bot_msgs` и отметки поводов не пишутся, расход — в общий потолок, как у voice_eval.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable

from . import echo, fmt, marks, memory, life, texts
from .advisor import SERVER_RULES, fit_days, fit_texts, plain_text
from .hints import FALLBACK_HOUR, HOUR_LAST_ENTRIES, HOUR_LOOKBACK_DAYS, switch_warning, usual_hour
from .loops import LoopSpec, run_loop
from .openai_api import estimate
from .persona import OWNER
from .telegram import buttons
from . import behavior

_B = behavior.data("proactive.json")  # LOG-26 этап 11: тексты поведения — в закрытом behavior/

log = logging.getLogger(__name__)

KINDS = ("event", "heavy", "practice", "finding", "story", "return", "close", "chapter", "portrait")
# п. 6 этапа 2 и LOG-17 (согласование 2, допущение 9): событие → тяжёлая запись → практика → находка недели →
# история → возврат → сказать близким → глава → отчёт о портрете
PRIORITY = KINDS
FRESH_KINDS = ("event", "heavy", "return")  # п. 5 «уже написал сам»: после compose — новая проверка записей
WEEK_MAX = 5
DAY_MAX = 1
BASE_GAP_DAYS = {"event": 1, "heavy": 1, "practice": 1, "finding": 7, "story": 7, "return": 7, "close": 1,
                 "chapter": 30, "portrait": 30}
FACTOR_MAX = 4  # «Реже» в опросе частоты — не больше ×4
BUDGET_SHARE = echo.BUDGET_SHARE
ANSWER_WINDOW = 86400  # ответ 1: reply или любая запись за 24 ч
MISS_HALF, MISS_MUTE = 2, 3
PACE_EVERY = 30 * 86400
LEGACY_EVERY = 30 * 86400
BRIDGE_AFTER_DAYS = 3
CALM_DAYS = 2
HEAVY_FROM, HEAVY_TO = 86400, 2 * 86400
RETURN_FROM_DAYS, RETURN_TO_DAYS = 14, 28
CHAPTER_LAST_DAY = 7
CHAPTER_MIN_DAYS = 3
CHAPTER_CHARS = 60_000
CONTEXT_CHARS = 6000  # записей после повода в задании
STORY_OTHER_MAX = 3
OTHER_KEEP = 20
SENT_KEEP = 8 * 86400
SLOT_MIN_ENTRIES = 5
# оценка system для проверки цены до вызова (LOG-26): короткая инструкция + SERVER_RULES + запас на правки текста
SYSTEM_CHARS = len(texts.SHORT_INSTRUCTION) + len(SERVER_RULES) + 2000
OWNER_SOURCES = ("tg", "wp")  # записи владельца (как `Advisor.archive_for`): письма и ответы советчика — не его слова
CHECK_EVERY = 600
FIRST_DELAY = 120
STATE_KEY = "proactive"
# LOG-17 (советчик, этап 3)
SORE_SKIP = ("finding", "story", "return", "close")  # больная тема → повод снимается на день
FINDING_THREAD_DAYS = 35  # находка недели — от открытых нитей и сюжетов не старше
FINDING_ARCHIVE_AGE = 30 * 86400  # фрагменты архива для находки недели — не моложе
CLOSE_EVERY = 14 * 86400  # «сказать близким» одному человеку — не чаще
PORTRAIT_SINCE = 30 * 86400  # отчёт о портрете — о наблюдениях за 30 дней
SELF_EVERY = 30 * 86400  # вопрос «о себе»
VOICE_EVERY = 30 * 86400  # просьба ответить голосом
VOICE_SHARE = 0.5  # …если голосовых записей за 30 дней меньше половины
THREAD_STORY_DAYS = 14  # история от нити: нить или сюжет не старше
CLOSE_KEEP = 20
STORY_PREFIX = "story"
PACE_PREFIX = "pace"
# LOG-23 п. 4: откуда вопрос-история — для половины фразы в задании (без упрёка и без счёта)
STORY_WHY = _B["STORY_WHY"]


@dataclass
class Cand:
    """Повод: вид, id строки (нить, тяжёлая запись, практика, сюжет, семя) и данные для задания."""
    kind: str
    ref: int | None = None
    over: bool = False  # важное событие: сверх лимита
    data: dict = field(default_factory=dict)


# --- состояние --------------------------------------------------------------------------------

def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _int(v, default: int = 0) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else default


def _type(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    return {"miss": _int(raw.get("miss")), "factor": min(max(_int(raw.get("factor"), 1), 1), FACTOR_MAX),
            "muted": raw.get("muted") is True, "notice": raw.get("notice") is True,
            "last_at": raw.get("last_at") if _num(raw.get("last_at")) else None}


def load(raw) -> dict:
    """`state.proactive` → полный словарь с проверенными типами; мусор читается мягко."""
    raw = raw if isinstance(raw, dict) else {}
    sent = [x for x in raw.get("sent") or [] if isinstance(x, dict) and x.get("kind") in KINDS and _num(x.get("at"))]
    pending = [x for x in raw.get("pending") or [] if isinstance(x, dict) and x.get("kind") in KINDS
               and _num(x.get("at")) and _int(x.get("msg"), -1) >= 0]
    types = raw.get("types") if isinstance(raw.get("types"), dict) else {}
    slot = raw.get("slot")
    if not (isinstance(slot, dict) and _int(slot.get("weekday"), -1) in range(7) and _int(slot.get("hour"), -1) in
            range(24)):
        slot = None
    deeper = raw.get("deeper")
    if not (isinstance(deeper, dict) and _num(deeper.get("at"))):
        deeper = None
    pace = _int(raw.get("pace"), 1)
    return {"sent": sent, "pending": pending, "types": {k: _type(types.get(k)) for k in KINDS}, "slot": slot,
            "pace": pace if pace in (1, 2, 4) else 1,
            "pace_at": raw.get("pace_at") if _num(raw.get("pace_at")) else None,
            "legacy_at": raw.get("legacy_at") if _num(raw.get("legacy_at")) else None,
            "legacy_n": _int(raw.get("legacy_n")), "starter_n": _int(raw.get("starter_n")),
            "chapter_month": raw.get("chapter_month") if isinstance(raw.get("chapter_month"), str) else None,
            "skip": {k: v for k, v in (raw.get("skip") or {}).items() if k in KINDS and isinstance(v, str)}
            if isinstance(raw.get("skip"), dict) else {},
            "deeper": deeper,
            "other": {k: v for k, v in (raw.get("other") or {}).items() if isinstance(v, int)}
            if isinstance(raw.get("other"), dict) else {},
            "migrated": raw.get("migrated") is True,
            # LOG-17: «о себе» и вопрос о голосе раз в месяц; кому было «Сказать близким» ({id сообщения: имя})
            "self_at": raw.get("self_at") if _num(raw.get("self_at")) else None, "self_n": _int(raw.get("self_n")),
            "voice_at": raw.get("voice_at") if _num(raw.get("voice_at")) else None,
            "finding_at": raw.get("finding_at") if _num(raw.get("finding_at")) else None,  # поиск находки недели
            "close": {k: v for k, v in (raw.get("close") or {}).items() if isinstance(v, str)}
            if isinstance(raw.get("close"), dict) else {},
            # LOG-23 п. 6б: нить возврата, у которой условие не наступило, — {id нити: день отсрочки}
            "return_wait": {k: v for k, v in (raw.get("return_wait") or {}).items() if isinstance(v, str)}
            if isinstance(raw.get("return_wait"), dict) else {},
            # LOG-26 этап 0: момент последней проверки нити возврата — {id нити: время}
            "return_at": {k: v for k, v in (raw.get("return_at") or {}).items() if _num(v)}
            if isinstance(raw.get("return_at"), dict) else {}}


def take_deeper(db, now: float) -> bool:
    """п. 12: первый рассказ после вопроса-истории (за 24 ч) получает один вопрос вглубь. True — один раз."""
    st = load(db.get(STATE_KEY))
    d = st["deeper"]
    if not d or d.get("used") or not 0 <= now - d["at"] <= ANSWER_WINDOW:
        return False
    d["used"] = True
    db.set(STATE_KEY, st)
    return True


def close_person(db, message_id) -> str | None:
    """LOG-17: человек, которому предлагали «Сказать близким» сообщением `message_id` (любая его часть)."""
    return load(db.get(STATE_KEY))["close"].get(str(message_id))


def _months_between(a: str, b: str) -> int:
    ya, ma = (int(x) for x in a.split("-"))
    yb, mb = (int(x) for x in b.split("-"))
    return (yb - ya) * 12 + (mb - ma)


# --- планировщик ------------------------------------------------------------------------------

class Proactive:
    def __init__(self, cfg, db, tg, advisor, budget, clock: Callable[[], float] = time.time, dry: bool = False):
        self.cfg = cfg
        self.db = db
        self.tg = tg
        self.advisor = advisor
        self.budget = budget
        self.clock = clock
        self.dry = dry  # --dry-run: ничего не пишет и не шлёт
        self.persona = getattr(cfg, "persona", None) or OWNER  # LOG-26 этап 4: поводы и тексты по человеку
        self.t = texts.view(self.persona)
        self.newcomer = None  # LOG-47: newcomer.Newcomer ящика — молчание до первой записи и потолок первой недели

    # --- state ----------------------------------------------------------------------------------
    def state(self) -> dict:
        return load(self.db.get(STATE_KEY))

    def _update(self, fn: Callable[[dict], None]) -> None:
        """Синхронно: прочитать, поправить, записать (без `await` внутри — гонки с кнопками и откликом нет)."""
        if self.dry:
            return
        st = self.state()
        fn(st)
        self.db.set(STATE_KEY, st)

    def _local(self, ts: float) -> datetime:
        return datetime.fromtimestamp(ts, self.cfg.tz)

    def _day(self, ts: float) -> date:
        return self._local(ts).date()

    def _recent_created(self, now: float) -> list[float]:
        return [r["created"] for r in self.db.q(
            "SELECT created FROM entries WHERE source='tg' AND created >= ? ORDER BY created DESC LIMIT ?",
            now - HOUR_LOOKBACK_DAYS * life.DAY, HOUR_LAST_ENTRIES)]

    def usual_hour(self, now: float) -> int:
        return usual_hour(self._recent_created(now), self.cfg.tz)

    def _slot(self, now: float) -> dict:
        """п. 12: самый частый день недели записей за 60 дней и обычный час; мало записей — сегодня в 20:00."""
        rows = [r["created"] for r in self.db.q("SELECT created FROM entries WHERE source='tg' AND created >= ?",
                                                now - HOUR_LOOKBACK_DAYS * life.DAY)]
        if len(rows) < SLOT_MIN_ENTRIES:
            return {"weekday": self._day(now).weekday(), "hour": FALLBACK_HOUR}
        days = Counter(self._day(t).weekday() for t in rows)
        top = max(days.values())
        return {"weekday": min(d for d, n in days.items() if n == top), "hour": self.usual_hour(now)}

    def _init(self, now: float) -> None:
        def go(st):
            if st["slot"] is None:
                st["slot"] = self._slot(now)
            if st["pace_at"] is None:
                st["pace_at"] = now
            st["migrated"] = True  # до LOG-26 этап 5 здесь переносился ритм «В этот день»
        self._update(go)

    # --- откат (п. 7) ----------------------------------------------------------------------------
    def answered(self, msg: int, at: float) -> bool:
        """Ответ 1: reply на сообщение (`bot_msgs.answered`) или любая запись владельца за 24 ч после него."""
        row = self.db.one("SELECT answered FROM bot_msgs WHERE message_id=?", msg)
        if row is not None and row["answered"]:
            return True
        return self.db.one("SELECT 1 FROM entries WHERE source='tg' AND created > ? AND created <= ?",
                           at, at + ANSWER_WINDOW) is not None

    def _verdicts(self, now: float) -> None:
        verdicts = [(p, self.answered(p["msg"], p["at"])) for p in self.state()["pending"]
                    if now - p["at"] >= ANSWER_WINDOW]
        if not verdicts:
            return

        def go(st):
            done = {(p["kind"], p["msg"]) for p, _ in verdicts}
            st["pending"] = [p for p in st["pending"] if (p["kind"], p["msg"]) not in done]
            for p, ok in verdicts:
                t = st["types"][p["kind"]]
                if ok:
                    t.update(miss=0, factor=1)
                    continue
                t["miss"] += 1
                if t["miss"] >= MISS_MUTE:
                    t["muted"] = True
                elif t["miss"] >= MISS_HALF:
                    t["factor"] = max(t["factor"], 2)
        self._update(go)
        if not self.dry:
            for p, ok in verdicts:  # LOG-17 п. 3: пропуск сообщения первым — вес его хода вниз
                if not ok:
                    memory.react(self.db, p.get("move"), "skipped")

    # --- когда можно -------------------------------------------------------------------------------
    def quiet_reason(self, now: float) -> str | None:
        """Почему сейчас нельзя писать первым: рубильник, окно, обычный час. None — можно."""
        if switch_warning(now, self.db.get("last_contact"), self.db.get("switch") or {}):
            return "switch"
        if not life.in_window(now, self.cfg.tz):
            return "window"
        if self._local(now).hour < self.usual_hour(now):
            return "hour"
        return None

    def counts(self, st: dict, now: float) -> tuple[int, int]:
        """(за 7 суток, за сегодня) без сообщений сверх лимита."""
        today = self._day(now)
        mine = [x["at"] for x in st["sent"] if not x.get("over")]
        if self.newcomer is not None:  # LOG-47: напоминания, подсказка, вопрос и посмертие первых дней
            mine += self.newcomer.sent_times()
        return (sum(now - t < 7 * 86400 for t in mine), sum(self._day(t) == today for t in mine))

    def week_max(self, now: float) -> int:
        """Потолок за 7 суток: в первую неделю нового участника — 4 (LOG-47), иначе `WEEK_MAX`."""
        return self.newcomer.week_max(now, WEEK_MAX) if self.newcomer is not None else WEEK_MAX

    def _gap_ok(self, kind: str, st: dict, now: float) -> bool:
        if kind in ("story", "chapter"):  # свои правила в кандидатах: слот недели и месяц
            return True
        t = st["types"][kind]
        last = t["last_at"]
        if kind == "finding" and st["finding_at"] is not None:  # п. 9: поиск без сильной находки тоже раз в неделю
            last = st["finding_at"] if last is None else max(last, st["finding_at"])
        if last is None:
            return True
        gap = BASE_GAP_DAYS[kind] * t["factor"] * st["pace"]
        return (self._day(now) - self._day(last)).days >= gap

    def allowed(self, cands: list[Cand], st: dict, now: float) -> list[Cand]:
        """Отбор по молчанию вида, интервалу (откат), лимитам и порогу 80 % (кроме важного события)."""
        week, day = self.counts(st, now)
        over80 = self.budget.spent() > self.budget.cap * BUDGET_SHARE
        out = []
        for c in cands:
            if st["types"][c.kind]["muted"] or st["skip"].get(c.kind) == self._day(now).isoformat():
                continue
            if not self._gap_ok(c.kind, st, now):
                continue
            if not c.over and (week >= self.week_max(now) or day >= DAY_MAX or (over80 and c.kind != "portrait")):
                continue  # отчёт о портрете выше 80 % уходит запасным текстом (LOG-17, допущение 8)
            out.append(c)
        return out

    # --- кандидаты (только чтение) -------------------------------------------------------------------
    def candidates(self, now: float, st: dict | None = None) -> list[Cand]:
        st = st or self.state()
        today = self._day(now)
        out = []
        for kind in PRIORITY:
            c = getattr(self, f"_cand_{kind}")(now, today, st)
            if c is not None:
                out.append(c)
        return out

    def _cand_event(self, now, today, st) -> Cand | None:
        yest = (today - timedelta(days=1)).isoformat()
        hot = None
        # «Следующий день» у нити без due считается от времени самой записи (entries.created), а не от
        # разбора (threads.created): запись в 23:59, разобранная после полуночи, — вопрос назавтра после записи.
        for t in self.db.q("SELECT t.*, COALESCE(e.created, t.created) AS said FROM threads t "
                           "LEFT JOIN entries e ON e.id = t.entry_id WHERE t.closed IS NULL AND t.asked IS NULL "
                           "ORDER BY t.important DESC, t.id"):
            if memory.is_return_thread(t["text"]):
                # LOG-23 п. 6б, допущения 6–7: не «ровно вчера», а с этого дня и дальше, пока нить жива; только когда
                # люди из её текста остыли (не в `hot_people`) и не в день отсрочки; в общем лимите (over=False).
                # Наступило ли его условие, решает модель по «Записям после повода» (SKIP — отсрочка на завтра).
                start = t["due"] or self._day(t["said"]).isoformat()
                waited = st["return_wait"].get(str(t["id"]))
                if start > yest or waited == today.isoformat():
                    continue
                # LOG-26: без новых записей владельца модели нечего проверять — кроме первого дня после срока
                if t["due"] != yest and not self._has_new_entries(t["said"], st["return_at"].get(str(t["id"]))):
                    continue
                hot = memory.hot_people(self.db) if hot is None else hot
                if memory.mentions(t["text"], hot):
                    continue
                return Cand("event", t["id"], data={"row": t, "return": True})
            if t["due"] == yest or (t["due"] is None and self._day(t["said"]).isoformat() == yest):
                return Cand("event", t["id"], over=bool(t["important"]), data={"row": t})
        return None

    def _has_new_entries(self, said: float, checked: float | None) -> bool:
        """LOG-26: есть ли запись владельца после записи нити и после момента прошлой проверки моделью (`return_at`).
        Запись до проверки (в том числе в тот же день) модель уже видела в «Записях после повода» — второй раз она
        повода не даёт. Нет `return_at` (модель нить ещё не проверяла: ошибка, бюджет, отсрочка до LOG-26) — отсчёт от
        записи нити, чтобы не потерять записи, которых модель не видела."""
        since = said if checked is None else max(said, checked)
        marks_ = ",".join("?" * len(OWNER_SOURCES))
        return self.db.one(f"SELECT 1 FROM entries WHERE created > ? AND source IN ({marks_}) LIMIT 1",
                           since, *OWNER_SOURCES) is not None

    def _cand_heavy(self, now, today, st) -> Cand | None:
        h = self.db.one("SELECT * FROM heavy_entries WHERE asked IS NULL ORDER BY created DESC LIMIT 1")
        if h is None or not HEAVY_FROM <= now - h["created"] <= HEAVY_TO:
            return None
        if self.db.one("SELECT 1 FROM threads WHERE entry_id=? AND asked >= ?", h["entry_id"], now - 86400):
            return None  # по той же записи уже спросили о событии
        return Cand("heavy", h["entry_id"], data={"row": h})

    def _cand_practice(self, now, today, st) -> Cand | None:
        p = self.db.one("SELECT * FROM practices WHERE status='agreed' AND checked IS NULL AND check_day <= ? "
                        "ORDER BY check_day, id LIMIT 1", today.isoformat())
        return Cand("practice", p["id"], data={"row": p}) if p else None

    def _cand_finding(self, now, today, st) -> Cand | None:
        """LOG-17 п. 9: находка недели — от открытых нитей и сюжетов не старше 35 дней. Поиск и выбор — в `compose`
        (кандидаты только читают): сильной находки нет — повод снимается на день, ничего не шлётся."""
        since = now - FINDING_THREAD_DAYS * 86400
        rows = self.db.q("SELECT entry_id, text FROM threads WHERE closed IS NULL AND created >= ? "
                         "UNION ALL SELECT entry_id, text FROM arcs WHERE asked IS NULL AND created >= ? "
                         "AND text != ''", since, since)
        hot = memory.hot_people(self.db)  # открытая тяжёлая нить: о человеке находок не ищем
        rows = [r for r in rows if not memory.mentions(r["text"], hot) and not memory.is_return_thread(r["text"])]
        if not rows:
            return None
        return Cand("finding", data={"texts": [r["text"] for r in rows][:5],
                                     "exclude": sorted({r["entry_id"] for r in rows})})

    def _cand_close(self, now, today, st) -> Cand | None:
        """LOG-17 п. 10: незакрытое с человеком из портрета, не из больных тем, ему не предлагали 14 дней."""
        sore = memory.sore_people(self.db)
        offered = memory.close_people(self.db)
        for r in self.db.q("SELECT * FROM portrait WHERE category='unclosed' AND person != '' "
                           "ORDER BY updated DESC, id DESC"):
            key = memory._norm_obs(r["person"])
            if not key or key in sore or now - offered.get(key, -CLOSE_EVERY) < CLOSE_EVERY:
                continue
            return Cand("close", r["id"], data={"row": r, "person": r["person"]})
        return None

    def _cand_portrait(self, now, today, st) -> Cand | None:
        """LOG-17 п. 14: раз в 30 дней — что добавлено в портрет за 30 дней (без больных тем). Нечего — нет повода."""
        first = st["types"]["portrait"]["last_at"] is None
        if first and self.newcomer is not None and not self.newcomer.first_note_due(now):
            return None  # LOG-47: первое «что я заметила» — на 7-й день после первой записи и при двух записях
        rows = memory.portrait_rows(self.db, first=True, since=now - PORTRAIT_SINCE)
        return Cand("portrait", data={"rows": rows, "first": first and self.newcomer is not None}) if rows else None

    def _cand_story(self, now, today, st) -> Cand | None:
        slot = st["slot"]
        if slot is None:
            return None
        week_start = today - timedelta(days=(today.weekday() - slot["weekday"]) % 7)
        if today == week_start and self._local(now).hour < slot["hour"]:
            return None
        last = st["types"]["story"]["last_at"]
        if last is not None:
            ld = self._day(last)
            last_start = ld - timedelta(days=(ld.weekday() - slot["weekday"]) % 7)
            if (week_start - last_start).days // 7 < st["types"]["story"]["factor"] * st["pace"]:
                return None
        return Cand("story", data={**self.story_source(now, st), "voice": self.voice_due(now, st)})

    def voice_due(self, now: float, st: dict) -> bool:
        """LOG-17: раз в 30 дней просьба ответить голосом, если голосовых записей за 30 дней меньше половины."""
        if st["voice_at"] is not None and now - st["voice_at"] < VOICE_EVERY:
            return False
        rows = self.db.q("SELECT attachments FROM entries WHERE source='tg' AND created >= ?", now - VOICE_EVERY)
        if not rows:
            return False
        voice = sum('"voice"' in (r["attachments"] or "") for r in rows)
        return voice / len(rows) < VOICE_SHARE

    def story_source(self, now: float, st: dict) -> dict:
        """Источник вопроса-истории (LOG-17 п.12: «от текущей нити, иначе от самого большого пробела»): текущая нить
        (только спокойно) → наследие (раз в месяц) → «о себе» (раз в месяц, LOG-17) → мост → свежее семя →
        стартовый список. Пробелы карты жизни убраны в LOG-26 этап 5."""
        calm = self.db.one("SELECT 1 FROM heavy_entries WHERE created > ?", now - CALM_DAYS * 86400) is None
        hot = memory.hot_people(self.db)  # о человеке с открытой тяжёлой нитью вопрос-история не идёт
        seeds = self.db.q("SELECT * FROM story_seeds s WHERE asked IS NULL AND NOT EXISTS (SELECT 1 FROM threads t "
                          "WHERE t.entry_id = s.entry_id AND t.closed IS NULL) ORDER BY created") if calm else []
        seeds = [s_ for s_ in seeds if not memory.mentions(s_["text"], hot)]
        # Текущая нить первой: месячные наследие и «о себе» занимают слот, только когда нити нет (п.12 и п.13 LOG-17).
        if calm:
            since = now - THREAD_STORY_DAYS * 86400
            ts = self.db.q("SELECT entry_id, text FROM threads WHERE closed IS NULL AND created >= ? "
                           "UNION ALL SELECT entry_id, text FROM arcs WHERE asked IS NULL AND created >= ? "
                           "AND text != '' ORDER BY 1 DESC", since, since)
            t = next((r for r in ts if not memory.mentions(r["text"], hot) and not memory.is_return_thread(r["text"])),
                     None)  # LOG-23: нить возврата — договорённость, а не «у Димы сейчас»
            if t is not None:
                return {"source": "thread", "text": t["text"], "entry_id": t["entry_id"]}
        # Наследие раньше моста: п.13 этапа 2 требует его раз в месяц, а мост созревает почти каждую неделю
        # и иначе забирал бы недельный слот навсегда. Мост ждёт следующей недели — семя не пропадает.
        if st["legacy_at"] is None or now - st["legacy_at"] >= LEGACY_EVERY:
            qs = self.t.LEGACY_QUESTIONS
            return {"source": "legacy", "text": qs[st["legacy_n"] % len(qs)]}
        if st["self_at"] is None or now - st["self_at"] >= SELF_EVERY:
            return {"source": "self", "text": self.t.SELF_QUESTIONS[st["self_n"] % len(self.t.SELF_QUESTIONS)]}
        bridge = [s for s in seeds if s["created"] <= now - BRIDGE_AFTER_DAYS * 86400]
        if bridge:
            return {"source": "bridge", "seed": bridge[0]["id"], "text": bridge[0]["text"],
                    "entry_id": bridge[0]["entry_id"]}
        if seeds:
            return {"source": "seed", "seed": seeds[-1]["id"], "text": seeds[-1]["text"],
                    "entry_id": seeds[-1]["entry_id"]}
        return {"source": "starter", "text": self.t.STORY_STARTERS[st["starter_n"] % len(self.t.STORY_STARTERS)]}

    def _cand_return(self, now, today, st) -> Cand | None:
        a = self.db.one("SELECT * FROM arcs WHERE asked IS NULL AND created <= ? AND created >= ? "
                        "ORDER BY important DESC, source='heavy' DESC, created, id LIMIT 1",
                        now - RETURN_FROM_DAYS * 86400, now - RETURN_TO_DAYS * 86400)
        return Cand("return", a["id"], data={"row": a}) if a else None

    def _cand_chapter(self, now, today, st) -> Cand | None:
        if today.day > CHAPTER_LAST_DAY:
            return None
        end = today.replace(day=1) - timedelta(days=1)
        start = end.replace(day=1)
        key = start.strftime("%Y-%m")
        last = st["chapter_month"]
        if last is not None and _months_between(last, key) < st["types"]["chapter"]["factor"] * st["pace"]:
            return None
        n = self.db.one("SELECT count(*) AS n FROM days WHERE day BETWEEN ? AND ? AND trim(text) != ''",
                        start.isoformat(), end.isoformat())["n"]
        if n < CHAPTER_MIN_DAYS:
            return None
        return Cand("chapter", data={"month": key, "start": start.isoformat(), "end": end.isoformat()})

    # --- задание и запасной текст ----------------------------------------------------------------------
    def _entry_text(self, eid: int) -> tuple[str, float] | None:
        row = self.db.entry(eid)
        if row is None:
            return None
        return f"{row['day']} {row['time']}\n{(row['text'] or '').strip()}", row["created"]

    def _after(self, since: float) -> list[str]:
        rows = self.db.q("SELECT day, time, text FROM entries WHERE source='tg' AND created > ? AND trim(text) != '' "
                         "ORDER BY created, id LIMIT 30", since)
        return [f"{r['day']} {r['time']}\n{t}" for r, t in zip(rows, fit_texts([r["text"].strip() for r in rows],
                                                                                 CONTEXT_CHARS))]

    def _newer(self, since: float) -> bool:
        return self.db.one("SELECT 1 FROM entries WHERE source='tg' AND created > ?", since) is not None

    def _wrote_since(self, since: float) -> bool:
        """Новая запись владельца с начала шага или неразобранная пачка отклика (запись в ту же секунду, что и начало
        шага, `created > since` не ловит — её ловит пачка)."""
        return self._newer(since) or bool(echo.load(self.db.get(echo.STATE_KEY))["ids"])

    def body(self, c: Cand, now: float) -> str | None:
        """Тело задания сильной модели. None — повода уже нет (запись удалена)."""
        today = self._day(now)
        ctx = memory.context_block(self.db, today, first=True)  # LOG-17: портрет без больных тем
        parts = [ctx] if ctx and c.kind != "chapter" else []
        if c.kind in ("event", "heavy", "return"):
            row = c.data["row"]
            got = self._entry_text(row["entry_id"])
            if got is None:
                return None
            text, created = got
            if c.kind == "event":
                parts.append(_B["body.event"].format(text=row["text"])
                             + (_B["body.event_due"].format(due=row["due"]) if row["due"] else ""))
            elif c.kind == "heavy":
                parts.append(_B["body.heavy"])
            else:
                days = int((now - row["created"]) // 86400)
                parts.append(_B["body.return"].format(days=days) + (row["text"] or _B["body.return_heavy"]))
            parts.append(_B["body.entry"] + text)
            after = self._after(created)
            parts.append(_B["body.after"] + ("\n\n".join(after) if after else _B["body.after_none"]))
        elif c.kind == "story":
            parts.append(self._story_body(c.data))
        elif c.kind == "finding":
            f = c.data.get("finding")
            if f is None:
                return None
            parts.append(self.persona.fill(_B["body.now"]) + "; ".join(c.data["texts"]) +
                         _B["body.finding"].format(day=f["day"], time=f["time"],
                                                   kind=memory.FINDING_LABELS[f["kind"]], quote=f["quote"]))
        elif c.kind == "close":
            row = c.data["row"]
            if self.db.one("SELECT 1 FROM portrait WHERE id=?", row["id"]) is None:
                return None  # наблюдение забыто или запись удалена
            parts.append(_B["body.close"].format(person=row["person"], text=row["text"], day=row["day"]))
        elif c.kind == "portrait":
            head = _B["body.portrait_first"] if c.data.get("first") else _B["body.portrait"]
            parts.append(head + memory.portrait_block(c.data["rows"], numbered=False))
        elif c.kind == "chapter":
            rows = self.db.q("SELECT day, text FROM days WHERE day BETWEEN ? AND ? AND trim(text) != '' ORDER BY day",
                             c.data["start"], c.data["end"])
            y, m = (int(x) for x in c.data["month"].split("-"))
            parts.append(_B["body.chapter"].format(month=texts.MONTHS_NOM[m - 1], year=y)
                         + fit_days([(r["day"], r["text"]) for r in rows], CHAPTER_CHARS)[0])
        return "\n\n".join(parts)

    def _story_body(self, src: dict) -> str:
        """Повод вопроса-истории. LOG-23 п. 4: у каждого источника строка «Источник для половины фразы» — модель честно
        называет, откуда вопрос, без упрёка и без счёта («рассказывал мало» не пишется)."""
        s = src["source"]
        why = STORY_WHY.get(s, STORY_WHY["starter"])
        if s in ("bridge", "seed"):
            got = self._entry_text(src["entry_id"])
            return (self.persona.fill(_B["story.bridge"]) + _B["story.bridge_ask"].format(text=src["text"])
                    + (_B["story.bridge_entry"].format(entry=got[0]) if got else "")
                    + "\n" + _B["story.source"].format(why=why))
        if s == "legacy":
            body = self.persona.fill(_B["story.legacy"]) + src["text"]
        elif s == "self":
            body = _B["story.self"].format(text=src["text"])
        elif s == "thread":
            body = self.persona.fill(_B["body.now"]) + _B["story.thread_ask"].format(text=src["text"])
        else:
            body = _B["story.starter"].format(text=src["text"])
        return body + _B["story.source"].format(why=why)

    def fallback(self, c: Cand, now: float) -> str | None:
        """Запасной текст без модели (HTML). None — у вида его нет или повод мог устареть. У нити возврата его нет:
        он спросил бы, не проверив условие (LOG-23 п. 6б)."""
        if c.kind == "event" and c.data.get("return"):
            return None
        if c.kind == "event":
            row = c.data["row"]
            return None if self._newer(row["created"]) else texts.PRO_EVENT_FALLBACK.format(thread=fmt.esc(row["text"]))
        if c.kind == "heavy":
            return None if self._newer(c.data["row"]["created"]) else fmt.esc(self.t.PRO_HEAVY_FALLBACK)
        if c.kind == "story":
            src = c.data
            text = src["text"] if src["source"] in ("legacy", "starter", "self") else \
                self.t.STORY_STARTERS[self.state()["starter_n"] % len(self.t.STORY_STARTERS)]
            return fmt.esc(text)
        if c.kind == "portrait":  # LOG-17, допущение 8: выше 80 % и при сбое модели
            return self.t.PORTRAIT_REPORT.format(lines="\n".join("— " + fmt.esc(r["text"])
                                                                  for r in c.data["rows"][:5]))
        return None

    def _wrap(self, c: Cand, html: str, from_model: bool) -> str:
        """Сообщение целиком: у главы сервер ставит заголовок."""
        if c.kind == "chapter":
            y, m = (int(x) for x in c.data["month"].split("-"))
            return texts.PRO_CHAPTER.format(month=f"{texts.MONTHS_NOM[m - 1]} {y}", text=html)
        if c.kind == "story" and c.data.get("voice"):
            return html + "\n\n" + fmt.esc(self.t.VOICE_ASK)
        if c.kind == "finding" and from_model and not memory.finding_used(html, c.data.get("finding")):
            return html + "\n\n" + memory.finding_html(c.data["finding"])  # без метки — цитата в конце
        return html

    async def compose(self, c: Cand, now: float) -> tuple[str | None, str]:
        """→ (HTML сообщения или None, итог: model | fallback | fixed | skip | sore | gone | budget | error | wait).

        LOG-23 п. 6б: нить возврата при SKIP модели (условие не наступило), ошибке и нехватке бюджета — «wait»: нить не
        снимается, а откладывается на завтра (`_wait_return`).

        LOG-17: перед сильной моделью — план лёгкого слоя (`memory.plan_proactive`: нужда, ход, больная тема) в
        `c.data["plan"]`; у `practice` план без вызова, выше 80 % — по умолчанию. Больная тема у `SORE_SKIP` — «sore».
        Находку недели ищет здесь же (`_pick_finding`): нет сильной — «skip»."""
        over80 = self.budget.spent() > self.budget.cap * BUDGET_SHARE
        if c.kind == "practice":
            c.data["plan"] = await memory.plan_proactive(self.advisor, c.kind, "", call_model=False, log_it=not self.dry,
                                                         entry_ids=self._source_ids(c))
            row = c.data["row"]
            what = row["text"] if row["text"] and row["text"] != row["practice"] else row["practice"]
            return fmt.esc(self.t.PRACTICE_CHECK.format(what=what)), "fixed"
        if c.kind == "finding" and "finding" not in c.data:
            if not over80 and not self.dry:  # п. 9: поиск раз в неделю, и когда сильной нет (`_gap_ok`)
                self._update(lambda st: st.__setitem__("finding_at", now))
            c.data["finding"] = None if over80 else await self._pick_finding(c)
            if c.data["finding"] is None:
                return None, "skip"
        body = self.body(c, now)
        if body is None:
            return None, "gone"
        plan = c.data["plan"] = await memory.plan_proactive(self.advisor, c.kind, body, call_model=not over80,
                                                             log_it=not self.dry, entry_ids=self._source_ids(c))
        if plan["sore"] and c.kind in SORE_SKIP:
            return None, "sore"
        m = self.advisor.models
        task = f"proactive_{c.kind}"
        est = estimate(m.strong, SYSTEM_CHARS + len(body), m.max_output[task])
        limit = self.budget.cap if c.over else self.budget.cap * BUDGET_SHARE
        wait = c.data.get("return") is True
        if self.budget.spent() + est > limit:
            fb = self.fallback(c, now) if c.over or c.kind == "portrait" else None
            return (self._wrap(c, fb, False), "fallback") if fb else (None, "wait" if wait else "budget")
        paid: list = []
        try:
            html = await self.advisor.compose_proactive(task, body, hints="- " + memory.plan_hint(plan, self.persona),
                                                        finding=c.data.get("finding"), paid=paid)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # BudgetExhausted, AdvisorError: в журнал только тип
            log.warning("proactive %s: %s", c.kind, type(e).__name__)
            fb = self.fallback(c, now)
            return (self._wrap(c, fb, False), "fallback") if fb else (None, "wait" if wait else "error")
        if html is None:
            if c.kind == "story":  # вопрос о прошлом не теряет повода: запасная сцена
                return self._wrap(c, self.fallback(c, now), False), "fallback"
            if wait:  # LOG-26: модель видела записи и сказала SKIP — момент проверки для `return_at`
                c.data["checked"] = True
            return None, "wait" if wait else "skip"
        c.data["paid"] = paid  # LOG-51: текст модели — после отправки списывается 1 ответ (`_send`)
        return self._wrap(c, html, True), "model"

    async def _pick_finding(self, c: Cand) -> dict | None:
        """Находка недели: архив по текстам нитей (записи не моложе 30 дней, без записей самих нитей) и лёгкий слой
        с высоким порогом (`memory.pick_weekly_finding`)."""
        now_text = "\n".join(c.data["texts"])
        archive = await self.advisor.archive_for(now_text, set(c.data["exclude"]), min_age=FINDING_ARCHIVE_AGE)
        return await memory.pick_weekly_finding(self.advisor, self.persona.fill(_B["finding.now"]) + now_text, archive,
                                                log_it=not self.dry, entry_ids=c.data["exclude"])

    def _source_ids(self, c: Cand) -> list[int]:
        """id записей, из которых собран повод (строка нити, тяжёлой записи, практики, сюжета, портрета; записи нитей и
        находки; месяц главы): удаление любой из них стирает разбор лёгкого слоя (`triage_log`)."""
        d = c.data
        rows = ([d["row"]] if d.get("row") is not None else []) + list(d.get("rows") or [])
        ids = {r["entry_id"] for r in rows}
        ids.update(d.get("exclude") or [])
        if isinstance(d.get("entry_id"), int):  # вопрос-история от нити, моста или семени
            ids.add(d["entry_id"])
        if isinstance(d.get("finding"), dict):
            ids.add(d["finding"]["entry_id"])
        if c.kind == "chapter":
            ids.update(r["id"] for r in self.db.q("SELECT id FROM entries WHERE day BETWEEN ? AND ?",
                                                  d["start"], d["end"]))
        return sorted(i for i in ids if isinstance(i, int))

    def _skip_day(self, c: Cand, now: float) -> None:
        """Повод снят на сегодня без отметок в таблицах (больная тема, нет сильной находки)."""
        self._update(lambda st: st["skip"].__setitem__(c.kind, self._day(now).isoformat()))

    def _wait_return(self, c: Cand, now: float) -> None:
        """LOG-23 п. 6б: нить возврата не снята (`asked` пуст), сегодня её больше не берём, завтра — снова кандидат.
        Отсрочки исчезнувших нитей при этом отбрасываются."""
        alive = {str(r["id"]) for r in self.db.q("SELECT id FROM threads WHERE closed IS NULL AND asked IS NULL")}

        def go(st):
            st["return_wait"] = {k: v for k, v in st["return_wait"].items() if k in alive}
            st["return_wait"][str(c.ref)] = self._day(now).isoformat()
            # LOG-26: момент проверки моделью (SKIP) — новыми для следующей считаются только записи после него.
            # Ошибка, нехватка бюджета и сбой Telegram момент не сдвигают: модель записи не проверила или ответ не дошёл.
            st["return_at"] = {k: v for k, v in st["return_at"].items() if k in alive}
            if c.data.get("checked"):
                st["return_at"][str(c.ref)] = now
        self._update(go)

    # --- отметки ----------------------------------------------------------------------------------------
    def _mark(self, c: Cand, now: float, sent: bool) -> None:
        """Повод снят (отправлен или SKIP/ошибка без запасного текста). Одной транзакцией с state."""
        db = self.db
        with db.tx():
            if c.kind == "event":
                db.x("UPDATE threads SET asked=? WHERE id=?", now, c.ref)
                if sent:  # тяжёлая запись того же события — проверка не нужна
                    db.x("UPDATE heavy_entries SET asked=? WHERE entry_id=? AND asked IS NULL", now,
                         c.data["row"]["entry_id"])
            elif c.kind == "heavy":
                db.x("UPDATE heavy_entries SET asked=? WHERE asked IS NULL AND created <= ?", now,
                     c.data["row"]["created"])
            elif c.kind == "practice":
                db.x("UPDATE practices SET checked=? WHERE id=?", now, c.ref)
            elif c.kind == "return":
                db.x("UPDATE arcs SET asked=? WHERE id=?", now, c.ref)
            elif c.kind == "story" and c.data.get("seed") is not None:
                db.x("UPDATE story_seeds SET asked=? WHERE id=?", now, c.data["seed"])
            elif c.kind == "close" and not self.dry:  # и SKIP модели: этому человеку — снова через 2 недели
                memory.mark_close_person(db, c.data["person"], now)

            def go(st):
                if c.kind == "story":
                    src = c.data["source"]
                    if src == "legacy":
                        st["legacy_at"], st["legacy_n"] = now, st["legacy_n"] + 1
                    elif src == "self":
                        st["self_at"], st["self_n"] = now, st["self_n"] + 1
                    st["starter_n"] += 1 if src in ("starter", "bridge", "seed", "thread") else 0
                    if sent and c.data.get("voice"):
                        st["voice_at"] = now
                if c.kind == "chapter":
                    st["chapter_month"] = c.data["month"]
                if not sent:
                    if c.kind in ("story", "finding", "close", "portrait"):
                        st["skip"][c.kind] = self._day(now).isoformat()
                    return
                st["sent"] = [x for x in st["sent"] if now - x["at"] < SENT_KEEP] + [
                    {"kind": c.kind, "at": now, "over": c.over}]
                st["types"][c.kind]["last_at"] = now
            self._update(go)

    def _after_send(self, c: Cand, ids: list[int], html: str, now: float) -> None:
        with self.db.tx():
            marks.mark_sent(self.db, ids, now)  # reply — разговор с советчиком
            marks.remember(self.db, ids, f"pro_{c.kind}", plain_text(html), now, now)

            plan = c.data.get("plan") or memory.default_plan(c.kind)
            memory.note_move(self.db, ids, plan["move"], now)  # LOG-17: reply — реакция на этот ход
            f = c.data.get("finding")
            if f and memory.finding_used(html, f):  # разговор от находки недели других находок не получит
                memory.mark_finding(self.db, f, [str(ids[0])], now)

            def go(st):
                st["pending"].append({"kind": c.kind, "msg": ids[0], "at": now, "move": plan["move"]})
                if c.kind == "story":
                    st["deeper"] = {"msg": ids[0], "at": now, "used": False}
                if c.kind == "close":
                    st["close"] = dict(list({**st["close"], **{str(i): c.data["person"] for i in ids}}.items())
                                       [-CLOSE_KEEP:])
            self._update(go)

    # --- служебные ---------------------------------------------------------------------------------------
    async def _service(self, text: str, markup: dict | None = None) -> None:
        try:
            await self.tg.send_message(self.cfg.owner_id, text, reply_markup=markup)
        except Exception as e:
            log.warning("proactive service: %s", type(e).__name__)

    async def _notices(self, now: float) -> None:
        """«Не буду дёргать с …» — один раз на замолкший вид. Вне лимита."""
        for kind in KINDS:
            t = self.state()["types"][kind]
            if t["muted"] and not t["notice"]:
                self._update(lambda st, k=kind: st["types"][k].update(notice=True))  # до отправки: без серии
                await self._service(self.t.PRO_MUTED.format(what=texts.PRO_MUTED_WHAT[kind]))

    def pace_due(self, st: dict, now: float) -> bool:
        if st["pace_at"] is None or now - st["pace_at"] < PACE_EVERY:
            return False
        recent = any(now - x["at"] < PACE_EVERY for x in st["sent"]) or any(t["muted"] for t in st["types"].values())
        return recent

    async def _pace(self, now: float) -> None:
        self._update(lambda st: st.update(pace_at=now))
        await self._service(self.t.PACE_ASK, buttons([(texts.PACE_MORE, f"{PACE_PREFIX}:more"),
                                                     (texts.PACE_SAME, f"{PACE_PREFIX}:same"),
                                                     (texts.PACE_LESS, f"{PACE_PREFIX}:less")]))

    async def on_pace(self, rest: str) -> str:
        """Кнопки опроса частоты (`bot.callbacks["pace"]`): ответ дописывается в сообщение, кнопки исчезают."""
        if rest == "more":
            def go(st):
                st["pace"] = 1
                for t in st["types"].values():
                    t.update(miss=0, factor=1, muted=False, notice=False)
            self._update(go)
            return texts.PACE_MORE_DONE
        if rest == "less":
            self._update(lambda st: st.update(pace=min(st["pace"] * 2, FACTOR_MAX)))
            return texts.PACE_LESS_DONE
        if rest == "same":
            return texts.PACE_SAME_DONE
        return ""

    # --- «Другой вопрос» (п. 12) ------------------------------------------------------------------------------
    async def other_question(self, rest: str, msg: dict) -> str:
        """Кнопка под вопросом-историей (`bot.msg_callbacks["story"]`): сообщение правится новым вопросом, до
        `STORY_OTHER_MAX` раз. В лимит не входит, откат не трогает. Выше 80 % потолка — стартовый список."""
        mid = msg.get("message_id")
        now = self.clock()
        q = marks.quote_for(self.db, mid, now)
        st = self.state()
        n = st["other"].get(str(mid), 0)
        if q is None or q.kind != "pro_story" or n >= STORY_OTHER_MAX:
            return texts.STORY_OTHER_LIMIT
        starter = self.t.STORY_STARTERS[st["starter_n"] % len(self.t.STORY_STARTERS)]
        html = None
        paid: list = []
        if self.budget.spent() <= self.budget.cap * BUDGET_SHARE:
            body = self.persona.fill(_B["other.why"]) + _B["other.ask"].format(question=q.text, starter=starter)
            try:
                html = await self.advisor.compose_proactive("proactive_story", body, paid=paid)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("proactive other: %s", type(e).__name__)
        from_model = bool(html)
        html = html or fmt.esc(starter)

        def go(s):
            s["starter_n"] += 1
            s["other"][str(mid)] = n + 1
            s["other"] = dict(list(s["other"].items())[-OTHER_KEEP:])
        self._update(go)
        markup = buttons([(texts.STORY_BUTTON, f"{STORY_PREFIX}:x")]) if n + 1 < STORY_OTHER_MAX else None
        await self.tg.edit_message_text(self.cfg.owner_id, mid, fmt.html_caption(html, self.t.CAPTION_PROACTIVE),
                                        reply_markup=markup, parse_mode="HTML")
        self.db.x("UPDATE bot_msgs SET text=?, at=? WHERE message_id=?", plain_text(html), now, mid)
        if from_model:  # LOG-51: новый вопрос написала модель — 1 ответ; стартовый список не тратит
            self.advisor.charge(1, paid)
        return texts.STORY_OTHER_DONE

    # --- шаг -----------------------------------------------------------------------------------------------------
    async def tick(self) -> str | None:
        """Одна проверка. → вид отправленного сообщения первым или None."""
        now = self.clock()
        if getattr(self.budget, "blocked", lambda: False)():  # LOG-26 этап 4: лимит гостя — тихо, без запасных
            return None
        if self.newcomer is not None and self.newcomer.holds(now):
            return None  # LOG-47: до первой записи пишут только напоминания первых дней
        self._init(now)
        self._verdicts(now)
        if self.quiet_reason(now) is not None:
            return None
        await self._notices(now)
        if self.pace_due(self.state(), now):
            await self._pace(now)
            return None
        if echo.load(self.db.get(echo.STATE_KEY))["ids"]:
            return None  # сначала лёгкий слой разберёт пачку и обновит память
        st = self.state()
        for c in self.allowed(self.candidates(now, st), st, now):
            html, how = await self.compose(c, self.clock())
            if c.kind in FRESH_KINDS and self._wrote_since(now):
                return None  # владелец написал, пока модель писала текст: не помечаем, повод вернётся после разбора
            if html is None:
                if how == "sore":
                    self._skip_day(c, self.clock())  # больная тема: первым не поднимаем, повод не снят
                elif how == "wait":
                    self._wait_return(c, self.clock())  # LOG-23: условие нити возврата не наступило — завтра
                elif how != "budget":
                    self._mark(c, self.clock(), sent=False)
                continue
            if await self._send(c, html):
                return c.kind
        return None

    async def _send(self, c: Cand, html: str) -> bool:
        now = self.clock()
        self._mark(c, now, sent=True)  # до отправки: сбой Telegram не даст серии
        markup = buttons([(texts.STORY_BUTTON, f"{STORY_PREFIX}:x")]) if c.kind == "story" else None
        markup = memory.source_markup(self.db, html, c.data.get("finding"), markup)  # находка недели: «📖 Запись …» (п. 7)
        try:
            ids = await fmt.send_html(self.tg, self.cfg.owner_id, fmt.html_caption(html, self.t.CAPTION_PROACTIVE),
                                      reply_markup=markup)
        except Exception as e:
            log.warning("proactive %s: send: %s", c.kind, type(e).__name__)
            if c.data.get("return"):
                # LOG-23 п. 6б: нить возврата снимается только отправкой. Сбой Telegram — `asked` назад в NULL,
                # отсрочка на завтра; отметка в лимите остаётся (серии повторов в тот же день нет).
                self.db.x("UPDATE threads SET asked=NULL WHERE id=?", c.ref)
                self._wait_return(c, now)
            return True
        if ids:
            self._after_send(c, ids, html, now)
            if "paid" in c.data:  # LOG-51: сообщение первым от модели — ответ vetka; запасной текст не тратит
                self.advisor.charge(1, c.data["paid"])
        return True

    def loop_spec(self) -> LoopSpec:
        """Планировщик (LOG-26: исполняет `loops.Dispatcher`): через `FIRST_DELAY`, затем раз в `CHECK_EVERY`."""
        return LoopSpec("proactive", self.tick, CHECK_EVERY, first_delay=FIRST_DELAY, label="proactive tick")

    async def run(self, stop: asyncio.Event) -> None:
        await run_loop(self.loop_spec(), stop)

    # --- dry-run ------------------------------------------------------------------------------------------------
    async def preview(self, model: bool = True) -> list[str]:
        """Что планировщик сделал бы сейчас: лимиты, кандидаты, допуск и (с `model`) тексты. Ничего не пишет."""
        now = self.clock()
        st = self.state()
        if st["slot"] is None:  # планировщик ещё не запускался: слот считается так же, но не сохраняется
            st["slot"] = self._slot(now)
        week, day = self.counts(st, now)
        out = [f"сейчас {self._local(now):%Y-%m-%d %H:%M}; молчит: {self.quiet_reason(now) or 'нет'}; "
               f"за 7 суток {week}/{WEEK_MAX}, сегодня {day}/{DAY_MAX}; "
               f"потрачено ${self.budget.spent():.2f} из ${self.budget.cap:.0f}"]
        cands = self.candidates(now, st)
        ok = {id(c) for c in self.allowed(cands, st, now)}
        if not cands:
            out.append("поводов нет")
        for c in cands:
            src = f", источник {c.data['source']}" if c.kind == "story" else ""
            out.append(f"--- {c.kind}{' (сверх лимита)' if c.over else ''}{src}: "
                       f"{'допущен' if id(c) in ok else 'не допущен (лимит, откат или порог)'}")
            if model:
                html, how = await self.compose(c, now)
                plan = c.data.get("plan")
                if plan:
                    out.append(f"  план: нужда — {plan['need']}, ход — {plan['move']}, больная тема — "
                               f"{'да' if plan['sore'] else 'нет'}{'' if plan['model'] else ' (по умолчанию)'}")
                out.append(f"  [{how}] " + (plain_text(html) if html else "—"))
        return out


# --- запуск dry-run --------------------------------------------------------------------------------------

async def _dry_run(cfg, model: bool) -> int:
    import aiohttp

    from . import claude_api, openai_api
    from .advisor import OPENAI_MODELS, Advisor
    from .budget import Budget
    from .db import Db
    from .search import Search
    from .usage import Recorder
    from .voice_eval import NoTelegram

    db = Db(cfg.db_path)  # LOG-40: `cfg` — ящик человека (`box.cli_config`), не корневой `data_dir/log.db`
    budget = Budget(db, cfg.tz)
    budget.usage = Recorder(db, cfg.tz, prefix="eval:")  # LOG-26: прогон не смешивается с расходом бота
    use_claude = bool(cfg.anthropic_key)  # как в voice_eval
    claude = claude_api.client(cfg.anthropic_key, cfg.anthropic_api) if use_claude else None
    before = budget.spent()
    try:
        async with aiohttp.ClientSession() as session:
            async def ask(m, instructions, text, max_output, effort, timeout=openai_api.MODEL_TIMEOUT,
                          output_format=None, cache=False):
                if claude is not None:
                    return await claude_api.respond(claude, m, instructions, text, max_output, effort, timeout,
                                                    output_format=output_format, cache=cache)
                return await openai_api.respond(session, cfg.openai_key, m, instructions, text, max_output, effort,
                                                cfg.openai_api, timeout=timeout, output_format=output_format)

            tg = NoTelegram()
            adv = Advisor(cfg, db, tg, Search(db), budget, ask,
                          models=claude_api.MODELS if use_claude else OPENAI_MODELS)
            p = Proactive(cfg, db, tg, adv, budget, dry=True)
            print(f"Поставщик: {'claude' if use_claude else 'openai'}")
            for line in await p.preview(model):
                print(line)
    finally:
        print(f"Потрачено на прогон: ${budget.spent() - before:.3f}")
        db.close()
    return 0


def main(argv: list[str] | None = None) -> None:
    from .config import load_config

    ap = argparse.ArgumentParser(prog="python -m logbot.proactive", description="Сообщения первым (LOG-22).")
    ap.add_argument("--dry-run", action="store_true", help="показать поводы и тексты без Telegram и без записи state")
    ap.add_argument("--no-model", action="store_true", help="без вызова модели: только поводы и лимиты")
    ap.add_argument("--uid", help="чей ящик: Telegram id, слово заявки или @ник (LOG-40)")
    args = ap.parse_args(argv)
    if not args.dry_run or not args.uid:
        ap.print_help()
        return
    cfg = load_config()
    if not cfg.openai_key:
        raise SystemExit("Нет OPENAI_API_KEY: советчик выключен, планировщик не запускается.")
    from .box import cli_config

    raise SystemExit(asyncio.run(_dry_run(cli_config(cfg, args.uid), not args.no_model)))


if __name__ == "__main__":
    main()
