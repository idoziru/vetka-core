"""LOG-26 этап 13: супервизор защищённой машины на заглушках — порядок старта (аренда, закрытые тексты до бота,
восстановление, секреты), SIGTERM → стоп бота → снимок → выход, падение бота, перехват аренды; `GOOGLE_CLIENT_ID`
и секреты — только из Secret Manager."""

import asyncio
import io
import json
import os
import sys
import tarfile
from pathlib import Path

import pytest

from logbot import behavior, boot, snapshot, tee

from fakes import run
from teefake import MemStore

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "behavior"

# Бот-заглушка: записывает окружение и то, что видит на старте; по SIGTERM пишет файл в данные и выходит 0
BOT = r'''
import json, os, signal, sys, time
from pathlib import Path
data = Path(os.environ["LOG_DATA_DIR"])
seen = {"env": dict(os.environ), "behavior": sorted(p.name for p in Path(os.environ["VETKA_BEHAVIOR_DIR"]).iterdir()),
        "restored": sorted(p.name for p in data.iterdir())}
Path(sys.argv[1]).write_text(json.dumps(seen))
def bye(*_):
    (data / "bye.txt").write_text("stopped cleanly")
    sys.exit(0)
signal.signal(signal.SIGTERM, bye)
if sys.argv[2] == "crash":
    sys.exit(3)
while True:
    time.sleep(0.05)
'''
SLEEPER = "import signal, sys, time\nsignal.signal(signal.SIGTERM, lambda *_: sys.exit(0))\nwhile True: time.sleep(0.05)\n"


def _behavior_tar() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for p in sorted(FIXTURES.rglob("*")):
            t.add(p, arcname=p.relative_to(FIXTURES).as_posix(), recursive=False)
    return buf.getvalue()


@pytest.fixture
def machine(tmp_path, monkeypatch):
    monkeypatch.setenv("VETKA_BEHAVIOR_DIR", os.environ["VETKA_BEHAVIOR_DIR"])  # boot меняет — вернуть после теста
    store = MemStore()
    store.objects[boot.behavior_object()] = (_behavior_tar(), 1)
    store.secrets.update({"telegram-bot-token": "SM-TG", "google-client-id": "SM-CID",
                          "google-client-secret": "SM-CSECRET", "tunnel-token": "SM-TUNNEL"})
    (tmp_path / "bot.py").write_text(BOT)
    (tmp_path / "sleep.py").write_text(SLEEPER)
    seen = tmp_path / "seen.json"

    def make(mode="run", env=None):
        cmds = boot.Commands(bot=[sys.executable, str(tmp_path / "bot.py"), str(seen), mode],
                             caddy=[sys.executable, str(tmp_path / "sleep.py")],
                             cloudflared=[sys.executable, str(tmp_path / "sleep.py")])
        base = {"PATH": os.environ["PATH"], "PUBLIC_HOST": "bot.example.org", "OWNER_TELEGRAM_ID": "5",
                "VETKA_BEHAVIOR_LOCK": os.environ["VETKA_BEHAVIOR_LOCK"],
                "GOOGLE_CLIENT_ID": "CONTAINER-CID", "GOOGLE_CLIENT_SECRET": "CONTAINER-CSECRET",
                "TELEGRAM_BOT_TOKEN": "CONTAINER-TG", "DRIVE_TOKEN_KEY": "CONTAINER-KEY", **(env or {})}
        return boot.Boot(store, layout=boot.Layout(tmp_path / "run"), commands=cmds, env=base,
                         snapshot_minutes=60, renew_s=0.2, stop_grace=5, lease_wait=0)

    return store, make, seen, tmp_path


async def _until(cond, timeout=10.0):
    for _ in range(int(timeout / 0.05)):
        if cond():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("не дождались")


def test_sigterm_stops_bot_then_snapshots(machine):
    store, make, seen, tmp = machine
    b = make()

    async def go():
        task = asyncio.create_task(b.run())
        await _until(seen.exists)
        await asyncio.sleep(0.5)  # успеть продлить аренду
        b.stop.set()  # то же, что SIGTERM контейнеру
        return await task

    assert run(go()) == 0
    info = json.loads(seen.read_text())
    assert info["behavior"] == sorted(p.name for p in FIXTURES.iterdir())  # тексты на месте до старта бота
    name = json.loads(store.objects[snapshot.LATEST][0])["object"]

    async def restore():
        return await snapshot.Snapshots(store).restore(tmp / "check")

    run(restore())
    # снимок сделан после остановки бота: в нём файл, который бот записал по SIGTERM
    assert (tmp / "check" / "data" / "bye.txt").read_text() == "stopped cleanly"
    assert name.startswith("snapshots/")
    assert json.loads(store.objects[snapshot.LEASE][0])["holder"] == ""  # аренда отпущена


@pytest.mark.parametrize("given, want", [(None, ""), ("old.example.org", "old.example.org"),
                                         ("bot.example.org", "")])  # то же имя дважды Caddy не примет
def test_old_public_host_goes_to_caddy(machine, given, want):
    """LOG-61: прежнее имя на время переезда — только Caddy, он уводит с него на PUBLIC_HOST."""
    store, make, seen, tmp = machine
    b = make(env={"PUBLIC_HOST_OLD": given} if given is not None else None)
    envs = {}
    spawn = b._spawn

    async def spy(name, argv, env):
        envs[name] = env
        return await spawn(name, argv, env)

    b._spawn = spy

    async def go():
        task = asyncio.create_task(b.run())
        await _until(seen.exists)
        b.stop.set()
        return await task

    assert run(go()) == 0
    assert envs["caddy"]["PUBLIC_HOST"] == "bot.example.org" and envs["caddy"]["PUBLIC_HOST_OLD"] == want


def test_bad_old_public_host_stops_boot(machine):
    _, make, _, _ = machine
    with pytest.raises(boot.BootError):
        run(make(env={"PUBLIC_HOST_OLD": "old.example.org:9443"}).run())


def test_card_rollback_mode_in_boot_saves_legacy_snapshot_without_starting_bot(machine):
    """Аттестованный режим `VETKA_CARD_ROLLBACK=1` откатывает карточку всех ящиков в прежние таблицы и сохраняет снимок без запуска бота."""
    import sqlite3
    from logbot import card
    from logbot.db import Db

    store, make, seen, tmp = machine
    # Готовим состояние до отката: мигрированный ящик с правкой и удалением после миграции
    seed_state = tmp / "seed_state"
    user_dir = seed_state / "data" / "users" / "u0"
    user_dir.mkdir(parents=True)
    db = Db(user_dir / "log.db")
    eid = db.add_entry(day="2026-12-10", time="12:00", text="Запись после миграции", created=1000.0, source="tg")
    legacy_id = card.add(db, "goal", "Наследие для близких", source=card.SAID, src=[eid], confirmed="2026-12-10",
                         meta={"old_cat": "values"}, now=1000.0)
    keep_id = card.add(db, "joy", "Свежая радость", source=card.SAID, src=[eid], confirmed="2026-12-10", now=1000.0)
    drop_id = card.add(db, "joy", "Удалённая строка", source=card.SAID, src=[eid], confirmed="2026-12-10", now=1001.0)
    assert legacy_id and keep_id and drop_id and card.remove(db, drop_id, 1002.0)
    db.close()
    run(snapshot.Snapshots(store).save(seed_state))
    before_obj = json.loads(store.objects[snapshot.LATEST][0])["object"]

    b = make(env={"VETKA_CARD_ROLLBACK": "1"})

    async def go():
        task = asyncio.create_task(b.run())
        await _until(lambda: json.loads(store.objects[snapshot.LATEST][0])["object"] != before_obj)
        b.stop.set()
        return await task

    assert run(go()) == 0
    assert not seen.exists()  # бот не запускался
    assert json.loads(store.objects[snapshot.LEASE][0])["holder"] == ""

    # Распаковываем сохранённый снимок: в portrait только прежняя строка, карточная строка в card_stash, удалённой нет
    check_dir = tmp / "restored_after_rb"
    run(snapshot.Snapshots(store).restore(check_dir))
    con = sqlite3.connect(check_dir / "data" / "users" / "u0" / "log.db")
    try:
        tbls = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "portrait" in tbls and "card_stash" in tbls and "card" not in tbls and "old_portrait" not in tbls
        assert [r[0] for r in con.execute("SELECT text FROM portrait")] == ["Наследие для близких"]
        assert [r[0] for r in con.execute("SELECT text FROM card_stash")] == ["Свежая радость"]
    finally:
        con.close()


def test_pinned_premigration_snapshot_restores_before_traffic(machine):
    """Путь восстановления до трафика: закреплённый вне `snapshots/` снимок переживает перезапись latest и восстанавливается."""
    import sqlite3

    store, _, _, tmp = machine
    snaps = snapshot.Snapshots(store)
    pre_state = tmp / "pre_state"
    u0 = pre_state / "data" / "users" / "u0"
    u0.mkdir(parents=True)
    con = sqlite3.connect(u0 / "log.db")
    con.execute("CREATE TABLE portrait(id INTEGER PRIMARY KEY, text TEXT NOT NULL)")
    con.execute("INSERT INTO portrait(text) VALUES('До миграции')")
    con.commit()
    con.close()

    # 1. Снимок до миграции закрепляется вне префикса ротации snapshots/
    run(snaps.save(pre_state))
    pre_obj = json.loads(store.objects[snapshot.LATEST][0])["object"]
    pinned = "pinned/pre-card.enc"
    store.objects[pinned] = store.objects[pre_obj]

    # 2. После неудачной выкладки snapshots/latest.json перезаписан новым снимком
    post_state = tmp / "post_state"
    u0_post = post_state / "data" / "users" / "u0"
    u0_post.mkdir(parents=True)
    con2 = sqlite3.connect(u0_post / "log.db")
    con2.execute("CREATE TABLE card(id INTEGER PRIMARY KEY, text TEXT NOT NULL)")
    con2.execute("INSERT INTO card(text) VALUES('Мигрировано')")
    con2.commit()
    con2.close()
    run(snaps.save(post_state))
    assert json.loads(store.objects[snapshot.LATEST][0])["object"] != pre_obj

    # 3. Переключение указателя на закреплённый снимок восстанавливает исходное домиграционное состояние
    store.objects[snapshot.LATEST] = (json.dumps({"object": pinned}).encode(), 99)
    restored = tmp / "restored_pre"
    run(snaps.restore(restored))
    con3 = sqlite3.connect(restored / "data" / "users" / "u0" / "log.db")
    try:
        tbls = {r[0] for r in con3.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "portrait" in tbls and "card" not in tbls
        assert [r[0] for r in con3.execute("SELECT text FROM portrait")] == ["До миграции"]
    finally:
        con3.close()


def test_google_client_only_from_secret_manager(machine):
    store, make, seen, _ = machine
    b = make()

    async def go():
        task = asyncio.create_task(b.run())
        await _until(seen.exists)
        b.stop.set()
        return await task

    run(go())
    env = json.loads(seen.read_text())["env"]
    assert env["GOOGLE_CLIENT_ID"] == "SM-CID" and env["GOOGLE_CLIENT_SECRET"] == "SM-CSECRET"
    assert env["TELEGRAM_BOT_TOKEN"] == "SM-TG"
    assert "TUNNEL_TOKEN" not in env and "DRIVE_TOKEN_KEY" not in env  # токен туннеля — только cloudflared
    assert "CONTAINER-CID" not in json.dumps(env)
    assert env["OWNER_TELEGRAM_ID"] == "5" and env["LOG_DATA_DIR"].endswith("state/data")


@pytest.mark.parametrize("answer, want", [("SM-TG-DAY", "SM-TG-DAY"), (None, None), (403, None)])
def test_second_bot_token_is_optional(machine, caplog, answer, want):
    """LOG-62: токен второго бота — из Secret Manager. Секрета нет или доступ образу не выдан — старт с одним ботом."""
    store, make, _, _ = machine
    caplog.set_level("WARNING")
    if isinstance(answer, str):
        store.secrets["telegram-bot-token-day"] = answer
    secret = store.secret

    async def ask(name):
        if name == "telegram-bot-token-day" and answer == 403:
            raise tee.TeeError("secret: HTTP 403", 403)
        return await secret(name)

    store.secret = ask
    values = run(make().load_secrets())
    env = boot.bot_env({"TELEGRAM_BOT_TOKEN_DAY": "CONTAINER"}, values, boot.Layout(Path("/run/v")))
    assert env.get("TELEGRAM_BOT_TOKEN_DAY") == want and env["TELEGRAM_BOT_TOKEN"] == "SM-TG"
    assert ("telegram-bot-token-day: no access" in caplog.text) == (answer == 403)


@pytest.mark.parametrize("name, status", [("telegram-bot-token", 403), ("openai-api-key", 403),
                                          ("telegram-bot-token-day", 500)])
def test_other_secret_failures_still_stop_boot(machine, name, status):
    store, make, _, _ = machine
    secret = store.secret

    async def ask(n):
        if n == name:
            raise tee.TeeError("secret: HTTP", status)
        return await secret(n)

    store.secret = ask
    with pytest.raises(tee.TeeError):
        run(make().load_secrets())


def test_bot_env_drops_container_secrets():
    env = boot.bot_env({"GOOGLE_CLIENT_ID": "x", "OPENAI_API_KEY": "y", "TZ_NAME": "UTC"},
                       {"google-client-secret": "s"}, boot.Layout(Path("/run/v")))
    assert "GOOGLE_CLIENT_ID" not in env and "OPENAI_API_KEY" not in env
    assert env["GOOGLE_CLIENT_SECRET"] == "s" and env["TZ_NAME"] == "UTC"


def test_bot_crash_snapshots_and_exits_with_code(machine):
    store, make, seen, _ = machine
    assert run(make("crash").run()) == 3
    assert snapshot.LATEST in store.objects


def test_lease_lost_stops_without_snapshot(machine):
    store, make, seen, _ = machine
    b = make()

    async def go():
        task = asyncio.create_task(b.run())
        await _until(seen.exists)
        await store.put(snapshot.LEASE, b'{"holder": "other", "expires": 9e12}')  # другая копия перехватила
        return await task

    assert run(go()) == 1
    assert snapshot.LATEST not in store.objects


def test_second_copy_does_not_start(machine):
    store, make, seen, _ = machine
    store.objects[snapshot.LEASE] = (b'{"holder": "other", "expires": 9e12}', 99)
    with pytest.raises(snapshot.LeaseBusy):
        run(make().run())
    assert not seen.exists()


def test_behavior_mismatch_blocks_start(machine):
    store, make, seen, _ = machine
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        data = b"{}"
        info = tarfile.TarInfo("extra.json")
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    store.objects[boot.behavior_object()] = (buf.getvalue(), 1)
    with pytest.raises(behavior.BehaviorError):
        run(make().run())
    assert not seen.exists()


def test_behavior_object_named_by_lock_tree():
    lock = Path(os.environ["VETKA_BEHAVIOR_LOCK"]).read_text().splitlines()
    tree = [ln.split()[0] for ln in lock if ln.endswith("  tree")][0]
    assert boot.behavior_object() == f"behavior/{tree}.tar"


def test_missing_behavior_blocks_start(machine):
    store, make, seen, _ = machine
    store.objects.clear()
    with pytest.raises(boot.BootError, match="behavior/"):
        run(make().run())
    assert not seen.exists()


def test_public_host_with_port_refused(machine):
    store, make, seen, _ = machine
    with pytest.raises(boot.BootError):
        run(make(env={"PUBLIC_HOST": "bot.example.org:9443"}).run())


def test_boot_refuses_outside_image():
    import subprocess
    core = Path(__file__).resolve().parents[1]
    out = subprocess.run([sys.executable, "-m", "logbot.boot"], cwd=core, capture_output=True, text=True,
                         env={"PATH": os.environ["PATH"], "PYTHONPATH": str(core)})
    assert out.returncode != 0 and "VETKA_CONFIDENTIAL=1" in out.stderr
