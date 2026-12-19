"""Минимальный клиент Telegram Bot API (без сторонних библиотек). Токен не логируется.

LOG-26 этап 1: медиа потоком — `download_to` пишет файл чанками в `.part` и переименовывает его в конце,
`send_voice` принимает путь к файлу (открытый файл идёт в multipart без чтения целиком).

LOG-26 этап 7: ответ 403 разбирается — `TelegramBlocked` («bot was blocked by the user»: человек или близкий
заблокировал бота) и `TelegramDeactivated` («user is deactivated»: аккаунт удалён); оба — подклассы `TelegramError`,
прежний код их ловит как раньше. Код ошибки — `TelegramError.code`. `send_chat_action` — проверка, что бот может
писать человеку (передача дневника близким, `heirs.py`).

LOG-26 этап 11: ответ уходит только владельцу ящика — это гарантирует само ядро, а не одна маршрутизация. Сырой
`Telegram` есть только у `main.run` и опроса (`box.Poller`: `get_updates`, `delete_webhook`). Остальной код пишет через
ограничители (LOG-62: под ними — `bots.Fleet`, который выбирает одного из двух ботов): `Scoped` — клиент ящика с белым списком адресатов, `Addressed` — клиент шлюза допуска, где адресат
задаёт точка входа (апдейт, OAuth-колбэк, решение владельца). Попытка написать в другой чат — `ForeignChat` до сети.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import re
from pathlib import Path
from typing import Any, Callable, Iterable

import aiohttp


DOWNLOAD_CHUNK = 64 * 1024


log = logging.getLogger(__name__)


class TelegramError(Exception):
    def __init__(self, message: str = "", code: int | None = None, reason: str = ""):
        super().__init__(message)
        self.code = code  # error_code Bot API; None — сеть или не JSON
        self.reason = reason  # для журнала (`error_note`): только код, слова Telegram из `_KNOWN` или вид сетевой ошибки


class TelegramBlocked(TelegramError):
    """403 «bot was blocked by the user»: писать этому человеку бот не может, пока его не разблокируют."""


class TelegramDeactivated(TelegramError):
    """403 «user is deactivated»: аккаунт Telegram удалён."""


# Описание ошибки Telegram бывает с куском отправленного текста, id чата или ссылкой («Unsupported start tag "…"», «URL '…' is
# invalid»), поэтому в журнал идут только эти слова, остальное — «…».
_KNOWN = frozenset("""bad request forbidden unauthorized conflict not found too many requests retry after internal server error gateway timeout
bot was blocked by the user is deactivated kicked from can't initiate conversation with a send messages to bots chat have no rights
message text empty must be non-empty long caption thread replied identifier specified modified edited deleted for
parse entities unsupported start end tag at byte offset of entity unexpected unclosed matching invalid wrong type
reply markup inline keyboard button url http data web app peer id file size big restricted voice forbidden this
need administrator access required flood control exceeded restart terminated other getupdates webhook
""".split())


def _described(desc: str) -> str:
    """Описание ошибки словами из `_KNOWN`; число — только сколько секунд ждать (`retry after`)."""
    wait = re.search(r"retry after (\d{1,5})\b", desc, re.I)
    out = re.sub(r"[^\s:,.]+", lambda m: m.group(0) if m.group(0).lower() in _KNOWN else "…", desc)
    out = re.sub(r"…(?:[\s:,.]*…)+", "…", out)
    return (re.sub(r"(?i)(retry after) …", rf"\1 {wait.group(1)}", out) if wait else out)[:100].strip()


def error_note(e: BaseException) -> str:
    """Почему не ушло — строка для журнала: вид ошибки и причина. Текста сообщения, id чата, имени, токена и адреса в ней нет: чужого
    `str(e)` не берём, а `reason` собран из безопасного."""
    reason = getattr(e, "reason", "") if isinstance(e, TelegramError) else ""
    return f"{type(e).__name__} {reason}".strip()


def _no_answer(method: str, e: Exception, status: int | None) -> TelegramError:
    """Сеть или ответ не JSON: вид ошибки, а если ответ всё же пришёл — и статус HTTP."""
    kind = type(e).__name__
    return TelegramError(f"{method}: {kind}", reason=f"{kind} HTTP {status}" if status else kind)


def api_error(method: str, data: dict) -> TelegramError:
    """Ответ Bot API с `ok: false` → исключение нужного вида. Описание обрезается, токена в нём нет."""
    code = data.get("error_code")
    desc = str(data.get("description"))[:200]
    cls = TelegramError
    if code == 403:
        low = desc.lower()
        if "bot was blocked" in low:
            cls = TelegramBlocked
        elif "user is deactivated" in low:
            cls = TelegramDeactivated
    code = code if isinstance(code, int) else None
    return cls(f"{method}: {code} {desc}", code, f"{code} {_described(desc)}")


class ForeignChat(TelegramError):
    """Отправка в чат вне белого списка. Наследует `TelegramError`: вызывающий код обрабатывает её как сбой отправки и
    продолжает работать, а в сеть ничего не уходит."""


class Telegram:
    def __init__(self, session: aiohttp.ClientSession, token: str, api: str = "https://api.telegram.org"):
        self.session = session
        self.base = f"{api}/bot{token}"
        self.file_base = f"{api}/file/bot{token}"

    async def call(self, method: str, timeout: float = 30, **params: Any) -> Any:
        payload = {k: v for k, v in params.items() if v is not None}
        status = None
        try:
            async with self.session.post(
                f"{self.base}/{method}", json=payload, timeout=aiohttp.ClientTimeout(total=timeout)
            ) as resp:
                status = resp.status
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as e:
            raise _no_answer(method, e, status) from None
        if not data.get("ok"):
            raise api_error(method, data)
        return data.get("result")

    async def get_updates(self, offset: int | None, timeout: int = 50) -> list[dict]:
        """Long polling. Параметр Bot API `timeout` совпадает по имени с таймаутом HTTP, поэтому отдельно."""
        payload = {"timeout": timeout, "allowed_updates": ["message", "callback_query", "message_reaction"]}
        if offset is not None:
            payload["offset"] = offset
        status = None
        try:
            async with self.session.post(
                f"{self.base}/getUpdates", json=payload, timeout=aiohttp.ClientTimeout(total=timeout + 15)
            ) as resp:
                status = resp.status
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as e:
            raise _no_answer("getUpdates", e, status) from None
        if not data.get("ok"):
            code = data.get("error_code")
            raise TelegramError(f"getUpdates: {code}", code if isinstance(code, int) else None)
        return data["result"]

    async def delete_webhook(self) -> None:
        await self.call("deleteWebhook")

    async def get_me(self) -> dict:
        """Чей это токен (LOG-62: проверка нового бота при старте)."""
        return await self.call("getMe", timeout=10)

    async def set_commands(self, commands: list[tuple[str, str]]) -> None:
        """Список команд в меню «/» чата — для всех людей этого бота."""
        await self.call("setMyCommands", commands=[{"command": c, "description": d} for c, d in commands])

    async def send_message(self, chat_id: int, text: str, reply_markup: dict | None = None,
                           reply_to: int | None = None, parse_mode: str | None = None) -> dict:
        """`parse_mode="HTML"` — только для текста, прошедшего `fmt.sanitize` (см. `fmt.send_html`)."""
        params: dict[str, Any] = {"chat_id": chat_id, "text": text, "link_preview_options": {"is_disabled": True}}
        if reply_markup:
            params["reply_markup"] = reply_markup
        if reply_to:
            params["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        if parse_mode:
            params["parse_mode"] = parse_mode
        return await self.call("sendMessage", **params)

    async def send_chat_action(self, chat_id: int, action: str = "typing") -> None:
        """«Печатает…» на несколько секунд. Этап 7: проверка, что человек не заблокировал бота (403 → TelegramBlocked)."""
        await self.call("sendChatAction", chat_id=chat_id, action=action)

    async def send_voice(self, chat_id: int, ogg: bytes | Path, reply_to: int | None = None) -> dict:
        """Голосовое (OGG/Opus) — multipart/form-data, JSON-путь `call` файлы не передаёт.

        `ogg` — байты (озвучка) или путь к файлу (LOG-26: аудио-глава уходит открытым файлом, без чтения целиком)."""
        form = aiohttp.FormData()
        form.add_field("chat_id", str(chat_id))
        if reply_to:
            form.add_field("reply_parameters", json.dumps({"message_id": reply_to, "allow_sending_without_reply": True}))
        f = await asyncio.to_thread(open, ogg, "rb") if isinstance(ogg, Path) else None
        form.add_field("voice", ogg if f is None else f, filename="voice.ogg", content_type="audio/ogg")
        status = None
        try:
            async with self.session.post(
                f"{self.base}/sendVoice", data=form, timeout=aiohttp.ClientTimeout(total=120)
            ) as resp:
                status = resp.status
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as e:
            raise _no_answer("sendVoice", e, status) from None
        finally:
            if f is not None:
                f.close()
        if not data.get("ok"):
            raise api_error("sendVoice", data)
        return data.get("result")

    async def set_chat_menu_button(self, chat_id: int, text: str, url: str) -> None:
        """Кнопка меню чата открывает мини-приложение (только в чате `chat_id`)."""
        await self.call("setChatMenuButton", chat_id=chat_id,
                        menu_button={"type": "web_app", "text": text, "web_app": {"url": url}})

    async def set_chat_menu_default(self, chat_id: int) -> None:
        """Стандартная кнопка меню чата (LOG-26 этап 10: человека стёрли — мини-приложения у него больше нет)."""
        await self.call("setChatMenuButton", chat_id=chat_id, menu_button={"type": "default"})

    async def edit_message_text(self, chat_id: int, message_id: int, text: str,
                                reply_markup: dict | None = None, parse_mode: str | None = None) -> Any:
        """Без `reply_markup` кнопки у сообщения пропадают. `parse_mode="HTML"` — только после `fmt.sanitize`."""
        return await self.call("editMessageText", chat_id=chat_id, message_id=message_id,
                               text=text, reply_markup=reply_markup, parse_mode=parse_mode,
                               link_preview_options={"is_disabled": True})

    async def delete_message(self, chat_id: int, message_id: int) -> None:
        """Бот удаляет своё сообщение в личке не старше 48 часов; иначе Telegram отвечает ошибкой."""
        await self.call("deleteMessage", chat_id=chat_id, message_id=message_id)

    async def set_reaction(self, chat_id: int, message_id: int, emoji: str) -> None:
        await self.call("setMessageReaction", chat_id=chat_id, message_id=message_id,
                        reaction=[{"type": "emoji", "emoji": emoji}])

    async def answer_callback(self, callback_id: str, text: str = "") -> None:
        await self.call("answerCallbackQuery", callback_query_id=callback_id, text=text or None)

    async def download_to(self, file_id: str, dest: Path) -> int:
        """Файл из Telegram → `dest` потоком (LOG-26): чанки по `DOWNLOAD_CHUNK` пишутся в `dest.part` в потоке,
        в конце `replace` в `dest`. Любая ошибка (и отмена) удаляет `.part`; сеть и HTTP — `TelegramError`.
        → размер файла, байт. В памяти одновременно не больше одного чанка."""
        info = await self.call("getFile", file_id=file_id)
        part = dest.with_suffix(".part")
        f = await asyncio.to_thread(open, part, "wb")
        size, done = 0, False
        try:
            async with self.session.get(
                f"{self.file_base}/{info['file_path']}", timeout=aiohttp.ClientTimeout(total=120)
            ) as resp:
                if resp.status != 200:
                    raise TelegramError(f"download: HTTP {resp.status}")
                async for chunk in resp.content.iter_chunked(DOWNLOAD_CHUNK):
                    await asyncio.to_thread(f.write, chunk)
                    size += len(chunk)
            done = True
        except (aiohttp.ClientError, TimeoutError) as e:
            raise TelegramError(f"download: {type(e).__name__}") from None
        finally:
            f.close()
            if not done:
                part.unlink(missing_ok=True)
        await asyncio.to_thread(part.replace, dest)
        return size


# Методы с адресатом (первый аргумент — chat_id) и методы без адресата. Остальное ограничителям недоступно.
CHAT_METHODS = ("send_message", "send_voice", "set_chat_menu_button", "set_chat_menu_default", "edit_message_text",
                "delete_message", "set_reaction", "send_chat_action")
FREE_METHODS = ("answer_callback", "download_to")


class _Guard:
    """Общее у ограничителей: методы из `CHAT_METHODS` проверяют адресата, `FREE_METHODS` — сквозные, прочее
    (`call`, `get_updates`, `delete_webhook`, неизвестное) — `AttributeError`."""

    def __init__(self, tg):
        if isinstance(tg, _Guard):
            tg = tg._tg
        self._tg = tg

    def _allowed(self) -> set[int]:
        raise NotImplementedError

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        if name in FREE_METHODS:
            return getattr(self._tg, name)
        if name not in CHAT_METHODS:
            raise AttributeError(f"{type(self).__name__}: метод {name} недоступен")
        method = getattr(self._tg, name)
        guard = self

        async def checked(chat_id, *args, **kwargs):
            if type(chat_id) is not int or chat_id not in guard._allowed():
                log.error("telegram: %s to foreign chat blocked", name)  # без id и текста
                raise ForeignChat(name)
            return await method(chat_id, *args, **kwargs)

        return checked


class Scoped(_Guard):
    """Клиент ящика: пишет только адресатам из `allowed()` — uid ящика (LOG-40: у владельца тоже только
    он); у уведомлений владельцу из гостевого ящика (`GuestLimit`) — гость и владелец. Набор считается при каждой отправке."""

    def __init__(self, tg, allowed: Callable[[], Iterable[int | None]] | Iterable[int | None]):
        super().__init__(tg)
        self._source = allowed if callable(allowed) else (lambda fixed=frozenset(allowed): fixed)

    def _allowed(self) -> set[int]:
        return {x for x in self._source() if type(x) is int}


_ADDRESSEE: contextvars.ContextVar[frozenset[int]] = contextvars.ContextVar("telegram_addressee", default=frozenset())


class Addressed(_Guard):
    """Клиент без ящика: шлюз допуска (`access.Gate`) и исполнитель передачи близким (`heirs.Executor`). Адресат —
    не аргумент отправки, а точка входа: внутри `with out.to(uid, ...):` разрешены эти uid и владелец (`owner()`), вне
    блока — только владелец. Адресаты лежат в `contextvars`, поэтому параллельные апдейты и действия разных людей не
    видят адресатов друг друга."""

    def __init__(self, tg, owner: Callable[[], int | None]):
        super().__init__(tg)
        self._owner = owner

    @contextlib.contextmanager
    def to(self, *uids: int):
        token = _ADDRESSEE.set(frozenset(u for u in uids if type(u) is int))
        try:
            yield self
        finally:
            _ADDRESSEE.reset(token)

    def _allowed(self) -> set[int]:
        owner = self._owner()
        return set(_ADDRESSEE.get()) | ({owner} if type(owner) is int else set())


def buttons(*rows: list[tuple[str, str]]) -> dict:
    """Инлайн-клавиатура: buttons([("Да", "heirs:yes:1"), ("Нет", "heirs:no:1")])."""
    return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in rows]}


def split_text(text: str, limit: int = 4096) -> list[str]:
    """Длинный текст → куски не длиннее limit, по абзацам, затем по строкам, затем жёстко."""
    text = text.strip()
    if len(text) <= limit:
        return [text] if text else []
    parts: list[str] = []
    cur = ""
    for sep_unit in _units(text, limit):
        if cur and len(cur) + len(sep_unit) > limit:
            parts.append(cur.rstrip())
            cur = ""
        cur += sep_unit
    if cur.strip():
        parts.append(cur.rstrip())
    return [p for p in parts if p]


def _units(text: str, limit: int) -> list[str]:
    units: list[str] = []
    for para in text.split("\n\n"):
        para += "\n\n"
        if len(para) <= limit:
            units.append(para)
            continue
        for line in para.split("\n"):
            line += "\n"
            while len(line) > limit:
                units.append(line[:limit])
                line = line[limit:]
            units.append(line)
    return units
