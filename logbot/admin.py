"""Веб-админка (LOG-26 этап 8; с LOG-38 — несколько админов): отдельное aiohttp-приложение в процессе бота на
`127.0.0.1:ADMIN_PORT`.

LOG-38. Вход — только админам из `control.admins` (первый — владелец, его засевает `main`); в cookie — номер админа
и метка `mac("admin:<номер>:<почта>")` (LOG-41: почта Google вместо Telegram id), поэтому снятие админа или смена его
почты гасят сессию (`Session.check` → None). Новые разделы: `/heirs` — дела передачи
близким и уведомления (только GET: передача автоматическая, подтверждать нечего; дневник не показывается), `/admins`
— список, добавление, снятие (последнего активного снять нельзя) и почта админа, `/journal` — журнал
`journal.Journal` (последние `JOURNAL_ROWS` строк, `?verify=1` — проверка цепочки). В журнал пишутся вход и отказ во
входе, выход, каждое изменяющее POST-действие и просмотр раздела (не чаще `VIEW_EVERY` на раздел за сессию). Лента
`/` показывает уведомления `admin_notices` и плашки «у админа №1 нет почты» и «почта не настроена». Ниже «владелец» —
любой админ, если не сказано иное.

Сеть. `main.run` поднимает его вторым `web.start` на 127.0.0.1 (хост зашит, не `cfg.host`), с выключенным
`access_log` aiohttp. Caddy проксирует только основное приложение на 8787, где маршрутов админки нет; наружу админку
выводит Cloudflare Tunnel (`cloudflared`, его запускает `logbot.boot`) на `ADMIN_HOST` (mng.vetka.day).

LOG-41. Вход — только действующий админ из таблицы `admins` (№1 — владелец), через Google (OpenID Connect,
`oidc.GoogleLogin`, тот же клиент OAuth, что у Диска; входа через Telegram больше нет). Страница `/login` — ссылка
на `GET /login/google`: там рождаются `state`, `nonce` и PKCE-verifier, они уходят в подписанную cookie
`__Host-vetka_oidc` (`Secure; HttpOnly; SameSite=Lax; Path=/`, `OIDC_TTL` 10 минут), а браузер — на экран Google.
`GET /login/google/callback` сверяет `state` из адреса с cookie и тратит его один раз (`_spend_state`: повтор того же
ответа Google — отказ), меняет `code` на id_token, проверяет его (`oidc.GoogleLogin.verify`: подпись по JWKS, RS256,
`aud`, `iss`, срок, `nonce` из cookie, `email_verified`) и ищет почту среди действующих админов
(`control.admin_by_email`, без учёта регистра). Cookie входа стирается в любом исходе. Каждая попытка — в журнал:
успех `admin:<номер> login`, отказ `vetka login_denied <причина>` (`state`, `denied`, `exchange`, `bad_token`, `aud`,
`iss`, `expired`, `nonce`, `unverified`, `not_admin`) — без почты и токенов. Отказы входу не мешают: 429 нет, запрос
с живой подписанной cookie и совпавшим `state` всегда доходит до Google и проверки, сколько бы чужих отказов ни было
(через туннель все запросы приходят с 127.0.0.1, поэтому общий запрет по числу отказов запирал бы всех админов).
Ограничена только запись отказов в журнал (он только растёт): не больше `DENIED_LOG_MAX` строк за `DENIED_WINDOW`
отдельно для «дешёвых» отказов до обмена кода (`state`, `denied` — их шлёт кто угодно без cookie) и для отказов
после проверки cookie; сверх предела — только строка журнала процесса. Так мусорные запросы без cookie не вытесняют
из журнала настоящие попытки входа.

Почему `Lax` у cookie входа и страница вместо 302 после входа: ответ Google — переход верхнего уровня с чужого сайта,
`Strict`-cookie в него браузер не кладёт, а `Lax` — кладёт (GET верхнего уровня). Сессия же — `Strict`: callback
ставит её и отдаёт страницу с `<meta http-equiv="refresh">` на `/` (и ссылкой). Переход со своей страницы — уже
same-site, и `Strict`-cookie уходит; 302 из callback браузеры считают продолжением цепочки с чужого сайта, и cookie
сессии на первом `/` не пришла бы.

Сессия — подписанная HMAC-SHA256 cookie `__Host-vetka_admin` (`Secure; HttpOnly; SameSite=Strict; Path=/`, 12 часов)
без uid и почты (см. выше: номер админа и метка). Выход (`POST /logout`, CSRF и Origin как у всех POST) стирает cookie
и помнит `n` сессии до её срока: украденная копия той же cookie после выхода не действует (до перезапуска процесса).
Ключ — `ADMIN_SESSION_KEY` или файл `LOG_DATA_DIR/admin.key` (0600, `metrics.file_key`). Восстановление входа при
потере Google у владельца — сменить `OWNER_EMAIL` и перезапустить бота (`control.admins_seed`, README).

Каждый запрос: `Host` — `ADMIN_HOST` или 127.0.0.1/localhost; без сессии GET уводит на `/login` (кроме страниц
входа `LOGIN_PATHS`), POST — 403.
Изменения — только POST: `Origin` (или `Referer`) того же адреса и CSRF-токен формы (HMAC от `n` сессии). GET ничего
не меняет. Заголовки: CSP с nonce (скрипты — только свои с nonce), `frame-ancestors 'none'`,
`Referrer-Policy: same-origin` (с `no-referrer` браузер шлёт `Origin: null` и в своих формах), `Cache-Control:
no-store`. Журнал: `admin: метод путь статус` — путь без query, без ников, слов, текстов и id.

Разделы: лента уведомлений `/` (заявки, просьбы продлить, хранитель, ошибки циклов — без отправок в Telegram), люди
`/people` (ник или слово, как пришёл, шаг знакомства, открыт ли дневник — пункт 274, Диск, лимит — LOG-51: ответы и $ человека, LOG-52 — за личный период и когда он обновится, `limits.usage`; с этапа 10 — «Удаление: до <дата>» у
того, кто попросил удалить данные, без кнопок: отменяет только сам человек), приглашения и заявки `/access` (те же
`access.Desk.invite/uninvite/approve/decline/extend`, что команды админа в боте), настройки и общий стоп `/settings`
(LOG-51: ответов в период (LOG-52), скрытый $-потолок и порог предупреждения — `limits.answers_month/cap_month/pool_warn`,
LOG-40: у админа-пользователя тот же лимит; стоп — только явным POST со
словом подтверждения; LOG-62: пробное письмо — только на почту вошедшего админа; снятие стопа открывает ящики готовых гостей и ставит им кнопку меню), расход `/spend` (суммы —
только агрегатом при трёх гостях с тратой и больше), здоровье `/health-view` (светофоры: правила — `health.py`,
общий итог сверху, такой же знак у пункта меню на каждой странице; открытая дольше `HEALTH_PAGE_STALE_MS` страница
сама помечает итог устаревшим), метрики LOG-33 `/metrics` и
`/metrics.csv` (`reports.py`; LOG-44 — и сводный `/metrics-summary.csv`), рассылка `/broadcast` (предпросмотр → одноразовый токен → отправка; журнал
`control.broadcasts` без текста и id). LOG-26 этап 12 — отзывы `/feedback`: вопрос гостям тем же порядком
(предпросмотр с текстом, как его увидит гость, и сроком приёма → одноразовое подтверждение → `feedback.send_questions`
через тот же клиент рассылки). Подпись токена включает вид формы, поэтому токен рассылки к отзыву не подходит, и
наоборот. При общем стопе запрос не создаётся. Адресатов меньше `reports.K_MIN` — предупреждение, что ответ можно
сопоставить с человеком. Ответы — только текст и день из `Control.feedback_answers` (без ника, id и порядка ответов),
у ожидающих удаления скрыты; «Удалить запрос» (`/feedback/remove`) стирает вопрос со всеми ответами.

Повторное нажатие. На каждой странице общий скрипт `BUSY_SCRIPT`: на время отправки кнопка формы выключена и
подписана «Идёт…», вторая отправка той же формы отменяется; без ответа за минуту кнопка возвращается с пометкой
проверить результат перед повтором. На сервере продление и рассылка — одноразовые формы (`Admin._once`): повтор того же POST не продлевает и не
шлёт второй раз, а показывает итог первого (с этапа 12 так же — запрос отзыва). Остальные действия повтор переносят сами (приглашение, решение по заявке,
лимиты, стоп — повтор даёт тот же итог).

Изоляция: админка получает реестр ящиков только ради здоровья (число ящиков, сумма очередей, сколько отправок
застряло и с какого времени записи ждут модель и расшифровку — через `Box.health`; меньше `reports.K_MIN`
застрявших — без числа; фоновые задачи сведены по видам;
LOG-40: особого ящика владельца нет, его траты — в общем лимите гостей); содержимое дневников она не читает. Рассылка
пишет через `box.broadcast_client` (LOG-26 этап 11): ограничитель пропускает только допущенных гостей из
`control.db`, сырого клиента Telegram у админки нет.

LOG-45: в строке допущенного человека в «Людях» — «Добавить ответов» (LOG-51: число ответов, по умолчанию норма
периода) и «Безлимит: включить / выключить» вместо прежней кнопки «Продлить». Оба действия в два шага: страница
подтверждения (кому — слово человека, что изменится в ответах и в скрытом $-потолке, что придёт
человеку) с одноразовым токеном → POST подтверждения через `_once`; затем `access.Desk.add` / `Desk.unlimited` (сообщение
человеку, метрика) и запись журнала `extend` | `unlimited_on` | `unlimited_off` с объектом `<слово>:<было>><стало>`.
Не допущенному и ждущему стирания доступ не меняется. LOG-51 (решение владельца 14.12): в «Людях» K_MIN снят —
у каждого «потрачено N из M, осталось P %» и «$X из $Y»; «Выбросы» и `/spend` держат K_MIN по-прежнему.

LOG-50: раздел «Промокоды» `/promo` — список кодов (код, ссылка только у кода из латиницы и цифр, заметка «кому
выдан», вид и N, «N из M» применений, срок, вкл/выкл, расход за месяц UTC в ответах и $ из ведомости
`control.cycle_promo_draws` по месяцу списания, воронка по коду из `reports.promo` с точными числами), форма нового кода и кнопка
«Сгенерировать» (`promo.generate`, только заполняет форму), правка (`?edit=<номер>`), вкл/выкл, «Снять у всех» — в
два шага: страница подтверждения с одноразовым токеном → POST через `_once`, затем `access.Desk.promo_revoke`
(сообщения людям). Журнал: `promo_create`, `promo_edit`, `promo_off`, `promo_on`, `promo_revoke` с объектом
`promo:<код>` — без заметки и uid.

Тексты страниц — в закрытом `behavior/admin.json` (LOG-26 этап 11), здесь только разметка и логика.

LOG-59: до входа — только карточка входа: страницы без сессии (вход, отказ, сбой, истёкшая сессия) не содержат ни меню,
ни «Выйти», ни названий разделов (`_page` смотрит на `SID`, `_gate`, `_error`). После входа — боковое меню по группам
(`NAV_GROUPS`), на телефоне выдвижное. Вид — набор Tabler, см. `adminui.py`; адреса, права и проверки прежние.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import functools
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from collections import Counter
from datetime import date, datetime, timedelta
from html import escape
from typing import Awaitable, Callable
from urllib.parse import parse_qsl, urlencode

from aiohttp import web

from . import adminui as ui
from . import access as access_mod
from . import asr as asr_mod
from . import behavior, bots, charts, dashboard
from . import box as box_mod
from . import heirs as heirs_mod
from . import limits as limits_mod
from . import feedback as feedback_mod
from . import health as health_mod
from . import journal as journal_mod
from . import mail as mail_mod
from . import links as links_mod
from . import money as money_mod, moneypage
from . import metrics, oidc, promo as promo_mod, qr as qr_mod, reports
from .control import EMAIL_MAX, EMAIL_RE, norm_nick
from .telegram import TelegramBlocked, TelegramDeactivated, TelegramError

log = logging.getLogger(__name__)
_T = behavior.data("admin.json")  # LOG-26 этап 11: тексты админки — в закрытом behavior/

COOKIE = "__Host-vetka_admin"
SESSION_TTL = 12 * 3600
OIDC_COOKIE = "__Host-vetka_oidc"  # LOG-41: state, nonce и PKCE-verifier входа через Google
OIDC_TTL = 600  # с: срок входа от «Войти через Google» до ответа Google
DENIED_WINDOW = 600.0  # с: окно счёта строк журнала об отказах во входе
DENIED_LOG_MAX = 30  # строк журнала об отказах за окно на каждую группу (до cookie и после); дальше — молча
EARLY_REASONS = frozenset({"state", "denied"})  # отказы до обмена кода: без живой cookie входа
LOGIN_PATHS = frozenset({"/login", "/login/google", "/login/google/callback"})
BROADCAST_TTL = 600  # с: срок токена подтверждения рассылки
BROADCAST_MAX = 4096  # знаков: предел сообщения Telegram
BROADCASTS_PAGE, BROADCASTS_MAX = 20, 1000  # LOG-63: рассылок на странице и всего в списке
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
SECTIONS = {"/": "feed", "/people": "people", "/access": "access", "/promo": "promo", "/links": "links",
            "/settings": "settings",
            "/spend": "spend", "/money": "money",
            "/health-view": "health", "/metrics": "metrics", "/metrics.csv": "metrics_csv",
            "/metrics-summary.csv": "metrics_csv", "/broadcast": "broadcast",
            "/feedback": "feedback", "/heirs": "heirs", "/admins": "admins", "/journal": "journal"}
PAGE = 50  # LOG-63: строк на странице любого списка
PAGER = _T["PAGER"]  # ключи: range, prev, next, label
SPEND_DAYS = 30  # дней на графике «ИИ и лимитов»: столько хранится `usage`
SPEND_MONTHS = 12
FEED_ACTS = 6  # последних действий на главной
FEED_NOTICES = 5  # уведомлений о передаче на главной, остальные — под раскрытием
ANSWERS_SHOWN = 10  # ответов на вопрос на виду, остальные — под раскрытием
LOCAL = re.compile(r"(127\.0\.0\.1|localhost)(:\d{1,5})?")
LIMIT_LABEL = _T["LIMIT_LABEL"]  # ключи: ok, warn, blocked, pool
STEP_LABEL = _T["STEP_LABEL"]  # ключи — шаги онбординга `control.people.step`
APP_LABEL = _T["APP_LABEL"]  # ключи — статусы заявки
NAV = _T["NAV"]  # (адрес раздела, подпись)
NAV_GROUPS = _T["NAV_GROUPS"]  # LOG-59: (заголовок группы, (адреса разделов)) — порядок бокового меню
SECTION_NAME = {code: dict(NAV)[path] for path, code in SECTIONS.items() if path in dict(NAV)} | {
    "metrics_csv": _T["JOURNAL_METRICS_CSV"]}  # код раздела в журнале → его название в меню
NAV_ICON = {"/": "bell", "/health-view": "heartbeat", "/metrics": "chart-bar", "/spend": "coin", "/money": "wallet", "/people": "users",
            "/access": "user-plus", "/promo": "ticket", "/links": "link", "/heirs": "heart-handshake", "/broadcast": "send",
            "/feedback": "message-2", "/settings": "adjustments", "/admins": "shield-lock", "/journal": "history"}
ERRORS = _T["ERRORS"]  # LOG-59: код ответа → [заголовок, что делать]; `session` — запрос без действующего входа
# Пункт 274: фоновые циклы в «Здоровье» и ленте — по-русски. Имя цикла (`LoopSpec.name`) → [название, что делает];
# чей цикл (метка `Dispatcher`: роль ящика, `system`, `keeper`) → подпись. Незнакомое имя показывается как есть.
LOOP_NAMES = _T["LOOP_NAMES"]
LOOP_OWNER = _T["LOOP_OWNER"]
DUR = _T["DUR"]  # ключи: soon, min, hours, days
HEALTH_PATH = "/health-view"
HEIRS_MAX = 1000  # дел о передаче в списке (по страницам)
HEALTH_LEVEL = {**_T["HEALTH_LEVEL"], health_mod.IDLE: _T["HEALTH_LEVEL"]["none"]}  # уровень `health.Light` → слово
HEALTH_ITEMS = _T["HEALTH_ITEMS"]  # показатель → title, details и варианты: [что это значит, что сделать]
HEALTH_REASON = _T["HEALTH_REASON"]  # `health.reason_of` → слова
HEALTH_COLOR = {"ok": "success", "warn": "yellow", "bad": "danger", "none": "secondary", "idle": "secondary"}
HEALTH_SIGN = {"ok": "✓", "warn": "!", "bad": "✕", "none": "?", "idle": "?"}  # знак внутри кружка: уровень виден и без цвета
HEALTH_PAGE_STALE_MS = 300_000  # мс: дольше открытая страница показывает прошлое, а не настоящее
MAIL_TEST_EVERY = 60.0  # с: LOG-62, пробное письмо — не чаще раза в минуту и не больше MAIL_TEST_HOUR в час на всех
MAIL_TEST_HOUR = 5
MAIL_WINDOW = mail_mod.STALE_ADMIN  # с: за сколько считаем неотправленные письма


# LOG-63, «Люди»: этапы по порядку, фильтры и сортировки списка. Ключи фильтров и столбцов — те же, что у подписей
# `PEOPLE_FILTERS` и `PEOPLE_HEAD` в behavior/admin.json. Сортировка: None — значения нет, такие строки всегда внизу.
STAGE_ORDER = ("apply", "invited", "consent", "intro", "open", "closed", "erase", "declined")
PEOPLE_FILTERS: dict[str, Callable[[dict], bool]] = {
    "": lambda p: True,
    "ask": lambda p: p["ask"],
    "low": lambda p: p["limit"] in ("warn", "blocked"),
    "unlimited": lambda p: p["unlimited"],
    "nodrive": lambda p: p["ready"] and not p["drive"],
    "unfinished": lambda p: p["stage"] in ("consent", "intro")}
PEOPLE_SORTS: dict[str, Callable[[dict], object]] = {
    "name": lambda p: p["label"].lstrip("@").casefold(),
    "stage": lambda p: STAGE_ORDER.index(p["stage"]),
    "drive": lambda p: None if p["usage"] is None else not p["drive"],
    "answers": lambda p: None if p["usage"] is None else (-1 if p["usage"]["unlimited"] else 100 - p["usage"]["left"],
                                                           p["usage"]["spent"]),
    "usd": lambda p: None if p["usage"] is None else p["usage"]["usd"],
    "renew": lambda p: None if p["usage"] is None else p["usage"]["renew_days"]}
PEOPLE_FIRST = {"answers": "desc", "usd": "desc"}  # первое нажатие на столбец: у чисел — большие сверху


def duration(seconds: float) -> str:
    """Срок в секундах → «меньше минуты», «12 мин», «3 ч 5 мин», «2 д 4 ч» (пункт 274: не «86326 с»). Округление —
    до минут, а у сроков от суток — до часов."""
    minutes = round(max(0.0, seconds) / 60)
    if minutes < 1:
        return DUR["soon"]
    if minutes < 60:
        return DUR["min"].format(m=minutes)
    if minutes < 24 * 60:
        return DUR["hours"].format(h=minutes // 60, m=minutes % 60)
    hours = round(seconds / 3600)
    return DUR["days"].format(d=hours // 24, h=hours % 24)


def loop_title(name: str) -> str:
    return LOOP_NAMES.get(name, (name, ""))[0]


def loop_owner(label: str) -> str:
    return LOOP_OWNER.get(label, label)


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
    "if(t){if(!m){m=document.createElement('p');m.className='alert alert-warning mt-3 mb-0 w-100 busy-note';f.appendChild(m);}m.textContent=t;}"
    "else if(m){m.remove();}}"
    "document.addEventListener('submit',function(ev){var f=ev.target;if(f.dataset.busy){ev.preventDefault();return;}"
    "f.dataset.busy='1';var b=f.querySelector('button[type=submit]');if(b){b.dataset.label=b.textContent;"
    f"b.textContent={_js(_T['BUSY_LABEL'])};b.disabled=true;}}"
    f"f.vtTimer=setTimeout(function(){{vtFree(f,{json.dumps(BUSY_NO_ANSWER, ensure_ascii=False)});}},{BUSY_TIMEOUT_MS});}});"
    "window.addEventListener('pageshow',function(){document.querySelectorAll('form[data-busy]').forEach(function(f){"
    "vtFree(f,'');});});")

# Открытая вкладка не знает, что случилось после загрузки: через `HEALTH_PAGE_STALE_MS` светофоры сереют (`.stale`)
STALE_SCRIPT = (
    "(function(){var t=Date.now();function c(){if(Date.now()-t>=" + str(HEALTH_PAGE_STALE_MS) + "){"
    "document.documentElement.classList.add('stale');document.querySelectorAll('.light').forEach(function(e){"
    "e.textContent='?';});document.querySelectorAll('nav .visually-hidden').forEach(function(e){"
    f"e.textContent={_js(HEALTH_LEVEL['none'])};}});}}}}"
    "setInterval(c,15000);document.addEventListener('visibilitychange',c);window.addEventListener('pageshow',c);})();")


async def load_key(cfg) -> bytes:
    """`ADMIN_SESSION_KEY` или ключ из `admin.key` (создаётся один раз, 0600; файловый I/O — в потоке)."""
    key = cfg.admin_session_key.strip() or await asyncio.to_thread(metrics.file_key, cfg.admin_key_path)
    return key.encode()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Session:
    """Подписанная cookie сессии и CSRF-токен. Почты и Telegram id в cookie нет: только `iat`, `exp`, `n`, номер
    админа `a` и метка `HMAC("admin:<номер>:<почта>")` (LOG-38, с LOG-41 — почта Google вместо Telegram id)."""

    def __init__(self, key: bytes, clock: Callable[[], float] = time.time):
        if not key:
            raise ValueError("empty admin key")
        self._key = key
        self.clock = clock

    def _mac(self, data: bytes) -> str:
        return _b64(hmac.new(self._key, data, hashlib.sha256).digest())

    def _admin_tag(self, admin_id: int, email: str) -> str:
        return self._mac(f"admin:{admin_id}:{email}".encode())[:22]

    def issue(self, admin_id: int, email: str) -> str:
        now = int(self.clock())
        body = _b64(json.dumps({"iat": now, "exp": now + SESSION_TTL, "n": secrets.token_urlsafe(16), "a": admin_id,
                                "o": self._admin_tag(admin_id, email)}, separators=(",", ":")).encode())
        return body + "." + self._mac(b"session:" + body.encode())

    def pack(self, kind: str, data: dict) -> str:
        """Подписанное значение cookie вида `kind` (LOG-41: `oidc`); `data["exp"]` — срок."""
        body = _b64(json.dumps(data, separators=(",", ":")).encode())
        return body + "." + self._mac(kind.encode() + b":" + body.encode())

    def unpack(self, kind: str, value: str | None) -> dict | None:
        """Подпись того же вида и живой срок → данные, иначе None."""
        try:
            body, _, sig = (value or "").partition(".")
            if not body or not hmac.compare_digest(sig.encode(), self._mac(kind.encode() + b":" + body.encode()).encode()):
                return None
            data = json.loads(_unb64(body))
            if not (isinstance(data, dict) and isinstance(data.get("exp"), int) and self.clock() < data["exp"]):
                return None
            return data
        except Exception:
            return None

    def check(self, value: str | None, admin_get: Callable[[int], dict | None]) -> tuple[str, int] | None:
        """→ (`n`, номер админа) живой сессии действующего админа; подделка, просрочка, снятый админ, другая почта
        у номера или админ без почты — None. `admin_get` — `control.admin_get`: проверка на каждом запросе."""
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
            if row is None or row.get("removed_at") is not None or not row.get("email"):
                return None
            if not hmac.compare_digest(str(data.get("o", "")).encode(), self._admin_tag(a, row["email"]).encode()):
                return None
            n = data.get("n")
            return (n, a) if isinstance(n, str) and n else None
        except Exception:
            return None

    def csrf(self, n: str) -> str:
        return self._mac(b"csrf:" + n.encode())

    def person(self, label: str) -> str:
        """LOG-63: непрозрачный номер человека для адреса карточки: ник и слово в адрес страницы не попадают."""
        return self._mac(b"person:" + label.encode())[:16]

    def sign(self, label: bytes) -> str:
        return self._mac(b"bc:" + label)


def _pool_state(spent: float, cap: float) -> str:
    """LOG-51: общий порог трат только предупреждает — пройден он «pool», а не «исчерпан»."""
    if spent >= cap:
        return "pool"
    return "warn" if spent >= limits_mod.WARN_SHARE * cap else "ok"


class Admin:
    """Приложение админки на общих объектах процесса: реестр ящиков (`box.Registry`) и его `Shared`."""

    def __init__(self, registry, host: str, key: bytes, google: oidc.GoogleLogin | None = None,
                 keeper_configured: bool = False, clock: Callable[[], float] = time.time,
                 pause: float = BROADCAST_PAUSE, notify=None):
        self.registry = registry
        self.shared = registry.shared
        self.control = self.shared.control
        self.desk = self.shared.access
        self.limits = self.shared.limits or limits_mod.Limits(self.control)
        self.tg = box_mod.broadcast_client(self.shared)  # этап 11: только допущенным гостям, не сырой клиент
        self.host = host
        self.google = google  # LOG-41: вход через Google; None или без ключей — «вход не настроен»
        self.session = Session(key, clock)
        self.keeper_configured = keeper_configured
        self.clock = clock
        self.pause = pause
        self._pending: dict[str, dict] = {}  # токен рассылки → срок, подпись текста, адресаты
        self._done: dict[str, tuple[float, asyncio.Future]] = {}  # ключ одноразовой формы → срок, итог действия
        # LOG-38: журнал действий (только дописывание) и уведомления о передаче (псевдонимы, статусы писем)
        self.journal = journal_mod.Journal(self.control.conn, clock)
        self.links = links_mod.Links(self.control, self.journal, clock)  # LOG-74: генератор ссылок
        self.money = money_mod.Money(self.control, self.journal, clock)  # LOG-78: все траты vetka по месяцам
        self.notify = notify  # heirs.Notify; без него псевдонимов нет («—»)
        self._viewed: dict[tuple[str, str], float] = {}  # (n сессии, раздел) → когда записан просмотр
        self._spent: dict[str, float] = {}  # LOG-41: потраченные state входа → их срок (повтор ответа Google)
        # LOG-41: когда писались строки журнала об отказах — отдельно до cookie (`early`) и после (`checked`)
        self._denied_at: dict[str, list[float]] = {"early": [], "checked": []}
        self._mail_tests: list[float] = []  # LOG-62: когда отправляли пробные письма (последний час)
        self._out: dict[str, float] = {}  # LOG-41: n сессий после выхода → их срок

    # --- приложение и защита -----------------------------------------------------------------------------------
    def app(self) -> web.Application:
        app = web.Application(middlewares=[self._journal, self._guard], client_max_size=64 * 1024)
        r = app.router
        r.add_get(ui.PREFIX + "{name}", ui.asset)  # LOG-59: стили, скрипт и шрифт — без входа, по белому списку
        r.add_get("/login", self.login_page)
        r.add_get("/login/google", self.login_google)
        r.add_get("/login/google/callback", self.login_callback)
        r.add_post("/logout", self.logout)
        r.add_get("/", self.feed)
        r.add_get("/people", self.people)
        r.add_post("/people/extend", self.extend)  # LOG-45: «Добавить разговоров» → подтверждение
        r.add_post("/people/extend/confirm", self.extend_confirm)
        r.add_post("/people/unlimited", self.unlimited)  # LOG-45: «Безлимит» вкл/выкл → подтверждение
        r.add_post("/people/unlimited/confirm", self.unlimited_confirm)
        r.add_post("/people/extra-remove", self.extra_remove)  # LOG-45: «Убрать добавленные разговоры»
        r.add_post("/people/extra-remove/confirm", self.extra_remove_confirm)
        r.add_get("/promo", self.promo_page)  # LOG-50: промокоды
        r.add_post("/promo/generate", self.promo_generate)
        r.add_post("/promo/new", self.promo_new)
        r.add_post("/promo/edit", self.promo_edit)
        r.add_post("/promo/toggle", self.promo_toggle)
        r.add_post("/promo/revoke", self.promo_revoke)
        r.add_post("/promo/revoke/confirm", self.promo_revoke_confirm)
        r.add_get("/links", self.links_page)  # LOG-74: генератор ссылок; удаления нет ни здесь, ни в API
        r.add_post("/links/new", self.links_new)
        r.add_post("/links/rename", self.links_rename)
        r.add_post("/links/move", self.links_move)
        r.add_post("/links/note", self.links_note)
        r.add_post("/links/source/rename", self.links_source_rename)
        r.add_get("/links/qr", self.links_qr)
        r.add_get("/access", self.access_page)
        for action in ("invite", "uninvite", "approve", "decline"):
            r.add_post(f"/access/{action}", self.access_action)
        r.add_get("/settings", self.settings_page)
        r.add_post("/settings", self.settings_save)
        r.add_post("/settings/asr", self.asr_switch)  # LOG-677: своя расшифровка или OpenAI
        r.add_post("/settings/first", self.first_switch)  # SPEC п. 60: выключить сообщения первой всем
        r.add_post("/settings/mail", self.mail_test)  # LOG-62: пробное письмо себе
        r.add_post("/stop", self.stop)
        r.add_get("/spend", self.spend)
        r.add_get("/money", self.money_page)  # LOG-78
        for action in ("add", "sum", "clear", "rename", "remove", "bill"):
            r.add_post(f"/money/{action}", getattr(self, f"money_{action}"))
        r.add_get("/health-view", self.health_view)
        r.add_get("/metrics", self.metrics_page)
        r.add_get("/metrics.csv", self.metrics_csv)
        r.add_get("/metrics-summary.csv", self.metrics_summary_csv)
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
            if isinstance(e, web.HTTPRedirection):
                resp = web.Response(status=e.status, text=e.reason, headers={"Location": e.location})
            else:
                resp = self._error(request, e.status)
        except Exception:
            log.exception("admin: error")
            resp = self._error(request, 500)
        return self._headers(request, resp)

    async def _checked(self, request: web.Request, handler):
        if not self._host_ok(request.host):
            return web.Response(status=421, text="Wrong host")
        if request.method == "POST" and not self._origin_ok(request):
            return self._error(request, 403)
        if request.path in LOGIN_PATHS or request.path.startswith(ui.PREFIX):
            return await handler(request)
        got = self.session.check(request.cookies.get(COOKIE), self.control.admin_get)
        if got is not None and got[0] in self._out:
            got = None  # сессия после выхода
        if got is None:
            if request.method in ("GET", "HEAD"):
                raise web.HTTPFound("/login")
            return self._error(request, 403)
        n, request[WHO] = got
        request[SID] = n
        if request.method == "POST":
            form = await request.post()
            if not hmac.compare_digest(str(form.get("csrf", "")).encode(), self.session.csrf(n).encode()):
                return self._error(request, 403)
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
            f"default-src 'self'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "img-src 'self' data:; connect-src 'self'; frame-src 'none'; "
            "frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers.setdefault("Cache-Control", "no-store")  # своё значение — только у статики (`ui.ASSET_CACHE`)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        return resp

    # --- вёрстка ---------------------------------------------------------------------------------------------------
    def _csrf_field(self, request) -> str:
        return f'<input type="hidden" name="csrf" value="{escape(self.session.csrf(request[SID]))}">'

    def _form(self, request, action: str, inner: str, button: str, kind: str = "primary", cls: str = "") -> str:
        """Форма с CSRF. `kind` — вид кнопки набора: `primary` — обычное действие, `danger` — опасное, `outline-*` —
        второстепенное. `cls="input-group"` — поле и кнопка одной строкой."""
        return (f'<form method="post" action="{escape(action)}"{f' class="{cls}"' if cls else ""}>'
                f'{self._csrf_field(request)}{inner}<button type="submit" class="btn btn-{kind}">{escape(button)}</button>'
                '</form>')

    @staticmethod
    def _reveal(label: str, warn: str, form: str) -> str:
        """Необратимое действие спрятано за раскрытием: случайное нажатие на телефоне его не запустит."""
        return (f'<details><summary class="btn btn-outline-danger">{escape(label)}</summary>'
                f'<div class="pt-2"><p class="text-secondary small mb-2">{escape(warn)}</p>{form}</div></details>')

    def _nav(self, request) -> str:
        """Боковое меню: на компьютере постоянное, уже 992px — выдвижное (offcanvas набора: ловушка фокуса, Esc)."""
        here = "/" + request.path.split("/")[1]
        here = {"/stop": "/settings"}.get(here, here)
        names = dict(NAV)
        light = self._light(health_mod.overall([i["level"] for i in self._health()]))
        items = ""
        for title, paths in NAV_GROUPS:
            items += f'<li class="nav-section-title">{escape(title)}</li>'
            for href in paths:
                active, cur = (" active", ' aria-current="page"') if href == here else ("", "")
                items += (f'<li class="nav-item{active}"><a class="nav-link" href="{href}"{cur}>'
                          f'<span class="nav-link-icon">{ui.icon(NAV_ICON[href])}</span>'
                          f'<span class="nav-link-title">{escape(names[href])}</span>'
                          f'{light if href == HEALTH_PATH else ""}</a></li>')
        out = (f'<form method="post" action="/logout" class="p-2 mt-auto">{self._csrf_field(request)}'
               f'<button type="submit" class="btn btn-ghost-secondary w-100">{ui.icon("logout")}'
               f'{escape(_T["LOGOUT"])}</button></form>')
        brand = (f'<a class="navbar-brand px-2" href="/"><img src="{ui.url("logo.svg")}" alt="" class="brand-mark me-2">'
                 f'vetka</a>')
        return (f'<aside class="navbar navbar-vertical navbar-expand-lg"><div class="container-fluid">{brand}'
                f'<button class="navbar-toggler" type="button" data-bs-toggle="offcanvas" data-bs-target="#menu" '
                f'aria-controls="menu" aria-label="{escape(_T["MENU_OPEN"])}"><span class="navbar-toggler-icon"></span>'
                f'</button><div class="offcanvas offcanvas-start" tabindex="-1" id="menu" aria-label="{escape(_T["MENU"])}">'
                f'<div class="offcanvas-header">{brand}<button type="button" class="btn-close" data-bs-dismiss="offcanvas" '
                f'aria-label="{escape(_T["MENU_CLOSE"])}"></button></div><div class="offcanvas-body">'
                f'<nav aria-label="{escape(_T["MENU"])}"><ul class="navbar-nav">{items}</ul></nav>{out}</div></div></div></aside>')

    def _page(self, request, title: str, body: str, notice: str = "", status: int = 200,
              head: str = "", side: str = "") -> web.Response:
        """Страница целиком; `side` — действия справа от заголовка. Без сессии (`SID` нет) — только знак, заголовок и `body` по центру: ни меню, ни «Выйти»,
        ни названий разделов в HTML (LOG-59)."""
        nonce = request[NONCE]
        note = ui.alert(escape(notice)) if notice else ""
        if SID in request:
            stop = ui.alert(_T["STOP_BANNER"], "danger") if self.control.stopped() else ""
            page = (f'<a class="visually-hidden-focusable btn btn-primary" href="#main">{escape(_T["SKIP"])}</a>'
                    f'{self._nav(request)}<div class="page"><div class="page-wrapper"><main id="main" class="page-body">'
                    f'<div class="container-xl"><div class="page-top"><h1 class="page-title h1 mb-0">{escape(title)}</h1>{side}</div>'
                    f'{stop}{note}{body}</div>'
                    '</main></div></div>')
            scripts = (f'<script nonce="{nonce}" src="{ui.url("tabler.min.js")}" defer></script>'
                       f'<script nonce="{nonce}" src="{ui.url("admin.js")}" defer></script>'
                       f'<script nonce="{nonce}">{BUSY_SCRIPT}{STALE_SCRIPT}</script>')
        else:
            page = ('<main class="page page-center min-vh-100"><div class="container container-tight py-4">'
                    f'<div class="text-center mb-4"><img src="{ui.url("logo.svg")}" alt="" class="brand-mark mb-2">'
                    f'<div class="h2 mb-0">vetka</div></div><div class="card"><div class="card-body p-4 text-center">'
                    f'<h1 class="h2 mb-3">{escape(title)}</h1>{note}{body}</div></div></div></main>')
            scripts = ""
        css = "".join(f'<link rel="stylesheet" nonce="{nonce}" href="{ui.url(f)}">' for f in ("tabler.min.css", "admin.css"))
        html = (f'<!doctype html><html lang="ru" class="color-scheme-auto"><head><meta charset="utf-8"><meta name="viewport" '
                f'content="width=device-width,initial-scale=1">{head}<title>{escape(title)} — vetka</title>'
                f'<link rel="icon" type="image/svg+xml" href="{ui.url("logo.svg")}">{css}</head><body>{page}{scripts}'
                '</body></html>')
        return web.Response(text=html, content_type="text/html", status=status)

    def _gate(self, request, text: str, href: str, button: str, status: int = 200, head: str = "") -> web.Response:
        """Страница без входа: короткая строка и одна кнопка."""
        return self._page(request, _T["LOGIN_TITLE"], f'<p class="text-secondary mb-4">{text}</p>'
                          f'<a class="btn btn-primary w-100" href="{href}">{escape(button)}</a>', status=status, head=head)

    def _error(self, request, status: int) -> web.Response:
        """Отказ или сбой страницей (LOG-59): без входа — только «войдите ещё раз», с входом — в общем каркасе."""
        if SID not in request:
            title, text = ERRORS["session"]
            return self._page(request, title, f'<p class="text-secondary mb-4">{escape(text)}</p>'
                              f'<a class="btn btn-primary w-100" href="/login">{escape(_T["ERROR_LOGIN"])}</a>', status=status)
        title, text = ERRORS.get(str(status), ERRORS["other"])
        return self._page(request, title, ui.card(
            f'<p>{escape(text)}</p><a class="btn btn-primary" href="/">{escape(_T["ERROR_HOME"])}</a>'), status=status)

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

    # --- вход через Google (LOG-41) -------------------------------------------------------------------------------
    def _google_ready(self) -> bool:
        return self.google is not None and self.google.configured

    async def login_page(self, request: web.Request) -> web.Response:
        if not self._google_ready():
            return self._login_off(request)
        return self._gate(request, _T["LOGIN_INTRO"], "/login/google", _T["LOGIN_BUTTON"])

    def _login_off(self, request, status: int = 200) -> web.Response:
        return self._page(request, _T["LOGIN_TITLE"], ui.alert(_T["LOGIN_NOT_CONFIGURED"], "warning"), status=status)

    async def login_google(self, request: web.Request) -> web.Response:
        """Начало входа: state, nonce и PKCE-verifier — в подписанную cookie `OIDC_COOKIE` (`Lax`: её должен получить
        callback после перехода с сайта Google), браузер — на экран Google."""
        if not self._google_ready():
            return self._login_off(request, 503)
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        sealed = self.session.pack("oidc", {"s": state, "n": nonce, "v": verifier,
                                            "exp": int(self.clock()) + OIDC_TTL})
        resp = web.Response(status=302, headers={"Location": self.google.auth_url(state, nonce,
                                                                                  oidc.challenge(verifier))})
        resp.set_cookie(OIDC_COOKIE, sealed, max_age=OIDC_TTL, path="/", secure=True, httponly=True, samesite="Lax")
        return resp

    def _spend_state(self, state: str, exp: int) -> bool:
        """State входа действует один раз: повтор того же ответа Google (назад в браузере, перехват адреса) — False."""
        now = self.clock()
        self._spent = {k: t for k, t in self._spent.items() if t > now}
        key = hashlib.sha256(state.encode()).hexdigest()
        if key in self._spent:
            return False
        self._spent[key] = float(exp)
        return True

    async def _google_admin(self, request: web.Request) -> dict:
        """Ответ Google → строка действующего админа; любой отказ — `oidc.LoginError` с причиной."""
        q = request.query
        data = self.session.unpack("oidc", request.cookies.get(OIDC_COOKIE))
        state = q.get("state", "")
        if (data is None or not isinstance(data.get("s"), str) or not isinstance(data.get("n"), str)
                or not isinstance(data.get("v"), str) or not state
                or not hmac.compare_digest(data["s"].encode(), state.encode())):
            raise oidc.LoginError("state")  # нет cookie, просрочена, чужая или state не тот
        if not self._spend_state(data["s"], data["exp"]):
            raise oidc.LoginError("state")
        if q.get("error"):
            raise oidc.LoginError("denied")  # человек отказался на экране Google
        code = q.get("code", "")
        if not code or len(code) > 2048:
            raise oidc.LoginError("exchange")
        token = await self.google.exchange(code, data["v"])
        email = await self.google.verify(token, data["n"])
        row = self.control.admin_by_email(email)
        if row is None:
            raise oidc.LoginError("not_admin")  # почта не админа: в журнал — только причина, без адреса
        return row

    def _denied(self, reason: str) -> None:
        """Отказ: в журнал причина без почты, не больше `DENIED_LOG_MAX` строк за окно в своей группе; сверх — только
        журнал процесса. На сам вход отказы не влияют."""
        log.info("admin: login %s", reason)
        now = self.clock()
        group = "early" if reason in EARLY_REASONS else "checked"
        recent = [t for t in self._denied_at[group] if now - t < DENIED_WINDOW]
        if len(recent) < DENIED_LOG_MAX:
            recent.append(now)
            self.journal.append("vetka", "login_denied", reason)
        self._denied_at[group] = recent

    @staticmethod
    def _drop_oidc(resp: web.Response) -> web.Response:
        resp.set_cookie(OIDC_COOKIE, "", max_age=0, path="/", secure=True, httponly=True, samesite="Lax")
        return resp

    async def login_callback(self, request: web.Request) -> web.Response:
        if not self._google_ready():
            return self._login_off(request, 503)
        try:
            row = await self._google_admin(request)
        except oidc.LoginError as e:
            self._denied(e.reason)
            text, status = {"state": (_T["LOGIN_FAILED"], 400), "exchange": (_T["LOGIN_FAILED"], 502),
                            "denied": (_T["LOGIN_CANCELLED"], 400)}.get(e.reason, (_T["LOGIN_DENIED"], 403))
            return self._drop_oidc(self._gate(request, text, "/login", _T["LOGIN_AGAIN"], status))
        log.info("admin: login ok")
        self.journal.append(f"admin:{row['id']}", "login")
        # Страница с переходом, а не 302: так первый `/` — переход со своей страницы, и `Strict`-cookie уходит
        resp = self._gate(request, _T["LOGIN_DONE"], "/", _T["LOGIN_CONTINUE"],
                          head='<meta http-equiv="refresh" content="0;url=/">')
        resp.set_cookie(COOKIE, self.session.issue(row["id"], row["email"]), max_age=SESSION_TTL, path="/",
                        secure=True, httponly=True, samesite="Strict")
        return self._drop_oidc(resp)

    async def logout(self, request: web.Request) -> web.Response:
        self._log(request, "logout")
        now = self.clock()
        self._out = {n: t for n, t in self._out.items() if t > now}
        self._out[request[SID]] = now + SESSION_TTL  # копия cookie после выхода не действует
        resp = web.Response(status=303, headers={"Location": "/login"})
        resp.set_cookie(COOKIE, "", max_age=0, path="/", secure=True, httponly=True, samesite="Strict")
        return resp

    # --- лента ---------------------------------------------------------------------------------------------------
    def _snapshot(self) -> list[dict]:
        return self.shared.dispatcher.snapshot() if hasattr(self.shared.dispatcher, "snapshot") else []

    def _keeper_line(self) -> str:
        if not self.keeper_configured:
            return _T["KEEPER_OFF"]
        return heirs_mod.keeper_note(self.control, self.clock()) or _T["KEEPER_OK"]

    async def feed(self, request: web.Request) -> web.Response:
        """Главная (LOG-63): сначала то, что ждёт решения, потом здоровье одной строкой, главные числа и события."""
        todo, bad = self._todo(), self._bad()
        body = self._health_row() if bad else ""  # поломка — первой
        body += "" if bad and not todo else ui.card(f'<div class="list-group list-group-flush">{"".join(todo)}</div>' if todo else
                       f'<div class="calm">{self._sign(health_mod.OK)}<div><b>{escape(_T["FEED_CALM"])}</b>'
                       f'<div class="text-secondary">{escape(_T["FEED_CALM_NOTE"])}</div></div></div>',
                       _T["FEED_TODO_H"] if todo else "", flush=True)
        body += "" if bad else self._health_row()
        total, opened = self.control.people_counts()
        month, spent, cap = self.limits.month(), self.limits.pool_spent(), self.limits.pool_warn()
        days = dashboard.month_days(month, self.limits.utc_today())
        dau = reports.hide_few(self.control.dau(dashboard.RANGES[0]))
        today = dau[-1][1]
        shown = self.control.spenders(month) >= reports.K_MIN
        stats = ui.stats([
            (_T["FEED_PEOPLE"], str(total), _T["FEED_OPEN"].format(n=opened), "/people"),
            (_T["FEED_TODAY"], reports.LESS_K if today is None else str(today), _T["FEED_TODAY_NOTE"], "/metrics",
             dashboard.term("dau", _T["FEED_TODAY"])),
            (_T["FEED_WEEK"], dashboard.few(self.control.active_people(7)), "", "/metrics",
             dashboard.term("wau", _T["FEED_WEEK"])),
            *dashboard.month_tiles(self._activity(), "/metrics"),
            (_T["FEED_SPEND"].format(month=_T["MONTHS"][int(month[5:]) - 1]), dashboard.usd(spent) if shown else _T["FEED_HIDDEN"],
             _T["FEED_SPEND_NOTE"].format(days=days, cap=f"{cap:g}") if shown else _T["FEED_HIDDEN_NOTE"].format(days=days), "/spend")], "facts h-100 mb-0")
        spark = ui.card(dashboard.active_chart(dau, small=True), _T["FEED_DAU_H"],
                        side=f'<a href="/metrics">{escape(_T["FEED_DAU_LINK"])}</a>', cls="h-100")
        body += f'<div class="top-row even mb-3">{stats}{spark}</div>'
        _, acts = self.journal.page("acts", limit=FEED_ACTS)
        lines = "".join('<div class="list-group-item event"><span class="text-secondary event-at">'
                        f'{escape(self._stamp(r["at"]))}</span><span>{self._act(r)}</span></div>' for r in acts)
        recent = ui.card(f'<div class="list-group list-group-flush">{lines}</div>' if lines else ui.empty(_T["AUDIT_NONE"]),
                         _T["FEED_ACTS_H"], side=f'<a href="/journal">{escape(_T["FEED_ACTS_LINK"])}</a>', flush=True, cls="h-100")
        body += ui.row([recent, self._notices()], "col-xl-6")
        return self._page(request, _T["FEED_TITLE"], body)

    def _bad(self) -> list[dict]:
        return [i for i in self._health() if i["level"] == health_mod.BAD]

    def _todo(self) -> list[str]:
        """Строки «Нужно решить»: заявки, просьбы продлить, настройки почты. Пусто — решать нечего. Поломки — строкой
        здоровья над ними."""
        def names(words: list[str]) -> str:
            return ", ".join(words[:8]) + (_T["FEED_AND_MORE"].format(n=len(words) - 8) if len(words) > 8 else "")

        def item(icon: str, title: str, note: str, href: str = "", button: str = "") -> str:
            return (f'<div class="list-group-item todo"><span class="todo-icon">{ui.icon(icon)}</span><div class="flex-fill">'
                    f'<b>{escape(title)}</b><div class="text-secondary">{escape(note)}</div></div>'
                    + (f'<a class="btn btn-primary" href="{href}">{escape(button)}</a>' if href else "") + "</div>")

        out = []
        apps = [a.word for a in self.control.pending_applications()]
        if apps:
            out.append(item("user-plus", f'{_T["FEED_APPS"]}: {len(apps)}', names(apps), "/access", _T["FEED_APPS_LINK"]))
        asks = self.control.open_asks()
        if asks:
            out.append(item("message-2", f'{_T["FEED_ASKS"]}: {len(asks)}', names(asks), "/people?f=ask", _T["FEED_ASKS_LINK"]))
        out += [item("adjustments", _T["FEED_SETUP"], text) for text in self._mail_gaps()]
        return out

    def _health_row(self) -> str:
        """Здоровье одной строкой: знак, итог, что сделать при поломке, ссылка. Подробности — на своей странице."""
        items = self._health()
        level = health_mod.overall([i["level"] for i in items])
        look = sum(i["level"] in (health_mod.WARN, health_mod.NONE) for i in items)
        bad = [i for i in items if i["level"] == health_mod.BAD]
        head = _T["HEALTH_TOTAL"][level].format(count=self._points(look), names=", ".join(i["title"] for i in bad[:2]))
        errors = "; ".join(_T["FEED_ERROR"].format(label=loop_owner(lp["label"]), name=loop_title(lp["name"]),
                                                   errors=lp["errors"], last=lp["last_error"])
                           for lp in self._snapshot() if lp["errors"])
        return (f'<a class="health-row card mb-3 lv-{level}" href="{HEALTH_PATH}">{self._sign(level)}<span class="flex-fill">'
                f'<b>{escape(head)}</b>' + (f'<span class="d-block">{escape(bad[0]["todo"])}</span>' if bad else "")
                + f'<span class="text-secondary d-block small">{escape(_T["FEED_KEEPER"])}: {escape(self._keeper_line())}</span>'
                + (f'<span class="text-secondary d-block small">{escape(_T["FEED_ERRORS"])}: {escape(errors)}</span>' if errors else "")
                + f'</span><span class="go">{escape(_T["FEED_HEALTH_LINK"])}</span></a>')

    def _notices(self) -> str:
        items = [f'<div class="list-group-item event"><span class="text-secondary event-at">{escape(self._stamp(n["at"]))}</span>'
                 f'<span class="prose">{escape(n["body"])}</span></div>' for n in self.control.notices()]
        body = f'<div class="list-group list-group-flush">{"".join(items[:FEED_NOTICES])}</div>'
        if len(items) > FEED_NOTICES:
            body += '<div class="card-body py-2">' + ui.fold(_T["MORE"].format(n=len(items) - FEED_NOTICES), (
                f'<div class="list-group list-group-flush">{"".join(items[FEED_NOTICES:])}</div>')) + "</div>"
        return ui.card(body if items else ui.empty(_T["FEED_NOTICES_NONE"]), _T["FEED_NOTICES_H"],
                       side=f'<a href="/heirs">{escape(_T["FEED_HEIRS_LINK"])}</a>', flush=True, cls="h-100")

    def _act(self, r: dict) -> str:
        """Запись журнала одной строкой: «админ №1: добавил ответов — кедр: 100 → 150»."""
        who, action, what = self._journal_words(r["actor"], r["action"], r["obj"])
        return f'{escape(who)}: {escape(action)}' + (f' <span class="text-secondary">{escape(what)}</span>' if what != "—" else "")

    def _mail_gaps(self) -> list[str]:
        """LOG-38: у админа №1 нет почты; почта (Resend) не настроена."""
        out = []
        first = self.control.admins()
        if first and not first[0]["email"]:
            out.append(_T["ADMIN_NO_EMAIL"])
        if self.notify is not None and not self.notify.queue.configured:
            out.append(_T["MAIL_NOT_CONFIGURED"])
        return out

    def _mail_banners(self) -> str:
        return "".join(ui.alert(text, "warning") for text in self._mail_gaps())

    def _stamp(self, ts) -> str:
        """Дата и время в поясе владельца (`LOG_TZ`) — одинаково во всей админке (LOG-63; раньше часть была в UTC)."""
        return datetime.fromtimestamp(ts, self.shared.cfg.tz).strftime("%d.%m.%Y %H:%M") if ts else "—"

    def _zone(self) -> str:
        """Подпись к времени: «Время — GMT+2»."""
        hours = datetime.fromtimestamp(self.clock(), self.shared.cfg.tz).utcoffset().total_seconds() / 3600
        return _T["ZONE"].format(zone=f"{hours:+g}")

    @staticmethod
    def _iso_day(day: str) -> str:
        """`2026-11-01` из базы → «01.11.2026»: даты во всей админке одного вида (LOG-59)."""
        return ".".join(reversed(day.split("-")))

    @staticmethod
    def _month(month: str) -> str:
        """`2026-12` → «декабрь 2026»."""
        y, m = month.split("-")
        return f"{_T['MONTHS'][int(m) - 1]} {y}"

    # --- люди (LOG-63: список на сотни строк, действия — в карточке человека) ------------------------------------------
    # Состояние списка — в адресе: `q` — поиск, `f` — фильтр, `s` и `d` — сортировка, `p` — страница. Карточка — `card`:
    # непрозрачный номер (`Session.person`), чтобы ник не попадал в адрес страницы.
    def _people_rows(self) -> list[dict]:
        out = self.control.admin_people(self.limits.view, self.limits.extra, self.limits.usage)
        for p in out:
            p["stage"] = self._stage(p)
            p["id"] = self.session.person(p["label"])
        return out

    @staticmethod
    def _stage(p: dict) -> str:
        """Этап человека — ключ `STAGES`. «Дневник открыт» — не «пишет»: писал ли человек, админка не показывает."""
        if p["erase_due"] is not None:
            return "erase"
        if p["admitted"]:
            return "open"
        if p["ready"]:
            return "closed"
        if p["step"] is None or p["via"] == "apply" and p["app"] in ("pending", "declined"):
            return {"pending": "apply", "declined": "declined"}.get(p["app"], "invited")
        return "consent" if p["step"] in ("consent", "done") else "intro"

    @staticmethod
    def _people_state(q) -> dict:
        """Параметры списка из адреса или из скрытого поля `back`: незнакомые значения — как будто их нет."""
        state = {"q": " ".join(str(q.get("q", "")).split())[:64], "f": q.get("f", ""), "s": q.get("s", ""), "d": q.get("d", ""),
                 "p": q.get("p", "")}
        if state["f"] not in PEOPLE_FILTERS:
            state["f"] = ""
        if state["s"] not in PEOPLE_SORTS:
            state["s"] = state["d"] = ""
        if state["d"] not in ("asc", "desc"):
            state["d"] = ""
        if not (state["p"].isascii() and state["p"].isdigit() and len(state["p"]) < 7):
            state["p"] = ""
        return state

    def _back(self, raw) -> dict:
        return self._people_state(dict(parse_qsl(str(raw or "")[:400])))

    def _people_body(self, request, state: dict) -> str:
        people = self._people_rows()
        if not people:
            return ui.card(ui.empty(_T["PEOPLE_EMPTY"]) + f'<p class="text-center"><a class="btn btn-primary" href="/access">'
                           f'{escape(_T["PEOPLE_INVITE"])}</a></p>')
        stages = Counter(p["stage"] for p in people)
        body = ui.stats([(_T["PEOPLE_TOTAL"], str(len(people))), (_T["STAGES"]["open"], str(stages["open"])),
                         (_T["PEOPLE_MEET"], str(stages["consent"] + stages["intro"])),
                         (_T["PEOPLE_INVITED"], str(stages["invited"])),
                         (_T["PEOPLE_WAIT"], str(stages["apply"]), "", "/access" if stages["apply"] else "")], "thin")
        keep = {k: state[k] for k in ("q", "s", "d")}
        body += ui.chips([(text, sum(map(PEOPLE_FILTERS[key], people)), ui.link("/people", **keep, f=key), key == state["f"])
                          for key, text in _T["PEOPLE_FILTERS"].items()], _T["FILTER"])
        body += ui.find("/people", state["q"], _T["PEOPLE_FIND"], _T["FIND"], _T["FIND_CLEAR"],
                          {k: state[k] for k in ("f", "s", "d")})
        found = [p for p in people if PEOPLE_FILTERS[state["f"]](p) and self._match(state["q"], p["label"])]
        sort, order = state["s"] or "answers", state["d"] or ("asc" if state["s"] else "desc")
        some = [p for p in found if PEOPLE_SORTS[sort](p) is not None]
        none = [p for p in found if PEOPLE_SORTS[sort](p) is None]  # нет значения — всегда внизу
        found = sorted(sorted(some, key=lambda p: p["label"].lstrip("@").casefold()), key=PEOPLE_SORTS[sort],
                       reverse=order == "desc") + sorted(none, key=lambda p: STAGE_ORDER.index(p["stage"]))
        page = ui.page_of(state["p"], PAGE, len(found))
        now = {**state, "p": page if page > 1 else ""}
        if not found:
            return body + ui.card(ui.empty(_T["NOT_FOUND"]))

        def head(key: str, text: str, cls: str) -> tuple:
            turn = ("asc" if order == "desc" else "desc") if key == sort else PEOPLE_FIRST.get(key, "asc")
            return text, cls, ui.link("/people", **{**state, "p": "", "s": key, "d": turn}), order if key == sort else ""

        cols = [head(key, text, f"c-{key}") for key, text in _T["PEOPLE_HEAD"].items()]
        rows = [(ui.link("/people", **now, card=p["id"]), self._person_cells(p, ui.link("/people", **now, card=p["id"])))
                for p in found[(page - 1) * PAGE:page * PAGE]]
        return (body + ui.hint(escape(_T["PEOPLE_PERIOD"])) + ui.card(ui.listing(cols, rows, "people"), flush=True)
                + ui.pager(page, PAGE, len(found), lambda n: ui.link("/people", **{**state, "p": n}), PAGER))

    @staticmethod
    def _match(query: str, *texts) -> bool:
        """Поиск по части имени: без учёта регистра, «ё» и собаки перед ником."""
        want = query.casefold().replace("ё", "е").lstrip("@")
        return any(want in str(x or "").casefold().replace("ё", "е") for x in texts)

    def _person_cells(self, p: dict, href: str) -> list[str]:
        """Строка списка: имя, этап, Диск, ответы, расход, обновление лимита."""
        u, none = p["usage"], '<span class="text-secondary">—</span>'
        name = f'<a class="who" href="{escape(href)}">{escape(p["label"])}</a>'
        if p["ask"]:
            name += " " + ui.badge(_T["PEOPLE_ASKS"], "warning")
        if p["undelivered"] is not None:
            name += " " + ui.badge(_T["PEOPLE_UNDELIVERED"], "danger")
        stage = self._stage_mark(p["stage"])
        if u is None:
            return [name, stage, none, none, none, none]
        if u["unlimited"]:
            answers = f'<span class="of">{escape(_T["PEOPLE_UNLIMITED"].format(n=u["spent"]))}</span>'
        else:
            of = _T["PEOPLE_OF"].format(spent=u["spent"], allowance=int(u["allowance"]))
            out = p["limit"] == "blocked"
            mark = ' <span class="out-mark">' + escape(_T["PEOPLE_OUT"]) + "</span>" if out else ""
            answers = ui.meter(u["spent"], u["allowance"], of, out=out) + f'<span class="of">{escape(of)}{mark}</span>'
        drive = (f'<span class="yes">{escape(_T["YES"])}</span>' if p["drive"] else f'<span class="text-secondary">{escape(_T["NO"])}</span>')
        money = f'<span>{dashboard.usd(u["usd"])}</span> <span class="text-secondary small">{escape(_T["PEOPLE_SINCE"].format(date=u["since"]))}</span>'
        return [name, stage, drive, answers, money, escape(u["renew_date"])]

    @staticmethod
    def _stage_mark(stage: str) -> str:
        """Этап словом и точкой: цвет — не единственный признак."""
        return f'<span class="stage st-{stage}">{escape(_T["STAGES"][stage])}</span>'

    def _person_body(self, request, p: dict, state: dict) -> str:
        """Карточка человека: те же сведения, что раньше были в строке, и действия с доступом."""
        via = _T["VIA_NICK"] if p["via"] == "nick" else _T["VIA_APPLICATION"].format(state=APP_LABEL.get(p["app"], "—"))
        step = STEP_LABEL.get(p["step"], _T["STEP_NOT_STARTED"] if p["via"] == "nick" else "—")
        facts = [(_T["CARD_STAGE"], self._stage_mark(p["stage"])), (_T["CARD_VIA"], escape(via)), (_T["CARD_STEP"], escape(step)),
                 (_T["CARD_DRIVE"], escape(_T["DRIVE_YES"] if p["drive"] else _T["DRIVE_NO"]))]
        if p["erase_due"] is not None:
            facts.append((_T["CARD_ERASE"], self._erase_cell(p["erase_due"])))
        body = ""
        if p["ask"]:
            body += ui.alert(escape(_T["CARD_ASKS"]), "warning")
        if p["undelivered"] is not None:
            body += ui.alert(escape(_T["ACCESS_UNDELIVERED"].format(date=self._stamp(p["undelivered"]))), "danger")
        if p["app"] == "pending" and p["stage"] == "apply":
            body += ui.alert(f'{escape(_T["CARD_APPLY"])} <a href="/access?{escape(urlencode({"q": p["label"]}))}">'
                             f'{escape(_T["FEED_APPS_LINK"])}</a>', "warning")
        info = ui.card(ui.grid(facts), _T["CARD_ABOUT"], cls="h-100")
        limit = ui.card(self._limit_body(p) if p["usage"] is not None else ui.empty(_T["CARD_NO_LIMIT"]), _T["CARD_LIMIT"],
                        cls="h-100")
        body += ui.row([info, limit], "col-lg-6")
        return body + (self._access_forms(request, p, state) if p["ready"] else "")

    def _limit_body(self, p: dict) -> str:
        """Лимит человека: ответы и $ личного периода (LOG-51: без K_MIN) и когда лимит обновится (LOG-52)."""
        u = p["usage"]
        if u["unlimited"]:
            big, meter = _T["PEOPLE_UNLIMITED"].format(n=u["spent"]), ""
            money = dashboard.usd(u["usd"])
        else:
            big = _T["PEOPLE_ANSWERS"].format(spent=u["spent"], allowance=int(u["allowance"]))
            out = p["limit"] == "blocked"  # и тогда, когда ответы ещё есть, а потолок в $ пройден
            left = LIMIT_LABEL["blocked"] if out else _T["PEOPLE_LEFT"].format(p=u["left"])
            meter = ui.meter(100 if out else 100 - u["left"], 100, left, out=out) + f'<p class="mb-3">{escape(left)}</p>'
            money = _T["PEOPLE_USD"].format(usd=dashboard.usd(u["usd"]), cap=self._money(u["cap"]))
        facts = [(_T["CARD_PERIOD"], escape(_T["CARD_PERIOD_TEXT"].format(since=u["since"], till=u["till"]))),
                 (_T["CARD_USD"], escape(money)),
                 (_T["CARD_RENEW"], escape(_T["CARD_RENEW_TEXT"].format(date=u["renew_date"], days=access_mod.days_text(u["renew_days"]))))]
        if p["extra"]:
            facts.append((_T["CARD_EXTRA"], escape(_T["CARD_EXTRA_YES"])))
        return f'<div class="h2 mb-1">{escape(big)}</div>{meter}' + ui.grid(facts)

    def _erase_cell(self, due) -> str:
        """Этап 10: человек попросил удалить данные — «до 20 декабря» (пояс владельца). Кнопок нет: отменяет только
        сам человек, ускорить нельзя."""
        if due is None:
            return ""
        return escape(_T["ERASE_DUE"].format(date=self._day(due)))

    async def people(self, request: web.Request) -> web.Response:
        state = self._people_state(request.query)
        card = request.query.get("card", "")
        if card:
            for p in self._people_rows():
                if hmac.compare_digest(p["id"].encode(), card.encode()):
                    return self._person_page(request, p, state)
            return self._page(request, _T["PEOPLE_TITLE"], self._people_body(request, state), notice=_T["CARD_MISSING"])
        return self._page(request, _T["PEOPLE_TITLE"], self._people_body(request, state))

    def _person_page(self, request, p: dict, state: dict, notice: str = "") -> web.Response:
        back = f'<a class="btn btn-outline-secondary" href="{escape(ui.link("/people", **state))}">{escape(_T["CARD_BACK"])}</a>'
        return self._page(request, p["label"], self._person_body(request, p, state), notice=notice, side=back)

    # --- LOG-45: «Добавить ответов» и «Безлимит» (LOG-51: в ответах) ---------------------------------------------
    # Оба действия в два шага, как рассылка: форма в строке «Людей» → страница подтверждения с одноразовым токеном
    # (`_remember`, подпись — вид действия, значение и uid) → POST подтверждения через `_once` (двойной клик не
    # применяет второй раз). Журнал: `admin:<номер> extend|unlimited_on|unlimited_off|extra_removed
    # <слово>:<было>><стало>`. «Убрать добавленные ответы» — только у того, у кого есть прибавка этого периода.
    def _access_forms(self, request, p: dict, state: dict) -> str:
        back = urlencode({k: v for k, v in state.items() if v})
        who = (f'<input type="hidden" name="who" value="{escape(p["label"])}">'
               f'<input type="hidden" name="back" value="{escape(back)}">')
        add = self._form(request, "/people/extend", who + (
            f'<input type="text" inputmode="numeric" class="form-control" aria-label="{escape(_T["ADD_LABEL"])}" '
            f'name="answers" value="{self.limits.answers_month()}" size="5">'), _T["ADD_BUTTON"], "primary", "input-group add")
        if p.get("extra"):
            add += self._form(request, "/people/extra-remove", who, _T["REMOVE_BUTTON"], "outline-danger", "mt-3")
        on = not p.get("unlimited")
        switch = self._form(request, "/people/unlimited", who + f'<input type="hidden" name="on" value="{int(on)}">',
                            _T["UNLIMITED_ON_BUTTON"] if on else _T["UNLIMITED_OFF_BUTTON"], "outline-primary")

        def act(title: str, note: str, form: str) -> str:
            return ui.card(f'<p class="text-secondary">{escape(note)}</p>{form}', title, cls="h-100")

        return ui.row([act(_T["ADD_H"], _T["ADD_NOTE"], add), act(_T["UNLIMITED_H"], _T["UNLIMITED_NOTE" if on else "UNLIMITED_NOTE_ON"], switch)],
                      "col-lg-6")

    def _person(self, who: str) -> tuple[int | None, str]:
        """Ник или слово из формы → (uid допущенного человека, «») или (None, текст отказа)."""
        if not who:
            return None, _T["EXTEND_NO_WHO"]
        uid, _ = self.desk.resolve(who.split()[0])
        if uid is None:
            return None, _T["ACCESS_MISSING"]
        if not self.control.guest_ready(uid):  # не допущен или ждёт стирания: доступ не меняем, человеку не пишем
            return None, _T["ACCESS_NOT_READY"]
        return uid, ""

    @staticmethod
    def _money(usd: float) -> str:
        return f"{usd:.2f}".rstrip("0").rstrip(".")

    def _people(self, request, notice: str) -> web.Response:
        """Итог действия — на карточке того же человека; кто это, неизвестно — в списке."""
        who, state = str(request[FORM].get("who", "")), self._back(request[FORM].get("back"))
        for p in self._people_rows() if who else ():
            if p["label"] == who:
                return self._person_page(request, p, state, notice)
        return self._page(request, _T["PEOPLE_TITLE"], self._people_body(request, state), notice=notice)

    def _called(self, request, uid: int) -> str:
        """Как человек назван на странице, с которой пришла форма: ник или слово; не сошлось — его слово."""
        who = str(request[FORM].get("who", "")).strip()
        return who if who and self.desk.resolve(who.split()[0])[0] == uid else self.desk.word(uid)

    def _confirm_person(self, request, title: str, text: str, action: str, hidden: dict[str, str], kind: str = "primary"):
        """Подтверждение действия с человеком: имя — в заголовке, «Отмена» возвращает на его карточку."""
        who, back = str(request[FORM].get("who", "")).strip(), str(request[FORM].get("back", ""))
        state, word = self._back(back), self.desk.word(self.desk.resolve(who.split()[0])[0])
        if word != who:  # у приглашённого по нику в журнал идёт слово, а не ник
            text += "\n" + _T["CONFIRM_JOURNAL_WORD"].format(word=word)
        return self._confirm(request, f"{title}: {who}", text, action, {
            **hidden, "who": who, "back": urlencode({k: v for k, v in state.items() if v})},
            back=ui.link("/people", **state, card=self.session.person(who)), kind=kind)

    def _confirm(self, request, title: str, text: str, action: str, hidden: dict[str, str], back: str = "/people",
                 kind: str = "primary") -> web.Response:
        inner = "".join(f'<input type="hidden" name="{k}" value="{escape(v)}">' for k, v in hidden.items())
        form = self._form(request, action, inner, _T["CONFIRM_BUTTON"], kind)
        return self._page(request, title, self._decide(f'<div class="prose measure">{escape(text)}</div>', form, back))

    @staticmethod
    def _decide(body: str, form: str, back: str, status: str = "warning") -> str:
        """Карточка подтверждения: что произойдёт, кнопка действия и отдельно «Отмена»."""
        return ui.card(f'{body}<div class="d-flex flex-wrap gap-2 mt-4">{form}'
                       f'<a class="btn btn-outline-secondary" href="{escape(back)}">{_T["CANCEL"]}</a></div>', status=status)

    @staticmethod
    def _answers(raw) -> int | None:
        """Число ответов из формы «Добавить ответов» (LOG-51): целое в `limits.ADD_RANGE`."""
        text = str(raw or "").strip()
        if not text.isdigit() or len(text) > 6:
            return None
        n = int(text)
        return n if limits_mod.ADD_RANGE[0] <= n <= limits_mod.ADD_RANGE[1] else None

    def _cap_of(self, answers: float) -> str:
        """Скрытый $-потолок для `answers` ответов периода — как `Limits.cap_usd`."""
        return self._money(self.limits.cap_month() * answers / self.limits.answers_month())

    async def extend(self, request: web.Request) -> web.Response:
        """«Добавить ответов», шаг 1: ничего не меняет — страница подтверждения: ответы периода и скрытый $-потолок
        до и после, до какого числа действует прибавка. Заменила одноразовую кнопку «Продлить»: число задаётся, по
        умолчанию — норма периода."""
        form = request[FORM]
        uid, notice = self._person(str(form.get("who", "")).strip())
        if uid is None:
            return self._people(request, notice)
        n = self._answers(form.get("answers", ""))
        if n is None:
            return self._people(request, _T["ADD_BAD"].format(lo=limits_mod.ADD_RANGE[0], hi=limits_mod.ADD_RANGE[1]))
        before = self.limits.month_answers(uid)
        text = _T["ADD_CONFIRM"].format(word=self._called(request, uid), n=n, before=before, after=before + n,
                                        cap_before=self._cap_of(before), cap_after=self._cap_of(before + n),
                                        date=self.limits.renew_info(uid)[1])
        if self.limits.unlimited(uid):
            text += "\n" + _T["ADD_UNLIMITED_NOTE"]
        text += "\n" + _T["ADD_PERSON_NOTE"]
        token = self._remember(str(n), "", [uid], "extend")
        return self._confirm_person(request, _T["ADD_CONFIRM_TITLE"], text, "/people/extend/confirm",
                             {"token": token, "answers": str(n)})

    async def extend_confirm(self, request: web.Request) -> web.Response:
        """«Добавить ответов», шаг 2: токен живой и подписан тем же числом и тем же человеком — прибавка, сообщение
        человеку, метрика, журнал. Повтор того же POST показывает итог первого."""
        form = request[FORM]
        token = str(form.get("token", ""))
        if not 16 <= len(token) <= 64:
            return self._people(request, _T["ACCESS_STALE"])
        return self._people(request, await self._once(f"extend:{token}", lambda: self._add(request, token, form)))

    async def _add(self, request, token: str, form) -> str:
        n = self._answers(form.get("answers", ""))
        pending = self._take(token, str(n) if n is not None else "", "extend")
        if pending is None or n is None:
            return _T["ACCESS_STALE"]
        uid = pending["uids"][0]
        if not self.control.guest_ready(uid):
            return _T["ACCESS_NOT_READY"]
        res = await self.desk.add(uid, n, request[WHO])
        word = self.desk.word(uid)
        log.info("admin: extend")
        self._log(request, "extend", f"{word}:{res['before']}>{res['after']}")
        return _T["ADD_DONE" if res["sent"] else "ADD_DONE_NOT_SENT"].format(word=self._called(request, uid), n=n,
                                                                             after=res["after"])

    async def unlimited(self, request: web.Request) -> web.Response:
        """«Безлимит», шаг 1: ничего не меняет — страница подтверждения: что перестанет или снова начнёт действовать."""
        form = request[FORM]
        uid, notice = self._person(str(form.get("who", "")).strip())
        if uid is None:
            return self._people(request, notice)
        on = form.get("on") == "1"
        limit = self.limits.month_answers(uid)
        text = _T["UNLIMITED_ON_CONFIRM" if on else "UNLIMITED_OFF_CONFIRM"].format(
            word=self._called(request, uid), limit=limit, spent=self.limits.answers_spent(uid), cap=self._cap_of(limit))
        value = "on" if on else "off"
        token = self._remember(value, "", [uid], "unlimited")
        return self._confirm_person(request, _T["UNLIMITED_CONFIRM_TITLE"], text, "/people/unlimited/confirm",
                             {"token": token, "on": value})

    async def unlimited_confirm(self, request: web.Request) -> web.Response:
        form = request[FORM]
        token = str(form.get("token", ""))
        if not 16 <= len(token) <= 64:
            return self._people(request, _T["ACCESS_STALE"])
        return self._people(request, await self._once(f"unlimited:{token}",
                                                      lambda: self._switch(request, token, form)))

    async def _switch(self, request, token: str, form) -> str:
        value = str(form.get("on", ""))
        pending = self._take(token, value, "unlimited")
        if pending is None or value not in ("on", "off"):
            return _T["ACCESS_STALE"]
        uid, on = pending["uids"][0], value == "on"
        if not self.control.guest_ready(uid):
            return _T["ACCESS_NOT_READY"]
        res = await self.desk.unlimited(uid, on, request[WHO])
        word = self.desk.word(uid)
        if not res["changed"]:
            return _T["UNLIMITED_SAME_ON" if on else "UNLIMITED_SAME_OFF"].format(word=self._called(request, uid))
        log.info("admin: unlimited %s", value)
        self._log(request, f"unlimited_{value}", f"{word}:{'off>on' if on else 'on>off'}")
        key = ("UNLIMITED_ON_DONE" if on else "UNLIMITED_OFF_DONE") + ("" if res["sent"] else "_NOT_SENT")
        return _T[key].format(word=self._called(request, uid))

    async def extra_remove(self, request: web.Request) -> web.Response:
        """«Убрать добавленные ответы», шаг 1: ничего не меняет — страница подтверждения: прибавка, ответы периода до
        и после, сколько осталось бы. Токен подписан числом прибавки: изменилось — устарел."""
        form = request[FORM]
        uid, notice = self._person(str(form.get("who", "")).strip())
        if uid is None:
            return self._people(request, notice)
        extra = self.limits.extra(uid)
        if extra <= 0:
            return self._people(request, _T["REMOVE_NONE"].format(word=self._called(request, uid)))
        before = self.limits.month_answers(uid)
        after, spent = before - extra, self.limits.answers_spent(uid)
        text = _T["REMOVE_CONFIRM"].format(word=self._called(request, uid), extra=extra, before=before, after=after,
                                           spent=spent, left=max(0, after - spent))
        token = self._remember(str(extra), "", [uid], "extra_removed")
        return self._confirm_person(request, _T["REMOVE_CONFIRM_TITLE"], text, "/people/extra-remove/confirm",
                             {"token": token, "answers": str(extra)}, kind="danger")

    async def extra_remove_confirm(self, request: web.Request) -> web.Response:
        form = request[FORM]
        token = str(form.get("token", ""))
        if not 16 <= len(token) <= 64:
            return self._people(request, _T["ACCESS_STALE"])
        return self._people(request, await self._once(f"extra_removed:{token}",
                                                      lambda: self._remove(request, token, form)))

    async def _remove(self, request, token: str, form) -> str:
        pending = self._take(token, str(form.get("answers", "")), "extra_removed")
        if pending is None:
            return _T["ACCESS_STALE"]
        uid = pending["uids"][0]
        if not self.control.guest_ready(uid):
            return _T["ACCESS_NOT_READY"]
        word = self.desk.word(uid)
        if str(self.limits.extra(uid)) != str(form.get("answers", "")):  # прибавка изменилась после подтверждения
            return _T["ACCESS_STALE"]
        res = await self.desk.remove_extra(uid, request[WHO])
        if res is None:
            return _T["REMOVE_NONE"].format(word=self._called(request, uid))
        log.info("admin: extra removed")
        self._log(request, "extra_removed", f"{word}:{res['before']}>{res['after']}")
        key = "REMOVE_DONE" if res["sent"] else "REMOVE_DONE_NOT_SENT"
        if res.get("unlimited"):  # безлимит включён: для человека ничего не изменилось, ему не писали
            key = "REMOVE_DONE_UNLIMITED"
        return _T[key].format(word=self._called(request, uid), after=res["after"])

    # --- приглашения и заявки --------------------------------------------------------------------------------
    def _access_body(self, request) -> str:
        nick = (f'<input type="text" class="form-control" name="arg" placeholder="{escape(_T["NICK_PLACEHOLDER"])}" '
                'aria-label="{label}" autocapitalize="none" autocorrect="off" spellcheck="false" required>')
        pending = self.control.pending_applications()
        q = " ".join(request.query.get("q", "").split())[:64]
        found = [a for a in pending if self._match(q, a.word)]
        page = ui.page_of(request.query.get("p", ""), PAGE, len(found))
        now, rows = self.clock(), []
        for a in found[(page - 1) * PAGE:page * PAGE]:
            word = f'<input type="hidden" name="arg" value="{escape(a.word)}">'
            rows.append(("", [f"<b>{escape(a.word)}</b>", self._day(a.created_at), escape(duration(now - a.created_at)),
                              '<div class="acts">' + self._form(request, "/access/approve", word, _T["APPROVE_BUTTON"])
                              + self._reveal(_T["DECLINE_BUTTON"], _T["DECLINE_WARN"], self._form(
                                  request, "/access/decline", word, _T["DECLINE_CONFIRM"], "danger")) + "</div>"]))
        head = _T["ACCESS_HEAD"]
        table = ui.listing([(head[0], "c-name"), (head[1], "c-date"), (head[2], "c-mid"), (head[3], "c-act")], rows, "access")
        find = (ui.find("/access", q, _T["ACCESS_FIND"], _T["FIND"], _T["FIND_CLEAR"], {})
                if len(pending) > 10 or q else "")
        wait = (find + ui.card(table if rows else ui.empty(_T["NOT_FOUND"] if pending else _T["NO_APPLICATIONS"]),
                               f'{_T["PENDING_H"]}: {len(pending)}' if pending else _T["PENDING_H"], flush=True)
                + ui.pager(page, PAGE, len(found), lambda n: ui.link("/access", q=q, p=n), PAGER))
        return wait + ui.row([
            ui.card(f'<p class="text-secondary">{escape(_T["INVITE_NOTE"])}</p>' + self._form(
                request, "/access/invite", nick.format(label=escape(_T["INVITE_H"])), _T["INVITE_BUTTON"],
                cls="input-group"), _T["INVITE_H"], cls="h-100"),
            ui.card(f'<p class="text-secondary">{escape(_T["UNINVITE_NOTE"])}</p>' + self._form(
                request, "/access/uninvite", nick.format(label=escape(_T["UNINVITE_H"])),
                _T["UNINVITE_BUTTON"], "outline-danger", "input-group"), _T["UNINVITE_H"], cls="h-100")])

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

    # --- промокоды (LOG-50) ------------------------------------------------------------------------------------
    NOTE_MAX = 100  # знаков в заметке «кому выдан»

    def _promo_link(self, row: dict) -> str:
        if not promo_mod.linkable(row["code"]):
            return escape(_T["PROMO_NO_LINK"])
        return escape(f"{bots.link()}?start={promo_mod.LINK_PREFIX}{row['code']}")

    def _promo_words(self, row: dict) -> tuple[str, str, str, str]:
        """Вид, применения, срок и состояние кода — словами."""
        kind = _T["PROMO_KIND"][row["kind"]].format(n=row["convs"], months=row["months"])
        uses = (_T["PROMO_USES"].format(n=row["uses"], m=row["max_uses"]) if row["max_uses"] is not None
                else _T["PROMO_USES_FREE"].format(n=row["uses"]))
        until = _T["PROMO_UNTIL"].format(day=self._iso_day(row["until_day"])) if row["until_day"] else _T["PROMO_NO_UNTIL"]
        state = ui.badge(_T["PROMO_ON"] if row["active"] else _T["PROMO_OFF_STATE"],
                         "success" if row["active"] else "secondary")
        return escape(kind), escape(uses), escape(until), state

    def _promo_card(self, request, row: dict) -> str:
        """Карточка кода: ссылка, всё о нём и действия. Правка — под раскрытием."""
        month = self.limits.month()
        kind, uses, until, state = self._promo_words(row)
        n, usd = self.control.promo_draws_by_code(month).get(row["id"], (0, 0.0))  # LOG-50: за календарный месяц UTC
        events = self.control.events()
        f = {r["code"]: r for r in reports.promo(events, self.control.life(), reports.active_windows(events))}.get(row["norm"])
        head = _T["PROMO_HEAD"]
        if f:
            names = _T["PROMO_FUNNEL_HEAD"]
            steps = ui.grid([(names[0], str(f["applied"])), (names[1], escape(reports._exact(f["first"])))] + [
                (name, escape(reports._exact(f[k])), dashboard.term("promo_" + k, name)) for name, k in zip(names[2:], ("d7", "d30"))])
        else:
            steps = ui.empty(_T["PROMO_NO_FUNNEL"])
        url = self._promo_link(row)
        copy = (f'<button type="button" class="btn btn-outline-primary" data-copy="{url}" data-done="{escape(_T["COPIED"])}" hidden>'
                f'{escape(_T["COPY"])}</button>' if promo_mod.linkable(row["code"]) else "")
        cid = f'<input type="hidden" name="id" value="{row["id"]}">'
        about = ui.grid([(head["note"], escape(row["note"] or "—")), (head["kind"], kind), (head["uses"], uses), (head["until"], until),
                         (head["who"], escape(_T["PROMO_NEW_ONLY"] if row["new_only"] else _T["PROMO_FOR_ALL"])),
                         (self._promo_spend_head(), escape(_T["PROMO_SPEND"].format(n=n, usd=f"{usd:.2f}")))])
        toggle = self._form(request, "/promo/toggle", cid + f'<input type="hidden" name="on" value="{0 if row["active"] else 1}">',
                            _T["PROMO_OFF_BUTTON"] if row["active"] else _T["PROMO_ON_BUTTON"], "outline-secondary")
        revoke = self._form(request, "/promo/revoke", cid, _T["PROMO_REVOKE_BUTTON"], "outline-danger")
        edit = ui.fold(_T["PROMO_EDIT_BUTTON"], '<div class="pt-3">' + self._form(
            request, "/promo/edit", self._promo_fields(request, row, row), _T["PROMO_SAVE_BUTTON"]) + "</div>", "big")
        return (ui.card(f'<div class="stat-label">{escape(head["link"])}</div><div class="copy mb-3"><span class="prose">{url}</span>{copy}</div>'
                        f'{about}<div class="d-flex flex-wrap gap-2 mt-4">{toggle}{revoke}</div>', _T["PROMO_ABOUT"], side=state, cls="promo")
                + ui.card(steps, _T["PROMO_FUNNEL_H"]) + ui.card(edit))

    def _promo_fields(self, request, values: dict, edit: dict | None = None) -> str:
        """Поля формы кода; `edit` — строка кода (код не меняется, в форме — номер)."""
        v = {k: "" if x is None else str(x) for k, x in values.items()}
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", v.get("until_day", "")):
            v["until_day"] = self._iso_day(v["until_day"])
        kind = v.get("kind") or promo_mod.STOCK

        def text(name: str, label: str, attrs: str = "") -> str:
            return ui.field(label, f'<input type="text" class="form-control" name="{name}"{attrs} '
                                   f'value="{escape(v.get(name, ""))}"{" required" if name in ("code", "convs") else ""}>')

        if edit is None:
            head = text("code", _T["PROMO_FIELD_CODE"], ' maxlength="12"')
            radios = "".join(ui.check("radio", "kind", k, label, kind == k) for k, label in (
                (promo_mod.STOCK, _T["PROMO_FIELD_STOCK"]), (promo_mod.MONTHLY, _T["PROMO_FIELD_MONTHLY"])))
            radios = (f'<fieldset class="mb-3"><legend class="form-label">{escape(_T["PROMO_FIELD_KIND"])}</legend>'
                      f'{radios}</fieldset>')
        else:
            head, radios = f'<input type="hidden" name="id" value="{edit["id"]}">', ""
        lo, hi = promo_mod.CONVS_RANGE
        mlo, mhi = promo_mod.MONTHS_RANGE
        num = ' inputmode="numeric"'
        pair = [text("convs", _T["PROMO_FIELD_CONVS"].format(lo=lo, hi=hi), num),
                text("months", _T["PROMO_FIELD_MONTHS"].format(lo=mlo, hi=mhi), num),
                text("max_uses", _T["PROMO_FIELD_MAX"], num), text("until_day", _T["PROMO_FIELD_UNTIL"])]
        note = text("note", _T["PROMO_FIELD_NOTE"], f' maxlength="{self.NOTE_MAX}"')
        return ((ui.columns([head, note]) + radios if edit is None else head + note)
                + ui.columns(pair) + '<div class="mb-3">'
                + ui.check("checkbox", "new_only", "1", _T["PROMO_FIELD_NEW"], v.get("new_only") in ("1", "True")) + "</div>")

    def _promo_spend_head(self) -> str:
        """«Расход за декабрь, с 13 по 16»: расход по кодам — за календарный месяц UTC."""
        month = self.limits.month()
        return _T["PROMO_HEAD"]["spend"].format(month=_T["MONTHS"][int(month[5:]) - 1],
                                                days=dashboard.month_days(month, self.limits.utc_today()))

    def _promo_list(self, request) -> str:
        """Список кодов (LOG-63): фильтр и поиск — в адресе, действия — в карточке кода."""
        rows, post = self.control.promo_list(), request.method != "GET"
        intro = ui.card(ui.fold(_T["PROMO_INTRO_H"], f'<p class="measure mb-0 pt-2">{escape(_T["PROMO_INTRO"])}</p>', "big"))
        if not rows:
            return ui.card(ui.empty(_T["PROMO_EMPTY"])) + intro
        q = "" if post else " ".join(request.query.get("q", "").split())[:64]
        f = request.query.get("f", "") if not post and request.query.get("f") in ("on", "off") else ""
        kept = {"": lambda r: True, "on": lambda r: r["active"], "off": lambda r: not r["active"]}
        found = [r for r in rows if kept[f](r) and self._match(q, r["code"], r["note"])]
        page = ui.page_of(request.query.get("p", ""), PAGE, len(found))
        spend = self.control.promo_draws_by_code(self.limits.month())
        body = ui.chips([(text, sum(map(kept[key], rows)), ui.link("/promo", q=q, f=key), key == f)
                         for key, text in _T["PROMO_FILTERS"].items()], _T["FILTER"])
        if len(rows) > 10 or q:
            body += ui.find("/promo", q, _T["PROMO_FIND"], _T["FIND"], _T["FIND_CLEAR"], {"f": f})
        head = _T["PROMO_HEAD"]
        cols = [(head["code"], "c-name"), (head["note"], "c-note"), (head["kind"], "c-mid c-kind"), (head["uses"], "c-n"),
                (head["until"], "c-mid"), (self._promo_spend_head(), "c-n c-spend"), (head["state"], "c-state")]
        table = []
        for r in found[(page - 1) * PAGE:page * PAGE]:
            kind, uses, until, state = self._promo_words(r)
            href = ui.link("/promo", edit=r["id"])
            table.append((href, [f'<a class="who" href="{href}">{escape(r["code"])}</a>', escape(r["note"] or "—"), kind, uses, until,
                                 dashboard.usd(spend.get(r["id"], (0, 0.0))[1]), state]))
        return (body + ui.card(ui.listing(cols, table, "promos") if table else ui.empty(_T["NOT_FOUND"]), flush=True)
                + ui.pager(page, PAGE, len(found), lambda n: ui.link("/promo", q=q, f=f, p=n), PAGER) + intro)

    def _promo_page(self, request, notice: str = "", values: dict | None = None, row: dict | None = None) -> web.Response:
        """Список кодов; `values` — форма нового кода; `row` — карточка кода."""
        back = f'<a class="btn btn-outline-secondary" href="/promo">{escape(_T["PROMO_BACK"])}</a>'
        if row is not None:
            return self._page(request, _T["PROMO_CODE_H"].format(code=row["code"]), self._promo_card(request, row), notice=notice, side=back)
        if values is not None:
            form = ui.card(
                ui.alert(escape(_T["PROMO_WORD_NOTE"]), "warning")
                + self._form(request, "/promo/new", self._promo_fields(request, values), _T["PROMO_CREATE_BUTTON"]),
                side=self._form(request, "/promo/generate", "", _T["PROMO_GENERATE_BUTTON"], "outline-primary"), title=_T["PROMO_FORM_H"])
            return self._page(request, _T["PROMO_NEW_H"], form, notice=notice, side=back)
        new = f'<a class="btn btn-primary" href="/promo?new=1">{escape(_T["PROMO_NEW_H"])}</a>'
        return self._page(request, _T["PROMO_TITLE"], self._promo_list(request), notice=notice, side=new)

    async def promo_page(self, request: web.Request) -> web.Response:
        if request.query.get("new"):
            return self._promo_page(request, values={"convs": 10})
        number = self._int(request.query.get("edit", ""))
        row = self.control.promo_get(number) if number is not None else None
        return self._promo_page(request, _T["PROMO_MISSING"] if number is not None and row is None else "", row=row)

    async def promo_generate(self, request: web.Request) -> web.Response:
        """«Сгенерировать»: ничего не создаёт — форма нового кода со случайным кодом без похожих 0/O и 1/I."""
        code = promo_mod.generate(lambda n: self.control.promo_by_norm(n) is not None)
        return self._promo_page(request, values={"code": code, "convs": 10})

    @staticmethod
    def _promo_values(form) -> dict:
        return {k: str(form.get(k, "")).strip() for k in ("code", "note", "kind", "convs", "months", "max_uses",
                                                          "until_day", "new_only")}

    def _promo_parse(self, v: dict, kind: str) -> dict | None:
        """Поля формы → значения для `control`; что-то не так — None."""
        convs, months, max_uses = self._int(v["convs"]), self._int(v["months"] or "0"), None
        if convs is None or not promo_mod.CONVS_RANGE[0] <= convs <= promo_mod.CONVS_RANGE[1]:
            return None
        if kind == promo_mod.MONTHLY:
            if months is None or not promo_mod.MONTHS_RANGE[0] <= months <= promo_mod.MONTHS_RANGE[1]:
                return None
        else:
            months = 0
        if v["max_uses"]:
            max_uses = self._int(v["max_uses"])
            if max_uses is None or not 1 <= max_uses <= 100_000:
                return None
        until = v["until_day"] or None
        if until is not None:
            if re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", until):  # LOG-59: в форме — ДД.ММ.ГГГГ; прежний вид тоже принимаем
                until = "-".join(reversed(until.split(".")))
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", until):
                return None
            try:
                time.strptime(until, "%Y-%m-%d")
            except ValueError:
                return None
        note = "".join(ch for ch in v["note"] if ch.isprintable())[:self.NOTE_MAX]
        return {"note": note, "convs": convs, "months": months, "max_uses": max_uses, "until_day": until,
                "new_only": v["new_only"] == "1"}

    def _promo_bad(self) -> str:
        return _T["PROMO_BAD_FIELDS"].format(clo=promo_mod.CONVS_RANGE[0], chi=promo_mod.CONVS_RANGE[1],
                                             mlo=promo_mod.MONTHS_RANGE[0], mhi=promo_mod.MONTHS_RANGE[1])

    async def promo_new(self, request: web.Request) -> web.Response:
        v = self._promo_values(request[FORM])
        norm = promo_mod.norm(v["code"])
        if norm is None:
            return self._promo_page(request, _T["PROMO_BAD_CODE"], v)
        kind = v["kind"] if v["kind"] in promo_mod.KINDS else promo_mod.STOCK
        fields = self._promo_parse(v, kind)
        if fields is None:
            return self._promo_page(request, self._promo_bad(), v)
        code = v["code"].strip()
        if self.control.promo_create(code, norm, kind=kind, by=request[WHO], **fields) is None:
            return self._promo_page(request, _T["PROMO_TAKEN"].format(code=code), v)
        log.info("admin: promo create")
        self._log(request, "promo_create", f"promo:{norm}")
        return self._promo_page(request, _T["PROMO_CREATED"].format(code=code), row=self.control.promo_by_norm(norm))

    def _promo_row_of(self, form) -> dict | None:
        return self.control.promo_get(self._int(str(form.get("id", ""))))

    async def promo_edit(self, request: web.Request) -> web.Response:
        form = request[FORM]
        row = self._promo_row_of(form)
        if row is None:
            return self._promo_page(request, _T["PROMO_MISSING"])
        fields = self._promo_parse(self._promo_values(form), row["kind"])
        if fields is None:
            return self._promo_page(request, self._promo_bad(), row=row)
        self.control.promo_edit(row["id"], **fields)
        log.info("admin: promo edit")
        self._log(request, "promo_edit", f"promo:{row['norm']}")
        return self._promo_page(request, _T["PROMO_SAVED"].format(code=row["code"]), row=self.control.promo_get(row["id"]))

    async def promo_toggle(self, request: web.Request) -> web.Response:
        form = request[FORM]
        row = self._promo_row_of(form)
        if row is None:
            return self._promo_page(request, _T["PROMO_MISSING"])
        on = form.get("on") == "1"
        if not self.control.promo_set_active(row["id"], on):
            return self._promo_page(request, _T["PROMO_SAME"].format(code=row["code"]), row=row)
        log.info("admin: promo %s", "on" if on else "off")
        self._log(request, "promo_on" if on else "promo_off", f"promo:{row['norm']}")
        return self._promo_page(request, _T["PROMO_TURNED_ON" if on else "PROMO_TURNED_OFF"].format(code=row["code"]),
                                row=self.control.promo_get(row["id"]))

    async def promo_revoke(self, request: web.Request) -> web.Response:
        """«Снять у всех», шаг 1: ничего не меняет — страница подтверждения с одноразовым токеном."""
        row = self._promo_row_of(request[FORM])
        if row is None:
            return self._promo_page(request, _T["PROMO_MISSING"])
        n = self.control.promo_holders(row["id"])
        if not n:
            return self._promo_page(request, _T["PROMO_REVOKE_NONE"].format(code=row["code"]), row=row)
        token = self._remember(str(row["id"]), "", [], "promo_revoke")
        return self._confirm(request, _T["PROMO_REVOKE_TITLE"],
                             _T["PROMO_REVOKE_CONFIRM"].format(code=row["code"], n=n), "/promo/revoke/confirm",
                             {"token": token, "id": str(row["id"])}, back=f"/promo?edit={row['id']}", kind="danger")

    async def promo_revoke_confirm(self, request: web.Request) -> web.Response:
        """«Снять у всех», шаг 2: повтор того же POST не снимает второй раз и показывает итог первого."""
        form = request[FORM]
        token = str(form.get("token", ""))
        if not 16 <= len(token) <= 64:
            return self._promo_page(request, _T["PROMO_STALE"])
        return self._promo_page(request, await self._once(f"promo_revoke:{token}",
                                                          lambda: self._promo_revoke(request, token, form)),
                                row=self._promo_row_of(form))

    async def _promo_revoke(self, request, token: str, form) -> str:
        pending = self._take(token, str(form.get("id", "")), "promo_revoke")
        row = self._promo_row_of(form)
        if pending is None or row is None:
            return _T["PROMO_STALE"]
        res = await self.desk.promo_revoke(row["id"])
        log.info("admin: promo revoke")
        self._log(request, "promo_revoke", f"promo:{row['norm']}")
        return _T["PROMO_REVOKED"].format(code=row["code"], **res)

    # --- LOG-74: генератор ссылок ---------------------------------------------------------------------------------
    def _links_stats(self) -> dict:
        """Acquisition по ссылкам (`reports.links`) — те же ячейки и та же защита от вычитания, что в «Метриках»."""
        return reports.links(self.control.events(), self.control.life(), self.links.places(),
                             [s["id"] for s in self.links.sources()])

    def _links_data(self, events: list[dict]) -> dict:
        """Для таблицы ссылок в «Метриках» (`dashboard.links_table`): строки, источники и их размещения."""
        places, sources = self.links.places(), self.links.sources()
        by_source: dict[int, list[tuple[int, str]]] = {}
        for p in places:
            by_source.setdefault(p["source_id"], []).append((p["id"], p["name"]))
        return {"rows": reports.links(events, self.control.life(), places, [s["id"] for s in sources]),
                "sources": [(s["id"], s["name"]) for s in sources], "places": by_source}

    @staticmethod
    def _installs(row: dict | None) -> str:
        if row is None or row["people"] == 0:
            return "0"
        if row["hidden"]:
            return f'<span class="text-secondary">{escape(reports._T["LESS_K"] if row["people"] is None else reports._T["GUARDED"])}</span>'
        return str(row["people"])

    def _link_by(self, by: int | None) -> str:
        return _T["LINKS_BY_VETKA"] if by is None else _T["JOURNAL_ACTOR"].format(n=by)

    def _link_copy(self, title: str, note: str, url: str, qr_href: str, kind: str) -> str:
        """Одна из двух ссылок: чёткая подпись, куда ведёт, сама ссылка, своя «Копировать» и свой QR."""
        return (f'<section class="link-out link-{kind}" aria-label="{escape(title)}"><div class="link-out-head">'
                f'{ui.icon("send" if kind == "bot" else "link")}<h3 class="h3 mb-0">{escape(title)}</h3></div>'
                f'<p class="text-secondary mb-2">{escape(note)}</p><div class="link-url"><code>{escape(url)}</code></div>'
                f'<div class="d-flex flex-wrap gap-2 mt-2"><button type="button" class="btn btn-primary" data-copy="{escape(url)}" '
                f'data-done="{escape(_T["COPIED"])}" aria-label="{escape(_T["LINKS_COPY_ARIA"].format(what=title))}" hidden>'
                f'{escape(_T["COPY"])}</button><a class="btn btn-outline-secondary" href="{escape(qr_href)}" download>'
                f'{escape(_T["LINKS_QR"])}</a></div></section>')

    def _link_card(self, request, row: dict) -> str:
        bot = bots.NAMES[bots.main_key()]
        outs = (self._link_copy(_T["LINKS_BOT_H"], _T["LINKS_BOT_NOTE"].format(bot=bot), links_mod.bot_link(row["code"]),
                                ui.link("/links/qr", id=row["id"], to="bot"), "bot")
                + self._link_copy(_T["LINKS_SITE_H"], _T["LINKS_SITE_NOTE"], links_mod.site_link(row["code"]),
                                  ui.link("/links/qr", id=row["id"], to="site"), "site"))
        head = _T["LINKS_HEAD"]
        stats = self._links_stats()["places"].get(row["id"])
        about = ui.grid([(head["source"], escape(row["source_name"])), (head["place"], escape(row["name"])),
                         (head["code"], f'<code>{escape(row["code"])}</code>'), (head["note"], escape(row["note"] or "—")),
                         (head["created"], self._stamp(row["created_at"])), (head["by"], escape(self._link_by(row["created_by"]))),
                         (head["installs"], self._installs(stats))])
        button = (f'<p class="text-secondary small mt-3 mb-0">{escape(_T["LINKS_BUTTON_NOTE"].format(button=row["button"]))}</p>'
                  if row["button"] else "")
        pid = f'<input type="hidden" name="id" value="{row["id"]}">'

        def text(name: str, label: str, value: str, size: int, note: str = "") -> str:
            return ui.field(label, f'<input type="text" class="form-control" name="{name}" value="{escape(value)}" '
                                   f'maxlength="{size}">', note)

        options = "".join(f'<option value="{s["id"]}"{" selected" if s["id"] == row["source_id"] else ""}>{escape(s["name"])}</option>'
                          for s in self.links.sources())
        sid = f'<input type="hidden" name="source" value="{row["source_id"]}">'
        edit = (self._form(request, "/links/rename", pid + text("name", _T["LINKS_RENAME"], row["name"], links_mod.NAME_MAX),
                           _T["LINKS_SAVE"], "outline-primary")
                + self._form(request, "/links/move", pid + ui.field(_T["LINKS_MOVE"], f'<select class="form-select" name="source">'
                                                                                       f'{options}</select>'),
                             _T["LINKS_SAVE"], "outline-primary")
                + self._form(request, "/links/note", pid + text("note", _T["LINKS_FIELD_NOTE"], row["note"], links_mod.NOTE_MAX),
                             _T["LINKS_SAVE"], "outline-primary")
                + self._form(request, "/links/source/rename", pid + sid + text(
                    "name", _T["LINKS_SOURCE_RENAME"].format(source=row["source_name"]), row["source_name"], links_mod.NAME_MAX,
                    _T["LINKS_SOURCE_RENAME_NOTE"]), _T["LINKS_SAVE"], "outline-primary"))
        return (f'<div class="link-outs mb-3">{outs}</div>'
                + ui.card(about + button, _T["LINKS_ABOUT_H"])
                + ui.card(ui.fold(_T["LINKS_EDIT_H"], f'<div class="link-edit pt-3">{edit}</div>', "big")
                          + f'<p class="text-secondary small mt-3 mb-0">{escape(_T["LINKS_NO_DELETE"])}</p>'))

    def _link_form(self, request, values: dict) -> str:
        sources = self.links.sources()
        chosen = values.get("source", "")
        options = (f'<option value="">{escape(_T["LINKS_FIELD_SOURCE_PICK"])}</option>' + "".join(
            f'<option value="{s["id"]}"{" selected" if str(s["id"]) == chosen else ""}>{escape(s["name"])}</option>' for s in sources))
        pick = ui.field(_T["LINKS_FIELD_SOURCE"], f'<select class="form-select" name="source">{options}</select>') if sources else ""

        def text(name: str, label: str, size: int, note: str = "", required: bool = False) -> str:
            return ui.field(label, f'<input type="text" class="form-control" name="{name}" value="{escape(values.get(name, ""))}" '
                                   f'maxlength="{size}"{" required" if required else ""}>', note)

        fresh = text("new_source", _T["LINKS_FIELD_NEW_SOURCE"] if sources else _T["LINKS_FIELD_SOURCE"], links_mod.NAME_MAX,
                     _T["LINKS_FIELD_NEW_SOURCE_NOTE"], required=not sources)
        inner = (ui.columns([pick, fresh]) if sources else fresh) + text(
            "name", _T["LINKS_FIELD_PLACE"], links_mod.NAME_MAX, _T["LINKS_FIELD_PLACE_NOTE"], required=True) + text(
            "note", _T["LINKS_FIELD_NOTE"], links_mod.NOTE_MAX, _T["LINKS_FIELD_NOTE_NOTE"])
        return ui.card(self._form(request, "/links/new", inner, _T["LINKS_CREATE_BUTTON"]), title=_T["LINKS_FORM_H"])

    def _links_list(self, request) -> str:
        """Список ссылок (LOG-63): поиск и фильтр по источнику — в адресе; поиск — без регистра и в другой раскладке."""
        rows, sources = self.links.places(), self.links.sources()
        intro = ui.card(ui.fold(_T["LINKS_INTRO_H"], f'<p class="measure mb-0 pt-2">{escape(_T["LINKS_INTRO"])}</p>', "big"))
        if not rows:
            return ui.card(ui.empty(_T["LINKS_EMPTY"])) + intro
        q = " ".join(request.query.get("q", "").split())[:64]
        sid = self._int(request.query.get("s", ""))
        sid = sid if any(s["id"] == sid for s in sources) else None
        found = [r for r in rows if (sid is None or r["source_id"] == sid)
                 and links_mod.matches(q, r["source_name"], r["name"], r["note"], r["code"])]
        page = ui.page_of(request.query.get("p", ""), PAGE, len(found))
        options = "".join(f'<option value="{s["id"]}"{" selected" if s["id"] == sid else ""}>{escape(s["name"])} '
                          f'({s["places"]})</option>' for s in sources)
        lead = (f'<select class="form-select" name="s" aria-label="{escape(_T["LINKS_HEAD"]["source"])}">'
                f'<option value="">{escape(_T["LINKS_ALL_SOURCES"])}</option>{options}</select>')
        body = ui.find("/links", q, _T["LINKS_FIND"], _T["FIND"], _T["FIND_CLEAR"], {}, lead, sid is not None)
        stats = self._links_stats()["places"]
        head = _T["LINKS_HEAD"]
        cols = [(head["place"], "c-name"), (head["source"], "c-mid c-src"), (head["code"], "c-mid c-code"),
                (head["created"], "c-date"), (head["by"], "c-mid c-by"), (head["installs"], "c-n")]
        table = []
        for r in found[(page - 1) * PAGE:page * PAGE]:
            href = ui.link("/links", id=r["id"])
            note = f'<span class="d-block text-secondary small">{escape(r["note"])}</span>' if r["note"] else ""
            table.append((href, [f'<a class="who" href="{href}">{escape(r["name"])}</a>{note}', escape(r["source_name"]),
                                 f'<code>{escape(r["code"])}</code>', self._stamp(r["created_at"]),
                                 escape(self._link_by(r["created_by"])), self._installs(stats.get(r["id"]))]))
        return (body + ui.card(ui.listing(cols, table, "links-list") if table else ui.empty(_T["NOT_FOUND"]), flush=True)
                + ui.pager(page, PAGE, len(found), lambda n: ui.link("/links", s=sid, q=q, p=n), PAGER)
                + f'<p class="text-secondary small">{escape(_T["LINKS_INSTALLS_NOTE"])}</p>' + intro)

    def _links_page(self, request, notice: str = "", values: dict | None = None, row: dict | None = None,
                    status: int = 200) -> web.Response:
        back = f'<a class="btn btn-outline-secondary" href="/links">{escape(_T["LINKS_BACK"])}</a>'
        if row is not None:
            return self._page(request, f'{row["source_name"]} / {row["name"]}', self._link_card(request, row), notice=notice,
                              side=back, status=status)
        if values is not None:
            return self._page(request, _T["LINKS_NEW_H"], self._link_form(request, values), notice=notice, side=back,
                              status=status)
        new = f'<a class="btn btn-primary" href="/links?new=1">{escape(_T["LINKS_NEW_H"])}</a>'
        return self._page(request, _T["LINKS_TITLE"], self._links_list(request), notice=notice, side=new, status=status)

    async def links_page(self, request: web.Request) -> web.Response:
        if request.query.get("new"):
            return self._links_page(request, values={})
        number = self._int(request.query.get("id", ""))
        row = self.links.place(number) if number is not None else None
        return self._links_page(request, _T["LINKS_ERR"]["missing"] if number is not None and row is None else "", row=row)

    @staticmethod
    def _link_error(e: links_mod.Error, **names) -> str:
        """Текст отказа генератора; у отказа могут быть свои подстановки (`Error(ключ, {name, source})`)."""
        return _T["LINKS_ERR"][e.args[0]].format(**(names | (e.args[1] if len(e.args) > 1 else {})))

    async def links_new(self, request: web.Request) -> web.Response:
        form = request[FORM]
        v = {k: str(form.get(k, "")) for k in ("source", "new_source", "name", "note")}
        name, fresh = links_mod.clean(v["name"]), links_mod.clean(v["new_source"])
        if not name:
            return self._links_page(request, _T["LINKS_ERR"]["empty"], values=v)
        src, reused = None, False
        if fresh:
            src = next((s for s in self.links.sources() if s["norm"] == links_mod.norm(fresh)), None)
            reused = src is not None and str(src["id"]) != v["source"]
        elif self._int(v["source"]) is not None:
            src = self.links.source(self._int(v["source"]))
        if src is None and not fresh:
            return self._links_page(request, _T["LINKS_ERR"]["source_empty"], values=v)
        try:  # новый источник заводится, только если размещение уже проверено: в пустом источнике названия не заняты
            if src is None:
                src = self.links.create_source(fresh, request[WHO])
            row = self.links.create_place(src["id"], name, v["note"], request[WHO])
        except links_mod.Error as e:
            return self._links_page(request, self._link_error(e, name=name, source=src["name"] if src else fresh), values=v)
        log.info("admin: link create")
        notice = _T["LINKS_CREATED"].format(source=row["source_name"], place=row["name"])
        if reused:
            notice += " " + _T["LINKS_SOURCE_REUSED"].format(source=src["name"])
        return self._links_page(request, notice, row=row)

    def _link_of(self, form) -> dict | None:
        return self.links.place(self._int(str(form.get("id", ""))))

    async def _link_change(self, request, change: Callable[[dict], tuple[dict, str]]) -> web.Response:
        row = self._link_of(request[FORM])
        if row is None:
            return self._links_page(request, _T["LINKS_ERR"]["missing"], status=404)
        try:
            new, notice = change(row)
        except links_mod.Error as e:
            return self._links_page(request, self._link_error(e, name=links_mod.clean(request[FORM].get("name", "")),
                                                              source=row["source_name"]), row=row)
        return self._links_page(request, notice, row=new)

    async def links_rename(self, request: web.Request) -> web.Response:
        def go(row):
            new = self.links.rename_place(row["id"], request[FORM].get("name", ""), request[WHO])
            return new, _T["LINKS_RENAMED"].format(before=row["name"], after=new["name"])
        return await self._link_change(request, go)

    async def links_move(self, request: web.Request) -> web.Response:
        def go(row):
            target = self.links.source(self._int(str(request[FORM].get("source", ""))))
            try:
                new = self.links.move_place(row["id"], target["id"] if target else -1, request[WHO])
            except links_mod.Error as e:
                raise links_mod.Error(e.args[0], {"name": row["name"], "source": target["name"] if target else ""}) from None
            return new, _T["LINKS_MOVED"].format(place=new["name"], before=row["source_name"], after=new["source_name"])
        return await self._link_change(request, go)

    async def links_note(self, request: web.Request) -> web.Response:
        def go(row):
            return self.links.set_note(row["id"], request[FORM].get("note", ""), request[WHO]), _T["LINKS_NOTE_SAVED"]
        return await self._link_change(request, go)

    async def links_source_rename(self, request: web.Request) -> web.Response:
        def go(row):
            src = self.links.rename_source(row["source_id"], request[FORM].get("name", ""), request[WHO])
            return self.links.place(row["id"]), _T["LINKS_RENAMED"].format(before=row["source_name"], after=src["name"])
        return await self._link_change(request, go)

    async def links_qr(self, request: web.Request) -> web.Response:
        """PNG QR-кода одной из двух ссылок (`to`: `bot` | `site`) — скачивается файлом, ничего не меняет."""
        row = self.links.place(self._int(request.query.get("id", "")))
        to = request.query.get("to", "")
        if row is None or to not in ("bot", "site"):
            return self._error(request, 404)
        url = links_mod.bot_link(row["code"]) if to == "bot" else links_mod.site_link(row["code"])
        return web.Response(body=qr_mod.png(url), content_type="image/png",
                            headers={"Content-Disposition": f'attachment; filename="vetka-{row["code"]}-{to}.png"'})

    # --- настройки и общий стоп --------------------------------------------------------------------------------
    def _settings_body(self, request) -> str:
        a, c, p = self.limits.answers_month(), self.limits.cap_month(), self.limits.pool_warn()
        def number(name: str, label: str, value: str, mode: str = "decimal") -> str:
            return ui.field(label, f'<input type="text" inputmode="{mode}" class="form-control" name="{name}" '
                                   f'value="{value}" required>')

        limits_form = self._form(request, "/settings", (
            number("answers", _T["GUEST_LIMIT_FIELD"].format(lo=limits_mod.ANSWERS_RANGE[0],
                                                             hi=limits_mod.ANSWERS_RANGE[1]), str(a), "numeric")
            + number("guest_cap", _T["CAP_FIELD"].format(lo=limits_mod.CAP_RANGE[0], hi=limits_mod.CAP_RANGE[1]), f"{c:g}")
            + number("pool", _T["POOL_FIELD"].format(lo=limits_mod.POOL_RANGE[0], hi=limits_mod.POOL_RANGE[1]), f"{p:g}")
            + '<div class="mb-3">' + ui.check("checkbox", "confirm", "yes", _T["LIMITS_CONFIRM"]) + "</div>"),
            _T["SAVE_BUTTON"])
        stopped = self.control.stopped()
        if stopped:
            word, action = STOP_OFF_WORD, "off"
            text = _T["STOP_IS_ON"].format(state=f'<b>{_T["STOP_STATE_ON"]}</b>')
            button = _T["STOP_OFF_BUTTON"]
        else:
            word, action = STOP_ON_WORD, "on"
            text = _T["STOP_IS_OFF"].format(state=f'<b>{_T["STOP_STATE_OFF"]}</b>')
            button = _T["STOP_ON_BUTTON"]
        stop_form = self._form(request, "/stop", (
            f'<input type="hidden" name="action" value="{action}">'
            + ui.field(_T["STOP_CONFIRM_FIELD"].format(word=word),
                       '<input type="text" class="form-control" name="confirm" autocomplete="off" autocapitalize="none" '
                       'required>')), button, "primary" if stopped else "danger")
        return ui.row([
            ui.card(limits_form, _T["LIMITS_H"], cls="h-100"),
            ui.card(f"<p>{text}</p>{stop_form}", _T["STOP_H"], status="danger", cls="h-100",
                    side=ui.badge(_T["STOP_STATE_ON"] if stopped else _T["STOP_STATE_OFF"],
                                  "danger" if stopped else "success")),
            ui.card(self._first_form(request), _T["FIRST_H"], cls="h-100"),
            ui.card(self._asr_form(request), _T["ASR_H"], cls="h-100",
                    side=ui.badge(_T["ASR_STATE_ON" if self.control.asr_local() else "ASR_STATE_OFF"], "secondary")),
            ui.card(self._mail_test_form(request), _T["MAIL_TEST_H"], cls="h-100")], "col-xl-6")

    # --- SPEC п. 60: сообщения первой — быстрый выключатель для всех, без новой сборки ----------------------------
    def _first_form(self, request) -> str:
        on = self.control.first_off()
        return f"<p>{escape(_T['FIRST_OFF_NOTE' if on else 'FIRST_ON_NOTE'])}</p>" + self._form(
            request, "/settings/first", f'<input type="hidden" name="on" value="{int(on)}"><div class="mb-3">'
            + ui.check("checkbox", "confirm", "yes", _T["FIRST_CONFIRM"]) + "</div>",
            _T["FIRST_ON_BUTTON" if on else "FIRST_OFF_BUTTON"], "outline-primary")

    async def first_switch(self, request: web.Request) -> web.Response:
        form = request[FORM]
        if form.get("confirm") != "yes" or form.get("on") not in ("0", "1"):
            notice = _T["NOT_CONFIRMED"]
        else:
            on = form["on"] == "1"
            if self.control.set_first_off(not on):
                log.info("admin: first messages %s", "on" if on else "off")
                self._log(request, "first_on" if on else "first_off")
            notice = _T["FIRST_ON_DONE" if on else "FIRST_OFF_DONE"]
        return self._page(request, _T["SETTINGS_TITLE"], self._settings_body(request), notice=notice)

    # --- LOG-677: кто расшифровывает голос — переключатель для всех, без новой сборки -----------------------------
    def _asr_form(self, request) -> str:
        on, t = self.control.asr_local(), self.shared.asr.totals()
        done = int(t["local"] + t["reserve"] + t["direct"])
        if done:
            count = _T["ASR_COUNT"].format(own=int(t["local"]), reserve=int(t["reserve"]), direct=int(t["direct"]))
            if t["reserve"]:
                count += " " + _T["ASR_WHY"].format(why=", ".join(
                    _T["ASR_REASONS"][k].format(n=int(t[k])) for k in asr_mod.WHY if t[k]))
            if t["took"]:
                count += " " + _T["ASR_SPEED"].format(s=f'{60 * t["took"] / max(t["audio"], 0.1):.1f}'.replace(".", ","))
        else:
            count = _T["ASR_COUNT_NONE"]
        return (f"<p>{escape(_T['ASR_ON_NOTE' if on else 'ASR_OFF_NOTE'])}</p>"
                f'<p class="text-secondary">{escape(count)}</p>' + self._form(
                    request, "/settings/asr", f'<input type="hidden" name="on" value="{int(not on)}"><div class="mb-3">'
                    + ui.check("checkbox", "confirm", "yes", _T["ASR_CONFIRM"]) + "</div>",
                    _T["ASR_OFF_BUTTON" if on else "ASR_ON_BUTTON"], "outline-primary"))

    async def asr_switch(self, request: web.Request) -> web.Response:
        form = request[FORM]
        if form.get("confirm") != "yes" or form.get("on") not in ("0", "1"):
            notice = _T["NOT_CONFIRMED"]
        else:
            on = form["on"] == "1"
            if self.control.set_asr_local(on):
                log.info("admin: own transcription %s", "on" if on else "off")
                self._log(request, "asr_local_on" if on else "asr_local_off")
            notice = _T["ASR_ON_DONE" if on else "ASR_OFF_DONE"]
        return self._page(request, _T["SETTINGS_TITLE"], self._settings_body(request), notice=notice)

    # --- LOG-62: пробное письмо себе ------------------------------------------------------------------------------
    def _mailer(self):
        """Отправитель писем (`mail.Mailer`) или None: почта не подключена или не настроена."""
        mailer = self.notify.queue.mailer if self.notify is not None else None
        return mailer if mailer is not None and mailer.configured else None

    def _mail_test_form(self, request) -> str:
        mailer = self._mailer()
        if mailer is None:
            return f'<p class="mb-0">{escape(_T["MAIL_TEST_OFF"])}</p>'
        to = self.control.admin_get(request[WHO])["email"]
        text = _T["MAIL_TEST_TEXT"].format(to=f"<b>{escape(to)}</b>", sender=f"<b>{escape(mailer.sender)}</b>")
        return f"<p>{text}</p>" + self._form(request, "/settings/mail", "", _T["MAIL_TEST_BUTTON"])

    async def mail_test(self, request: web.Request) -> web.Response:
        """Одно письмо на почту вошедшего админа (адрес — из базы, не из формы), мимо очереди: ответ почтового сервиса
        виден сразу, повторов и записей в `mail_out` нет."""
        mailer, now = self._mailer(), self.clock()
        self._mail_tests = [t for t in self._mail_tests if now - t < 3600]
        if mailer is None:
            notice = _T["MAIL_TEST_OFF"]
        elif len(self._mail_tests) >= MAIL_TEST_HOUR or (self._mail_tests
                                                         and now - self._mail_tests[-1] < MAIL_TEST_EVERY):
            notice = _T["MAIL_TEST_WAIT"].format(n=MAIL_TEST_HOUR)
        else:
            self._mail_tests.append(now)  # до отправки: двойное нажатие второго письма не даёт
            to = self.control.admin_get(request[WHO])["email"]
            status, mail_id, error = await mailer.send(to, _T["MAIL_TEST_SUBJECT"], _T["MAIL_TEST_BODY"],
                                                       f"test:{request[WHO]}:{int(now)}")
            ok = status == "accepted"
            log.info("mail: test %s", status)
            self._log(request, "mail_test" if ok else "mail_test_failed")
            if ok:
                notice = _T["MAIL_TEST_OK"].format(to=to, id=mail_id)
            else:
                reasons = _T["MAIL_TEST_REASONS"]
                notice = _T["MAIL_TEST_BAD"].format(
                    reason=reasons.get(error, reasons["other" if error.startswith("http_") else "net"]), code=error)
        return self._page(request, _T["SETTINGS_TITLE"], self._settings_body(request), notice=notice)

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
        raw = str(form.get("answers", "")).strip()
        answers = int(raw) if raw.isdigit() and len(raw) <= 6 else None
        if answers is not None and not limits_mod.ANSWERS_RANGE[0] <= answers <= limits_mod.ANSWERS_RANGE[1]:
            answers = None
        cap = self._usd(form.get("guest_cap", ""), limits_mod.CAP_RANGE)
        pool = self._usd(form.get("pool", ""), limits_mod.POOL_RANGE)
        if form.get("confirm") != "yes":
            notice = _T["NOT_CONFIRMED"]
        elif answers is None or cap is None or pool is None:
            notice = _T["OUT_OF_RANGE"]
        else:
            for key, value in ((limits_mod.ANSWERS_KEY, answers), (limits_mod.CAP_KEY, cap),
                               (limits_mod.POOL_KEY, pool)):
                if self.control.get_setting(key) != value:
                    self.control.set_setting(key, value)
                    log.info("admin: setting %s", key)
            self._log(request, "settings")
            notice = _T["SAVED"].format(answers=answers, cap=cap, pool=pool)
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

    # --- ИИ и лимиты (/spend) ------------------------------------------------------------------------------------
    async def spend(self, request: web.Request) -> web.Response:
        """ИИ и лимиты (LOG-63, переименован из «Расхода» в LOG-88): месяц против порога, график по дням и по месяцам, люди по состоянию лимита. Правило «меньше
        трёх» — на каждый день и месяц; день, который выдал бы скрытый, тоже скрыт (`reports.daily_spend`)."""
        month = self.limits.month()
        spent, cap = self.limits.pool_spent(), self.limits.pool_warn()
        k = self.control.spenders(month)
        state = _pool_state(spent, cap)
        if k >= reports.K_MIN:
            share = round(100 * spent / cap)
            top = (f'<div class="hero-value">{dashboard.usd(spent)}</div>' + ui.meter(spent, cap, _T["SPEND_TITLE"], state == "pool")
                   + f'<p class="mb-1">{escape(_T["SPEND_SHARE"].format(p=share, cap=f"{cap:g}"))} '
                   + (ui.badge(LIMIT_LABEL["pool"], "danger") if state == "pool" else "") + '</p>'
                   + f'<p class="text-secondary mb-0">{escape(_T["SPEND_PEOPLE"].format(k=k, avg=dashboard.usd(spent / k)))}</p>')
        else:
            top = ui.empty(_T["SPEND_FEW"].format(few=reports.FEW, k=reports.K_MIN))
        states = Counter(self.limits.view(uid) for uid in self.control.ready_guests())
        names = _T["SPEND_STATES"]
        links = {"unlimited": "/people?f=unlimited", "warn": "/people?f=low", "blocked": "/people?f=low"}
        parts = charts.parts([(f'<a href="{links[s]}">{escape(names[s])}</a>' if s in links and states[s] else escape(names[s]),
                               states[s], f"p-{s}") for s in names], _T["SPEND_STATES_H"])
        body = ui.row([
            ui.card(top, _T["SPEND_MONTH"].format(month=dashboard.month_span(month, self.limits.utc_today()).capitalize()), side=ui.tip(_T["SPEND_TIP"], _T["TIP"]), cls="h-100"),
            ui.card(parts if sum(states.values()) else ui.empty(_T["SPEND_NOBODY"]), _T["SPEND_STATES_H"], cls="h-100")], "col-lg-6")
        return self._page(request, _T["SPEND_TITLE"], body + self._spend_days() + self._spend_prices() + self._spend_months())

    def _spend_days(self) -> str:
        now = datetime.fromtimestamp(self.clock(), self.shared.cfg.tz).date()
        days = [(now - timedelta(days=i)).isoformat() for i in range(SPEND_DAYS - 1, -1, -1)]
        rows = self.registry.spend_days(days)
        bars = [charts.Bar(dashboard.day_name(d, year=True), f"{d[8:]}.{d[5:7]}", _T["SPEND_HIDDEN"] if usd is None else
                           dashboard.usd(usd) if usd else _T["SPEND_ZERO"], None if usd is None else (usd,), now=i == len(rows) - 1)
                for i, (d, usd) in enumerate(rows)]
        chart = charts.columns(bars, _T["SPEND_DAYS_ARIA"], axis=lambda v: f"${v:g}", whole=False, few=_T["SPEND_HIDDEN"],
                               now=_T["SPEND_TODAY"], value=dashboard.usd)
        return ui.card(charts.with_table(chart, _T["AS_TABLE"], _T["SPEND_DAYS_HEAD"], [
            [escape(b.name), escape(b.text)] for b in reversed(bars)]), _T["SPEND_DAYS_H"].format(n=SPEND_DAYS),
            side=ui.tip(_T["SPEND_DAYS_TIP"], _T["TIP"]))

    def _spend_prices(self) -> str:
        """LOG-85: во что обходится один ответ и одно сообщение первой, по дням; видно, работает ли кэш общих правил."""
        now = datetime.fromtimestamp(self.clock(), self.shared.cfg.tz).date()
        rows = [r for r in self.registry.price_days([(now - timedelta(days=i)).isoformat() for i in range(SPEND_DAYS)])
                if any(x is not None for x in r[1:])]
        none = _T["SPEND_PRICE_NONE"]
        body = ui.table(_T["SPEND_PRICE_HEAD"], [[escape(dashboard.day_name(d, year=True)), *(
            escape(none if x is None else f"${x:.3f}") for x in (reply, first)),
            escape(none if hit is None else f"{hit:.0%}".replace("%", " %"))] for d, reply, first, hit in rows], stack="") if rows else \
            ui.empty(_T["SPEND_PRICE_FEW"])
        return ui.card(body, _T["SPEND_PRICE_H"], side=ui.tip(_T["SPEND_PRICE_TIP"], _T["TIP"]), flush=bool(rows))

    def _spend_months(self) -> str:
        rows = self.control.spend_months(SPEND_MONTHS)
        if not rows:
            return ui.card(ui.empty(_T["SPEND_NONE"]), _T["SPEND_MONTHS_H"])
        last = self.limits.month()
        bars = []
        for month, usd, n in rows:
            some = reports.spend_hidden(usd, n)
            bars.append(charts.Bar(dashboard.month_span(month, self.limits.utc_today()), _T["MONTHS_SHORT"][int(month[5:]) - 1],
                                   _T["SPEND_HIDDEN"] if some else dashboard.usd(usd), None if some else (usd,), now=month == last))
        bars = dashboard.pad_months(bars, rows[-1][0])
        chart = charts.columns(bars, _T["SPEND_MONTHS_H"], axis=lambda v: f"${v:g}", whole=False, few=_T["SPEND_HIDDEN"],
                               now=_T["SPEND_THIS_MONTH"], value=dashboard.usd)
        return ui.card(charts.with_table(chart, _T["AS_TABLE"], _T["SPEND_MONTHS_HEAD"], [
            [escape(b.name), escape(b.text)] for b in reversed(bars)]), _T["SPEND_MONTHS_H"])

    # --- LOG-78/LOG-88: все траты (/money) -------------------------------------------------------------------------
    # Расчёт и правила скрытых сумм — `money.py`, вид — `moneypage.py`. Изменения — только POST с CSRF; каждая правка
    # пишет журнал в одной транзакции с данными. Повтор той же формы ничего не меняет: отказ `same`, `taken` или `missing`.
    def _money_month(self, raw) -> str:
        return money_mod.month_of(raw, self.money.now()) or self.money.now()

    def _money_view(self, request, month: str, notice: str = "", item_id: int | None = None, new: dict | None = None,
                    typed: dict | None = None) -> web.Response:
        """Месяц, форма новой строки (`new`) или страница строки (`item_id`); `typed` — что ввели, если форму не приняли."""
        t = money_mod._T

        def form(action: str, inner: str, button: str, kind: str = "primary") -> str:
            return self._form(request, action, inner, button, kind)

        def link(text: str, kind: str, **params) -> str:
            return f'<a class="btn btn-{kind}" href="{escape(ui.link("/money", m=month, **params))}">{escape(text)}</a>'

        back = link(t["BACK"], "outline-secondary")
        if new is not None:
            return self._page(request, t["NEW_H"], moneypage.new_form(month, self.money.now(), new, form), notice=notice, side=back)
        if item_id is not None:
            try:
                item = self.money.item(item_id)
                return self._page(request, item["name"], moneypage.item_page(self.money, item, month, form, self._reveal, typed),
                                  notice=notice, side=back)
            except money_mod.Error as e:
                notice = notice or t["ERR"][e.args[0]]
        return self._page(request, t["TITLE"], moneypage.render(self.money, month, form, typed), notice=notice,
                          side=link(t["NEW_H"], "primary", new=1))

    async def money_page(self, request: web.Request) -> web.Response:
        q = request.query
        return self._money_view(request, self._money_month(q.get("m")), item_id=self._int(q.get("id")), new={} if q.get("new") else None)

    @staticmethod
    def _money_sum(form) -> tuple[int | None, str, float | None]:
        """Поля суммы → (сотые доли валюты, валюта, курс); непонятное число — None, отказ даст `Money`."""
        value = money_mod.number(form.get("sum"))
        return None if value is None else round(value * 100), str(form.get("currency", "")), money_mod.number(form.get("rate"))

    def _money_act(self, request, run, **view) -> web.Response:
        """Выполнить правку; отказ — та же форма с введённым и причиной. `view` — что показать при отказе."""
        form = request[FORM]
        month = self._money_month(form.get("m"))
        try:
            return run(month)
        except money_mod.Error as e:
            return self._money_view(request, month, money_mod._T["ERR"][e.args[0]].format(back=money_mod.BACK), **view)

    async def money_add(self, request: web.Request) -> web.Response:
        form = request[FORM]
        typed = {k: str(form.get(k, "")) for k in ("name", "sum", "currency", "rate", "every", "month")}

        def run(_) -> web.Response:
            item = self.money.add(typed["name"], typed["every"], typed["month"], *self._money_sum(form), by=request[WHO])
            return self._money_view(request, typed["month"], money_mod._T["DONE"]["add"].format(name=item["name"]))

        return self._money_act(request, run, new=typed)

    async def money_sum(self, request: web.Request) -> web.Response:
        form = request[FORM]
        number, typed = self._int(form.get("id")), {k: str(form.get(k, "")) for k in ("sum", "currency", "rate", "month", "only")}

        def run(month: str) -> web.Response:
            till = self.money.change(number, typed["month"], typed["only"] == "1", *self._money_sum(form), by=request[WHO])
            t = money_mod._T["DONE"]
            notice = t["sum"] if till is None else t["sum_till"].format(month=money_mod.month_name(till, "MONTHS_OF"))
            return self._money_view(request, self._money_month(typed["month"] or month), notice)

        return self._money_act(request, run, item_id=number, typed=typed)

    async def money_clear(self, request: web.Request) -> web.Response:
        number = self._int(request[FORM].get("id"))

        def run(month: str) -> web.Response:
            self.money.clear(number, month, request[WHO])
            return self._money_view(request, month, money_mod._T["DONE"]["clear"])

        return self._money_act(request, run, item_id=number)

    async def money_rename(self, request: web.Request) -> web.Response:
        number = self._int(request[FORM].get("id"))

        def run(month: str) -> web.Response:
            item = self.money.rename(number, request[FORM].get("name"), request[WHO])
            return self._money_view(request, month, money_mod._T["DONE"]["rename"].format(name=item["name"]))

        return self._money_act(request, run, item_id=number)

    async def money_remove(self, request: web.Request) -> web.Response:
        def run(month: str) -> web.Response:
            item = self.money.remove(self._int(request[FORM].get("id")), request[WHO])
            return self._money_view(request, month, money_mod._T["DONE"]["remove"].format(name=item["name"]))

        return self._money_act(request, run)

    async def money_bill(self, request: web.Request) -> web.Response:
        """Сумма по счёту поставщика; пустое поле суммы убирает её, и в итог снова идёт расчёт."""
        form = request[FORM]
        typed = {k: str(form.get(k, "")) for k in ("provider", "sum", "currency", "rate", "note")}

        def run(_) -> web.Response:
            cents, currency, rate = self._money_sum(form)
            empty = not typed["sum"].strip()
            if cents is None and not empty:
                raise money_mod.Error("sum")
            month = str(form.get("m", ""))
            self.money.bill(month, typed["provider"], cents, currency, rate, typed["note"], request[WHO])
            return self._money_view(request, month, money_mod._T["DONE"]["unbill" if empty else "bill"])

        return self._money_act(request, run, typed=typed)

    # --- здоровье ------------------------------------------------------------------------------------------------
    @staticmethod
    def _light(level: str) -> str:
        return (Admin._sign(level) + f'<span class="visually-hidden">{escape(HEALTH_LEVEL[level])}</span>')

    @staticmethod
    def _sign(level: str) -> str:
        """Знак уровня в цветном кружке: читается и без цвета."""
        color = HEALTH_COLOR[level]
        return (f'<span class="light lv-{level} badge bg-{color} text-{color}-fg" aria-hidden="true">'
                f'{HEALTH_SIGN[level]}</span>')

    def _service_lights(self, now: float) -> list[tuple[str, Callable[[], health_mod.Light]]]:
        """Показатели, кроме фоновых задач: ключ `HEALTH_ITEMS` → правило из `health` на свежих числах."""
        sh, cfg = self.shared, self.shared.cfg
        pollers = self.registry.pollers or {bots.VOICE: self.registry.poller}
        reply = self.control.get_state("keeper_reply")
        queue = self.notify.queue if self.notify is not None else None
        boxes = functools.cache(lambda: [b.health() for b in self.registry.boxes()])  # один раз на страницу

        def asked(what: str) -> float | None:  # самая старая запись, которая ждёт вызова, по всем дневникам
            return min((t for b in boxes() if (t := b["asked"][what]) is not None), default=None)

        def own_voice() -> health_mod.Light:
            return health_mod.asr(sh.asr.on(), asr_mod.installed(), sh.asr.watch.state, now, health_mod.VOICE_STALE)

        return [
            ("access", lambda: health_mod.access(self.control.stopped())),
            # LOG-62: у каждого бота своя строка; ключ первой — прежний
            *((("telegram" if i == 0 else f"telegram:{key}"),
               lambda p=p: health_mod.telegram(cfg.telegram_poll, p.liveness() if p else None, box_mod.POLL_DEADLINE,
                                               box_mod.STUCK_WARN, p is not None and p.denied))
              for i, (key, p) in enumerate(pollers.items())),
            ("ai", lambda: health_mod.service(bool(cfg.openai_key), sh.ai.state, now, health_mod.AI_STALE,
                                              asked("ai"))),
            ("asr", own_voice),  # LOG-677: своя расшифровка, следом — запасная
            ("voice", lambda: health_mod.voice(health_mod.service(bool(cfg.openai_key), sh.voice.state, now,
                                                                  health_mod.VOICE_STALE, asked("voice")), own_voice())),
            ("backups", lambda: health_mod.backups(sh.copies.view() if sh.copies is not None else None)),
            ("drive", lambda: health_mod.drive(sh.drive is not None, boxes())),
            ("keeper", lambda: health_mod.keeper(self.keeper_configured, self.control.get_state("keeper_seen"),
                                                 reply.get("cron_ms") if isinstance(reply, dict) else None, now)),
            ("mail", lambda: health_mod.mail(queue.configured if queue is not None else None,
                                             self.control.mail_stats(now - MAIL_WINDOW))),
        ]

    @staticmethod
    def _fields(raw: dict) -> dict:
        """Подстановки текста: секунды — словами, причина сбоя — по-русски, мелкие числа людей — «меньше трёх»."""
        f = dict(raw)
        for k in ("age", "cron", "due", "every"):
            if k in f:
                f[k] = "—" if f[k] is None else duration(max(0, f[k]))
        if "reason" in f:
            f["reason"] = HEALTH_REASON.get(f["reason"], f["reason"])
        if 0 < f.get("stuck", 0) < reports.K_MIN and "boxes" in f:
            f["stuck"] = reports.FEW
        elif "stuck" in f and "boxes" not in f:
            f["stuck"] = duration(f["stuck"])
        return f

    def _health(self) -> list[dict]:
        """Все показатели, худшие первыми: `title`, `level`, `line` (что это значит), `todo` (что сделать), `details`,
        `loop` (фоновая задача). Показатель, который не удалось посчитать, — «нет данных», страница не падает."""
        out = []
        for key, rule in self._service_lights(self.clock()):
            texts = HEALTH_ITEMS[key.partition(":")[0]]
            try:
                light = rule()
                fields = self._fields(light.fields)
                line, todo = (t.format(**fields) for t in texts[light.key])
                details = texts["details"].format(**fields) if fields else ""
            except Exception as e:
                log.warning("admin: health %s: %s", key, type(e).__name__)
                light = health_mod.Light(health_mod.NONE, "broken")
                (line, todo), details = _T["HEALTH_BROKEN"], type(e).__name__
            out.append({"id": key, "why": light.key, "title": texts["title"] + self._bot_suffix(key),
                        "level": light.level, "line": line,
                        "todo": todo, "details": details, "loop": False})
        groups: dict[tuple[str, str], list[dict]] = {}
        for lp in self._snapshot():
            groups.setdefault((lp["label"], lp["name"]), []).append(lp)
        for (label, name), rows in groups.items():
            light = health_mod.loop(rows)
            title, what = LOOP_NAMES.get(name, (name, ""))
            fields = {**self._fields(light.fields), "what": what + "." if what else "", "owner": loop_owner(label)}
            line, todo = (t.format(**fields) for t in HEALTH_ITEMS["loop"][light.key])
            out.append({"id": f"loop:{label}:{name}", "why": light.key, "title": title, "level": light.level,
                        "line": line.strip(), "todo": todo,
                        "details": HEALTH_ITEMS["loop"]["details"].format(**fields), "loop": True})
        return sorted(out, key=lambda i: health_mod.ORDER[i["level"]])

    def _bot_suffix(self, key: str) -> str:
        """LOG-62: ботов два — в названии показателя связи стоит имя бота."""
        name, _, _ = key.partition(":")
        if name != "telegram" or len(self.registry.pollers) < 2:
            return ""
        keys = list(self.registry.pollers)
        return f": @{bots.NAMES[keys[0] if key == name else key.partition(':')[2]]}"

    def health_items(self) -> list[dict]:
        """Показатели страницы для `health_alert.HealthAlert`: `id` — постоянный ключ, `why` — вариант текста."""
        return self._health()

    @staticmethod
    def _points(n: int) -> str:
        """«1 пункт», «2 пункта», «5 пунктов»."""
        return _T["HEALTH_COUNT"][0 if n % 10 == 1 and n % 100 != 11 else
                                  1 if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else 2].format(n=n)

    def _health_total(self, items: list[dict]) -> str:
        """Плашка общего итога: цвет, знак, фраза и время проверки."""
        level = health_mod.overall([i["level"] for i in items])
        bad = [i["title"] for i in items if i["level"] == health_mod.BAD]
        look = sum(i["level"] in (health_mod.WARN, health_mod.NONE) for i in items)
        idle = sum(i["level"] == health_mod.IDLE for i in items)
        count = self._points(look)
        head, more = _T["HEALTH_TOTAL"][level].format(count=count, names=", ".join(bad[:2])), ""
        if len(bad) > 2:
            head += _T["HEALTH_MORE_BAD"].format(n=len(bad) - 2)
        if bad and look:
            more = f'<span class="now">{escape(_T["HEALTH_MORE_LOOK"].format(count=count))}</span> '
        if idle and level == health_mod.OK:
            more = f'<span class="now">{escape(_T["HEALTH_IDLE"].format(count=self._points(idle)))}.</span> '
        at = datetime.fromtimestamp(self.clock(), self.shared.cfg.tz)
        hours = at.utcoffset().total_seconds() / 3600
        when = _T["HEALTH_CHECKED"].format(date=at.strftime("%d.%m.%Y"), time=at.strftime("%H:%M"), zone=f"{hours:+g}")
        return (f'<div class="total lv-{level} card mb-4" role="status">'
                f'<div class="card-status-start bg-{HEALTH_COLOR[level]}"></div>'
                f'<div class="card-body d-flex gap-3 align-items-center">{self._sign(level)}<div>'
                f'<b class="now h2 mb-1 d-block">{escape(head)}</b><b class="old h2 mb-1">{escape(_T["HEALTH_OLD"])}</b>{more}'
                f'<div class="text-secondary">{escape(when)} <a class="link-tap" href="{HEALTH_PATH}">'
                f'{escape(_T["HEALTH_AGAIN"])}</a></div></div></div></div>')

    @staticmethod
    def _health_item(i: dict, tag: bool) -> str:
        level, color = i["level"], HEALTH_COLOR[i["level"]]
        return (f'<div class="item lv-{level} list-group-item d-flex gap-3">{Admin._sign(level)}'
                f'<div class="flex-fill"><div class="d-flex flex-wrap gap-2 align-items-baseline"><b>{escape(i["title"])}</b>'
                f'<span class="word badge bg-{"warning" if color == "yellow" else color}-lt">{escape(HEALTH_LEVEL[level])}</span>'
                + (f'<span class="text-secondary small">{escape(_T["HEALTH_LOOP_TAG"])}</span>' if tag and i["loop"] else "")
                + "</div>" + (f'<div>{escape(i["line"])}</div>' if i["line"] else "")
                + (f'<div class="mt-1"><b>{escape(_T["HEALTH_TODO"])}</b> {escape(i["todo"])}</div>' if i["todo"] else "")
                + (f'<details class="text-secondary small"><summary>{escape(_T["HEALTH_DETAILS"])}</summary>'
                   f'{escape(i["details"])}</details>' if i["details"] else "") + "</div></div>")

    async def health_view(self, request: web.Request) -> web.Response:
        items = self._health()
        parts = [self._health_total(items)]
        look = [i for i in items if i["level"] not in (health_mod.OK, health_mod.IDLE)]
        idle = [i for i in items if i["level"] == health_mod.IDLE]
        good = [i for i in items if i["level"] == health_mod.OK and not i["loop"]]
        loops = [i for i in items if i["level"] == health_mod.OK and i["loop"]]
        def group(items: list[dict], tag: bool) -> str:
            return ('<div class="list-group list-group-flush">' + "".join(self._health_item(i, tag) for i in items)
                    + "</div>")

        def folded(title: str, items: list[dict], tag: bool) -> str:
            return ui.card(f'<details class="group"><summary class="px-3">{escape(title)}</summary>{group(items, tag)}'
                           '</details>', flush=True)

        for head, shown in (("HEALTH_LOOK_H", look), ("HEALTH_OK_H", good)):
            if shown:
                parts.append(ui.card(group(shown, True), _T[head], flush=True))
        if idle:
            parts.append(folded(_T["HEALTH_IDLE"].format(count=self._points(len(idle))), idle, True))
        if loops:  # задачи в норме свёрнуты: за секунду нужен итог, а не их список
            parts.append(folded(_T["HEALTH_LOOPS_OK"].format(n=len(loops)), loops, False))
        parts.append(ui.hint(escape(_T["HEALTH_BLIND"])))
        return self._page(request, _T["HEALTH_TITLE"], "".join(parts))

    # --- метрики --------------------------------------------------------------------------------------------------
    def _activity(self) -> dict:
        """LOG-73: WAU, MAU и Stickiness — для главной и «Метрик» одним расчётом."""
        return reports.activity(self.control.dau(reports.MAU_DAYS), self.control.active_people(7),
                                self.control.active_people(reports.MAU_DAYS), len(self.control.life()), self.limits.utc_today())

    def _product(self, events: list[dict]) -> dict:
        """LOG-44: удержание по волнам, DAU, себестоимость и источники из `control.db`; LOG-73 — WAU, MAU и Stickiness."""
        return reports.product(events, self.control.life(), self.control.dau(reports.DAU_DAYS),
                               self.control.costs()) | {"activity": self._activity()}

    async def metrics_page(self, request: web.Request) -> web.Response:
        events = self.control.events()
        rep = reports.report(events)
        rep["grounded"] = None if rep["hidden"] else self.registry.first_grounded()  # LOG-93: считают сами дневники, сюда — только сумма
        names = {r["norm"]: r["code"] for r in self.control.promo_list()}  # LOG-50: код — как его завели
        raw = request.query.get("days", "")
        days = int(raw) if raw in {str(n) for n in dashboard.RANGES} else dashboard.RANGES[1]
        files = "" if rep["hidden"] else ui.fold(_T["METRICS_FILES"], '<div class="menu">' + "".join(
            f'<a href="{href}"><b>{_T[name]}</b><span>{escape(_T[note])}</span></a>' for href, name, note in (
                ("/metrics-summary.csv", "METRICS_SUMMARY_CSV", "METRICS_SUMMARY_NOTE"),
                ("/metrics.csv", "METRICS_CSV", "METRICS_CSV_NOTE"))) + "</div>", "drop")
        prod = {} if rep["hidden"] else self._product(events) | {"links": self._links_data(events)}
        body = dashboard.render(rep, prod, reports.hide_few(self.control.dau(days)), prod.get("activity", {}),
                                self.limits.utc_today(), names)
        return self._page(request, _T["METRICS_TITLE"], body, side=files)

    async def metrics_summary_csv(self, request: web.Request) -> web.Response:
        events = self.control.events()
        text = reports.summary_csv(self._product(events), events)
        if text is None:
            return web.Response(text=_T["CSV_NONE"].format(few=reports.FEW), content_type="text/plain")
        return web.Response(body=text.encode(), content_type="text/csv", charset="utf-8",
                            headers={"Content-Disposition": 'attachment; filename="vetka-summary.csv"'})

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
        if target == "move":  # LOG-62: кто ещё не нажал «Старт» в новом боте
            return (self.control.bot_move(bots.VOICE, bots.DAY)[0] if self._can_move() else []), []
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

    def _can_move(self) -> bool:
        """LOG-62: звать в новый бот можно, только пока работают оба и новый уже ответил: иначе кнопка привела бы
        человека в чат, где ему никто не ответит."""
        new = self.registry.pollers.get(bots.DAY)
        return (bots.VOICE in self.registry.pollers and new is not None and not new.denied
                and new.liveness()["ok"] is not None)

    def _move_option(self) -> str:
        """Получатели «Тем, кто ещё в старом боте» и рядом — сколько перешли и сколько осталось."""
        if not self._can_move():
            return ""
        stay, moved, waiting = self.control.bot_move(bots.VOICE, bots.DAY)
        stat = _T["BROADCAST_MOVE_STAT"].format(moved=moved, left=len(stay))
        if waiting:
            stat += " " + _T["BROADCAST_MOVE_WAITING"].format(waiting=waiting)
        return (ui.check("radio", "target", "move", _T["BROADCAST_MOVE"])
                + f'<div class="form-hint ps-4 mb-2">{escape(stat)}</div>')

    @staticmethod
    def _compose(limit: int, extra: str = "") -> str:
        """Поля письма людям: текст и кому (общие у рассылки и запроса отзыва); `extra` — ещё получатели."""
        return (ui.field(_T["TEXT_H"], f'<textarea class="form-control" name="text" rows="6" maxlength="{limit}" required>'
                                       '</textarea>')
                + '<div class="mb-3">' + ui.check("radio", "target", "all", _T["BROADCAST_ALL"], True) + extra
                + ui.check("radio", "target", "list", _T["BROADCAST_LIST"])
                + f'<input type="text" class="form-control" name="names" autocapitalize="none" '
                  f'aria-label="{escape(_T["BROADCAST_NAMES_PLACEHOLDER"])}" '
                  f'placeholder="{escape(_T["BROADCAST_NAMES_PLACEHOLDER"])}"></div>')

    def _broadcast_body(self, request) -> str:
        inner = self._compose(BROADCAST_MAX, self._move_option())
        to = {"all": _T["BROADCAST_TO_ALL"], "move": _T["BROADCAST_TO_MOVE"], "list": _T["BROADCAST_TO_LIST"]}
        sent = self.control.broadcasts(BROADCASTS_MAX)
        page = ui.page_of(request.query.get("p", ""), BROADCASTS_PAGE, len(sent))
        rows = [("", [self._stamp(b["at"]), to[b["target"]], str(b["recipients"]), str(b["sent"]), str(b["blocked"]), str(b["failed"])])
                for b in sent[(page - 1) * BROADCASTS_PAGE:page * BROADCASTS_PAGE]]
        cols = list(zip(_T["BROADCAST_HEAD"], ("c-name", "c-mid", "c-n", "c-n", "c-n", "c-n")))
        journal = (ui.listing(cols, rows, "sent") if rows else ui.empty(_T["BROADCAST_NONE"]))
        return (ui.card(f'<p class="text-secondary measure">{_T["BROADCAST_INTRO"]}</p>'
                        + self._form(request, "/broadcast/preview", inner, _T["PREVIEW_BUTTON"]))
                + ui.card(journal, _T["BROADCAST_LOG_H"], flush=True)
                + ui.pager(page, BROADCASTS_PAGE, len(sent), lambda n: ui.link("/broadcast", p=n), PAGER))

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
        target = form.get("target") if form.get("target") in ("list", "move") else "all"
        if not text or len(text) > BROADCAST_MAX:
            return self._page(request, _T["BROADCAST_TITLE"], self._broadcast_body(request),
                              notice=_T["BROADCAST_BAD_TEXT"].format(max=BROADCAST_MAX))
        uids, missing = self.resolve_targets(target, str(form.get("names", "")))
        token = self._remember(text, target, uids, "broadcast")
        body = (self._recipients(uids, missing) + f'<h2 class="h3">{_T["TEXT_H"]}</h2>'
                + f'<div class="prose bg-surface-secondary rounded p-3">{escape(text)}</div>')
        if target == "move":
            body += '<p class="text-secondary mt-3">' + escape(_T["BROADCAST_MOVE_NOTE"].format(
                old=bots.NAMES[bots.VOICE], new=bots.NAMES[bots.DAY], button=_T["MOVE_BUTTON"])) + "</p>"
        return self._page(request, _T["BROADCAST_CONFIRM_TITLE"], self._decide(body, self._send_form(
            request, "/broadcast/send", token, text, _T["BROADCAST_SEND"], uids), "/broadcast"))

    @staticmethod
    def _recipients(uids: list[int], missing: list[str]) -> str:
        """Сколько человек получит и кого не нашли."""
        return f'<p class="h3">{_T["BROADCAST_COUNT"].format(n=f"<b>{len(uids)}</b>")}</p>' + (ui.alert(
            _T["BROADCAST_MISSING"].format(names=", ".join(escape(m) for m in missing)), "warning") if missing else "")

    def _send_form(self, request, action: str, token: str, text: str, button: str, uids: list[int]) -> str:
        """Кнопка отправки; некому — кнопки нет."""
        return self._form(request, action, f'<input type="hidden" name="token" value="{token}">'
                          f'<input type="hidden" name="text" value="{escape(text)}">', button.format(n=len(uids))) if uids else ""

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
        move = pending["target"] == "move"
        if move and not self._can_move():
            return STALE_BROADCAST
        markup = {"inline_keyboard": [[{"text": _T["MOVE_BUTTON"],
                                        "url": f"https://{bots.link(bots.DAY)}?start={bots.MOVE}"}]]} if move else None
        sent = blocked = failed = skipped = 0
        for i, uid in enumerate(pending["uids"]):
            if i and self.pause:
                await asyncio.sleep(self.pause)
            if move and bots.DAY in self.control.bot_chats(uid):  # перешёл, пока шла отправка
                skipped += 1
                continue
            try:
                with bots.only(bots.VOICE) if move else contextlib.nullcontext():  # LOG-62: зовём из старого чата
                    await self.tg.send_message(uid, text, reply_markup=markup)
                sent += 1
            except (TelegramBlocked, TelegramDeactivated):
                blocked += 1
            except TelegramError:
                failed += 1
        self.control.broadcast_log(pending["target"], len(pending["uids"]), sent, blocked, failed)
        log.info("admin: broadcast sent=%s blocked=%s failed=%s", sent, blocked, failed)
        return (_T["BROADCAST_DONE"].format(sent=sent, blocked=blocked, failed=failed)
                + (_T["BROADCAST_MOVE_DONE"].format(skipped=skipped) if skipped else ""))

    # --- отзывы (этап 12) -----------------------------------------------------------------------------------------
    def _day(self, ts: float) -> str:
        return datetime.fromtimestamp(ts, self.shared.cfg.tz).strftime("%d.%m.%Y")

    def _feedback_body(self, request) -> str:
        parts = [ui.card(
            f'<p class="text-secondary measure">'
            f'{_T["FEEDBACK_INTRO"].format(days=feedback_mod.ACCEPT_DAYS, keep=feedback_mod.KEEP_DAYS)}</p>'
            + self._form(request, "/feedback/preview", self._compose(feedback_mod.QUESTION_MAX), _T["PREVIEW_BUTTON"])), f'<h2 class="mt-4">{_T["FEEDBACK_REQUESTS_H"]}</h2>']
        requests = self.control.feedback_list()
        if not requests:
            parts.append(ui.card(ui.empty(_T["FEEDBACK_NONE"])))
        for k, r in enumerate(requests):
            body = (f'<div class="prose bg-surface-secondary rounded p-3 mb-3">{escape(r["text"])}</div>'
                    + ui.grid(list(zip(_T["FEEDBACK_STATS"], (str(r[x]) for x in ("recipients", "sent", "answered", "declined"))))))
            if r["sent"] < reports.K_MIN:
                body += '<div class="mt-3">' + ui.alert(_T["FEEDBACK_FEW_WARN"], "warning") + "</div>"
            answers = [('<div class="border-top py-3"><div class="text-secondary small mb-1">'
                        + escape(_T["FEEDBACK_ANSWER"].format(i=i, date=self._answer_day(a)))
                        + f'</div><div class="prose measure">{escape(a["answer"])}</div></div>')
                       for i, a in enumerate(self.control.feedback_answers(r["id"]), 1)]
            body += '<div class="mt-3">' + ("".join(answers[:ANSWERS_SHOWN]) or f'<p class="text-secondary">{_T["FEEDBACK_NO_ANSWERS"]}</p>')
            if len(answers) > ANSWERS_SHOWN:
                body += ui.fold(_T["MORE"].format(n=len(answers) - ANSWERS_SHOWN), "".join(answers[ANSWERS_SHOWN:]))
            body += "</div>" + self._reveal(_T["FEEDBACK_REMOVE_BUTTON"], _T["FEEDBACK_REMOVE_WARN"], self._form(
                request, "/feedback/remove", f'<input type="hidden" name="id" value="{r["id"]}">',
                _T["FEEDBACK_REMOVE_CONFIRM"], "danger"))
            title = _T["FEEDBACK_REQUEST"].format(n=r["id"], date=self._day(r["at"]), until=self._day(r["closes_at"]))
            parts.append(ui.card(body, title) if k == 0 else ui.card(ui.fold(
                f'{title}. {_T["FEEDBACK_ANSWERED"].format(n=r["answered"])}', f'<div class="pt-3">{body}</div>', "big")))
        return "".join(parts)

    @staticmethod
    def _answer_day(a: dict) -> str:
        """`answered_on` (YYYY-MM-DD, пояс владельца) → «13.12.2026»; времени ответа нет нигде."""
        day = str(a["answered_on"])
        return Admin._iso_day(day) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) else "—"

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
        until = self._day(self.clock() + feedback_mod.ACCEPT_DAYS * 86400)
        body = self._recipients(uids, missing)
        if uids and len(uids) < reports.K_MIN:
            body += ui.alert(_T["FEEDBACK_FEW_WARN"], "warning")
        body += (f'<p>{escape(_T["FEEDBACK_UNTIL"].format(date=until))}</p>'
                 f'<h2 class="h3">{_T["FEEDBACK_PREVIEW_H"]}</h2>'
                 f'<div class="prose bg-surface-secondary rounded p-3">{escape(feedback_mod.question_text(text))}</div>'
                 '<p class="text-secondary mt-2">' + escape(_T["FEEDBACK_BUTTONS"].format(
                     answer=feedback_mod.T_FB_BTN_ANSWER, decline=feedback_mod.T_FB_BTN_DECLINE)) + "</p>")
        return self._page(request, _T["FEEDBACK_CONFIRM_TITLE"], self._decide(body, self._send_form(
            request, "/feedback/send", token, text, _T["FEEDBACK_SEND"], uids), "/feedback"))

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
        cases = self.control.heirs_cases(HEIRS_MAX)
        page = ui.page_of(request.query.get("p", ""), PAGE, len(cases))
        for c in cases[(page - 1) * PAGE:page * PAGE]:
            uid = self.control.heirs_case_uid(c["id"])
            due = c["warned_at"] is not None or c["fired_at"] is not None or c["state"] in ("need_switch", "fired")
            emails = self.control.heirs_emails(uid) if uid is not None and due else []
            alias = self.notify.alias(uid) if self.notify is not None else "—"
            lines = self.notify.statuses(c["id"], emails) if self.notify is not None else "\n".join(emails)
            kind = {"fired": "danger", "need_switch": "danger", "warned": "warning"}.get(c["state"], "secondary")
            rows.append(("", [str(c["id"]), escape(alias), ui.badge(_T["HEIRS_STATE"].get(c["state"], c["state"]), kind),
                              escape(self._stamp(c["warned_at"])), escape(self._stamp(c["fired_at"])),
                              escape(lines).replace("\n", "<br>")]))
        body = self._mail_banners() + ui.hint(_T["HEIRS_INTRO"])
        cols = list(zip(_T["HEIRS_HEAD"], ("c-id", "c-name", "c-state", "c-date", "c-date", "c-mail")))
        body += ui.card(ui.listing(cols, rows, "heirs") if rows else ui.empty(_T["HEIRS_NONE"]), flush=True)
        body += ui.pager(page, PAGE, len(cases), lambda n: ui.link("/heirs", p=n), PAGER)
        return self._page(request, _T["HEIRS_TITLE"], body)

    def _admins_body(self, request) -> str:
        active, gone = [], []
        for a in self.control.admins():
            added = self._day(a["added_at"]) + (ui.sub(_T["ADMINS_ADDED_BY"].format(n=a["added_by"])) if a["added_by"] else "")
            row = [str(a["id"]), escape(a["email"] or "—"), str(a["tg_id"]), added]
            if a["removed_at"] is not None:
                gone.append(("", row + [ui.badge(_T["ADMINS_REMOVED_STATE"]) + ui.sub(self._day(a["removed_at"])), ""]))
                continue
            hidden = f'<input type="hidden" name="id" value="{a["id"]}">'
            email = "" if self._seeded(a) else ui.fold(_T["ADMINS_EMAIL_EDIT"], self._form(
                request, "/admins/email", hidden + '<input type="email" class="form-control" name="email" value="'
                + escape(a["email"] or "") + f'" aria-label="{escape(_T["ADMINS_EMAIL_PLACEHOLDER"])}" '
                f'placeholder="{escape(_T["ADMINS_EMAIL_PLACEHOLDER"])}" required>',
                _T["ADMINS_EMAIL_BUTTON"], "outline-primary", "input-group"), "edit")
            action = self._reveal(_T["ADMINS_REMOVE_BUTTON"], _T["ADMINS_REMOVE_WARN"], self._form(
                request, "/admins/remove", hidden, _T["ADMINS_REMOVE_CONFIRM"], "danger"))
            state = ui.badge(_T["ADMINS_TG_BLOCKED"] if a["tg_blocked_at"] else _T["ADMINS_ACTIVE"],
                             "warning" if a["tg_blocked_at"] else "success")
            active.append(("", row + [state, f'<div class="acts">{email}{action}</div>']))
        cols = list(zip(_T["ADMINS_HEAD"], ("c-id", "c-name", "c-mid", "c-date", "c-state", "c-act")))
        add = self._form(request, "/admins/add", (
            ui.columns([ui.field(_T["ADMINS_EMAIL_LABEL"], '<input type="email" class="form-control" name="email" required>',
                                 _T["ADMINS_EMAIL_NOTE"]),
                        ui.field(_T["ADMINS_TG_LABEL"], '<input type="text" inputmode="numeric" class="form-control" name="tg_id" '
                                                        'required>', _T["ADMINS_TG_NOTE"])])),
            _T["ADMINS_ADD_BUTTON"])
        return (self._mail_banners() + ui.card(ui.listing(cols, active, "admins"), flush=True)
                + ui.card(add, _T["ADMINS_ADD_H"])
                + (ui.card(ui.fold(_T["ADMINS_GONE"].format(n=len(gone)), ui.listing(cols, gone, "admins"), "big")) if gone else "")
                + ui.hint(_T["ADMINS_INTRO"]))

    async def admins_page(self, request: web.Request) -> web.Response:
        return self._page(request, _T["ADMINS_TITLE"], self._admins_body(request))

    @staticmethod
    def _seeded(row: dict) -> bool:
        """Админ №1 из засева (`added_by` пусто): его почту задаёт только `OWNER_EMAIL` на сервере (LOG-41)."""
        return row["added_by"] is None

    def _email_taken(self, email: str, admin_id: int | None = None) -> bool:
        """Почта входа уже у другого действующего админа: один адрес Google — один админ."""
        row = self.control.admin_by_email(email)
        return row is not None and row["id"] != admin_id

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
        elif email is None:
            notice = _T["ADMINS_NEED_EMAIL"]  # LOG-41: без почты Google админ не войдёт
        elif self._email_taken(email):
            notice = _T["ADMINS_EMAIL_TAKEN"]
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
        elif self._seeded(row):
            notice = _T["ADMINS_EMAIL_OWNER"]
        elif email is False:
            notice = _T["ADMINS_BAD_EMAIL"]
        elif email is None:
            notice = _T["ADMINS_NEED_EMAIL"]
        elif self._email_taken(email, target):
            notice = _T["ADMINS_EMAIL_TAKEN"]
        else:
            self.control.admin_set_email(target, email)
            self._log(request, "admin_email", f"admin:{target}")
            notice = _T["ADMINS_EMAIL_DONE"].format(n=target)
        return self._page(request, _T["ADMINS_TITLE"], self._admins_body(request), notice=notice)

    @staticmethod
    def _journal_words(actor: str, action: str, obj: str) -> tuple[str, str, str]:
        """Коды записи → слова для показа (LOG-59). В базе и в хеше остаются коды; незнакомый код — как есть."""
        kind, _, n = actor.partition(":")
        who = _T["JOURNAL_ACTOR"].format(n=n) if kind == "admin" and n else actor
        head, _, tail = obj.partition(":")
        if not obj:
            what = "—"
        elif action == "view":
            what = SECTION_NAME.get(obj, obj)
        elif action == "login_denied":
            what = _T["JOURNAL_REASONS"].get(obj, obj)
        elif ">" in tail:  # «кедр:100>150», «кедр:off>on»
            was, now = (_T["JOURNAL_SWITCH"].get(x, x) for x in tail.split(">", 1))
            what = f"{head}: {was} → {now}"
        else:
            what = _T["JOURNAL_OBJECTS"][head].format(n=tail) if tail and head in _T["JOURNAL_OBJECTS"] else obj
        return who, _T["JOURNAL_ACTIONS"].get(action, action), what

    def _midnight(self, raw: str, after: int = 0) -> float | None:
        """`2026-12-15` из поля даты → полночь этого дня (или через `after` дней) в поясе владельца; не дата — None."""
        try:
            d = date.fromisoformat(raw) + timedelta(days=after)
            return datetime(d.year, d.month, d.day, tzinfo=self.shared.cfg.tz).timestamp()
        except (ValueError, OverflowError):
            return None

    async def journal_page(self, request: web.Request) -> web.Response:
        """Журнал по страницам (LOG-63): по умолчанию — действия, просмотры разделов отдельно; фильтр по админу и датам —
        в адресе. «Проверить цепочку» — GET `?verify=1`: пересчёт без изменений данных (сама проверка пишется в журнал
        записью `journal_verify`)."""
        notice, q = "", request.query
        if q.get("verify") == "1":
            ok, bad, n, h = self.journal.verify()
            self._log(request, "journal_verify")
            notice = (_T["AUDIT_OK"].format(n=n, hash=h[:12]) if ok
                      else _T["AUDIT_BAD"].format(bad=bad, n=n, hash=h[:12]))
        kinds = _T["AUDIT_KINDS"]
        kind = q.get("show") if q.get("show") in kinds else "acts"
        admins = [str(a["id"]) for a in self.control.admins()]
        who = q.get("who") if q.get("who") in (*admins, "vetka") else ""
        since, until = self._midnight(q.get("from", "")), self._midnight(q.get("to", ""), 1)
        state = {"show": "" if kind == "acts" else kind, "who": who, "from": q.get("from") if since is not None else "",
                 "to": q.get("to") if until is not None else ""}
        actor = f"admin:{who}" if who in admins else who
        total, _ = self.journal.page(kind, actor, since, until, limit=0)
        page = ui.page_of(q.get("p", ""), PAGE, total)
        _, found = self.journal.page(kind, actor, since, until, PAGE, (page - 1) * PAGE)
        changes = self.journal.changes([r["n"] for r in found])  # LOG-74: «было → стало» у записей о ссылках
        rows = []
        for r in found:
            who, act, what = ("" if x == "—" else escape(x) for x in self._journal_words(r["actor"], r["action"], r["obj"]))
            if r["n"] in changes:
                was, now = changes[r["n"]]
                what += (" " if what else "") + escape((_T["JOURNAL_CHANGE"] if was else _T["JOURNAL_CHANGE_NEW"]).format(
                    before=was, after=now or _T["JOURNAL_EMPTY"]))
            rows.append(("", [self._stamp(r["at"]), who, act, what, str(r["n"])]))
        body = ui.chips([(text, None, ui.link("/journal", **{**state, "show": "" if key == "acts" else key}), key == kind)
                         for key, text in kinds.items()], _T["FILTER"])
        options = "".join(f'<option value="{v}"{" selected" if v == who else ""}>{escape(text)}</option>' for v, text in (
            ("", _T["AUDIT_ANYONE"]), *((n, _T["JOURNAL_ACTOR"].format(n=n)) for n in admins), ("vetka", "vetka")))
        show = f'<input type="hidden" name="show" value="{kind}">' if kind != "acts" else ""

        def day(name: str, label: str) -> str:
            return (f'<label><span class="form-label">{escape(label)}</span><input type="date" class="form-control" name="{name}" '
                    f'value="{escape(state[name] or "")}"></label>')

        body += (f'<form class="find journal-find" method="get" action="/journal">{show}<label><span class="form-label">{escape(_T["AUDIT_WHO"])}'
                 f'</span><select class="form-select" name="who">{options}</select></label>{day("from", _T["AUDIT_FROM"])}{day("to", _T["AUDIT_TO"])}'
                 f'<button type="submit" class="btn btn-outline-primary">{escape(_T["AUDIT_SHOW"])}</button>'
                 + (f'<a class="btn btn-outline-secondary" href="{ui.link("/journal", show=state["show"])}">{escape(_T["FIND_CLEAR"])}</a>'
                    if who or state["from"] or state["to"] else "") + "</form>")
        head = _T["AUDIT_HEAD"]
        cols = [(head[0], "c-date"), (head[1], "c-mid"), (head[2], "c-name"), (head[3], "c-what"), (head[4], "c-n")]
        body += ui.card(ui.listing(cols, rows, "log") if rows else ui.empty(
            _T["NOT_FOUND"] if any(state.values()) else _T["AUDIT_NONE"]), flush=True)
        body += ui.pager(page, PAGE, total, lambda n: ui.link("/journal", **state, p=n), PAGER)
        n, h = self.journal.head()
        body += ui.card(f'<p class="measure mb-2">{_T["AUDIT_INTRO"]} {escape(self._zone())}</p>'
                        f'<p class="text-secondary">{escape(_T["AUDIT_HEAD_LINE"].format(n=n, hash=h[:12]))}</p>'
                        f'<a class="btn btn-outline-primary" href="/journal?verify=1">{_T["AUDIT_VERIFY"]}</a>', _T["AUDIT_CHAIN_H"])
        return self._page(request, _T["AUDIT_TITLE"], body, notice=notice)
