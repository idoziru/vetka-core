"""LOG-26 этап 1: диспетчер фоновых циклов и ящики людей (сборка, прежний log.db владельца, гость без функций
владельца, зеркало tg_offset, циклы без задвоения)."""

import asyncio
import logging

import pytest

from logbot import box as box_mod
from logbot import texts
from logbot.loops import Dispatcher, Kick, LoopSpec, run_loop
from fakes import run


# --- диспетчер ------------------------------------------------------------------------------

def test_dispatcher_first_delay_and_interval():
    """Шаг ждёт `first_delay`, дальше — интервал; два цикла не мешают друг другу."""
    async def go():
        times = {"a": [], "b": []}
        loop = asyncio.get_running_loop()
        t0 = loop.time()

        def stepper(name):
            async def step():
                times[name].append(loop.time() - t0)
            return step

        d, stop = Dispatcher(), asyncio.Event()
        d.add("owner", LoopSpec("a", stepper("a"), 0.1))
        d.add("owner", LoopSpec("b", stepper("b"), 10, first_delay=0.15))
        task = asyncio.create_task(d.run(stop))
        await asyncio.sleep(0.38)
        stop.set()
        await asyncio.wait_for(task, 2)
        return times

    times = run(go())
    assert 3 <= len(times["a"]) <= 5 and times["a"][0] < 0.05
    assert len(times["b"]) == 1 and 0.14 <= times["b"][0] < 0.3


def test_dispatcher_no_overlap_and_neighbours_not_delayed():
    """Длинный шаг не запускается второй раз, пока идёт, и не держит соседний цикл."""
    async def go():
        running, max_running, fast = 0, 0, 0
        gate = asyncio.Event()

        async def slow():
            nonlocal running, max_running
            running += 1
            max_running = max(max_running, running)
            await gate.wait()
            running -= 1

        async def quick():
            nonlocal fast
            fast += 1

        d, stop = Dispatcher(), asyncio.Event()
        d.add("guest", LoopSpec("slow", slow, 0.01))
        d.add("owner", LoopSpec("fast", quick, 0.02))
        task = asyncio.create_task(d.run(stop))
        await asyncio.sleep(0.2)
        gate.set()
        await asyncio.sleep(0.05)
        stop.set()
        await asyncio.wait_for(task, 2)
        return max_running, fast

    max_running, fast = run(go())
    assert max_running == 1 and fast >= 5


def test_dispatcher_exception_isolated(caplog):
    """Исключение шага одного ящика — строка журнала без id, остальные циклы и сам цикл живут."""
    async def go():
        n = {"bad": 0, "good": 0}

        async def bad():
            n["bad"] += 1
            raise RuntimeError("секрет 222 и текст")

        async def good():
            n["good"] += 1

        d, stop = Dispatcher(), asyncio.Event()
        d.add("guest", LoopSpec("echo", bad, 0.02))
        d.add("owner", LoopSpec("echo", good, 0.02))
        task = asyncio.create_task(d.run(stop))
        await asyncio.sleep(0.15)
        stop.set()
        await asyncio.wait_for(task, 2)
        return n

    with caplog.at_level(logging.ERROR, logger="logbot.loops"):
        n = run(go())
    assert n["bad"] >= 3 and n["good"] >= 3
    msgs = [r.getMessage() for r in caplog.records]
    assert "box guest: echo: RuntimeError" in msgs
    assert not any("секрет" in m or "222" in m for m in msgs)


def test_dispatcher_kick_wakes_immediately():
    """`Kick.set()` запускает цикл сразу, без ожидания интервала; во время шага — сразу после него."""
    async def go():
        loop = asyncio.get_running_loop()
        kick = Kick()
        stamps = []
        gate = asyncio.Event()
        gate.set()

        async def step():
            stamps.append(loop.time())
            await gate.wait()

        d, stop = Dispatcher(), asyncio.Event()
        d.add("owner", LoopSpec("outbox", step, 60, kick=kick))
        task = asyncio.create_task(d.run(stop))
        await asyncio.sleep(0.05)
        assert len(stamps) == 1  # первый шаг сразу, дальше интервал 60 с
        t = loop.time()
        kick.set()
        await asyncio.sleep(0.02)
        assert len(stamps) == 2 and stamps[1] - t < 0.02
        gate.clear()
        kick.set()  # третий шаг висит на gate
        await asyncio.sleep(0.02)
        kick.set()  # во время шага: следующий — сразу после него
        gate.set()
        await asyncio.sleep(0.03)
        stop.set()
        await asyncio.wait_for(task, 2)
        return len(stamps)

    assert run(go()) == 4


def test_dispatcher_stop_cancels_running_steps():
    async def go():
        cancelled = asyncio.Event()

        async def hang():
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        d, stop = Dispatcher(), asyncio.Event()
        d.add("owner", LoopSpec("sync", hang, 300))
        task = asyncio.create_task(d.run(stop))
        await asyncio.sleep(0.02)
        stop.set()
        await asyncio.wait_for(task, 2)
        return cancelled.is_set()

    assert run(go())


def test_dispatcher_cancelled_from_outside():
    """main отменяет задачу диспетчера: идущие шаги тоже отменяются, исключение не наружу кроме CancelledError."""
    async def go():
        d, stop = Dispatcher(), asyncio.Event()
        d.add("owner", LoopSpec("sync", lambda: asyncio.sleep(3600), 300))
        task = asyncio.create_task(d.run(stop))
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return [t for t in asyncio.all_tasks() if t.get_name() == "owner:sync"]

    assert run(go()) == []


def test_run_loop_keeps_old_behaviour(caplog):
    """`run(stop)` модулей: первая задержка, ошибка шага — прежняя метка журнала, kick будит цикл."""
    async def go():
        n = 0
        kick = Kick()

        async def step():
            nonlocal n
            n += 1
            if n == 1:
                raise ValueError

        stop = asyncio.Event()
        task = asyncio.create_task(run_loop(LoopSpec("outbox", step, 60, kick=kick, label="outbox step"), stop))
        await asyncio.sleep(0.02)
        kick.set()
        await asyncio.sleep(0.02)
        stop.set()
        kick.set()
        await asyncio.wait_for(task, 2)
        return n

    with caplog.at_level(logging.ERROR, logger="logbot.loops"):
        assert run(go()) >= 2
    assert "outbox step: ValueError" in [r.getMessage() for r in caplog.records]


# --- ящики ----------------------------------------------------------------------------------

def test_owner_box_uses_old_db(cfg, tg, monkeypatch):
    """Ящик владельца — тот же `data_dir/log.db` и `media/`, без новых таблиц: схема log.db не меняется."""
    from logbot.db import Db
    from fakes import Boxes

    db = Db(cfg.db_path)
    db.add_entry(day="2026-12-08", time="09:14", text="старая запись", created=1.0)
    db.set("tg_offset", 77)
    tables = sorted(tuple(r) for r in db.q("SELECT type, name, sql FROM sqlite_master ORDER BY name"))
    db.close()
    b = Boxes(cfg, tg, monkeypatch)
    try:
        own = b.owner
        assert own.cfg is cfg and own.cfg.db_path == cfg.db_path and own.cfg.media_dir == cfg.media_dir
        assert own.db.one("SELECT text FROM entries")["text"] == "старая запись"
        assert sorted(tuple(r) for r in own.db.q("SELECT type, name, sql FROM sqlite_master ORDER BY name")) == tables
        assert not (cfg.data_dir / "control.db").samefile(cfg.db_path)
    finally:
        b.close()


def test_guest_box_has_no_owner_features(two_boxes, cfg):
    own, guest = two_boxes.owner, two_boxes.guest
    rel = guest.cfg.data_dir.relative_to(cfg.data_dir).as_posix()
    assert rel == two_boxes.control.person(222).box_dir and rel.startswith("users/")
    assert guest.cfg.db_path.is_file() and guest.cfg.media_dir.is_dir()
    assert guest.cfg.owner_id == 222 and own.cfg.owner_id == 111
    # адреса и секреты функций владельца у гостя пустые
    assert (guest.cfg.bridge_url, guest.cfg.bridge_secret, guest.cfg.heirs_chat_id,
            guest.cfg.drive_folder_url) == ("", "", None, "")
    for name in ("sync", "switch", "heirs", "deleter", "portrait", "bridge", "alerts"):
        assert getattr(guest, name) is None, name
    assert not guest.outbox.bridge.configured
    assert {"heirs", "delete"}.isdisjoint(guest.bot.callbacks) and guest.bot.text_hooks == []
    assert {"heirs", "delete"} <= set(own.bot.callbacks) and own.bot.text_hooks
    assert "oauth" not in own.bot.callbacks  # LOG-26 этап 5: OAuth для ChatGPT убран
    for name in ("advisor", "jobs", "echo", "proactive", "reminders"):
        assert getattr(guest, name) is not None, name
    # LOG-26 этапы 4–5: «В этот день», озвучки и автоподсказок тем нет ни у кого
    assert guest.hints is None and own.hints is None
    for name in ("onthisday", "mcp", "oauth", "lifemap"):
        assert not hasattr(own, name) and not hasattr(guest, name), name
    # свои экземпляры: ничего общего, кроме сетевого клиента Telegram под разными ограничителями (этап 11)
    for name in ("db", "bot", "outbox", "budget", "search", "jobs", "echo", "proactive", "miniapp", "advisor"):
        assert getattr(guest, name) is not getattr(own, name), name
    assert guest.jobs.lock is not own.jobs.lock and guest.bot.callbacks is not own.bot.callbacks
    assert guest.bot.tg is guest.tg and own.bot.tg is own.tg and guest.tg is not own.tg
    assert guest.tg._tg is own.tg._tg
    # у гостя нет задачи инструкции на Диск и строки рубильника в статусе
    assert guest.db.queue_len() == 0 and guest.status()["days"] == "—"
    assert guest.db.get("last_contact") is None


def test_loops_registered_once_per_box(two_boxes):
    names = two_boxes.dispatcher.names()
    assert len(names) == len(set(names))
    owner = {n for lbl, n in names if lbl == "owner"}
    guest = {n for lbl, n in names if lbl == "guest"}
    assert owner == {"outbox", "sync", "switch", "reminders", "echo", "proactive", "portrait"}
    assert guest == {"outbox", "reminders", "echo", "proactive"}


def test_guest_not_built_when_stopped(cfg, tg, monkeypatch):
    """При общем стопе ящик гостя не открывается, route его не отдаёт."""
    from logbot import box as box_mod
    from logbot.control import Control
    from logbot.loops import Dispatcher
    from fakes import RecordingModel, ready_guest

    RecordingModel().install(monkeypatch)
    control = Control(cfg.data_dir / "control.db")
    control.ensure_owner(111)
    ready_guest(control, 222)
    control.add_guest(222)
    shared = box_mod.Shared(cfg=cfg, session=None, tg=tg, claude=None, control=control, dispatcher=Dispatcher(),
                            page_bytes=b"")
    reg = box_mod.Registry(shared)
    reg.build()
    try:
        assert set(reg.by_uid) == {111} and reg.route(222) is None and reg.route(111) is reg.owner
        assert not (cfg.data_dir / "users").exists()
    finally:
        reg.close()
        control.close()


def test_offset_mirrored_to_owner_db(two_boxes):
    """Граница offset пишется в control.db и зеркалом в log.db владельца (откат читает его)."""
    from logbot.box import Poller
    from fakes import msg

    b = two_boxes
    b.tg.updates = [msg(10, text="раз"), msg(11, text="два", sender=222, chat_id=222)]

    async def go():
        p = Poller(b.tg, b.control, b.registry.route, mirror=b.owner.db)
        task = asyncio.create_task(p.run(asyncio.Event()))
        for _ in range(200):
            if b.control.get_state("tg_offset") == 12:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        for box in (b.owner, b.guest):
            await box.drain()

    run(go())
    assert b.control.get_state("tg_offset") == 12 and b.owner.db.get("tg_offset") == 12
    assert b.guest.db.get("tg_offset") is None  # зеркало только у владельца
    assert b.owner.db.get("tg_last_update") == 10 and b.guest.db.get("tg_last_update") == 11


def test_start_offset_takes_larger_after_rollback(two_boxes):
    """Откат на прежний код, потом снова этап 1: прежний код двигал только `log.db` — опрос берёт больший offset."""
    from logbot.box import Poller, start_offset

    b = two_boxes
    b.control.set_state("tg_offset", 100)
    b.owner.db.set("tg_offset", 140)
    assert Poller(b.tg, b.control, b.registry.route, mirror=b.owner.db).offset == 140
    assert start_offset(150, 140) == 150 and start_offset(None, None) is None and start_offset(None, 5) == 5
    assert start_offset("x", True) is None


def test_guest_box_uses_drive_owner_bridge(cfg, tg, monkeypatch):
    """LOG-26 этап 3: при `Shared.drive` очередь гостя пишет через `gdrive.Drive` на его Диск, владелец — через мост
    (`Bridge`) как раньше; голос хранит только владелец (`keep_voice`)."""
    from logbot import box as box_mod
    from logbot import gdrive
    from logbot.bridge import Bridge
    from fakes import Boxes

    b = Boxes(cfg, tg, monkeypatch)
    try:
        assert b.owner.cfg.keep_voice is True and b.guest.cfg.keep_voice is False
        assert b.owner.outbox.keep_voice is True and b.guest.outbox.keep_voice is False
        assert isinstance(b.guest.outbox.bridge, Bridge)  # без Shared.drive — пустой мост, как раньше
        tokens = gdrive.Tokens(cfg, None, b.control, b"m" * 32)
        b.shared.drive = tokens
        monkeypatch.setattr(box_mod, "Bridge", Bridge)
        guest = box_mod.build_box(b.control.person(222), b.shared)
        owner = box_mod.build_box(b.control.person(111), b.shared)
        try:
            assert isinstance(guest.outbox.bridge, gdrive.Drive) and guest.outbox.bridge.uid == 222
            assert guest.outbox.bridge.configured is False  # ключей Google и строки drive нет — очередь копит
            assert guest.status()["bridge"] == box_mod._B["status.drive_off"]
            assert isinstance(owner.outbox.bridge, Bridge) and owner.bridge is owner.outbox.bridge
            assert owner.outbox.bridge.url == cfg.bridge_url
        finally:
            guest.db.close()
            owner.db.close()
    finally:
        b.close()


# --- LOG-26 этап 4: набор функций гостя, пояс из профиля, стоп ---------------------------------------

def test_guest_feature_set(two_boxes):
    """Набор гостя: запись и расшифровка, отклик и разговор, разбор, портрет, «Забыть», сообщения первым,
    мини-приложение. «В этот день», озвучка и автоподсказки тем выключены; лимит — свой бюджет, не $15."""
    from logbot import limits

    own, guest = two_boxes.owner, two_boxes.guest
    for name in ("advisor", "jobs", "echo", "proactive", "reminders", "miniapp", "outbox", "search"):
        assert getattr(guest, name) is not None, name
    assert guest.hints is None and not hasattr(guest.advisor, "speech")
    assert isinstance(guest.budget, limits.GuestBudget) and not isinstance(own.budget, limits.GuestBudget)
    assert guest.bot.limit is not None and own.bot.limit is None
    assert "/sos" in guest.bot.commands and "/sos" in own.bot.commands
    assert "lim" in guest.bot.callbacks and "ext" not in guest.bot.callbacks
    assert guest.cfg.persona.guest and not own.cfg.persona.guest
    for kind in ("topics", "onthisday", "voice"):  # честный отказ, без вызова модели
        status, _ = run(guest.jobs.start(kind, {"rid": 1} if kind == "voice" else {}))
        run(guest.jobs.drain())
    assert [m["text"] for m in two_boxes.tg.to(222)].count(texts.FEATURE_OFF) == 3
    assert two_boxes.model.inputs == []


# --- LOG-26 этап 5: набор владельца = набор гостя + админ-функции; хранилище по флагу ------------------------

ADMIN_ONLY = {"sync", "heirs", "switch", "deleter", "portrait", "alerts", "bridge"}  # функции владельца поверх набора


def test_owner_feature_set_equals_guest_plus_admin(two_boxes):
    """Модули ящика владельца — те же, что у гостя, плюс админ-функции; у гостя ничего сверх набора, у владельца
    нет удалённых функций. Команды: у владельца — гостевые плюс админ-команды допуска и /drive."""
    import dataclasses

    own, guest = two_boxes.owner, two_boxes.guest
    fields = [f.name for f in dataclasses.fields(own) if f.name not in ("uid", "role", "cfg", "stale_jobs", "loops",
                                                                         "limit", "status")]
    have = {n for n in fields if getattr(own, n) is not None}
    guest_have = {n for n in fields if getattr(guest, n) is not None}
    assert have - guest_have <= ADMIN_ONLY and guest_have <= have
    assert have - guest_have == {"sync", "heirs", "switch", "deleter", "portrait", "bridge"}  # alerts — только с Claude
    assert set(guest.bot.commands) <= set(own.bot.commands)
    from logbot import access  # админ-команды ставит `Shared.access` (в этом стенде его нет) — только владельцу
    assert {"/drive", "/invite", "/approve"} <= set(access.Desk.COMMANDS)
    assert not {"/mcp", "/oauth"} & (set(own.bot.commands) | set(access.Desk.COMMANDS))
    assert own.hints is None and guest.hints is None


def test_owner_on_bridge_keeps_sync_deleter_switch(two_boxes):
    """Флага нет (owner_storage=bridge): мост, Sync, удаление, рубильник и наследники — как до этапа 5."""
    from logbot import gdrive

    own = two_boxes.owner
    assert two_boxes.control.get_setting("owner_storage", "bridge") == "bridge"
    assert own.outbox.bridge is two_boxes.bridge and not isinstance(own.bridge, gdrive.Drive)
    for name in ("sync", "deleter", "switch", "heirs"):
        assert getattr(own, name) is not None, name
    assert own.miniapp.deleter is own.deleter and "delete" in own.bot.callbacks
    assert own.miniapp.info()["folder_url"] == two_boxes.cfg.drive_folder_url


def test_owner_on_drive_uses_drive(cfg, tg, monkeypatch):
    """owner_storage=drive и Диск подключён: очередь пишет через `gdrive.Drive` с текстом дня владельца
    (`owner_day_text`), Sync и удаления нет, рубильник, наследники и инструкция остаются."""
    from logbot import box as box_mod
    from logbot import gdrive
    from fakes import Boxes, StubTokens

    b = Boxes(cfg, tg, monkeypatch, drive=StubTokens(cfg, {111: "FOWNER", 222: "FGUEST"}), owner_storage="drive")
    try:
        own = b.owner
        assert isinstance(own.outbox.bridge, gdrive.Drive) and own.bridge is own.outbox.bridge
        assert own.outbox.bridge.on_written is not None and own.outbox.bridge.uid == 111
        assert own.sync is None and own.deleter is None and own.miniapp.deleter is None
        assert own.switch is not None and own.heirs is not None and "delete" not in own.bot.callbacks
        names = {n for lbl, n in b.dispatcher.names() if lbl == "owner"}
        assert names == {"outbox", "switch", "reminders", "echo", "proactive", "portrait"}
        assert [j["kind"] for j in own.db.open_jobs()] == ["put_text_if_absent"]  # инструкция — в очередь, как раньше
        assert own.status()["bridge"] == box_mod._B["status.drive_on"]
        assert b.bridge.calls == []  # в старую папку ничего не идёт
    finally:
        b.close()


def test_owner_flag_without_drive_falls_back_to_bridge(cfg, tg, monkeypatch, caplog):
    """Флаг drive, но Диск владельца не подключён (или ключей Google нет): мост, как раньше, и строка в журнале."""
    from logbot import gdrive
    from fakes import Boxes, StubTokens

    for drive in (StubTokens(cfg, {222: "FGUEST"}), None):
        with caplog.at_level(logging.WARNING, logger="logbot.box"):
            b = Boxes(cfg, tg, monkeypatch, drive=drive, owner_storage="drive")
        try:
            assert b.owner.outbox.bridge is b.bridge and not isinstance(b.owner.bridge, gdrive.Drive)
            assert b.owner.sync is not None and b.owner.deleter is not None
        finally:
            b.close()
    assert "owner_storage=drive, but drive not connected" in caplog.text
    assert "111" not in caplog.text


def test_owner_keep_voice_true(cfg, tg, monkeypatch):
    """Решение пользователя: голос владельца хранится и выгружается и на мосту, и после switch; у гостя — нет."""
    from fakes import Boxes, StubTokens

    for storage in ("bridge", "drive"):
        b = Boxes(cfg, tg, monkeypatch, drive=StubTokens(cfg, {111: "F", 222: "G"}), owner_storage=storage)
        try:
            assert b.owner.cfg.keep_voice is True and b.owner.outbox.keep_voice is True
            assert b.guest.cfg.keep_voice is False and b.guest.outbox.keep_voice is False
        finally:
            b.close()


def test_guest_tz_from_profile(two_boxes):
    assert str(two_boxes.guest.cfg.tz) == "Asia/Nicosia" == two_boxes.control.profile(222).tz


def test_stop_still_default_on(tmp_path):
    from logbot.control import Control

    c = Control(tmp_path / "control.db")
    try:
        assert c.stopped()
    finally:
        c.close()


# --- LOG-26 этап 6: кнопка меню гостям при старте, флаг владельца и рубильник ---------------------------------------

def test_guest_menu_set_on_start(two_boxes):
    from logbot import box as box_mod

    b = two_boxes
    assert run(box_mod.set_guest_menus(b.shared, b.registry.boxes())) == 1
    assert b.tg.menu == [{"chat_id": 222, "text": texts.MENU_BUTTON, "url": f"{b.cfg.public_base}/app?a=vy"}]
    assert b.tg.sent == []
    run(box_mod.set_guest_menus(b.shared, b.registry.boxes()))  # повтор безопасен: та же кнопка
    assert [m["chat_id"] for m in b.tg.menu] == [222, 222]


def test_guest_menu_not_owner(two_boxes):
    from logbot import box as box_mod

    run(box_mod.set_guest_menus(two_boxes.shared, two_boxes.registry.boxes()))
    assert 111 not in [m["chat_id"] for m in two_boxes.tg.menu]
    assert run(box_mod.set_guest_menus(two_boxes.shared, [two_boxes.owner])) == 0


def test_guest_menu_not_when_stopped(two_boxes):
    from logbot import box as box_mod

    two_boxes.control.set_setting("stop", True)
    assert run(box_mod.set_guest_menus(two_boxes.shared, two_boxes.registry.boxes())) == 0
    assert two_boxes.tg.menu == []


def test_guest_menu_error_no_crash(two_boxes, caplog):
    import dataclasses

    from logbot import box as box_mod

    b = two_boxes
    from logbot.telegram import Scoped

    other = dataclasses.replace(b.guest, uid=333, tg=Scoped(b.tg, {333}))  # у каждого ящика свой ограничитель
    calls = []

    async def flaky(chat_id, text, url):
        calls.append(chat_id)
        if chat_id == 222:
            raise RuntimeError("net")

    b.tg.set_chat_menu_button = flaky
    with caplog.at_level(logging.WARNING):
        assert run(box_mod.set_guest_menus(b.shared, [b.guest, other])) == 1
    assert calls == [222, 333] and "menu guest: RuntimeError" in caplog.text and "222" not in caplog.text


def test_owner_switch_follows_flag(two_boxes):
    """Рубильник владельца читает его флаг при каждой проверке; у гостя рубильника нет."""
    b = two_boxes
    assert b.control.feature(111, "heirs") is True and b.owner.switch.enabled() is True
    b.control.set_feature(111, "heirs", False)
    assert b.owner.switch.enabled() is False and run(b.owner.switch.tick()) == []
    assert b.guest.switch is None


# --- LOG-26 этап 8: допуск на ходу -----------------------------------------------------------------------------

def _owner_only(cfg, tg, monkeypatch, stopped=False, ready=(222,)):
    """Владелец и готовые гости без строки people (как на проде до этапа 8): ящиков гостей ещё нет."""
    from logbot import box as box_mod
    from logbot.control import Control
    from fakes import RecordingModel, ready_guest

    RecordingModel().install(monkeypatch)
    control = Control(cfg.data_dir / "control.db")
    control.ensure_owner(111)
    for uid in ready:
        ready_guest(control, uid)
    control.set_stop(stopped)
    shared = box_mod.Shared(cfg=cfg, session=None, tg=tg, claude=None, control=control, dispatcher=Dispatcher(),
                            page_bytes=b"")
    reg = box_mod.Registry(shared)
    reg.build()
    return control, shared, reg


def test_admit_on_the_fly(cfg, tg, monkeypatch):
    control, shared, reg = _owner_only(cfg, tg, monkeypatch)
    try:
        assert set(reg.by_uid) == {111} and reg.route(222) is None  # дефект этапов 2–7: ящика не было
        box = reg.admit(222)
        assert box is not None and box.role == "guest" and reg.route(222) is box
        assert control.person(222).box_dir.startswith("users/") and (cfg.data_dir / control.person(222).box_dir).is_dir()
        guest = {n for lbl, n in shared.dispatcher.names() if lbl == "guest"}
        assert guest == {"outbox", "reminders", "echo", "proactive"}
    finally:
        reg.close()
        control.close()


def test_admit_idempotent(cfg, tg, monkeypatch):
    control, shared, reg = _owner_only(cfg, tg, monkeypatch)
    try:
        first = reg.admit(222)
        names = shared.dispatcher.names()
        assert reg.admit(222) is first and reg.admit_ready() == 0
        assert shared.dispatcher.names() == names  # циклы не задвоились
        assert reg.admit("222") is None and reg.admit(111) is reg.owner
    finally:
        reg.close()
        control.close()


def test_admit_none_when_stopped_or_not_ready(cfg, tg, monkeypatch):
    control, shared, reg = _owner_only(cfg, tg, monkeypatch, stopped=True)
    try:
        assert reg.admit(222) is None and reg.admit_ready() == 0
        assert control.person(222) is None and not (cfg.data_dir / "users").exists()
        control.set_stop(False)
        control.admit_guest(333, "nick")  # согласия ещё нет
        assert reg.admit(333) is None and control.person(333) is None
    finally:
        reg.close()
        control.close()


def test_admit_ready_on_start(cfg, tg, monkeypatch):
    control, shared, reg = _owner_only(cfg, tg, monkeypatch, ready=(222, 333))
    try:
        assert reg.admit_ready() == 2
        assert set(reg.by_uid) == {111, 222, 333}
        reg2 = box_mod.Registry(shared)  # «рестарт»: строки people есть — build открывает их ящики сам
        reg2.build()
        assert set(reg2.by_uid) == {111, 222, 333}
        reg2.close()
    finally:
        reg.close()
        control.close()


def test_admit_ready_one_failure_others_continue(cfg, tg, monkeypatch, caplog):
    control, shared, reg = _owner_only(cfg, tg, monkeypatch, ready=(222, 333))
    real = reg._build

    def build(person, sh):
        if person.uid == 222:
            raise OSError("boom")
        return real(person, sh)

    reg._build = build
    try:
        with caplog.at_level(logging.ERROR):
            assert reg.admit_ready() == 1
        assert set(reg.by_uid) == {111, 333}
        assert "box guest: admit: OSError" in caplog.text and "222" not in caplog.text
    finally:
        reg.close()
        control.close()


def test_guest_loops_skip_when_stopped(tmp_path):
    """Повторное включение стопа: ящик гостя остаётся в памяти, но шаги его циклов не идут; у владельца идут."""
    from types import SimpleNamespace

    from logbot.control import Control
    from fakes import ready_guest

    control = Control(tmp_path / "control.db")
    control.ensure_owner(111)
    ready_guest(control, 222)
    control.set_stop(False)
    calls = []

    def build(person, shared):
        async def step(uid=person.uid):
            calls.append(uid)
        return SimpleNamespace(uid=person.uid, owner=person.owner, label=person.role,
                               loops=[LoopSpec("echo", step, 60)])

    disp = Dispatcher()
    reg = box_mod.Registry(SimpleNamespace(control=control, dispatcher=disp), build=build)
    reg.build()
    reg.admit(222)
    steps = [lp.spec.step for lp in disp._loops]

    async def tick():
        for s in steps:
            await s()

    run(tick())
    assert calls == [111, 222]
    control.set_stop(True)
    run(tick())
    assert calls == [111, 222, 111]
    control.close()


def test_dispatcher_snapshot_counts_errors(caplog):
    async def bad():
        raise ValueError("x")

    async def go():
        d = Dispatcher()
        d.add("guest", LoopSpec("echo", bad, 60))
        stop = asyncio.Event()
        task = asyncio.create_task(d.run(stop))
        for _ in range(100):
            if d.snapshot()[0]["errors"]:
                break
            await asyncio.sleep(0.01)
        stop.set()
        await task
        return d.snapshot()

    with caplog.at_level(logging.ERROR):
        (snap,) = run(go())
    assert snap["label"] == "guest" and snap["name"] == "echo" and snap["runs"] >= 1
    assert snap["errors"] >= 1 and snap["last_error"] == "ValueError" and not snap["running"]


# --- LOG-26 этап 10: закрытие одного ящика без рестарта ------------------------------------------------------------

def test_dispatcher_remove_by_key_cancels_running():
    async def go():
        d = Dispatcher()
        started, cancelled, runs = asyncio.Event(), [], []

        async def slow():
            started.set()
            try:
                await asyncio.sleep(100)
            except asyncio.CancelledError:
                cancelled.append(1)
                raise

        async def other():
            runs.append(1)

        d.add("guest", LoopSpec("outbox", slow, 100), key=5)
        d.add("guest", LoopSpec("echo", other, 0.01), key=6)
        d.add("system", LoopSpec("erase", other, 100))
        stop = asyncio.Event()
        task = asyncio.create_task(d.run(stop))
        await asyncio.wait_for(started.wait(), 1)
        assert await d.remove(5) == 1 and cancelled == [1]
        assert d.names() == [("guest", "echo"), ("system", "erase")]
        assert await d.remove(5) == 0 and await d.remove(None) == 0  # повтор и цикл без ключа
        n = len(runs)
        await asyncio.sleep(0.05)
        assert len(runs) > n  # соседний ящик работает
        assert all(set(x) == {"label", "name", "runs", "running", "due_in", "errors", "last_error"}
                   for x in d.snapshot())  # ключ (uid) в снимок не идёт
        stop.set()
        await task

    run(go())


def test_registry_remove_closes_box_without_restart(cfg, tg, monkeypatch, caplog):
    import sqlite3

    from logbot.box import Poller

    control, shared, reg = _owner_only(cfg, tg, monkeypatch, ready=(222, 333))
    try:
        a, b = reg.admit(222), reg.admit(333)
        names = shared.dispatcher.names()
        hold, seen_b = asyncio.Event(), []

        async def stuck(upd):
            await hold.wait()

        async def record(upd):
            seen_b.append(upd["update_id"])

        a.bot.handle_update, b.bot.handle_update = stuck, record

        def upd(n, uid):
            return {"update_id": n, "message": {"message_id": n, "date": 1, "text": "x", "from": {"id": uid},
                                                "chat": {"id": uid, "type": "private"}}}

        async def go():
            poller = Poller(tg, control, reg.route)
            reg.poller = poller
            assert poller.accept([upd(10, 222), upd(11, 222), upd(12, 333)]) == 3
            await asyncio.sleep(0.05)
            assert poller.pending == {10, 11} and seen_b == [12]
            with caplog.at_level(logging.INFO):
                assert await reg.remove(222) is True
            assert reg.route(222) is None and 222 not in reg.by_uid
            assert poller.pending == set() and poller.low() == 13  # offset не встал
            poller.commit()
            assert control.get_state("tg_offset") == 13
            assert 222 not in poller._workers and 222 not in poller._queues
            with pytest.raises(sqlite3.ProgrammingError):
                a.db.get("x")
            assert await reg.remove(222) is False and await reg.remove(111) is False
            poller.accept([upd(14, 333)])
            await asyncio.sleep(0.05)
            assert seen_b == [12, 14] and reg.route(333) is b  # ящик B работает
            await poller.close()

        run(go())
        assert len(shared.dispatcher.names()) == len(names) - 4  # циклы A сняты, B и владелец на месте
        assert "box guest: closed" in caplog.text and "222" not in caplog.text
    finally:
        reg.close()
        control.close()
