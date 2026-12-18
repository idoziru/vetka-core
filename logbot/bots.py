"""Два бота одного процесса (LOG-62): `voice` — @vetka_voice_bot, `day` — @vetka_day_bot. Одна база, одна логика.

Человек один: Telegram id в обоих ботах общий, поэтому ящик, согласие, Диск и лимит общие сами собой. Разное у ботов
— чат: номера сообщений, `file_id`, id нажатий и нумерация апдейтов у каждого бота свои.

**Метка бота в номере.** Чтобы номера двух чатов не смешивались в `entries.tg_msg_id`, `bot_msgs`, отметках и отзывах,
апдейт нового бота помечается на входе (`mark`): `message_id` сдвигается на `SHIFT`, `file_id` и id нажатия получают
приставку `day:`. `Fleet` снимает метку перед запросом к Telegram и по ней же выбирает бота для правки, удаления,
реакции, ответа на нажатие и скачивания. Номера прежнего бота не меняются: старые записи читаются как есть.

**`Fleet`** стоит на месте сырого `Telegram` (под `Scoped` и `Addressed`). Новое сообщение уходит из одного бота:
1. `speaking` — человек сейчас пишет (или открыл мини-приложение) в этом боте;
2. `reply_to` — бот того сообщения, на которое отвечаем;
3. чаты человека из `control.bot_chats`, начиная с последнего.
Второй бот пробуется, только если первый ответил определённым отказом (`refused`: заблокирован, не открыт, токен
отозван), то есть сообщения точно нет. Обрыв связи и таймаут — не отказ: сообщение могло дойти, второй попытки из
другого бота нет, иначе был бы дубль. В журнале — только ключ бота и метод, без id."""

from __future__ import annotations

import contextlib
import contextvars
import logging
from typing import Any, Callable, Iterable

from .telegram import TelegramBlocked, TelegramDeactivated, TelegramError

log = logging.getLogger(__name__)

VOICE, DAY = "voice", "day"
KEYS = (VOICE, DAY)
NAMES = {VOICE: "vetka_voice_bot", DAY: "vetka_day_bot"}
SHIFT = 1 << 40  # больше любого `message_id` Telegram (32 бита) и помещается в INTEGER SQLite
PREFIX = f"{DAY}:"
MOVE = "move"  # `/start move` — кнопка «Перейти в новый чат» под рассылкой о переезде

_main = VOICE  # на какого бота ведут ссылки; `set_main` — при старте процесса


def set_main(key: str) -> None:
    global _main
    _main = key


def pick_main(keys) -> str:
    """LOG-74: главный бот — новый, если он включён; ссылки (лендинг, приглашения, промокоды, генератор ссылок) ведут
    в него. Без токена нового бота — прежний: в выключенного бота ссылка вела бы в пустоту."""
    return DAY if DAY in keys else VOICE


def main_key() -> str:
    return _main


def link(key: str | None = None) -> str:
    """`t.me/<имя>` — без `https://`: так ссылка стоит в текстах."""
    return f"t.me/{NAMES[key or _main]}"


def state_key(base: str, key: str) -> str:
    """Ключ состояния опроса. У прежнего бота — прежнее имя: offset переживает выкладку."""
    return base if key == VOICE else f"{base}:{key}"


# --- метка бота в номерах ----------------------------------------------------------------------------------------
def bot_of(message_id: Any) -> str:
    return DAY if type(message_id) is int and message_id >= SHIFT else VOICE


def raw_id(message_id: int) -> int:
    return message_id - SHIFT if bot_of(message_id) == DAY else message_id


def _split(value: str) -> tuple[str, str]:
    """`file_id` или id нажатия → (бот, id для Telegram)."""
    return (DAY, value[len(PREFIX):]) if value.startswith(PREFIX) else (VOICE, value)


def mark(key: str, obj: Any) -> Any:
    """Апдейт или ответ Telegram с номерами, помеченными ботом `key`. Прежний бот — тот же объект без изменений."""
    if key == VOICE:
        return obj
    if isinstance(obj, list):
        return [mark(key, x) for x in obj]
    if not isinstance(obj, dict):
        return obj
    out = {}
    for k, v in obj.items():
        if k == "message_id" and type(v) is int:
            out[k] = SHIFT + v
        elif k == "file_id" and isinstance(v, str):
            out[k] = PREFIX + v
        else:
            out[k] = mark(key, v)
    cq = out.get("callback_query")
    if isinstance(cq, dict) and isinstance(cq.get("id"), str):
        cq["id"] = PREFIX + cq["id"]
    return out


# --- откуда говорим ----------------------------------------------------------------------------------------------
_SPEAK: contextvars.ContextVar[tuple[int, str, bool] | None] = contextvars.ContextVar("bots_speak", default=None)
_ONLY: contextvars.ContextVar[str | None] = contextvars.ContextVar("bots_only", default=None)
_CHATS: contextvars.ContextVar[tuple[int, tuple[str, ...]] | None] = contextvars.ContextVar("bots_chats", default=None)


@contextlib.contextmanager
def _set(var: contextvars.ContextVar, value):
    token = var.set(value)
    try:
        yield
    finally:
        var.reset(token)


def speaking(uid: int | None, key: str, arrived: bool = False):
    """Человек `uid` сейчас в боте `key`: сообщения ему (и только ему) уходят оттуда. Задачи, запущенные внутри блока,
    наследуют выбор: разбор, который готовился минуту, придёт туда, где о нём попросили. `arrived` — знакомый человек
    впервые открыл этого бота."""
    return _set(_SPEAK, (uid, key, arrived) if uid is not None else None)


def arrived() -> bool:
    pin = _SPEAK.get()
    return pin is not None and pin[2]


def near(chat_id: int, message_id: Any):
    """Продолжение длинного сообщения — в тот же чат, куда ушла первая часть."""
    return _set(_SPEAK, (chat_id, bot_of(message_id), False))


def only(key: str):
    """Строго из этого бота, без второго: рассылка о переезде."""
    return _set(_ONLY, key)


def chats(uid: int, keys: Iterable[str]):
    """Чаты человека, строки которого уже стёрты (прощание после удаления данных)."""
    return _set(_CHATS, (uid, tuple(keys)))


def refused(e: TelegramError) -> bool:
    """Telegram определённо не принял сообщение для этого чата: бот заблокирован или не открыт, токен отозван."""
    return e.code in (401, 403, 404) or (e.code == 400 and "chat not found" in str(e).lower())


def _worst(errors: list[TelegramError]) -> TelegramError:
    """Отказали все. Сбой токена — наша поломка, а не решение человека, поэтому важнее; дальше — «заблокировал»."""
    for e in errors:
        if e.code in (401, 404):
            return e
    return next((e for e in errors if isinstance(e, TelegramBlocked)), errors[0])


class Fleet:
    """Клиенты включённых ботов с интерфейсом `Telegram` для отправки. `known(uid)` — чаты человека, последний первым."""

    def __init__(self, clients: dict[str, Any], known: Callable[[int], list[str]]):
        self.clients = dict(clients)
        self._known = known

    def disable(self, key: str) -> None:
        """Токен оказался от другого бота: из него не пишем, ссылки ведут на оставшегося."""
        self.clients.pop(key, None)
        if key == main_key() and self.clients:
            set_main(next(iter(self.clients)))

    def _client(self, key: str):
        if key not in self.clients:
            raise TelegramError(f"bot {key} is off")
        return self.clients[key]

    def _chats(self, chat_id: int) -> list[str]:
        """Чаты, где человек точно был: текущий, затем известные от последнего. Только включённые боты."""
        pin, gone = _SPEAK.get(), _CHATS.get()
        keys = [pin[1]] if pin is not None and pin[0] == chat_id else []
        keys += gone[1] if gone is not None and gone[0] == chat_id else self._known(chat_id)
        return [k for k in dict.fromkeys(keys) if k in self.clients]

    def _order(self, chat_id: int, reply_to: int | None) -> list[str]:
        strict = _ONLY.get()
        if strict is not None:
            return [strict] if strict in self.clients else []
        if len(self.clients) == 1:
            return list(self.clients)
        pin = _SPEAK.get()
        keys = [pin[1]] if pin is not None and pin[0] == chat_id else []
        if reply_to:
            keys.append(bot_of(reply_to))
        keys += self._chats(chat_id) + [main_key(), *KEYS]  # незнакомый чат — тоже попытка: строки могло не быть
        return [k for k in dict.fromkeys(keys) if k in self.clients]

    async def _send(self, method: str, chat_id: int, *args, reply_to: int | None = None, **kw) -> Any:
        errors: list[TelegramError] = []
        for key in self._order(chat_id, reply_to):
            if reply_to and bot_of(reply_to) == key:
                kw["reply_to"] = raw_id(reply_to)
            else:  # сообщение, на которое отвечаем, — в другом чате: уходит без цитаты
                kw.pop("reply_to", None)
            try:
                return mark(key, await getattr(self.clients[key], method)(chat_id, *args, **kw))
            except TelegramDeactivated:
                raise  # аккаунта нет ни для одного бота
            except TelegramError as e:
                if not refused(e):
                    raise  # могло дойти: вторая попытка из другого бота дала бы дубль
                errors.append(e)
                log.info("bots: %s refused in %s", method, key)
        raise _worst(errors) if errors else TelegramError(f"{method}: no bot")

    # --- новое сообщение: один бот ---------------------------------------------------------------------------
    async def send_message(self, chat_id: int, text: str, reply_markup: dict | None = None,
                           reply_to: int | None = None, parse_mode: str | None = None) -> dict:
        return await self._send("send_message", chat_id, text, reply_markup=reply_markup, reply_to=reply_to,
                                parse_mode=parse_mode)

    async def send_voice(self, chat_id: int, ogg, reply_to: int | None = None) -> dict:
        return await self._send("send_voice", chat_id, ogg, reply_to=reply_to)

    async def send_chat_action(self, chat_id: int, action: str = "typing") -> None:
        await self._send("send_chat_action", chat_id, action)

    # --- кнопка меню: во всех чатах человека -----------------------------------------------------------------
    async def _menu(self, method: str, chat_id: int, *args) -> None:
        keys = self._chats(chat_id) or self._order(chat_id, None)
        errors = []
        for key in keys:
            try:
                await getattr(self.clients[key], method)(chat_id, *args)
            except TelegramError as e:
                errors.append(e)
        if len(errors) == len(keys):
            raise errors[0] if errors else TelegramError(f"{method}: no bot")

    async def set_chat_menu_button(self, chat_id: int, text: str, url: str) -> None:
        await self._menu("set_chat_menu_button", chat_id, text, url)

    async def set_chat_menu_default(self, chat_id: int) -> None:
        await self._menu("set_chat_menu_default", chat_id)

    # --- известное сообщение: бот — из номера ----------------------------------------------------------------
    async def edit_message_text(self, chat_id: int, message_id: int, text: str, reply_markup: dict | None = None,
                                parse_mode: str | None = None) -> Any:
        key = bot_of(message_id)
        return mark(key, await self._client(key).edit_message_text(
            chat_id, raw_id(message_id), text, reply_markup=reply_markup, parse_mode=parse_mode))

    async def delete_message(self, chat_id: int, message_id: int) -> None:
        await self._client(bot_of(message_id)).delete_message(chat_id, raw_id(message_id))

    async def set_reaction(self, chat_id: int, message_id: int, emoji: str) -> None:
        await self._client(bot_of(message_id)).set_reaction(chat_id, raw_id(message_id), emoji)

    async def answer_callback(self, callback_id: str, text: str = "") -> None:
        key, raw = _split(callback_id)
        await self._client(key).answer_callback(raw, text)

    async def download_to(self, file_id: str, dest) -> int:
        key, raw = _split(file_id)
        return await self._client(key).download_to(raw, dest)


async def is_ours(client, key: str) -> bool | None:
    """Токен — от того бота, чьё имя стоит в ссылках? None — Telegram не ответил, проверить не удалось."""
    try:
        me = await client.get_me()
    except TelegramError as e:
        log.warning("bots: %s getMe: %s", key, e)
        return None
    name = me.get("username") if isinstance(me, dict) else None
    if isinstance(name, str) and name.lower() != NAMES[key]:
        log.error("bots: token of %s belongs to another bot, not used", key)
        return False
    return True
