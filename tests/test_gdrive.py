"""LOG-26 этап 3: Google Диск гостя через OAuth `drive.file` — подставной Google (`googlefake.py`), без сети.

OAuth целиком (ссылка, state, обмен, папка до «готово», ошибки и повтор), шифрование токена и ключ, обновление
и отзыв, `invalid_grant` → переподключение, клиент Drive v3 только на запись с интерфейсом моста (папка, дни, медиа
потоком, корзина, доступ по ссылке), голос гостя не выгружается и стирается после расшифровки, метрики, журнал."""

from __future__ import annotations

import asyncio
import contextlib
import html
import json
import logging
import sqlite3
import stat
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from logbot import access, bots, diary, gdrive
from logbot import web as web_mod
from logbot.access import Gate
from logbot.bot import Bot
from logbot.gdrive import DriveError
from logbot.control import Control
from logbot.db import Db
from logbot.metrics import Metrics
from logbot.outbox import Outbox, day_text
from logbot.telegram import Addressed
from fakes import Clock, FakeDrive, FakeTelegram, ready_guest, run
from googlefake import SCOPE, FakeGoogle, parse_query

GUEST, OTHER = 500, 600
TZ = ZoneInfo("Europe/Nicosia")
DAY = "2026-12-08"


def page_of(text: str) -> str:
    """Текст страницы OAuth так, как он стоит в HTML (LOG-26 этап 11: ассерты по константам, не по формулировкам)."""
    return html.escape(text)


class Env:
    """Подставной Google, `control.db`, метрики, шлюз и HTTP-сервер бота с маршрутами `/google/*`."""

    def __init__(self, cfg, tmp_path):
        self.cfg = cfg
        self.tmp = tmp_path
        self.clock = Clock(datetime(2026, 12, 13, 14, 5, tzinfo=TZ).timestamp())
        self.google = FakeGoogle()
        self.tg = FakeTelegram()

    async def start(self, configured: bool = True) -> "Env":
        base = await self.google.start()
        if configured:
            self.google.configure(self.cfg, base)
        self.cfg.public_host = "log.test:9443"
        self.session = aiohttp.ClientSession()
        self.control = Control(self.tmp / "control.db", clock=self.clock)
        self.metrics = Metrics(self.control, b"k" * 32, clock=self.clock)
        self.master = await gdrive.load_key(self.cfg)
        self.tokens = gdrive.Tokens(self.cfg, self.session, self.control, self.master, self.metrics, self.clock)
        self.connect = gdrive.Connect(self.cfg, self.session, self.control, self.tokens, self.metrics, self.clock,
                                      master=self.master)
        self.gate = Gate(Addressed(self.tg, self.control.owner_uid), self.control, TZ, self.metrics, clock=self.clock, drive=self.connect)
        app = web.Application(middlewares=[web_mod.log_requests])
        self.connect.add_routes(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        return self

    async def close(self) -> None:
        await self.client.close()
        await self.session.close()
        await self.google.close()
        self.control.close()

    # --- поток OAuth -------------------------------------------------------------------------------------------
    def local(self, url: str) -> str:
        assert url.startswith(self.cfg.public_base + "/google/start?"), url
        return url[len(self.cfg.public_base):]

    async def go_start(self, url: str) -> aiohttp.ClientResponse:
        return await self.client.get(self.local(url), allow_redirects=False)

    async def to_google(self, uid: int, via: str = "onboarding") -> dict[str, str]:
        r = await self.go_start(self.connect.issue(uid, via))
        assert r.status == 302, r.status
        loc = r.headers["Location"]
        assert loc.startswith(self.cfg.google_auth_url + "?")
        return parse_query(loc)

    async def callback(self, **params) -> tuple[int, str]:
        r = await self.client.get("/google/callback?" + urlencode(params))
        return r.status, await r.text()

    async def allow(self, uid: int = GUEST, account: int | None = None) -> tuple[int, str]:
        """Доступ в Google дан аккаунтом `account`; vetka спросила в чате, ваш ли это Диск."""
        q = await self.to_google(uid)
        return await self.callback(state=q["state"], code=self.google.issue_code(account or uid))

    async def connect_guest(self, uid: int = GUEST) -> tuple[int, str]:
        res = await self.allow(uid)
        await self.say(uid)
        return res

    # --- вопрос «это ваш Диск?» --------------------------------------------------------------------------------
    def questions(self, uid: int = GUEST) -> list[dict]:
        return [m for m in self.tg.to(uid) if access.is_drive_question(m["text"])]

    def press(self, uid: int = GUEST, yes: bool = True, msg: dict | None = None, text: str | None = None,
              **shown) -> dict:
        """Апдейт Telegram: нажатие кнопки под последним вопросом (или под `msg`); `shown` — другие поля сообщения."""
        msg = msg or (self.questions(uid) or [None])[-1]
        data = msg["reply_markup"]["inline_keyboard"][0][0 if yes else 1]["callback_data"]
        assert len(data.encode()) <= 64  # предел Telegram
        self.n = getattr(self, "n", 0) + 1
        return {"update_id": self.n, "callback_query": {
            "id": f"cb{self.n}", "data": data, "from": {"id": uid},
            "message": {"message_id": msg["message_id"], "text": text or msg["text"],
                        "chat": {"id": uid, "type": "private"}, "reply_markup": msg["reply_markup"], **shown}}}

    async def say(self, uid: int = GUEST, yes: bool = True, **kw) -> None:
        if self.questions(uid):
            await self.gate.handle(self.press(uid, yes, **kw))
            await self.connect.drain()

    def kinds(self, uid: int) -> list[tuple[str, dict]]:
        who = self.metrics.who(uid)
        return [(r["kind"], json.loads(r["props"])) for r in
                self.control.conn.execute("SELECT kind, props FROM events WHERE who=? ORDER BY seq", (who,))]

    def drive_kinds(self, uid: int) -> list[tuple[str, dict]]:
        return [k for k in self.kinds(uid) if k[0].startswith("drive_")]

    def drive_for(self, uid: int, db: Db) -> gdrive.Drive:
        return gdrive.Drive(self.session, self.tokens, uid, day_text=lambda d: day_text(db, d))

    def buttons(self, uid: int) -> list[str]:
        """URL кнопок последнего сообщения человеку."""
        markup = self.tg.to(uid)[-1]["reply_markup"] or {}
        return [b["url"] for row in markup.get("inline_keyboard", []) for b in row if "url" in b]


def genv(cfg, tmp_path, configured: bool = True):
    @contextlib.asynccontextmanager
    async def ctx():
        e = await Env(cfg, tmp_path).start(configured)
        try:
            yield e
        finally:
            await e.close()
    return ctx()


def drive_cfg(cfg):
    cfg.drive_token_key = "ab" * 32
    return cfg


# --- ссылка и state -----------------------------------------------------------------------------------------------

def test_auth_url_params(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            q = await e.to_google(GUEST)
            assert e.drive_kinds(GUEST) == [("drive_connect_start", {"via": "onboarding"})]
            return q

    q = run(go())
    assert q["scope"] == SCOPE and " " not in q["scope"]  # ровно один доступ
    assert q["access_type"] == "offline" and q["prompt"] == "consent" and q["response_type"] == "code"
    assert q["redirect_uri"] == "https://log.test:9443/google/callback" == cfg.google_redirect
    assert q["client_id"] == "cid-test" and q["include_granted_scopes"] == "false"
    assert "SECRET" not in json.dumps(q)  # client_secret в адрес не идёт


def test_state_signed_single_use_expiry(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            q = await e.to_google(GUEST)
            code = e.google.issue_code(GUEST)
            first = await e.callback(state=q["state"], code=code)
            await e.say(GUEST)
            again = await e.callback(state=q["state"], code=code)  # повтор callback: nonce потрачен
            e.control.drive_disconnect(GUEST)  # подключённому /google/start отвечает «Готово», а не Google
            q2 = await e.to_google(GUEST)
            e.clock.advance(gdrive.STATE_TTL + 1)
            late = await e.callback(state=q2["state"], code=e.google.issue_code(GUEST))
            return first, again, late, e.drive_kinds(GUEST), e.tg.to(GUEST)

    first, again, late, kinds, sent = run(go())
    assert first[0] == 200 and gdrive.PAGE_ASK in first[1]
    assert again[0] == 200 and gdrive.PAGE_OK in again[1]  # уже подключён: та же «Готово», второго обмена нет
    assert late[0] == 400 and page_of(gdrive.PAGE_EXPIRED) in late[1]
    assert kinds[-1] == ("drive_failed", {"outcome": "expired"})
    assert sent[-1]["text"] == access.T_DRIVE_EXPIRED and sent[-1]["reply_markup"]["inline_keyboard"][0][0]["url"]


def test_state_tampered(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            ready_guest(e.control, OTHER)
            q = await e.to_google(GUEST)
            body, mac = q["state"].split(".")
            forged = gdrive._b64(gdrive._unb64(body).replace(str(GUEST).encode(), str(OTHER).encode())) + "." + mac
            res = [await e.callback(state=forged, code=e.google.issue_code(OTHER)),
                   await e.callback(state="x", code="y"),
                   await e.callback(code="y"),
                   (lambda r: (r.status, ""))(await e.client.get("/google/start?state=x", allow_redirects=False))]
            return res, e.control.drive_get(OTHER), e.tg.to(OTHER), e.drive_kinds(OTHER)

    res, link, sent, kinds = run(go())
    assert [r[0] for r in res] == [400, 400, 400, 400]
    assert page_of(gdrive.PAGE_BAD) in res[0][1]
    assert link is None and sent == [] and kinds == []  # неподписанный state: ни строки, ни сообщения, ни события


# --- полный поток callback ----------------------------------------------------------------------------------------

def test_callback_full_flow(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            status, page = await e.connect_guest()
            link = e.control.drive_get(GUEST)
            return status, page, link, e.google.folders(GUEST), e.tg.to(GUEST), e.drive_kinds(GUEST), \
                e.google.token_calls, e.tokens.refresh_token(GUEST)

    status, page, link, folders, sent, kinds, calls, refresh = run(go())
    assert status == 200 and gdrive.PAGE_ASK in page and bots.link() in page
    assert len(folders) == 1 and folders[0]["parents"] == ["root"] and link.folder_id == folders[0]["id"]
    assert link.connected and refresh.startswith("1//ref-")
    assert [m["text"] for m in sent] == [access.T_DRIVE_ASK.format(email="person.500@gmail.com"), access.T_DRIVE_OK]
    assert kinds == [("drive_connect_start", {"via": "onboarding"}), ("drive_connected", {})]
    ex = calls[0]
    assert ex["grant_type"] == "authorization_code" and ex["redirect_uri"] == cfg.google_redirect


def test_callback_page_headers(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            r = await e.client.get("/google/callback?state=x&code=4/secret-code")
            return r.headers, await r.text()

    headers, body = run(go())
    assert headers["Cache-Control"] == "no-store" and headers["Referrer-Policy"] == "no-referrer"
    assert "4/secret-code" not in body and "SECRET" not in body


def test_callback_denied(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            q = await e.to_google(GUEST)
            res = await e.callback(state=q["state"], error="access_denied")
            return res, e.control.drive_get(GUEST), e.tg.to(GUEST), e.drive_kinds(GUEST), e.buttons(GUEST)

    (status, page), link, sent, kinds, urls = run(go())
    assert status == 200 and page_of(gdrive.PAGE_DENIED) in page and link is None
    assert sent[-1]["text"] == access.T_DRIVE_DENIED and len(urls) == 1 and "/google/start?state=" in urls[0]
    assert kinds[-1] == ("drive_failed", {"outcome": "denied"})


def test_callback_expired_resends(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            url = e.connect.issue(GUEST, "onboarding")
            e.clock.advance(gdrive.STATE_TTL + 1)
            r = await e.go_start(url)
            return r.status, await r.text(), e.tg.to(GUEST), e.drive_kinds(GUEST)

    status, page, sent, kinds = run(go())
    assert status == 400 and gdrive.PAGE_EXPIRED in page
    assert sent[-1]["text"] == access.T_DRIVE_EXPIRED
    assert kinds == [("drive_failed", {"outcome": "expired"})]  # перехода на Google не было


def test_callback_exchange_5xx(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            e.google.exchange_status = 503
            res = await e.connect_guest()
            return res, e.control.drive_get(GUEST), e.tg.to(GUEST), e.drive_kinds(GUEST), e.google.folders(GUEST)

    (status, page), link, sent, kinds, folders = run(go())
    assert status == 502 and page_of(gdrive.PAGE_FAILED) in page and link is None and folders == []
    assert sent[-1]["text"] == access.T_DRIVE_FAILED and sent[-1]["reply_markup"]
    assert kinds[-1] == ("drive_failed", {"outcome": "exchange"})


def test_callback_scope_missing(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            e.google.scope = "openid email"
            res = await e.connect_guest()
            return res, e.control.drive_get(GUEST), e.google.revoked, e.drive_kinds(GUEST)

    (status, _), link, revoked, kinds = run(go())
    assert status == 400 and link is None and len(revoked) == 1
    assert kinds[-1] == ("drive_failed", {"outcome": "scope"})


def test_callback_no_refresh(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            e.google.give_refresh = False
            res = await e.connect_guest()
            return res, e.control.drive_get(GUEST), e.google.revoked, e.drive_kinds(GUEST)

    (status, _), link, revoked, kinds = run(go())
    assert status == 400 and link is None and revoked and revoked[0].startswith("ya29.")
    assert kinds[-1] == ("drive_failed", {"outcome": "no_refresh"})


def test_callback_folder_fails_honest(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            e.google.fail_folder = 503
            res = await e.connect_guest()
            return res, e.control.drive_get(GUEST), e.google.revoked, e.tg.to(GUEST), e.drive_kinds(GUEST)

    (status, page), link, revoked, sent, kinds = run(go())
    assert status == 200 and gdrive.PAGE_OK not in page
    assert link is None and len(revoked) == 1 and revoked[0].startswith("1//ref-")
    assert [m["text"] for m in sent[1:]] == [access.T_DRIVE_FAILED] and sent[1]["reply_markup"]
    assert ("drive_connected", {}) not in kinds and kinds[-1] == ("drive_failed", {"outcome": "folder"})


def test_callback_folder_retry_succeeds(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            e.google.fail_folder = 503
            await e.connect_guest()
            retry = e.buttons(GUEST)[0]  # новая кнопка из чата
            e.google.fail_folder = 0
            r = await e.go_start(retry)
            q = parse_query(r.headers["Location"])
            res = await e.callback(state=q["state"], code=e.google.issue_code(GUEST))
            await e.say(GUEST)
            return res, e.control.drive_get(GUEST), e.tg.to(GUEST), e.drive_kinds(GUEST)

    (status, page), link, sent, kinds = run(go())
    assert status == 200 and gdrive.PAGE_ASK in page and link.connected
    assert sent[-1]["text"] == access.T_DRIVE_OK
    assert ("drive_connect_start", {"via": "retry"}) in kinds and kinds[-1] == ("drive_connected", {})


def test_reconnect_reuses_live_folder(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            first = e.control.drive_get(GUEST).folder_id
            e.control.drive_disconnect(GUEST)
            await e.connect_guest()
            return first, e.control.drive_get(GUEST), e.google.folders(GUEST)

    first, link, folders = run(go())
    assert link.connected and link.folder_id == first and len(folders) == 1


def test_second_account_does_not_overwrite(cfg, tmp_path):
    """Две живые ссылки, два аккаунта Google: после первого подключения вторая кнопка код не обменивает (второй
    токен не выдаётся), подключение не перезаписывается, старая кнопка не ведёт на Google, а /forget отзывает
    единственный выданный токен."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            qa = await e.to_google(GUEST)
            qb = await e.to_google(GUEST, "message")
            stale = e.connect.issue(GUEST, "message")
            await e.callback(state=qa["state"], code=e.google.issue_code(GUEST))  # аккаунт A
            await e.say(GUEST)
            refresh_a = e.tokens.refresh_token(GUEST)
            res_b = await e.callback(state=qb["state"], code=e.google.issue_code(OTHER))  # аккаунт B
            exchanges = sum(c["grant_type"] == "authorization_code" for c in e.google.token_calls)
            link = e.control.drive_get(GUEST)
            r = await e.go_start(stale)
            old = r.status, await r.text()
            nonces = e.control.conn.execute("SELECT count(*) FROM drive_oauth").fetchone()[0]
            await e.connect.forget(GUEST, lambda: e.control.forget(GUEST, e.metrics.who(GUEST)))
            return refresh_a, res_b, exchanges, link, e.tokens.cipher.decrypt(GUEST, link.refresh_enc), old, \
                nonces, e.google.revoked, e.google.refresh, e.google.folders(OTHER), e.drive_kinds(GUEST)

    refresh_a, (status_b, page_b), exchanges, link, stored, old, nonces, revoked, live, folders_b, _ = run(go())
    assert status_b == 200 and gdrive.PAGE_OK in page_b
    assert exchanges == 1 and stored == refresh_a and link.connected and folders_b == []
    assert old[0] == 200 and gdrive.PAGE_OK in old[1] and nonces == 0  # успех гасит все nonce человека
    assert revoked == [refresh_a] and live == {}  # у Google не осталось ни одного живого токена


def test_concurrent_callbacks_one_exchange(cfg, tmp_path):
    """Второй callback пришёл, пока первый обменивает код: ждёт замка, его ссылка уже погашена, код не обменивается."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            qa = await e.to_google(GUEST)
            qb = await e.to_google(GUEST, "message")
            code_b = e.google.issue_code(OTHER)
            second: list = []

            async def during():
                e.google.on_exchange = None
                second.append(asyncio.ensure_future(e.callback(state=qb["state"], code=code_b)))
                await asyncio.sleep(0.05)

            e.google.on_exchange = during
            res_a = await e.callback(state=qa["state"], code=e.google.issue_code(GUEST))
            res_b = await second[0]
            await e.say(GUEST)
            exchanges = sum(c["grant_type"] == "authorization_code" for c in e.google.token_calls)
            return res_a, res_b, exchanges, e.tokens.refresh_token(GUEST), e.google.refresh

    (sa, _), (sb, page_b), exchanges, stored, live = run(go())
    assert sa == 200 and sb == 200 and gdrive.PAGE_ASK in page_b
    assert exchanges == 1 and list(live) == [stored] and stored.endswith(f"-{GUEST}")


def test_callback_gone_revokes(cfg, tmp_path):
    """Человек стёрся (/forget), пока шёл экран Google: токен сразу отзывается, строки нет, стёртому событие
    не пишется."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            q = await e.to_google(GUEST)
            e.control.conn.execute("DELETE FROM guest_profile WHERE uid=?", (GUEST,))
            e.control.add_oauth_nonce(GUEST, "keep", e.clock() + 600)  # nonce state всё ещё жив
            res = await e.callback(state=q["state"], code=e.google.issue_code(GUEST))
            return res, e.control.drive_get(GUEST), e.google.revoked, e.tg.to(GUEST)

    (status, page), link, revoked, sent = run(go())
    assert status == 200 and page_of(gdrive.PAGE_GONE) in page and link is None and len(revoked) == 1 and sent == []


def test_callback_forget_during_folder(cfg, tmp_path):
    """/forget подтверждён, пока callback создаёт папку: токен не возвращается в control.db, Google его отзывает,
    стёртому ни события, ни сообщения."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)

            async def forget_now():
                await e.connect.forget(GUEST, lambda: e.control.forget(GUEST, e.metrics.who(GUEST)))

            e.google.on_folder = forget_now
            res = await e.connect_guest()
            kinds = e.drive_kinds(GUEST)
            return res, e.control.drive_get(GUEST), e.google.revoked, list(e.google.refresh), e.tg.to(GUEST), \
                kinds, e.control.profile(GUEST)

    (status, page), link, revoked, issued, sent, kinds, profile = run(go())
    assert profile is None and link is None
    assert status == 200 and gdrive.PAGE_OK not in page
    assert set(revoked) and all(r.startswith("1//ref-") for r in revoked) and issued == []  # refresh отозван у Google
    assert len(sent) == 1 and access.is_drive_question(sent[0]["text"]) and ("drive_connected", {}) not in kinds


def _who_rows(e, uid: int) -> tuple[int, int]:
    who = e.metrics.who(uid)
    return (e.control.conn.execute("SELECT count(*) FROM event_who WHERE who=?", (who,)).fetchone()[0],
            e.control.conn.execute("SELECT count(*) FROM events WHERE who=?", (who,)).fetchone()[0])


def test_old_start_link_after_forget_no_events(cfg, tmp_path):
    """Кнопка «Подключить Google Диск» осталась в чате, человек подтвердил /forget и нажал её: страница «ссылка
    устарела», но псевдоним стёртого в `event_who`/`events` не возвращается."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            url = e.connect.issue(GUEST, "onboarding")
            e.metrics.track(GUEST, "drive_connect_start", via="onboarding")
            await e.connect.forget(GUEST, lambda: e.control.forget(GUEST, e.metrics.who(GUEST)))
            r = await e.go_start(url)
            return r.status, _who_rows(e, GUEST), e.tg.to(GUEST)

    status, rows, sent = run(go())
    assert status == 400 and rows == (0, 0) and sent == []


@pytest.mark.parametrize("fault", ["exchange_5xx", "scope", "no_refresh"])
def test_forget_during_failed_exchange_no_events(cfg, tmp_path, fault):
    """/forget подтверждён, пока шёл обмен кода, и обмен не удался (5xx, чужой scope, нет refresh): событие
    `drive_failed` стёртому не пишется, сообщения нет."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            q = await e.to_google(GUEST)
            if fault == "exchange_5xx":
                e.google.exchange_status = 503
            elif fault == "scope":
                e.google.scope = "https://www.googleapis.com/auth/drive"
            else:
                e.google.give_refresh = False

            async def forget_now():
                await e.connect.forget(GUEST, lambda: e.control.forget(GUEST, e.metrics.who(GUEST)))

            e.google.on_exchange = forget_now
            status, _ = await e.callback(state=q["state"], code=e.google.issue_code(GUEST))
            return status, _who_rows(e, GUEST), e.control.profile(GUEST), e.tg.to(GUEST)

    status, rows, profile, sent = run(go())
    assert status in (400, 502) and profile is None and rows == (0, 0) and sent == []


def test_failed_with_profile_still_tracked(cfg, tmp_path):
    """Живому человеку `drive_failed` по-прежнему пишется (старая ссылка без /forget)."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            url = e.connect.issue(GUEST, "onboarding")
            e.control.conn.execute("DELETE FROM drive_oauth WHERE uid=?", (GUEST,))
            await e.go_start(url)
            return e.drive_kinds(GUEST)

    assert run(go()) == [("drive_failed", {"outcome": "expired"})]


def test_not_configured_503(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path, configured=False) as e:
            ready_guest(e.control, GUEST)
            a = await e.client.get("/google/start?state=x", allow_redirects=False)
            b = await e.client.get("/google/callback?state=x")
            sent = await e.gate.offer_drive(GUEST, "onboarding")
            return a.status, b.status, await b.text(), sent

    a, b, page, sent = run(go())
    assert a == b == 503 and page_of(gdrive.PAGE_OFF) in page and sent is False


# --- ключ и шифрование --------------------------------------------------------------------------------------------

def test_token_encrypted_at_rest(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            return e.tokens.refresh_token(GUEST), list(e.google.refresh)

    refresh, issued = run(go())
    assert refresh in issued
    for name in ("control.db", "control.db-wal"):
        p = tmp_path / name
        if p.exists():
            assert refresh.encode() not in p.read_bytes(), name
    raw = sqlite3.connect(tmp_path / "control.db").execute("SELECT refresh_enc FROM drive").fetchone()[0]
    assert refresh.encode() not in raw and len(raw) > 12 + 16


def test_key_file_0600(cfg):
    cfg.drive_token_key = ""
    key = run(gdrive.load_key(cfg))
    assert len(key) == 32 and stat.S_IMODE(cfg.drive_key_path.stat().st_mode) == 0o600
    assert run(gdrive.load_key(cfg)) == key  # второй раз — тот же ключ из файла
    cfg.drive_token_key = "zz"
    with pytest.raises(ValueError) as ei:
        run(gdrive.load_key(cfg))
    assert "zz" not in str(ei.value)


def test_wrong_uid_cannot_decrypt():
    c = gdrive.Cipher(b"m" * 32)
    blob = c.encrypt(GUEST, "1//ref-secret")
    assert c.decrypt(GUEST, blob) == "1//ref-secret"
    assert c.decrypt(OTHER, blob) is None  # строка другого человека не расшифруется
    assert gdrive.Cipher(b"n" * 32).decrypt(GUEST, blob) is None
    assert c.decrypt(GUEST, blob[:-1] + bytes([blob[-1] ^ 1])) is None


def test_subkeys_differ():
    m = b"m" * 32
    assert gdrive.subkey(m, b"token") != gdrive.subkey(m, b"state")


# --- токены: обновление, отключение -------------------------------------------------------------------------------

def test_refresh_by_expiry(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            a1 = await e.tokens.access(GUEST)  # получен при подключении
            e.google.token_calls.clear()
            e.clock.advance(3599 - gdrive.REFRESH_MARGIN + 1)
            a2 = await e.tokens.access(GUEST)
            a3 = await e.tokens.access(GUEST)
            n = [c["grant_type"] for c in e.google.token_calls]
            return a1, a2, a3, n

    a1, a2, a3, grants = run(go())
    assert a1 != a2 and a2 == a3 and grants == ["refresh_token"]


def test_refresh_concurrent_once(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            e.tokens.drop(GUEST)
            e.google.token_calls.clear()
            tokens = await asyncio.gather(*(e.tokens.access(GUEST) for _ in range(5)))
            return tokens, [c["grant_type"] for c in e.google.token_calls]

    tokens, grants = run(go())
    assert len(set(tokens)) == 1 and grants.count("refresh_token") == 1


def test_invalid_grant_disconnects_once(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            db = Db(tmp_path / "g.db")
            drive = e.drive_for(GUEST, db)
            e.tokens.drop(GUEST)
            e.google.invalid_grant = True
            errors = []
            for _ in range(2):
                try:
                    await drive.call("put_text", path="x.md", text="t")
                except DriveError as ex:
                    errors.append(type(ex).__name__)
            out = e.control.drive_get(GUEST), drive.configured, e.tg.to(GUEST), e.drive_kinds(GUEST), errors
            db.close()
            return out

    link, configured, sent, kinds, errors = run(go())
    assert not link.connected and link.refresh_enc is None and configured is False
    assert errors == ["DriveLost", "DriveError"]  # второй раз — «не подключён», без запроса к Google
    lost = [m for m in sent if m["text"] == access.T_DRIVE_LOST]
    assert len(lost) == 1 and lost[0]["reply_markup"]["inline_keyboard"][0][0]["url"]
    assert kinds.count(("drive_failed", {"outcome": "revoked"})) == 1


def test_401_after_refresh_disconnects(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            db = Db(tmp_path / "g.db")
            drive = e.drive_for(GUEST, db)
            e.google.expire_access()  # 401 → одно обновление → снова работает
            await drive.call("put_text", path="a.md", text="a")
            ok_after_one = e.control.drive_get(GUEST).connected
            e.google.always_401 = True
            with pytest.raises(gdrive.DriveLost):
                await drive.call("put_text", path="b.md", text="b")
            db.close()
            return ok_after_one, e.control.drive_get(GUEST), e.google.tree(GUEST)

    ok_after_one, link, tree = run(go())
    assert ok_after_one and not link.connected and tree == {"a.md": b"a"}


def test_5xx_and_network_keep_connected(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            db = Db(tmp_path / "g.db")
            drive = e.drive_for(GUEST, db)
            errs = []
            e.google.fail_drive = 503
            with pytest.raises(DriveError) as ei:
                await drive.call("put_text", path="a.md", text="a")
            errs.append(str(ei.value))
            e.google.fail_drive = 403
            with pytest.raises(DriveError) as ei:
                await drive.call("put_text", path="a.md", text="a")
            errs.append(str(ei.value))
            e.google.fail_drive = 0
            e.tokens.drop(GUEST)
            e.google.refresh_status = 500
            with pytest.raises(DriveError) as ei:
                await drive.call("put_text", path="a.md", text="a")
            errs.append(str(ei.value))
            e.google.refresh_status = 200
            cfg.google_api = "http://127.0.0.1:9"  # сеть: соединение не установится
            drive.api = cfg.google_api
            with pytest.raises(DriveError) as ei:
                await drive.call("put_text", path="a.md", text="a")
            errs.append(str(ei.value))
            db.close()
            return errs, e.control.drive_get(GUEST), e.tg.to(GUEST)

    errs, link, sent = run(go())
    assert link.connected and [m["text"] for m in sent[1:]] == [access.T_DRIVE_OK]
    assert errs[:3] == ["folder: HTTP 503", "folder: HTTP 403", "refresh: HTTP 500"]
    assert errs[3] == "folder: ClientConnectorError"
    for err in errs:
        assert "ya29" not in err and "1//" not in err and "127.0.0.1" not in err


# --- /forget ------------------------------------------------------------------------------------------------------

async def erase_now(e) -> int:
    """LOG-26 этап 10: прошло 7 дней — стиратель шлюза (часы — `e.clock`) стирает человека."""
    from logbot.control import ERASE_DELAY

    e.clock.advance(ERASE_DELAY + 1)
    return await e.gate.eraser.step()

def test_forget_revokes_and_erases(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            refresh = e.tokens.refresh_token(GUEST)
            e.connect.issue(GUEST, "message")
            for data in (None, "acc:fg:yes"):
                upd = {"update_id": 1, "callback_query": {"id": "c", "data": data, "from": {"id": GUEST},
                       "message": {"message_id": 5, "text": "?", "chat": {"id": GUEST, "type": "private"}}}} \
                    if data else {"update_id": 1, "message": {"message_id": 4, "date": 1, "text": "/forget",
                                                               "from": {"id": GUEST},
                                                               "chat": {"id": GUEST, "type": "private"}}}
                await e.gate.handle(upd)
            assert e.google.revoked == [] and e.control.drive_get(GUEST) is not None  # этап 10: до срока не трогаем
            await erase_now(e)
            return refresh, e.google.revoked, e.control.drive_get(GUEST), \
                e.control.conn.execute("SELECT count(*) FROM drive_oauth").fetchone()[0], e.tg.to(GUEST), \
                e.google.folders(GUEST)

    refresh, revoked, link, nonces, sent, folders = run(go())
    assert revoked == [refresh] and link is None and nonces == 0
    assert sent[-3]["text"] == access.T_FORGET_ASK and sent[-2]["text"].startswith(access.T_ERASE_SCHEDULED.split("{")[0])
    assert sent[-1]["text"] == access.erased_text()
    assert len(folders) == 1  # папка на Диске остаётся у человека


def test_forget_revoke_fails_still_erased(cfg, tmp_path, caplog):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            e.google.revoke_status = 503
            with caplog.at_level(logging.INFO):
                removed = await e.connect.forget(GUEST, lambda: e.control.forget(GUEST, e.metrics.who(GUEST)))
            return removed, e.control.drive_get(GUEST), e.tokens._cache.get(GUEST)

    removed, link, cached = run(go())
    assert removed is True and link is None and cached is None
    assert "drive: revoke failed HTTP 503" in caplog.text


# --- клиент Drive: только запись ----------------------------------------------------------------------------------

def test_folder_created_once(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            db = Db(tmp_path / "g.db")
            d1 = e.drive_for(GUEST, db)
            await d1.call("put_text", path="2026/a.md", text="1")
            d2 = e.drive_for(GUEST, db)  # новый экземпляр (рестарт) находит те же папки
            await d2.call("put_text", path="2026/b.md", text="2")
            db.close()
            return e.google.folders(GUEST), e.google.folders(GUEST, "2026"), e.google.tree(GUEST)

    root, year, tree = run(go())
    assert len(root) == 1 and len(year) == 1 and tree == {"2026/a.md": b"1", "2026/b.md": b"2"}


def test_folder_recreated_if_user_deleted(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            old = e.control.drive_get(GUEST).folder_id
            e.google.files[old]["trashed"] = True  # человек удалил «Vetka»
            db = Db(tmp_path / "g.db")
            await e.drive_for(GUEST, db).call("put_text", path="a.md", text="1")
            db.close()
            return old, e.control.drive_get(GUEST).folder_id, e.google.folders(GUEST)

    old, new, folders = run(go())
    assert new != old and len([f for f in folders if not f["trashed"]]) == 1


def _outbox(db, drive, cfg, clock):
    async def notify(text):
        pass

    return Outbox(db, drive, cfg.media_dir, notify, clock=clock)


class LoseOnce:
    """Обёртка клиента: операция выполнена, а ответ «потерялся» (как `FakeDrive.lose_response_once`)."""

    def __init__(self, inner, ops):
        self.inner, self.ops = inner, set(ops)

    @property
    def configured(self):
        return self.inner.configured

    async def put_file(self, *a):
        return await self.inner.put_file(*a)

    async def call(self, op, **params):
        res = await self.inner.call(op, **params)
        if op in self.ops:
            self.ops.discard(op)
            raise DriveError("timeout")
        return res


def _scenario(db, ob, cfg, clock):
    """Сценарий очереди из test_outbox: запись с фото, текст, расшифровка позже (patch)."""
    folder = cfg.media_dir / diary.media_dir(DAY)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "0900.jpg").write_bytes(b"\xff\xd8JPEG" * 1000)
    rel = f"{diary.media_dir(DAY)}/0900.jpg"
    e1 = db.add_entry(day=DAY, time="09:00", text="утро", attachments=[{"kind": "photo", "name": "0900.jpg"}])
    ob.enqueue_entry(e1, [(rel, rel, "image/jpeg")])
    e2 = db.add_entry(day=DAY, time="10:00", text="день")
    ob.enqueue_entry(e2, [])
    ob.enqueue("put_text", {"path": "info.md", "text": "инструкция"})
    return e1, e2


def test_outbox_on_drive_parity(cfg, tmp_path, clock):
    """Тот же сценарий `Outbox` на `FakeDrive` и на `Drive`: файл дня одинаковый и равен `day_text`; повтор
    `append` после потерянного ответа не дублирует блок; `patch` после правки перезаписывает день."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            out = {}
            for name in ("bridge", "drive"):
                db = Db(tmp_path / f"{name}.db")
                inner = FakeDrive() if name == "bridge" else e.drive_for(GUEST, db)
                if name == "bridge":
                    inner.lose_response_once.add("append")
                    client = inner
                else:
                    client = LoseOnce(inner, {"append"})
                ob = _outbox(db, client, cfg, clock)
                e1, _ = _scenario(db, ob, cfg, clock)
                await ob.step()
                clock.advance(60)
                await ob.step()
                db.update_entry(e1, place="Лимасол")
                ob.enqueue_patch(e1)
                await ob.step()
                text = inner.files[diary.day_path(DAY)] if name == "bridge" else \
                    e.google.tree(GUEST)[diary.day_path(DAY)].decode()
                out[name] = (text, day_text(db, DAY), db.queue_len())
                db.close()
            return out, e.google.tree(GUEST), e.google.content_reads()

    out, tree, reads = run(go())
    assert out["bridge"][0] == out["drive"][0] == out["drive"][1]
    assert out["drive"][0].count("утро") == 1 and "Место: Лимасол" in out["drive"][0]
    assert out["drive"][2] == 0 and out["bridge"][2] == 0
    assert tree[f"{diary.media_dir(DAY)}/0900.jpg"] == b"\xff\xd8JPEG" * 1000
    assert tree["info.md"] == "инструкция".encode() and reads == []


def test_append_writes_local_day(cfg, tmp_path, clock):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            db = Db(tmp_path / "g.db")
            ob = _outbox(db, e.drive_for(GUEST, db), cfg, clock)
            for t, text in (("09:00", "раз"), ("09:05", "два")):
                ob.enqueue_entry(db.add_entry(day=DAY, time=t, text=text), [])
            await ob.step()
            res = e.google.tree(GUEST), [r["method"] for r in e.google.requests if "upload" in r["path"]]
            db.close()
            return res

    (tree, methods) = run(go())
    assert tree == {"2026/2026-12-08.md": "## 09:00\nраз\n\n## 09:05\nдва\n".encode()}
    assert methods == ["POST", "PATCH"]  # создание, затем перезапись тем же id


def test_put_file_idempotent(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            local = tmp_path / "p.jpg"
            local.write_bytes(b"JPEG")
            db = Db(tmp_path / "g.db")
            r1 = await e.drive_for(GUEST, db).put_file("2026/2026-12-08/0900.jpg", "image/jpeg", local)
            r2 = await e.drive_for(GUEST, db).put_file("2026/2026-12-08/0900.jpg", "image/jpeg", local)
            with pytest.raises(FileNotFoundError):
                await e.drive_for(GUEST, db).put_file("2026/x.jpg", "image/jpeg", tmp_path / "none.jpg")
            db.close()
            return r1, r2, e.google.tree(GUEST)

    r1, r2, tree = run(go())
    assert r1 == r2 and r1["id"] and r1["url"].startswith("https://drive.fake/") and len(tree) == 1


def test_put_file_streams(cfg, tmp_path, monkeypatch):
    """Выгрузка потоком: файл читается кусками `CHUNK` в потоке, `Path.read_bytes` не вызывается, длина явная."""
    reads = []
    real_to_thread = asyncio.to_thread

    async def spy_to_thread(fn, *a, **kw):
        if getattr(fn, "__name__", "") == "read":
            reads.append(a)
        return await real_to_thread(fn, *a, **kw)

    def no_read_bytes(self):
        raise AssertionError("read_bytes")

    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            local = tmp_path / "big.jpg"
            local.write_bytes(bytes(range(256)) * 40)  # 10 240 байт
            monkeypatch.setattr(gdrive, "CHUNK", 1024)
            monkeypatch.setattr(gdrive.asyncio, "to_thread", spy_to_thread)
            monkeypatch.setattr(Path, "read_bytes", no_read_bytes)
            db = Db(tmp_path / "g.db")
            await e.drive_for(GUEST, db).put_file("2026/2026-12-08/1200.jpg", "image/jpeg", local)
            monkeypatch.undo()
            db.close()
            return e.google.tree(GUEST), e.google.put_lengths

    tree, lengths = run(go())
    assert tree["2026/2026-12-08/1200.jpg"] == bytes(range(256)) * 40
    assert lengths == ["10240"] and len(reads) >= 10


def test_trash(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            db = Db(tmp_path / "g.db")
            d = e.drive_for(GUEST, db)
            await d.call("put_text", path="2026/a.md", text="1")
            r1 = await d.call("trash", path="2026/a.md")
            r2 = await d.call("trash", path="2026/a.md")
            db.close()
            return r1, r2, e.google.tree(GUEST), e.google.tree(GUEST, trashed=True)

    r1, r2, live, trashed = run(go())
    assert r1["found"] is True and r2["found"] is False and live == {} and trashed == {"2026/a.md": b"1"}


def test_grant_user_reader(cfg, tmp_path):
    """LOG-38: доступ к папке «Vetka» — только `type=user`, `role=reader`, по почте, без письма Google."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            db = Db(tmp_path / "g.db")
            d = e.drive_for(GUEST, db)
            r = await d.call("grant", email="near@example.org", note="n")
            db.close()
            folder = e.control.drive_get(GUEST).folder_id
            return r, e.google.files[folder]["perms"]

    r, perms = run(go())
    assert r["notify"] == 0 and r["id"].startswith("perm") and perms[0].pop("id") == r["id"]
    assert perms == [{"type": "user", "role": "reader", "emailAddress": "near@example.org", "notify": "false",
                      "message": None}]


def test_grant_fallback_notify(cfg, tmp_path):
    """400 `invalidSharingRequest` (адрес без аккаунта Google) — повтор с письмом Google и коротким текстом."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            e.google.no_account.add("plain@example.org")
            db = Db(tmp_path / "g.db")
            r = await e.drive_for(GUEST, db).call("grant", email="plain@example.org", note="note text")
            db.close()
            return r, e.google.files[e.control.drive_get(GUEST).folder_id]["perms"]

    r, perms = run(go())
    assert r["notify"] == 1 and perms[0].pop("id") == r["id"]
    assert perms == [{"type": "user", "role": "reader", "emailAddress": "plain@example.org", "notify": "true",
                      "message": "note text"}]


def test_grant_refused_and_server_error(cfg, tmp_path):
    """Другой 4xx — `GrantRefused` (повтор не поможет), 5xx — обычная `DriveError` (повтор позже)."""
    from logbot.gdrive import DriveError

    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            db = Db(tmp_path / "g.db")
            d = e.drive_for(GUEST, db)
            e.google.perm_status = 403
            with pytest.raises(gdrive.GrantRefused):
                await d.call("grant", email="a@example.org")
            e.google.perm_status = 503
            with pytest.raises(DriveError) as err:
                await d.call("grant", email="a@example.org")
            db.close()
            return err.value

    err = run(go())
    assert not isinstance(err, gdrive.GrantRefused)


def test_ungrant_deletes_permission_404_is_ok(cfg, tmp_path):
    """LOG-38: отзыв по id — `DELETE permissions/{id}`; доступа уже нет (404) — тоже успех; 5xx — `DriveError`."""
    from logbot.gdrive import DriveError

    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            db = Db(tmp_path / "g.db")
            d = e.drive_for(GUEST, db)
            r = await d.call("grant", email="near@example.org")
            first = await d.call("ungrant", email="near@example.org", permission_id=r["id"])
            perms = list(e.google.files[e.control.drive_get(GUEST).folder_id]["perms"])
            again = await d.call("ungrant", email="near@example.org", permission_id=r["id"])
            r2 = await d.call("grant", email="near@example.org")
            e.google.unperm_status = 503
            with pytest.raises(DriveError):
                await d.call("ungrant", email="near@example.org", permission_id=r2["id"])
            left = e.google.files[e.control.drive_get(GUEST).folder_id]["perms"]
            db.close()
            return first, perms, again, left

    first, perms, again, left = run(go())
    assert first == {"ok": True, "removed": 1} and perms == []
    assert again == {"ok": True, "removed": 0}
    assert len(left) == 1  # сбой отзыва: доступ на месте, повтор — позже


def test_ungrant_by_email_with_pages(cfg, tmp_path):
    """Без id отзыв находит доступ по адресу (без регистра, только `type=user`) в списке, который идёт страницами;
    чужие адреса не трогает."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            e.google.perm_page = 2
            db = Db(tmp_path / "g.db")
            d = e.drive_for(GUEST, db)
            for i in range(4):
                await d.call("grant", email=f"other{i}@example.org")
            await d.call("grant", email="Near@Example.org")
            r = await d.call("ungrant", email="near@example.org")
            left = [p["emailAddress"] for p in e.google.files[e.control.drive_get(GUEST).folder_id]["perms"]]
            db.close()
            return r, left

    r, left = run(go())
    assert r == {"ok": True, "removed": 1}
    assert left == [f"other{i}@example.org" for i in range(4)]


def test_grant_lost_reply_then_ungrant_by_email(cfg, tmp_path):
    """Ответ на выдачу потерян (обрыв после создания у Google): ошибка сети, но доступ есть. Повторная выдача даёт тот
    же permission без дубля; отзыв по адресу его снимает."""
    from logbot.gdrive import DriveError

    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            db = Db(tmp_path / "g.db")
            d = e.drive_for(GUEST, db)
            e.google.lost_reply.add("near@example.org")
            with pytest.raises(DriveError) as err:
                await d.call("grant", email="near@example.org")
            folder = e.control.drive_get(GUEST).folder_id
            after_lost = len(e.google.files[folder]["perms"])
            e.google.lost_reply.clear()
            r = await d.call("grant", email="near@example.org")
            after_retry = len(e.google.files[folder]["perms"])
            u = await d.call("ungrant", email="near@example.org")
            db.close()
            return err.value, after_lost, r, after_retry, u, e.google.files[folder]["perms"]

    err, after_lost, r, after_retry, u, perms = run(go())
    assert not isinstance(err, gdrive.GrantRefused)
    assert after_lost == 1 and after_retry == 1 and r["id"].startswith("perm")
    assert u == {"ok": True, "removed": 1} and perms == []


def test_no_anyone_in_code():
    """В коде Диска и передачи нет доступа «всем по ссылке»."""
    from pathlib import Path

    root = Path(gdrive.__file__).parent
    for name in ("gdrive.py", "heirs.py"):
        assert '"anyone"' not in (root / name).read_text(), name


def test_keepalive_refreshes_each(cfg, tmp_path):
    """Keepalive обменивает refresh-токен каждого подключённого Диска даже при живом access; `invalid_grant` —
    Диск отключается штатно."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            for uid in (GUEST, 333):
                ready_guest(e.control, uid)
                await e.connect_guest(uid)
            before = len(e.google.token_calls)
            ka = gdrive.Keepalive(e.control, e.tokens)
            first = await ka.step()
            mid = len(e.google.token_calls)
            e.google.invalid_grant = True
            second = await ka.step()
            return before, first, mid, second, e.control.drive_get(GUEST).status

    before, first, mid, second, status = run(go())
    assert first == (2, 0) and mid - before == 2
    assert second == (0, 2) and status == "disconnected"
    assert gdrive.Keepalive(None, None).loop_spec().interval == 7 * 86400


def test_ops_read_mark_unsupported(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            db = Db(tmp_path / "g.db")
            d = e.drive_for(GUEST, db)
            n = len(e.google.requests)
            res = [await d.call("read", path="2026/2026-12-08.md")]
            errs = []
            for op in ("trash_entry", "changed", "last_entry", "file_url", "read_range", "mark", "nope"):
                with pytest.raises(DriveError) as ei:
                    await d.call(op, path="x")
                errs.append(str(ei.value))
            db.close()
            return res, errs, len(e.google.requests) - n

    res, errs, requests = run(go())
    assert res == [{"ok": True, "exists": False}] and requests == 0  # без сети
    assert errs[0] == "trash_entry: unsupported" and errs[-2] == "mark: unsupported" and errs[-1] == "nope: unknown op"


def test_no_content_reads():
    """Содержимое файлов Диска читается только в узких методах импорта (LOG-39: `picked_body`, выбранные человеком в
    Picker файлы); остальной модуль содержимого не читает."""
    src = Path(gdrive.__file__).read_text()
    start, end = src.index("    async def picked_meta("), src.index("    async def _fetch(")
    rest = src[:start] + src[end:]
    assert '"alt"' not in rest and "/export" not in rest and "alt=media" not in rest
    assert '"alt": "media"' in src[start:end] and '"/export"' in src[start:end]


# --- голос гостя --------------------------------------------------------------------------------------------------

def _bot_env(cfg, db, tg, clock, transcribe):
    bridge = FakeDrive()

    async def notify(t):
        pass

    ob = Outbox(db, bridge, cfg.media_dir, notify, transcribe=transcribe, clock=clock)
    bot = Bot(cfg, db, tg, ob, lambda: {"queue": 0, "drive": "ok"}, clock=clock)
    return bot, ob, bridge


def _voice(mid, file_id="V", **kw):
    return {"update_id": mid, "message": {"message_id": mid, "date": 1_765_000_000, "from": {"id": 111},
                                          "chat": {"id": 111, "type": "private"},
                                          "voice": {"file_id": file_id, "duration": 3}, **kw}}


def test_guest_voice_not_uploaded(cfg, db, tg, clock):
    async def transcribe(path):
        return "голос гостя"

    bot, ob, bridge = _bot_env(cfg, db, tg, clock, transcribe)
    tg.files["V"] = b"OGG-guest"

    async def go():
        await bot.handle_update(_voice(5))
        await ob.step()
        await bot.drain()

    run(go())
    kinds = [c[0] for c in bridge.calls]
    assert "put_file" not in kinds and bridge.blobs == {}
    (day_file,) = bridge.files.values()
    assert "голос гостя" in day_file and "[голос]" not in day_file and ".ogg" not in day_file
    row = db.one("SELECT * FROM entries")
    assert json.loads(row["attachments"])[0]["kind"] == "voice"  # вложение в базе есть: подтверждение не ломается


def test_guest_voice_deleted_after_transcribe(cfg, db, tg, clock):
    async def transcribe(path):
        return "текст"

    bot, ob, _ = _bot_env(cfg, db, tg, clock, transcribe)
    tg.files["V"] = b"OGG-guest"

    async def go():
        await bot.handle_update(_voice(5))
        await ob.step()
        await bot.drain()

    run(go())
    row = db.one("SELECT * FROM entries")
    assert row["tr_state"] == "done" and row["voice_path"] is None
    assert list(cfg.media_dir.rglob("*.ogg")) == []


def test_guest_voice_kept_while_transcribe_fails(cfg, db, tg, clock):
    state = {"fail": True}

    async def transcribe(path):
        if state["fail"]:
            raise RuntimeError("openai down")
        return "текст"

    bot, ob, _ = _bot_env(cfg, db, tg, clock, transcribe)
    tg.files["V"] = b"OGG-guest"

    async def go():
        await bot.handle_update(_voice(5))
        await ob.step()
        await bot.drain()

    run(go())
    row = db.one("SELECT * FROM entries")
    assert row["tr_state"] == "pending" and Path(row["voice_path"]).exists()  # без файла нечего повторять
    state["fail"] = False
    clock.advance(3600)
    run(ob.step())
    row = db.one("SELECT * FROM entries")
    assert row["tr_state"] == "done" and row["voice_path"] is None and list(cfg.media_dir.rglob("*.ogg")) == []


def test_guest_voice_question_deleted(cfg, db, tg, clock):
    """Голосовой вопрос советчику у гостя: расшифровка сразу, файл стирается, на Диск не выгружается."""
    from logbot import advisor
    from fakes import FakeJobs

    async def transcribe(path):
        return "что я ел вчера?"

    bot, ob, bridge = _bot_env(cfg, db, tg, clock, transcribe)
    bot.jobs = FakeJobs()
    bot.transcribe = transcribe
    advisor.mark_invite(db, [77], clock())
    tg.files["V"] = b"OGG-Q"

    async def go():
        await bot.handle_update(_voice(6, reply_to_message={"message_id": 77, "from": {"id": 1, "is_bot": True},
                                                            "text": "Спросить дневник"}))
        await ob.step()
        await bot.drain()

    run(go())
    assert bot.jobs.calls == [("ask", "что я ел вчера?", 6)]
    row = db.one("SELECT * FROM entries")
    assert row["voice_path"] is None and list(cfg.media_dir.rglob("*.ogg")) == []
    assert "put_file" not in [c[0] for c in bridge.calls]


# --- метрики и журнал ---------------------------------------------------------------------------------------------

def test_metrics_flow(cfg, tmp_path):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            q = await e.to_google(GUEST, "message")
            await e.callback(state=q["state"], error="access_denied")
            await e.connect_guest()
            rows = e.control.conn.execute("SELECT kind, props FROM events").fetchall()
            return e.drive_kinds(GUEST), [tuple(r) for r in rows]

    kinds, rows = run(go())
    assert kinds == [("drive_connect_start", {"via": "message"}), ("drive_failed", {"outcome": "denied"}),
                     ("drive_connect_start", {"via": "onboarding"}), ("drive_connected", {})]
    for kind, props in rows:
        assert set(json.loads(props)) <= {"via", "outcome"}


def test_journal_clean(cfg, tmp_path, caplog):
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            with caplog.at_level(logging.DEBUG):
                q = await e.to_google(GUEST)
                code = e.google.issue_code(GUEST)
                await e.callback(state=q["state"], code=code)
                await e.say(GUEST)
                db = Db(tmp_path / "g.db")
                d = e.drive_for(GUEST, db)
                await d.call("put_text", path="a.md", text="секретный текст")
                e.google.invalid_grant = True
                e.tokens.drop(GUEST)
                with pytest.raises(DriveError):
                    await d.call("put_text", path="a.md", text="x")
                db.close()
            return q["state"], code, list(e.google.refresh), list(e.google.access), e.google.revoked

    state, code, refreshes, accesses, revoked = run(go())
    # журнал бота (logbot.*); журнал aiohttp тестовых серверов в проде выключен (`web.start`, access_log=None)
    logs = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("logbot"))
    assert "drive: connected" in logs and "drive: disconnected" in logs and "/google/callback" in logs
    for secret in [state, code, "SECRET-client", str(GUEST), "секретный текст", *refreshes, *accesses,
                   "ya29", "1//", "gmail.com"]:
        assert secret not in logs, secret


def test_folder_trashed_while_running(cfg, tmp_path):
    """Папку «Vetka» удалили между двумя записями одного экземпляра: следующая запись идёт в новую папку."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            db = Db(tmp_path / "g.db")
            d = e.drive_for(GUEST, db)
            await d.call("put_text", path="2026/a.md", text="1")
            e.google.files[e.control.drive_get(GUEST).folder_id]["trashed"] = True
            await d.call("put_text", path="2026/b.md", text="2")
            db.close()
            live = [f for f in e.google.folders(GUEST) if not f["trashed"]]
            b = next(f for f in e.google.files.values() if f["name"] == "b.md")
            year = e.google.files[b["parents"][0]]
            return live, e.control.drive_get(GUEST).folder_id, year["parents"]

    live, folder, year_parents = run(go())
    assert [f["id"] for f in live] == [folder] and year_parents == [folder]  # «2026» и b.md — в новой «Vetka»


# --- LOG-40: админ (OWNER_TELEGRAM_ID) подключает Диск только как гость -------------------------------------------
OWNER = 111


async def _connect_admin(e, ready: bool = True) -> tuple[int, str]:
    e.control.admins_seed(OWNER, "")  # LOG-40: OWNER_TELEGRAM_ID — только роль админа
    if ready:
        ready_guest(e.control, OWNER)  # путь гостя: согласие и онбординг
    q = await e.to_google(OWNER, "owner")  # прежний via=owner принимается как обычный («message»)
    res = await e.callback(state=q["state"], code=e.google.issue_code(OWNER))
    await e.say(OWNER)
    return res


def test_admin_without_guest_path_not_connected(cfg, tmp_path):
    """Админ без согласия и онбординга Диск не подключает: особого пути `/drive` нет, токен отзывается."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            res = await _connect_admin(e, ready=False)
            return res, e.control.drive_get(OWNER), e.google.revoked

    (status, page), link, revoked = run(go())
    assert status == 200 and page_of(gdrive.PAGE_GONE) in page and link is None and len(revoked) == 1


def test_admin_connects_like_guest(cfg, tmp_path):
    """Админ, прошедший путь гостя, подключает Диск тем же OAuth: токен зашифрован, папка «Vetka» в корне, в чат —
    текст гостя, события `drive_*` пишутся, как у всех."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            status, page = await _connect_admin(e)
            link = e.control.drive_get(OWNER)
            raw = e.control.conn.execute("SELECT refresh_enc FROM drive WHERE uid=?", (OWNER,)).fetchone()[0]
            kinds = [r["kind"] for r in e.control.conn.execute("SELECT kind FROM events")]
            return (status, page, link, e.google.folders(OWNER), e.tg.to(OWNER), e.tokens.refresh_token(OWNER), raw,
                    kinds)

    status, page, link, folders, sent, refresh, raw, kinds = run(go())
    assert status == 200 and gdrive.PAGE_ASK in page
    assert link.connected and len(folders) == 1 and folders[0]["parents"] == ["root"]
    assert link.folder_id == folders[0]["id"] and refresh.startswith("1//ref-") and refresh.encode() not in raw
    assert [m["text"] for m in sent[1:]] == [access.T_DRIVE_OK]
    assert "drive_connect_start" in kinds and "drive_connected" in kinds


@pytest.mark.parametrize("how", ["invalid_grant", "always_401"])
def test_admin_drive_lost_like_guest(cfg, tmp_path, how):
    """Потеря доступа к Диску админа отключает Диск и пишет `drive_failed`, как у любого гостя."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            await _connect_admin(e)
            db = Db(tmp_path / "o.db")
            drive = e.drive_for(OWNER, db)
            e.tokens.drop(OWNER)
            setattr(e.google, how, True)
            with pytest.raises(gdrive.DriveLost):
                await drive.call("put_text", path="x.md", text="t")
            db.close()
            kinds = [r["kind"] for r in e.control.conn.execute("SELECT kind FROM events")]
            return e.control.drive_get(OWNER), kinds

    link, kinds = run(go())
    assert not link.connected and kinds[-1] == "drive_failed"


def test_stranger_still_gone(cfg, tmp_path):
    """Не владелец и не готовый гость (ветка `_allowed`): токен отзывается, подключения нет — как раньше."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            e.control.admins_seed(OWNER, "")  # LOG-40: OWNER_TELEGRAM_ID — только роль админа
            q = await e.to_google(GUEST)
            res = await e.callback(state=q["state"], code=e.google.issue_code(GUEST))
            return res, e.control.drive_get(GUEST), e.google.revoked

    (status, page), link, revoked = run(go())
    assert status == 200 and page_of(gdrive.PAGE_GONE) in page and link is None and len(revoked) == 1


# --- LOG-40: таблица days заполняется у всех, кто пишет на Диск -----------------------------------------------------

def test_guest_days_filled_after_drive_write(cfg, tmp_path, clock):
    """Ящик гостя с Диском (`box.drive_for`, как в бою): после записи дня на Диск `days` — ровно то, что лежит
    в файле, и поиск по словам находит запись. До LOG-40 `on_written` был только у владельца — у гостя `days`
    оставалась пустой."""
    from logbot import box as box_mod
    from logbot.search import Search

    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            db = Db(tmp_path / "guest.db")
            shared = box_mod.Shared(cfg=cfg, session=e.session, tg=None, claude=None, control=e.control,
                                    dispatcher=None, page_bytes=b"", drive=e.tokens)
            drive = box_mod.drive_for(shared, GUEST, db)
            ob = _outbox(db, drive, cfg, clock)
            eid = db.add_entry(day=DAY, time="09:00", text="запись гостя про горы")
            ob.enqueue_entry(eid, [])
            await ob.step()
            db.update_entry(eid, place="Лимасол")
            ob.enqueue_patch(eid)
            await ob.step()
            text = e.google.tree(GUEST)[diary.day_path(DAY)].decode()
            local = db.one("SELECT text FROM days WHERE day=?", DAY)
            hits = [h["time"] for h in Search(db).words("горы")]
            want = day_text(db, DAY)
            db.close()
            return text, local and local["text"], hits, want

    text, local, hits, want = run(go())
    assert text == want and "Место: Лимасол" in text and text.count("запись гостя") == 1
    assert local == text and hits == ["09:00"]


def test_guest_portrait_file_on_drive(cfg, tmp_path, clock):
    """LOG-40: файл портрета для близких — у всех: ящик гостя ставит `put_text`, и файл ложится в его «Vetka»
    целиком, повторная пересборка перезаписывает тот же файл. До LOG-40 `PortraitFile` был только у владельца."""
    from logbot import box as box_mod
    from logbot import memory, portrait

    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            db = Db(tmp_path / "guest.db")
            shared = box_mod.Shared(cfg=cfg, session=e.session, tg=None, claude=None, control=e.control,
                                    dispatcher=None, page_bytes=b"", drive=e.tokens)
            ob = _outbox(db, box_mod.drive_for(shared, GUEST, db), cfg, clock)
            pf = portrait.PortraitFile(db, ob, clock=clock)
            eid = db.add_entry(day=DAY, time="09:00", text="запись")
            from logbot import card
            card.add(db, "helps", "помогает море", source=card.COUNTED, src=[eid], confirmed=DAY,
                     meta={"old_cat": "helps", "day": DAY, "time": "09:00"}, now=clock())
            memory.mark_portrait_dirty(db)
            assert pf.step() is True
            await ob.step()
            first = e.google.tree(GUEST)[portrait.PATH].decode()
            want = portrait.render(db)
            db.x("UPDATE card SET text='помогают горы'")
            memory.mark_portrait_dirty(db)
            clock.advance(portrait.REBUILD_EVERY + 1)
            assert pf.step() is True
            await ob.step()
            second = e.google.tree(GUEST)[portrait.PATH].decode()
            files = [p for p in e.google.tree(GUEST) if p.startswith("Портрет")]
            db.close()
            return first, want, second, files

    first, want, second, files = run(go())
    assert first == want and "помогает море" in first
    assert "помогают горы" in second and "помогает море" not in second and files == [portrait.PATH]


# --- LOG-26 этап 10: удаление человека ------------------------------------------------------------------------------

def test_callback_while_erase_pending_revoked(cfg, tmp_path):
    """Человек попросил удалить данные, пока шёл экран Google: Диск не подключается, токен отзывается сразу."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            q = await e.to_google(GUEST)
            assert e.control.erase_request(GUEST) is not None
            res = await e.callback(state=q["state"], code=e.google.issue_code(GUEST))
            return res, e.control.drive_get(GUEST), e.google.revoked, e.tg.to(GUEST)

    (status, page), link, revoked, sent = run(go())
    assert status == 200 and gdrive.PAGE_GONE in page and link is None and len(revoked) == 1 and sent == []


def test_callback_during_erase_not_stored(cfg, tmp_path):
    """Стирание наступило, пока callback создаёт папку: токен не возвращается в control.db, Google его отзывает."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)

            async def erase_mid():
                e.control.erase_request(GUEST)
                await erase_now(e)

            e.google.on_folder = erase_mid
            res = await e.connect_guest()
            return res, e.control.drive_get(GUEST), e.google.revoked, e.control.profile(GUEST), \
                e.control.knows(GUEST, e.metrics.who(GUEST))

    (status, page), link, revoked, profile, knows = run(go())
    assert status == 200 and gdrive.PAGE_OK not in page and link is None and profile is None
    assert len(set(revoked)) == 1 and not knows  # ни строк, ни событий после стирания


def test_erase_revokes_does_not_touch_files(cfg, tmp_path):
    """Стирание обращается к Google только за отзывом токена: папка и файлы на Диске человека остаются."""
    async def go():
        async with genv(drive_cfg(cfg), tmp_path) as e:
            ready_guest(e.control, GUEST)
            await e.connect_guest()
            folders = e.google.folders(GUEST)
            refresh = e.tokens.refresh_token(GUEST)
            e.connect._locks.setdefault(GUEST, asyncio.Lock())
            e.control.erase_request(GUEST)
            assert await erase_now(e) == 1
            return refresh, folders, e.google.revoked, e.google.folders(GUEST), e.connect._locks, \
                e.tokens._cache, e.control.drive_get(GUEST)

    refresh, before, revoked, after, locks, cache, link = run(go())
    assert revoked == [refresh] and before == after and len(after) == 1 and link is None
    assert GUEST not in locks and GUEST not in cache  # память процесса очищена
