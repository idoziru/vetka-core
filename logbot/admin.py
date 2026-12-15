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
выводит Cloudflare Tunnel (`cloudflared`, его запускает `logbot.boot`) на `ADMIN_HOST` (vetkamng.dimafilatov.ru).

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
словом подтверждения; снятие стопа открывает ящики готовых гостей и ставит им кнопку меню), расход `/spend` (суммы —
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
"""

from __future__ import annotations

import asyncio
import base64
import functools
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from collections import Counter
from datetime import datetime
from html import escape
from typing import Awaitable, Callable

from aiohttp import web

from . import behavior
from . import box as box_mod
from . import erase as erase_mod
from . import heirs as heirs_mod
from . import limits as limits_mod
from . import feedback as feedback_mod
from . import health as health_mod
from . import journal as journal_mod
from . import mail as mail_mod
from . import metrics, oidc, promo as promo_mod, reports
from .access import BOT_LINK, days_text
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
SECTIONS = {"/": "feed", "/people": "people", "/access": "access", "/promo": "promo", "/settings": "settings",
            "/spend": "spend",
            "/health-view": "health", "/metrics": "metrics", "/metrics.csv": "metrics_csv",
            "/metrics-summary.csv": "metrics_csv", "/broadcast": "broadcast",
            "/feedback": "feedback", "/heirs": "heirs", "/admins": "admins", "/journal": "journal"}
JOURNAL_ROWS = 200
LOCAL = re.compile(r"(127\.0\.0\.1|localhost)(:\d{1,5})?")
LIMIT_LABEL = _T["LIMIT_LABEL"]  # ключи: ok, warn, blocked, pool
STEP_LABEL = _T["STEP_LABEL"]  # ключи — шаги онбординга `control.people.step`
APP_LABEL = _T["APP_LABEL"]  # ключи — статусы заявки
NAV = _T["NAV"]  # (адрес раздела, подпись)
# Пункт 274: фоновые циклы в «Здоровье» и ленте — по-русски. Имя цикла (`LoopSpec.name`) → [название, что делает];
# чей цикл (метка `Dispatcher`: роль ящика, `system`, `keeper`) → подпись. Незнакомое имя показывается как есть.
LOOP_NAMES = _T["LOOP_NAMES"]
LOOP_OWNER = _T["LOOP_OWNER"]
DUR = _T["DUR"]  # ключи: soon, min, hours, days
HEALTH_PATH = "/health-view"
HEALTH_LEVEL = {**_T["HEALTH_LEVEL"], health_mod.IDLE: _T["HEALTH_LEVEL"]["none"]}  # уровень `health.Light` → слово
HEALTH_ITEMS = _T["HEALTH_ITEMS"]  # показатель → title, details и варианты: [что это значит, что сделать]
HEALTH_REASON = _T["HEALTH_REASON"]  # `health.reason_of` → слова
HEALTH_SIGN = {"ok": "✓", "warn": "!", "bad": "✕", "none": "?", "idle": "?"}  # знак внутри кружка: уровень виден и без цвета
HEALTH_PAGE_STALE_MS = 300_000  # мс: дольше открытая страница показывает прошлое, а не настоящее
MAIL_WINDOW = mail_mod.STALE_ADMIN  # с: за сколько считаем неотправленные письма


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
# Общий вид всех страниц (пункт 274): шапка с разделами, крупные кнопки и поля (16px — iOS не увеличивает страницу
# при вводе), таблицы `_table` на узком экране (до 720px) — карточками: строка — блок, ячейка — строка «заголовок:
# значение» из `data-label`. Стили — по тегам и классам, без привязки к разделу: новые поля и формы подхватывают их сами.
STYLE = """
:root{--ink:#1d1d1f;--muted:#6e6e73;--line:#e3e3e8;--bg:#f5f5f7;--card:#fff;--accent:#3d5afe;--accent-ink:#fff;
--note:#eef1ff;--warn:#fff4dc;--warn-line:#e0a000}
*{box-sizing:border-box}
body{font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;color:var(--ink);background:var(--bg)}
header{background:var(--card);border-bottom:1px solid var(--line)}
nav{max-width:1200px;margin:0 auto;padding:10px 16px;display:flex;flex-wrap:wrap;gap:6px;align-items:center}
nav a{padding:6px 12px;border-radius:999px;color:var(--ink);text-decoration:none;white-space:nowrap}
nav a:hover{background:var(--bg)}nav a[aria-current=page]{background:var(--accent);color:var(--accent-ink)}
nav form{margin:0 0 0 auto;display:block}nav button{background:transparent;color:var(--muted);border-color:var(--line)}
main{max-width:1200px;margin:0 auto;padding:16px 16px 48px}
h1{font-size:26px;line-height:1.2;margin:8px 0 16px}h2{font-size:19px;margin:28px 0 10px}
p,ul{margin:8px 0}li{margin:4px 0}a{color:var(--accent)}
.note,.warn{border-radius:8px;padding:10px 14px;margin:12px 0;white-space:pre-wrap;overflow-wrap:anywhere}
.note{background:var(--note);border-left:4px solid var(--accent)}
.warn{background:var(--warn);border-left:4px solid var(--warn-line)}
.hint{color:var(--muted);font-size:14px}
button,a.btn{font:inherit;font-size:15px;min-height:40px;padding:8px 16px;border-radius:8px;cursor:pointer;
border:1px solid var(--accent);background:var(--accent);color:var(--accent-ink);text-decoration:none;
display:inline-flex;align-items:center;justify-content:center;text-align:center}
button:disabled{opacity:.6;cursor:default}
input[type=text],input[type=email],input:not([type]),textarea,select{font:inherit;font-size:16px;min-height:40px;
padding:8px 10px;border:1px solid #c7c7cc;border-radius:8px;background:#fff;color:var(--ink);width:100%;
max-width:520px;display:block;margin-top:4px}
textarea{min-height:120px}input[type=checkbox],input[type=radio]{width:18px;height:18px;margin:0 8px 0 0;
vertical-align:-3px}
label{cursor:pointer}form{margin:8px 0}form.inline{display:inline-flex;flex-wrap:wrap;gap:6px;align-items:center;
margin:3px 6px 3px 0}form.inline label{display:inline-flex;align-items:center;gap:6px}
form.inline input[type=text]{display:inline-block;width:6em;margin:0}
table{border-collapse:collapse;margin:8px 0 16px;background:var(--card);border-radius:10px;overflow:hidden;
box-shadow:0 0 0 1px var(--line)}
td,th{border-bottom:1px solid var(--line);padding:8px 12px;text-align:left;vertical-align:top;overflow-wrap:break-word}
th{background:#fafafc;font-size:14px;font-weight:600;color:var(--muted)}tr:last-child td{border-bottom:0}
table.cards{width:100%}td.act{white-space:normal}
table:not(.cards){display:block;max-width:100%;overflow-x:auto;width:max-content}
small,.sub{display:block;color:var(--muted);font-size:13px;line-height:1.35;margin-top:2px}
.light{display:inline-flex;align-items:center;justify-content:center;flex:none;width:22px;height:22px;border-radius:50%;
font-size:14px;font-weight:700;line-height:1;color:#fff;background:#6e6e73}
.light.lv-ok{background:#1e7d3c}.light.lv-warn{background:#ffc53d;color:#1d1d1f}.light.lv-bad{background:#c62828}
nav .light{width:18px;height:18px;font-size:12px;margin-left:6px;vertical-align:middle;position:relative;top:-1px;box-shadow:0 0 0 2px var(--card)}
.vh{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
.total{display:flex;gap:16px;align-items:center;border-radius:12px;padding:18px 20px;margin:0 0 20px;
background:var(--card);border:2px solid #6e6e73}
.total .light{width:44px;height:44px;font-size:26px}.total b{display:block;font-size:24px;line-height:1.25}
.total.lv-ok{background:#e8f6ec;border-color:#1e7d3c}.total.lv-warn{background:var(--warn);border-color:var(--warn-line)}
.total.lv-bad{background:#fdeaea;border-color:#c62828}.total div{min-width:0}
.total .old{display:none}.stale .total{background:var(--card);border-color:#6e6e73}
.stale .total .old{display:block}.stale .total .now{display:none}
.stale .light{background:#6e6e73!important;color:#fff!important}.stale .item{opacity:.5}
.item{display:flex;gap:12px;background:var(--card);border-radius:10px;box-shadow:0 0 0 1px var(--line);
padding:12px 16px;margin:0 0 8px}.item>div{min-width:0;flex:1}.item p{margin:2px 0 0}
.item.lv-bad{box-shadow:0 0 0 2px #c62828}.item.lv-warn{box-shadow:0 0 0 2px var(--warn-line)}
.item .word{font-size:14px;font-weight:600;margin-left:8px;white-space:nowrap}
.item.lv-ok .word{color:#1e7d3c}.item.lv-warn .word{color:#7a5600}.item.lv-bad .word{color:#c62828}
.item.lv-none .word,.item.lv-idle .word{color:#55555a}
.item .tag{color:var(--muted);font-size:13px;margin-left:8px}
.item details{margin-top:4px;color:var(--muted);font-size:13px}.item summary{cursor:pointer;padding:4px 0}
.group>summary{cursor:pointer;font-weight:600;padding:8px 0;margin:20px 0 4px}
svg.bars{max-width:100%;height:auto}svg.bars text{font:12px system-ui,sans-serif;fill:#1d1d1f}
svg.bars rect{fill:var(--accent)}
@media (max-width:720px){
html,body{overflow-wrap:anywhere}h1{font-size:22px}main{padding:12px 16px 40px}nav{padding:8px 12px;gap:4px}nav a{padding:6px 10px}
table.cards,table.cards tbody,table.cards tr,table.cards td{display:block;width:100%}
table.cards{background:transparent;box-shadow:none}table.cards tr:first-child{display:none}
table.cards tr{background:var(--card);border-radius:10px;box-shadow:0 0 0 1px var(--line);margin:0 0 12px;
padding:6px 0}
table.cards td{border:0;padding:6px 14px;overflow-wrap:anywhere}
table.cards td[data-label]{display:grid;grid-template-columns:40% minmax(0,1fr);gap:12px}
table.cards td[data-label]::before{content:attr(data-label);color:var(--muted);font-size:14px}
table.cards td.act{display:block;padding-top:8px}table.cards td.act:empty{display:none}
form.inline{display:flex;width:100%;margin:6px 0}form.inline button{flex:1 1 auto}
button,a.btn{width:auto}main>form>button,form:not(.inline)>button{width:100%;max-width:520px}
}
"""# Общий скрипт каждой страницы: на время отправки формы кнопка выключена и подписана «Идёт…», повторная отправка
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

# Открытая вкладка не знает, что случилось после загрузки: через `HEALTH_PAGE_STALE_MS` светофоры сереют (`.stale`)
STALE_SCRIPT = (
    "(function(){var t=Date.now();function c(){if(Date.now()-t>=" + str(HEALTH_PAGE_STALE_MS) + "){"
    "document.documentElement.classList.add('stale');document.querySelectorAll('.light').forEach(function(e){"
    "e.textContent='?';});document.querySelectorAll('nav .vh').forEach(function(e){"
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
        self.notify = notify  # heirs.Notify; без него псевдонимов нет («—»)
        self._viewed: dict[tuple[str, str], float] = {}  # (n сессии, раздел) → когда записан просмотр
        self._spent: dict[str, float] = {}  # LOG-41: потраченные state входа → их срок (повтор ответа Google)
        # LOG-41: когда писались строки журнала об отказах — отдельно до cookie (`early`) и после (`checked`)
        self._denied_at: dict[str, list[float]] = {"early": [], "checked": []}
        self._out: dict[str, float] = {}  # LOG-41: n сессий после выхода → их срок

    # --- приложение и защита -----------------------------------------------------------------------------------
    def app(self) -> web.Application:
        app = web.Application(middlewares=[self._journal, self._guard], client_max_size=64 * 1024)
        r = app.router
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
            resp = web.Response(status=e.status, text=e.reason, headers={"Location": e.location}
                                if isinstance(e, web.HTTPRedirection) else None)
        return self._headers(request, resp)

    async def _checked(self, request: web.Request, handler):
        if not self._host_ok(request.host):
            return web.Response(status=421, text="Wrong host")
        if request.method == "POST" and not self._origin_ok(request):
            return web.Response(status=403, text="Forbidden")
        if request.path in LOGIN_PATHS:
            return await handler(request)
        got = self.session.check(request.cookies.get(COOKIE), self.control.admin_get)
        if got is not None and got[0] in self._out:
            got = None  # сессия после выхода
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
            f"default-src 'self'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "img-src 'self' data:; connect-src 'self'; frame-src 'none'; "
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

    def _page(self, request, title: str, body: str, notice: str = "", status: int = 200,
              head: str = "") -> web.Response:
        nonce = request[NONCE]
        here = request.path
        cur = ' aria-current="page"'
        light = self._light(health_mod.overall([i["level"] for i in self._health()])) if SID in request else ""
        nav = "".join(f'<a href="{href}"{cur if here == href else ""}>{escape(name)}'
                      f'{light if href == HEALTH_PATH else ""}</a>' for href, name in NAV)
        if SID in request:
            nav += self._form(request, "/logout", "", _T["LOGOUT"])
        stop = f'<p class="warn">{_T["STOP_BANNER"]}</p>' if self.control.stopped() else ""
        note = f'<div class="note">{escape(notice)}</div>' if notice else ""
        html = (f'<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" '
                f'content="width=device-width,initial-scale=1">{head}<title>{escape(title)} — vetka</title>'
                f'<style nonce="{nonce}">{STYLE}</style></head><body><header><nav>{nav}</nav></header><main>'
                f'<h1>{escape(title)}</h1>{stop}{note}{body}</main><script nonce="{nonce}">{BUSY_SCRIPT}{STALE_SCRIPT}</script>'
                '</body></html>')
        return web.Response(text=html, content_type="text/html", status=status)

    @staticmethod
    def _table(head: tuple[str, ...], rows: list[list[str]]) -> str:
        """Ячейки `rows` уже экранированы вызывающим. Каждая ячейка несёт подпись своего столбца (`data-label`), её
        значение — в `<div>`: на телефоне таблица — карточки «заголовок | значение» сеткой (`STYLE`); столбец без
        заголовка — кнопки строки (`act`)."""
        th = "".join(f"<th>{escape(h)}</th>" for h in head)
        labels = [escape(h) for h in head]

        def td(i: int, c: str) -> str:
            if i < len(labels) and labels[i]:
                return f'<td data-label="{labels[i]}"><div>{c}</div></td>'
            return f'<td class="act">{c}</td>'

        return f'<table class="cards"><tr>{th}</tr>' + "".join(
            "<tr>" + "".join(td(i, c) for i, c in enumerate(r)) + "</tr>" for r in rows) + "</table>"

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
            return self._page(request, _T["LOGIN_TITLE"], f'<p class="warn">{_T["LOGIN_NOT_CONFIGURED"]}</p>')
        body = (f'<p>{_T["LOGIN_INTRO"]}</p>'
                f'<p><a class="btn" href="/login/google">{_T["LOGIN_BUTTON"]}</a></p>')
        return self._page(request, _T["LOGIN_TITLE"], body)

    async def login_google(self, request: web.Request) -> web.Response:
        """Начало входа: state, nonce и PKCE-verifier — в подписанную cookie `OIDC_COOKIE` (`Lax`: её должен получить
        callback после перехода с сайта Google), браузер — на экран Google."""
        if not self._google_ready():
            return self._page(request, _T["LOGIN_TITLE"], f'<p class="warn">{_T["LOGIN_NOT_CONFIGURED"]}</p>',
                              status=503)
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
            return self._page(request, _T["LOGIN_TITLE"], f'<p class="warn">{_T["LOGIN_NOT_CONFIGURED"]}</p>',
                              status=503)
        again = f'<p><a class="btn" href="/login">{_T["LOGIN_AGAIN"]}</a></p>'
        try:
            row = await self._google_admin(request)
        except oidc.LoginError as e:
            self._denied(e.reason)
            text, status = {"state": (_T["LOGIN_FAILED"], 400), "exchange": (_T["LOGIN_FAILED"], 502),
                            "denied": (_T["LOGIN_CANCELLED"], 400)}.get(e.reason, (_T["LOGIN_DENIED"], 403))
            return self._drop_oidc(self._page(request, _T["LOGIN_TITLE"], f"<p>{text}</p>{again}", status=status))
        log.info("admin: login ok")
        self.journal.append(f"admin:{row['id']}", "login")
        # Страница с переходом, а не 302: так первый `/` — переход со своей страницы, и `Strict`-cookie уходит
        resp = self._page(request, _T["LOGIN_TITLE"],
                          f'<p>{_T["LOGIN_DONE"]}</p><p><a class="btn" href="/">{_T["LOGIN_CONTINUE"]}</a></p>',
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
                     _T["FEED_ERROR"].format(label=escape(loop_owner(lp["label"])), name=escape(loop_title(lp["name"])),
                                             errors=lp["errors"],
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
        for p in self.control.admin_people(self.limits.view, self.limits.extra, self.limits.usage):
            action = self._access_forms(request, p) if p["ready"] else ""
            step = STEP_LABEL.get(p["step"], _T["STEP_NOT_STARTED"] if p["via"] == "nick" else "—")
            # пункт 274: «Путь» и «Заявка» — один столбец «Как пришёл», «Допущен» и «Ящик» — один «Дневник»
            via = _T["VIA_NICK"] if p["via"] == "nick" else _T["VIA_APPLICATION"].format(
                state=APP_LABEL.get(p["app"], "—"))
            book = _T["DIARY_OPEN"] if p["admitted"] else _T["DIARY_CLOSED"] if p["box"] else _T["DIARY_NONE"]
            rows.append([escape(p["label"]), escape(via), escape(step), escape(book),
                         _T["DRIVE_YES"] if p["drive"] else _T["NO"],
                         self._limit_cell(p), self._erase_cell(p["erase_due"]), action])
        if not rows:
            return f'<p>{_T["PEOPLE_EMPTY"]}</p>'
        return self._table(_T["PEOPLE_HEAD"], rows) + f'<p class="hint">{_T["PEOPLE_LEGEND"]}</p>'

    def _limit_cell(self, p: dict) -> str:
        """Состояние лимита, LOG-51 — ответы и $ личного периода (`limits.usage`, без K_MIN), LOG-52 — когда лимит
        обновится («через N дней, DD.MM»); LOG-45 — и пометка, если последнее сообщение о доступе не доставлено
        (снимается следующей удачной отправкой)."""
        u = p.get("usage")
        # пункт 274: при цифрах трат слово состояния — только когда оно что-то добавляет («лимит закончился»,
        # «безлимит»); «ок» и «80%» уже видны из «потрачено X из N, осталось p %»
        quiet = u is not None and p["limit"] in ("ok", "warn")
        cell = "" if quiet else escape(LIMIT_LABEL.get(p["limit"], "—"))
        if u is not None:
            if u["unlimited"]:
                lines = (_T["PEOPLE_ANSWERS_UNLIMITED"].format(spent=u["spent"]),
                         _T["PEOPLE_USD_UNLIMITED"].format(usd=self._money(u["usd"])))
            else:
                lines = (_T["PEOPLE_ANSWERS"].format(spent=u["spent"], allowance=int(u["allowance"]), p=u["left"]),
                         _T["PEOPLE_USD"].format(usd=self._money(u["usd"]), cap=self._money(u["cap"])),
                         _T["PEOPLE_RENEW"].format(days=days_text(u["renew_days"]), date=u["renew_date"]))
            # «92 %» не разрывается: знак процента не уходит на отдельную строку в узком столбце
            cell = "<br>".join(([cell] if cell else []) + [escape(line).replace(" %", "\u00a0%") for line in lines])
        if p.get("undelivered") is not None:
            cell += "<br>" + escape(_T["ACCESS_UNDELIVERED"].format(date=self._stamp(p["undelivered"])))
        return cell

    def _erase_cell(self, due) -> str:
        """Этап 10: человек попросил удалить данные — «до 20 декабря» (пояс владельца). Кнопок нет: отменяет только
        сам человек, ускорить нельзя."""
        if due is None:
            return "—"
        return escape(_T["ERASE_DUE"].format(date=erase_mod.day_text(due, self.shared.cfg.tz)))

    async def people(self, request: web.Request) -> web.Response:
        return self._page(request, _T["PEOPLE_TITLE"], self._people_body(request))

    # --- LOG-45: «Добавить ответов» и «Безлимит» (LOG-51: в ответах) ---------------------------------------------
    # Оба действия в два шага, как рассылка: форма в строке «Людей» → страница подтверждения с одноразовым токеном
    # (`_remember`, подпись — вид действия, значение и uid) → POST подтверждения через `_once` (двойной клик не
    # применяет второй раз). Журнал: `admin:<номер> extend|unlimited_on|unlimited_off|extra_removed
    # <слово>:<было>><стало>`. «Убрать добавленные ответы» — только у того, у кого есть прибавка этого периода.
    def _access_forms(self, request, p: dict) -> str:
        who = f'<input type="hidden" name="who" value="{escape(p["label"])}">'
        add = self._form(request, "/people/extend", who + (
            f'<label>{escape(_T["ADD_LABEL"])} <input type="text" name="answers" '
            f'value="{self.limits.answers_month()}" size="5"></label> '), _T["ADD_BUTTON"], "inline")
        on = not p.get("unlimited")
        switch = self._form(request, "/people/unlimited", who + f'<input type="hidden" name="on" value="{int(on)}">',
                            _T["UNLIMITED_ON_BUTTON"] if on else _T["UNLIMITED_OFF_BUTTON"], "inline")
        out = add + " " + switch
        if p.get("extra"):
            out += " " + self._form(request, "/people/extra-remove", who, _T["REMOVE_BUTTON"], "inline")
        return out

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
        return self._page(request, _T["PEOPLE_TITLE"], self._people_body(request), notice=notice)

    def _confirm(self, request, title: str, text: str, action: str, hidden: dict[str, str]) -> web.Response:
        inner = "".join(f'<input type="hidden" name="{k}" value="{escape(v)}">' for k, v in hidden.items())
        body = (f'<div class="note">{escape(text)}</div>' + self._form(request, action, inner, _T["CONFIRM_BUTTON"])
                + f'<p><a href="/people">{_T["CANCEL"]}</a></p>')
        return self._page(request, title, body)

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
        word = self.desk.word(uid)
        before = self.limits.month_answers(uid)
        text = _T["ADD_CONFIRM"].format(word=word, n=n, before=before, after=before + n,
                                        cap_before=self._cap_of(before), cap_after=self._cap_of(before + n),
                                        date=self.limits.renew_info(uid)[1])
        if self.limits.unlimited(uid):
            text += "\n" + _T["ADD_UNLIMITED_NOTE"]
        text += "\n" + _T["ADD_PERSON_NOTE"]
        token = self._remember(str(n), "", [uid], "extend")
        return self._confirm(request, _T["ADD_CONFIRM_TITLE"], text, "/people/extend/confirm",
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
        return _T["ADD_DONE" if res["sent"] else "ADD_DONE_NOT_SENT"].format(word=word, n=n, after=res["after"])

    async def unlimited(self, request: web.Request) -> web.Response:
        """«Безлимит», шаг 1: ничего не меняет — страница подтверждения: что перестанет или снова начнёт действовать."""
        form = request[FORM]
        uid, notice = self._person(str(form.get("who", "")).strip())
        if uid is None:
            return self._people(request, notice)
        on = form.get("on") == "1"
        word, limit = self.desk.word(uid), self.limits.month_answers(uid)
        text = _T["UNLIMITED_ON_CONFIRM" if on else "UNLIMITED_OFF_CONFIRM"].format(
            word=word, limit=limit, spent=self.limits.answers_spent(uid), cap=self._cap_of(limit))
        value = "on" if on else "off"
        token = self._remember(value, "", [uid], "unlimited")
        return self._confirm(request, _T["UNLIMITED_CONFIRM_TITLE"], text, "/people/unlimited/confirm",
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
            return _T["UNLIMITED_SAME_ON" if on else "UNLIMITED_SAME_OFF"].format(word=word)
        log.info("admin: unlimited %s", value)
        self._log(request, f"unlimited_{value}", f"{word}:{'off>on' if on else 'on>off'}")
        key = ("UNLIMITED_ON_DONE" if on else "UNLIMITED_OFF_DONE") + ("" if res["sent"] else "_NOT_SENT")
        return _T[key].format(word=word)

    async def extra_remove(self, request: web.Request) -> web.Response:
        """«Убрать добавленные ответы», шаг 1: ничего не меняет — страница подтверждения: прибавка, ответы периода до
        и после, сколько осталось бы. Токен подписан числом прибавки: изменилось — устарел."""
        form = request[FORM]
        uid, notice = self._person(str(form.get("who", "")).strip())
        if uid is None:
            return self._people(request, notice)
        word, extra = self.desk.word(uid), self.limits.extra(uid)
        if extra <= 0:
            return self._people(request, _T["REMOVE_NONE"].format(word=word))
        before = self.limits.month_answers(uid)
        after, spent = before - extra, self.limits.answers_spent(uid)
        text = _T["REMOVE_CONFIRM"].format(word=word, extra=extra, before=before, after=after, spent=spent,
                                           left=max(0, after - spent))
        token = self._remember(str(extra), "", [uid], "extra_removed")
        return self._confirm(request, _T["REMOVE_CONFIRM_TITLE"], text, "/people/extra-remove/confirm",
                             {"token": token, "answers": str(extra)})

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
            return _T["REMOVE_NONE"].format(word=word)
        log.info("admin: extra removed")
        self._log(request, "extra_removed", f"{word}:{res['before']}>{res['after']}")
        key = "REMOVE_DONE" if res["sent"] else "REMOVE_DONE_NOT_SENT"
        if res.get("unlimited"):  # безлимит включён: для человека ничего не изменилось, ему не писали
            key = "REMOVE_DONE_UNLIMITED"
        return _T[key].format(word=word, after=res["after"])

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

    # --- промокоды (LOG-50) ------------------------------------------------------------------------------------
    NOTE_MAX = 100  # знаков в заметке «кому выдан»

    def _promo_link(self, row: dict) -> str:
        if not promo_mod.linkable(row["code"]):
            return escape(_T["PROMO_NO_LINK"])
        return escape(f"{BOT_LINK}?start={promo_mod.LINK_PREFIX}{row['code']}")

    def _promo_row(self, request, row: dict, spend: dict[int, tuple[int, float]], funnel: dict[str, dict]) -> list[str]:
        kind = _T["PROMO_KIND"][row["kind"]].format(n=row["convs"], months=row["months"])
        uses = (_T["PROMO_USES"].format(n=row["uses"], m=row["max_uses"]) if row["max_uses"] is not None
                else _T["PROMO_USES_FREE"].format(n=row["uses"]))
        until = _T["PROMO_UNTIL"].format(day=row["until_day"]) if row["until_day"] else _T["PROMO_NO_UNTIL"]
        state = _T["PROMO_ON"] if row["active"] else _T["PROMO_OFF_STATE"]
        if row["new_only"]:
            state += ", " + _T["PROMO_NEW_ONLY"]
        n, usd = spend.get(row["id"], (0, 0.0))
        money = _T["PROMO_SPEND"].format(n=n, usd=f"{usd:.2f}")
        f = funnel.get(row["norm"])
        flow = _T["PROMO_FUNNEL"].format(applied=f["applied"], first=reports._exact(f["first"]),
                                         d7=reports._exact(f["d7"]), d30=reports._exact(f["d30"])) if f else "—"
        cid = f'<input type="hidden" name="id" value="{row["id"]}">'
        actions = (self._form(request, "/promo/toggle", cid + f'<input type="hidden" name="on" '
                              f'value="{0 if row["active"] else 1}">',
                              _T["PROMO_OFF_BUTTON"] if row["active"] else _T["PROMO_ON_BUTTON"], "inline")
                   + f' <a href="/promo?edit={row["id"]}">{_T["PROMO_EDIT_BUTTON"]}</a> '
                   + self._form(request, "/promo/revoke", cid, _T["PROMO_REVOKE_BUTTON"], "inline"))
        return [f"<b>{escape(row['code'])}</b>", self._promo_link(row), escape(row["note"] or "—"), escape(kind),
                escape(uses), escape(until), escape(state), escape(money), escape(flow), actions]

    def _promo_fields(self, request, values: dict, edit: dict | None = None) -> str:
        """Поля формы кода; `edit` — строка кода (код не меняется, в форме — номер)."""
        v = {k: "" if x is None else str(x) for k, x in values.items()}
        kind = v.get("kind") or promo_mod.STOCK
        if edit is None:
            head = (f'<p>{escape(_T["PROMO_FIELD_CODE"])}<input type="text" name="code" maxlength="12" '
                    f'value="{escape(v.get("code", ""))}" required></p>')
        else:
            head = f'<input type="hidden" name="id" value="{edit["id"]}">'
        radios = "".join(
            f'<label><input type="radio" name="kind" value="{k}"{" checked" if kind == k else ""}>{escape(label)}'
            f'</label> ' for k, label in ((promo_mod.STOCK, _T["PROMO_FIELD_STOCK"]),
                                          (promo_mod.MONTHLY, _T["PROMO_FIELD_MONTHLY"]))) if edit is None else ""
        lo, hi = promo_mod.CONVS_RANGE
        mlo, mhi = promo_mod.MONTHS_RANGE
        return (head + f'<p>{escape(_T["PROMO_FIELD_NOTE"])}<input type="text" name="note" maxlength="{self.NOTE_MAX}" '
                f'value="{escape(v.get("note", ""))}"></p>'
                + (f'<p>{escape(_T["PROMO_FIELD_KIND"])}: {radios}</p>' if radios else "")
                + f'<p>{escape(_T["PROMO_FIELD_CONVS"].format(lo=lo, hi=hi))}<input type="text" name="convs" '
                f'value="{escape(v.get("convs", ""))}" required></p>'
                f'<p>{escape(_T["PROMO_FIELD_MONTHS"].format(lo=mlo, hi=mhi))}<input type="text" name="months" '
                f'value="{escape(v.get("months", ""))}"></p>'
                f'<p>{escape(_T["PROMO_FIELD_MAX"])}<input type="text" name="max_uses" '
                f'value="{escape(v.get("max_uses", ""))}"></p>'
                f'<p>{escape(_T["PROMO_FIELD_UNTIL"])}<input type="text" name="until_day" '
                f'value="{escape(v.get("until_day", ""))}"></p>'
                f'<p><label><input type="checkbox" name="new_only" value="1"'
                f'{" checked" if v.get("new_only") in ("1", "True") else ""}>'
                f'{escape(_T["PROMO_FIELD_NEW"])}</label></p>')

    def _promo_body(self, request, values: dict | None = None) -> str:
        month = self.limits.month()
        spend = self.control.promo_draws_by_code(month)  # LOG-50: за календарный месяц UTC
        events = self.control.events()
        funnel = {r["code"]: r for r in reports.promo(events, self.control.life(), reports.active_windows(events))}
        rows = [self._promo_row(request, r, spend, funnel) for r in self.control.promo_list()]
        head = tuple(h.format(month=month) for h in _T["PROMO_HEAD"])
        parts = [f'<p>{escape(_T["PROMO_INTRO"])}</p>',
                 f'<p class="warn">{escape(_T["PROMO_WORD_NOTE"])}</p>',
                 self._table(head, rows) if rows else f'<p>{_T["PROMO_EMPTY"]}</p>']
        edit = None
        edit_id = self._int(request.query.get("edit", "")) if request.method == "GET" else None
        if edit_id is not None:
            edit = self.control.promo_get(edit_id)
        if edit is not None:
            parts.append(f'<h2>{escape(_T["PROMO_EDIT_H"].format(code=edit["code"]))}</h2>'
                         + self._form(request, "/promo/edit", self._promo_fields(request, edit, edit),
                                      _T["PROMO_SAVE_BUTTON"]))
        parts.append(f'<h2>{_T["PROMO_NEW_H"]}</h2>'
                     + self._form(request, "/promo/generate", "", _T["PROMO_GENERATE_BUTTON"])
                     + self._form(request, "/promo/new", self._promo_fields(request, values or {"convs": 10}),
                                  _T["PROMO_CREATE_BUTTON"]))
        return "".join(parts)

    def _promo_page(self, request, notice: str = "", values: dict | None = None) -> web.Response:
        return self._page(request, _T["PROMO_TITLE"], self._promo_body(request, values), notice=notice)

    async def promo_page(self, request: web.Request) -> web.Response:
        return self._promo_page(request)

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
        return self._promo_page(request, _T["PROMO_CREATED"].format(code=code))

    def _promo_row_of(self, form) -> dict | None:
        return self.control.promo_get(self._int(str(form.get("id", ""))))

    async def promo_edit(self, request: web.Request) -> web.Response:
        form = request[FORM]
        row = self._promo_row_of(form)
        if row is None:
            return self._promo_page(request, _T["PROMO_MISSING"])
        fields = self._promo_parse(self._promo_values(form), row["kind"])
        if fields is None:
            return self._promo_page(request, self._promo_bad())
        self.control.promo_edit(row["id"], **fields)
        log.info("admin: promo edit")
        self._log(request, "promo_edit", f"promo:{row['norm']}")
        return self._promo_page(request, _T["PROMO_SAVED"].format(code=row["code"]))

    async def promo_toggle(self, request: web.Request) -> web.Response:
        form = request[FORM]
        row = self._promo_row_of(form)
        if row is None:
            return self._promo_page(request, _T["PROMO_MISSING"])
        on = form.get("on") == "1"
        if not self.control.promo_set_active(row["id"], on):
            return self._promo_page(request, _T["PROMO_SAME"].format(code=row["code"]))
        log.info("admin: promo %s", "on" if on else "off")
        self._log(request, "promo_on" if on else "promo_off", f"promo:{row['norm']}")
        return self._promo_page(request, _T["PROMO_TURNED_ON" if on else "PROMO_TURNED_OFF"].format(code=row["code"]))

    async def promo_revoke(self, request: web.Request) -> web.Response:
        """«Снять у всех», шаг 1: ничего не меняет — страница подтверждения с одноразовым токеном."""
        row = self._promo_row_of(request[FORM])
        if row is None:
            return self._promo_page(request, _T["PROMO_MISSING"])
        n = self.control.promo_holders(row["id"])
        if not n:
            return self._promo_page(request, _T["PROMO_REVOKE_NONE"].format(code=row["code"]))
        token = self._remember(str(row["id"]), "", [], "promo_revoke")
        inner = (f'<input type="hidden" name="token" value="{token}">'
                 f'<input type="hidden" name="id" value="{row["id"]}">')
        body = (f'<div class="note">{escape(_T["PROMO_REVOKE_CONFIRM"].format(code=row["code"], n=n))}</div>'
                + self._form(request, "/promo/revoke/confirm", inner, _T["CONFIRM_BUTTON"])
                + f'<p><a href="/promo">{_T["CANCEL"]}</a></p>')
        return self._page(request, _T["PROMO_REVOKE_TITLE"], body)

    async def promo_revoke_confirm(self, request: web.Request) -> web.Response:
        """«Снять у всех», шаг 2: повтор того же POST не снимает второй раз и показывает итог первого."""
        form = request[FORM]
        token = str(form.get("token", ""))
        if not 16 <= len(token) <= 64:
            return self._promo_page(request, _T["PROMO_STALE"])
        return self._promo_page(request, await self._once(f"promo_revoke:{token}",
                                                          lambda: self._promo_revoke(request, token, form)))

    async def _promo_revoke(self, request, token: str, form) -> str:
        pending = self._take(token, str(form.get("id", "")), "promo_revoke")
        row = self._promo_row_of(form)
        if pending is None or row is None:
            return _T["PROMO_STALE"]
        res = await self.desk.promo_revoke(row["id"])
        log.info("admin: promo revoke")
        self._log(request, "promo_revoke", f"promo:{row['norm']}")
        return _T["PROMO_REVOKED"].format(code=row["code"], **res)

    # --- настройки и общий стоп --------------------------------------------------------------------------------
    def _settings_body(self, request) -> str:
        a, c, p = self.limits.answers_month(), self.limits.cap_month(), self.limits.pool_warn()
        limits_form = self._form(request, "/settings", (
            f'<p>{_T["GUEST_LIMIT_FIELD"].format(lo=limits_mod.ANSWERS_RANGE[0], hi=limits_mod.ANSWERS_RANGE[1])}'
            f'<input type="text" name="answers" value="{a}" required></p>'
            f'<p>{_T["CAP_FIELD"].format(lo=limits_mod.CAP_RANGE[0], hi=limits_mod.CAP_RANGE[1])}'
            f'<input type="text" name="guest_cap" value="{c:g}" required></p>'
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
            before = set(self.registry.by_uid)
            opened = self.registry.admit_ready()
            menus = await box_mod.set_guest_menus(self.shared, self.registry.boxes())
            # обещание «напишу, когда можно начинать»: тем, кому ящик открылся сейчас, — «можно начинать» (T_GO)
            for uid in sorted(set(self.registry.by_uid) - before):
                await self.desk.gate.go(uid)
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
        spent, cap = self.limits.pool_spent(), self.limits.pool_warn()
        k = self.control.spenders(month)
        parts = [f'<p>{_T["SPEND_MONTH"].format(month=escape(month))}</p>',
                 f'<p>{_T["SPEND_POOL"].format(state=escape(LIMIT_LABEL[_pool_state(spent, cap)]))}</p>']
        if k >= reports.K_MIN:
            parts.append(f'<p>{_T["SPEND_SUM"].format(spent=spent, cap=cap, k=k)}</p>')
        else:
            parts.append(f'<p class="note">{_T["SPEND_FEW"].format(few=reports.FEW, k=reports.K_MIN)}</p>')
        states = Counter(self.limits.view(uid) for uid in self.control.ready_guests())
        parts.append(f'<h2>{_T["SPEND_STATES_H"]}</h2>' + self._table(
            _T["SPEND_STATES_HEAD"], [[escape(LIMIT_LABEL[s]), str(states[s])] for s in LIMIT_LABEL if s != "pool"]))
        return self._page(request, _T["SPEND_TITLE"], "".join(parts))

    # --- здоровье ------------------------------------------------------------------------------------------------
    @staticmethod
    def _light(level: str) -> str:
        return (f'<span class="light lv-{level}" aria-hidden="true">{HEALTH_SIGN[level]}</span>'
                f'<span class="vh">{escape(HEALTH_LEVEL[level])}</span>')

    def _service_lights(self, now: float) -> list[tuple[str, Callable[[], health_mod.Light]]]:
        """Показатели, кроме фоновых задач: ключ `HEALTH_ITEMS` → правило из `health` на свежих числах."""
        sh, cfg, poller = self.shared, self.shared.cfg, self.registry.poller
        reply = self.control.get_state("keeper_reply")
        queue = self.notify.queue if self.notify is not None else None
        boxes = functools.cache(lambda: [b.health() for b in self.registry.boxes()])  # один раз на страницу

        def asked(what: str) -> float | None:  # самая старая запись, которая ждёт вызова, по всем дневникам
            return min((t for b in boxes() if (t := b["asked"][what]) is not None), default=None)

        return [
            ("access", lambda: health_mod.access(self.control.stopped())),
            ("telegram", lambda: health_mod.telegram(cfg.telegram_poll, poller.liveness() if poller else None,
                                                     box_mod.POLL_DEADLINE, box_mod.STUCK_WARN)),
            ("ai", lambda: health_mod.service(bool(cfg.openai_key), sh.ai.state, now, health_mod.AI_STALE,
                                              asked("ai"))),
            ("voice", lambda: health_mod.service(bool(cfg.openai_key), sh.voice.state, now, health_mod.VOICE_STALE,
                                                 asked("voice"))),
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
            texts = HEALTH_ITEMS[key]
            try:
                light = rule()
                fields = self._fields(light.fields)
                line, todo = (t.format(**fields) for t in texts[light.key])
                details = texts["details"].format(**fields) if fields else ""
            except Exception as e:
                log.warning("admin: health %s: %s", key, type(e).__name__)
                light = health_mod.Light(health_mod.NONE, "broken")
                (line, todo), details = _T["HEALTH_BROKEN"], type(e).__name__
            out.append({"title": texts["title"], "level": light.level, "line": line, "todo": todo, "details": details,
                        "loop": False})
        groups: dict[tuple[str, str], list[dict]] = {}
        for lp in self._snapshot():
            groups.setdefault((lp["label"], lp["name"]), []).append(lp)
        for (label, name), rows in groups.items():
            light = health_mod.loop(rows)
            title, what = LOOP_NAMES.get(name, (name, ""))
            fields = {**self._fields(light.fields), "what": what + "." if what else "", "owner": loop_owner(label)}
            line, todo = (t.format(**fields) for t in HEALTH_ITEMS["loop"][light.key])
            out.append({"title": title, "level": light.level, "line": line.strip(), "todo": todo,
                        "details": HEALTH_ITEMS["loop"]["details"].format(**fields), "loop": True})
        return sorted(out, key=lambda i: health_mod.ORDER[i["level"]])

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
            more = f'<span class="hint now">{escape(_T["HEALTH_IDLE"].format(count=self._points(idle)))}.</span> '
        at = datetime.fromtimestamp(self.clock(), self.shared.cfg.tz)
        hours = at.utcoffset().total_seconds() / 3600
        when = _T["HEALTH_CHECKED"].format(date=at.strftime("%d.%m.%Y"), time=at.strftime("%H:%M"), zone=f"{hours:+g}")
        return (f'<div class="total lv-{level}" role="status">'
                f'<span class="light lv-{level}" aria-hidden="true">{HEALTH_SIGN[level]}</span><div>'
                f'<b class="now">{escape(head)}</b><b class="old">{escape(_T["HEALTH_OLD"])}</b>{more}'
                f'<span class="hint">{escape(when)} <a href="{HEALTH_PATH}">{escape(_T["HEALTH_AGAIN"])}</a></span>'
                '</div></div>')

    @staticmethod
    def _health_item(i: dict, tag: bool) -> str:
        level = i["level"]
        return (f'<div class="item lv-{level}"><span class="light lv-{level}" aria-hidden="true">{HEALTH_SIGN[level]}</span>'
                f'<div><b>{escape(i["title"])}</b><span class="word">{escape(HEALTH_LEVEL[level])}</span>'
                + (f'<span class="tag">{escape(_T["HEALTH_LOOP_TAG"])}</span>' if tag and i["loop"] else "")
                + (f'<p>{escape(i["line"])}</p>' if i["line"] else "")
                + (f'<p><b>{escape(_T["HEALTH_TODO"])}</b> {escape(i["todo"])}</p>' if i["todo"] else "")
                + (f'<details><summary>{escape(_T["HEALTH_DETAILS"])}</summary>{escape(i["details"])}</details>'
                   if i["details"] else "") + "</div></div>")

    async def health_view(self, request: web.Request) -> web.Response:
        items = self._health()
        parts = [self._health_total(items)]
        look = [i for i in items if i["level"] not in (health_mod.OK, health_mod.IDLE)]
        idle = [i for i in items if i["level"] == health_mod.IDLE]
        good = [i for i in items if i["level"] == health_mod.OK and not i["loop"]]
        loops = [i for i in items if i["level"] == health_mod.OK and i["loop"]]
        for head, group in (("HEALTH_LOOK_H", look), ("HEALTH_OK_H", good)):
            if group:
                parts.append(f"<h2>{escape(_T[head])}</h2>" + "".join(self._health_item(i, True) for i in group))
        if idle:
            parts.append(f'<details class="group"><summary>{escape(_T["HEALTH_IDLE"].format(count=self._points(len(idle))))}'
                         "</summary>" + "".join(self._health_item(i, True) for i in idle) + "</details>")
        if loops:  # задачи в норме свёрнуты: за секунду нужен итог, а не их список
            parts.append(f'<details class="group"><summary>{escape(_T["HEALTH_LOOPS_OK"].format(n=len(loops)))}</summary>'
                         + "".join(self._health_item(i, False) for i in loops) + "</details>")
        parts.append(f'<p class="hint">{escape(_T["HEALTH_BLIND"])}</p>')
        return self._page(request, _T["HEALTH_TITLE"], "".join(parts))

    # --- метрики --------------------------------------------------------------------------------------------------
    def _product(self, events: list[dict]) -> dict:
        """LOG-44: удержание по волнам, DAU, себестоимость и источники из `control.db`."""
        return reports.product(events, self.control.life(), self.control.dau(reports.DAU_DAYS), self.control.costs())

    async def metrics_page(self, request: web.Request) -> web.Response:
        events = self.control.events()
        rep = reports.report(events)
        link = "" if rep["hidden"] else (
            f'<p><a href="/metrics.csv">{_T["METRICS_CSV"]}</a>{_T["METRICS_CSV_NOTE"]}<br>'
            f'<a href="/metrics-summary.csv">{_T["METRICS_SUMMARY_CSV"]}</a>{_T["METRICS_SUMMARY_NOTE"]}</p>')
        names = {r["norm"]: r["code"] for r in self.control.promo_list()}  # LOG-50: код — как его завели
        body = reports.render(rep) + ("" if rep["hidden"] else reports.render_product(self._product(events), names))
        return self._page(request, _T["METRICS_TITLE"], link + body)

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
                email_form = "" if self._seeded(a) else (self._form(
                    request, "/admins/email", hidden + '<input type="email" name="email" value="'
                    + escape(a["email"] or "") + f'" placeholder="{escape(_T["ADMINS_EMAIL_PLACEHOLDER"])}" required>',
                    _T["ADMINS_EMAIL_BUTTON"], "inline") + " ")
                action = email_form + self._form(request, "/admins/remove", hidden, _T["ADMINS_REMOVE_BUTTON"], "inline")
            rows.append([str(a["id"]), str(a["tg_id"]), escape(a["email"] or "—"),
                         str(a["added_by"]) if a["added_by"] else "—", escape(self._stamp(a["added_at"])),
                         escape(state), action])
        add = self._form(request, "/admins/add", (
            f'<p><input type="text" name="tg_id" placeholder="{escape(_T["ADMINS_TG_PLACEHOLDER"])}" required></p>'
            f'<p><input type="email" name="email" placeholder="{escape(_T["ADMINS_EMAIL_PLACEHOLDER"])}" required></p>'),
            _T["ADMINS_ADD_BUTTON"])
        return (f'<p>{_T["ADMINS_INTRO"]}</p>' + self._mail_banners() + self._table(_T["ADMINS_HEAD"], rows)
                + f'<h2>{_T["ADMINS_ADD_H"]}</h2>' + add)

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


def make_admin_app(registry, host: str, key: bytes, google: oidc.GoogleLogin | None = None,
                   keeper_configured: bool = False, clock: Callable[[], float] = time.time,
                   pause: float = BROADCAST_PAUSE, notify=None) -> web.Application:
    return Admin(registry, host, key, google, keeper_configured, clock, pause, notify=notify).app()
