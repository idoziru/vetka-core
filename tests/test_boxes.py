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

def test_old_owner_files_untouched(cfg, tg, monkeypatch):
    """LOG-40: прежние `data_dir/log.db` и `media/` (ящик владельца до LOG-40) процесс не открывает и не меняет;
    ящик админа 111 — обычный гостевой `users/<uuid4>`."""
    from logbot.db import Db
    from fakes import Boxes

    db = Db(cfg.db_path)
    db.add_entry(day="2026-12-08", time="09:14", text="старая запись", created=1.0)
    db.close()
    (cfg.media_dir / "2026-12-08").mkdir(parents=True)
    (cfg.media_dir / "2026-12-08" / "0914.ogg").write_bytes(b"OGG")
    before = cfg.db_path.read_bytes()
    b = Boxes(cfg, tg, monkeypatch)
    try:
        own = b.owner
        rel = own.cfg.data_dir.relative_to(cfg.data_dir).as_posix()
        assert rel == b.control.person(111).box_dir and rel.startswith("users/") and own.role == "guest"
        assert own.cfg.db_path != cfg.db_path and own.db.one("SELECT count(*) AS n FROM entries")["n"] == 0
        assert cfg.db_path.read_bytes() == before and (cfg.media_dir / "2026-12-08" / "0914.ogg").read_bytes() == b"OGG"
        assert not (cfg.data_dir / "log.db-wal").exists()
    finally:
        b.close()
    assert cfg.db_path.read_bytes() == before


def test_guest_box_has_no_owner_features(two_boxes, cfg):
    own, guest = two_boxes.owner, two_boxes.guest
    rel = guest.cfg.data_dir.relative_to(cfg.data_dir).as_posix()
    assert rel == two_boxes.control.person(222).box_dir and rel.startswith("users/")
    assert guest.cfg.db_path.is_file() and guest.cfg.media_dir.is_dir()
    assert guest.cfg.owner_id == 222 and own.cfg.owner_id == 111
    assert guest.alerts is None and own.alerts is None  # без клиента Claude сигналов нет ни у кого
    for b in (own, guest):  # LOG-40: старого рубильника и удаления записей нет ни у кого
        assert {"heirs", "delete"}.isdisjoint(b.bot.callbacks) and b.bot.text_hooks == [b.importer.on_text, b.newcomer.on_text]  # LOG-39, LOG-47
        for name in ("sync", "switch", "heirs", "deleter", "bridge"):
            assert not hasattr(b, name), name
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
    # задачи инструкции на Диск и строки рубильника в статусе нет ни у кого (LOG-40)
    for b in (own, guest):
        assert b.db.queue_len() == 0 and set(b.status()) == {"queue", "drive"}


def test_loops_registered_once_per_box(two_boxes):
    names = two_boxes.dispatcher.names()
    loops = ["outbox", "reminders", "echo", "proactive", "portrait", "lookback", "facts", "hooks", "day_files", "import",  # LOG-40, LOG-46, LOG-39, LOG-58
             "newcomer", "limit_back"]  # LOG-47, LOG-52
    assert sorted(names) == sorted([("guest", n) for n in loops] * 2)  # по набору на ящик, роль одна
    assert {lbl for lbl, _ in names} == {"guest"}
    for box in (two_boxes.owner, two_boxes.guest):
        assert box.portrait is not None and box.portrait.outbox is box.outbox and box.portrait.db is box.db


def test_guest_not_built_when_stopped(cfg, tg, monkeypatch):
    """При общем стопе ящик не открывается ни у кого (LOG-40: и у админа), route его не отдаёт."""
    from logbot import box as box_mod
    from logbot.control import Control
    from logbot.loops import Dispatcher
    from fakes import RecordingModel, ready_guest

    RecordingModel().install(monkeypatch)
    control = Control(cfg.data_dir / "control.db")
    control.admins_seed(111, "")
    for uid in (111, 222):
        ready_guest(control, uid)
        control.add_guest(uid)
    shared = box_mod.Shared(cfg=cfg, session=None, tg=tg, claude=None, control=control, dispatcher=Dispatcher(),
                            page_bytes=b"")
    reg = box_mod.Registry(shared)
    reg.build()
    try:
        assert reg.by_uid == {} and reg.route(222) is None and reg.route(111) is None
        for uid in (111, 222):
            assert not (cfg.data_dir / control.person(uid).box_dir).exists()
    finally:
        reg.close()
        control.close()


def test_offset_in_control_only(two_boxes):
    """Граница offset пишется в control.db; LOG-40: зеркала в log.db ящиков нет (`main.run` его не передаёт)."""
    from logbot.box import Poller
    from fakes import msg

    b = two_boxes
    b.tg.updates = [msg(10, text="раз"), msg(11, text="два", sender=222, chat_id=222)]

    async def go():
        p = Poller(b.tg, b.control, b.registry.route)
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
    assert b.control.get_state("tg_offset") == 12
    assert b.owner.db.get("tg_offset") is None and b.guest.db.get("tg_offset") is None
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


def test_boxes_use_drive_for_everyone(cfg, tg, monkeypatch):
    """LOG-40: очередь любого ящика пишет через `gdrive.Drive` на Диск своего человека, с `on_written` (таблица
    `days`); без ключей Google — `gdrive.NoDrive`, очередь копит. Голос не хранит никто."""
    from logbot import box as box_mod
    from logbot import gdrive
    from fakes import Boxes, StubTokens

    b = Boxes(cfg, tg, monkeypatch, drive=StubTokens(cfg, {111: "FOWNER"}))
    try:
        for box in (b.owner, b.guest):
            d = box.outbox.drive
            assert isinstance(d, gdrive.Drive) and d.uid == box.uid and d.on_written is not None
            assert not hasattr(box.cfg, "keep_voice") and not hasattr(box.outbox, "keep_voice")
        assert b.owner.status()["drive"] == box_mod._B["status.drive_on"]
        assert b.guest.status()["drive"] == box_mod._B["status.drive_off"]
        assert b.owner.miniapp.info()["folder_url"].endswith("FOWNER")
    finally:
        b.close()
    shared = box_mod.Shared(cfg=cfg, session=None, tg=tg, claude=None, control=None, dispatcher=None,
                            page_bytes=b"")
    assert isinstance(box_mod.drive_for(shared, 111, None), gdrive.NoDrive)


# --- LOG-26 этап 4: набор функций гостя, пояс из профиля, стоп ---------------------------------------

def test_guest_feature_set(two_boxes):
    """Набор гостя: запись и расшифровка, отклик и разговор, разбор, портрет, «Забыть», сообщения первым,
    мини-приложение. «В этот день», озвучка и автоподсказки тем выключены; лимит — свой бюджет гостя. LOG-40: у
    ящика админа 111 — тот же набор и тот же лимит, без $15."""
    from logbot import limits

    own, guest = two_boxes.owner, two_boxes.guest
    for name in ("advisor", "jobs", "echo", "proactive", "reminders", "miniapp", "outbox", "search"):
        assert getattr(guest, name) is not None, name
    assert guest.hints is None and not hasattr(guest.advisor, "speech")
    assert isinstance(guest.budget, limits.GuestBudget) and isinstance(own.budget, limits.GuestBudget)
    assert guest.bot.limit is not None and own.bot.limit is not None
    assert "/sos" in guest.bot.commands and "/sos" in own.bot.commands
    for box in (own, guest):
        assert "lim" in box.bot.callbacks and not {"ext", "apl"} & set(box.bot.callbacks)
    assert guest.cfg.persona.guest and own.cfg.persona.guest
    for kind in ("topics", "onthisday", "voice"):  # честный отказ, без вызова модели
        status, _ = run(guest.jobs.start(kind, {"rid": 1} if kind == "voice" else {}))
        run(guest.jobs.drain())
    assert [m["text"] for m in two_boxes.tg.to(222)].count(texts.FEATURE_OFF) == 3
    assert two_boxes.model.inputs == []


# --- LOG-40: ящик админа = ящик гостя; админ-функции — вне ящиков ------------------------------------------------


def test_admin_box_equals_guest_box(two_boxes):
    """LOG-40: модули и команды ящика админа 111 — те же, что у гостя; команд допуска в ящиках нет (их подаёт
    `access.DeskChat` мимо ящиков), `/drive` нет вовсе."""
    import dataclasses

    own, guest = two_boxes.owner, two_boxes.guest
    fields = [f.name for f in dataclasses.fields(own) if f.name not in ("uid", "role", "cfg", "stale_jobs", "loops",
                                                                         "limit", "status")]
    assert {n for n in fields if getattr(own, n) is not None} == {n for n in fields if getattr(guest, n) is not None}
    assert set(guest.bot.commands) == set(own.bot.commands) == {"/sos"}
    assert set(guest.bot.callbacks) == set(own.bot.callbacks)
    from logbot import access

    assert {"/invite", "/approve", "/extend"} <= set(access.Desk.COMMANDS) and "/drive" not in access.Desk.COMMANDS
    assert not {"/mcp", "/oauth"} & (set(own.bot.commands) | set(access.Desk.COMMANDS))
    assert own.hints is None and guest.hints is None
    assert not hasattr(own, "owner") and not hasattr(two_boxes.registry, "owner")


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
    assert run(box_mod.set_guest_menus(b.shared, b.registry.boxes())) == 2  # LOG-40: и админу 111, как гостю
    url = f"{b.cfg.public_base}/app?a=vy"
    assert sorted(b.tg.menu, key=lambda m: m["chat_id"]) == [
        {"chat_id": uid, "text": texts.MENU_BUTTON, "url": url} for uid in (111, 222)]
    assert b.tg.sent == []
    run(box_mod.set_guest_menus(b.shared, b.registry.boxes()))  # повтор безопасен: та же кнопка
    assert sorted(m["chat_id"] for m in b.tg.menu) == [111, 111, 222, 222]


def test_guest_menu_admin_like_guest(two_boxes):
    """LOG-40: кнопку меню ящику админа ставит тот же `set_guest_menus` (раньше — отдельный CLI владельца)."""
    from logbot import box as box_mod

    assert run(box_mod.set_guest_menus(two_boxes.shared, [two_boxes.owner])) == 1
    assert [m["chat_id"] for m in two_boxes.tg.menu] == [111]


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


# --- LOG-26 этап 8: допуск на ходу -----------------------------------------------------------------------------

def _owner_only(cfg, tg, monkeypatch, stopped=False, ready=(222,)):
    """Админ 111 (только роль, LOG-40) и готовые гости без строки people (как на проде до этапа 8): ящиков нет."""
    from logbot import box as box_mod
    from logbot.control import Control
    from fakes import RecordingModel, ready_guest

    RecordingModel().install(monkeypatch)
    control = Control(cfg.data_dir / "control.db")
    control.admins_seed(111, "")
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
        assert reg.by_uid == {} and reg.route(222) is None and reg.route(111) is None  # админ без пути гостя
        box = reg.admit(222)
        assert box is not None and box.role == "guest" and reg.route(222) is box
        assert control.person(222).box_dir.startswith("users/") and (cfg.data_dir / control.person(222).box_dir).is_dir()
        guest = {n for lbl, n in shared.dispatcher.names() if lbl == "guest"}
        assert guest == {"outbox", "reminders", "echo", "proactive", "portrait", "day_files", "import", "newcomer",
                         "limit_back", "lookback", "facts", "hooks"}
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
        assert reg.admit("222") is None and reg.admit(111) is None  # LOG-40: админ без пути гостя — без ящика
    finally:
        reg.close()
        control.close()


def test_admit_none_when_stopped_or_not_ready(cfg, tg, monkeypatch):
    control, shared, reg = _owner_only(cfg, tg, monkeypatch, stopped=True)
    try:
        assert reg.admit(222) is None and reg.admit_ready() == 0
        assert control.person(222) is None
        assert not (cfg.data_dir / "users").exists() or list((cfg.data_dir / "users").iterdir()) == []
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
        assert set(reg.by_uid) == {222, 333}
        reg2 = box_mod.Registry(shared)  # «рестарт»: строки people есть — build открывает их ящики сам
        reg2.build()
        assert set(reg2.by_uid) == {222, 333}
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
        assert set(reg.by_uid) == {333}
        assert "box guest: admit: OSError" in caplog.text and "222" not in caplog.text
    finally:
        reg.close()
        control.close()


def test_guest_loops_skip_when_stopped(tmp_path):
    """Повторное включение стопа: ящики остаются в памяти, но шаги их циклов не идут ни у кого (LOG-40: и у админа)."""
    from types import SimpleNamespace

    from logbot.control import Control
    from fakes import ready_guest

    control = Control(tmp_path / "control.db")
    control.admins_seed(111, "")
    for uid in (111, 222):
        ready_guest(control, uid)
    control.add_guest(111)
    control.set_stop(False)
    calls = []

    def build(person, shared):
        async def step(uid=person.uid):
            calls.append(uid)
        return SimpleNamespace(uid=person.uid, label=person.role,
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
    assert calls == [111, 222]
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
        assert all(set(x) == {"label", "name", "runs", "running", "due_in", "errors", "last_error",
                              "fails", "done", "busy", "late"}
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
        assert len(shared.dispatcher.names()) == len(names) - 12  # циклы A сняты, B и владелец на месте
        assert "box guest: closed" in caplog.text and "222" not in caplog.text
    finally:
        reg.close()
        control.close()


# --- LOG-40: ручные CLI открывают только ящик человека ---------------------------------------------------

def test_cli_config_person_box_only(cfg):
    """`box.cli_config`: ящик по Telegram id, слову заявки или нику; корневой `data_dir/log.db` не открывается, без
    человека или ящика — понятная ошибка."""
    from logbot.control import Control
    from fakes import ready_guest

    with pytest.raises(SystemExit, match="control.db"):
        box_mod.cli_config(cfg, "222")
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    c = Control(cfg.data_dir / "control.db")
    c.admins_seed(111, "")
    c.apply(222, lambda taken: "кедр")
    ready_guest(c, 222)
    rel = c.add_guest(222)
    c.conn.execute("INSERT INTO people(uid, role, box_dir, status, created_at) VALUES(110, 'owner', '.', 'active', 1)")
    c.close()
    for who in ("222", "кедр"):
        got = box_mod.cli_config(cfg, who)
        assert got.owner_id == 222 and got.db_path == cfg.data_dir / rel / "log.db"
        assert got.persona.guest
    for who in ("111", "110", "999", "нет-такого", ""):  # админ без пути гостя, прежний владелец, чужой
        with pytest.raises(SystemExit, match="Нет ящика"):
            box_mod.cli_config(cfg, who)
    assert not (cfg.data_dir / "log.db").exists()


def test_no_code_opens_root_log_db():
    """LOG-40: `cfg.db_path` (= `data_dir/log.db` у базового `Config`) открывают только сборка ящика и ручные CLI —
    и те только после `box.cli_config`. Новое место — сначала через ящик человека."""
    import pathlib
    import re

    root = pathlib.Path(box_mod.__file__).parent
    hits = {p.name: len(re.findall(r"\bdb_path\b", p.read_text(encoding="utf-8"))) for p in root.glob("*.py")}
    assert {k: v for k, v in hits.items() if v} == {"config.py": 1, "box.py": 1, "hints.py": 1, "proactive.py": 1,
                                                    "voice_eval.py": 1}
    for name in ("hints.py", "proactive.py", "voice_eval.py"):
        assert "cli_config(" in (root / name).read_text(encoding="utf-8"), name
