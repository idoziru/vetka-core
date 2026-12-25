"""LOG-26 этап 1: канарейка изоляции ящиков (LOG-25-fable §9, LOG-25-argon §2).

Уникальная строка ящика А не должна появиться у ящика Б: во входах подставной модели, в отправках Telegram в чат Б,
в журнале, в базе Б (дамп всех таблиц), в ответах мини-приложения Б, в поиске, памяти и портрете Б, на мосту
владельца. И наоборот. Плюс конкурентный сценарий (оба пишут одновременно через общий опрос и диспетчер), чужие
id в кнопках и мини-приложении, незнакомец и гость при общем стопе, «голос одного не держит другого», offset
при рестарте без потерь и дублей и статическая проверка, что `owner_id` не появляется в новых местах.
"""

import asyncio
import json
import logging
import time
import uuid
from pathlib import Path

import pytest

from logbot import box as box_mod
from logbot import echo as echo_mod
from logbot import marks, memory, portrait, texts
from logbot.box import Poller
from logbot.search import index_day
from logbot.telegram import Addressed
from fakes import ready_guest, run
from fakes import msg
from fakes import init_data

OWNER, GUEST = 111, 222
DAY = "2026-12-08"


def canary() -> str:
    return f"CANARY-{uuid.uuid4().hex}"


def say(uid: int, mid: int, **kw) -> dict:
    return msg(mid, sender=uid, chat_id=uid, **kw)


def seed(b, box, mark: str, entries: int = 1) -> None:
    """Данные человека со строкой `mark` везде, где их читает советчик, поиск, память, портрет и приложение."""
    base = 100 * box.uid
    for i in range(entries):
        run(box.bot.handle_update(say(box.uid, base + i, text=f"Сегодня думал о важном: {mark} запись {i}")))
    b.tg.files[f"V{box.uid}"] = f"голос {mark}".encode()
    run(box.bot.handle_update(say(box.uid, base + 50, voice={"file_id": f"V{box.uid}", "duration": 90})))
    run(box.drain())
    db = box.db
    day_text = f"## 09:14\nДень {mark}: гулял у моря, думал о будущем\n"
    db.x("INSERT OR REPLACE INTO days(day, text, modified_ms) VALUES(?,?,1)", DAY, day_text)
    db.x("INSERT OR REPLACE INTO days(day, text, modified_ms) VALUES(?,?,1)", "2025-12-12", f"## 10:00\nГод назад {mark}\n")
    index_day(db, DAY, day_text)
    index_day(db, "2025-12-12", f"## 10:00\nГод назад {mark}\n")
    db.x("INSERT OR IGNORE INTO emb(hash, vec) SELECT hash, ? FROM chunks", b"\0" * 4)  # строки прежних эмбеддингов
    eid = db.one("SELECT max(id) AS m FROM entries")["m"]
    now = time.time()
    from logbot import card
    card.add(db, "plan", f"нить {mark}", source=card.SAID, src=[eid], confirmed=DAY, now=now, mark_files=False)
    card.add(db, "unknown", f"семя {mark}", source=card.COUNTED, src=[eid], confirmed=DAY, now=now, mark_files=False)
    card.add(db, "goal", f"портрет {mark}", source=card.COUNTED, src=[eid], confirmed=DAY,
             meta={"old_cat": "values", "day": DAY, "time": "09:14"}, now=now, mark_files=False)
    db.x("INSERT OR REPLACE INTO audio_chapters(entry_id, title, created) VALUES(?,?,?)", eid, f"глава {mark}", now)
    db.add_review(DAY, DAY, f"<b>Разбор</b> {mark}", now)


def dump(db) -> str:
    """Все строки всех таблиц базы ящика."""
    out = []
    for (name,) in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'"):
        try:
            rows = db.conn.execute(f'SELECT * FROM "{name}"').fetchall()
        except Exception:
            continue
        out.extend(repr(tuple(r)) for r in rows)
    return "\n".join(out)


def sent_to(tg, chat_id: int) -> str:
    parts = [m["text"] for m in tg.sent if m["chat_id"] == chat_id]
    parts += [e["text"] for e in tg.edits if e["chat_id"] == chat_id]
    parts += [repr(v["ogg"]) for v in tg.voices if v["chat_id"] == chat_id]
    parts += [json.dumps(m.get("reply_markup"), ensure_ascii=False) for m in tg.sent if m["chat_id"] == chat_id]
    return "\n".join(parts)


async def exercise(b, box, own_mark: str) -> list:
    """Все пути, которые читают данные ящика: отклик, задачи советчика (вопрос, разбор, темы), сообщения первым,
    поиск, память, портрет, мини-приложение, /status. → ответы для проверки. («В этот день», озвучка и поиск
    по смыслу удалены на этапе 5 LOG-26.)"""
    out = []
    await box.bot.handle_update(say(box.uid, 900 + box.uid % 7,
                                    text=f"Новая длинная запись для отклика {own_mark} про работу и дом"))
    await box.bot.drain()
    box.echo.clock = lambda: time.time() + echo_mod.SILENCE_LONG + 5
    await box.echo.tick()
    week = {"start": "2026-12-02", "end": DAY}
    for kind, params in (("ask", {"question": "что было с морем?"}), ("review", week), ("topics", {})):
        await box.jobs.start(kind, params, period="week" if kind == "review" else "")
        await box.jobs.drain()
    out.append(await box.proactive.preview(model=True))
    await box.proactive.tick()
    out.append(box.search.words("CANARY"))
    out.append(memory.snapshot(box.db, box.miniapp._today()))
    out.append(portrait.render(box.db))
    for action in ("info", "status", "ask_invite"):
        r = await box.miniapp.process({"init_data": init_data(uid=box.uid, auth=time.time()), "action": action},
                                      time.time())
        out.append(r.text)
    await box.bot.handle_update(say(box.uid, 990, text="/status"))
    await box.drain()
    await box.outbox.step()
    return out


@pytest.mark.parametrize("src,dst", [("guest", "owner"), ("owner", "guest")])
def test_canary_does_not_leak(two_boxes, caplog, src, dst):
    b = two_boxes
    a, z = getattr(b, src), getattr(b, dst)
    mark_a, mark_z = canary(), canary()
    with caplog.at_level(logging.DEBUG):
        seed(b, a, mark_a, entries=3)
        seed(b, z, mark_z)
        b.model.inputs.clear()
        answers = run(exercise(b, z, mark_z))
    inputs = b.model.texts()
    assert inputs and any(mark_z in t for t in inputs)  # пути Б правда читали данные Б (проверка не пустая)
    assert not [t for t in inputs if mark_a in t]
    assert mark_z in sent_to(b.tg, z.uid) and mark_a not in sent_to(b.tg, z.uid)
    assert mark_a not in json.dumps(answers, ensure_ascii=False, default=str)
    assert mark_a not in dump(z.db) and mark_z in dump(z.db)
    assert all(mark_a not in p.read_bytes().decode(errors="replace") for p in z.cfg.media_dir.rglob("*") if p.is_file())
    bridge = json.dumps([b.bridge.files, {k: v.decode(errors="replace") for k, v in b.bridge.blobs.items()},
                         [c for c in b.bridge.calls]], ensure_ascii=False, default=str)
    assert mark_z in bridge if dst == "owner" else True
    if src == "guest":  # у гостя моста нет: его данные не уходят на Диск владельца
        assert mark_a not in bridge
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "CANARY" not in logs


def test_canary_concurrent(two_boxes, caplog, monkeypatch):
    """Оба человека одновременно пишут текст и голос через общий опрос; диспетчер крутит циклы обоих ящиков,
    задачи советчика идут параллельно. Ни один вход модели, ответ или база не смешивают строки А и Б."""
    # Дата сообщений теста — 2026-12-08, а часы настоящие: без этого подметание голоса гостя (срок 24 ч, этап 4)
    # на медленном CI удаляло голос до расшифровки. Канарейка проверяет изоляцию, а не срок голоса.
    monkeypatch.setattr("logbot.outbox.VOICE_TTL", 10 ** 9)
    b = two_boxes
    ma, mb = canary(), canary()
    own, guest = b.owner, b.guest
    b.tg.files.update({"VA": f"голос {ma}".encode(), "VB": f"голос {mb}".encode()})
    ups = []
    for i in range(4):
        ups.append(say(GUEST, 10 + 4 * i, text=f"Запись гостя {ma} номер {i} про море и работу"))
        ups.append(say(OWNER, 11 + 4 * i, text=f"Запись владельца {mb} номер {i} про дом и семью"))
        ups.append(say(GUEST, 12 + 4 * i, voice={"file_id": "VA", "duration": 5}))
        ups.append(say(OWNER, 13 + 4 * i, voice={"file_id": "VB", "duration": 5}))
    b.tg.updates = ups

    async def go():
        stop = asyncio.Event()
        poller = Poller(b.tg, b.control, b.registry.route, mirror=own.db)
        tasks = [asyncio.create_task(poller.run(stop)), asyncio.create_task(b.dispatcher.run(stop))]
        def ready():  # опрос дошёл до конца и голос обоих расшифрован: отклик ждёт расшифровки пачки
            return b.control.get_state("tg_offset") == 26 and all(
                box.db.one("SELECT count(*) AS n FROM entries WHERE tr_state='done'")["n"] == 4 for box in (own, guest))

        for _ in range(3000):  # до 30 с: на медленном CI полный прогон не успевал за 3 с, и отклика не было
            if ready():
                break
            await asyncio.sleep(0.01)
        for box, mark in ((own, mb), (guest, ma)):
            box.echo.clock = lambda: time.time() + echo_mod.SILENCE_LONG + 5
        await asyncio.gather(own.echo.tick(), guest.echo.tick(),
                             own.jobs.start("ask", {"question": "о чём я писал?"}),
                             guest.jobs.start("ask", {"question": "о чём я писал?"}),
                             own.jobs.start("review", {"start": "2026-12-02", "end": DAY}, period="week"),
                             guest.jobs.start("review", {"start": "2026-12-02", "end": DAY}, period="week"))
        budgets = (own.budget._reserved, guest.budget._reserved, own.budget is not guest.budget)
        await asyncio.gather(own.jobs.drain(), guest.jobs.drain())
        await asyncio.sleep(0.3)
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(own.drain(), guest.drain())
        return budgets

    with caplog.at_level(logging.DEBUG):
        budgets = run(go())
    assert budgets[2] and own.jobs is not guest.jobs and own.jobs.lock is not guest.jobs.lock
    assert b.control.get_state("tg_offset") == 26
    assert own.db.one("SELECT count(*) AS n FROM entries WHERE source='tg'")["n"] == 8
    assert guest.db.one("SELECT count(*) AS n FROM entries WHERE source='tg'")["n"] == 8
    inputs = b.model.texts()
    assert any(ma in t for t in inputs) and any(mb in t for t in inputs)
    assert not [t for t in inputs if ma in t and mb in t]  # ни один вызов модели не видит обоих
    assert ma not in sent_to(b.tg, OWNER) and mb not in sent_to(b.tg, GUEST)
    assert mb in sent_to(b.tg, OWNER) and ma in sent_to(b.tg, GUEST)
    assert ma not in dump(own.db) and mb not in dump(guest.db)
    assert all(m["chat_id"] in (OWNER, GUEST) for m in b.tg.sent)
    assert own.budget._reserved == 0 and guest.budget._reserved == 0
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "CANARY" not in logs and str(GUEST) not in logs


def test_foreign_callback_and_ids(two_boxes):
    """Кнопки и мини-приложение Б с id записей, разборов, задач и портрета А — «не найдено», текста А нет."""
    b = two_boxes
    ma, mb = canary(), canary()
    seed(b, b.guest, ma, entries=6)  # у А id больше, чем у Б
    seed(b, b.owner, mb)
    g, own = b.guest, b.owner
    from logbot import card
    for i in range(3):  # у А и разборов, и строк карточки больше
        g.db.add_review(DAY, DAY, f"<b>Разбор {i}</b> {ma}", time.time())
        card.add(g.db, "goal", f"портрет {i} {ma}", source=card.COUNTED, src=[1], confirmed=DAY,
                 meta={"old_cat": "values", "day": DAY, "time": "09:14"}, now=1, mark_files=False)
    a_entry = g.db.one("SELECT max(id) AS m FROM entries")["m"]
    a_review = g.db.recent_reviews()[0]["id"]
    a_portrait = g.db.one("SELECT max(id) AS m FROM card")["m"]
    assert own.db.entry(a_entry) is None and own.db.review(a_review) is None
    assert own.db.one("SELECT 1 FROM card WHERE id=?", a_portrait) is None
    run(g.jobs.start("ask", {"question": "вопрос А"}))
    run(g.jobs.drain())
    a_job = next(iter(g.db.get("advisor_jobs")))
    before = len(b.tg.sent)

    def press(data):
        return {"update_id": 5000, "callback_query": {
            "id": "cb", "data": data, "from": {"id": OWNER},
            "message": {"message_id": 1, "text": "x", "chat": {"id": OWNER, "type": "private"}}}}

    for data in (f"src:{a_entry}", f"say:{a_review}", f"dia:{a_review}", f"rt:{a_job}", "delete:yes:zzz",
                 f"letter:save:{a_job}"):
        run(own.bot.handle_update(press(data)))
    answers = [x["text"] for x in b.tg.answers]
    assert texts.SOURCE_GONE in answers and texts.FEATURE_OFF in answers  # «say:» удалена на этапе 5
    now = time.time()
    outs = []
    for body in ({"action": "source", "id": a_entry}, {"action": "resend", "id": a_review},
                 {"action": "portrait_wrong", "id": a_portrait},
                 {"action": "portrait_forget", "id": a_portrait}):
        r = run(own.miniapp.process({"init_data": init_data(uid=OWNER, auth=now), **body}, now))
        outs.append(json.loads(r.text))
    assert outs[0]["message"] == texts.SOURCE_GONE and not outs[0]["ok"]
    assert not outs[2]["ok"] and not outs[3]["ok"]
    assert g.db.one("SELECT 1 FROM card WHERE id=?", a_portrait) is not None  # чужая карточка не тронута
    new = b.tg.sent[before:]
    assert all(m["chat_id"] == OWNER for m in new) and ma not in sent_to(b.tg, OWNER)
    assert own.miniapp.t.REVIEW_GONE in [m["text"] for m in new]  # LOG-40: ящик 111 — гостевой, тексты на «вы»
    assert b.tg.voices == [] or all(ma.encode() not in v["ogg"] for v in b.tg.voices)
    # initData А в мини-приложении Б — 401 (вторая защита); маршрутизатор отдаёт А только ящик А
    r = run(own.miniapp.process({"init_data": init_data(uid=GUEST, auth=now), "action": "info"}, now))
    assert r.status == 401
    assert b.registry.route(GUEST) is g and b.registry.route(OWNER) is own


def test_router_uid_selects_box(two_boxes):
    """`MiniAppRouter` по подписанному uid отдаёт данные только своего ящика."""
    from aiohttp import web as aioweb

    from logbot.miniapp import MiniAppRouter
    from webenv import client_for

    b = two_boxes
    ma, mb = canary(), canary()
    seed(b, b.guest, ma)
    seed(b, b.owner, mb)

    def route(uid):
        box = b.registry.route(uid)
        return box.miniapp if box else None

    router = MiniAppRouter(route, b.cfg.telegram_token, b"")

    async def go():
        app = aioweb.Application()
        router.add_routes(app)
        c = await client_for(app)
        try:
            out = {}
            for uid in (OWNER, GUEST, 333):
                r = await c.post("/app/api/action", json={"init_data": init_data(uid=uid, auth=time.time()),
                                                          "action": "info"})
                out[uid] = (r.status, await r.text())
            b.control.set_setting("stop", True)
            r = await c.post("/app/api/action", json={"init_data": init_data(uid=GUEST, auth=time.time()),
                                                      "action": "info"})
            out["stopped"] = r.status
            return out
        finally:
            await c.close()

    out = run(go())
    assert out[OWNER][0] == 200 and mb in out[OWNER][1] and ma not in out[OWNER][1]
    assert out[GUEST][0] == 200 and ma in out[GUEST][1] and mb not in out[GUEST][1]
    assert out[333][0] == 401 and out["stopped"] == 401


def test_stranger_gets_refusal(two_boxes, caplog):
    """LOG-26 этап 2: апдейты без ящика идут в шлюз допуска. Незнакомец получает вежливый отказ (раньше — молчание),
    гость с ящиком при общем стопе — ответ шлюза, а не своего ящика (записи нет); группа — молча, в журнале только
    счётчик. Offset сдвинут; в журнале нет id."""
    from logbot import access
    from logbot.metrics import Metrics

    b = two_boxes
    b.control.set_setting("stop", True)
    gate = access.Gate(Addressed(b.tg, b.control.owner_uid), b.control, b.cfg.tz, Metrics(b.control, b"k" * 32))
    b.tg.updates = [say(999, 1, text="/start"), say(GUEST, 2, text="я гость"),
                    {"update_id": 3, "callback_query": {"id": "c", "data": "here:", "from": {"id": 999},
                                                        "message": {"chat": {"id": 999, "type": "private"}}}},
                    {"update_id": 4, "message": {"message_id": 4, "date": 1, "chat": {"id": 5, "type": "group"},
                                                 "from": {"id": 999}}}]

    async def go():
        p = Poller(b.tg, b.control, b.registry.route, mirror=b.owner.db, gate=gate)
        task = asyncio.create_task(p.run(asyncio.Event()))
        for _ in range(100):
            if b.control.get_state("tg_offset") == 5:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return p.dropped

    with caplog.at_level(logging.INFO):
        dropped = run(go())
    assert dropped == 1 and b.control.get_state("tg_offset") == 5 and b.control.get_state("gate_last_update") == 3
    assert [(m["chat_id"], m["text"]) for m in b.tg.sent] == [(999, access.stranger_text()), (GUEST, access.T_STOPPED)]
    assert b.tg.reactions == [] and b.tg.answers == [{"id": "c", "text": ""}]
    assert b.guest.db.one("SELECT count(*) AS n FROM entries")["n"] == 0
    assert b.owner.db.one("SELECT count(*) AS n FROM entries")["n"] == 0
    assert b.model.inputs == []
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "999" not in logs and str(GUEST) not in logs and "update dropped: no box (1 total)" in logs


def _invite(box) -> dict:
    """Приглашение «Спросить дневник» в чате человека: reply на него голосом — вопрос с расшифровкой в опросе."""
    now = time.time()
    marks.mark_invite(box.db, [7000], now)
    marks.remember(box.db, [7000], "ask_invite", "", now, now)
    return {"message_id": 7000, "from": {"id": 1}, "text": "приглашение"}


def test_voice_of_b_does_not_block_a(two_boxes):
    """Голосовой вопрос Б расшифровывается внутри обработки (до 300 с) — текст А обрабатывается и подтверждается
    (границей offset для своего апдейта и `tg_last_update`) до того, как расшифровка Б отпущена."""
    b = two_boxes
    own, guest = b.owner, b.guest
    gate = asyncio.Event()
    b.model.gates["голос Б долгий"] = gate
    b.tg.files["VB"] = "голос Б долгий".encode()
    invite = _invite(own)
    b.tg.updates = [say(OWNER, 1, voice={"file_id": "VB", "duration": 200}, reply_to_message=invite),
                    say(GUEST, 2, text="Текст А, пока Б говорит долго")]

    async def go():
        p = Poller(b.tg, b.control, b.registry.route, mirror=own.db)
        task = asyncio.create_task(p.run(asyncio.Event()))
        for _ in range(200):
            if guest.db.get("tg_last_update") == 2:
                break
            await asyncio.sleep(0.01)
        state = (guest.db.get("tg_last_update"), guest.db.one("SELECT count(*) AS n FROM entries")["n"],
                 own.db.get("tg_last_update"), gate.is_set(), b.control.get_state("tg_offset"), set(p.pending))
        gate.set()
        for _ in range(200):
            if own.db.get("tg_last_update") == 1:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.gather(own.drain(), guest.drain())
        return state

    a_done, a_entries, b_done, released, offset, pending = run(go())
    assert a_done == 2 and a_entries == 1 and b_done is None and not released
    assert offset == 1 and pending == {1}  # граница держится на голосе Б: при падении он придёт снова
    assert own.db.get("tg_last_update") == 1 and b.control.get_state("tg_offset") == 3


def test_offset_restart_no_loss_no_dup(two_boxes):
    """А(1), Б(2, долгий), А(3). Процесс падает на долгом: граница = 2. Новый опрос на той же БД обрабатывает 2 и не
    дублирует 1 и 3 (`tg_last_update`)."""
    b = two_boxes
    own, guest = b.owner, b.guest
    gate = asyncio.Event()
    b.model.gates["голос Б при рестарте"] = gate
    b.tg.files["VB"] = "голос Б при рестарте".encode()
    invite = _invite(own)
    b.tg.updates = [say(GUEST, 1, text="Первая запись А до рестарта"),
                    say(OWNER, 2, voice={"file_id": "VB", "duration": 200}, reply_to_message=invite),
                    say(GUEST, 3, text="Вторая запись А до рестарта")]

    async def first():
        p = Poller(b.tg, b.control, b.registry.route, mirror=own.db)
        task = asyncio.create_task(p.run(asyncio.Event()))
        for _ in range(200):
            if guest.db.get("tg_last_update") == 3 and b.control.get_state("tg_offset") == 2:
                break
            await asyncio.sleep(0.01)
        task.cancel()  # рестарт посреди расшифровки Б
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.gather(own.drain(), guest.drain())

    async def second():
        gate.set()
        p = Poller(b.tg, b.control, b.registry.route, mirror=own.db)
        assert p.offset == 2
        task = asyncio.create_task(p.run(asyncio.Event()))
        for _ in range(200):
            if b.control.get_state("tg_offset") == 4:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.gather(own.drain(), own.jobs.drain(), guest.drain())

    run(first())
    assert b.control.get_state("tg_offset") == 2 and own.db.get("tg_offset") == 2
    assert own.db.get("tg_last_update") is None and guest.db.get("tg_last_update") == 3
    run(second())
    assert b.control.get_state("tg_offset") == 4 and own.db.get("tg_offset") == 4
    assert guest.db.one("SELECT count(*) AS n FROM entries")["n"] == 2  # 1 и 3 не задвоились
    assert own.db.one("SELECT count(*) AS n FROM entries WHERE tg_msg_id=2")["n"] == 1  # 2 обработан один раз


def test_journal_has_no_ids(two_boxes, caplog):
    """Ошибка в ящике гостя: строка журнала `box guest: …` без uid и каталога ящика, процесс и владелец живут."""
    b = two_boxes
    guest_dir = b.control.person(GUEST).box_dir.split("/")[1]

    async def boom(upd):
        raise RuntimeError(f"упал {GUEST} {guest_dir} crisis")

    b.guest.bot.handle_update = boom
    b.tg.updates = [say(GUEST, 1, text="гость"), say(OWNER, 2, text="Владелец пишет дальше как обычно")]

    async def go():
        p = Poller(b.tg, b.control, b.registry.route, mirror=b.owner.db)
        task = asyncio.create_task(p.run(asyncio.Event()))
        for _ in range(200):
            if b.control.get_state("tg_offset") == 3:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await b.owner.drain()

    with caplog.at_level(logging.DEBUG):
        run(go())
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "box guest: update: RuntimeError" in logs
    assert str(GUEST) not in logs and guest_dir not in logs and "crisis" not in logs
    assert b.owner.db.one("SELECT count(*) AS n FROM entries")["n"] == 1


def test_journal_has_no_ids_gate(two_boxes, caplog):
    """LOG-26 этап 2: путь шлюза — заявка, одобрение кнопкой владельца, согласие, онбординг, привязка ника, отказ,
    /forget — в журнале ни id, ни ника, ни слова-псевдонима, ни имени, ни страны."""
    from logbot import access
    from logbot.metrics import Metrics

    b = two_boxes
    b.control.set_setting("stop", True)
    gate = access.Gate(Addressed(b.tg, b.control.owner_uid), b.control, b.cfg.tz, Metrics(b.control, b"k" * 32))
    desk = access.Desk(gate)
    b.owner.bot.commands.update(desk.commands())
    b.owner.bot.callbacks["apl"] = desk.on_callback
    nick, name, country, guest2 = "hidden_nick", "Евлампия", "Гондурас", 777

    def upd(i, uid, text=None, data=None, username=None):
        frm = {"id": uid, "first_name": name, **({"username": username} if username else {})}
        chat = {"id": uid, "type": "private"}
        if data:
            return {"update_id": i, "callback_query": {"id": f"c{i}", "data": data, "from": frm,
                                                       "message": {"message_id": 900 + i, "text": "q", "chat": chat}}}
        return {"update_id": i, "message": {"message_id": i, "date": 1, "text": text, "from": frm, "chat": chat}}

    async def flow():
        await gate.handle(upd(1, 333, "/start apply"))
        note = b.tg.to(OWNER)[-1]
        word = note["reply_markup"]["inline_keyboard"][0][0]["callback_data"].split(":", 2)[2]
        await b.owner.bot.handle_update({"update_id": 2, "callback_query": {
            "id": "o", "data": f"apl:a:{word}", "from": {"id": OWNER},
            "message": {"message_id": note["message_id"], "text": note["text"], "chat": {"id": OWNER, "type": "private"}}}})
        for i, (text, data) in enumerate(((None, "acc:ok18"), (None, "acc:n:own"), (name, None), ("запись", None)), 3):
            await gate.handle(upd(i, 333, text, data))
        await b.owner.bot.handle_update(say(OWNER, 20, text=f"/invite @{nick}"))
        await gate.handle(upd(21, guest2, "/start", username=nick))
        await gate.handle(upd(22, 444, "/start"))
        await gate.handle(upd(23, guest2, "/forget"))
        await gate.handle(upd(24, guest2, data="acc:fg:yes"))
        return word

    with caplog.at_level(logging.DEBUG):
        word = run(flow())
    assert b.control.guest_ready(333) and b.control.profile(333).name == name  # LOG-47: страну vetka спросит позже
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "access: approve" in logs and "access: bind" in logs and "access: forget" in logs
    for secret in ("333", "444", str(guest2), nick, word, name, country):
        assert secret not in logs, secret
    owner_side = json.dumps(b.tg.to(OWNER), ensure_ascii=False)
    assert nick not in owner_side and name not in owner_side and "333" not in owner_side


# --- статическая проверка owner_id ----------------------------------------------------------

# Белый список: файл → число вхождений `owner_id`. Внутри ящика `cfg.owner_id` — адрес человека ящика (chat_id
# отправки) или проверка «свой личный чат»; в общем коде (main, box, control, loops, web, роутер мини-приложения)
# он не служит маршрутизацией. Новое место заставит явно обновить список и проверить его смысл.
OWNER_ID_ALLOWED = {
    "advisor.py": 2, "alerts.py": 4, "bot.py": 14, "box.py": 5, "config.py": 2, "echo.py": 3, "hints.py": 4,
    "importer.py": 3, "initdata.py": 3, "intake.py": 5, "jobs.py": 6, "main.py": 2, "miniapp.py": 5, "moments.py": 1, "proactive.py": 5,
    "reminders.py": 1, "selftest.py": 1,  # LOG-76: в мире проверки админа нет — `owner_id=0`
}  # proactive.py: 5 — ещё вечерний вопрос и «больше не буду спрашивать» в чат человека ящика (LOG-89)
# echo.py: 3 — в чат человека ящика: «отвечу позже» (`Echo._later`), правка и удаление своей строки (`_bare`, `_delete`)
BOX_CODE_LINES = {  # box.py: id человека в Config ящика и адрес уведомлений (LOG-40: функций владельца нет)
    "return dataclasses.replace(base, owner_id=person.uid, data_dir=base.data_dir / person.box_dir,",
    "await tg.send_message(cfg.owner_id, text)",
}


def _code_lines(text: str) -> list[str]:
    """Строки кода с `owner_id` без модульного докстринга."""
    body = text.split('"""', 2)[2] if text.lstrip().startswith('"""') else text
    return [ln.strip() for ln in body.splitlines() if "owner_id" in ln]


def test_owner_id_whitelist():
    root = Path(box_mod.__file__).parent
    counts = {}
    for p in sorted(root.glob("*.py")):
        n = p.read_text().count("owner_id")
        if n:
            counts[p.name] = n
    assert counts == OWNER_ID_ALLOWED
    # общий код: owner_id — только владелец из env в main и сборка ящика; маршрутизации по нему нет
    assert _code_lines((root / "main.py").read_text()) == [
        "seeded = control.admins_seed(cfg.owner_id, cfg.owner_email)",  # LOG-40: только роль админа; LOG-41: журнал
        "if not cfg.bot_tokens or not cfg.owner_id:"]
    assert set(_code_lines((root / "box.py").read_text())) == BOX_CODE_LINES
    for name in ("control.py", "loops.py", "web.py", "access.py", "metrics.py",  # этап 2: шлюз без owner_id
                 "gdrive.py",  # этап 3: Диск гостя — по uid человека, без owner_id
                 "admin.py", "reports.py", "oidc.py"):  # этап 8: владелец админки — control.owner_uid(); LOG-41 — вход Google
        assert "owner_id" not in (root / name).read_text(), name
    src = (root / "miniapp.py").read_text()
    assert "owner_id" not in src[src.index("class MiniAppRouter"):src.index("class MiniApp:")]
    poller = (root / "box.py").read_text()
    assert "owner_id" not in poller[poller.index("class Registry"):]


# --- LOG-26 этап 3: Google Диск гостя ---------------------------------------------------------------------------

def test_drive_isolation(cfg, tmp_path):
    """Два гостя с Дисками: токен и папка A не появляются в запросах клиента B и наоборот; state A не пишет
    в строку B; Google видит файлы каждого только под его токеном."""
    from logbot.db import Db
    from test_gdrive import drive_cfg, genv

    A, B = 501, 502

    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            for uid in (A, B):
                ready_guest(e.control, uid)
                await e.connect_guest(uid)
            e.google.requests.clear()
            dbs = {uid: Db(tmp_path / f"{uid}.db") for uid in (A, B)}
            for uid in (A, B):
                d = e.drive_for(uid, dbs[uid])
                await d.call("put_text", path=f"2026/{uid}.md", text=f"CANARY-{uid}")
                await d.call("grant", email=f"near{uid}@example.org", note="")
            for db in dbs.values():
                db.close()
            e.control.drive_disconnect(A)  # переподключение A: подключённому /google/start на Google не ведёт
            q = await e.to_google(A)
            status, _ = await e.callback(state=q["state"], code=e.google.issue_code(A))
            await e.say(A)
            links = {uid: e.control.drive_get(uid) for uid in (A, B)}
            return e.google.requests, links, {uid: e.google.tree(uid) for uid in (A, B)}, status, \
                {uid: e.tokens.refresh_token(uid) for uid in (A, B)}

    requests, links, trees, status, refresh = run(go())
    assert links[A].folder_id != links[B].folder_id and refresh[A] != refresh[B]
    assert trees == {A: {f"2026/{A}.md": f"CANARY-{A}".encode()}, B: {f"2026/{B}.md": f"CANARY-{B}".encode()}}
    for r in requests:
        if r["uid"] is None:
            continue
        other = B if r["uid"] == A else A
        assert links[other].folder_id not in json.dumps(r, ensure_ascii=False), r
        assert str(other) not in r["token"]
    assert status == 200 and links[B].connected  # callback A оставил строку B как была


def test_journal_has_no_ids_drive(cfg, tmp_path, caplog):
    from test_gdrive import GUEST, drive_cfg, erase_now, genv

    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            with caplog.at_level(logging.DEBUG):
                await e.connect_guest()
                await e.gate.handle({"update_id": 1, "callback_query": {
                    "id": "c", "data": "acc:fg:yes", "from": {"id": GUEST},
                    "message": {"message_id": 5, "text": "?", "chat": {"id": GUEST, "type": "private"}}}})
                await erase_now(e)  # этап 10: стирание через 7 дней
            return e.control.drive_get(GUEST)

    assert run(go()) is None
    logs = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("logbot"))
    assert "drive: connected" in logs and "access: forget" in logs
    assert str(GUEST) not in logs and "ya29" not in logs and "1//" not in logs and "SECRET" not in logs


def test_limit_and_sos_isolated(two_boxes, caplog):
    """LOG-26 этап 4: блок гостя не трогает ящик 111 (админ-гость, LOG-40 — с тем же лимитом гостя); /sos — по
    профилю каждого; в журнале нет id и сумм."""
    from logbot import helplines

    b = two_boxes
    with caplog.at_level(logging.DEBUG):
        b.control.limit_block(GUEST, b.shared.limits.period(GUEST))
        run(b.guest.bot.handle_update(say(GUEST, 1, text="запись гостя")))
        run(b.guest.bot.handle_update(say(GUEST, 2, text="/sos")))
        run(b.owner.bot.handle_update(say(OWNER, 3, text="запись владельца")))
        run(b.owner.bot.handle_update(say(OWNER, 4, text="/sos")))
        run(b.guest.drain())
        run(b.owner.drain())
    assert b.guest.db.one("SELECT count(*) AS n FROM entries")["n"] == 1  # LOG-51: текст сохранён, без отклика
    assert b.owner.db.one("SELECT count(*) AS n FROM entries")["n"] == 1
    assert b.tg.to(GUEST)[-1]["text"] == helplines.sos_text(b.guest.cfg.persona)
    assert b.tg.to(OWNER)[-1]["text"] == helplines.sos_text(b.owner.cfg.persona)
    assert not b.owner.budget.spent() and not b.owner.budget.blocked()
    assert b.control.conn.execute("SELECT count(*) FROM cycle_flags WHERE uid=? AND blocked_at IS NOT NULL",
                                  (OWNER,)).fetchone()[0] == 0
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert str(GUEST) not in logs and str(OWNER) not in logs


def test_heirs_isolation_a_b(two_boxes):
    """LOG-38: передача близким A (админ-гость, LOG-40) и B (гость) не пересекается — fire A
    выдаёт доступ только к папке A и только адресам A, письма уходят только близким A, `info` A не видит адресов B,
    кнопка подтверждения B не меняет список A; псевдонимы хранителя у A и B разные и не совпадают с `who` метрик."""
    from logbot import heirs
    from logbot.metrics import Metrics
    from fakes import NOW as AUTH_NOW
    from test_heirs import KEY, NOW, Env

    def _call(app, uid, action, **extra):
        r = run(app.process({"init_data": init_data(uid=uid), "action": action, **extra}, AUTH_NOW))
        return r.status, json.loads(r.body)

    b = two_boxes
    A, B = 111, 222
    e = Env(b)
    e.confirm(A, ("a1@example.org", "a2@example.org"), own="owner@example.org")
    e.confirm(B, ("b1@example.org",), own="guest@example.org")
    for box in (b.owner, b.guest):
        box.db.set("last_contact", NOW - 128 * 86400)
    pid_b = b.control.heirs_propose(B, ["b2@example.org"], None)
    assert run(b.owner.miniapp.contact.on_confirm(f"{pid_b}:ok")) != ""  # кнопка B в ящике A — «устарело»
    assert b.control.heirs_emails(A) == ["a1@example.org", "a2@example.org"]
    assert b.control.heirs_emails(B) == ["b1@example.org"]

    life = (NOW - 128 * 86400) * 1000
    e.act(A, "fire", life)
    assert e.signal() == 1
    assert e.granted == [(A, "a1@example.org"), (A, "a2@example.org")]
    letters = e.letters()
    assert {m["to_addr"] for m in letters} == {"a1@example.org", "a2@example.org"}
    assert all("/f111" in m["body"] and "/f222" not in m["body"] for m in letters)
    assert b.control.heirs_case(B) is None and e.letters("person_fired")[0]["to_addr"] == "owner@example.org"

    _, info_a = _call(b.owner.miniapp, A, "info")
    _, info_b = _call(b.guest.miniapp, B, "info")
    assert info_a["heirs"]["emails"] == ["a1@example.org", "a2@example.org"]
    assert info_b["heirs"]["emails"] == ["b1@example.org"] and "legacy" not in info_b["heirs"]
    assert "b1@example.org" not in json.dumps(info_a) and "a1@example.org" not in json.dumps(info_b)

    who = Metrics(b.control, KEY).who
    pa, pb = heirs.pseudonym(KEY, A), heirs.pseudonym(KEY, B)
    assert pa != pb and {pa, pb}.isdisjoint({who(A), who(B)})


def test_box_cannot_send_foreign_chat(two_boxes, caplog, monkeypatch):
    """LOG-26 этап 11: ошибка маршрутизации — ящик гостя считает своим человеком владельца и получает его апдейт.
    В чат владельца из ящика гостя не уходит ничего, в журнале только имя метода; ящик работает дальше."""
    import dataclasses

    from logbot.telegram import ForeignChat

    b = two_boxes
    guest, owner_uid = b.guest, b.owner.uid
    with pytest.raises(ForeignChat):
        run(guest.tg.send_message(owner_uid, "x"))
    caplog.clear()
    real_cfg = guest.bot.cfg
    monkeypatch.setattr(guest.bot, "cfg", dataclasses.replace(real_cfg, owner_id=owner_uid))  # «чужой» адресат
    with caplog.at_level(logging.INFO):
        run(guest.bot.handle_update(say(owner_uid, 7001, text="/start")))
        run(guest.drain())
    assert "foreign chat blocked" in caplog.text
    assert b.tg.to(owner_uid) == [] and all(r["chat_id"] != owner_uid for r in b.tg.reactions)
    assert str(owner_uid) not in caplog.text and "/start" not in caplog.text
    monkeypatch.setattr(guest.bot, "cfg", real_cfg)
    run(guest.bot.handle_update(say(guest.uid, 7002, text="обычная запись")))
    run(guest.drain())
    assert "обычная запись" in dump(guest.db)  # ящик после отказа работает дальше
    assert b.tg.to(owner_uid) == []


def test_set_guest_menus_through_box_client(two_boxes):
    """Кнопка меню гостю идёт через клиента его ящика; попытка ящика гостя поставить кнопку чужому — `ForeignChat`."""
    from logbot.telegram import ForeignChat

    b = two_boxes
    assert run(box_mod.set_guest_menus(b.shared, b.registry.boxes())) == 2  # LOG-40: ящик админа 111 — как все
    assert sorted(m["chat_id"] for m in b.tg.menu) == [b.owner.uid, b.guest.uid]
    with pytest.raises(ForeignChat):
        run(b.guest.tg.set_chat_menu_button(b.owner.uid, "m", "https://x.example/app"))
    assert len(b.tg.menu) == 2


# --- LOG-26 этап 8: веб-админка не читает дневники ----------------------------------------------------------

def test_admin_no_diary_access():
    """Админка и отчёты не открывают `log.db` и не трогают базы ящиков: из ящиков — только `Box.health` (длина
    очереди, без содержимого). LOG-40: ящика и потолка владельца нет."""
    root = Path(box_mod.__file__).parent
    for name in ("admin.py", "health.py", "reports.py", "oidc.py", "dashboard.py", "charts.py"):
        src = (root / name).read_text()
        for banned in ("Db(", "import Db", ".db.", "log.db\"", "sqlite3", "diary", "search", "outbox"):
            assert banned not in src, (name, banned)
    src = (root / "reports.py").read_text()
    assert ".conn" not in src  # отчёты получают события готовым списком из Control.events
    code = (root / "admin.py").read_text().split('"""', 2)[2]  # без модульного докстринга
    assert code.count(".budget") == 0 and code.count(".health()") == 1 and ".status()" not in code  # Box.health


# --- LOG-26 этап 11: рассылка админки — только допущенным гостям ----------------------------------------------------

def test_broadcast_client_only_ready_guests(two_boxes):
    """Клиент рассылки пропускает только людей с согласием и пройденным онбордингом (LOG-40: и админа, прошедшего
    путь гостя); админ без пути гостя, группа и произвольный chat_id — `ForeignChat` до сети."""
    from logbot.telegram import ForeignChat

    b = two_boxes
    b.control.admin_add(333, None, None)  # админ №2: роль есть, пользователем не стал
    tg = box_mod.broadcast_client(b.shared)
    run(tg.send_message(b.guest.uid, "x"))
    run(tg.send_message(b.owner.uid, "x"))
    assert len(b.tg.to(b.guest.uid)) == 1 and len(b.tg.to(b.owner.uid)) == 1
    for uid in (333, -100, 999):
        with pytest.raises(ForeignChat):
            run(tg.send_message(uid, "x"))
    assert b.tg.to(333) == [] and b.tg.to(-100) == [] and b.tg.to(999) == []


def test_admin_broadcast_skips_foreign_targets(two_boxes):
    """Даже если в подтверждённую рассылку попал не гость (ошибка `resolve_targets`), ограничитель не пускает:
    гостю ушло, админу без пути гостя — нет, в журнале рассылок это ошибка отправки."""
    from logbot import admin

    b = two_boxes
    b.control.admin_add(333, None, None)
    a = admin.Admin(b.registry, "admin.test", b"k" * 32, pause=0)
    uids = [333, b.guest.uid]
    a._pending["t" * 16] = {"exp": a.clock() + 60, "sig": a._bind("x", "list", uids), "uids": uids, "target": "list"}
    run(a._broadcast("t" * 16, {"text": "x"}))
    assert b.tg.to(333) == [] and len(b.tg.to(b.guest.uid)) == 1
    last = b.control.broadcasts(1)[0]
    assert (last["sent"], last["failed"]) == (1, 1)


def test_every_box_scoped_to_its_uid_only(two_boxes):
    """LOG-40: белый список Telegram любого ящика, и владельца тоже, — только его uid (группы близких больше нет)."""
    from logbot.telegram import ForeignChat

    b = two_boxes
    for box, other in ((b.owner, b.guest.uid), (b.guest, b.owner.uid)):
        assert box.tg._source() == {box.uid}
        for uid in (other, -100, 999):
            with pytest.raises(ForeignChat):
                run(box.tg.send_message(uid, "x"))
    assert b.tg.sent == []


def _code_only(text: str) -> str:
    """Код модуля без докстрингов и комментариев: история LOG-40 в описаниях не считается."""
    import ast

    tree = ast.parse(text)
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) \
                and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
            body[0] = ast.Pass()
    return ast.unparse(tree)


def test_old_owner_mode_gone_from_core():
    """LOG-40: в коде ядра нет чата близких, ссылки на папку из env, моста и старых модулей владельца."""
    root = Path(box_mod.__file__).parent
    for name in ("bridge.py", "sync.py", "delete.py", "switch.py", "migrate.py", "instruction.py"):
        assert not (root / name).exists(), name
    codes = {p.name: _code_only(p.read_text()) for p in sorted(root.glob("*.py"))}
    src = "\n".join(codes.values())
    for word in ("heirs_chat", "HEIRS_CHAT_ID", "DRIVE_FOLDER_URL", "BRIDGE_URL", "BRIDGE_SECRET", "keep_voice",
                 "from .bridge", "import bridge", "ensure_owner", "migrate_offset", "registry.owner"):
        assert word not in src, word
    for word in ("owner_storage", "keeper_on_drive"):  # только как ключи разовой уборки `drop_legacy_owner`
        lines = [ln for name, code in codes.items() for ln in code.splitlines() if word in ln]
        assert lines == [ln for ln in codes["control.py"].splitlines() if ln.startswith("LEGACY_SETTINGS =")], word
    assert not (root.parent / "apps-script").exists()


def test_admitted_on_the_fly_box_is_scoped(two_boxes):
    """Ящик, открытый допуском на ходу (`Registry.admit`, этап 8), собран тем же `build_box`: его клиент — `Scoped`
    на этого гостя, в чат владельца и другого гостя он не пишет."""
    from logbot.telegram import ForeignChat, Scoped

    b = two_boxes
    ready_guest(b.control, 333)
    box = b.registry.admit(333)
    assert box is not None and isinstance(box.tg, Scoped)
    for uid in (b.owner.uid, b.guest.uid):
        with pytest.raises(ForeignChat):
            run(box.tg.send_message(uid, "x"))
    run(box.tg.send_message(333, "x"))
    assert len(b.tg.to(333)) == 1 and b.tg.to(b.owner.uid) == []


# --- LOG-26 этап 10: канарейка удаления ----------------------------------------------------------------------

def _files(folder: Path) -> dict[str, str]:
    import hashlib

    return {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file() and not p.name.endswith(("-wal", "-shm"))}


def test_erase_canary_a_b(two_boxes, caplog):
    """Стирание A (гость 222) не трогает B (гость 333): его каталог и файлы, строки во всех таблицах `control.db`,
    события, близкого, ящик и циклы; в сигнале хранителю есть псевдоним B и нет псевдонима A; журнал без id."""
    from logbot import erase, heirs
    from logbot.access import Gate
    from logbot.control import ERASE_DELAY
    from logbot.metrics import Metrics
    from test_control import _all_rows_of
    from test_heirs import KEY, TZ

    b = two_boxes
    A, B = GUEST, 333
    ready_guest(b.control, B)
    box_b = b.registry.admit(B)
    box_a = b.guest
    m = Metrics(b.control, KEY)
    gate = Gate(Addressed(b.tg, b.control.owner_uid), b.control, TZ, m)
    gate.on_admit = b.registry.admit
    eraser = gate.eraser = erase.Eraser(gate, b.registry, data_dir=b.cfg.data_dir)
    marks = {A: canary(), B: canary()}
    for uid, box in ((A, box_a), (B, box_b)):
        run(box.bot.handle_update(say(uid, 10 + uid, text=f"Запись {marks[uid]}")))
        run(box.drain())
        (box.cfg.media_dir / "photo.jpg").write_bytes(marks[uid].encode())
        box.db.set("last_contact", time.time() - 3600)
        m.track(uid, "consent_ok")
        b.control.set_feature(uid, "heirs", True)
        b.control.heirs_apply(uid, b.control.heirs_propose(uid, [f"near{uid}@example.org"], f"me{uid}@example.org"))
        b.control.drive_connect(uid, b"enc", f"F{uid}")
        b.control.limit_row(uid, "2026-12")
        b.control.spend_add(uid, "2026-12", 0.5)
    folder_a, folder_b = box_a.cfg.data_dir, box_b.cfg.data_dir
    files_b, rows_b = _files(folder_b), _all_rows_of(b.control, B, m.who(B))
    assert marks[B] in dump(box_b.db) and rows_b

    with caplog.at_level(logging.INFO):
        assert run(eraser.request(A))[0] == "scheduled"
        eraser.clock = lambda: time.time() + ERASE_DELAY + 1
        assert run(eraser.step()) == 1

    assert not folder_a.exists() and _all_rows_of(b.control, A, m.who(A)) == []
    assert _files(folder_b) == files_b and marks[B] in dump(box_b.db)
    assert _all_rows_of(b.control, B, m.who(B)) == rows_b  # ни одна строка B не изменилась
    assert b.control.heirs_emails(B) == [f"near{B}@example.org"] and b.registry.route(B) is box_b
    assert b.control.heirs_emails(A) == [] and b.control.heirs_self(A) is None
    assert {n for lbl, n in b.dispatcher.names() if lbl == "guest"} == {"outbox", "reminders", "echo", "proactive",
                                                                        "portrait", "day_files", "import", "newcomer",
                                                                        "limit_back", "lookback", "facts", "hooks"}
    run(box_b.bot.handle_update(say(B, 99, text="после стирания A")))
    run(box_b.drain())
    assert "после стирания A" in dump(box_b.db)
    sig = heirs.Signal(b.cfg, b.control, b.registry.route,
                       heirs.Executor(b.cfg, b.control, Addressed(b.tg, b.control.owner_uid), b.registry.route,
                                      heirs.Notify(b.control, None, None, None, KEY)), KEY)
    body = str(sig.body(time.time())[0])
    assert heirs.pseudonym(KEY, B) in body and heirs.pseudonym(KEY, A) not in body
    logs = "\n".join(r.getMessage() for r in caplog.records)
    for secret in (str(A), str(B), folder_a.name, folder_b.name, marks[A], marks[B], m.who(A), m.who(B)):
        assert secret not in logs, secret


# --- LOG-26 этап 12: ответ на запрос отзыва не становится записью ---------------------------------------------------

def _feedback(b, model_key: str = "TEST-OPENAI"):
    from logbot import feedback, transcribe

    async def tr(path, on_usage):  # как в `main.run`: модульная функция, её подменяет RecordingModel
        return await transcribe.transcribe(None, model_key, path, None, on_usage=on_usage)

    return feedback.Feedback(Addressed(b.tg, b.control.owner_uid), b.control, b.shared.limits, transcribe=tr,
                             record_usage=b.owner.budget.usage.record, tmp_dir=b.cfg.data_dir / "feedback-tmp",
                             owner_tz=b.cfg.tz)


def test_feedback_canary_no_diary(two_boxes, caplog):
    """Голосовой ответ гостя A на вопрос владельца перехвачен до ящика: в `log.db` A нет записи, очереди, памяти и
    строки `usage`, мост не вызывался, второй гость ничего не получил; владельцу — уведомление без текста и строка
    `usage` `feedback_transcribe`. Новый опрос на том же `control.db` (рестарт) опознаёт reply на вопрос."""
    from logbot import feedback

    b = two_boxes
    A, B = GUEST, 333
    ready_guest(b.control, B)
    box_b = b.registry.admit(B)
    mark = canary()
    rid = b.control.feedback_create("Как вам?", "all", 2, time.time() + 7 * 86400)
    run(feedback.send_questions(box_mod.broadcast_client(b.shared), b.control, rid, [A, B], "Как вам?"))
    qid = b.tg.to(A)[-1]["message_id"]
    b.tg.files["FB"] = f"голос {mark}".encode()
    before_bridge, before_b = len(b.bridge.calls), len(b.tg.to(B))
    b.tg.updates = [say(A, 1, voice={"file_id": "FB", "duration": 20}, reply_to_message={"message_id": qid})]

    async def go(after: int):
        fbk = _feedback(b)
        p = Poller(b.tg, b.control, b.registry.route, mirror=b.owner.db, feedback=fbk)
        task = asyncio.create_task(p.run(asyncio.Event()))
        for _ in range(300):
            if b.control.get_state("feedback_last_update") == after:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.gather(b.owner.drain(), b.guest.drain(), box_b.drain())

    with caplog.at_level(logging.INFO):
        run(go(1))
    assert [a["answer"] for a in b.control.feedback_answers(rid)] == [f"Расшифровка: голос {mark}"]
    guest_db = b.guest.db
    assert mark not in dump(guest_db)
    for table in ("entries", "usage", "card", "card_wrong"):
        assert guest_db.one(f"SELECT count(*) AS n FROM {table}")["n"] == 0, table
    assert guest_db.queue_len() == 0 and guest_db.get("tg_last_update") is None
    assert len(b.bridge.calls) == before_bridge and mark not in repr(b.bridge.calls)
    assert len(b.tg.to(B)) == before_b and mark not in sent_to(b.tg, B) and mark not in dump(box_b.db)
    (note,) = b.tg.to(OWNER)
    assert note["text"] == feedback.OWNER_NOTIFY.format(n=rid) and mark not in note["text"]
    assert mark not in dump(b.owner.db)
    row = b.owner.db.one("SELECT task, model, status FROM usage WHERE task='feedback_transcribe'")
    assert (row["task"], row["model"], row["status"]) == ("feedback_transcribe", "gpt-transcribe", "ok")
    assert list((b.cfg.data_dir / "feedback-tmp").iterdir()) == []
    assert mark not in caplog.text and str(A) not in "\n".join(r.getMessage() for r in caplog.records)

    # рестарт: новый Feedback и Poller на том же control.db — reply на вопрос по-прежнему ответ, а не запись
    b.tg.updates = [say(A, 2, text=f"Текст {mark}", reply_to_message={"message_id": qid})]
    run(go(2))
    assert [a["answer"] for a in b.control.feedback_answers(rid)] == [f"Текст {mark}"]
    assert guest_db.one("SELECT count(*) AS n FROM entries")["n"] == 0 and mark not in dump(guest_db)
