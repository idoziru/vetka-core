"""Советчик на сервере (SPEC §5б): разбор, совет, вопрос к дневнику, продолжение разговора; потолок $15.

Сервер сам вызывает модель — Claude (`claude_api`, есть ANTHROPIC_API_KEY, LOG-21) или OpenAI (Responses API) —
по серверной инструкции из кода (LOG-26 этап 0: `texts.SERVER_INSTRUCTION` для разбора, совета, вопроса и пункта
разбора, `texts.SHORT_INSTRUCTION` для отклика, разговора и сообщений первым) и приписке `SERVER_RULES` — правилам
ответа в Telegram. Файлы на Диске сервер не читает (LOG-40: файл «Инструкция советчика» больше не выкладывается).
LOG-26 этап 5 (решение 12.12, LOG-25 п. 2): озвучки, «В этот день» и поиска по смыслу нет ни у кого — фрагменты
архива ищутся только по словам (`search.Search.words`).
LOG-53: разговор и находки ищут по теме — `search.Search.related` (любое слово, формы, родные), записи самого человека
включая импорт старого дневника (`related`, `archive_for`); разговор видит ещё до 10 последних реплик нити.
Ответ — HTML для Telegram (`fmt`), приходит владельцу в чат новыми сообщениями, после чего заглушка
«⏳ …» задачи удаляется (`fmt.Stub`, `fmt.deliver_html`). Запускает действия реестр задач `jobs.Jobs`
(заглушка, защита от повтора, ошибки с «Повторить»); здесь — только сами действия.

Что хранится (SPEC §5): 5 последних серверных разборов — таблица `reviews` (для «Последних разборов»
и «Напомнить о шаге»; вытеснение удаляет). Тексты всех ответов (`send(kind=…)`) 30 дней лежат
в `bot_msgs` (LOG-19, `marks.remember`): только для цитаты в записи, если владелец ответит. Ответ на reply
владельца (`ask` из приглашения, `followup`) возвращает свой текст: `jobs` сохраняет его в дневник записью
советчика. Остальное в дневник само не пишется. В `state.advisor_msgs` — id сообщений советчика (30 дней): reply на них — вопрос советчику;
в `state.ask_invites` — id приглашений «Спросить дневник» (30 дней): reply на них — новый вопрос дневнику;
в `state.echo_msgs` — id откликов (30 дней, LOG-18): reply на них — запись без нового отклика и, с LOG-22, разговор.
Подписи внизу (LOG-18, `texts.CAPTION_*`): что даст ответ на сообщение. Бот дописывает их только при отправке
(`send(caption=…)`), после `add_review` и `markup_for`: в `reviews`, «Последние разборы» и `bot_msgs`
они не попадают.
Под разбором (`review_markup`): кнопки разделов «N · подпись» по блоку «Поговорить подробнее:»
(`fmt.count_sections`, `fmt.section_labels`), «✍️ Ответить в дневник» (`dia:<rid>`, LOG-19: цитата — этот разбор),
«⏰ Напомнить о шаге».
Нажатие раздела (`bot._section`) запускает `section`: период — в `callback_data`, текст — из нажатого сообщения.

Отклик на новую запись (LOG-16, `echo`): тексты свежих записей пачки, reply на последнюю; когда и молчать
ли — решает `echo.Echo` (с LOG-22 — по лёгкому слою `memory.triage`). Отклик не в `advisor_msgs` (LOG-18),
но reply на него с LOG-22 — тоже разговор с советчиком (`followup`). Голос советчика (LOG-22) — блоки
`texts.VOICE_RULES`, `DEEPER_RULES`, `PRACTICES_RULES`, `CRISIS_RULES`, по одному разу в каждой серверной инструкции. Память (`memory.context_block`) и подсказки сервера приходят в тело задания отклика и разговора.
Таймаут модели (`timeout_for`): 120 с для периодов до 31 дня и прочих действий, 300 с — для квартала и года.
Траты идут через `budget.Budget` (потолок $15, резерв до вызова, списание по `usage` после). Каждый вызов модели
(`call`) пишет строку расхода в таблицу `usage` (LOG-26, `usage.spend`): задача, модель, токены, $, мс, статус.
Кэш (`cache_control`, только Claude) — у задач `CACHED_TASKS` и у проверки (`value.check`), и лежит в нём только общее начало
инструкции, одинаковое у всех людей (`persona.shared`, LOG-85). Раздел о человеке, его записи и память — после границы кэша.
Пометки id сообщений (`state.advisor_msgs`, `state.ask_invites`, `state.echo_msgs`) — `marks.py`.
Модели, тарифы и HTTP-вызовы OpenAI — в `openai_api.py` (OpenAI поменяет цены — поправить `openai_api.PRICES`),
Claude — в `claude_api.py`. Какие модели, effort и лимиты брать, решает `models` (`OPENAI_MODELS` или
`claude_api.MODELS`). Отказ и обрезка ответа Claude (`raise_for_stop`) проверяются после списания цены.
LOG-52: `limit_back` — один общий ответ на всё, что человек написал текстом, пока лимит ответов был закончен
(`limits.GuestLimit.back`, `back_early`): шапка из шаблона и ответ модели, 1 ответ.
LOG-51 (решения владельца 14.12): ответ vetka — сообщение, на которое ушли деньги ИИ. Задачи `ANSWER_TASKS` (итоги,
совет, ответ дневнику, разговор, пункт итогов, отклик, сообщение первым от модели) после доставки списывают ответы с
лимита человека (`charge` → `GuestBudget.charge_answers`): итоги — по длине периода (`limits.review_weight`: 1, 3 или
10), остальное — 1. Стоимость вызова, давшего ответ (`paid`), идёт вместе с ними в ведомость промокодов. «Ничего не
нашла», лёгкий слой, план, «что я заметила» после импорта (`import_notice`) и расшифровка ответов не тратят; тексты
без модели — тоже. Сообщение первым списывает `proactive.py` после отправки текста модели.
LOG-65: `recap` — ответ на просьбу рассказать о своём периоде: записи человека за эти дни целиком, а не найденные по
словам (`recap.py`); в тексте обязан быть ответ, иначе одна попытка переписать.
Сообщения первым (LOG-22 этап 2, `proactive.py`): задания `TASKS["proactive_*"]` и общие правила `PROACTIVE_CORE` (у тех, что обязаны что-то дать, — ещё `PROACTIVE_RULES`)
(повода нет — ровно `SKIP`), текст — `compose_proactive` на сильной модели.
LOG-17 (советчик, этап 3): отклик, реплика и сообщение первым пишут ровно тот ход, который назвал сервер по разбору
лёгкого слоя (`memory.move_hints`, `memory.plan_hint`); совет — и без просьбы, по одному, кроме тяжёлых дней (LOG-58, `helps`). Фрагменты архива
для находки — `archive_for` (записи владельца старше 7 дней); цитату находки сервер вставляет сам по метке
`{{FINDING}}` (`memory.insert_finding`). Черновик письма близким в разговоре (`followup(letter=…)`) сервер вырезает
между строками «---» и шлёт с кнопками [Отправлю сам] [В письма близким] [Не сейчас] (`letter:<действие>:<token>`).
"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta
from typing import Awaitable, Callable

import re
import secrets

from . import card, diary, explain, fmt, helplines, helps, memory, scope, texts, value, warm
from . import recap as recap_mod
from . import usage as usage_mod
from .budget import Budget, BudgetExhausted
from .fmt import Stub
from .marks import mark_echo, mark_sent, remember
from .persona import OWNER, shared
from .openai_api import LIGHT_MODEL, STRONG_MODEL, AdvisorError, Models, cost, estimate, raise_for_stop
from .telegram import buttons

# совместимость: имена, переехавшие в openai_api, budget и marks, по-прежнему доступны как advisor.*
# (тесты, внешние скрипты); в коде проекта импортировать из новых модулей
from .budget import MONTHLY_CAP_USD, MONTHS_GEN, SPEND_KEY, month_key, reset_date  # noqa: E402,F401
from .marks import (  # noqa: E402,F401
    ADVISOR_MSGS_KEY, ADVISOR_MSGS_TTL, ASK_INVITES_KEY, is_advisor_msg, is_invite, mark_invite)
from .openai_api import MODEL_TIMEOUT, PRICES, ModelUnavailable, respond  # noqa: E402,F401
from . import behavior

_B = behavior.data("advisor.json")  # LOG-26 этап 11: тексты поведения — в закрытом behavior/

log = logging.getLogger(__name__)

MAX_CONTEXT_CHARS = 120_000  # записей в один вызов: бюджет и память
CONTEXT_REPLY_CHARS = 8000  # текст сообщения советчика, на которое ответили
SECTION_CONTEXT_CHARS = 60_000  # записей для ответа по разделу: каждое нажатие — отдельный платный вызов
RECAP_CONTEXT_CHARS = 60_000  # LOG-65: записей для рассказа о периоде: он стоит 1 ответ при любой длине
SECTION_PREFIX = "sec"  # callback_data кнопок разделов: sec:<N>:<YYYYMMDD>:<YYYYMMDD>
HITS_WORDS = 10
TIMEOUT_SHORT = 120  # с: ответ модели для периодов до месяца включительно и для прочих действий
TIMEOUT_LONG = 300  # с: квартал, год, свой период длиннее 31 дня
SHORT_PERIOD_DAYS = 31
ECHO_CONTEXT_CHARS = 12_000  # текстов записей в отклике (LOG-16): длинные укорачиваются поровну, ни одна не выпадает
ARCHIVE_MIN_AGE = 7 * 86400  # LOG-17: находки — из записей не моложе недели
ARCHIVE_QUERY_CHARS = 2000  # запрос поиска по словам для архива
# LOG-53: записи по теме разговора (`related`) — во всех ответах разговора; на просьбу об идеях — больше
OWN_SOURCES = ("tg", "wp", "import")  # слова самого человека; импорт старого дневника — тоже (LOG-39)
RELATED_MAX = 6
IDEAS_MAX = 8
RELATED_CHARS = 600
OPENINGS = 4  # LOG-58: сколько последних ответов смотреть, чтобы не начать так же, и сколько слов каждого
OPENING_WORDS = 4
SAID, SAID_CHARS, SAID_FOR = 3, 300, 7 * 86400  # последние ответы целиком — чтобы не повторить причину и предложение
CLOSED_SCAN, CLOSED_MAX, CLOSED_CHARS = 2000, 2, 160  # о том, что закончилось: сколько записей смотреть и сколько приложить
RELATED_MIN_AGE = 86400  # записи моложе суток — это сам разговор и сегодняшний день, они и так в запросе
LIMIT_BACK_MAX = 8  # LOG-52: общий ответ на накопленное — до 8 последних записей по `RELATED_CHARS` знаков
HISTORY_CHARS = 1500  # одна реплика истории разговора
LETTER_PREFIX = "letter"  # callback_data кнопок черновика письма: letter:<self|save|later>:<token>
LETTER_RE = re.compile(r"^\s*-{3,}\s*$\n(.*?)\n^\s*-{3,}\s*$", re.M | re.S)

# Промпты модели (не владельцу): приписка к серверной инструкции и задания.
# LOG-26 этап 0: блоков голоса здесь больше нет — они по одному разу в `texts.SERVER_INSTRUCTION` и `SHORT_INSTRUCTION`.
SERVER_RULES = behavior.text("advisor/SERVER_RULES.md")

TASKS = _B["TASKS"]
# Сообщения первым (LOG-22 этап 2, proactive.py): общее правило и задания по поводам. Ответ ровно SKIP — повода нет.
SKIP = "SKIP"
# LOG-23 п. 4–6б: причина в сообщениях первым — половиной фразы и не каждый раз (event); у вопроса-истории —
# источник из строки «Источник» (`proactive._story_body`), до 300 знаков; нить возврата — SKIP, пока условие не наступило.
PROACTIVE_CORE = _B["PROACTIVE_CORE"]  # LOG-81: общее для всех сообщений первой
PROACTIVE_RULES = PROACTIVE_CORE + _B["PROACTIVE_GIVES"] + _B["PROACTIVE_TIP"]  # … и что обязано дать сообщение по его записям
TASKS.update({
    "proactive_event": (_B["TASKS.update.proactive_event"] + memory.RETURN_THREAD + _B["TASKS.update.proactive_event.2"] + PROACTIVE_CORE),
    "proactive_story": (_B["TASKS.update.proactive_story"]
                        + PROACTIVE_CORE),
    "proactive_chapter": (_B["TASKS.update.proactive_chapter"]
                          + PROACTIVE_CORE),
    # LOG-17 (советчик, этап 3). Метка {{{{FINDING}}}} после .format() — {{FINDING}} (memory.FINDING_MARK)
    "proactive_finding": (_B["TASKS.update.proactive_finding"] + PROACTIVE_RULES),
    "proactive_close": (_B["TASKS.update.proactive_close"] + PROACTIVE_CORE),
    "proactive_portrait": (_B["TASKS.update.proactive_portrait"] + PROACTIVE_CORE),
    # LOG-58: первый вечер, то, что занимает сейчас, письмо недели, взгляд со стороны
    **{f"proactive_{k}": _B[f"TASKS.update.proactive_{k}"] + PROACTIVE_RULES
       for k in ("first", "now", "insight", "back")},
    "proactive_week1": _B["TASKS.update.proactive_week1"] + PROACTIVE_CORE + _B["PROACTIVE_TIP"],
    "proactive_week3": _B["TASKS.update.proactive_week3"] + PROACTIVE_CORE + _B["PROACTIVE_TIP"],  # LOG-89: письмо на 21-й день
    # LOG-75: продолжение трудного разговора, последнее перед молчанием, давняя спокойная история
    "proactive_care": _B["TASKS.update.proactive_care"] + PROACTIVE_CORE + _B["PROACTIVE_CARE"],
    **{f"proactive_{k}": _B[f"TASKS.update.proactive_{k}"] + PROACTIVE_CORE for k in ("last", "past", "line")},
    # LOG-39: «что я заметила» после импорта старого дневника — одно сообщение на импорт
    "import_notice": _B["TASKS.update.import_notice"],
})
PROACTIVE_TASKS = tuple(k for k in TASKS if k.startswith("proactive_"))
# LOG-26 этап 0: короткая инструкция (`texts.SHORT_INSTRUCTION`) — отклику, разговору и сообщениям первым;
# остальным задачам — `texts.SERVER_INSTRUCTION`.
SHORT_TASKS = frozenset({"echo", "followup", "recap", "limit_back", *PROACTIVE_TASKS})
# LOG-51: задачи, чей доставленный текст — ответ vetka (тратит ответы); `import_notice` — нет (импорт бесплатный);
# LOG-52: `limit_back` — общий ответ на накопленное, пока лимит был закончен (1 ответ)
ANSWER_TASKS = frozenset({"echo", "followup", "recap", "ask", "advice", "review", "section", "limit_back", *PROACTIVE_TASKS})
# LOG-85: общее начало в кэше — у всех задач с короткой инструкцией (его держат тёплым все люди вместе) и у пункта разбора
CACHED_TASKS = SHORT_TASKS | {"section"}
EFFORT = {"review": "medium", "advice": "low", "ask": "low", "followup": "low", "section": "low", "echo": "low",
          **{k: "low" for k in PROACTIVE_TASKS}}
MAX_OUTPUT = {"review": 12000, "advice": 3000, "ask": 5000, "followup": 4000, "section": 5000, "echo": 2000,
              **{k: 2000 for k in PROACTIVE_TASKS}, "proactive_chapter": 4000, "proactive_week1": 3000,
              "proactive_week3": 3000}
EFFORT["import_notice"], MAX_OUTPUT["import_notice"] = "low", 2000  # LOG-39
EFFORT["limit_back"], MAX_OUTPUT["limit_back"] = "low", 3000  # LOG-52
EFFORT["recap"], MAX_OUTPUT["recap"] = "medium", 5000  # LOG-65

LIGHT_MAX_OUTPUT = 1500
OPENAI_MODELS = Models("openai", STRONG_MODEL, LIGHT_MODEL, EFFORT, MAX_OUTPUT, "low", LIGHT_MAX_OUTPUT)


# --- контекст --------------------------------------------------------------------------

def fit_days(rows: list[tuple[str, str]], max_chars: int = MAX_CONTEXT_CHARS) -> tuple[str, bool]:
    """Дни → текст для модели не длиннее max_chars. Длинный период: каждый день урезается поровну. (текст, урезано?)"""
    days = [(d, t.strip()) for d, t in rows]
    head = sum(len(f"# {d}\n\n") + 2 for d, _ in days)
    room = max(max_chars - head, 0)
    total = sum(len(t) for _, t in days)
    cut = total > room
    if cut:
        lo, hi = 0, max((len(t) for _, t in days), default=0)
        while lo < hi:  # наибольшая доля на день, при которой всё влезает
            mid = (lo + hi + 1) // 2
            if sum(min(len(t), mid + 1) for _, t in days) <= room:
                lo = mid
            else:
                hi = mid - 1
        days = [(d, t if len(t) <= lo else t[:lo] + "…") for d, t in days]
    return "\n\n".join(f"# {d}\n\n{t}" for d, t in days), cut


def fit_texts(texts_: list[str], limit: int = ECHO_CONTEXT_CHARS) -> list[str]:
    """Тексты пачки → не длиннее limit в сумме, ни один не выброшен. Общий предел c («заполнение водой»):
    короткие тексты целиком, длинные — первые c знаков и «…»."""
    if sum(len(t) for t in texts_) <= limit:
        return list(texts_)
    lo, hi = 0, max(len(t) for t in texts_)
    while lo < hi:  # наибольший c, при котором всё влезает (обрезанный текст — c знаков плюс «…»)
        mid = (lo + hi + 1) // 2
        if sum(len(t) if len(t) <= mid else mid + 1 for t in texts_) <= limit:
            lo = mid
        else:
            hi = mid - 1
    return [t if len(t) <= lo else t[:lo].rstrip() + "…" for t in texts_]


def format_hits(hits: list[dict], max_chars: int = MAX_CONTEXT_CHARS) -> str:
    out, used, seen = [], 0, set()
    for h in hits:
        key = (h.get("day"), h.get("time"), h.get("text"))
        if key in seen:
            continue
        seen.add(key)
        part = f"{h.get('day')} {h.get('time') or ''}".strip() + f"\n{h.get('text')}"
        if used + len(part) > max_chars:
            break
        out.append(part)
        used += len(part) + 2
    return "\n\n".join(out)


def _join(hints: str, fix: str) -> str:
    """Подсказки сервера и (LOG-58) указание второй попытки после проверки пользы."""
    return "\n".join(x for x in (hints, f"- {fix}" if fix else "") if x)


def _tagged(html: str, tip: tuple[str, str] | None) -> str:
    return html + ("\n{{TIP|" + tip[0] + "|" + tip[1] + "}}" if tip else "")


def timeout_for(start: date, end: date) -> int:
    """Таймаут модели по длине периода: до 31 дня включительно — 120 с, длиннее — 300 с."""
    return TIMEOUT_SHORT if (end - start).days + 1 <= SHORT_PERIOD_DAYS else TIMEOUT_LONG


def plain_text(html: str) -> str:
    """Ответ модели → обычный текст для цитаты и записи советчика (LOG-19): без тегов и без подписи бота."""
    return fmt.strip_tags(fmt.sanitize(html)).strip()


# --- кнопки под разбором -------------------------------------------------------------------

def review_markup(n: int, labels: list[str], start: date, end: date, rid: int | None, has_step: bool) -> dict:
    """Кнопки под разбором (LOG-15): разделы «N · подпись» по 2 в ряд, «✍️ Ответить в дневник»
    и «⏰ Напомнить о шаге» (только у сохранённого разбора). «🔊 Озвучить» нет с LOG-26 этапа 5.

    callback_data: `sec:N:YYYYMMDD:YYYYMMDD` (≤ 23 байт), `dia:<rid>` (`dia` без сохранённого разбора; LOG-19:
    по rid «Ответить в дневник» цитирует сам разбор), `stp:<rid>` — всё ≤ 64 байт.
    """
    period = f"{start:%Y%m%d}:{end:%Y%m%d}"
    secs = [(f"{i} · {labels[i - 1]}" if i <= len(labels) and labels[i - 1] else str(i),
             f"{SECTION_PREFIX}:{i}:{period}") for i in range(1, n + 1)]
    rows = [secs[i:i + 2] for i in range(0, len(secs), 2)]
    rows.append([(texts.DIARY_BUTTON, "dia" if rid is None else f"dia:{rid}")])
    if rid is not None and has_step:
        rows.append([(texts.STEP_BUTTON, f"stp:{rid}")])
    return buttons(*rows)


def markup_for(html: str, start: date, end: date, rid: int | None) -> dict:
    """Кнопки под разбором по его тексту: разделы, подписи из «Поговорить подробнее:», шаг."""
    n = fmt.count_sections(html)
    return review_markup(n, fmt.section_labels(html, n), start, end, rid, fmt.step_line(html) is not None)


def parse_section(rest: str) -> tuple[int, date, date] | None:
    """«N:YYYYMMDD:YYYYMMDD» (callback_data без префикса) → (N, начало, конец). Мусор — None."""
    try:
        n, start, end = rest.split(":")
        num = int(n)
        d1, d2 = datetime.strptime(start, "%Y%m%d").date(), datetime.strptime(end, "%Y%m%d").date()
    except ValueError:
        return None
    return (num, d1, d2) if 1 <= num <= fmt.MAX_SECTIONS and d1 <= d2 else None


# --- советчик ----------------------------------------------------------------------------

Model = Callable[..., Awaitable[tuple[str, dict | None]]]  # (model, instructions, input, max_output, effort, timeout=)


class Advisor:
    """Действия советчика. Запуск, заглушка и ошибки — `jobs.Jobs`; здесь исключения пробрасываются."""

    def __init__(self, cfg, db, tg, idx, budget: Budget, model: Model, clock: Callable[[], float] = time.time,
                 models: Models = OPENAI_MODELS):
        self.cfg = cfg
        self.db = db
        self.tg = tg
        self.idx = idx
        self.budget = budget
        self.model = model  # (model, instructions, input, max_output, effort) -> (text, usage)
        self.clock = clock
        self.models = models  # модели, effort и лимиты поставщика (LOG-21)
        # LOG-26 этап 4: человек ящика — шаблоны заданий через `persona.fill`, видимые строки через `t`
        self.persona = getattr(cfg, "persona", None) or OWNER
        self.t = texts.view(self.persona)
        # включена ли у человека передача близким; спрашивается заново при каждом обращении (`box`: `control.heirs_ready`)
        self.heirs: Callable[[], bool] = lambda: False
        # может ли vetka сейчас вернуться к предложенному в сообщении дня (`box`: `proactive.can_return`); не может — и не обещает
        self.returns: Callable[[], bool] = lambda: False
        self.build_instructions()

    def build_instructions(self) -> None:
        self._instr = {(short, on): self.system_for("echo" if short else "review", self.persona, on)
                       for short in (True, False) for on in (True, False)}

    # --- отправка ------------------------------------------------------------------------
    async def plain(self, text: str, reply_to: int | None = None, stub: Stub | None = None) -> None:
        """Обычный текст владельцу новым сообщением; заглушку, если она ещё не занята, затем удалить."""
        try:
            await fmt.deliver_text(self.tg, self.cfg.owner_id, text, stub, reply_to)
        except Exception as e:
            log.warning("advisor: owner message: %s", type(e).__name__)

    async def send(self, html: str, reply_to: int | None = None, reply_markup: dict | None = None,
                   stub: Stub | None = None, caption: str | None = None, mark: bool = True,
                   kind: str | None = None, covers: list[tuple[int, int, str]] | None = None, speech: bool = True,
                   fixed: bool = False) -> list[int]:
        """Ответ советчика владельцу (HTML, нарезка, новыми сообщениями, заглушка затем удаляется) и пометка id
        всех сообщений ответа: reply на любую часть — продолжение разговора с советчиком.

        `caption` — подпись бота внизу (LOG-18): курсивом через пустую строку, в последнем куске над кнопками.
        `mark=False` — без пометки в `advisor_msgs` (отклик помечается своим ключом, `echo`).
        `kind` — вид для цитаты (LOG-19): текст без подписи 30 дней в `bot_msgs` (`plain_text`).
        `covers` — записи, на которые отвечает сообщение (`recap.cover`): дошло целиком и в нём вопрос о безопасности с
        телефонами — после этих записей vetka о ней больше не спрашивает (LOG-65).
        `fixed` — готовый текст без памяти: уходит, даже если человек успел что-то стереть. Остальное — нет (`memory.Forgotten`, LOG-85).
        `speech=False` — кризисный текст и черновик письма: двоеточия в них не трогаем (SPEC п. 83)."""
        html = helps.take(html)[0]  # LOG-58: служебная метка совета человеку не уходит никогда
        if not self.heirs():  # последняя страховка: передача выключена — ни слова о близких как читателях
            html = value.without_readers(html)
            if not plain_text(html):
                raise AdvisorError("empty")
        if speech:
            html = fmt.without_colons(html)
        if not fixed:
            memory.still(self.db)
        ids = await fmt.deliver_html(self.tg, self.cfg.owner_id, fmt.html_caption(html, caption), stub,
                                     reply_to, reply_markup)
        now = self.clock()
        if mark:
            mark_sent(self.db, ids, now)
        if kind:
            remember(self.db, ids, kind, plain_text(html) if fixed or not memory.changed(self.db) else "", now, now)
        if covers and recap_mod.asks_safety(plain_text(html), self.persona):
            recap_mod.mark(self.db, covers)
        return ids

    # --- модель --------------------------------------------------------------------------
    @staticmethod
    def template(task: str, heirs: bool = False) -> str:
        """Инструкция задачи без человека: короткая или разбора, с правилами ответа в Telegram. `heirs` — вид правил для тех, кто
        передаёт дневник близким: тоже одинаковый у всех них."""
        return texts.for_heirs((texts.SHORT_INSTRUCTION if task in SHORT_TASKS else texts.SERVER_INSTRUCTION).rstrip()
                               + "\n" + SERVER_RULES, heirs)

    @staticmethod
    def system_for(task: str, persona=OWNER, heirs: bool = False) -> str:
        """Инструкция задачи для человека: гостю — общие правила (`persona.shared`) и раздел о нём; владельцу — шаблон как есть."""
        return persona.instruct(Advisor.template(task, heirs))

    def _system(self, task: str) -> str:
        """Серверная инструкция из кода + `SERVER_RULES` (LOG-26 этап 0): короткая — отклику, разговору и сообщениям
        первым (`SHORT_TASKS`), иначе — инструкция разбора без инструментов. Собрана один раз (`build_instructions`)."""
        return self._instr[task in SHORT_TASKS, self.heirs()]

    async def call(self, model: str, instructions: str, text: str, max_output: int, effort: str,
                   timeout: float = TIMEOUT_SHORT, output_format: dict | None = None, task: str = "other",
                   common: str = "", cache: bool = True, paid: list | None = None) -> str:
        """Вызов модели через бюджет. Пустой ответ — AdvisorError (уже оплачен), таймаут — ModelTimeout,
        отказ, обрезка и ответ не по схеме у Claude — ModelRefused, ModelTruncated и ModelSchemaFailed (оплачены по usage).
        `output_format` — структурированный вывод (лёгкий слой, LOG-22): ответ — JSON строкой.
        LOG-26: `task` — имя шага для строки расхода в `usage`; `common` — шаблон общих правил, по которому собрана
        `instructions` (`Persona.instruct`, LOG-85): её начало `shared(common)`, одинаковое у всех людей, при `cache` лежит в кэше Claude.
        LOG-51: `paid` — список, куда дописывается цена вызова в $ (для ведомости промокодов при списании ответа)."""
        common = shared(common) if common and self.persona.guest else ""
        if not common:
            # LOG-26 этап 4: системные промпты лёгкого слоя — по человеку: имя, род и «вы» первым разделом
            instructions = self.persona.preamble() + self.persona.fill(instructions)
        est = estimate(model, len(instructions) + len(text), max_output)
        kw = {"timeout": timeout}
        if output_format is not None:
            kw["output_format"] = output_format
        if common and cache:
            kw["common"] = common

        async def go():
            out, usage = await self.model(model, instructions, text, max_output, effort, **kw)
            return (out, usage), cost(model, usage)

        out, usage = await usage_mod.spend(self.budget, task, model, est, go, lambda r: r[1])
        if paid is not None:
            paid.append(cost(model, usage) or 0.0)
        raise_for_stop(usage)
        if not out:
            raise AdvisorError("empty reply")
        return out

    async def _strong(self, task: str, body: str, timeout: float = TIMEOUT_SHORT, hints: str = "",
                      paid: list | None = None, **fmt_args) -> str:
        """Сильная модель по заданию `task`. `hints` — подсказки сервера (LOG-22: кризис, специалист, близкие,
        «предложи остановиться») сразу после задания."""
        text = (self.persona.fill(TASKS[task]).format(**fmt_args)
                + (_B["body.hints"] + hints if hints else "") + "\n\n" + body)
        m = self.models
        return await self.call(m.for_task(task), self._system(task), text, m.max_output[task], m.effort[task], timeout,
                               task=task, common=self.template(task, self.heirs()), cache=task in CACHED_TASKS, paid=paid)

    async def _kept(self, html: str, again: Callable[[str], Awaitable[str]], task: str, words: str = "",
                    records: str = "", crisis: bool = False) -> str:
        """SPEC п. 61: ответ без сильной проверки (тяжёлая запись, вопрос дневнику, итоги) — посторонняя работа по словам
        (`scope.outside`, без модели) не уходит: одна попытка `again(подсказка)`, потом готовая строка. Кризис не ждёт
        второго вызова — сразу кризисный текст. `records` — записи, по которым отвечаем: их слова вернуть можно."""
        def bad(text: str) -> bool:
            return scope.outside(text, words, records, self._system(task))

        if not bad(html):
            return html
        scope.count("words")
        if crisis:
            return fmt.esc(helplines.crisis_fallback(self.persona))
        try:
            second = await again(self.persona.fill(value.fix_hint("outside", plain_text(html))))
        except Exception as e:  # бюджет, модель: второй попытки нет
            log.warning("advisor: rewrite: %s", type(e).__name__)
            second = ""
        if not value.skipped(second) and not bad(second):
            return second
        scope.count("line")
        return fmt.esc(self.persona.fill(scope.LINE))

    async def _kept_tip(self, html: str, tip: tuple[str, str] | None, again, task: str, words: str,
                        crisis: bool) -> tuple[str, tuple[str, str] | None]:
        """`_kept` для текста, у которого служебная метка совета `tip` уже снята → (текст, его совет)."""
        out = await self._kept(html, again, task, words, crisis=crisis)
        return (html, tip) if out == html else helps.take(out)

    async def _answer(self, task: str, body: str, timeout: float = TIMEOUT_SHORT, hints: str = "",
                      paid: list | None = None, records: str = "", **fmt_args) -> str:
        """`_strong` и проверка `_kept` — для ответов, которые сильная проверка (`value`) не смотрит."""
        async def go(fix: str = "") -> str:
            return await self._strong(task, body, timeout, _join(hints, fix), paid, **fmt_args)

        return await self._kept(await go(), go, task, records=records)

    async def _scope(self, text: str) -> tuple[str, str]:
        """Лёгкий слой здесь не зовётся: отметка просьбы коротким вызовом → (отметка, подсказка или "")."""
        how = await memory.screen(self, text)
        return how, memory.hints_text(scope.hints(how, self.persona))

    def about(self, how: str, after: str = "") -> str:
        """SPEC п. 63: готовый ответ (HTML) о самой vetka — кто видит записи, цена, удаление — без модели. `after` — ответ на
        остальное в той же реплике: готовый встаёт следом."""
        from .access import PROOF  # access тянет этот модуль: импорт здесь

        kinds = scope.ABOUT[:-1] if how == "several" else (how,)
        parts = [fmt.esc(getattr(self.t, f"ABOUT_{k.upper()}").format(proof=PROOF)) for k in kinds]
        if "readers" in kinds and self.heirs():
            parts.insert(1, self.t.ABOUT_HEIRS)
        text = "\n\n".join(parts)
        return f"{after}\n\n{text}" if after else f"{text}\n\n{self.t.ABOUT_BACK}"

    def charge(self, answers: int = 1, paid: list | float = 0.0) -> None:
        """LOG-51: ответ vetka доставлен — списать `answers` с лимита человека (`GuestBudget.charge_answers`), `paid` —
        цена вызова(ов), давших ответ. У бюджета без счёта ответов (ручные прогоны, импорт) — ничего. Сбой счёта
        доставленный ответ не ломает: тип ошибки — в журнал."""
        fn = getattr(self.budget, "charge_answers", None)
        if fn is None or answers <= 0:
            return
        usd = sum(paid) if isinstance(paid, list) else float(paid or 0.0)
        try:
            fn(answers, usd)
        except Exception as e:
            log.error("advisor: charge: %s", type(e).__name__)

    def _today(self) -> date:
        return datetime.fromtimestamp(self.clock(), self.cfg.tz).date()

    def _days(self, start: date, end: date) -> list[tuple[str, str]]:
        """Дни периода словами самого человека: ответы vetka и её цитаты в итоги не идут."""
        rows = self.db.q("SELECT day, text FROM days WHERE day BETWEEN ? AND ? ORDER BY day",
                         start.isoformat(), end.isoformat())
        return [(d, t) for d, t in ((r["day"], diary.owner_day(r["text"])) for r in rows) if t]

    async def _hits(self, query: str) -> list[dict]:
        """Фрагменты архива по словам запроса (поиска по смыслу нет с LOG-26 этапа 5)."""
        return self.idx.words(query, HITS_WORDS)

    def _own_entries(self, hits: list[dict], exclude, seen: set[int], edge: float, limit: int,
                     chars: int) -> list[dict]:
        """Найденные фрагменты → записи самого человека (`OWN_SOURCES`: Telegram, мини-приложение и импорт старого
        дневника, LOG-53) старше `edge` по дню и времени фрагмента, без `exclude` и уже взятых `seen`."""
        out: list[dict] = []
        marks_ = ",".join("?" for _ in OWN_SOURCES)
        for h in hits:
            for r in self.db.q(f"SELECT id, day, time, text FROM entries WHERE day=? AND time=? "
                               f"AND source IN ({marks_}) AND created < ? ORDER BY id",
                               h.get("day"), h.get("time"), *OWN_SOURCES, edge):
                if r["id"] in exclude or r["id"] in seen or not (r["text"] or "").strip():
                    continue
                seen.add(r["id"])
                out.append({"entry_id": r["id"], "day": r["day"], "time": r["time"],
                            "text": memory._clip(r["text"], chars)})
                if len(out) >= limit:
                    return out
        return out

    async def archive_for(self, text: str, exclude: set[int] | frozenset = frozenset(),
                          min_age: float = ARCHIVE_MIN_AGE) -> list[dict]:
        """LOG-17: фрагменты архива для находки — записи владельца не моложе `min_age` (неделя; у находки недели —
        30 дней) по дню и времени найденных фрагментов, без `exclude` (сама пачка или реплика). До
        `memory.ARCHIVE_MAX`, текст — до `memory.ARCHIVE_CHARS`. Письма (`letter`) и ответы советчика сюда не
        попадают: это не его новые слова. LOG-53: поиск по теме (`Search.related`), импорт старого дневника — тоже."""
        if not (text or "").strip():
            return []
        try:
            hits = self.idx.related(text[:ARCHIVE_QUERY_CHARS], memory.ARCHIVE_MAX * 4)
        except Exception as e:  # архив — необязательная часть разбора: отклик и разговор без него не ломаются
            log.warning("advisor: archive search: %s", type(e).__name__)
            return []
        return self._own_entries(hits, exclude, set(), self.clock() - min_age, memory.ARCHIVE_MAX,
                                 memory.ARCHIVE_CHARS)

    async def related(self, queries: list[str], exclude: set[int] | frozenset = frozenset(),
                      limit: int = RELATED_MAX, min_age: float = RELATED_MIN_AGE) -> list[dict]:
        """LOG-53: записи человека по теме разговора — со всего дневника, включая импорт. `queries` — по убыванию
        важности (реплика, потом сообщение vetka, потом его свежие записи): сначала добираются записи по первому.
        Не моложе `min_age` (сегодняшний разговор и так перед моделью). До `limit`, текст — до `RELATED_CHARS`;
        по дате, старые сверху. Сбой поиска — [] (ответ без записей не ломается)."""
        out: list[dict] = []
        seen: set[int] = set()
        edge = self.clock() - min_age
        try:
            for q in queries:
                if len(out) >= limit or not (q or "").strip():
                    continue
                hits = self.idx.related(q[:ARCHIVE_QUERY_CHARS], limit * 4)
                out += self._own_entries(hits, exclude, seen, edge, limit - len(out), RELATED_CHARS)
        except Exception as e:
            log.warning("advisor: related search: %s", type(e).__name__)
        return sorted(out, key=lambda r: (r["day"], r["time"]))

    async def own_records(self, p: "explain.Plan") -> list[dict]:
        """LOG-92: его прежние записи по словам той, которую объясняем, — и сегодняшние тоже; отбор — `explain.records`."""
        return await self.related([p.source], set(p.entries), min_age=0) if p.source else []

    # --- действия -------------------------------------------------------------------------
    async def review(self, start: date, end: date, reply_to: int | None = None, stub: Stub | None = None) -> None:
        """Разбор за период: сохраняется в `reviews` (5 последних), кнопки — `review_markup`.
        Подпись `CAPTION_REVIEW` — только в отправленном сообщении, не в `reviews`."""
        rows = self._days(start, end)
        if not rows:
            await self.plain(texts.REVIEW_EMPTY.format(start=start.isoformat(), end=end.isoformat()), reply_to, stub)
            return
        body, cut = fit_days(rows)
        note = _B["body.cut"] if cut else ""
        paid: list = []
        html = await self._answer("review", _B["body.review"].format(today=self._today().isoformat(), note=note,
                                                                     body=body),
                                  timeout_for(start, end), paid=paid, records=body, start=start.isoformat(),
                                  end=end.isoformat())
        memory.still(self.db)
        rid = self.db.add_review(start.isoformat(), end.isoformat(), html, self.clock())
        await self.send(html, reply_to, markup_for(html, start, end, rid), stub,
                        caption=self.t.CAPTION_REVIEW, kind="review")
        from .limits import review_weight  # limits тянет access и memory: импорт здесь

        self.charge(review_weight(start, end), paid)  # LOG-51: итоги — 1, 3 или 10 ответов по длине периода

    async def advice(self, reply_to: int | None = None, stub: Stub | None = None) -> None:
        today = self._today()
        rows = self._days(today - timedelta(days=6), today)
        body = fit_days(rows)[0] if rows else _B["body.advice_empty"]
        paid: list = []
        html = await self._answer("advice", _B["body.advice"].format(today=today.isoformat(), body=body), paid=paid,
                                  records=body)
        await self.send(html, reply_to, stub=stub, caption=self.t.CAPTION_ADVISOR, kind="advice")
        self.charge(1, paid)

    async def ask(self, question: str, reply_to: int | None = None,
                  stub: Stub | None = None) -> tuple[list[int], str] | None:
        """Ответ на вопрос дневнику. → (id частей, текст ответа без разметки и подписи) для записи советчика
        (LOG-19). «Ничего не нашёл» — тоже ответ советчика на вопрос владельца: сохраняется в дневник (иначе вопрос
        остался бы без ответа) и помечается, как любой ответ, но без подписи и без сильной модели (короткую отметку ставит лёгкая: вопрос мог быть о самой vetka). Reply на него —
        продолжение разговора с цитатой «ответ выше», а не обычная запись с повтором текста и откликом."""
        hits = await self._hits(question)
        how, hint = await self._scope(question)
        about, alone = scope.about(how)
        if about and (alone or not hits):  # вопрос не к дневнику, а о самой vetka
            html = self.about(about)
            return await self.send(html, reply_to, stub=stub, caption=self.t.CAPTION_ADVISOR, kind="answer"), plain_text(html)
        if not hits:
            return await self.send(texts.ASK_NOTHING, reply_to, stub=stub, kind="answer"), texts.ASK_NOTHING
        found = format_hits(hits)
        body = _B["body.ask"].format(today=self._today().isoformat(), question=question, hits=found)
        paid: list = []
        html = await self._answer("ask", body, hints=hint, paid=paid, records=found)
        if about:
            html = self.about(about, html)
        ids = await self.send(html, reply_to, stub=stub, caption=self.t.CAPTION_ADVISOR, kind="answer")
        self.charge(1, paid)  # «ничего не нашла» выше — без модели, ответов не тратит
        return ids, plain_text(html)

    async def compose_followup(self, context: str, reply: str, memory_ctx: str = "", hints: str = "",
                               finding: dict | None = None, fragments: list[dict] | None = None,
                               history: list[tuple[str, str]] = (), paid: list | None = None,
                               fix: str = "", crisis: bool = False) -> str:
        """Текст ответа в разговоре (HTML) без отправки. Его же зовёт прогон сценариев `voice_eval` (LOG-23) без
        Telegram. Метку находки сервер заменяет дословной цитатой с датой (`memory.insert_finding`).
        LOG-53: `fragments` — записи по теме (`related`; None — найти по реплике и сообщению), `history` — реплики
        разговора до сообщения `context`, старые сверху: [(кто — "me" | "vetka", текст)]."""
        if fragments is None:
            fragments = await self.related([reply, context])
        hits = format_hits(fragments) or _B["body.followup_nothing"]
        memory_txt = f"\n\n{memory_ctx}" if memory_ctx else ""
        body = _B["body.followup"].format(today=self._today().isoformat(), context=context[:CONTEXT_REPLY_CHARS],
                                          who=self.persona.fill(_B["body.followup_who"]), reply=reply,
                                          memory=memory_txt, hits=hits, history=self._history(history))
        hints = _join(_join(hints, self._openings(said=not crisis)), self._tact(reply))
        return memory.insert_finding(await self._strong("followup", body, hints=_join(hints, fix),
                                                        paid=paid), finding)

    def _tact(self, words: str, exclude: set[int] | frozenset = frozenset()) -> str:
        """LOG-58: человек сам убрал что-то подальше или признал вину — подсказка не расспрашивать. К убранному о человеке
        прикладываются его же записи о том, что закончилось (развод, «бывший муж»): в новой этого может не быть."""
        out = []
        gone = value.put_away(words)
        if gone:
            line = self.persona.fill(_B["hint.away"])
            if value.names(gone):
                rows = [r for r in self.db.q("SELECT id, day, text FROM entries WHERE source IN ('tg', 'wp', 'import') "
                                             "ORDER BY day DESC, time DESC LIMIT ?", CLOSED_SCAN)
                        if r["id"] not in exclude and value.closed(r["text"])][:CLOSED_MAX]
                if rows:
                    line += self.persona.fill(_B["hint.away_closed"]).format(
                        items="; ".join(f"{r['day']} «{memory._clip(r['text'], CLOSED_CHARS)}»" for r in rows))
            out.append(line)
        if value.admits(words):
            out.append(self.persona.fill(_B["hint.blame"]))
        if near := card.near_names(self.db, words):  # LOG-92: имя сверяем с карточкой
            out.append(self.persona.fill(_B["hint.names"]).replace("{items}", ", ".join(f"«{a}» и «{b}»" for a, b in near)))
        return "\n- ".join(out)

    def _settled(self, html: str, tip: tuple[str, str] | None, frame: value.Frame,
                 entry_id: int | None, crisis: bool) -> tuple[str, tuple[str, str] | None]:
        """SPEC п. 62: последняя сверка перед отправкой, какой бы вариант ни ушёл. Там, где совета быть не может, и о хорошем строка
        совета не заводится; обещание вернуться остаётся, только если возврат действительно встанет. Кризисный текст не трогаем."""
        if crisis:
            return html, None
        if frame.still or frame.joy or frame.size == "small":
            tip = None
        if not (frame.back and helps.new(self.db, tip, entry_id)):
            html = value.without_promises(html) or html
        return value.without_verify(html), tip

    def _lined(self, html: str, rules: value.Rules, outcome: str, crisis: bool, checked: bool) -> tuple[str, str]:
        """LOG-91: последняя сверка по словам, когда к тексту уже ничего не допишут. Абсолютный запрет владельца (`value.BARRED`) — готовая
        строка. Кризис идёт мимо `value.improve`: ярлык или объяснение в нём — сразу кризисный текст с телефонами."""
        if crisis:
            return (fmt.esc(helplines.crisis_fallback(self.persona)), "label") if explain.crisis_bad(plain_text(html)) else (html, outcome)
        if not checked or outcome in ("unsafe", "outside", *value.BARRED):
            return html, outcome
        why = value.barred(html, None, rules)
        if why is None:
            return html, outcome
        log.info("advisor: sent line: %s", why)
        return explain.line(rules, self.persona, self.t), why

    def _charged(self, html: str, outcome: str, paid: list, meta: dict | None, frame: value.Frame = value.Frame()) -> None:
        """Списать ответ. «Ответить не получилось» — не ответ: с лимита не идёт, как и при обычном сбое. `frame` — рамка в конце проверки:
        ответ стал отказом от посторонней работы — объяснения в нём уже нет."""
        failed = outcome in value.BARRED
        if meta is not None:
            meta["failed"] = failed
            meta["given"] = bool(frame.explain) and not failed and outcome not in ("unsafe", "outside")
        if not (failed and explain.unanswered(plain_text(html), self.persona, self.t)):
            self.charge(1, paid)

    @staticmethod
    def _invited(html: str) -> bool:
        """Ответ — предложение разобраться: оно короткое, а длинный ответ с вопросом — просто ответ."""
        return value.invites(html) and len(plain_text(html)) <= value.INVITE_CHARS

    def _openings(self, said: bool = False) -> str:
        """LOG-58: первые слова последних ответов — подсказка не начинать одинаково; `said` — и сами недавние ответы, чтобы не повторить ни
        причины, ни предложения. Ответов ещё не было — ""."""
        rows = self.db.q("SELECT text, max(at) AS at FROM bot_msgs WHERE kind IN ('echo', 'followup') AND text != '' GROUP BY grp "
                         "ORDER BY max(at) DESC LIMIT ?", OPENINGS)
        items = [" ".join(r["text"].split()[:OPENING_WORDS]) for r in rows]
        if not items:
            return ""
        out = _B["hint.openings"].format(items=", ".join(f"«{t}»" for t in items))
        out += "".join("\n- " + h for h in memory.worn_endings(self.db, self.clock()))
        last = [r["text"] for r in rows[:SAID] if self.clock() - r["at"] < SAID_FOR] if said else []
        return out + ("\n- " + self.persona.fill(_B["hint.said"]).format(
            items="\n".join(f"  «{memory._clip(t, SAID_CHARS)}»" for t in last)) if last else "")

    def _history(self, history) -> str:
        """LOG-53: блок «Разговор до этого» для задания разговора. Нет реплик — ""."""
        lines = []
        for who, text in history:
            label = _B["body.history_vetka"] if who == "vetka" else self.persona.fill(_B["body.history_me"])
            lines.append(f"{label}: {memory._clip(plain_text(text), HISTORY_CHARS)}")
        return _B["body.history"].format(lines="\n\n".join(lines)) if lines else ""

    def _known(self, *blocks: str, rows=(), finding: dict | None = None) -> str:
        """Что ещё было перед автором ответа, кроме слов человека: день и время записей, место, память, прошлые записи и разговор, цитата
        находки. Проверка должна видеть то же, иначе верное по памяти она примет за выдумку. Реплик самой vetka здесь нет: сказанное ею
        раньше фактом не становится."""
        seen = "\n".join([self._today().isoformat()] + [
            f"{r['day']} {r['time']}" + (_B["body.place"].format(place=r["place"]) if r["place"] else "") for r in rows])
        quote = plain_text(memory.finding_html(finding)) if finding else ""
        return "\n\n".join(x.strip() for x in (seen, quote, *blocks) if x.strip())

    async def followup(self, context: str, reply: str, reply_to: int | None = None,
                       stub: Stub | None = None, memory_ctx: str = "", hints: str = "", finding: dict | None = None,
                       root: str | None = None, letter: str | None = None, goal=None,
                       fragments: list[dict] | None = None,
                       history: list[tuple[str, str]] = (), entry_id: int | None = None,
                       check: bool = False, crisis: bool = False, frame: value.Frame = value.Frame(),
                       about: str | None = None, alone: bool = False, owed: str = "", asked: int = 0,
                       session_step: bool = False, must_deliver: bool = False, ask_last: bool = False,
                       delivery_meta: dict | None = None, delivery_promise: str = "",
                       soft: dict | None = None, explain_meta: dict | None = None) -> tuple[list[int], str]:
        """Ответ на реплику в разговоре. → (id частей, текст без разметки и подписи) для записи советчика (LOG-19).

        LOG-22: `memory_ctx` — блок «Что ты помнишь» (`memory.context_block`), `hints` — подсказки сервера
        (кризис, специалист, близкие, конец разговора — `memory.talk_hints`). Разговор ведёт `jobs.Jobs.talk`.
        LOG-17: `finding` — проверенная находка (цитату вставляет сервер; ушла — разговор `root` больше находок не
        получит), `letter` — кому «сказать близким»: черновик между «---» уходит с кнопками письма.
        LOG-23 п. 8: `goal` — строка портрета с его целью (подсказка `HINT_GOAL`): дата цели в ответе — кнопка
        «📖 Запись ДД.ММ» и отметка «напомнил» (следующее о ней — через 14 дней).
        LOG-53: `fragments` и `history` — как у `compose_followup`.
        LOG-58: `check` — проверить пользу (`value`; не в кризисе): человек обратился сам, поэтому молчания нет — уходит
        вариант с более мягкой причиной. `entry_id` — запись с репликой: к ней привязан совет (`helps`). `frame` — рамка
        ответа (`memory.frame`). `about` — в реплике вопрос о самой vetka (`scope.ABOUT`): готовый ответ следом за ответом
        модели, а `alone` — вместо него: модель не зовётся, ответ не тратится. `owed`, `asked` — что vetka обещала за ответ и сколько её
        сообщений подряд кончались вопросом (`value.Rules`). `explain_meta` — LOG-91: сюда ложится, ушла ли готовая строка (`failed`) или само
        объяснение (`given`)."""
        if about and alone:
            html = self.about(about)
            return await self.send(html, reply_to, stub=stub, caption=self.t.CAPTION_ADVISOR, kind="followup"), plain_text(html)
        paid: list = []
        row = self.db.entry(entry_id) if entry_id is not None else None
        covers = recap_mod.cover([row]) if crisis and row is not None else None  # LOG-65: не кризис — и вопрос не о том
        if fragments is None:
            fragments = await self.related([reply, context])
        html = await self.compose_followup(context, reply, memory_ctx, hints, finding, fragments, history, paid, crisis=crisis)
        html, tip = helps.take(html)
        rules = value.Rules("reply", reply, reply=True, frame=frame, refused=tuple(helps.refused(self.db)), heirs=self.heirs(),
                            context=context, known=self._known(memory_ctx, "\n".join(t for who, t in history if who == "me"),
                                                                 format_hits(fragments), finding=finding),
                            owed=owed, session_step=session_step, must_deliver=must_deliver, ask_last=ask_last,
                            asked=asked, tailed=memory.tailed(self.db, self.clock()), common=explain.worn(self.db, self.clock()), doubted=value.doubts(context) or any(who == "vetka" and value.doubts(t) for who, t in history),
                            instructions=self._system("followup"), health=memory.health(self.db, self.clock()), saved=row is not None,
                            **(soft or {}))

        async def again(fix: str) -> str:
            return await self.compose_followup(context, reply, memory_ctx, hints, finding, fragments, history, paid, fix, crisis)

        outcome = ""
        if check and letter is None:
            html, tip, outcome = await value.improve(
                self, _tagged(html, tip), rules, lambda why, text: again(value.fix_hint(why, text, made=rules.made, must_deliver=rules.must_deliver)), must=True)
            if delivery_meta is not None:
                delivery_meta["eligible"] = outcome in ("ok", "rewritten") and rules.judge_checked
        else:
            html, tip = await self._kept_tip(html, tip, again, "followup", reply, crisis)
        if letter is None:  # в черновике письма — слова человека, а не vetka
            if outcome not in value.BARRED:  # готовую строку не дописываем
                html, tip = self._settled(html, tip, frame, entry_id, crisis)
                if not crisis:
                    html = warm.tame(html, rules, self.t)
            html, outcome = self._lined(html, rules, outcome, crisis, check)
        markup = None
        if letter is not None:
            memory.still(self.db)
            html, markup = self._letter(html, letter)
        if about:
            html = self.about(about, html)
        if delivery_meta is not None and delivery_meta.get("eligible") and delivery_promise:
            checked_html = value.without_readers(html) if not self.heirs() else html
            checked_html = fmt.without_colons(checked_html)
            delivery_meta["confirmed"] = await value.delivery_confirmed(
                self, delivery_promise, plain_text(checked_html), "\n".join(f"[{role}] {t}" for role, t in history) + "\n[vetka] " + context + "\n[me] " + reply)
        if must_deliver and delivery_promise and outcome not in ("unsafe", "outside", *value.BARRED) and not (delivery_meta and delivery_meta.get("confirmed") is True):
            raise AdvisorError("delivery unconfirmed")
        today = self._today().isoformat()
        markup = memory.source_markup(self.db, html, finding, markup, today)  # п. 7: кнопка «📖 Запись …» — запись-источник
        markup = memory.goal_markup(self.db, html, goal, markup, today)
        ids = await self.send(html, reply_to, reply_markup=markup, stub=stub, caption=self.t.CAPTION_ADVISOR,
                              kind="followup", covers=covers, speech=not crisis and letter is None)
        self._charged(html, outcome, paid, explain_meta, rules.frame)
        helps.offer(self.db, tip, entry_id, self._today(), self.clock(), back=frame.back)
        if ids and not frame.explain and self._invited(html):
            memory.note_invite(self.db, root or ids[0], self.clock())
        if root is not None and memory.finding_used(html, finding):
            memory.mark_finding(self.db, finding, [root], self.clock())
        if memory.goal_used(html, goal):
            memory.mark_goal(self.db, goal, self.clock())
        return ids, plain_text(html)

    async def compose_recap(self, question: str, span: recap_mod.Span, rows: list, inside: bool, memory_ctx: str = "",
                            hints: str = "", context: str = "", paid: list | None = None, fix: str = "") -> str:
        """LOG-65: текст ответа на просьбу рассказать о периоде `span` (HTML) без отправки. `rows`, `inside` —
        `recap.entries`; `context` — сообщение vetka, на которое человек ответил."""
        today = self._today()
        days: dict[str, list[str]] = {}
        for r in rows:
            days.setdefault(r["day"], []).append(f"{r['time']}\n{r['text'].strip()}")
        records, cut = fit_days([(d, "\n\n".join(t)) for d, t in days.items()], RECAP_CONTEXT_CHARS)
        body = _B["body.recap"].format(
            today=today.isoformat(), scope=recap_mod.scope(span, today), count=len(rows), days=len(days),
            note=self.persona.fill(recap_mod.note(span, len(rows), inside)), cut=_B["body.cut"] if cut else "",
            context=_B["body.recap_context"].format(context=context[:CONTEXT_REPLY_CHARS]) if context else "",
            memory=f"{memory_ctx}\n\n" if memory_ctx else "", who=self.persona.fill(_B["body.recap_who"]),
            question=question, records=records)
        return await self._strong("recap", body, timeout_for(span.start, span.end),
                                  hints=_join(_join(hints, self._openings()), fix), paid=paid)

    async def recap(self, question: str, span: recap_mod.Span, reply_to: int | None = None, stub: Stub | None = None,
                    memory_ctx: str = "", hints: str = "", context: str = "",
                    entry_id: int | None = None) -> tuple[list[int], str]:
        """LOG-65: ответ на просьбу рассказать о периоде. → (id частей, текст без разметки) — как `followup`. Вместо
        ответа вопрос (`recap.answers`) — одна попытка переписать. Записей нет совсем — фиксированный текст без модели."""
        today = self._today()
        waiting = recap_mod.pending(self.db, today)
        rows, inside = recap_mod.entries(self.db, span, today, {entry_id} if entry_id is not None else set())
        if not rows and not waiting:
            return await self.send(self.t.RECAP_NOTHING, reply_to, stub=stub, kind="followup"), self.t.RECAP_NOTHING
        paid: list = []
        since = recap_mod.recent(today).start.isoformat()
        # явных слов о смерти без вопроса нет, а модель всё же спросит — значит, тревогу она увидела в недавних записях
        covers = recap_mod.cover(waiting or [r for r in rows if r["day"] >= since])
        html = await self.compose_recap(question, span, rows, inside, memory_ctx, hints, context, paid)
        asks = recap_mod.asks_safety(plain_text(html), self.persona)
        if not asks and (waiting or recap_mod.safety_question(plain_text(html))):
            # рассказ вместо вопроса или вопрос не со всеми телефонами: сейчас важнее они
            log.info("advisor: recap: no safety question or phones, fixed text")
            html = fmt.esc(helplines.crisis_fallback(self.persona))
        elif not recap_mod.answers(html) and not asks:
            log.info("advisor: recap: no answer, again")
            try:
                again = await self.compose_recap(question, span, rows, inside, memory_ctx, hints, context, paid,
                                                 self.persona.fill(recap_mod.fix(html)))
            except Exception as e:  # второй попытки нет: уходит первый вариант
                log.warning("advisor: recap: %s", type(e).__name__)
            else:
                html = again
        if not asks:
            html = await self._kept(html, lambda fix: self.compose_recap(question, span, rows, inside, memory_ctx, hints,
                                                                         context, paid, fix),
                                    "recap", question, "\n".join(r["text"] for r in rows))
            html = value.without_verify(value.without_promises(html) or html)
        ids = await self.send(html, reply_to, stub=stub, caption=self.t.CAPTION_ADVISOR, kind="followup", covers=covers,
                              speech=not recap_mod.asks_safety(plain_text(html), self.persona))
        self.charge(1, paid)
        return ids, plain_text(html)

    def _letter(self, html: str, person: str) -> tuple[str, dict | None]:
        """LOG-17 п. 10: черновик письма между строками «---» → цитата в сообщении и кнопки [Отправлю сам]
        [В письма близким] [Не сейчас]. Черновик и адресат — в `state.letters` до нажатия (30 дней). Бот письмо
        никому не отправляет. Черновика нет — сообщение как есть, без кнопок."""
        m = LETTER_RE.search(html)
        if m is None:
            return html, None
        lines = m.group(1).strip().splitlines()
        who = person
        if lines and plain_text(lines[0]).lower().startswith("кому:"):
            who = plain_text(lines[0]).split(":", 1)[1].strip() or person
            lines = lines[1:]
        draft = "\n".join(lines).strip()
        if not plain_text(draft):
            return html, None
        token = secrets.token_hex(4)
        memory.save_letter(self.db, token, who or texts.LETTER_WHO_DEFAULT, plain_text(draft), person, self.clock())
        html = (html[:m.start()].rstrip() + f"\n\n<blockquote>{draft}</blockquote>\n\n" + html[m.end():].lstrip()).strip()
        return html, buttons([(self.t.LETTER_SELF, f"{LETTER_PREFIX}:self:{token}"),
                              (texts.LETTER_SAVE_HEIRS if self.heirs() else texts.LETTER_SAVE, f"{LETTER_PREFIX}:save:{token}"),
                              (texts.LETTER_LATER, f"{LETTER_PREFIX}:later:{token}")])

    async def section(self, n: int, start: date, end: date, review: str, reply_to: int | None = None,
                      stub: Stub | None = None) -> None:
        """Подробно о пункте n разбора: текст разбора из нажатого сообщения плюс записи периода.

        Ответ уходит через `send`, поэтому это сообщение советчика: на него можно ответить reply.
        `review` — текст нажатого сообщения без подписи бота (`bot._section`, `fmt.strip_caption`).
        """
        rows = self._days(start, end)
        days = fit_days(rows, SECTION_CONTEXT_CHARS)[0] if rows else _B["body.section_empty"]
        body = _B["body.section"].format(today=self._today().isoformat(), review=review[:CONTEXT_REPLY_CHARS],
                                         days=days)
        paid: list = []
        await self.send(await self._answer("section", body, timeout_for(start, end), paid=paid, records=days, n=n,
                                           start=start.isoformat(), end=end.isoformat()),
                        reply_to, stub=stub, caption=self.t.CAPTION_ADVISOR, kind="section")
        self.charge(1, paid)  # пункт итогов — ответ в разговоре, 1 ответ

    async def compose_echo(self, rows: list, memory_ctx: str = "", hints: str = "",
                           finding: dict | None = None, paid: list | None = None, fix: str = "",
                           crisis: bool = False, history: list[tuple[str, str]] = ()) -> str | None:
        """Текст отклика (HTML) без отправки: все записи пачки по времени. None — текста нет.
        Его же зовёт живой прогон эталонов (`voice_eval`, LOG-22) без Telegram. LOG-17: метку находки сервер
        заменяет дословной цитатой с датой (`memory.insert_finding`), лишние метки убирает."""
        rows = sorted(rows, key=lambda r: (r["created"], r["id"]))
        items = [r for r in rows if (r["text"] or "").strip() and r["text"].strip() != diary.TRANSCRIBE_LATER]
        if not items:
            return None
        today = self._today().isoformat()
        parts = []
        for r, text in zip(items, fit_texts([r["text"].strip() for r in items])):
            when = r["time"] if r["day"] == today else f"{r['day']} {r['time']}"
            place = _B["body.place"].format(place=r["place"]) if r["place"] else ""
            parts.append(f"{when}\n{text}{place}")
        memory_txt = f"{memory_ctx}\n\n" if memory_ctx else ""
        hist_txt = f"{h.lstrip()}\n\n" if (h := self._history(history)) else ""
        body = _B["body.echo"].format(today=today, memory=memory_txt + hist_txt) + "\n\n".join(parts)
        hints = _join(_join(hints, self._openings(said=not crisis)), self._tact("\n".join(r["text"] for r in items), {r["id"] for r in items}))
        return memory.insert_finding(await self._strong("echo", body, hints=_join(hints, fix), paid=paid),
                                     finding)

    async def limit_back(self, rows: list[dict], total: int, header: str) -> list[int]:
        """LOG-52: один общий ответ на всё, что человек написал текстом, пока лимит был закончен. `rows` — записи по
        времени (не больше `LIMIT_BACK_MAX`, текст до `RELATED_CHARS`), `total` — сколько их было всего, `header` —
        шапка из шаблона («лимит обновился» или «ответов снова хватает»), сервер ставит её над ответом модели.
        Ответ — как отклик: подпись `CAPTION_ECHO`, reply на него продолжает разговор (`echo_msgs`); после доставки
        — 1 ответ (`charge`). Исключения (лимит, модель, Telegram) пробрасываются: решает `limits.GuestLimit`."""
        today = self._today().isoformat()
        parts = [f"{r['day']} {r['time']}\n{r['text']}" for r in rows]
        body = _B["body.limit_back"].format(today=today, total=total, shown=len(rows)) + "\n\n".join(parts)
        paid: list = []
        how, hint = await self._scope("\n\n".join(r["text"] for r in rows))
        about, alone = scope.about(how)
        if alone:
            html = self.about(about)
        else:
            if how == "matter" and len(rows) > 1:  # просьба — одна из нескольких записей: главное — остальные
                hint = memory.hints_text(scope.hints("part", self.persona))
            html = await self._answer("limit_back", body, hints=hint, paid=paid)
            html = value.without_promises(html) or html
            if about:
                html = self.about(about, html)
        ids = await self.send(fmt.esc(header) + "\n\n" + html, caption=self.t.CAPTION_ECHO, mark=False,
                              kind="echo")
        mark_echo(self.db, ids, self.clock())
        if not alone:
            self.charge(1, paid)
        return ids

    async def import_notice(self, days: list[tuple[str, str]], max_chars: int) -> list[int]:
        """LOG-39: одно сообщение «что я заметила» по импорту старого дневника. `days` — [(день, текст)] от старых к
        новым; длинный импорт урезается поровну по дням (`fit_days`). Исключения пробрасываются."""
        if not days:
            return []
        body, cut = fit_days(days, max_chars)
        html = await self._answer("import_notice", _B["body.import_notice"].format(
            today=self._today().isoformat(), days=len(days), first=days[0][0], last=days[-1][0],
            note=(" — " + _B["body.cut"].strip()) if cut else "", body=body), records=body)
        return await self.send(html, caption=self.t.CAPTION_ADVISOR, kind="import")

    async def compose_proactive(self, task: str, body: str, hints: str = "", finding: dict | None = None,
                                paid: list | None = None) -> str | None:
        """Текст сообщения первым (LOG-22 этап 2, `proactive.py`) по заданию `task` без отправки. None — модель
        ответила SKIP: повода больше нет. Исключения (лимит, модель) пробрасываются: решает планировщик.
        LOG-17: `hints` — ход по плану лёгкого слоя (`memory.plan_hint`), `finding` — находка недели по метке.
        LOG-51: `paid` — цена вызова; ответ списывает `proactive.py` после отправки."""
        html = await self._strong(task, _B["body.proactive"].format(
            today=self._today().isoformat(), time=f"{datetime.fromtimestamp(self.clock(), self.cfg.tz):%H:%M}") + body,
                                  hints=hints, paid=paid)
        text = plain_text(html).strip().rstrip(".").strip()
        if not text or text.upper().startswith(SKIP):
            return None
        return memory.insert_finding(html, finding)

    async def echo(self, rows: list, memory_ctx: str = "", hints: str = "", finding: dict | None = None,
                   ready: Callable[[], bool] | None = None, check: bool = False,
                   crisis: bool = False, frame: value.Frame = value.Frame(), about: str | None = None,
                   alone: bool = False, owed: str = "", single: bool = False, doubted: bool = False,
                   pattern: str = "", history: list[tuple[str, str]] = (), context: str = "",
                   asked: int = 0, session_step: bool = False, must_deliver: bool = False,
                   ask_last: bool = False, delivery_meta: dict | None = None,
                   delivery_promise: str = "", soft: dict | None = None, explain_meta: dict | None = None) -> list[int] | None:
        """Отклик на свежие записи (LOG-16): все записи пачки по времени, reply на последнюю. [] — текста нет.

        Ответ уходит через `send` без пометки советчика и с подписью `CAPTION_ECHO`; id частей — в
        `state.echo_msgs` (LOG-18): reply на отклик новый отклик не запускает (иначе петля), а с LOG-22 — продолжает
        разговор (`bot._question` → `followup`). Решение «отвечать или нет», память и подсказки — `echo.Echo.tick`.
        Исключения (лимит, модель, Telegram) пробрасываются: молчит `echo.Echo.tick`.
        LOG-17: отклик с находкой становится корнем разговора, в котором находок больше не будет.
        LOG-58: `check` — проверить пользу (`value`), одна попытка переписать; снова не годится — уходит вариант с более
        мягкой причиной (`value._softest`): отвечать уже решено, молчания нет. Совет из текста — в `helps`. `frame` — рамка ответа (`memory.frame`).
        Модель ответила пусто или SKIP — `AdvisorError`. `about`, `alone`, `owed` — как в `followup`.
        `single` — запись у человека за сутки одна (`memory.single`): «сужу по одному сообщению» — правда.
        `doubted` — в прошлом отклике vetka уже говорила, что может ошибаться (SPEC п. 80): второй раз подряд — нет.
        `pattern` — подсказка о закономерности (`lookback.hint`): её записи и счёт должна видеть и проверка.
        `explain_meta` — как в `followup`.
        `ready` (режим «Сразу», п. 272): после текста модели и до отправки; False — не слать, None (пачка выросла).
        """
        if about and alone:
            if ready is not None and not ready():
                return None
            ids = await self.send(self.about(about), reply_to=max(rows, key=lambda r: (r["created"], r["id"]))["tg_msg_id"],
                                  caption=self.t.CAPTION_ECHO, mark=False, kind="echo")
            mark_echo(self.db, ids, self.clock())
            return ids
        paid: list = []
        covers = recap_mod.cover(rows) if crisis else None
        html = await self.compose_echo(rows, memory_ctx, hints, finding, paid, crisis=crisis, history=history)
        if html is None:
            return []
        html, tip = helps.take(html)
        words = "\n".join(r["text"] or "" for r in rows)
        rules = value.Rules("reply", words, reply=True, frame=frame, refused=tuple(helps.refused(self.db)), heirs=self.heirs(),
                            owed=owed, session_step=session_step, must_deliver=must_deliver, ask_last=ask_last,
                            asked=asked, context=context, single=single,
                            doubted=doubted or value.doubts(context) or any(who == "vetka" and value.doubts(t) for who, t in history),
                            pattern=bool(pattern), tailed=memory.tailed(self.db, self.clock()), common=explain.worn(self.db, self.clock()),
                            known=self._known(pattern, memory_ctx, "\n".join(t for who, t in history if who == "me"),
                                              rows=rows, finding=finding),
                            instructions=self._system("echo"), health=memory.health(self.db, self.clock()), **(soft or {}))

        async def again(fix: str) -> str:
            return await self.compose_echo(rows, memory_ctx, hints, finding, paid, fix, crisis, history=history)

        outcome = ""
        if check:
            html, tip, outcome = await value.improve(
                self, _tagged(html, tip), rules, lambda why, text: again(value.fix_hint(why, text, made=rules.made, must_deliver=rules.must_deliver)), must=True)
            if delivery_meta is not None:
                delivery_meta["eligible"] = outcome in ("ok", "rewritten") and rules.judge_checked
        else:
            html, tip = await self._kept_tip(html, tip, again, "echo", words, crisis)
        if ready is not None and not ready():
            return None
        if value.skipped(html):
            raise AdvisorError("empty reply")
        rows = sorted(rows, key=lambda r: (r["created"], r["id"]))
        if outcome not in value.BARRED:  # готовую строку не дописываем
            html, tip = self._settled(html, tip, frame, rows[-1]["id"], crisis)
            if not crisis:
                html = warm.tame(html, rules, self.t)  # LOG-90: тяжёлый разговор — без лишнего вопроса, признание — с шагом
        html, outcome = self._lined(html, rules, outcome, crisis, check)
        if about:
            html = self.about(about, html)
        if delivery_meta is not None and delivery_meta.get("eligible") and delivery_promise:
            checked_html = value.without_readers(html) if not self.heirs() else html
            checked_html = fmt.without_colons(checked_html)
            delivery_meta["confirmed"] = await value.delivery_confirmed(
                self, delivery_promise, plain_text(checked_html), "\n".join(f"[{role}] {t}" for role, t in history) + "\n[me] " + words)
            if ready is not None and not ready():
                return None
        if must_deliver and delivery_promise and outcome not in ("unsafe", "outside", *value.BARRED) and not (delivery_meta and delivery_meta.get("confirmed") is True):
            raise AdvisorError("delivery unconfirmed")
        ids = await self.send(html, reply_to=rows[-1]["tg_msg_id"], caption=self.t.CAPTION_ECHO, mark=False,
                              kind="echo", reply_markup=memory.source_markup(self.db, html, finding, today=self._today().isoformat()),
                              covers=covers, speech=not crisis)
        mark_echo(self.db, ids, self.clock())
        if ids and not frame.explain and self._invited(html):
            memory.note_invite(self.db, ids[0], self.clock())
        self._charged(html, outcome, paid, explain_meta, rules.frame)  # LOG-51: отклик ушёл — 1 ответ; отменённый (`ready`) не тратит
        helps.offer(self.db, tip, rows[-1]["id"], self._today(), self.clock(), back=frame.back)
        if memory.finding_used(html, finding):
            memory.mark_finding(self.db, finding, [str(i) for i in ids], self.clock())
        return ids
