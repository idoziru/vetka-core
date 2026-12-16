"""LOG-62: два бота на одном процессе — метка бота в номерах, выбор чата, доставка ровно один раз, два опроса с одной
базой, переход человека между ботами, initData обоих ботов, «Здоровье» и рассылка о переезде."""

import asyncio
import dataclasses
import json
import logging

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from logbot import access, admin, bots, box as box_mod, erase, fmt, health, memory
from logbot.bots import DAY, SHIFT, VOICE
from logbot.config import Config, load_config
from logbot.control import Control
from logbot.initdata import init_data_bot
from logbot.metrics import Metrics
from logbot.miniapp import MiniAppRouter
from logbot.telegram import (Addressed, Scoped, Telegram, TelegramBlocked, TelegramDeactivated, TelegramError,
                             api_error)
from fakes import NOW, OWNER, T0, TOKEN, BotTelegram, Boxes, init_data, ready_guest, run
from test_admin import Env as AdminEnv, _preview

GUEST, NEW, OTHER = 222, 777, 333
TOKEN_DAY = "1002:TEST-TOKEN-DAY"


def up(n, uid=GUEST, text=None, date=T0, **kw):
    body = {"message_id": kw.pop("mid", n), "date": date, "from": {"id": uid}, "chat": {"id": uid, "type": "private"}, **kw}
    if text is not None:
        body["text"] = text
    return {"update_id": n, "message": body}


def press(n, data, mid, uid=GUEST, cid="cb"):
    return {"update_id": n, "callback_query": {"id": cid, "data": data, "from": {"id": uid}, "message": {
        "message_id": mid, "text": "вопрос", "chat": {"id": uid, "type": "private"}}}}


# --- номера ----------------------------------------------------------------------------------------------------

def test_mark_shifts_day_and_keeps_voice():
    upd = {"update_id": 5, "message": {
        "message_id": 7, "date": 1, "voice": {"file_id": "AB", "file_unique_id": "u"}, "chat": {"id": 222},
        "photo": [{"file_id": "P1"}, {"file_id": "P2"}], "reply_to_message": {"message_id": 3, "text": "x"}}}
    before = json.dumps(upd)
    assert bots.mark(VOICE, upd) is upd
    m = bots.mark(DAY, upd)["message"]
    assert json.dumps(upd) == before  # исходный апдейт не меняется
    assert (m["message_id"], m["reply_to_message"]["message_id"]) == (SHIFT + 7, SHIFT + 3)
    assert m["voice"] == {"file_id": "day:AB", "file_unique_id": "u"} and m["photo"][1]["file_id"] == "day:P2"
    assert m["chat"]["id"] == 222 and bots.mark(DAY, upd)["update_id"] == 5
    cq = bots.mark(DAY, press(1, "a", 9))["callback_query"]
    assert cq["id"] == "day:cb" and cq["message"]["message_id"] == SHIFT + 9
    assert (bots.bot_of(SHIFT + 7), bots.raw_id(SHIFT + 7), bots.bot_of(7), bots.raw_id(7)) == (DAY, 7, VOICE, 7)


# --- выбор бота и ровно один раз ---------------------------------------------------------------------------------

class Fleet:
    """`bots.Fleet` на двух подставных ботах; `known` — чаты человека, последний первым."""

    def __init__(self, known=(VOICE, DAY), started=(VOICE, DAY)):
        self.known = list(known)
        self.voice = BotTelegram("vetka_voice_bot", {GUEST} if VOICE in started else ())
        self.day = BotTelegram("vetka_day_bot", {GUEST} if DAY in started else ())
        self.fleet = bots.Fleet({VOICE: self.voice, DAY: self.day}, lambda uid: self.known)

    def texts(self):
        return [m["text"] for m in self.voice.sent], [m["text"] for m in self.day.sent]


def test_first_message_goes_to_last_chat_once():
    f = Fleet(known=(DAY, VOICE))
    out = run(f.fleet.send_message(GUEST, "a"))
    assert f.texts() == ([], ["a"]) and out["message_id"] == SHIFT + 1001
    f.known = [VOICE, DAY]
    assert run(f.fleet.send_message(GUEST, "b"))["message_id"] == 1001 and f.texts() == (["b"], ["a"])


def test_reply_and_speaking_choose_bot():
    f = Fleet(known=(VOICE, DAY))
    run(f.fleet.send_message(GUEST, "ответ", reply_to=SHIFT + 5))  # отвечаем на сообщение из нового чата
    assert f.day.sent[0]["reply_to"] == 5 and f.voice.sent == []

    async def pinned():
        with bots.speaking(GUEST, DAY):
            await f.fleet.send_message(GUEST, "здесь", reply_to=7)  # цитата — из другого чата: уходит без неё
            task = asyncio.create_task(f.fleet.send_message(GUEST, "фоном"))
            with bots.speaking(OTHER, DAY):
                await f.fleet.send_message(GUEST, "чужой апдейт")  # пишет другой человек: наш последний чат — voice
        await task

    run(pinned())
    assert [(m["text"], m["reply_to"]) for m in f.day.sent[1:]] == [("здесь", None), ("фоном", None)]
    assert [m["text"] for m in f.voice.sent] == ["чужой апдейт"]


@pytest.mark.parametrize("refuse", ["blocked", "not_started", "revoked", "no_chat"])
def test_refused_goes_to_second_bot_exactly_once(refuse):
    f = Fleet(known=(DAY, VOICE), started=(VOICE,) if refuse == "not_started" else (VOICE, DAY))
    if refuse == "blocked":
        f.day.blocked.add(GUEST)
    if refuse == "revoked":
        f.day.revoked = True
    if refuse == "no_chat":
        async def gone(*a, **kw):
            raise api_error("sendMessage", {"error_code": 400, "description": "Bad Request: chat not found"})
        f.day.send_message = gone
    out = run(f.fleet.send_message(GUEST, "x", reply_to=SHIFT + 5))
    assert f.texts() == (["x"], []) and out["message_id"] == 1001
    assert f.voice.sent[0]["reply_to"] is None


@pytest.mark.parametrize("error", [None, 429, 500])
def test_unclear_failure_never_repeats_in_second_bot(error):
    """Сообщение дошло, а ответ потерялся (или Telegram просит подождать): второй бот молчит — дубля нет."""
    f = Fleet(known=(DAY, VOICE))
    if error is None:
        f.day.lose = True
    else:
        async def fail(*a, **kw):
            raise TelegramError(f"sendMessage: {error}", error)
        f.day.send_message = fail
    with pytest.raises(TelegramError):
        run(f.fleet.send_message(GUEST, "x"))
    assert f.voice.sent == [] and len(f.day.sent) == (1 if error is None else 0)


def test_both_refused_error_kind():
    f = Fleet(known=(VOICE,), started=(VOICE,))
    f.voice.blocked.add(GUEST)
    with pytest.raises(TelegramBlocked):  # старый заблокирован, новый не открыт — человек недоступен
        run(f.fleet.send_message(GUEST, "x"))
    f.day.revoked = True
    with pytest.raises(TelegramError) as e:  # сломан наш токен: «заблокировал» про человека не говорим
        run(f.fleet.send_message(GUEST, "x"))
    assert not isinstance(e.value, TelegramBlocked) and e.value.code == 401
    f = Fleet()
    f.voice.deactivated.add(GUEST)
    with pytest.raises(TelegramDeactivated):
        run(f.fleet.send_chat_action(GUEST))
    assert f.day.actions == []


def test_known_message_goes_to_its_bot():
    f = Fleet(known=(VOICE, DAY))
    f.day.files["F"] = b"1"

    async def go(tmp):
        await f.fleet.edit_message_text(GUEST, SHIFT + 5, "t")
        await f.fleet.edit_message_text(GUEST, 5, "t")
        await f.fleet.delete_message(GUEST, SHIFT + 6)
        await f.fleet.set_reaction(GUEST, SHIFT + 7, "👌")
        await f.fleet.answer_callback("day:q", "ok")
        await f.fleet.answer_callback("q", "ok")
        await f.fleet.download_to("day:F", tmp)

    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        run(go(Path(d) / "v.ogg"))
        assert (Path(d) / "v.ogg").read_bytes() == b"1"
    assert [e["message_id"] for e in f.day.edits] == [5] == [e["message_id"] for e in f.voice.edits]
    assert f.day.deleted[0]["message_id"] == 6 and f.day.reactions[0]["message_id"] == 7
    assert f.day.answers == [{"id": "q", "text": "ok"}] == f.voice.answers and not f.voice.deleted


def test_long_answer_stays_in_one_chat():
    """Ответ на реплику в новом чате, а последним человек писал в старый: вторая часть идёт за первой."""
    f = Fleet(known=(VOICE, DAY))
    text = "\n\n".join(["слово " * 300] * 4)
    ids = run(fmt.send_html(f.fleet, GUEST, text, reply_to=SHIFT + 5))
    assert len(ids) > 1 and all(i > SHIFT for i in ids) and f.voice.sent == []
    stub = fmt.Stub(SHIFT + 9)
    assert len(run(fmt.deliver_html(f.fleet, GUEST, text, stub, reply_to=SHIFT + 5))) > 1
    assert f.voice.sent == [] and f.day.deleted == [{"chat_id": GUEST, "message_id": 9}]


def test_menu_in_every_known_chat_and_only_strict():
    f = Fleet(known=(VOICE, DAY))
    run(f.fleet.set_chat_menu_button(GUEST, "Меню", "https://x"))
    assert len(f.voice.menu) == len(f.day.menu) == 1
    f.day.revoked = True
    run(f.fleet.set_chat_menu_button(GUEST, "Меню", "https://x"))  # один сломан — второй получил
    assert len(f.voice.menu) == 2
    f = Fleet(known=(DAY,))

    async def strict():
        with bots.only(VOICE):
            await f.fleet.send_message(GUEST, "переезд")

    run(strict())
    f.voice.blocked.add(GUEST)
    with pytest.raises(TelegramBlocked):
        run(strict())
    assert f.texts() == (["переезд"], [])  # второй бот не пробуется


def test_single_bot_as_before():
    tg = BotTelegram("vetka_voice_bot", {GUEST})
    fleet = bots.Fleet({VOICE: tg}, lambda uid: [])
    run(fleet.send_message(GUEST, "x", reply_to=5))
    assert tg.sent[0]["reply_to"] == 5
    with pytest.raises(TelegramError):  # сообщение выключенного бота: не падаем, но и не правим чужое
        run(fleet.edit_message_text(GUEST, SHIFT + 5, "t"))
    assert tg.edits == []


def test_guards_still_check_chat():
    f = Fleet()
    with pytest.raises(TelegramError):
        run(Scoped(f.fleet, {OTHER}).send_message(GUEST, "x"))
    assert f.texts() == ([], [])


# --- настройки ---------------------------------------------------------------------------------------------------

def test_config_tokens():
    def keys(**env):
        return load_config({"OWNER_TELEGRAM_ID": "1", **env}).bot_tokens

    assert keys(TELEGRAM_BOT_TOKEN="A") == {VOICE: "A"}
    assert keys(TELEGRAM_BOT_TOKEN="A", TELEGRAM_BOT_TOKEN_DAY=" B\n") == {VOICE: "A", DAY: "B"}
    assert keys(TELEGRAM_BOT_TOKEN="A", TELEGRAM_BOT_TOKEN_DAY="B", TELEGRAM_OLD_BOT="0") == {DAY: "B"}
    assert keys(TELEGRAM_BOT_TOKEN="A", TELEGRAM_OLD_BOT="0") == {VOICE: "A"}  # нового нет: старый не выключить
    assert keys(TELEGRAM_BOT_TOKEN="A", TELEGRAM_BOT_TOKEN_DAY="A") == {VOICE: "A"}  # один бот, а не два опроса
    assert keys() == {}


def test_init_data_of_both_bots():
    tokens = {VOICE: TOKEN, DAY: TOKEN_DAY}
    assert init_data_bot(init_data(uid=GUEST), tokens, NOW) == (GUEST, VOICE)
    assert init_data_bot(init_data(uid=GUEST, token=TOKEN_DAY), tokens, NOW) == (GUEST, DAY)
    assert init_data_bot(init_data(uid=GUEST, token="OTHER"), tokens, NOW) is None
    assert init_data_bot(init_data(uid=GUEST, token=TOKEN_DAY), {VOICE: TOKEN}, NOW) is None
    assert init_data_bot(init_data(uid=GUEST), {DAY: TOKEN_DAY}, NOW) is None  # старый бот выключен
    assert init_data_bot(init_data(uid=GUEST), TOKEN, NOW) == (GUEST, VOICE)
    for token in tokens.values():  # верный hash без подписи Telegram не открывает ни одного бота
        assert init_data_bot(init_data(uid=GUEST, token=token, signature=None), tokens, NOW) is None
        assert init_data_bot(init_data(uid=GUEST, token=token, signature="A" * 86), tokens, NOW) is None


def test_links_follow_main_bot():
    assert access.apply_link() == "t.me/vetka_voice_bot?start=apply"
    bots.set_main(DAY)
    assert access.apply_link() == "t.me/vetka_day_bot?start=apply"
    assert access.apply_link() in access.stranger_text() and access.apply_link() in access.erased_text()


def test_wrong_token_disables_bot(caplog):
    async def go():
        ours = BotTelegram("vetka_day_bot")
        assert await box_mod.prepare_day(bots.Fleet({DAY: ours}, lambda u: []), ours) is True
        assert [c for c, _ in ours.commands] == ["sos", "status"]
        alien = BotTelegram("someone_bot")
        bots.set_main(DAY)
        fleet = bots.Fleet({VOICE: BotTelegram("vetka_voice_bot"), DAY: alien}, lambda u: [])
        assert await box_mod.prepare_day(fleet, alien) is False
        assert list(fleet.clients) == [VOICE] and bots.main_key() == VOICE and alien.commands == []
        ours.revoked = True
        assert await box_mod.prepare_day(fleet, ours) is None  # не ответил: опрос повторит проверку

    run(go())


def test_raw_client_get_me_and_commands():
    """Запросы настоящего клиента: имя бота и список команд."""
    calls = []

    async def handler(request):
        calls.append((request.match_info["m"], await request.json()))
        return web.json_response({"ok": True, "result": {"username": "vetka_day_bot"}})

    async def go():
        app = web.Application()
        app.router.add_post("/bot{t}/{m}", handler)
        async with TestServer(app) as s, TestClient(s) as c:
            tg = Telegram(c.session, "T", str(s.make_url("")).rstrip("/"))
            assert await bots.is_ours(tg, DAY) is True and await bots.is_ours(tg, VOICE) is False
            await tg.set_commands([("sos", "помощь")])

    run(go())
    assert calls[-1] == ("setMyCommands", {"commands": [{"command": "sos", "description": "помощь"}]})


# --- control.db --------------------------------------------------------------------------------------------------

def test_bot_chats_rows(tmp_path):
    c = Control(tmp_path / "c.db")
    assert c.bot_touch(NEW, DAY, 5) is False and c.bot_chats(NEW) == []  # о незнакомце ничего не храним
    ready_guest(c, GUEST)
    c.admins_seed(OWNER, "")
    assert c.bot_seed(VOICE) == 2 and c.bot_seed(VOICE) == 0
    assert c.bot_chats(GUEST) == c.bot_chats(OWNER) == [VOICE]
    assert c.bot_touch(GUEST, DAY, 100) is True and c.bot_touch(GUEST, DAY, 90) is False
    assert c.bot_chats(GUEST) == [DAY, VOICE]
    c.bot_seen(GUEST, VOICE, 99)
    assert c.bot_chats(GUEST) == [DAY, VOICE]  # апдейт разобран позже, но написан раньше
    c.bot_seen(GUEST, VOICE, 101)
    assert c.bot_chats(GUEST) == [VOICE, DAY]
    assert c.bot_seen(OWNER, DAY, 1) is False and c.bot_chats(OWNER) == [VOICE]
    c.forget(GUEST, "")
    assert c.bot_chats(GUEST) == []
    c.close()


def test_bot_move_counts(tmp_path):
    c = Control(tmp_path / "c.db")
    for uid in (GUEST, OTHER, NEW):
        ready_guest(c, uid)
    c.admit_guest(444, "nick")  # на согласии
    c.apply(555, lambda taken: "кедр")
    c.bot_seed(VOICE)
    c.bot_touch(OTHER, DAY, 1)
    c.conn.execute("UPDATE bot_chats SET bot='day' WHERE uid=?", (NEW,))  # пришёл сразу в новый: не «перешёл»
    assert c.bot_move(VOICE, DAY) == ([GUEST], 1, 2)
    c.broadcast_log("move", 1, 1, 0, 0)
    assert c.broadcasts()[0]["target"] == "move"
    c.close()


# --- два опроса, одна база -----------------------------------------------------------------------------------------

class Two:
    """Ящики 111 и 222 на `Fleet`, шлюз и по опросу на бота — как собирает `main.run`."""

    def __init__(self, cfg, monkeypatch):
        cfg.telegram_token_day = TOKEN_DAY
        self.voice = BotTelegram("vetka_voice_bot", {OWNER, GUEST})
        self.day = BotTelegram("vetka_day_bot")
        self.fleet = bots.Fleet({VOICE: self.voice, DAY: self.day}, lambda uid: self.b.control.bot_chats(uid))
        bots.set_main(DAY)
        self.b = Boxes(cfg, self.fleet, monkeypatch)
        self.control, self.registry = self.b.control, self.b.registry
        self.control.bot_seed(VOICE)
        self.gate = access.Gate(Addressed(self.fleet, self.control.owner_uid), self.control, cfg.tz,
                                Metrics(self.control, b"k" * 32), menu_url="https://app.vetka.day/app")
        self.desk = access.Desk(self.gate, self.b.shared.limits)
        self.gate.on_admit = self.registry.admit
        self.build()

    def build(self):
        async def arrival(uid):
            box = self.registry.route(uid)
            if box is not None:
                await box_mod.set_guest_menus(self.b.shared, [box])

        lanes = box_mod.Lanes()
        self.pollers = {key: box_mod.Poller(
            tg, self.control, self.registry.route, gate=self.gate, desk=access.DeskChat(self.desk),
            boxes=self.registry.boxes, key=key, lanes=lanes, on_arrival=arrival,
            ready=(lambda: box_mod.prepare_day(self.fleet, self.day)) if key == DAY else None)
            for key, tg in ((VOICE, self.voice), (DAY, self.day))}
        self.registry.pollers = self.pollers
        self.registry.poller = self.pollers[VOICE]

    def start(self, uid):
        self.day.started.add(uid)

    async def polling(self, until, limit=400):
        stop = asyncio.Event()
        tasks = [asyncio.create_task(p.run(stop)) for p in self.pollers.values()]
        try:
            for _ in range(limit):
                if until():
                    return
                await asyncio.sleep(0.01)
            raise AssertionError("не дождались")
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for box in self.registry.boxes():
                await box.drain()

    def settled(self, voice=None, day=None):
        """Опрос подтвердил всё до этих номеров."""
        def ok():
            return ((voice is None or self.control.get_state("tg_offset") == voice)
                    and (day is None or self.control.get_state("tg_offset:day") == day))
        return ok

    def feed(self, voice=(), day=()):
        self.build()  # свой цикл событий на каждый `run`, как после рестарта
        self.voice.updates, self.day.updates = list(voice), list(day)
        run(self.polling(self.settled(voice[-1]["update_id"] + 1 if voice else None,
                                      day[-1]["update_id"] + 1 if day else None)))


@pytest.fixture
def two(cfg, monkeypatch):
    t = Two(cfg, monkeypatch)
    yield t
    t.b.close()


def entries(box):
    return [(r["text"], r["tg_msg_id"]) for r in box.db.q("SELECT text, tg_msg_id FROM entries ORDER BY id")]


def test_known_person_opens_new_bot(two):
    """Ни заявки, ни согласия, ни Диска заново: одно «мы уже знакомы», кнопка «Меню» и там; дневник тот же."""
    hello = box_mod._B["hello_again"]
    two.start(GUEST)
    two.feed(voice=[up(50, text="Запись в старом чате")])
    two.feed(day=[up(1, text="/start move"), up(2, text="Запись в новом чате")])
    assert [m["text"] for m in two.day.sent if m["text"] == hello] == [hello]
    assert not [m for m in two.day.sent if m["text"] in (access.stranger_text(),
                                                         access.T_CONSENT, access.T_DRIVE)]
    assert [m["chat_id"] for m in two.day.menu] == [GUEST]
    assert entries(two.b.guest) == [("Запись в старом чате", 50), ("Запись в новом чате", SHIFT + 2)]
    assert two.control.bot_chats(GUEST)[0] == DAY and not two.voice.to(GUEST)[1:]


def test_plain_start_in_new_bot_greets_once(two):
    two.start(GUEST)
    two.feed(day=[up(1, text="/start")])
    two.feed(day=[up(2, text="/start")])
    texts = [m["text"] for m in two.day.sent]
    assert texts[0] == box_mod._B["hello_again"] and texts[1] == two.b.guest.bot.t.UNSUPPORTED


def test_same_update_ids_do_not_collide(two):
    """Нумерация апдейтов и сообщений у ботов своя: одинаковые номера не считаются повтором, offset раздельные."""
    two.start(GUEST)
    two.feed(voice=[up(7, text="Старый чат")], day=[up(7, text="Новый чат")])
    assert sorted(entries(two.b.guest)) == sorted([("Старый чат", 7), ("Новый чат", SHIFT + 7)])
    assert two.b.guest.db.get("tg_last_update") == two.b.guest.db.get("tg_last_update:day") == 7
    two.build()  # рестарт: Telegram присылает то же ещё раз
    two.voice.updates, two.day.updates = [up(7, text="Старый чат")], [up(7, text="Новый чат"), up(8, text="Ещё")]
    assert two.pollers[DAY].offset == 8
    two.control.set_state("tg_offset:day", 7)
    two.build()
    run(two.polling(lambda: two.control.get_state("tg_offset:day") == 9))
    assert len(entries(two.b.guest)) == 3  # повтор 7 отброшен, 8 записан


def test_renumbered_resets_only_its_bot(two):
    two.control.set_state("tg_offset", 900)
    two.control.set_state("tg_offset:day", 900)
    two.b.guest.db.set("tg_last_update", 900)
    two.b.guest.db.set("tg_last_update:day", 900)
    two.build()
    two.start(GUEST)

    async def go():
        assert two.pollers[DAY].accept([up(5, text="После перенумерации")]) == 1
        await asyncio.sleep(0.05)
        await two.pollers[DAY].close()

    run(go())
    assert two.b.guest.db.get("tg_last_update") == 900 and two.pollers[VOICE].offset == 900
    assert two.b.guest.db.get("tg_last_update:day") == 5 and len(entries(two.b.guest)) == 1


def test_answer_goes_where_asked(two):
    """Вопрос задан в старом чате, а последним человек был в новом: ответ, реакция и ответ на нажатие — в старый."""
    two.start(GUEST)
    two.feed(day=[up(1, text="Запись в новом", date=T0 + 1000)])
    sent = len(two.day.sent)
    two.feed(voice=[up(20, text="/status", date=T0), press(21, "here:", 20)])
    assert two.voice.sent[-1]["reply_to"] == 20 and len(two.day.sent) == sent
    assert two.voice.answers == [{"id": "cb", "text": two.voice.answers[0]["text"]}] and two.day.answers == []


def test_button_and_voice_in_new_bot(two):
    two.start(GUEST)
    two.day.files["VF"] = "голос в новом".encode()
    two.voice.files["VF"] = "чужой файл".encode()
    two.feed(day=[press(1, "here:", 33, cid="q1"), up(2, voice={"file_id": "VF", "duration": 3})])
    assert two.day.answers[0]["id"] == "q1" and two.voice.answers == []
    assert two.day.edits[0]["message_id"] == 33 and two.voice.edits == []
    run(two.b.guest.outbox.step())
    assert "голос в новом" in entries(two.b.guest)[0][0]


def test_first_message_follows_person(two):
    """Сообщение первой — туда, где человек был последним; заблокировал новый — в старый, один раз."""
    box = two.b.guest
    run(box.tg.send_message(GUEST, "первая"))
    two.start(GUEST)
    two.feed(day=[up(1, text="Я здесь")])
    run(box.tg.send_message(GUEST, "вторая"))
    two.day.blocked.add(GUEST)
    run(box.tg.send_message(GUEST, "третья"))
    assert [m["text"] for m in two.voice.sent if m["text"] in ("первая", "вторая", "третья")] == ["первая", "третья"]
    assert [m["text"] for m in two.day.sent if m["text"] in ("первая", "вторая", "третья")] == ["вторая"]


def test_revoked_bot_does_not_stop_other(two, monkeypatch):
    monkeypatch.setattr(box_mod, "ERROR_PAUSE", 0.01)
    two.start(GUEST)
    two.voice.revoked = True
    two.day.updates = [up(1, text="Новый бот жив")]
    run(two.polling(lambda: two.control.get_state("tg_offset:day") == 2 and two.voice.gets > 2))
    assert entries(two.b.guest) == [("Новый бот жив", SHIFT + 1)]
    assert two.pollers[VOICE].denied and not two.pollers[DAY].denied
    two.voice.revoked, two.day.revoked = False, True
    two.voice.updates = [up(1, text="И старый жив")]
    run(two.polling(lambda: two.control.get_state("tg_offset") == 2))
    assert len(entries(two.b.guest)) == 2


def test_new_person_applies_in_new_bot(two):
    """Незнакомец в новом боте: заявка, одобрение и согласие — там же; админу — в его последний чат."""
    two.start(NEW)
    two.feed(day=[up(1, uid=NEW, text="/start apply_hero")])
    assert [m["text"] for m in two.day.to(NEW)] == [access.T_APPLIED]
    assert two.control.bot_chats(NEW) == [DAY] and len(two.voice.to(OWNER)) == 1
    word = two.control.application(NEW).word
    run(two.desk.approve(word))
    assert two.voice.to(NEW) == [] and access.T_CONSENT in [m["text"] for m in two.day.to(NEW)]
    two.feed(day=[press(2, "acc:ok18", 1003, uid=NEW), press(3, "acc:n:tg", 1004, uid=NEW)])
    assert two.voice.to(NEW) == [] and two.control.bot_chats(NEW) == [DAY]


def test_person_mid_gate_continues_in_new_bot(two):
    """Принял приглашение в старом, согласие не дал: новый бот продолжает с согласия, без новой заявки."""
    two.control.admit_guest(NEW, "nick")
    two.control.bot_seed(VOICE)
    two.start(NEW)
    two.feed(day=[up(1, uid=NEW, text="/start move")])
    assert [m["text"] for m in two.day.to(NEW)] == [access.T_CONSENT] and two.control.application(NEW) is None


def test_stranger_is_not_stored(two):
    two.start(NEW)
    two.feed(day=[up(1, uid=NEW, text="/start move")])
    assert [m["text"] for m in two.day.to(NEW)] == [access.stranger_text()] and "vetka_day_bot" in access.stranger_text()
    assert two.control.bot_chats(NEW) == []


def test_parallel_messages_to_both_bots_stay_in_order(two):
    """Один человек пишет в два чата сразу — обработка по одному сообщению: очередь человека общая."""
    two.start(GUEST)
    busy, most = 0, 0
    real = two.b.guest.bot.handle_update

    async def slow(upd):
        nonlocal busy, most
        busy += 1
        most = max(most, busy)
        await asyncio.sleep(0.02)
        await real(upd)
        busy -= 1

    two.b.guest.bot.handle_update = slow
    two.feed(voice=[up(i, text=f"с{i}") for i in range(1, 4)], day=[up(i, text=f"н{i}") for i in range(1, 4)])
    assert most == 1 and len(entries(two.b.guest)) == 6


def test_erase_drops_both_queues_and_says_goodbye_in_last_chat(two, tmp_path):
    two.start(GUEST)
    two.feed(day=[up(1, text="Я здесь")])
    eraser = erase.Eraser(two.gate, two.registry, data_dir=two.b.cfg.data_dir)

    async def go():
        hold = asyncio.Event()

        async def stuck(upd):
            await hold.wait()

        two.b.guest.bot.handle_update = stuck
        two.pollers[VOICE].accept([up(40, text="в работе")])
        two.pollers[DAY].accept([up(41, text="в очереди")])
        await asyncio.sleep(0.02)
        two.control.erase_request(GUEST, delay=0)
        assert await eraser.erase(GUEST)
        assert two.pollers[VOICE].pending == two.pollers[DAY].pending == set()
        await two.pollers[VOICE].close()

    run(go())
    assert two.day.sent[-1]["text"] == access.erased_text() and two.control.bot_chats(GUEST) == []
    assert not [m for m in two.voice.sent if m["text"] == access.erased_text()]
    assert two.day.menu_default == two.voice.menu_default == [GUEST]


def test_source_entry_is_shown_where_button_pressed(two):
    """Запись сделана в старом чате, кнопка нажата в новом: текст — в новый, без цитаты чужого сообщения."""
    two.start(GUEST)
    two.feed(voice=[up(50, text="Старая запись")])
    eid = two.b.guest.db.one("SELECT id FROM entries")["id"]
    before = len(two.voice.sent)
    two.feed(day=[press(1, f"{memory.SOURCE_PREFIX}:{eid}", 5)])
    assert len(two.voice.sent) == before and len(two.day.sent) == 1 and two.day.sent[0]["reply_to"] is None


def test_miniapp_opened_from_either_bot(two):
    two.start(GUEST)
    two.feed(day=[up(1, text="Я здесь")])
    seen = []
    router = MiniAppRouter(lambda uid: (box := two.registry.route(uid)) and box.miniapp, two.b.cfg.bot_tokens, b"",
                           clock=lambda: NOW, font_bytes={},
                           seen=lambda uid, key: (seen.append(key), two.control.bot_seen(uid, key, NOW)))

    async def go():
        app = web.Application()
        router.add_routes(app)
        async with TestClient(TestServer(app)) as c:
            out = []
            for token in (TOKEN, TOKEN_DAY, "OTHER"):
                r = await c.post("/app/api/action", json={"init_data": init_data(uid=GUEST, token=token), "action": "info"})
                out.append(r.status)
            return out

    assert run(go()) == [200, 200, 401] and seen == [VOICE, DAY]
    assert two.control.bot_chats(GUEST) == [DAY, VOICE]


# --- «Здоровье» и рассылка о переезде ------------------------------------------------------------------------------

class Poll:
    def __init__(self, ok=1.0, denied=False):
        self.ok, self.denied = ok, denied

    def liveness(self):
        return {"up": 900, "ok": self.ok, "stuck": 0}


class MoveEnv(AdminEnv):
    def __init__(self, cfg, monkeypatch):
        self.voice = BotTelegram("vetka_voice_bot", {OWNER, GUEST, OTHER})
        self.day = BotTelegram("vetka_day_bot", {OWNER})
        fleet = bots.Fleet({VOICE: self.voice, DAY: self.day}, lambda uid: self.control.bot_chats(uid))
        super().__init__(cfg, fleet, monkeypatch)
        ready_guest(self.control, OTHER)
        self.control.bot_seed(VOICE)
        self.control.bot_touch(OWNER, DAY, 10)
        self.registry.pollers = {VOICE: Poll(), DAY: Poll()}


@pytest.fixture
def move(cfg, monkeypatch):
    e = MoveEnv(cfg, monkeypatch)
    yield e
    e.close()


def test_health_names_each_bot(move):
    def items():
        return {i["id"]: i for i in move.admin.health_items() if i["id"].startswith("telegram")}

    title = admin.HEALTH_ITEMS["telegram"]["title"]
    got = items()
    assert {k: i["title"] for k, i in got.items()} == {"telegram": f"{title}: @vetka_voice_bot",
                                                       "telegram:day": f"{title}: @vetka_day_bot"}
    assert {i["level"] for i in got.values()} == {health.OK}
    move.registry.pollers[VOICE].denied = True
    got = items()
    assert (got["telegram"]["level"], got["telegram"]["why"], got["telegram:day"]["level"]) == (health.BAD, "token",
                                                                                              health.OK)
    move.registry.pollers = {DAY: Poll()}  # старый выключен: показатель один, без имени, как раньше
    assert {k: i["title"] for k, i in items().items()} == {"telegram": title}


def test_move_broadcast(move):
    html = move.get("/broadcast")[1]
    assert 'value="move"' in html and admin._T["BROADCAST_MOVE_STAT"].format(moved=1, left=2) in html
    html, token = _preview(move, text="Пора", target="move")
    assert admin._T["BROADCAST_COUNT"].format(n="<b>2</b>") in html and move.voice.sent == [] == move.day.sent
    move.control.bot_touch(OTHER, DAY, 20)  # перешёл между предпросмотром и отправкой
    done = move.post("/broadcast/send", {"token": token, "text": "Пора"})[1]
    assert admin._T["BROADCAST_DONE"].format(sent=1, blocked=0, failed=0) in done
    assert admin._T["BROADCAST_MOVE_DONE"].format(skipped=1).strip() in done
    (m,) = move.voice.sent
    assert m["chat_id"] == GUEST and m["reply_markup"] == {"inline_keyboard": [[{
        "text": admin._T["MOVE_BUTTON"], "url": "https://t.me/vetka_day_bot?start=move"}]]}
    move.post("/broadcast/send", {"token": token, "text": "Пора"})
    assert len(move.voice.sent) == 1 and move.day.sent == []  # двойной клик и второй бот — ни одного лишнего
    assert admin._T["BROADCAST_TO_MOVE"] in move.get("/broadcast")[1]


def test_move_broadcast_only_while_both_bots_answer(move):
    for pollers in ({VOICE: Poll()}, {DAY: Poll()}, {VOICE: Poll(), DAY: Poll(ok=None)},
                    {VOICE: Poll(), DAY: Poll(denied=True)}):
        move.registry.pollers = pollers
        assert 'value="move"' not in move.get("/broadcast")[1]
        assert _preview(move, target="move")[1] is None  # получателей нет — нет и кнопки
    move.registry.pollers = {VOICE: Poll(), DAY: Poll()}
    _, token = _preview(move, text="Пора", target="move")
    move.registry.pollers[DAY].denied = True
    assert admin.STALE_BROADCAST in move.post("/broadcast/send", {"token": token, "text": "Пора"})[1]
    assert move.voice.sent == []


def test_ordinary_broadcast_goes_to_last_chat(move):
    _, token = _preview(move, text="Всем")
    move.post("/broadcast/send", {"token": token, "text": "Всем"})
    assert sorted(m["chat_id"] for m in move.voice.sent) == [GUEST, OTHER] and [m["chat_id"] for m in move.day.sent] == [OWNER]


@pytest.mark.parametrize("key", [VOICE, DAY])
def test_drive_question_in_either_bot(two, cfg, key):
    """Вопрос «это ваш Диск?» приходит в последний чат человека, «Да» оттуда доходит до шлюза мимо ящика и подключает
    Диск, правка и «можно начинать» — в том же чате. Ответ словами — обычная запись, но без адреса в цитате."""
    from urllib.parse import urlencode

    import aiohttp

    from logbot import gdrive, web as web_mod
    from googlefake import FakeGoogle, parse_query

    async def go():
        google = FakeGoogle()
        google.configure(cfg, await google.start())
        cfg.drive_token_key, cfg.public_host = "ab" * 32, "log.test"
        async with aiohttp.ClientSession() as session:
            master = await gdrive.load_key(cfg)
            tokens = gdrive.Tokens(cfg, session, two.control, master)
            connect = gdrive.Connect(cfg, session, two.control, tokens, master=master)
            two.gate = access.Gate(Addressed(two.fleet, two.control.owner_uid), two.control, cfg.tz, drive=connect)
            two.build()
            two.start(GUEST)
            two.control.bot_touch(GUEST, key, T0 + 100)
            app = web.Application(middlewares=[web_mod.log_requests])
            connect.add_routes(app)
            async with TestClient(TestServer(app)) as http:
                url = connect.issue(GUEST, "message")
                r = await http.get(url[len(cfg.public_base):], allow_redirects=False)
                state = parse_query(r.headers["Location"])["state"]
                await http.get("/google/callback?" + urlencode({"state": state, "code": google.issue_code(GUEST)}))
            bot, other = (two.voice, two.day) if key == VOICE else (two.day, two.voice)
            (q,) = bot.sent
            assert access.is_drive_question(q["text"]) and other.sent == []
            said = up(7, text="мой", mid=900, reply_to_message={
                "message_id": q["message_id"], "date": T0, "text": q["text"], "from": {"id": 1, "is_bot": True}})
            yes = press(8, q["reply_markup"]["inline_keyboard"][0][0]["callback_data"], q["message_id"])
            yes["callback_query"]["message"].update(text=q["text"], reply_markup=q["reply_markup"])
            bot.updates = [said, yes]
            await two.polling(lambda: connect.connected(GUEST) and bot.edits and len(bot.sent) > 1)
            await connect.drain()
        await google.close()
        return bot, other, connect.connected(GUEST)

    bot, other, connected = run(go())
    assert connected and other.sent == [] and other.edits == []
    assert bot.edits[0]["message_id"] == 1001 and bot.edits[0]["text"].endswith(access.B_DRIVE_YES)
    assert access.T_GO in [m["text"] for m in bot.sent]
    (entry,) = two.b.guest.db.q("SELECT text, quote FROM entries")
    assert entry["text"] == "мой" and "gmail" not in (entry["quote"] or "")
