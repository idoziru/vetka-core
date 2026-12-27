"""Реестр задач советчика (LOG-15, SPEC §5б): заглушка «⏳ …», защита от повтора, ошибки с «🔁 Повторить».

Действие, которое ждёт модель (разбор, совет, вопрос, продолжение, подробности по разделу, темы), запускается через
`Jobs.start(kind, params)`. LOG-26 этап 5: озвучки и «В этот день» нет ни у кого — старые кнопки в чате не падают:
`tts_review` даёт текстовый разбор, `voice` и `onthisday` отвечают `FEATURE_OFF`, как у гостя с этапа 4:
- ключ задачи — тип и параметры (`job_key`): тот же тип с тем же периодом (вопросом, разделом), пока идёт,
  не запускается второй раз (`duplicate`), другие действия идут параллельно, но не больше `MAX_RUNNING` (`full`);
- первым делом задача шлёт заглушку в чат («⏳ Готовлю разбор за неделю, это до минуты») и передаёт её
  действию как `fmt.Stub`: ответ приходит новыми сообщениями, после первого из них заглушка удаляется
  (не удалилась — остаётся);
- ошибка — новым сообщением «⚠️ причина» (`error_text`) с кнопкой «🔁 Повторить» (`rt:<id>`), если повтор
  поможет; заглушка, если её ещё не удалил ответ, удаляется.

Записи задач лежат в `state.advisor_jobs` ({id: запись}), а не в памяти: приложение видит блокировку
при повторном открытии (`snapshot` → действие `info`), «Повторить» берёт параметры отсюда, а после рестарта
`interrupt` + `recover` переводят незаконченные задачи в «⚠️ Прервалось» с «Повторить».
Сроки: удачная задача живёт 2 минуты без параметров (приложение успевает показать «✅»), неудачная — 24 часа
(параметры для повтора: вопрос, реплика, текст разбора для раздела — до 8000 знаков, SPEC §5).
Цикл событий один: проверка ключа и запись задачи идут без `await` между ними, гонки нет.
В журнал — только тип задачи и тип ошибки, тексты не пишутся.

Разговор в дневник (LOG-19): у `ask` и `followup`, запущенных reply владельца, в параметрах `entry_id` — запись
его реплики. Ответ советчика сохраняется (`_save_answer`) отдельной записью `source='advisor'` с днём и временем
реплики, `quiet=1` (хранитель её не засчитывает), без подтверждения, отклика и `life.touch`. В той же транзакции
`params.saved = True` в `state.advisor_jobs`: «Повторить» и восстановление после рестарта второй записи не создают.
Реплику удалили до ответа — ответ не сохраняется (иначе в файле остался бы одинокий блок советчика).
«Ничего не нашёл» на вопрос дневнику — тоже ответ и сохраняется так же (`Advisor.ask`).

Разговор по reply (LOG-22, `Jobs.talk`, решения владельца п. 1, 4, 14, 15, 17): reply на отклик ведёт сюда же, как
reply на сообщение советчика. Перед сильной моделью реплика проходит лёгкий слой (`memory.triage(mode="talk")`):
договорённость о практике, нити, тяжесть и сводка обновляются и из разговора; сбой слоя ответу не мешает.
Счётчик обменов (`memory.talk_turn`, `state.talk`): жёсткого стопа нет, на 5-м обмене советчик заканчивает
разговор одной мыслью (LOG-23), дальше не чаще чем через 5 обменов. Кризис (`crisis` слоя или `memory.crisis_hint`) —
подсказка в задание; ошибка модели или исчерпанный потолок при кризисе — `texts.CRISIS_FALLBACK` вместо «⚠️ …»:
он уходит как ответ советчика (пометка, ход разговора, запись в дневник), reply на него — снова разговор.
П. 14: первый ответ в любом разговоре по reply (на отклик, разбор, совет, ответ дневника) дополняется один раз
`texts.HEIRS_TALK_NOTICE` (`state.heirs_talk_notice`), в том числе если ответом стал кризисный запасной текст. Защита от петли — та же: ответ только на реплику владельца, один на реплику (`job_key`).
LOG-22 этап 2 (SPEC §5б): reply на сообщение первым — тот же разговор; к ответу на проверку практики добавляется
`memory.HINT_PRACTICE` (снять без упрёка), к первому ответу на вопрос-историю — `memory.HINT_DEEPER`, один раз на вопрос
(`proactive.take_deeper`). Темы по кнопке — `Hints.send_hint(template=…)`, автоподсказки больше нет.
LOG-17 (советчик, этап 3): лёгкий слой получает прошлый ход советчика в этом разговоре (`memory.last_move`) и отдаёт
реакцию на него (веса ходов, глубина: развёрнутый ответ — можно глубже, короткий — отступить), нужду и ход для ответа
(`memory.move_hints(talk=True)`); находка — одна за разговор (`memory.root_had_finding`). Ответ на «Сказать близким»
(`pro_close`) получает `memory.HINT_LETTER`: черновик письма уходит с кнопками `letter:self|save|later:<token>`
(`Jobs.on_letter`); бот письмо никому не отправляет. «В письма близким» — запись дня `source='letter'`
«Письмо <кому>: …» под тем же замком и в очередь на Диск, без отклика и памяти. Ответ на отчёт о портрете
(`pro_portrait`) — `memory.HINT_PORTRAIT_REPLY`.
LOG-65: просьба рассказать о своём периоде («как прошли мои последние недели?», `recap.asked`) — ответ по записям за эти
дни (`Advisor.recap`), откуда бы она ни пришла: текст, reply, голос (`recap_entry`), «Спросить дневник».
LOG-23 (зачем спрашиваю): подсказки собирает `memory.talk_hints`. На стоп-обмене ход с вопросом, глубина и находка
снимаются: конец разговора — одна догадка без вопроса и крючков (`HINT_STOP`), при коротком ответе или смене темы —
тихое закрытие без итогов (`HINT_STOP_QUIET`); в кризисе стопа нет и предложение переходит на следующий обмен; ход
стоп-обмена в `move_sent` не пишется. Разговор про его цель из портрета (`goal` лёгкого слоя, фильтры `goal_hint`) —
`HINT_GOAL`; дата цели в ответе — кнопка «📖 Запись ДД.ММ» и отметка (`Advisor.followup(goal=…)`).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import time
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Awaitable, Callable

from . import alerts, behavior, explain, facts, fmt, helplines, helps, marks, memory, scope, texts, value, warm
from . import advisor as advisor_mod
from . import outbox as outbox_mod
from . import recap as recap_mod
from .gdrive import DriveError
from .budget import MONTHLY_CAP_USD, MONTHS_GEN, BudgetExhausted
from .fmt import Stub
from .persona import OWNER
from .openai_api import ModelQuota, ModelRefused, ModelTimeout, ModelTruncated, ModelUnavailable
from .telegram import buttons

_B = behavior.data("jobs.json")  # LOG-26 этап 11: тексты поведения — в закрытом behavior/

log = logging.getLogger(__name__)

JOBS_KEY = "advisor_jobs"
MAX_RUNNING = 3
DONE_TTL = 120  # с: «✅ Отправила в чат» в приложении
FAILED_TTL = 86400  # с: «Повторить» работает сутки
RECOVER_TIMEOUT = 20  # с: правка заглушек после рестарта; /health не ждёт её
RETRY_PREFIX = "rt"
HEIRS_NOTICE_KEY = "heirs_talk_notice"  # LOG-22, п. 14: когда сказали, что разговоры уйдут близким (один раз)


@dataclass(frozen=True)
class Kind:
    run: Callable[["Jobs", dict, Stub, int | None], Awaitable[None]]
    writes_drive: bool = False  # задача сама пишет в Диск (put_text): только тогда сбой Диска — «Диск не отвечает»


def _d(s: str) -> date:
    return date.fromisoformat(s)


async def _review(jobs: "Jobs", p: dict, stub: Stub, reply_to: int | None) -> None:
    await jobs.advisor.review(_d(p["start"]), _d(p["end"]), reply_to=reply_to, stub=stub)


async def _advice(jobs: "Jobs", p: dict, stub: Stub, reply_to: int | None) -> None:
    await jobs.advisor.advice(reply_to, stub)


async def _ask(jobs: "Jobs", p: dict, stub: Stub, reply_to: int | None) -> None:
    if recap_mod.asked(p["question"], jobs._today()):  # LOG-65: рассказ о периоде поиском по словам не собрать
        return await _followup(jobs, {**p, "context": "", "reply": p["question"]}, stub, reply_to)
    await jobs._save_answer(p, await jobs.advisor.ask(p["question"], reply_to, stub))


async def _followup(jobs: "Jobs", p: dict, stub: Stub, reply_to: int | None) -> None:
    await jobs._save_answer(p, await jobs.talk(p, stub, reply_to))


async def _section(jobs: "Jobs", p: dict, stub: Stub, reply_to: int | None) -> None:
    await jobs.advisor.section(p["n"], _d(p["start"]), _d(p["end"]), p["review"], reply_to, stub)


async def _off(jobs: "Jobs", stub: Stub, reply_to: int | None) -> None:
    """Функции нет в наборе (LOG-26 этапы 4–5: «В этот день», озвучка; темы без автоподсказок) — честный ответ
    без модели."""
    await fmt.deliver_text(jobs.tg, jobs.cfg.owner_id, jobs.t.FEATURE_OFF, stub, reply_to)


async def _topics(jobs: "Jobs", p: dict, stub: Stub, reply_to: int | None) -> None:
    if jobs.hints is None:
        return await _off(jobs, stub, reply_to)
    await jobs.hints.send_hint(template=texts.TOPICS_ON_DEMAND, stub=stub)  # всегда три темы (LOG-20)


async def _removed(jobs: "Jobs", p: dict, stub: Stub, reply_to: int | None) -> None:
    """Старая кнопка «🔊 Озвучить» или «В этот день» (LOG-26 этап 5): функции нет."""
    await _off(jobs, stub, reply_to)


# Ни одно действие не пишет в Диск: put_text есть только в фоновой очереди outbox (файл портрета).
KINDS: dict[str, Kind] = {
    "review": Kind(_review), "tts_review": Kind(_review), "voice": Kind(_removed), "advice": Kind(_advice),
    "ask": Kind(_ask), "followup": Kind(_followup), "section": Kind(_section), "topics": Kind(_topics),
    "onthisday": Kind(_removed),
}
PERIOD_KINDS = {"review", "tts_review"}


# --- чистые функции ------------------------------------------------------------------------

def period_text(start: date, end: date, today: date) -> str:
    """«за неделю / месяц / год» для пресетов приложения (последние 7 / 30 / 365 дней по сегодня),
    иначе даты: «за 1–9 декабря», «за 3 ноября — 9 декабря», «за 3 ноября 2025 — 9 декабря 2026»."""
    days = (end - start).days + 1
    if end == today and days in (7, 30, 365):
        return {7: texts.PERIOD_WEEK, 30: texts.PERIOD_MONTH, 365: texts.PERIOD_YEAR}[days]
    for_ = _B["period.for"]
    if start == end:
        return f"{for_}{start.day} {MONTHS_GEN[start.month - 1]}"
    if start.year != end.year:
        return (f"{for_}{start.day} {MONTHS_GEN[start.month - 1]} {start.year} — "
                f"{end.day} {MONTHS_GEN[end.month - 1]} {end.year}")
    if start.month == end.month:
        return f"{for_}{start.day}–{end.day} {MONTHS_GEN[end.month - 1]}"
    return f"{for_}{start.day} {MONTHS_GEN[start.month - 1]} — {end.day} {MONTHS_GEN[end.month - 1]}"


def job_key(kind: str, params: dict, reply_to: int | None = None) -> str:
    """Ключ дедупликации: тип и период (разбор), номер и период (раздел), вопрос (ask), разбор (voice).

    Совет, темы, «в этот день» — один ключ на тип; продолжение разговора — по id сообщения владельца.
    """
    if kind in PERIOD_KINDS:
        return f"{kind}:{params['start']}:{params['end']}"
    if kind == "section":
        return f"section:{params['n']}:{params['start']}:{params['end']}"
    if kind == "voice":
        return f"voice:{params['rid']}"
    if kind == "ask":
        q = " ".join(str(params["question"]).lower().split())
        return "ask:" + hashlib.sha256(q.encode()).hexdigest()[:16]
    if kind == "followup":
        return f"followup:{reply_to}"
    return kind


def timeout_words(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    one, few, many = _B["minutes"]
    if minutes % 10 == 1 and minutes % 100 != 11:
        word = one
    elif minutes % 10 in (2, 3, 4) and minutes % 100 not in (12, 13, 14):
        word = few
    else:
        word = many
    return f"{minutes} {word}"


def error_text(e: BaseException, writes_drive: bool, budget=None, t=texts) -> tuple[str, bool]:
    """Ошибка задачи → (текст «⚠️ …», можно ли повторить). Текст о Диске — только задачам, пишущим в Диск.
    LOG-26 этап 4: `t` — тексты человека ящика (`texts.view`), у гостя лимит — `budget.exhausted_text`."""
    if isinstance(e, BudgetExhausted):  # повтор не поможет до обновления лимита; совет про ChatGPT — в тексте
        text = budget.exhausted_text(e.spent) if budget is not None else texts.BUDGET_EXHAUSTED.format(
            spent=e.spent, cap=MONTHLY_CAP_USD, reset=_B["reset_first"])
        return texts.JOB_ERR_PREFIX + text, False
    if isinstance(e, memory.Forgotten):  # слова реплики в задаче не остаются: повтор — новым сообщением
        return t.JOB_ERR_FORGOTTEN, False
    if isinstance(e, ModelQuota):  # LOG-51: кабинет отказал по деньгам — запись сохранена, повтор позже
        return t.JOB_ERR_QUOTA, True
    if isinstance(e, ModelRefused):  # Claude отказался (LOG-21): другой запрос может пройти
        return texts.JOB_ERR_PREFIX + t.CLAUDE_REFUSED + " " + t.CLAUDE_REFUSED_HINT, True
    if isinstance(e, ModelUnavailable) and t is not texts:  # гостю — без ключей и кабинетов владельца
        return t.JOB_ERR_OTHER, True
    if isinstance(e, ModelUnavailable) and e.provider == "claude":  # ключ или доступ: повтор не поможет
        return texts.JOB_ERR_PREFIX + alerts.owner_text(e), False
    if isinstance(e, ModelUnavailable):
        return texts.JOB_ERR_PREFIX + texts.ADVISOR_MODEL_UNAVAILABLE.format(model=e.model), False
    if isinstance(e, ModelTimeout):
        return t.JOB_ERR_TIMEOUT.format(minutes=timeout_words(e.seconds)), True
    if isinstance(e, ModelTruncated):
        return t.JOB_ERR_TRUNCATED, True
    if isinstance(e, DriveError) and writes_drive:
        return t.JOB_ERR_DRIVE, True
    return t.JOB_ERR_OTHER, True


def retry_markup(job_id: str) -> dict:
    return buttons([(texts.RETRY_BUTTON, f"{RETRY_PREFIX}:{job_id}")])


def public(job: dict) -> dict:
    """Задача для приложения — без параметров (в них тексты)."""
    return {k: job.get(k) for k in ("id", "kind", "period", "label", "status")}


# --- реестр ---------------------------------------------------------------------------------

class Jobs:
    def __init__(self, cfg, db, tg, advisor, hints=None, clock: Callable[[], float] = time.time,
                 outbox=None, lock: asyncio.Lock | None = None):
        self.cfg = cfg
        self.outbox = outbox  # outbox.Outbox: запись советчика в очередь на Диск (LOG-19); None — без толчка очереди
        # Замок локальной копии дня ящика (`box.build_box`, LOG-19); удаления записи с LOG-40 нет
        self.lock = lock or asyncio.Lock()
        self.db = db
        self.tg = tg
        self.advisor = advisor
        self.hints = hints
        self.clock = clock
        self._tasks: set[asyncio.Task] = set()
        self.persona = getattr(cfg, "persona", None) or OWNER  # LOG-26 этап 4
        self.t = texts.view(self.persona)

    # --- состояние --------------------------------------------------------------------------
    def _load(self) -> dict[str, dict]:
        jobs = self.db.get(JOBS_KEY)
        return jobs if isinstance(jobs, dict) else {}

    def _prune(self, jobs: dict[str, dict], now: float) -> dict[str, dict]:
        def alive(j: dict) -> bool:
            if j.get("status") == "done":
                return now - (j.get("finished") or 0) < DONE_TTL
            if j.get("status") == "failed":
                return now - (j.get("finished") or 0) < FAILED_TTL
            return True

        return {k: j for k, j in jobs.items() if isinstance(j, dict) and alive(j)}

    def _update(self, job_id: str, **fields) -> dict | None:
        jobs = self._load()
        job = jobs.get(job_id)
        if job is None:
            return None
        job.update(fields)
        self.db.set(JOBS_KEY, jobs)
        return job

    def _today(self) -> date:
        return datetime.fromtimestamp(self.clock(), self.cfg.tz).date()

    def running(self) -> list[dict]:
        return [j for j in self._load().values() if j.get("status") == "running"]

    def full(self) -> bool:
        return len(self.running()) >= MAX_RUNNING

    def snapshot(self) -> list[dict]:
        """Задачи для приложения (`info`) без параметров; заодно чистит истёкшие."""
        now = self.clock()
        jobs = self._load()
        kept = self._prune(jobs, now)
        if kept != jobs:
            self.db.set(JOBS_KEY, kept)
        return [public(j) for j in sorted(kept.values(), key=lambda j: j.get("started") or 0)]

    # --- тексты задачи ----------------------------------------------------------------------
    def _texts(self, kind: str, params: dict) -> tuple[str, str]:
        """(заглушка в чате, метка кнопки в приложении)."""
        if kind in PERIOD_KINDS:
            period = period_text(_d(params["start"]), _d(params["end"]), self._today())
            return texts.JOB_STUB_REVIEW.format(period=period), texts.MINIAPP_JOB_REVIEW.format(period=period)
        stub = {"advice": texts.JOB_STUB_ADVICE, "ask": texts.JOB_STUB_ASK, "followup": texts.JOB_STUB_FOLLOWUP,
                "topics": texts.JOB_STUB_TOPICS, "onthisday": texts.JOB_STUB_ONTHISDAY,
                "voice": texts.JOB_STUB_VOICE}.get(kind)
        if kind == "section":
            stub = texts.JOB_STUB_SECTION.format(n=params["n"])
        label = {"advice": texts.MINIAPP_JOB_ADVICE, "ask": texts.MINIAPP_JOB_ASK}.get(kind, stub)
        return stub, label

    # --- запуск -----------------------------------------------------------------------------
    async def start(self, kind: str, params: dict, reply_to: int | None = None, stub_id: int | None = None,
                    period: str = "") -> tuple[str, dict | None]:
        """Запустить задачу. → (`started` | `duplicate` | `full`, задача для приложения или None).

        `stub_id` — сообщение, которое станет заглушкой (повтор правит «⚠️ …» обратно в «⏳ …»).
        `period` — ключ периода для приложения («week», «custom:2026-12-01:2026-12-09»).
        Заглушку шлёт сама задача первым шагом: ответ HTTP и кнопки не ждут Telegram.
        """
        if kind not in KINDS:
            raise ValueError(kind)
        now = self.clock()
        key = job_key(kind, params, reply_to)
        jobs = self._prune(self._load(), now)
        running = [j for j in jobs.values() if j.get("status") == "running"]
        for j in running:
            if j.get("key") == key:
                return "duplicate", public(j)
        if len(running) >= MAX_RUNNING:
            return "full", None
        stub_text, label = self._texts(kind, params)
        job_id = secrets.token_hex(4)
        job = {"id": job_id, "kind": kind, "key": key, "period": period, "label": label, "stub_text": stub_text,
               "params": params, "reply_to": reply_to, "stub": stub_id, "started": now, "status": "running"}
        jobs[job_id] = job
        self.db.set(JOBS_KEY, jobs)  # до create_task и без await после проверки ключа
        task = asyncio.create_task(self._run(job_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return "started", public(job)

    async def _send_stub(self, job: dict) -> int | None:
        try:
            if job.get("stub") is not None:
                await self.tg.edit_message_text(self.cfg.owner_id, job["stub"], job["stub_text"])
                return job["stub"]
            msg = await self.tg.send_message(self.cfg.owner_id, job["stub_text"], reply_to=job.get("reply_to"))
            return msg["message_id"]
        except Exception as e:  # заглушки нет — задача всё равно идёт, ответ придёт новым сообщением
            log.warning("job %s: stub: %s", job["kind"], type(e).__name__)
            return None

    async def _run(self, job_id: str) -> None:
        job = self._load().get(job_id)
        if job is None:
            return
        stub_id = await self._send_stub(job)
        if stub_id is not None:  # LOG-19: reply на «⏳ …» не цитирует заглушку и не запускает отклик
            marks.mark_stub(self.db, [stub_id], job["stub_text"], self.clock())
        job = self._update(job_id, stub=stub_id) or job
        stub = Stub(stub_id)
        memory.watch(self.db)  # LOG-85: стёрли что-то, пока идёт задача, — ответ не уйдёт
        try:
            await KINDS[job["kind"]].run(self, job["params"], stub, job.get("reply_to"))
        except asyncio.CancelledError:
            raise  # остановка процесса: запись остаётся running, recover при старте
        except Exception as e:
            await self._fail(job, stub, e)
            return
        jobs = self._load()
        if job_id in jobs:
            jobs[job_id].update(status="done", finished=self.clock())
            jobs[job_id].pop("params", None)
            self.db.set(JOBS_KEY, jobs)

    async def _fail(self, job: dict, stub: Stub, e: Exception) -> None:
        log.warning("job %s: %s", job["kind"], type(e).__name__)  # только тип: текст может содержать записи
        text, retry = error_text(e, KINDS[job["kind"]].writes_drive, getattr(self.advisor, "budget", None), self.t)
        fields = {"status": "failed", "finished": self.clock(), "retry": retry}
        if not retry:
            fields["params"] = None
        self._update(job["id"], **fields)  # блокировка снимается до отправки: Telegram может висеть
        try:
            await fmt.deliver_text(self.tg, self.cfg.owner_id, text, stub, job.get("reply_to"),
                                   retry_markup(job["id"]) if retry else None)
        except Exception as e2:
            log.warning("job %s: error message: %s", job["kind"], type(e2).__name__)

    # --- разговор по reply (LOG-22) --------------------------------------------------------------
    async def talk(self, p: dict, stub: Stub, reply_to: int | None) -> tuple[list[int], str] | None:
        """Ответ на реплику владельца в разговоре: лёгкий слой → счётчик обменов → сильная модель → п. 14.
        → (id частей, текст) для записи советчика; при кризисе и сбое модели — кризисный текст без модели."""
        adv = self.advisor
        reply = str(p.get("reply") or "")
        crisis = memory.crisis_hint(reply)
        row = self.db.entry(p["entry_id"]) if p.get("entry_id") is not None else None
        talk_to = p.get("talk_to")
        root, n, offer = memory.talk_turn(self.db, talk_to) if talk_to is not None else (None, 1, False)
        # п. 273: просьба о темах — сам «о чём поговорить?» (`topics`) или reply на приглашение `TIP_ASK`; ход лёгкого
        # слоя («только этот ход») ей не нужен — ведёт подсказка `memory.HINT_TOPICS`
        q = marks.quote_for(self.db, talk_to, self.clock()) if talk_to is not None else None
        topics = bool(p.get("topics")) or (q is not None and q.kind == marks.TOPICS_INVITE_KIND)
        # LOG-53: прямая просьба об идеях, совете или темах (`bot.asks_ideas`) — тоже без хода лёгкого слоя: ответ по
        # существу по подсказке `memory.HINT_IDEAS`, записей по теме больше
        ideas = bool(p.get("ideas"))
        # LOG-65: просьба рассказать о своём периоде — ответ по всем записям за эти дни (`Advisor.recap`), без хода
        # лёгкого слоя, конца разговора и подсказок к сообщению первым; важнее просьбы об идеях
        span = None if crisis else recap_mod.asked(reply, self._today(), reply=talk_to is not None)
        if span is not None:
            topics = ideas = offer = False
        # reply на ответ с идеями — продолжение той же просьбы («про Любомира, игры, рыбалку…»): тоже без хода, с
        # подсказкой `HINT_IDEAS_MORE`; дальше по нити — обычный разговор
        more = not ideas and talk_to is not None and marks.is_marked(self.db, marks.IDEAS_MSGS_KEY, talk_to, self.clock())
        info, outside = None, "none"
        blocked = getattr(adv.budget, "blocked", lambda: False)()  # LOG-26 этап 4: лимит гостя — без моделей
        if row is not None and span is None and not topics and not ideas and not more and not blocked and adv.budget.spent() < adv.budget.cap:
            # LOG-17: реакция на прошлый ход этого разговора; находка — одна за разговор
            allow = root is None or not memory.root_had_finding(self.db, root)
            archive = await adv.archive_for(reply, {row["id"]}) if allow else []
            info, _ = await asyncio.gather(memory.triage(adv, [row], mode="talk", context=str(p.get("context") or ""),
                                                         archive=archive, last_move=memory.last_move(self.db, talk_to),
                                                         allow_finding=allow), facts.read(adv, [row]))
            crisis = crisis or bool(info and info["crisis"])
            outside = info["outside"] if info else "none"
        elif (ideas or more or topics and not p.get("topics")) and not crisis and not blocked and adv.budget.spent() < adv.budget.cap:
            # SPEC п. 61: лёгкого слоя здесь нет — короткая отметка
            outside = await memory.screen(adv, reply)
            if outside in (*scope.REFUSED, *scope.ABOUT):
                topics = ideas = more = False
        whole, matter = outside == "whole", outside == "matter"
        about, alone = scope.about(outside if not crisis else None)  # SPEC п. 63: вопрос о самой vetka
        now = self.clock()
        offer = offer and not crisis  # LOG-23 допущение 3: в кризисе стопа нет, предложение — на следующем обмене
        extras, letter = self._proactive_hints(talk_to, n, now) if span is None and not (whole or matter or alone) else ([], None)
        wide = ideas or more or topics
        # SPEC п. 62: рамка ответа. Рассказ о периоде и черновик письма — своей формы; в кризисе рамки нет
        frame = memory.frame(self.db, {"outside": "whole"} if whole else info, reply, now, self.cfg.tz, back=adv.returns() and not wide,
                             asked=wide, short=not extras) if not crisis and span is None and letter is None else value.Frame()
        if crisis:
            helps.cancel(self.db, now)
        offer = offer and not alone  # готовый ответ разговора не заканчивает
        sess = memory.active_session(self.db, now, root=root) if root is not None else None
        history = memory.talk_history(self.db, root, talk_to, now)
        context = str(p.get("context") or "")
        # SPEC п. 79, 87: что vetka обещала за этот ответ, короткая сессия и сколько уже спрашивает подряд
        heavy_vent = bool(info and info.get("need") == "vent" and int(info.get("severity") or 0) >= 2)
        diverted = bool(wide or heavy_vent or value.asks_vent(reply) or (sess is not None and not value.wants_now(reply) and value.interrupts_session(reply)))
        if crisis or frame.still or diverted or (sess is not None and value.closes(reply)):
            if sess is not None:
                memory.session_close(self.db, now)
                sess = None
            owed = ""
        else:
            owed = "" if alone or span is not None or letter is not None else memory.promised(self.db, root, talk_to, context, reply)
            if sess is not None and alone is False and span is None and letter is None and not value.closes(reply):
                owed = memory.session_owed(self.db, sess, now) or owed
        asked = value.asked_run([t for who, t in history if who == "vetka"] + [context])
        if sess is not None:
            asked = max(asked, int(sess.get("asked", 0)))
        delivery_promise = memory.session_owed(self.db, sess, now) if sess is not None else ""
        hints = [] if alone else memory.talk_hints(self.db, info, now, self.cfg.tz, crisis, offer, n, self.persona, root, reply,
                                                   frame, owed, asked, sess=sess, context=context)  # LOG-23 п. 6, 6а, 8
        soft = {}  # LOG-90: тяжёлый разговор, признание, «не знаю почему»
        about_him = explain.Plan(ban="crisis" if crisis else "")  # LOG-91: объяснение о самом человеке
        eids = [p["entry_id"]] if p.get("entry_id") is not None else []
        said_line = explain.answer(self.db, reply, now, talk_to)
        if said_line == "no":
            explain.drop_retry(self.db)
        explain.heard(self.db, reply, now, talk_to)
        if not (crisis or alone or wide or matter and not explain.of_work(info) or span is not None or letter is not None):
            said = warm.asked(self.db, now)
            more_hints, soft = warm.reply_hints(self.db, reply, frame, said, now, self.persona,
                                                 severity=int(info.get("severity") or 0) if info else 0)
            hints += more_hints
            if soft:
                asked = max(asked, said)
            # короткий разговор может идти и в другой нити: объяснение посреди него сбило бы с обещанного
            busy = bool(owed or sess or memory.active_session(self.db, now))
            about_him = explain.plan(self.db, reply, info, frame, now, self.cfg.tz, entries=eids, busy=busy, talk_to=talk_to, said=said_line)
            past = explain.records(self.db, about_him, await adv.own_records(about_him), now) if about_him.mode else ""  # LOG-92
            hints, soft = explain.hints(hints, soft, about_him, self.persona, max(asked, said), bool(owed), past)
            about_him = explain.tip_due(about_him, hints)
            if about_him.mode:
                offer, extras, asked = False, [], max(asked, said)
        explain.note_plan(about_him)
        must_deliver, ask_last, _ = memory.session_plan(sess, context, reply, asked) if owed else (False, False, False)
        if about_him.mode and owed and sess is not None:  # попросил объяснить посреди разговора — объяснение и сразу обещанное
            must_deliver, ask_last = True, False
        enforce_delivery = bool(owed and must_deliver and (sess is not None or value.wants_now(reply) or value.warned_last(context)))
        if about_him.mode and enforce_delivery:
            if any(k == "session_step" for k, _ in hints):
                hints = [h for h in hints if h[0] not in ("session_step", "owed", "session_choice")]
                hints.append(("owed", self.persona.fill(memory.HINT_OWED).replace("{text}", owed)))
                hints.append(("session_choice", self.persona.fill(memory.HINT_SESSION_CHOICE)))
        if enforce_delivery and sess is not None:
            memory.session_force(self.db, sess)
        session_step = bool(owed and sess is not None and not must_deliver and not offer)
        effective_asked = max(asked, value.ASKED_MAX) if enforce_delivery else asked
        if frame.still:  # о потере и рядом с кризисом вглубь не расспрашиваем
            extras = [x for x in extras if x != self.persona.fill(memory.HINT_DEEPER)]
        if wide or extras or matter:  # у просьбы и у ответа на сообщение первой свой состав
            hints = memory.without_tip(hints, self.persona, size=False)
        frame = replace(memory.settle(explain.shape(frame, about_him), hints), about=bool(about))
        keys = {k for k, _ in hints}
        lines = memory.hints_text(hints)
        if info is None and not alone:  # с разбором лёгкого слоя эта подсказка уже в `talk_hints`
            extras += [t for _, t in scope.hints(outside, self.persona)]
        if frame.still:  # рядом с кризисом идей не подбираем: там только отклик
            pass
        elif ideas and not crisis:
            extras.append(self.persona.fill(memory.HINT_IDEAS))
        elif more and not crisis and span is None:
            extras.append(self.persona.fill(memory.HINT_IDEAS_MORE))
        elif topics and not crisis:
            extras.append(memory.topics_hint(self.db, self.persona))
        for extra in extras:  # LOG-22 этап 2: ответ на сообщение первым
            lines = (lines + "\n" if lines else "") + "- " + extra
        finding = info.get("finding") if info and "finding" in keys else None  # на стоп-обмене находка снята
        goal = memory.goal_row(self.db, info) if "goal" in keys else None
        fragments = [] if span is not None else await self._talk_fragments(p, reply, row, ideas or topics or more, now)
        # LOG-65: в недавней записи слова о смерти, а о безопасности после неё ещё не спросили — сначала о ней, на какой
        # бы срок ни просили рассказ; модель не ответила — кризисный текст с телефонами, как при кризисе в самой реплике.
        # Уже спросили — рассказ с одной бережной фразой о той записи
        waiting = [row] if row is not None else []
        if span is not None:
            waiting = recap_mod.pending(self.db, self._today())
            after = "" if waiting else recap_mod.asked_note(self.db, self._today(), self.persona)
            if after:
                lines = (lines + "\n" if lines else "") + "- " + self.persona.fill(after)
        covers = recap_mod.cover(waiting)
        if span is not None and waiting:
            crisis, dark = True, waiting[0]["day"]
            if not span.start.isoformat() <= dark <= span.end.isoformat():  # модель должна видеть ту запись
                span = recap_mod.recent(self._today())
            lines = (lines + "\n" if lines else "") + "- " + self.persona.fill(
                memory.HINT_CRISIS + recap_mod.crisis_note(dark, self._today()))
        delivery_meta, explain_meta = {}, {}
        said = ""  # LOG-90 п. 10: «это должно сохраниться» — готовый ответ, когда запись уже на Диске
        if row is not None and not crisis and span is None and letter is None and warm.kept(self.db, [row], reply):
            if warm.kept(self.db, [row], reply) == "unsent" and self.outbox is not None:
                await self.outbox.wait_sent(row["id"], warm.KEEP_WAIT)
            if warm.kept(self.db, [row], reply) == "saved":
                said = warm.kept_answer(self.db, [row], adv.t)
            else:
                lines = (lines + "\n" if lines else "") + "- " + warm.hint("keep_unsent", self.persona)[1]
        elif not crisis and span is None and letter is None and warm.found("keep", reply):
            lines = (lines + "\n" if lines else "") + "- " + warm.hint("keep_maybe", self.persona)[1]
        try:
            calm = not crisis and not (frame.heavy or frame.still)
            memory_ctx = memory.context_block(self.db, memory.local_day(now, self.cfg.tz), now=now,
                                              topic=f"{reply} {p.get('context') or ''}", calm=calm)
            if said:
                ids, text = await adv.send(fmt.esc(said), reply_to, stub=stub, kind="followup", fixed=True), said
            elif span is not None:
                ids, text = await adv.recap(reply, span, reply_to, stub, memory_ctx, lines,
                                            context=str(p.get("context") or "") if talk_to is not None else "",
                                            entry_id=p.get("entry_id"))
            else:
                ids, text = await adv.followup(p["context"], reply, reply_to, stub, memory_ctx, lines, finding=finding,
                                               root=root, letter=None if crisis else letter, goal=goal,
                                               fragments=fragments, history=history, entry_id=p.get("entry_id"),
                                               check=not crisis, crisis=crisis, frame=frame, about=about, alone=alone,
                                               owed=owed, asked=effective_asked, session_step=session_step,
                                               must_deliver=enforce_delivery, ask_last=ask_last, delivery_meta=delivery_meta,
                                               delivery_promise=delivery_promise, soft=soft, explain_meta=explain_meta)
        except Exception as e:
            if not crisis or isinstance(e, asyncio.CancelledError):
                raise
            log.warning("job followup: crisis fallback after %s", type(e).__name__)
            # Как обычный ответ: пометка советчика (reply на него — снова разговор), ход нити, запись в дневник.
            fallback = helplines.crisis_fallback(self.persona)
            ids = await adv.send(fallback, reply_to, stub=stub, kind="followup", covers=covers, speech=False, fixed=True)
            text, offer = fallback, False
        else:
            memory.hints_sent(self.db, hints, now)
            if ideas and not crisis:
                marks.mark(self.db, marks.IDEAS_MSGS_KEY, ids, now)
            # LOG-23 допущение 2: на стоп-обмене ход — конец разговора, реакция на него веса ходов не меняет
            memory.note_move(self.db, ids, info.get("move") if info and not crisis and not offer and not alone else None, now)
        explain.note_sent(self.db, about_him, ids, text, reply, now, failed=explain_meta.get("failed") is True,
                          given=explain_meta.get("given") is True)
        if root is not None:
            memory.talk_register(self.db, root, n, ids, offer, now)
            memory.talk_log(self.db, root, talk_to, p.get("entry_id"), ids)  # LOG-53: история для следующих ответов
            if not crisis and not alone:
                if sess is not None:
                    delivered = delivery_meta.get("confirmed") is True
                    memory.session_advance(self.db, sess["root"], ids, p.get("entry_id"), text, delivered=delivered, now=now,
                                           expected_last=sess.get("last_msg"))
                elif not owed and not frame.still and not offer and span is None and letter is None and not wide and not about_him.mode and value.owes(text):
                    memory.session_start(self.db, root, ids, p.get("entry_id"), text, now)
            # первое продолжение любого разговора по reply; у гостя наследников нет (LOG-26 этап 4)
            if not self.persona.guest and not self.db.get(HEIRS_NOTICE_KEY):
                self.db.set(HEIRS_NOTICE_KEY, now)  # до отправки: сбой Telegram не даст повтора
                try:
                    await self.tg.send_message(self.cfg.owner_id, texts.HEIRS_TALK_NOTICE)
                except Exception as e2:
                    log.warning("job followup: heirs notice: %s", type(e2).__name__)
        return ids, text

    async def recap_entry(self, row) -> str:
        """LOG-65: голосовая запись без reply оказалась просьбой рассказать о периоде (`echo.Echo.tick`) — тот же
        разговор, что у текста (`bot.Bot._question`). → итог `start`: started | duplicate | full."""
        status, _ = await self.start("followup", {"context": "", "reply": row["text"], "entry_id": row["id"]},
                                     reply_to=row["tg_msg_id"])
        return status

    async def _talk_fragments(self, p: dict, reply: str, row, wide: bool, now: float) -> list[dict]:
        """LOG-53: записи человека по теме реплики для ответа в разговоре — со всего дневника, включая импорт.
        Ищется по реплике, затем по сообщению vetka; на просьбу об идеях или темах (`wide`) ещё по его записям за
        сутки (просьба «собери, предложи» сама темы не называет) и записей больше (`advisor.IDEAS_MAX`)."""
        adv = self.advisor
        context = str(p.get("context") or "")
        queries = [reply, "" if context == memory.TOPICS_SELF_CONTEXT else context]
        exclude = {row["id"]} if row is not None else set()
        if wide:
            queries += [r["text"] for r in self.db.q(
                "SELECT id, text FROM entries WHERE source IN ('tg','wp') AND created >= ? ORDER BY created DESC "
                "LIMIT 3", now - 86400) if r["id"] not in exclude]
        return await adv.related(queries, exclude, advisor_mod.IDEAS_MAX if wide else advisor_mod.RELATED_MAX)

    def _proactive_hints(self, talk_to, n: int, now: float) -> tuple[list[str], str | None]:
        """Подсказки к ответу на сообщение первым (LOG-22 этап 2, SPEC §5б): на проверку практики — без упрёка;
        на вопрос-историю — один вопрос вглубь (первый ответ, один раз на вопрос: `proactive.take_deeper`).
        LOG-17: на «Сказать близким» — `HINT_LETTER` и человек, которому черновик (→ кнопки письма); на отчёт о
        портрете — `HINT_PORTRAIT_REPLY`. → (подсказки, человек для письма или None)."""
        from .proactive import close_person, take_deeper, tip_asked  # поздний импорт: proactive импортирует echo и memory

        q = marks.quote_for(self.db, talk_to, now) if talk_to is not None else None
        if q is None:
            return [], None
        fill = self.persona.fill
        if q.kind == "pro_practice":
            return [fill(memory.HINT_PRACTICE)], None
        if q.kind == "pro_story" and n == 1 and take_deeper(self.db, now):
            return [fill(memory.HINT_DEEPER)], None
        if q.kind == "pro_close":
            person = close_person(self.db, talk_to) or texts.LETTER_WHO_DEFAULT
            return [fill(memory.HINT_LETTER).format(who=person)], person
        if q.kind == "pro_portrait":
            return [fill(memory.HINT_PORTRAIT_REPLY)], None
        if q.kind == "pro_tip" or tip_asked(self.db, talk_to):  # «пригодилось ли» и «Не так»
            return [fill(memory.HINT_TIP_REPLY)], None
        if q.kind == "not_so":
            return [fill(memory.HINT_NOT_SO)], None
        return [], None

    # --- письмо близким (LOG-17 п. 10, 11) ---------------------------------------------------------
    async def on_letter(self, rest: str) -> str:
        """Кнопки под черновиком (`bot.callbacks["letter"]`): ответ дописывается в сообщение, кнопки снимает бот.
        `self`/`later` — только отметка человеку (следующее «Сказать близким» ему — через 2 недели); `save` — запись
        дня «Письмо <кому>: …» (`source='letter'`) и очередь на Диск, без отклика и памяти. Бот никому не пишет."""
        action, _, token = rest.partition(":")
        if action not in ("self", "save", "later"):
            return ""
        letter = memory.take_letter(self.db, token)
        if letter is None:
            return texts.LETTER_GONE
        now = self.clock()
        if letter.get("person"):
            memory.mark_close_person(self.db, str(letter["person"]), now)
        if action == "self":
            return self.t.LETTER_SELF_DONE
        if action == "later":
            return texts.LETTER_LATER_DONE
        async with self.lock:
            self._save_letter_locked(letter, now)
        return texts.LETTER_SAVE_DONE

    def _save_letter_locked(self, letter: dict, now: float) -> int:
        when = datetime.fromtimestamp(now, self.cfg.tz)
        text = texts.LETTER_PREFIX.format(who=letter.get("who") or texts.LETTER_WHO_DEFAULT) + "\n" + \
            str(letter.get("text") or "").strip()
        with self.db.tx():
            eid = self.db.add_entry(source="letter", day=when.strftime("%Y-%m-%d"), time=when.strftime("%H:%M"),
                                    text=text, quiet=1, ack_state="none", created=now)
            if self.outbox is not None:
                self.outbox.enqueue_entry(eid, [])
            else:
                outbox_mod.enqueue_entry(self.db, eid, [])
        return eid

    # --- ответ советчика в дневник (LOG-19) ------------------------------------------------------
    async def _save_answer(self, params: dict, answer: tuple[list[int], str] | None) -> int | None:
        """Ответ на реплику владельца → запись советчика. Один раз на реплику; без реплики — ничего. → id записи.

        Под замком локальной копии дня (`self.lock`)."""
        entry_id = params.get("entry_id")
        if entry_id is None or params.get("saved") or not answer:
            return None
        ids, text = answer
        if not text.strip():
            return None
        async with self.lock:
            return self._save_answer_locked(params, entry_id, ids, text)

    def _save_answer_locked(self, params: dict, entry_id: int, ids: list[int], text: str) -> int | None:
        replica = self.db.entry(entry_id)
        if replica is None:  # реплику удалили, пока советчик думал
            return None
        with self.db.tx():
            eid = self.db.add_entry(source="advisor", day=replica["day"], time=replica["time"], text=text.strip(),
                                    quiet=1, ack_state="none", created=self.clock())
            if self.outbox is not None:
                self.outbox.enqueue_entry(eid, [])
            else:
                outbox_mod.enqueue_entry(self.db, eid, [])
            marks.link_entry(self.db, ids, eid)
            jobs = self._load()
            for job in jobs.values():  # флаг — в параметрах задачи этой реплики: их возьмёт «Повторить»
                if isinstance(job.get("params"), dict) and job["params"].get("entry_id") == entry_id:
                    job["params"]["saved"] = True
            self.db.set(JOBS_KEY, jobs)
        params["saved"] = True
        return eid

    # --- «Повторить» --------------------------------------------------------------------------
    async def retry(self, job_id: str, message_id: int | None) -> str:
        """Кнопка «🔁 Повторить» под «⚠️ …»: та же задача с теми же параметрами, сообщение ошибки — новая заглушка."""
        now = self.clock()
        jobs = self._prune(self._load(), now)
        job = jobs.get(job_id)
        if job is None or job.get("status") != "failed" or not job.get("retry") or job.get("params") is None:
            return self.t.JOB_RETRY_GONE
        status, _ = await self.start(job["kind"], job["params"], job.get("reply_to"), message_id,
                                     job.get("period") or "")
        if status == "started":
            jobs = self._load()
            jobs.pop(job_id, None)
            self.db.set(JOBS_KEY, jobs)
            return texts.JOB_RETRY_STARTED
        if status == "duplicate":
            return texts.JOB_DUPLICATE_REVIEW if job["kind"] in PERIOD_KINDS else texts.JOB_DUPLICATE
        return self.t.JOB_FULL

    # --- рестарт --------------------------------------------------------------------------------
    def interrupt(self) -> list[dict]:
        """При старте процесса: задачи `running` прошлого процесса → `failed` (блокировка снята сразу).

        LOG-19: задача, чей ответ уже доставлен и записан в дневник (`params.saved`), — `done`: заглушку не
        трогаем, иначе «Повторить» сгенерировал бы второй ответ и отвязал первый от записи."""
        now = self.clock()
        jobs = self._prune(self._load(), now)
        stale = []
        for j in jobs.values():
            if j.get("status") != "running":
                continue
            if isinstance(j.get("params"), dict) and j["params"].get("saved"):
                j.update(status="done", finished=now)
                j.pop("params", None)
                continue
            j.update(status="failed", finished=now, retry=j.get("params") is not None)
            stale.append(j)
        self.db.set(JOBS_KEY, jobs)
        return stale

    async def recover(self, stale: list[dict]) -> None:
        """Заглушки прерванных задач → «⚠️ Прервалось» с «Повторить». Фоном после web.start, не дольше 20 с."""
        async def edit_all() -> None:
            for j in stale:
                if j.get("stub") is None:
                    continue
                try:
                    await self.tg.edit_message_text(self.cfg.owner_id, j["stub"], texts.JOB_INTERRUPTED,
                                                    reply_markup=retry_markup(j["id"]) if j.get("retry") else None)
                except Exception as e:
                    log.warning("jobs: recover %s: %s", j["kind"], type(e).__name__)

        try:
            await asyncio.wait_for(edit_all(), RECOVER_TIMEOUT)
        except TimeoutError:
            log.warning("jobs: recover timed out")

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
