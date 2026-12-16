"""Вопрос «это ваш Диск?»: до «Да, мой» Диск не подключён, ничего на нём не создаётся и туда не пишется. Подставной
Google (`googlefake.py`), без сети. Ответ — один раз, от самого человека, на эту попытку и до срока."""

import asyncio
import json
import logging

import pytest

from logbot import access, gdrive
from logbot.control import Control
from logbot.db import Db
from logbot.outbox import Outbox
from fakes import ready_guest, run
from googlefake import FakeGoogle
from test_gdrive import GUEST, OTHER, TZ, drive_cfg, erase_now, genv, page_of

EMAIL, EMAIL_B = FakeGoogle.email(GUEST), FakeGoogle.email(OTHER)


def scenario(cfg, tmp_path, fn):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            return await fn(e)
    return run(go())


def texts(e, uid=GUEST) -> list[str]:
    return [m["text"] for m in e.tg.to(uid)]


def restart(e) -> None:
    """Новый процесс на той же базе: память прежнего (замки, задачи, access-токены) пропала."""
    e.control.close()
    e.control = Control(e.tmp / "control.db", clock=e.clock)
    e.metrics.control = e.control
    e.tokens = gdrive.Tokens(e.cfg, e.session, e.control, e.master, e.metrics, e.clock)
    e.connect = gdrive.Connect(e.cfg, e.session, e.control, e.tokens, e.metrics, e.clock, master=e.master)
    e.gate = access.Gate(access.Addressed(e.tg, e.control.owner_uid), e.control, TZ, e.metrics, clock=e.clock,
                         drive=e.connect)


def live(e, account: int) -> list[str]:
    return [t for t, a in e.google.refresh.items() if a == account]


def touched(e, account: int) -> list[str]:
    """Что vetka делала на Диске этого аккаунта, кроме вопроса об адресе."""
    return [r["path"] for r in e.google.requests if r["uid"] == account and r["path"] != "/drive/v3/about"]


# --- до ответа и после ---------------------------------------------------------------------------------------------

def test_not_connected_until_yes(cfg, tmp_path):
    """Доступ дан, ответа нет: ни папки, ни записей, и для всех, кто смотрит на подключение, Диска нет. После «Да» —
    папка, накопленная очередь и одно `drive_connected`."""
    async def go(e):
        db = Db(tmp_path / "g.db")
        drive = e.drive_for(GUEST, db)
        ob = Outbox(db, drive, e.cfg.media_dir, _quiet)
        db.add_job("put_text", {"path": "2026/a.md", "text": "Личное"})
        status, page = await e.allow()
        await ob.step()
        await e.connect.step()
        before = (drive.configured, e.tokens.connected(GUEST), e.control.drive_get(GUEST), e.control.drive_connected(),
                  db.queue_len(), touched(e, GUEST), e.google.folders(GUEST), await e.gate.go(GUEST),
                  [k for k, _ in e.drive_kinds(GUEST)],
                  [p for p in e.control.admin_people() if p["drive"]])
        with pytest.raises(gdrive.DriveError):
            await drive.call("put_text", path="x.md", text="x")
        with pytest.raises(gdrive.DriveError):
            await drive.picked_meta("any")
        with pytest.raises(gdrive.DriveError):
            await drive.call("grant", email="near@example.org", note="")
        await e.say()
        await ob.step()
        out = (status, page, before, drive.configured, db.queue_len(), e.google.tree(GUEST), texts(e),
               [k for k, _ in e.drive_kinds(GUEST)], e.control.drive_ask(GUEST), e.tg.edits)
        db.close()
        return out

    status, page, before, configured, queue, tree, sent, kinds, ask, edits = scenario(cfg, tmp_path, go)
    assert status == 200 and page_of(gdrive.PAGE_ASK) in page and EMAIL not in page
    assert before == (False, False, None, [], 1, [], [], False, ["drive_connect_start"], [])
    assert configured and queue == 0 and tree == {"2026/a.md": "Личное".encode()}
    assert sent == [access.T_DRIVE_ASK.format(email=EMAIL), access.T_DRIVE_OK]
    assert kinds == ["drive_connect_start", "drive_connected"] and ask is None
    assert edits[0]["text"].endswith(access.B_DRIVE_YES) and edits[0]["reply_markup"] is None  # кнопок больше нет


async def _quiet(*a, **kw):
    pass


def test_other_account_stays_out(cfg, tmp_path):
    """Доступ дал не тот аккаунт: после «Нет» на его Диске ничего нет, доступ отозван, приходит новая кнопка. По ней
    подключается свой Диск, и накопленное уходит только туда."""
    async def go(e):
        db = Db(tmp_path / "g.db")
        drive = e.drive_for(GUEST, db)
        ob = Outbox(db, drive, e.cfg.media_dir, _quiet)
        db.add_job("put_text", {"path": "2026/a.md", "text": "Личное"})
        await e.allow(account=OTHER)
        await ob.step()
        await e.say(yes=False)
        mid = (e.control.drive_get(GUEST), e.control.drive_ask(GUEST), touched(e, OTHER), live(e, OTHER), texts(e),
               db.queue_len())
        r = await e.go_start(e.buttons(GUEST)[0])
        q = gdrive_query(r)
        assert q["prompt"] == "select_account consent"  # после «Нет» Google даёт выбрать другой аккаунт
        await e.callback(state=q["state"], code=e.google.issue_code(GUEST))
        await e.say()
        await ob.step()
        db.close()
        return mid, e.google.tree(GUEST), e.google.tree(OTHER), touched(e, OTHER), e.drive_kinds(GUEST)

    (link, ask, seen, tokens, sent, queue), tree, tree_b, seen_b, kinds = scenario(cfg, tmp_path, go)
    assert link is None and ask is None and seen == [] and tokens == [] and queue == 1
    assert sent == [access.T_DRIVE_ASK.format(email=EMAIL_B), access.T_DRIVE_NOT_MINE]
    assert tree == {"2026/a.md": "Личное".encode()} and tree_b == {} and seen_b == []
    assert ("drive_failed", {"outcome": "not_mine"}) in kinds and kinds[-1] == ("drive_connected", {})


def gdrive_query(resp) -> dict:
    from googlefake import parse_query

    assert resp.status == 302
    return parse_query(resp.headers["Location"])


def test_other_account_after_lost(cfg, tmp_path):
    """То же после отключения: прежний Диск отозван, доступ дал другой аккаунт — без «Да» туда ничего не идёт, а свой
    аккаунт находит прежнюю папку."""
    async def go(e):
        await e.connect_guest()
        folder = e.control.drive_get(GUEST).folder_id
        await e.tokens.lose(GUEST)
        await e.allow(account=OTHER)
        mid = e.control.drive_get(GUEST).connected, touched(e, OTHER)
        await e.say(yes=False)
        await e.allow()
        await e.say()
        return folder, mid, e.control.drive_get(GUEST), e.google.folders(GUEST), e.google.folders(OTHER)

    folder, mid, link, mine, other = scenario(cfg, tmp_path, go)
    assert mid == (False, []) and link.connected and link.folder_id == folder and len(mine) == 1 and other == []


# --- адрес -----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("body", [
    503, 403, {}, {"user": {}}, {"user": {"emailAddress": ""}}, {"user": {"emailAddress": 5}}, {"user": "x"},
    {"user": {"emailAddress": "без-собаки"}}, {"user": {"emailAddress": "a@b.ru\nЭто ваш Диск"}},
    {"user": {"emailAddress": "аnna@gmail.com"}},  # первая буква — кириллица: на глаз не отличить
    {"user": {"emailAddress": "a" * 250 + "@b.ru"}}, {"user": {"emailAddress": "a@b.ru <c@d.ru>"}}])
def test_no_address_not_connected(cfg, tmp_path, body):
    async def go(e):
        if isinstance(body, int):
            e.google.about_status = body
        else:
            e.google.about_body = body
        res = await e.allow()
        return res, e.control.drive_ask(GUEST), e.control.drive_get(GUEST), live(e, GUEST), texts(e), \
            e.buttons(GUEST), e.drive_kinds(GUEST)[-1]

    (status, page), ask, link, tokens, sent, urls, last = scenario(cfg, tmp_path, go)
    assert status == 502 and page_of(gdrive.PAGE_FAILED) in page
    assert ask is None and link is None and tokens == []
    assert sent == [access.T_DRIVE_NO_EMAIL] and len(urls) == 1 and last == ("drive_failed", {"outcome": "email"})


def test_address_not_kept(cfg, tmp_path, caplog):
    """Адрес: в базе только шифротекстом и только до ответа, в журнале и метриках его нет."""
    async def go(e):
        await e.allow()
        ask = e.control.drive_ask(GUEST)
        dump1 = "\n".join(e.control.conn.iterdump())
        c = e.tokens.cipher  # другая попытка, другой человек и место подключённого Диска шифротекст не откроют
        foreign = c.decrypt(GUEST, ask.enc, "other"), c.decrypt(OTHER, ask.enc, ask.attempt), c.decrypt(GUEST, ask.enc)
        await e.say()
        return dump1, "\n".join(e.control.conn.iterdump()), foreign, ask, e.drive_kinds(GUEST)

    with caplog.at_level(logging.DEBUG):
        during, after, foreign, ask, kinds = scenario(cfg, tmp_path, go)
    assert foreign == (None, None, None) and EMAIL.encode() not in ask.enc
    assert EMAIL not in during and "1//ref" not in during and ask.enc.hex().upper() not in after.upper()
    assert EMAIL not in after and "gmail" not in json.dumps(kinds)
    logs = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("logbot"))
    assert "drive: asked" in logs and "drive: answered yes" in logs and "drive: connected" in logs
    assert "gmail" not in logs and str(GUEST) not in logs and ask.attempt not in logs


def test_reply_to_question_not_quoted():
    for t in access.DRIVE_QUESTIONS:
        assert access.is_drive_question(t.format(email=EMAIL) + "\n\n→ x")
    assert not access.is_drive_question("Личное") and not access.is_drive_question(None)


# --- кто, что и сколько раз ---------------------------------------------------------------------------------------

def test_yes_only_from_the_person_for_this_question(cfg, tmp_path):
    async def go(e):
        ready_guest(e.control, OTHER)
        await e.allow(account=OTHER)
        q = e.questions()[-1]
        good = e.press()
        alien = e.press()  # те же кнопки нажал другой человек у себя
        alien["callback_query"]["from"]["id"] = OTHER
        alien["callback_query"]["message"]["chat"]["id"] = OTHER
        wrong = e.press()
        wrong["callback_query"]["data"] = "acc:dr:y:AAAAAAAAAAAAAAAAAAAAAA"
        empty = e.press()
        empty["callback_query"]["data"] = "acc:dr:y:"
        odd = e.press()
        odd["callback_query"]["data"] = "acc:dr:maybe:" + good["callback_query"]["data"].split(":")[-1]
        other_text = e.press(text=access.T_DRIVE_ASK.format(email=EMAIL))  # в сообщении стоит другой адрес
        no_text = e.press()
        del no_text["callback_query"]["message"]["text"]
        for upd in (alien, wrong, empty, odd, other_text, no_text):
            await e.gate.handle(upd)
            await e.connect.drain()
        assert q["message_id"] and [a["text"] for a in e.tg.answers] == [access.T_DRIVE_STALE] * 6
        return e.control.drive_ask(GUEST).state, e.control.drive_get(GUEST), e.control.drive_get(OTHER), \
            touched(e, OTHER), e.tg.edits

    state, link, link_b, seen, edits = scenario(cfg, tmp_path, go)
    assert state == "asked" and link is None and link_b is None and seen == [] and edits == []


@pytest.mark.parametrize("change", ["labels", "single", "extra", "none", "spoiler", "text_link"])
def test_yes_needs_the_question_as_sent(cfg, tmp_path, change):
    """«Да» — только под вопросом в том виде, в каком его отправила vetka: адрес виден, подписи кнопок на месте."""
    async def go(e):
        await e.allow()
        yes, no = e.questions()[-1]["reply_markup"]["inline_keyboard"][0]
        rows = {"labels": [[{**yes, "text": no["text"]}, {**no, "text": yes["text"]}]], "single": [[yes]],
                "extra": [[yes, no], [{**yes, "text": no["text"]}]], "none": None}
        shown = {"entities": [{"type": change, "offset": 0, "length": 30}]} if change not in rows else \
            {"reply_markup": {"inline_keyboard": rows[change]} if rows[change] else None}
        await e.say(**shown)
        refused = e.control.drive_get(GUEST), e.tg.answers[-1]["text"], touched(e, GUEST)
        await e.say(entities=[{"type": "email", "offset": 14, "length": len(EMAIL)}])  # разметка самого Telegram
        return refused, e.control.drive_get(GUEST).connected

    assert scenario(cfg, tmp_path, go) == ((None, access.T_DRIVE_STALE, []), True)


@pytest.mark.parametrize("first", [True, False])
def test_second_press_does_nothing(cfg, tmp_path, first):
    """Двойное нажатие и передумал: действует первый ответ, один `drive_connected` и одна папка."""
    async def go(e):
        await e.allow()
        ups = [e.press(yes=first), e.press(yes=first), e.press(yes=not first)]
        await asyncio.gather(*(e.gate.handle(u) for u in ups))
        await e.connect.drain()
        await e.gate.handle(e.press(yes=True))
        await e.connect.drain()
        await e.connect.step()
        return e.control.drive_get(GUEST), texts(e)[1:], [k for k, _ in e.drive_kinds(GUEST)], \
            e.google.folders(GUEST), [a["text"] for a in e.tg.answers]

    link, sent, kinds, folders, answers = scenario(cfg, tmp_path, go)
    if first:
        assert link.connected and sent == [access.T_DRIVE_OK] and len(folders) == 1 and kinds[1:] == ["drive_connected"]
    else:
        assert link is None and sent == [access.T_DRIVE_NOT_MINE] and folders == [] and kinds[1:] == ["drive_failed"]
    assert sorted(answers) == sorted(["", access.T_DRIVE_STALE, access.T_DRIVE_STALE, access.T_DRIVE_STALE])


# --- срок и напоминание --------------------------------------------------------------------------------------------

def test_one_reminder_then_closed(cfg, tmp_path):
    async def go(e):
        await e.allow()
        log = []
        for _ in range(int(gdrive.ASK_TTL // 60) + 5):
            e.clock.advance(60)
            await e.connect.step()
            log.append(len(texts(e)))
        first, again = e.questions()
        late = e.press(msg=first)
        await e.gate.handle(late)
        await e.connect.drain()
        return log, texts(e), first["reply_markup"] == again["reply_markup"], e.control.drive_get(GUEST), \
            e.control.drive_ask(GUEST), live(e, GUEST), e.drive_kinds(GUEST)[-1], e.tg.answers[-1]["text"], \
            len(e.buttons(GUEST))

    log, sent, same, link, ask, tokens, last, answer, urls = scenario(cfg, tmp_path, go)
    assert sent == [access.T_DRIVE_ASK.format(email=EMAIL), access.T_DRIVE_ASK_AGAIN.format(email=EMAIL),
                    access.T_DRIVE_UNANSWERED]
    assert log.index(2) == 9 and log.index(3) == 29 and same and urls == 1  # 10 и 30 минут
    assert link is None and ask is None and tokens == [] and last == ("drive_failed", {"outcome": "unanswered"})
    assert answer == access.T_DRIVE_STALE


@pytest.mark.parametrize("again", [False, True])
def test_yes_under_either_message(cfg, tmp_path, again):
    """Подходит кнопка и под вопросом, и под напоминанием."""
    async def go(e):
        await e.allow()
        e.clock.advance(gdrive.REMIND_AFTER)
        await e.connect.step()
        await e.say(msg=e.questions()[int(again)])
        return e.control.drive_get(GUEST)

    assert scenario(cfg, tmp_path, go).connected


def test_yes_after_deadline_before_loop(cfg, tmp_path):
    """Срок вышел, а цикл ещё не прошёл: «Да» не принимается, доступ отзывается сразу, новая кнопка одна."""
    async def go(e):
        await e.allow()
        e.clock.advance(gdrive.ASK_TTL)
        await e.say()
        await e.connect.step()
        return e.control.drive_get(GUEST), e.control.drive_ask(GUEST), live(e, GUEST), texts(e)[1:]

    assert scenario(cfg, tmp_path, go) == (None, None, [], [access.T_DRIVE_UNANSWERED])


# --- попытки ---------------------------------------------------------------------------------------------------------

def test_links_close_while_waiting(cfg, tmp_path):
    """Вопрос задан: остальные ссылки человека не ведут на Google и не шлют новых, страница зовёт ответить в чате."""
    async def go(e):
        spare, late = e.connect.issue(GUEST, "message"), await e.to_google(GUEST)
        q = await e.to_google(GUEST)
        code = e.google.issue_code(GUEST)
        await e.callback(state=q["state"], code=code)
        r = await e.go_start(spare)
        pages = [(r.status, await r.text()), await e.callback(state=q["state"], code=code),
                 await e.callback(state=late["state"], code=e.google.issue_code(OTHER))]
        offered = await e.gate.offer_drive(GUEST, "message")
        exchanges = sum(c["grant_type"] == "authorization_code" for c in e.google.token_calls)
        return pages, offered, exchanges, len(texts(e))

    pages, offered, exchanges, n = scenario(cfg, tmp_path, go)
    assert all(s == 200 and page_of(gdrive.PAGE_ASK) in p for s, p in pages)
    assert offered is False and exchanges == 1 and n == 1


@pytest.mark.parametrize("same", [True, False])
def test_new_attempt_closes_previous(cfg, tmp_path, same):
    """Новая попытка гасит прежний вопрос: его «Да» ничего не подключает. Доступ прежней отзывается, если аккаунт
    другой; у того же аккаунта отзыв забрал бы и новый доступ."""
    async def go(e):
        await e.allow(account=GUEST if same else OTHER)
        await e.allow()
        old, new = e.questions()
        await e.say(msg=old)
        mid = e.control.drive_get(GUEST), e.tg.answers[-1]["text"], list(e.google.revoked), touched(e, OTHER)
        await e.say(msg=new)
        return mid, e.control.drive_get(GUEST), live(e, OTHER), e.tokens.refresh_token(GUEST), live(e, GUEST)

    mid, link, left, stored, mine = scenario(cfg, tmp_path, go)
    assert mid[:2] == (None, access.T_DRIVE_STALE) and len(mid[2]) == (0 if same else 1) and mid[3] == []
    assert link.connected and left == [] and stored in mine


def test_two_at_once(cfg, tmp_path):
    """Два аккаунта дают доступ одновременно: вопрос один, второй код не обменивается."""
    async def go(e):
        qa, qb = await e.to_google(GUEST), await e.to_google(GUEST)
        res = await asyncio.gather(e.callback(state=qa["state"], code=e.google.issue_code(GUEST)),
                                   e.callback(state=qb["state"], code=e.google.issue_code(OTHER)))
        exchanges = sum(c["grant_type"] == "authorization_code" for c in e.google.token_calls)
        return res, exchanges, len(e.questions()), len(e.google.refresh)

    res, exchanges, questions, tokens = scenario(cfg, tmp_path, go)
    assert all(s == 200 and page_of(gdrive.PAGE_ASK) in p for s, p in res)
    assert exchanges == questions == tokens == 1


def test_yes_wins_over_later_attempt(cfg, tmp_path):
    """«Да» сказано, но ещё не доведено, а с другой ссылки пришёл новый доступ: доводится то, что человек выбрал."""
    async def go(e):
        await e.allow()
        ask = e.control.drive_ask(GUEST)
        q = await e.to_google(GUEST)
        assert e.control.drive_ask_answer(GUEST, ask.attempt, True)
        res = await e.callback(state=q["state"], code=e.google.issue_code(OTHER))
        await e.connect.step()
        return res, e.control.drive_get(GUEST).connected, e.tokens.refresh_token(GUEST), live(e, GUEST)

    (_, page), connected, stored, mine = scenario(cfg, tmp_path, go)
    assert page_of(gdrive.PAGE_ASK) in page and connected and stored in mine


def test_connected_people_untouched(cfg, tmp_path):
    """Уже подключённый Диск: цикл ничего не спрашивает, ссылка отвечает «Готово»."""
    async def go(e):
        e.control.drive_connect(GUEST, e.tokens.cipher.encrypt(GUEST, "1//old"), "F1")
        before = e.control.drive_get(GUEST)
        await e.connect.step()
        r = await e.go_start(e.connect.issue(GUEST, "message"))
        return before == e.control.drive_get(GUEST), await r.text(), texts(e), e.google.requests

    same, page, sent, requests = scenario(cfg, tmp_path, go)
    assert same and page_of(gdrive.PAGE_OK) in page and sent == [] and requests == []


# --- рестарт, сбои, стирание --------------------------------------------------------------------------------------

@pytest.mark.parametrize("yes", [True, False])
def test_restart_while_waiting(cfg, tmp_path, yes):
    async def go(e):
        await e.allow()
        restart(e)
        await e.connect.step()
        n = len(texts(e))
        await e.say(yes=yes)
        return n, e.control.drive_get(GUEST), live(e, GUEST)

    n, link, tokens = scenario(cfg, tmp_path, go)
    assert n == 1 and (link is not None and link.connected) is yes and len(tokens) == int(yes)


@pytest.mark.parametrize("yes", [True, False])
def test_restart_right_after_answer(cfg, tmp_path, yes):
    """Ответ записан, процесс остановили до Google: после старта цикл доводит его сам, кнопка второй раз не нужна."""
    async def go(e):
        await e.allow()
        assert e.control.drive_ask_answer(GUEST, e.control.drive_ask(GUEST).attempt, yes)
        restart(e)
        e.clock.advance(gdrive.ASK_TTL * 3)  # простой дольше срока: ответ был дан вовремя
        await e.connect.step()
        return e.control.drive_get(GUEST), texts(e)[1:], live(e, GUEST)

    link, sent, tokens = scenario(cfg, tmp_path, go)
    assert sent == [access.T_DRIVE_OK if yes else access.T_DRIVE_NOT_MINE]
    assert (link is not None and link.connected) is yes and len(tokens) == int(yes)


def test_question_sent_when_telegram_is_back(cfg, tmp_path):
    async def go(e):
        e.tg.down = True
        status, _ = await e.allow()
        state = e.control.drive_ask(GUEST).state
        restart(e)
        e.tg.down = False
        await e.connect.step()
        await e.connect.step()
        await e.say()
        return status, state, texts(e), e.control.drive_get(GUEST).connected

    status, state, sent, connected = scenario(cfg, tmp_path, go)
    assert status == 200 and state == "new" and len(sent) == 2 and connected


def test_stop_keeps_answer(cfg, tmp_path):
    """Процесс останавливают посреди «Да»: задача снята, ответ остаётся в базе."""
    async def go(e):
        await e.allow()
        gate_open = asyncio.Event()
        e.google.on_folder = gate_open.wait
        await e.gate.handle(e.press())
        await asyncio.sleep(0.05)
        await e.connect.close()
        state = e.control.drive_ask(GUEST).state
        gate_open.set()
        e.google.on_folder = None
        restart(e)
        await e.connect.step()
        return state, e.control.drive_get(GUEST).connected

    assert scenario(cfg, tmp_path, go) == ("yes", True)


@pytest.mark.parametrize("fault", ["refresh", "revoked", "folder"])
def test_google_fails_after_yes(cfg, tmp_path, fault):
    async def go(e):
        await e.allow()
        if fault == "refresh":
            e.google.refresh_status = 503
        elif fault == "revoked":
            e.google.invalid_grant = True
        else:
            e.google.fail_folder = 503
        await e.say()
        return e.control.drive_get(GUEST), e.control.drive_ask(GUEST), texts(e)[1:], len(e.buttons(GUEST)), \
            live(e, GUEST), e.drive_kinds(GUEST)[-1]

    link, ask, sent, urls, tokens, last = scenario(cfg, tmp_path, go)
    assert link is None and ask is None and sent == [access.T_DRIVE_FAILED] and urls == 1 and tokens == []
    assert last == ("drive_failed", {"outcome": "folder" if fault == "folder" else "exchange"})


def test_revoke_fails_still_not_connected(cfg, tmp_path):
    async def go(e):
        await e.allow(account=OTHER)
        e.google.revoke_status = 503
        await e.say(yes=False)
        return e.control.drive_get(GUEST), e.control.drive_ask(GUEST), texts(e)[1:], touched(e, OTHER)

    assert scenario(cfg, tmp_path, go) == (None, None, [access.T_DRIVE_NOT_MINE], [])


@pytest.mark.parametrize("how", ["back", "never"])
def test_revoke_is_repeated(cfg, tmp_path, how):
    """Google не отозвал доступ с первого раза: цикл повторяет, в том числе после рестарта, но не дольше суток."""
    async def go(e):
        await e.allow(account=OTHER)
        e.google.revoke_status = 503
        await e.say(yes=False)
        restart(e)
        for _ in range(20):
            e.clock.advance(gdrive.REVOKE_EVERY / 2)
            await e.connect.step()
        tried, kept = len(e.google.revoked), len(live(e, OTHER))
        if how == "back":
            e.google.revoke_status = 200
            e.clock.advance(gdrive.REVOKE_EVERY)
        else:
            e.clock.advance(gdrive.REVOKE_FOR)
        await e.connect.step()
        return tried, kept, live(e, OTHER), e.control.drive_revokes(), len(texts(e))

    tried, kept, left, rows, n = scenario(cfg, tmp_path, go)
    assert 9 <= tried <= 11 and kept == 1 and rows == [] and n == 2
    assert len(left) == (0 if how == "back" else 1)


def test_late_revoke_does_not_break_connected(cfg, tmp_path):
    """Тот же аккаунт подключён после «Нет» и сбоя отзыва: поздний отзыв снял бы доступ и у подключённого Диска."""
    async def go(e):
        await e.allow()
        e.google.revoke_status = 503
        await e.say(yes=False)
        e.google.revoke_status = 200
        await e.allow()
        e.clock.advance(gdrive.REVOKE_EVERY)
        await e.connect.step()  # вопрос ждёт ответа — отзыв тоже
        waiting = len(e.control.drive_revokes())
        await e.say()
        await e.connect.step()
        return waiting, e.control.drive_revokes(), e.tokens.refresh_token(GUEST) in live(e, GUEST)

    assert scenario(cfg, tmp_path, go) == (1, [], True)


def test_revoke_waits_for_step_in_progress(cfg, tmp_path):
    """Повтор отзыва не идёт, пока действует ссылка и пока идёт другой шаг подключения этого человека."""
    async def go(e):
        await e.allow(account=OTHER)
        e.google.revoke_status = 503
        await e.say(yes=False)
        e.google.revoke_status = 200
        e.clock.advance(gdrive.REVOKE_EVERY + 1)
        e.connect.issue(GUEST, "message")
        await e.connect.step()
        link = len(live(e, OTHER))
        e.clock.advance(gdrive.STATE_TTL + 1)
        async with e.connect._lock(GUEST):
            step = asyncio.create_task(e.connect.step())
            await asyncio.sleep(0.05)
            busy = len(live(e, OTHER))
        await step
        return link, busy, live(e, OTHER)

    assert scenario(cfg, tmp_path, go) == (1, 1, [])


def test_revoke_of_unknown_token_is_final(cfg, tmp_path):
    async def go(e):
        await e.allow(account=OTHER)
        e.google.revoke_status = 400
        await e.say(yes=False)
        return e.control.drive_revokes()

    assert scenario(cfg, tmp_path, go) == []


def test_button_that_never_arrived(cfg, tmp_path):
    """Новая кнопка не дошла до чата: старая ссылка сразу присылает другую, а не ссылается на недошедшую."""
    async def go(e):
        old = e.connect.issue(GUEST, "message")
        await e.allow()
        press = e.press(yes=False)
        e.tg.down = True
        await e.gate.handle(press)
        await e.connect.drain()
        e.tg.down = False
        none = e.buttons(GUEST)
        await e.go_start(old)
        return none, len(e.buttons(GUEST)), texts(e)[-1]

    assert scenario(cfg, tmp_path, go) == ([], 1, access.T_DRIVE_EXPIRED)


def test_erase_takes_pending_revoke(cfg, tmp_path):
    async def go(e):
        await e.allow(account=OTHER)
        e.google.revoke_status = 503
        await e.say(yes=False)
        e.google.revoke_status = 200
        e.control.erase_request(GUEST)
        assert await erase_now(e) == 1
        return live(e, OTHER), e.control.drive_revokes(), e.control.knows(GUEST, e.metrics.who(GUEST))

    assert scenario(cfg, tmp_path, go) == ([], [], False)


def test_old_link_sends_one_new_button(cfg, tmp_path):
    """Старую ссылку открывают снова и снова: новая кнопка одна, и начатое по другой ссылке подключение не рвётся."""
    async def go(e):
        old = e.connect.issue(GUEST, "message")
        e.clock.advance(gdrive.STATE_TTL + 1)
        pages = [(await e.go_start(old)).status for _ in range(8)]
        (button,) = e.buttons(GUEST)
        state = gdrive_query(await e.go_start(button))["state"]
        for _ in range(8):
            await e.go_start(old)
        status, _ = await e.callback(state=state, code=e.google.issue_code(GUEST))
        return pages, status, texts(e)

    pages, status, sent = scenario(cfg, tmp_path, go)
    assert pages == [400] * 8 and status == 200
    assert sent == [access.T_DRIVE_EXPIRED, access.T_DRIVE_ASK.format(email=EMAIL)]


@pytest.mark.parametrize("how", ["telegram", "restart"])
def test_connected_message_is_delivered(cfg, tmp_path, how):
    """Диск подключён, а сообщение не ушло (Telegram молчит, рестарт): цикл дошлёт его один раз."""
    async def go(e):
        await e.allow()
        press = e.press()
        if how == "telegram":
            e.tg.down = True
            await e.gate.handle(press)
            await e.connect.drain()
            e.tg.down = False
        else:
            async def stop(uid, outcome):
                raise asyncio.CancelledError
            e.connect.on_result = stop
            await e.gate.handle(press)
            await e.connect.drain()
            restart(e)
        ask = e.control.drive_ask(GUEST)
        before = texts(e)[1:]
        for _ in range(3):
            await e.connect.step()
        return e.tokens.connected(GUEST), ask.state, ask.enc, before, texts(e)[1:], e.control.drive_ask(GUEST)

    connected, state, enc, before, after, ask = scenario(cfg, tmp_path, go)
    assert connected and state == "done" and enc == b"" and before == [] and ask is None
    assert after == [access.T_DRIVE_OK]


def test_connected_message_has_deadline(cfg, tmp_path):
    async def go(e):
        await e.allow()
        press = e.press()
        e.tg.down = True
        await e.gate.handle(press)
        await e.connect.drain()
        e.clock.advance(gdrive.ASK_TTL + 1)
        await e.connect.step()
        return e.control.drive_ask(GUEST), e.tokens.connected(GUEST)

    assert scenario(cfg, tmp_path, go) == (None, True)


def test_question_never_delivered(cfg, tmp_path):
    """Вопрос так и не дошёл до чата: человек не молчал — ему говорят, что устарела ссылка."""
    async def go(e):
        e.tg.down = True
        await e.allow()
        e.clock.advance(gdrive.ASK_TTL + 1)
        e.tg.down = False
        await e.connect.step()
        return texts(e), live(e, GUEST), e.control.drive_ask(GUEST)

    assert scenario(cfg, tmp_path, go) == ([access.T_DRIVE_EXPIRED], [], None)


def test_key_changed_while_waiting(cfg, tmp_path):
    """Ключ шифрования сменился: токен не открыть — честный сбой и новая кнопка, цикл не падает."""
    async def go(e):
        await e.allow()
        e.master = bytes(32)
        restart(e)
        await e.connect.step()
        return e.control.drive_ask(GUEST), texts(e)[1:]

    assert scenario(cfg, tmp_path, go) == (None, [access.T_DRIVE_FAILED])


def test_erase_while_waiting(cfg, tmp_path):
    """Человек попросил удалить данные, не ответив: «Да» больше не подключает, доступ отозван, сообщений нет."""
    async def go(e):
        await e.allow()
        press = e.press()
        assert e.control.erase_request(GUEST) is not None
        await e.gate.handle(press)
        n = len(texts(e))
        await e.connect.step()
        return e.control.drive_get(GUEST), e.control.drive_ask(GUEST), live(e, GUEST), len(texts(e)) - n, \
            e.drive_kinds(GUEST)[-1]

    assert scenario(cfg, tmp_path, go) == (None, None, [], 0, ("drive_failed", {"outcome": "gone"}))


def test_erase_final_revokes_waiting(cfg, tmp_path):
    """Стирание дошло раньше цикла: токен попытки отозван, строки нет."""
    async def go(e):
        await e.allow()
        e.control.erase_request(GUEST)
        assert await erase_now(e) == 1
        return e.control.drive_asks(), live(e, GUEST), e.control.knows(GUEST, e.metrics.who(GUEST))

    assert scenario(cfg, tmp_path, go) == ([], [], False)


def test_forget_while_asking_google(cfg, tmp_path):
    """Стёрли, пока Google отвечал, чей это Диск: попытки нет, доступ отозван, в чат ничего."""
    async def go(e):
        async def forget():
            e.google.on_about = None
            await e.connect.forget(GUEST, lambda: e.control.forget(GUEST, e.metrics.who(GUEST)))

        e.google.on_about = forget
        status, page = await e.allow()
        return page_of(gdrive.PAGE_GONE) in page, e.control.drive_asks(), live(e, GUEST), texts(e)

    assert scenario(cfg, tmp_path, go) == (True, [], [], [])


# --- первые шаги и ящик --------------------------------------------------------------------------------------------

def test_no_go_text_before_answer(cfg, tmp_path):
    """Стоп снят, онбординг закончился, пока вопрос ждёт: «Диск подключён» не приходит, новой ссылки тоже нет."""
    async def go(e):
        e.control.set_setting("stop", False)
        await e.allow()
        e.control.conn.execute("UPDATE guest_profile SET step='name' WHERE uid=?", (GUEST,))
        await e.gate._finish(GUEST, "name", {"id": GUEST})
        mid = texts(e)[1:]
        await e.say()
        return mid, texts(e)[1:]

    assert scenario(cfg, tmp_path, go) == ([], [access.T_GO])


def test_question_button_goes_to_gate():
    upd = {"update_id": 1, "callback_query": {"id": "c", "data": "acc:dr:y:x", "from": {"id": GUEST}, "message": {
        "message_id": 1, "text": "?", "chat": {"id": GUEST, "type": "private"}}}}
    assert access.is_drive_answer(upd) and not access.is_forget(upd)
    group = json.loads(json.dumps(upd))
    group["callback_query"]["message"]["chat"] = {"id": -5, "type": "group"}
    assert not access.is_drive_answer(group) and not access.is_drive_answer({"message": {"text": "acc:dr:y:x"}})
