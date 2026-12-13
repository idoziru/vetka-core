"""Общие фикстуры: временная БД, настройки, фейки моста, Telegram и OpenAI.

Живые сервисы в тестах не вызываются. LOG-26 этап 11: модуль общий для тестов ядра (`core/tests`) и закрытых тестов
бота (`tests`); оба `conftest.py` подключают его через `from fakes import *`, каталог `core/tests` — в `pythonpath`.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import pytest

from logbot.config import Config
from logbot.db import Db


def run(coro):
    return asyncio.run(coro)


# --- апдейты Telegram и initData мини-приложения (LOG-26 этап 11: из tests/test_bot.py и tests/test_miniapp.py) ------

TZ = ZoneInfo("Europe/Nicosia")
T0 = int(datetime(2026, 12, 8, 9, 14, tzinfo=TZ).timestamp())
OWNER = 111
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=TZ).timestamp()
TOKEN = "TEST-TOKEN"
FIRST_NAME = "Тестовое Имя"  # имя в initData: журнал не должен его содержать


def msg(mid, date=T0, chat_type="private", sender=OWNER, chat_id=OWNER, **kw):
    return {"update_id": mid, "message": {"message_id": mid, "date": date, "from": {"id": sender},
                                          "chat": {"id": chat_id, "type": chat_type}, **kw}}


def init_data(uid=OWNER, auth=NOW, token=TOKEN, extra=None, tamper=None):
    fields = {"auth_date": str(int(auth)), "query_id": "AAHq", "signature": "sig",
              "user": json.dumps({"id": uid, "first_name": FIRST_NAME}, ensure_ascii=False), **(extra or {})}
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
    control.accept_consent(uid)
    control.advance(uid, "country", "done", country="cy", name="Гость", gender="n", tz="Asia/Nicosia")


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    c = Config(
        telegram_token="TEST-TOKEN",
        owner_id=111,
        heirs_chat_id=-1009,
        openai_key="TEST-OPENAI",
        anthropic_key="",  # LOG-21: по умолчанию тесты на OpenAI; Claude включают сами
        drive_folder_url="https://drive.example/folder",
        bridge_url="https://bridge.example/exec",
        bridge_secret="TEST-BRIDGE-SECRET",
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


class BridgeDown(Exception):
    pass


QUIET_PENDING_MS = 10 * 60_000
QUIET_SLACK_MS = 120_000


def life_modified(files: list[tuple[str, int]], quiet: dict, now: int) -> int:
    """Двойник `lifeModified_` из Code.gs: признак жизни по файлам дней без тихих записей."""
    best = 0
    for path, ms in files:
        q = quiet.get(path)
        if q:
            pending = q.get("after_ms") is None
            if (pending and now - q["started_ms"] < QUIET_PENDING_MS) or (
                    not pending and ms <= q["after_ms"] + QUIET_SLACK_MS):
                ms = q["before_ms"]
        best = max(best, ms)
    return best


class FakeBridge:
    """Мост в памяти: та же семантика операций, что у apps-script/Code.gs."""

    def __init__(self):
        self.files: dict[str, str] = {}
        self.blobs: dict[str, bytes] = {}
        self.modified: dict[str, int] = {}
        self.calls: list[tuple[str, dict]] = []
        self.down = False
        self.lose_response_once: set[str] = set()  # операция выполнится, но ответ «потеряется»
        self.last_here_ms = 0
        self.clock_ms = 1_000
        self.trashed: dict[str, str | bytes] = {}  # корзина Google Диска: путь → содержимое
        self.unknown_ops: set[str] = set()  # старый мост: такие операции отвечают «unknown op»
        self.hold: dict[str, asyncio.Event] = {}  # операция выполнена, ответ ждёт события (медленная сеть)
        self.quiet: dict[str, dict] = {}  # QUIET_WRITES моста: путь → {before_ms, started_ms, after_ms}
        # LOG-26 этап 5: list_dir/read_file для переноса архива
        self.google_files: dict[str, str] = {}  # файлы Google (Docs и т. п.): путь → mime, байтами не читаются
        self.md5_err: set[str] = set()  # list_dir не смог посчитать md5 текста (большой blob, лимит Apps Script)
        self.read_fails: set[str] = set()  # read_file этого пути отвечает ошибкой

    @property
    def configured(self) -> bool:
        return True

    def _touch(self, path):
        self.clock_ms += 1000
        self.modified[path] = self.clock_ms

    async def put_file(self, path, mime, local: Path):
        """Как `Bridge.put_file` (LOG-26): нет файла — FileNotFoundError до запроса; дальше прежний `call` с base64."""
        data = Path(local).read_bytes()
        return await self.call("put_file", path=path, mime=mime, base64=base64.b64encode(data).decode())

    async def call(self, op: str, **params):
        from logbot.bridge import BridgeError

        self.calls.append((op, params))
        if self.down:
            raise BridgeError("down")
        if op in self.unknown_ops:
            raise BridgeError(f"{op}: unknown op")
        result = self._do(op, params)
        if op in self.hold:
            await self.hold[op].wait()
        if op in self.lose_response_once:
            self.lose_response_once.discard(op)
            raise BridgeError("timeout")
        return result

    def _day_files(self) -> list[tuple[str, int]]:
        from logbot import diary

        return [(k, v) for k, v in self.modified.items() if diary.day_from_path(k)]

    def _quiet_begin(self, path):
        q = self.quiet.get(path)
        before = q["before_ms"] if q else life_modified(self._day_files(), self.quiet, self.clock_ms)
        self.quiet[path] = {"before_ms": before, "started_ms": self.clock_ms, "after_ms": None}

    def _quiet_end(self, path, quiet):
        if path not in self.quiet:
            return
        if quiet:
            self.quiet[path]["after_ms"] = self.modified[path]
        else:
            del self.quiet[path]

    def _do(self, op, p):
        if op == "ping":
            return {"ok": True}
        if op == "append":
            if p.get("quiet"):
                self._quiet_begin(p["path"])
            old = self.files.get(p["path"])
            self.files[p["path"]] = (old.rstrip("\n") + "\n\n" + p["text"]) if old else p["text"]
            self._touch(p["path"])
            self._quiet_end(p["path"], p.get("quiet"))
            return {"ok": True}
        if op == "put_file":
            self.blobs.setdefault(p["path"], base64.b64decode(p["base64"]))
            return {"ok": True, "id": "id:" + p["path"], "url": "https://drive.example/" + p["path"]}
        if op == "put_text":
            if p["path"] in self.files and p.get("if_absent"):
                return {"ok": True, "created": False}
            self.files[p["path"]] = p["text"]
            self._touch(p["path"])
            return {"ok": True, "created": True}
        if op == "patch":
            text = self.files.get(p["path"], "")
            if p["find"] not in text:
                return {"ok": True, "found": False}
            if p.get("quiet"):
                self._quiet_begin(p["path"])
            self.files[p["path"]] = text.replace(p["find"], p["replace"], 1)
            self._touch(p["path"])
            self._quiet_end(p["path"], p.get("quiet"))
            return {"ok": True, "found": True}
        if op == "read":
            if p["path"] not in self.files:
                return {"ok": True, "exists": False}
            return {"ok": True, "exists": True, "text": self.files[p["path"]],
                    "modified_ms": self.modified.get(p["path"], 0)}
        if op == "changed":
            return {"ok": True, "files": [
                {"path": k, "modified_ms": v} for k, v in self.modified.items() if v > p["since_ms"]
            ]}
        if op == "last_entry":
            return {"ok": True, "last_here_ms": self.last_here_ms,
                    "last_modified_ms": life_modified(self._day_files(), self.quiet, self.clock_ms)}
        if op == "mark":
            self.last_here_ms = max(self.last_here_ms, int(p.get("ts_ms") or 0))
            return {"ok": True}
        if op == "file_url":
            if p["path"] in self.blobs:
                return {"ok": True, "exists": True, "url": "https://drive.example/" + p["path"]}
            return {"ok": True, "exists": False}
        if op == "trash_entry":
            return self._trash_entry(p)
        if op == "list_dir":
            return self._list_dir(p["path"])
        if op == "read_file":
            return self._read_file(p)
        raise AssertionError(op)

    MIMES = {".md": "text/markdown", ".txt": "text/plain", ".ogg": "audio/ogg", ".jpg": "image/jpeg",
             ".png": "image/png", ".pdf": "application/pdf"}

    def _bytes(self, path) -> bytes | None:
        if path in self.files:
            return self.files[path].encode()
        return self.blobs.get(path)

    def mime(self, path) -> str:
        if path in self.google_files:
            return self.google_files[path]
        return self.MIMES.get(Path(path).suffix.lower(), "application/octet-stream")

    def _list_dir(self, path):
        """Как listDir_ (LOG-26 этап 5): непосредственные дети папки, md5 у текстов (`.md`, `text/*`)."""
        import hashlib

        prefix = path + "/" if path else ""
        files, folders = [], []
        for full in sorted(set(self.files) | set(self.blobs) | set(self.google_files)):
            if not full.startswith(prefix):
                continue
            rest = full[len(prefix):]
            if "/" in rest:
                name = rest.split("/")[0]
                if name not in folders:
                    folders.append(name)
                continue
            data = self._bytes(full) or b""
            mime = self.mime(full)
            item = {"name": rest, "size": len(data), "mime": mime, "modified_ms": self.modified.get(full, 0)}
            if full.endswith(".md") or mime.startswith("text/"):
                if full in self.md5_err:
                    item.update(md5=None, md5_err=True)
                else:
                    item["md5"] = hashlib.md5(data).hexdigest()
            files.append(item)
        if path and not files and not folders:
            return {"ok": True, "exists": False}
        return {"ok": True, "exists": True, "files": files, "folders": folders}

    def _read_file(self, p):
        from logbot.bridge import BridgeError

        if p["path"] in self.read_fails:
            raise BridgeError("read_file: Exceeded maximum execution time")
        data = self._bytes(p["path"])
        if data is None:
            return {"ok": True, "exists": False}
        off, length = int(p.get("offset") or 0), int(p.get("length") or 8 * 1024 * 1024)
        assert length <= 8 * 1024 * 1024
        return {"ok": True, "exists": True, "size": len(data),
                "data": base64.b64encode(data[off:off + length]).decode()}

    def _trash_entry(self, p):
        """Как trashEntry_ в Code.gs: блоки и вложения дня — в корзину, фрагмент — отдельным файлом в корзину."""
        from logbot import diary

        path, time = p["path"], p.get("time")
        day = diary.day_from_path(path)
        assert day, path
        year = day[:4]
        found, removed, day_trashed, trashed, atts = False, 0, False, [], []
        if path in self.files:
            rest, blocks = diary.cut_blocks(self.files[path], time)
            removed = len(blocks)
            if blocks or time is None:
                found = True
                atts = [f"{year}/{rel}" for b in blocks for rel in diary.links(b.text)]
                if not rest.strip():
                    self.trashed[path] = self.files.pop(path)
                    self.modified.pop(path, None)
                    day_trashed = True
                    trashed.append(path)
                else:
                    frag = "\n\n".join((f"## {b.time}\n" if b.time else "") + b.text for b in blocks) + "\n"
                    self.trashed[f"{year}/{day} удалено {time.replace(':', '')}.md"] = frag
                    self.files[path] = rest
                    self._touch(path)
        for full in dict.fromkeys(atts + list(p.get("files") or [])):
            if not diary.day_file(day, full):
                continue
            if full in self.blobs:
                self.trashed[full] = self.blobs.pop(full)
                trashed.append(full)
        if found:
            self.quiet.pop(path, None)
        return {"ok": True, "found": found, "removed": removed, "trashed": trashed, "day_trashed": day_trashed}


@pytest.fixture
def bridge() -> FakeBridge:
    return FakeBridge()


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
        from logbot import geo, hints, openai_api, transcribe

        monkeypatch.setattr(openai_api, "respond", self.respond)
        monkeypatch.setattr(transcribe, "transcribe", self.transcribe)
        monkeypatch.setattr(geo, "reverse", self.geocode)
        monkeypatch.setattr(hints, "ask_model", self.ask_model)  # автоподсказок в ящиках нет; на случай прямого вызова

    def texts(self) -> list[str]:
        return [t for _, t in self.inputs]

    async def respond(self, session, api_key, model, instructions, text, max_output, effort, api=None,
                      timeout=None, output_format=None):
        import re

        self.inputs.append(("respond", instructions + "\n" + text))
        if output_format is not None:
            return self.TRIAGE, self.USAGE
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

    async def geocode(self, session, lat, lon, api=None):
        return "Лимасол"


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
    """Владелец (111, прежний `cfg.data_dir/log.db`) и гость (222, `users/<uuid4>`) на настоящих `box.build_box`;
    общий стоп снят, чтобы гость был допущен. Мост владельца — `FakeBridge`, у гостя моста нет.
    LOG-26 этап 5: `drive` — `StubTokens` (Диск подключён), `owner_storage` — флаг `migrate switch`."""

    def __init__(self, cfg, tg, monkeypatch, drive=None, owner_storage: str | None = None):
        from logbot import box as box_mod
        from logbot.bridge import Bridge
        from logbot.control import Control
        from logbot.loops import Dispatcher

        self.model = RecordingModel()
        self.model.install(monkeypatch)
        self.bridge = FakeBridge()
        monkeypatch.setattr(box_mod, "Bridge", lambda session, url, secret: self.bridge if url
                            else Bridge(session, url, secret))
        self.cfg, self.tg = cfg, tg
        self.control = Control(cfg.data_dir / "control.db")
        self.control.ensure_owner(cfg.owner_id)
        ready_guest(self.control, 222)  # этап 2: ящик гостя — только после согласия и онбординга
        self.control.add_guest(222)
        self.control.set_setting("stop", False)
        if owner_storage is not None:
            self.control.set_setting("owner_storage", owner_storage)
        self.dispatcher = Dispatcher()

        self.shared = box_mod.Shared(cfg=cfg, session=None, tg=tg, claude=None, control=self.control,
                                     dispatcher=self.dispatcher, page_bytes=b"<html></html>", drive=drive)
        self.registry = box_mod.Registry(self.shared)
        self.registry.build()
        self.owner = self.registry.owner
        self.guest = self.registry.by_uid[222]
        for b in (self.owner, self.guest):
            b.bot.ack_wait = 0.2  # подтверждение записи не ждёт 8 с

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
