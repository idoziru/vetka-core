"""Один процесс: общий опрос Telegram, ящики людей, диспетчер фоновых циклов, HTTP (мини-приложение, Google Диск).

LOG-26 этап 1 («Ящики»): у каждого человека свой ящик (`box.py`) — копия `Config` с его id и свой `log.db` с полным
набором прежних модулей (бот, очередь на Диск, советчик и его реестр задач, напоминания о шаге, отклик, сообщения
первым — `proactive.py`, LOG-22 этап 2). Владелец — ящик №1 на прежнем `log-data/log.db`; только у него мост,
синхронизация, рубильник, удаление и файл портрета (LOG-17).
Общий `control.db` (`control.py`): люди, настройки, общий стоп (включён: ящик только у владельца) и `tg_offset`
(однократно перенесён из `log.db` владельца и зеркалится туда ради отката). LOG-26 этап 2: шлюз допуска
(`access.Gate`) принимает людей без ящика — список ников, заявка со словом-псевдонимом, согласие, онбординг; записи
гостей при общем стопе не принимаются. `access.Desk` — команды и кнопки допуска в ящике владельца. События метрик
LOG-33 — `metrics.Metrics` (ключ `METRICS_KEY` или `metrics.key`). LOG-26 этап 3: Google Диск гостей
(с этапа 5 и владельца, `/drive`; `gdrive.py`) — общие для процесса `gdrive.Tokens` (refresh-токены зашифрованы ключом `DRIVE_TOKEN_KEY` или
`drive.key`) и `gdrive.Connect` (маршруты `/google/start`, `/google/callback`); без `GOOGLE_CLIENT_ID`
и `GOOGLE_CLIENT_SECRET` кнопки подключения нет, маршруты отвечают 503. LOG-26 этап 5: MCP, OAuth для ChatGPT,
копия в ветку `backup`, WordPress, карта жизни, аудио-главы, озвучка, «В этот день» и эмбеддинги убраны; владелец
подключает тот же Диск командой `/drive`, архив переносит `python -m logbot.migrate`, ящик владельца пишет на Диск
только после `migrate switch` (`settings.owner_storage`).

Задачи процесса: `poll` (`box.Poller`: апдейты по очередям ящиков, у каждого ящика свой последовательный воркер,
плюс очередь шлюза допуска `poll:gate` и, с этапа 12, очередь ответов на отзыв `poll:feedback`),
`dispatcher` (`loops.Dispatcher`: циклы outbox, sync, switch, reminders, echo, proactive и portrait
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
`heirs_review`), keepalive токенов Диска (цикл `drive_keepalive`, при настроенном Google). При хранителе —
`heirs.Executor` с `Notify`, `heirs.Signal` и ссылка «Я на связи» (`heirs.Alive`, `/alive` основного приложения).

LOG-26 этап 11: закрытые тексты поведения — в `behavior/` вне ядра; `run` первым делом сверяет их с открытым
`behavior.lock` (`behavior.verify`), при расхождении бот не стартует.

Запуск: `python -m logbot.main` (systemd user-юнит `log-bot.service`).
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sqlite3
import time
from pathlib import Path

import aiohttp

from . import access, admin, behavior, erase, feedback, gdrive, heirs, mail, metrics
from . import transcribe as transcribe_mod
from . import box as box_mod
from . import limits as limits_mod
from . import claude_api, web
from .config import Config, load_config
from .control import Control
from .journal import Journal
from .loops import Dispatcher, UidLocks
from .miniapp import MiniAppRouter, fonts, guest_menu_url, menu_url, page
from .telegram import Addressed, Scoped, Telegram

log = logging.getLogger("logbot")
ADMIN_BIND = "127.0.0.1"  # LOG-26 этап 8: админка не слушает наружу при любом HOST

def backup_before_control(cfg: Config) -> Path | None:
    """Первый старт с `control.db` (LOG-26 этап 1): копия `log.db` через sqlite3 backup API (то же, что `.backup`)
    в `log-backups` рядом с `data_dir`. Только дополнительная страховка: основная копия до рестарта — шаг `== backup`
    в `remote-deploy.sh`, и сбой там валит выкладку. Этап 1 выкатывается двумя push (сначала скрипты выкладки, потом
    код), потому что bash читает тело скрипта до `git reset`; эта копия нужна, лишь если порядок нарушили.
    Сбой — ошибка в журнал, старт продолжается: остановка здесь дала бы crash loop бота, а не отказ выкладки."""
    if (cfg.data_dir / "control.db").exists() or not cfg.db_path.exists():
        return None
    dest = cfg.data_dir.parent / "log-backups" / f"log-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}-pre-control.db"
    try:
        dest.parent.mkdir(exist_ok=True)
        src, dst = sqlite3.connect(cfg.db_path), sqlite3.connect(dest)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        return dest
    except (OSError, sqlite3.Error) as e:
        log.error("pre-control backup: %s", type(e).__name__)
        dest.unlink(missing_ok=True)
        return None


async def run(cfg: Config) -> None:
    behavior.verify()  # LOG-26 этап 11: закрытые тексты совпадают с behavior.lock, иначе — BehaviorError до опроса
    cfg.media_dir.mkdir(parents=True, exist_ok=True)
    if await asyncio.to_thread(backup_before_control, cfg):
        log.info("pre-control backup done")
    control = Control(cfg.data_dir / "control.db")
    control.ensure_owner(cfg.owner_id)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    async with aiohttp.ClientSession() as session:
        tg = Telegram(session, cfg.telegram_token, cfg.telegram_api)
        # LOG-21: с обоими ключами советчик и темы — на Claude: один клиент на процесс (SDK грузится
        # только здесь); расшифровка — на OpenAI. Без ANTHROPIC_API_KEY всё как раньше.
        use_claude = bool(cfg.openai_key and cfg.anthropic_key)
        claude = claude_api.client(cfg.anthropic_key, cfg.anthropic_api) if use_claude else None
        if cfg.openai_key:
            log.info("advisor: provider %s", "claude" if use_claude else "openai")
        dispatcher = Dispatcher()
        metrics_key = await metrics.load_key(cfg)
        events = metrics.Metrics(control, metrics_key)
        # LOG-26 этапы 3 и 5: Диск гостей и владельца — токены и OAuth общие для процесса
        tokens, master = None, None
        if cfg.google_client_id and cfg.google_client_secret:
            try:
                master = await gdrive.load_key(cfg)
                tokens = gdrive.Tokens(cfg, session, control, master, events)
            except ValueError as e:
                log.error("drive: bad key: %s", type(e).__name__)
        drive = gdrive.Connect(cfg, session, control, tokens, events, master=master)
        log.info("drive: %s", "configured" if drive.configured else "not configured")
        # LOG-26 этап 2: шлюз допуска для людей без ящика и сторона владельца (команды, кнопки под заявкой)
        # LOG-26 этап 11: шлюз пишет через `Addressed` — адресат задаёт точка входа, сырого клиента у него нет
        gate = access.Gate(Addressed(tg, control.owner_uid), control, cfg.tz, events, drive=drive,
                           menu_url=guest_menu_url(cfg.public_base))  # этап 6: кнопка меню гостю при допуске
        limits = limits_mod.Limits(control)  # LOG-26 этап 4: лимит гостя $20 и общий потолок $100
        shared = box_mod.Shared(cfg=cfg, session=session, tg=tg, claude=claude, control=control,
                                dispatcher=dispatcher, page_bytes=await asyncio.to_thread(page),
                                access=access.Desk(gate, limits), drive=tokens, limits=limits, metrics=events)
        registry = box_mod.Registry(shared)
        registry.build()
        # LOG-26 этап 8: допуск на ходу — ящик гостя в момент done и на старте для готовых гостей без ящика
        gate.on_admit = registry.admit
        # LOG-26 этап 10: стиратель — просьба из шлюза и мини-приложения, стирание циклом диспетчера
        uid_locks = UidLocks()  # LOG-38: один набор замков на процесс — стирание и выдача доступа не параллельно
        eraser = gate.eraser = shared.eraser = erase.Eraser(gate, registry, data_dir=cfg.data_dir, locks=uid_locks)
        dispatcher.add("system", eraser.loop_spec())
        if registry.admit_ready():
            log.info("boxes: guests admitted on start")
        owner = registry.owner
        control.migrate_offset(owner.db)  # однократно: tg_offset из log.db владельца в control.db

        async def fb_transcribe(path: Path, on_usage) -> str:  # ключ и адрес читаются при вызове, как в ящиках
            return await transcribe_mod.transcribe(session, cfg.openai_key, path, cfg.openai_api, on_usage=on_usage)

        # LOG-26 этап 12: ответы на запрос отзыва — до ящика, своя очередь опроса; пишет через `Addressed`
        fb = feedback.Feedback(Addressed(tg, control.owner_uid), control, limits,
                               transcribe=fb_transcribe if cfg.openai_key else None,
                               record_usage=owner.budget.usage.record, metrics=events,
                               tmp_dir=cfg.data_dir / "feedback-tmp", owner_tz=cfg.tz)
        dispatcher.add("system", fb.loop_spec())
        poller = box_mod.Poller(tg, control, registry.route, mirror=owner.db, gate=gate, feedback=fb)
        registry.poller = poller  # этап 10: стирание снимает воркер и очередь ящика

        def miniapp_of(uid):
            box = registry.route(uid)
            return box.miniapp if box is not None else None

        # LOG-38: админы (№1 — владелец, почта из OWNER_EMAIL), журнал действий, письма Resend и уведомления
        control.admins_seed(control.owner_uid(), cfg.owner_email)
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
        if tokens is not None:  # refresh-токены Диска не простаивают: передача через годы найдёт их живыми
            dispatcher.add("system", gdrive.Keepalive(control, tokens).loop_spec())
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

        router = MiniAppRouter(miniapp_of, cfg.telegram_token, shared.page_bytes,
                               font_bytes=await asyncio.to_thread(fonts), erase=eraser)
        app = web.make_app(owner.health, router, drive=drive, alive=alive)
        runner = await web.start(app, cfg.host, cfg.port)
        log.info("started on %s:%s, bridge %s, boxes %s", cfg.host, cfg.port,
                 "set" if owner.bridge.configured else "not set", len(registry.boxes()))
        # LOG-26 этап 8: веб-админка — отдельное приложение только на 127.0.0.1 (наружу — Cloudflare Tunnel)
        admin_runner = None
        if cfg.admin_port:
            admin_app = admin.make_admin_app(registry, cfg.telegram_token, cfg.admin_host, await admin.load_key(cfg),
                                             keeper_configured=bool(cfg.keeper_url and cfg.keeper_signal_secret),
                                             notify=notify)
            admin_runner = await web.start(admin_app, ADMIN_BIND, cfg.admin_port)
            log.info("admin: started on %s:%s", ADMIN_BIND, cfg.admin_port)
        if owner.advisor is None:
            log.info("advisor, proactive and portrait off: no OPENAI_API_KEY")
        tasks = [asyncio.create_task(poller.run(stop), name="poll"),
                 asyncio.create_task(dispatcher.run(stop), name="dispatcher")]
        # LOG-26 этап 6: кнопка меню допущенным гостям — фоном, /health не ждёт Telegram; при общем стопе — никому
        tasks.append(asyncio.create_task(box_mod.set_guest_menus(shared, registry.boxes()), name="menu:guests"))
        for b in registry.boxes():
            if b.stale_jobs:  # заглушки «⏳» прерванных задач → «⚠️ Прервалось»; фоном, /health уже отвечает
                tasks.append(asyncio.create_task(b.jobs.recover(b.stale_jobs), name=f"jobs-recover:{b.label}"))
        await stop.wait()
        log.info("stopping")
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for b in registry.boxes():
            await b.drain()
        await runner.cleanup()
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
    if not cfg.telegram_token or not cfg.owner_id:
        raise SystemExit("Нужны TELEGRAM_BOT_TOKEN и OWNER_TELEGRAM_ID в окружении")
    asyncio.run(run(cfg))


if __name__ == "__main__":
    main()
