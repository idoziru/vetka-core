"""Общие фикстуры: временная БД, настройки, фейки Диска, Telegram и OpenAI.

Живые сервисы в тестах не вызываются. LOG-26 этап 11: модуль общий для тестов ядра (`core/tests`) и закрытых тестов
бота (`tests`); оба `conftest.py` подключают его через `from fakes import *`, каталог `core/tests` — в `pythonpath`.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from logbot import bots, initdata
from logbot.config import Config
from logbot.db import Db


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def main_bot_reset():
    """LOG-62: на какого бота ведут ссылки — состояние модуля; тест с новым ботом не влияет на следующие."""
    yield
    bots.set_main(bots.VOICE)


# Пара ключей вместо ключа Telegram — только в тестах: настоящая константа проверяется в test_initdata.py
PRODUCTION_KEY = initdata.TELEGRAM_PUBLIC_KEY
TELEGRAM_TEST_KEY = Ed25519PrivateKey.from_private_bytes(b"vetka-test-telegram-signing-key!")


@pytest.fixture(autouse=True)
def telegram_key(monkeypatch):
    monkeypatch.setattr(initdata, "TELEGRAM_PUBLIC_KEY", TELEGRAM_TEST_KEY.public_key().public_bytes_raw())


# --- апдейты Telegram и initData мини-приложения (LOG-26 этап 11: из tests/test_bot.py и tests/test_miniapp.py) ------

TZ = ZoneInfo("Europe/Nicosia")
T0 = int(datetime(2026, 12, 8, 9, 14, tzinfo=TZ).timestamp())
OWNER = 111
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=TZ).timestamp()
TOKEN = "1001:TEST-TOKEN"
FIRST_NAME = "Тестовое Имя"  # имя в initData: журнал не должен его содержать


def msg(mid, date=T0, chat_type="private", sender=OWNER, chat_id=OWNER, **kw):
    return {"update_id": mid, "message": {"message_id": mid, "date": date, "from": {"id": sender},
                                          "chat": {"id": chat_id, "type": chat_type}, **kw}}


def telegram_signature(fields: dict, bot_id: str, key=TELEGRAM_TEST_KEY) -> str:
    """Подпись Ed25519 по документации Telegram («Validating data for Third-Party Use»), base64url без «=»."""
    check = f"{bot_id}:WebAppData\n" + "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    return base64.urlsafe_b64encode(key.sign(check.encode())).decode().rstrip("=")


def init_data(uid=OWNER, auth=NOW, token=TOKEN, extra=None, tamper=None, signature=True):
    """initData с обеими подписями. `signature`: True — верная; None — поля нет; строка — как есть. `hash` всегда
    верный для этих полей (его может посчитать любой, кто знает токен); `tamper` правит поля после подписей."""
    fields = {"auth_date": str(int(auth)), "query_id": "AAHq",
              "user": json.dumps({"id": uid, "first_name": FIRST_NAME}, ensure_ascii=False), **(extra or {})}
    if signature is True:
        signature = telegram_signature(fields, token.split(":")[0])
    if signature is not None:
        fields["signature"] = signature
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    fields.update(tamper or {})
    return urlencode(fields)


class FakeJobs:
    """Реестр задач: записывает запуски; `status` — что вернёт `start` (started / duplicate / full)."""

    def __init__(self):
        self.calls = []
        self.params = []  # параметры запусков как есть (LOG-19: entry_id реплики)
        self.status = "started"
        self.is_full = False
        self.retried = []

    def full(self):
        return self.is_full

    async def start(self, kind, params, reply_to=None, stub_id=None, period=""):
        if self.status != "started":
            return self.status, None
        p = params
        self.params.append(dict(params))
        if kind == "followup":
            self.calls.append(("followup", p["context"], p["reply"], reply_to))
        elif kind == "ask":
            self.calls.append(("ask", p["question"], reply_to))
        elif kind == "section":
            from datetime import date

            self.calls.append(("section", p["n"], date.fromisoformat(p["start"]), date.fromisoformat(p["end"]),
                               p["review"], reply_to))
        else:
            self.calls.append((kind, p, reply_to))
        return "started", {"id": "j1"}

    async def retry(self, job_id, message_id):
        self.retried.append((job_id, message_id))
        from logbot import texts

        return texts.JOB_RETRY_STARTED


def ready_guest(control, uid: int, via: str = "nick") -> None:
    """LOG-26 этап 2: гость с согласием текущей версии и пройденным онбордингом — без этого ящика не будет."""
    control.admit_guest(uid, via)
    control.accept_consent(uid, adult=True)
    control.advance(uid, "name", "done", country="cy", name="Гость", gender="n", tz="Asia/Nicosia")


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    c = Config(
        telegram_token=TOKEN,
        owner_id=111,
        openai_key="TEST-OPENAI",
        anthropic_key="",  # LOG-21: по умолчанию тесты на OpenAI; Claude включают сами
        data_dir=tmp_path / "data",
        admin_port=0,  # LOG-26 этап 8: процесс в тестах без веб-админки; её тесты включают сами
    )
    c.data_dir.mkdir()
    c.media_dir.mkdir()
    return c


@pytest.fixture
def db(cfg: Config) -> Db:
    d = Db(cfg.db_path)
    yield d
    d.close()


class FakeDrive:
    """Диск человека в памяти (LOG-40: вместо прежнего моста): операции `gdrive.Drive`, которые зовёт очередь, —
    `append`, `patch`, `read`, `put_text`, `put_file`. Пишет все вызовы; `down` — сбой сети, `lose_response_once` —
    операция выполнится, но ответ «потеряется», `hold` — ответ ждёт события (медленная сеть); `connected = False` —
    Диск не подключён (`configured` ложно, очередь копит)."""

    def __init__(self, on_written=None):
        self.on_written = on_written  # как у `gdrive.Drive`: (день, текст файла дня) после append и patch
        self.files: dict[str, str] = {}
        self.blobs: dict[str, bytes] = {}
        self.modified: dict[str, int] = {}
        self.calls: list[tuple[str, dict]] = []
        self.down = False
        self.lose_response_once: set[str] = set()
        self.clock_ms = 1_000
        self.hold: dict[str, asyncio.Event] = {}
        self.connected = True

    @property
    def configured(self) -> bool:
        return self.connected

    def _touch(self, path):
        self.clock_ms += 1000
        self.modified[path] = self.clock_ms

    async def put_file(self, path, mime, local: Path):
        """Как `Drive.put_file`: нет файла — FileNotFoundError до запроса."""
        data = Path(local).read_bytes()
        return await self.call("put_file", path=path, mime=mime, base64=base64.b64encode(data).decode())

    async def call(self, op: str, **params):
        from logbot.gdrive import DriveError

        self.calls.append((op, params))
        if self.down:
            raise DriveError("down")
        result = self._do(op, params)
        if op in ("append", "patch") and self.on_written is not None:
            from logbot import diary

            day = diary.day_from_path(params["path"])
            if day:
                self.on_written(day, self.files.get(params["path"], ""))
        if op in self.hold:
            await self.hold[op].wait()
        if op in self.lose_response_once:
            self.lose_response_once.discard(op)
            raise DriveError("timeout")
        return result

    def _do(self, op, p):
        if op == "append":
            old = self.files.get(p["path"])
            self.files[p["path"]] = (old.rstrip("\n") + "\n\n" + p["text"]) if old else p["text"]
            self._touch(p["path"])
            return {"ok": True}
        if op == "put_file":
            self.blobs.setdefault(p["path"], base64.b64decode(p["base64"]))
            return {"ok": True, "id": "id:" + p["path"], "url": "https://drive.example/" + p["path"]}
        if op == "put_text":
            self.files[p["path"]] = p["text"]
            self._touch(p["path"])
            return {"ok": True, "created": True}
        if op == "patch":
            text = self.files.get(p["path"], "")
            if p["find"] not in text:
                return {"ok": True, "found": False}
            self.files[p["path"]] = text.replace(p["find"], p["replace"], 1)
            self._touch(p["path"])
            return {"ok": True, "found": True}
        if op == "read":
            if p["path"] not in self.files:
                return {"ok": True, "exists": False}
            return {"ok": True, "exists": True, "text": self.files[p["path"]],
                    "modified_ms": self.modified.get(p["path"], 0)}
        raise AssertionError(op)


@pytest.fixture
def bridge() -> FakeDrive:
    """Хранилище очереди в памяти. Имя фикстуры историческое (до LOG-40 — мост Apps Script)."""
    return FakeDrive()


class FakeTelegram:
    """Клиент Telegram в памяти: пишет все вызовы."""

    def __init__(self):
        self.sent: list[dict] = []
        self.edits: list[dict] = []
        self.reactions: list[dict] = []
        self.answers: list[dict] = []
        self.voices: list[dict] = []
        self.menu: list[dict] = []
        self.menu_default: list[int] = []  # LOG-26 этап 10: setChatMenuButton {"type": "default"}
        self.files: dict[str, bytes] = {}
        self.reject_html = False  # Telegram «не разобрал» разметку: проверка повтора без parse_mode
        self.deleted: list[dict] = []
        self.delete_fails: set[int] = set()  # id сообщений, удаление которых падает
        self.edit_fails: set[int] = set()  # id сообщений, правка которых падает («message to edit not found»)
        self._next = 1000
        self.updates: list[dict] = []  # LOG-26: апдейты для `box.Poller`, как на сервере Telegram
        self.offsets: list = []  # offset каждого getUpdates
        self.actions: list[dict] = []  # LOG-26 этап 7: sendChatAction (проверка, что бот может писать)
        self.blocked: set[int] = set()  # этап 7: эти chat_id заблокировали бота — 403 «bot was blocked»
        self.deactivated: set[int] = set()  # этап 7: аккаунт удалён — 403 «user is deactivated»
        self.down = False  # этап 7: сеть до Telegram недоступна — TelegramError на отправке и sendChatAction

    async def delete_webhook(self):
        pass

    async def get_updates(self, offset, timeout=50):
        """Как Telegram: offset подтверждает всё ниже себя; отдаёт до 100 неподтверждённых, иначе короткое ожидание."""
        self.offsets.append(offset)
        if offset is not None:
            self.updates = [u for u in self.updates if u["update_id"] >= offset]
        if self.updates:
            return list(self.updates[:100])
        await asyncio.sleep(0.01)
        return []

    def _check_403(self, method, chat_id):
        from logbot.telegram import TelegramBlocked, TelegramDeactivated, TelegramError

        if self.down:
            raise TelegramError(f"{method}: ClientConnectorError")
        if chat_id in self.blocked:
            raise TelegramBlocked(f"{method}: 403 Forbidden: bot was blocked by the user", 403)
        if chat_id in self.deactivated:
            raise TelegramDeactivated(f"{method}: 403 Forbidden: user is deactivated", 403)

    async def send_chat_action(self, chat_id, action="typing"):
        self._check_403("sendChatAction", chat_id)
        self.actions.append({"chat_id": chat_id, "action": action})

    async def send_message(self, chat_id, text, reply_markup=None, reply_to=None, parse_mode=None):
        self._check_403("sendMessage", chat_id)
        if parse_mode == "HTML" and self.reject_html:
            from logbot.telegram import TelegramError

            raise TelegramError("sendMessage: 400 Bad Request: can't parse entities: unexpected end tag")
        self._next += 1
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup,
                          "reply_to": reply_to, "message_id": self._next, "parse_mode": parse_mode})
        return {"message_id": self._next}

    async def send_voice(self, chat_id, ogg, reply_to=None):
        if isinstance(ogg, Path):  # LOG-26: аудио-глава уходит файлом
            ogg = ogg.read_bytes()
        self._next += 1
        self.voices.append({"chat_id": chat_id, "ogg": ogg, "reply_to": reply_to, "message_id": self._next})
        return {"message_id": self._next}

    async def set_chat_menu_button(self, chat_id, text, url):
        self.menu.append({"chat_id": chat_id, "text": text, "url": url})

    async def set_chat_menu_default(self, chat_id):
        """LOG-26 этап 10: стандартная кнопка меню (после стирания человека)."""
        self.menu_default.append(chat_id)

    async def edit_message_text(self, chat_id, message_id, text, reply_markup=None, parse_mode=None):
        from logbot.telegram import TelegramError

        if message_id in self.edit_fails:
            raise TelegramError("editMessageText: 400 Bad Request: message to edit not found")
        if parse_mode == "HTML" and self.reject_html:
            raise TelegramError("editMessageText: 400 Bad Request: can't parse entities: unexpected end tag")
        self.edits.append({"chat_id": chat_id, "message_id": message_id, "text": text,
                           "reply_markup": reply_markup, "parse_mode": parse_mode})
        return {}

    async def delete_message(self, chat_id, message_id):
        from logbot.telegram import TelegramError

        if message_id in self.delete_fails:
            raise TelegramError("deleteMessage: 400 Bad Request: message can't be deleted")
        self.deleted.append({"chat_id": chat_id, "message_id": message_id})

    async def set_reaction(self, chat_id, message_id, emoji):
        self.reactions.append({"chat_id": chat_id, "message_id": message_id, "emoji": emoji})

    async def answer_callback(self, callback_id, text=""):
        self.answers.append({"id": callback_id, "text": text})

    async def download_to(self, file_id, dest: Path) -> int:
        """Как `Telegram.download_to` (LOG-26): `.part`, затем переименование; нет файла — KeyError, как раньше."""
        data = self.files[file_id]
        part = dest.with_suffix(".part")
        part.write_bytes(data)
        part.replace(dest)
        return len(data)

    def to(self, chat_id):
        return [m for m in self.sent if m["chat_id"] == chat_id]


@pytest.fixture
def tg() -> FakeTelegram:
    return FakeTelegram()


class BotTelegram(FakeTelegram):
    """Один из двух ботов (LOG-62): писать можно только тем, кто нажал «Старт» (`started`). `revoked` — токен отозван,
    `lose` — сообщение дошло, но ответ потерялся. Номера сообщений у обоих ботов начинаются одинаково."""

    def __init__(self, name: str, started=()):
        super().__init__()
        self.name, self.started = name, set(started)
        self.revoked = False
        self.lose = False
        self.commands: list = []
        self.gets = 0

    def _refuse(self, method):
        from logbot.telegram import TelegramError

        if self.revoked:
            raise TelegramError(f"{method}: 401 Unauthorized", 401)

    def _check_403(self, method, chat_id):
        from logbot.telegram import TelegramError

        self._refuse(method)
        super()._check_403(method, chat_id)
        if chat_id not in self.started:
            raise TelegramError(f"{method}: 403 Forbidden: bot can't initiate conversation with a user", 403)

    async def get_me(self):
        self._refuse("getMe")
        return {"id": 1, "is_bot": True, "username": self.name}

    async def set_commands(self, commands):
        self.commands = list(commands)

    async def get_updates(self, offset, timeout=50):
        self.gets += 1
        if self.revoked:
            await asyncio.sleep(0.01)
        self._refuse("getUpdates")
        return await super().get_updates(offset, timeout)

    async def send_message(self, chat_id, text, **kw):
        from logbot.telegram import TelegramError

        out = await super().send_message(chat_id, text, **kw)
        if self.lose:
            raise TelegramError("sendMessage: TimeoutError")
        return out

    async def set_chat_menu_button(self, chat_id, text, url):
        self._check_403("setChatMenuButton", chat_id)
        await super().set_chat_menu_button(chat_id, text, url)


class Clock:
    def __init__(self, t: float = 1_765_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


@pytest.fixture
def clock() -> Clock:
    return Clock()


# --- LOG-26 этап 1: два ящика и подставная модель с записью входов -----------------------------

def check_json(text: str, out=None) -> str | None:
    """Ответ сильной проверки (`value.check`) на все тексты запроса: всё годится, кроме названного в `out`."""
    base = {"note": "мысль", "why": "none", "send": True, "fact": "none", "gives": "relief", "gain": "перестанет об этом думать", "again": False}
    if out is not None and not isinstance(out, dict):
        return json.dumps(out)
    n = max([int(x) for x in re.findall(r"^(\d)\. ", text, re.M)], default=1)
    return json.dumps({"texts": [{**base, **(out or {}), "n": i} for i in range(1, n + 1)]}, ensure_ascii=False)


def is_check(output_format) -> bool:
    return output_format is not None and "texts" in output_format["schema"]["properties"]


class RecordingModel:
    """Все внешние модели ящиков в одном месте: советчик (`openai_api.respond`), темы (`ask_model`), расшифровка,
    геокодер (озвучки и эмбеддингов нет с LOG-26 этапа 5). Каждый вход пишется в `inputs` как (вид, текст) — по ним канарейка ищет
    чужие строки. Расшифровка отдаёт содержимое файла текстом; `gates[содержимое]` — событие, которого
    расшифровка ждёт (длинное голосовое)."""

    TRIAGE = ('{"reply": true, "why": "normal", "severity": 0, "crisis": false, "threads": [], "close_threads": [], '
              '"practices": [], "story_seeds": [], "practice_updates": [], "summary": ""}')
    USAGE = {"input_tokens": 100, "output_tokens": 20}

    def __init__(self):
        self.inputs: list[tuple[str, str]] = []
        self.gates: dict[str, asyncio.Event] = {}
        self.reply = "<b>Главное</b>: всё спокойно."

    def install(self, monkeypatch) -> None:
        from logbot import box as box_mod
        from logbot import hints, openai_api, transcribe

        monkeypatch.setattr(openai_api, "respond", self.respond)
        monkeypatch.setattr(transcribe, "transcribe", self.transcribe)
        monkeypatch.setattr(hints, "ask_model", self.ask_model)  # автоподсказок в ящиках нет; на случай прямого вызова

    def texts(self) -> list[str]:
        return [t for _, t in self.inputs]

    async def respond(self, session, api_key, model, instructions, text, max_output, effort, api=None,
                      timeout=None, output_format=None):
        self.inputs.append(("respond", instructions + "\n" + text))
        if output_format is not None:
            return check_json(text) if is_check(output_format) else self.TRIAGE, self.USAGE
        seen = sorted(set(re.findall(r"CANARY-[0-9a-f]{32}", text)))  # ответ повторяет канарейки входа
        return " ".join([self.reply, *seen]), self.USAGE

    async def ask_model(self, session, api_key, messages, api=None, budget=None, rec=None):
        self.inputs.append(("hints", "\n".join(str(m.get("content")) for m in messages)))
        return False, [{"text": f"Тема {i}", "keywords": [f"слово{i}"]} for i in range(6)]

    async def transcribe(self, session, api_key, path, api=None, on_usage=None):
        content = Path(path).read_bytes().decode(errors="replace")
        self.inputs.append(("transcribe", content))
        gate = self.gates.get(content)
        if gate is not None:
            await gate.wait()
        return "Расшифровка: " + content


class StubTokens:
    """`gdrive.Tokens` без сети (LOG-26 этап 5): кто подключён и его папка «Vetka». Для сборки ящиков, не для записи."""

    def __init__(self, cfg, connected: dict[int, str]):
        self.cfg = cfg
        self.folders = dict(connected)
        self.configured = True

    def connected(self, uid: int) -> bool:
        return uid in self.folders

    def folder(self, uid: int) -> str | None:
        return self.folders.get(uid)


class Boxes:
    """Админ (111, `OWNER_TELEGRAM_ID`) и гость (222) на настоящих `box.build_box`. LOG-40: админ — обычный гость,
    прошедший согласие и онбординг; `owner` — его ящик (историческое имя), ничем не отличается от ящика 222. Общий
    стоп снят. Без `drive` у каждого ящика свой `FakeDrive` (`drives[uid]`, у 111 — ещё и `bridge`), с заполнением
    `days` после записи, как у `gdrive.Drive`. С `drive` (`StubTokens`) — настоящая
    сборка `box.drive_for` без подмены. `metrics=True` — общий `metrics.Metrics` (LOG-44: записи и траты)."""

    def __init__(self, cfg, tg, monkeypatch, drive=None, metrics=False):
        from logbot import box as box_mod
        from logbot import outbox as outbox_mod
        from logbot.control import Control
        from logbot.loops import Dispatcher

        self.model = RecordingModel()
        self.model.install(monkeypatch)
        self.drives: dict[int, FakeDrive] = {}
        if drive is None:
            def fake_drive(shared, uid, db):
                d = self.drives[uid] = FakeDrive(on_written=lambda day, text: outbox_mod.save_day_text(db, day, text))
                return d

            monkeypatch.setattr(box_mod, "drive_for", fake_drive)
        self.cfg, self.tg = cfg, tg
        self.control = Control(cfg.data_dir / "control.db")
        self.control.admins_seed(cfg.owner_id, "")  # LOG-40: OWNER_TELEGRAM_ID — только роль админа
        ready_guest(self.control, cfg.owner_id)  # ...а пользователем он стал обычным путём гостя
        self.control.add_guest(cfg.owner_id)
        ready_guest(self.control, 222)  # этап 2: ящик гостя — только после согласия и онбординга
        self.control.add_guest(222)
        self.control.set_setting("stop", False)
        self.dispatcher = Dispatcher()

        from logbot.metrics import Metrics

        self.metrics = Metrics(self.control, b"k" * 32) if metrics else None
        self.shared = box_mod.Shared(cfg=cfg, session=None, tg=tg, claude=None, control=self.control,
                                     dispatcher=self.dispatcher, page_bytes=b"<html></html>", drive=drive,
                                     metrics=self.metrics)
        self.registry = box_mod.Registry(self.shared)
        self.registry.build()
        self.owner = self.registry.by_uid[cfg.owner_id]
        self.guest = self.registry.by_uid[222]
        self.bridge = self.drives.get(self.owner.uid)  # историческое имя: хранилище ящика 111

    def close(self) -> None:
        self.registry.close()
        self.control.close()


@pytest.fixture
def two_boxes(cfg, tg, monkeypatch):
    b = Boxes(cfg, tg, monkeypatch)
    yield b
    b.close()


class FakeResend:
    """LOG-38: Resend без сети — `POST /emails` на локальном aiohttp-сервере. Пишет заголовки и тела запросов;
    ответы по очереди задаёт `replies` (статус, JSON), по умолчанию 200 с новым `id`. Реальных писем нет."""

    def __init__(self):
        self.requests: list[dict] = []
        self.replies: list[tuple[int, object]] = []

    def app(self):
        from aiohttp import web

        async def emails(request):
            self.requests.append({"headers": dict(request.headers), "body": await request.json()})
            if self.replies:
                status, data = self.replies.pop(0)
            else:
                status, data = 200, {"id": f"re_{len(self.requests)}"}
            if isinstance(data, str):
                return web.Response(status=status, text=data)
            return web.json_response(data, status=status)

        app = web.Application()
        app.router.add_post("/emails", emails)
        return app
