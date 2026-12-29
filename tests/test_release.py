"""LOG-76: что vetka делает после запуска (`release.py`) — обновление, откат, перезапуск, сообщение владельцу, ежедневная
проверка и `/selftest`. Сами проверки подменены: их тесты — в закрытой части."""

import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from fakes import run
from logbot import release, web
from logbot.control import Control
from logbot.release import Release
from logbot.selftest import CHECKS, DAILY, FAIL, MAIN, OK, UNKNOWN, Result
from logbot.telegram import TelegramError

ALL = dict.fromkeys(CHECKS, OK)


class Life:
    """vetka, которую запускают и останавливают: каждая `start` — новый процесс над той же базой."""

    def __init__(self, tmp_path, clock, monkeypatch):
        self.control, self.clock = Control(tmp_path / "control.db", clock=clock), clock
        self.control.admins_seed(111, "")
        self.sent: list[str] = []
        self.ran: list[tuple] = []
        self.results: list[dict] = []
        self.usd = 0.4
        self.slept: list[float] = []

        async def sleep(s):
            self.slept.append(s)
        monkeypatch.setattr(release.asyncio, "sleep", sleep)

    async def runner(self, names, again=True):
        self.ran.append((tuple(names), again))
        got = self.results.pop(0) if self.results else {}
        return Result({n: got.get(n, OK) for n in names}, self.usd)

    async def send_message(self, chat_id, text):
        assert chat_id == 111
        self.sent.append(text)

    def start(self, version, down=200.0, **results) -> Release:
        self.clock.advance(down)
        rel = Release(self.control, self.runner, self, version, self.clock)
        self.results = [results] if results else []
        return rel

    def live(self, version, down=200.0, stop=True, **results) -> Release:
        rel = self.start(version, down, **results)
        run(rel.after_start())
        if stop:
            rel.stopped()
        return rel


@pytest.fixture
def life(tmp_path, clock, monkeypatch):
    x = Life(tmp_path, clock, monkeypatch)
    yield x
    x.control.close()


def test_update_tells_once(life, monkeypatch):
    life.live("A")
    life.sent.clear()
    life.live("B")
    assert life.sent == ["обновление новое=нет тишина=3м20с итог=10/10"]  # та же строка, что у A: вчерашней новостью не хвастаемся
    life.sent.clear()
    monkeypatch.setattr(release, "whats_new", lambda: "вторая")
    life.live("C")
    assert life.sent == ["обновление новое=вторая тишина=3м20с итог=10/10"]


def test_restart(life):
    life.live("A")
    life.sent.clear()
    life.live("A", down=45)
    assert life.sent == ["перезапуск тишина=45с итог=10/10"]
    life.live("A", down=900)
    assert "долго" in life.sent[-1]  # новая версия не поднялась вовсе, вернулась прежняя


def test_side_failure_keeps_version(life):
    life.live("A")
    life.live("B", memory=FAIL, voice=UNKNOWN)
    assert life.sent[-1] == "обновление новое=нет тишина=3м20с итог=8/10 провал=имя memory неясно=имя voice"
    assert release.ROLLBACK_WAIT not in life.slept


@pytest.mark.parametrize("name", MAIN)
def test_main_failure_waits_for_rollback_and_old_version_tells(life, name):
    life.live("A")
    life.sent.clear()
    rel = life.start("B", **{name: FAIL})

    async def killed():
        hold = asyncio.Event()

        async def sleep(s):
            assert s == release.ROLLBACK_WAIT and rel.public()[name] is FAIL
            await hold.wait()
        release.asyncio.sleep = sleep
        task = asyncio.create_task(rel.after_start())
        while rel.public() is None:
            await asyncio.wait({task}, timeout=0.01)
        rel.stopped()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    run(killed())
    assert life.sent == []  # новая молчит: её вот-вот остановят

    async def sleep(s):
        life.slept.append(s)
    release.asyncio.sleep = sleep
    life.live("A")
    assert life.sent == [f"откат причина=имя {name} тишина=6м40с итог=10/10"]


def test_main_failure_without_rollback_is_told_by_new_version(life):
    """Компьютер, с которого выкладывали, уснул: прежнюю вернуть некому."""
    life.live("A")
    life.live("B", reply=FAIL, web=FAIL)
    assert release.ROLLBACK_WAIT in life.slept
    assert life.sent[-1] == "обновление новое=нет тишина=3м20с итог=8/10 главное-стоит=имя reply ещё=имя web"


def test_first_version_tells_at_once(life):
    """Прежняя версия о самопроверке не знает и об откате не напишет."""
    life.live("A", start=FAIL)
    assert release.ROLLBACK_WAIT not in life.slept and "главное-жду=имя start" in life.sent[0]


def test_outage_is_not_main_failure(life):
    life.live("A")
    life.live("B", reply=UNKNOWN, crisis=UNKNOWN)
    assert release.ROLLBACK_WAIT not in life.slept and life.sent[-1].endswith("неясно=имя reply, имя crisis")


def test_same_version_with_failure_does_not_wait(life):
    life.live("A")
    life.live("A", reply=FAIL)
    assert release.ROLLBACK_WAIT not in life.slept and "провал-та-же=имя reply" in life.sent[-1]


def test_rolled_back_version_can_be_deployed_again(life):
    for v in ("A", "B", "A"):
        life.live(v)
    assert life.sent[-1].startswith("откат")
    life.live("B")
    assert life.sent[-1].startswith("обновление")


def test_unfinished_start_keeps_its_reason(life):
    life.live("A")
    life.start("B").stopped()  # остановили до конца проверки
    life.live("B")
    assert life.sent[-1].startswith("обновление") and "тишина=6м40с" in life.sent[-1]


def test_crash_has_no_silence_and_loop_is_quiet(life):
    for _ in range(release.STARTS_MAX):
        life.live("A", down=10, stop=False)
    assert "тишина" not in life.sent[-1]
    n = len(life.sent), len(life.ran)
    rel = life.live("A", down=10, stop=False)
    assert (len(life.sent), len(life.ran)) == n and set(rel.public().values()) == {UNKNOWN}
    life.live("B", down=10)  # другая версия — проверяем, как всегда
    assert len(life.ran) == n[1] + 1


# --- раз в сутки ------------------------------------------------------------------------------------------------------

def test_daily_is_silent_when_fine(life):
    rel = life.live("A", stop=False)
    life.sent.clear()
    life.clock.t = 86400.0 * 20805  # день, когда очередь сообщения первой
    for results in ([{}], [{"erase": UNKNOWN}], [{"first": FAIL}, {}], [{"first": FAIL}, {"first": UNKNOWN}]):
        life.results = results
        run(rel.daily())
    assert life.sent == [] and life.ran[1][0] in DAILY and life.ran[1][1] is False and life.ran[-1] == (("first",), False)


def test_daily_tells_after_second_failure(life):
    rel = life.live("A", stop=False)
    life.sent.clear()
    life.clock.t = 86400.0 * 20805  # день, когда очередь сообщения первой
    life.results = [{"first": FAIL, "erase": FAIL}, {"first": FAIL}]
    run(rel.daily())
    assert life.slept[-1] == release.DAILY_AGAIN and life.sent == ["утро=имя first"]


def test_daily_takes_turns(life):
    """Каждые два дня проверено всё; чтение записей и стирание — каждый день."""
    rel = life.live("A", stop=False)
    for _ in range(4):
        run(rel.daily())
        life.clock.advance(86400)
    days = [names for names, _ in life.ran[1:]]
    assert days[0] != days[1] and days[:2] == days[2:] and set(days[:2]) == set(DAILY)
    assert all("erase" in d and {"news", "first"} & set(d) for d in DAILY) and {"memory", "first"} <= {n for d in DAILY for n in d}


def test_daily_hour(life):
    rel = life.start("A")
    life.clock.t = 1_797_552_000.0  # 2026-12-18 00:00 UTC
    assert rel.until_daily() == 5 * 3600
    life.clock.advance(5 * 3600)
    assert rel.until_daily() == 24 * 3600


# --- отправка и маршрут ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("error, tries", [(TelegramError("x: 502", 502), 3), (TelegramError("x: TimeoutError"), 1),
                                          (TelegramError("x: 403", 403), 1)])
def test_send_retries_only_after_clear_refusal(life, error, tries):
    async def send(chat_id, text):
        life.sent.append(text)
        raise error
    life.send_message = send
    life.live("A")
    assert len(life.sent) == tries


def test_run_survives_broken_check(life, monkeypatch):
    async def broken(names, again=True):
        raise RuntimeError
    rel = life.start("A")
    rel.runner = broken

    async def stop_at_daily(s):
        if s != release.FIRST_DELAY:
            raise asyncio.CancelledError
    monkeypatch.setattr(release.asyncio, "sleep", stop_at_daily)
    with pytest.raises(asyncio.CancelledError):
        run(rel.run())
    assert set(rel.public().values()) == {UNKNOWN}


def test_route_shows_only_names_and_verdicts(life):
    rel = life.start("A", memory=FAIL, voice=UNKNOWN)

    async def go(public):
        async with TestClient(TestServer(web.make_app(lambda: {}, selftest=public))) as c:
            r = await c.get("/selftest?run=1")
            return r.status, await r.json() if r.status < 400 else None, (await c.post("/selftest")).status
    assert run(go(rel.public)) == (202, {}, 405) and life.ran == []
    run(rel.after_start())
    assert run(go(rel.public)) == (200, {**ALL, "memory": False, "voice": None}, 405) and len(life.ran) == 1
    assert run(go(None))[0] == 404


def test_version_changes_with_code(tmp_path, monkeypatch):
    assert release.code_version() == release.code_version() and len(release.code_version()) == 16
    pkg = tmp_path / "app" / "logbot"
    pkg.mkdir(parents=True)
    (pkg / "release.py").write_text("1")
    monkeypatch.setattr(release, "__file__", str(pkg / "release.py"))
    one = release.code_version()
    (pkg / "behavior.lock").write_text("2")
    assert release.code_version() != one


def test_state_has_no_texts_of_people(life):
    life.live("A")
    assert set(json.loads(life.control.conn.execute("SELECT value FROM state WHERE key='release'").fetchone()[0])) == {
        "version", "prev", "kind", "told", "silence", "failed", "news", "starts", "stopped_at"}
