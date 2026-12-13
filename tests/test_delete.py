"""Удаление записи: propose → «Да» владельца → корзина Диска и чистка локальной копии; «Удалено» сразу,
без пересборки backup (LOG-26 этап 5: копии в GitHub больше нет)."""

import asyncio
import json
import re
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from logbot import delete, texts
from logbot.bot import Bot
from logbot.delete import Deleter
from logbot.outbox import Outbox
from logbot.search import Search, index_day
from logbot.sync import Sync
from fakes import run

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=ZoneInfo("Europe/Nicosia")).timestamp()
OWNER = 111
P8 = "2026/2026-12-08.md"
VOICE = "2026/2026-12-08/0914.ogg"
PHOTO = "2026/2026-12-08/1000.jpg"
WHAT = delete._what("2026-12-08", "09:14")


def head(day: str, time_: str | None, n: int, voices: int, photos: int, by: str = "advisor") -> str:
    """Заголовок предложения из шаблона (LOG-26 этап 11: тесты ядра не зависят от формулировок `behavior/`)."""
    template = texts.DELETE_PROPOSAL_OWNER if by == "owner" else texts.DELETE_PROPOSAL
    return template.format(what=delete._what(day, time_), n=n, voices=voices, photos=photos)


DAYS = {
    "2026-12-07": "## 08:00\nстарая запись про море\n",
    "2026-12-08": "## 09:14\nВчера гулял у моря\n[голос](2026-12-08/0914.ogg)\n\n"
                  "## 10:00\nКупил хлеб\n![фото](2026-12-08/1000.jpg)\n",
}


@pytest.fixture
def env(cfg, db, bridge, tg, clock):
    clock.t = NOW
    for day, text in DAYS.items():
        db.x("INSERT INTO days(day, text, modified_ms) VALUES(?,?,1)", day, text)
        index_day(db, day, text)
        path = f"{day[:4]}/{day}.md"
        bridge.files[path] = text
        bridge.modified[path] = 1
    for r in db.q("SELECT hash FROM chunks"):  # строки прежних эмбеддингов: удаление их подчищает
        db.x("INSERT OR IGNORE INTO emb(hash, vec) VALUES(?,?)", r["hash"], b"\0" * 4)
    for path, data in ((VOICE, b"VOICE"), (PHOTO, b"PHOTO")):
        bridge.blobs[path] = data
        (cfg.media_dir / path).parent.mkdir(parents=True, exist_ok=True)
        (cfg.media_dir / path).write_bytes(data)
        db.x("INSERT INTO files(path, file_id, url) VALUES(?,?,?)", path, "id", "https://drive.example/" + path)
    db.add_entry(day="2026-12-08", time="09:14", text="Вчера гулял у моря", sent=1,
                 voice_path=str(cfg.media_dir / VOICE), attachments=[{"kind": "voice", "name": "0914.ogg"}])
    db.add_entry(day="2026-12-08", time="10:00", text="Купил хлеб", sent=1,
                 attachments=[{"kind": "photo", "name": "1000.jpg"}])

    def make():
        search = Search(db)
        return SimpleNamespace(search=search,
                               deleter=Deleter(db, bridge, search, tg, cfg.owner_id, cfg.media_dir, clock))

    return SimpleNamespace(make=make)


def last_pid(tg):
    return tg.sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"].split(":")[2]


def snapshot(db, bridge):
    return (dict(bridge.files), dict(bridge.blobs), dict(bridge.trashed),
            [tuple(r) for r in db.q("SELECT day, text FROM days ORDER BY day")],
            db.one("SELECT count(*) FROM chunks")[0], db.one("SELECT count(*) FROM entries")[0],
            db.one("SELECT count(*) FROM files")[0])


def test_proposal_shows_text_and_attachments(env, tg, cfg, bridge):
    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", "09:14")

    run(go())
    msg = tg.to(cfg.owner_id)[-1]
    assert msg["text"].startswith(head("2026-12-08", "09:14", 1, 1, 0)) and "Вчера гулял у моря" in msg["text"]
    assert "Купил хлеб" not in msg["text"]
    assert msg["text"].endswith("———\n\n" + texts.CAPTION_BUTTONS)  # подпись LOG-18
    kb = msg["reply_markup"]["inline_keyboard"][0]
    pid = last_pid(tg)
    assert [(b["text"], b["callback_data"]) for b in kb] == [(texts.DELETE_YES, f"delete:yes:{pid}"),
                                                                 (texts.DELETE_NO, f"delete:no:{pid}")]
    assert tg.to(cfg.heirs_chat_id) == []


def test_propose_changes_nothing(env, db, bridge):
    before = snapshot(db, bridge)

    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", None)

    run(go())
    assert snapshot(db, bridge) == before
    assert [c[0] for c in bridge.calls] == []




def test_one_entry_fragment_trashed(env, db, bridge, tg, cfg, clock):
    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", "09:14")
        answer = await box.deleter.on_callback("yes:" + last_pid(tg))
        return answer

    answer = run(go())
    assert answer == texts.DELETE_APPLIED.format(what=WHAT)  # «Удалено» сразу, без шага 2
    assert bridge.files[P8] == "## 10:00\nКупил хлеб\n![фото](2026-12-08/1000.jpg)\n"
    assert "Вчера гулял у моря" in bridge.trashed["2026/2026-12-08 удалено 0914.md"]
    assert bridge.trashed[VOICE] == b"VOICE" and VOICE not in bridge.blobs and PHOTO in bridge.blobs
    assert db.one("SELECT text FROM days WHERE day='2026-12-08'")[0] == bridge.files[P8]
    assert [r["time"] for r in db.q("SELECT time FROM entries WHERE day='2026-12-08'")] == ["10:00"]
    assert db.one("SELECT count(*) FROM files WHERE path=?", VOICE)[0] == 0
    assert not (cfg.media_dir / VOICE).exists() and (cfg.media_dir / PHOTO).exists()
    assert db.one("SELECT count(*) FROM emb")[0] == db.one("SELECT count(DISTINCT hash) FROM chunks")[0] == 2
    assert len(tg.to(cfg.owner_id)) == 1  # только предложение: ответ «Удалено» — на кнопке, отдельно не шлётся
    assert tg.to(cfg.heirs_chat_id) == [] and db.get("delete_proposal") is None


def test_delete_drops_covering_reviews(env, db, bridge, tg, cfg, clock):
    """LOG-15: удаление записи стирает сохранённые разборы и шаги, чей период включает её день; другие остаются."""
    from logbot import reminders

    week = db.add_review("2026-12-04", "2026-12-10", "Разбор с цитатой про море", NOW)
    other = db.add_review("2026-11-01", "2026-11-07", "Разбор ноября", NOW)
    db.set(reminders.STATE_KEY, [{"id": "a", "rid": week, "step": "шаг про море", "start": "2026-12-04",
                                  "end": "2026-12-10", "due": NOW, "created": NOW},
                                 {"id": "b", "rid": other, "step": "шаг ноября", "start": "2026-11-01",
                                  "end": "2026-11-07", "due": NOW, "created": NOW}])

    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", "09:14")
        await box.deleter.on_callback("yes:" + last_pid(tg))

    run(go())
    assert db.review(week) is None and db.review(other)["html"] == "Разбор ноября"
    assert [i["id"] for i in db.get(reminders.STATE_KEY)] == ["b"]
    assert "цитатой про море" not in "\n".join(db.conn.iterdump())


def test_whole_day_trashed(env, db, bridge, tg, cfg):
    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", None)
        assert tg.sent[-1]["text"].startswith(head("2026-12-08", None, 2, 1, 1)) and "Купил хлеб" in tg.sent[-1]["text"]
        await box.deleter.on_callback("yes:" + last_pid(tg))

    run(go())
    assert P8 not in bridge.files and bridge.trashed[P8] == DAYS["2026-12-08"]
    assert {VOICE, PHOTO} <= set(bridge.trashed) and not bridge.blobs
    assert db.one("SELECT count(*) FROM days WHERE day='2026-12-08'")[0] == 0
    assert db.one("SELECT count(*) FROM chunks WHERE day='2026-12-08'")[0] == 0
    assert db.one("SELECT count(*) FROM entries")[0] == 0 and db.one("SELECT count(*) FROM files")[0] == 0
    assert not (cfg.media_dir / "2026/2026-12-08").exists()
    assert "2026/2026-12-07.md" in bridge.files
    assert tg.to(cfg.heirs_chat_id) == []




def test_gone_from_search_and_days(env, db, tg):
    async def go():
        box = env.make()
        before = box.search.words("гулял")
        await box.deleter.propose("2026-12-08", "09:14")
        await box.deleter.on_callback("yes:" + last_pid(tg))
        return before, box.search.words("гулял"), box.search.words("хлеб")

    before, after, kept = run(go())
    assert before and after == [] and kept
    assert "гулял" not in db.one("SELECT text FROM days WHERE day='2026-12-08'")[0]


def test_owner_button_via_bot_edits_with_applied(env, db, bridge, tg, cfg, clock):
    async def go():
        box = env.make()
        bot, _ = bot_for(cfg, db, bridge, tg, clock, box.deleter)
        await box.deleter.propose("2026-12-08", "09:14")
        await asyncio.wait_for(bot.handle_update(cq("delete:yes:" + last_pid(tg))), 2)

    run(go())
    applied = texts.DELETE_APPLIED.format(what=WHAT)
    assert tg.answers[0]["text"] == applied
    assert tg.edits[-1]["text"] == "Удалить?\n\n→ " + applied
    assert VOICE in bridge.trashed and len(tg.to(cfg.owner_id)) == 1


def test_sync_after_delete_does_not_return(env, db, bridge, tg):
    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", "09:14")
        await box.deleter.on_callback("yes:" + last_pid(tg))
        await Sync(db, bridge, box.search).run_once()
        return box.search.words("гулял")

    assert run(go()) == []
    assert "гулял" not in db.one("SELECT text FROM days WHERE day='2026-12-08'")[0]


def test_same_time_blocks_all_shown_and_deleted(env, db, bridge, tg):
    text = "## 08:00\nпервая\n\n## 09:00\nсередина\n\n## 08:00\nвторая\n"
    db.x("UPDATE days SET text=? WHERE day='2026-12-08'", text)
    bridge.files[P8] = text

    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", "08:00")
        shown = tg.sent[-1]["text"]
        await box.deleter.on_callback("yes:" + last_pid(tg))
        return shown

    shown = run(go())
    assert "первая" in shown and "вторая" in shown and shown.startswith(head("2026-12-08", "08:00", 2, 0, 0)) and "середина" not in shown
    assert bridge.files[P8] == "## 09:00\nсередина\n"
    assert db.one("SELECT text FROM days WHERE day='2026-12-08'")[0] == "## 09:00\nсередина\n"


def test_no_keeps_everything(env, db, bridge, tg):
    before = snapshot(db, bridge)

    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", None)
        pid = last_pid(tg)
        assert await box.deleter.on_callback("no:" + pid) == texts.DELETE_REJECTED
        assert await box.deleter.on_callback("yes:" + pid) == texts.DELETE_NONE  # старая кнопка

    run(go())
    assert snapshot(db, bridge) == before


def test_expired_after_10_min(env, db, bridge, tg, clock):
    before = snapshot(db, bridge)

    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", None)
        pid = last_pid(tg)
        clock.advance(delete.TTL + 1)
        assert await box.deleter.on_callback("yes:" + pid) == texts.DELETE_EXPIRED
        assert await box.deleter.on_callback("yes:" + pid) == texts.DELETE_NONE

    run(go())
    assert delete.TTL == 600
    assert snapshot(db, bridge) == before


def test_yes_just_before_expiry_works(env, bridge, tg, clock):
    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", "10:00")
        clock.advance(delete.TTL - 1)
        answer = await box.deleter.on_callback("yes:" + last_pid(tg))
        return answer

    assert run(go()) == texts.DELETE_APPLIED.format(what=delete._what("2026-12-08", "10:00"))
    assert "Купил хлеб" not in bridge.files[P8]


def test_new_proposal_replaces_old(env, bridge, tg):
    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", "09:14")
        old = last_pid(tg)
        await box.deleter.propose("2026-12-08", "10:00")
        return await box.deleter.on_callback("yes:" + old)

    assert run(go()) == texts.DELETE_NONE and bridge.trashed == {}


def bot_for(cfg, db, bridge, tg, clock, deleter):
    async def notify(_):
        pass

    async def geocode(lat, lon):
        return ""

    ob = Outbox(db, bridge, cfg.media_dir, notify, clock=clock)
    bot = Bot(cfg, db, tg, ob, geocode, lambda: {}, clock=clock)
    bot.callbacks["delete"] = deleter.on_callback
    bot.ack_wait = 0.1
    return bot, ob


def cq(data, sender=OWNER, chat_id=OWNER):
    return {"update_id": 1, "callback_query": {
        "id": "cb", "from": {"id": sender}, "data": data,
        "message": {"message_id": 7, "chat": {"id": chat_id, "type": "private"}, "text": "Удалить?"}}}


def test_callback_from_stranger_ignored(env, db, bridge, tg, cfg, clock):
    before = snapshot(db, bridge)

    async def go():
        box = env.make()
        bot, _ = bot_for(cfg, db, bridge, tg, clock, box.deleter)
        await box.deleter.propose("2026-12-08", None)
        pid = last_pid(tg)
        await bot.handle_update(cq(f"delete:yes:{pid}", sender=222, chat_id=222))
        await bot.handle_update(cq(f"delete:yes:{pid}", chat_id=cfg.heirs_chat_id))

    run(go())
    assert snapshot(db, bridge) == before and db.get("delete_proposal") is not None
    assert tg.answers == [] and tg.to(cfg.heirs_chat_id) == []


def test_text_da_is_not_confirmation(env, db, bridge, tg, cfg, clock):
    async def go():
        box = env.make()
        bot, _ = bot_for(cfg, db, bridge, tg, clock, box.deleter)
        await box.deleter.propose("2026-12-08", None)
        await bot.handle_update({"update_id": 2, "message": {
            "message_id": 9, "date": int(NOW), "from": {"id": OWNER},
            "chat": {"id": OWNER, "type": "private"}, "text": "да"}})
        await bot.drain()

    run(go())
    assert P8 in bridge.files and bridge.trashed == {} and db.get("delete_proposal") is not None
    assert db.one("SELECT count(*) FROM entries WHERE text='да'")[0] == 1  # это обычная запись










def test_life_mark_not_backwards(env, db, bridge, tg, cfg, clock):
    db.set("last_contact", NOW - 30 * 86400)
    bridge.last_here_ms = int((NOW - 30 * 86400) * 1000)

    async def go():
        box = env.make()
        bot, ob = bot_for(cfg, db, bridge, tg, clock, box.deleter)
        await box.deleter.propose("2026-12-08", None)
        clock.advance(60)
        await box.deleter.on_callback("yes:" + last_pid(tg))
        await ob.step()  # задача mark уходит в мост

    run(go())
    assert db.get("last_contact") == NOW + 60
    assert bridge.last_here_ms == int((NOW + 60) * 1000)
    assert [json.loads(r["payload"]) for r in db.q("SELECT payload FROM jobs WHERE kind='mark'")] == [
        {"ts_ms": int((NOW + 60) * 1000)}]




def test_open_jobs_at_yes_nothing_deleted(env, db, bridge, tg):
    before_files = dict(bridge.files)

    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", "09:14")
        db.add_job("patch_entry", {"entry_id": 1}, day="2026-12-08")
        return await box.deleter.on_callback("yes:" + last_pid(tg))

    assert run(go()) == texts.DELETE_BUSY
    assert bridge.files == before_files and bridge.trashed == {}
    assert "trash_entry" not in [c[0] for c in bridge.calls]


def test_old_bridge_clear_error_nothing_deleted(env, db, bridge, tg):
    bridge.unknown_ops.add("trash_entry")
    before = snapshot(db, bridge)

    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", None)
        answer = await box.deleter.on_callback("yes:" + last_pid(tg))
        return answer

    assert run(go()) == texts.DELETE_BRIDGE_OLD
    assert snapshot(db, bridge) == before


def test_bridge_down_nothing_deleted(env, db, bridge, tg):
    before = snapshot(db, bridge)

    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", None)
        bridge.down = True
        return await box.deleter.on_callback("yes:" + last_pid(tg))

    assert run(go()) == texts.DELETE_FAILED
    bridge.down = False
    assert snapshot(db, bridge) == before


# --- вложения: только файлы папки этого дня (правило dayFile_ моста) ----------------------

def test_foreign_links_not_deleted(env, db, bridge, tg, cfg):
    """`..`, чужой день и веб-ссылка в тексте записи: ни на Диске, ни локально они не стираются."""
    other = "2026/2026-12-07/0800.ogg"
    bridge.blobs[other] = b"OTHER"
    (cfg.media_dir / other).parent.mkdir(parents=True, exist_ok=True)
    (cfg.media_dir / other).write_bytes(b"OTHER")
    db.x("INSERT INTO files(path, file_id, url) VALUES(?,?,?)", other, "id", "https://drive.example/" + other)
    sentinel = cfg.data_dir / "keep.txt"
    sentinel.write_text("x")
    text = ("## 09:14\nВчера гулял у моря\n[голос](2026-12-08/0914.ogg)\n[база](../../log.db)\n"
            "[ключ](../../keep.txt)\n[вчера](2026-12-07/0800.ogg)\n[сайт](https://example.com/a.ogg)\n"
            "![веб](http://example.com/p.jpg)\n\n## 10:00\nКупил хлеб\n![фото](2026-12-08/1000.jpg)\n")
    db.x("UPDATE days SET text=? WHERE day='2026-12-08'", text)
    bridge.files[P8] = text

    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", "09:14")
        assert tg.sent[-1]["text"].startswith(head("2026-12-08", "09:14", 1, 1, 0))
        assert db.get("delete_proposal")["files"] == [VOICE]
        await box.deleter.on_callback("yes:" + last_pid(tg))

    run(go())
    assert cfg.db_path.exists() and sentinel.exists() and db.one("SELECT count(*) FROM days")[0] == 2
    assert (cfg.media_dir / other).read_bytes() == b"OTHER" and bridge.blobs[other] == b"OTHER"
    assert db.one("SELECT count(*) FROM files WHERE path=?", other)[0] == 1
    assert other not in bridge.trashed and VOICE in bridge.trashed and not (cfg.media_dir / VOICE).exists()


def test_photo_sent_after_snapshot_is_cleaned(env, db, bridge, tg, cfg):
    """Фото ушло на Диск, sync ещё не прошёл (`days` без блока), владелец удаляет весь день:
    фото уходит в корзину, а локальный файл и строка `files` тоже чистятся (иначе остались бы на сервере)."""
    late = "2026/2026-12-08/1100.jpg"

    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", None)
        assert late not in db.get("delete_proposal")["files"]
        # После propose очередь отправила новую запись: блок и фото есть на Диске, но не в days.
        bridge.files[P8] += "\n## 11:00\nОбед\n![фото](2026-12-08/1100.jpg)\n"
        bridge.blobs[late] = b"LATE"
        (cfg.media_dir / late).write_bytes(b"LATE")
        db.x("INSERT INTO files(path, file_id, url) VALUES(?,?,?)", late, "id", "https://drive.example/" + late)
        db.add_entry(day="2026-12-08", time="11:00", text="Обед", sent=1,
                     attachments=[{"kind": "photo", "name": "1100.jpg"}])
        await box.deleter.on_callback("yes:" + last_pid(tg))

    run(go())
    assert late in bridge.trashed and P8 in bridge.trashed
    assert not (cfg.media_dir / late).exists() and not (cfg.media_dir / "2026/2026-12-08").exists()
    assert db.one("SELECT count(*) FROM files WHERE path LIKE '2026/2026-12-08/%'")[0] == 0
    assert db.one("SELECT count(*) FROM entries WHERE day='2026-12-08'")[0] == 0


def test_photo_only_in_entries_is_cleaned(env, db, bridge, tg, cfg):
    """Мост не вернул путь (старый ответ без trashed), а в days ссылки нет: файл берётся из entries.attachments."""
    late = "2026/2026-12-08/1005.jpg"
    (cfg.media_dir / late).write_bytes(b"LATE")
    db.x("INSERT INTO files(path, file_id, url) VALUES(?,?,?)", late, "id", "https://drive.example/" + late)
    db.add_entry(day="2026-12-08", time="10:00", text="ещё фото", sent=1,
                 attachments=[{"kind": "photo", "name": "1005.jpg"}, {"kind": "photo", "name": "../../log.db"}])

    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", "10:00")
        await box.deleter.on_callback("yes:" + last_pid(tg))

    run(go())
    assert not (cfg.media_dir / late).exists() and cfg.db_path.exists()
    assert db.one("SELECT count(*) FROM files WHERE path=?", late)[0] == 0


# --- гонка с синхронизацией ------------------------------------------------------------------

def test_slow_sync_read_does_not_restore_deleted(env, db, bridge, tg):
    """Ответ `read` начат до «Да» и приходит после: удалённый текст не возвращается в days, поиск и эмбеддинги."""
    bridge.modified[P8] = 2  # день изменился на Диске — sync его перечитает

    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", "09:14")
        pid = last_pid(tg)
        gate = asyncio.Event()
        bridge.hold["read"] = gate
        sync = Sync(db, bridge, box.search, lock=box.deleter.lock)
        sync_task = asyncio.create_task(sync.run_once())
        while not any(op == "read" for op, _ in bridge.calls):
            await asyncio.sleep(0)
        yes = asyncio.create_task(box.deleter.on_callback("yes:" + pid))
        for _ in range(20):
            await asyncio.sleep(0)
        assert "trash_entry" not in [op for op, _ in bridge.calls]  # удаление ждёт конца чтения
        gate.set()
        await sync_task
        await yes
        await Sync(db, bridge, box.search, lock=box.deleter.lock).run_once()
        return box.search.words("гулял")

    assert run(go()) == []
    assert "гулял" not in db.one("SELECT text FROM days WHERE day='2026-12-08'")[0]
    assert db.one("SELECT count(*) FROM chunks WHERE text LIKE '%гулял%'")[0] == 0
    assert db.one("SELECT count(*) FROM emb WHERE hash NOT IN (SELECT hash FROM chunks)")[0] == 0


# --- доработки по заметкам agy ----------------------------------------------------------
















def test_long_entry_truncated_with_hidden_count(env, db, bridge, tg, cfg, clock):
    long = "## 09:14\n" + "\n".join(f"строка {i} " + "слово " * 20 for i in range(200)) + "\n"
    db.x("UPDATE days SET text=? WHERE day=?", long, "2026-12-08")

    async def go():
        box = env.make()
        bot, _ = bot_for(cfg, db, bridge, tg, clock, box.deleter)
        await box.deleter.propose("2026-12-08", "09:14")
        sent = list(tg.to(cfg.owner_id))
        upd = cq("delete:yes:" + last_pid(tg))
        upd["callback_query"]["message"]["text"] = sent[-1]["text"]
        await bot.handle_update(upd)
        return sent

    sent = run(go())
    assert len(sent) == 1 and sent[0]["reply_markup"]  # одно сообщение, кнопки на нём
    msg = sent[0]["text"]
    assert msg.endswith("\n\n" + texts.CAPTION_BUTTONS) and len(msg) <= 4096  # подпись LOG-18 после _fit
    msg = msg.removesuffix("\n\n" + texts.CAPTION_BUTTONS)
    assert len(msg) <= delete.PROPOSAL_LIMIT
    body = long.strip().removeprefix("## 09:14\n")
    tail = re.search(re.escape(texts.DELETE_TRUNCATED).replace(re.escape("{n}"), r"(\d+)") + "$", msg)
    hidden = int(tail.group(1))
    kept = msg[:tail.start()].split("———\n## 09:14\n", 1)[1].removesuffix("\n")
    assert body.startswith(kept) and hidden == len("———\n## 09:14\n" + body) - len("———\n## 09:14\n" + kept)
    edited = tg.edits[-1]["text"]
    assert "→ " + texts.DELETE_APPLIED.format(what=WHAT) in edited and len(edited) <= 4096
    assert texts.CAPTION_BUTTONS not in edited  # кнопок больше нет — подпись вырезана при правке


def test_short_entry_not_truncated(env, tg):
    async def go():
        await env.make().deleter.propose("2026-12-08", "09:14")

    run(go())
    assert texts.DELETE_TRUNCATED.split("{n}")[0] not in tg.sent[-1]["text"] and "Вчера гулял у моря" in tg.sent[-1]["text"]


# --- «Удалить последнюю запись» владельцем из мини-приложения (LOG-13) ----------------------

def test_owner_proposal_wording(env, db, bridge, tg, cfg):
    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", "09:14", by="owner")
        return box

    box = run(go())
    msg = tg.to(cfg.owner_id)[-1]
    assert msg["text"].startswith(head("2026-12-08", "09:14", 1, 1, 0, by="owner"))  # формулировки — tests/test_texts.py
    assert "Вчера гулял у моря" in msg["text"] and msg["reply_markup"]["inline_keyboard"][0][0]["text"] == texts.DELETE_YES
    assert db.get(delete.PROPOSAL_KEY)["by"] == "owner"

    async def busy_then_failed():
        db.add_job("patch_entry", {"entry_id": 1}, day="2026-12-08")
        busy = await box.deleter.on_callback("yes:" + last_pid(tg))
        db.x("UPDATE jobs SET done_at=1")
        await box.deleter.propose("2026-12-08", "09:14", by="owner")
        bridge.down = True
        return busy, await box.deleter.on_callback("yes:" + last_pid(tg))

    busy, failed = run(busy_then_failed())
    assert busy == texts.DELETE_BUSY_OWNER and failed == texts.DELETE_FAILED_OWNER
    assert bridge.trashed == {}


def test_advisor_proposal_wording_unchanged(env, db, tg, cfg):
    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", "09:14")

    run(go())
    assert tg.to(cfg.owner_id)[-1]["text"].startswith(head("2026-12-08", "09:14", 1, 1, 0))
    assert db.get(delete.PROPOSAL_KEY)["by"] == "advisor"


# --- разговор (LOG-19) --------------------------------------------------------------------------

CONV = ("## 11:00\nБот (разбор, 10:58):\n> Разбор недели\nЯ:\nа почему?\n\n"
        "## 11:00\nСоветчик:\n> Потому что море.\n")


def test_delete_conversation_removes_replica_and_answer(env, db, bridge, tg, cfg):
    """Удаление реплики по времени снимает и блок советчика той же минуты, обе строки `entries` и его текст
    в `bot_msgs` (больше не цитируется как «ответ выше»); остальное в дне остаётся."""
    from logbot import marks

    text = DAYS["2026-12-08"] + "\n" + CONV
    db.x("UPDATE days SET text=? WHERE day='2026-12-08'", text)
    index_day(db, "2026-12-08", text)
    bridge.files[P8] = text
    db.add_entry(day="2026-12-08", time="11:00", text="а почему?", sent=1, quote_label="Бот (разбор, 10:58)",
                 quote="Разбор недели")
    aid = db.add_entry(source="advisor", day="2026-12-08", time="11:00", text="Потому что море.", sent=1, quiet=1)
    marks.remember(db, [950, 951], "followup", "Потому что море.", NOW, NOW)
    marks.link_entry(db, [950, 951], aid)
    marks.remember(db, [960], "echo", "чужой отклик", NOW, NOW)

    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", "11:00")
        await box.deleter.on_callback("yes:" + last_pid(tg))

    run(go())
    assert bridge.files[P8] == DAYS["2026-12-08"]
    assert db.one("SELECT text FROM days WHERE day='2026-12-08'")[0] == DAYS["2026-12-08"]
    assert [r["time"] for r in db.q("SELECT time FROM entries ORDER BY id")] == ["09:14", "10:00"]
    assert marks.quote_for(db, 951, NOW) is None and marks.quote_for(db, 960, NOW) is not None
    assert "Потому что море" not in "\n".join(db.conn.iterdump())


def _conversation(db, bridge):
    """Реплика владельца в 11:00 уже на Диске, советчик ещё думает над ответом."""
    text = DAYS["2026-12-08"] + "\n## 11:00\nБот (разбор, 10:58):\n> Разбор недели\nЯ:\nа почему?\n"
    db.x("UPDATE days SET text=? WHERE day='2026-12-08'", text)
    index_day(db, "2026-12-08", text)
    bridge.files[P8] = text
    return db.add_entry(day="2026-12-08", time="11:00", text="а почему?", sent=1,
                        quote_label="Бот (разбор, 10:58)", quote="Разбор недели")


def test_answer_during_trash_not_saved(env, db, bridge, tg, cfg):
    """Ответ советчика пришёл, пока мост удаляет реплику: запись советчика ждёт замок удаления и после него
    реплики уже нет — одинокого блока «Советчик:» в дневнике не будет (LOG-19, п. 8)."""
    from logbot.jobs import Jobs

    eid = _conversation(db, bridge)

    async def go():
        box = env.make()
        jobs = Jobs(cfg, db, tg, None, clock=lambda: NOW, lock=box.deleter.lock)
        await box.deleter.propose("2026-12-08", "11:00")
        gate = asyncio.Event()
        bridge.hold["trash_entry"] = gate
        yes = asyncio.create_task(box.deleter.on_callback("yes:" + last_pid(tg)))
        while not any(op == "trash_entry" for op, _ in bridge.calls):
            await asyncio.sleep(0)
        save = asyncio.create_task(jobs._save_answer({"entry_id": eid}, ([950], "Потому что море.")))
        for _ in range(20):
            await asyncio.sleep(0)
        assert not save.done()  # ждёт конца удаления
        gate.set()
        assert (await yes) == texts.DELETE_APPLIED.format(what=delete._what("2026-12-08", "11:00"))
        assert await save is None

    run(go())
    assert db.one("SELECT count(*) FROM entries WHERE source='advisor'")[0] == 0
    assert db.days_with_open_jobs() == set()
    assert "11:00" not in bridge.files[P8] and "Советчик" not in bridge.files[P8]


def test_answer_saved_while_delete_waits_lock_is_busy(env, db, bridge, tg, cfg):
    """Ответ советчика записан, пока «Да» ждало замок (его держала синхронизация): удаление повторно проверяет
    очередь под замком и отвечает «занято», ничего не удаляя, — иначе очередь дописала бы ответ после удаления."""
    from logbot.jobs import Jobs

    eid = _conversation(db, bridge)

    async def go():
        box = env.make()
        jobs = Jobs(cfg, db, tg, None, clock=lambda: NOW, lock=box.deleter.lock)
        await box.deleter.propose("2026-12-08", "11:00")
        await box.deleter.lock.acquire()  # как sync.run_once
        save = asyncio.create_task(jobs._save_answer({"entry_id": eid}, ([950], "Потому что море.")))
        for _ in range(5):
            await asyncio.sleep(0)
        yes = asyncio.create_task(box.deleter.on_callback("yes:" + last_pid(tg)))  # очередь ещё пуста
        for _ in range(5):
            await asyncio.sleep(0)
        box.deleter.lock.release()  # замок первым берёт ответ советчика, за ним — удаление
        assert await save is not None
        return await yes

    assert run(go()) == texts.DELETE_BUSY
    assert "trash_entry" not in [op for op, _ in bridge.calls]
    assert db.one("SELECT count(*) FROM entries WHERE source='advisor'")[0] == 1


def test_delete_erases_memory_of_entry(env, db, bridge, tg):
    """LOG-22: нити, договорённости, семена удалённой записи стираются, сводка с ней — целиком; чужие остаются."""
    from logbot import memory

    gone = db.one("SELECT id FROM entries WHERE time='09:14'")[0]
    kept = db.one("SELECT id FROM entries WHERE time='10:00'")[0]
    for eid, text in ((gone, "море"), (kept, "хлеб")):
        db.ins("INSERT INTO threads(entry_id, text, due, created) VALUES(?,?,NULL,?)", eid, text, NOW)
        db.ins("INSERT INTO story_seeds(entry_id, text, created) VALUES(?,?,?)", eid, text, NOW)
        db.ins("INSERT INTO practices(entry_id, practice, text, check_day, created) VALUES(?,?,?,?,?)",
               eid, text, text, "2026-12-12", NOW)
    db.set(memory.SUMMARY_KEY, {"text": "Гулял у моря", "entry_ids": [gone], "updated": NOW})

    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", "09:14")
        await box.deleter.on_callback("yes:" + last_pid(tg))

    run(go())
    for table in ("threads", "story_seeds", "practices"):
        assert [r["entry_id"] for r in db.q(f"SELECT entry_id FROM {table}")] == [kept]
    assert memory.summary(db) is None


def test_delete_erases_stage2_memory(env, db, bridge, tg):
    """LOG-22 этап 2: тяжёлые записи, сюжеты, аудио-главы удалённой записи и клетки карты её дня стираются."""
    gone = db.one("SELECT id FROM entries WHERE time='09:14'")[0]
    kept = db.one("SELECT id FROM entries WHERE time='10:00'")[0]
    for eid in (gone, kept):
        db.x("INSERT INTO heavy_entries(entry_id, severity, created) VALUES(?,?,?)", eid, 3, NOW)
        db.ins("INSERT INTO arcs(entry_id, source, text, created) VALUES(?,?,?,?)", eid, "thread", "x", NOW)
        db.x("INSERT INTO audio_chapters(entry_id, title, created) VALUES(?,?,?)", eid, "глава", NOW)
    db.x("INSERT INTO life_map(day, decade, sphere) VALUES('2026-12-08', 1990, 'семья')")
    db.x("INSERT INTO life_map(day, decade, sphere) VALUES('2026-12-01', 2000, 'работа')")
    db.x("INSERT INTO life_map_days(day, done) VALUES('2026-12-08', ?)", NOW)

    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", "09:14")
        await box.deleter.on_callback("yes:" + last_pid(tg))

    run(go())
    for table in ("heavy_entries", "arcs", "audio_chapters"):
        assert [r["entry_id"] for r in db.q(f"SELECT entry_id FROM {table}")] == [kept]
    assert [r["day"] for r in db.q("SELECT day FROM life_map")] == ["2026-12-01"]
    assert db.q("SELECT * FROM life_map_days") == []


def test_delete_erases_portrait_stoplist_and_triage_log(env, db, bridge, tg):
    """LOG-17: наблюдения портрета, стоп-лист и разбор лёгкого слоя удалённой записи стираются; файл портрета
    пересоберётся (`dirty`); чужие остаются."""
    from logbot import memory

    gone = db.one("SELECT id FROM entries WHERE time='09:14'")[0]
    kept = db.one("SELECT id FROM entries WHERE time='10:00'")[0]
    for eid in (gone, kept):
        db.ins("INSERT INTO portrait(entry_id, day, time, category, person, text, created, updated) "
               "VALUES(?,?,?,?,?,?,?,?)", eid, "2026-12-08", "09:14", "helps", "", f"п{eid}", NOW, NOW)
        db.ins("INSERT INTO portrait_rejected(entry_id, category, text, created) VALUES(?,?,?,?)",
               eid, "values", f"с{eid}", NOW)
        memory.log_triage(db, "batch", [eid], "vent", "be_with", "", "none", None, None, NOW)
    db.set(memory.PORTRAIT_FILE_KEY, {"dirty": False, "put_at": NOW})

    async def go():
        box = env.make()
        await box.deleter.propose("2026-12-08", "09:14")
        await box.deleter.on_callback("yes:" + last_pid(tg))

    run(go())
    for table in ("portrait", "portrait_rejected"):
        assert [r["entry_id"] for r in db.q(f"SELECT entry_id FROM {table}")] == [kept]
    assert [r["entry_ids"] for r in db.q("SELECT entry_ids FROM triage_log")] == [f"[{kept}]"]
    assert db.get(memory.PORTRAIT_FILE_KEY)["dirty"] is True
