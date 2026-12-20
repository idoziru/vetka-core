"""Google Диск через OAuth `drive.file` (LOG-26 этапы 3, 5): подключение, токены, клиент Drive v3 на запись (и чтение
выбранных для импорта файлов, LOG-39).

Обещания лендинга и политики (vetka.day, редакция 12.12.2026), которые здесь становятся правдой: записи
гостя лежат в папке «Vetka» на его Google Диске; бот видит только файлы, которые создал сам или которые человек
выбрал для импорта (`drive.file` — один доступ, другого Google не спрашивает); доступ отзывается в настройках Google
или командой /forget.

LOG-40: особого пути владельца нет — команды `/drive` и `via=owner` убраны; админ подключает Диск, как любой гость,
после согласия и онбординга (`Connect._allowed`), с теми же событиями LOG-33. Мост Apps Script и перенос архива
удалены; пока Диск не подключён, записи ящика копятся в очереди.

Поток подключения (`Connect`, общий объект процесса: при общем стопе ящика у гостя нет):
1. шлюз (`access.Gate.offer_drive`) просит `Connect.issue(uid, via)` — nonce в `control.db` (`drive_oauth`), state
   `base64url(uid:nonce:exp:via).base64url(HMAC[:16])` подключом `state`, срок `STATE_TTL`; в чат уходит URL-кнопка
   на наш `/google/start?state=…`;
2. `GET /google/start` проверяет подпись, срок и то, что nonce ещё жив (не тратит его), пишет `drive_connect_start`
   и отвечает 302 на экран Google (`auth_url`: scope только `drive.file`, `access_type=offline`, `prompt=consent`);
3. `GET /google/callback` тратит nonce один раз (`Control.take_oauth_nonce`), меняет `code` на токены, проверяет,
   что выдан `drive.file` и refresh-токен, узнаёт адрес аккаунта (`about.get`, `fields=user(emailAddress)` — хватает
   того же `drive.file`) и кладёт токен и адрес одним шифротекстом в `drive_ask`. Страница зовёт вернуться в чат;
4. vetka спрашивает в чате, ваш ли это Диск (`on_ask` → `Gate.drive_ask`, кнопки `acc:dr:`). До «Да» Диск не
   подключён: строки `drive` нет, папка не создаётся, туда ничего не пишется. «Да» (`answer`) принимается один раз, от
   самого человека, на эту попытку и до срока `ASK_TTL`; после него `_finish` обменивает refresh-токен, создаёт папку
   «Vetka» в корне (или находит прежнюю живой) и одной транзакцией пишет строку `drive` вместо `drive_ask`. Затем
   `drive_connected` и сообщение vetka (`on_result`). «Нет» и вышедший срок: доступ отзывается у Google, строка
   стирается, в чат — новая кнопка. Через `REMIND_AFTER` без ответа — одно напоминание.
Всё состояние — в `drive_ask`, поэтому рестарт между шагами ничего не теряет: цикл `drive_ask` (`step`) дошлёт вопрос,
доведёт «Да» и закроет просроченное. Любой сбой — честная страница или сообщение, `drive_failed` с причиной (`outcome`)
и новая кнопка в чате; полученный токен при сбое отзывается, а не ответил и на это
Google — ждёт повтора в `drive_revoke` (`_cut`, `_recut`). Подключённый Диск не перезаписывается: шаги одного
человека идут по очереди (замок на uid), при подключённом Диске `/google/start` и `/google/callback` отвечают «Готово»,
а пока вопрос ждёт ответа — «ответьте в чате», не обменивая код. Вопрос гасит остальные ссылки человека, новая
попытка — прежний вопрос. Google отзывает доступ всего аккаунта сразу, поэтому токен прежней попытки отзывается,
только если аккаунт другой.

Хранение (`Tokens`): refresh-токен — только `nonce12 || AES-GCM` подключом `token` с AAD `vetka-drive:<uid>` (подмена
строк между людьми не расшифруется). Мастер-ключ — `DRIVE_TOKEN_KEY` (64 hex) или файл `drive.key` (0600, как
`metrics.key`); из него HMAC-SHA256 выводятся подключи `token` и `state`, ключ метрик не переиспользуется. Ключ лежит
на том же сервере, что и `control.db`: шифрование защищает копии базы, а не сервер целиком. Access-токен — только
в памяти, обновляется за `REFRESH_MARGIN` с до срока под замком на человека (два вызова — один запрос).
`invalid_grant`/`unauthorized_client` при обновлении, повторный 401 или нерасшифровываемый шифротекст — Диск
отключён (`Control.drive_disconnect`, один раз), `drive_failed(outcome=revoked)` и колбэк `on_lost` (просьба
переподключить). 403, 5xx, таймаут и сеть Диск не отключают: очередь ящика повторит с удвоением паузы.

Клиент (`Drive`) — интерфейс очереди `outbox.Outbox` (`configured`, `call(op, **params)`, `put_file`, ошибки
`DriveError`); без ключей Google ящик получает `NoDrive` — задачи копятся. Содержимое файлов с Диска не скачивается нигде: файл дня —
зеркало локальной ячейки, `append` и `patch` перезаписывают его целиком текстом `day_text(day)` (`outbox.day_text`),
`read` отвечает без сети `{exists: false}`. После записи файла дня `on_written(день, текст)` кладёт его в локальную
копию `days` (LOG-40: у всех ящиков). Идентификаторы своих файлов ищутся запросом метаданных (`files.list`
с `parents` и `trashed=false`) — в пределах `drive.file` он видит только файлы бота. Медиа — resumable-сессия
и один `PUT` потоковым телом кусками по `CHUNK` байт, целого файла в памяти нет (MemoryMax=300M).

LOG-46 (удаление дня, `dayfiles.py`): с хранилищем `store` (`dayfiles.DayFiles`, у каждого ящика) файл дня пишется по
сохранённому id (`_write_day`), найденный по имени файл стёртого дня не перезаписывается; `day_state` — метаданные
файла дня и папки «Vetka» (`trashed`, `explicitlyTrashed`, 404) для решения, удалил ли человек день; `seed_days`
привязывает дни, записанные до LOG-46. Папка «Vetka» в корзине, а в ней известные дни, — `FolderTrashed`, новая
папка не создаётся, пока человек не ответит (`dayfiles.DayWatch`). Содержимое файлов дневника не читается.

LOG-39 (импорт старого дневника, `importer.py`): единственное чтение содержимого — `picked_meta` и `picked_body`
для файлов, которые человек сам выбрал в Google Picker (выбор даёт `drive.file` доступ к этим файлам): метаданные,
скачивание файла или экспорт Google Документа в `text/plain`, с потолком размера. Другие файлы Диска так
не прочитать: их id у бота нет, а без выбора Google отвечает 404.

LOG-38 (передача близким по почте): `call("grant", email=…)` выдаёт адресу близкого доступ «только просмотр» к папке
«Vetka» (`permissions`, `type=user`, `role=reader`; доступа «всем по ссылке» в коде нет), `Keepalive` раз в неделю
обменивает refresh-токены подключённых Дисков, чтобы они не истекали без дела.
`call("ungrant", email=…, permission_id=…)` отзывает выданный доступ: по id или, без id, по адресу (404 — успех).

Журнал: только `drive: <событие>` и `type(e).__name__`. Токены, `code`, `state`, `client_secret`, id людей и тела
ответов Google не попадают ни в журнал, ни в текст исключений, ни на страницы.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import json
import logging
import os
import re
import secrets
import time
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import aiohttp
from aiohttp import web
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import bots, diary
from .loops import LoopSpec
from .metrics import file_key
from . import behavior

_B = behavior.data("gdrive.json")  # LOG-26 этап 11: тексты поведения — в закрытом behavior/

log = logging.getLogger(__name__)

SCOPE = "https://www.googleapis.com/auth/drive.file"
FOLDER_NAME = "Vetka"
FOLDER_MIME = "application/vnd.google-apps.folder"
GDOC_MIME = "application/vnd.google-apps.document"  # LOG-39: Google Документ читается экспортом в text/plain
STATE_TTL = 600.0  # с: срок ссылки подключения (текст T_DRIVE обещает 10 минут)
REFRESH_MARGIN = 60.0  # с: access-токен обновляется заранее
CHUNK = 256 * 1024  # байт на кусок потокового тела выгрузки
TIMEOUT, LONG_TIMEOUT, REVOKE_TIMEOUT = 30, 300, 10  # с; put_file — 300
VIAS = frozenset({"onboarding", "message", "retry", "lost"})  # откуда пришла ссылка: prop `via` у drive_connect_start
LOST_ERRORS = frozenset({"invalid_grant", "unauthorized_client"})
# операции прежнего моста Apps Script (удалён в LOG-40): у Диска их нет
UNSUPPORTED = frozenset({"trash_entry", "changed", "last_entry", "file_url", "read_range", "mark"})
ASK_TTL = 1800.0  # с: сколько vetka ждёт ответа «это ваш Диск?»
REMIND_AFTER = 600.0  # с после вопроса: одно напоминание
ASK_EVERY = 30.0  # с между шагами цикла `drive_ask`
REVOKE_EVERY, REVOKE_FOR = 600, 24 * 3600  # Google не отозвал доступ: повтор раз в 10 минут, до суток
# адрес аккаунта Google для вопроса: только печатные знаки ASCII — он стоит в тексте сообщения
ADDRESS = re.compile(r"[!-;=?A-~]+@[!-;=?A-~]+\.[!-;=?A-~]+")
ADDRESS_MAX = 254
KEEPALIVE_EVERY = 7 * 86400.0  # с: LOG-38, обмен refresh-токенов подключённых Дисков

# --- страницы callback: короткий HTML без внешних ресурсов и данных человека ---------------------------------------
PAGE_OK = _B["PAGE_OK"]
PAGE_ASK = _B["PAGE_ASK"]  # доступ получен, дело за ответом в чате
PAGE_DENIED = _B["PAGE_DENIED"]
PAGE_EXPIRED = _B["PAGE_EXPIRED"]
PAGE_FAILED = _B["PAGE_FAILED"]
PAGE_BAD = _B["PAGE_BAD"]
PAGE_GONE = _B["PAGE_GONE"]
PAGE_OFF = _B["PAGE_OFF"]
PAGE_HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache", "Referrer-Policy": "no-referrer"}


class DriveError(Exception):
    """Диск недоступен или ответил ошибкой. Текст без токенов, id и тел ответов."""


class NoDrive:
    """Ключей Google нет: Диск не подключить, задачи очереди копятся (`Outbox.step` ждёт `configured`)."""

    configured = False

    async def call(self, op: str, **params) -> dict:
        raise DriveError("drive not configured")

    async def put_file(self, path: str, mime: str, local: Path) -> dict:
        raise DriveError("drive not configured")


class DriveLost(DriveError):
    """Доступ к Диску отозван или истёк: Диск отключён, нужен повторный проход экрана Google."""


class _NotFound(DriveError):
    """404 от Drive: файл или папка пропали (человек удалил) — кэш id сбрасывается."""


class RateLimited(DriveError):
    """Квота Google: 429 или 403 `rateLimitExceeded`/`userRateLimitExceeded`. Не сбой: очередь пробует позже без
    счёта сбоев и «очередь застряла», обход дней (`dayfiles.DayWatch`) продолжится в следующий раз."""


RATE_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded"})


class FolderTrashed(DriveError):
    """LOG-46: папка «Vetka» в корзине, а в ней известные дни. Новую папку молча не создаём: запись ждёт ответа
    человека (вопрос `dayfiles.DayWatch`) или восстановления папки. Очередь не считает это сбоем."""


# --- ключ и шифрование -----------------------------------------------------------------------------------------
async def load_key(cfg) -> bytes:
    """Мастер-ключ: `DRIVE_TOKEN_KEY` (64 hex) или файл `drive.key` (создаётся один раз, 0600; I/O — в потоке).
    Неверный формат — `ValueError` (без значения в тексте)."""
    raw = cfg.drive_token_key.strip() or await asyncio.to_thread(file_key, cfg.drive_key_path)
    try:
        key = bytes.fromhex(raw)
    except ValueError:
        raise ValueError("drive key: not hex") from None
    if len(key) != 32:
        raise ValueError("drive key: need 32 bytes")
    return key


def subkey(master: bytes, label: bytes) -> bytes:
    return hmac.new(master, b"vetka-drive/" + label, hashlib.sha256).digest()


def _aad(uid: int, attempt: str = "") -> bytes:
    """С `attempt` — шифротекст попытки подключения: на место токена подключённого Диска его не подставить."""
    return b"vetka-drive:" + str(uid).encode() + (b":ask:" + attempt.encode() if attempt else b"")


class Cipher:
    """AES-GCM refresh-токенов: `nonce12 || ciphertext`, AAD привязывает шифротекст к человеку."""

    def __init__(self, master: bytes):
        self._aead = AESGCM(subkey(master, b"token"))

    def encrypt(self, uid: int, plain: str, attempt: str = "") -> bytes:
        nonce = os.urandom(12)
        return nonce + self._aead.encrypt(nonce, plain.encode(), _aad(uid, attempt))

    def decrypt(self, uid: int, blob: bytes | None, attempt: str = "") -> str | None:
        if not blob or len(blob) < 13:
            return None
        try:
            return self._aead.decrypt(bytes(blob[:12]), bytes(blob[12:]), _aad(uid, attempt)).decode()
        except (InvalidTag, ValueError):
            return None


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class States:
    """Подписанный state OAuth: `uid:nonce:exp:via` + HMAC подключом `state` (первые 16 байт)."""

    def __init__(self, master: bytes):
        self._key = subkey(master, b"state")

    def _mac(self, body: bytes) -> bytes:
        return hmac.new(self._key, body, hashlib.sha256).digest()[:16]

    def sign(self, uid: int, nonce: str, exp: float, via: str) -> str:
        body = f"{uid}:{nonce}:{int(exp)}:{via}".encode()
        return _b64(body) + "." + _b64(self._mac(body))

    def parse(self, state: str) -> tuple[int, str, float, str] | None:
        """→ (uid, nonce, exp, via) при верной подписи (срок не проверяется); иначе None."""
        try:
            body_s, mac_s = state.split(".")
            body = _unb64(body_s)
            if not hmac.compare_digest(_unb64(mac_s), self._mac(body)):
                return None
            uid_s, nonce, exp_s, via = body.decode().split(":")
            return int(uid_s), nonce, float(exp_s), via
        except (ValueError, UnicodeDecodeError):
            return None


# --- HTTP -------------------------------------------------------------------------------------------------------
async def _http(session: aiohttp.ClientSession, method: str, url: str, op: str, token: str | None = None, *,
                params: dict | None = None, json_body=None, data=None, headers: dict | None = None,
                timeout: float = TIMEOUT) -> tuple[int, dict, dict]:
    """Запрос к Google → (статус, JSON-объект или {}, заголовки). Сеть и таймаут — `DriveError` с типом ошибки;
    статус не проверяется. В тексте ошибки нет адреса, токена и тела."""
    hdrs = dict(headers or {})
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    try:
        async with session.request(method, url, params=params, json=json_body, data=data, headers=hdrs,
                                   timeout=aiohttp.ClientTimeout(total=timeout), allow_redirects=False) as resp:
            status, resp_headers = resp.status, dict(resp.headers)
            raw = await resp.read()
    except (aiohttp.ClientError, TimeoutError) as e:
        raise DriveError(f"{op}: {type(e).__name__}") from None
    try:
        body = json.loads(raw) if raw else {}
    except ValueError:
        body = {}
    return status, body if isinstance(body, dict) else {}, resp_headers


def _ok(op: str, status: int) -> None:
    if status == 404:
        raise _NotFound(f"{op}: HTTP 404")
    if not 200 <= status < 300:
        raise DriveError(f"{op}: HTTP {status}")


def auth_url(cfg, state: str, choose: bool = False) -> str:
    """Экран согласия Google: один доступ `drive.file`, refresh-токен (`offline` + `consent`). `choose` — сначала
    выбор аккаунта: без него Google молча берёт единственный открытый в браузере."""
    return cfg.google_auth_url + "?" + urlencode({
        "client_id": cfg.google_client_id, "redirect_uri": cfg.google_redirect, "response_type": "code",
        "scope": SCOPE, "access_type": "offline",
        "prompt": "select_account consent" if choose else "consent", "include_granted_scopes": "false",
        "state": state})


def folder_url(folder_id: str) -> str:
    """Ссылка на папку на Google Диске (мини-приложение «Перейти в папку дневника»)."""
    return f"https://drive.google.com/drive/folders/{quote(folder_id, safe='')}" if folder_id else ""


def _esc(name: str) -> str:
    """Строка в запросе `q` Drive: `\\` и `'` экранируются."""
    return name.replace("\\", "\\\\").replace("'", "\\'")


Req = Callable[..., Awaitable[tuple[int, dict, dict]]]


async def ensure_folder(req: Req, api: str, folder_id: str | None,
                        on_trashed: Callable[[str], None] | None = None) -> str:
    """Папка «Vetka» в корне: прежняя, если жива (метаданные `id,trashed`), иначе новая. → id. Сбой — `DriveError`.
    LOG-46: прежняя в корзине — сначала `on_trashed(id)`, он может запретить новую папку (`FolderTrashed`)."""
    if folder_id:
        status, data, _ = await req("GET", f"{api}/drive/v3/files/{quote(folder_id, safe='')}", "folder",
                                    params={"fields": "id,trashed", "supportsAllDrives": "true"})
        if 200 <= status < 300 and not data.get("trashed"):
            return folder_id
        if 200 <= status < 300 and on_trashed is not None:
            on_trashed(folder_id)
        if status != 404 and not (200 <= status < 300):
            raise DriveError(f"folder: HTTP {status}")
    status, data, _ = await req("POST", f"{api}/drive/v3/files", "folder", params={"fields": "id"},
                                json_body={"name": FOLDER_NAME, "mimeType": FOLDER_MIME, "parents": ["root"]})
    _ok("folder", status)
    if not data.get("id"):
        raise DriveError("folder: no id")
    return str(data["id"])


# --- токены -----------------------------------------------------------------------------------------------------
class Tokens:
    """Refresh-токены (зашифрованы в `control.db`) и access-токены (в памяти) гостей и, с этапа 5, владельца."""

    def __init__(self, cfg, session, control, master: bytes, metrics=None, clock: Callable[[], float] = time.time):
        self.cfg = cfg
        self.session = session
        self.control = control
        self.cipher = Cipher(master)
        self.metrics = metrics
        self.clock = clock
        self.on_lost: Callable[[int], Awaitable[None]] | None = None  # access.Gate.drive_lost
        self._cache: dict[int, tuple[str, float]] = {}
        self._locks: dict[int, asyncio.Lock] = {}

    @property
    def configured(self) -> bool:
        return bool(self.cfg.google_client_id and self.cfg.google_client_secret)

    def connected(self, uid: int) -> bool:
        link = self.control.drive_get(uid)
        return link is not None and link.connected

    def folder(self, uid: int) -> str | None:
        link = self.control.drive_get(uid)
        return link.folder_id if link is not None else None

    def refresh_token(self, uid: int) -> str | None:
        link = self.control.drive_get(uid)
        return self.cipher.decrypt(uid, link.refresh_enc) if link is not None else None

    def store(self, uid: int, refresh: str, folder_id: str, access: str | None = None,
              expires_in: float | None = None) -> bool:
        """Сохранить подключение. → False, если Диск уже подключён: строка не перезаписывается."""
        if not self.control.drive_connect(uid, self.cipher.encrypt(uid, refresh), folder_id):
            return False
        if access:
            self._cache[uid] = (access, self.clock() + float(expires_in or 0))
        return True

    def drop(self, uid: int) -> None:
        self._cache.pop(uid, None)

    def _lock(self, uid: int) -> asyncio.Lock:
        lock = self._locks.get(uid)
        if lock is None:
            lock = self._locks[uid] = asyncio.Lock()
        return lock

    async def access(self, uid: int, stale: str | None = None, force: bool = False) -> str:
        """Действующий access-токен. `stale` — токен, на который Google ответил 401: обновить, если он ещё в кэше.
        `force` (LOG-38, keepalive) — обменять refresh-токен, даже если access ещё жив."""
        async with self._lock(uid):
            cached = self._cache.get(uid)
            if not force and cached and cached[0] != stale and cached[1] - REFRESH_MARGIN > self.clock():
                return cached[0]
            link = self.control.drive_get(uid)
            if link is None or not link.connected:
                raise DriveLost("drive disconnected")
            refresh = self.cipher.decrypt(uid, link.refresh_enc)
            if refresh is None:
                log.error("drive: token undecryptable")
                await self.lose(uid)
                raise DriveLost("drive disconnected")
            try:
                token, expires_in = await self.renew(refresh)
            except DriveLost:
                await self.lose(uid)
                raise
            self._cache[uid] = (token, self.clock() + expires_in)
            return token

    async def renew(self, refresh: str) -> tuple[str, float]:
        """Refresh-токен → (access-токен, на сколько секунд). Доступа больше нет — `DriveLost`, сбой — `DriveError`."""
        status, data, _ = await _http(self.session, "POST", self.cfg.google_token_url, "refresh", data={
            "grant_type": "refresh_token", "refresh_token": refresh, "client_id": self.cfg.google_client_id,
            "client_secret": self.cfg.google_client_secret})
        if status in (400, 401) and data.get("error") in LOST_ERRORS:
            raise DriveLost("drive disconnected")
        token = data.get("access_token")
        if status != 200 or not isinstance(token, str) or not token:
            raise DriveError(f"refresh: HTTP {status}")
        return token, float(data.get("expires_in") or 3600)

    async def lose(self, uid: int) -> None:
        """Доступ потерян: `disconnected` (один раз), событие `drive_failed` и просьба переподключить — только при
        переходе. LOG-40: у всех одинаково, у админа тоже."""
        self.drop(uid)
        if not self.control.drive_disconnect(uid):
            return
        log.warning("drive: disconnected")
        if self.metrics is not None:
            self.metrics.track(uid, "drive_failed", outcome="revoked")
        if self.on_lost is not None:
            try:
                await self.on_lost(uid)
            except Exception as e:  # сообщение в чат не должно ломать очередь
                log.warning("drive: lost notice: %s", type(e).__name__)


# --- подключение ------------------------------------------------------------------------------------------------
def _page(message: str, status: int = 200, back: bool = True, bot: str | None = None) -> web.Response:
    """`bot` — куда ведёт «вернуться»: бот, где человек был последним (LOG-62); None — главный."""
    link = f'<p><a href="https://{bots.link(bot)}">{html.escape(_B["page_back"])}</a></p>' if back else ""
    body = f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>vetka</title></head>
<body style="font-family:system-ui,sans-serif;max-width:32rem;margin:3rem auto;padding:0 1rem">
<p>{html.escape(message)}</p>{link}</body></html>"""
    return web.Response(text=body, status=status, content_type="text/html", headers=PAGE_HEADERS)


class Connect:
    """OAuth Google для людей, прошедших согласие и онбординг (LOG-40: и для админа — тем же путём): ссылки, `/google/start`,
    `/google/callback`, отзыв. Без `tokens` (нет ключей Google или ключа шифрования) — не настроен: кнопки нет,
    `/google/*` отвечает 503."""

    def __init__(self, cfg, session, control, tokens: Tokens | None, metrics=None,
                 clock: Callable[[], float] = time.time, master: bytes | None = None):
        self.cfg = cfg
        self.session = session
        self.control = control
        self.tokens = tokens
        self.metrics = metrics
        self.clock = clock
        self.states = States(master) if master else None
        self.on_result: Callable[[int, str], Awaitable[None]] | None = None  # access.Gate.drive_result
        # access.Gate.drive_ask(uid, номер попытки, адрес, напоминание ли) → ушло ли сообщение
        self.on_ask: Callable[[int, str, str, bool], Awaitable[bool]] | None = None
        self._locks: dict[int, asyncio.Lock] = {}  # шаги подключения одного человека — по одному за раз
        self._tasks: set[asyncio.Task] = set()  # ответы «Да» и «Нет», которые сейчас доводятся

    @property
    def configured(self) -> bool:
        return self.tokens is not None and self.states is not None and self.tokens.configured

    def connected(self, uid: int) -> bool:
        return self.tokens is not None and self.tokens.connected(uid)

    def issue(self, uid: int, via: str) -> str:
        """Ссылка на `/google/start` с новым одноразовым state."""
        if not self.configured:
            raise RuntimeError("drive not configured")
        via = via if via in VIAS else "message"
        nonce = secrets.token_urlsafe(16)
        exp = self.clock() + STATE_TTL
        self.control.add_oauth_nonce(uid, nonce, exp)
        return f"{self.cfg.public_base}/google/start?" + urlencode({"state": self.states.sign(uid, nonce, exp, via)})

    def recall(self, url: str) -> None:
        """Погасить ссылку `issue`, которая не дошла до чата."""
        uid, nonce, _, _ = self.states.parse(parse_qs(urlsplit(url).query)["state"][0])
        self.control.take_oauth_nonce(uid, nonce)

    def _track(self, uid: int, kind: str, **props) -> None:
        """События LOG-33 `drive_*` (LOG-40: у всех, без исключения для админа)."""
        if self.metrics is not None:
            self.metrics.track(uid, kind, **props)

    def _allowed(self, uid: int) -> bool:
        """Кому можно подключить Диск: человеку с согласием и онбордингом (LOG-40: особого пути `/drive` нет)."""
        return self.control.guest_ready(uid)

    async def _result(self, uid: int, outcome: str) -> bool:
        """Итог — в чат. → False, если сообщение не ушло."""
        if self.on_result is None:
            return True
        try:
            return await self.on_result(uid, outcome) is not False
        except Exception as e:
            log.warning("drive: chat notice: %s", type(e).__name__)
            return False

    async def _fail(self, uid: int, outcome: str, page: str, status: int, chat: str = "failed") -> web.Response:
        log.info("drive: failed %s", outcome)
        # Стёртому (/forget) событие не пишется, как в ветках `gone`: иначе старая кнопка в чате или /forget во время
        # обмена кода заново создали бы `event_who`/`events` под его псевдонимом, а повторный /forget их уже не найдёт.
        if self.control.profile(uid) is not None:
            self._track(uid, "drive_failed", outcome=outcome)
        await self._result(uid, chat)
        return self._page(uid, page, status)

    def _page(self, uid: int, message: str, status: int = 200) -> web.Response:
        on = self.cfg.bot_tokens
        return _page(message, status, bot=next((b for b in self.control.bot_chats(uid) if b in on), None))

    # --- маршруты ---------------------------------------------------------------------------------------------
    def add_routes(self, app: web.Application) -> None:
        app.router.add_get("/google/start", self.start)
        app.router.add_get("/google/callback", self.callback)

    async def start(self, request: web.Request) -> web.StreamResponse:
        if not self.configured:
            return _page(PAGE_OFF, 503)
        parsed = self.states.parse(request.query.get("state", ""))
        if parsed is None:
            return _page(PAGE_BAD, 400)
        uid, nonce, exp, via = parsed
        if self.connected(uid):  # старая кнопка после успешного подключения: на Google не ведём
            return self._page(uid, PAGE_OK)
        if exp <= self.clock() or not self.control.oauth_nonce_alive(uid, nonce):
            return await self._dead_link(uid)
        self._track(uid, "drive_connect_start", via=via)
        log.info("drive: start")
        raise web.HTTPFound(auth_url(self.cfg, request.query["state"], via == "retry"), headers=PAGE_HEADERS)

    async def callback(self, request: web.Request) -> web.Response:
        if not self.configured:
            return _page(PAGE_OFF, 503)
        parsed = self.states.parse(request.query.get("state", ""))
        if parsed is None:
            return _page(PAGE_BAD, 400)
        uid, nonce, _, _ = parsed
        # Два живых callback одного человека (две кнопки, два аккаунта Google) идут по очереди: первый гасит ссылку
        # второго, поэтому код второго не обменивается и второй токен не выдаётся вовсе.
        async with self._lock(uid):
            return await self._callback(uid, nonce, request.query)

    def _lock(self, uid: int) -> asyncio.Lock:
        lock = self._locks.get(uid)
        if lock is None:
            lock = self._locks[uid] = asyncio.Lock()
        return lock

    async def _callback(self, uid: int, nonce: str, q) -> web.Response:
        if not self.control.take_oauth_nonce(uid, nonce):  # срок вышел, callback повторён или Диск уже подключён
            if self.connected(uid):
                return self._page(uid, PAGE_OK)
            return await self._dead_link(uid)
        if self.connected(uid):  # nonce жив, но Диск подключили другой кнопкой: код не обмениваем
            return self._page(uid, PAGE_OK)
        ask = self.control.drive_ask(uid)
        if ask is not None and ask.state == "yes":  # человек уже ответил «Да» на прежний вопрос: он и доводится
            return self._page(uid, PAGE_ASK)
        if q.get("error"):
            if q["error"] == "access_denied":
                return await self._fail(uid, "denied", PAGE_DENIED, 200, "denied")
            return await self._fail(uid, "exchange", PAGE_FAILED, 502)
        code = q.get("code", "")
        if not code:
            return await self._fail(uid, "exchange", PAGE_FAILED, 400)
        try:
            status, data, _ = await _http(self.session, "POST", self.cfg.google_token_url, "exchange", data={
                "grant_type": "authorization_code", "code": code, "client_id": self.cfg.google_client_id,
                "client_secret": self.cfg.google_client_secret, "redirect_uri": self.cfg.google_redirect})
        except DriveError as e:
            log.warning("drive: exchange: %s", type(e).__name__)
            return await self._fail(uid, "exchange", PAGE_FAILED, 502)
        access, refresh = data.get("access_token"), data.get("refresh_token")
        if status != 200 or not isinstance(access, str) or not access:
            return await self._fail(uid, "exchange", PAGE_FAILED, 502)
        if SCOPE not in str(data.get("scope", "")).split():
            await self._cut(uid, refresh or access)
            return await self._fail(uid, "scope", PAGE_FAILED, 400)
        if not isinstance(refresh, str) or not refresh:
            await self._cut(uid, access)
            return await self._fail(uid, "no_refresh", PAGE_FAILED, 400)
        if not self._allowed(uid):  # стёрся /forget или вышел из онбординга, пока шёл OAuth
            return await self._gone(uid, refresh)
        address = await self._address(access)
        if address is None:  # чей это Диск, спросить нельзя — не подключаем
            await self._cut(uid, refresh)
            return await self._fail(uid, "email", PAGE_FAILED, 502, "email")
        # Повторная проверка после сети: пока шёл запрос, человек мог подтвердить /forget. Между проверкой
        # и записью нет `await`, поэтому /forget не вклинится (один поток asyncio).
        if not self._allowed(uid):
            return await self._gone(uid, refresh)
        attempt = secrets.token_urlsafe(16)
        enc = self.tokens.cipher.encrypt(uid, json.dumps([refresh, address]), attempt)
        old = self.control.drive_ask_put(uid, attempt, enc, self.clock() + ASK_TTL)
        if old is not None:
            refresh_old, address_old = self._open(old)
            if address_old.lower() != address.lower():  # тот же аккаунт — отзыв убил бы и новый токен
                await self._cut(uid, refresh_old)
        await self._settle(uid)
        return self._page(uid, PAGE_ASK)

    async def _gone(self, uid: int, refresh: str) -> web.Response:
        await self._cut(uid, refresh)
        self._track_gone(uid)
        return self._page(uid, PAGE_GONE, 200)

    def _track_gone(self, uid: int) -> None:
        log.info("drive: failed gone")
        if self.control.profile(uid) is not None:  # стёртому событие не пишется: /forget стёр всё
            self._track(uid, "drive_failed", outcome="gone")

    async def _address(self, access: str) -> str | None:
        """Адрес аккаунта Google, давшего доступ. Не ответил, не назвал или адрес непохож на адрес — None."""
        try:
            status, data, _ = await _http(self.session, "GET", f"{self.cfg.google_api}/drive/v3/about", "about", access,
                                          params={"fields": "user(emailAddress)"})
        except DriveError as e:
            log.warning("drive: about: %s", type(e).__name__)
            return None
        user = data.get("user")
        address = user.get("emailAddress") if status == 200 and isinstance(user, dict) else None
        if not isinstance(address, str) or len(address) > ADDRESS_MAX or not ADDRESS.fullmatch(address):
            log.warning("drive: about: no address, HTTP %s", status)
            return None
        return address

    # --- вопрос «это ваш Диск?» -----------------------------------------------------------------------------------
    def awaiting(self, uid: int) -> bool:
        """Вопрос ждёт ответа, или «Да» уже сказано и доводится: новая ссылка не нужна."""
        ask = self.control.drive_ask(uid)
        return ask is not None and (ask.state == "yes" or (ask.state in ("new", "asked") and ask.exp > self.clock()))

    def asked_address(self, uid: int, attempt: str) -> str | None:
        """Адрес, о котором спрашивает эта попытка; попытки нет или она уже не та — None."""
        ask = self.control.drive_ask(uid)
        return (self._open(ask)[1] or None) if ask is not None and ask.attempt == attempt else None

    def answer(self, uid: int, attempt: str, yes: bool) -> bool:
        """Ответ человека на вопрос. → принят ли (повтор, чужая или прежняя попытка, вышедший срок — нет). Дальше —
        фоном: Google может отвечать долго, а очередь шлюза одна на всех."""
        ok = self.control.drive_ask_answer(uid, attempt, yes)
        if ok:
            log.info("drive: answered %s", "yes" if yes else "no")
        if ok or self.control.drive_ask(uid) is not None:
            self._spawn(uid)
        return ok

    def _open(self, ask) -> tuple[str, str]:
        """→ (refresh-токен, адрес); не расшифровалось (ключ сменился) — пустые строки."""
        raw = self.tokens.cipher.decrypt(ask.uid, ask.enc, ask.attempt)
        refresh, address = json.loads(raw) if raw else ("", "")
        return refresh, address

    async def _dead_link(self, uid: int) -> web.Response:
        """Ссылка потрачена или устарела. Вопрос ждёт ответа — зовём в чат, новой ссылки не шлём."""
        if self.awaiting(uid):
            return self._page(uid, PAGE_ASK)
        if self.control.drive_ask(uid) is not None:  # срок вопроса вышел только что: новую кнопку пришлёт `_settle`
            self._spawn(uid)
            return self._page(uid, PAGE_EXPIRED, 400)
        if self.control.oauth_link_alive(uid):  # новая кнопка уже в чате: второй не шлём
            return self._page(uid, PAGE_EXPIRED, 400)
        return await self._fail(uid, "expired", PAGE_EXPIRED, 400, "expired")

    def _spawn(self, uid: int) -> None:
        task = asyncio.create_task(self._settle_safe(uid))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _settle_safe(self, uid: int) -> None:
        try:
            async with self._lock(uid):
                await self._settle(uid)
        except Exception as e:  # строка `drive_ask` на месте: цикл повторит
            log.error("drive: ask: %s", type(e).__name__)

    async def step(self) -> None:
        """Цикл `drive_ask`: то, что не довели ответ или рестарт, — вопрос, напоминание, «Да», «Нет», срок, отзыв."""
        if not self.configured:
            return
        for uid in self.control.drive_asks():
            await self._settle_safe(uid)
        for uid in sorted({r["uid"] for r in self.control.drive_revokes()}):
            async with self._lock(uid):
                await self._recut(uid)

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("drive_ask", self.step, ASK_EVERY, first_delay=5.0, label="drive ask")

    async def drain(self) -> None:
        while self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
            await asyncio.sleep(0)  # завершённые задачи убирает из `_tasks` цикл событий

    async def close(self) -> None:
        """Остановка процесса: недоведённое останется в `drive_ask` до следующего старта."""
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _settle(self, uid: int) -> None:
        """Следующий шаг попытки по её состоянию; под замком человека."""
        ask = self.control.drive_ask(uid)
        if ask is None:
            return
        if ask.state == "done":
            return await self._tell_done(ask)
        refresh, address = self._open(ask)
        if not self._allowed(uid):
            await self._cut(uid, refresh)
            if self.control.drive_ask_drop(uid, ask.attempt):
                self._track_gone(uid)
        elif ask.state == "no":
            await self._refuse(ask, refresh, "not_mine", "not_mine")
        elif ask.state == "late" or self.control.drive_ask_late(uid, ask.attempt):
            # вопрос так и не дошёл до чата — человек не молчал, а не видел его: устарела ссылка
            await self._refuse(ask, refresh, "unanswered", "unanswered" if ask.asked_at else "expired")
        elif not refresh:
            await self._refuse(ask, refresh, "exchange", "failed")
        elif ask.state == "yes":
            await self._finish(ask, refresh)
        elif ask.state == "new":
            if await self._ask(ask, address):
                self.control.drive_ask_sent(uid, ask.attempt)
        elif not ask.reminded and self.clock() >= (ask.asked_at or 0) + REMIND_AFTER \
                and self.control.drive_ask_remind(uid, ask.attempt):
            await self._ask(ask, address, again=True)

    async def _ask(self, ask, address: str, again: bool = False) -> bool:
        if self.on_ask is None:
            return False
        try:
            sent = await self.on_ask(ask.uid, ask.attempt, address, again)
        except Exception as e:  # вопрос останется неотправленным: цикл повторит
            log.warning("drive: ask: %s", type(e).__name__)
            return False
        log.info("drive: %s%s", "reminded" if again else "asked", "" if sent else ", not sent")
        return sent

    async def _tell_done(self, ask) -> None:
        """Диск подключён — сказать об этом в чате; не ушло — повторит цикл, пока не выйдет срок."""
        if ask.exp <= self.clock() or not self.connected(ask.uid) or await self._result(ask.uid, "ok"):
            self.control.drive_ask_drop(ask.uid, ask.attempt)

    async def _refuse(self, ask, refresh: str, outcome: str, chat: str) -> None:
        """Попытка кончилась без подключения: доступ отозвать, строку стереть, в чат — почему и новая кнопка."""
        await self._cut(ask.uid, refresh)
        if not self.control.drive_ask_drop(ask.uid, ask.attempt):  # пока шёл отзыв, человека стёрли
            return
        log.info("drive: failed %s", outcome)
        self._track(ask.uid, "drive_failed", outcome=outcome)
        await self._result(ask.uid, chat)

    async def _finish(self, ask, refresh: str) -> None:
        """«Да» сказано: папка «Vetka» и строка `drive`. Рестарт посередине — шаг повторится (на Диске может остаться
        лишняя пустая папка)."""
        uid = ask.uid
        try:
            access, expires_in = await self.tokens.renew(refresh)
        except DriveError as e:
            log.warning("drive: renew: %s", type(e).__name__)
            return await self._refuse(ask, refresh, "exchange", "failed")

        async def req(method, url, op, **kw):
            return await _http(self.session, method, url, op, access, **kw)

        link = self.control.drive_get(uid)
        try:
            folder_id = await ensure_folder(req, self.cfg.google_api, link.folder_id if link else None)
        except DriveError as e:
            log.warning("drive: folder: %s", type(e).__name__)
            return await self._refuse(ask, refresh, "folder", "failed")
        # Повторная проверка после сети: пока создавалась папка, человек мог подтвердить /forget. Между проверкой
        # и `store` нет `await`, поэтому /forget не вклинится (один поток asyncio).
        if self.asked_address(uid, ask.attempt) is None or not self._allowed(uid):
            await self._cut(uid, refresh)
            self.control.drive_ask_drop(uid, ask.attempt)
            return self._track_gone(uid)
        if not self.tokens.store(uid, refresh, folder_id, access, expires_in):
            # Под замком недостижимо (Диск подключает только этот путь); на случай иного писателя токен,
            # которого нет в базе, не оставляем живым у Google.
            await self.revoke(refresh)
            self.control.drive_ask_drop(uid, ask.attempt)
            return
        log.info("drive: connected")
        self._track(uid, "drive_connected")
        ask = self.control.drive_ask(uid)
        if ask is not None and ask.state == "done":
            await self._tell_done(ask)

    # --- отзыв ------------------------------------------------------------------------------------------------
    async def revoke(self, token: str | None) -> bool:
        """Отозвать токен у Google (таймаут `REVOKE_TIMEOUT`). Сбой — строка журнала, не исключение. → True, если
        повторять незачем: отозван или Google такого уже не знает (400)."""
        if not token:
            return False
        try:
            status, _, _ = await _http(self.session, "POST", self.cfg.google_revoke_url, "revoke",
                                       data={"token": token}, timeout=REVOKE_TIMEOUT)
        except DriveError as e:
            log.warning("drive: revoke failed %s", str(e).split(": ", 1)[-1])
            return False
        if status != 200:
            log.warning("drive: revoke failed HTTP %s", status)
        return status in (200, 400)

    async def _cut(self, uid: int, token: str | None) -> None:
        """Отозвать доступ неподключённого Диска; Google не ответил — токен ждёт повтора в `drive_revoke`."""
        if not token or await self.revoke(token) or self.control.profile(uid) is None:
            return
        key, now = secrets.token_urlsafe(16), self.clock()
        self.control.drive_revoke_add(uid, key, self.tokens.cipher.encrypt(uid, token, key), now + REVOKE_EVERY,
                                      now + REVOKE_FOR)

    async def _recut(self, uid: int) -> None:
        """Повтор отзыва; под замком человека. Google снимает доступ всего аккаунта, а чей это токен, vetka уже не
        помнит, поэтому при подключённом Диске отзыва нет (токен просто стирается), а пока вопрос ждёт или ссылка в чате
        ещё действует (человек может быть на экране Google) — ждёт и он."""
        if self.control.drive_ask(uid) is not None or self.control.oauth_link_alive(uid):
            return
        for r in self.control.drive_revokes(uid):
            token = None if self.connected(uid) else self.tokens.cipher.decrypt(uid, r["enc"], r["key"])
            if token and r["exp"] > self.clock():
                if r["due"] > self.clock():
                    continue
                if not await self.revoke(token):
                    self.control.drive_revoke_later(r["key"], self.clock() + REVOKE_EVERY)
                    continue
            self.control.drive_revoke_drop(r["key"])

    async def forget(self, uid: int, erase: Callable[[], bool]) -> bool:
        """`/forget`: расшифровать токен → `erase()` (одна транзакция `Control.forget`, стирает `drive`
        и `drive_oauth`) → отзыв у Google. Токен стёрт у нас в любом случае; папка на Диске остаётся у человека."""
        tokens = self.live_tokens(uid)
        removed = erase()
        if self.tokens is not None:
            self.tokens.drop(uid)
        for token in tokens:
            await self.revoke(token)
        return removed

    def live_tokens(self, uid: int) -> list[str]:
        """Всё, что у Google надо отозвать при стирании человека: токен Диска, токен попытки без ответа и те, что
        ждут повторного отзыва."""
        if self.tokens is None:
            return []
        ask = self.control.drive_ask(uid)
        late = [self.tokens.cipher.decrypt(uid, r["enc"], r["key"]) for r in self.control.drive_revokes(uid)]
        return [t for t in (self.tokens.refresh_token(uid), self._open(ask)[0] if ask is not None else None, *late) if t]


# --- клиент Drive v3 --------------------------------------------------------------------------------------------
class Drive:
    """Диск человека ящика (гостя или владельца) — только запись (см. модульный докстринг)."""

    def __init__(self, session, tokens: Tokens, uid: int, day_text: Callable[[str], str],
                 on_written: Callable[[str, str], None] | None = None, store=None):
        self.session = session
        self.tokens = tokens
        self.uid = uid
        self.day_text = day_text
        self.on_written = on_written  # (день, текст) записанного файла → `days` (`outbox.save_day_text`, LOG-40)
        self.store = store  # LOG-46: `dayfiles.DayFiles` — id файлов дней; None — день ищется по имени, как раньше
        self.api = tokens.cfg.google_api
        self._root: str | None = None  # папка «Vetka», проверенная в текущей операции
        self._ids: dict[str, tuple[str, str]] = {}  # путь от «Vetka» → (fileId, webViewLink)

    @property
    def configured(self) -> bool:
        return self.tokens.configured and self.tokens.connected(self.uid)

    def _reset(self) -> None:
        self._root = None
        self._ids.clear()

    # --- запросы с access-токеном -------------------------------------------------------------------------------
    async def _req(self, method: str, url: str, op: str, *, data_factory: Callable[[], object] | None = None,
                   **kw) -> tuple[int, dict, dict]:
        """Запрос с токеном человека ящика (гостя или владельца): 401 — обновить токен и повторить один раз; снова 401 — Диск отключён."""
        token = await self.tokens.access(self.uid)
        for attempt in range(2):
            if data_factory is not None:
                kw["data"] = data_factory()
            status, data, headers = await _http(self.session, method, url, op, token, **kw)
            if status == 429 or (status == 403 and _reason(data) in RATE_REASONS):
                raise RateLimited(f"{op}: HTTP {status}")
            if status != 401:
                return status, data, headers
            if attempt == 0:
                token = await self.tokens.access(self.uid, stale=token)
        await self.tokens.lose(self.uid)
        raise DriveLost("drive disconnected")

    async def _root_id(self) -> str:
        """Папка «Vetka», проверенная в этой операции (метаданные `id,trashed`): человек мог удалить её в любой
        момент, а файл в удалённой папке он бы не увидел. Удалена — новая, кэш id сбрасывается."""
        if self._root is None:
            old = self.tokens.folder(self.uid)
            fid = await ensure_folder(self._req, self.api, old, self._hold_trashed)
            if fid != old:
                log.info("drive: folder recreated")
                self.tokens.control.drive_folder(self.uid, fid)
                self._ids.clear()
            self._root = fid
        return self._root

    def _hold_trashed(self, folder_id: str) -> None:
        """LOG-46: папка «Vetka» в корзине, а в ней известные дни — новую не создаём (`FolderTrashed`)."""
        if self.store is not None and self.store.holds(folder_id):
            raise FolderTrashed("folder trashed")

    async def _find(self, parent: str, name: str, folder: bool = False,
                    skip: Callable[[str], bool] | None = None) -> tuple[str, str] | None:
        """Первый живой файл с этим именем в папке; `skip(id)` — пропустить (LOG-46: файлы стёртых дней)."""
        q = f"'{_esc(parent)}' in parents and name='{_esc(name)}' and trashed=false"
        if folder:
            q += f" and mimeType='{FOLDER_MIME}'"
        status, data, _ = await self._req("GET", f"{self.api}/drive/v3/files", "find", params={
            "q": q, "fields": "files(id,webViewLink)", "spaces": "drive", "pageSize": "10",
            "supportsAllDrives": "true"})
        _ok("find", status)
        for f in data.get("files") or []:
            if skip is None or not skip(str(f["id"])):
                return str(f["id"]), str(f.get("webViewLink") or "")
        return None

    async def _folder(self, parts: list[str]) -> str:
        """Папка по частям пути от «Vetka» (создаётся при необходимости)."""
        parent = await self._root_id()
        for i in range(len(parts)):
            key = "/".join(parts[:i + 1]) + "/"
            hit = self._ids.get(key)
            if hit is None:
                hit = await self._find(parent, parts[i], folder=True)
                if hit is None:
                    status, data, _ = await self._req("POST", f"{self.api}/drive/v3/files", "mkdir",
                                                      params={"fields": "id,webViewLink"},
                                                      json_body={"name": parts[i], "mimeType": FOLDER_MIME,
                                                                 "parents": [parent]})
                    _ok("mkdir", status)
                    hit = (str(data["id"]), str(data.get("webViewLink") or ""))
                self._ids[key] = hit
            parent = hit[0]
        return parent

    async def _locate(self, path: str) -> tuple[str, str, tuple[str, str] | None]:
        """→ (id папки, имя файла, (id, ссылка) файла или None)."""
        parts = [p for p in path.split("/") if p]
        if not parts:
            raise DriveError("path: empty")
        parent = await self._folder(parts[:-1])
        hit = self._ids.get(path)
        if hit is None:
            hit = await self._find(parent, parts[-1])
            if hit is not None:
                self._ids[path] = hit
        return parent, parts[-1], hit

    async def _retry_gone(self, fn, *args):
        """Папку или файл удалили (404): сбросить кэш id и повторить один раз."""
        try:
            return await fn(*args)
        except _NotFound:
            self._reset()
            return await fn(*args)

    # --- операции -----------------------------------------------------------------------------------------------
    async def call(self, op: str, **params) -> dict:
        if not self.configured:
            raise DriveError("drive not connected")
        self._root = None  # папка «Vetka» проверяется заново в каждой операции с сетью
        if op in ("append", "patch"):
            path = params["path"]
            day = diary.day_from_path(path)
            if not day:
                raise DriveError(f"{op}: not a day file")
            if self.store is None:
                text = self.day_text(day)
                await self._retry_gone(self._write, path, text, "text/markdown")
            else:  # LOG-46: файл дня — по сохранённому id; день стёрли во время записи — старый текст не в `days`
                gen = self.store.generation()
                text = self.day_text(day)
                await self._retry_gone(self._write_day, day, path, text)
                if self.store.generation() != gen:
                    log.warning("drive: day changed during write")
                    raise DriveError(f"{op}: day changed")
            if self.on_written is not None:
                self.on_written(day, text)
            return {"ok": True, "found": True} if op == "patch" else {"ok": True}
        if op == "read":  # содержимое Диска не читается: файл дня — зеркало локальной ячейки
            return {"ok": True, "exists": False}
        if op == "put_text":
            created = await self._retry_gone(self._write, params["path"], params["text"], "text/markdown")
            return {"ok": True, "created": created}
        if op == "put_private_text":  # LOG-85 этап 3: личная карточка в корне Диска, ВНЕ папки «Vetka» (близким не передаётся)
            created = await self._retry_gone(self._write_private, params["path"], params["text"], "text/markdown")
            return {"ok": True, "created": created}
        if op == "trash":
            return await self._retry_gone(self._trash, params["path"])
        if op == "grant":  # LOG-38: доступ reader к папке «Vetka» по почте близкого
            return await self._retry_gone(self._grant, str(params["email"]), str(params.get("note") or ""))
        if op == "ungrant":  # LOG-38: отзыв выданного доступа, если дело изменилось до писем
            return await self._ungrant(str(params["email"]), str(params.get("permission_id") or ""))
        if op in UNSUPPORTED:
            raise DriveError(f"{op}: unsupported")
        raise DriveError(f"{op}: unknown op")

    async def _write(self, path: str, text: str, mime: str) -> bool:
        """Текстовый файл целиком: есть — перезапись (`uploadType=media`), нет — создание (`multipart`).
        → создан ли сейчас."""
        parent, name, hit = await self._locate(path)
        body = text.encode()
        if hit is not None:
            status = await self._overwrite(hit[0], body, mime)
            if status == 404:
                self._ids.pop(path, None)
            _ok("write", status)
            return False
        self._ids[path] = await self._create(parent, name, body, mime)
        return True

    async def _write_private(self, name: str, text: str, mime: str) -> bool:
        """Личный файл в корне Google Диска (`parents: ["root"]`), ВНЕ папки «Vetka»: близким при передаче папки не виден."""
        key = f"root:{name}"
        hit = self._ids.get(key) or await self._find("root", name)
        body = text.encode()
        if hit is not None:
            status = await self._overwrite(hit[0], body, mime)
            if status == 404:
                self._ids.pop(key, None)
            _ok("write", status)
            self._ids[key] = hit
            return False
        if not text:
            return False  # Cleanup must not create a file after consent was revoked.
        self._ids[key] = await self._create("root", name, body, mime)
        return True

    async def _overwrite(self, file_id: str, body: bytes, mime: str) -> int:
        status, _, _ = await self._req("PATCH", f"{self.api}/upload/drive/v3/files/{quote(file_id, safe='')}",
                                       "write", params={"uploadType": "media"}, data=body,
                                       headers={"Content-Type": f"{mime}; charset=UTF-8"})
        return status

    async def _create(self, parent: str, name: str, body: bytes, mime: str) -> tuple[str, str]:
        boundary = "vetka" + secrets.token_hex(8)
        meta = json.dumps({"name": name, "parents": [parent], "mimeType": mime})
        multipart = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{meta}\r\n"
                     f"--{boundary}\r\nContent-Type: {mime}; charset=UTF-8\r\n\r\n").encode() + body + \
            f"\r\n--{boundary}--\r\n".encode()
        status, data, _ = await self._req("POST", f"{self.api}/upload/drive/v3/files", "write",
                                          params={"uploadType": "multipart", "fields": "id,webViewLink"},
                                          data=multipart,
                                          headers={"Content-Type": f"multipart/related; boundary={boundary}"})
        _ok("write", status)
        return str(data["id"]), str(data.get("webViewLink") or "")

    # --- LOG-46: файлы дней по id (`dayfiles.py`) ------------------------------------------------------------------
    async def _write_day(self, day: str, path: str, text: str) -> None:
        """Файл дня целиком по сохранённому id. Нет id — живой файл с этим именем (кроме файлов стёртых дней) или
        новый; его id и папка «Vetka» запоминаются. 404 по сохранённому id — `_NotFound` (очередь повторит, а
        проверка перед записью решит, стирать ли день)."""
        body, mime = text.encode(), "text/markdown"
        rec = self.store.get(day)
        if rec is not None:
            _ok("write", await self._overwrite(rec["file_id"], body, mime))
            return
        parts = [p for p in path.split("/") if p]
        for i in range(len(parts) - 1):  # папку года могли отправить в корзину: новый файл — только в живую
            self._ids.pop("/".join(parts[:i + 1]) + "/", None)
        parent = await self._folder(parts[:-1])
        hit = await self._find(parent, parts[-1], skip=self.store.is_gone)
        if hit is not None:
            self.store.put(day, hit[0], self._root, parent)
            _ok("write", await self._overwrite(hit[0], body, mime))
            return
        fid, _ = await self._create(parent, parts[-1], body, mime)
        self.store.put(day, fid, self._root, parent)

    async def _meta(self, file_id: str, op: str, fields: str) -> tuple[int, dict]:
        status, data, _ = await self._req("GET", f"{self.api}/drive/v3/files/{quote(file_id, safe='')}", op,
                                          params={"fields": fields, "supportsAllDrives": "true"})
        if status != 404 and not 200 <= status < 300:
            raise DriveError(f"{op}: HTTP {status}")
        return status, data

    async def day_state(self, day: str) -> str:
        """Что с файлом дня на Диске (LOG-46, `dayfiles`): метаданные файла, его папки «Vetka» и, если файла нет,
        его папки года — одним токеном, подряд, с `supportsAllDrives` (файл в общем диске не выглядит удалённым).
        → `none` | `alive` | `trashed` | `gone` | `folder` | `lost` | `moved`:
        - `trashed` — файл сам в корзине (`explicitlyTrashed`), `gone` — файла нет (404), а его папка года жива;
          оба — только при живой текущей «Vetka». Стирать день молча можно только по ним;
        - `folder` — файл в корзине вместе с папкой («Vetka» или папкой года); `lost` — файла нет, и его папки
          года тоже нет или она в корзине (корзину очистили), либо нет файла в «Vetka» из корзины. О них спрашиваем;
        - `moved` — файл жив, но лежит не в своей папке года (перенесли, в том числе в общий диск), или «Vetka»
          нет / она не текущая: ничего не стирается, день пишется в новый файл.
        401 (повторный), 403, 429, 5xx, сеть, отключённый Диск — исключение (`DriveLost`, `RateLimited`,
        `DriveError`)."""
        if not self.configured:
            raise DriveError("drive not connected")
        rec = self.store.get(day) if self.store is not None else None
        if rec is None:
            return "none"
        parent = rec["parent_id"] or ""
        status, data = await self._meta(rec["file_id"], "probe", "id,trashed,explicitlyTrashed,parents")
        if status != 404 and parent and parent not in (data.get("parents") or [parent]):
            return "moved"
        if status != 404 and not data.get("trashed"):
            return "alive"
        fstatus, folder = await self._meta(rec["folder_id"], "probe", "id,trashed") if rec["folder_id"] else (404, {})
        if fstatus != 404 and folder.get("trashed"):
            return "lost" if status == 404 else "folder"
        if fstatus == 404 or rec["folder_id"] != self.tokens.folder(self.uid):
            return "moved"
        if status != 404:
            return "trashed" if data.get("explicitlyTrashed") else "folder"
        if parent and parent != rec["folder_id"]:
            pstatus, year = await self._meta(parent, "probe", "id,trashed")
            if pstatus == 404 or year.get("trashed"):
                return "lost"
        return "gone"

    def forget_day(self, day: str) -> None:
        """LOG-46: привязку дня к файлу снять (`moved`): следующая запись дня — в новый файл текущей папки."""
        if self.store is not None:
            self.store.drop(day)

    async def seed_days(self, days: list[str]) -> bool:
        """LOG-46: дни, записанные до сохранения id, привязать к их файлам — поиск по имени в живой текущей папке
        «Vetka» и папке года, без создания папок. → True, если прошли все дни (папка жива)."""
        if not self.configured or self.store is None:
            return False
        root = self.tokens.folder(self.uid)
        if not root:
            return False
        status, data = await self._meta(root, "seed", "id,trashed")
        if status == 404 or data.get("trashed"):
            return False
        years: dict[str, tuple[str, str] | None] = {}
        for day in days:
            if self.store.get(day) is not None:
                continue
            year = day[:4]
            if year not in years:
                years[year] = await self._find(root, year, folder=True)
            if years[year] is None:
                continue
            hit = await self._find(years[year][0], f"{day}.md", skip=self.store.is_gone)
            if hit is not None:
                self.store.put(day, hit[0], root, years[year][0])
        return True

    # --- LOG-39: чтение файлов, которые человек сам выбрал в Google Picker (`importer.py`) ---------------------------
    async def picked_meta(self, file_id: str) -> dict | None:
        """Метаданные выбранного файла: имя, тип, `modifiedTime`, размер, папки-родители. 404 (файл выбран в другом аккаунте Google,
        удалён или доступа через выбор нет) — None. Доступ к файлу даёт только выбор человека в Picker (`drive.file`)."""
        if not self.configured:
            raise DriveError("drive not connected")
        status, data = await self._meta(file_id, "import", "id,name,mimeType,modifiedTime,size,trashed,parents")
        return None if status == 404 else data

    def own_ids(self) -> set[str]:
        """id папки «Vetka» и файлов и папок, известных в текущей операции по путям: импорт их не берёт (свои файлы
        vetka — не старый дневник)."""
        ids = {hit[0] for hit in self._ids.values()}
        root = self._root or self.tokens.folder(self.uid)
        if root:
            ids.add(root)
        return ids

    async def picked_body(self, file_id: str, mime: str, limit: int) -> bytes | None:
        """Содержимое выбранного файла: Google Документ — экспорт в `text/plain`, остальное — скачивание. Больше
        `limit` байт — `DriveError` (дальше тело не читается). 404 — None. Зовёт только импорт (`importer.py`) и
        только для id, которые прислала страница выбора; файлы дневника, как и раньше, не читаются."""
        if not self.configured:
            raise DriveError("drive not connected")
        url = f"{self.api}/drive/v3/files/{quote(file_id, safe='')}"
        if mime == GDOC_MIME:
            url, params = url + "/export", {"mimeType": "text/plain"}
        else:
            params = {"alt": "media", "supportsAllDrives": "true"}
        token = await self.tokens.access(self.uid)
        status, body = await self._fetch(url, params, token, limit)
        if status == 401:
            status, body = await self._fetch(url, params, await self.tokens.access(self.uid, stale=token), limit)
            if status == 401:
                await self.tokens.lose(self.uid)
                raise DriveLost("drive disconnected")
        if status == 429:
            raise RateLimited("import: HTTP 429")
        if status == 404:
            return None
        if not 200 <= status < 300:
            raise DriveError(f"import: HTTP {status}")
        return body

    async def _fetch(self, url: str, params: dict, token: str, limit: int) -> tuple[int, bytes]:
        """GET тела кусками с потолком `limit` байт. Сеть и таймаут — `DriveError` с типом ошибки, без адреса."""
        try:
            async with self.session.get(url, params=params, headers={"Authorization": f"Bearer {token}"},
                                        timeout=aiohttp.ClientTimeout(total=LONG_TIMEOUT),
                                        allow_redirects=False) as resp:
                if not 200 <= resp.status < 300:
                    return resp.status, b""
                parts, size = [], 0
                async for chunk in resp.content.iter_chunked(CHUNK):
                    size += len(chunk)
                    if size > limit:
                        raise DriveError("import: too large")
                    parts.append(chunk)
                return resp.status, b"".join(parts)
        except (aiohttp.ClientError, TimeoutError) as e:
            raise DriveError(f"import: {type(e).__name__}") from None

    async def put_file(self, path: str, mime: str, local: Path) -> dict:
        """Файл `local` на Диск: нет — resumable-сессия и потоковый `PUT`; уже есть — его id и ссылка (повтор очереди
        не создаёт второго файла). Нет локального файла — `FileNotFoundError` наружу (до запроса)."""
        if not self.configured:
            raise DriveError("drive not connected")
        self._root = None
        f = await asyncio.to_thread(open, local, "rb")
        try:
            return await self._retry_gone(self._upload, path, mime, f)
        finally:
            f.close()

    async def _upload(self, path: str, mime: str, f) -> dict:
        parent, name, hit = await self._locate(path)
        size = os.fstat(f.fileno()).st_size
        if hit is not None:
            return {"ok": True, "id": hit[0], "url": hit[1]}
        status, _, headers = await self._req(
            "POST", f"{self.api}/upload/drive/v3/files", "put_file",
            params={"uploadType": "resumable", "fields": "id,webViewLink"},
            json_body={"name": name, "parents": [parent], "mimeType": mime},
            headers={"X-Upload-Content-Type": mime, "X-Upload-Content-Length": str(size)})
        _ok("put_file", status)
        session_url = headers.get("Location") or headers.get("location")
        if not session_url:
            raise DriveError("put_file: no session")

        def body():
            f.seek(0)

            async def chunks():
                while chunk := await asyncio.to_thread(f.read, CHUNK):
                    yield chunk
            return chunks()

        status, data, _ = await self._req("PUT", session_url, "put_file", data_factory=body,
                                          headers={"Content-Type": mime, "Content-Length": str(size)},
                                          timeout=LONG_TIMEOUT)
        _ok("put_file", status)
        hit = (str(data["id"]), str(data.get("webViewLink") or ""))
        self._ids[path] = hit
        return {"ok": True, "id": hit[0], "url": hit[1]}

    async def _trash(self, path: str) -> dict:
        # Предохранитель LOG-46: файлы дней бот в корзину не кладёт. Если когда-нибудь начнёт — `day_state` примет
        # это за удаление человеком (`trashed`), и день сотрётся; такой файл сначала снять с учёта (`forget_day`).
        _, _, hit = await self._locate(path)
        if hit is None:
            return {"ok": True, "found": False}
        status, _, _ = await self._req("PATCH", f"{self.api}/drive/v3/files/{quote(hit[0], safe='')}", "trash",
                                       params={"fields": "id"}, json_body={"trashed": True})
        self._ids.pop(path, None)
        if status == 404:  # уже удалён
            return {"ok": True, "found": False}
        _ok("trash", status)
        return {"ok": True, "found": True}

    async def _grant(self, email: str, note: str) -> dict:
        """Доступ «только просмотр» к папке «Vetka» одному адресу (LOG-38): `type=user`, `role=reader`. Сначала без
        письма Google; 400 `invalidSharingRequest` (адрес без аккаунта Google) — повтор с письмом Google и коротким
        `note`. → `{"id": permission_id, "notify": 0|1}`. Другой отказ 4xx — `GrantRefused` (этот адрес, остальные
        продолжаются); 5xx и сеть — `DriveError` (повтор позже)."""
        enc = quote(await self._root_id(), safe="")
        url = f"{self.api}/drive/v3/files/{enc}/permissions"
        body = {"type": "user", "role": "reader", "emailAddress": email}
        status, data, _ = await self._req("POST", url, "grant", json_body=body,
                                          params={"sendNotificationEmail": "false", "fields": "id"})
        notify = 0
        if status == 400 and _reason(data) == "invalidSharingRequest":
            notify = 1
            status, data, _ = await self._req("POST", url, "grant", json_body=body, params={
                "sendNotificationEmail": "true", "emailMessage": note, "fields": "id"})
        if status == 404:
            raise _NotFound("grant: HTTP 404")
        if 400 <= status < 500:
            raise GrantRefused(f"grant: HTTP {status}")
        _ok("grant", status)
        return {"ok": True, "id": str(data.get("id") or ""), "notify": notify}

    async def _ungrant(self, email: str, permission_id: str = "") -> dict:
        """Отзыв доступа адреса к папке «Vetka». Есть id — `DELETE permissions/{id}`. Нет (ответ на выдачу потерян,
        выдача могла дойти до Google) — список `permissions` папки постранично и `DELETE` каждой `type=user` с этим
        адресом (без регистра). 404 — доступа уже нет (или папку пересоздали): успех. Другой ответ и сеть —
        `DriveError` (повтор позже). → `{"ok", "removed": сколько удалено}`."""
        enc = quote(await self._root_id(), safe="")
        base = f"{self.api}/drive/v3/files/{enc}/permissions"
        ids = [permission_id] if permission_id else []
        if not ids:
            want, token = email.strip().lower(), ""
            while True:
                params = {"fields": "nextPageToken,permissions(id,emailAddress,type,role)", "pageSize": "100"}
                if token:
                    params["pageToken"] = token
                status, data, _ = await self._req("GET", base, "ungrant", params=params)
                if status == 404:
                    return {"ok": True, "removed": 0}
                if not 200 <= status < 300:
                    raise DriveError(f"ungrant: HTTP {status}")
                ids += [str(p.get("id")) for p in data.get("permissions") or [] if isinstance(p, dict)
                        and p.get("type") == "user" and str(p.get("emailAddress") or "").lower() == want and p.get("id")]
                token = str(data.get("nextPageToken") or "")
                if not token:
                    break
        removed = 0
        for pid in ids:
            status, _, _ = await self._req("DELETE", f"{base}/{quote(pid, safe='')}", "ungrant")
            if status == 404:
                continue
            if not 200 <= status < 300:
                raise DriveError(f"ungrant: HTTP {status}")
            removed += 1
        return {"ok": True, "removed": removed}


def _reason(data: dict) -> str:
    """Причина отказа Drive из тела ошибки (`error.errors[0].reason` или `error.status`)."""
    err = data.get("error") if isinstance(data, dict) else None
    if not isinstance(err, dict):
        return ""
    errors = err.get("errors")
    if isinstance(errors, list) and errors and isinstance(errors[0], dict):
        return str(errors[0].get("reason") or "")
    return str(err.get("status") or "")


class GrantRefused(DriveError):
    """Google отказал выдать доступ этому адресу (4xx кроме 401/404): повтор не поможет."""


class Keepalive:
    """LOG-38: refresh-токены держатся живыми — раз в `KEEPALIVE_EVERY` каждый подключённый Диск обменивает refresh на
    access (`Tokens.access(force=True)`). `invalid_grant` отключает Диск штатно (`Tokens.lose`: человек получит
    просьбу подключить заново). Работает и при общем стопе; сообщений людям сам не пишет, в журнал — счётчики."""

    def __init__(self, control, tokens: Tokens):
        self.control = control
        self.tokens = tokens

    async def step(self) -> tuple[int, int]:
        ok = failed = 0
        for uid in self.control.drive_connected():
            try:
                await self.tokens.access(uid, force=True)
                ok += 1
            except DriveLost:
                failed += 1
            except Exception as e:
                failed += 1
                log.warning("drive: keepalive: %s", type(e).__name__)
        log.info("drive: keepalive ok=%s failed=%s", ok, failed)
        return ok, failed

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("drive_keepalive", self.step, KEEPALIVE_EVERY, first_delay=3600.0, label="drive keepalive")
