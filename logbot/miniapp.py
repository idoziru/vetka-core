"""Мини-приложение Telegram (SPEC §5б): кнопка меню бота → `https://<PUBLIC_HOST>/app`.

`GET /app` — статичная страница без данных дневника. Все действия — `POST /app/api/action` с JSON
`{"init_data": Telegram.WebApp.initData, "action": …}`. initData проверяется по документации Telegram
Web Apps (`initdata.check_init_data`: HMAC-SHA256 с ключом от токена бота и подпись Ed25519 самого Telegram, срок
`auth_date` 24 часа, только `user.id` владельца). Иначе 401 без подробностей и без побочных действий.
initData передаётся только в теле: журнал запросов пишет путь без query, тело не пишется никогда.

Ответы приходят сообщениями в чат с ботом. Действия с моделью идут в фоне через реестр задач `jobs.Jobs`
(LOG-15): в чате сразу заглушка «⏳ …», ответ HTTP — задача (`job`: id, тип, период, метка «⏳ …», статус),
тот же тип с тем же периодом, пока идёт, второй раз не запускается, в работе не больше трёх задач.
Действие `info` (без признака связи: это чтение, страница опрашивает его каждые 2 с, пока есть задачи)
отдаёт задачи (блокировка кнопок при повторном открытии), остаток ответов личного периода с датой обновления (LOG-52) и «Последние итоги» (5 последних:
дата, период, первая строка); `resend` присылает сохранённые итоги в чат заново. LOG-49: стрика и статуса дневника
в шапке нет — `info.thought` (одна мысль из памяти, `memory.head_thought`) или `info.invite` (памяти нет совсем). Эти данные — только
в ответе с валидной initData владельца, страница `/app` по-прежнему без данных дневника.
Действие `echo` (`{"mode": "wait"|"now"|"off"}`, п. 272; было LOG-16 — выключатель `{"on": true|false}`, он ещё
принимается: включено → `wait`, выключено → `off`) — режим отклика «Сразу» (по умолчанию, решение владельца 14.12) / «Через 2 минуты» / «Не отвечать»
(`echo.set_mode`, `state.echo_mode`): пишется и без ключа OpenAI, `info` отдаёт его полем `echo` (`echo.mode`).
LOG-22: `info` отдаёт ещё «Что vetka помнит» (`memory`: сводка, открытые нити, договорённости, число семян); действие
`forget` — кнопка «Забыть всё» (`memory.forget_all`). LOG-49: журнала пользы (`useful`) в приложении нет.
LOG-17 (советчик, этап 3): `memory.portrait` в `info` — строки портрета (`id`, подпись категории, текст, день, время,
`entry_id` записи-источника); действия `portrait_wrong` («Неверно»: строка в стоп-лист и удаляется) и
`portrait_forget` («Забыть»), `id` — целое; нет такой строки — `MINIAPP_FAILED` без ошибки сервера. LOG-49:
`portrait_restore` («Вернуть» после «Забыть») ставит строку на место в течение `memory.UNDO_SECONDS`. Действие `source`
(`id` — `entry_id`) присылает запись-источник в чат reply на её сообщение (`memory.send_source`, та же функция,
что у кнопки «📖 Запись …» в чате) и отвечает `SOURCE_SENT_APP`; записи нет — `SOURCE_GONE`. Нового маршрута нет.
Любое другое действие владельца с валидной initData — признак связи (`life.touch`), как нажатие кнопки бота,
в том числе выбор режима отклика.

LOG-26 этап 1 (ящики): маршруты `/app` и `/app/api/action` держит `MiniAppRouter` — один на процесс. Он проверяет
подписи initData (`initdata.init_data_bot`: токеном любого включённого бота, LOG-62), берёт `user.id` и отдаёт тело `MiniApp.process` допущенного ящика этого
человека (при общем стопе — только владельца). Нет ящика — тот же 401 `unauthorized`. Внутри ящика `MiniApp.process`
ещё раз сверяет initData с id своего человека (`cfg.owner_id` ящика), а все ответы и данные — только из его `Db`.
Контракт HTTP прежний. LOG-40: «Удалить последнюю» (`delete_last`, удаление через мост) убрана у всех — неизвестное
действие, 400.

LOG-26 этап 5: «Аудио-главы» (`chapters`, действие `listen`), карта жизни (`lifemap`), «Озвучить разбор»
(`tts_review`) и «В этот день» (`onthisday`) убраны; такие действия отвечают `MINIAPP_UNKNOWN`. `info` отдаёт
`folder_url` — ссылку «Перейти в папку дневника» (папка «Vetka» на Диске человека; Диск не подключён — ссылки нет).
Её даёт `box.build_box` функцией `folder_url`.

LOG-26 этап 6 (мини-приложение по флагам):
- роль и флаги — только с сервера: `info` отдаёт `role` (`owner` | `guest`, из `cfg.persona` проверенного ящика)
  и `flags` (флаги функций человека из `control.features`); страница рисует экраны по ним. Параметр `?a=vy` в адресе
  только выбирает формулировки до первого ответа `info`;
- белый список гостя `GUEST_ACTIONS` проверяется до `life.touch`: запрещённое действие — 403, неизвестное — 400,
  оба без продления `last_contact`, записей в базы, сообщений и метрик. У владельца порядок прежний: `info` без
  `touch`, затем `touch`, затем неизвестное действие — 400;
- действие `flag` (`{"key": "heirs", "on": bool}`) включает и выключает флаг человека. `info` отдаёт `heirs_terms`
  (120 дней; предупреждения за 30, 14 и 3 дня — `heirs.PERSON_WARN_DAYS`; LOG-49 — всегда, с `since`/`until`);
- метрики гостя: `app_open` (первое `info` после открытия, тело `{"first": true}`), `heirs_on`, `heirs_off`
  (только при фактической смене флага). У владельца метрик нет.

LOG-26 этап 7 (передача близким для всех):
- гостю разрешено `here` («Я здесь»: продлевает `last_contact`);
- LOG-38, LOG-49: действие `heirs_save` (`{"emails": [до 5 адресов], "self": "своя почта или пусто"}`) — шаг 3
  «Включить» и «Сохранить адреса» экрана «Цифровое посмертие». Неверный адрес или пустой список — 400, больше 5 — 409,
  без записи. Иначе список в силе сразу (`heirs.Contacts.save`), выключенная передача включается (`heirs_on`);
  подтверждения в чате нет, близким — ничего;
- `info.heirs` (LOG-49 — и при выключенной передаче, чтобы шаг 2 показал адреса): адреса, своя почта, дата,
  подсказка для прежнего близкого этапа 7 без адресов (`legacy_contact`), `drive_ok` (есть ли куда выдавать доступ).

LOG-37 (бренд vetka по лендингу): `GET /app/fonts/{name}` отдаёт шрифты Literata и Golos Text из `static/fonts`
только по белому списку `FONT_FILES` (`font/woff2`, кэш на год, `immutable`), чужие имена — 404. Страница `/app`
идёт с `Content-Security-Policy` (`PAGE_CSP`): своё, inline и SDK `telegram.org`; без `frame-ancestors` и
`X-Frame-Options`, потому что Telegram Web открывает мини-приложение в iframe.

LOG-26 этап 10 (удаление человека):
- гостю разрешено `erase_me` («Удалить мои данные», `forget` занято «Забыть всё»): просьба через стиратель процесса
  (`erase.Eraser.request`, ставит `box.build_box`), ответ — предупреждение с датой `erase_due`; у владельца — 403
  до `life.touch`, без записи;
- ожидающий стирания не допущен, его ящик не маршрутизируется. `MiniAppRouter(erase=…)` отвечает ему сам: `info` —
  `{"role": "guest", "erase_pending": true, "erase_due": "20 декабря"}`, `erase_cancel` — отмена
  (`Eraser.cancel`), всё остальное — 403 с текстом ожидания. Без просьбы `erase_cancel` у допущенного гостя — 400
  (у ящика такого действия нет), без ящика — прежний 401.

LOG-49: страница на трёх вкладках. Действий `ask`, `ask_invite`, `advice` и `status` нет (400), стрика и журнала
пользы в `info` нет. Вопрос перед действием — только у стирания данных, `forget` и выключения флага `heirs`; у
`portrait_forget` вопроса нет, вместо него `portrait_restore`. Импорт — две кнопки (`import_link`,
`import_zip_link`); открыв страницу импорта, страница закрывает мини-приложение.

Кнопка меню (этап 6): шлюз допуска при завершении онбординга (`access.Gate`) и `box.set_guest_menus` при старте,
адрес `guest_menu_url`; при общем стопе — нет. LOG-40: у всех так, у админа тоже; ручной CLI `--set-menu` для чата
владельца удалён.

LOG-50: действие `promo` (`{"code": "…"}`, гостю разрешено) применяет промокод человека ящика тем же путём, что слово
в чате, с пределом неудачных попыток (`promo.TRIES_DAY`); ответ — `{"ok", "message"}` с текстом `access.promo_text`.
`info.promo_stock` — строка запаса по промокоду в процентах (пусто — запаса нет), `info.promo_on` — показывать ли
поле промокода во вкладке «Настройки» `app.html`.
"""

from __future__ import annotations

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
from . import echo as echo_mod
from . import behavior, card, facts, fmt, marks, memory, life, texts, value
from . import heirs as heirs_mod
from . import access, bots
from .control import FEATURES
from .importer import TOKEN_TTL as IMPORT_TTL  # LOG-39: срок ссылки импорта
from .persona import OWNER
from .initdata import check_init_data, init_data_bot  # совместимость: доступна и как miniapp.check_init_data
from .jobs import PERIOD_KINDS, Jobs, period_text

log = logging.getLogger(__name__)

MAX_BODY = 16 * 1024
REFUSED_EVERY = 600.0  # с: строка «подпись Telegram» в журнале — не чаще, отдельно для бота и причины
PERIOD_DAYS = {"week": 7, "month": 30, "year": 365}
MAX_RANGE_DAYS = 366  # свой период — не длиннее (до LOG-26 этап 5 жило в модуле инструментов MCP)
HEAVY = {"review", "topics"}  # LOG-49: «Спросить», «Спросить дневник» и «Совет сейчас» убраны — спрашивают в чате
QUICK = {"here", "resend"}  # LOG-49: «Статус» убран (в чате остаётся /status)
HEIRS_ACTIONS = {"heirs_save"}  # LOG-38, LOG-49: адреса близких (до 5 почт) и своя почта — сразу, с включением
ERASE_ME, ERASE_CANCEL = "erase_me", "erase_cancel"  # LOG-26 этап 10: просьба удалить данные и её отмена
IMPORT_LINK = "import_link"  # LOG-39: ссылка на страницу выбора файлов старого дневника на Google Диске
IMPORT_ZIP_LINK = "import_zip_link"  # LOG-48: ссылка на страницу загрузки архива папки
PROMO = "promo"  # LOG-50: промокод из поля вкладки «Настройки» (`info.promo_on`)
CARD_ACTIONS = {"card_wrong", "card_remove", "card_restore", "card_drive"}  # LOG-85 этап 3: единая карточка и согласие на Диск
ACTIONS = HEAVY | QUICK | HEIRS_ACTIONS | CARD_ACTIONS | {
    "info", "echo", "forget", "portrait_wrong", "portrait_forget",
    "portrait_restore", "help_forget", "help_restore", "source", "flag", ERASE_ME, IMPORT_LINK, IMPORT_ZIP_LINK, PROMO}
GUEST_ACTIONS = frozenset({"info", "review", "resend", "source", "echo", "forget",
                           "portrait_wrong", "portrait_forget", "portrait_restore",
                           "help_forget", "help_restore", *CARD_ACTIONS,
                           "flag", "here", *HEIRS_ACTIONS, ERASE_ME, IMPORT_LINK, IMPORT_ZIP_LINK, PROMO})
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

    def __init__(self, route: Callable[[int], "MiniApp | None"], token: "str | dict[str, str]", page_bytes: bytes,
                 clock: Callable[[], float] = time.time, font_bytes: dict[str, bytes] | None = None, erase=None,
                 seen: Callable[[int, str], None] | None = None):
        self.route = route
        self.erase = erase
        self.token = token  # LOG-62: токен или токены включённых ботов (`Config.bot_tokens`)
        self.seen = seen  # LOG-62: человек открыл приложение из этого бота — он здесь был последним
        self._page = page_bytes
        self._fonts = fonts() if font_bytes is None else font_bytes  # main.run читает шрифты вне цикла событий
        self.clock = clock
        self._refused: dict[tuple[str, str], list] = {}  # (бот, причина) → [когда записали, сколько с тех пор]

    def add_routes(self, app: web.Application) -> None:
        app.router.add_get("/app", self.page_handler)
        app.router.add_post("/app/api/action", self.handle)
        add_font_routes(app, self._fonts)

    async def page_handler(self, _request: web.Request) -> web.Response:
        return page_response(self._page)

    def _refuse(self, key: str, why: str) -> None:
        """HMAC верен, подписи Telegram нет — признак поломки входа (или подделки). В строке только бот и причина:
        ни initData, ни id, ни имени. Ключей не больше двух на бота, строка — раз в `REFUSED_EVERY`."""
        now, last = self.clock(), self._refused.get((key, why))
        if last is not None and 0 <= now - last[0] < REFUSED_EVERY:
            last[1] += 1
            return
        self._refused[key, why] = [now, 0]
        log.warning("miniapp: HMAC верен, подпись Telegram нет: %s, бот %s, без записи до этого: %d", why, key,
                    last[1] if last else 0)

    async def handle(self, request: web.Request) -> web.Response:
        body, err = await read_body(request)
        if err is not None:
            return err
        now = self.clock()
        who = init_data_bot(body.get("init_data"), self.token, now, self._refuse) if isinstance(body, dict) else None
        if who is None:
            return unauthorized()
        uid, key = who
        if self.seen is not None:
            self.seen(uid, key)
        with bots.speaking(uid, key):  # LOG-62: то, что придёт в чат, — в бот, из которого открыто приложение
            return await self._handle(uid, body, now)

    async def _handle(self, uid: int, body: dict, now: float) -> web.Response:
        app = self.route(uid)
        if app is None:
            due = self.erase.due(uid) if self.erase is not None else None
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
    def __init__(self, cfg, db, tg, bot, status: Callable[[], dict], advisor=None, hints=None,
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
        self.status = status  # то же, что /status: queue, drive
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
        self.importer = None  # LOG-39: importer.Importer ящика; None или Picker не настроен — кнопки импорта нет
        self.promo: Callable[[object], tuple[bool, str]] | None = None  # LOG-50: промокод человека ящика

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
        if not isinstance(body, dict) or not any(
                check_init_data(body.get("init_data"), token, self.cfg.owner_id, now) is not None
                for token in self.cfg.bot_tokens.values()):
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
        life.touch(self.db, now)  # подтверждённый ввод человека — признак связи
        if action not in ACTIONS:
            return self._answer(False, self.t.MINIAPP_UNKNOWN, 400)
        try:
            if action == ERASE_ME:  # LOG-26 этап 10: «Удалить мои данные»
                return await self._erase()
            if action == IMPORT_LINK:  # LOG-39: одноразовая ссылка на страницу выбора файлов (30 минут)
                return self._import_link()
            if action == IMPORT_ZIP_LINK:  # LOG-48: одноразовая ссылка на страницу архива (30 минут)
                return self._import_link(zip_=True)
            if action == PROMO:  # LOG-50: промокод; `promo` ставит `box.build_box`
                return self._promo(body.get("code"))
            if action == "flag":  # LOG-26 этап 6: флаг функции человека
                return self._flag(body.get("key"), body.get("on"))
            if action in HEIRS_ACTIONS:  # LOG-38: адреса близких
                return await self._heirs(body)
            if action == "echo":
                return self._echo(body)
            if action == "forget":  # LOG-22 / LOG-85: «Забыть всё» — карточка и память, не записи
                memory.forget_all(self.db)
                return self._answer(True, self.t.MEMORY_FORGOTTEN)
            if action == "card_drive":  # LOG-85 этап 3: явное согласие «да» на выгрузку карточки на Google Диск
                return self._card_drive(body.get("consent"), now)
            if action in ("card_wrong", "card_remove", "card_restore",
                          "portrait_wrong", "portrait_forget", "portrait_restore"):
                return self._portrait(action, body.get("id"), now)
            if action in ("help_forget", "help_restore"):  # совместимость со старыми кнопками
                hid = body.get("id")
                fn, done = (card.remove, texts.PORTRAIT_FORGOT) if action == "help_forget" else \
                    (card.restore, texts.PORTRAIT_RESTORED)
                ok = isinstance(hid, int) and not isinstance(hid, bool) and fn(self.db, hid, now)
                return self._answer(ok, done if ok else self.t.MINIAPP_FAILED)
            if action == "source":  # LOG-17 п. 1: запись-источник строки портрета — в чат
                ok = await memory.send_source(self.db, self.tg, self.cfg.owner_id, body.get("id"))
                return self._answer(ok, texts.SOURCE_SENT_APP if ok else texts.SOURCE_GONE)
            if action == "resend":
                await self._resend(body.get("id"))
                return self._answer(True, texts.MINIAPP_SENT)
            if action == "here":
                await self._here()
                return self._answer(True, texts.MINIAPP_SENT)
            return await self._heavy(action, body)
        except Exception as e:
            log.warning("miniapp %s: %s", action, type(e).__name__)
            return self._answer(False, self.t.MINIAPP_FAILED, 500)

    def _promo(self, code) -> web.Response:
        """Промокод из мини-приложения: ответ — тот же текст, что в чате (`access.promo_text`). Не строка — 400."""
        if self.promo is None:
            return self._answer(False, self.t.MINIAPP_UNKNOWN, 403)
        if not isinstance(code, str) or len(code) > 64:
            return self._answer(False, self.t.MINIAPP_UNKNOWN, 400)
        ok, text = self.promo(code)
        return self._answer(ok, text)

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

    def _import_link(self, zip_: bool = False) -> web.Response:
        if self.importer is None:
            return self._answer(False, self.t.MINIAPP_UNKNOWN, 400)
        ok, text, url = self.importer.zip_link() if zip_ else self.importer.link()
        # expires_in — срок ссылки: мини-приложение берёт её заранее и открывает по нажатию синхронно (openLink)
        return self._answer(ok, text, url=url, expires_in=int(IMPORT_TTL)) if ok else self._answer(False, text)

    def _card_drive(self, consent, now: float) -> web.Response:
        """Явное согласие («да») или отказ от сохранения карточки на Google Диске (вне папки «Vetka»)."""
        if not isinstance(consent, bool):
            return self._answer(False, self.t.MINIAPP_UNKNOWN, 400)
        self.db.set("card_export_vy", self.guest)
        card.set_drive_consent(self.db, consent, now)
        return self._answer(True, self.t.CARD_DRIVE_ON if consent else texts.CARD_DRIVE_OFF, card_drive=consent)

    def _portrait(self, action: str, pid, now: float) -> web.Response:
        if not isinstance(pid, int) or isinstance(pid, bool):
            return self._answer(False, self.t.MINIAPP_FAILED)
        if action in ("card_wrong", "portrait_wrong"):
            ok, done = card.mark_wrong(self.db, pid, now), texts.PORTRAIT_WRONG_DONE
        elif action in ("card_restore", "portrait_restore"):
            ok, done = card.restore(self.db, pid, now), texts.PORTRAIT_RESTORED
        else:
            ok, done = card.remove(self.db, pid, now), texts.PORTRAIT_FORGOT
        return self._answer(ok, done if ok else self.t.MINIAPP_FAILED)

    # --- флаги (LOG-26 этап 6) ----------------------------------------------------------
    def _track(self, kind: str) -> None:
        if self.track is not None:
            self.track(kind)

    def flag_values(self) -> dict[str, bool]:
        """Флаги человека. Без источника (тестовые сборки) — значения по умолчанию."""
        if self.flags is not None:
            return self.flags.get()
        return dict(FEATURES)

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
        """Адреса близких (LOG-38). LOG-49: и при выключенной передаче — после выключения адреса остаются, шаг 2
        показывает их в полях."""
        if self.contact is None:
            return None
        return self.contact.view()

    async def _heirs(self, body: dict) -> web.Response:
        """LOG-49: «Включить» (шаг 3 «Цифрового посмертия») и «Сохранить адреса»: список проверяется и вступает в силу
        сразу (`Contacts.save`), выключенная передача включается. Подтверждения в чате нет."""
        if self.contact is None or self.flags is None:
            return self._answer(False, self.t.MINIAPP_FAILED)
        ok, message, status = self.contact.save(body.get("emails"), body.get("self"))
        if ok and not self.flag_values().get("heirs", False):
            if self.flags.set("heirs", True):
                self._track("heirs_on")
            message = self.t.HEIRS_ENABLED
        return self._answer(ok, message, status, heirs=self.contact.view(), flags=self.flag_values())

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

    def heirs_terms(self) -> dict:
        """Сроки «Цифрового посмертия»: 120 дней, предупреждения за 30, 14 и 3 дня; LOG-49 — с какого дня идёт отсчёт
        (`since`, последняя связь) и до какого дня (`until`), «дд.мм.гггг» по поясу человека."""
        out = {"deadline": life.DEADLINE_DAYS, "warn": list(heirs_mod.PERSON_WARN_DAYS), "since": None, "until": None}
        last = self.db.get("last_contact")
        if isinstance(last, (int, float)) and not isinstance(last, bool) and last > 0:
            out["since"] = datetime.fromtimestamp(last, self.cfg.tz).strftime("%d.%m.%Y")
            out["until"] = datetime.fromtimestamp(last + life.DEADLINE_DAYS * life.DAY, self.cfg.tz).strftime("%d.%m.%Y")
        return out

    def info(self) -> dict:
        flags = self.flag_values()
        today = self._today()
        snap = memory.snapshot(self.db, today, vy=self.guest)
        fact_count = self.db.one("SELECT count(*) AS n FROM facts")["n"]
        month_count = self.db.one("SELECT count(*) AS n FROM fact_months")["n"]
        snap["day_facts"] = facts.format_day_facts(self.db, vy=self.guest, limit_days=fact_count, limit_months=month_count) if fact_count or month_count else ""
        empty = not (snap["card"] or snap["archive"] or snap["day_facts"])
        folder_url = self._folder_url()
        return {"ok": True, "jobs": self.jobs.snapshot() if self.jobs is not None else [],
                "spent": self.budget.spent_line() if self.budget is not None else "", "recent": self.recent(),
                "echo": echo_mod.mode(self.db), "memory": snap,
                "card_drive": snap["card_drive"], "drive_ok": bool(folder_url),
                "thought": memory.head_thought(self.db, today), "invite": empty,
                "promo_stock": self._stock_line(),
                "folder_url": folder_url, "role": "guest" if self.guest else "owner", "flags": flags,
                "heirs_terms": self.heirs_terms(),
                "heirs": self.heirs_view(),
                "import_on": bool(self.importer is not None and self.importer.available()),
                "import_zip_on": bool(self.importer is not None and self.importer.zip_available()),
                "promo_on": bool(self.guest and self.promo is not None)}

    def _stock_line(self) -> str:
        stock_line = getattr(self.budget, "stock_line", None)
        return stock_line() if stock_line is not None else ""

    def _folder_url(self) -> str:
        """Ссылка на папку дневника (LOG-26 этап 5); сбой источника — без ссылки, `info` не падает."""
        if self.folder_url is None:
            return ""
        try:
            return self.folder_url() or ""
        except Exception as e:
            log.warning("miniapp folder_url: %s", type(e).__name__)
            return ""

    def _echo(self, body: dict) -> web.Response:
        """Режим отклика (п. 272): `mode` из `echo.MODES`; прежний `on` (LOG-16, страница до выкладки) — включено →
        `wait`, выключено → `off`. Иное — 400."""
        how, on = body.get("mode"), body.get("on")
        if how is None and isinstance(on, bool):
            how = echo_mod.WAIT if on else echo_mod.OFF
        if how not in echo_mod.MODES:
            return self._answer(False, self.t.MINIAPP_UNKNOWN, 400)
        echo_mod.set_mode(self.db, how)
        toast = {echo_mod.WAIT: texts.ECHO_WAIT, echo_mod.NOW: texts.ECHO_NOW, echo_mod.OFF: texts.ECHO_OFF}[how]
        return self._answer(True, toast, echo=how)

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
        await self._owner(await self.bot._here(""))  # то же, что кнопка «Я здесь»: `life.touch`

    async def _resend(self, rid) -> None:
        """Нажатие в «Последних разборах»: бот присылает сохранённый разбор заново, с кнопками."""
        row = self.db.review(rid)
        if row is None:
            await self._owner(self.t.REVIEW_GONE)
            return
        start, end = date.fromisoformat(row["start"]), date.fromisoformat(row["end"])
        # разбор мог быть написан при включённой передаче близким, а теперь она выключена
        html = row["html"] if self.advisor is not None and self.advisor.heirs() else value.without_readers(row["html"])
        ids = await fmt.send_html(self.tg, self.cfg.owner_id, fmt.html_caption(html, self.t.CAPTION_REVIEW),
                                  reply_markup=advisor_mod.markup_for(row["html"], start, end, row["id"]))
        now = self.clock()
        marks.mark_sent(self.db, ids, now)  # reply на разбор — продолжение разговора, как у нового
        marks.remember(self.db, ids, "review", advisor_mod.plain_text(html), now, now)  # цитата (LOG-19)

    async def drain(self) -> None:
        if self.jobs is not None:
            await self.jobs.drain()


# --- кнопка меню ------------------------------------------------------------------------

def guest_menu_url(public_base: str) -> str:
    """Адрес кнопки меню гостя: `?a=vy` — формулировки страницы на «вы» до первого ответа `info` (этап 6)."""
    return f"{public_base}/app?a=vy"


def menu_url(cfg) -> str:
    """Адрес мини-приложения для кнопки меню ящика: `guest_menu_url` у всех (LOG-40: ящики только гостевые). Кнопку
    ставят `access.Gate` при завершении онбординга и `box.set_guest_menus` при старте (LOG-26 этап 6)."""
    return guest_menu_url(cfg.public_base)
