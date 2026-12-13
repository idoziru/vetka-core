"""Формат дневника на Диске (SPEC §3): файл дня, папка вложений, блок записи.

Файл дня `2026/2026-12-08.md`, вложения `2026/2026-12-08/0914.ogg`.
Блок записи:

    ## 09:14
    Текст записи.
    Место: Лимасол, ул. …
    [голос](2026-12-08/0914.ogg)

Разговор (LOG-19): ответ владельца на сообщение бота — тот же блок, но сначала метка и текст бота цитатой,
потом «Я:» и слова владельца; ответ советчика в разговоре — отдельный блок с тем же временем:

    ## 14:32
    Бот (отклик, 14:30):
    > текст сообщения бота
    Я:
    Текст или расшифровка владельца.

    ## 14:32
    Советчик:
    > ответ советчика

Без цитаты метка стоит одна: «Вопрос дневнику», «Советчик (ответ выше, 14:33)». Сообщение бота другого дня —
метка с датой: «Бот (разбор, 2026-12-08 09:10):». Метки — строки формата файла, поэтому живут здесь, а не в texts.
Строки цитаты начинаются с «> »: такая строка не совпадает с `## ЧЧ:ММ`; `](` в цитате меняется на `] (`, чтобы
ссылка из текста бота не считалась вложением дня (`links`, `delete._block_files`, `dayFile_` моста).
`owner_text` отдаёт из блока только слова владельца («В этот день», крючки подсказок).

Все функции чистые: время приходит готовым, часовой пояс передаётся явно.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

HEADER_RE = re.compile(r"^## (\d\d):(\d\d)$")
DAY_PATH_RE = re.compile(r"^(\d{4})/(\d{4}-\d\d-\d\d)\.md$")
LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
TRANSCRIBE_LATER = "Расшифровка позже."

# Метки разговора (LOG-19): вид сообщения бота → слово в метке «Бот (<вид>, ЧЧ:ММ)»
BOT_KINDS = {
    "review": "разбор", "chatgpt": "разбор из ChatGPT", "advice": "совет", "answer": "ответ на вопрос",
    "section": "подробности по пункту", "followup": "ответ советчика", "echo": "отклик", "hint": "три темы",
    "onthisday": "В этот день", "step": "напоминание о шаге",
    # LOG-22 этап 2: сообщения первым (proactive.py)
    "pro_event": "вопрос о событии", "pro_heavy": "вопрос после тяжёлого дня", "pro_practice": "проверка практики",
    "pro_onthisday": "В этот день", "pro_story": "вопрос о прошлом", "pro_return": "возврат к сюжету",
    "pro_chapter": "глава месяца",
    # LOG-17 (советчик, этап 3)
    "pro_finding": "находка недели", "pro_close": "сказать близким", "pro_portrait": "что нового в портрете",
    "letter": "черновик письма",
}
BOT_KIND_OTHER = "сообщение"  # сообщение бота без сохранённого текста (до LOG-19 или служебное)
ASK_LABEL = "Вопрос дневнику"
OWNER_LABEL = "Я:"
ADVISOR_LABEL = "Советчик:"
QUOTE_PREFIX = "> "


def local_dt(unix_ts: float, tz: ZoneInfo) -> datetime:
    """Время сообщения Telegram (unix, UTC) → местное время дневника."""
    return datetime.fromtimestamp(unix_ts, tz=timezone.utc).astimezone(tz)


def day_str(dt: datetime | date) -> str:
    return dt.strftime("%Y-%m-%d")


def hhmm(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def day_path(day: str) -> str:
    """`2026-12-08` → `2026/2026-12-08.md`."""
    return f"{day[:4]}/{day}.md"


def media_dir(day: str) -> str:
    """`2026-12-08` → `2026/2026-12-08` (папка вложений дня от корня дневника)."""
    return f"{day[:4]}/{day}"


def day_from_path(path: str) -> str | None:
    m = DAY_PATH_RE.match(path)
    if not m or not m.group(2).startswith(m.group(1)):
        return None
    return m.group(2)


def attachment_name(time: str, ext: str, taken: set[str]) -> str:
    """Имя вложения по времени записи; в одну минуту — суффиксы `-2`, `-3`."""
    base = time.replace(":", "")
    name = f"{base}.{ext}"
    n = 2
    while name in taken:
        name = f"{base}-{n}.{ext}"
        n += 1
    return name


@dataclass
class Attachment:
    kind: str  # voice | photo
    name: str  # имя файла в папке дня


@dataclass
class Entry:
    day: str
    time: str
    text: str = ""
    place: str = ""
    attachments: list[Attachment] = field(default_factory=list)
    quote_label: str = ""  # LOG-19: «Бот (отклик, 14:30)», «Вопрос дневнику», «Советчик (ответ выше, 14:33)»
    quote: str = ""  # LOG-19: текст сообщения бота, на которое ответили
    advisor: bool = False  # LOG-19: блок — ответ советчика в разговоре


def _when(at: datetime, day: str) -> str:
    """Время в метке: «14:30» в тот же день, «2026-12-08 09:10» — в другой."""
    return hhmm(at) if day_str(at) == day else f"{day_str(at)} {hhmm(at)}"


def bot_label(kind: str, at: float, day: str, tz: ZoneInfo) -> str:
    """Метка цитаты: «Бот (отклик, 14:30)». `at` — unix-время сообщения бота, `day` — день записи."""
    return f"Бот ({BOT_KINDS.get(kind, BOT_KIND_OTHER)}, {_when(local_dt(at, tz), day)})"


def answer_above_label(answer_day: str, answer_time: str, day: str) -> str:
    """Ссылка на уже сохранённый ответ советчика без повтора текста: «Советчик (ответ выше, 14:33)»."""
    when = answer_time if answer_day == day else f"{answer_day} {answer_time}"
    return f"Советчик (ответ выше, {when})"


def quote_lines(text: str) -> str:
    """Текст бота → строки цитаты «> …» (пустая строка — «>»); `](` → `] (`, чтобы ссылка не стала вложением."""
    out = []
    for line in text.strip().replace("\r\n", "\n").split("\n"):
        line = line.rstrip().replace("](", "] (")
        out.append(QUOTE_PREFIX + line if line else QUOTE_PREFIX.rstrip())
    return "\n".join(out)


def owner_text(block_text: str) -> str:
    """Только слова владельца из тела блока: блок советчика — "", разговор — всё после «Я:», иначе — весь текст."""
    lines = block_text.strip().split("\n")
    if lines[0] == ADVISOR_LABEL:
        return ""
    head = lines[0]
    if head == ASK_LABEL or head.startswith(("Бот (", "Советчик (ответ выше")):
        if OWNER_LABEL in lines:
            return "\n".join(lines[lines.index(OWNER_LABEL) + 1:]).strip()
    return block_text.strip()


def escape_text(text: str) -> str:
    """Строка текста, похожая на заголовок записи, экранируется `\\`, чтобы не сломать разбор."""
    lines = text.split("\n")
    return "\n".join("\\" + ln if HEADER_RE.match(ln) else ln for ln in lines)


def render_entry(entry: Entry) -> str:
    """Блок записи без завершающей пустой строки (разделитель добавляет мост)."""
    lines = [f"## {entry.time}"]
    text = entry.text.strip()
    if entry.advisor:  # ответ советчика (LOG-19): весь текст цитатой, место и вложений нет
        lines += [ADVISOR_LABEL, quote_lines(text)]
        return "\n".join(lines) + "\n"
    if entry.quote_label:  # ответ на сообщение бота (LOG-19): метка, цитата, «Я:»
        quote = entry.quote.strip()
        lines.append(entry.quote_label + (":" if quote else ""))
        if quote:
            lines.append(quote_lines(quote))
        lines.append(OWNER_LABEL)
    if text:
        lines.append(escape_text(text))
    if entry.place:
        lines.append(f"Место: {entry.place}")
    for att in entry.attachments:
        rel = f"{entry.day}/{att.name}"
        if att.kind == "photo":
            lines.append(f"![фото]({rel})")
        else:
            lines.append(f"[голос]({rel})")
    return "\n".join(lines) + "\n"


@dataclass
class Block:
    time: str | None  # None — текст до первого заголовка
    text: str


def parse_day(text: str) -> list[Block]:
    """Файл дня → блоки по строкам ровно `## HH:MM`."""
    blocks: list[Block] = []
    time: str | None = None
    buf: list[str] = []

    def flush() -> None:
        body = "\n".join(buf).strip()
        if time is not None or body:
            blocks.append(Block(time, body))

    for line in text.replace("\r\n", "\n").split("\n"):
        m = HEADER_RE.match(line)
        if m:
            flush()
            time = f"{m.group(1)}:{m.group(2)}"
            buf = []
        else:
            buf.append(line)
    flush()
    return blocks


def links(block_text: str) -> list[str]:
    """Относительные ссылки на вложения из текста блока."""
    return LINK_RE.findall(block_text)


def day_file(day: str, path: str) -> bool:
    """Путь вложения этого дня от корня дневника: строго `ГГГГ/ГГГГ-ММ-ДД/<имя>`.

    Правило `trash_entry` моста (`dayFile_` в apps-script/Code.gs): ссылка на другой день, веб-ссылка,
    `..`, `\\` и пустые сегменты вложением дня не считаются и не удаляются ни на Диске, ни локально.
    """
    parts = path.split("/")
    return (len(parts) == 3 and parts[0] == day[:4] and parts[1] == day
            and parts[2] not in ("", ".", "..") and "\\" not in path)


def cut_blocks(text: str, time: str | None) -> tuple[str, list[Block]]:
    """Вырезать из файла дня все блоки `## HH:MM` с этим временем (`None` — весь день).

    Вернуть (остаток, вырезанные блоки). Остальные блоки сохраняются строка в строку,
    между ними одна пустая строка, как при дописывании (`append` моста). Текст до первого
    заголовка вырезается только вместе со всем днём. Нет совпадений — остаток равен исходному тексту.
    Тот же алгоритм — `cutBlocks_` в apps-script/Code.gs.
    """
    segments: list[tuple[str | None, list[str]]] = [(None, [])]
    for line in text.replace("\r\n", "\n").split("\n"):
        m = HEADER_RE.match(line)
        if m:
            segments.append((f"{m.group(1)}:{m.group(2)}", [line]))
        else:
            segments[-1][1].append(line)
    keep: list[str] = []
    removed: list[Block] = []
    for seg_time, lines in segments:
        raw = "\n".join(lines).rstrip()
        if seg_time is None:
            raw = raw.lstrip("\n")
            if not raw.strip():
                continue
        if time is None or (seg_time is not None and seg_time == time):
            body = "\n".join(lines[1:] if seg_time is not None else lines).strip()
            removed.append(Block(seg_time, body))
        else:
            keep.append(raw)
    if time is not None and not removed:
        return text, []
    return ("\n\n".join(keep) + "\n") if keep else "", removed
