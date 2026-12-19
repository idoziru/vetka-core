"""HTML для Telegram (`parse_mode=HTML`): белый список тегов, нарезка длинных ответов, повтор без разметки.

Ответ модели приходит как HTML. `sanitize` оставляет только теги, которые понимает Telegram
и которые разрешены советчику (`b i u s code pre blockquote`, `blockquote expandable`), всё
остальное экранирует, лишние закрывающие теги выбрасывает, незакрытые закрывает.
`split_html` режет длинный текст по абзацам, затем по строкам, затем по знакам; на границе
куска открытые теги закрываются и открываются снова в следующем куске.
`send_html` шлёт куски; если Telegram не разобрал разметку («can't parse entities»), этот кусок
уходит тем же текстом без разметки — ответ не теряется. Кнопки (`reply_markup`) — у последнего куска.
`count_sections` считает пронумерованные разделы разбора («1.», «2.»…) для кнопок подробностей,
`section_labels` берёт им подписи из блока «Поговорить подробнее:» (строки «1 — о …», LOG-15),
`step_line` — строку «Шаг: …» для напоминания о шаге.
`deliver_html` / `deliver_text` шлют ответ новыми сообщениями и затем удаляют заглушку «⏳ …» (`Stub`);
не удалилась — остаётся.
Подписи внизу сообщений (LOG-18, `texts.CAPTION_*`) бот добавляет только при отправке, после сохранения
разбора: `html_caption` — к HTML курсивом через пустую строку (до нарезки, попадает в последний кусок),
`split_with_caption` — к обычному тексту в последнем куске; `strip_caption` вырезает её из текста сообщения,
который уходит модели в контекст или правится после нажатия кнопки.

Длина считается в единицах UTF-16 по исходному HTML: так считает Telegram, а видимый текст
после разбора разметки только короче.
"""

from __future__ import annotations

import contextlib
import html as _html
import logging
import re

from . import bots, texts
from .guest_texts import GUEST_CAPTIONS  # LOG-26 этап 4: подписи бота гостю на «вы»
from .telegram import TelegramError, split_text

log = logging.getLogger(__name__)

LIMIT = 4096
_RESERVE = 256  # запас куска под закрытие и повторное открытие тегов на границе

# имя тега в ответе модели → имя в Telegram
TAGS = {"b": "b", "strong": "b", "i": "i", "em": "i", "u": "u", "ins": "u", "s": "s", "strike": "s",
        "del": "s", "code": "code", "pre": "pre", "blockquote": "blockquote"}
_TAG_RE = re.compile(r"<(/?)([a-zA-Z]+)([^<>]*)>")
_ENTITY_RE = re.compile(r"&(amp|lt|gt|quot|#\d{1,7}|#x[0-9a-fA-F]{1,6});")
_NUMBERED_RE = re.compile(r"^\s*(\d{1,2})[.)](?=\s|$)", re.M)
MAX_SECTIONS = 5
_TALK_HEAD_RE = re.compile(r"^\s*Поговорить подробнее\s*[:.]?\s*$", re.I)
_TALK_LINE_RE = re.compile(r"^\s*(\d)\s*[—–-]\s*(.+?)\s*$")
_ABOUT_RE = re.compile(r"^(о|об|обо)\s+", re.I)
LABEL_WORDS = 2
LABEL_CHARS = 18
STEP_PREFIX = "шаг:"
STEP_CHARS = 300


def ulen(s: str) -> int:
    """Длина в единицах UTF-16, как её считает Telegram."""
    return len(s.encode("utf-16-le")) // 2


def esc(text: str) -> str:
    """Обычный текст → безопасный для HTML Telegram."""
    return _html.escape(text, quote=False)


def _esc_text(text: str) -> str:
    """Текст между тегами: `<` и `>` экранируются, `&` — если это не готовая сущность."""
    out, pos = [], 0
    for m in _ENTITY_RE.finditer(text):
        out.append(esc(text[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(esc(text[pos:]))
    return "".join(out)


def _open_tag(name: str, attrs: str) -> str:
    if name == "blockquote" and re.search(r"\bexpandable\b", attrs):
        return "<blockquote expandable>"
    return f"<{name}>"


def sanitize(text: str) -> str:
    """Ответ модели → HTML только из разрешённых тегов, с правильной вложенностью."""
    out: list[str] = []
    stack: list[str] = []
    pos = 0
    for m in _TAG_RE.finditer(text):
        out.append(_esc_text(text[pos:m.start()]))
        pos = m.end()
        closing, raw_name, attrs = m.group(1), m.group(2).lower(), m.group(3)
        if raw_name == "br" and not closing:
            out.append("\n")
            continue
        name = TAGS.get(raw_name)
        if name is None:
            out.append(esc(m.group(0)))  # чужой тег — виден как текст
            continue
        if not closing:
            if name in stack or (name == "blockquote" and "pre" in stack) or "code" in stack or "pre" in stack:
                continue  # повтор того же тега и теги внутри кода Telegram не принимает
            stack.append(name)
            out.append(_open_tag(name, attrs))
            continue
        if name not in stack:
            continue  # закрывающий без открывающего
        while stack:
            top = stack.pop()
            out.append(f"</{top}>")
            if top == name:
                break
    out.append(_esc_text(text[pos:]))
    out.extend(f"</{t}>" for t in reversed(stack))
    return _drop_empty("".join(out)).strip()


def _drop_empty(text: str) -> str:
    prev = None
    while prev != text:
        prev = text
        text = re.sub(r"<(b|i|u|s|code|pre|blockquote)(?: expandable)?>(\s*)</\1>", r"\2", text)
    return text


def strip_tags(text: str) -> str:
    """HTML → обычный текст: теги убраны, сущности раскрыты."""
    return _html.unescape(_TAG_RE.sub("", text))


def count_sections(text: str) -> int:
    """Разделы разбора: строки «1.», «2.»… (номер может быть в <b>) строго подряд, не больше MAX_SECTIONS.

    Первый разрыв последовательности (например, «1.» у вопросов после разделов) останавливает счёт.
    """
    n = 0
    for m in _NUMBERED_RE.finditer(strip_tags(text)):
        if int(m.group(1)) != n + 1 or n == MAX_SECTIONS:
            break
        n += 1
    return n


def _label(text: str) -> str:
    """«о переезде в Лимасол.» → «переезде в»: без «о/об/обо», первые 2 слова, без точки в конце, ≤ 18 знаков."""
    words = _ABOUT_RE.sub("", text.strip()).split()[:LABEL_WORDS]
    label = " ".join(words).rstrip(".,;:!?…»\"'")
    return label if len(label) <= LABEL_CHARS else label[:LABEL_CHARS - 1].rstrip() + "…"


def section_labels(text: str, n: int) -> list[str]:
    """Подписи кнопок 1..n из последнего блока «Поговорить подробнее:» (строки «1 — о …»).

    Номера без строки, номера вне 1..n и отсутствие блока дают "" — кнопка остаётся просто «N».
    """
    lines = strip_tags(text).splitlines()
    heads = [i for i, line in enumerate(lines) if _TALK_HEAD_RE.match(line)]
    labels = [""] * n
    if not heads:
        return labels
    for line in lines[heads[-1] + 1:]:
        m = _TALK_LINE_RE.match(line)
        if not m:
            continue
        i = int(m.group(1))
        if 1 <= i <= n and not labels[i - 1]:
            labels[i - 1] = _label(m.group(2))
    return labels


def step_line(text: str) -> str | None:
    """Шаг разбора: первая строка видимого текста, начинающаяся с «Шаг:», без префикса и точки в конце."""
    for line in strip_tags(text).splitlines():
        line = line.strip()
        if line.lower().startswith((STEP_PREFIX, STEP_PREFIX[:-1] + ". ")):  # ушедшее человеку сообщение — без двоеточий
            step = line[len(STEP_PREFIX):].strip().rstrip(".").strip()[:STEP_CHARS]
            return step or None
    return None


# --- подписи (LOG-18) ------------------------------------------------------------

# --- двоеточия (SPEC п. 83): в речи vetka их нет -----------------------------------------------------------------------------
_KEEP_RE = re.compile(r"<blockquote.*?</blockquote>|<[^>]*>|\w+://\S+|\d:\d|:(?=[)(])|:(?=\s*\+?(?:1[01]\d\b|\d[\d\s()-]{5,}))|«[^«»]*»|„[^„“”]*[“”]", re.S)
SHORT_TAIL = 4  # слов после двоеточия: меньше — продолжаем через запятую, иначе новое предложение


def colon_at(html: str, keep=lambda quote: True) -> list[int]:
    """Места двоеточий в речи vetka: не время, не ссылка, не телефон, не цитата сервера. `keep(текст в кавычках)` — оставить ли кавычки как есть."""
    bad = [i for i, ch in enumerate(html or "") if ch == ":"]
    for m in _KEEP_RE.finditer(html or ""):
        quoted = m.group(0)[0] in "«„"
        if not quoted or keep(m.group(0)[1:-1]):
            bad = [i for i in bad if not m.start() <= i < m.end()]
    return bad


def without_colons(html: str, keep=lambda quote: True, quotes_only: bool = False) -> str:
    """Текст без двоеточий: перед готовой фразой и коротким хвостом — запятая, перед новой мыслью, списком и в конце строки — точка.
    `quotes_only` — только перед готовой фразой: там меняется один знак, остальное лучше переписать."""
    for i in reversed(colon_at(html, keep)):
        m = re.compile(r"((?:</\w+>)*)([ \t]*)((?:<\w[^>]*>)*)(.?)", re.S).match(html, i + 1)
        tail, nxt = html[m.start(4):], m.group(4)
        if quotes_only and nxt not in ("«", "„", '"', "“"):
            continue
        words = re.split(r"[.!?…\n]", strip_tags(tail))[0].split()
        label = len(strip_tags(html[html.rfind("\n", 0, i) + 1:i]).split()) == 1  # «Шаг: …» — подпись строки
        if nxt in ("«", "„", '"', "“"):
            html = html[:i] + "," + html[i + 1:]
        elif not nxt or nxt in "\n—–-•" or nxt.isupper() or len(words) < SHORT_TAIL and not nxt.isalnum():
            html = html[:i] + "." + html[i + 1:]
        elif len(words) < SHORT_TAIL and not label:
            html = html[:i] + "," + html[i + 1:]
        else:
            html = html[:i] + "." + html[i + 1:m.start(4)] + nxt.upper() + html[m.end(4):]
    return html


def html_caption(html: str, caption: str | None) -> str:
    """HTML ответа + подпись курсивом через пустую строку. `split_html` режет по абзацам, поэтому короткая
    подпись не рвётся и оказывается в последнем куске, над кнопками. Ответ сначала проходит `sanitize`:
    незакрытый тег модели не затянет подпись внутрь себя."""
    return f"{sanitize(html)}\n\n<i>{esc(caption)}</i>" if caption else html


def split_with_caption(text: str, caption: str, limit: int = LIMIT) -> list[str]:
    """Обычный текст → куски `split_text`, подпись через пустую строку в последнем куске, каждый ≤ limit.
    Не влезает в последний кусок — он режется заново с запасом под подпись."""
    chunks = split_text(text, limit)
    if not chunks:
        return []
    tail = "\n\n" + caption
    if len(chunks[-1]) + len(tail) > limit:
        chunks[-1:] = split_text(chunks[-1], max(limit - len(tail), 1))
    chunks[-1] += tail
    return chunks


def strip_caption(text: str) -> str:
    """Текст сообщения без подписи бота в конце (точное совпадение «\\n\\n» + подпись, владельца или гостя);
    чужой текст — как есть."""
    for caption in texts.CAPTIONS + GUEST_CAPTIONS:
        if text.endswith("\n\n" + caption):
            return text[:-len(caption) - 2]
    return text


# --- нарезка ---------------------------------------------------------------------

def _tokens(text: str) -> list[tuple[str, str]]:
    """Разметка → [("tag", "<b>") | ("tag", "</b>") | ("text", "…")]. Вход уже прошёл sanitize."""
    toks: list[tuple[str, str]] = []
    pos = 0
    for m in _TAG_RE.finditer(text):
        if m.start() > pos:
            toks.append(("text", text[pos:m.start()]))
        toks.append(("tag", m.group(0)))
        pos = m.end()
    if pos < len(text):
        toks.append(("text", text[pos:]))
    return toks


def _cut_at(toks: list[tuple[str, str]], sep: re.Pattern) -> list[list[tuple[str, str]]]:
    """Поток → части, граница сразу после каждого совпадения `sep` в тексте."""
    parts: list[list[tuple[str, str]]] = [[]]
    for kind, value in toks:
        if kind == "tag":
            parts[-1].append((kind, value))
            continue
        pos = 0
        for m in sep.finditer(value):
            parts[-1].append(("text", value[pos:m.end()]))
            parts.append([])
            pos = m.end()
        if pos < len(value):
            parts[-1].append(("text", value[pos:]))
    return [p for p in parts if p]


def _hard(toks: list[tuple[str, str]], size: int) -> list[list[tuple[str, str]]]:
    """Части не длиннее size; текст режется по знакам, но не посреди сущности `&amp;`."""
    parts: list[list[tuple[str, str]]] = [[]]
    used = 0
    for kind, value in toks:
        while value:
            room = size - used
            if ulen(value) <= room:
                parts[-1].append((kind, value))
                used += ulen(value)
                break
            if kind == "tag" or room <= 0:
                parts.append([])
                used = 0
                continue
            cut = room
            while cut > 0 and ulen(value[:cut]) > room:
                cut -= 1
            amp = value.rfind("&", max(0, cut - 10), cut)
            if amp != -1 and ";" not in value[amp:cut]:
                cut = amp
            if cut == 0:
                parts.append([])
                used = 0
                continue
            parts[-1].append((kind, value[:cut]))
            value = value[cut:]
            parts.append([])
            used = 0
    return [p for p in parts if p]


def _units(toks: list[tuple[str, str]], size: int) -> list[list[tuple[str, str]]]:
    def width(part):
        return sum(ulen(v) for _, v in part)

    units: list[list[tuple[str, str]]] = []
    for para in _cut_at(toks, re.compile(r"\n\n+")):
        if width(para) <= size:
            units.append(para)
            continue
        for line in _cut_at(para, re.compile(r"\n")):
            units.extend([line] if width(line) <= size else _hard(line, size))
    return units


def _name(tag: str) -> str:
    return _TAG_RE.match(tag).group(2)


def split_html(text: str, limit: int = LIMIT) -> list[str]:
    """Разметка → куски не длиннее limit (UTF-16), каждый с закрытыми тегами. Вход уже прошёл sanitize."""
    text = text.strip()
    if not text:
        return []
    if ulen(text) <= limit:
        return [text]
    chunks: list[str] = []
    stack: list[str] = []  # открывающие теги в текущей точке
    cur = ""
    has_text = False

    def closers(st: list[str]) -> str:
        return "".join(f"</{_name(t)}>" for t in reversed(st))

    def flush() -> None:
        nonlocal cur, has_text
        if has_text:
            chunks.append(cur + closers(stack))
        cur = "".join(stack)
        has_text = False

    for unit in _units(_tokens(text), max(limit - _RESERVE, 1)):
        after = list(stack)
        for kind, value in unit:
            if kind == "tag":
                if value.startswith("</"):
                    if after:
                        after.pop()
                else:
                    after.append(value)
        piece = "".join(v for _, v in unit)
        if has_text and ulen(cur) + ulen(piece) + ulen(closers(after)) > limit:
            flush()
        cur += piece
        stack = after
        if any(kind == "text" and v.strip() for kind, v in unit):
            has_text = True
    flush()
    return [c.strip() for c in chunks if strip_tags(c).strip()]


# --- отправка ----------------------------------------------------------------------

def _rejected(e: TelegramError) -> bool:
    return "can't parse entities" in str(e).lower()


async def _send_chunk(tg, chat_id: int, chunk: str, markup: dict | None, reply: int | None) -> int:
    try:
        msg = await tg.send_message(chat_id, chunk, reply_markup=markup, reply_to=reply, parse_mode="HTML")
    except TelegramError as e:
        if not _rejected(e):
            raise
        log.warning("send_html: entities rejected, sending plain text")
        msg = await tg.send_message(chat_id, strip_tags(chunk), reply_markup=markup, reply_to=reply)
    return msg["message_id"]


async def send_html(tg, chat_id: int, text: str, reply_to: int | None = None,
                    reply_markup: dict | None = None) -> list[int]:
    """Ответ модели → сообщения владельцу с `parse_mode=HTML`. Вернуть message_id всех кусков.

    Кусок, который Telegram не разобрал («can't parse entities»), уходит без разметки тем же текстом.
    Остальные ошибки Telegram пробрасываются. `reply_markup` прикрепляется к последнему куску.
    """
    ids: list[int] = []
    chunks = split_html(sanitize(text))
    for i, chunk in enumerate(chunks):
        with bots.near(chat_id, ids[0]) if ids else contextlib.nullcontext():  # LOG-62: все части — в один чат
            ids.append(await _send_chunk(tg, chat_id, chunk, reply_markup if i == len(chunks) - 1 else None,
                                         reply_to if i == 0 else None))
    return ids


# --- заглушка «⏳ …» (LOG-15) ------------------------------------------------------------

class Stub:
    """Сообщение-заглушка задачи советчика. Первое сообщение задачи, которое дошло до Telegram, забирает её
    (`take`) и удаляет; не дошло — заглушка остаётся следующему (например, ошибке задачи).

    `used` — заглушку уже забрал ответ: второй раз её не удалять.
    """

    def __init__(self, message_id: int | None):
        self.message_id = message_id
        self.used = message_id is None

    def take(self) -> int | None:
        mid = None if self.used else self.message_id
        self.used = True
        return mid


def take(stub: Stub | None) -> int | None:
    return stub.take() if stub is not None else None


async def drop_stub(tg, chat_id: int, stub: Stub | None) -> None:
    """Забрать заглушку и удалить её после ответа. Не удалилась (старше 48 часов, уже удалена, сбой сети) —
    остаётся как есть."""
    stub_id = take(stub)
    if stub_id is None:
        return
    try:
        await tg.delete_message(chat_id, stub_id)
    except Exception as e:
        log.warning("stub delete: %s", type(e).__name__)


async def deliver_html(tg, chat_id: int, text: str, stub: Stub | None, reply_to: int | None = None,
                       reply_markup: dict | None = None) -> list[int]:
    """Ответ модели новыми сообщениями (как `send_html`); заглушка `stub` удаляется сразу после первой части.
    Вернуть id частей ответа.

    Ответ новым сообщением, а не правкой заглушки: Telegram уведомляет о новом сообщении и поднимает чат,
    о правке — нет. Первая часть не ушла — ошибка пробрасывается, заглушка остаётся свободной (её удалит
    сообщение об ошибке); ушла, а упала следующая —
    заглушка уже удалена, ошибка задачи придёт отдельным сообщением.
    """
    ids: list[int] = []
    chunks = split_html(sanitize(text))
    for i, chunk in enumerate(chunks):
        with bots.near(chat_id, ids[0]) if ids else contextlib.nullcontext():
            ids.append(await _send_chunk(tg, chat_id, chunk, reply_markup if i == len(chunks) - 1 else None,
                                         reply_to if i == 0 else None))
        if i == 0:
            await drop_stub(tg, chat_id, stub)
    return ids


async def deliver_text(tg, chat_id: int, text: str, stub: Stub | None, reply_to: int | None = None,
                       reply_markup: dict | None = None) -> int:
    """Обычный текст новым сообщением, затем заглушка `stub` удаляется (как `deliver_html`). Вернуть id."""
    msg = await tg.send_message(chat_id, text, reply_markup=reply_markup, reply_to=reply_to)
    await drop_stub(tg, chat_id, stub)
    return msg["message_id"]
