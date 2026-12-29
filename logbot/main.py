"""Один процесс: общий опрос Telegram, ящики людей, диспетчер фоновых циклов, HTTP (мини-приложение, Google Диск).

LOG-26 этап 1 («Ящики»): у каждого человека свой ящик (`box.py`) — копия `Config` с его id и свой `log.db` с полным
набором прежних модулей (бот, очередь на Диск, советчик и его реестр задач, напоминания о шаге, отклик, сообщения
первым — `proactive.py`, LOG-22 этап 2, файл портрета — LOG-17). LOG-40: владелец — обычный пользователь:
`OWNER_TELEGRAM_ID` и `OWNER_EMAIL` дают только роль админа №1 (`control.admins_seed`); ящик у него появляется, только
если он сам прошёл заявку, согласие, онбординг и Диск, как любой гость. Строки прежнего режима владельца в
`control.db` один раз стираются при старте (`control.drop_legacy_owner`); старые `log.db`, `media/` и `wp/` в корне
`data_dir` процесс не открывает и не удаляет.
Общий `control.db` (`control.py`): люди, настройки, общий стоп (включён: ящиков нет ни у кого) и `tg_offset`.
LOG-26 этап 2: шлюз допуска
(`access.Gate`) принимает людей без ящика — список ников, заявка со словом-псевдонимом, согласие, онбординг; записи
гостей при общем стопе не принимаются. `access.Desk` — команды и кнопки допуска; в Telegram их подаёт
`access.DeskChat` (своя очередь опроса, только действующим админам). События метрик
LOG-33 — `metrics.Metrics` (ключ `METRICS_KEY` или `metrics.key`). LOG-26 этап 3: Google Диск людей
(`gdrive.py`) — общие для процесса `gdrive.Tokens` (refresh-токены зашифрованы ключом `DRIVE_TOKEN_KEY` или
`drive.key`) и `gdrive.Connect` (маршруты `/google/start`, `/google/callback`); без `GOOGLE_CLIENT_ID`
и `GOOGLE_CLIENT_SECRET` кнопки подключения нет, маршруты отвечают 503. LOG-26 этап 5: MCP, OAuth для ChatGPT,
копия в ветку `backup`, WordPress, карта жизни, аудио-главы, озвучка, «В этот день» и эмбеддинги убраны. LOG-40: мост Apps Script, перенос архива (`migrate`), рубильник с группой
наследников и удаление записи убраны.

Задачи процесса: `poll` (`box.Poller`: апдейты по очередям ящиков, у каждого ящика свой последовательный воркер,
плюс очередь шлюза допуска `poll:gate` и, с этапа 12, очередь ответов на отзыв `poll:feedback`),
`dispatcher` (`loops.Dispatcher`: циклы outbox, reminders, echo, proactive и portrait
всех ящиков по их `loop_spec`), `jobs-recover` (заглушки задач, прерванных рестартом). Отдельных циклов автоподсказки
и «В этот день» нет (LOG-22 этап 2): их заменил планировщик. LOG-26 этап 6: `menu:guests` — кнопка меню
мини-приложения допущенным гостям при старте (`box.set_guest_menus`, при общем стопе — никому). LOG-26 этап 7: цикл
`heirs` в диспетчере (`heirs.Signal`: сигнал хранителю на Cloudflare раз в 3 часа и исполнение его действий —
предупреждения и передача дневника близким) — только при `KEEPER_URL` и `KEEPER_SIGNAL_SECRET`. LOG-26 этап 8:
допуск на ходу — `access.Gate.on_admit` = `box.Registry.admit` (ящик гостя в момент перехода онбординга в `done`),
на старте `Registry.admit_ready` открывает ящики готовых гостей без строки `people` (при общем стопе — никому);
общий стоп при старте не меняется. Веб-админка (`admin.py`) — второй HTTP-сервер того же процесса только на
`127.0.0.1:ADMIN_PORT` (8788; 0 — выключена), ключ сессии `ADMIN_SESSION_KEY` или `admin.key`. LOG-26 этап 10:
стиратель (`erase.Eraser`) — один на процесс: шлюз и мини-приложение ставят через него просьбу удалить данные, цикл
`erase` в диспетчере (метка `system`, всегда, и при общем стопе) через 7 дней закрывает ящик без рестарта
(`Registry.remove` с опросом `Registry.poller`), отзывает токен Диска, удаляет каталог ящика и строки `control.db`.
LOG-26 этап 12: запрос отзыва (`feedback.Feedback`) — ответы гостей опрос забирает до ящика в очередь `poll:feedback`,
расшифровка голоса — тем же `transcribe` за счёт пула гостей, строка `usage` — в `log.db` владельца; цикл `feedback`
(метка `system`, раз в час) соблюдает сроки хранения; временные файлы голоса — `data_dir/feedback-tmp`.

LOG-38 (передача близким по почте): засев админа №1 (`control.admins_seed`, почта `OWNER_EMAIL`), журнал действий
(`journal.Journal`, цикл `journal`), очередь писем Resend (`mail.Queue`, цикл `mail` — `heirs.Post`), уведомления
админам (`heirs.Notify` через `telegram.Scoped` по `control.admin_tg_ids`), полугодовая проверка адресов (цикл
`heirs_review`), keepalive токенов Диска (цикл `drive_keepalive`) и вопрос «это ваш Диск?» (`drive_ask`), оба при настроенном Google. При хранителе —
`heirs.Executor` с `Notify`, `heirs.Signal` и ссылка «Я на связи» (`heirs.Alive`, `/alive` основного приложения).

LOG-41: вход в админку — через Google (`oidc.GoogleLogin` на общей aiohttp-сессии, клиент OAuth Диска). `OWNER_EMAIL`
главнее почты админа №1 в `control.db`: отличается — засев её заменяет и пишет в журнал `vetka admin_email admin:N`
(так восстанавливается вход при потере доступа к прежнему Google).

LOG-60: задача `health-alert` (`health_alert.HealthAlert`) — при устойчивом «Сломано» в «Здоровье» сообщение и письмо
админу №1, потом одно о восстановлении; только вместе с админкой (`ADMIN_PORT`).

LOG-26 этап 11: закрытые тексты поведения — в `behavior/` вне ядра; `run` первым делом сверяет их с открытым
`behavior.lock` (`behavior.verify`), при расхождении бот не стартует.

LOG-62: ботов может быть два (`bots.py`): `TELEGRAM_BOT_TOKEN` — прежний, `TELEGRAM_BOT_TOKEN_DAY` — новый. У каждого
свой опрос, база и логика общие; пишет людям `bots.Fleet`. Отказ одного опроса второй не останавливает.

LOG-76: задача `selftest` (`release.Release`, `selftest.Runner`) — самопроверка после запуска и раз в сутки, сообщение
админу №1, маршрут `/selftest`; только на защищённой машине (`cfg.selftest`). Данные людей проверка не открывает: у неё
своя база и свои ящики в `<data_dir>/selftest`.

LOG-74: при старте — разовый засев генератора ссылок (`links.Links.seed`, план `LINK_SEED` из behavior/admin.json):
источники-сайты и размещения их кнопок; создание — в журнал админки от `vetka`.
LOG-78: там же — засев строк «Всех трат» и деление прошлых трат на ИИ по поставщикам; счёт Google читает цикл `cloud_costs`.

Запуск: `python -m logbot.main` (на защищённой машине его запускает `logbot.boot`).
"""

from __future__ import annotations

import asyncio
import functools
import logging
import signal
import time
from pathlib import Path

import aiohttp

from . import access, admin, behavior, bots, copies, erase, feedback, gdrive, health_alert, heirs, importer, mail, metrics
from . import oidc, release, selftest
from . import asr as asr_mod, transcribe as transcribe_mod
from . import box as box_mod
from . import links as links_mod
from . import limits as limits_mod
from . import money as money_mod
from . import claude_api, web
from .config import Config, load_config
from .control import Control
from .journal import Journal
from .loops import Dispatcher, UidLocks
from .miniapp import MiniAppRouter, fonts, guest_menu_url, menu_url, page
from .telegram import Addressed, Scoped, Telegram

log = logging.getLogger("logbot")
ADMIN_BIND = "127.0.0.1"  # LOG-26 этап 8: админка не слушает наружу при любом HOST

async def run(cfg: Config) -> None:
    behavior.verify()  # LOG-26 этап 11: закрытые тексты совпадают с behavior.lock, иначе — BehaviorError до опроса
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    control = Control(cfg.data_dir / "control.db")
    # LOG-40: OWNER_TELEGRAM_ID и OWNER_EMAIL — только роль админа №1; пользователем он становится обычным путём
    seeded = control.admins_seed(cfg.owner_id, cfg.owner_email)
    if seeded is not None:  # LOG-41: OWNER_EMAIL сменил почту входа админа №1 — запись в журнал, без адреса
        Journal(control.conn).append("vetka", "admin_email", f"admin:{seeded}")
        log.info("admin: owner email updated from OWNER_EMAIL")
    if control.drop_legacy_owner():  # разовая уборка строк прежнего режима владельца; файлы в data_dir не трогает
        log.info("control: legacy owner rows removed")
    # LOG-74: разовый засев генератора ссылок — источники-сайты и их кнопки (метка в state, повтор — 0)
    made = links_mod.Links(control, Journal(control.conn)).seed(behavior.data("admin.json")["LINK_SEED"])
    if made:
        log.info("links: seeded %s site buttons", made)
    money = money_mod.Money(control, Journal(control.conn))  # LOG-78: строки «Денег» — Resend и Cloudflare, один раз
    money.seed(behavior.data("admin.json")["MONEY"]["SEED"])
    # LOG-52: разовый перевод на личные периоды — якорь «день выкладки» всем, коды и прибавки админа в периоды
    # (метка в state, повтор — None); без uid в журнале
    now = time.time()
    moved = control.migrate_cycles(now, limits_mod.month(now), limits_mod.CONVERSATION_USD)
    if moved is not None:
        log.info("control: cycles migrated: %s people, %s codes, %s promo draws, %s extras",
                 moved["people"], moved["codes"], moved["draws"], moved["extras"])
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    async with aiohttp.ClientSession() as session:
        # LOG-62: клиент на каждого включённого бота; остальной код пишет через `Fleet`, он выбирает одного из них
        clients = {key: Telegram(session, token, cfg.telegram_api) for key, token in cfg.bot_tokens.items()}
        bots.set_main(bots.pick_main(clients))
        seeded_chats = control.bot_seed(bots.VOICE)  # до LOG-62 бот был один: знакомые люди — в нём
        if seeded_chats:
            log.info("bots: %s people known in %s", seeded_chats, bots.VOICE)
        log.info("bots: %s", ", ".join(clients))
        tg = bots.Fleet(clients, control.bot_chats)
        # LOG-21: с обоими ключами советчик и темы — на Claude: один клиент на процесс (SDK грузится
        # только здесь); расшифровка — на OpenAI. Без ANTHROPIC_API_KEY всё как раньше.
        use_claude = bool(cfg.openai_key and cfg.anthropic_key)
        claude = claude_api.client(cfg.anthropic_key, cfg.anthropic_api) if use_claude else None
        if cfg.openai_key:
            log.info("advisor: provider %s", "claude" if use_claude else "openai")
        dispatcher = Dispatcher()
        metrics_key = await metrics.load_key(cfg)
        events = metrics.Metrics(control, metrics_key)
        # LOG-26 этапы 3 и 5: Диск людей — токены и OAuth общие для процесса
        tokens, master = None, None
        if cfg.google_client_id and cfg.google_client_secret:
            try:
                master = await gdrive.load_key(cfg)
                tokens = gdrive.Tokens(cfg, session, control, master, events)
            except ValueError as e:
                log.error("drive: bad key: %s", type(e).__name__)
        drive = gdrive.Connect(cfg, session, control, tokens, events, master=master)
        log.info("drive: %s", "configured" if drive.configured else "not configured")
        # LOG-26 этап 2: шлюз допуска для людей без ящика и сторона админа (команды, кнопки под заявкой)
        # LOG-26 этап 11: шлюз пишет через `Addressed` — адресат задаёт точка входа, сырого клиента у него нет
        gate = access.Gate(Addressed(tg, control.owner_uid), control, cfg.tz, events, drive=drive,
                           menu_url=guest_menu_url(cfg.public_base))  # этап 6: кнопка меню гостю при допуске
        # LOG-51: ответы vetka, скрытый $-потолок и порог предупреждения; LOG-52 — личный период в поясе человека
        limits = limits_mod.Limits(control, tz=cfg.tz)
        # LOG-39: импорт старого дневника с Диска — страница Google Picker при PICKER_API_KEY и ключах Google
        import_links = None
        if master is not None and cfg.picker_api_key and importer.app_id(cfg.google_client_id):
            import_links = importer.Links(master, cfg.public_base)
        log.info("import from drive: %s", "on" if import_links is not None else "off")
        # LOG-48: импорт папки архивом на странице — при ключах Google (мастер-ключ Диска), Picker не нужен
        import_zip_links = importer.Links.for_zip(master, cfg.public_base) if master is not None else None
        log.info("import archive: %s", "on" if import_zip_links is not None else "off")
        shared = box_mod.Shared(cfg=cfg, session=session, tg=tg, claude=claude, control=control,
                                dispatcher=dispatcher, page_bytes=await asyncio.to_thread(page),
                                access=access.Desk(gate, limits), drive=tokens, limits=limits, metrics=events,
                                import_links=import_links, import_zip_links=import_zip_links)
        shared.copies = copies.from_env(session)  # «Здоровье»: последняя резервная копия, только чтение бакета
        if shared.copies is not None:
            dispatcher.add("system", shared.copies.loop_spec())
            dispatcher.add("system", money_mod.CloudFeed(shared.copies.store, money).loop_spec())  # LOG-78: счёт Google
        registry = box_mod.Registry(shared)
        registry.build()
        if registry.split_past():
            log.info("money: past AI spend split by provider")
        # LOG-26 этап 8: допуск на ходу — ящик гостя в момент done и на старте для готовых гостей без ящика
        gate.on_admit = registry.admit
        gate.drive_returning = registry.drive_returning  # LOG-90: после переподключения Диска — без стартовых вопросов
        # LOG-26 этап 10: стиратель — просьба из шлюза и мини-приложения, стирание циклом диспетчера
        uid_locks = UidLocks()  # LOG-38: один набор замков на процесс — стирание и выдача доступа не параллельно
        eraser = gate.eraser = shared.eraser = erase.Eraser(gate, registry, data_dir=cfg.data_dir, locks=uid_locks)
        dispatcher.add("system", eraser.loop_spec())
        if registry.admit_ready():
            log.info("boxes: guests admitted on start")

        async def fb_transcribe(path: Path, on_usage) -> str:  # ключ и адрес читаются при вызове, как в ящиках
            async def local() -> str:
                text = await shared.asr.local(path)
                on_usage(asr_mod.FREE)  # $0; запасная ниже перепишет своим
                return text

            return await shared.asr.pick(local, lambda: transcribe_mod.transcribe(
                session, cfg.openai_key, path, cfg.openai_api, on_usage=on_usage))

        # LOG-26 этап 12: ответы на запрос отзыва — до ящика, своя очередь опроса; пишет через `Addressed`
        fb = feedback.Feedback(Addressed(tg, control.owner_uid), control, limits,
                               transcribe=fb_transcribe if cfg.openai_key else None,
                               metrics=events,
                               tmp_dir=cfg.data_dir / "feedback-tmp", owner_tz=cfg.tz)
        dispatcher.add("system", fb.loop_spec())

        async def arrival(uid: int) -> None:  # LOG-62: знакомый человек открыл второго бота — кнопка «Меню» и там
            box = registry.route(uid)
            if box is not None:
                await box_mod.set_guest_menus(shared, [box])

        desk, lanes = access.DeskChat(shared.access), box_mod.Lanes()  # LOG-40: команды админа — мимо ящиков
        for key, client in clients.items():  # LOG-62: опрос у каждого бота свой, очереди людей общие
            ready = functools.partial(box_mod.prepare_day, tg, client) if key == bots.DAY else None
            registry.pollers[key] = box_mod.Poller(
                client, control, registry.route, gate=gate, feedback=fb, desk=desk,
                boxes=registry.boxes,  # 14.12: сброс отметок ящиков при перенумерации апдейтов
                key=key, lanes=lanes, ready=ready, on_arrival=arrival)
        registry.poller = next(iter(registry.pollers.values()))  # этап 10: стирание снимает общую очередь ящика
        await eraser.reset_owner(cfg.owner_guest_reset)  # LOG-47: сброс админа по метке из настроек машины

        def miniapp_of(uid):
            box = registry.route(uid)
            return box.miniapp if box is not None else None

        # LOG-38: админы (№1 — из OWNER_TELEGRAM_ID и OWNER_EMAIL), журнал действий, письма Resend и уведомления
        admins = control.admins()
        if admins and not admins[0]["email"]:
            log.info("admins: owner email missing")
        journal = Journal(control.conn)
        dispatcher.add("system", journal.loop_spec())
        notify = heirs.Notify(control, Scoped(tg, control.admin_tg_ids), None, journal, metrics_key)
        queue = mail.Queue(control, mail.Mailer(session, cfg.resend_api_key, cfg.mail_from, cfg.resend_api_url),
                           on_failed=notify.mail_failed)
        notify.queue = queue
        log.info("mail: %s", "configured" if queue.configured else "not configured")
        dispatcher.add("system", heirs.Post(control, queue, notify).loop_spec())
        dispatcher.add("system", heirs.Review(control, registry.route, lambda b: menu_url(b.cfg)).loop_spec())
        dispatcher.add("system", limits_mod.Outliers(limits, notify).loop_spec())  # LOG-45: расход безлимита
        dispatcher.add("system", limits_mod.PoolWatch(limits, notify).loop_spec())  # LOG-51: порог трат для всех
        if tokens is not None:  # refresh-токены Диска не простаивают: передача через годы найдёт их живыми
            dispatcher.add("system", gdrive.Keepalive(control, tokens).loop_spec())
            dispatcher.add("system", drive.loop_spec())  # вопрос «это ваш Диск?»: напоминание, срок, рестарт
        # LOG-26 этап 7: сигнал хранителю и передача близким — только при KEEPER_URL и KEEPER_SIGNAL_SECRET
        alive = None
        if cfg.keeper_url and cfg.keeper_signal_secret:
            executor = heirs.Executor(cfg, control, Addressed(tg, lambda: None), registry.route, notify,
                                      tokens=tokens, session=session, metrics=events, locks=uid_locks)
            eraser.heirs = executor  # стирание отзывает выданное близким без писем
            keeper_signal = heirs.Signal(cfg, control, registry.route, executor, metrics_key, session=session)
            dispatcher.add("keeper", keeper_signal.loop_spec())
            alive = heirs.Alive(control, registry.route, signal=keeper_signal.step)
        log.info("keeper: %s", "configured" if cfg.keeper_url and cfg.keeper_signal_secret else "not configured")

        router = MiniAppRouter(miniapp_of, cfg.bot_tokens, shared.page_bytes,
                               font_bytes=await asyncio.to_thread(fonts), erase=eraser,
                               seen=lambda uid, key: control.bot_seen(uid, key, time.time()))
        def health() -> dict:  # LOG-40: процесс, а не ящик владельца — очередь Диска всех ящиков
            return {"ok": True, "queue": sum(b.db.queue_len() for b in registry.boxes())}

        # LOG-76: самопроверка придуманным человеком после запуска и раз в сутки; владельцу — одно сообщение на запуск
        rel = None
        if cfg.selftest and cfg.telegram_poll:
            rel = release.Release(control, selftest.Runner(cfg, session, claude, clients, registry.pollers,
                                                           money_mod.ai_sink(limits, "self")),
                                  Scoped(tg, lambda: {control.owner_uid()}), await asyncio.to_thread(release.code_version))
        else:
            await asyncio.to_thread(selftest.wipe, cfg.data_dir)
        app = web.make_app(health, router, drive=drive, alive=alive, selftest=rel.public if rel is not None else None)
        def importer_of(uid: int):
            box = registry.route(uid)
            return box.importer if box is not None else None

        if import_links is not None:  # LOG-39: страница выбора файлов и приём списка — /import/pick
            importer.Pages(cfg, import_links, importer_of).add_routes(app)
        if import_zip_links is not None:  # LOG-48: страница архива и приём zip — /import/zip
            importer.ZipPages(cfg, import_zip_links, importer_of).add_routes(app)
        runner = await web.start(app, cfg.host, cfg.port)
        log.info("started on %s:%s, boxes %s", cfg.host, cfg.port, len(registry.boxes()))
        # LOG-26 этап 8: веб-админка — отдельное приложение только на 127.0.0.1 (наружу — Cloudflare Tunnel)
        admin_runner = alert = None
        if cfg.admin_port:
            google = oidc.GoogleLogin(cfg, oidc.session_fetch(session))  # LOG-41: вход в админку через Google
            panel = admin.Admin(registry, cfg.admin_host, await admin.load_key(cfg), google,
                                keeper_configured=bool(cfg.keeper_url and cfg.keeper_signal_secret), notify=notify)
            admin_runner = await web.start(panel.app(), ADMIN_BIND, cfg.admin_port)
            # LOG-60: «Здоровье» покраснело — админу №1 в Telegram и на почту
            alert = health_alert.HealthAlert(control, panel.health_items, Scoped(tg, lambda: {control.owner_uid()}),
                                             queue, f"https://{cfg.admin_host}{admin.HEALTH_PATH}")
            log.info("admin: started on %s:%s", ADMIN_BIND, cfg.admin_port)
        if not cfg.openai_key:
            log.info("advisor, proactive and portrait off: no OPENAI_API_KEY")
        tasks = [asyncio.create_task(dispatcher.run(stop), name="dispatcher")]
        if alert is not None:
            tasks.append(asyncio.create_task(alert.run(stop), name="health-alert"))
        if cfg.telegram_poll:
            for key, poller in registry.pollers.items():
                tasks.append(asyncio.create_task(poller.run(stop), name=f"poll:{key}"))
        else:  # TELEGRAM_POLL=0: бот удалён в BotFather до переезда — без цикла ошибок getUpdates; админка работает
            log.info("poll: off (TELEGRAM_POLL=0)")
        if rel is not None:
            tasks.append(asyncio.create_task(rel.run(), name="selftest"))
        # LOG-26 этап 6: кнопка меню допущенным гостям — фоном, /health не ждёт Telegram; при общем стопе — никому
        tasks.append(asyncio.create_task(box_mod.set_guest_menus(shared, registry.boxes()), name="menu:guests"))
        for b in registry.boxes():
            if b.stale_jobs:  # заглушки «⏳» прерванных задач → «⚠️ Прервалось»; фоном, /health уже отвечает
                tasks.append(asyncio.create_task(b.jobs.recover(b.stale_jobs), name=f"jobs-recover:{b.label}"))
        await stop.wait()
        log.info("stopping")
        if rel is not None:
            rel.stopped()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for b in registry.boxes():
            await b.drain()
        await runner.cleanup()
        await drive.close()
        if admin_runner is not None:
            await admin_runner.cleanup()
        if claude is not None:
            await claude.close()
    registry.close()
    control.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    cfg = load_config()
    if not cfg.bot_tokens or not cfg.owner_id:
        raise SystemExit("Нужны TELEGRAM_BOT_TOKEN и OWNER_TELEGRAM_ID в окружении")
    asyncio.run(run(cfg))


if __name__ == "__main__":
    main()
