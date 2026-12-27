"""Лёгкий слой советчика и его память (LOG-22, SPEC §5б): решение «отвечать или нет», нити, договорённости,
тяжесть, семена историй и сводка последних дней.

Двухслойная работа (решение владельца п. 17). Лёгкая модель (`models.light`: Claude Haiku, без ключа Anthropic —
gpt-5-nano) получает новые записи пачки или реплику владельца в разговоре и отвечает JSON по `SCHEMA`
(структурированный вывод, `output_format`). Сам ответ владельцу пишет сильная модель (`advisor.Advisor`).
`triage` — вызов модели через бюджет (`Advisor.call` → `budget.spend`), разбор JSON и запись памяти (`apply`).
Любой сбой (сеть, бюджет, отказ, обрезка, неразборчивый JSON) → `None`: «при сомнении отвечать» (п. 11),
память не меняется, в журнал — только тип ошибки.

Что хранится (SQLite на сервере; не на Диске, не в backup и не в журнале):
- `threads` — нити: события с ожидаемым исходом и сроком; открытые видят отклик и разговор; живут 7 дней от
  создания, а с датой — до `due + 1` (не дольше `PLAN_TTL_DAYS`);
- `practices` — договорённости о практике из `texts.PRACTICES`, только при явном согласии (`agreed`); до
  `check_day + 7`, но не дольше 30 дней. Проверку «Как с этим — получилось хоть раз?» шлёт `proactive.py`;
- `story_seeds` — упоминания прошлого для вопросов-историй, 60 дней; `asked` — семя уже стало вопросом;
- этап 2 (`proactive.py`): `threads.important` (важное событие идёт сверх лимита) и `threads.asked` (вопрос задан);
  `practices.status` — `done`/`dropped` по `practice_updates` из реплики («не пошло» — снять без упрёка),
  `practices.checked` — проверка ушла; `heavy_entries` — запись с тяжестью от `HEAVY` и её время (тяжёлое время
  помнит `proactive._mood`), 7 дней; `arcs` — сюжеты для возврата через 2–4 недели: каждая новая нить (`source='thread'`) и тяжёлая
  пачка без нитей (`source='heavy'`, текст читается из записи), 35 дней; аудио-главы (`audio_chapters`, `vivid`)
  убраны в LOG-26 этап 5: таблица осталась и только чистится при удалении записи и «Забыть всё»;
- `state.memory_summary` — сводка последних 3–5 дней `{"text", "entry_ids", "updated"}`; каждая строка начинается
  с даты записи `YYYY-MM-DD`, строки старше 5 дней и без даты сервер отбрасывает при записи (`apply`), при чтении
  (`summary`) и в `cleanup`; без обновления 5 дней сводка стирается целиком;
- `state.severity_days` — `{"YYYY-MM-DD": 0..3}` максимум тяжести за день, 30 дней;
- `state.specialist_offered`, `state.close_people_asked` — когда отклик или разговор получили подсказку «один раз
  предложить специалиста» и «спросить, с кем из близких можно поговорить»;
- `state.talk` — счётчик обменов в разговоре по reply (`talk_turn`): id сообщения бота → нить и номер обмена.

Привязка к записям (п. 8, «ссылаться только на то, что есть в записях»): у нити, договорённости и семени есть
`entry_id` записи из текущей пачки или реплики; чужой id — элемент отбрасывается. Удаление записи
(`delete._clean_local` → `forget_entries`) стирает всё с её `entry_id` (и таблицы этапа 2), а сводку — целиком, если
запись в неё входила. Кнопка «Забыть всё» в мини-приложении — `forget_all` (с картой жизни: строки `life_map`, `life_map_days`). Сроки — `cleanup` (из цикла `echo.Echo.run`).
Гонка с вызовом модели: обе чистки увеличивают поколение памяти (`state.memory_gen`); `triage` запоминает его до
вызова и не пишет память, если за время вызова поколение сменилось, а `apply` берёт только `entry_id` записей,
которые ещё есть в `entries`.

Серверные страховки без модели: `asked_silence` («не отвечай», «просто в архив») только заставляет молчать;
`crisis_hint` (корни слов, по образцу `hints.HEAVY_ROOTS`) только включает кризисный ответ.

LOG-17 (советчик, этап 3; SPEC §5б). Перед каждым ответом лёгкий слой разбирает ситуацию по схеме «что происходит →
что нужно сейчас → что о нём известно (портрет) → что из архива относится»: нужда (`need`, `NEEDS`), один ход из
`MOVES`, реакция на прошлый ход в разговоре (`reaction`), 0–2 наблюдения портрета и находка из архива. Сервер
проверяет: ход допустим для нужды (`NEED_MOVES`, `choose_move`), цитата находки дословно входит в запись с этим id (`verify_finding`), не чаще
раза за разговор и противоречие не чаще раза в 30 дней. Подсказки сильной модели — `move_hints`; цитату в текст
вставляет сервер по метке `{{FINDING}}` (`insert_finding`). Перед сообщением первым — короткий `plan_proactive`
(нужда, ход, больная тема), находка недели — `pick_weekly_finding`.
- `portrait` — наблюдения с датой и ссылкой на запись-источник (`PORTRAIT_CATEGORIES`), без срока: до «Неверно»
  (`portrait_wrong` → стоп-лист `portrait_rejected`, тот же текст сервер больше не добавит), «Забыть»
  (`portrait_forget`), удаления записи или «Забыть всё». Любое изменение ставит `state.portrait_file.dirty`: файл
  наследникам пересобирает `portrait.py`;
- `triage_log` — разбор лёгкого слоя для отладки, 30 дней, не в журнале и не владельцу;
- `state.move_weights` (веса ходов 0.3–2.0), `state.move_sent` (ход под id сообщения бота, 30 дней),
  `state.need_asked` (прямой вопрос о нужде — раз в неделю), `state.contradiction_at`, `state.letters` (черновики
  письма близким до нажатия кнопки, 30 дней), `state.close_people` (кому предлагали «сказать близким»).

LOG-23 (зачем спрашиваю). Конец разговора — `talk_hints`: на стоп-обмене ход с вопросом, глубина и находка снимаются,
остаётся одна догадка без вопроса (`HINT_STOP`), при коротком ответе или смене темы — тихое закрытие (`HINT_STOP_QUIET`),
в кризисе стопа нет. Нить возврата (`RETURN_THREAD`, `is_return_thread`) лёгкий слой заводит только по согласию Димы в
его реплике, с его условием; горячими людей она не делает. Его цели — строки `values`/`dreams` его словами; поле `goal`
лёгкого слоя → `goal_hint` (не при «выговориться», тяжести, кризисе и о горячем человеке, раз в 14 дней на цель,
`state.goal_reminded`), кнопка «📖 Запись ДД.ММ» — `goal_markup`.
"""

from __future__ import annotations

import contextlib
import html as html_mod
import json
import logging
import re
from contextvars import ContextVar
from dataclasses import replace
from datetime import date, datetime, timedelta

from . import bots, card, explain, helps, scope, texts, value
from .openai_api import AdvisorError
from .persona import OWNER
from .telegram import split_text
from . import behavior

_B = behavior.data("memory.json")  # LOG-26 этап 11: тексты поведения — в закрытом behavior/

log = logging.getLogger(__name__)

TRIAGE_MAX_OUTPUT = 6000  # с запасом под thinking Haiku и reasoning gpt-5-nano; LOG-17: схема выросла
TRIAGE_TIMEOUT = 60
TRIAGE_TEXT_CHARS = 12_000  # текстов записей в одном вызове лёгкого слоя
CONTEXT_CHARS = 8000  # текст сообщения бота в разговоре
SUMMARY_LINES = 8
SUMMARY_CHARS = 800
ITEM_CHARS = 200
SUMMARY_IDS_KEEP = 300

THREAD_TTL_DAYS = 7
PLAN_TTL_DAYS = 90  # план с датой помним до его дня, но не дольше (LOG-81)
SUMMARY_TTL_DAYS = 5
SEED_TTL_DAYS = 60
PRACTICE_AFTER_CHECK_DAYS = 7
PRACTICE_MAX_DAYS = 30
PRACTICE_DEFAULT_CHECK_DAYS = 7
SEVERITY_KEEP_DAYS = 30
HEAVY_TTL_DAYS = 7  # этап 2: тяжёлые записи для проверки через сутки
ARC_TTL_DAYS = 35  # этап 2: сюжеты для возврата через 2–4 недели
TALK_TTL = 30 * 86400  # как у bot_msgs
CLEANUP_EVERY = 3600

HEAVY = 2  # severity, с которой день считается тяжёлым
ACUTE = 3  # severity «острое состояние»: напоминания о цели нет (LOG-23 п. 8)
SPECIALIST_SPAN_DAYS = 14  # «две недели и дольше»: первый тяжёлый день не позже 14 дней назад
SPECIALIST_MIN_DAYS = 8  # и тяжёлых дней из последних 14 не меньше
REPEAT_WINDOW_DAYS = 7  # «повторяющаяся тяжёлая тема»: тяжёлых дней из последних 7
REPEAT_MIN_DAYS = 3
CLOSE_PEOPLE_EVERY = 7 * 86400

OFFER_STOP_FROM = 5  # п. 1: после 5-го обмена — мягко предложить остановиться
OFFER_STOP_EVERY = 5  # и не чаще, чем через 5 обменов
SESSION_MIN = 3  # LOG-87: короткий разговор в обычном потоке — выдача результата за 3–5 сообщений vetka
SESSION_MAX = 5
# LOG-23 п. 6б: нить «вернуться к разговору» по согласию владельца — по префиксу текста, без новой колонки
RETURN_THREAD = _B["RETURN_THREAD"]

SUMMARY_KEY = "memory_summary"
SEVERITY_KEY = "severity_days"
SPECIALIST_KEY = "specialist_offered"
CLOSE_KEY = "close_people_asked"
TALK_KEY = "talk"
CLEANED_KEY = "memory_cleaned"
GEN_KEY = "memory_gen"
JOBS_KEY = "advisor_jobs"  # пишет `jobs.py`; здесь — только стереть слова человека при удалении
SWEPT_KEY = "memory_swept"  # LOG-85: остатки прошлых удалений стёрты

# LOG-17 (советчик, этап 3): нужда, ход, портрет, находки
WEIGHTS_KEY = "move_weights"
MOVE_SENT_KEY = "move_sent"
NEED_ASK_KEY = "need_asked"
CONTRADICTION_KEY = "contradiction_at"
LETTERS_KEY = "letters"
CLOSE_PEOPLE_KEY = "close_people"
PORTRAIT_FILE_KEY = "portrait_file"
GOAL_KEY = "goal_reminded"  # LOG-23 п. 8: {id наблюдения цели: когда напомнили}
UNDO_KEY = card.UNDO_KEY
UNDO_SECONDS = card.UNDO_SECONDS
UNDO_MAX = card.UNDO_MAX
HELP_REMINDED_KEY = "help_reminded"  # LOG-58: {id совета, который помог: когда о нём напомнили}
HELP_UNDO_KEY = card.UNDO_KEY
LOG17_KEYS = (HELP_REMINDED_KEY, UNDO_KEY, "portrait_undo", "help_undo", WEIGHTS_KEY, MOVE_SENT_KEY, NEED_ASK_KEY, CONTRADICTION_KEY, LETTERS_KEY, CLOSE_PEOPLE_KEY, GOAL_KEY)

NEEDS = ("vent", "understand", "decide", "remember", "joy", "unclear")
MOVES = ("scene", "be_with", "unsaid", "past_coping", "other_view", "repeat", "his_important", "rejoice", "practice",
         "ask_story")
# п. 4: нужда сначала. Ход — с какой стороны зайти; можно ли совет, решает рамка ответа (`frame`), а не ход
NEED_MOVES = {
    "vent": ("be_with",),
    "understand": ("scene", "unsaid", "repeat", "other_view", "practice"),  # LOG-58: совет можно и без просьбы
    "decide": ("practice", "past_coping", "other_view", "scene"),
    "remember": ("scene", "ask_story", "his_important"),
    "joy": ("rejoice", "scene"),
    "unclear": ("be_with",),
}
NEED_LABELS = _B["NEED_LABELS"]
MOVE_HINTS = _B["MOVE_HINTS"]
REACTIONS = ("engaged", "short", "changed", "none")
PORTRAIT_CATEGORIES = ("difficult", "people", "helps", "values", "themes", "unclosed", "dreams", "sore", "gaps",
                       "body",  # п. 2; подписи владельцу — texts.PORTRAIT_LABELS
                       "style")  # LOG-75: его просьбы о том, как с ним говорить
STYLE = "style"
WISHES_MAX = 8
FINDING_KINDS = ("coping", "own_words", "changed", "forgotten_good", "unsaid", "contradiction")  # п. 8
FINDING_LABELS = _B["FINDING_LABELS"]
FINDING_MARK = "{{FINDING}}"
SOURCE_PREFIX = "src"  # callback_data «📖 Запись …» под находкой: src:<id записи> (bot._source)
FINDING_MIN, FINDING_MAX = 15, 300  # длина цитаты, знаков
ARCHIVE_MAX = 5  # фрагментов архива в разбор
ARCHIVE_CHARS = 600  # знаков одного фрагмента
WEIGHT_MIN, WEIGHT_MAX = 0.3, 2.0
WEIGHT_STEP = {"engaged": 0.1, "short": -0.05, "changed": -0.05, "skipped": -0.1}
NEED_ASK_EVERY = 7 * 86400
CONTRADICTION_EVERY = 30 * 86400
TRIAGE_LOG_DAYS = 30
MOVE_SENT_TTL = 30 * 86400
LETTERS_TTL = 30 * 86400
PORTRAIT_MAX_LINES = 40  # в тело модели; в файл наследникам — все
PORTRAIT_MAX_CHARS = 3000
OBS_CHARS = 200
PERSON_CHARS = 40
OBSERVATIONS_MAX = 2

# Серверные страховки по тексту (без модели)
ASKED_SILENCE = re.compile(
    _B["ASKED_SILENCE"], re.IGNORECASE)
CRISIS_ROOTS = _B["CRISIS_ROOTS"]

SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {"type": "boolean"},
        "why": {"type": "string", "enum": ["normal", "household", "asked_silence", "crisis"]},
        "severity": {"type": "integer", "enum": [0, 1, 2, 3]},
        "crisis": {"type": "boolean"},
        "outside": scope.FIELD,  # SPEC п. 61: просьба не о жизни человека
        "cards": {"type": "array", "description": _B["SCHEMA.description"], "items": {
            "type": "object",
            "properties": {
                "entry_id": {"type": "integer"},
                "kind": {"type": "string", "enum": [k for k in card.KINDS if k != card.TRAIT]},  # черта — своим полем `traits`
                "portrait_category": {"type": "string", "enum": ["none", *card.LEGACY_PORTRAIT_CATS]},
                "person": {"type": "string"},
                "text": {"type": "string"},
                "reason": {"type": "string"},
                "quote": {"type": "string"},
                "due": {"type": "string"},
                "hour": {"type": "integer"},  # LOG-89: час, который он назвал для плана; не назвал — −1
                "talk": {"type": "boolean"},  # LOG-89: план — трудный разговор с близким, о котором он волнуется
                "important": {"type": "boolean"},
                "practice": {"type": "string"},
                "agreed": {"type": "boolean"},
                "replaces": {"type": "integer"},
                "sore": {"type": "boolean"},
            },
            "required": ["entry_id", "kind", "portrait_category", "person", "text", "reason", "quote", "due", "hour", "talk", "important", "practice", "agreed", "replaces", "sore"],
            "additionalProperties": False,
        }},
        # LOG-91: говорит ли человек о себе, можно ли сейчас объяснять и что повторяется в его поведении
        "about_self": {"type": "string", "enum": list(explain.SIGNS)},
        "no_explain": {"type": "string", "enum": list(explain.BANS)},
        "loss_age": {"type": "string", "enum": list(explain.LOSS_AGES)},  # LOG-94: давняя потеря запрета не включает
        "traits": {"type": "array", "items": {
            "type": "object",
            "properties": {"entry_id": {"type": "integer"}, "id": {"type": "integer"}, "text": {"type": "string"}, "quote": {"type": "string"}},
            "required": ["entry_id", "id", "text", "quote"],
            "additionalProperties": False,
        }},
        "close_plans": {"type": "array", "items": {"type": "integer"}},
        "practice_updates": {"type": "array", "items": {
            "type": "object",
            "properties": {"practice_id": {"type": "integer"},
                           "status": {"type": "string", "enum": ["done", "dropped", "going"]}},
            "required": ["practice_id", "status"],
            "additionalProperties": False,
        }},
        # LOG-17 (советчик, этап 3)
        "need": {"type": "string", "enum": list(NEEDS)},
        "move": {"type": "string", "enum": list(MOVES)},
        "reaction": {"type": "string", "enum": list(REACTIONS)},
        "finding": {"type": "object",
                    "properties": {"entry_id": {"type": "integer"}, "quote": {"type": "string"},
                                   "kind": {"type": "string", "enum": list(FINDING_KINDS) + ["none"]}},
                    "required": ["entry_id", "quote", "kind"],
                    "additionalProperties": False},
        "card_wrong": {"type": "array", "items": {"type": "integer"}},
        "goal": {"type": "integer"},
        "help_updates": {"type": "array", "items": {
            "type": "object",
            "properties": {"help_id": {"type": "integer"},
                           "status": {"type": "string", "enum": ["helped", "not_helped"]}},
            "required": ["help_id", "status"],
            "additionalProperties": False,
        }},
        "like_help": {"type": "integer"},
        "insight_wrong": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["reply", "why", "severity", "crisis", "outside", "cards", "about_self", "no_explain", "loss_age", "traits", "close_plans",
                 "practice_updates", "need", "move", "reaction", "finding",
                 "card_wrong", "goal", "help_updates", "like_help", "insight_wrong"],
    "additionalProperties": False,
}
OUTPUT_FORMAT = {"type": "json_schema", "schema": SCHEMA}

# Промпт лёгкой модели (не владельцу)
TRIAGE_PROMPT = behavior.text("memory/TRIAGE_PROMPT.md")


# --- серверные страховки --------------------------------------------------------------

def asked_silence(text: str) -> bool:
    """В записи прямо сказано не отвечать: «не отвечай», «просто в архив»… Только заставляет молчать."""
    return bool(ASKED_SILENCE.search(text or ""))


def crisis_hint(text: str) -> bool:
    """Явные слова о смерти или вреде себе (корни, как `hints.HEAVY_ROOTS`). Только включает кризисный ответ."""
    low = " ".join(re.sub(r"[^\w]+", " ", (text or "").lower().replace("ё", "е")).split())  # без знаков: «проще, если»
    return any(r.replace("ё", "е") in low for r in CRISIS_ROOTS)


# --- даты -------------------------------------------------------------------------------

def _today(now: float, tz) -> date:
    return datetime.fromtimestamp(now, tz).date()


local_day = _today  # для вызывающих: день по часовому поясу владельца (сводка в контексте и снимке)


def _day(s) -> date | None:
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


def _clip(text, limit: int = ITEM_CHARS) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


# --- контекст --------------------------------------------------------------------------

SUMMARY_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s+\S")


def fresh_lines(text: str, today: date) -> list[str]:
    """Строки сводки с датой записи не старше 5 дней (сегодня и 4 дня до него). Строка без даты, с датой
    в будущем или старше — отбрасывается: модель не может продлить срок события, возвращая сводку как есть."""
    out = []
    for ln in str(text or "").splitlines():
        ln = " ".join(ln.split())
        m = SUMMARY_LINE.match(ln)
        d = _day(m.group(1)) if m else None
        if d and today - timedelta(days=SUMMARY_TTL_DAYS) < d <= today:
            out.append(ln)
    return out


def summary(db, today: date | None = None) -> dict | None:
    """LOG-85 этап 3: отдельная сводка убрана, память живёт в единой карточке."""
    return None


def _plan_as_thread(r) -> dict:
    meta = card.parse_meta(r["meta"])
    return {
        "id": r["id"],
        "entry_id": card.primary_entry_id(r),
        "text": r["text"],
        "due": r["due"],
        "created": r["created"],
        "important": 1 if meta.get("important") else 0,
        "asked": meta.get("asked"),
        "closed": None,
    }


def _plan_as_practice(r) -> dict:
    meta = card.parse_meta(r["meta"])
    return {
        "id": r["id"],
        "entry_id": card.primary_entry_id(r),
        "practice": meta.get("practice") or r["reason"] or "",
        "text": r["text"],
        "check_day": r["due"] or "",
        "status": "agreed",
        "checked": meta.get("checked"),
        "created": r["created"],
    }


def open_threads(db) -> list:
    out = []
    for r in db.q("SELECT * FROM card WHERE kind='plan' AND state=? ORDER BY id", card.LIVE):
        meta = card.parse_meta(r["meta"])
        if not meta.get("practice"):
            out.append(_plan_as_thread(r))
    return out


def active_practices(db) -> list:
    out = []
    for r in db.q("SELECT * FROM card WHERE kind='plan' AND state=? ORDER BY id", card.LIVE):
        meta = card.parse_meta(r["meta"])
        if meta.get("practice"):
            out.append(_plan_as_practice(r))
    return out


def wishes(db) -> list[str]:
    """Как человек просил с ним говорить: его слова о сообщениях vetka, свежие раньше."""
    return [r["text"] for r in db.q("SELECT text FROM card WHERE kind=? AND state=? ORDER BY updated DESC, id DESC LIMIT ?",
                                    STYLE, card.LIVE, WISHES_MAX)]


def style_block(db) -> str:
    rows = wishes(db)
    return _B["context.style"] + "\n".join(f"- {t}" for t in rows) if rows else ""


def _help_line(h) -> str:
    return h["text"] + (f" ({h['situation']})" if h["situation"] else "")


def context_block(db, today: date, first: bool = False, now: float | None = None, since: float = 0,
                  topic: str = "", calm: bool = True) -> str:
    """Единая карточка о человеке для модели (LOG-85 этап 3): до 1500 знаков, отбор по теме разговора."""
    return card.context_block(db, today, topic=topic, first=first, now=now, since=since, calm=calm)


def _help_blocks(db, now: float | None) -> list[str]:
    """LOG-58 / LOG-85: советы без ответа и выводы счёта — с номерами для лёгкого слоя."""
    if now is None:
        return []
    from . import facts

    out = []
    tips = helps.waiting(db, now)
    if tips:
        out.append(_B["triage.tips"] + "\n".join(_B["triage.tip"].format(id=t["id"], text=t["text"]) for t in tips))
    if seen := facts.told_lines(db):
        out.append(_B["triage.patterns"] + "\n".join(_B["triage.insight"].format(id=i, text=t) for i, t in seen))
    return out


def _triage_body(db, rows: list, today: date, mode: str, context: str, archive: list | None = None,
                 last_move: str | None = None, persona=OWNER, now: float | None = None) -> str:
    """Тело запроса к лёгкой модели: дата, единая карточка с номерами, стоп-лист «Это не так»,
    советы без ответа, выводы, веса ходов, архив, новые записи."""
    from .advisor import fit_texts  # поздний импорт: advisor импортирует этот модуль

    items = [r for r in rows if (r["text"] or "").strip()]
    topic = " ".join([*(r["text"] or "" for r in items), context or ""])
    parts = [_B["triage.today"].format(day=today.isoformat())]
    cblock = card.triage_block(db, topic=topic)
    parts.append(_B["CARD_TRIAGE_HEAD"] + (cblock if cblock else _B["triage.empty"]))
    practices = active_practices(db)
    if practices:
        parts.append(_B["triage.practices"] + "\n".join(
            _B["triage.practice"].format(id=p["id"], practice=p["practice"], text=p["text"]) for p in practices))
    parts.append(_B["triage.practice_list"] + "; ".join(texts.PRACTICES) + ".")
    rejected = card.wrong_rows(db)
    if rejected:
        parts.append(persona.fill(_B["CARD_WRONG_HEAD"]) + "\n".join(
            f"- {r['kind']}: {r['text']}" for r in rejected))
    traits = card.trait_rows(db)
    if traits:
        parts.append(_B["triage.traits"] + "\n".join(_B["triage.trait"].format(id=r["id"], text=r["text"]) for r in traits))
    parts += _help_blocks(db, now)
    w = weights_line(db)
    if w:
        parts.append(w)
    if archive:
        parts.append(_B["triage.archive"] + "\n\n".join(
            _B["entry"].format(id=a["entry_id"], day=a["day"], time=a["time"], text=a["text"]) for a in archive))
    bodies = fit_texts([r["text"].strip() for r in items], TRIAGE_TEXT_CHARS)
    lines = [_B["entry"].format(id=r["id"], day=r["day"], time=r["time"], text=t) for r, t in zip(items, bodies)]
    if mode == "talk":
        parts.append(persona.fill(_B["triage.talk_context"]) + f"{(context or '')[:CONTEXT_CHARS]}\n>>>\n\n"
                     + _B["triage.talk_reply"])
        parts.append(_B["triage.last_move"].format(move=last_move) if last_move else _B["triage.no_last_move"])
        parts.append(_B["triage.talk"] + "\n\n".join(lines))
    else:
        parts.append(_B["triage.new"] + "\n\n".join(lines))
    return "\n\n".join(parts)


# --- лёгкий слой ----------------------------------------------------------------------

def parse(out: str) -> dict:
    """JSON лёгкой модели → словарь с проверенными типами верхнего уровня. Мусор — ValueError."""
    data = json.loads(out)
    if not isinstance(data, dict):
        raise ValueError("not an object")
    for key, kind in (("reply", bool), ("crisis", bool)):
        if not isinstance(data.get(key), kind):
            raise ValueError(key)
    for key in ("cards", "close_plans", "card_wrong", "threads", "close_threads", "practices", "story_seeds",
                "practice_updates", "observations", "portrait_wrong", "help_updates", "insight_wrong"):
        data.setdefault(key, [])
        if not isinstance(data[key], list):
            raise ValueError(key)
    data.setdefault("summary", "")
    if not isinstance(data["summary"], str):
        raise ValueError("summary")
    # LOG-17: нужда, ход и реакция — мягко (неизвестное значение — «неясно», без хода), находка — объект или None
    data["need"] = data.get("need") if data.get("need") in NEEDS else "unclear"
    data["move"] = data.get("move") if data.get("move") in MOVES else ""
    data["reaction"] = data.get("reaction") if data.get("reaction") in REACTIONS else "none"
    # LOG-91: мягко — поля нет или значение чужое, значит признака, запрета и черт нет
    data["about_self"] = data.get("about_self") if data.get("about_self") in explain.SIGNS else "none"
    data["no_explain"] = data.get("no_explain") if data.get("no_explain") in explain.BANS else "none"
    data["loss_age"] = data.get("loss_age") if data.get("loss_age") in explain.LOSS_AGES else "none"
    data["traits"] = data["traits"] if isinstance(data.get("traits"), list) else []
    f = data.get("finding")
    data["finding"] = f if isinstance(f, dict) and isinstance(f.get("entry_id"), int) and f["entry_id"] > 0 else None
    g = data.get("goal")
    data["goal"] = g if isinstance(g, int) and not isinstance(g, bool) and g > 0 else 0
    h = data.get("like_help")
    data["like_help"] = h if isinstance(h, int) and not isinstance(h, bool) and h > 0 else 0
    sev = data.get("severity")
    if isinstance(sev, bool) or not isinstance(sev, int):
        raise ValueError("severity")
    data["severity"] = min(max(sev, 0), 3)
    data["outside"] = scope.kind(data.get("outside"))
    return data


def _outside(data: dict, text: str, crisis: bool) -> str:
    """Отметка посторонней просьбы после правил сервера: кризис и опасное важнее неё, а в тяжёлой записи отвечаем на своё."""
    if crisis or value.hazard(text):
        return "none"
    how = data["outside"]
    if data["severity"] >= HEAVY:
        return "part" if how == "whole" else f"{how}_part" if how in scope.ABOUT else how
    return how


async def screen(advisor, text: str) -> str:
    """Отметка посторонней просьбы там, где лёгкий слой не зовётся (`scope.screen`). Кризис и опасное — без вызова: «none»."""
    return "none" if crisis_hint(text) or value.hazard(text) else await scope.screen(advisor, text)


async def triage(advisor, rows: list, mode: str = "batch", context: str = "", archive: list | None = None,
                 last_move: str | None = None, allow_finding: bool = True) -> dict | None:
    """Лёгкий слой на записях пачки (`batch`) или реплике разговора (`talk`, `context` — сообщение бота).

    LOG-17: `archive` — фрагменты прошлых записей для находки (`Advisor.archive_for`), `last_move` — прошлый ход
    советчика в разговоре (на него — `reaction` и веса ходов), `allow_finding=False` — находка в этом разговоре уже
    была. → {"reply", "crisis", "severity", "why", "need", "move", "reaction", "finding"} после записи памяти
    (`apply`) и разбора в `triage_log`; ход — после проверки сервера (`choose_move`, при кризисе — None), находка —
    после `verify_finding` или None. Сбой — None (отвечать, п. 11). Ошибки не пробрасываются: тип — в журнал."""
    db = advisor.db
    now = advisor.clock()
    today = _today(now, advisor.cfg.tz)
    rows = [r for r in rows if r is not None]
    if not any((r["text"] or "").strip() for r in rows):
        return None
    m = advisor.models
    gen = generation(db)  # «Забыть всё» или удаление записи во время вызова — результат не пишется
    try:
        out = await advisor.call(m.light, TRIAGE_PROMPT,
                                 _triage_body(db, rows, today, mode, context, archive, last_move,
                                              getattr(advisor, "persona", OWNER), now),
                                 TRIAGE_MAX_OUTPUT, m.light_effort, TRIAGE_TIMEOUT, output_format=OUTPUT_FORMAT,
                                 task=f"triage:{mode}")
        data = parse(out)
    except Exception as e:  # BudgetExhausted, AdvisorError, ModelRefused/Truncated, JSON
        log.warning("memory: triage %s: %s", mode, type(e).__name__)
        return None
    text = "\n".join(r["text"] or "" for r in rows)
    crisis = data["crisis"] or crisis_hint(text)
    outside = _outside(data, text, crisis)
    if outside != "none":
        scope.count(outside)
    whole = outside in scope.REFUSED  # ответ — граница: ни хода, ни находки
    move = None if whole else choose_move(db, data["need"], data["move"], crisis)
    reaction = data["reaction"] if mode == "talk" and last_move else "none"
    finding, trait = None, 0
    with db.tx():
        if generation(db) == gen:
            ids = {r["id"] for r in rows}
            if not crisis and not whole:
                trait = _apply_traits(db, data["traits"], ids, now, today)
            apply(db, data, ids, now, today, talk=mode == "talk")
            if allow_finding and not crisis and not whole:
                finding = verify_finding(db, data["finding"], {a["entry_id"] for a in archive or []}, now)
            if last_move:
                react(db, last_move, reaction)
            log_triage(db, mode, sorted(ids), data["need"], move, data["move"], reaction, data["finding"], finding,
                       now)
        else:
            log.info("memory: triage %s: память очищена во время вызова, результат не записан", mode)
    return {"reply": data["reply"] or mode == "talk", "crisis": data["crisis"], "severity": data["severity"],
            "why": str(data.get("why") or ""), "need": data["need"], "move": move, "reaction": reaction,
            "finding": finding, "goal": 0 if whole else data["goal"], "like_help": data["like_help"], "outside": outside,
            "about_self": data["about_self"], "no_explain": data["no_explain"], "trait": trait,
            "cards": data.get("cards") or [], "observations": data.get("observations") or [],
            "important": (any(isinstance(c, dict) and c.get("kind") == "plan" and c.get("important") is True for c in data.get("cards") or [])
                          or any(isinstance(t, dict) and t.get("important") is True for t in data.get("threads") or []))}


async def import_triage(advisor, rows: list) -> bool | None:
    """LOG-39 / LOG-85: лёгкий слой на записях импорта — берутся только устойчивые строки карточки (без планов и тяжести)."""
    db = advisor.db
    now = advisor.clock()
    today = _today(now, advisor.cfg.tz)
    rows = [r for r in rows if r is not None and (r["text"] or "").strip()]
    if not rows:
        return True
    gen = generation(db)
    try:
        out = await advisor.call(advisor.models.light, TRIAGE_PROMPT,
                                 _triage_body(db, rows, today, "batch", "", None, None,
                                              getattr(advisor, "persona", OWNER)),
                                 TRIAGE_MAX_OUTPUT, advisor.models.light_effort, TRIAGE_TIMEOUT,
                                 output_format=OUTPUT_FORMAT, task="triage:import")
        data = parse(out)
    except Exception as e:
        log.warning("memory: triage import: %s", type(e).__name__)
        return None
    with db.tx():
        if generation(db) == gen:
            ids = {r["id"] for r in rows if db.one("SELECT 1 FROM entries WHERE id=?", r["id"])}
            _apply_cards(db, [c for c in data.get("cards") or [] if isinstance(c, dict) and c.get("kind") != "plan"], ids, now, today)
            _apply_observations(db, data.get("observations") or [], ids, now)
    return True


def _apply_cards(db, items: list, entry_ids: set[int], now: float, today: date) -> int:
    """Применить строки карточки от лёгкого слоя (`cards`). Возвращает число добавленных/обновлённых планов."""
    entries = {eid: db.one("SELECT id, day, time, text FROM entries WHERE id=?", eid) for eid in entry_ids}
    new_plans = 0
    for c in items:
        if not isinstance(c, dict):
            continue
        eid = c.get("entry_id")
        if not isinstance(eid, int) or isinstance(eid, bool) or eid not in entry_ids or entries.get(eid) is None:
            continue
        ent = entries[eid]
        kind = c.get("kind")
        if kind not in card.KINDS or kind == card.TRAIT:
            continue
        text = _clip(c.get("text"), card.TEXT_CHARS)
        if not text:
            continue
        person = _clip(c.get("person"), card.PERSON_CHARS)
        reason = _clip(c.get("reason"), card.REASON_CHARS)
        quote = str(c.get("quote") or "")
        due_d = _day(c.get("due"))
        replaces = c.get("replaces") if isinstance(c.get("replaces"), int) and not isinstance(c.get("replaces"), bool) else 0
        meta: dict = {"day": ent["day"], "time": ent["time"], "text_eid": eid}

        if kind == "plan":
            practice = str(c.get("practice") or "").strip()
            if practice:
                if c.get("agreed") is not True or practice not in texts.PRACTICES:
                    continue
                if due_d is None or not today <= due_d <= today + timedelta(days=PRACTICE_MAX_DAYS):
                    due_d = today + timedelta(days=PRACTICE_DEFAULT_CHECK_DAYS)
                meta["practice"] = practice
                meta["from"] = "practices"
                reason = practice
                cid = card.add(db, "plan", text, person=person, reason=reason, source=card.SAID, src=[eid],
                               due=due_d.isoformat(), confirmed=ent["day"], meta=meta, replaces=replaces,
                               quote=quote, entry_text=ent["text"], from_model=True, now=now, today=today)
                if cid is not None:
                    _bump_practices(db)
                    new_plans += 1
                continue
            meta["important"] = c.get("important") is True
            meta["from"] = "threads"
            hour = c.get("hour")
            if type(hour) is int and 6 <= hour <= 23 and due_d is not None:  # LOG-89: час есть только у плана с днём
                meta["hour"] = hour
            if c.get("talk") is True and due_d is not None and person:
                meta["talk"] = True
            cid = card.add(db, "plan", text, person=person, reason=reason, source=card.SAID, src=[eid],
                           due=due_d.isoformat() if due_d else None, confirmed=ent["day"], meta=meta,
                           replaces=replaces, quote=quote, entry_text=ent["text"], from_model=True, now=now, today=today)
            if cid is not None:
                new_plans += 1
            continue

        old_cat = c.get("portrait_category")
        if old_cat in card.LEGACY_PORTRAIT_CATS and card.LEGACY_CAT_TO_KIND.get(old_cat) == kind:
            meta["old_cat"] = old_cat
            meta["from"] = "portrait"
        if c.get("sore") is True and kind == "drain":
            meta["sore"] = True
        if kind == "style":
            meta["old_cat"] = STYLE
        src_hint = card.SAID if (quote and card.verified_quote(quote, ent["text"])) or kind == "style" else card.GUESS
        card.add(db, kind, text, person=person, reason=reason, source=src_hint, src=[eid],
                 due=due_d.isoformat() if due_d else None, confirmed=ent["day"], meta=meta,
                 replaces=replaces, quote=quote, entry_text=ent["text"], from_model=True, now=now, today=today)
    return new_plans


def _apply_traits(db, items: list, entry_ids: set[int], now: float, today: date) -> int:
    """Черты из разбора (LOG-91) → id готовой черты, которую эти записи подтвердили (нет — 0): она и есть повод заговорить."""
    ready = 0
    for x in items:
        eid = x.get("entry_id") if isinstance(x, dict) else None
        ent = db.one("SELECT id, day, time, text FROM entries WHERE id=?", eid) if type(eid) is int and eid in entry_ids else None
        if ent is None:
            continue
        cid = card.add_trait(db, x.get("text"), x.get("quote"), ent, now, today, tid=x.get("id"))
        row = card.get(db, cid)
        if row is not None and row["state"] == card.LIVE:
            ready = ready or cid
    return ready


def apply(db, data: dict, entry_ids: set[int], now: float, today: date, talk: bool = False) -> None:
    """Записать разобранное в единую карточку (`card`). Без своей транзакции."""
    entry_ids = {i for i in entry_ids if db.one("SELECT 1 FROM entries WHERE id=?", i)}
    entries = {eid: db.one("SELECT id, day, time, text FROM entries WHERE id=?", eid) for eid in entry_ids}

    # Возврат строк из архива, если новые записи снова об этом
    combined = " ".join((e["text"] or "") for e in entries.values() if e is not None)
    if combined.strip():
        card.revive(db, combined, today, now)

    def own(item) -> int | None:
        if not isinstance(item, dict):
            return None
        eid = item.get("entry_id")
        return eid if isinstance(eid, int) and not isinstance(eid, bool) and eid in entry_ids else None

    new_threads = _apply_cards(db, data.get("cards") or [], entry_ids, now, today)

    # Совместимость со старым форматом ответов лёгкого слоя в тестах
    for t in data.get("threads") or []:
        eid, text = own(t), _clip(t.get("text") if isinstance(t, dict) else "")
        if eid is None or not text:
            continue
        ent = entries[eid]
        due = _day(t.get("due"))
        meta = {"from": "threads", "important": t.get("important") is True, "day": ent["day"], "time": ent["time"], "text_eid": eid}
        if card.add(db, "plan", text, source=card.SAID if card.verified_quote(text, ent["text"]) else card.GUESS, src=[eid], due=due.isoformat() if due else None,
                    confirmed=ent["day"], meta=meta, now=now, today=today) is not None:
            new_threads += 1
    for tid in list(data.get("close_plans") or []) + list(data.get("close_threads") or []):
        if isinstance(tid, int) and not isinstance(tid, bool):
            if db.x("DELETE FROM card WHERE id=? AND kind='plan'", tid):
                card.mark_card_drive_dirty(db, immediate=True, removed=True)
    for p in data.get("practices") or []:
        eid = own(p)
        if eid is None or p.get("agreed") is not True or p.get("practice") not in texts.PRACTICES:
            continue
        ent = entries[eid]
        text = _clip(p.get("text")) or p["practice"]
        check = _day(p.get("check"))
        if check is None or not today <= check <= today + timedelta(days=PRACTICE_MAX_DAYS):
            check = today + timedelta(days=PRACTICE_DEFAULT_CHECK_DAYS)
        meta = {"from": "practices", "practice": p["practice"], "day": ent["day"], "time": ent["time"], "text_eid": eid}
        if card.add(db, "plan", text, reason=p["practice"], source=card.GUESS, src=[eid],
                    due=check.isoformat(), confirmed=ent["day"], meta=meta, now=now, today=today) is not None:
            _bump_practices(db)
    _apply_practice_updates(db, data.get("practice_updates") or [], now, today=today)
    for sd in data.get("story_seeds") or []:
        eid, text = own(sd), _clip(sd.get("text") if isinstance(sd, dict) else "")
        if eid is None or not text:
            continue
        ent = entries[eid]
        meta = {"from": "story_seeds", "day": ent["day"], "time": ent["time"], "text_eid": eid}
        card.add(db, "unknown", text, source=card.GUESS, src=[eid], confirmed=ent["day"], meta=meta, now=now, today=today)

    if data.get("loss_age") == "old" and data.get("no_explain") != "loss" and entry_ids:
        explain.mark_old(db, entry_ids)
    sev = data.get("severity")
    if isinstance(sev, int) and not isinstance(sev, bool) and sev > 0:
        days = _severity(db)
        key = _entry_day(db, entry_ids, today)
        days[key] = max(days.get(key, 0), min(sev, 3))
        db.set(SEVERITY_KEY, days)
        if sev >= HEAVY and entry_ids:
            _heavy_entry(db, entry_ids, min(sev, 3), new_threads == 0, now)
        if data.get("no_explain") == "loss" and entry_ids:
            explain.mark_loss(db, entry_ids)
    if data.get("crisis") is True or isinstance(sev, int) and sev >= HEAVY:
        helps.cancel(db, now)  # началось тяжёлое время: к предложенному раньше не возвращаемся
    _apply_observations(db, data.get("observations") or [], entry_ids, now)
    for u in data.get("help_updates") or []:
        if isinstance(u, dict):
            helps.set_status(db, u.get("help_id"), u.get("status"), now, today=today)
    if talk:
        for pid in list(data.get("card_wrong") or []) + list(data.get("portrait_wrong") or []):
            if isinstance(pid, int) and not isinstance(pid, bool):
                card.mark_wrong(db, pid, now)
        if data.get("insight_wrong"):
            from . import facts

            for pid in data["insight_wrong"]:
                facts.wrong(db, pid)


def _entry_day(db, entry_ids: set[int], today: date) -> str:
    """День последней записи пачки: вечернюю запись могли разобрать уже после полуночи или после простоя."""
    row = db.one(f"SELECT day FROM entries WHERE id IN ({','.join('?' * len(entry_ids))}) ORDER BY created DESC, id DESC LIMIT 1",
                 *entry_ids) if entry_ids else None
    day = _day(row["day"]) if row is not None else None
    return min(day or today, today).isoformat()


def _heavy_entry(db, entry_ids: set[int], sev: int, no_threads: bool, now: float) -> None:
    """Тяжёлая пачка → последняя по времени запись в `heavy_entries` (проверка через сутки)."""
    marks_ = ",".join("?" for _ in entry_ids)
    last = db.one(f"SELECT id, created FROM entries WHERE id IN ({marks_}) ORDER BY created DESC, id DESC LIMIT 1",
                  *entry_ids)
    if last is None:
        return
    db.x("INSERT INTO heavy_entries(entry_id, severity, created) VALUES(?,?,?) "
         "ON CONFLICT(entry_id) DO UPDATE SET severity=max(severity, excluded.severity)",
         last["id"], sev, last["created"])


def _apply_practice_updates(db, updates: list, now: float | None = None, today: date | None = None) -> None:
    """«получилось» → `kind='helps'` (счётчик доведённых +1), «не пошло» → удалить план."""
    for u in updates:
        if not isinstance(u, dict):
            continue
        pid, status = u.get("practice_id"), u.get("status")
        if not isinstance(pid, int) or isinstance(pid, bool) or status not in ("done", "dropped"):
            continue
        row = db.one("SELECT * FROM card WHERE id=? AND kind='plan' AND state=?", pid, card.LIVE)
        if row is None or not card.parse_meta(row["meta"]).get("practice"):
            continue
        if status == "done":
            ts = now if now is not None else float(row["updated"])
            new_source = card.SAID if row["source"] == card.SAID else card.CONFIRMED
            conf_day = (today or date.fromtimestamp(ts)).isoformat()
            db.x(
                "UPDATE card SET kind='helps', source=?, due=NULL, confirmed=?, updated=? WHERE id=?",
                new_source, conf_day, ts, pid,
            )
            _bump_practices(db, "practices_done")
            card.mark_card_drive_dirty(db, immediate=True, removed=True)
        else:
            db.x("DELETE FROM card WHERE id=?", pid)
            card.mark_card_drive_dirty(db, immediate=True, removed=True)


def _bump_practices(db, field: str = "practices_agreed") -> None:
    from .marks import USEFUL_KEY, load_usefulness

    st = load_usefulness(db)
    st[field] = st.get(field, 0) + 1
    db.set(USEFUL_KEY, st)


# --- тяжесть и подсказки сильной модели ------------------------------------------------

def _severity(db) -> dict[str, int]:
    raw = db.get(SEVERITY_KEY)
    return {k: v for k, v in raw.items() if isinstance(v, int)} if isinstance(raw, dict) else {}


def needs_specialist(db, today: date) -> bool:
    """п. 15: тяжело две недели и дольше — первый тяжёлый день не позже 14 дней назад и тяжёлых дней
    из последних 14 не меньше 8. Предлагается один раз (`specialist_offered`)."""
    if db.get(SPECIALIST_KEY):
        return False
    heavy = sorted(d for d, v in ((_day(k), v) for k, v in _severity(db).items()) if d and v >= HEAVY)
    if not heavy or heavy[0] > today - timedelta(days=SPECIALIST_SPAN_DAYS):
        return False
    recent = [d for d in heavy if d > today - timedelta(days=SPECIALIST_SPAN_DAYS)]
    return len(recent) >= SPECIALIST_MIN_DAYS


def repeated_heavy(db, today: date, now: float) -> bool:
    """п. 15: тяжёлая тема повторяется (3 и больше тяжёлых дня из последних 7) — спросить о близких,
    не чаще раза в 7 дней."""
    last = db.get(CLOSE_KEY)
    if isinstance(last, (int, float)) and now - last < CLOSE_PEOPLE_EVERY:
        return False
    days = [d for d, v in ((_day(k), v) for k, v in _severity(db).items())
            if d and v >= HEAVY and d > today - timedelta(days=REPEAT_WINDOW_DAYS)]
    return len(days) >= REPEAT_MIN_DAYS


HINT_CRISIS = _B["HINT_CRISIS"]
HINT_SPECIALIST = _B["HINT_SPECIALIST"]
HINT_CLOSE = _B["HINT_CLOSE"]
# Этап 2 (proactive.py): reply на проверку практики и первый рассказ после вопроса-истории
HINT_PRACTICE = _B["HINT_PRACTICE"]
HINT_DEEPER = _B["HINT_DEEPER"]
# LOG-23 п. 6, 6а: конец разговора — одна догадка без вопроса и крючков; при коротких ответах — тихо и без итогов
HINT_STOP = _B["HINT_STOP"]
HINT_STOP_QUIET = _B["HINT_STOP_QUIET"]


def style_hints(info: dict | None, persona=OWNER) -> list[tuple[str, str]]:
    """Человек сейчас сказал, что сообщение не понравилось или как с ним говорить: коротко принять и дальше писать иначе."""
    said = bool(info) and (
        any(isinstance(c, dict) and c.get("kind") == STYLE for c in info.get("cards") or [])
        or any(isinstance(o, dict) and o.get("category") == STYLE for o in info.get("observations") or [])
    )
    return [("style", persona.fill(_B["HINT_STYLE"]))] if said else []


def server_hints(db, now: float, tz, crisis: bool, persona=OWNER) -> list[tuple[str, str]]:
    """Подсказки сервера в задание сильной модели: [(ключ, текст)]. При кризисе — только кризисная.
    LOG-26 этап 4: шаблоны — через `persona.fill` (гостю — без «Димы», контакты его страны)."""
    if crisis:
        return [("crisis", persona.fill(HINT_CRISIS))]
    today = _today(now, tz)
    out = []
    if needs_specialist(db, today):
        out.append(("specialist", persona.fill(HINT_SPECIALIST)))
    elif repeated_heavy(db, today, now):
        out.append(("close", persona.fill(HINT_CLOSE)))
    return out


def hints_sent(db, hints: list[tuple[str, str]], now: float) -> None:
    """Ответ с подсказками ушёл: «специалист» — больше никогда, «близкие» — не раньше чем через 7 дней,
    прямой вопрос о нужде (LOG-17) — не раньше чем через неделю, о помогшем напомнили — один раз (LOG-58)."""
    keys = {k for k, _ in hints}
    if "specialist" in keys:
        db.set(SPECIALIST_KEY, now)
    if "close" in keys:
        db.set(CLOSE_KEY, now)
    if "need_ask" in keys:
        db.set(NEED_ASK_KEY, now)
    for key in keys:
        name, _, num = key.partition(":")
        if name == "like_help":
            db.set(HELP_REMINDED_KEY, {**_reminded(db), num: now})


def hints_text(hints: list[tuple[str, str]]) -> str:
    return "\n".join(f"- {t}" for _, t in hints)


# --- LOG-17 (советчик, этап 3): ход, глубина, находки -------------------------------------

HINT_MOVE = _B["HINT_MOVE"]
HINT_NO_ADVICE = _B["HINT_NO_ADVICE"]
HINT_NEED_ASK = (_B["HINT_NEED_ASK.1"]
                 + texts.NEED_ASK + _B["HINT_NEED_ASK.2"])
HINT_DEEPER_OK = _B["HINT_DEEPER_OK"]
# LOG-23 п. 1, 2: предложение разобраться — одна из трёх точек «зачем»; сервер подсказывает его только в начале разговора
HINT_INVITE = _B["HINT_INVITE"]
HINT_GOAL_INVITE = _B["HINT_GOAL_INVITE"]
INVITE_ORDER = _B["INVITE_ORDER"]  # построение предложения меняется по дням: одинаковые узнаются как заготовка
HINT_STEP = _B["HINT_STEP"]
HINT_UNKNOWN = _B["HINT_UNKNOWN"]
# SPEC п. 79: обещанное за ответ даём в следующем же сообщении; перед концом разговора о последнем вопросе предупреждаем
# SPEC п. 80: причина из записи не видна — догадка, оговорка и вопрос, а совет в следующем сообщении
HINT_GUESS = _B["HINT_GUESS"]
HINT_OWED, HINT_OWED_UNKNOWN, HINT_OWED_ENTRY = _B["HINT_OWED"], _B["HINT_OWED_UNKNOWN"], _B["HINT_OWED_ENTRY"]
HINT_OWED_NOW = _B["HINT_OWED_NOW"]
HINT_SESSION_STEP = _B["HINT_SESSION_STEP"]
HINT_SESSION_CHOICE = _B["HINT_SESSION_CHOICE"]
HINT_SESSION_NEW = _B["HINT_SESSION_NEW"]
HINT_ASK_LAST, HINT_ASK_ENOUGH = _B["HINT_ASK_LAST"], _B["HINT_ASK_ENOUGH"]
OWED_FOR = 86400  # запись без reply — ответ на вопрос vetka, только если она не позже
SESSION_TTL = OWED_FOR  # активная короткая сессия в обычном потоке действует сутки
OWED_SOON = 2 * 3600  # а так скоро — скорее всего, ответ: не молчим, даже если запись короткая или бытовая
OWED_DROP = ("move", "need_ask", "deeper_ok", "back_off", "goal", "finding", "like_help", "tip", "tip_heavy", "tip_joy")  # обещанное важнее хода
INVITE_UNTIL = 2  # предложение разобраться подсказывается на обменах 1–2 разговора
INVITE_KEY = "invite"  # последнее предложение: {"root": нить, "at": когда, "yes": ответил ли человек}
INVITE_EVERY, INVITE_IGNORED = 2 * 86400, 7 * 86400  # следующее — не раньше; не откликнулся — ещё позже
HINT_BACK_OFF = _B["HINT_BACK_OFF"]
HINT_FINDING = (_B["HINT_FINDING.1"]
                + FINDING_MARK + _B["HINT_FINDING.2"])
HINT_LETTER = _B["HINT_LETTER"]
HINT_PORTRAIT_REPLY = _B["HINT_PORTRAIT_REPLY"]
# п. 273: просьба об идеях, о чём поговорить, — 2–3 темы из памяти; истории на потом — к подсказке (в «Что ты помнишь»
# их нет)
HINT_TOPICS = _B["HINT_TOPICS"]
HINT_TOPICS_SEEDS = _B["HINT_TOPICS.seeds"]
TOPICS_SELF_CONTEXT = _B["TOPICS_SELF_CONTEXT"]
TOPIC_SEEDS = 5
# LOG-53: прямая просьба об идеях, совете или темах в ответе на сообщение vetka (`bot.asks_ideas`) — ответ по существу:
# 2–4 пункта с опорой на записи и датой, вопрос не больше одного и в конце; ход лёгкого слоя не нужен
HINT_IDEAS = _B["HINT_IDEAS"]
# Ответ на эти идеи (reply на сообщение из `marks.IDEAS_MSGS_KEY`) — продолжение просьбы: помочь собрать, а не расспрашивать
HINT_IDEAS_MORE = _B["HINT_IDEAS_MORE"]


def topics_hint(db, persona=OWNER) -> str:
    """Подсказка сервера к ответу на просьбу о темах: `HINT_TOPICS` и до `TOPIC_SEEDS` строк «чего ещё не знаем»."""
    seeds = db.q("SELECT text FROM card WHERE kind='unknown' AND state=? ORDER BY created DESC LIMIT ?", card.LIVE, TOPIC_SEEDS)
    tail = (HINT_TOPICS_SEEDS + "\n".join(f"- {_ws(r['text'])}" for r in seeds)) if seeds else ""
    return persona.fill(HINT_TOPICS) + tail


def _weights(db) -> dict[str, float]:
    raw = db.get(WEIGHTS_KEY)
    raw = raw if isinstance(raw, dict) else {}
    return {m: float(raw[m]) for m in MOVES if isinstance(raw.get(m), (int, float)) and not isinstance(raw[m], bool)}


def weight(db, move: str) -> float:
    return _weights(db).get(move, 1.0)


def react(db, move: str | None, reaction: str) -> None:
    """п. 3: развёрнутый ответ на ход — вес вверх, короткий, смена темы и пропуск сообщения первым — вниз."""
    step = WEIGHT_STEP.get(reaction)
    if move not in MOVES or step is None:
        return
    w = _weights(db)
    w[move] = round(min(max(w.get(move, 1.0) + step, WEIGHT_MIN), WEIGHT_MAX), 3)
    db.set(WEIGHTS_KEY, w)


def weights_line(db) -> str:
    """Строка «Ходы» для лёгкого слоя: на какие ходы он чаще и реже отвечает развёрнуто. Без сдвигов — ""."""
    w = _weights(db)
    more = [m for m in MOVES if w.get(m, 1.0) > 1.0]
    less = [m for m in MOVES if w.get(m, 1.0) < 1.0]
    if not more and not less:
        return ""
    return _B["weights"].format(more=", ".join(more) or "—", less=", ".join(less) or "—")


def choose_move(db, need: str, move: str | None, crisis: bool = False) -> str | None:
    """Ход после проверки сервера: допустимый для нужды остаётся, иначе — допустимый с наибольшим весом (при
    равенстве — первый по `NEED_MOVES`). Кризис — без хода: действует «Если тяжело»."""
    if crisis:
        return None
    allowed = NEED_MOVES.get(need, NEED_MOVES["unclear"])
    if move in allowed:
        return move
    w = _weights(db)
    return max(allowed, key=lambda m: (w.get(m, 1.0), -allowed.index(m)))


def need_ask_due(db, now: float) -> bool:
    last = db.get(NEED_ASK_KEY)
    return not (isinstance(last, (int, float)) and 0 <= now - last < NEED_ASK_EVERY)


HELP_REMIND_EVERY = 7 * 86400  # LOG-58: об одном и том же помогшем совете — не чаще
HINT_TIP = _B["HINT_TIP"]
HINT_HEAVY = _B["HINT_HEAVY"]
HINT_TIP_HEAVY, HINT_TIP_JOY, HINT_TIP_MARK = _B["HINT_TIP_HEAVY"], _B["HINT_TIP_JOY"], _B["HINT_TIP_MARK"]
HINT_BACK, HINT_NO_BACK = _B["HINT_BACK"], _B["HINT_NO_BACK"]
HINT_ANGRY, HINT_SIZE = _B["HINT_ANGRY"], _B["HINT_SIZE"]
FRAME = _B["FRAME"]
HINT_LIKE_HELP = _B["HINT_LIKE_HELP"]
HINT_TAILED = _B["HINT_TAILED"]
HINT_TIP_REPLY = _B["HINT_TIP_REPLY"]
HINT_NOT_SO = _B["HINT_NOT_SO"]


def _reminded(db) -> dict[str, float]:
    raw = db.get(HELP_REMINDED_KEY)
    return {k: v for k, v in raw.items() if isinstance(v, (int, float))} if isinstance(raw, dict) else {}


def heavy_today(db, today: date) -> bool:
    """LOG-58: в этот день была тяжёлая запись."""
    return _severity(db).get(today.isoformat(), 0) >= HEAVY


def _near(db, words: str, now: float, tz) -> bool:
    """Совсем рядом кризис: слова о нём или острое состояние за `crisis_days` последних дней."""
    if crisis_hint(words):
        return True
    since = now - FRAME["crisis_days"] * 86400
    edge = _today(since, tz)
    return any(v >= ACUTE and d and d >= edge for d, v in ((_day(k), v) for k, v in _severity(db).items())) or any(
        crisis_hint(r["text"]) for r in db.q("SELECT text FROM entries WHERE source='tg' AND created >= ? AND created <= ?", since, now))


def _fresh_loss(db, now: float, tz) -> bool:
    """За `loss_days` последних дней был тяжёлый день, в записях которого сказано о потере, и не о давней (`explain.fresh`)."""
    edge = _today(now - FRAME["loss_days"] * 86400, tz)
    days = [k for k, v in _severity(db).items() if v >= HEAVY and (d := _day(k)) and d >= edge]
    return any(explain.fresh(db, r["text"], now, tz, entry=r["id"]) for day in days
               for r in db.q("SELECT id, text FROM entries WHERE source='tg' AND day=?", day))


def frame(db, info: dict | None, words: str, now: float, tz, back: bool = False, asked: bool = False,
          short: bool = True) -> value.Frame:
    """Рамка ответа на слова человека `words` (SPEC п. 62): вес записи, можно ли совет, не злится ли он на кого-то, вернёмся ли к
    предложенному. `info` — разбор лёгкого слоя или None: тогда судим только по словам. `back` — сейчас vetka вообще может
    вернуться (`proactive.can_return`), `asked` — человек прямо попросил совета или идей: отвечаем по существу и после потери, но
    не рядом с кризисом; `short=False` — спокойной короткой записи тоже положен обычный ответ (вопрос вглубь). В кризисе рамки
    нет: там свои правила."""
    info = info or {}
    if info.get("outside") == "whole":
        return value.Frame()
    matter = info.get("outside") == "matter"
    sev, need = info.get("severity") or 0, info.get("need")
    heavy, hurts = sev >= HEAVY, sev >= 1 or not info
    wide = asked and not matter
    asked = not matter and (asked or need == "decide" and value.asks_help(words))
    death = value.own_death(words) or hurts and explain.fresh(db, words, now, tz, info)
    still = _near(db, words, now, tz) or not asked and (death or hurts and _fresh_loss(db, now, tz))
    if heavy or death or asked or info.get("important") or not info and value.grave(words):
        size = "big"
    elif value.unknown(words) or short and info and not matter and not value.nothing_to_tell(words) and sev == 0 and need in FRAME["small_needs"] and "?" not in words and \
            len(words.split()) <= FRAME["small_words"]:
        size = "small"
    else:
        size = "day"
    return value.Frame(size=size, wide=wide, heavy=heavy, still=still, angry=not asked and value.angry(words), joy=need == "joy" and not heavy,
                       back=back and not (heavy or still or need == "joy" or size == "small" or heavy_today(db, _today(now, tz))))


def frame_hints(f: value.Frame, persona=OWNER) -> list[tuple[str, str]]:
    """Рамка ответа — подсказками автору текста; те же правила потом сверяет проверка (`value`)."""
    if not f.size:
        return []
    out = [("size", HINT_SIZE[f.size])]
    if f.angry:
        out.append(("angry", HINT_ANGRY))
    if f.heavy:
        out.append(("heavy", HINT_HEAVY))
    if f.still:
        out.append(("no_advice", HINT_NO_ADVICE))
    elif f.size != "small":
        out.append(("tip_joy", HINT_TIP_JOY) if f.joy else ("tip_heavy", HINT_TIP_HEAVY) if f.heavy else ("tip", HINT_TIP))
        if not f.joy:
            out.append(("tip_mark", HINT_TIP_MARK))
    out.append(("back", HINT_BACK) if f.back else ("no_back", HINT_NO_BACK))
    return [(k, persona.fill(t)) for k, t in out]


def help_hints(db, info: dict, now: float, persona=OWNER) -> list[tuple[str, str]]:
    """LOG-58: что уже помогло этому человеку в похожей ситуации."""
    like = helps.row(db, info.get("like_help"))
    if like is None or like["status"] != "helped" or now - _reminded(db).get(str(like["id"]), 0) < HELP_REMIND_EVERY:
        return []
    return [(f"like_help:{like['id']}", persona.fill(HINT_LIKE_HELP).format(text=_help_line(like)))]


def may_guess(info: dict | None, words: str, f: value.Frame) -> bool:
    """SPEC п. 80: в первом ответе на эту запись причину можно назвать догадкой и спросить, а не советовать сразу. Видна ли причина, решает
    автор ответа; здесь — где спрашивать не о чем или нельзя: радость, короткая спокойная, тяжёлая, кризис и потеря, больной близкий,
    просьба о совете или о деле, прямой вопрос не о причине (на него есть ответ, п. 82), убранное самим человеком и его вина."""
    return bool(info and not info.get("crisis") and info.get("outside") in (None, "none", "part") and f.size in ("day", "big")
                and not (f.heavy or f.still or f.joy) and info.get("need") != "decide" and not value.asks_help(words)
                and not value.asks_else(words) and not (value.grave(words) or value.put_away(words) or value.admits(words)))


def single(db, rows: list) -> bool:
    """Запись — единственное, что человек сказал за сутки: только тогда можно честно сказать «сужу по одному сообщению»."""
    at = rows[-1]["created"]
    return len(rows) == 1 and db.one("SELECT 1 FROM entries WHERE source IN ('tg','wp') AND id != ? AND created > ? AND created <= ?",
                                     rows[0]["id"], at - OWED_FOR, at) is None


def doubted(db) -> bool:
    """В прошлом отклике vetka уже говорила, что может ошибаться: в двух подряд это звучит заготовкой (SPEC п. 80)."""
    last = db.one("SELECT text FROM bot_msgs WHERE kind='echo' ORDER BY at DESC, message_id DESC LIMIT 1")
    return last is not None and value.doubts(last["text"])


TAIL_EVERY = 7 * 86400  # концовка «со временем видно, что вас радует» — не чаще


def tailed(db, now: float) -> bool:
    """За неделю vetka уже кончала сообщение тем, что со временем видно, что человека радует."""
    return any(value.tailed(r["text"]) for r in db.q("SELECT text FROM bot_msgs WHERE at > ? AND text != ''", now - TAIL_EVERY))


def worn_endings(db, now: float) -> list[str]:
    """Подсказки о концовках, которые за последнее время уже звучали."""
    return [HINT_TAILED] * tailed(db, now) + [explain.HINTS[f"worn_{k}"] for k in explain.worn(db, now)]


def tired_hint(db, now: float) -> str:
    """Он устал: не командовать, предложить порадовать себя; что давало ему силы — из выводов по его записям."""
    from . import facts  # импортирует этот модуль

    joys = [t for _, t, good in facts.sure_lines(db) if good][:2]
    return _B["HINT_TIRED"] + (_B["HINT_TIRED.joys"].replace("{items}", "; ".join(joys)) if joys else "")


def guess_hint(one: bool, n: int = 0, persona=OWNER, doubted_: bool = False) -> tuple[str, str]:
    """`one` — запись за сутки одна (`single`). `n` — любое число, своё у каждой записи: по нему чередуются, что сказать о догадке и что раньше,
    вопрос или польза, иначе оговорка становится штампом. `doubted_` — в прошлом отклике она уже была: сейчас без неё."""
    basis, order = _B["HINT_GUESS.one" if one else "HINT_GUESS.more"], _B["HINT_GUESS.order"]
    return "guess", persona.fill(HINT_GUESS.format(basis=_B["HINT_GUESS.skip"] if doubted_ else basis[n % len(basis)], order=order[n // len(basis) % len(order)]))


def move_hints(db, info: dict | None, now: float, f: value.Frame, talk: bool = False, persona=OWNER) -> list[tuple[str, str]]:
    """Подсказки сильной модели по разбору лёгкого слоя: нужда и ход (или прямой вопрос о нужде — раз в неделю и только если человеку
    хоть немного трудно: на спокойной записи он звучит как анкета; в первом ответе вместо него `guess_hint`), рамка ответа `f` (`frame_hints`), что уже помогло
    (`help_hints`, LOG-58), глубина в разговоре, находка. Где совет невозможен или запись короткая и спокойная, ни хода, ни глубины, ни
    находки нет: они зовут объяснять и спрашивать. Нет разбора — только рамка, кризис — []."""
    if not info:
        return frame_hints(f, persona)
    if info.get("crisis"):
        return []
    outside = scope.hints(info.get("outside"), persona)  # SPEC п. 61
    if info.get("outside") == "matter":  # SPEC п. 63: рамка остаётся, а длина и совет — нет: состав в самой подсказке
        return without_tip(frame_hints(f, persona), persona, size=False) + outside
    if info.get("outside") == "whole" or not info.get("move"):
        return outside
    need, framed = info.get("need") or "unclear", frame_hints(f, persona)
    back = [("back_off", persona.fill(HINT_BACK_OFF))] if talk and info.get("reaction") in ("short", "changed") else []
    if f.still or f.size == "small":
        return framed + back + outside
    out = []
    if need == "unclear" and (info.get("severity") or 0) >= 1 and not f.guess and need_ask_due(db, now):
        out.append(("need_ask", persona.fill(HINT_NEED_ASK)))
        framed = without_tip(framed, persona, size=False)
    else:
        out.append(("move", persona.fill(HINT_MOVE).format(need=NEED_LABELS.get(need, need),
                                                           move=persona.fill(MOVE_HINTS[info["move"]]))))
        if like := help_hints(db, info, now, persona):
            framed = without_tip(framed, persona) + like
    out += framed
    if talk and info.get("reaction") == "engaged":
        out.append(("deeper_ok", persona.fill(HINT_DEEPER_OK)))
    out += back
    found = info.get("finding")
    if found:
        out.append(("finding", persona.fill(HINT_FINDING).format(kind=FINDING_LABELS[found["kind"]])))
    return out + outside


TIP_HINTS = ("tip", "tip_heavy", "tip_joy", "tip_mark", "back")


def without_tip(hints: list[tuple[str, str]], persona, size: bool = True) -> list[tuple[str, str]]:
    """Подсказки без разрешения на совет: у этого ответа своя задача. `size=False` — и без длины: она названа в самой задаче."""
    out = [h for h in hints if h[0] not in TIP_HINTS and (size or h[0] != "size")]
    return out if any(k == "no_back" for k, _ in out) or len(out) == len(hints) else [*out, ("no_back", persona.fill(HINT_NO_BACK))]


def settle(f: value.Frame, hints: list[tuple[str, str]]) -> value.Frame:
    """Рамка для проверки по подсказкам, которые ушли автору: возврат поставлен, только если о нём сказано, а шаг разговора
    короткой репликой не мерится."""
    keys = {k for k, _ in hints}
    own = keys & {"step", "invite", "stop", "stop_quiet", "specialist", "close", "owed", "session_step", "session_choice", "session_new",
                  "f21_short", "f21_night", "f21_good"}  # LOG-89: у этих подсказок своя фраза — одной строки ответа не хватит
    return replace(f, back=f.back and "back" in keys, size="day" if own and f.size == "small" else f.size)


def sent_text(db, ids: list[int]) -> str:
    """Текст ушедшего сообщения по id его частей."""
    row = db.one(f"SELECT text FROM bot_msgs WHERE message_id IN ({','.join('?' * len(ids))}) AND text != '' LIMIT 1", *ids) if ids else None
    return row["text"] if row is not None else ""


def note_move(db, ids: list[int], move: str | None, now: float) -> None:
    """Ход ответа под id его сообщений: reply на него — реакция на этот ход (`last_move`). 30 дней."""
    if move not in MOVES or not ids:
        return
    raw = db.get(MOVE_SENT_KEY)
    raw = {k: v for k, v in (raw if isinstance(raw, dict) else {}).items()
           if isinstance(v, dict) and now - (v.get("at") or 0) <= MOVE_SENT_TTL}
    for mid in ids:
        raw[str(mid)] = {"move": move, "at": now}
    db.set(MOVE_SENT_KEY, raw)


def last_move(db, message_id) -> str | None:
    raw = db.get(MOVE_SENT_KEY)
    v = raw.get(str(message_id)) if isinstance(raw, dict) else None
    return v.get("move") if isinstance(v, dict) and v.get("move") in MOVES else None


# конец разговора и цель (LOG-23 п. 6, 6а, 8)

STOP_DROP = ("move", "need_ask", "deeper_ok", "finding", "like_help")  # на стоп-обмене ход этого ответа — конец разговора
GOAL_EVERY = 14 * 86400  # п. 8: напоминание об одной цели — не чаще
GOAL_NEEDS = ("understand", "decide", "remember")  # не при «выговориться», радости и «неясно»
GOAL_CATEGORIES = ("values", "dreams")
HINT_GOAL = _B["HINT_GOAL"]


def last_invite(db) -> dict:
    raw = db.get(INVITE_KEY)
    raw = raw if isinstance(raw, dict) else {}
    return {"root": str(raw.get("root") or ""), "at": raw["at"] if isinstance(raw.get("at"), (int, float)) else None,
            "yes": raw.get("yes") is True}


def invite_ok(db, now: float) -> bool:
    """Можно ли снова предложить разобраться: не в каждом разговоре, а без отклика на прошлое предложение — через неделю."""
    last = last_invite(db)
    return last["at"] is None or now - last["at"] >= (INVITE_EVERY if last["yes"] else INVITE_IGNORED)


def note_invite(db, root, now: float) -> None:
    """vetka предложила разобраться сообщением нити `root`: reply на него ведём по шагам (`HINT_STEP`)."""
    last = last_invite(db)
    db.set(INVITE_KEY, {"root": str(root), "at": now, "yes": last["yes"] and last["root"] == str(root)})


def _drop_back(hints: list[tuple[str, str]], persona) -> list[tuple[str, str]]:
    """В финале с выбором без обещаний вернуться снимаем разрешение `HINT_BACK` и ставим `HINT_NO_BACK`."""
    out = [h for h in hints if h[0] != "back"]
    return out if any(k == "no_back" for k, _ in out) else [*out, ("no_back", persona.fill(HINT_NO_BACK))]


def talk_hints(db, info: dict | None, now: float, tz, crisis: bool, offer: bool, n: int,
               persona=OWNER, root: str | None = None, reply: str = "", f: value.Frame | None = None,
               owed: str = "", asked: int = 0, sess: dict | None = None, context: str = "") -> list[tuple[str, str]]:
    """Подсказки к ответу в разговоре по reply (`jobs.Jobs.talk`, `voice_eval`): сервер, ход лёгкого слоя, цель и
    конец разговора. Кризис — только кризисная (без стопа и цели, LOG-23 допущение 3). На стоп-обмене (`offer`) ход с
    вопросом, глубина и находка снимаются (п. 6: на 5-м обмене — ни одного вопроса): ответ на короткий ответ или смену
    темы (`back_off`) — тихое закрытие без итогов и без цели (п. 6а), иначе — одна догадка (`HINT_STOP`).
    При активной короткой сессии LOG-87 финал единый: выдача результата и тёплый выбор без `HINT_STOP` и `HINT_BACK`.
    `f` — рамка ответа (`frame`); у шага, предложения разобраться и конца разговора совета и своей длины нет (`without_tip`)."""
    if crisis:
        return server_hints(db, now, tz, True, persona)
    f = f or value.Frame()
    owed = "" if f.still else owed  # о потере и рядом с кризисом ни слов, ни действий, даже обещанных
    if owed and f.size == "small":  # короткий ответ на вопрос — не «спокойная запись»: обещанное в 30 слов без совета не уложить
        f = replace(f, size="day")
    plain_ = not (f.still or f.size == "small")
    hints = (server_hints(db, now, tz, False, persona) + style_hints(info, persona) + move_hints(db, info, now, f, talk=True, persona=persona)
             + (goal_hint(db, info, now, persona) if plain_ else []))
    must_deliver, ask_last, _ = session_plan(sess, context, reply, asked) if owed else (True, False, False)
    if owed and must_deliver:
        tpl = HINT_OWED_UNKNOWN if value.unknown(reply) else HINT_OWED_NOW if value.wants_now(reply) else HINT_OWED
        owed_hint = [("owed", persona.fill(tpl).replace("{text}", owed))]
    elif owed:
        turn = (int(sess.get("turns", 1)) + 1) if sess else 2
        owed_hint = [("session_step", persona.fill(HINT_SESSION_STEP).format(turn=turn, text=owed))]
    else:
        owed_hint = []
    if info and info.get("outside") in scope.REFUSED:  # ответ — короткий отказ: ни шага, ни конца разговора
        return hints + owed_hint
    unified_finale = bool(sess is not None and owed and must_deliver and not f.still)
    if owed:
        if root is not None and last_invite(db)["root"] == root:
            db.set(INVITE_KEY, {**last_invite(db), "yes": not value.unknown(reply)})
        hints = [h for h in hints if h[0].partition(":")[0] not in OWED_DROP] + owed_hint
        if must_deliver and not f.still and (unified_finale or not offer):
            hints = _drop_back(hints, persona)
            hints.append(("session_choice", persona.fill(HINT_SESSION_CHOICE)))
    elif value.unknown(reply) and not offer:  # «не знаю»: принимаем и отпускаем, следующее предложение нескоро
        if root is not None and last_invite(db)["root"] == root:
            db.set(INVITE_KEY, {**last_invite(db), "yes": False})
        hints = [h for h in hints if h[0] not in ("move", "need_ask", "deeper_ok", "back_off", "goal", "finding")]
        hints = [*without_tip(hints, persona, size=False), ("unknown", persona.fill(HINT_UNKNOWN))]
    elif not offer and root is not None and last_invite(db)["root"] == root:
        changed = bool(info) and info.get("reaction") == "changed"  # закрыл тему: отпускаем, и следующее предложение нескоро
        db.set(INVITE_KEY, {**last_invite(db), "yes": not changed})
        if not changed and not f.still and (not info or (info.get("severity") or 0) < HEAVY):
            hints = [h for h in hints if h[0] not in ("move", "need_ask", "deeper_ok", "back_off")]
            hints = [*without_tip(hints, persona, size=False), ("step", persona.fill(HINT_STEP))]
    elif not offer and n <= INVITE_UNTIL and any(k == "deeper_ok" for k, _ in hints) and invite_ok(db, now) and not value.grave(reply):
        row = goal_row(db, info) if any(k == "goal" for k, _ in hints) else None
        if row is not None:  # цель и предложение вместе: напоминание о цели к месту, не вместо пользы
            extra = persona.fill(HINT_GOAL_INVITE).format(day=_ddmm(row["day"]), text=_ws(row["text"]).strip("«»\"„“ "))
            hints = [(k, t + extra if k == "goal" else t) for k, t in hints]
        hints = without_tip(hints, persona)
        hints.append(("invite", persona.fill(HINT_INVITE)))
    if offer and not unified_finale:
        quiet = any(k == "back_off" for k, _ in hints) or bool(owed and info and info.get("reaction") in ("short", "changed"))
        drop = STOP_DROP + (("back_off", "goal") if quiet else ())
        hints = without_tip([h for h in hints if h[0].partition(":")[0] not in drop], persona, size=False)
        hints.append(("stop_quiet", persona.fill(HINT_STOP_QUIET).format(n=n)) if quiet
                     else ("stop", persona.fill(HINT_STOP).format(n=n)))
    elif not f.still and not value.unknown(reply) and not any(k == "back_off" for k, _ in hints):
        if asked >= value.ASKED_MAX or (owed and must_deliver and (sess is not None or value.wants_now(reply) or value.warned_last(context))):
            hints.append(("ask_enough", persona.fill(HINT_ASK_ENOUGH)))
        elif ask_last or asked == value.ASKED_MAX - 1 or root is not None and stops_next(db, root, n):
            hints.append(("ask_last", persona.fill(HINT_ASK_LAST)))
    return hints


def _ddmm(day) -> str:
    day = str(day or "")
    return f"{day[8:10]}.{day[5:7]}"


def goal_marks(db) -> dict[str, float]:
    """Когда напоминали о целях: {id строки цели: время}. id строк, которых уже нет в карточке, отбрасываются."""
    raw = db.get(GOAL_KEY)
    if not isinstance(raw, dict) or not raw:
        return {}
    have = {str(r["id"]) for r in db.q("SELECT id FROM card WHERE kind='goal' AND state=?", card.LIVE)}
    return {k: float(v) for k, v in raw.items() if k in have and isinstance(v, (int, float)) and not isinstance(v, bool)}


def goal_row(db, info: dict | None):
    """Строка карточки `goal` по номеру `goal` лёгкого слоя. Нет или другой вид — None."""
    gid = (info or {}).get("goal")
    if not isinstance(gid, int) or isinstance(gid, bool) or gid <= 0:
        return None
    r = db.one("SELECT * FROM card WHERE id=? AND kind='goal' AND state=?", gid, card.LIVE)
    if r is None:
        return None
    d, hm = card.row_day_time(db, r)
    return {"id": r["id"], "entry_id": card.primary_entry_id(r), "day": d, "time": hm, "person": r["person"], "text": r["text"]}


def goal_hint(db, info: dict | None, now: float, persona=OWNER) -> list[tuple[str, str]]:
    """п. 8: напоминание о его цели — только когда разговор про неё (`goal`), при нужде «разобраться», «решить» или
    «вспомнить», не в острый момент (тяжесть `ACUTE`), без кризиса, не о человеке с открытой тяжёлой нитью и не чаще раза в 14 дней
    на цель. Иначе — []."""
    if not info or info.get("crisis") or info.get("need") not in GOAL_NEEDS:
        return []
    sev = info.get("severity")
    if isinstance(sev, int) and sev >= ACUTE:  # п. 8 «не в острый момент»: 3 — острое состояние
        return []
    row = goal_row(db, info)
    if row is None or mentions(f"{row['person']} {row['text']}", hot_people(db)):
        return []
    last = goal_marks(db).get(str(row["id"]))
    if last is not None and 0 <= now - last < GOAL_EVERY:
        return []
    return [("goal", persona.fill(HINT_GOAL).format(text=_ws(row["text"]).strip("«»\"„“ "), day=_ddmm(row["day"])))]


def goal_used(html: str, goal) -> bool:
    """Напоминание о цели ушло — в ответе есть её дата «ДД.ММ» (п. 8: его словами и с датой)."""
    return goal is not None and _ddmm(goal["day"]) in (html or "")


def goal_markup(db, html: str, goal, markup: dict | None = None, today: str = "") -> dict | None:
    """Под напоминанием о цели — кнопка «📖 Запись ДД.ММ» на запись-источник строки портрета (`src:<id>`, как у
    находки). Даты в ответе нет, записи уже нет или она сегодняшняя (LOG-90: кнопка на только что сказанное не нужна)
    — `markup` как был."""
    if not goal_used(html, goal) or str(goal["day"]) == today:
        return markup
    if db.one("SELECT 1 FROM entries WHERE id=? AND source IN ('tg','wp')", goal["entry_id"]) is None:
        return markup
    row = [{"text": texts.SOURCE_BUTTON.format(day=_ddmm(goal["day"])),
            "callback_data": f"{SOURCE_PREFIX}:{goal['entry_id']}"}]
    return {"inline_keyboard": [*(markup or {}).get("inline_keyboard", []), row]}


def mark_goal(db, goal, now: float) -> None:
    """Напоминание о цели ушло: следующее об этой цели — не раньше чем через 14 дней (`GOAL_KEY`)."""
    raw = goal_marks(db)
    raw[str(goal["id"])] = now
    db.set(GOAL_KEY, raw)


# находки (п. 7, 8, 15): дословная цитата с датой, вставляет сервер

def _ws(text) -> str:
    return " ".join(str(text or "").split())


def verify_finding(db, f: dict | None, archive_ids: set[int], now: float) -> dict | None:
    """Находка модели → проверенная или None: запись из выданного архива (`archive_ids`) ещё есть и написана
    владельцем, цитата 15–300 знаков дословно входит в её текст (пробелы нормализуются), вид из `FINDING_KINDS`,
    противоречие — не чаще раза в 30 дней; о человеке с открытой тяжёлой нитью (`hot_people`) находок нет."""
    if not isinstance(f, dict):
        return None
    eid, kind, quote = f.get("entry_id"), f.get("kind"), _ws(f.get("quote")).strip("«»\"„“ ")
    if not isinstance(eid, int) or isinstance(eid, bool) or eid not in archive_ids or kind not in FINDING_KINDS:
        return None
    if not FINDING_MIN <= len(quote) <= FINDING_MAX:
        return None
    row = db.one("SELECT day, time, text FROM entries WHERE id=? AND source IN ('tg','wp')", eid)
    if row is None or quote not in _ws(row["text"]):
        return None
    if mentions(row["text"], hot_people(db)):  # вся запись-источник, не только цитата
        return None
    if kind == "contradiction":
        last = db.get(CONTRADICTION_KEY)
        if isinstance(last, (int, float)) and 0 <= now - last < CONTRADICTION_EVERY:
            return None
    return {"entry_id": eid, "quote": quote, "kind": kind, "day": row["day"], "time": row["time"]}


def source_markup(db, html: str, finding: dict | None, markup: dict | None = None,
                  today: str = "") -> dict | None:
    """Находка ушла в `html` → к `markup` добавляется отдельный ряд с кнопкой «📖 Запись <ДД.ММ>» (п. 7: ссылка на
    запись-источник; у сообщений личного чата нет ссылок t.me, поэтому кнопка присылает запись, `send_source`).
    Записи-источника уже нет или она не владельца (удалили, пока писался текст) — кнопки нет, `markup` как был."""
    if not finding_used(html, finding) or str(finding.get("day")) == today:
        return markup
    if db.one("SELECT 1 FROM entries WHERE id=? AND source IN ('tg','wp')", finding.get("entry_id")) is None:
        return markup
    day = str(finding["day"])  # ГГГГ-ММ-ДД → ДД.ММ
    row = [{"text": texts.SOURCE_BUTTON.format(day=f"{day[8:10]}.{day[5:7]}"),
            "callback_data": f"{SOURCE_PREFIX}:{finding['entry_id']}"}]
    return {"inline_keyboard": [*(markup or {}).get("inline_keyboard", []), row]}


async def send_source(db, tg, chat_id: int, entry_id) -> bool:
    """Запись-источник находки или строки портрета → в чат её текст с датой, reply на её сообщение (тап по цитате
    открывает оригинал; сообщения нет — без reply). False — записи нет (удалена) или она не владельца."""
    if not isinstance(entry_id, int) or isinstance(entry_id, bool):
        return False
    row = db.one("SELECT day, time, text, tg_msg_id FROM entries WHERE id=? AND source IN ('tg','wp')", entry_id)
    if row is None:
        return False
    chunks = split_text(texts.SOURCE_ENTRY.format(day=row["day"], time=row["time"], text=(row["text"] or "").strip()))
    first = None
    for chunk in chunks:  # LOG-62: все части — в один чат
        with bots.near(chat_id, first) if first is not None else contextlib.nullcontext():
            msg = await tg.send_message(chat_id, chunk, reply_to=row["tg_msg_id"] if first is None else None)
        first = first if first is not None else msg["message_id"]
    return True


def finding_html(f: dict) -> str:
    return f"<blockquote>{html_mod.escape(f['quote'], quote=False)}\n— {f['day']}, {f['time']}</blockquote>"


def insert_finding(html: str, finding: dict | None) -> str:
    """Первая метка `{{FINDING}}` → дословная цитата с датой; остальные метки и метка без находки — удаляются."""
    if FINDING_MARK not in (html or ""):
        return html
    head, _, tail = html.partition(FINDING_MARK)
    block = finding_html(finding) if finding else ""
    return (head + block + tail.replace(FINDING_MARK, "")).strip()


def finding_used(html: str, finding: dict | None) -> bool:
    return bool(finding) and finding_html(finding) in (html or "")


def mark_finding(db, finding: dict, roots: list[str], now: float) -> None:
    """Находка ушла: разговор (`roots` — корни `state.talk`) больше находок не получит; противоречие — отметка 30 дней."""
    st = _talk(db)
    for root in roots:
        r = st["roots"].get(str(root)) if isinstance(st["roots"].get(str(root)), dict) else {}
        st["roots"][str(root)] = {**r, "finding": True, "at": now}
    db.set(TALK_KEY, st)
    if finding.get("kind") == "contradiction":
        db.set(CONTRADICTION_KEY, now)


def root_had_finding(db, root) -> bool:
    r = _talk(db)["roots"].get(str(root))
    return isinstance(r, dict) and r.get("finding") is True


def log_triage(db, mode: str, entry_ids: list[int], need: str, move: str | None, model_move: str | None,
               reaction: str, finding_raw: dict | None, finding: dict | None, now: float) -> None:
    """Разбор лёгкого слоя для отладки (`triage_log`, 30 дней): в журнал и владельцу не идёт. Без своей транзакции."""
    ids = list(entry_ids)
    if isinstance(finding_raw, dict) and isinstance(finding_raw.get("entry_id"), int) \
            and finding_raw["entry_id"] not in ids:
        ids.append(finding_raw["entry_id"])  # удаление записи находки стирает и разбор
    db.ins("INSERT INTO triage_log(at, mode, entry_ids, need, move, model_move, reaction, finding, finding_ok) "
           "VALUES(?,?,?,?,?,?,?,?,?)", now, mode, json.dumps(ids), need or "", move or "", model_move or "",
           reaction or "", json.dumps(finding_raw, ensure_ascii=False) if finding_raw else "", 1 if finding else 0)


# карточка / портрет (LOG-85 этап 3)

def _norm_obs(text) -> str:
    return card.norm(text)


def mark_portrait_dirty(db) -> None:
    card.mark_portrait_dirty(db)


def is_goal(category, text) -> bool:
    """Его цель в карточке: values/dreams/goal его словами в «…»."""
    return category in (*GOAL_CATEGORIES, "goal") and str(text or "").lstrip().startswith("«")


def _apply_observations(db, items: list, entry_ids: set[int], now: float) -> None:
    """Совместимость со старым форматом `observations` (тесты/импорт): переводит в строки `card`."""
    taken = 0
    for o in items:
        if taken >= OBSERVATIONS_MAX:
            break
        if not isinstance(o, dict):
            continue
        eid, cat, text = o.get("entry_id"), o.get("category"), _clip(o.get("text"), OBS_CHARS)
        if not isinstance(eid, int) or isinstance(eid, bool) or eid not in entry_ids or cat not in PORTRAIT_CATEGORIES:
            continue
        src = db.one("SELECT day, time, text FROM entries WHERE id=?", eid)
        if src is None:
            continue
        kind = card.LEGACY_CAT_TO_KIND.get(cat, "unknown")
        person = _clip(o.get("person"), PERSON_CHARS)
        rep = o.get("replaces") if isinstance(o.get("replaces"), int) and not isinstance(o.get("replaces"), bool) else 0
        meta: dict = {"old_cat": cat, "day": src["day"], "time": src["time"], "text_eid": eid}
        if cat == "sore":
            meta["sore"] = True
        src_kind = card.SAID if (cat == STYLE or is_goal(cat, text)) and card.verified_quote(text, src["text"]) else card.GUESS
        if kind == "drain" and person and not meta.get("sore"):
            meta["sore_person"] = person
            person = ""
        cid = card.add(db, kind, text, person=person, source=src_kind, src=[eid], confirmed=src["day"],
                       meta=meta, replaces=rep, now=now)
        if cid is not None:
            taken += 1


def _card_as_portrait(db, r) -> dict:
    meta = card.parse_meta(r["meta"])
    d, hm = card.row_day_time(db, r)
    cat = meta.get("old_cat") or r["kind"]
    return {
        "id": r["id"],
        "entry_id": card.primary_entry_id(r),
        "day": d,
        "time": hm,
        "category": cat,
        "kind": r["kind"],
        "person": r["person"],
        "text": r["text"],
        "reason": r["reason"],
        "source": r["source"],
        "times": r["times"],
        "created": r["created"],
        "updated": r["updated"],
    }


def portrait_rows(db, first: bool = False, since: float | None = None) -> list:
    """Строки карточки для отчёта и совместимости (без `pending`). `first` — без больных тем. Черты первой не озвучиваем (LOG-91)."""
    return [_card_as_portrait(db, r) for r in card.rows(db, state=card.LIVE, first=first, since=since) if r["kind"] != card.TRAIT]


def portrait_block(rows: list, numbered: bool = True) -> str:
    """Строки карточки для модели / отчёта."""
    out, used = [], 0
    for r in rows[:PORTRAIT_MAX_LINES]:
        who = f" ({r['person']})" if r["person"] else ""
        cat = r["category"] if "category" in r.keys() else r["kind"]
        day = r["day"] if "day" in r.keys() else r["confirmed"]
        line = (_B["portrait_line"].format(id=r["id"]) if numbered else "- ") + f"{cat}{who}: {r['text']} ({day})"
        if used + len(line) > PORTRAIT_MAX_CHARS:
            break
        out.append(line)
        used += len(line) + 1
    return "\n".join(out)


def portrait_wrong(db, pid, now: float) -> bool:
    return card.mark_wrong(db, pid, now)


def portrait_forget(db, pid, now: float | None = None) -> bool:
    return card.remove(db, pid, now)


def portrait_restore(db, pid, now: float) -> bool:
    return card.restore(db, pid, now)


def help_forget(db, hid, now: float) -> bool:
    return card.remove(db, hid, now)


def help_restore(db, hid, now: float) -> bool:
    return card.restore(db, hid, now)


# Мысль в шапке мини-приложения (LOG-49): спокойные виды карточки, без людей из больных тем
THOUGHT_KINDS = ("helps", "goal", "joy")


def head_thought(db, today: date) -> dict | None:
    """Одна мысль «что vetka заметила недавно» для шапки: спокойная строка карточки не о людях из больных тем,
    иначе активная практика. Без тяжёлого."""
    sev = sorted(((d, v) for d, v in ((_day(k), v) for k, v in _severity(db).items()) if d and d <= today))
    if (sev and sev[-1][1] >= HEAVY) or hot_people(db):
        return None
    sore = sore_people(db)
    for r in card.rows(db, kind=THOUGHT_KINDS, state=card.LIVE, first=True):
        if r["source"] == card.GUESS:
            continue
        if not (r["person"] and _norm_obs(r["person"]) in sore) and not mentions(r["text"], sore):
            return {"kind": "portrait", "text": r["text"]}
    practices = active_practices(db)
    if practices:
        return {"kind": "practice", "text": practices[-1]["text"]}
    return None


def sore_people(db) -> set[str]:
    """Люди из больных тем карточки и люди с открытой тяжёлой нитью (`hot_people`)."""
    out = {_norm_obs(p) for p in hot_people(db)}
    for r in db.q("SELECT person, meta FROM card WHERE state=?", card.LIVE):
        meta = card.parse_meta(r["meta"])
        if meta.get("sore"):
            for p in (r["person"], meta.get("sore_person") or ""):
                if p:
                    out.add(_norm_obs(p))
    return out


HEAVY_THREAD = re.compile(_B["HEAVY_THREAD"], re.I)
KIN = card.KIN
_KIN_STEMS = card._KIN_STEMS
_person_re = card._person_re
mentions = card.mentions


HEALTH_ROWS, HEALTH_DAYS = 200, 60


def health(db, now: float):
    """Что о больном из его записей уже неизвестно (`value.health`)."""
    return value.health(db.q("SELECT text, created FROM entries WHERE source='tg' AND created > ? AND created <= ? ORDER BY created DESC LIMIT ?",
                             now - HEALTH_DAYS * 86400, now, HEALTH_ROWS), now)


def is_return_thread(text) -> bool:
    return card.is_return_thread(text)


def hot_people(db) -> set[str]:
    """Люди, о которых есть открытый тяжёлый план: текст подходит под `HEAVY_THREAD` или запись в `heavy_entries`."""
    heavy_ids = {r["entry_id"] for r in db.q("SELECT entry_id FROM heavy_entries")}
    texts_ = []
    for r in db.q("SELECT text, src FROM card WHERE kind='plan' AND state=?", card.LIVE):
        if is_return_thread(r["text"]):
            continue
        if HEAVY_THREAD.search(r["text"] or "") or (heavy_ids & set(card.parse_src(r["src"]))):
            texts_.append(r["text"])
    if not texts_:
        return set()
    people = set(KIN) | {r["person"] for r in db.q("SELECT DISTINCT person FROM card WHERE person != '' AND state=?", card.LIVE)}
    return {p for p in people if any(mentions(t, [p]) for t in texts_)}


# «сказать близким» (п. 10, 11): черновик до нажатия кнопки; бот письмо никому не отправляет

def save_letter(db, token: str, who: str, text: str, person: str, now: float) -> None:
    """Черновик под кнопками письма: кому (в дательном падеже), текст, человек из портрета. 30 дней (`cleanup`)."""
    raw = db.get(LETTERS_KEY)
    raw = raw if isinstance(raw, dict) else {}
    raw[token] = {"who": who, "text": text, "person": person, "at": now}
    db.set(LETTERS_KEY, raw)


def take_letter(db, token: str) -> dict | None:
    """Черновик по кнопке — один раз: после нажатия кнопки исчезают, второго нажатия нет."""
    raw = db.get(LETTERS_KEY)
    if not isinstance(raw, dict) or not isinstance(raw.get(token), dict):
        return None
    letter = raw.pop(token)
    db.set(LETTERS_KEY, raw)
    return letter


def close_people(db) -> dict[str, float]:
    raw = db.get(CLOSE_PEOPLE_KEY)
    return {k: float(v) for k, v in raw.items() if isinstance(v, (int, float))} if isinstance(raw, dict) else {}


def mark_close_person(db, person: str, now: float) -> None:
    """«Сказать близким» этому человеку предлагали или он ответил «Отправлю сам» / «Не сейчас»: следующее
    предложение — не раньше чем через 2 недели (`proactive`)."""
    key = _norm_obs(person)
    if not key:
        return
    raw = close_people(db)
    raw[key] = now
    db.set(CLOSE_PEOPLE_KEY, raw)


# лёгкий слой перед сообщением первым (п. 15, схема ответа)

PLAN_SCHEMA = {
    "type": "object",
    "properties": {"need": {"type": "string", "enum": list(NEEDS)}, "move": {"type": "string", "enum": list(MOVES)},
                   "sore": {"type": "boolean"}},
    "required": ["need", "move", "sore"],
    "additionalProperties": False,
}
PLAN_FORMAT = {"type": "json_schema", "schema": PLAN_SCHEMA}
PLAN_PROMPT = behavior.text("memory/PLAN_PROMPT.md")
# План по умолчанию: сбой лёгкого слоя, порог 80 % или `practice` без вызова (нужда и ход заданы договорённостью)
MOVE_DEFAULT = {"event": ("understand", "scene"), "practice": ("decide", "practice"),
                "finding": ("understand", "other_view"),
                "story": ("remember", "ask_story"), "close": ("understand", "unsaid"),
                "chapter": ("remember", "his_important"), "portrait": ("remember", "his_important"),
                # LOG-58
                "first": ("understand", "other_view"), "now": ("understand", "other_view"),
                "week1": ("understand", "his_important"), "week3": ("understand", "repeat"), "insight": ("understand", "repeat")}
PLAN_MAX_OUTPUT = 4000
PLAN_BODY_CHARS = 6000


def default_plan(kind: str) -> dict:
    need, move = MOVE_DEFAULT.get(kind, ("unclear", "be_with"))
    return {"need": need, "move": move, "sore": False, "model": False}


async def plan_proactive(advisor, kind: str, body: str, call_model: bool = True, log_it: bool = True,
                         entry_ids: list[int] | tuple = ()) -> dict:
    """Нужда, ход и больная тема перед сообщением первым → {"need", "move", "sore", "model"}; разбор — в
    `triage_log` (`proactive:<вид>`, кроме `log_it=False` — dry-run) с `entry_ids` записей повода: удаление любой из
    них стирает разбор. `call_model=False` (порог 80 %, `practice`) или сбой — план по умолчанию."""
    db = advisor.db
    now = advisor.clock()
    plan = default_plan(kind)
    model_move = ""
    if call_model:
        m = advisor.models
        text = (body or "")[:PLAN_BODY_CHARS]
        try:
            out = await advisor.call(m.light, PLAN_PROMPT, _B["plan_kind"].format(kind=kind) + text, PLAN_MAX_OUTPUT,
                                     m.light_effort, TRIAGE_TIMEOUT, output_format=PLAN_FORMAT, task="plan")
            data = json.loads(out)
            if not isinstance(data, dict):
                raise ValueError("not an object")
            need = data.get("need") if data.get("need") in NEEDS else plan["need"]
            model_move = data.get("move") if data.get("move") in MOVES else ""
            plan = {"need": need, "move": choose_move(db, need, model_move), "sore": data.get("sore") is True,
                    "model": True}
        except Exception as e:  # BudgetExhausted, AdvisorError, JSON: сообщение не теряется
            log.warning("memory: plan %s: %s", kind, type(e).__name__)
    if log_it:
        log_triage(db, f"proactive:{kind}", list(entry_ids), plan["need"], plan["move"], model_move, "", None, None, now)
    return plan


def plan_hint(plan: dict, persona=OWNER) -> str:
    """Строка задания сильной модели по плану сообщения первым."""
    return persona.fill(HINT_MOVE).format(need=NEED_LABELS.get(plan["need"], plan["need"]),
                                          move=persona.fill(MOVE_HINTS[plan["move"]]))


# находка недели (п. 9): высокий порог

WEEKLY_SCHEMA = {
    "type": "object",
    "properties": {"entry_id": {"type": "integer"}, "quote": {"type": "string"},
                   "kind": {"type": "string", "enum": list(FINDING_KINDS) + ["none"]},
                   "strength": {"type": "integer", "enum": [0, 1, 2, 3]}},
    "required": ["entry_id", "quote", "kind", "strength"],
    "additionalProperties": False,
}
WEEKLY_FORMAT = {"type": "json_schema", "schema": WEEKLY_SCHEMA}
WEEKLY_PROMPT = behavior.text("memory/WEEKLY_PROMPT.md")
WEEKLY_STRENGTH = 3


async def pick_weekly_finding(advisor, now_text: str, archive: list, log_it: bool = True,
                              entry_ids: list[int] | tuple = ()) -> dict | None:
    """Находка недели: лёгкий слой с высоким порогом (`strength` 3) и проверка цитаты сервером. Нет — None.
    `entry_ids` — записи нитей, от которых искали: в разбор вместе с записью-источником находки."""
    db = advisor.db
    now = advisor.clock()
    if not archive:
        return None
    m = advisor.models
    body = now_text + _B["weekly_archive"] + "\n\n".join(
        _B["entry"].format(id=a["entry_id"], day=a["day"], time=a["time"], text=a["text"]) for a in archive)
    try:
        out = await advisor.call(m.light, WEEKLY_PROMPT, body, PLAN_MAX_OUTPUT, m.light_effort, TRIAGE_TIMEOUT,
                                 output_format=WEEKLY_FORMAT, task="weekly")
        data = json.loads(out)
        if not isinstance(data, dict):
            raise ValueError("not an object")
    except Exception as e:
        log.warning("memory: weekly finding: %s", type(e).__name__)
        return None
    found = verify_finding(db, data, {a["entry_id"] for a in archive}, now) \
        if data.get("strength") == WEEKLY_STRENGTH else None
    if log_it:
        log_triage(db, "weekly_finding", list(entry_ids), "", "", "", "", data if data.get("entry_id") else None, found, now)
    return found


# --- разговор по reply (п. 1) ------------------------------------------------------------

def _talk(db) -> dict:
    raw = db.get(TALK_KEY)
    raw = raw if isinstance(raw, dict) else {}
    msgs = raw.get("msgs") if isinstance(raw.get("msgs"), dict) else {}
    roots = raw.get("roots") if isinstance(raw.get("roots"), dict) else {}
    out = {"msgs": msgs, "roots": roots}
    if isinstance(raw.get("session"), dict):
        out["session"] = raw["session"]
    return out


def session_plan(sess: dict | None, context: str, reply: str, asked: int) -> tuple[bool, bool, bool]:
    """План следующего хода короткого разговора (LOG-87) → (дать результат сейчас, предупредить о последнем вопросе, серия из нескольких вопросов).
    Учитывает обещанное число вопросов `plan_q` (1, 2 или 3) и общий потолок `SESSION_MAX`."""
    next_turn = (int(sess.get("turns", 1)) + 1) if sess else 2
    if sess is not None:
        raw_q = sess.get("plan_q")
        plan_q = int(raw_q) if isinstance(raw_q, int) and raw_q >= 1 else (3 if sess.get("multi") else 1)
    else:
        plan_q = value.planned_questions(context)
    plan_q = min(max(plan_q, 1), value.ASKED_MAX)
    multi = plan_q > 1
    warned = bool(sess and sess.get("warned")) or value.warned_last(context)
    total_asked = max(asked, int(sess.get("asked", 0)) if sess else 0)
    must_deliver = (bool(sess and sess.get("force")) or value.unknown(reply) or value.wants_now(reply) or warned
                    or total_asked >= plan_q or total_asked >= value.ASKED_MAX or next_turn >= SESSION_MAX)
    ask_last = not must_deliver and (total_asked >= plan_q - 1 or total_asked >= value.ASKED_MAX - 1 or next_turn >= SESSION_MAX - 1)
    return must_deliver, ask_last, multi


def _session_alive(db, sess, now: float, status: str, ttl: float) -> dict | None:
    from . import marks

    if not isinstance(sess, dict) or sess.get("status") != status:
        return None
    at = sess.get("at")
    if not isinstance(at, (int, float)) or isinstance(at, bool) or not (0 <= now - at <= ttl):
        return None
    q = marks.quote_for(db, sess.get("last_msg"), now)
    return dict(sess) if q is not None and q.text.strip() else None


def active_session(db, now: float, root: str | None = None) -> dict | None:
    """Активная короткая сессия (LOG-87): ждёт ответа человека, в пределах `SESSION_TTL` и текст последнего сообщения цел."""
    sess = _session_alive(db, _talk(db).get("session"), now, "active", SESSION_TTL)
    if sess is None or root is not None and str(sess.get("root")) != str(root):
        return None
    return sess


def paused_session(db, now: float, within: float = OWED_SOON) -> dict | None:
    """Сессия сразу после выдачи результата и выбора: ждёт только инициативы человека."""
    return _session_alive(db, _talk(db).get("session"), now, "paused", within)


def session_context(db, sess: dict, now: float) -> tuple[str, list[tuple[str, str]]]:
    """Последнее сообщение vetka в сессии и история разговора до него (LOG-87)."""
    from . import marks

    q = marks.quote_for(db, sess.get("last_msg"), now)
    return (q.text.strip() if q is not None else ""), talk_history(db, sess.get("root"), sess.get("last_msg"), now)


def session_owed(db, sess: dict, now: float) -> str:
    """Что vetka обещала в этой сессии: сначала исходное обещание `promise_msg`, иначе поиск по нити в `bot_msgs`."""
    from . import marks

    root = str(sess.get("root") or "")
    mids: list = [sess.get("promise_msg"), int(root) if root.isdigit() else None, sess.get("last_msg")]
    log_ = (_talk(db)["roots"].get(root) or {}).get("log") or []
    for kind, val in log_:
        if kind == "m" and isinstance(val, list) and val:
            mids.append(val[0])
    seen: set[int] = set()
    for mid in mids:
        if not isinstance(mid, int) or mid in seen:
            continue
        seen.add(mid)
        q = marks.quote_for(db, mid, now)
        if q is not None and (owed := value.owes(q.text)):
            return owed
    return ""


def session_start(db, root: str, msg_ids: list[int], entry_id: int | None, text: str, now: float) -> None:
    """Начать короткую сессию (сообщение 1 из 3–5): в `state.talk` только id, счётчики и статус."""
    if not msg_ids:
        return
    st = _talk(db)
    root = str(root)
    root_st = st["roots"].get(root) if isinstance(st["roots"].get(root), dict) else {}
    items = [x for x in root_st.get("log") or [] if isinstance(x, list) and len(x) == 2]
    if not items:
        if entry_id is not None:
            items.append(["e", entry_id])
        items.append(["m", list(msg_ids)])
    root_st["at"] = now
    root_st["log"] = items[-HISTORY_KEEP:]
    st["roots"][root] = root_st
    plan_q = value.planned_questions(text)
    st["session"] = {
        "root": root, "promise_msg": msg_ids[0], "last_msg": msg_ids[0], "turns": 1, "asked": 1,
        "plan_q": plan_q, "multi": plan_q > 1, "warned": value.warned_last(text),
        "status": "active", "at": now, "entry_id": entry_id or 0,
    }
    db.set(TALK_KEY, st)


def session_advance(db, root: str, msg_ids: list[int], entry_id: int | None, text: str, delivered: bool, now: float,
                    expected_last: int | None = None) -> None:
    """Продвинуть активную сессию на следующее сообщение vetka; при выдаче результата перевести в `paused`."""
    if not msg_ids:
        return
    st = _talk(db)
    prev = st.get("session") if isinstance(st.get("session"), dict) else {}
    if str(prev.get("root")) != str(root) or prev.get("status") != "active" or (
            expected_last is not None and prev.get("last_msg") != expected_last):
        return
    turns = min(SESSION_MAX, int(prev.get("turns", 1)) + 1)
    asked = int(prev.get("asked", 1)) + (0 if delivered else (1 if value.asks(text) or value.owes(text) else 0))
    status = "paused" if delivered else "active"
    raw_q = prev.get("plan_q")
    plan_q = int(raw_q) if isinstance(raw_q, int) and raw_q >= 1 else (3 if prev.get("multi") else 1)
    st["session"] = {
        "root": str(root), "promise_msg": prev.get("promise_msg", msg_ids[0]), "last_msg": msg_ids[0],
        "turns": turns, "asked": asked, "plan_q": plan_q, "multi": plan_q > 1,
        "warned": False if status == "paused" else value.warned_last(text), "force": bool(prev.get("force")) and not delivered,
        "status": status, "at": now, "entry_id": entry_id or int(prev.get("entry_id", 0)),
    }
    db.set(TALK_KEY, st)


def session_force(db, sess: dict) -> None:
    """Сохранить обязанность дать результат при сбое до следующего сообщения человека."""
    st = _talk(db)
    current = st.get("session")
    if isinstance(current, dict) and current.get("status") == "active" and current.get("root") == sess.get("root") and current.get("last_msg") == sess.get("last_msg"):
        current["force"] = True
        db.set(TALK_KEY, st)


def session_close(db, now: float) -> None:
    """Снять активную или ожидающую сессию: кризис, тишина, закрытие темы или новая инициатива."""
    st = _talk(db)
    if "session" in st:
        st.pop("session", None)
        db.set(TALK_KEY, st)


def talk_turn(db, message_id) -> tuple[str, int, bool]:
    """Владелец ответил на сообщение бота `message_id` → (нить, номер обмена, предложить остановиться).

    Нить — первое сообщение бота разговора; ответ советчика наследует её (`talk_register`). Жёсткого стопа нет:
    после 5-го обмена предложение остановиться, дальше — не чаще чем через 5 обменов."""
    st = _talk(db)
    known = st["msgs"].get(str(message_id))
    root = str(known["root"]) if isinstance(known, dict) and known.get("root") is not None else str(message_id)
    n = (known.get("n", 0) if isinstance(known, dict) else 0) + 1
    return root, n, _stops(st, root, n)


def _stops(st: dict, root: str, n: int) -> bool:
    offered = (st["roots"].get(root) or {}).get("offered") or 0
    return n >= OFFER_STOP_FROM and n - offered >= OFFER_STOP_EVERY


def stops_next(db, root: str, n: int) -> bool:
    """Следующий обмен — уже конец разговора."""
    return _stops(_talk(db), root, n + 1)


def promised(db, root: str | None, talk_to, context: str, reply: str) -> str:
    """Что vetka обещала за ответ в сообщении `context`, на которое человек ответил (`value.owes`). Уже ответила на прежний reply к нему или
    человек сам закрыл тему — "". Отдельно ничего не храним: обещание — в самом сообщении."""
    owed = value.owes(context)
    if not owed or value.closes(reply):
        return ""
    log_ = (_talk(db)["roots"].get(str(root)) or {}).get("log") or []
    at = [i for i, x in enumerate(log_) if isinstance(x, list) and len(x) == 2 and x[0] == "m" and isinstance(x[1], list)
          and str(talk_to) in map(str, x[1])]
    return "" if at and any(x[0] == "m" for x in log_[at[0] + 1:]) else owed


def promised_last(db, rows: list, now: float, within: float = OWED_FOR) -> str:
    """То же для новой записи без reply: обещанное в последнем сообщении vetka не старше `within`, если после него человек ещё не писал."""
    first = min(r["created"] for r in rows)
    last = db.one("SELECT message_id, text, at FROM bot_msgs WHERE text != '' AND kind != 'stub' AND at <= ? ORDER BY at DESC LIMIT 1", now)
    if last is None or last["at"] > first or first - last["at"] > within or value.closes("\n".join(r["text"] or "" for r in rows)):
        return ""
    ids = {r["id"] for r in rows}
    if any(r["id"] not in ids for r in db.q("SELECT id FROM entries WHERE source='tg' AND created >= ? AND created <= ?", last["at"], now)):
        return ""
    return value.owes(last["text"])


def talk_register(db, root: str, n: int, ids: list[int], offered: bool, now: float) -> None:
    """Ответ советчика `ids` — обмен `n` нити `root`. Пометки старше 30 дней удаляются."""
    st = _talk(db)
    st["msgs"] = {k: v for k, v in st["msgs"].items() if isinstance(v, dict) and now - (v.get("at") or 0) <= TALK_TTL}
    for mid in ids:
        st["msgs"][str(mid)] = {"root": root, "n": n, "at": now}
    root_st = st["roots"].get(root) if isinstance(st["roots"].get(root), dict) else {}
    root_st["at"] = now
    if offered:
        root_st["offered"] = n
    st["roots"][root] = root_st
    st["roots"] = {k: v for k, v in st["roots"].items() if isinstance(v, dict) and now - (v.get("at") or 0) <= TALK_TTL}
    db.set(TALK_KEY, st)


HISTORY_MAX = 10  # LOG-53: реплик разговора перед моделью, вместе с сообщением, на которое ответили
HISTORY_KEEP = 12  # пометок в нити: с запасом на ответ на старое сообщение


def talk_log(db, root: str, talk_to, entry_id: int | None, ids: list[int]) -> None:
    """LOG-53: обмен в историю нити `root` — сообщение, на которое ответили (если нити ещё нет), реплика (id записи)
    и ответ советчика (id его сообщений). Хранятся только id: тексты — в `entries` и `bot_msgs` (30 дней), удаление
    записи убирает и реплику из истории. Нити старше 30 дней чистит `talk_register`."""
    st = _talk(db)
    root_st = st["roots"].get(root) if isinstance(st["roots"].get(root), dict) else {}
    items = [x for x in root_st.get("log") or [] if isinstance(x, list) and len(x) == 2]
    if not items and talk_to is not None:
        items.append(["m", [talk_to]])
    if entry_id is not None:
        items.append(["e", entry_id])
    if ids:
        items.append(["m", list(ids)])
    root_st["log"] = items[-HISTORY_KEEP:]
    st["roots"][root] = root_st
    db.set(TALK_KEY, st)


def talk_history(db, root, talk_to, now: float) -> list[tuple[str, str]]:
    """LOG-53: реплики нити `root` до сообщения `talk_to` (оно само идёт в задание отдельно), старые сверху, не больше
    `HISTORY_MAX - 1`. → [("me" | "vetka", текст)]. Удалённые записи и сообщения старше 30 дней пропускаются."""
    from . import marks  # поздний импорт: marks не зависит от памяти, но держим memory без лишних связей

    if root is None:
        return []
    root_st = _talk(db)["roots"].get(str(root))
    items = [x for x in (root_st or {}).get("log") or [] if isinstance(x, list) and len(x) == 2]
    try:
        cut = next(i for i, (kind, val) in enumerate(items)
                   if kind == "m" and isinstance(val, list) and str(talk_to) in {str(v) for v in val})
        items = items[:cut]
    except StopIteration:
        pass
    out: list[tuple[str, str]] = []
    for kind, val in items:
        if kind == "e":
            row = db.entry(val) if isinstance(val, int) else None
            text = (row["text"] if row is not None else "") or ""
            who = "me"
        else:
            q = marks.quote_for(db, val[0], now) if isinstance(val, list) and val else None
            text, who = (q.text if q is not None else ""), "vetka"
        if text.strip():
            out.append((who, text.strip()))
    return out[-(HISTORY_MAX - 1):]


# --- чистка ------------------------------------------------------------------------------

def cleanup(db, now: float, tz, force: bool = False) -> bool:
    """Сроки памяти (LOG-85 этап 3): сроки карточки (`card.cleanup`, архив и стирание, `old_*` через 14 дней),
    тяжесть 30 дней, тяжёлые записи 7 дней, разбор лёгкого слоя 30 дней, черновики писем 30 дней, `usage` 30 дней."""
    last = db.get(CLEANED_KEY)
    if not force and isinstance(last, (int, float)) and 0 <= now - last < CLEANUP_EVERY:
        return False
    today = _today(now, tz)
    with db.tx():
        card.cleanup(db, now, today)
        db.x("DELETE FROM heavy_entries WHERE created < ?", now - HEAVY_TTL_DAYS * 86400)
        db.x("DELETE FROM triage_log WHERE at < ?", now - TRIAGE_LOG_DAYS * 86400)
        db.x("DELETE FROM usage WHERE hour < ?",
             datetime.fromtimestamp(now - TRIAGE_LOG_DAYS * 86400, tz).strftime("%Y-%m-%dT%H"))
        letters = db.get(LETTERS_KEY)
        if isinstance(letters, dict):
            keep_l = {k: v for k, v in letters.items() if isinstance(v, dict) and now - (v.get("at") or 0) <= LETTERS_TTL}
            if keep_l != letters:
                db.set(LETTERS_KEY, keep_l)
        db.x("DELETE FROM state WHERE key=?", SUMMARY_KEY)
        days = _severity(db)
        keep = {k: v for k, v in days.items()
                if (_day(k) or date.min) > today - timedelta(days=SEVERITY_KEEP_DAYS)}
        if keep != days:
            db.set(SEVERITY_KEY, keep)
        db.set(CLEANED_KEY, now)
    return True


ENTRY_TABLES = ("heavy_entries", "audio_chapters")


def generation(db) -> int:
    """Поколение памяти: растёт при каждой чистке (`forget_entries`, `forget_all`)."""
    g = db.get(GEN_KEY)
    return g if isinstance(g, int) and not isinstance(g, bool) else 0


# LOG-85: поколение памяти, с которым начат ответ. Своё у каждой задачи asyncio: {id базы: поколение}
_WATCHED: ContextVar[dict] = ContextVar("memory_watched", default={})


class Forgotten(AdvisorError):
    """Пока готовился ответ, человек стёр запись или всю память: текст мог опираться на стёртое и не уходит."""


def watch(db) -> None:
    """Начат ответ: запомнить поколение памяти до первого чтения записей."""
    _WATCHED.set({**_WATCHED.get(), id(db): generation(db)})


def changed(db) -> bool:
    """Стёрто ли что-нибудь с начала ответа. Ответ без `watch` — нет."""
    return _WATCHED.get().get(id(db), generation(db)) != generation(db)


def still(db) -> None:
    """Перед записью и отправкой: стёрли — `Forgotten`."""
    if changed(db):
        raise Forgotten("memory changed")


def _bump_generation(db) -> None:
    db.set(GEN_KEY, generation(db) + 1)


def _drop_undo(db, ids: set[int]) -> None:
    """Отложенные для «Вернуть» строки удалённых записей не возвращаются."""
    def gone(r) -> bool:
        return isinstance(r, dict) and (r.get("entry_id") in ids or bool(ids & set(card.parse_src(r.get("src")))))

    for key in (UNDO_KEY, "portrait_undo", "help_undo"):
        raw = db.get(key)
        if isinstance(raw, list) and any(map(gone, raw)):
            db.set(key, [r for r in raw if not gone(r)])


def _forget_copies(db) -> None:
    """Тексты, по которым не видно, о какой они записи: темы для рассказа, черновики писем и слова человека в неудачной задаче."""
    db.x("DELETE FROM hint_topics")
    db.x("DELETE FROM state WHERE key=?", LETTERS_KEY)
    jobs = db.get(JOBS_KEY)
    if isinstance(jobs, dict) and any(isinstance(j, dict) and j.get("status") == "failed" and j.get("params") for j in jobs.values()):
        db.set(JOBS_KEY, {k: {**j, "params": None, "retry": False} if isinstance(j, dict) and j.get("status") == "failed" else j
                          for k, j in jobs.items()})
    st = _talk(db)
    if "session" in st:
        st.pop("session", None)
        db.set(TALK_KEY, st)


def forget_entries(db, entry_ids: list[int]) -> None:
    """Удалённые записи → стереть производные строки карточки, стоп-лист, факты, сводки, разборы лёгкого слоя и `old_*`."""
    ids = {int(i) for i in entry_ids}
    _bump_generation(db)
    for eid in ids:
        for table in ENTRY_TABLES:
            db.x(f"DELETE FROM {table} WHERE entry_id=?", eid)
        db.x("DELETE FROM triage_log WHERE EXISTS (SELECT 1 FROM json_each(triage_log.entry_ids) WHERE value=?)", eid)
        db.x("DELETE FROM import_entries WHERE entry_id=?", eid)
    from . import facts, first21, lookback

    lookback.forget(db, ids)
    facts.forget(db, ids)
    first21.forget_entries(db, ids)
    card.forget_entries(db, ids)
    explain.forget_entries(db, ids)
    _drop_undo(db, ids)
    if ids:
        mark_portrait_dirty(db)
        _forget_copies(db)
    s = db.get(SUMMARY_KEY)
    if isinstance(s, dict) and ids & {i for i in s.get("entry_ids") or [] if isinstance(i, int)}:
        db.x("DELETE FROM state WHERE key=?", SUMMARY_KEY)


def sweep_leftovers(db, now: float) -> None:
    """Один раз при старте (LOG-85): чистит остатки прошлых удалений в `bot_msgs`, `digests` и `card`. В журнал — только числа."""
    if db.get(SWEPT_KEY) is not None:
        return
    from . import lookback, marks

    with db.tx():
        texts_ = advice = derived = 0
        if generation(db) > 0:
            texts_ = db.one("SELECT count(*) AS n FROM bot_msgs WHERE text != '' AND kind != ?", marks.STUB_KIND)["n"]
            marks.forget_all(db)
            _forget_copies(db)
            for r in db.q("SELECT id, kind, meta FROM card WHERE src='[]'"):
                if card.parse_meta(r["meta"]).get("from") == "helps":
                    advice += db.x("DELETE FROM card WHERE id=?", r["id"])
            db.x("DELETE FROM state WHERE key IN (?,?,?)", UNDO_KEY, "portrait_undo", "help_undo")
        else:
            for r in db.q("SELECT id, created, meta FROM card WHERE src='[]'"):
                if card.parse_meta(r["meta"]).get("from") == "helps":
                    eids = [e["id"] for e in db.q("SELECT id FROM entries WHERE created <= ?", r["created"])]
                    db.x("UPDATE card SET src=? WHERE id=?", json.dumps(eids), r["id"])
        alive = {r["id"] for r in db.q("SELECT id FROM entries")}
        for table in ENTRY_TABLES:
            derived += db.x(f"DELETE FROM {table} WHERE entry_id != 0 AND entry_id NOT IN (SELECT id FROM entries)")
        for r in db.q("SELECT id, kind, src, meta FROM card"):
            src_ids = card.parse_src(r["src"])
            if src_ids and not set(src_ids) <= alive:
                n = db.x("DELETE FROM card WHERE id=?", r["id"])
                if card.parse_meta(r["meta"]).get("from") == "helps":
                    advice += n
                else:
                    derived += n
        for r in db.q("SELECT id, src FROM digests"):
            if not set(lookback._ids(r["src"])) <= alive:
                derived += db.x("DELETE FROM digests WHERE id=?", r["id"])
        if derived:
            mark_portrait_dirty(db)
        db.set(SWEPT_KEY, now)
    log.info("memory: leftovers of past deletions: texts %d, advice %d, derived %d", texts_, advice, derived)


def forget_all(db) -> None:
    """Кнопка «Забыть всё»: вся карточка, стоп-лист, факты, сводки, `old_*`, тяжесть, тексты vetka, ответы на вечерний вопрос (LOG-89)."""
    from . import facts, first21, hooks, lookback, marks, proactive

    with db.tx():
        _bump_generation(db)
        marks.forget_all(db)
        for table in ENTRY_TABLES + ("triage_log",):
            db.x(f"DELETE FROM {table}")
        card.forget_all(db)
        lookback.forget_all(db)
        facts.forget_all(db)
        db.x("DELETE FROM life_map")
        db.x("DELETE FROM life_map_days")
        for key in (SUMMARY_KEY, SEVERITY_KEY, TALK_KEY, INVITE_KEY, explain.KEY) + LOG17_KEYS:
            db.x("DELETE FROM state WHERE key=?", key)
        _forget_copies(db)
        first21.forget(db)
        hooks.forget_all(db)
        pro = db.get(proactive.STATE_KEY)
        if isinstance(pro, dict) and (pro.get("close") or pro.get("return_wait") or pro.get("return_at")):
            db.set(proactive.STATE_KEY, {**pro, "close": {}, "return_wait": {}, "return_at": {}})
        mark_portrait_dirty(db)


def snapshot(db, today: date, vy: bool = True) -> dict:
    """«Что vetka помнит» для мини-приложения (LOG-85 этап 3): единая карточка + архив."""
    return card.snapshot(db, today, vy=vy)
