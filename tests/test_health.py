"""Светофоры «Здоровья»: каждый уровень (норма, внимание, сломано, нет данных, устарело), общий итог, страница, знак в
меню, приватность. Тексты — заглушки; формулировки проверяет закрытый `tests/test_admin_texts.py`."""

import asyncio
import json
import re
from datetime import datetime, timezone

import pytest

from logbot import asr, admin, adminui, box as box_mod, copies, health, heirs, reports, snapshot, tee
from logbot.health import BAD, IDLE, NONE, OK, WARN
from logbot.loops import Dispatcher, LoopSpec
from logbot.openai_api import AdvisorError, ModelQuota, ModelUnavailable
from logbot.transcribe import TranscribeError, TranscribeQuota
from fakes import run
from teefake import MemStore
from test_admin import GUEST, NOW, env  # noqa: F401 — фикстура

DAY = 86400.0


def row(**over) -> dict:
    return {"label": "guest", "name": "echo", "runs": 5, "running": False, "due_in": 10, "errors": 0, "last_error": "",
            "fails": 0, "done": True, "busy": 0, "late": 0, **over}


# --- правила ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("levels, want", [
    ([OK, OK], OK), ([OK, WARN], WARN), ([OK, NONE], WARN), ([WARN, BAD, OK], BAD), ([NONE, BAD], BAD), ([], WARN),
    ([OK, IDLE], OK), ([IDLE], WARN), ([OK, IDLE, NONE], WARN), ([IDLE, WARN], WARN), ([IDLE, BAD], BAD)])
def test_overall_is_worst(levels, want):
    """Итог — худший из показателей; «нет данных» и пустой список зелёными не бывают. Что проверять ещё нечего, на итог не
    влияет, но и само по себе зелёного не даёт."""
    assert health.overall(levels) == want


@pytest.mark.parametrize("live, want", [
    ({"up": 900, "ok": 50, "stuck": 0}, (OK, "ok")), ({"up": 900, "ok": 120, "stuck": 119}, (OK, "ok")),
    ({"up": 900, "ok": 121, "stuck": 0}, (WARN, "late")), ({"up": 900, "ok": 1, "stuck": 120}, (WARN, "stuck")),
    ({"up": 900, "ok": 301, "stuck": 0}, (BAD, "silent")), ({"up": 301, "ok": None, "stuck": 0}, (BAD, "silent")),
    ({"up": 200, "ok": None, "stuck": 0}, (WARN, "late")), ({"up": 5, "ok": None, "stuck": 0}, (NONE, "none")),
    ({"up": None, "ok": None, "stuck": 0}, (NONE, "none")), (None, (NONE, "none"))])
def test_telegram(live, want):
    got = health.telegram(True, live, box_mod.POLL_DEADLINE, box_mod.STUCK_WARN)
    assert (got.level, got.key) == want
    assert health.telegram(False, live, 120, 120).level == BAD  # приём выключен настройкой


@pytest.mark.parametrize("state, want", [
    ({"ok_at": NOW - 60, "fails": 0}, (OK, "ok")), ({"ok_at": NOW - DAY, "fails": 0}, (OK, "ok")),
    ({"ok_at": NOW - DAY - 1, "fails": 0}, (IDLE, "stale")), ({"ok_at": NOW + 60, "fails": 0}, (NONE, "stale")),
    ({"ok_at": NOW, "fails": 1, "reason": "timeout"}, (WARN, "failed")),
    ({"ok_at": NOW, "fails": 2, "reason": "error"}, (WARN, "failed")),
    ({"ok_at": NOW, "fails": 3, "reason": "error"}, (BAD, "failing")),
    ({"ok_at": NOW, "fails": 1, "reason": "quota"}, (BAD, "quota")), ({"fails": 1, "reason": "key"}, (BAD, "key")),
    ({"fails": 1, "reason": "model"}, (BAD, "model")), ({}, (IDLE, "none")), (None, (IDLE, "none"))])
def test_service(state, want):
    got = health.service(True, state, NOW, health.AI_STALE)
    assert (got.level, got.key) == want
    assert health.service(False, state, NOW, health.AI_STALE).level == BAD


@pytest.mark.parametrize("state, wait, want", [
    ({}, None, IDLE), ({}, 300, IDLE), ({}, 301, WARN), ({}, 900, WARN), ({}, 901, BAD),
    ({"ok_at": NOW - DAY - 1, "fails": 0}, 301, WARN), ({"ok_at": NOW - DAY - 1, "fails": 0}, 901, BAD),
    ({"ok_at": NOW - 60, "fails": 0}, 901, OK), ({"fails": 1, "reason": "error"}, None, WARN)])
def test_service_demand(state, wait, want):
    """Удачных вызовов нет: никто не ждёт — проверять нечего; запись ждёт дольше одного вызова — внимание, трёх — сломано."""
    got = health.service(True, state, NOW, health.AI_STALE, None if wait is None else NOW - wait)
    assert got.level == want


def copy_view(**over) -> dict:
    return {"state": "found", "checked": 0, "age": 60, "every": 300, "up": 9000, "error": "", **over}


@pytest.mark.parametrize("view, want", [
    (copy_view(), (OK, "ok")), (copy_view(age=900), (OK, "ok")), (copy_view(age=901), (WARN, "old")),
    (copy_view(age=1800), (WARN, "old")), (copy_view(age=1801), (BAD, "old")),
    (copy_view(age=1801, every=600), (WARN, "old")),  # пороги — от расписания, а не числом
    (copy_view(age=1100, checked=300), (OK, "ok")),  # при проверке копии было 800 с
    (copy_view(age=7200, up=900), (WARN, "restart")), (copy_view(age=7200, up=901), (BAD, "old")),
    (copy_view(state="lost"), (BAD, "lost")), (copy_view(state="missing", age=None), (BAD, "missing")),
    (copy_view(state="missing", age=None, up=60), (NONE, "first")),
    (copy_view(checked=361), (NONE, "unseen")), (copy_view(age=-heirs.CLOCK_SKEW - 1), (NONE, "unseen")),
    (copy_view(state=None, checked=None, age=None), (NONE, "none")),
    (copy_view(state=None, checked=None, age=None, error="TeeError"), (NONE, "unseen")), (None, (NONE, "off"))])
def test_backups(view, want):
    got = health.backups(view)
    assert (got.level, got.key) == want


def test_drive():
    ok, stuck = {"queue": 4, "stuck": False}, {"queue": 9, "stuck": True}
    assert health.drive(True, [ok, ok]).level == OK
    assert health.drive(True, [ok, stuck]).level == WARN
    assert health.drive(True, [stuck] * 3 + [ok] * 4).level == WARN  # трое, но меньше половины
    assert health.drive(True, [stuck] * 3 + [ok] * 3).level == BAD
    assert health.drive(True, []).level == NONE and health.drive(False, [ok]).level == BAD


@pytest.mark.parametrize("seen, cron, want", [
    (0, 3600, OK), (DAY, 3600, OK), (DAY + 1, 3600, WARN), (3 * DAY + 1, 3600, BAD), (0, 2 * DAY + 1, WARN),
    (0, 3 * DAY + 1, BAD), (None, None, NONE), (0, None, NONE), (-heirs.CLOCK_SKEW - 1, 0, NONE)])
def test_keeper(seen, cron, want):
    """Аргументы — сколько секунд назад хранитель отвечал и проверял сроки."""
    got = health.keeper(True, None if seen is None else NOW - seen, None if cron is None else (NOW - cron) * 1000, NOW)
    assert got.level == want
    assert health.keeper(False, None, None, NOW).level == WARN


def test_mail():
    def level(configured, failed=0, streak=0):
        return health.mail(configured, {"failed": failed, "streak": streak, "waiting": 0}).level

    assert [level(True), level(True, 1, 1), level(True, 3, 3), level(True, 5, 0)] == [OK, WARN, BAD, WARN]
    assert level(False) == WARN and level(None) == NONE


@pytest.mark.parametrize("rows, want", [
    ([row()], (OK, "ok")), ([row(errors=7)], (OK, "ok")),  # давние ошибки после удачного запуска — не повод
    ([row(), row(fails=1, errors=1)], (WARN, "failed")), ([row(fails=3, errors=3)], (BAD, "failing")),
    ([row(running=True, busy=1800)], (OK, "ok")), ([row(running=True, busy=1801)], (WARN, "long")),
    ([row(late=120)], (OK, "ok")), ([row(late=121)], (BAD, "late")),
    ([row(done=False, runs=0)], (IDLE, "none")), ([row(), row(done=False, runs=0)], (OK, "ok")),
    ([row(done=False, late=500)], (BAD, "late"))])
def test_loop(rows, want):
    got = health.loop(rows)
    assert (got.level, got.key) == want


def test_dispatcher_snapshot_counts_fails_in_a_row():
    """Сбои подряд обнуляет удачный шаг, общий счёт ошибок остаётся; опоздание видно, пока диспетчер стоит."""
    d, plan = Dispatcher(), [True, True, False]

    async def step():
        if plan.pop(0):
            raise RuntimeError("x")

    d.add("system", LoopSpec("t", step, 60), now=d._now() - 500)
    assert d.snapshot()[0]["late"] >= 499 and not d.snapshot()[0]["done"]

    async def go():
        seen = []
        for _ in range(3):
            d._start(d._loops[0])
            assert d.snapshot()[0]["late"] == 0
            await d._loops[0].task
            seen.append((d.snapshot()[0]["fails"], d.snapshot()[0]["errors"], d.snapshot()[0]["done"]))
        return seen

    assert run(go()) == [(1, 1, True), (2, 2, True), (0, 2, True)]


# --- резервные копии -------------------------------------------------------------------------------------------

def test_copies_reads_result_not_attempt(tmp_path):
    """Время — у последней записанной копии: сбой записи его не сдвигает, пропавший объект виден, содержимое не
    скачивается."""
    store, now = MemStore(), [NOW]
    c = copies.Copies(store, 300, clock=lambda: now[0])
    snaps = snapshot.Snapshots(store, now=lambda: datetime.fromtimestamp(now[0], timezone.utc))
    (tmp_path / "x").write_text("дневник")

    def check():
        run(c.step())
        return c.view()

    assert c.view()["checked"] is None and check()["state"] == "missing"
    name = run(snaps.save(tmp_path))
    got = check()
    assert got["state"] == "found" and got["age"] < 1 and got["error"] == ""

    now[0] += 400
    real, store.put = store.put, None  # запись в бакет не удалась: супервизор пробовал, копии нет
    with pytest.raises(TypeError):
        run(snaps.save(tmp_path))
    store.put = real
    assert 400 <= check()["age"] < 401

    asked, real_get = [], store.get

    async def get(name):
        asked.append(name)
        return await real_get(name)

    store.get = get
    check()
    assert asked == [snapshot.LATEST]  # сам снимок не читаем
    del store.objects[name]
    assert check()["state"] == "lost"


def test_copies_failed_check_keeps_last_result(caplog):
    store, now = MemStore(), [NOW]
    c = copies.Copies(store, 300, clock=lambda: now[0])
    run(c.step())
    store.objects[snapshot.LATEST] = (json.dumps({"object": "snapshots/секрет"}).encode(), 1)
    now[0] += 100
    run(c.step())  # чужое имя — не время копии
    v = c.view()
    assert v["state"] == "missing" and v["checked"] == 100 and v["error"] == "AttributeError"
    assert "секрет" not in caplog.text


def test_copies_only_in_confidential_machine():
    env = {"VETKA_KEY_PROJECT": "p", "VETKA_KEY_PROJECT_NUMBER": "1"}
    assert copies.from_env(None, env) is None and copies.from_env(None, {"VETKA_CONFIDENTIAL": "1"}) is None
    c = copies.from_env(None, {**env, "VETKA_CONFIDENTIAL": "1"})
    assert isinstance(c.store, tee.Google) and c.every == 300 and c.loop_spec().name == "copies"
    assert copies.from_env(None, {**env, "VETKA_CONFIDENTIAL": "1", "VETKA_SNAPSHOT_MINUTES": "10"}).every == 600


# --- учёт вызовов ----------------------------------------------------------------------------------------------

def _call(watch, result):
    async def call():
        if isinstance(result, BaseException):
            raise result
        return result

    async def go():
        try:
            return await watch.run(call())
        except type(result) as e:
            assert e is result  # исключение доходит до вызывающего как было

    return run(go())


def test_watch(env):
    clock = env.clock
    w = health.Watch(env.control, "health_ai", AdvisorError, clock=clock)
    assert _call(w, "ответ") == "ответ" and w.state["ok_at"] == clock()
    for e, reason in ((AdvisorError("HTTP 500"), "error"), (ModelQuota(), "quota"),
                      (ModelUnavailable("m", "claude", "key"), "key")):
        _call(w, e)
        assert w.state["reason"] == reason
    assert w.state["fails"] == 3
    _call(w, ValueError("наша ошибка"))
    assert w.state["fails"] == 3
    again = health.Watch(env.control, "health_ai", AdvisorError, clock=clock)  # перезапуск процесса
    assert again.state == w.state and set(again.state) == {"ok_at", "fails", "reason"}
    _call(again, "ок")
    assert health.Watch(env.control, "health_ai", AdvisorError).state["fails"] == 0


def test_watch_ignores_bad_file_and_db_error(env, monkeypatch):
    w = env.b.shared.voice
    _call(w, TranscribeError("HTTP 400"))
    assert not w.state.get("fails")
    _call(w, TranscribeQuota())
    assert w.state["reason"] == "quota"
    monkeypatch.setattr(env.control, "set_state", lambda *a: 1 / 0)
    assert _call(w, "текст") == "текст"  # сбой учёта вызов не роняет


def test_watch_cancel_is_not_a_fail(env):
    w = env.b.shared.ai

    async def go():
        t = asyncio.create_task(w.run(asyncio.sleep(60)))
        await asyncio.sleep(0)
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)

    run(go())
    assert not w.state.get("fails") and "ok_at" not in w.state


def test_poller_liveness(env):
    p = box_mod.Poller(env.tg, env.control, env.registry.route)
    assert p.liveness() == {"up": None, "ok": None, "stuck": 0.0}

    async def go():
        stop = asyncio.Event()
        t = asyncio.create_task(p.run(stop))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if p.liveness()["ok"] is not None:
                break
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)

    run(go())
    live = p.liveness()
    assert live["ok"] is not None and live["ok"] <= live["up"]
    p.pending, p._stuck = {7}, (7, p._up_at - 500, True)
    assert p.liveness()["stuck"] >= 500
    p.pending = set()
    assert p.liveness()["stuck"] == 0.0


def test_mail_stats(env):
    c = env.control
    c.clock = env.clock

    def add(i, status, error=None):
        mid = c.mail_add("admin", "a@example.org", "s", "b", f"k{i}", "queued")["id"]
        if status != "queued":
            c.mail_set(mid, status, error=error)

    assert c.mail_stats(0) == {"failed": 0, "streak": 0, "waiting": 0}
    for i, (status, error) in enumerate((("failed", "http_500"), ("accepted", None), ("failed", "http_500"),
                                         ("failed", "stale"), ("queued", None))):
        add(i, status, error)
    assert c.mail_stats(0) == {"failed": 2, "streak": 1, "waiting": 1}
    assert c.mail_stats(env.clock() + 1)["failed"] == 0


# --- страница --------------------------------------------------------------------------------------------------

class Live:
    """Опрос Telegram для страницы: только `liveness` и `denied`."""
    denied = False

    def __init__(self, **kw):
        self.kw = {"up": 900, "ok": 20, "stuck": 0, **kw}

    def liveness(self):
        return self.kw


class MailOn:
    class queue:
        configured = True

    @staticmethod
    def alias(uid):
        return "—"


class Copied:
    """Резервные копии для страницы: только `view`."""

    def __init__(self, **over):
        self.over = over

    def view(self):
        return copy_view(**self.over)


def green(env, monkeypatch):
    """Все показатели в норме."""
    env.registry.poller = Live()
    env.b.shared.drive = object()
    env.b.shared.copies = Copied()
    env.b.shared.ai.state = {"ok_at": NOW - 60, "fails": 0}
    env.b.shared.voice.state = {"ok_at": NOW - 60, "fails": 0}
    env.b.shared.asr.watch.state = {"ok_at": NOW - 60, "fails": 0}
    monkeypatch.setattr(asr, "installed", lambda: True)
    env.admin.keeper_configured = True
    env.control.set_state("keeper_seen", NOW - 60)
    env.control.set_state("keeper_reply", {"cron_ms": (NOW - 3600) * 1000})
    env.admin.notify = MailOn
    snap = [row(), row(name="mail", label="system")]
    monkeypatch.setattr(env.admin, "_snapshot", lambda: snap)
    return snap


def lights(html: str) -> list[str]:
    return re.findall(r'<div class="item lv-(\w+) ', html)


def total(html: str) -> str:
    return re.search(r'<div class="total lv-(\w+) ', html).group(1)


def nav_light(html: str) -> str:
    return re.search(r'href="/health-view".*?<span class="light lv-(\w+) ', html).group(1)


def words(html: str, level: str) -> int:
    return len(re.findall(rf'<span class="word [^"]*">{re.escape(admin.HEALTH_LEVEL[level])}</span>', html))


def test_page_green(env, monkeypatch):
    green(env, monkeypatch)
    html = env.get("/health-view")[1]
    assert total(html) == nav_light(html) == "ok" and set(lights(html)) == {"ok"} and len(lights(html)) == 11
    assert admin._T["HEALTH_TOTAL"]["ok"] in html and admin._T["HEALTH_LOOK_H"] not in html
    assert words(html, "ok") == 11  # цвет всегда со словом
    assert admin._T["HEALTH_BLIND"] in html
    assert admin._T["HEALTH_LOOPS_OK"].format(n=2) in html
    # знак и плашка не наследуют общий стиль предупреждений `.warn`
    assert not re.search(r'class="(?:light|total|item) (?:ok|warn|bad|none)"', html)


def test_page_yellow_first_and_counted(env, monkeypatch):
    snap = green(env, monkeypatch)
    snap[0].update(fails=1, errors=1, last_error="TimeoutError")
    env.registry.poller = Live(ok=200)
    html = env.get("/health-view")[1]
    assert total(html) == nav_light(html) == "warn"
    assert lights(html)[:3] == ["warn", "warn", "ok"]
    assert admin._T["HEALTH_TOTAL"]["warn"].format(count=admin._T["HEALTH_COUNT"][1].format(n=2)) in html
    assert html.count(admin._T["HEALTH_TODO"]) == 2 and "TimeoutError" in html


def test_page_red_names_what_is_broken(env, monkeypatch):
    green(env, monkeypatch)
    env.b.shared.ai.state = {"ok_at": NOW, "fails": 1, "reason": "quota"}
    env.admin.keeper_configured = False
    html = env.get("/health-view")[1]
    assert total(html) == nav_light(html) == "bad" and lights(html)[:3] == ["bad", "warn", "ok"]
    assert admin._T["HEALTH_TOTAL"]["bad"].format(names=admin.HEALTH_ITEMS["ai"]["title"]) in html
    assert admin._T["HEALTH_MORE_LOOK"].format(count=admin._T["HEALTH_COUNT"][0].format(n=1)) in html


def test_page_stop_is_red(env, monkeypatch):
    green(env, monkeypatch)
    env.control.set_stop(True)
    html = env.get("/health-view")[1]
    assert total(html) == "bad" and lights(html)[0] == "bad"


def idle_note(n: int) -> str:
    return admin._T["HEALTH_IDLE"].format(count=admin.Admin._points(n))


@pytest.mark.parametrize("state", [{}, {"ok_at": NOW - 8 * DAY, "fails": 0}])
def test_page_nothing_to_check_yet_is_green_and_says_so(env, monkeypatch, state):
    """После перезапуска: задача ждёт срока, к ИИ и расшифровке никто не обращался — серые, итог зелёный и честно
    называет, сколько не проверено."""
    snap = green(env, monkeypatch)
    assert env.get("/health-view")[1].count('<details class="group"') == 1  # всё проверено: свёрнуты только задачи в норме
    snap[1].update(done=False, runs=0, due_in=2400)
    env.b.shared.ai.state = env.b.shared.voice.state = state
    html = env.get("/health-view")[1]
    assert total(html) == nav_light(html) == "ok" and lights(html).count("idle") == 3
    assert html.count(idle_note(3)) == 2 and admin._T["HEALTH_LOOK_H"] not in html  # в плашке и у группы
    assert words(html, "none") == 3
    snap[1].update(late=121)
    assert total(env.get("/health-view")[1]) == "bad"


def test_page_demand_without_answer_is_not_green(env, monkeypatch):
    """Записи ждут ИИ и расшифровку, а удачных вызовов нет — не «ещё не проверено»."""
    green(env, monkeypatch)
    db = env.b.guest.db
    env.b.shared.ai.state = env.b.shared.voice.state = {}
    eid = db.add_entry(day="2025-12-06", time="07:40", created=NOW - 400, tr_state="pending")
    assert env.b.guest.health()["asked"] == {"ai": None, "voice": NOW - 400}
    html = env.get("/health-view")[1]
    assert total(html) == "warn" and lights(html)[0] == "warn" and lights(html).count("idle") == 1
    monkeypatch.setattr(env.b.guest.budget, "blocked", lambda: True)  # ждут лимита человека, а не службу
    assert env.b.guest.health()["asked"]["voice"] is None
    monkeypatch.undo()
    db.update_entry(eid, tr_state="done", text="день")


@pytest.mark.parametrize("part", ["telegram", "keeper", "backups"])
def test_page_no_data_where_it_matters_is_not_green(env, monkeypatch, part):
    green(env, monkeypatch)
    if part == "telegram":
        env.registry.poller = Live(up=5, ok=None)
    elif part == "keeper":
        env.control.set_state("keeper_seen", None)
    else:
        env.b.shared.copies = None
    html = env.get("/health-view")[1]
    assert total(html) == nav_light(html) == "warn" and lights(html)[0] == "none"


def test_page_old_copy_is_red(env, monkeypatch):
    green(env, monkeypatch)
    env.b.shared.copies = Copied(age=7200)
    html = env.get("/health-view")[1]
    assert total(html) == nav_light(html) == "bad"
    assert admin._T["HEALTH_TOTAL"]["bad"].format(names=admin.HEALTH_ITEMS["backups"]["title"]) in html


def test_page_survives_broken_check(env, monkeypatch):
    """Показатель не посчитался — «нет данных», а не 500 и не зелёный; остальные разделы тоже открываются."""
    green(env, monkeypatch)
    env.registry.poller = object()
    status, html, _ = env.get("/health-view")
    assert status == 200 and lights(html)[0] == "none" and total(html) == "warn" and "AttributeError" in html
    assert env.get("/")[0] == 200


def test_light_in_menu_on_every_page_but_login(env, monkeypatch):
    green(env, monkeypatch)
    for path in ("/", "/people", "/settings", "/journal"):
        assert nav_light(env.get(path)[1]) == "ok", path
    assert '<span class="light' not in env.get("/login", auth=False)[1]  # без входа состояние не показываем


def test_few_stuck_diaries_without_number(env, monkeypatch):
    """Меньше `K_MIN` застрявших дневников — без точного числа, без id и ника."""
    green(env, monkeypatch)
    env.b.guest.db.set("outbox_fails", 10)
    html = env.get("/health-view")[1]
    assert total(html) == "warn" and reports.FEW in html.replace("&lt;", "<")
    assert not re.search(rf"(?<![\w.\-]){GUEST}(?![\w.\-])", html)
    env.b.guest.db.set("outbox_fails", 9)  # порог — как у сообщения человеку
    assert total(env.get("/health-view")[1]) == "ok"


def test_page_shows_when_checked_and_gets_stale(env, monkeypatch):
    """Время проверки — в поясе владельца; открытая страница через пять минут сама перестаёт быть зелёной."""
    green(env, monkeypatch)
    html = env.get("/health-view")[1]
    assert "06.12.2025" in html and "07:46" in html and "+2" in html  # NOW по Europe/Nicosia
    assert f">={admin.HEALTH_PAGE_STALE_MS}" in html and "classList.add('stale')" in html
    assert admin._T["HEALTH_OLD"] in html and b".stale .light {" in adminui.ASSETS["admin.css"]
