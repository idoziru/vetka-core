"""Мини-приложение Telegram (SPEC §5б): кнопка меню бота → `https://<PUBLIC_HOST>/app`.

`GET /app` — статичная страница без данных дневника. Все действия — `POST /app/api/action` с JSON
`{"init_data": Telegram.WebApp.initData, "action": …}`. initData проверяется по документации Telegram
Web Apps (`initdata.check_init_data`: HMAC-SHA256 с ключом от токена бота, `hmac.compare_digest`, срок
`auth_date` 24 часа, только `user.id` владельца). Иначе 401 без подробностей и без побочных действий.
initData передаётся только в теле: журнал запросов пишет путь без query, тело не пишется никогда.

Ответы приходят сообщениями в чат с ботом. Действия с моделью идут в фоне через реестр задач `jobs.Jobs`
(LOG-15): в чате сразу заглушка «⏳ …», ответ HTTP — задача (`job`: id, тип, период, метка «⏳ …», статус),
тот же тип с тем же периодом, пока идёт, второй раз не запускается, в работе не больше трёх задач.
Действие `info` (без признака связи: это чтение, страница опрашивает его каждые 2 с, пока есть задачи)
отдаёт задачи (блокировка кнопок при повторном открытии), траты месяца и «Последние разборы» (5 последних:
дата, период, первая строка) и статус дневника для шапки (LOG-17: `streak`, `last`, `days_left`, только
чтение); `resend` присылает сохранённый разбор в чат заново. Эти данные — только
в ответе с валидной initData владельца, страница `/app` по-прежнему без данных дневника.
Действие `echo` (`{"on": true|false}`, LOG-16) — выключатель «Отклик на новую запись сразу»: флаг
`state.echo_on` пишется и без ключа OpenAI, `info` отдаёт его полем `echo` (нет флага — включено).
LOG-22: `info` отдаёт ещё «Что vetka помнит» (`memory`: сводка, открытые нити, договорённости, число семян) и журнал
пользы (`useful`: строки для «Сервиса»); действие `forget` — кнопка «Забыть всё» (`memory.forget_all`).
LOG-22 этап 2 (SPEC §5б): доведённые практики в `useful` — из счётчика `practices_done`.
LOG-17 (советчик, этап 3): `memory.portrait` в `info` — строки портрета (`id`, подпись категории, текст, день, время,
`entry_id` записи-источника); действия `portrait_wrong` («Неверно»: строка в стоп-лист и удаляется) и
`portrait_forget` («Забыть»), `id` — целое; нет такой строки — `MINIAPP_FAILED` без ошибки сервера. Действие `source`
(`id` — `entry_id`) присылает запись-источник в чат reply на её сообщение (`memory.send_source`, та же функция,
что у кнопки «📖 Запись …» в чате) и отвечает `SOURCE_SENT_APP`; записи нет — `SOURCE_GONE`. Нового маршрута нет.
Любое другое действие владельца с валидной initData — признак связи (`switch.touch`), как нажатие кнопки бота,
в том числе переключение выключателя.

LOG-26 этап 1 (ящики): маршруты `/app` и `/app/api/action` держит `MiniAppRouter` — один на процесс. Он проверяет
подпись initData (`initdata.init_data_user`), берёт `user.id` и отдаёт тело `MiniApp.process` допущенного ящика этого
человека (при общем стопе — только владельца). Нет ящика — тот же 401 `unauthorized`. Внутри ящика `MiniApp.process`
ещё раз сверяет initData с id своего человека (`cfg.owner_id` ящика), а все ответы и данные — только из его `Db`.
Контракт HTTP прежний. У гостя нет удаления (`deleter`): «Удалить последнюю» отвечает `MINIAPP_FAILED`.

LOG-26 этап 5: «Аудио-главы» (`chapters`, действие `listen`), карта жизни (`lifemap`), «Озвучить разбор»
(`tts_review`) и «В этот день» (`onthisday`) убраны; такие действия отвечают `MINIAPP_UNKNOWN`. `info` отдаёт
`folder_url` — ссылку «Перейти в папку дневника» (на мосту `DRIVE_FOLDER_URL`, на Диске — папка «Vetka» нового
подключения; пусто — ссылки нет). Её даёт `box.build_box` функцией `folder_url`.

LOG-26 этап 6 (мини-приложение по флагам):
- роль и флаги — только с сервера: `info` отдаёт `role` (`owner` | `guest`, из `cfg.persona` проверенного ящика)
  и `flags` (флаги функций человека из `control.features`); страница рисует экраны по ним. Параметр `?a=vy` в адресе
  только выбирает формулировки до первого ответа `info`;
- белый список гостя `GUEST_ACTIONS` проверяется до `switch.touch`: запрещённое действие — 403, неизвестное — 400,
  оба без продления `last_contact`, записей в базы, сообщений и метрик. У владельца порядок прежний: `info` без
  `touch`, затем `touch`, затем неизвестное действие — 400;
- действие `flag` (`{"key": "heirs", "on": bool}`) включает и выключает флаг человека; у владельца `heirs`
  управляет рубильником (`switch.Switch(enabled=…)`). `info` отдаёт `heirs_terms` (120 дней; предупреждения за 30, 14
  и 3 дня у общей передачи — `heirs.PERSON_WARN_DAYS`, за 14 и 3 дня у прежнего рубильника владельца до `keeper on`
  — `switch.WARN_DAYS`) и `days_left` только владельцу при включённом флаге, иначе `null`;
- метрики гостя: `app_open` (первое `info` после открытия, тело `{"first": true}`), `heirs_on`, `heirs_off`
  (только при фактической смене флага). У владельца метрик нет.

LOG-26 этап 7 (передача близким для всех):
- гостю разрешено `here` («Я здесь»: продлевает `last_contact`, задачи `mark` у гостя нет — моста нет);
- LOG-38: действие `heirs_save` (`{"emails": [до 5 адресов], "self": "своя почта или пусто"}`) — только при
  включённом флаге `heirs`, иначе 409 без записи; неверный адрес — 400, больше 5 — 409. Список не сохраняется сразу:
  человеку в чат уходит сообщение с кнопками «Подтвердить»/«Отменить» (`heirs.Contacts.propose`), близким — ничего;
- `info.heirs` при включённом флаге: подтверждённые адреса, своя почта, дата подтверждения, ждёт ли список кнопки
  (`pending`), подсказка для прежнего близкого этапа 7 без адресов (`legacy_contact`), `drive_ok` (есть ли куда
  выдавать доступ); владельцу ещё `legacy` (до `migrate keeper on` работает прежний рубильник) и `keeper` (строка,
  если хранитель молчит). `heirs_terms` — всем при включённом флаге.

LOG-37 (бренд vetka по лендингу): `GET /app/fonts/{name}` отдаёт шрифты Literata и Golos Text из `static/fonts`
только по белому списку `FONT_FILES` (`font/woff2`, кэш на год, `immutable`), чужие имена — 404. Страница `/app`
идёт с `Content-Security-Policy` (`PAGE_CSP`): своё, inline и SDK `telegram.org`; без `frame-ancestors` и
`X-Frame-Options`, потому что Telegram Web открывает мини-приложение в iframe.

LOG-26 этап 10 (удаление человека):
- гостю разрешено `erase_me` («Удалить мои данные», `forget` занято «Забыть всё»): просьба через стиратель процесса
  (`erase.Eraser.request`, ставит `box.build_box`), ответ — предупреждение с датой `erase_due`; у владельца — 403
  до `switch.touch`, без записи;
- ожидающий стирания не допущен, его ящик не маршрутизируется. `MiniAppRouter(erase=…)` отвечает ему сам: `info` —
  `{"role": "guest", "erase_pending": true, "erase_due": "20 декабря"}`, `erase_cancel` — отмена
  (`Eraser.cancel`), всё остальное — 403 с текстом ожидания. Без просьбы `erase_cancel` у допущенного гостя — 400
  (у ящика такого действия нет), без ящика — прежний 401.

Кнопка меню: владельцу — `python -m logbot.miniapp --set-menu` (setChatMenuButton для чата владельца). Гостю
(этап 6) — шлюз допуска при завершении онбординга (`access.Gate`) и `box.set_guest_menus` при старте, адрес
`guest_menu_url`; при общем стопе — нет.
"""

from __future__ import annotations

import argparse
import asyncio
import html
import importlib.resources
import json
import logging
import re
import time
from datetime import date, datetime, timedelta
from typing import Awaitable, Callable

from aiohttp import web

from . import advisor as advisor_mod
from . import budget as budget_mod
from . import echo as echo_mod
from . import behavior, fmt, marks, memory, switch, texts
from . import heirs as heirs_mod
from . import access
from .control import FEATURES
from .persona import OWNER
from .initdata import check_init_data, init_data_user  # совместимость: доступна и как miniapp.check_init_data
from .jobs import PERIOD_KINDS, Jobs, period_text

log = logging.getLogger(__name__)

MAX_BODY = 16 * 1024
MAX_QUESTION = 2000
PERIOD_DAYS = {"week": 7, "month": 30, "year": 365}
MAX_RANGE_DAYS = 366  # свой период — не длиннее (до LOG-26 этап 5 жило в модуле инструментов MCP)
HEAVY = {"review", "advice", "ask", "topics"}
QUICK = {"here", "ask_invite", "status", "delete_last", "resend"}
HEIRS_ACTIONS = {"heirs_save"}  # LOG-38: адреса близких (до 5 почт) и своя почта
ERASE_ME, ERASE_CANCEL = "erase_me", "erase_cancel"  # LOG-26 этап 10: просьба удалить данные и её отмена
ACTIONS = HEAVY | QUICK | HEIRS_ACTIONS | {"info", "echo", "forget", "portrait_wrong", "portrait_forget", "source",
                                           "flag", ERASE_ME}
# LOG-26 этап 6 (решение 6 этапа 4): гостю — только записи, разбор, портрет, «Забыть», вопросы и флаги;
# «Удалить последнюю» и темы — нет. Этап 7: «Я здесь» (только продлевает связь) и действия с близким — да
# Этап 10: «Удалить мои данные» (`erase_me`) — только гостю
GUEST_ACTIONS = frozenset({"info", "review", "advice", "ask", "ask_invite", "resend", "source", "echo", "forget",
                           "portrait_wrong", "portrait_forget", "status", "flag", "here", *HEIRS_ACTIONS, ERASE_ME})
USEFUL_DAYS = 30
RECENT_FIRST_CHARS = 80


def parse_period(body: dict, today: date) -> tuple[date, date]:
    """Неделя / месяц / год — последние 7 / 30 / 365 дней по сегодня; свой — «с … по …» до 366 дней."""
    kind = body.get("period")
    if kind in PERIOD_DAYS:
        return today - timedelta(days=PERIOD_DAYS[kind] - 1), today
    if kind != "custom":
        raise ValueError("period")
    start = date.fromisoformat(str(body.get("from")))
    end = date.fromisoformat(str(body.get("to")))
    if end < start or (end - start).days >= MAX_RANGE_DAYS:
        raise ValueError("period")
    return start, end


def streak(days: set[str], today: date) -> int:
    """Дней подряд с записями, по сегодня или по вчера (сегодня ещё можно успеть)."""
    d = today if today.isoformat() in days else today - timedelta(days=1)
    n = 0
    while d.isoformat() in days:
        n += 1
        d -= timedelta(days=1)
    return n


def diary_status(db, today: date, now: float) -> dict:
    """Шапка мини-приложения (LOG-17): дней подряд, последняя запись, дни до рубильника.

    Только чтение и без `switch.touch`: `info` опрашивается каждые 2 с, пока идут задачи. Дни читаются
    курсором по PK в обратном порядке до первого пропуска, а не все сразу. Правило серии — как у `streak()`.
    `days_left` — из `state` (`last_contact`, иначе `switch_started`) без записи: `Switch.last_contact()`
    на пустой БД пишет `last_contact`, поэтому здесь не вызывается. Нет ни того ни другого — `None`.
    """
    last = None
    n = 0
    want = None  # день, который продолжает серию
    for row in db.conn.execute("SELECT day FROM days WHERE trim(text) != '' ORDER BY day DESC"):
        try:
            d = date.fromisoformat(row["day"])
        except ValueError:  # чужой ключ дня не роняет опрос info
            continue
        if last is None:
            last = row["day"]
        if d > today:  # будущие дни в серию не входят, как в streak()
            continue
        if want is None:  # серия идёт по сегодня или по вчера
            if d < today - timedelta(days=1):
                break
            want = d
        if d != want:
            break
        n += 1
        want -= timedelta(days=1)
    lc = db.get("last_contact")
    if lc is None:
        lc = db.get("switch_started")
    left = None if lc is None else max(0, int(switch.days_left(now, lc)))
    return {"streak": n, "last": last, "days_left": left}


_MARK = re.compile(r"\{\{([hj]):([A-Za-z0-9_]+)\}\}")
_IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")


def _js(value) -> str:
    """Значение для `<script>`: строка — литерал JSON; объект строк — литерал JS с ключами-идентификаторами, как
    писался в странице до выноса. `</` экранируется, чтобы текст не закрыл `<script>`."""
    if isinstance(value, dict) and all(isinstance(k, str) and _IDENT.fullmatch(k) for k in value):
        out = "{" + ", ".join(f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in value.items()) + "}"
    else:
        out = json.dumps(value, ensure_ascii=False)
    return out.replace("</", "<\\/")


def render(template: str, texts_: dict) -> str:
    """Шаблон страницы + тексты из `behavior/miniapp.json` (LOG-26 этап 11). `{{h:ключ}}` — в разметке и атрибутах,
    через `html.escape`; `{{j:ключ}}` — внутри `<script>` (`_js`). Ключ ищется наверху (`vy`, `ty` — объекты строк
    целиком), иначе в `t`. Метка без текста, неиспользованный ключ или значение не того вида — `BehaviorError`: бот не
    стартует со страницей, в которой чего-то не хватает или что-то лишнее."""
    flat = texts_.get("t")
    if not isinstance(flat, dict):
        raise behavior.BehaviorError("miniapp.json: нет словаря t")
    top = {k: v for k, v in texts_.items() if k != "t"}
    used: set[str] = set()

    def sub(m: re.Match) -> str:
        kind, key = m.group(1), m.group(2)
        value = top[key] if key in top else flat.get(key)
        if value is None:
            raise behavior.BehaviorError(f"miniapp.json: нет текста для метки {key}")
        used.add(key)
        if kind == "h":
            if not isinstance(value, str):
                raise behavior.BehaviorError(f"miniapp.json: {key} — не строка")
            return html.escape(value, quote=True)
        return _js(value)

    out = _MARK.sub(sub, template)
    unused = sorted((set(top) | set(flat)) - used)
    if unused:
        raise behavior.BehaviorError(f"miniapp.json: лишние ключи {unused}")
    if re.search(r"\{\{[hj]:", out):
        raise behavior.BehaviorError("miniapp: метка с недопустимым ключом в шаблоне")
    return out


def page() -> bytes:
    """Страница мини-приложения: открытый шаблон `static/app.html` + закрытые тексты `behavior/miniapp.json`."""
    template = importlib.resources.files("logbot").joinpath("static/app.html").read_text(encoding="utf-8")
    return render(template, behavior.data("miniapp.json")).encode("utf-8")


# LOG-37: шрифты бренда (Literata и Golos Text, OFL, только normal) отдаёт сам сервер бота — без чужих CDN.
# Белый список имён: путь из запроса ищется в словаре, файловая система не участвует. Имена без хеша, а кэш
# immutable на год: если шрифт заменят, файл нужно назвать по-новому.
FONT_FILES = ("golos-text-cyrillic-wght-normal.woff2", "golos-text-latin-wght-normal.woff2",
              "literata-cyrillic-wght-normal.woff2", "literata-latin-wght-normal.woff2")
FONT_HEADERS = {"Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"}
# CSP страницы: основной скрипт и стили inline, внешнее — только SDK Telegram. frame-ancestors и X-Frame-Options
# не ставятся: Telegram Web открывает мини-приложение в iframe.
PAGE_CSP = ("default-src 'self'; script-src 'self' https://telegram.org 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; connect-src 'self'; "
            "object-src 'none'; base-uri 'none'; form-action 'none'")


def fonts() -> dict[str, bytes]:
    root = importlib.resources.files("logbot").joinpath("static/fonts")
    return {name: root.joinpath(name).read_bytes() for name in FONT_FILES}


def add_font_routes(app: web.Application, font_bytes: dict[str, bytes]) -> None:
    """`GET /app/fonts/{name}`: только имена из `FONT_FILES`, прочитанные заранее; иначе 404."""
    async def font(request: web.Request) -> web.Response:
        body = font_bytes.get(request.match_info["name"])
        if body is None:
            raise web.HTTPNotFound()
        return web.Response(body=body, content_type="font/woff2", headers=FONT_HEADERS)

    app.router.add_get("/app/fonts/{name}", font)


def page_response(page_bytes: bytes) -> web.Response:
    return web.Response(body=page_bytes, content_type="text/html", charset="utf-8",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                 "Referrer-Policy": "no-referrer", "Content-Security-Policy": PAGE_CSP})


async def read_body(request: web.Request) -> tuple[object, web.Response | None]:
    """Тело действия: больше `MAX_BODY` — 413; не JSON — None (дальше 401)."""
    if (request.content_length or 0) > MAX_BODY:
        return None, web.json_response({"error": "too large"}, status=413)
    raw = await request.read()  # без Content-Length ограничено client_max_size приложения (1 МБ)
    if len(raw) > MAX_BODY:
        return None, web.json_response({"error": "too large"}, status=413)
    try:
        return json.loads(raw), None
    except ValueError:
        return None, None


def unauthorized() -> web.Response:
    return web.json_response({"error": "unauthorized"}, status=401)


class MiniAppRouter:
    """Маршруты мини-приложения на процесс (LOG-26): `user.id` из подписанной initData → `MiniApp` ящика.

    `route(uid)` возвращает `MiniApp` допущенного ящика или None (нет ящика, гость при общем стопе). `erase`
    (этап 10, `erase.Eraser`) — экран ожидания стирания для того, у кого ящик не маршрутизируется."""

    def __init__(self, route: Callable[[int], "MiniApp | None"], token: str, page_bytes: bytes,
                 clock: Callable[[], float] = time.time, font_bytes: dict[str, bytes] | None = None, erase=None):
        self.route = route
        self.erase = erase
        self.token = token
        self._page = page_bytes
        self._fonts = fonts() if font_bytes is None else font_bytes  # main.run читает шрифты вне цикла событий
        self.clock = clock

    def add_routes(self, app: web.Application) -> None:
        app.router.add_get("/app", self.page_handler)
        app.router.add_post("/app/api/action", self.handle)
        add_font_routes(app, self._fonts)

    async def page_handler(self, _request: web.Request) -> web.Response:
        return page_response(self._page)

    async def handle(self, request: web.Request) -> web.Response:
        body, err = await read_body(request)
        if err is not None:
            return err
        now = self.clock()
        uid = init_data_user(body.get("init_data"), self.token, now) if isinstance(body, dict) else None
        app = self.route(uid) if uid is not None else None
        if app is None:
            due = self.erase.due(uid) if self.erase is not None and uid is not None else None
            if due is not None:  # этап 10: ждёт стирания — дата и отмена, остальное закрыто
                return await self._pending(uid, due, body.get("action"))
            return unauthorized()
        return await app.process(body, now)

    async def _pending(self, uid: int, due: float, action) -> web.Response:
        date = self.erase.date(uid, due)
        if action == "info":
            return web.json_response({"role": "guest", "erase_pending": True, "erase_due": date})
        if action == ERASE_CANCEL:
            if await self.erase.cancel(uid):
                return web.json_response({"ok": True, "message": access.T_ERASE_CANCELLED})
            return web.json_response({"ok": False, "message": access.T_ERASE_TOO_LATE if self.erase.busy(uid)
                                      else access.T_ALREADY}, status=409)
        return web.json_response({"ok": False, "message": access.T_ERASE_PENDING.format(date=date)}, status=403)


class MiniApp:
    def __init__(self, cfg, db, tg, bot, deleter, status: Callable[[], dict], advisor=None, hints=None,
                 budget=None, clock: Callable[[], float] = time.time, page_bytes: bytes | None = None, jobs=None,
                 folder_url: Callable[[], str] | None = None, flags=None,
                 track: Callable[[str], None] | None = None, contact=None):
        self.cfg = cfg
        persona = getattr(cfg, "persona", None) or OWNER
        self.guest = persona.guest  # роль — из `Config` проверенного ящика, не из запроса
        self.t = texts.view(persona)  # LOG-26 этап 4: гостю — на «вы»
        self.db = db
        self.tg = tg
        self.bot = bot
        self.deleter = deleter
        self.status = status  # то же, что /status: queue, bridge, sync, days
        self.advisor = advisor  # None — нет ключа OpenAI: действия с моделью недоступны
        self.hints = hints
        self.budget = budget
        self.clock = clock
        # реестр задач общий с ботом (main.run); без него — свой, если есть советчик
        if jobs is None and advisor is not None:
            jobs = Jobs(cfg, db, tg, advisor, hints, clock)
        self.jobs = jobs
        self._page = page() if page_bytes is None else page_bytes  # main.run читает страницу вне цикла событий
        self.folder_url = folder_url  # LOG-26 этап 5: «Перейти в папку дневника»; None или "" — ссылки нет
        self.flags = flags  # LOG-26 этап 6: control.FeatureFlags человека ящика; None — значения по умолчанию
        self.track = track  # LOG-26 этап 6: метрика гостя (kind); у владельца None
        self.contact = contact  # LOG-38: heirs.Contacts человека ящика; None — блока близких нет
        self.erase_me: Callable[[], Awaitable[dict]] | None = None  # этап 10: просьба удалить данные (только гость)

    # --- HTTP ---------------------------------------------------------------------------
    def add_routes(self, app: web.Application) -> None:
        app.router.add_get("/app", self.page_handler)
        app.router.add_post("/app/api/action", self.handle)
        add_font_routes(app, fonts())  # на проде маршруты держит MiniAppRouter, здесь — тесты и один ящик

    async def page_handler(self, _request: web.Request) -> web.Response:
        return page_response(self._page)

    @staticmethod
    def _answer(ok: bool, message: str, status: int = 200, **extra) -> web.Response:
        return web.json_response({"ok": ok, "message": message, **extra}, status=status)

    async def handle(self, request: web.Request) -> web.Response:
        body, err = await read_body(request)
        if err is not None:
            return err
        return await self.process(body, self.clock())

    async def process(self, body, now: float) -> web.Response:
        """Действие с проверенным телом (LOG-26: сюда же приходит `MiniAppRouter`). initData сверяется ещё раз
        с человеком этого ящика — вторая защита от чужого id."""
        if not isinstance(body, dict) or check_init_data(
                body.get("init_data"), self.cfg.telegram_token, self.cfg.owner_id, now) is None:
            return unauthorized()
        action = body.get("action")
        if self.guest and not (isinstance(action, str) and action in GUEST_ACTIONS):
            # LOG-26 этап 6: белый список гостя — до touch, без записи, сообщений и метрик
            known = isinstance(action, str) and action in ACTIONS
            return self._answer(False, self.t.MINIAPP_UNKNOWN, 403 if known else 400)
        if action == "info":  # чтение: не признак связи, иначе открытое в фоне приложение продлевало бы срок
            if body.get("first") is True:
                self._track("app_open")
            return web.json_response(self.info())
        if action == ERASE_ME and (not self.guest or self.erase_me is None):  # этап 10: владельца так не удалить
            return self._answer(False, self.t.MINIAPP_UNKNOWN, 403)
        switch.touch(self.db, now)  # подтверждённый ввод человека — признак связи
        if action not in ACTIONS:
            return self._answer(False, self.t.MINIAPP_UNKNOWN, 400)
        try:
            if action == ERASE_ME:  # LOG-26 этап 10: «Удалить мои данные»
                return await self._erase()
            if action == "flag":  # LOG-26 этап 6: флаг функции человека
                return self._flag(body.get("key"), body.get("on"))
            if action in HEIRS_ACTIONS:  # LOG-38: адреса близких
                return await self._heirs(body)
            if action == "echo":
                return self._echo(body.get("on"))
            if action == "forget":  # LOG-22: «Забыть всё» — память советчика, не записи
                memory.forget_all(self.db)
                return self._answer(True, texts.MEMORY_FORGOTTEN)
            if action in ("portrait_wrong", "portrait_forget"):  # LOG-17: строка портрета
                return self._portrait(action, body.get("id"), now)
            if action == "source":  # LOG-17 п. 1: запись-источник строки портрета — в чат
                ok = await memory.send_source(self.db, self.tg, self.cfg.owner_id, body.get("id"))
                return self._answer(ok, texts.SOURCE_SENT_APP if ok else texts.SOURCE_GONE)
            if action == "resend":
                await self._resend(body.get("id"))
                return self._answer(True, texts.MINIAPP_SENT)
            if action in QUICK:
                await getattr(self, f"_{action}")()
                return self._answer(True, texts.MINIAPP_SENT)
            return await self._heavy(action, body)
        except Exception as e:
            log.warning("miniapp %s: %s", action, type(e).__name__)
            return self._answer(False, self.t.MINIAPP_FAILED, 500)

    async def _erase(self) -> web.Response:
        """Просьба удалить данные: предупреждение с датой; повтор — текст ожидания."""
        r = await self.erase_me()
        if r["outcome"] == "scheduled":
            unsent = access.T_ERASE_UNSENT.format(n=r["unsent"]) if r["unsent"] else ""
            return self._answer(True, access.T_ERASE_SCHEDULED.format(date=r["date"], unsent=unsent),
                                erase_due=r["date"])
        if r["outcome"] == "already":
            return self._answer(True, access.T_ERASE_PENDING.format(date=r["date"]), erase_due=r["date"])
        if r["outcome"] == "nothing":
            return self._answer(False, access.T_NOTHING_KEPT)
        return self._answer(False, self.t.MINIAPP_UNKNOWN, 403)

    def _portrait(self, action: str, pid, now: float) -> web.Response:
        if not isinstance(pid, int) or isinstance(pid, bool):
            return self._answer(False, self.t.MINIAPP_FAILED)
        if action == "portrait_wrong":
            ok, done = memory.portrait_wrong(self.db, pid, now), texts.PORTRAIT_WRONG_DONE
        else:
            ok, done = memory.portrait_forget(self.db, pid), texts.PORTRAIT_FORGOT
        return self._answer(ok, done if ok else self.t.MINIAPP_FAILED)

    # --- флаги (LOG-26 этап 6) ----------------------------------------------------------
    def _track(self, kind: str) -> None:
        if self.track is not None:
            self.track(kind)

    def flag_values(self) -> dict[str, bool]:
        """Флаги человека. Без источника (тестовые сборки) — значения по умолчанию; у владельца `heirs` тогда
        включён, как и рубильник без флага (`Switch(enabled=lambda: True)`)."""
        if self.flags is not None:
            return self.flags.get()
        return {k: (True if k == "heirs" and not self.guest else v) for k, v in FEATURES.items()}

    def _flag(self, key, on) -> web.Response:
        """Переключатель флага. Ключ не из `FEATURES` или не булево — 400 без записи."""
        if not isinstance(key, str) or key not in FEATURES or not isinstance(on, bool):
            return self._answer(False, self.t.MINIAPP_UNKNOWN, 400)
        if self.flags is None:
            return self._answer(False, self.t.MINIAPP_FAILED)
        if self.flags.set(key, on) and key == "heirs":
            self._track("heirs_on" if on else "heirs_off")
        return self._answer(True, texts.HEIRS_ON if on else texts.HEIRS_OFF, flags=self.flags.get())

    def heirs_view(self) -> dict | None:
        """Блок близких (LOG-38) — только при включённом флаге `heirs`."""
        if self.contact is None or not self.flag_values().get("heirs", False):
            return None
        return self.contact.view()

    async def _heirs(self, body: dict) -> web.Response:
        """«Сохранить» адреса близких: список уходит человеку в чат на подтверждение, сохранится после кнопки."""
        if self.contact is None:
            return self._answer(False, self.t.MINIAPP_FAILED)
        if not self.flag_values().get("heirs", False):
            return self._answer(False, self.t.HEIRS_NEED_ON, 409)
        ok, message, status = await self.contact.propose(body.get("emails"), body.get("self"))
        return self._answer(ok, message, status, heirs=self.contact.view())

    # --- состояние для страницы ---------------------------------------------------------
    def _today(self) -> date:
        return datetime.fromtimestamp(self.clock(), self.cfg.tz).date()

    def recent(self) -> list[dict]:
        """«Последние разборы»: дата отправки, период, первая строка видимого текста."""
        out = []
        for r in self.db.recent_reviews():
            created = datetime.fromtimestamp(r["created"], self.cfg.tz)
            first = next((ln.strip() for ln in fmt.strip_tags(r["html"]).splitlines() if ln.strip()), "")
            out.append({"id": r["id"], "date": created.strftime("%d.%m"),
                        "period": period_text(date.fromisoformat(r["start"]), date.fromisoformat(r["end"]),
                                              created.date()),
                        "first": first if len(first) <= RECENT_FIRST_CHARS else first[:RECENT_FIRST_CHARS - 1] + "…"})
        return out

    def info(self) -> dict:
        flags = self.flag_values()
        head = diary_status(self.db, self._today(), self.clock())
        heirs_on = flags.get("heirs", False)
        switch_on = not self.guest and heirs_on  # строка срока в шапке — только владельцу (как на этапе 6)
        if not switch_on:  # LOG-26 этап 6: строка рубильника в шапке — только владельцу с включённым флагом
            head["days_left"] = None
        heirs_view = self.heirs_view()
        # предупреждения: у общей передачи — за 30, 14 и 3 дня (хранитель), у прежнего рубильника владельца — свои
        legacy = not self.guest and (heirs_view is None or heirs_view.get("legacy", True))
        warn = switch.WARN_DAYS if legacy else heirs_mod.PERSON_WARN_DAYS
        return {"ok": True, "jobs": self.jobs.snapshot() if self.jobs is not None else [],
                "spent": self.budget.spent_line() if self.budget is not None else "", "recent": self.recent(),
                "echo": echo_mod.is_on(self.db), "memory": memory.snapshot(self.db, self._today()), "useful": self.useful(),
                "folder_url": self._folder_url(), "role": "guest" if self.guest else "owner", "flags": flags,
                # этап 7: сроки и близкий — всем при включённом флаге (у гостя механизм теперь настоящий)
                "heirs_terms": {"deadline": switch.DEADLINE_DAYS, "warn": list(warn)} if heirs_on else None,
                "heirs": heirs_view, **head}

    def _folder_url(self) -> str:
        """Ссылка на папку дневника (LOG-26 этап 5); сбой источника — без ссылки, `info` не падает."""
        if self.folder_url is None:
            return ""
        try:
            return self.folder_url() or ""
        except Exception as e:
            log.warning("miniapp folder_url: %s", type(e).__name__)
            return ""

    def useful(self) -> list[str]:
        """Журнал пользы (LOG-22, п. 15): на сколько сообщений бота каждого вида ответил, дни с записями за 30 дней,
        договорённости о практиках. Время в чате не считается."""
        st = marks.load_usefulness(self.db)
        lines = [self.t.USEFUL_KIND.format(label=texts.USEFUL_LABELS[k], answered=st["answered"].get(k, 0),
                                          sent=st["sent"][k])
                 for k in marks.USEFUL_KINDS if st["sent"].get(k)]
        days = self.db.one("SELECT count(DISTINCT day) AS n FROM entries WHERE source='tg' AND created >= ?",
                           self.clock() - USEFUL_DAYS * 86400)["n"]
        lines.append(texts.USEFUL_DAYS.format(n=days))
        lines.append(self.t.USEFUL_PRACTICES.format(agreed=st["practices_agreed"], done=st["practices_done"]))
        return lines

    def _echo(self, on) -> web.Response:
        """Выключатель «Отклик на новую запись сразу» (LOG-16). Не булево — 400."""
        if not isinstance(on, bool):
            return self._answer(False, self.t.MINIAPP_UNKNOWN, 400)
        echo_mod.set_on(self.db, on)
        return self._answer(True, texts.ECHO_ON if on else texts.ECHO_OFF, echo=on)

    # --- действия с моделью -------------------------------------------------------------
    async def _heavy(self, action: str, body: dict) -> web.Response:
        if self.jobs is None:
            return self._answer(False, self.t.ADVISOR_OFF)
        params: dict = {}
        period = ""
        if action in PERIOD_KINDS:
            try:
                start, end = parse_period(body, self._today())
            except (ValueError, TypeError):
                return self._answer(False, self.t.MINIAPP_BAD_PERIOD, 400)
            params = {"start": start.isoformat(), "end": end.isoformat()}
            period = body["period"] if body["period"] != "custom" else f"custom:{params['start']}:{params['end']}"
        elif action == "ask":
            question = str(body.get("question") or "").strip()[:MAX_QUESTION]
            if not question:
                return self._answer(False, self.t.MINIAPP_EMPTY_QUESTION, 400)
            params = {"question": question}
        status, job = await self.jobs.start(action, params, period=period)
        if status == "started":
            return self._answer(True, job["label"], job=job)
        if status == "duplicate":
            msg = texts.JOB_DUPLICATE_REVIEW if action in PERIOD_KINDS else texts.JOB_DUPLICATE
            return self._answer(False, msg, job=job)
        return self._answer(False, self.t.JOB_FULL)

    # --- быстрые действия ----------------------------------------------------------------
    async def _owner(self, text: str) -> None:
        await self.tg.send_message(self.cfg.owner_id, text)

    async def _here(self) -> None:
        await self._owner(await self.bot._here(""))  # то же, что кнопка «Я здесь»: touch и отметка в мосте

    async def _ask_invite(self) -> None:
        """Приглашение «Спросить дневник»: reply на него голосом или текстом — вопрос дневнику (SPEC §5б)."""
        if self.jobs is None:
            await self._owner(self.t.ADVISOR_OFF)
            return
        msg = await self.tg.send_message(self.cfg.owner_id, self.t.ASK_INVITE)
        now = self.clock()
        marks.mark_invite(self.db, [msg["message_id"]], now)
        # LOG-19: метка «Вопрос дневнику» у записи-вопроса; текст приглашения не цитируется
        marks.remember(self.db, [msg["message_id"]], "ask_invite", "", now, now)

    def status_text(self) -> str:
        s = self.status()
        today = datetime.fromtimestamp(self.clock(), self.cfg.tz).date()
        days = {r["day"] for r in self.db.q("SELECT day FROM days WHERE trim(text) != ''")}
        spent = self.budget.spent() if self.budget is not None else 0.0
        cap = budget_mod.MONTHLY_CAP_USD
        if self.cfg.persona.guest and self.budget is not None:  # LOG-26 этап 4: лимит гостя $20 × (1 + продлений)
            cap = self.budget.limits.allowance(self.budget.uid)
        return self.t.STATUS_FULL.format(days=len(days), streak=streak(days, today),
                                        last=max(days) if days else texts.STATUS_NO_ENTRIES, left=s["days"],
                                        bridge=s["bridge"], queue=s["queue"], spent=spent, cap=cap)

    async def _resend(self, rid) -> None:
        """Нажатие в «Последних разборах»: бот присылает сохранённый разбор заново, с кнопками."""
        row = self.db.review(rid)
        if row is None:
            await self._owner(self.t.REVIEW_GONE)
            return
        start, end = date.fromisoformat(row["start"]), date.fromisoformat(row["end"])
        ids = await fmt.send_html(self.tg, self.cfg.owner_id, fmt.html_caption(row["html"], self.t.CAPTION_REVIEW),
                                  reply_markup=advisor_mod.markup_for(row["html"], start, end, row["id"]))
        now = self.clock()
        marks.mark_sent(self.db, ids, now)  # reply на разбор — продолжение разговора, как у нового
        marks.remember(self.db, ids, "review", advisor_mod.plain_text(row["html"]), now, now)  # цитата (LOG-19)

    async def _status(self) -> None:
        await self._owner(self.status_text())

    async def _delete_last(self) -> None:
        """Последняя запись владельца в боте → предложение «Да/Нет» (тот же путь, что у советчика)."""
        if self.deleter is None:  # LOG-26: в гостевом ящике удаления нет (функция владельца)
            await self._owner(self.t.MINIAPP_FAILED)
            return
        row = self.db.one("SELECT day, time, sent FROM entries WHERE source='tg' ORDER BY created DESC, id DESC LIMIT 1")
        if row is None:
            await self._owner(self.t.DELETE_LAST_NONE)
            return
        if not row["sent"] or self.deleter.busy(row["day"]) or not self.deleter.preview(row["day"], row["time"])[0]:
            await self._owner(self.t.DELETE_LAST_NOT_SYNCED)  # ещё в очереди или не пришла в локальную копию
            return
        await self.deleter.propose(row["day"], row["time"], by="owner")

    async def drain(self) -> None:
        if self.jobs is not None:
            await self.jobs.drain()


# --- кнопка меню ------------------------------------------------------------------------

def guest_menu_url(public_base: str) -> str:
    """Адрес кнопки меню гостя: `?a=vy` — формулировки страницы на «вы» до первого ответа `info` (этап 6)."""
    return f"{public_base}/app?a=vy"


def menu_url(cfg) -> str:
    """Адрес мини-приложения для кнопки меню: владельцу `/app`, гостю `guest_menu_url`. Кнопку гостю ставят
    `access.Gate` при завершении онбординга и `box.set_guest_menus` при старте (LOG-26 этап 6)."""
    guest = getattr(getattr(cfg, "persona", None), "guest", False)
    return guest_menu_url(cfg.public_base) if guest else f"{cfg.public_base}/app"


async def _set_menu(cfg) -> str:
    import aiohttp

    from .telegram import Scoped, Telegram

    url = menu_url(cfg)
    async with aiohttp.ClientSession() as session:
        tg = Scoped(Telegram(session, cfg.telegram_token, cfg.telegram_api), {cfg.owner_id})  # этап 11: только владелец
        await tg.set_chat_menu_button(cfg.owner_id, texts.MENU_BUTTON, url)
    return url


def main(argv: list[str] | None = None) -> None:
    from .config import load_config

    ap = argparse.ArgumentParser(prog="python -m logbot.miniapp", description="Мини-приложение Telegram.")
    ap.add_argument("--set-menu", action="store_true",
                    help="поставить владельцу кнопку меню бота, которая открывает мини-приложение")
    args = ap.parse_args(argv)
    if not args.set_menu:
        ap.print_help()
        return
    cfg = load_config()
    if not cfg.telegram_token or not cfg.owner_id:
        raise SystemExit("Нужны TELEGRAM_BOT_TOKEN и OWNER_TELEGRAM_ID в окружении")
    print(f"кнопка меню установлена: {asyncio.run(_set_menu(cfg))}")


if __name__ == "__main__":
    main()
