"""Импорт старого дневника (LOG-39, решения владельца 13.12): файлы с Google Диска через Google Picker и запасной путь —
zip в чат. Импортированный текст ложится в дни как обычные записи и уходит на Диск обычной очередью.

Источники:
- **Диск.** Мини-приложение (кнопка только при подключённом Диске и настроенном Picker) просит ссылку `issue()`:
  `https://<PUBLIC_HOST>/import/pick?t=<токен>`, токен — `uid:nonce:exp` с HMAC подключом `import` мастер-ключа
  Диска (`Links`, как state OAuth в `gdrive.States`), живёт `TOKEN_TTL`, nonce лежит в `log.db` ящика
  (`import_tokens`). Мини-приложение открывает ссылку во внешнем браузере (`Telegram.WebApp.openLink`): в веб-вью
  Telegram нет сессии Google, а окна входа Google Identity Services там ненадёжны. Страница (`Pages`) входит в Google
  со scope только `drive.file`, открывает Picker (номер проекта — `appId`, мультивыбор, только файлы: папки можно
  открыть, но не выбрать; фильтр типов — `PICK_MIMES`) и шлёт на сервер `POST /import/pick` ровно `{t, ids}`. Токен
  доступа браузера на сервер не уходит: тело с любым другим ключом — 400, ничего не сохраняется. Сервер гасит nonce
  один раз и ставит импорт; файлы читает сам по сохранённому refresh-токену человека (`gdrive.Drive.picked_meta`,
  `picked_body`: `files.get`, `alt=media`, экспорт Google Документа в `text/plain`). Выбор файла в Picker даёт нашему
  OAuth-клиенту чтение именно этого файла; выбор папки доступа к содержимому не даёт (проверено 13.12). Nonce
  гасится после проверок занятости и Диска (`start_drive`): 409 и 503 ссылку не тратят. Свои файлы vetka (`own`:
  файлы дней, папки «Vetka» и годов, портрет — `_own_ids`, по id и по `parents`) не читаются.
- **Zip в чат** (`on_document`): до `ZIP_MAX_BYTES`, внутри берутся только `.txt`, `.md`, `.docx`; защита от
  zip-бомб — не больше `ZIP_MAX_MEMBERS` файлов и `ZIP_MAX_UNPACKED` байт распакованного (считаются реально
  прочитанные байты, а не заявленные в архиве, у docx — и его XML), пути внутри архива не используются (только имя
  файла), на диск ничего не распаковывается; сам архив — временный файл ящика, удаляется в `finally`.
- **Архив на странице** (LOG-48, `ZipPages`, `ZIP_ROUTE`): папка с подпапками, скачанная с Диска, — zip, tar или
  tar.gz до `UPLOAD_MAX_BYTES` по одноразовой ссылке (`Links.for_zip`, свой подключ), тело потоком во временный
  файл ящика, пределы `UPLOAD_MAX_*`. Разбор у чата и страницы общий (`iter_archive`, `_import_zip`): по одному
  файлу, папка «Vetka» на любом уровне пропускается (`own`), tar — только обычные файлы. Каталог `import-tmp` не
  входит в снимки (`snapshot.SKIP_DIRS`), остатки после падения стираются при старте.
- **docx-бомба**: `word/document.xml` распаковывается не дальше `DOCX_XML_MAX` — больше значит `big`, файл
  пропускается; разбор docx с Диска идёт в потоке, чтобы цикл событий не стоял.

Даты (`resolve`, по порядку): дата в имени файла (`2023-05-14`, `14.05.2023`, `14 мая 2023`) — весь файл в этот день;
иначе строки-заголовки с датой в тексте — файл делится по ним на дни (текст до первого заголовка идёт в первый день);
иначе — дата файла (`docProps/core.xml` у docx, затем `modifiedTime` на Диске или время файла в архиве) с пометкой
«дата примерная», и один вопрос на импорт с кнопками `B_KEEP` (дата файла) / `B_OWN` (своя) (`imp:keep:<run>`,
`imp:own:<run>`). Свою дату человек присылает следующим сообщением (`on_text`): она ставится всем файлам без даты этого
импорта. Без ответа `ASK_TTL` — как `imp:keep`. Даты в будущем и раньше 1900 года не принимаются.

Запись (`_write_file`, одна транзакция на файл): каждый день файла — записи `source='import'` в конец дня (существующее
не трогается), время `00:00`; файл дня в формате vetka (блоки `## ЧЧ:ММ`) делится на записи со своим временем. Первая
строка каждой записи — пометка `LINE` / `LINE_APPROX` с именем файла (запись импорта узнаётся по `source='import'`, а не по тексту пометки). Задачи `append` — в обычную очередь на Диск,
копии оригиналов не хранятся (текст файла лежит в `import_files.body` только у ждущих записи `read`/`wait`; у
пропущенных не сохраняется, при конечном исходе стирается). Исключение на файле при чтении или записи — повтор,
после `TRIES` попыток файл `failed` (`error`) и импорт идёт дальше. Повтор того же файла (тот же
id на Диске или то же имя и текст — `hash`) — пропуск «уже были». Отклика, подтверждений и метрик записи нет.
Файл портрета прежней vetka (`portrait.PATH` или «Портрет (так видела vetka, до …).md», заголовок
`texts.PORTRAIT_FILE_HEAD`) — не день: строки «- текст — [дата](путь)» по разделам переносятся в `portrait`
(категория по подписи раздела, день и время из ссылки; запись-источник — первая запись того дня, если она есть, иначе
`entry_id = 0`: кнопка «Запись» ответит, что записи нет). «Инструкция советчика.md» пропускается.

Обработка (`_process`): после записи — фоном, от старых дней к новым, пачками по `BATCH_DAYS` дней не чаще раза в
`PROCESS_EVERY` (это `DAYS_PER_HOUR` дней в час) — тот же лёгкий слой, что у обычной записи (`memory.import_triage`),
но из разбора берутся только наблюдения портрета: нити, договорённости, тяжесть, сводка и семена про давние события
дали бы вопросы о том, что прошло годы назад. В конце — одно сообщение «что я заметила» (`advisor.import_notice`:
задача `import_notice` сильной модели, тем же путём, что разбор). Вызовы моделей импорта идут через `ImportBudget`:
пока `control.settings.import_paid` выключен (по умолчанию), они не списываются из лимита гостя, но идут в общий
потолок гостей и не дальше `IMPORT_POOL_SHARE` его; строка `usage` и себестоимость LOG-44 пишутся. Пауза потолка
(`paused`, отказ `LimitReached` `pool`) — обработка и «что я заметила» молча ждут 1-го числа, попытки не тратятся. Включённый флаг — расходы идут обычным бюджетом человека.

Что видит человек: одно сообщение прогресса, которое правится (`PROGRESS`), итог (дней, период, что пропущено и
почему) и отдельное «что я заметила». Кнопки отмены нет. Одновременно у человека идёт один импорт.

Хранение (`log.db` ящика): `import_runs` (импорт: источник, шаг, id сообщений, счётчики), `import_files` (файл: id
на Диске, имя, хеш, как определена дата, текст до записи), `import_entries` (запись импорта, её файл и день, отметка
обработки), `import_tokens` (nonce ссылки). Удаление дня (`dayfiles.purge_day`) стирает строки его записей и файлы,
от которых записей не осталось; стирание человека удаляет каталог ящика целиком. Метрики — `import_started`,
`import_done` (числа файлов и дней, без имён) на псевдоним человека. Журнал — без имён файлов и текста.
"""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import hmac
import io
import json
import logging
import re
import secrets
import tarfile
import time
import zipfile
import zlib
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Callable

from aiohttp import web

from . import behavior, diary, memory, portrait as portrait_mod, texts
from .budget import MONTHS_GEN, Budget
from .control import GONE_UID
from .gdrive import FOLDER_NAME, GDOC_MIME, SCOPE, DriveError, DriveLost, RateLimited, _b64, _unb64, subkey
from .limits import LimitReached
from .loops import Kick, LoopSpec
from .outbox import enqueue_entry
from .telegram import TelegramError, buttons

_B = behavior.data("importer.json")

log = logging.getLogger(__name__)

PREFIX = "imp"  # callback_data вопроса о дате: imp:keep:<run> / imp:own:<run>
ROUTE = "/import/pick"
TOKEN_TTL = 1800.0  # с: ссылка на страницу выбора
MAX_FILES = 1000  # файлов в одном импорте
FILE_MAX_BYTES = 10 * 1024 * 1024  # один файл с Диска
TEXT_MAX_CHARS = 2_000_000  # текст одного файла
ZIP_MAX_BYTES = 20 * 1024 * 1024  # архив в чате (предел скачивания Bot API)
ZIP_MAX_MEMBERS = 1000
ZIP_MAX_UNPACKED = 50 * 1024 * 1024
ZIP_ROUTE = "/import/zip"  # LOG-48: страница загрузки архива папки
UPLOAD_MAX_BYTES = 25 * 1024 * 1024  # архив на странице (решение владельца 14.12; Caddy режет на 26 MiB)
UPLOAD_MAX_UNPACKED = 100 * 1024 * 1024  # распакованного из архива страницы (реально прочитанные байты)
UPLOAD_MAX_MEMBERS = 5000  # записей в архиве страницы (вместе с картинками и прочим, что не берём)
UPLOAD_CHUNK = 64 * 1024
DOCX_XML_MAX = 4 * 1024 * 1024  # распакованный word/document.xml одного docx (порядка TEXT_MAX_CHARS); больше — big
POST_MAX = 256 * 1024
READ_PER_STEP = 20  # файлов с Диска за шаг
DAYS_PER_HOUR = 60  # обработка лёгким слоем: не быстрее стольких дней в час
BATCH_DAYS = 5
PROCESS_EVERY = 3600.0 * BATCH_DAYS / DAYS_PER_HOUR
TRIES = 3  # попыток разбора пачки и сообщения «что я заметила»
IMPORT_POOL_SHARE = 0.8  # бесплатный импорт встаёт на паузу на этой доле общего потолка гостей (остальное — гостям)
ASK_TTL = 7 * 86400.0  # без ответа на вопрос о дате — как imp:keep (дата файла)
STEP_EVERY = 60.0
NOTICE_CHARS = 60_000  # текстов импорта в одно сообщение «что я заметила»
MIN_YEAR = 1900
IMPORT_TIME = "00:00"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
FOLDER_MIME = "application/vnd.google-apps.folder"
PICK_MIMES = ("text/plain", "text/markdown", "text/x-markdown", DOCX_MIME, GDOC_MIME, FOLDER_MIME)
EXTS = {".txt": "text", ".md": "text", ".markdown": "text", ".docx": "docx"}
ZIP_MIMES = {"application/zip", "application/x-zip-compressed", "application/x-tar", "application/gzip",
             "application/x-gzip", "application/x-gtar", "application/x-compressed-tar"}  # LOG-48: и tar, tar.gz
ARCHIVE_EXTS = (".zip", ".tar", ".tar.gz", ".tgz")
INSTRUCTION_NAME = "Инструкция советчика.md"  # файл прежней vetka для внешних агентов — не день
PORTRAIT_NAME = re.compile(r"^Портрет \(так видела vetka.*\)\.md$")
ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,128}$")
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
DC = "{http://purl.org/dc/terms/}"
SKIP_REASONS = ("duplicate", "format", "empty", "big", "unread", "error", "service", "drive")
SKIP_AS = {"own": "service"}  # причина → строка SKIP в итоге: свои файлы vetka на Диске — как служебные

# --- даты ------------------------------------------------------------------------------------------------------------
_MONTHS = {m: i + 1 for i, m in enumerate(MONTHS_GEN)}
_ISO = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")
_DMY = re.compile(r"(?<!\d)(\d{1,2})\.(\d{1,2})\.(\d{4})(?!\d)")
_WORDS = re.compile(r"(?<!\d)(\d{1,2})\s+(" + "|".join(MONTHS_GEN) + r")\s+(\d{4})(?!\d)", re.I)
_HEAD_MARKS = re.compile(r"^[\s#*_>]+")
_HEAD_TAIL = re.compile(r"^[\s,.:;()—–*_-]*(?:[^\W\d_]{1,12}\.?)?[\s,.:;()—–*_-]*$")


def _mk(y, m, d) -> date | None:
    try:
        return date(int(y), int(m), int(d))
    except ValueError:
        return None


def _matches(s: str) -> list[tuple[int, int, date | None]]:
    """Все даты строки: (начало, конец, дата или None, если числа не дата)."""
    out = [(m.start(), m.end(), _mk(m.group(1), m.group(2), m.group(3))) for m in _ISO.finditer(s)]
    out += [(m.start(), m.end(), _mk(m.group(3), m.group(2), m.group(1))) for m in _DMY.finditer(s)]
    out += [(m.start(), m.end(), _mk(m.group(3), _MONTHS[m.group(2).lower()], m.group(1))) for m in _WORDS.finditer(s)]
    return sorted(out, key=lambda t: t[0])


def valid(d: date | None, today: date) -> bool:
    """Дата годится для дня дневника: не в будущем и не раньше 1900 года."""
    return d is not None and MIN_YEAR <= d.year and d <= today


def parse_date(s: str, today: date) -> date | None:
    """Первая годная дата в строке (имя файла, ответ человека) — или None."""
    for _, _, d in _matches(s or ""):
        if valid(d, today):
            return d
    return None


def head_date(line: str, today: date) -> date | None:
    """Строка — заголовок-дата: после markdown-знаков начинается с даты, а после даты — разве что одно слово
    (день недели, «г.») и знаки. Дата не годится (будущее, до 1900) — это не заголовок."""
    s = _HEAD_MARKS.sub("", line).strip()
    if not s or len(s) > 60:
        return None
    hits = _matches(s)
    if not hits or hits[0][0] != 0 or not _HEAD_TAIL.match(s[hits[0][1]:]):
        return None
    d = hits[0][2]
    return d if valid(d, today) else None


def split_days(text: str, today: date) -> list[tuple[date, str]]:
    """Текст → [(день, текст)] по строкам-заголовкам с датой; текст до первого заголовка — в первый день. Один день
    может встретиться несколько раз — куски склеиваются. Заголовков нет — []."""
    parts: dict[date, list[str]] = {}
    order: list[date] = []
    pre: list[str] = []
    cur: date | None = None
    for line in text.split("\n"):
        d = head_date(line, today)
        if d is not None:
            cur = d
            if d not in parts:
                parts[d] = []
                order.append(d)
            continue
        (parts[cur] if cur is not None else pre).append(line)
    if not order:
        return []
    out = []
    for i, d in enumerate(order):
        body = ("\n".join(pre) + "\n" if i == 0 else "") + "\n".join(parts[d])
        body = body.strip()
        if body:
            out.append((d, body))
    return out


# --- чтение файлов ---------------------------------------------------------------------------------------------------
def decode(data: bytes) -> str:
    """Байты текстового файла → текст: UTF-8 (с BOM или без), иначе cp1251. Переводы строк — `\\n`."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1251", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")


class TooBig(ValueError):
    """Распакованное больше предела."""


def _zip_read(z: zipfile.ZipFile, name: str, limit: int) -> bytes:
    """Член архива целиком, но не больше `limit` байт реально распакованного (заявленному размеру не верим): дальше
    `limit + 1` байт не распаковывается, больше — `TooBig`."""
    with z.open(name) as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise TooBig("too large")
    return data


def docx_text(data: bytes, limit: int = DOCX_XML_MAX) -> tuple[str, date | None]:
    """Текст Word (.docx): абзацы `w:p` строками, `w:tab` — табуляция, `w:br` — перевод строки; плюс дата создания из
    `docProps/core.xml` (`dcterms:created`, иначе `modified`). Не docx — `ValueError`; `word/document.xml` больше
    `limit` распакованного — `TooBig` (docx-бомба: дальше предела не распаковывается и не разбирается). Внешние
    сущности XML не загружаются (ElementTree их не разрешает). Долгое (до `limit` XML) — зовущий в цикле событий
    отдаёт его в поток (`asyncio.to_thread`)."""
    text, created, _ = _docx(data, limit)
    return text, created


def _docx(data: bytes, limit: int) -> tuple[str, date | None, int]:
    """`docx_text` и сколько байт XML распаковано (zip в чате вычитает их из общего предела)."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            xml = _zip_read(z, "word/document.xml", limit)
            root = ET.fromstring(xml)
            try:
                core = ET.fromstring(_zip_read(z, "docProps/core.xml", 1024 * 1024))
            except (KeyError, ValueError, ET.ParseError):
                core = None
    except (zipfile.BadZipFile, KeyError, ET.ParseError, RuntimeError, OSError, NotImplementedError) as e:
        raise ValueError(f"docx: {type(e).__name__}") from None
    lines = []
    for p in root.iter(W + "p"):
        buf = []
        for el in p.iter():
            if el.tag == W + "t" and el.text:
                buf.append(el.text)
            elif el.tag == W + "tab":
                buf.append("\t")
            elif el.tag in (W + "br", W + "cr"):
                buf.append("\n")
        lines.append("".join(buf))
    created = None
    if core is not None:
        for tag in ("created", "modified"):
            el = core.find(DC + tag)
            if el is not None and el.text:
                created = _iso_day(el.text)
                if created:
                    break
    return "\n".join(lines), created, len(xml)


def _iso_day(s: str, tz=None) -> date | None:
    """Дата из ISO-времени; с `tz` время с поясом (`modifiedTime` Диска — UTC) переводится в пояс человека."""
    try:
        t = datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t.astimezone(tz) if tz is not None and t.tzinfo is not None else t).date()


def kind_of(name: str, mime: str = "") -> str | None:
    """Вид файла: `text` (.txt, .md), `docx`, `gdoc` (Google Документ) или None — не берём."""
    if mime == GDOC_MIME:
        return "gdoc"
    if mime.startswith("application/vnd.google-apps."):
        return None
    if mime == DOCX_MIME:
        return "docx"
    ext = PurePosixPath(name.lower()).suffix
    return EXTS.get(ext)


def is_portrait(name: str, text: str) -> bool:
    """Файл портрета прежней vetka: по имени или по заголовку первой строки."""
    if name == portrait_mod.PATH or PORTRAIT_NAME.match(name):
        return True
    first = next((ln.strip() for ln in text.split("\n") if ln.strip()), "")
    return first == texts.PORTRAIT_FILE_HEAD or first.startswith("# Портрет — наблюдения")


_PORTRAIT_LINE = re.compile(r"^- (.+?) — \[(\d{4}-\d{2}-\d{2})(?: (\d{2}:\d{2}))?\]\([^)]*\)\s*$")


def portrait_lines(text: str, today: date) -> tuple[list[tuple[str, str, str, str]], int]:
    """Строки файла портрета → ([(категория, текст, день, время)], сколько строк не разобрано). Категория — по
    подписи раздела `## …` (`texts.PORTRAIT_LABELS`); неизвестный раздел, дата в будущем — строка не берётся."""
    labels = {v: k for k, v in texts.PORTRAIT_LABELS.items()}
    cat, out, bad = None, [], 0
    for line in text.split("\n"):
        s = line.strip()
        if s.startswith("## "):
            cat = labels.get(s[3:].strip())
            continue
        m = _PORTRAIT_LINE.match(s)
        if not m:
            continue
        d = _mk(*m.group(2).split("-"))
        if cat is None or not valid(d, today):
            bad += 1
            continue
        out.append((cat, m.group(1).strip(), m.group(2), m.group(3) or IMPORT_TIME))
    return out, bad


def classify(name: str, text: str, fdate: date | None, today: date) -> dict:
    """Прочитанный файл → поля строки `import_files`: `state` (`read` — дата известна, `wait` — нужен ответ о дате,
    `skipped`), `kind` (`text` | `portrait`), `mode` (`name` | `heads` | `file`), `day`, `reason`."""
    if name == INSTRUCTION_NAME:
        return {"state": "skipped", "reason": "service"}
    if is_portrait(name, text):
        return {"state": "read", "kind": "portrait"}
    if not text.strip():
        return {"state": "skipped", "reason": "empty"}
    if len(text) > TEXT_MAX_CHARS:
        return {"state": "skipped", "reason": "big"}
    d = parse_date(name, today)
    if d is not None:
        return {"state": "read", "kind": "text", "mode": "name", "day": d.isoformat()}
    if split_days(text, today):
        return {"state": "read", "kind": "text", "mode": "heads"}
    fd = fdate if valid(fdate, today) else today
    return {"state": "wait", "kind": "text", "mode": "file", "day": fd.isoformat()}


def blocks(text: str) -> list[tuple[str, str]]:
    """Текст дня → [(время, текст)]: файл дня vetka (`## ЧЧ:ММ`) — по блокам со своим временем, иначе одна запись."""
    parsed = diary.parse_day(text)
    if any(b.time for b in parsed):
        return [(b.time or IMPORT_TIME, b.text) for b in parsed if b.text.strip()]
    return [(IMPORT_TIME, text.strip())] if text.strip() else []


class ZipRefused(Exception):
    """Архив не берём: `reason` — `bad` | `limit`."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _own_path(filename: str) -> bool:
    """Член архива внутри папки самой vetka (`gdrive.FOLDER_NAME`, на любом уровне: человек скачал папку, где она
    лежит) — не берётся."""
    parts = PurePosixPath(filename.replace("\\", "/")).parts[:-1]
    return any(p.casefold() == FOLDER_NAME.casefold() for p in parts)


def _suitable(path_in_archive: str) -> str | None:
    """Имя файла, если член архива берём (`.txt`, `.md`, `.docx`, не скрытый, не `__MACOSX`), иначе None."""
    name = PurePosixPath(path_in_archive.replace("\\", "/")).name
    if not name or name.startswith(".") or "__MACOSX" in path_in_archive or kind_of(name) is None:
        return None
    return name


def _item(name: str, data: bytes, fdate: date | None, left: int) -> tuple[dict, int]:
    """Байты подходящего файла → ({name, text, fdate, reason}, сколько ещё распаковано: XML docx). XML docx идёт в
    общий предел архива: не помещается в `left` — `ZipRefused("limit")`."""
    if kind_of(name) != "docx":
        return {"name": name, "text": decode(data), "fdate": fdate, "reason": ""}, 0
    cap = min(DOCX_XML_MAX, left)
    try:
        text, created, used = _docx(data, cap)
    except TooBig:
        if cap < DOCX_XML_MAX:
            raise ZipRefused("limit") from None
        return {"name": name, "text": None, "fdate": None, "reason": "big"}, 0
    except ValueError:
        return {"name": name, "text": None, "fdate": None, "reason": "error"}, 0
    return {"name": name, "text": text, "fdate": created or fdate, "reason": ""}, used


def iter_archive(path: Path, max_members: int = ZIP_MAX_MEMBERS, max_unpacked: int = ZIP_MAX_UNPACKED,
                 max_files: int = MAX_FILES):
    """Подходящие файлы архива zip, tar или tar.gz (LOG-48) по одному → {name, text, fdate, reason} (текст None —
    файл не прочитан, `reason` — почему; `own` — файл в папке vetka). Проверки до первого файла: больше
    `max_members` записей или `max_files` подходящих, заявленный размер больше `max_unpacked` — `ZipRefused("limit")`;
    не архив — `ZipRefused("bad")`. Реально распакованное сверх `max_unpacked` (бомба с ложными размерами) —
    `ZipRefused("limit")` посреди обхода. На диск ничего не пишется, в памяти — один файл за раз; путь внутри архива
    не используется для записи — только имя файла и проверка папки vetka (`_own_path`). Вложенность папок любая."""
    try:
        with open(path, "rb") as f:
            head = f.read(4)
    except OSError:
        raise ZipRefused("bad") from None
    # по сигнатуре в начале: `is_zipfile` ищет каталог zip в конце и принимает за zip tar с docx внутри
    if head in (b"PK\x03\x04", b"PK\x05\x06"):
        yield from _iter_zip(path, max_members, max_unpacked, max_files)
    else:
        yield from _iter_tar(path, max_members, max_unpacked, max_files)


def _iter_zip(path: Path, max_members: int, max_unpacked: int, max_files: int):
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        raise ZipRefused("bad") from None
    with z:
        members = [i for i in z.infolist() if not i.is_dir()]
        if len(members) > max_members:
            raise ZipRefused("limit")
        picked = [(i, n) for i in members if (n := _suitable(i.filename))]
        if len(picked) > max_files or sum(i.file_size for i, _ in picked) > max_unpacked:
            raise ZipRefused("limit")
        left = max_unpacked
        for info, name in picked:
            if _own_path(info.filename):
                yield {"name": name, "text": None, "fdate": None, "reason": "own"}
                continue
            try:
                data = _zip_read(z, info.filename, left)
            except ValueError:
                raise ZipRefused("limit") from None
            except (zipfile.BadZipFile, RuntimeError, OSError, NotImplementedError):
                yield {"name": name, "text": None, "fdate": None, "reason": "error"}
                continue
            left -= len(data)
            item, used = _item(name, data, _mk(*info.date_time[:3]), left)
            del data
            left -= used
            yield item


class _Capped(io.RawIOBase):
    """Поток только на чтение, отдающий не больше `cap` байт: дальше — `TooBig`. Защищает от gzip-бомбы: поток tar
    распаковывается не дальше предела, даже если заголовки tar врут или он состоит из мусора между файлами."""

    def __init__(self, f, cap: int):
        super().__init__()
        self._f = f
        self._left = cap

    def readable(self) -> bool:
        return True

    def read(self, n: int = -1) -> bytes:
        data = self._f.read(self._left + 1 if n is None or n < 0 else min(n, self._left + 1))
        self._left -= len(data)
        if self._left < 0:
            raise TooBig("tar stream too large")
        return data


def _tar_stream(path: Path, cap: int):
    """→ (исходный файл, tarfile в потоковом режиме `r|`): tar как есть или tar.gz (по сигнатуре gzip), поток
    распакованного не больше `cap`. Не tar — `ZipRefused("bad")`."""
    with open(path, "rb") as f:
        gz = f.read(2) == b"\x1f\x8b"
    src = gzip.open(path, "rb") if gz else open(path, "rb")
    try:
        return src, tarfile.open(fileobj=_Capped(src, cap), mode="r|")
    except (tarfile.TarError, OSError, EOFError, zlib.error, TooBig):
        src.close()
        raise ZipRefused("bad") from None


_TAR_ERRORS = (tarfile.TarError, OSError, EOFError, zlib.error)


def _iter_tar(path: Path, max_members: int, max_unpacked: int, max_files: int):
    """tar и tar.gz двумя потоковыми проходами (`r|`, без перемотки): первый считает записи и заявленные размеры,
    второй читает подходящие файлы по одному. Берутся только обычные файлы (`isreg`): ссылки, устройства, FIFO —
    нет. Распакованный поток tar целиком (с файлами, которые не берём, и заголовками) — не больше
    `2 * max_unpacked`; больше — `limit`."""
    cap = 2 * max_unpacked
    members, picked, size = 0, 0, 0
    src, tar = _tar_stream(path, cap)
    try:
        with tar:
            for m in tar:
                if m.isdir():
                    continue
                members += 1
                if members > max_members:
                    raise ZipRefused("limit")
                if m.isreg() and _suitable(m.name):
                    picked += 1
                    size += m.size
    except TooBig:
        raise ZipRefused("limit") from None
    except _TAR_ERRORS:
        raise ZipRefused("bad") from None
    finally:
        src.close()
    if picked > max_files or size > max_unpacked:
        raise ZipRefused("limit")
    left = max_unpacked
    src, tar = _tar_stream(path, cap)
    try:
        with tar:
            for m in tar:
                name = _suitable(m.name) if m.isreg() else None
                if name is None:
                    continue
                if _own_path(m.name):
                    yield {"name": name, "text": None, "fdate": None, "reason": "own"}
                    continue
                f = tar.extractfile(m)
                data = f.read(left + 1) if f is not None else b""
                if len(data) > left:
                    raise ZipRefused("limit")
                left -= len(data)
                try:
                    fdate = datetime.fromtimestamp(m.mtime, timezone.utc).date() if m.mtime > 0 else None
                except (OverflowError, OSError, ValueError):
                    fdate = None
                item, used = _item(name, data, fdate, left)
                del data
                left -= used
                yield item
    except TooBig:
        raise ZipRefused("limit") from None
    except _TAR_ERRORS:
        raise ZipRefused("bad") from None
    finally:
        src.close()


iter_zip = iter_archive  # прежнее имя (LOG-39)


def read_zip(path: Path) -> list[dict]:
    """Все подходящие файлы архива в чате списком (`iter_archive` с пределами чата)."""
    return list(iter_archive(path))


# --- ссылка на страницу выбора ---------------------------------------------------------------------------------------
class Links:
    """Подписанный токен ссылки `/import/pick`: `uid:nonce:exp` + HMAC подключом `import` мастер-ключа Диска.
    LOG-48: та же схема для страницы архива `/import/zip` — подключ `import-zip` (`for_zip`): токен одной страницы
    не открывает другую."""

    def __init__(self, master: bytes, public_base: str, label: bytes = b"import", route: str = ROUTE):
        self._key = subkey(master, label)
        self.public_base = public_base
        self.route = route

    @classmethod
    def for_zip(cls, master: bytes, public_base: str) -> "Links":
        return cls(master, public_base, b"import-zip", ZIP_ROUTE)

    def _mac(self, body: bytes) -> bytes:
        return hmac.new(self._key, body, hashlib.sha256).digest()[:16]

    def sign(self, uid: int, nonce: str, exp: float) -> str:
        body = f"{uid}:{nonce}:{int(exp)}".encode()
        return _b64(body) + "." + _b64(self._mac(body))

    def parse(self, token) -> tuple[int, str, float] | None:
        """→ (uid, nonce, exp) при верной подписи (срок не проверяется); иначе None."""
        try:
            body_s, mac_s = str(token).split(".")
            body = _unb64(body_s)
            if not hmac.compare_digest(_unb64(mac_s), self._mac(body)):
                return None
            uid_s, nonce, exp_s = body.decode().split(":")
            return int(uid_s), nonce, float(exp_s)
        except (ValueError, UnicodeDecodeError):
            return None

    def url(self, token: str) -> str:
        return f"{self.public_base}{self.route}?t={token}"


# --- бюджет импорта --------------------------------------------------------------------------------------------------
class ImportBudget(Budget):
    """Вызовы моделей импорта. `paid()` ложно (`control.settings.import_paid` выключен, по умолчанию) — мимо личного
    лимита гостя, но в общий потолок гостей (решение исполнителя 13.12): строка `usage` пишется своим `Recorder`,
    его трата — обезличенной строкой `guest_spend(uid=GONE_UID)`, как голос обратной связи (`feedback.py`);
    себестоимость LOG-44 (`on_cost`) остаётся. Бесплатному импорту доступна только доля `IMPORT_POOL_SHARE`
    потолка месяца: вызов, не помещающийся в неё, не идёт (`LimitReached` `pool`) — без блока человека и без
    сообщения. `paused()` — трата потолка достигла этой доли или потолок отказал вызову импорта в этом месяце
    (и при включённом флаге): обработка импорта ждёт 1-го числа UTC.
    Флаг включён — всё как у обычной траты человека (`guest`). У `guest` без `limits` (бюджет без лимитов) потолка
    нет."""

    def __init__(self, guest, paid: Callable[[], bool], free_usage):
        super().__init__(guest.db, guest.tz, guest.clock, cap=float("inf"))
        self.guest = guest
        self.paid = paid
        self.limits = getattr(guest, "limits", None)
        self._free_usage = free_usage
        self._refused = ""  # месяц UTC, в котором потолок отказал вызову импорта
        if self.limits is not None:
            free_usage.on_spend = lambda usd: self.limits.add(GONE_UID, usd)

    @property
    def usage(self):
        return self.guest.usage if self.paid() else self._free_usage

    @usage.setter
    def usage(self, value) -> None:  # Budget.__init__ ставит None; источник строк — guest или свой Recorder
        pass

    def _share(self) -> float:
        return IMPORT_POOL_SHARE * self.limits.pool_month()

    def paused(self) -> bool:
        """Импорт ждёт 1-го числа UTC: трата общего потолка гостей достигла `IMPORT_POOL_SHARE` или потолок уже
        отказал вызову импорта в этом месяце."""
        if self.limits is None:
            return False
        return self._refused == self.limits.month() or self.limits.pool_spent() >= self._share()

    def reserve(self, est: float) -> None:
        if self.paid():
            try:
                self.guest.reserve(est)
            except LimitReached as e:
                if e.why == "pool" and self.limits is not None:
                    self._refused = self.limits.month()
                raise
            return
        if self.limits is not None and self.limits.pool_spent() + self._reserved + est > self._share():
            self._refused = self.limits.month()
            raise LimitReached(self.limits.pool_spent(), "pool")
        self._reserved += est

    def commit(self, est: float, actual: float) -> None:
        if self.paid():
            self.guest.commit(est, actual)
        else:
            self._reserved = max(0.0, self._reserved - est)

    def spent(self, now: float | None = None) -> float:
        return self.guest.spent(now)


# --- импорт в ящике --------------------------------------------------------------------------------------------------
class Importer:
    """Импорт одного человека (ящика). `tg` — `Scoped` ящика, `drive` — его `gdrive.Drive`, `advisor` — советчик на
    `ImportBudget` (None — без ключа модели: обработки и «что я заметила» нет), `links` — подпись ссылок (None —
    Picker не настроен), `track(kind, **props)` — метрики на псевдоним человека."""

    def __init__(self, cfg, db, tg, outbox, drive, advisor=None, links: Links | None = None, track=None,
                 clock: Callable[[], float] = time.time, zip_links: Links | None = None):
        self.cfg = cfg
        self.db = db
        self.tg = tg
        self.outbox = outbox
        self.drive = drive
        self.advisor = advisor
        self.links = links
        self.track = track
        self.clock = clock
        self.lock = asyncio.Lock()
        self.kick = Kick()
        self.zip_links = zip_links  # LOG-48: ссылки на страницу архива; None — ключей Google нет
        self.tmp_dir = Path(cfg.data_dir) / "import-tmp"
        self._loading: int | None = None  # импорт, файлы которого сейчас пишутся из архива (`_import_zip`)
        if self.tmp_dir.is_dir():  # остатки архивов после падения процесса посреди разбора
            for p in self.tmp_dir.iterdir():
                p.unlink(missing_ok=True)

    # --- общее ----------------------------------------------------------------------------------------------------
    def _today(self) -> date:
        return datetime.fromtimestamp(self.clock(), self.cfg.tz).date()

    def active(self):
        return self.db.one("SELECT * FROM import_runs WHERE state != 'done' ORDER BY id LIMIT 1")

    def _stats(self, run) -> dict:
        try:
            st = json.loads(run["stats"] or "{}")
        except ValueError:
            st = {}
        return st if isinstance(st, dict) else {}

    def _set(self, run_id: int, **fields) -> None:
        if "stats" in fields:
            fields["stats"] = json.dumps(fields["stats"])
        sets = ", ".join(f"{k}=?" for k in fields)
        self.db.x(f"UPDATE import_runs SET {sets} WHERE id=?", *fields.values(), run_id)

    def _metric(self, kind: str, **props) -> None:
        if self.track is None:
            return
        try:
            self.track(kind, **props)
        except Exception as e:
            log.warning("import: metric: %s", type(e).__name__)

    async def _send(self, text: str, markup: dict | None = None) -> int | None:
        try:
            msg = await self.tg.send_message(self.cfg.owner_id, text, reply_markup=markup)
            return msg.get("message_id") if isinstance(msg, dict) else None
        except TelegramError as e:
            log.warning("import: send: %s", type(e).__name__)
            return None

    # --- ссылка и страница ----------------------------------------------------------------------------------------
    def available(self) -> bool:
        """Кнопка «Выбрать на Диске» (в строке «Импорт», LOG-49): Picker настроен и Диск человека подключён."""
        return self.links is not None and bool(getattr(self.drive, "configured", False))

    def link(self) -> tuple[bool, str, str]:
        """Кнопка «Выбрать на Диске» в мини-приложении → (можно ли, текст, ссылка на страницу выбора или "")."""
        if not self.available():
            return False, _B["LINK_OFF"], ""
        return True, _B["LINK_OK"], self.issue()

    def zip_available(self) -> bool:
        """Кнопка «Загрузить архив» (LOG-48; в строке «Импорт», LOG-49): ключи Google есть; Picker и подключённый Диск не нужны."""
        return self.zip_links is not None

    def zip_link(self) -> tuple[bool, str, str]:
        """Кнопка архива в мини-приложении → (можно ли, текст, ссылка на страницу загрузки или "")."""
        if not self.zip_available():
            return False, _B["LINK_OFF"], ""
        return True, _B["ZLINK_OK"], self.issue(self.zip_links)

    def issue(self, links: Links | None = None) -> str:
        """Новая одноразовая ссылка на страницу выбора или архива (`TOKEN_TTL`); просроченные nonce стираются."""
        links = links or self.links
        now = self.clock()
        nonce = secrets.token_urlsafe(16)
        with self.db.tx():
            self.db.x("DELETE FROM import_tokens WHERE exp <= ?", now)
            self.db.x("INSERT INTO import_tokens(nonce, exp) VALUES(?, ?)", nonce, now + TOKEN_TTL)
        return links.url(links.sign(self.cfg.owner_id, nonce, now + TOKEN_TTL))

    def token_alive(self, nonce: str) -> bool:
        return self.db.one("SELECT 1 FROM import_tokens WHERE nonce=? AND used IS NULL AND exp > ?",
                           nonce, self.clock()) is not None

    def take_token(self, nonce: str) -> bool:
        """Погасить nonce один раз. Повтор, чужой или просроченный — False."""
        return self.db.x("UPDATE import_tokens SET used=? WHERE nonce=? AND used IS NULL AND exp > ?",
                         self.clock(), nonce, self.clock()) > 0

    def give_back(self, nonce: str) -> None:
        """Вернуть погашенный nonce (до срока): загрузка архива оборвалась или архив не подошёл — ссылка снова
        работает. Импорт начался — не зовётся, ссылка остаётся погашенной."""
        self.db.x("UPDATE import_tokens SET used=NULL WHERE nonce=? AND exp > ?", nonce, self.clock())

    async def start_drive(self, ids: list[str], nonce: str | None = None) -> tuple[int, str]:
        """Файлы, выбранные в Picker → новый импорт. → (HTTP-статус, текст страницы). `nonce` ссылки гасится только
        после проверок занятости и Диска: при 409 и 503 ссылка остаётся рабочей для повтора."""
        if self.active() is not None:  # без ожидания замка: шаг идущего импорта может читать Диск
            return 409, _B["PAGE_BUSY"]
        async with self.lock:
            if self.active() is not None:
                return 409, _B["PAGE_BUSY"]
            if not getattr(self.drive, "configured", False):
                return 503, _B["PAGE_NO_DRIVE"]
            if nonce is not None and not self.take_token(nonce):
                return 403, _B["PAGE_EXPIRED"]
            await self._create("drive", [{"drive_id": i} for i in ids])
        self.kick.set()
        return 200, _B["PAGE_STARTED"]

    async def _create(self, source: str, files: list[dict]) -> int:
        """Импорт и его файлы одной транзакцией, затем сообщение прогресса и `import_started`."""
        now = self.clock()
        with self.db.tx():
            run_id = self.db.ins("INSERT INTO import_runs(source, created, state, total, stats) VALUES(?,?,?,?,?)",
                                 source, now, "read", len(files), "{}")
            for f in files:
                self._insert_file(run_id, f)
        await self._started(run_id, source, len(files))
        return run_id

    def _insert_file(self, run_id: int, f: dict) -> None:
        self.db.ins("INSERT INTO import_files(run_id, drive_id, name, state, kind, mode, day, reason, hash, body) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)", run_id, f.get("drive_id", ""), f.get("name", ""),
                    f.get("state", "new"), f.get("kind", ""), f.get("mode", ""), f.get("day", ""),
                    f.get("reason", ""), f.get("hash", ""), f.get("body"))

    async def _started(self, run_id: int, source: str, n: int) -> None:
        """Импорт поставлен: журнал, `import_started`, сообщение прогресса."""
        log.info("import: started (%s), files=%s", source, n)
        self._metric("import_started")
        mid = await self._send(self._progress_text(run_id))
        if mid is not None:
            self._set(run_id, msg_id=mid, shown=self._progress_text(run_id))

    # --- zip в чате -----------------------------------------------------------------------------------------------
    async def on_document(self, m: dict) -> bool:
        """Документ в чате (`Bot.on_document`): zip — импорт, остальное — не наше (False)."""
        doc = m.get("document") or {}
        name = str(doc.get("file_name") or "")
        if not (name.lower().endswith(ARCHIVE_EXTS) or doc.get("mime_type") in ZIP_MIMES):
            return False
        if self.active() is not None:
            await self._send(_B["BUSY"])
            return True
        if int(doc.get("file_size") or 0) > ZIP_MAX_BYTES:
            await self._send(_B["ZIP_BIG"])
            return True
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.tmp_dir / f"{secrets.token_hex(8)}.arc"
        try:
            try:
                size = await self.tg.download_to(doc["file_id"], tmp)
            except (TelegramError, KeyError, OSError) as e:
                log.warning("import: zip download: %s", type(e).__name__)
                await self._send(_B["ZIP_FAILED"])
                return True
            if size > ZIP_MAX_BYTES:
                await self._send(_B["ZIP_BIG"])
                return True
            outcome = await self._import_zip(tmp, "zip", ZIP_MAX_MEMBERS, ZIP_MAX_UNPACKED)
        finally:
            tmp.unlink(missing_ok=True)
        if outcome == "limit":
            await self._send(_B["ZIP_LIMIT"].format(files=ZIP_MAX_MEMBERS, mb=ZIP_MAX_UNPACKED // (1024 * 1024)))
        elif outcome in ("bad", "nothing", "busy"):
            await self._send(_B[{"bad": "ZIP_BAD", "nothing": "ZIP_NOTHING", "busy": "BUSY"}[outcome]])
        return True

    async def _import_zip(self, path: Path, source: str, max_members: int, max_unpacked: int) -> str:
        """Архив → новый импорт (zip в чате и страница архива). Файлы читаются по одному в потоке и сразу ложатся
        строками `import_files` (в памяти — один файл); импорт до конца разбора в шаге `loading`, чтобы шаг его не
        трогал. → `started` | `busy` | `bad` | `limit` | `nothing`. Предел посреди обхода (бомба) — импорт и его
        строки стираются. Архив удаляет зовущий."""
        if self.active() is not None:
            return "busy"
        async with self.lock:
            if self.active() is not None:
                return "busy"
            gen = iter_archive(path, max_members, max_unpacked)
            try:
                item = await asyncio.to_thread(next, gen, None)
            except ZipRefused as e:
                return e.reason
            if item is None:
                return "nothing"
            today = self._today()
            run_id = self.db.ins("INSERT INTO import_runs(source, created, state, total, stats) VALUES(?,?,?,?,?)",
                                 source, self.clock(), "loading", 0, "{}")
            self._loading = run_id
            n = 0
            try:
                while item is not None:
                    if item["text"] is None:
                        f = {"name": item["name"], "reason": item["reason"],
                             "state": "skipped" if item["reason"] == "own" else "failed"}
                    else:
                        f = _with_body(item["name"], item["text"],
                                       classify(item["name"], item["text"], item["fdate"], today))
                    item = None  # текст файла не держится, пока читается следующий
                    self._insert_file(run_id, f)
                    n += 1
                    item = await asyncio.to_thread(next, gen, None)
            except ZipRefused as e:
                self._drop_run(run_id)
                return e.reason
            except BaseException:
                self._drop_run(run_id)
                raise
            finally:
                gen.close()
                self._loading = None
            self._set(run_id, state="read", total=n)
            await self._started(run_id, source, n)
        self.kick.set()
        return "started"

    def _drop_run(self, run_id: int) -> None:
        with self.db.tx():
            self.db.x("DELETE FROM import_files WHERE run_id=?", run_id)
            self.db.x("DELETE FROM import_runs WHERE id=?", run_id)

    # --- вопрос о дате --------------------------------------------------------------------------------------------
    async def on_answer(self, rest: str) -> str:
        """Кнопки вопроса о дате (`bot.callbacks["imp"]`): `keep:<run>` — дата файла, `own:<run>` — ждём дату текстом.
        Кнопка прежнего импорта — `A_STALE`, ничего не меняется."""
        action, _, rid = rest.partition(":")
        async with self.lock:
            run = self.active()
            if run is None or str(run["id"]) != rid or run["state"] not in ("ask", "date"):
                return _B["A_STALE"]
            if action == "keep":
                self._keep(run["id"])
                answer = _B["A_KEEP"]
            elif action == "own":
                self._set(run["id"], state="date")
                answer = _B["A_OWN"]
            else:
                return ""
        self.kick.set()
        return answer

    def _keep(self, run_id: int) -> None:
        self.db.x("UPDATE import_files SET state='read' WHERE run_id=? AND state='wait'", run_id)
        self._set(run_id, state="write")

    async def on_text(self, text: str) -> bool:
        """Текст человека, пока импорт ждёт свою дату: дата — ставится всем файлам без даты (True); дата в будущем или
        до 1900 — просьба другой (True); не дата — обычная запись (False)."""
        run = self.active()
        if run is None or run["state"] != "date" or len(text) > 60 or not _matches(text):
            return False
        d = parse_date(text, self._today())
        if d is None:
            await self._send(_B["DATE_BAD"])
            return True
        async with self.lock:
            cur = self.active()  # пока ждали замок, шаг мог закрыть вопрос по ASK_TTL — второго итога не будет
            if cur is None or cur["id"] != run["id"] or cur["state"] != "date":
                return False
            self.db.x("UPDATE import_files SET state='read', mode='own', day=? WHERE run_id=? AND state='wait'",
                      d.isoformat(), run["id"])
            self._set(run["id"], state="write")
        await self._send(_B["DATE_OK"].format(date=d.strftime("%d.%m.%Y")))
        self.kick.set()
        return True

    # --- шаг ------------------------------------------------------------------------------------------------------
    async def step(self) -> None:
        async with self.lock:
            run = self.active()
            if run is None:
                return
            state = run["state"]
            if state == "loading":  # разбор архива прервался падением процесса: архива уже нет
                if self._loading != run["id"]:
                    self._drop_run(run["id"])
                return
            if state == "read":
                await self._read(run)
            elif state in ("ask", "date") and self.clock() - float(self._stats(run).get("asked") or 0) > ASK_TTL:
                self._keep(run["id"])
            elif state == "write":
                await self._write(run)
            elif state == "process":
                await self._process(run)
            elif state == "notice":
                await self._notice(run)
            await self._show(run["id"])

    async def _read(self, run) -> None:
        """Файлы с Диска по `READ_PER_STEP` за шаг; все прочитаны — запись известных дат и, если есть файлы без даты,
        вопрос."""
        files = self.db.q("SELECT * FROM import_files WHERE run_id=? AND state='new' ORDER BY id LIMIT ?",
                          run["id"], READ_PER_STEP)
        own = self._own_ids()
        for f in files:
            try:
                fields = await self._read_one(f["drive_id"], own)
            except RateLimited:
                log.warning("import: rate limited")
                return
            except DriveLost:
                self.db.x("UPDATE import_files SET state='failed', reason='drive' WHERE run_id=? AND state='new'",
                          run["id"])
                break
            except Exception as e:  # «ядовитый» файл: после TRIES попыток — failed, импорт идёт дальше
                log.warning("import: read failed: %s", type(e).__name__)
                self._failed_try(run["id"], f["id"])
                continue
            sets = ", ".join(f"{k}=?" for k in fields)
            self.db.x(f"UPDATE import_files SET {sets} WHERE id=?", *fields.values(), f["id"])
        if self.db.one("SELECT 1 FROM import_files WHERE run_id=? AND state='new'", run["id"]):
            self.kick.set()
            return
        self._set(run["id"], state="write")
        await self._write(self.db.one("SELECT * FROM import_runs WHERE id=?", run["id"]))

    def _own_ids(self) -> set[str]:
        """id файлов и папок, которые vetka сама ведёт на Диске человека: файлы дней (`day_files`, и стёртых —
        `day_files_gone`), папки «Vetka» и годов, а также то, что Диск знает в текущей операции (`Drive.own_ids`:
        корневая папка, портрет и прочие файлы по путям)."""
        ids: set[str] = set()
        for r in self.db.q("SELECT file_id, folder_id, parent_id FROM day_files"):
            ids.update((r["file_id"], r["folder_id"], r["parent_id"]))
        ids.update(r["file_id"] for r in self.db.q("SELECT file_id FROM day_files_gone"))
        own = getattr(self.drive, "own_ids", None)
        if callable(own):
            ids |= own()
        ids.discard("")
        return ids

    def _failed_try(self, run_id: int, file_id: int) -> None:
        """Исключение на файле: счёт попыток в `stats.tries`; `TRIES`-я — файл `failed` (`error`), текст стирается."""
        st = self._stats(self.db.one("SELECT stats FROM import_runs WHERE id=?", run_id))
        tries = st.get("tries") if isinstance(st.get("tries"), dict) else {}
        n = int(tries.get(str(file_id)) or 0) + 1
        if n >= TRIES:
            tries.pop(str(file_id), None)
            self.db.x("UPDATE import_files SET state='failed', reason='error', body=NULL WHERE id=?", file_id)
        else:
            tries[str(file_id)] = n
        self._set(run_id, stats={**st, "tries": tries})

    async def _read_one(self, file_id: str, own: set[str] = frozenset()) -> dict:
        """Один файл с Диска → поля `import_files`. 404 — `unread`; не тот тип — `format`; файл самой vetka (id или
        папка-родитель из `own`) — `own`, не читается; сбой — `error`."""
        try:
            meta = await self.drive.picked_meta(file_id)
            if meta is None or meta.get("trashed"):
                return {"state": "failed", "reason": "unread"}
            name, mime = str(meta.get("name") or ""), str(meta.get("mimeType") or "")
            if file_id in own or own.intersection(meta.get("parents") or ()):
                return {"state": "skipped", "reason": "own", "name": name}
            kind = kind_of(name, mime)
            if kind is None:
                return {"state": "skipped", "reason": "format", "name": name}
            if int(meta.get("size") or 0) > FILE_MAX_BYTES:
                return {"state": "skipped", "reason": "big", "name": name}
            data = await self.drive.picked_body(file_id, GDOC_MIME if kind == "gdoc" else mime, FILE_MAX_BYTES)
        except (RateLimited, DriveLost):
            raise
        except DriveError as e:
            log.warning("import: read: %s", type(e).__name__)
            return {"state": "failed", "reason": "big" if "too large" in str(e) else "error"}
        if data is None:
            return {"state": "failed", "reason": "unread", "name": name}
        fdate = _iso_day(str(meta.get("modifiedTime") or ""), self.cfg.tz)  # день в поясе человека, а не UTC
        if kind == "docx":
            try:  # разбор XML — в потоке: цикл событий (бот, админка, /health) не ждёт
                text, created = await asyncio.to_thread(docx_text, data)
            except TooBig:
                return {"state": "skipped", "reason": "big", "name": name}
            except ValueError:
                return {"state": "failed", "reason": "error", "name": name}
            fdate = created or fdate
        else:
            text = decode(data)
        return {**{"kind": "", "mode": "", "day": "", "reason": ""},
                **_with_body(name, text, classify(name, text, fdate, self._today()))}

    async def _write(self, run) -> None:
        """Файлы с известной датой → записи; есть файлы без даты — один вопрос (или ждём ответа); всё записано — итог."""
        retry = False
        for f in self.db.q("SELECT * FROM import_files WHERE run_id=? AND state='read' ORDER BY id", run["id"]):
            try:
                self._write_file(f)
            except Exception as e:  # «ядовитый» файл: транзакция откатилась; после TRIES попыток — failed
                log.warning("import: write failed: %s", type(e).__name__)
                self._failed_try(run["id"], f["id"])
                retry = True
        self.outbox.kick.set()
        if retry and self.db.one("SELECT 1 FROM import_files WHERE run_id=? AND state='read'", run["id"]):
            return  # следующий шаг — через STEP_EVERY
        waiting = self.db.one("SELECT count(*) AS n FROM import_files WHERE run_id=? AND state='wait'", run["id"])["n"]
        if waiting:
            st = self._stats(run)
            mid = await self._send(_B["ASK"].format(n=waiting), buttons(
                [(_B["B_KEEP"], f"{PREFIX}:keep:{run['id']}"), (_B["B_OWN"], f"{PREFIX}:own:{run['id']}")]))
            self._set(run["id"], state="ask", stats={**st, "asked": self.clock(), "ask_msg": mid})
            return
        await self._finish_write(run["id"])

    def _write_file(self, f) -> None:
        """Один файл → записи своих дней (или строки портрета) одной транзакцией. Повтор — пропуск `duplicate`."""
        dup = self.db.one("SELECT 1 FROM import_files WHERE state='done' AND id != ? AND "
                          "((drive_id != '' AND drive_id = ?) OR (hash != '' AND hash = ?))",
                          f["id"], f["drive_id"], f["hash"])
        if dup:
            self.db.x("UPDATE import_files SET state='skipped', reason='duplicate', body=NULL WHERE id=?", f["id"])
            return
        today = self._today()
        if f["kind"] == "portrait":
            with self.db.tx():
                n = self._portrait(f["body"] or "", today)
                self.db.x("UPDATE import_files SET state='done', body=NULL, entries=0, portrait=? WHERE id=?",
                          n, f["id"])
            return
        body = f["body"] or ""
        days = split_days(body, today) if f["mode"] == "heads" else [(date.fromisoformat(f["day"]), body)]
        line = _B["LINE_APPROX" if f["mode"] == "file" else "LINE"].format(name=f["name"])
        now = self.clock()
        n = 0
        with self.db.tx():
            for d, text in days:
                for hm, chunk in blocks(text):
                    eid = self.db.add_entry(source="import", day=d.isoformat(), time=hm, created=now,
                                            text=f"{line}\n{chunk}")
                    self.db.ins("INSERT INTO import_entries(entry_id, run_id, file_id, day) VALUES(?,?,?,?)",
                                eid, f["run_id"], f["id"], d.isoformat())
                    enqueue_entry(self.db, eid, [])
                    n += 1
            self.db.x("UPDATE import_files SET state=?, reason=?, body=NULL, entries=? WHERE id=?",
                      "done" if n else "skipped", "" if n else "empty", n, f["id"])

    def _portrait(self, text: str, today: date) -> int:
        """Наблюдения файла портрета → `portrait` (без повторов и стоп-листа). Без своей транзакции."""
        rows, _ = portrait_lines(text, today)
        rejected = {memory._norm_obs(r["text"]) for r in self.db.q("SELECT text FROM portrait_rejected")}
        have = {memory._norm_obs(r["text"]) for r in self.db.q("SELECT text FROM portrait")}
        now, n = self.clock(), 0
        for cat, obs, day, hm in rows:
            norm = memory._norm_obs(obs)
            if not norm or norm in rejected or norm in have:
                continue
            src = self.db.one("SELECT id FROM entries WHERE day=? ORDER BY id LIMIT 1", day)
            self.db.ins("INSERT INTO portrait(entry_id, day, time, category, person, text, created, updated) "
                        "VALUES(?,?,?,?,?,?,?,?)", src["id"] if src else 0, day, hm, cat, "",
                        memory._clip(obs, memory.OBS_CHARS), now, now)
            have.add(norm)
            n += 1
        if n:
            memory.mark_portrait_dirty(self.db)
        return n

    async def _finish_write(self, run_id: int) -> None:
        """Всё записано: итог человеку, `import_done`, дальше — обработка (есть советчик) или конец."""
        run = self.db.one("SELECT * FROM import_runs WHERE id=?", run_id)
        days = [r["day"] for r in self.db.q("SELECT DISTINCT day FROM import_entries WHERE run_id=? ORDER BY day",
                                            run_id)]
        self.db.x("UPDATE import_files SET body=NULL WHERE run_id=? AND body IS NOT NULL", run_id)
        files = self.db.q("SELECT state, reason, portrait FROM import_files WHERE run_id=?", run_id)
        done = sum(1 for f in files if f["state"] == "done")
        reasons = {r: sum(1 for f in files if f["state"] in ("skipped", "failed")
                          and SKIP_AS.get(f["reason"], f["reason"]) == r) for r in SKIP_REASONS}
        portrait = sum(f["portrait"] or 0 for f in files)
        if files and reasons["unread"] == len(files):
            text = _B["NONE_READABLE"]
        else:
            fmt_day = lambda s: date.fromisoformat(s).strftime("%d.%m.%Y")  # noqa: E731
            text = _B["SUMMARY"].format(days=len(days), first=fmt_day(days[0]), last=fmt_day(days[-1])) if days \
                else _B["SUMMARY_NONE"]
            if portrait:
                text += "\n" + _B["PORTRAIT_DONE"].format(n=portrait)
            skipped = [_B["SKIP"][r].format(n=n) for r, n in reasons.items() if n]
            if skipped:
                text += "\n\n" + _B["SKIP_HEAD"] + "\n" + "\n".join(f"— {s}" for s in skipped)
            if days and self.advisor is not None:
                text += "\n\n" + _B["PROCESSING"]
        await self._send(text)
        log.info("import: written, files=%s, days=%s", done, len(days))
        self._metric("import_done", files=done, days=len(days))
        st = {**self._stats(run), "days": len(days)}
        self._set(run_id, state="process" if days and self.advisor is not None else "done", stats=st,
                  finished=None if days and self.advisor is not None else self.clock())

    # --- обработка ------------------------------------------------------------------------------------------------
    async def _process(self, run) -> None:
        """Пачка дней лёгким слоем не чаще `PROCESS_EVERY`; всё обработано — «что я заметила». Пауза потолка
        (`paused` или отказ `LimitReached` `pool`) — без сообщений до 1-го числа: попытка не тратится, пачка не
        помечается обработанной; итог придёт позже."""
        st = self._stats(run)
        now = self.clock()
        if now - float(st.get("at") or 0) < PROCESS_EVERY or self.paused():
            return
        days = [r["day"] for r in self.db.q(
            "SELECT DISTINCT day FROM import_entries WHERE run_id=? AND processed IS NULL ORDER BY day LIMIT ?",
            run["id"], BATCH_DAYS)]
        if not days:
            self._set(run["id"], state="notice")
            await self._notice(self.db.one("SELECT * FROM import_runs WHERE id=?", run["id"]))
            return
        marks = ",".join("?" for _ in days)
        ids = [r["entry_id"] for r in self.db.q(
            f"SELECT entry_id FROM import_entries WHERE run_id=? AND processed IS NULL AND day IN ({marks})",
            run["id"], *days)]
        rows = self.db.q(f"SELECT * FROM entries WHERE id IN ({','.join('?' for _ in ids)}) ORDER BY day, id", *ids)
        try:
            result = await memory.import_triage(self.advisor, rows)
        except LimitReached as e:
            if e.why != "pool":
                raise
            return  # потолок отказал этой пачке — не попытка, а пауза
        if result is None and self.paused():  # потолок кончился на этой пачке — не попытка, а пауза
            return
        fails = int(st.get("fails") or 0) + (result is None)
        if result is None and fails < TRIES:
            self._set(run["id"], stats={**st, "at": now, "fails": fails})
            return
        self.db.x(f"UPDATE import_entries SET processed=? WHERE entry_id IN ({','.join('?' for _ in ids)})",
                  now, *ids)
        self._set(run["id"], stats={**st, "at": now, "fails": 0})

    async def _notice(self, run) -> None:
        """Одно сообщение «что я заметила» по импорту; не вышло `TRIES` раз — без него. Пауза потолка — ждём."""
        if self.paused():
            return
        st = self._stats(run)
        rows = self.db.q("SELECT e.day, e.text FROM entries e JOIN import_entries i ON i.entry_id = e.id "
                         "WHERE i.run_id=? ORDER BY e.day, e.id", run["id"])
        by_day: dict[str, list[str]] = {}
        for r in rows:
            by_day.setdefault(r["day"], []).append(r["text"])
        ok = not by_day
        if by_day:
            try:
                await self.advisor.import_notice([(d, "\n\n".join(t)) for d, t in by_day.items()], NOTICE_CHARS)
                ok = True
            except Exception as e:
                log.warning("import: notice: %s", type(e).__name__)
                if getattr(e, "why", None) == "pool" or self.paused():  # пауза потолка: сообщение придёт позже
                    return
                st["notice_fails"] = int(st.get("notice_fails") or 0) + 1
                if st["notice_fails"] < TRIES:
                    self._set(run["id"], stats=st)
                    return
        self._set(run["id"], state="done", finished=self.clock(), stats=st)
        log.info("import: done (%s)", "notice" if ok else "no notice")

    # --- прогресс -------------------------------------------------------------------------------------------------
    def _progress_text(self, run_id: int) -> str:
        rows = self.db.q("SELECT state, mode FROM import_files WHERE run_id=?", run_id)
        done = sum(1 for r in rows if r["state"] != "new")
        no_date = sum(1 for r in rows if r["state"] == "wait" or r["mode"] in ("file", "own"))
        failed = sum(1 for r in rows if r["state"] == "failed")
        return _B["PROGRESS"].format(done=done, total=len(rows), no_date=no_date, failed=failed)

    async def _show(self, run_id: int) -> None:
        """Сообщение прогресса правится, если текст изменился (`editMessageText`); новых сообщений не шлёт."""
        run = self.db.one("SELECT * FROM import_runs WHERE id=?", run_id)
        if run is None or not run["msg_id"]:
            return
        text = self._progress_text(run_id)
        if text == run["shown"]:
            return
        try:
            await self.tg.edit_message_text(self.cfg.owner_id, run["msg_id"], text)
        except TelegramError as e:
            log.warning("import: progress: %s", type(e).__name__)
        self._set(run_id, shown=text)

    def paused(self) -> bool:
        """Обработка импорта на паузе: бюджет советчика (`ImportBudget.paused`) — общий потолок гостей исчерпан."""
        check = getattr(getattr(self.advisor, "budget", None), "paused", None)
        return bool(callable(check) and check())

    def next_delay(self) -> float:
        run = self.active()
        if run is None:
            return 3600.0
        if run["state"] == "process":
            return PROCESS_EVERY
        return STEP_EVERY

    def loop_spec(self) -> LoopSpec:
        """Импорт (исполняет `loops.Dispatcher`): шаг по `kick` или через `next_delay()`."""
        return LoopSpec("import", self.step, self.next_delay, first_delay=5.0, kick=self.kick, label="import step")


def _hash(name: str, text: str) -> str:
    return hashlib.sha256((name + "\x00" + text).encode()).hexdigest()


def _with_body(name: str, text: str, fields: dict) -> dict:
    """Поля прочитанного файла: текст (`body`) хранится только у ждущих записи (`read`, `wait`); у пропущенных —
    нет."""
    keep = fields.get("state") in ("read", "wait")
    return {"name": name, "body": text if keep else None, "hash": _hash(name, text), **fields}


# --- страница выбора и приём списка ----------------------------------------------------------------------------------
CSP = ("default-src 'self'; script-src 'unsafe-inline' https://accounts.google.com https://apis.google.com "
       "https://www.gstatic.com; frame-src https://accounts.google.com https://docs.google.com "
       "https://drive.google.com; connect-src 'self' https://www.googleapis.com https://accounts.google.com; "
       "style-src 'unsafe-inline' https://www.gstatic.com https://accounts.google.com; img-src https: data:; "
       "frame-ancestors 'none'; form-action 'none'; base-uri 'none'")
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "strict-origin-when-cross-origin",
           "X-Content-Type-Options": "nosniff", "Content-Security-Policy": CSP}

_PAGE = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title></title>
<style>body{font:16px system-ui,sans-serif;margin:24px auto;max-width:34rem;padding:0 16px;line-height:1.45}
button{font-size:16px;padding:10px 16px}</style></head><body>
<h3 id="h"></h3><p id="intro"></p>
<p><button id="go" disabled></button></p><p id="st"></p>
<script>
const CFG = __CFG__;
const T = CFG.t, FOLDER = "application/vnd.google-apps.folder";
history.replaceState(null, "", location.pathname);  // токен ссылки не остаётся в адресной строке и истории
document.title = T.title; document.getElementById("h").textContent = T.title;
document.getElementById("intro").textContent = T.intro;
const go = document.getElementById("go"); go.textContent = T.go;
const st = s => document.getElementById("st").textContent = s;
st(T.loading);
let token = null, tokenClient = null, pickerReady = false, sent = false;
function ready(){ if (pickerReady && tokenClient && !sent){ go.disabled = false; st(""); } }
window.gisLoaded = () => { tokenClient = google.accounts.oauth2.initTokenClient({client_id: CFG.clientId,
  scope: CFG.scope, callback: r => { if (r.error){ st(T.signin); return; } token = r.access_token; pick(); }}); ready(); };
window.gapiLoaded = () => gapi.load("picker", () => { pickerReady = true; ready(); });
go.onclick = () => token ? pick() : tokenClient.requestAccessToken({prompt: "select_account"});
function pick(){
  const view = new google.picker.DocsView(google.picker.ViewId.DOCS).setIncludeFolders(true)
    .setSelectFolderEnabled(false).setMimeTypes(CFG.mimes.join(","));
  new google.picker.PickerBuilder().setDeveloperKey(CFG.apiKey).setAppId(CFG.appId).setOAuthToken(token)
    .addView(view).enableFeature(google.picker.Feature.MULTISELECT_ENABLED)
    .enableFeature(google.picker.Feature.SUPPORT_DRIVES).setMaxItems(CFG.max)
    .setCallback(d => picked(d)).build().setVisible(true);
}
async function picked(d){
  if (d.action !== google.picker.Action.PICKED) return;
  const ids = (d.docs || []).filter(x => x.mimeType !== FOLDER).map(x => x.id);
  if (!ids.length){ st(T.nothing); return; }
  // LOG-49: импорт после запуска не отменить — сначала вопрос с числом файлов
  const n = ids.length, m10 = n % 10, m100 = n % 100;
  const form = m10 === 1 && m100 !== 11 ? "one" : m10 >= 2 && m10 <= 4 && (m100 < 12 || m100 > 14) ? "few" : "many";
  if (!window.confirm(T.confirm[form].replace("{n}", n))) return;
  token = null;  // токен Google остаётся в браузере и дальше не нужен; на сервер уходят только id файлов
  go.disabled = true; st(T.sending);
  try {
    const r = await fetch(location.pathname, {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({t: CFG.t_link, ids: ids})});
    const j = await r.json().catch(() => ({}));
    st(j.text || T.net);
    if (r.ok){ sent = true; go.hidden = true; } else { go.disabled = false; }
  } catch (e) { st(T.net); go.disabled = false; }
}
</script>
<script async defer src="https://apis.google.com/js/api.js" onload="gapiLoaded()"></script>
<script async defer src="https://accounts.google.com/gsi/client" onload="gisLoaded()"></script>
</body></html>"""

_MESSAGE = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>vetka</title></head>
<body style="font:16px system-ui,sans-serif;max-width:34rem;margin:3rem auto;padding:0 16px"><p>__TEXT__</p></body></html>"""


def app_id(client_id: str) -> str:
    """Номер проекта Google — числовая часть OAuth client id до первого «-» (нужен Picker для `drive.file`)."""
    head = client_id.split("-", 1)[0]
    return head if head.isdigit() else ""


def page(api_key: str, client_id: str, link_token: str) -> str:
    cfg = {"apiKey": api_key, "clientId": client_id, "appId": app_id(client_id), "scope": SCOPE,
           "mimes": list(PICK_MIMES), "max": MAX_FILES, "t_link": link_token,
           "t": {"title": _B["PAGE_TITLE"], "intro": _B["PAGE_INTRO"], "go": _B["PAGE_GO"],
                 "loading": _B["PAGE_LOADING"], "signin": _B["PAGE_SIGNIN"], "sending": _B["PAGE_SENDING"],
                 "net": _B["PAGE_NET"], "nothing": _B["PAGE_NOTHING"],
                 "confirm": _B["PAGE_CONFIRM"]}}  # LOG-49: «Перенести N файлов?» перед запуском
    # `</` экранируется, чтобы значение не закрыло тег <script>
    return _PAGE.replace("__CFG__", json.dumps(cfg, ensure_ascii=False).replace("</", "<\\/"))


def _message(text: str, status: int) -> web.Response:
    import html as html_mod

    return web.Response(text=_MESSAGE.replace("__TEXT__", html_mod.escape(text)), status=status,
                        content_type="text/html", headers=HEADERS)


class Pages:
    """`GET /import/pick` (страница выбора) и `POST /import/pick` (`{t, ids}` → импорт) на процесс. `route(uid)` —
    `Importer` допущенного ящика или None."""

    def __init__(self, cfg, links: Links, route: Callable[[int], "Importer | None"],
                 clock: Callable[[], float] = time.time):
        self.cfg = cfg
        self.links = links
        self.route = route
        self.clock = clock

    def add_routes(self, app: web.Application) -> None:
        app.router.add_get(ROUTE, self.get)
        app.router.add_post(ROUTE, self.post)

    def _who(self, token) -> tuple["Importer | None", str]:
        parsed = self.links.parse(token) if isinstance(token, str) else None
        if parsed is None:
            return None, ""
        uid, nonce, exp = parsed
        imp = self.route(uid) if exp > self.clock() else None
        return imp, nonce

    async def get(self, request: web.Request) -> web.Response:
        token = request.query.get("t", "")
        imp, nonce = self._who(token)
        if imp is None or not imp.token_alive(nonce):
            return _message(_B["PAGE_EXPIRED"], 403)
        return web.Response(text=page(self.cfg.picker_api_key, self.cfg.google_client_id, token),
                            content_type="text/html", headers=HEADERS)

    async def post(self, request: web.Request) -> web.Response:
        def answer(status: int, text: str) -> web.Response:
            return web.json_response({"ok": status == 200, "text": text}, status=status, headers=HEADERS)

        if (request.content_length or 0) > POST_MAX:
            return answer(400, _B["PAGE_BAD"])
        raw = await request.read()
        try:
            body = json.loads(raw) if len(raw) <= POST_MAX else None
        except ValueError:
            body = None
        # только {t, ids}: токен доступа Google и всё прочее сервер не принимает и не хранит
        if not isinstance(body, dict) or set(body) != {"t", "ids"} or not isinstance(body["ids"], list):
            return answer(400, _B["PAGE_BAD"])
        ids = list(dict.fromkeys(body["ids"]))
        if not ids or not all(isinstance(i, str) and ID_RE.match(i) for i in ids):
            return answer(400, _B["PAGE_BAD"])
        if len(ids) > MAX_FILES:
            return answer(400, _B["PAGE_TOO_MANY"].format(max=MAX_FILES))
        imp, nonce = self._who(body["t"])
        if imp is None or not imp.token_alive(nonce):
            return answer(403, _B["PAGE_EXPIRED"])
        status, text = await imp.start_drive(ids, nonce)  # nonce гасится там, после проверок занятости и Диска
        return answer(status, text)


# --- страница архива и приём zip (LOG-48) -----------------------------------------------------------------------------
ZIP_CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; "
           "img-src data:; frame-ancestors 'none'; form-action 'none'; base-uri 'none'")
ZIP_HEADERS = {**HEADERS, "Content-Security-Policy": ZIP_CSP}
TOKEN_HEADER = "X-Vetka-Token"  # нестандартный заголовок: кросс-сайтовый POST требует preflight, а CORS не включён

_ZIP_PAGE = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title></title>
<style>body{font:16px system-ui,sans-serif;margin:24px auto;max-width:34rem;padding:0 16px;line-height:1.45}
button{font-size:16px;padding:10px 16px}progress{width:100%;height:12px}</style></head><body>
<h3 id="h"></h3><p id="intro"></p><p id="how"></p>
<input type="file" id="file" accept=".zip,.tar,.tgz,.gz,application/zip,application/x-zip-compressed,application/x-tar,application/gzip" hidden>
<p><button id="go"></button></p><div id="ask" hidden><p id="q"></p><p><button id="yes"></button> <button id="other"></button></p></div><progress id="bar" max="100" value="0" hidden></progress><p id="st" aria-live="polite"></p>
<script>
const CFG = __CFG__;
const T = CFG.t;
history.replaceState(null, "", location.pathname);  // токен ссылки не остаётся в адресной строке и истории
document.title = T.title; document.getElementById("h").textContent = T.title;
document.getElementById("intro").textContent = T.intro; document.getElementById("how").textContent = T.how;
const go = document.getElementById("go"), file = document.getElementById("file"), bar = document.getElementById("bar");
const st = s => document.getElementById("st").textContent = s;
const ask = document.getElementById("ask"), yes = document.getElementById("yes");
go.textContent = T.go; yes.textContent = T.yes; document.getElementById("other").textContent = T.other;
const choose = () => { file.value = ""; ask.hidden = true; go.hidden = false; file.click(); };
go.onclick = choose; document.getElementById("other").onclick = choose;
let picked = null;
file.onchange = () => {  // выбор архива — ещё не запуск: сначала «точно?», отменить импорт после запуска нельзя
  const f = file.files && file.files[0];
  if (!f) return;
  if (!/\\.(zip|tar|tgz|tar\\.gz)$/i.test(f.name)) { st(T.not_zip); return; }
  if (f.size > CFG.max) { st(T.big); return; }
  picked = f; st("");
  document.getElementById("q").textContent = T.confirm.replace("{name}", f.name)
    .replace("{mb}", (f.size / 1024 / 1024).toFixed(1).replace(".", ","));
  go.hidden = true; ask.hidden = false;
};
yes.onclick = () => {
  const f = picked;
  if (!f) return;
  ask.hidden = true; go.hidden = false;
  go.disabled = true; bar.hidden = false; bar.value = 0; st(T.uploading.replace("{pct}", "0"));
  const x = new XMLHttpRequest();
  x.open("POST", location.pathname);
  x.setRequestHeader(CFG.header, CFG.t_link);
  x.setRequestHeader("Content-Type", "application/octet-stream");
  x.upload.onprogress = e => { if (e.lengthComputable) { const p = Math.floor(e.loaded * 100 / e.total);
    bar.value = p; st(p >= 100 ? T.reading : T.uploading.replace("{pct}", String(p))); } };
  x.upload.onload = () => { bar.value = 100; st(T.reading); };
  x.onload = () => { let j = {}; try { j = JSON.parse(x.responseText); } catch (e) {}
    st(j.text || T.net); bar.hidden = true;
    if (x.status === 200) { go.hidden = true; } else { go.disabled = false; } };
  x.onerror = x.onabort = () => { st(T.net); bar.hidden = true; go.disabled = false; };
  x.send(f);
};
</script></body></html>"""


def zip_page(link_token: str) -> str:
    cfg = {"t_link": link_token, "header": TOKEN_HEADER, "max": UPLOAD_MAX_BYTES,
           "t": {"title": _B["ZPAGE_TITLE"], "intro": _B["ZPAGE_INTRO"], "how": _B["ZPAGE_HOW"],
                 "go": _B["ZPAGE_GO"], "uploading": _B["ZPAGE_UPLOADING"], "reading": _B["ZPAGE_READING"],
                 "not_zip": _B["ZPAGE_NOT_ZIP"], "big": _B["ZPAGE_BIG"], "net": _B["ZPAGE_NET"],
                 "confirm": _B["ZPAGE_CONFIRM"], "yes": _B["ZPAGE_YES"], "other": _B["ZPAGE_OTHER"]}}
    return _ZIP_PAGE.replace("__CFG__", json.dumps(cfg, ensure_ascii=False).replace("</", "<\\/"))


async def _receive(request: web.Request, tmp: Path) -> str:
    """Тело запроса потоком в `tmp` → `uploaded` | `big` (сверх `UPLOAD_MAX_BYTES`, дальше не читается) | `bad`
    (пусто). В памяти — один кусок `UPLOAD_CHUNK`."""
    size = 0
    with open(tmp, "wb") as f:
        async for chunk in request.content.iter_chunked(UPLOAD_CHUNK):
            size += len(chunk)
            if size > UPLOAD_MAX_BYTES:
                return "big"
            f.write(chunk)
    return "uploaded" if size else "bad"


class ZipPages:
    """`GET /import/zip` (страница загрузки архива) и `POST /import/zip` (тело — сам zip, токен в `TOKEN_HEADER`)
    на процесс (LOG-48). Проверки POST по порядку: Origin — свой адрес (`cfg.public_base`), Content-Length не больше
    `UPLOAD_MAX_BYTES`, токен живой, не идёт другой импорт (409 ссылку не тратит); затем nonce гасится, тело пишется
    потоком в `import-tmp/<случайное>.zip` ящика со счётом байт (сверх предела — 413), разбирается `_import_zip` с
    пределами страницы и удаляется в `finally`. Импорт не начался (обрыв, не zip, предел, пусто) — nonce
    возвращается (`give_back`): человек выбирает другой архив по той же ссылке до её срока."""

    def __init__(self, cfg, links: Links, route: Callable[[int], "Importer | None"],
                 clock: Callable[[], float] = time.time):
        self.cfg = cfg
        self.links = links
        self.route = route
        self.clock = clock

    def add_routes(self, app: web.Application) -> None:
        app.router.add_get(ZIP_ROUTE, self.get)
        app.router.add_post(ZIP_ROUTE, self.post)

    def _who(self, token) -> tuple["Importer | None", str]:
        parsed = self.links.parse(token) if isinstance(token, str) and token else None
        if parsed is None:
            return None, ""
        uid, nonce, exp = parsed
        imp = self.route(uid) if exp > self.clock() else None
        return imp, nonce

    async def get(self, request: web.Request) -> web.Response:
        token = request.query.get("t", "")
        imp, nonce = self._who(token)
        if imp is None or not imp.token_alive(nonce):
            return _message(_B["PAGE_EXPIRED"], 403)
        return web.Response(text=zip_page(token), content_type="text/html", headers=ZIP_HEADERS)

    async def post(self, request: web.Request) -> web.Response:
        def answer(status: int, text: str) -> web.Response:
            return web.json_response({"ok": status == 200, "text": text}, status=status, headers=ZIP_HEADERS)

        if request.headers.get("Origin", "") != self.cfg.public_base:
            return answer(403, _B["PAGE_EXPIRED"])
        if (request.content_length or 0) > UPLOAD_MAX_BYTES:
            return answer(413, _B["ZPAGE_BIG"])
        imp, nonce = self._who(request.headers.get(TOKEN_HEADER, ""))
        if imp is None or not imp.token_alive(nonce):
            return answer(403, _B["PAGE_EXPIRED"])
        if imp.active() is not None:
            return answer(409, _B["PAGE_BUSY"])
        if not imp.take_token(nonce):
            return answer(403, _B["PAGE_EXPIRED"])
        imp.tmp_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = imp.tmp_dir / f"{secrets.token_hex(16)}.arc"
        outcome = "net"
        try:
            try:
                outcome = await _receive(request, tmp)
            except Exception as e:  # обрыв клиента посреди тела (ClientPayloadError, ConnectionResetError и т. п.)
                log.warning("import: archive upload: %s", type(e).__name__)
            if outcome == "uploaded":
                outcome = await imp._import_zip(tmp, "archive", UPLOAD_MAX_MEMBERS, UPLOAD_MAX_UNPACKED)
        finally:  # и при исключении, и при отмене: архива нет, ссылка снова работает, если импорт не начался
            tmp.unlink(missing_ok=True)
            if outcome != "started":
                imp.give_back(nonce)
        log.info("import: archive %s", outcome)
        if outcome == "started":
            return answer(200, _B["PAGE_STARTED"])
        if outcome == "limit":
            return answer(400, _B["ZPAGE_LIMIT"].format(files=MAX_FILES, mb=UPLOAD_MAX_UNPACKED // (1024 * 1024)))
        status, key = {"big": (413, "ZPAGE_BIG"), "bad": (400, "ZPAGE_BAD"), "nothing": (400, "ZPAGE_NOTHING"),
                       "busy": (409, "PAGE_BUSY")}.get(outcome, (400, "ZPAGE_NET"))
        return answer(status, _B[key])


__all__ = ["Importer", "ImportBudget", "Links", "Pages", "ZipPages", "app_id", "classify", "docx_text",
           "head_date", "iter_zip", "parse_date", "read_zip", "split_days", "zip_page"]
