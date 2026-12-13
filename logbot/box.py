"""Ящики людей (LOG-26 этап 1): у каждого человека свой изолированный набор модулей на своей SQLite.

Ящик — копия `Config` (`dataclasses.replace`: `owner_id` = id человека, свой `data_dir`) и на ней полный набор
прежних модулей: Db, Budget, Recorder, Outbox, Search, Bot, MiniApp, Advisor, Jobs, Echo, Proactive, Reminders.
Внутри ящика модули остаются однопользовательскими: `cfg.owner_id` для них — chat_id человека ящика,
поэтому 67 прежних мест с `cfg.owner_id` не меняются. Общие у всех ящиков только `aiohttp`-сессия, клиент Telegram,
клиент Claude и `control.db` (`control.Control`). Свои в каждом ящике: `Budget._reserved`, Jobs и его предел трёх
задач, `day_lock`, `callbacks`/`text_hooks`/`_ack_triggers` бота, `media/`.

Владелец — ящик №1: `box_dir = "."`, то есть прежний `log-data/log.db` и `media/` без переноса и без смены схемы
(новые данные — только новыми ключами `state`: `tg_last_update`). Функции владельца — мост Apps Script, Sync, Heirs
и Switch (рубильник, хранитель), Deleter, файл портрета, Alerts о сбоях Claude, инструкция советчика на Диске —
собираются только в его ящике. У гостя (`users/<uuid4>/`, на этапе 1 только
в тестах) моста нет, ключи и адреса владельца в его `Config` обнулены, а модули, которые ждут удаление или рубильник,
получают None. LOG-26 этап 3: очередь гостя пишет через `gdrive.Drive` (интерфейс моста) на его Google Диск, пока
Диск подключён (`Shared.drive` есть; иначе — ненастроенный `Bridge`, записи копятся в очереди), и `keep_voice=False`:
голос гостя не выгружается и стирается с сервера после расшифровки.
LOG-26 этап 4: у гостя `cfg.persona` из профиля онбординга (имя, род, страна) и пояс из профиля; советчик и все
тексты ящика — через `Persona.fill` и `texts.view` (на «вы», без «Димы»). Бюджет гостя — `limits.GuestBudget`
($20 в месяц UTC и общий потолок $100, `Shared.limits`), его трата идёт в `control.guest_spend` через
`Recorder.on_spend`; расшифровка гостя — через `usage.spend` с ценой (`metered`). `/sos` (`sos_command`) — в каждом ящике; `/extend` и кнопка
`ext:` — только у владельца (`Shared.access`), кнопка `lim:` и вход сообщений при блоке (`bot.limit`) — у гостя.

LOG-26 этап 5 (решение владельца: у него ровно набор гостя плюс админ-функции): MCP, OAuth, LifeMap, OnThisDay,
озвучка, эмбеддинги и пересборка копии в GitHub убраны; автоподсказок тем (Hints) нет ни у кого, модуль остался.
Хранилище владельца выбирает флаг `settings.owner_storage` в `control.db` (`migrate switch`/`unswitch`, читается
при старте): `drive` и Диск подключён — `gdrive.Drive` с текстом дня `outbox.owner_day_text` (база — `days.text`),
без Sync и Deleter; иначе — мост, как раньше, с Sync и Deleter. Heirs, Switch, инструкция советчика и `keep_voice`
владельца от флага не зависят. Мини-приложение получает ссылку на папку дневника (`folder_url`).

LOG-26 этап 6: флаги функций человека (`control.FeatureFlags`) и метрика гостя приходят в его `MiniApp`; Switch
владельца работает, пока включён его флаг `heirs` («Оставить дневник близким»). LOG-26 этап 7: и пока владелец не
перешёл на общую передачу близким (`settings.keeper_on_drive`, `migrate keeper on`); у каждого человека `MiniApp`
получает `heirs.Contacts` — адреса его близких (LOG-38: до 5 почт, подтверждение кнопками `hc:` в его чате,
полугодовая проверка — `hr:`) и есть ли куда выдавать доступ (`drive_ok`). `set_guest_menus` при старте
ставит кнопку меню мини-приложения допущенным гостям (при общем стопе — никому).

`Registry` собирает ящики на старте: владельца и активных допущенных людей (`Control.admitted`; при общем стопе —
только владельца) и регистрирует их циклы в общем `loops.Dispatcher`. `route(uid)` отдаёт ящик, только пока человек
допущен. LOG-26 этап 8 — допуск на ходу: `admit(uid)` создаёт строку `people` (`Control.add_guest`) и ящик гостя без
рестарта, идемпотентно; его зовут шлюз при переходе онбординга в `done` (`access.Gate.on_admit`), `admit_ready` —
старт процесса и снятие общего стопа в веб-админке. До этапа 8 `add_guest` рабочим кодом не вызывался, и ящика у
допущенного гостя не было ни сразу, ни после рестарта. Циклы гостя проверяют `admitted` перед каждым шагом: после
повторного включения стопа ящик остаётся в памяти до рестарта, но ничего не делает.

LOG-26 этап 10 (удаление человека): пока гость ждёт стирания (`control.deletions`), он не допущен — ящик спит так же,
как при стопе, отмена просьбы будит его мгновенно. В срок стиратель (`erase.Eraser`) закрывает ящик без рестарта:
`Registry.remove(uid)` убирает его из реестра (маршрут сразу пуст), снимает его циклы (`Dispatcher.remove`, ключ —
uid, в журнал не идёт), снимает воркер и очередь опроса (`Poller.drop`: их апдейты уходят из нижней границы, иначе
встал бы offset всего бота), отменяет и дожидается задачи бота, советчика и лимита и закрывает его `log.db`. Ящик
владельца так не закрывается.

`Poller` — один общий опрос Telegram: апдейт раскладывается по `from.id` в очередь ящика, у каждого ящика свой
последовательный воркер. Голосовое или длинная обработка одного человека не держит опрос и обработку остальных,
а внутри ящика порядок прежний (по одному). Апдейт без ящика (незнакомец, гость при общем стопе) с этапа 2 идёт
в шлюз допуска (`access.Gate`): одна своя последовательная очередь и воркер `poll:gate`, повтор после рестарта
отсекает `gate_last_update` в `control.db`. LOG-26 этап 12: ответ гостя на запрос отзыва из админки (кнопки `fb:`,
reply на вопрос или подсказку, голос или текст в окне после «Ответить» — `feedback.Feedback.claims`) забирается до
выбора ящика в свою очередь `poll:feedback` (`feedback_last_update`): он не попадает в бота ящика, а значит, в
дневник, очередь на Диск, отклик и память. LOG-26 этап 7: `/start c_<токен>` (близкий принимает приглашение) уходит
в шлюз всегда, даже от человека со своим ящиком. Молча отбрасываются только апдейты, которые шлюз не берёт (группа, канал,
правка сообщения), в журнал — только счётчик. Сдвиг offset:
- в `getUpdates` и в `control.db` (`tg_offset`) уходит нижняя граница — минимальный необработанный `update_id`, иначе
  max+1. Апдейт, который ещё в работе в любом ящике, Telegram не считает подтверждённым и после рестарта пришлёт снова;
- `tg_last_update` в `state` ящика — последний обработанный им id: повтор после рестарта отбрасывается, дублей нет;
- известные апдейты (в очереди, в работе, уже обработанные выше границы) опрос пропускает по множеству в памяти;
  ответ только из известных — ждать «что-то обработано» не дольше `IDLE_WAIT` с, а не крутиться вхолостую;
- `tg_offset` зеркалится в `state` `log.db` владельца: откат на прошлый коммит читает его и не переобработает апдейты;
  при старте берётся больший из двух (`start_offset`): после отката и повторной выкладки прежний код мог уйти вперёд;
- отмена (рестарт) посреди обработки не пишет `tg_last_update` и не сдвигает границу — прежняя гарантия `Bot.poll`.
Ограничение: Telegram отдаёт до 100 апдейтов за ответ; пока нижнюю границу держит длинная обработка, апдейты дальше
сотого станут видны после неё.

В журнал не попадают id людей и каталоги ящиков: только `owner` | `guest`, имя цикла и тип исключения.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import aiohttp

from zoneinfo import ZoneInfo

from . import heirs as heirs_mod
from . import access, behavior, claude_api, gdrive, geo, helplines, marks, openai_api, search, texts, transcribe
from . import miniapp as miniapp_mod
from . import limits as limits_mod
from . import usage as usage_mod
from . import outbox as outbox_mod
from .advisor import OPENAI_MODELS, Advisor
from .alerts import Alerts
from .bot import Bot
from .bridge import Bridge
from .budget import Budget
from .config import Config
from .control import Control, FeatureFlags, Person, safe_box_dir
from .db import Db
from .delete import Deleter
from .echo import Echo
from .hints import Hints
from .intake import NO_SWITCH
from .jobs import Jobs
from .loops import Dispatcher, LoopSpec
from .instruction import INSTRUCTIONS_PATH
from .miniapp import MiniApp
from .outbox import Outbox
from .persona import Persona
from .portrait import PortraitFile
from .proactive import Proactive
from .reminders import Reminders
from .switch import Heirs, Switch
from .sync import Sync
from .telegram import Scoped, TelegramError
from .usage import Recorder, status_of

_B = behavior.data("box.json")  # LOG-26 этап 11: тексты поведения — в закрытом behavior/

log = logging.getLogger(__name__)

IDLE_WAIT = 1.0  # с: ответ Telegram только из известных апдейтов — подождать, пока что-то обработается
ERROR_PAUSE = 5.0  # с после ошибки getUpdates, как раньше
LAST_UPDATE_KEY = "tg_last_update"
OFFSET_KEY = "tg_offset"
GATE_LAST_KEY = "gate_last_update"  # control.db: последний апдейт, обработанный шлюзом допуска (LOG-26 этап 2)
FEEDBACK_LAST_KEY = "feedback_last_update"  # control.db: последний апдейт очереди ответов на отзыв (LOG-26 этап 12)


def _ago(ts: float | None) -> str:
    if not ts:
        return _B["ago.never"]
    minutes = int((time.time() - ts) // 60)
    return _B["ago.minutes"].format(n=minutes) if minutes < 120 else _B["ago.hours"].format(n=minutes // 60)


@dataclass
class Shared:
    """Общее у всех ящиков: базовый `Config` процесса, сессия, Telegram, клиент Claude, `control.db`."""
    cfg: Config
    session: aiohttp.ClientSession
    tg: object
    claude: object | None
    control: Control
    dispatcher: Dispatcher
    page_bytes: bytes
    access: object | None = None  # access.Desk (LOG-26 этап 2): команды и кнопки допуска — только в ящике владельца
    drive: object | None = None  # gdrive.Tokens (LOG-26 этапы 3, 5): Диск гостей и владельца; None — ключей Google нет
    limits: object | None = None  # limits.Limits (LOG-26 этап 4): лимит гостей; None — создаётся по `control`
    metrics: object | None = None  # metrics.Metrics (LOG-26 этап 4): события лимита и /sos; None — не пишутся
    eraser: object | None = None  # erase.Eraser (LOG-26 этап 10): «Удалить мои данные» в мини-приложении гостя


@dataclass(eq=False)
class Box:
    uid: int
    role: str
    cfg: Config
    db: Db
    bot: Bot
    outbox: Outbox
    miniapp: MiniApp
    budget: Budget
    search: search.Search
    status: Callable[[], dict]
    advisor: Advisor | None = None
    jobs: Jobs | None = None
    reminders: Reminders | None = None
    echo: Echo | None = None
    proactive: Proactive | None = None
    hints: Hints | None = None  # LOG-26 этап 5: у всех None, модуль остаётся
    alerts: Alerts | None = None
    # только у владельца
    bridge: Bridge | None = None
    sync: Sync | None = None
    heirs: Heirs | None = None
    switch: Switch | None = None
    deleter: Deleter | None = None
    portrait: PortraitFile | None = None
    stale_jobs: list = field(default_factory=list)
    limit: object | None = None  # limits.GuestLimit (LOG-26 этап 4): только у гостя
    loops: list[LoopSpec] = field(default_factory=list)
    tg: Scoped | None = None  # LOG-26 этап 11: клиент Telegram ящика — только его человек (и группа наследников владельца)

    @property
    def label(self) -> str:
        """Метка в журнале — роль, без id."""
        return self.role

    @property
    def owner(self) -> bool:
        return self.role == "owner"

    def health(self) -> dict:
        last = self.db.get("last_sync")
        return {"ok": True, "queue": self.db.queue_len(), "last_sync_age_s": int(time.time() - last) if last else None}

    async def drain(self) -> None:
        await self.bot.drain()
        await self.miniapp.drain()
        if self.limit is not None:
            await self.limit.drain()


def _zone(name) -> str | None:
    try:
        ZoneInfo(name)
    except (ValueError, KeyError, TypeError):
        return None
    return name


def box_config(base: Config, person: Person, profile=None) -> Config:
    """`Config` ящика. У владельца — сам базовый (тот же `data_dir`, мост); у гостя — свой `data_dir`
    и пустые адреса и секреты функций владельца, голос не хранится (`keep_voice=False`, LOG-26 этап 3). Ключи
    Google не обнуляются: ими обновляется токен Диска гостя. LOG-26 этап 4: у гостя `persona` (имя, род, страна) и
    часовой пояс — из `guest_profile` (`profile`); пояса нет или он неизвестен — базовый."""
    if person.owner:
        return base if base.owner_id == person.uid else dataclasses.replace(base, owner_id=person.uid)
    if not safe_box_dir(person.box_dir) or person.box_dir == ".":
        raise ValueError("bad box dir")
    tz_name = (_zone(profile.tz) if profile is not None and profile.tz else None) or base.tz_name
    return dataclasses.replace(base, owner_id=person.uid, data_dir=base.data_dir / person.box_dir,
                               bridge_url="", bridge_secret="", heirs_chat_id=None, drive_folder_url="",
                               metrics_key="", keep_voice=False, tz_name=tz_name,
                               persona=Persona.from_profile(profile))


def build_box(person: Person, shared: Shared) -> Box:
    """Ящик человека: прежняя сборка `main.run` на `Config` ящика; функции владельца — только при `person.owner`.
    LOG-26 этап 11: модули ящика получают не общий клиент Telegram, а `Scoped` с белым списком: uid ящика и, у
    владельца, группа наследников. Ошибка маршрутизации не отправит ответ чужому человеку: `ForeignChat` до сети."""
    base, session, claude = shared.cfg, shared.session, shared.claude
    owner = person.owner
    cfg = box_config(base, person, None if owner else shared.control.profile(person.uid))
    tg = Scoped(shared.tg, {person.uid, cfg.heirs_chat_id if owner else None})
    if shared.limits is None:
        shared.limits = limits_mod.Limits(shared.control)
    cfg.media_dir.mkdir(parents=True, exist_ok=True)
    db = Db(cfg.db_path)
    marks.cleanup(db, time.time())  # тексты сообщений бота старше 30 дней (LOG-19), если давно ничего не слали
    # LOG-26 этап 5: владелец пишет на новый Диск только после `migrate switch` и пока Диск подключён
    on_drive = (owner and shared.control.get_setting("owner_storage", "bridge") == "drive"
                and shared.drive is not None and shared.drive.connected(person.uid))
    if on_drive:
        bridge = gdrive.Drive(session, shared.drive, person.uid, day_text=lambda day: outbox_mod.owner_day_text(db, day),
                              on_written=lambda day, text: outbox_mod.save_day_text(db, day, text))
    elif not owner and shared.drive is not None:  # LOG-26 этап 3: гость пишет на свой Google Диск
        bridge = gdrive.Drive(session, shared.drive, person.uid,
                              day_text=lambda day: outbox_mod.day_text(db, day, cfg.keep_voice))
    else:
        bridge = Bridge(session, cfg.bridge_url, cfg.bridge_secret)
    if owner and shared.control.get_setting("owner_storage", "bridge") == "drive" and not on_drive:
        log.warning("box owner: owner_storage=drive, but drive not connected: bridge")

    async def notify(text: str) -> None:
        await tg.send_message(cfg.owner_id, text)

    limit = None
    if owner:
        budget = Budget(db, cfg.tz)  # потолок $15 в месяц на все чат-модели (LOG-22), свой у каждого ящика
    else:  # LOG-26 этап 4: $20 в месяц UTC и общий потолок гостей $100 (limits.py)
        budget = limits_mod.GuestBudget(db, person.uid, shared.limits)
        # просьба продлить лимит уходит владельцу, ответы — гостю: свой белый список из двух адресатов
        limit_tg = Scoped(shared.tg, lambda: {person.uid, shared.control.owner_uid()})
        limit = limits_mod.GuestLimit(person.uid, shared.limits, limit_tg, cfg.persona, shared.metrics)
        budget.on_block = limit.blocked_now
    usage = budget.usage = Recorder(db, cfg.tz)  # LOG-26: расход по шагам, таблица usage ящика
    if limit is not None:
        usage.on_spend = limit.after_spend

    async def metered(task: str, model: str, call, est: float = 0.0, price=None):
        """LOG-26: строка usage у расшифровки. Владелец — вне потолка $15, без `budget.spend`
        (SPEC §5б). LOG-26 этап 4: гость — через `usage.spend`: лимит проверяется до вызова (`GuestBudget.reserve`),
        строка несёт цену (`price(usage, est)`), и она идёт в счётчик месяца гостя."""
        if limit is not None:
            async def go():
                got: dict = {}
                result = await call(got)
                return (result, got.get("usage")), price(got.get("usage"), est)

            return (await usage_mod.spend(budget, task, model, est, go, lambda r: r[1]))[0]
        box: dict = {}
        t0 = time.monotonic()
        status = "ok"
        try:
            return await call(box)
        except BaseException as e:
            status = status_of(e)  # таймаут → timeout, отмена → cancelled, прочее → error (как у чат-моделей)
            raise
        finally:
            usage.record(task, model, box.get("usage"), None, (time.monotonic() - t0) * 1000, status)

    # ключи и адреса API общие (базовый cfg): замыкания читают их при вызове
    async def do_transcribe(path: str) -> str:
        est = openai_api.transcribe_estimate(Path(path).stat().st_size) if limit is not None else 0.0
        return await metered("transcribe", transcribe.MODEL, lambda box: transcribe.transcribe(
            session, base.openai_key, Path(path), base.openai_api, on_usage=lambda u: box.update(usage=u)),
            est, openai_api.transcribe_cost)

    # LOG-21: с обоими ключами советчик — на Claude (один клиент на процесс); расшифровка — на OpenAI.
    # Без ANTHROPIC_API_KEY всё как раньше.
    use_claude = claude is not None
    alerts = Alerts(db, tg, cfg.owner_id) if use_claude and owner else None  # сбои Claude — сообщение владельцу

    async def ask_advisor(model: str, instructions: str, text: str, max_output: int, effort: str,
                          timeout: float = openai_api.MODEL_TIMEOUT, output_format: dict | None = None,
                          cache: bool = False):
        # output_format — структурированный вывод лёгкого слоя (LOG-22, memory.triage) на обоих поставщиках;
        # cache — кэш инструкции (LOG-26, только Claude: у OpenAI кэш автоматический)
        if claude is not None:
            return await claude_api.respond(claude, model, instructions, text, max_output, effort, timeout,
                                            output_format=output_format, cache=cache)
        return await openai_api.respond(session, base.openai_key, model, instructions, text, max_output, effort,
                                        base.openai_api, timeout=timeout, output_format=output_format)

    async def geocode(lat: float, lon: float) -> str:
        return await geo.reverse(session, lat, lon, base.nominatim_api)

    outbox = Outbox(db, bridge, cfg.media_dir, notify, transcribe=do_transcribe, keep_voice=cfg.keep_voice,
                    t=texts.view(cfg.persona))
    if limit is not None:
        outbox.blocked = budget.blocked  # LOG-26 этап 4: удалённый за сутки голос при блоке — текст про лимит
    idx = search.Search(db)  # LOG-26 этап 5: только поиск по словам (FTS)
    day_lock = asyncio.Lock()  # sync и удаление не пишут локальную копию дня одновременно
    holder: dict = {}

    def status() -> dict:
        if isinstance(bridge, gdrive.Drive):  # гость или владелец после switch: Google Диск вместо моста
            bridge_state = _B["status.drive_on"] if bridge.configured else _B["status.drive_off"]
        elif not bridge.configured:
            bridge_state = _B["status.bridge_unset"]
        else:
            bridge_state = {True: _B["status.bridge_ok"], False: _B["status.bridge_down"]}.get(
                db.get("bridge_ok"), _B["status.bridge_unknown"])
        sw = holder.get("switch")
        return {"queue": db.queue_len(), "bridge": bridge_state, "sync": _ago(db.get("last_sync")),
                "days": sw.days_left() if sw is not None else NO_SWITCH}

    sync = heirs = switch = deleter = None
    if owner:
        heirs = Heirs(cfg.heirs_path, cfg.drive_folder_url, db, tg, cfg.owner_id)
        # этап 6: работает, пока флаг включён; этап 7: и пока владелец не перешёл на общую передачу (`keeper on`)
        switch = holder["switch"] = Switch(cfg, db, tg, heirs, status, enabled=lambda: (
            shared.control.feature(person.uid, "heirs") and not heirs_mod.keeper_on(shared.control)))
        if not on_drive:  # LOG-26 этап 5: Sync и удаление — только пока владелец на мосте (у Диска нет changed/trash)
            sync = Sync(db, bridge, idx, lock=day_lock)
            deleter = Deleter(db, bridge, idx, tg, cfg.owner_id, cfg.media_dir, lock=day_lock)
    # LOG-26 этап 5: набор владельца = набор гостя (решение 6) — без автоподсказок тем, «В этот день» и озвучки
    hints = None
    advisor = Advisor(cfg, db, tg, idx, budget, ask_advisor,
                      models=claude_api.MODELS if use_claude else OPENAI_MODELS) if base.openai_key else None
    bot = Bot(cfg, db, tg, outbox, geocode, status, advisor=advisor, transcribe=do_transcribe)
    # реестр задач советчика (LOG-15): общий у бота и мини-приложения ящика; напоминания о шаге — при нём
    jobs = Jobs(cfg, db, tg, advisor, hints, outbox=outbox, lock=day_lock) if advisor else None
    reminders = Reminders(cfg, db, tg) if advisor else None
    echo = Echo(cfg, db, advisor, budget, alerts=alerts) if advisor else None  # отклик на новую запись (LOG-16)
    # LOG-22 этап 2: сообщения первым — с советчиком; файл портрета — ещё и только у владельца
    proactive = Proactive(cfg, db, tg, advisor, budget) if advisor else None
    portrait = PortraitFile(db, outbox) if advisor and owner else None  # LOG-17: файл портрета наследникам
    bot.jobs, bot.reminders, bot.echo = jobs, reminders, echo
    stale_jobs = jobs.interrupt() if jobs else []  # задачи прошлого процесса: блокировка снимается до web.start

    def folder() -> str:
        """«Перейти в папку дневника» (LOG-26 этап 5): папка «Vetka» на Диске, на мосте — DRIVE_FOLDER_URL."""
        if isinstance(bridge, gdrive.Drive):
            fid = shared.drive.folder(person.uid)
            return gdrive.folder_url(fid) if fid else ""
        return cfg.drive_folder_url

    track = None  # LOG-26 этап 6: метрики мини-приложения — только у гостя
    if not owner and shared.metrics is not None:
        def track(kind: str) -> None:
            shared.metrics.track(person.uid, kind)
    def drive_ok() -> bool:
        """Есть ли куда выдавать доступ близким (LOG-38): Диск человека подключён; у владельца — после `migrate
        switch` (на мосте доступ по почте не выдаётся)."""
        return shared.drive is not None and shared.drive.connected(person.uid) and (
            not owner or shared.control.get_setting("owner_storage", "bridge") == "drive")

    heirs_track = None  # LOG-38: метрики адресов близких — только у гостя
    if not owner and shared.metrics is not None:
        def heirs_track(kind: str, **props) -> None:
            shared.metrics.track(person.uid, kind, **props)

    contact = heirs_mod.Contacts(shared.control, person.uid, owner, tg=tg, persona=cfg.persona, drive_ok=drive_ok,
                                 tz=cfg.tz, track=heirs_track)
    bot.callbacks["hc"] = contact.on_confirm  # LOG-38: «Подтвердить»/«Отменить» под списком адресов близких
    bot.callbacks["hr"] = contact.on_review  # LOG-38: «Всё верно» под полугодовой проверкой
    miniapp = MiniApp(cfg, db, tg, bot, deleter, status, advisor, hints, budget,
                      page_bytes=shared.page_bytes, jobs=jobs, folder_url=folder,
                      flags=FeatureFlags(shared.control, person.uid), track=track, contact=contact)
    if not owner:  # LOG-26 этап 10: «Удалить мои данные» — стиратель процесса (ставит `main.run` после сборки)
        async def erase_me() -> dict:
            if shared.eraser is None:
                raise RuntimeError("no eraser")
            outcome, due, unsent = await shared.eraser.request(person.uid)
            return {"outcome": outcome, "date": shared.eraser.date(person.uid, due) if due else "", "unsent": unsent}

        miniapp.erase_me = erase_me
    if owner:
        bot.callbacks["heirs"] = heirs.on_callback
        if deleter is not None:
            bot.callbacks["delete"] = deleter.on_callback  # только кнопки: в text_hooks не добавляется
        bot.text_hooks.append(heirs.handle_text)
        if shared.access is not None:  # LOG-26 этап 2: допуск гостей — команды и кнопки под заявкой
            bot.commands.update(shared.access.commands())
            bot.callbacks["apl"] = shared.access.on_callback
    # LOG-26 этап 4: /sos — в каждом ящике, без модели и до записи (bot.BOX_COMMANDS)
    bot.commands["/sos"] = sos_command(cfg.persona, person.uid, shared.metrics)
    if owner and shared.access is not None:
        bot.callbacks[limits_mod.EXTEND_PREFIX] = shared.access.on_extend  # «Продлить» под просьбой гостя
    if limit is not None:
        bot.limit = limit
        bot.callbacks[limits_mod.LIMIT_PREFIX] = limit.on_ask
    if proactive is not None:
        bot.callbacks["pace"] = proactive.on_pace  # опрос «Чаще / Как сейчас / Реже»
        bot.msg_callbacks["story"] = proactive.other_question  # «Другой вопрос» под вопросом-историей
    if jobs is not None:
        bot.callbacks["letter"] = jobs.on_letter  # LOG-17: кнопки под черновиком письма близким

    if owner:
        if not db.get("instructions_queued"):
            outbox.enqueue("put_text_if_absent", {"path": INSTRUCTIONS_PATH, "text": texts.ADVISOR_INSTRUCTION})
            db.set("instructions_queued", True)
        switch.last_contact()  # на пустой БД срок отсчитывается от первого запуска

    # порядок циклов — как у прежних задач main.run
    loops = [outbox.loop_spec()] + [m.loop_spec() for m in (sync, switch) if m is not None]
    loops += [m.loop_spec() for m in (reminders, echo, proactive, portrait) if m is not None]
    return Box(uid=person.uid, role=person.role, cfg=cfg, db=db, bot=bot, outbox=outbox, miniapp=miniapp,
               budget=budget, search=idx, status=status, advisor=advisor, jobs=jobs, reminders=reminders, echo=echo,
               proactive=proactive, hints=hints, alerts=alerts, bridge=bridge if owner else None,
               sync=sync, heirs=heirs, switch=switch, deleter=deleter, portrait=portrait, stale_jobs=stale_jobs,
               loops=loops, limit=limit, tg=tg)


def broadcast_client(shared: Shared) -> Scoped:
    """Клиент рассылки веб-админки (LOG-26 этапы 8 и 11): пишет только допущенным гостям из `control.db` — согласие
    текущей версии и пройденный онбординг (`Control.ready_guests`). Набор пересчитывается при каждой отправке:
    владелец, недопущенный, удалённый после предпросмотра или произвольный chat_id — `ForeignChat`, в сеть ничего."""
    return Scoped(shared.tg, lambda: set(shared.control.ready_guests()))


def sos_command(persona, uid: int, metrics=None):
    """Обработчик `/sos` ящика: контакты помощи страны человека, без модели; метрика `sos_open(via=box)`."""
    async def handler(rest: str) -> str:
        if metrics is not None and persona.guest:
            metrics.track(uid, "sos_open", via="box")
        return helplines.sos_text(persona)

    return handler


async def set_guest_menus(shared: Shared, boxes: list[Box]) -> int:
    """Кнопка меню мини-приложения допущенным гостям при старте (LOG-26 этап 6) и при снятии общего стопа в
    веб-админке (этап 8): идемпотентно, без сообщений.
    При общем стопе — никому; владельцу кнопку ставит CLI `python -m logbot.miniapp --set-menu`. Сбой у одного
    гостя — в журнал только тип, остальные продолжают. → сколько кнопок поставлено."""
    if shared.control.stopped():
        return 0
    done = 0
    for b in boxes:
        if b.owner:
            continue
        try:
            await b.tg.set_chat_menu_button(b.uid, texts.MENU_BUTTON, miniapp_mod.menu_url(b.cfg))  # клиент ящика гостя
            done += 1
        except Exception as e:
            log.warning("menu guest: %s", type(e).__name__)
    return done


class Registry:
    """Ящики процесса: владелец и допущенные люди. Ящик гостя открывается на старте (`build`, `admit_ready`) или в
    момент допуска (`admit`, этап 8); закрывается без рестарта только при стирании человека (`remove`, этап 10)."""

    def __init__(self, shared: Shared, build: Callable[[Person, Shared], Box] = build_box):
        self.shared = shared
        self._build = build
        self.by_uid: dict[int, Box] = {}
        self.owner: Box | None = None
        self.poller: "Poller | None" = None  # этап 10: `remove` снимает воркер и очередь ящика; ставит `main.run`

    def build(self) -> None:
        control = self.shared.control
        for person in control.people():
            if person.uid in self.by_uid or not control.admitted(person.uid):
                continue
            self._add(self._build(person, self.shared))
        if self.owner is None:
            raise RuntimeError("no owner box")

    def _add(self, box: Box) -> None:
        """Ящик в реестр и его циклы в диспетчер. Шаг цикла гостя идёт, только пока гость допущен (этап 8): после
        повторного включения общего стопа ящик остаётся в памяти до рестарта, но ничего не делает."""
        self.by_uid[box.uid] = box
        if box.owner:
            self.owner = box
        for spec in box.loops:
            if box.owner:
                self.shared.dispatcher.add(box.label, spec)
            else:  # этап 10: ключ uid — `Dispatcher.remove` снимет циклы этого ящика при стирании
                self.shared.dispatcher.add(box.label, self._guarded(box.uid, spec), key=box.uid)

    def _guarded(self, uid: int, spec: LoopSpec) -> LoopSpec:
        control, step = self.shared.control, spec.step

        async def guarded():
            if control.admitted(uid):
                return await step()
            return None

        return dataclasses.replace(spec, step=guarded)

    def admit(self, uid) -> Box | None:
        """Допуск на ходу (этап 8): ящик гостя без рестарта. Идемпотентно — уже открытый ящик возвращается как есть,
        циклы второй раз не регистрируются. Общий стоп или гость не готов (согласие, онбординг) — None, ничего не
        создаётся. Ошибка сборки поднимается: вызывающий пишет в журнал тип и повторит при следующем поводе."""
        if type(uid) is not int:
            return None
        box = self.by_uid.get(uid)
        if box is not None:
            return box
        control = self.shared.control
        if control.stopped() or not control.guest_ready(uid):
            return None
        control.add_guest(uid)
        person = control.person(uid)
        if person is None or person.owner or not control.admitted(uid):
            return None
        box = self._build(person, self.shared)
        self._add(box)
        log.info("box guest: admitted")
        return box

    def admit_ready(self) -> int:
        """Ящики всех готовых гостей, у которых их ещё нет (старт процесса, снятие стопа). Сбой одного — в журнал
        только тип, остальные продолжают. → сколько ящиков открыто сейчас."""
        if self.shared.control.stopped():
            return 0
        done = 0
        for uid in self.shared.control.ready_guests():
            if uid in self.by_uid:
                continue
            try:
                done += self.admit(uid) is not None
            except Exception as e:
                log.error("box guest: admit: %s", type(e).__name__)
        return done

    async def remove(self, uid) -> bool:
        """Закрыть ящик гостя без рестарта (этап 10, стирание): из реестра → циклы → воркер и очередь опроса →
        отмена и ожидание задач бота, советчика и лимита → `log.db` закрыт. Каталог не трогает (это делает
        стиратель). Ящика нет или это владелец — False, ничего не меняется; повтор — False."""
        box = self.by_uid.get(uid) if type(uid) is int else None
        if box is None or box.owner:
            return False
        del self.by_uid[uid]  # маршрут пуст сразу: новые апдейты идут в шлюз
        await self.shared.dispatcher.remove(uid)
        if self.poller is not None:
            await self.poller.drop(uid)
        for holder in (box.bot, box.jobs, box.limit):
            for t in list(getattr(holder, "_tasks", None) or ()):
                t.cancel()
        await box.drain()
        box.db.close()
        log.info("box guest: closed")
        return True

    def boxes(self) -> list[Box]:
        return list(self.by_uid.values())

    def route(self, uid) -> Box | None:
        """Ящик допущенного человека; иначе None (незнакомец, гость при общем стопе)."""
        box = self.by_uid.get(uid) if type(uid) is int else None
        if box is None or not self.shared.control.admitted(uid):
            return None
        return box

    def close(self) -> None:
        for box in self.by_uid.values():
            box.db.close()


def update_sender(upd: dict) -> int | None:
    """`from.id` апдейта (сообщение или нажатие кнопки)."""
    for key in ("message", "edited_message", "callback_query"):
        obj = upd.get(key)
        if isinstance(obj, dict):
            uid = (obj.get("from") or {}).get("id")
            return uid if type(uid) is int else None
    return None


def start_offset(control_value, mirror_value):
    """Offset при старте: больший из `control.db` и зеркала в `log.db` владельца. Новый код пишет оба одним значением;
    зеркало опережает, только если между выкладками работал прежний код (откат), — тогда он и прав."""
    values = [v for v in (control_value, mirror_value) if type(v) is int]
    return max(values) if values else None


class Poller:
    """Общий long polling: апдейты по очередям ящиков, нижняя граница offset, зеркало в `log.db` владельца."""

    def __init__(self, tg, control: Control, route: Callable[[int], Box | None], mirror: Db | None = None,
                 gate=None, feedback=None):
        self.tg = tg
        self.gate = gate  # access.Gate: апдейты без ящика (LOG-26 этап 2); None — сброс, как на этапе 1
        self.feedback = feedback  # feedback.Feedback (этап 12): ответы на запрос отзыва — до ящика; None — нет
        self.control = control
        self.route = route
        self.mirror = mirror  # Db владельца: зеркало tg_offset ради отката
        self.offset = start_offset(control.get_state(OFFSET_KEY), mirror.get(OFFSET_KEY) if mirror else None)
        self.pending: set[int] = set()  # в очереди или в работе
        self.seen: set[int] = set()  # известные id не ниже границы: не ставить второй раз
        self.max_seen: int | None = None
        self.dropped = 0
        self.progress = asyncio.Event()
        self._queues: dict[int, asyncio.Queue] = {}
        self._workers: dict[int, asyncio.Task] = {}
        self._current: dict[int, int] = {}  # этап 10: ящик → update_id в работе (`drop` снимает его из нижней границы)
        self._gate_q: asyncio.Queue | None = None
        self._gate_task: asyncio.Task | None = None
        self._feedback_q: asyncio.Queue | None = None
        self._feedback_task: asyncio.Task | None = None

    async def run(self, stop: asyncio.Event) -> None:
        try:
            await self.tg.delete_webhook()
        except TelegramError as e:
            log.warning("deleteWebhook: %s", e)
        try:
            while not stop.is_set():
                try:
                    updates = await self.tg.get_updates(self.offset)
                except TelegramError as e:
                    log.warning("getUpdates: %s", e)
                    await asyncio.sleep(ERROR_PAUSE)
                    continue
                self.progress.clear()
                fresh = self.accept(updates)
                self.commit()
                if updates and not fresh:
                    try:
                        await asyncio.wait_for(self.progress.wait(), IDLE_WAIT)
                    except TimeoutError:
                        pass
        finally:
            await self.close()

    def accept(self, updates: list[dict]) -> int:
        """Разложить апдейты по очередям ящиков; → сколько новых."""
        fresh = 0
        for upd in updates:
            uid_ = upd.get("update_id")
            if type(uid_) is not int or uid_ in self.seen:
                continue
            if self.offset is not None and uid_ < self.offset:
                continue  # уже подтверждён: Telegram прислал повтор
            fresh += 1
            self.seen.add(uid_)
            self.max_seen = uid_ if self.max_seen is None else max(self.max_seen, uid_)
            if self.feedback is not None and self.feedback.claims(upd):  # этап 12: ответ на отзыв — мимо ящика
                self.pending.add(uid_)
                self._feedback_queue().put_nowait(upd)
                continue
            sender = update_sender(upd)
            box = self.route(sender) if sender is not None else None
            if self.gate is not None and access.is_forget(upd) and (box is None or not box.owner):
                box = None  # этап 8: `/forget` гостя с ящиком стирает шлюз, а не пишет ящик в дневник
            if box is None and self.gate is not None and self.gate.accept(upd):  # незнакомец, гость без ящика
                self.pending.add(uid_)
                self._gate_queue().put_nowait(upd)
                continue
            if box is None:  # группа, канал, правка — молча, как раньше
                self.dropped += 1
                log.info("update dropped: no box (%s total)", self.dropped)
                continue
            self.pending.add(uid_)
            self._queue(box).put_nowait(upd)
        return fresh

    def low(self) -> int | None:
        """Нижняя граница: минимальный необработанный id, иначе max+1."""
        if self.pending:
            return min(self.pending)
        return None if self.max_seen is None else self.max_seen + 1

    def commit(self) -> None:
        low = self.low()
        if low is None or low == self.offset:
            return
        self.offset = low
        self.control.set_state(OFFSET_KEY, low)
        if self.mirror is not None:
            self.mirror.set(OFFSET_KEY, low)
        self.seen = {i for i in self.seen if i >= low}

    def _queue(self, box: Box) -> asyncio.Queue:
        q = self._queues.get(box.uid)
        if q is None:
            q = self._queues[box.uid] = asyncio.Queue()
            self._workers[box.uid] = asyncio.create_task(self._worker(box, q), name=f"poll:{box.label}")
        return q

    def _gate_queue(self) -> asyncio.Queue:
        if self._gate_q is None:
            self._gate_q = asyncio.Queue()
            self._gate_task = asyncio.create_task(self._gate_worker(self._gate_q), name="poll:gate")
        return self._gate_q

    async def _gate_worker(self, q: asyncio.Queue) -> None:
        """Апдейты шлюза строго по одному, в порядке update_id; `gate_last_update` — как `tg_last_update` ящика."""
        while True:
            upd = await q.get()
            uid_ = upd["update_id"]
            last = self.control.get_state(GATE_LAST_KEY)
            if not (isinstance(last, int) and uid_ <= last):
                try:
                    await self.gate.handle(upd)
                except Exception as e:
                    log.error("gate: update: %s", type(e).__name__)
                # CancelledError (рестарт) сюда не доходит: апдейт не отмечен и придёт снова
                self.control.set_state(GATE_LAST_KEY, uid_)
            self.pending.discard(uid_)
            self.progress.set()

    def _feedback_queue(self) -> asyncio.Queue:
        if self._feedback_q is None:
            self._feedback_q = asyncio.Queue()
            self._feedback_task = asyncio.create_task(self._feedback_worker(self._feedback_q), name="poll:feedback")
        return self._feedback_q

    async def _feedback_worker(self, q: asyncio.Queue) -> None:
        """Ответы на отзыв строго по одному (этап 12): своя очередь, чтобы расшифровка не держала шлюз и ящики;
        `feedback_last_update` отсекает повтор после рестарта, как `gate_last_update`."""
        while True:
            upd = await q.get()
            uid_ = upd["update_id"]
            last = self.control.get_state(FEEDBACK_LAST_KEY)
            if not (isinstance(last, int) and uid_ <= last):
                try:
                    await self.feedback.handle(upd)
                except Exception as e:
                    log.error("feedback: update: %s", type(e).__name__)
                self.control.set_state(FEEDBACK_LAST_KEY, uid_)
            self.pending.discard(uid_)
            self.progress.set()

    async def _worker(self, box: Box, q: asyncio.Queue) -> None:
        while True:
            upd = await q.get()
            uid_ = upd["update_id"]
            self._current[box.uid] = uid_
            last = box.db.get(LAST_UPDATE_KEY)
            if not (isinstance(last, int) and uid_ <= last):
                try:
                    await box.bot.handle_update(upd)
                except Exception as e:
                    log.error("box %s: update: %s", box.label, type(e).__name__)
                # CancelledError (рестарт) сюда не доходит: апдейт не отмечен и придёт снова
                box.db.set(LAST_UPDATE_KEY, uid_)
            self.pending.discard(uid_)
            self._current.pop(box.uid, None)
            self.progress.set()

    async def drop(self, uid: int) -> int:
        """Этап 10: ящик стирают — снять его воркер и очередь. Апдейты из очереди и тот, что был в работе, уходят из
        нижней границы (иначе `tg_offset` встал бы для всех): человек попросил удалить данные, его ящику они уже не
        нужны. → сколько апдейтов снято; ящика нет — 0."""
        task = self._workers.pop(uid, None)
        q = self._queues.pop(uid, None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        ids = [self._current.pop(uid)] if uid in self._current else []
        while q is not None and not q.empty():
            ids.append(q.get_nowait()["update_id"])
        for i in ids:
            self.pending.discard(i)
        self.progress.set()
        return len(ids)

    async def close(self) -> None:
        workers = list(self._workers.values()) + [t for t in (self._gate_task, self._feedback_task) if t]
        for t in workers:
            t.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        self._workers.clear()
        self._queues.clear()
        self._current.clear()
        self._gate_q = self._gate_task = None
        self._feedback_q = self._feedback_task = None
