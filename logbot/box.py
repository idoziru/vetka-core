"""Ящики людей (LOG-26 этап 1): у каждого человека свой изолированный набор модулей на своей SQLite.

Ящик — копия `Config` (`dataclasses.replace`: `owner_id` = id человека, свой `data_dir`) и на ней полный набор
прежних модулей: Db, Budget, Recorder, Outbox, Search, Bot, MiniApp, Advisor, Jobs, Echo, Proactive, Reminders.
Внутри ящика модули остаются однопользовательскими: `cfg.owner_id` для них — chat_id человека ящика,
поэтому 67 прежних мест с `cfg.owner_id` не меняются. Общие у всех ящиков только `aiohttp`-сессия, клиент Telegram,
клиент Claude и `control.db` (`control.Control`). Свои в каждом ящике: `Budget._reserved`, Jobs и его предел трёх
задач, `day_lock`, `callbacks`/`text_hooks` бота, `media/`.

LOG-40: владелец — обычный пользователь, `OWNER_TELEGRAM_ID` даёт только роль админа (`control.admins`). Ящиков
два вида больше нет: каждый ящик — ящик человека, прошедшего путь гостя (заявка, одобрение, согласие, онбординг,
Диск); у админа ящик есть, только если он сам прошёл этот путь, и он ничем не отличается от остальных. Команды
админа в Telegram (`access.Desk`: допуск, продление) идут мимо ящиков — `access.DeskChat` в своей очереди опроса.
Сбои Claude (`shared_alerts`) из любого ящика уходят админу №1 — не чаще раза в сутки на причину на процесс, без
содержимого записей. Голос не
хранится ни у кого (стирается после расшифровки); передача близким — через хранителя и `heirs.py` по почте.
У гостя `cfg.persona` из профиля онбординга (имя, род, страна) и пояс из профиля (LOG-26 этап 4); советчик и все
тексты ящика — через `Persona.fill` и `texts.view` (на «вы», без «Димы»). Бюджет человека — `limits.GuestBudget`
(LOG-51, LOG-52: 100 ответов vetka и скрытый потолок $30 за личный 30-дневный период, `Shared.limits`); трата в $ идёт в `control.guest_spend`
через `Recorder.on_spend`, ответы списывает советчик после доставки (`GuestBudget.charge_answers`); расшифровка гостя — через `usage.spend` с ценой (`metered`). `/sos` (`sos_command`) — в каждом
ящике; `/extend` и кнопка `ext:` — у админа (`access.DeskChat`), кнопка `lim:` и вход сообщений при блоке
(`bot.limit`) — в каждом ящике.
LOG-46: у каждого ящика — `dayfiles.DayWatch` (обход файлов дней раз в сутки, вопрос о папке «Vetka» в корзине,
кнопки `dq:`); человек удалил файл дня на Диске — день стирается (`Outbox.purge`, метрика `day_purged` обезличенно).
Таблица `days` (локальная копия дня и поиск по словам) заполняется после каждой записи файла дня на Диск
(`gdrive.Drive.on_written` → `outbox.save_day_text`) у всех; файл портрета для близких (`portrait.PortraitFile`) —
тоже у всех, в папку «Vetka».

LOG-50: у каждого ящика `bot.on_promo` (`access.promo_hook`: ссылка `p_<код>` и слово в чате) и действие `promo`
мини-приложения — на общем `promo.Promo` из `access.Desk`.

LOG-26 этап 5: MCP, OAuth, LifeMap, OnThisDay, озвучка, эмбеддинги и пересборка копии в GitHub убраны; автоподсказок
тем (Hints) нет ни у кого, модуль остался. Мини-приложение получает ссылку на папку «Vetka» (`folder_url`).

LOG-26 этап 6: флаги функций человека (`control.FeatureFlags`) и метрика гостя приходят в его `MiniApp`. LOG-26
этап 7: у каждого человека `MiniApp` получает `heirs.Contacts` — адреса его близких (LOG-38: до 5 почт, подтверждение
кнопками `hc:` в его чате, полугодовая проверка — `hr:`) и есть ли куда выдавать доступ (`drive_ok`). `set_guest_menus`
при старте ставит кнопку меню мини-приложения допущенным гостям (при общем стопе — никому).

`Registry` собирает ящики на старте: активных допущенных людей (`Control.admitted`; при общем стопе — никого) и
регистрирует их циклы в общем `loops.Dispatcher`. `route(uid)` отдаёт ящик, только пока человек
допущен. LOG-26 этап 8 — допуск на ходу: `admit(uid)` создаёт строку `people` (`Control.add_guest`) и ящик гостя без
рестарта, идемпотентно; его зовут шлюз при переходе онбординга в `done` (`access.Gate.on_admit`), `admit_ready` —
старт процесса и снятие общего стопа в веб-админке. До этапа 8 `add_guest` рабочим кодом не вызывался, и ящика у
допущенного гостя не было ни сразу, ни после рестарта. Циклы гостя проверяют `admitted` перед каждым шагом: после
повторного включения стопа ящик остаётся в памяти до рестарта, но ничего не делает.

LOG-26 этап 10 (удаление человека): пока гость ждёт стирания (`control.deletions`), он не допущен — ящик спит так же,
как при стопе, отмена просьбы будит его мгновенно. В срок стиратель (`erase.Eraser`) закрывает ящик без рестарта:
`Registry.remove(uid)` убирает его из реестра (маршрут сразу пуст), снимает его циклы (`Dispatcher.remove`, ключ —
uid, в журнал не идёт), снимает воркер и очередь опроса (`Poller.drop`: их апдейты уходят из нижней границы, иначе
встал бы offset всего бота), отменяет и дожидается задачи бота, советчика и лимита и закрывает его `log.db`.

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
- `tg_offset` хранится в `state` `control.db` (LOG-40: зеркала в `log.db` владельца больше нет);
- отмена (рестарт) посреди обработки не пишет `tg_last_update` и не сдвигает границу — прежняя гарантия `Bot.poll`.
Ограничение: Telegram отдаёт до 100 апдейтов за ответ; пока нижнюю границу держит длинная обработка, апдейты дальше
сотого станут видны после неё.

В журнал не попадают id людей и каталоги ящиков: только роль ящика (`guest`), имя цикла и тип исключения.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable

import aiohttp

from zoneinfo import ZoneInfo

from . import heirs as heirs_mod
from . import hooks as hooks_mod
from . import access, behavior, bots, claude_api, dayfiles, gdrive, health, helplines, marks, memory, openai_api, search
from . import asr as asr_mod, stock, texts, transcribe
from . import miniapp as miniapp_mod
from . import importer as importer_mod
from . import limits as limits_mod
from . import money as money_mod
from . import promo as promo_mod, reports
from . import usage as usage_mod
from . import outbox as outbox_mod
from .advisor import OPENAI_MODELS, Advisor
from .alerts import Alerts
from .bot import Bot
from .budget import Budget
from .config import Config
from .control import Control, FeatureFlags, Person, norm_nick, safe_box_dir
from .db import Db, _Tx
from .echo import Echo
from .hints import Hints
from .jobs import Jobs
from .loops import Dispatcher, LoopSpec
from .miniapp import MiniApp
from .outbox import Outbox
from .persona import Persona
from .portrait import PortraitFile
from .lookback import Lookback
from .facts import Facts
from .proactive import NOT_SO_PREFIX, TIP_PREFIX, UNGROUNDED, Proactive
from .newcomer import PREFIX as NEWCOMER_PREFIX, Newcomer
from . import first21 as first21_mod
from .reminders import Reminders
from .telegram import Scoped, TelegramError
from .usage import Recorder, status_of

_B = behavior.data("box.json")  # LOG-26 этап 11: тексты поведения — в закрытом behavior/

log = logging.getLogger(__name__)

IDLE_WAIT = 1.0  # с: ответ Telegram только из известных апдейтов — подождать, пока что-то обработается
ERROR_PAUSE = 5.0  # с после ошибки getUpdates, как раньше
STUCK_WARN = 120.0  # с: апдейт дольше держит нижнюю границу — предупреждение в журнал (один раз на апдейт)
POLL_DEADLINE = 120.0  # с: предел одного getUpdates (long poll 50 с + HTTP 65 с) — зависший вызов не держит опрос
LAST_UPDATE_KEY = "tg_last_update"
OFFSET_KEY = "tg_offset"
GATE_LAST_KEY = "gate_last_update"  # control.db: последний апдейт, обработанный шлюзом допуска (LOG-26 этап 2)
FEEDBACK_LAST_KEY = "feedback_last_update"  # control.db: последний апдейт очереди ответов на отзыв (LOG-26 этап 12)
DESK_LAST_KEY = "desk_last_update"  # control.db: последний апдейт очереди команд админа (LOG-40, `access.DeskChat`)
SIDE_KEYS = {"gate": GATE_LAST_KEY, "feedback": FEEDBACK_LAST_KEY, "desk": DESK_LAST_KEY}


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
    access: object | None = None  # access.Desk (LOG-26 этап 2): команды и кнопки админа — мимо ящиков (LOG-40)
    drive: object | None = None  # gdrive.Tokens (LOG-26 этапы 3, 5): Диск гостей и владельца; None — ключей Google нет
    limits: object | None = None  # limits.Limits (LOG-26 этап 4): лимит гостей; None — создаётся по `control`
    metrics: object | None = None  # metrics.Metrics (LOG-26 этап 4): события лимита и /sos; None — не пишутся
    eraser: object | None = None  # erase.Eraser (LOG-26 этап 10): «Удалить мои данные» в мини-приложении гостя
    alerts: Alerts | None = None  # LOG-40: сбои Claude — одно на процесс, админу №1; собирается первым ящиком
    import_links: object | None = None  # importer.Links (LOG-39): ссылки на страницу выбора файлов; None — Picker не настроен
    import_zip_links: object | None = None  # importer.Links (LOG-48): ссылки на страницу архива; None — ключей Google нет
    ai: health.Watch | None = None  # «Здоровье»: последние вызовы модели всех ящиков, без id и текста
    voice: health.Watch | None = None  # то же о расшифровке голоса
    asr: asr_mod.Asr | None = None  # LOG-677: своя расшифровка, переключатель и счёт — одни на процесс
    copies: object | None = None  # copies.Copies: последняя резервная копия; None — не защищённая машина
    paper: Callable[[Db], object] | None = None  # LOG-76: вместо Диска у придуманных людей (`selftest.Paper`); None — Диск

    def __post_init__(self) -> None:
        if self.control is not None:
            self.ai = self.ai or health.Watch(self.control, "health_ai", openai_api.AdvisorError)
            self.voice = self.voice or health.Watch(self.control, "health_voice", transcribe.TranscribeError,
                                                    ignore=frozenset({"HTTP 400", "HTTP 413"}))  # битый или большой файл
            self.asr = self.asr or asr_mod.Asr(self.control, self.voice if isinstance(self.voice, health.Watch) else None)


class _ControlState:
    """`get`/`set` поверх `state` в `control.db`: у `Alerts` один счётчик на процесс, а не на ящик (LOG-40)."""

    def __init__(self, control: Control):
        self.control = control

    def get(self, key: str):
        return self.control.get_state(key)

    def set(self, key: str, value) -> None:
        self.control.set_state(key, value)


def shared_alerts(shared: Shared) -> Alerts | None:
    """Сигналы о сбоях Claude админу №1 (LOG-40): без клиента Claude или без админа — None. Не чаще раза в сутки на
    причину на весь процесс; в тексте — только сценарий и причина, без содержимого записей и без id человека."""
    if shared.claude is None:
        return None
    if shared.alerts is None:
        admin = shared.control.owner_uid()
        if admin is None:
            return None
        shared.alerts = Alerts(_ControlState(shared.control), Scoped(shared.tg, {admin}), admin)
    return shared.alerts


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
    alerts: Alerts | None = None  # сбои Claude — админу №1 (LOG-40: из любого ящика)
    portrait: PortraitFile | None = None
    stale_jobs: list = field(default_factory=list)
    limit: object | None = None  # limits.GuestLimit (LOG-26 этап 4): у каждого ящика (LOG-40)
    loops: list[LoopSpec] = field(default_factory=list)
    tg: Scoped | None = None  # LOG-26 этап 11: клиент Telegram ящика — только его человек
    importer: object | None = None  # importer.Importer (LOG-39): импорт старого дневника
    newcomer: Newcomer | None = None  # LOG-47: первые дни нового участника

    async def drive_returning(self) -> bool | None:
        """LOG-90 п. 7: Диск подключили заново. None — человек новый (на Диск ещё ничего не писали); True — прежние записи
        на месте: файлы последних дней проверены и живы; False — не проверить или часть не на месте."""
        days = dayfiles.DayFiles(self.db).days()
        if not days and self.db.one("SELECT 1 FROM entries WHERE sent=1 LIMIT 1") is None:
            return None
        probe = getattr(self.outbox.drive, "day_state", None)
        if probe is None or not days:
            return False
        try:
            return all([await probe(day) == "alive" for day in days[-DRIVE_CHECK_DAYS:]])
        except Exception as e:  # Диск не ответил или не настроен: о записях на месте не говорим
            log.warning("box: drive check: %s", type(e).__name__)
            return False

    @property
    def label(self) -> str:
        """Метка в журнале — роль, без id."""
        return self.role

    def health(self) -> dict:
        """Для админки: длина очереди на Диск, застряла ли отправка (тот же порог, что у сообщения человеку) и с какого
        времени записи ждут модель и расшифровку (None — не ждут). Ни текста, ни id."""
        voice = self.db.one("SELECT min(created) AS t FROM entries WHERE tr_state='pending'")["t"]
        if voice is not None and getattr(self.budget, "blocked", lambda: False)():
            voice = None  # лимит человека кончился: расшифровка ждёт лимита, а не службу
        return {"ok": True, "queue": self.db.queue_len(),
                "stuck": self.db.get("outbox_fails", 0) >= outbox_mod.FAILS_BEFORE_ALERT,
                "asked": {"ai": self.echo.asked() if self.echo is not None else None, "voice": voice}}

    def spend_days(self) -> dict[str, float]:
        """LOG-63: траты дневника по местным дням за время хранения `usage` (30 дней) — только для суммы по всем
        (`Registry.spend_days`); по одному человеку никуда не отдаётся. Прогоны `eval:` не считаются."""
        return {r["day"]: float(r["usd"]) for r in self.db.q(
            "SELECT substr(hour, 1, 10) AS day, sum(usd) AS usd FROM usage WHERE usd > 0 AND task NOT LIKE 'eval:%' "
            "GROUP BY day")}

    def price_days(self) -> dict[str, dict[str, list[float]]]:
        """LOG-85: по местным дням — сколько ушло на ответы и на сообщения первой и сколько их дошло: {"reply" | "first": {день:
        [$, сообщений, токенов входа, из них из кэша]}}. Только для суммы по всем (`Registry.price_days`)."""
        out: dict[str, dict[str, list[float]]] = {"reply": {}, "first": {}}
        for r in self.db.q("SELECT substr(hour, 1, 10) AS day, task, sum(usd) AS usd, sum(coalesce(cache_read, 0)) AS hit, "
                           "sum(coalesce(input, 0) + coalesce(cache_write, 0) + coalesce(cache_read, 0)) AS tin FROM usage "
                           "WHERE usd > 0 GROUP BY day, task"):
            if (group := usage_mod.group_of(r["task"])) is not None:
                row = out[group].setdefault(r["day"], [0.0, 0, 0, 0])
                row[0], row[2], row[3] = row[0] + r["usd"], row[2] + r["tin"], row[3] + r["hit"]
        for r in self.db.q("SELECT at, kind FROM bot_msgs WHERE message_id = grp"):
            group = "reply" if r["kind"] in usage_mod.REPLY_KINDS else "first" if r["kind"].startswith("pro_") else None
            day = datetime.fromtimestamp(r["at"], self.cfg.tz).strftime("%Y-%m-%d")
            if group is not None and day in out[group]:
                out[group][day][1] += 1
        return out

    def first_grounded(self, since: float) -> tuple[int, int]:
        """LOG-93: сколько сообщений первой ушло с `since` с опорой на запись и без неё. Только для суммы по всем (`Registry.first_grounded`)."""
        plain = {f"pro_{k}" for k in UNGROUNDED}
        rows = self.db.q("SELECT kind, text FROM bot_msgs WHERE message_id = grp AND kind LIKE 'pro\\_%' ESCAPE '\\' AND at >= ?", since)
        kinds = [r["kind"] in plain and not (r["kind"] == "pro_stock" and stock.his_words(r["text"])) for r in rows]
        return kinds.count(False), kinds.count(True)

    def spend_hours(self) -> list[tuple[str, str, float]]:
        """LOG-78: (местный час, модель, $) за время хранения `usage` — только для разового деления прошлых трат по
        поставщикам (`Registry.split_past`)."""
        return [(r["hour"], r["model"], float(r["usd"])) for r in self.db.q(
            "SELECT hour, model, sum(usd) AS usd FROM usage WHERE usd > 0 AND task NOT LIKE 'eval:%' GROUP BY hour, model")]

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
    """`Config` ящика: свой id человека и `data_dir` (`users/<uuid4>`). Всё, что не проходит `safe_box_dir` (и «.»
    прежнего ящика владельца), — `ValueError`. Ключи Google не обнуляются: ими обновляется токен Диска. Ключа метрик
    в ящике нет, `persona` (имя, род, страна) и часовой пояс — из `guest_profile` (`profile`, LOG-26 этап 4); пояса нет
    или он неизвестен — базовый. LOG-40: у всех одинаково, у админа тоже."""
    if not safe_box_dir(person.box_dir) or person.owner:
        raise ValueError("bad box dir")
    tz_name = (_zone(profile.tz) if profile is not None and profile.tz else None) or base.tz_name
    return dataclasses.replace(base, owner_id=person.uid, data_dir=base.data_dir / person.box_dir,
                               metrics_key="", tz_name=tz_name, persona=Persona.from_profile(profile))


def cli_config(base: Config, who: str) -> Config:
    """`Config` ящика для ручных CLI (`hints --send-test`, `proactive --dry-run`, `voice_eval`), LOG-40: человек — по
    Telegram id, слову заявки или нику из `control.db`, каталог — его `users/<uuid4>`. Корневой `data_dir/log.db`
    (прежний ящик владельца) не открывается никогда. Нет `control.db`, человека или ящика — `SystemExit` с текстом."""
    path = base.data_dir / "control.db"
    if not path.exists():
        raise SystemExit(f"Нет {path}: ящиков ещё нет.")
    control = Control(path)
    try:
        who = (who or "").strip()
        if who.isdigit():
            uid = int(who)
        else:
            nick = norm_nick(who) if who.startswith("@") or "t.me/" in who else None
            uid = control.uid_by_nick(nick) if nick else control.uid_by_word(who)
        person = control.person(uid) if uid is not None else None
        if person is None or person.owner or not safe_box_dir(person.box_dir):
            raise SystemExit("Нет ящика у этого человека: укажите Telegram id, слово заявки или @ник того, кто прошёл "
                             "согласие и онбординг.")
        return box_config(base, person, control.profile(person.uid))
    finally:
        control.close()


DRIVE_CHECK_DAYS = 3  # LOG-90: столько последних файлов дней проверяем, прежде чем сказать «записи на месте»


def drive_for(shared: Shared, uid: int, db: Db):
    """Куда пишет очередь ящика (LOG-26 этап 3, LOG-40 — и у владельца): `gdrive.Drive` на Google Диск человека;
    после записи файла дня — локальная копия и поиск (`days`, `outbox.save_day_text`). Ключей Google нет —
    `gdrive.NoDrive`: записи копятся в очереди. LOG-46: файлы дней — по id из `log.db` (`dayfiles.DayFiles`)."""
    if shared.paper is not None:
        return shared.paper(db)
    if shared.drive is None:
        return gdrive.NoDrive()
    return gdrive.Drive(shared.session, shared.drive, uid, day_text=lambda day: outbox_mod.day_text(db, day),
                        on_written=lambda day, text: outbox_mod.save_day_text(db, day, text),
                        store=dayfiles.DayFiles(db))


def build_box(person: Person, shared: Shared) -> Box:
    """Ящик человека: прежняя сборка `main.run` на `Config` ящика. LOG-40: одна сборка для всех, без админ-функций.
    LOG-26 этап 11: модули ящика получают не общий клиент Telegram, а `Scoped` с белым списком из одного uid ящика.
    Ошибка маршрутизации не отправит ответ чужому человеку: `ForeignChat` до сети."""
    base, session, claude = shared.cfg, shared.session, shared.claude
    cfg = box_config(base, person, shared.control.profile(person.uid))
    tg = Scoped(shared.tg, {person.uid})
    if shared.limits is None:
        shared.limits = limits_mod.Limits(shared.control, tz=base.tz)
    cfg.media_dir.mkdir(parents=True, exist_ok=True)
    db = Db(cfg.db_path)
    memory.sweep_leftovers(db, time.time())  # LOG-85: один раз, остатки прошлых удалений
    marks.cleanup(db, time.time())  # тексты сообщений бота старше 30 дней (LOG-19), если давно ничего не слали
    drive = drive_for(shared, person.uid, db)
    day_files = getattr(drive, "store", None) or dayfiles.DayFiles(db)  # LOG-46: файлы дней на Диске

    async def notify(text: str) -> None:
        await tg.send_message(cfg.owner_id, text)

    # LOG-51, LOG-52: ответы vetka и скрытый $-потолок за личный период (limits.py); LOG-40 — у всех, у админа тоже
    budget = limits_mod.GuestBudget(db, person.uid, shared.limits)
    # просьба продлить лимит уходит админу №1, ответы — человеку: свой белый список из двух адресатов
    limit_tg = Scoped(shared.tg, lambda: {person.uid, shared.control.owner_uid()})
    limit = limits_mod.GuestLimit(person.uid, shared.limits, limit_tg, cfg.persona, shared.metrics, db=db)
    budget.on_block = limit.blocked_now
    budget.on_charge = limit.warn_if_low  # LOG-52: «осталось 20 %» и «последний ответ» — и после списания ответа
    budget.on_held = limit.hold_many  # LOG-52: пачка Echo, которой не хватило ответа, ждёт общего ответа
    usage = budget.usage = Recorder(db, cfg.tz)  # LOG-26: расход по шагам, таблица usage ящика
    usage.on_spend = limit.after_spend
    if shared.metrics is not None:  # LOG-44: себестоимость человека по месяцам и видам трат
        usage.on_cost = lambda task, usd: shared.metrics.cost(person.uid, task, usd)
    usage.on_provider = money_mod.ai_sink(shared.limits, "people")  # LOG-78: сверка со счетами

    async def metered(task: str, model: str, call, est: float = 0.0, price=None):
        """LOG-26 этап 4: расшифровка — через `usage.spend`: лимит проверяется до вызова (`GuestBudget.reserve`),
        строка usage несёт цену (`price(usage, est)`), и она идёт в счётчик месяца человека."""
        async def go():
            got: dict = {}
            result = await call(got)
            return (result, got.get("usage")), price(got.get("usage"), est)

        return (await usage_mod.spend(budget, task, model, est, go, lambda r: r[1]))[0]

    # ключи и адреса API общие (базовый cfg): замыкания читают их при вызове
    async def paid_transcribe(path: str) -> str:
        est = openai_api.transcribe_estimate(Path(path).stat().st_size)
        return await metered("transcribe", transcribe.MODEL, lambda box: shared.voice.run(transcribe.transcribe(
            session, base.openai_key, Path(path), base.openai_api, on_usage=lambda u: box.update(usage=u))),
            est, openai_api.transcribe_cost)

    async def do_transcribe(path: str) -> str:
        """LOG-677: сначала своя программа ($0), не вышло или выключена — `gpt-transcribe`. Лимит человека — у обеих."""
        async def local(box: dict) -> str:
            box.update(usage=asr_mod.FREE)
            return await shared.asr.local(path)
        return await shared.asr.pick(lambda: metered("transcribe", asr_mod.MODEL, local, 0.0, lambda u, est: 0.0),
                                     lambda: paid_transcribe(path))

    # LOG-21: с обоими ключами советчик — на Claude (один клиент на процесс); расшифровка — на OpenAI.
    # Без ANTHROPIC_API_KEY всё как раньше.
    use_claude = claude is not None
    alerts = shared_alerts(shared)  # LOG-40: сбои Claude — админу №1, одно на процесс

    async def ask_advisor(model: str, instructions: str, text: str, max_output: int, effort: str,
                          timeout: float = openai_api.MODEL_TIMEOUT, output_format: dict | None = None,
                          common: str = ""):
        # output_format — структурированный вывод лёгкого слоя (LOG-22, memory.triage) на обоих поставщиках;
        # common — общее начало инструкции для кэша (LOG-85, только Claude: у OpenAI кэш автоматический)
        if claude is not None:
            return await shared.ai.run(claude_api.respond(claude, model, instructions, text, max_output, effort, timeout,
                                                          output_format=output_format, common=common))
        return await shared.ai.run(openai_api.respond(session, base.openai_key, model, instructions, text, max_output,
                                                      effort, base.openai_api, timeout=timeout,
                                                      output_format=output_format))

    outbox = Outbox(db, drive, cfg.media_dir, notify, transcribe=do_transcribe, t=texts.view(cfg.persona))
    outbox.blocked = budget.blocked  # LOG-26 этап 4: удалённый за сутки голос при блоке — текст про лимит
    # LOG-46: человек удалил файл дня на Диске — день стирается; папка в корзине — вопрос в его чат (`Scoped`)
    day_watch = dayfiles.DayWatch(db, day_files, drive, outbox, tg, person.uid)
    outbox.on_folder, outbox.folder_ok = day_watch.paused, day_watch.kept
    if shared.metrics is not None:
        outbox.on_purged = lambda how, n: shared.metrics.track_anon("day_purged")
    idx = search.Search(db)  # LOG-26 этап 5: только поиск по словам (FTS)
    day_lock = asyncio.Lock()  # задачи советчика и запись не пишут локальную копию дня одновременно

    def status() -> dict:
        return {"queue": db.queue_len(), "drive": _B["status.drive_on"] if drive.configured else _B["status.drive_off"]}

    # LOG-26 этап 5: один набор у всех — без автоподсказок тем, «В этот день» и озвучки
    hints = None
    advisor = Advisor(cfg, db, tg, idx, budget, ask_advisor,
                      models=claude_api.MODELS if use_claude else OPENAI_MODELS) if base.openai_key else None
    if advisor is not None:
        advisor.heirs = lambda: shared.control.heirs_ready(person.uid)
    bot = Bot(cfg, db, tg, outbox, status, advisor=advisor, transcribe=do_transcribe)
    bot.hello = _B["hello_again"]
    if shared.metrics is not None:  # LOG-44: первая запись и активность
        bot.on_entry = lambda via: shared.metrics.entry(person.uid, via)
    # реестр задач советчика (LOG-15): общий у бота и мини-приложения ящика; напоминания о шаге — при нём
    jobs = Jobs(cfg, db, tg, advisor, hints, outbox=outbox, lock=day_lock) if advisor else None
    reminders = Reminders(cfg, db, tg) if advisor else None
    echo = Echo(cfg, db, advisor, budget, alerts=alerts) if advisor else None  # отклик на новую запись (LOG-16)
    # LOG-22 этап 2: сообщения первым — с советчиком
    proactive = Proactive(cfg, db, tg, advisor, budget, off=shared.control.first_off) if advisor else None
    if advisor is not None:
        advisor.returns = proactive.can_return  # обещать возврат к предложенному можно, только если он придёт
    lookback = Lookback(cfg, db, advisor, budget) if advisor else None  # LOG-58: сводки недель и месяцев
    facts = Facts(cfg, db, advisor, budget) if advisor else None  # LOG-85: факты дня по прошлым записям, сроки
    portrait = PortraitFile(db, outbox) if advisor else None  # LOG-17, LOG-40: файл портрета близким — у всех
    bot.jobs, bot.reminders, bot.echo = jobs, reminders, echo
    if echo is not None and jobs is not None:
        echo.recap = jobs.recap_entry  # LOG-65: просьба рассказать о периоде голосом
    if echo is not None:  # п. 272: расшифрованный голос в режиме «Сразу» — отклик без ожидания проверки срока
        outbox.on_transcribed = echo.kick.set
    stale_jobs = jobs.interrupt() if jobs else []  # задачи прошлого процесса: блокировка снимается до web.start

    def folder() -> str:
        """«Перейти в папку дневника» (LOG-26 этап 5): папка «Vetka» на Диске человека; не подключён — пусто."""
        fid = shared.drive.folder(person.uid) if shared.drive is not None else None
        return gdrive.folder_url(fid) if fid else ""

    track = None  # LOG-26 этап 6: метрики мини-приложения
    if shared.metrics is not None:
        def track(kind: str) -> None:
            shared.metrics.track(person.uid, kind)
    def drive_ok() -> bool:
        """Есть ли куда выдавать доступ близким (LOG-38): Диск человека подключён."""
        return shared.drive is not None and shared.drive.connected(person.uid)

    heirs_track = None  # LOG-38: метрики адресов близких
    if shared.metrics is not None:
        def heirs_track(kind: str, **props) -> None:
            shared.metrics.track(person.uid, kind, **props)

    contact = heirs_mod.Contacts(shared.control, person.uid, tg=tg, persona=cfg.persona, drive_ok=drive_ok,
                                 tz=cfg.tz, track=heirs_track)
    bot.callbacks[dayfiles.PREFIX] = day_watch.on_answer  # LOG-46: ответ на вопрос о папке в корзине
    bot.callbacks["hc"] = contact.on_confirm  # LOG-38: «Подтвердить»/«Отменить» под списком адресов близких
    bot.callbacks["hr"] = contact.on_review  # LOG-38: «Всё верно» под полугодовой проверкой
    miniapp = MiniApp(cfg, db, tg, bot, status, advisor, hints, budget,
                      page_bytes=shared.page_bytes, jobs=jobs, folder_url=folder,
                      flags=FeatureFlags(shared.control, person.uid), track=track, contact=contact)
    async def erase_me() -> dict:  # LOG-26 этап 10: «Удалить мои данные» — стиратель процесса (ставит `main.run`)
        if shared.eraser is None:
            raise RuntimeError("no eraser")
        outcome, due, unsent = await shared.eraser.request(person.uid)
        return {"outcome": outcome, "date": shared.eraser.date(person.uid, due) if due else "", "unsent": unsent}

    miniapp.erase_me = erase_me
    # LOG-39: импорт старого дневника. Свой советчик на `ImportBudget`: пока `settings.import_paid` выключен, вызовы
    # моделей импорта не идут в лимит человека, но идут в общий потолок гостей (строки usage и себестоимость LOG-44
    # пишутся своим Recorder, трата — в guest_spend(uid=GONE_UID))
    import_advisor = None
    if advisor is not None:
        free_usage = Recorder(db, cfg.tz)
        free_usage.on_cost = usage.on_cost
        free_usage.on_provider = usage.on_provider
        import_advisor = Advisor(cfg, db, tg, idx, importer_mod.ImportBudget(budget, shared.control.import_paid,
                                                                              free_usage),
                                 ask_advisor, models=advisor.models)
    importer = importer_mod.Importer(cfg, db, tg, outbox, drive, import_advisor, shared.import_links,
                                     track=heirs_track, zip_links=shared.import_zip_links)
    bot.callbacks[importer_mod.PREFIX] = importer.on_answer
    bot.text_hooks.append(importer.on_text)
    bot.on_document = importer.on_document
    miniapp.importer = importer
    def refresh_profile() -> None:
        """LOG-47: страна, род или пояс, спрошенные позже онбординга, — в ящик сразу, без рестарта: пояс `cfg`
        (модули читают `cfg.tz` при каждом вызове) и персона модулей, которые запомнили её при сборке."""
        p = shared.control.profile(person.uid)
        zone = _zone(p.tz) if p is not None and p.tz else None
        if zone:
            cfg.tz_name = zone
        persona = Persona.from_profile(p)
        cfg.persona = persona
        for m in (advisor, echo, proactive, jobs, limit, contact):
            if m is not None and hasattr(m, "persona"):
                m.persona = persona
        if advisor is not None:
            advisor.build_instructions()

    newcomer = Newcomer(cfg, db, tg, shared.control, person.uid, drive_ok=drive_ok, budget=budget,
                        proactive=proactive, track=heirs_track, on_profile=refresh_profile)
    if proactive is not None:
        proactive.newcomer = newcomer
    bot.callbacks[NEWCOMER_PREFIX] = newcomer.on_answer  # LOG-47: пояс, страна, род кнопками
    bot.text_hooks.append(newcomer.on_text)  # LOG-47: страна текстом после «Другая»
    # LOG-26 этап 4: /sos — в каждом ящике, без модели и до записи (bot.BOX_COMMANDS); LOG-47: страна — из профиля на
    # момент команды, неизвестна — общие контакты и кнопки стран
    bot.commands["/sos"] = sos_command(cfg.persona, person.uid, shared.metrics, control=shared.control,
                                       newcomer=newcomer)
    bot.limit = limit
    limit.advisor = advisor  # LOG-52: общий ответ на накопленное, пока лимит был закончен
    bot.callbacks[limits_mod.LIMIT_PREFIX] = limit.on_ask
    # LOG-50: промокоды — общий объект `access.Desk` (без него — свой поверх `control.db`); ссылка и слово в чате
    codes = shared.access.promo if shared.access is not None else promo_mod.Promo(shared.control, shared.limits,
                                                                                    shared.metrics)
    bot.on_promo = access.promo_hook(codes, person.uid, on_ok=limit.back_soon)

    def apply_promo(code) -> tuple[bool, str]:
        res = codes.apply(person.uid, code, "app")
        go = not (res.ok and limit.back_soon())  # LOG-52: следом — общий ответ на накопленное
        return res.ok, access.promo_text(res, shared.limits, person.uid, go=go)

    miniapp.promo = apply_promo
    if proactive is not None:
        proactive.track = heirs_track  # LOG-58: виды сообщений, был ли ответ, «помогло», частота — без текстов
        bot.callbacks["pace"] = proactive.on_pace  # «Пока не пишите»; прежние кнопки частоты гаснут молча
        bot.callbacks[first21_mod.PREFIX] = proactive.on_evening  # LOG-89: «Не спрашивать» под вечерним вопросом
        bot.on_reaction = proactive.on_reaction  # 👍 под сообщением первой — ответ
        bot.callbacks[TIP_PREFIX] = proactive.on_tip  # LOG-58: «Помогло / Не помогло»
        bot.msg_callbacks[NOT_SO_PREFIX] = proactive.on_not_so  # LOG-58: «Не так» под письмом недели и выводом
        bot.msg_callbacks["story"] = proactive.other_question  # «Другой вопрос» под вопросом-историей
    if jobs is not None:
        bot.callbacks["letter"] = jobs.on_letter  # LOG-17: кнопки под черновиком письма близким

    # порядок циклов — как у прежних задач main.run
    loops = [outbox.loop_spec()] + [m.loop_spec() for m in (reminders, echo, proactive, portrait, lookback, facts) if m is not None]
    if proactive is not None:  # LOG-93: копилка поводов — новые записи и один раз накопленные
        loops.append(hooks_mod.Reader(advisor, budget, proactive.clock, prepare=proactive.prepare_hooks).loop_spec())
    loops.append(day_watch.loop_spec())  # LOG-46: обход файлов дней раз в сутки
    loops.append(importer.loop_spec())  # LOG-39: импорт старого дневника
    loops.append(newcomer.loop_spec())  # LOG-47: первые дни нового участника
    loops.append(limit.loop_spec())  # LOG-52: «лимит обновился» и общий ответ на накопленное
    return Box(uid=person.uid, role=person.role, cfg=cfg, db=db, bot=bot, outbox=outbox, miniapp=miniapp,
               budget=budget, search=idx, status=status, advisor=advisor, jobs=jobs, reminders=reminders, echo=echo,
               proactive=proactive, hints=hints, alerts=alerts, portrait=portrait, stale_jobs=stale_jobs,
               loops=loops, limit=limit, tg=tg, importer=importer, newcomer=newcomer)


def broadcast_client(shared: Shared) -> Scoped:
    """Клиент рассылки веб-админки (LOG-26 этапы 8 и 11): пишет только допущенным гостям из `control.db` — согласие
    текущей версии и пройденный онбординг (`Control.ready_guests`). Набор пересчитывается при каждой отправке:
    владелец, недопущенный, удалённый после предпросмотра или произвольный chat_id — `ForeignChat`, в сеть ничего."""
    return Scoped(shared.tg, lambda: set(shared.control.ready_guests()))


def sos_command(persona, uid: int, metrics=None, control: Control | None = None, newcomer=None):
    """Обработчик `/sos` ящика: контакты помощи страны человека, без модели; метрика `sos_open(via=box)`. LOG-47:
    страна — из профиля в момент команды (`control`); неизвестна — общие контакты и под ними выбор страны
    (`Newcomer.sos_tail`)."""
    async def handler(rest: str):
        if metrics is not None and persona.guest:
            metrics.track(uid, "sos_open", via="box")
        who = Persona.from_profile(control.profile(uid)) if control is not None and persona.guest else persona
        text = helplines.sos_text(who)
        tail = newcomer.sos_tail() if newcomer is not None else None
        return (text + "\n\n" + tail[0], tail[1]) if tail else text

    return handler


async def prepare_day(fleet: bots.Fleet, client) -> bool | None:
    """LOG-62, до опроса нового бота: его ли это токен (`bots.is_ours`) и список команд в меню «/». Чужой токен — бот
    выключается целиком: не опрашиваем и не пишем. Сбой списка команд опросу не мешает."""
    ok = await bots.is_ours(client, bots.DAY)
    if ok is False:
        fleet.disable(bots.DAY)
    if ok:
        try:
            await client.set_commands(list(_B["commands"]))
        except TelegramError as e:
            log.warning("bots: commands: %s", e)
    return ok


async def set_guest_menus(shared: Shared, boxes: list[Box]) -> int:
    """Кнопка меню мини-приложения допущенным гостям при старте (LOG-26 этап 6) и при снятии общего стопа в
    веб-админке (этап 8): идемпотентно, без сообщений.
    При общем стопе — никому. Сбой у одного гостя — в журнал только тип, остальные продолжают. → сколько кнопок поставлено."""
    if shared.control.stopped():
        return 0
    done = 0
    for b in boxes:
        try:
            await b.tg.set_chat_menu_button(b.uid, texts.MENU_BUTTON, miniapp_mod.menu_url(b.cfg))  # клиент ящика гостя
            done += 1
        except Exception as e:
            log.warning("menu guest: %s", type(e).__name__)
    return done


class Registry:
    """Ящики процесса: допущенные люди (LOG-40: особого ящика владельца нет). Ящик гостя открывается на старте (`build`, `admit_ready`) или в
    момент допуска (`admit`, этап 8); закрывается без рестарта только при стирании человека (`remove`, этап 10)."""

    def __init__(self, shared: Shared, build: Callable[[Person, Shared], Box] = build_box):
        self.shared = shared
        self._build = build
        self.by_uid: dict[int, Box] = {}
        self.poller: "Poller | None" = None  # этап 10: `remove` снимает воркер и очередь ящика; ставит `main.run`
        self.pollers: dict[str, "Poller"] = {}  # LOG-62: опросы включённых ботов по ключам `bots` — для админки

    def build(self) -> None:
        control = self.shared.control
        for person in control.people():
            if person.uid in self.by_uid or not control.admitted(person.uid):
                continue
            self._add(self._build(person, self.shared))

    def _add(self, box: Box) -> None:
        """Ящик в реестр и его циклы в диспетчер. Шаг цикла гостя идёт, только пока гость допущен (этап 8): после
        повторного включения общего стопа ящик остаётся в памяти до рестарта, но ничего не делает."""
        self.by_uid[box.uid] = box
        for spec in box.loops:  # этап 10: ключ uid — `Dispatcher.remove` снимет циклы этого ящика при стирании
            self.shared.dispatcher.add(box.label, self._guarded(box.uid, spec), key=box.uid)

    def _guarded(self, uid: int, spec: LoopSpec) -> LoopSpec:
        control, step = self.shared.control, spec.step

        async def guarded():
            if control.admitted(uid):
                return await step()
            return None

        return dataclasses.replace(spec, step=guarded)

    async def drive_returning(self, uid: int) -> bool | None:
        """`Box.drive_returning` человека; ящика нет — новый."""
        box = self.by_uid.get(uid)
        return None if box is None else await box.drive_returning()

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
        if person is None or not control.admitted(uid):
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
        стиратель). Ящика нет — False, ничего не меняется; повтор — False."""
        box = self.by_uid.get(uid) if type(uid) is int else None
        if box is None:
            return False
        del self.by_uid[uid]  # маршрут пуст сразу: новые апдейты идут в шлюз
        await self.shared.dispatcher.remove(uid)
        if self.poller is not None:
            await self.poller.drop(uid)
        backs = getattr(self.shared.limits, "backs", None)
        if isinstance(backs, dict) and backs.get(uid) is box.limit:
            del backs[uid]  # LOG-52: досрочный общий ответ стёртому человеку не уходит
        for holder in (box.bot, box.jobs, box.limit):
            for t in list(getattr(holder, "_tasks", None) or ()):
                t.cancel()
        await box.drain()
        box.db.close()
        log.info("box guest: closed")
        return True

    def boxes(self) -> list[Box]:
        return list(self.by_uid.values())

    def first_grounded(self, days: int = 7) -> tuple[int, int] | None:
        """LOG-93: сообщения первой за `days` дней: (с опорой на запись, без опоры) у всех вместе."""
        return reports.grounded([b.first_grounded(time.time() - days * 86400) for b in self.by_uid.values()])

    def spend_days(self, days: list[str]) -> list[tuple[str, float | None]]:
        """LOG-63, для «ИИ и лимитов» админки: траты всех открытых дневников вместе по дням `days`. Сведение и правило «меньше
        трёх» — здесь же (`reports.daily_spend`): админка получает готовые суммы и не видит, кто тратил."""
        return reports.daily_spend([b.spend_days() for b in self.by_uid.values()], days)

    def price_days(self, days: list[str]) -> list[tuple[str, float | None, float | None, float | None]]:
        """LOG-85, для «ИИ и лимитов» админки: (день, цена ответа, цена сообщения первой, доля входа из кэша) по всем открытым
        дневникам вместе. Правило «меньше трёх» — здесь же (`reports.daily_prices`)."""
        return reports.daily_prices([b.price_days() for b in self.by_uid.values()], days)

    def split_past(self) -> bool:
        """LOG-78, один раз при старте, до первых вызовов моделей: траты, записанные до учёта по поставщикам, делятся по
        строкам `usage` открытых дневников. Чего там нет (удалённые дневники), остаётся неразделённым."""
        control, zone = self.shared.control, self.shared.cfg.tz
        if control.get_state(money_mod.SPLIT_MARK) is not None:
            return False
        sums: dict[tuple[str, str], float] = {}
        for box in self.by_uid.values():
            for hour, model, usd in box.spend_hours():
                at = datetime.strptime(hour, "%Y-%m-%dT%H").replace(tzinfo=zone).astimezone(timezone.utc)
                key = (at.strftime("%Y-%m"), usage_mod.provider_of(model))
                sums[key] = sums.get(key, 0.0) + usd
        with _Tx(control.conn):
            for (month, provider), usd in sums.items():
                control.ai_add(month, "people", provider, usd)
            control.set_state(money_mod.SPLIT_MARK, 1)
        return True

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
    """`from.id` апдейта (сообщение, нажатие кнопки или реакция)."""
    for key in ("message", "edited_message", "callback_query"):
        obj = upd.get(key)
        if isinstance(obj, dict):
            uid = (obj.get("from") or {}).get("id")
            return uid if type(uid) is int else None
    reaction = upd.get("message_reaction")
    uid = (reaction.get("user") or {}).get("id") if isinstance(reaction, dict) else None
    return uid if type(uid) is int else None


def start_offset(control_value, mirror_value):
    """Offset при старте: больший из `control.db` и зеркала (`Poller(mirror=...)`). LOG-40: `main.run` зеркала не
    передаёт — прежнего `log.db` владельца код не открывает."""
    values = [v for v in (control_value, mirror_value) if type(v) is int]
    return max(values) if values else None


class Lanes:
    """Последовательные очереди: у каждого ящика своя, ещё три — шлюз, отзыв и команды админа. LOG-62: общие у опросов
    обоих ботов — человек, который пишет в два чата сразу, обрабатывается по одному сообщению, как и раньше. Запись
    очереди помнит свой опрос: отметка «обработано» и нижняя граница — у того бота, откуда пришёл апдейт."""

    def __init__(self):
        self.queues: dict[int, asyncio.Queue] = {}
        self.workers: dict[int, asyncio.Task] = {}
        self.current: dict[int, tuple["Poller", int]] = {}  # этап 10: ящик → апдейт в работе (`drop` снимает его)
        self.side: dict[str, tuple[asyncio.Queue, asyncio.Task]] = {}  # gate | feedback | desk
        self.users: set["Poller"] = set()  # опросы, которые сейчас идут: очереди закрывает последний

    def put(self, src: "Poller", box: Box, upd: dict) -> None:
        q = self.queues.get(box.uid)
        if q is None:
            q = self.queues[box.uid] = asyncio.Queue()
            self.workers[box.uid] = asyncio.create_task(self._worker(box, q), name=f"poll:{box.label}")
        q.put_nowait((src, upd))

    def put_side(self, src: "Poller", name: str, upd: dict) -> None:
        if name not in self.side:
            q: asyncio.Queue = asyncio.Queue()
            self.side[name] = (q, asyncio.create_task(self._side_worker(name, q), name=f"poll:{name}"))
        self.side[name][0].put_nowait((src, upd))

    async def _side_worker(self, name: str, q: asyncio.Queue) -> None:
        """Апдейты шлюза, ответы на отзыв (этап 12) или команды админа (LOG-40) строго по одному. `*_last_update` в
        `control.db` отсекает повтор после рестарта, как `tg_last_update` ящика."""
        while True:
            src, upd = await q.get()
            uid_, key = upd["update_id"], src.state_key(SIDE_KEYS[name])
            last = src.control.get_state(key)
            if not (isinstance(last, int) and uid_ <= last):
                await src.handle(upd, getattr(src, name).handle, name)
                # CancelledError (рестарт) сюда не доходит: апдейт не отмечен и придёт снова
                src.control.set_state(key, uid_)
            src.done(uid_)

    async def _worker(self, box: Box, q: asyncio.Queue) -> None:
        while True:
            src, upd = await q.get()
            uid_, key = upd["update_id"], src.state_key(LAST_UPDATE_KEY)
            self.current[box.uid] = (src, uid_)
            last = box.db.get(key)
            if not (isinstance(last, int) and uid_ <= last):
                await src.handle(upd, box.bot.handle_update, f"box {box.label}")
                # CancelledError (рестарт) сюда не доходит: апдейт не отмечен и придёт снова
                box.db.set(key, uid_)
            self.current.pop(box.uid, None)
            src.done(uid_)

    async def drop(self, uid: int) -> int:
        """Этап 10: ящик стирают — снять его воркер и очередь. Апдейты из очереди и тот, что был в работе, уходят из
        нижней границы своих опросов (иначе `tg_offset` встал бы для всех): человек попросил удалить данные, его ящику
        они уже не нужны. → сколько апдейтов снято; ящика нет — 0."""
        task = self.workers.pop(uid, None)
        q = self.queues.pop(uid, None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        gone = [self.current.pop(uid)] if uid in self.current else []
        while q is not None and not q.empty():
            src, upd = q.get_nowait()
            gone.append((src, upd["update_id"]))
        for src, i in gone:
            src.done(i)
        return len(gone)

    async def close(self) -> None:
        workers = list(self.workers.values()) + [t for _, t in self.side.values()]
        for t in workers:
            t.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        for d in (self.workers, self.queues, self.current, self.side):
            d.clear()


class Poller:
    """Long polling одного бота: апдейты по очередям ящиков, нижняя граница offset. LOG-62: у второго бота свой опрос
    (`key`) со своими offset и отметками (`bots.state_key`) и те же очереди людей (`lanes`)."""

    def __init__(self, tg, control: Control, route: Callable[[int], Box | None], mirror: Db | None = None,
                 gate=None, feedback=None, desk=None, boxes: Callable[[], list[Box]] | None = None,
                 key: str = bots.VOICE, lanes: Lanes | None = None,
                 ready: Callable[[], Awaitable[bool | None]] | None = None,
                 on_arrival: Callable[[int], Awaitable[None]] | None = None):
        self.tg = tg
        self.key = key
        self.lanes = lanes or Lanes()
        self.ready = ready  # LOG-62: проверка токена до опроса: True — опрашивать, False — чужой бот, None — повторить
        self.denied = False  # «Здоровье»: Telegram не принимает токен (отозван) или он от другого бота
        self.on_arrival = on_arrival  # LOG-62: человек впервые написал в этого бота
        self.boxes = boxes  # все ящики (`Registry.boxes`): сброс `tg_last_update` при перенумерации апдейтов Telegram
        self.gate = gate  # access.Gate: апдейты без ящика (LOG-26 этап 2); None — сброс, как на этапе 1
        self.feedback = feedback  # feedback.Feedback (этап 12): ответы на запрос отзыва — до ящика; None — нет
        self.desk = desk  # access.DeskChat (LOG-40): команды и кнопки админа — до всего остального; None — нет
        self.control = control
        self.route = route
        self.mirror = mirror  # необязательное зеркало tg_offset (LOG-40: `main.run` его не передаёт)
        self.offset = start_offset(control.get_state(self.state_key(OFFSET_KEY)), mirror.get(OFFSET_KEY) if mirror else None)
        self.pending: set[int] = set()  # в очереди или в работе
        self.seen: set[int] = set()  # известные id не ниже границы: не ставить второй раз
        self.max_seen: int | None = None
        self.dropped = 0
        self.progress = asyncio.Event()
        self._where: dict[int, str] = {}  # update_id в работе → очередь (для журнала о застрявшем апдейте)
        self._stuck: tuple[int, float, bool] | None = None  # нижняя граница, с какого момента, предупреждали ли
        self._up_at: float | None = None  # «Здоровье»: когда начался опрос и когда Telegram ответил последний раз
        self._ok_at: float | None = None

    @property
    def _queues(self) -> dict[int, asyncio.Queue]:
        return self.lanes.queues

    @property
    def _workers(self) -> dict[int, asyncio.Task]:
        return self.lanes.workers

    def state_key(self, base: str) -> str:
        return bots.state_key(base, self.key)

    def done(self, uid_: int) -> None:
        self.pending.discard(uid_)
        self.progress.set()

    async def handle(self, upd: dict, handler: Callable[[dict], Awaitable[None]], what: str) -> None:
        """Обработать апдейт от имени этого бота: ответы человеку уходят сюда же (`bots.speaking`), а чат отмечается
        последним. Сбой обработчика — в журнал только тип."""
        uid = update_sender(upd)
        chats = self.control.bot_chats(uid)
        with bots.speaking(uid, self.key, arrived=bool(chats) and self.key not in chats):
            try:
                await handler(upd)
            except Exception as e:
                log.error("%s: update: %s", what, type(e).__name__)
            if self.control.bot_touch(uid, self.key, self._at(upd)) and chats and self.on_arrival is not None:
                try:
                    await self.on_arrival(uid)
                except Exception as e:
                    log.warning("poll: arrival: %s", type(e).__name__)

    @staticmethod
    def _at(upd: dict) -> float:
        """Когда человек это сделал: у сообщения — его время, у нажатия кнопки времени нет."""
        at = (upd.get("message") or {}).get("date")
        return float(at) if type(at) is int else time.time()

    def liveness(self) -> dict:
        """Для «Здоровья» (`health.telegram`): секунд с начала опроса, с последнего ответа Telegram (None — ещё не
        было) и сколько ждёт самый старый необработанный апдейт."""
        now = time.monotonic()
        stuck = now - self._stuck[1] if self._stuck is not None and self._stuck[0] in self.pending else 0.0
        return {"up": None if self._up_at is None else now - self._up_at,
                "ok": None if self._ok_at is None else now - self._ok_at, "stuck": stuck}

    async def run(self, stop: asyncio.Event) -> None:
        self._up_at = time.monotonic()
        if not await self._is_ready(stop):
            return
        self.lanes.users.add(self)
        try:
            await self.tg.delete_webhook()
        except TelegramError as e:
            log.warning("deleteWebhook: %s", e)
        log.info("poll%s: started, offset %s", "" if self.key == bots.VOICE else f" {self.key}", self.offset)
        try:
            while not stop.is_set():
                try:
                    async with asyncio.timeout(POLL_DEADLINE):
                        updates = await self.tg.get_updates(self.offset)
                    self._ok_at = time.monotonic()
                    self.denied = False
                    self.progress.clear()
                    fresh = self.accept(updates)
                    self.commit()
                    self.watch()
                except TelegramError as e:
                    self.denied = e.code in (401, 404)
                    log.warning("%s getUpdates: %s", self.key, e)
                    await asyncio.sleep(ERROR_PAUSE)
                    continue
                except Exception as e:  # любой другой сбой не должен молча остановить опрос для всех
                    log.error("poll: %s", type(e).__name__)
                    await asyncio.sleep(ERROR_PAUSE)
                    continue
                if updates and not fresh:
                    try:
                        await asyncio.wait_for(self.progress.wait(), IDLE_WAIT)
                    except TimeoutError:
                        pass
        finally:
            await self.close()

    async def _is_ready(self, stop: asyncio.Event) -> bool:
        while self.ready is not None and not stop.is_set():
            ok = await self.ready()
            if ok is not None:
                self.denied = not ok
                return ok
            await asyncio.sleep(ERROR_PAUSE)
        return not stop.is_set()

    def accept(self, updates: list[dict]) -> int:
        """Разложить апдейты по очередям ящиков; → сколько новых."""
        fresh = 0
        for upd in updates:
            uid_ = upd.get("update_id")
            if type(uid_) is not int or uid_ in self.seen:
                continue
            if self.offset is not None and uid_ < self.offset:
                self.renumbered(uid_)
            fresh += 1
            self.seen.add(uid_)
            self.max_seen = uid_ if self.max_seen is None else max(self.max_seen, uid_)
            upd = bots.mark(self.key, upd)  # LOG-62: номера сообщений и файлов — с меткой бота
            if self.desk is not None and self.desk.claims(upd):  # LOG-40: команда админа — мимо шлюза и ящика
                self._aside("desk", uid_, upd)
                continue
            if self.feedback is not None and self.feedback.claims(upd):  # этап 12: ответ на отзыв — мимо ящика
                self._aside("feedback", uid_, upd)
                continue
            sender = update_sender(upd)
            box = self.route(sender) if sender is not None else None
            if self.gate is not None and (access.is_forget(upd) or access.is_drive_answer(upd)):
                box = None  # ответ «это ваш Диск?» — тоже шлюзу; этап 8: `/forget` гостя с ящиком стирает шлюз, а не пишет ящик в дневник
            if box is None and self.gate is not None and self.gate.accept(upd):  # незнакомец, гость без ящика
                self._aside("gate", uid_, upd)
                continue
            if box is None:  # группа, канал, правка — молча, как раньше
                self.dropped += 1
                log.info("update dropped: no box (%s total)", self.dropped)
                continue
            self.pending.add(uid_)
            self._where[uid_] = f"box {box.label}"
            self.lanes.put(self, box, upd)
        return fresh

    def _aside(self, name: str, uid_: int, upd: dict) -> None:
        self.pending.add(uid_)
        self._where[uid_] = name
        self.lanes.put_side(self, name, upd)

    def renumbered(self, uid_: int) -> None:
        """Telegram прислал апдейт ниже offset: подтверждённые он не отдаёт, значит, нумерация началась заново (после
        недели без апдейтов следующий id случайный — Bot API, `Update`). 14.12 старый offset из снимка оказался выше
        новых id, и `/start` пропускался молча. Offset, нижняя граница и отметки «последний обработанный» (шлюз, отзыв,
        команды админа, ящики) от прежней нумерации сбрасываются, иначе новые апдейты ниже них отбрасывались бы."""
        log.warning("poll: update %s below offset %s: Telegram renumbered updates, offset reset", uid_, self.offset)
        self.offset = None
        self.max_seen = None
        self.seen = {i for i in self.seen if i in self.pending}
        for key in SIDE_KEYS.values():
            self.control.set_state(self.state_key(key), None)
        for box in self.boxes() if self.boxes is not None else ():
            box.db.set(self.state_key(LAST_UPDATE_KEY), None)

    def watch(self) -> None:
        """Апдейт, который дольше `STUCK_WARN` держит нижнюю границу (и тем самым offset для всех), — в журнал: какая
        очередь и сколько секунд. Без этого зависший обработчик виден только как «бот молчит»."""
        self._where = {i: q for i, q in self._where.items() if i in self.pending}
        if not self.pending:
            self._stuck = None
            return
        low, now = min(self.pending), time.monotonic()
        if self._stuck is None or self._stuck[0] != low:
            self._stuck = (low, now, False)
        elif not self._stuck[2] and now - self._stuck[1] >= STUCK_WARN:
            self._stuck = (low, self._stuck[1], True)
            log.warning("poll: update %s waits %ds in %s", low, now - self._stuck[1], self._where.get(low, "?"))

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
        self.control.set_state(self.state_key(OFFSET_KEY), low)
        if self.mirror is not None:
            self.mirror.set(OFFSET_KEY, low)
        self.seen = {i for i in self.seen if i >= low}

    async def drop(self, uid: int) -> int:
        """Снять воркер и очередь ящика (`Lanes.drop`): апдейты обоих ботов."""
        return await self.lanes.drop(uid)

    async def close(self) -> None:
        """Опрос закончен. Общие очереди закрывает последний из опросов."""
        self.lanes.users.discard(self)
        if not self.lanes.users:
            await self.lanes.close()
