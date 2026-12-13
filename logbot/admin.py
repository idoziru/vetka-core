"""Веб-админка (LOG-26 этап 8; с LOG-38 — несколько админов): отдельное aiohttp-приложение в процессе бота на
`127.0.0.1:ADMIN_PORT`.

LOG-38. Вход — только админам из `control.admins` (первый — владелец, его засевает `main`): после проверки подписи
Telegram id ищется через `control.admin_by_tg`; в cookie — номер админа и метка `mac("admin:<номер>:<tg>")`, поэтому
снятие админа или смена его Telegram гасят сессию (`Session.check` → None). Новые разделы: `/heirs` — дела передачи
близким и уведомления (только GET: передача автоматическая, подтверждать нечего; дневник не показывается), `/admins`
— список, добавление, снятие (последнего активного снять нельзя) и почта админа, `/journal` — журнал
`journal.Journal` (последние `JOURNAL_ROWS` строк, `?verify=1` — проверка цепочки). В журнал пишутся вход и отказ во
входе, выход, каждое изменяющее POST-действие и просмотр раздела (не чаще `VIEW_EVERY` на раздел за сессию). Лента
`/` показывает уведомления `admin_notices` и плашки «у админа №1 нет почты» и «почта не настроена». Ниже «владелец» —
любой админ, если не сказано иное.

Сеть. `main.run` поднимает его вторым `web.start` на 127.0.0.1 (хост зашит, не `cfg.host`), с выключенным
`access_log` aiohttp. Caddy проксирует только основное приложение на 8787, где маршрутов админки нет; наружу админку
выводит Cloudflare Tunnel (`deploy/cloudflared-admin.service`) на `ADMIN_HOST` (admin.dimafilatov.ru).

Вход — только владелец, через Telegram Login Widget: страница `/login` открывает окно Telegram (`Telegram.Login.auth`)
и отправляет подписанные поля `POST /login` в JSON — `hash` и id не попадают в URL, журналы и историю браузера.
`loginwidget.check_login` проверяет подпись (секрет SHA256(токен бота)) и срок 10 минут, затем id сверяется с
`control.owner_uid()`. Сессия — подписанная HMAC-SHA256 cookie `__Host-vetka_admin` (`Secure; HttpOnly;
SameSite=Strict; Path=/`, 12 часов) без uid: в ней только время, случайный `n` и метка владельца (HMAC от его id —
смена владельца гасит сессию). Ключ — `ADMIN_SESSION_KEY` или файл `LOG_DATA_DIR/admin.key` (0600, `metrics.file_key`).

Каждый запрос: `Host` — `ADMIN_HOST` или 127.0.0.1/localhost; без сессии GET уводит на `/login`, POST — 403.
Изменения — только POST: `Origin` (или `Referer`) того же адреса и CSRF-токен формы (HMAC от `n` сессии). GET ничего
не меняет. Заголовки: CSP с nonce (скрипты — только свои с nonce и telegram.org), `frame-ancestors 'none'`,
`Referrer-Policy: same-origin` (с `no-referrer` браузер шлёт `Origin: null` и в своих формах), `Cache-Control:
no-store`. Журнал: `admin: метод путь статус` — путь без query, без ников, слов, текстов и id.

Разделы: лента уведомлений `/` (заявки, просьбы продлить, хранитель, ошибки циклов — без отправок в Telegram), люди
`/people` (ник или слово, шаг, допуск, ящик, Диск, состояние лимита без сумм; с этапа 10 — «Удаление: до <дата>» у
того, кто попросил удалить данные, без кнопок: отменяет только сам человек), приглашения и заявки `/access` (те же
`access.Desk.invite/uninvite/approve/decline/extend`, что команды владельца в боте), настройки и общий стоп `/settings`
(лимит гостя и пул — `limits.guest_month/pool_month`, потолок владельца только для чтения; стоп — только явным POST со
словом подтверждения; снятие стопа открывает ящики готовых гостей и ставит им кнопку меню), расход `/spend` (суммы —
только агрегатом при трёх гостях с тратой и больше), здоровье `/health-view`, метрики LOG-33 `/metrics` и
`/metrics.csv` (`reports.py`), рассылка `/broadcast` (предпросмотр → одноразовый токен → отправка; журнал
`control.broadcasts` без текста и id). LOG-26 этап 12 — отзывы `/feedback`: вопрос гостям тем же порядком
(предпросмотр с текстом, как его увидит гость, и сроком приёма → одноразовое подтверждение → `feedback.send_questions`
через тот же клиент рассылки). Подпись токена включает вид формы, поэтому токен рассылки к отзыву не подходит, и
наоборот. При общем стопе запрос не создаётся. Адресатов меньше `reports.K_MIN` — предупреждение, что ответ можно
сопоставить с человеком. Ответы — только текст и день из `Control.feedback_answers` (без ника, id и порядка ответов),
у ожидающих удаления скрыты; «Удалить запрос» (`/feedback/remove`) стирает вопрос со всеми ответами.

Повторное нажатие. На каждой странице общий скрипт `BUSY_SCRIPT`: на время отправки кнопка формы выключена и
подписана «Идёт…», вторая отправка той же формы отменяется; без ответа за минуту кнопка возвращается с пометкой
проверить результат перед повтором. Кнопка входа выключена до ответа, но не дольше 20 с; отказ (403), сбой сервера
или туннеля и отсутствие ответа показываются разными текстами. На сервере продление и рассылка — одноразовые формы (`Admin._once`): повтор того же POST не продлевает и не
шлёт второй раз, а показывает итог первого (с этапа 12 так же — запрос отзыва). Остальные действия повтор переносят сами (приглашение, решение по заявке,
лимиты, стоп — повтор даёт тот же итог).

Изоляция: админка получает реестр ящиков только ради здоровья (`owner.health/status`, число ящиков и сумма очередей
гостей через `Box.health`) и потолка владельца (`owner.budget`); содержимое дневников она не читает. Рассылка
пишет через `box.broadcast_client` (LOG-26 этап 11): ограничитель пропускает только допущенных гостей из
`control.db`, сырого клиента Telegram у админки нет.

Тексты страниц — в закрытом `behavior/admin.json` (LOG-26 этап 11), здесь только разметка и логика.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from collections import Counter
from html import escape
from typing import Awaitable, Callable

from aiohttp import web

from . import behavior
from . import box as box_mod
from . import budget as budget_mod
from . import erase as erase_mod
from . import heirs as heirs_mod
from . import limits as limits_mod
from . import feedback as feedback_mod
from . import journal as journal_mod
from . import metrics, reports
from .control import EMAIL_MAX, EMAIL_RE, norm_nick
from .loginwidget import check_login
from .telegram import TelegramBlocked, TelegramDeactivated, TelegramError

log = logging.getLogger(__name__)
_T = behavior.data("admin.json")  # LOG-26 этап 11: тексты админки — в закрытом behavior/

COOKIE = "__Host-vetka_admin"
SESSION_TTL = 12 * 3600
BROADCAST_TTL = 600  # с: срок токена подтверждения рассылки
BROADCAST_MAX = 4096  # знаков: предел сообщения Telegram
BROADCAST_PAUSE = 0.1  # с между сообщениями рассылки
PENDING_MAX = 20  # неподтверждённых рассылок в памяти
ONCE_TTL = SESSION_TTL  # с: сколько помним итог одноразовой формы (продление, рассылка) против повторного POST
ONCE_MAX = 200  # итогов одноразовых форм в памяти
STALE_BROADCAST = _T["STALE_BROADCAST"]
STOP_OFF_WORD = _T["STOP_OFF_WORD"]
STOP_ON_WORD = _T["STOP_ON_WORD"]
# ключи состояния запроса: web.RequestKey в aiohttp ≥ 3.12 (без предупреждения), строка — в старых
_KEY = getattr(web, "RequestKey", None)
NONCE, SID, FORM, WHO = ((_KEY(name, object) if _KEY else name)
                         for name in ("admin_nonce", "admin_n", "admin_form", "admin_id"))
VIEW_EVERY = 600.0  # с: просмотр раздела пишется в журнал раз в 10 минут за сессию
# раздел → объект записи `view` в журнале (`journal.OBJ`: только строчные буквы и `_`)
SECTIONS = {"/": "feed", "/people": "people", "/access": "access", "/settings": "settings", "/spend": "spend",
            "/health-view": "health", "/metrics": "metrics", "/metrics.csv": "metrics_csv", "/broadcast": "broadcast",
            "/feedback": "feedback", "/heirs": "heirs", "/admins": "admins", "/journal": "journal"}
JOURNAL_ROWS = 200
LOCAL = re.compile(r"(127\.0\.0\.1|localhost)(:\d{1,5})?")
LIMIT_LABEL = _T["LIMIT_LABEL"]  # ключи: ok, warn, blocked, pool
STEP_LABEL = _T["STEP_LABEL"]  # ключи — шаги онбординга `control.people.step`
APP_LABEL = _T["APP_LABEL"]  # ключи — статусы заявки
NAV = _T["NAV"]  # (адрес раздела, подпись)
STYLE = """
body{font:15px/1.45 system-ui,sans-serif;margin:0 auto;max-width:960px;padding:16px;color:#1d1d1f}
nav a{margin-right:12px}nav form{display:inline}table{border-collapse:collapse;margin:8px 0}
td,th{border-bottom:1px solid #ddd;padding:4px 10px 4px 0;text-align:left;vertical-align:top}
.note{background:#f3f6ff;border-left:3px solid #4a6cf7;padding:8px 12px;white-space:pre-wrap}
.warn{background:#fff6e5;border-left:3px solid #e0a000;padding:8px 12px}
svg.bars text{font:12px system-ui,sans-serif;fill:#1d1d1f}svg.bars rect{fill:#4a6cf7}
input[type=text],textarea{width:100%;max-width:520px;box-sizing:border-box}form.inline{display:inline}
"""
# Общий скрипт каждой страницы: на время отправки формы кнопка выключена и подписана «Идёт…», повторная отправка
# той же формы (двойной клик) отменяется; итог («готово» или ошибка) приходит новой страницей с уведомлением.
# Нет ответа за `BUSY_TIMEOUT_MS` (завис туннель или сервер, владелец остановил загрузку) — кнопка возвращается
# с пометкой проверить результат перед повтором. Повтор безопасен: продление и рассылка — одноразовые формы
# (`Admin._once`), остальные действия при повторе дают тот же итог. `pageshow` возвращает кнопки, если браузер
# показал страницу из кэша «Назад».
BUSY_TIMEOUT_MS = 60000
BUSY_NO_ANSWER = _T["BUSY_NO_ANSWER"]


def _js(text: str) -> str:
    """Текст из `behavior/` как строковый литерал JS в одинарных кавычках внутри `<script>`."""
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'").replace("<", "\\x3c").replace("\n", "\\n") + "'"


BUSY_SCRIPT = (
    "function vtFree(f,t){clearTimeout(f.vtTimer);delete f.dataset.busy;var b=f.querySelector('button[type=submit]');"
    "if(b){b.disabled=false;if(b.dataset.label){b.textContent=b.dataset.label;}}var m=f.querySelector('.busy-note');"
    "if(t){if(!m){m=document.createElement('p');m.className='warn busy-note';f.appendChild(m);}m.textContent=t;}"
    "else if(m){m.remove();}}"
    "document.addEventListener('submit',function(ev){var f=ev.target;if(f.dataset.busy){ev.preventDefault();return;}"
    "f.dataset.busy='1';var b=f.querySelector('button[type=submit]');if(b){b.dataset.label=b.textContent;"
    f"b.textContent={_js(_T['BUSY_LABEL'])};b.disabled=true;}}"
    f"f.vtTimer=setTimeout(function(){{vtFree(f,{json.dumps(BUSY_NO_ANSWER, ensure_ascii=False)});}},{BUSY_TIMEOUT_MS});}});"
    "window.addEventListener('pageshow',function(){document.querySelectorAll('form[data-busy]').forEach(function(f){"
    "vtFree(f,'');});});")
# Вход ждёт ответа сервера не дольше `LOGIN_TIMEOUT_MS`: дальше запрос отменяется и показывается «нет ответа».
LOGIN_TIMEOUT_MS = 20000


async def load_key(cfg) -> bytes:
    """`ADMIN_SESSION_KEY` или ключ из `admin.key` (создаётся один раз, 0600; файловый I/O — в потоке)."""
    key = cfg.admin_session_key.strip() or await asyncio.to_thread(metrics.file_key, cfg.admin_key_path)
    return key.encode()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Session:
    """Подписанная cookie сессии и CSRF-токен. Telegram id в cookie нет: только `iat`, `exp`, `n`, номер админа `a`
    и метка `HMAC("admin:<номер>:<Telegram id>")` (LOG-38)."""

    def __init__(self, key: bytes, clock: Callable[[], float] = time.time):
        if not key:
            raise ValueError("empty admin key")
        self._key = key
        self.clock = clock

    def _mac(self, data: bytes) -> str:
        return _b64(hmac.new(self._key, data, hashlib.sha256).digest())

    def _admin_tag(self, admin_id: int, tg_id: int) -> str:
        return self._mac(f"admin:{admin_id}:{tg_id}".encode())[:22]

    def issue(self, admin_id: int, tg_id: int) -> str:
        now = int(self.clock())
        body = _b64(json.dumps({"iat": now, "exp": now + SESSION_TTL, "n": secrets.token_urlsafe(16), "a": admin_id,
                                "o": self._admin_tag(admin_id, tg_id)}, separators=(",", ":")).encode())
        return body + "." + self._mac(b"session:" + body.encode())

    def check(self, value: str | None, admin_get: Callable[[int], dict | None]) -> tuple[str, int] | None:
        """→ (`n`, номер админа) живой сессии действующего админа; подделка, просрочка, снятый админ или другой
        Telegram id у номера — None. `admin_get` — `control.admin_get`: проверка на каждом запросе."""
        try:
            if not value:
                return None
            body, _, sig = value.partition(".")
            if not hmac.compare_digest(sig.encode(), self._mac(b"session:" + body.encode()).encode()):
                return None
            data = json.loads(_unb64(body))
            if not (isinstance(data, dict) and isinstance(data.get("exp"), int) and self.clock() < data["exp"]):
                return None
            a = data.get("a")
            row = admin_get(a) if type(a) is int else None
            if row is None or row.get("removed_at") is not None:
                return None
            if not hmac.compare_digest(str(data.get("o", "")).encode(), self._admin_tag(a, row["tg_id"]).encode()):
                return None
            n = data.get("n")
            return (n, a) if isinstance(n, str) and n else None
        except Exception:
            return None

    def csrf(self, n: str) -> str:
        return self._mac(b"csrf:" + n.encode())

    def sign(self, label: bytes) -> str:
        return self._mac(b"bc:" + label)


def _pool_state(spent: float, cap: float) -> str:
    if spent >= cap:
        return "blocked"
    return "warn" if spent >= limits_mod.WARN_SHARE * cap else "ok"


class Admin:
    """Приложение админки на общих объектах процесса: реестр ящиков (`box.Registry`) и его `Shared`."""

    def __init__(self, registry, token: str, host: str, key: bytes, keeper_configured: bool = False,
                 clock: Callable[[], float] = time.time, pause: float = BROADCAST_PAUSE, notify=None):
        self.registry = registry
        self.shared = registry.shared
        self.control = self.shared.control
        self.desk = self.shared.access
        self.limits = self.shared.limits or limits_mod.Limits(self.control)
        self.tg = box_mod.broadcast_client(self.shared)  # этап 11: только допущенным гостям, не сырой клиент
        self.token = token
        self.host = host
        self.session = Session(key, clock)
        self.keeper_configured = keeper_configured
        self.clock = clock
        self.pause = pause
        self.bot_id = token.split(":", 1)[0] if token.split(":", 1)[0].isdigit() else ""
        self._pending: dict[str, dict] = {}  # токен рассылки → срок, подпись текста, адресаты
        self._done: dict[str, tuple[float, asyncio.Future]] = {}  # ключ одноразовой формы → срок, итог действия
        # LOG-38: журнал действий (только дописывание) и уведомления о передаче (псевдонимы, статусы писем)
        self.journal = journal_mod.Journal(self.control.conn, clock)
        self.notify = notify  # heirs.Notify; без него псевдонимов нет («—»)
        self._viewed: dict[tuple[str, str], float] = {}  # (n сессии, раздел) → когда записан просмотр

    # --- приложение и защита -----------------------------------------------------------------------------------
    def app(self) -> web.Application:
        app = web.Application(middlewares=[self._journal, self._guard], client_max_size=64 * 1024)
        r = app.router
        r.add_get("/login", self.login_page)
        r.add_post("/login", self.login)
        r.add_post("/logout", self.logout)
        r.add_get("/", self.feed)
        r.add_get("/people", self.people)
        r.add_post("/people/extend", self.extend)
        r.add_get("/access", self.access_page)
        for action in ("invite", "uninvite", "approve", "decline"):
            r.add_post(f"/access/{action}", self.access_action)
        r.add_get("/settings", self.settings_page)
        r.add_post("/settings", self.settings_save)
        r.add_post("/stop", self.stop)
        r.add_get("/spend", self.spend)
        r.add_get("/health-view", self.health_view)
        r.add_get("/metrics", self.metrics_page)
        r.add_get("/metrics.csv", self.metrics_csv)
        r.add_get("/broadcast", self.broadcast_page)
        r.add_post("/broadcast/preview", self.broadcast_preview)
        r.add_post("/broadcast/send", self.broadcast_send)
        r.add_get("/feedback", self.feedback_page)
        r.add_post("/feedback/preview", self.feedback_preview)
        r.add_post("/feedback/send", self.feedback_send)
        r.add_post("/feedback/remove", self.feedback_remove)
        r.add_get("/heirs", self.heirs_page)
        r.add_get("/admins", self.admins_page)
        r.add_post("/admins/add", self.admins_add)
        r.add_post("/admins/remove", self.admins_remove)
        r.add_post("/admins/email", self.admins_email)
        r.add_get("/journal", self.journal_page)
        return app

    @web.middleware
    async def _journal(self, request: web.Request, handler):
        status = 500
        try:
            resp = await handler(request)
            status = resp.status
            return resp
        finally:
            log.info("admin: %s %s %s", request.method, request.path, status)

    def _host_ok(self, host: str) -> bool:
        return host == self.host or bool(LOCAL.fullmatch(host or ""))

    def _origin_ok(self, request: web.Request) -> bool:
        origin = request.headers.get("Origin")
        if origin is None:
            ref = request.headers.get("Referer", "")
            origin = "/".join(ref.split("/")[:3]) if ref.count("/") >= 2 else None
        allowed = {f"https://{self.host}"}
        if LOCAL.fullmatch(request.host or ""):
            allowed.add(f"http://{request.host}")
        return origin in allowed

    @web.middleware
    async def _guard(self, request: web.Request, handler):
        request[NONCE] = secrets.token_urlsafe(16)
        try:
            resp = await self._checked(request, handler)
        except web.HTTPException as e:
            resp = web.Response(status=e.status, text=e.reason, headers={"Location": e.location}
                                if isinstance(e, web.HTTPRedirection) else None)
        return self._headers(request, resp)

    async def _checked(self, request: web.Request, handler):
        if not self._host_ok(request.host):
            return web.Response(status=421, text="Wrong host")
        if request.method == "POST" and not self._origin_ok(request):
            return web.Response(status=403, text="Forbidden")
        if request.path == "/login":
            return await handler(request)
        got = self.session.check(request.cookies.get(COOKIE), self.control.admin_get)
        if got is None:
            if request.method in ("GET", "HEAD"):
                raise web.HTTPFound("/login")
            return web.Response(status=403, text="Forbidden")
        n, request[WHO] = got
        request[SID] = n
        if request.method == "POST":
            form = await request.post()
            if not hmac.compare_digest(str(form.get("csrf", "")).encode(), self.session.csrf(n).encode()):
                return web.Response(status=403, text="Forbidden")
            request[FORM] = form
        else:
            self._view(request)
        return await handler(request)

    # --- журнал действий (LOG-38) ----------------------------------------------------------------------------------
    def _log(self, request, action: str, obj: str = "") -> None:
        """Запись журнала от имени вошедшего админа (`admin:<номер>`)."""
        self.journal.append(f"admin:{request[WHO]}", action, obj)

    def _view(self, request) -> None:
        """Просмотр раздела — не чаще раза в `VIEW_EVERY` на раздел за сессию: обновления страницы журнал не растят."""
        section = SECTIONS.get(request.path)
        if section is None:
            return
        now = self.clock()
        self._viewed = {k: t for k, t in self._viewed.items() if now - t < VIEW_EVERY}
        key = (request[SID], section)
        if key not in self._viewed:
            self._viewed[key] = now
            self._log(request, "view", section)

    @staticmethod
    def _headers(request: web.Request, resp: web.StreamResponse) -> web.StreamResponse:
        nonce = request.get(NONCE, "")
        resp.headers["Content-Security-Policy"] = (
            f"default-src 'self'; script-src 'nonce-{nonce}' https://telegram.org; style-src 'nonce-{nonce}'; "
            "img-src 'self' data:; connect-src 'self'; frame-src https://oauth.telegram.org; "
            "frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        return resp

    # --- вёрстка ---------------------------------------------------------------------------------------------------
    def _csrf_field(self, request) -> str:
        return f'<input type="hidden" name="csrf" value="{escape(self.session.csrf(request[SID]))}">'

    def _form(self, request, action: str, inner: str, button: str, cls: str = "") -> str:
        return (f'<form method="post" action="{escape(action)}"{f" class={cls!r}" if cls else ""}>'
                f'{self._csrf_field(request)}{inner}<button type="submit">{escape(button)}</button></form>')

    def _page(self, request, title: str, body: str, notice: str = "", status: int = 200) -> web.Response:
        nonce = request[NONCE]
        nav = "".join(f'<a href="{href}">{escape(name)}</a>' for href, name in NAV)
        if SID in request:
            nav += self._form(request, "/logout", "", _T["LOGOUT"])
        stop = f'<p class="warn">{_T["STOP_BANNER"]}</p>' if self.control.stopped() else ""
        note = f'<div class="note">{escape(notice)}</div>' if notice else ""
        html = (f'<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" '
                f'content="width=device-width,initial-scale=1"><title>{escape(title)} — vetka</title>'
                f'<style nonce="{nonce}">{STYLE}</style></head><body><nav>{nav}</nav><h1>{escape(title)}</h1>'
                f'{stop}{note}{body}<script nonce="{nonce}">{BUSY_SCRIPT}</script></body></html>')
        return web.Response(text=html, content_type="text/html", status=status)

    @staticmethod
    def _table(head: tuple[str, ...], rows: list[list[str]]) -> str:
        """Ячейки `rows` уже экранированы вызывающим."""
        th = "".join(f"<th>{escape(h)}</th>" for h in head)
        return f"<table><tr>{th}</tr>" + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>"
                                                 for r in rows) + "</table>"

    async def _once(self, key: str, run: Callable[[], Awaitable[str]]) -> str:
        """Одноразовая форма: первый POST с ключом выполняет `run`, повтор того же POST (двойной клик, повторная
        отправка браузером, параллельный запрос) действие не повторяет и получает итог первого — тот же текст."""
        now = self.clock()
        self._done = {k: v for k, v in self._done.items() if v[0] > now}
        if key in self._done:
            return await asyncio.shield(self._done[key][1])
        while len(self._done) >= ONCE_MAX:
            self._done.pop(next(iter(self._done)))
        fut = asyncio.get_running_loop().create_future()
        self._done[key] = (now + ONCE_TTL, fut)
        try:
            out = await run()
        except BaseException:
            self._done.pop(key, None)  # действие сорвалось: повтор вправе попробовать снова
            fut.set_result(_T["ONCE_FAILED"])
            raise
        fut.set_result(out)
        return out

    # --- вход -------------------------------------------------------------------------------------------------
    async def login_page(self, request: web.Request) -> web.Response:
        nonce = request[NONCE]
        # Кнопка выключена до ответа: второе окно авторизации не открывается. «Нет доступа» — только на 403 от
        # проверки подписи; 5xx и 52x туннеля — «сбой сервера», нет ответа за `LOGIN_TIMEOUT_MS` — запрос отменяется;
        # сбой сети и незагруженный виджет — тоже текстом, кнопка снова доступна.
        fail_a, _, fail_b = _T["LOGIN_SERVER_FAIL"].partition("{code}")
        script = ("var b=document.getElementById('tg'),e=document.getElementById('e');"
                  "function fail(t){e.textContent=t;b.disabled=false;}"
                  "b.addEventListener('click',function(){if(b.disabled){return;}b.disabled=true;"
                  f"e.textContent={_js(_T['LOGIN_PROGRESS'])};try{{"
                  f"Telegram.Login.auth({{bot_id:{json.dumps(self.bot_id)},request_access:false}},function(user){{"
                  f"if(!user){{fail({_js(_T['LOGIN_CANCELLED'])});return;}}"
                  "var c=new AbortController(),t=setTimeout(function(){c.abort();},"
                  f"{LOGIN_TIMEOUT_MS});"
                  "fetch('/login',{method:'POST',headers:{'Content-Type':'application/json'},"
                  "body:JSON.stringify(user),credentials:'same-origin',signal:c.signal}).then(function(r){"
                  f"clearTimeout(t);if(r.ok){{e.textContent={_js(_T['LOGIN_DONE'])};location.href='/';}}"
                  f"else if(r.status===403){{fail({_js(_T['LOGIN_DENIED'])});}}"
                  f"else{{fail({_js(fail_a)}+r.status+{_js(fail_b)});}}"
                  "}).catch(function(x){clearTimeout(t);fail(x&&x.name==='AbortError'?"
                  f"{_js(_T['LOGIN_TIMEOUT'])}:{_js(_T['LOGIN_OFFLINE'])});}});}});"
                  f"}}catch(x){{fail({_js(_T['LOGIN_WIDGET_FAIL'])});}}}});")
        body = (f'<p>{_T["LOGIN_INTRO"]}</p><button id="tg" type="button">{_T["LOGIN_BUTTON"]}'
                '</button><p id="e"></p><script src="https://telegram.org/js/telegram-widget.js?22" '
                f'nonce="{nonce}"></script><script nonce="{nonce}">{script}</script>')
        return self._page(request, _T["LOGIN_TITLE"], body)

    async def login(self, request: web.Request) -> web.Response:
        try:
            pairs = json.loads(await request.text(), object_pairs_hook=lambda p: p)
        except ValueError:
            pairs = None
        uid = check_login(pairs, self.token, self.clock()) if isinstance(pairs, list) else None
        row = self.control.admin_by_tg(uid) if uid is not None else None
        if row is None:
            log.info("admin: login %s", "bad_sig" if uid is None else "not_admin")
            self.journal.append("vetka", "login_denied")  # без id: чужой Telegram id в журнал не попадает
            return web.Response(status=403, text=_T["LOGIN_DENIED"])
        log.info("admin: login ok")
        self.journal.append(f"admin:{row['id']}", "login")
        resp = web.json_response({"ok": True})
        resp.set_cookie(COOKIE, self.session.issue(row["id"], uid), max_age=SESSION_TTL, path="/", secure=True,
                        httponly=True, samesite="Strict")
        return resp

    async def logout(self, request: web.Request) -> web.Response:
        self._log(request, "logout")
        resp = web.Response(status=303, headers={"Location": "/login"})
        resp.set_cookie(COOKIE, "", max_age=0, path="/", secure=True, httponly=True, samesite="Strict")
        return resp

    # --- лента ---------------------------------------------------------------------------------------------------
    def _snapshot(self) -> list[dict]:
        return self.shared.dispatcher.snapshot() if hasattr(self.shared.dispatcher, "snapshot") else []

    def _keeper_line(self) -> str:
        if not self.keeper_configured:
            return _T["KEEPER_OFF"]
        if not heirs_mod.keeper_on(self.control):
            return _T["KEEPER_NOT_MIGRATED"]
        return heirs_mod.keeper_note(self.control, self.clock()) or _T["KEEPER_OK"]

    async def feed(self, request: web.Request) -> web.Response:
        pending = self.control.pending_applications()
        asks = self.control.open_asks()
        errors = [lp for lp in self._snapshot() if lp["errors"]]
        items = [_T["FEED_APPS"].format(n=len(pending)) + (": " + ", ".join(escape(a.word) for a in pending)
                                                          if pending else "")
                 + f' — <a href="/access">{_T["FEED_APPS_LINK"]}</a>',
                 _T["FEED_ASKS"].format(n=len(asks)) + (": " + ", ".join(escape(w) for w in asks) if asks else "")
                 + f' — <a href="/people">{_T["FEED_ASKS_LINK"]}</a>',
                 _T["FEED_KEEPER"].format(line=escape(self._keeper_line())),
                 _T["FEED_ERRORS"].format(errors=_T["FEED_NO_ERRORS"] if not errors else "; ".join(
                     _T["FEED_ERROR"].format(label=escape(lp["label"]), name=escape(lp["name"]), errors=lp["errors"],
                                             last=escape(lp["last_error"])) for lp in errors))]
        last = self.control.broadcasts(1)
        if last:
            b = last[0]
            items.append(_T["FEED_LAST_BROADCAST"].format(recipients=b["recipients"], sent=b["sent"],
                                                          blocked=b["blocked"], failed=b["failed"]))
        body = self._mail_banners() + "<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>"
        notices = self.control.notices()
        body += f'<h2>{_T["FEED_NOTICES_H"]}</h2>'
        if not notices:
            body += f'<p>{_T["FEED_NOTICES_NONE"]}</p>'
        for n in notices:
            head = _T["FEED_NOTICE"].format(date=self._stamp(n["at"]), case=n["case_id"] if n["case_id"] else "—")
            body += f'<p><b>{escape(head)}</b></p><div class="note">{escape(n["body"])}</div>'
        return self._page(request, _T["FEED_TITLE"], body)

    def _mail_banners(self) -> str:
        """LOG-38: у админа №1 нет почты; почта (Resend) не настроена."""
        out = ""
        first = self.control.admins()
        if first and not first[0]["email"]:
            out += f'<p class="warn">{_T["ADMIN_NO_EMAIL"]}</p>'
        if self.notify is not None and not self.notify.queue.configured:
            out += f'<p class="warn">{_T["MAIL_NOT_CONFIGURED"]}</p>'
        return out

    @staticmethod
    def _stamp(ts) -> str:
        return time.strftime("%d.%m.%Y %H:%M", time.gmtime(ts)) if ts else "—"

    # --- люди ----------------------------------------------------------------------------------------------------
    def _people_body(self, request) -> str:
        rows = []
        for p in self.control.admin_people(self.limits.view):
            action = ""
            if p["ready"]:
                action = self._form(request, "/people/extend",
                                    f'<input type="hidden" name="who" value="{escape(p["label"])}">'
                                    f'<input type="hidden" name="once" value="{secrets.token_urlsafe(16)}">',
                                    _T["EXTEND_BUTTON"], "inline")
            step = STEP_LABEL.get(p["step"], _T["STEP_NOT_STARTED"] if p["via"] == "nick" else "—")
            rows.append([escape(p["label"]), _T["VIA_NICK"] if p["via"] == "nick" else _T["VIA_APPLICATION"],
                         escape(APP_LABEL.get(p["app"], "—")), escape(step), _T["YES"] if p["admitted"] else _T["NO"],
                         _T["BOX_YES"] if p["box"] else _T["NO"], _T["DRIVE_YES"] if p["drive"] else _T["NO"],
                         escape(LIMIT_LABEL.get(p["limit"], "—")), self._erase_cell(p["erase_due"]), action])
        if not rows:
            return f'<p>{_T["PEOPLE_EMPTY"]}</p>'
        return self._table(_T["PEOPLE_HEAD"], rows) + f'<p>{_T["PEOPLE_NOTE"]}</p>'

    def _erase_cell(self, due) -> str:
        """Этап 10: человек попросил удалить данные — «до 20 декабря» (пояс владельца). Кнопок нет: отменяет только
        сам человек, ускорить нельзя."""
        if due is None:
            return "—"
        return escape(_T["ERASE_DUE"].format(date=erase_mod.day_text(due, self.shared.cfg.tz)))

    async def people(self, request: web.Request) -> web.Response:
        return self._page(request, _T["PEOPLE_TITLE"], self._people_body(request))

    async def extend(self, request: web.Request) -> web.Response:
        """Продление как `/extend` в боте, но одноразовой формой: у каждой кнопки «Продлить» свой токен `once`, повтор
        того же POST не даёт второго продления (+$20) и второго сообщения гостю, а показывает итог первого."""
        form = request[FORM]
        who, once = str(form.get("who", "")).strip(), str(form.get("once", ""))
        if not who:
            out = _T["EXTEND_NO_WHO"]
        elif not 16 <= len(once) <= 64:
            out = _T["EXTEND_STALE"]
        else:
            out = await self._once(f"extend:{once}:{who}", lambda: self.desk.extend(who, brief=True))
            log.info("admin: extend")
            self._log(request, "extend")
        return self._page(request, _T["PEOPLE_TITLE"], self._people_body(request), notice=out)

    # --- приглашения и заявки --------------------------------------------------------------------------------
    def _access_body(self, request) -> str:
        nick = f'<input type="text" name="arg" placeholder="{escape(_T["NICK_PLACEHOLDER"])}" required>'
        parts = [f'<h2>{_T["INVITE_H"]}</h2>', self._form(request, "/access/invite", nick, _T["INVITE_BUTTON"]),
                 f'<h2>{_T["UNINVITE_H"]}</h2>', self._form(request, "/access/uninvite", nick, _T["UNINVITE_BUTTON"]),
                 f'<h2>{_T["PENDING_H"]}</h2>']
        pending = self.control.pending_applications()
        if not pending:
            parts.append(f'<p>{_T["NO_APPLICATIONS"]}</p>')
        for a in pending:
            word = f'<input type="hidden" name="arg" value="{escape(a.word)}">'
            parts.append(f"<p><b>{escape(a.word)}</b> {escape(self.desk.gate._date(a.created_at))} "
                         + self._form(request, "/access/approve", word, _T["APPROVE_BUTTON"], "inline") + " "
                         + self._form(request, "/access/decline", word, _T["DECLINE_BUTTON"], "inline") + "</p>")
        return "".join(parts)

    async def access_page(self, request: web.Request) -> web.Response:
        return self._page(request, _T["ACCESS_TITLE"], self._access_body(request))

    async def access_action(self, request: web.Request) -> web.Response:
        action = request.path.rsplit("/", 1)[1]
        arg = str(request[FORM].get("arg", "")).strip()
        handler = {"invite": self.desk.invite, "uninvite": self.desk.uninvite, "approve": self.desk.approve,
                   "decline": self.desk.decline}[action]
        out = await handler(arg)
        log.info("admin: %s", action)
        self._log(request, action)
        return self._page(request, _T["ACCESS_TITLE"], self._access_body(request), notice=out)

    # --- настройки и общий стоп --------------------------------------------------------------------------------
    def _settings_body(self, request) -> str:
        g, p = self.limits.guest_month(), self.limits.pool_month()
        limits_form = self._form(request, "/settings", (
            f'<p>{_T["GUEST_LIMIT_FIELD"].format(lo=limits_mod.GUEST_RANGE[0], hi=limits_mod.GUEST_RANGE[1])}'
            f'<input type="text" name="guest" value="{g:g}" required></p>'
            f'<p>{_T["POOL_FIELD"].format(lo=limits_mod.POOL_RANGE[0], hi=limits_mod.POOL_RANGE[1])}'
            f'<input type="text" name="pool" value="{p:g}" required></p>'
            f'<p><label><input type="checkbox" name="confirm" value="yes">{_T["LIMITS_CONFIRM"]}</label></p>'),
            _T["SAVE_BUTTON"])
        if self.control.stopped():
            word, action = STOP_OFF_WORD, "off"
            text = _T["STOP_IS_ON"].format(state=f'<b>{_T["STOP_STATE_ON"]}</b>')
            button = _T["STOP_OFF_BUTTON"]
        else:
            word, action = STOP_ON_WORD, "on"
            text = _T["STOP_IS_OFF"].format(state=f'<b>{_T["STOP_STATE_OFF"]}</b>')
            button = _T["STOP_ON_BUTTON"]
        stop_form = self._form(request, "/stop", (
            f'<input type="hidden" name="action" value="{action}"><p>{_T["STOP_CONFIRM_FIELD"].format(word=escape(word))}'
            '<input type="text" name="confirm" autocomplete="off" required></p>'), button)
        return (f'<h2>{_T["LIMITS_H"]}</h2>' + limits_form
                + f'<h2>{_T["OWNER_CAP_H"]}</h2><p>{_T["OWNER_CAP"].format(cap=budget_mod.MONTHLY_CAP_USD)}</p>'
                + f'<h2>{_T["STOP_H"]}</h2><p>{text}</p>' + stop_form)

    async def settings_page(self, request: web.Request) -> web.Response:
        return self._page(request, _T["SETTINGS_TITLE"], self._settings_body(request))

    @staticmethod
    def _usd(raw, bounds: tuple[float, float]) -> float | None:
        try:
            value = float(str(raw).strip().replace(",", "."))
        except ValueError:
            return None
        return value if bounds[0] <= value <= bounds[1] else None

    async def settings_save(self, request: web.Request) -> web.Response:
        form = request[FORM]
        guest = self._usd(form.get("guest", ""), limits_mod.GUEST_RANGE)
        pool = self._usd(form.get("pool", ""), limits_mod.POOL_RANGE)
        if form.get("confirm") != "yes":
            notice = _T["NOT_CONFIRMED"]
        elif guest is None or pool is None:
            notice = _T["OUT_OF_RANGE"]
        else:
            for key, value in ((limits_mod.GUEST_KEY, guest), (limits_mod.POOL_KEY, pool)):
                if self.control.get_setting(key) != value:
                    self.control.set_setting(key, value)
                    log.info("admin: setting %s", key)
            self._log(request, "settings")
            notice = _T["SAVED"].format(guest=guest, pool=pool)
        return self._page(request, _T["SETTINGS_TITLE"], self._settings_body(request), notice=notice)

    async def stop(self, request: web.Request) -> web.Response:
        form = request[FORM]
        action = form.get("action")
        typed = str(form.get("confirm", "")).strip().lower()
        if action == "off" and typed == STOP_OFF_WORD and self.control.stopped():
            self.control.set_stop(False)
            log.info("admin: stop off")
            self._log(request, "stop_off")
            opened = self.registry.admit_ready()
            menus = await box_mod.set_guest_menus(self.shared, self.registry.boxes())
            notice = _T["STOP_OFF_DONE"].format(opened=opened, menus=menus)
        elif action == "on" and typed == STOP_ON_WORD and not self.control.stopped():
            self.control.set_stop(True)
            log.info("admin: stop on")
            self._log(request, "stop_on")
            notice = _T["STOP_ON_DONE"]
        else:
            notice = _T["STOP_UNCHANGED"]
        return self._page(request, _T["SETTINGS_TITLE"], self._settings_body(request), notice=notice)

    # --- расход --------------------------------------------------------------------------------------------------
    async def spend(self, request: web.Request) -> web.Response:
        month = self.limits.month()
        spent, cap = self.limits.pool_spent(), self.limits.pool_month()
        k = self.control.spenders(month)
        parts = [f'<p>{_T["SPEND_MONTH"].format(month=escape(month))}</p>',
                 f'<p>{_T["SPEND_POOL"].format(state=escape(LIMIT_LABEL[_pool_state(spent, cap)]))}</p>']
        if k >= reports.K_MIN:
            parts.append(f'<p>{_T["SPEND_SUM"].format(spent=spent, cap=cap, k=k)}</p>')
        else:
            parts.append(f'<p>{_T["SPEND_FEW"].format(few=reports.FEW)}</p>')
        states = Counter(self.limits.view(uid) for uid in self.control.ready_guests())
        parts.append(f'<h2>{_T["SPEND_STATES_H"]}</h2>' + self._table(
            _T["SPEND_STATES_HEAD"], [[escape(LIMIT_LABEL[s]), str(states[s])] for s in LIMIT_LABEL]))
        owner = self.registry.owner
        if owner is not None:
            b = owner.budget
            state = escape(LIMIT_LABEL[_pool_state(b.spent(), b.cap)])
            parts.append(f'<h2>{_T["OWNER_H"]}</h2><p>{_T["SPEND_OWNER"].format(state=state)}</p>')
        return self._page(request, _T["SPEND_TITLE"], "".join(parts))

    # --- здоровье ------------------------------------------------------------------------------------------------
    async def health_view(self, request: web.Request) -> web.Response:
        owner = self.registry.owner
        parts = []
        if owner is not None:
            h, st = owner.health(), owner.status()
            parts.append(f'<h2>{_T["OWNER_H"]}</h2>' + self._table(_T["HEALTH_HEAD"], [
                ["/health", escape(json.dumps(h, ensure_ascii=False))], [_T["HEALTH_QUEUE"], str(st.get("queue"))],
                [_T["HEALTH_STORAGE"], escape(str(st.get("bridge")))],
                [_T["HEALTH_SYNC"], escape(str(st.get("sync")))]]))
        guests = [b for b in self.registry.boxes() if not b.owner]
        queue = sum(b.health()["queue"] for b in guests)
        parts.append(f'<h2>{_T["GUESTS_H"]}</h2><p>{_T["HEALTH_GUESTS"].format(boxes=len(guests), queue=queue)}</p>')
        loops = [[escape(lp["label"]), escape(lp["name"]), str(lp["runs"]),
                  _T["LOOP_RUNNING"] if lp["running"] else _T["LOOP_WAITING"],
                  _T["LOOP_DUE"].format(seconds=lp["due_in"]), str(lp["errors"]), escape(lp["last_error"] or "—")]
                 for lp in self._snapshot()]
        parts.append(f'<h2>{_T["LOOPS_H"]}</h2>' + self._table(_T["LOOPS_HEAD"], loops))
        parts.append(f'<h2>{_T["KEEPER_H"]}</h2><p>{escape(self._keeper_line())}</p>')
        return self._page(request, _T["HEALTH_TITLE"], "".join(parts))

    # --- метрики --------------------------------------------------------------------------------------------------
    async def metrics_page(self, request: web.Request) -> web.Response:
        rep = reports.report(self.control.events())
        link = "" if rep["hidden"] else f'<p><a href="/metrics.csv">{_T["METRICS_CSV"]}</a>{_T["METRICS_CSV_NOTE"]}</p>'
        return self._page(request, _T["METRICS_TITLE"], link + reports.render(rep))

    async def metrics_csv(self, request: web.Request) -> web.Response:
        text = reports.csv_text(self.control.events())
        if text is None:
            return web.Response(text=_T["CSV_NONE"].format(few=reports.FEW), content_type="text/plain")
        return web.Response(body=text.encode(), content_type="text/csv", charset="utf-8",
                            headers={"Content-Disposition": 'attachment; filename="vetka-events.csv"'})

    # --- рассылка ------------------------------------------------------------------------------------------------
    def resolve_targets(self, target: str, names: str) -> tuple[list[int], list[str]]:
        """Адресаты рассылки → (uid готовых гостей, что не нашлось). Все — гости с пройденным онбордингом и
        согласием текущей версии; по списку — ник (`@ник` или просто ник) из `allow` или слово заявки. Владелец
        и недопущенные не адресаты."""
        ready = self.control.ready_guests()
        if target == "all":
            return ready, []
        uids, missing = [], []
        for item in re.split(r"[\s,;]+", names.strip()):
            if not item:
                continue
            nick = norm_nick(item) if item.startswith("@") or "t.me/" in item else None
            uid = self.control.uid_by_nick(nick) if nick else self.control.uid_by_word(item)
            if uid is None and nick is None and norm_nick(item):
                uid = self.control.uid_by_nick(norm_nick(item))
            if uid is None or uid not in ready:
                missing.append(item)
            elif uid not in uids:
                uids.append(uid)
        return uids, missing

    def _broadcast_body(self, request) -> str:
        inner = ('<p><textarea name="text" rows="6" maxlength="4096" required></textarea></p>'
                 f'<p><label><input type="radio" name="target" value="all" checked>{_T["BROADCAST_ALL"]}</label><br>'
                 f'<label><input type="radio" name="target" value="list">{_T["BROADCAST_LIST"]}</label>'
                 f'<input type="text" name="names" placeholder="{escape(_T["BROADCAST_NAMES_PLACEHOLDER"])}"></p>')
        rows = [[escape(time.strftime("%d.%m %H:%M", time.gmtime(b["at"]))),
                 _T["BROADCAST_TO_ALL"] if b["target"] == "all" else _T["BROADCAST_TO_LIST"],
                 str(b["recipients"]), str(b["sent"]), str(b["blocked"]), str(b["failed"])]
                for b in self.control.broadcasts()]
        journal = self._table(_T["BROADCAST_HEAD"], rows) if rows else f'<p>{_T["BROADCAST_NONE"]}</p>'
        return (f'<p>{_T["BROADCAST_INTRO"]}</p>'
                + self._form(request, "/broadcast/preview", inner, _T["PREVIEW_BUTTON"])
                + f'<h2>{_T["JOURNAL_H"]}</h2>' + journal)

    async def broadcast_page(self, request: web.Request) -> web.Response:
        return self._page(request, _T["BROADCAST_TITLE"], self._broadcast_body(request))

    def _bind(self, text: str, target: str, uids: list[int], kind: str = "broadcast") -> str:
        """Подпись подтверждения: вид формы (`broadcast` | `feedback`), текст и адресаты (этап 12: с видом —
        токен рассылки не подходит к запросу отзыва и наоборот)."""
        return self.session.sign(json.dumps([kind, text, target, uids], ensure_ascii=False).encode())

    def _remember(self, text: str, target: str, uids: list[int], kind: str) -> str:
        """Токен подтверждения в `_pending` (срок `BROADCAST_TTL`, не больше `PENDING_MAX` неподтверждённых)."""
        now = self.clock()
        self._pending = {t: p for t, p in self._pending.items() if p["exp"] > now}
        while len(self._pending) >= PENDING_MAX:
            self._pending.pop(next(iter(self._pending)))
        token = secrets.token_urlsafe(16)
        self._pending[token] = {"exp": now + BROADCAST_TTL, "sig": self._bind(text, target, uids, kind), "uids": uids,
                                "target": target}
        return token

    def _take(self, token: str, text: str, kind: str) -> dict | None:
        """Одноразовый токен: живой и подписан тем же видом формы, текстом и адресатами — иначе None."""
        pending = self._pending.pop(token, None)
        if pending is None or pending["exp"] <= self.clock() or not hmac.compare_digest(
                pending["sig"], self._bind(text, pending["target"], pending["uids"], kind)):
            return None
        return pending

    async def broadcast_preview(self, request: web.Request) -> web.Response:
        form = request[FORM]
        text = str(form.get("text", "")).strip()
        target = "list" if form.get("target") == "list" else "all"
        if not text or len(text) > BROADCAST_MAX:
            return self._page(request, _T["BROADCAST_TITLE"], self._broadcast_body(request),
                              notice=_T["BROADCAST_BAD_TEXT"].format(max=BROADCAST_MAX))
        uids, missing = self.resolve_targets(target, str(form.get("names", "")))
        token = self._remember(text, target, uids, "broadcast")
        body = [f'<p>{_T["BROADCAST_COUNT"].format(n=f"<b>{len(uids)}</b>")}</p>']
        if missing:
            body.append(f'<p>{_T["BROADCAST_MISSING"].format(names=", ".join(escape(m) for m in missing))}</p>')
        body.append(f'<h2>{_T["TEXT_H"]}</h2><div class="note">{escape(text)}</div>')
        if uids:
            body.append(self._form(request, "/broadcast/send", (
                f'<input type="hidden" name="token" value="{token}">'
                f'<input type="hidden" name="text" value="{escape(text)}">'), _T["BROADCAST_SEND"].format(n=len(uids))))
        body.append(f'<p><a href="/broadcast">{_T["CANCEL"]}</a></p>')
        return self._page(request, _T["BROADCAST_CONFIRM_TITLE"], "".join(body))

    async def broadcast_send(self, request: web.Request) -> web.Response:
        """Повтор того же подтверждения (двойной клик) не шлёт второй раз и показывает итог первой отправки, а не
        «ничего не отправлено»: иначе владелец решит, что рассылки не было, и повторит её."""
        form = request[FORM]
        token = str(form.get("token", ""))
        if not 16 <= len(token) <= 64:
            notice = STALE_BROADCAST
        else:
            notice = await self._once(f"broadcast:{token}", lambda: self._broadcast(token, form))
            self._log(request, "broadcast")
        return self._page(request, _T["BROADCAST_TITLE"], self._broadcast_body(request), notice=notice)

    async def _broadcast(self, token: str, form) -> str:
        text = str(form.get("text", "")).strip()
        pending = self._take(token, text, "broadcast")
        if pending is None:
            return STALE_BROADCAST
        sent = blocked = failed = 0
        for i, uid in enumerate(pending["uids"]):
            if i and self.pause:
                await asyncio.sleep(self.pause)
            try:
                await self.tg.send_message(uid, text)
                sent += 1
            except (TelegramBlocked, TelegramDeactivated):
                blocked += 1
            except TelegramError:
                failed += 1
        self.control.broadcast_log(pending["target"], len(pending["uids"]), sent, blocked, failed)
        log.info("admin: broadcast sent=%s blocked=%s failed=%s", sent, blocked, failed)
        return _T["BROADCAST_DONE"].format(sent=sent, blocked=blocked, failed=failed)

    # --- отзывы (этап 12) -----------------------------------------------------------------------------------------
    def _day(self, ts: float) -> str:
        return erase_mod.day_text(ts, self.shared.cfg.tz)

    def _feedback_body(self, request) -> str:
        inner = (f'<p><textarea name="text" rows="6" maxlength="{feedback_mod.QUESTION_MAX}" required></textarea></p>'
                 f'<p><label><input type="radio" name="target" value="all" checked>{_T["BROADCAST_ALL"]}</label><br>'
                 f'<label><input type="radio" name="target" value="list">{_T["BROADCAST_LIST"]}</label>'
                 f'<input type="text" name="names" placeholder="{escape(_T["BROADCAST_NAMES_PLACEHOLDER"])}"></p>')
        parts = [f'<p>{_T["FEEDBACK_INTRO"].format(days=feedback_mod.ACCEPT_DAYS, keep=feedback_mod.KEEP_DAYS)}</p>',
                 self._form(request, "/feedback/preview", inner, _T["PREVIEW_BUTTON"]),
                 f'<h2>{_T["FEEDBACK_REQUESTS_H"]}</h2>']
        requests = self.control.feedback_list()
        if not requests:
            parts.append(f'<p>{_T["FEEDBACK_NONE"]}</p>')
        for r in requests:
            parts.append("<h3>" + escape(_T["FEEDBACK_REQUEST"].format(n=r["id"], date=self._day(r["at"]),
                                                                       until=self._day(r["closes_at"]))) + "</h3>")
            parts.append("<p>" + escape(_T["FEEDBACK_COUNTS"].format(
                recipients=r["recipients"], sent=r["sent"], answered=r["answered"], declined=r["declined"])) + "</p>")
            if r["sent"] < reports.K_MIN:
                parts.append(f'<p class="warn">{_T["FEEDBACK_FEW_WARN"]}</p>')
            parts.append(f'<div class="note">{escape(r["text"])}</div>')
            answers = self.control.feedback_answers(r["id"])
            if not answers:
                parts.append(f'<p>{_T["FEEDBACK_NO_ANSWERS"]}</p>')
            for i, a in enumerate(answers, 1):
                parts.append(f'<p><b>{escape(_T["FEEDBACK_ANSWER"].format(i=i, date=self._answer_day(a)))}</b></p>'
                             f'<div class="note">{escape(a["answer"])}</div>')
            parts.append(self._form(request, "/feedback/remove", f'<input type="hidden" name="id" value="{r["id"]}">',
                                    _T["FEEDBACK_REMOVE_BUTTON"]))
        return "".join(parts)

    @staticmethod
    def _answer_day(a: dict) -> str:
        """`answered_on` (YYYY-MM-DD, пояс владельца) → «13 декабря»; времени ответа нет нигде."""
        try:
            y, m, d = (int(x) for x in str(a["answered_on"]).split("-"))
            return f"{d} {erase_mod.MONTHS[m - 1]}"
        except (ValueError, IndexError):
            return "—"

    async def feedback_page(self, request: web.Request) -> web.Response:
        return self._page(request, _T["FEEDBACK_TITLE"], self._feedback_body(request))

    async def feedback_preview(self, request: web.Request) -> web.Response:
        form = request[FORM]
        text = str(form.get("text", "")).strip()
        target = "list" if form.get("target") == "list" else "all"
        if self.control.stopped():
            return self._page(request, _T["FEEDBACK_TITLE"], self._feedback_body(request), notice=_T["FEEDBACK_STOPPED"])
        if not text or len(text) > feedback_mod.QUESTION_MAX:
            return self._page(request, _T["FEEDBACK_TITLE"], self._feedback_body(request),
                              notice=_T["FEEDBACK_BAD_TEXT"].format(max=feedback_mod.QUESTION_MAX))
        uids, missing = self.resolve_targets(target, str(form.get("names", "")))
        token = self._remember(text, target, uids, "feedback")
        body = [f'<p>{_T["BROADCAST_COUNT"].format(n=f"<b>{len(uids)}</b>")}</p>']
        if missing:
            body.append(f'<p>{_T["BROADCAST_MISSING"].format(names=", ".join(escape(m) for m in missing))}</p>')
        if uids and len(uids) < reports.K_MIN:
            body.append(f'<p class="warn">{_T["FEEDBACK_FEW_WARN"]}</p>')
        until = self._day(self.clock() + feedback_mod.ACCEPT_DAYS * 86400)
        body.append(f'<p>{escape(_T["FEEDBACK_UNTIL"].format(date=until))}</p>')
        body.append(f'<h2>{_T["FEEDBACK_PREVIEW_H"]}</h2><div class="note">{escape(feedback_mod.question_text(text))}'
                    '</div><p>' + escape(_T["FEEDBACK_BUTTONS"].format(answer=feedback_mod.T_FB_BTN_ANSWER,
                                                                      decline=feedback_mod.T_FB_BTN_DECLINE)) + "</p>")
        if uids:
            body.append(self._form(request, "/feedback/send", (
                f'<input type="hidden" name="token" value="{token}">'
                f'<input type="hidden" name="text" value="{escape(text)}">'), _T["FEEDBACK_SEND"].format(n=len(uids))))
        body.append(f'<p><a href="/feedback">{_T["CANCEL"]}</a></p>')
        return self._page(request, _T["FEEDBACK_CONFIRM_TITLE"], "".join(body))

    async def feedback_send(self, request: web.Request) -> web.Response:
        """Как `broadcast_send`: повтор того же подтверждения не задаёт вопрос второй раз и показывает итог первого.
        Общий стоп проверяется ещё раз: включили после предпросмотра — ничего не отправлено."""
        form = request[FORM]
        token = str(form.get("token", ""))
        if self.control.stopped():
            notice = _T["FEEDBACK_STOPPED"]
        elif not 16 <= len(token) <= 64:
            notice = STALE_BROADCAST
        else:
            notice = await self._once(f"feedback:{token}", lambda: self._ask(token, form))
            self._log(request, "feedback_send")
        return self._page(request, _T["FEEDBACK_TITLE"], self._feedback_body(request), notice=notice)

    async def _ask(self, token: str, form) -> str:
        text = str(form.get("text", "")).strip()
        pending = self._take(token, text, "feedback")
        if pending is None:
            return STALE_BROADCAST
        rid = self.control.feedback_create(text, pending["target"], len(pending["uids"]),
                                           self.clock() + feedback_mod.ACCEPT_DAYS * 86400)
        sent, blocked, failed = await feedback_mod.send_questions(self.tg, self.control, rid, pending["uids"], text,
                                                                  self.shared.metrics, self.pause)
        log.info("admin: feedback sent=%s blocked=%s failed=%s", sent, blocked, failed)
        return _T["FEEDBACK_DONE"].format(n=rid, sent=sent, blocked=blocked, failed=failed)

    async def feedback_remove(self, request: web.Request) -> web.Response:
        """«Удалить запрос»: вопрос, строки адресатов и ответы. Повтор POST безвреден — «уже удалён»."""
        raw = str(request[FORM].get("id", ""))
        rid = int(raw) if raw.isdigit() else None
        if rid is not None and self.control.feedback_delete(rid):
            notice = _T["FEEDBACK_REMOVED"].format(n=rid)
            log.info("admin: feedback removed")
            self._log(request, "feedback_remove", f"feedback:{rid}")
        else:
            notice = _T["FEEDBACK_REMOVE_MISSING"]
        return self._page(request, _T["FEEDBACK_TITLE"], self._feedback_body(request), notice=notice)

    # --- передача близким, админы, журнал (LOG-38) -------------------------------------------------------------
    async def heirs_page(self, request: web.Request) -> web.Response:
        """Дела о передаче: только чтение. Вместо uid и ника — короткий псевдоним; адреса близких и статусы писем —
        только у дел, где срок уже подходил к концу (предупреждение ушло) или передача началась: дело заводится на
        каждом сигнале, и до срока админам адреса не нужны (решение владельца)."""
        rows = []
        for c in self.control.heirs_cases():
            uid = self.control.heirs_case_uid(c["id"])
            due = c["warned_at"] is not None or c["fired_at"] is not None or c["state"] in ("need_switch", "fired")
            emails = self.control.heirs_emails(uid) if uid is not None and due else []
            alias = self.notify.alias(uid) if self.notify is not None else "—"
            lines = self.notify.statuses(c["id"], emails) if self.notify is not None else "\n".join(emails)
            rows.append([str(c["id"]), escape(alias), escape(_T["HEIRS_STATE"].get(c["state"], c["state"])),
                         escape(self._stamp(c["warned_at"])), escape(self._stamp(c["fired_at"])),
                         escape(lines).replace("\n", "<br>") or "—"])
        body = f'<p>{_T["HEIRS_INTRO"]}</p>' + self._mail_banners()
        body += self._table(_T["HEIRS_HEAD"], rows) if rows else f'<p>{_T["HEIRS_NONE"]}</p>'
        return self._page(request, _T["HEIRS_TITLE"], body)

    def _admins_body(self, request) -> str:
        rows = []
        for a in self.control.admins():
            if a["removed_at"] is not None:
                state, action = _T["ADMINS_REMOVED_STATE"].format(date=self._stamp(a["removed_at"])), ""
            else:
                state = _T["ADMINS_TG_BLOCKED"] if a["tg_blocked_at"] else _T["ADMINS_ACTIVE"]
                hidden = f'<input type="hidden" name="id" value="{a["id"]}">'
                action = (self._form(request, "/admins/email", hidden + '<input type="email" name="email" value="'
                                     + escape(a["email"] or "") + f'" placeholder="{escape(_T["ADMINS_EMAIL_PLACEHOLDER"])}">',
                                     _T["ADMINS_EMAIL_BUTTON"], "inline") + " "
                          + self._form(request, "/admins/remove", hidden, _T["ADMINS_REMOVE_BUTTON"], "inline"))
            rows.append([str(a["id"]), str(a["tg_id"]), escape(a["email"] or "—"),
                         str(a["added_by"]) if a["added_by"] else "—", escape(self._stamp(a["added_at"])),
                         escape(state), action])
        add = self._form(request, "/admins/add", (
            f'<p><input type="text" name="tg_id" placeholder="{escape(_T["ADMINS_TG_PLACEHOLDER"])}" required></p>'
            f'<p><input type="email" name="email" placeholder="{escape(_T["ADMINS_EMAIL_PLACEHOLDER"])}"></p>'),
            _T["ADMINS_ADD_BUTTON"])
        return (f'<p>{_T["ADMINS_INTRO"]}</p>' + self._mail_banners() + self._table(_T["ADMINS_HEAD"], rows)
                + f'<h2>{_T["ADMINS_ADD_H"]}</h2>' + add)

    async def admins_page(self, request: web.Request) -> web.Response:
        return self._page(request, _T["ADMINS_TITLE"], self._admins_body(request))

    @staticmethod
    def _email(raw) -> str | None | bool:
        """Почта из формы: пусто → None, похоже на адрес → адрес в нижнем регистре, иначе False."""
        text = str(raw or "").strip().lower()
        if not text:
            return None
        return text if len(text) <= EMAIL_MAX and EMAIL_RE.fullmatch(text) else False

    @staticmethod
    def _int(raw) -> int | None:
        text = str(raw or "").strip()
        return int(text) if text.isdigit() and 0 < len(text) <= 15 else None

    async def admins_add(self, request: web.Request) -> web.Response:
        form = request[FORM]
        tg_id, email = self._int(form.get("tg_id")), self._email(form.get("email"))
        if tg_id is None:
            notice = _T["ADMINS_BAD_TG"]
        elif email is False:
            notice = _T["ADMINS_BAD_EMAIL"]
        else:
            new = self.control.admin_add(tg_id, email, request[WHO])
            if new is None:
                notice = _T["ADMINS_EXISTS"]
            else:
                self._log(request, "admin_add", f"admin:{new}")
                notice = _T["ADMINS_ADDED"].format(n=new)
        return self._page(request, _T["ADMINS_TITLE"], self._admins_body(request), notice=notice)

    async def admins_remove(self, request: web.Request) -> web.Response:
        target = self._int(request[FORM].get("id"))
        out = self.control.admin_remove(target) if target is not None else "missing"
        if out == "removed":
            self._log(request, "admin_remove", f"admin:{target}")
            notice = _T["ADMINS_REMOVED"].format(n=target)
        else:
            notice = _T["ADMINS_LAST"] if out == "last" else _T["ADMINS_MISSING"]
        return self._page(request, _T["ADMINS_TITLE"], self._admins_body(request), notice=notice)

    async def admins_email(self, request: web.Request) -> web.Response:
        form = request[FORM]
        target, email = self._int(form.get("id")), self._email(form.get("email"))
        row = self.control.admin_get(target) if target is not None else None
        if row is None or row["removed_at"] is not None:
            notice = _T["ADMINS_MISSING"]
        elif email is False:
            notice = _T["ADMINS_BAD_EMAIL"]
        else:
            self.control.admin_set_email(target, email)
            self._log(request, "admin_email", f"admin:{target}")
            notice = _T["ADMINS_EMAIL_DONE"].format(n=target)
        return self._page(request, _T["ADMINS_TITLE"], self._admins_body(request), notice=notice)

    async def journal_page(self, request: web.Request) -> web.Response:
        """Последние записи журнала. «Проверить цепочку» — GET `?verify=1`: пересчёт без изменений данных (сама
        проверка пишется в журнал записью `journal_verify`)."""
        notice = ""
        if request.query.get("verify") == "1":
            ok, bad, n, h = self.journal.verify()
            self._log(request, "journal_verify")
            notice = (_T["AUDIT_OK"].format(n=n, hash=h[:12]) if ok
                      else _T["AUDIT_BAD"].format(bad=bad, n=n, hash=h[:12]))
        rows = [[str(r["n"]), escape(self._stamp(r["at"])), escape(r["actor"]), escape(r["action"]),
                 escape(r["obj"] or "—")] for r in self.journal.rows(JOURNAL_ROWS)]
        n, h = self.journal.head()
        body = (f'<p>{_T["AUDIT_INTRO"]}</p><p>{escape(_T["AUDIT_HEAD_LINE"].format(n=n, hash=h[:12]))} '
                f'<a href="/journal?verify=1">{_T["AUDIT_VERIFY"]}</a></p>')
        body += self._table(_T["AUDIT_HEAD"], rows) if rows else f'<p>{_T["AUDIT_NONE"]}</p>'
        return self._page(request, _T["AUDIT_TITLE"], body, notice=notice)


def make_admin_app(registry, token: str, host: str, key: bytes, keeper_configured: bool = False,
                   clock: Callable[[], float] = time.time, pause: float = BROADCAST_PAUSE,
                   notify=None) -> web.Application:
    return Admin(registry, token, host, key, keeper_configured, clock, pause, notify=notify).app()
