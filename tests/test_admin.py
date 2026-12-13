"""LOG-26 этап 8: веб-админка — вход только владельца, сессия, CSRF и Origin, изменения только POST, разделы,
те же действия, что команды бота, общий стоп со словом подтверждения, расход без сумм на человека, метрики и CSV,
рассылка в два шага, журнал без id и текстов, в основном приложении маршрутов админки нет.

LOG-26 этап 11: тесты ядра на заглушках поведения — тексты страниц берутся из `admin._T` (`behavior/admin.json`),
формулировки проверяет закрытый `tests/test_admin_texts.py`, байт в байт — `tests/test_behavior_regression.py`."""

import asyncio
import hashlib
import hmac
import logging
import re
from zoneinfo import ZoneInfo

import pytest
from aiohttp.test_utils import TestClient, TestServer

from logbot import access, admin, limits as limits_mod, reports, texts
from logbot.access import Desk, Gate
from logbot.metrics import Metrics
from logbot.telegram import Addressed
from logbot.web import make_app
from fakes import Boxes, Clock, ready_guest, run

TOKEN = "123456:TEST-TOKEN"
KEY = b"admin-key-" * 4
NOW = 1_765_000_000.0
OWNER, GUEST = 111, 222
MENU = "https://log.test/app?a=vy"


def signed(uid: int, auth_date: float = NOW, token: str = TOKEN) -> dict:
    fields = {"id": uid, "first_name": "Test", "username": "owner_nick", "auth_date": int(auth_date)}
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hashlib.sha256(token.encode()).digest()
    return {**fields, "hash": hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()}


class Env:
    """Владелец 111 и гость 222 с ящиками (`Boxes`), шлюз и сторона владельца — как в `main.run`."""

    def __init__(self, cfg, tg, monkeypatch):
        self.b = Boxes(cfg, tg, monkeypatch)
        self.control, self.tg, self.registry = self.b.control, tg, self.b.registry
        self.metrics = Metrics(self.control, b"k" * 32)
        self.gate = Gate(Addressed(tg, self.control.owner_uid), self.control, ZoneInfo("Europe/Nicosia"), self.metrics,
                         menu_url=MENU)
        self.gate.on_admit = self.registry.admit
        self.limits = self.b.shared.limits
        self.desk = Desk(self.gate, self.limits)
        self.b.shared.access = self.desk
        self.b.shared.metrics = self.metrics
        self.clock = Clock(NOW)
        self.control.admins_seed(OWNER, "")  # LOG-38: админ №1 — владелец, как засев в `main.run`
        self.admin = admin.Admin(self.registry, TOKEN, "admin.test", KEY, clock=self.clock, pause=0)
        self.client: TestClient | None = None

    def close(self):
        self.b.close()

    # --- HTTP ---------------------------------------------------------------------------------------------
    def cookie(self, uid: int = OWNER) -> str:
        """Сессия админа с Telegram id `uid`; не админ — подписанная, но под номером, которого нет."""
        row = self.control.admin_by_tg(uid)
        return self.admin.session.issue(row["id"] if row else 999, uid)

    def sid(self, value: str) -> str | None:
        got = self.admin.session.check(value, self.control.admin_get)
        return got[0] if got else None

    def origin(self) -> str:
        return str(self.client.make_url("")).rstrip("/")

    def call(self, method: str, path: str, data=None, json_body=None, auth=True, csrf=True, origin=True,
             headers=None, referer=False):
        """Один запрос; → (статус, текст, заголовки)."""
        async def go():
            self.client = TestClient(TestServer(self.admin.app()))
            await self.client.start_server()
            try:
                h = dict(headers or {})
                body = dict(data or {})
                if auth:
                    value = self.cookie() if auth is True else auth
                    h["Cookie"] = f"{admin.COOKIE}={value}"
                    n = self.sid(value)
                    if csrf and n and method == "POST" and json_body is None:
                        body.setdefault("csrf", self.admin.session.csrf(n))
                if origin and method == "POST":
                    h.setdefault("Origin", self.origin())
                if referer:
                    h["Referer"] = self.origin() + "/access"
                kw = {"json": json_body} if json_body is not None else ({"data": body} if method == "POST" else {})
                r = await self.client.request(method, path, headers=h, allow_redirects=False, **kw)
                return r.status, await r.text(), r.headers
            finally:
                await self.client.close()

        return run(go())

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, data=None, **kw):
        return self.call("POST", path, data=data, **kw)

    def dump(self) -> list[str]:
        """Состояние `control.db` без журнала действий: GET пишет туда только просмотр (LOG-38), он проверен отдельно."""
        return [line for line in self.control.conn.iterdump() if not line.startswith('INSERT INTO "admin_journal"')]


@pytest.fixture
def env(cfg, tg, monkeypatch):
    e = Env(cfg, tg, monkeypatch)
    yield e
    e.close()


def _prefix(template: str) -> str:
    """Начало текста до первой подстановки: у заглушек — `stubN `, у настоящих текстов — их начало."""
    return template.split("{")[0]


def _absent(secret: str, html: str) -> bool:
    """Строки нет в странице; число — как отдельное число (в заглушках поведения есть `stubN`, там цифры свои).

    Границы — не только цифры, но и буквы и `-`: иначе число случайно находится внутри CSRF-токена (`…a17f…`)."""
    if secret.isdigit():
        return re.search(rf"(?<![\w.\-]){secret}(?![\w.\-])", html) is None
    return secret not in html


def _count(n: int) -> str:
    return admin._T["BROADCAST_COUNT"].format(n=f"<b>{n}</b>")


PAGES = ("/", "/people", "/access", "/settings", "/spend", "/health-view", "/metrics", "/metrics.csv", "/broadcast",
         "/feedback", "/heirs", "/admins", "/journal")


# --- сеть: админки нет в основном приложении --------------------------------------------------------------------

def test_main_app_has_no_admin_routes():
    async def go():
        client = TestClient(TestServer(make_app(lambda: {"ok": True})))
        await client.start_server()
        try:
            out = []
            for path in ("/login", "/people", "/settings", "/broadcast", "/metrics.csv", "/health-view"):
                out.append((await client.get(path)).status)
            for path in ("/login", "/stop", "/broadcast/send", "/access/approve"):
                out.append((await client.post(path, data={})).status)
            return out
        finally:
            await client.close()

    assert set(run(go())) == {404}


# --- вход ----------------------------------------------------------------------------------------------------

def test_login_owner(env):
    status, text, headers = env.post("/login", json_body=signed(OWNER), auth=False)
    assert status == 200
    cookie = headers["Set-Cookie"]
    assert cookie.startswith(admin.COOKIE + "=") and "Secure" in cookie and "HttpOnly" in cookie
    assert "SameSite=Strict" in cookie and "Path=/" in cookie and "Domain" not in cookie
    value = cookie.split(";")[0].split("=", 1)[1]
    assert str(OWNER) not in admin._unb64(value.split(".")[0]).decode()  # uid в cookie нет
    assert env.get("/", auth=value)[0] == 200


def test_login_not_owner(env):
    status, text, headers = env.post("/login", json_body=signed(GUEST), auth=False)
    assert status == 403 and "Set-Cookie" not in headers


def test_login_bad_signature_expired_and_garbage(env):
    assert env.post("/login", json_body=signed(OWNER, token="999:OTHER"), auth=False)[0] == 403
    assert env.post("/login", json_body=signed(OWNER, auth_date=NOW - 601), auth=False)[0] == 403
    assert env.post("/login", json_body=["id", 111], auth=False)[0] == 403
    assert env.post("/login", data={"id": "111"}, auth=False)[0] == 403
    assert env.post("/login", json_body=signed(OWNER), auth=False, origin=False)[0] == 403  # без Origin


def test_login_page_widget(env):
    status, html, headers = env.get("/login", auth=False)
    assert status == 200 and "Telegram.Login.auth" in html and '"123456"' in html and "TEST-TOKEN" not in html
    nonce = headers["Content-Security-Policy"].split("'nonce-")[1].split("'")[0]
    assert html.count(f'nonce="{nonce}"') == 4  # стиль, скрипт виджета, скрипт входа, общий скрипт форм
    # кнопка входа выключена до ответа, сбой сети и незагруженный виджет — текстом
    assert "b.disabled=true" in html and ".catch(function(x)" in html and admin._T["LOGIN_OFFLINE"] in html
    # таймаут входа и разные тексты: «Нет доступа» только на 403, сбой туннеля и нет ответа — отдельно
    assert "new AbortController()" in html and f"c.abort();}},{admin.LOGIN_TIMEOUT_MS})" in html
    assert f"r.status===403){{fail({admin._js(admin._T['LOGIN_DENIED'])})" in html
    assert admin._T["LOGIN_SERVER_FAIL"].partition("{code}")[0] in html
    assert "AbortError" in html and admin._T["LOGIN_TIMEOUT"] in html


def test_forms_busy_script_on_every_page(env):
    """Общий скрипт: на время отправки кнопка выключена и «Идёт…», повторная отправка формы отменяется."""
    for path in [p for p in PAGES if p != "/metrics.csv"]:
        html = env.get(path)[1]
        assert admin.BUSY_SCRIPT in html and "ev.preventDefault()" in admin.BUSY_SCRIPT, path
        assert "b.disabled=true" in admin.BUSY_SCRIPT and "pageshow" in admin.BUSY_SCRIPT
    # нет ответа: по таймеру кнопка возвращается, `data-busy` снимается, видна пометка проверить результат
    assert f"}},{admin.BUSY_TIMEOUT_MS});" in admin.BUSY_SCRIPT and "setTimeout(" in admin.BUSY_SCRIPT
    assert "delete f.dataset.busy" in admin.BUSY_SCRIPT and admin.BUSY_NO_ANSWER in admin.BUSY_SCRIPT
    assert "clearTimeout(f.vtTimer)" in admin.BUSY_SCRIPT


def test_no_session_redirect_and_post_forbidden(env):
    for path in PAGES:
        status, _, headers = env.get(path, auth=False)
        assert status == 302 and headers["Location"] == "/login", path
    before = env.dump()
    assert env.post("/stop", {"action": "on", "confirm": admin.STOP_ON_WORD}, auth=False)[0] == 403
    assert env.dump() == before


def test_forged_expired_and_foreign_cookies(env):
    good = env.cookie()
    body, sig = good.split(".")
    assert env.get("/", auth=body + "." + sig[:-2] + "AA")[0] == 302
    other = admin.Session(b"other-key" * 4, env.clock).issue(1, OWNER)
    assert env.get("/", auth=other)[0] == 302
    assert env.get("/", auth=env.cookie(GUEST))[0] == 302  # метка другого человека
    env.clock.advance(admin.SESSION_TTL + 1)
    assert env.get("/", auth=good)[0] == 302
    env.clock.advance(-admin.SESSION_TTL - 1)
    assert env.get("/", auth=admin.Session(KEY, env.clock).issue(1, GUEST))[0] == 302  # номер №1, чужой id
    assert env.control.admin_add(GUEST, None, 1) == 2
    assert env.control.admin_remove(1) == "removed"  # сняли админа — его сессия не действует
    assert env.get("/", auth=good)[0] == 302


# --- CSRF, Origin, Host, только POST -------------------------------------------------------------------------

def test_csrf_missing_or_wrong(env):
    before = env.dump()
    assert env.post("/access/invite", {"arg": "@new_nick"}, csrf=False)[0] == 403
    assert env.post("/access/invite", {"arg": "@new_nick", "csrf": "x"})[0] == 403
    other = admin.Session(KEY, env.clock).csrf("другой-n")
    assert env.post("/access/invite", {"arg": "@new_nick", "csrf": other})[0] == 403
    assert env.dump() == before


def test_csrf_foreign_origin(env):
    before = env.dump()
    assert env.post("/access/invite", {"arg": "@new_nick"}, headers={"Origin": "https://evil.example"})[0] == 403
    assert env.post("/access/invite", {"arg": "@new_nick"}, origin=False)[0] == 403  # ни Origin, ни Referer
    assert env.post("/access/invite", {"arg": "@new_nick"}, headers={"Origin": "null"})[0] == 403
    assert env.dump() == before
    assert env.post("/access/invite", {"arg": "@new_nick"}, origin=False,
                    headers={"Referer": "http://evil.example/x"})[0] == 403


def test_referer_and_tunnel_origin_accepted(env):
    status, _, _ = env.post("/access/invite", {"arg": "@ref_nick"}, origin=False, referer=True)
    assert status == 200 and env.control.conn.execute("SELECT 1 FROM allow WHERE nick='ref_nick'").fetchone()
    status, _, _ = env.post("/access/invite", {"arg": "@tun_nick"}, origin=False,
                            headers={"Host": "admin.test", "Origin": "https://admin.test"})
    assert status == 200 and env.control.conn.execute("SELECT 1 FROM allow WHERE nick='tun_nick'").fetchone()
    status, _, _ = env.post("/access/invite", {"arg": "@bad_nick"}, origin=False,
                            headers={"Host": "admin.test", "Origin": "http://admin.test"})
    assert status == 403  # туннель — только https


def test_wrong_host(env):
    assert env.get("/login", auth=False, headers={"Host": "evil.example"})[0] == 421
    assert env.get("/", headers={"Host": "log.dimafilatov.ru"})[0] == 421


def test_get_does_not_change(env):
    before = env.dump()
    for path in PAGES:
        assert env.get(path)[0] == 200, path
    for path in ("/stop", "/settings/x", "/broadcast/send", "/people/extend", "/access/approve", "/logout"):
        assert env.get(path)[0] in (404, 405), path
    assert env.dump() == before and env.tg.sent == [] and env.tg.menu == []


def test_security_headers(env):
    _, _, h = env.get("/")
    csp = h["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in csp and "script-src 'nonce-" in csp and "unsafe-inline" not in csp
    assert h["Referrer-Policy"] == "same-origin" and h["Cache-Control"] == "no-store"
    assert h["X-Frame-Options"] == "DENY"
    _, _, h = env.get("/nope")
    assert "Content-Security-Policy" in h


def test_logout(env):
    status, _, h = env.post("/logout")
    assert status == 303 and h["Location"] == "/login" and "Max-Age=0" in h["Set-Cookie"]


# --- приглашения и заявки: те же функции, что команды бота -----------------------------------------------------

def test_invite_same_as_command(env):
    status, html, _ = env.post("/access/invite", {"arg": "@New_Nick"})
    assert status == 200 and texts.INVITE_ADDED in html
    assert env.control.conn.execute("SELECT nick FROM allow").fetchall()[0][0] == "new_nick"
    assert texts.INVITE_EXISTS in env.post("/access/invite", {"arg": "new_nick"})[1]
    assert run(env.desk.invite("@new_nick")) == texts.INVITE_EXISTS  # команда бота видит то же
    assert texts.UNINVITE_DONE in env.post("/access/uninvite", {"arg": "@new_nick"})[1]
    assert texts.INVITE_BAD in env.post("/access/invite", {"arg": "<b>x</b>"})[1]


def test_approve_same_as_command(env):
    env.control.apply(333, lambda taken: "кедр")
    env.control.apply(444, lambda taken: "дуб")
    _, page, _ = env.get("/access")
    assert "кедр" in page and "дуб" in page and _absent("333", page)
    status, html, _ = env.post("/access/approve", {"arg": "кедр"})
    assert status == 200 and texts.APPROVED.format(word="кедр") in html
    assert env.control.application(333).status == "approved" and env.control.profile(333).step == "consent"
    assert len(env.tg.to(333)) == 2  # приветствие и согласие; формулировку проверяет tests/test_admin_texts.py
    # повтор той же кнопки — фактический итог, второго письма нет
    assert texts.APPLICATION_ALREADY_APPROVED.format(word="кедр") in env.post("/access/approve", {"arg": "кедр"})[1]
    assert len(env.tg.to(333)) == 2
    assert texts.DECLINED.format(word="дуб") in env.post("/access/decline", {"arg": "дуб"})[1]
    assert env.tg.to(444)[-1]["text"] == access.T_DECLINED
    kinds = [r[0] for r in env.control.conn.execute("SELECT kind FROM events ORDER BY rowid")]
    assert kinds.count("app_decided") == 2


def _extend_form(env) -> dict:
    """Поля формы «Продлить» со страницы «Люди»: ник и одноразовый токен `once` этой кнопки."""
    html = env.get("/people")[1]
    who = html.split('name="who" value="')[1].split('"')[0]
    return {"who": who, "once": html.split('name="once" value="')[1].split('"')[0]}


def _blocked_guest(env):
    env.control.allow_add("guest_two")
    env.control.allow_bind("guest_two", GUEST)
    ready_guest(env.control, GUEST)
    env.limits.add(GUEST, 25.0)
    env.control.limit_row(GUEST, env.limits.month())
    env.control.limit_block(GUEST)


def test_extend_same_as_command_without_sums(env):
    _blocked_guest(env)
    form = _extend_form(env)
    assert form["who"] == "@guest_two"
    status, html, _ = env.post("/people/extend", form)
    assert status == 200 and _prefix(texts.EXTENDED_BRIEF) in html and "$" not in html
    assert not env.limits.blocked(GUEST) and env.limits.allowance(GUEST) == 40.0
    assert env.tg.to(GUEST)[-1]["text"] == access.T_LIMIT_EXTENDED


def test_extend_twice_same_form_once(env):
    """Двойной клик «Продлить»: два одинаковых POST подряд — одно продление (+$20, не +$40) и одно сообщение гостю,
    второй ответ показывает тот же итог."""
    _blocked_guest(env)
    form = _extend_form(env)
    first = env.post("/people/extend", form)[1]
    second = env.post("/people/extend", form)[1]
    assert _prefix(texts.EXTENDED_BRIEF) in first and _prefix(texts.EXTENDED_BRIEF) in second
    assert env.limits.allowance(GUEST) == 40.0
    assert len(env.tg.to(GUEST)) == 1


def test_extend_parallel_same_form_once(env):
    """Два одинаковых POST одновременно (второй пришёл, пока первый ждёт Telegram) — тоже одно продление."""
    _blocked_guest(env)
    form, cookie = _extend_form(env), env.cookie()
    form["csrf"] = env.admin.session.csrf(env.sid(cookie))
    send, calls = env.tg.send_message, []

    async def slow_send(*a, **kw):  # первый запрос ещё ждёт Telegram, когда приходит второй
        calls.append(1)
        await asyncio.sleep(0.05)
        return await send(*a, **kw)

    env.tg.send_message = slow_send

    async def go():
        client = TestClient(TestServer(env.admin.app()))
        await client.start_server()
        try:
            h = {"Cookie": f"{admin.COOKIE}={cookie}", "Origin": str(client.make_url("")).rstrip("/")}
            rs = await asyncio.gather(*(client.post("/people/extend", data=form, headers=h) for _ in range(2)))
            return [await r.text() for r in rs]
        finally:
            await client.close()

    for html in run(go()):
        assert _prefix(texts.EXTENDED_BRIEF) in html
    assert env.limits.allowance(GUEST) == 40.0 and len(env.tg.to(GUEST)) == 1 and len(calls) == 1


def test_extend_new_form_extends_again(env):
    """Новая страница — новая кнопка: явное повторное продление владельцем работает, как набранная команда."""
    _blocked_guest(env)
    env.post("/people/extend", _extend_form(env))
    env.post("/people/extend", _extend_form(env))
    assert env.limits.allowance(GUEST) == 60.0 and len(env.tg.to(GUEST)) == 2


def test_extend_without_once_does_nothing(env):
    _blocked_guest(env)
    html = env.post("/people/extend", {"who": "@guest_two"})[1]
    assert admin._T["EXTEND_STALE"] in html
    assert env.limits.blocked(GUEST) and env.tg.to(GUEST) == []


# --- люди --------------------------------------------------------------------------------------------------------

def test_people_no_ids(env):
    env.control.allow_add("guest_two")
    env.control.allow_bind("guest_two", GUEST)
    env.control.apply(333, lambda taken: "кедр")
    _, html, _ = env.get("/people")
    assert "@guest_two" in html and "кедр" in html
    for secret in (str(OWNER), str(GUEST), "333", env.metrics.who(GUEST), env.metrics.who(333)):
        assert _absent(secret, html), secret


def test_people_limit_state_no_sums(env):
    env.control.allow_add("guest_two")
    env.control.allow_bind("guest_two", GUEST)
    env.limits.add(GUEST, 17.0)
    _, html, _ = env.get("/people")
    assert "80%" in html and _absent("17", html) and "$" not in html


def test_who_not_linked(env):
    """Псевдоним метрик и ник нигде не встречаются вместе: в «Людях» нет who, в метриках и CSV — ников и слов."""
    env.control.allow_add("guest_two")
    env.control.allow_bind("guest_two", GUEST)
    for uid in (GUEST, 333, 444):
        ready_guest(env.control, uid)
        env.metrics.track(uid, "invited")
    env.control.apply(333, lambda taken: "кедр")
    whos = {env.metrics.who(u) for u in (GUEST, 333, 444)}
    people = env.get("/people")[1]
    assert not any(w in people for w in whos)
    for path in ("/metrics", "/metrics.csv"):
        page = env.get(path)[1]
        assert "guest_two" not in page and "кедр" not in page and _absent(str(GUEST), page)
    assert whos == {line.split(",")[0] for line in env.get("/metrics.csv")[1].splitlines()[1:]}


# --- настройки и общий стоп ----------------------------------------------------------------------------------

def test_settings_need_confirm(env):
    before = env.dump()
    assert admin._T["NOT_CONFIRMED"] in env.post("/settings", {"guest": "30", "pool": "150"})[1]
    assert env.dump() == before
    assert admin._T["OUT_OF_RANGE"] in env.post("/settings", {"guest": "500", "pool": "150", "confirm": "yes"})[1]
    assert env.dump() == before
    saved = admin._T["SAVED"].format(guest=30.0, pool=150.5)
    assert saved in env.post("/settings", {"guest": "30", "pool": "150,5", "confirm": "yes"})[1]
    assert limits_mod.guest_month(env.control) == 30.0 and limits_mod.pool_month(env.control) == 150.5
    assert env.limits.allowance(GUEST) == 30.0  # тот же процесс, без рестарта


def test_no_owner_cap(env):
    """LOG-40: потолка владельца нет — в настройках только лимиты гостей, у ящика админа тот же лимит гостя."""
    _, html, _ = env.get("/settings")
    assert 'name="cap"' not in html and 'name="owner' not in html
    env.post("/settings", {"guest": "20", "pool": "100", "confirm": "yes", "cap": "99"})
    assert isinstance(env.b.owner.budget, limits_mod.GuestBudget) and env.control.get_setting("cap") is None


def test_stop_needs_confirm(env):
    env.control.set_stop(True)
    ready_guest(env.control, 333)  # готов, но ящика нет: стоп
    before = env.dump()
    unchanged = admin._T["STOP_UNCHANGED"]
    assert unchanged in env.post("/stop", {"action": "off", "confirm": "x"})[1]
    assert unchanged in env.post("/stop", {"action": "off"})[1]
    assert env.dump() == before and env.control.stopped() and env.tg.menu == []
    html = env.post("/stop", {"action": "off", "confirm": f" {admin.STOP_OFF_WORD.capitalize()} "})[1]
    assert admin._T["STOP_OFF_DONE"].format(opened=1, menus=3) in html  # LOG-40: админ-гость 111 — как все
    assert not env.control.stopped() and env.registry.route(333) is not None
    assert {m["chat_id"] for m in env.tg.menu} == {OWNER, GUEST, 333} and env.tg.sent == []
    assert unchanged in env.post("/stop", {"action": "on", "confirm": admin.STOP_OFF_WORD})[1]
    assert admin._T["STOP_ON_DONE"] in env.post("/stop", {"action": "on", "confirm": admin.STOP_ON_WORD})[1]
    assert env.control.stopped() and env.registry.route(333) is None


# --- расход ------------------------------------------------------------------------------------------------------

def test_spend_k_min(env):
    for uid in (GUEST, 333):
        ready_guest(env.control, uid)
        env.limits.add(uid, 1.5)
    _, html, _ = env.get("/spend")
    assert reports.FEW in html and "$" not in html
    ready_guest(env.control, 444)
    env.limits.add(444, 2.0)
    _, html, _ = env.get("/spend")
    assert admin._T["SPEND_SUM"].format(spent=5.0, cap=100.0, k=3) in html and "1.50" not in html and "2.00" not in html


def test_spend_no_owner_section(env):
    """LOG-40: раздела «Владелец» в расходе нет; траты админа-гостя — в общем лимите, суммы на человека не видны."""
    for uid in (GUEST, 333, 444):
        ready_guest(env.control, uid)
        env.limits.add(uid, 1.0)
    env.limits.add(OWNER, 12.34)
    for path in PAGES:
        assert "12.34" not in env.get(path)[1], path


# --- здоровье, лента, метрики ----------------------------------------------------------------------------------

def test_health_view(env):
    status, html, _ = env.get("/health-view")
    assert status == 200 and admin._T["HEALTH_GUESTS"].format(boxes=2, queue=0) in html and "outbox" in html
    assert admin._T["LOOPS_H"] in html and admin._T["KEEPER_H"] in html and admin._T["KEEPER_OFF"] in html


def test_feed_no_telegram(env):
    env.control.apply(333, lambda taken: "кедр")
    env.control.limit_row(GUEST, env.limits.month())
    env.control.limit_word(GUEST, lambda taken: "дуб")
    env.control.limit_ask(GUEST, 0)
    _, html, _ = env.get("/")
    assert admin._T["FEED_APPS"].format(n=1) + ": кедр" in html and admin._T["FEED_ASKS"].format(n=1) + ": дуб" in html
    assert env.tg.sent == []


def test_csv_download(env):
    _, text, h = env.get("/metrics.csv")
    assert text == admin._T["CSV_NONE"].format(few=reports.FEW) and h["Content-Type"].startswith("text/plain")
    for uid in (GUEST, 333, 444):
        env.metrics.track(uid, "invited")
    status, text, h = env.get("/metrics.csv")
    assert status == 200 and h["Content-Type"].startswith("text/csv") and "attachment" in h["Content-Disposition"]
    assert text.splitlines()[0] == "who,seq,week,hour_bucket,kind,props" and len(text.splitlines()) == 4
    assert "<svg" in env.get("/metrics")[1]


# --- рассылка ---------------------------------------------------------------------------------------------------

def _preview(env, text="Привет, это тест", target="all", names=""):
    html = env.post("/broadcast/preview", {"text": text, "target": target, "names": names})[1]
    token = html.split('name="token" value="')[1].split('"')[0] if 'name="token"' in html else None
    return html, token


def test_broadcast_requires_preview(env):
    html = env.post("/broadcast/send", {"token": "x" * 22, "text": "Привет"})[1]
    assert admin.STALE_BROADCAST in html and env.tg.sent == []
    assert env.control.broadcasts() == []


def test_broadcast_all_once(env):
    ready_guest(env.control, 333)
    env.control.admit_guest(444, "apply")  # не прошёл онбординг — не адресат
    html, token = _preview(env)
    done = admin._T["BROADCAST_DONE"].format(sent=3, blocked=0, failed=0)
    assert _count(3) in html and env.tg.sent == []
    assert done in env.post("/broadcast/send", {"token": token, "text": "Привет, это тест"})[1]
    assert {m["chat_id"] for m in env.tg.sent} == {OWNER, GUEST, 333}  # LOG-40: админ-гость — адресат, как все
    assert env.tg.to(444) == []
    # двойной клик «Отправить»: второй раз не шлёт и показывает итог первой отправки, а не «ничего не отправлено»
    assert done in env.post("/broadcast/send", {"token": token, "text": "Привет, это тест"})[1]
    assert len(env.tg.sent) == 3 and len(env.control.broadcasts()) == 1  # токен одноразовый


def test_broadcast_token_bound_to_text(env):
    html, token = _preview(env, text="Первый текст")
    assert admin.STALE_BROADCAST in env.post("/broadcast/send", {"token": token, "text": "Другой текст"})[1]
    assert env.tg.sent == []
    _, token = _preview(env, text="Первый текст")
    env.clock.advance(admin.BROADCAST_TTL + 1)
    assert admin.STALE_BROADCAST in env.post("/broadcast/send", {"token": token, "text": "Первый текст"})[1]
    assert env.tg.sent == []


def test_broadcast_targets(env):
    env.control.allow_add("guest_two")
    env.control.allow_bind("guest_two", GUEST)
    env.control.apply(333, lambda taken: "кедр")
    ready_guest(env.control, 333)
    env.control.apply(444, lambda taken: "дуб")  # заявка есть, онбординга нет — не адресат
    html, token = _preview(env, target="list", names="@guest_two, Кедр дуб nobody guest_two")
    assert _count(2) in html and "дуб" in html and "nobody" in html
    env.post("/broadcast/send", {"token": token, "text": "Привет, это тест"})
    assert sorted(m["chat_id"] for m in env.tg.sent) == [GUEST, 333]
    html, token = _preview(env, target="list", names="owner_nick")
    assert _count(0) in html and token is None  # ника из allow у админа нет: по нику не адресат


def test_broadcast_journal_no_text_and_403(env):
    ready_guest(env.control, 333)
    env.tg.blocked.add(333)
    _, token = _preview(env, text="Секретный текст рассылки")
    html = env.post("/broadcast/send", {"token": token, "text": "Секретный текст рассылки"})[1]
    assert admin._T["BROADCAST_DONE"].format(sent=2, blocked=1, failed=0) in html  # LOG-40: с админом-гостем
    (row,) = env.control.broadcasts()
    assert (row["target"], row["recipients"], row["sent"], row["blocked"], row["failed"]) == ("all", 3, 2, 1, 0)
    dump = "\n".join(env.dump())
    assert "Секретный текст" not in dump


def test_broadcast_too_long(env):
    html, token = _preview(env, text="я" * (admin.BROADCAST_MAX + 1))
    assert token is None and admin._T["BROADCAST_BAD_TEXT"].format(max=admin.BROADCAST_MAX) in html


# --- журнал --------------------------------------------------------------------------------------------------

def test_log_no_secrets(env, caplog):
    env.control.allow_add("guest_two")
    env.control.allow_bind("guest_two", GUEST)
    env.control.apply(333, lambda taken: "кедр")
    with caplog.at_level(logging.INFO):
        env.post("/login", json_body=signed(OWNER), auth=False)
        env.post("/login", json_body=signed(GUEST), auth=False)
        for path in PAGES:
            env.get(path)
        env.post("/access/approve", {"arg": "кедр"})
        env.post("/people/extend", _extend_form(env))
        _, token = _preview(env, text="Секретный текст")
        env.post("/broadcast/send", {"token": token, "text": "Секретный текст"})
    # журнал тестового сервера aiohttp (размер ответа вроде «3336») не считается: в проде у админки `access_log` выключен
    logs = "\n".join(r.getMessage() for r in caplog.records if r.name != "aiohttp.access")
    assert "admin: GET /people 200" in logs and "admin: login ok" in logs and "admin: login not_admin" in logs
    for secret in ("hash", str(OWNER), str(GUEST), "333", "guest_two", "кедр", "Секретный", "owner_nick", "TEST-TOKEN"):
        assert secret not in logs, secret


# --- LOG-26 этап 10: кто ждёт удаления ---------------------------------------------------------------------------

def test_people_shows_erase_due_no_buttons(env):
    """«Удаление: до <дата>» у того, кто попросил удалить данные; ни кнопок, ни маршрутов ускорить или отменить."""
    from logbot import erase

    env.control.allow_add("guest_two")
    env.control.allow_bind("guest_two", GUEST)
    env.control.apply(333, lambda taken: "кедр")
    due = env.control.erase_request(GUEST)
    _, html, _ = env.get("/people")
    head = admin._T["PEOPLE_HEAD"][-2]
    assert f"<th>{head}</th>" in html
    assert admin._T["ERASE_DUE"].format(date=erase.day_text(due, env.admin.shared.cfg.tz)) in html
    row = html[html.index("@guest_two"):html.index("кедр")]
    assert "<form" not in row and "erase" not in html.lower()
    routes = {r.resource.canonical for r in env.admin.app().router.routes() if r.resource is not None}
    assert not any("erase" in r or "delete" in r or "forget" in r for r in routes)
    for path in ("/people/erase", "/people/forget", "/erase"):
        assert env.post(path, data={"who": "@guest_two"})[0] in (403, 404, 405)
    assert env.control.erase_due(GUEST) == due


# --- LOG-26 этап 12: запрос отзыва --------------------------------------------------------------------------------

def _fb_preview(env, text="Как вам vetka?", target="all", names=""):
    html = env.post("/feedback/preview", {"text": text, "target": target, "names": names})[1]
    token = html.split('name="token" value="')[1].split('"')[0] if 'name="token"' in html else None
    return html, token


def _fb_done(rid, sent, blocked=0, failed=0):
    return admin._T["FEEDBACK_DONE"].format(n=rid, sent=sent, blocked=blocked, failed=failed)


def test_feedback_page_and_nav(env):
    status, html, _ = env.get("/feedback")
    assert status == 200 and '<a href="/feedback">' in html and admin._T["FEEDBACK_NONE"] in html
    assert '<a href="/feedback">' in env.get("/")[1]


def test_feedback_confirm_once(env):
    from logbot import feedback

    ready_guest(env.control, 333)
    ready_guest(env.control, 444)
    html, token = _fb_preview(env)
    assert _count(4) in html and env.tg.sent == [] and env.control.feedback_list() == []
    assert escape_q(feedback.question_text("Как вам vetka?")) in html
    assert admin._T["FEEDBACK_FEW_WARN"] not in html
    out = env.post("/feedback/send", {"token": token, "text": "Как вам vetka?"})[1]
    # LOG-40: админ-гость 111 получает вопрос, как все
    assert _fb_done(1, 4) in out and {m["chat_id"] for m in env.tg.sent} == {OWNER, GUEST, 333, 444}
    # двойной клик: второй раз вопрос не задаётся, итог первого
    assert _fb_done(1, 4) in env.post("/feedback/send", {"token": token, "text": "Как вам vetka?"})[1]
    assert len(env.tg.sent) == 4 and len(env.control.feedback_list()) == 1


def escape_q(text: str) -> str:
    from html import escape

    return escape(text)


def test_feedback_only_selected_ready_guests(env):
    env.control.allow_add("guest_two")
    env.control.allow_bind("guest_two", GUEST)
    env.control.apply(333, lambda taken: "кедр")
    ready_guest(env.control, 333)
    env.control.apply(444, lambda taken: "дуб")  # без онбординга — не адресат
    ready_guest(env.control, 555)  # готов, но не выбран
    html, token = _fb_preview(env, target="list", names="@guest_two кедр дуб owner_nick")
    assert _count(2) in html and "дуб" in html
    env.post("/feedback/send", {"token": token, "text": "Как вам vetka?"})
    assert sorted(m["chat_id"] for m in env.tg.sent) == [GUEST, 333]
    assert env.tg.to(OWNER) == [] and env.tg.to(444) == [] and env.tg.to(555) == []


def test_feedback_warns_under_three(env):
    html, _ = _fb_preview(env)  # админ-гость 111 и гость 222
    assert _count(2) in html and admin._T["FEEDBACK_FEW_WARN"] in html
    ready_guest(env.control, 333)
    html, _ = _fb_preview(env)
    assert _count(3) in html and admin._T["FEEDBACK_FEW_WARN"] not in html


def test_feedback_threshold_is_k_min(env, monkeypatch):
    monkeypatch.setattr(reports, "K_MIN", 2)
    assert admin._T["FEEDBACK_FEW_WARN"] not in _fb_preview(env)[0]  # два адресата при K_MIN=2 — без предупреждения
    monkeypatch.setattr(reports, "K_MIN", 3)
    assert admin._T["FEEDBACK_FEW_WARN"] in _fb_preview(env)[0]


def test_feedback_list_warns_when_few_delivered(env):
    _, token = _fb_preview(env)
    env.post("/feedback/send", {"token": token, "text": "Как вам vetka?"})
    html = env.get("/feedback")[1]
    assert admin._T["FEEDBACK_FEW_WARN"] in html


def test_feedback_refused_when_stopped(env):
    env.control.set_stop(True)
    html, token = _fb_preview(env)
    assert admin._T["FEEDBACK_STOPPED"] in html and token is None
    env.control.set_stop(False)
    _, token = _fb_preview(env)
    env.control.set_stop(True)  # стоп включили между предпросмотром и отправкой
    html = env.post("/feedback/send", {"token": token, "text": "Как вам vetka?"})[1]
    assert admin._T["FEEDBACK_STOPPED"] in html and env.tg.sent == [] and env.control.feedback_list() == []


def test_broadcast_token_not_valid_for_feedback(env):
    _, token = _preview(env, text="Один текст")
    html = env.post("/feedback/send", {"token": token, "text": "Один текст"})[1]
    assert admin.STALE_BROADCAST in html and env.tg.sent == [] and env.control.feedback_list() == []
    _, token = _fb_preview(env, text="Один текст")
    html = env.post("/broadcast/send", {"token": token, "text": "Один текст"})[1]
    assert admin.STALE_BROADCAST in html and env.tg.sent == [] and env.control.broadcasts() == []


def test_feedback_bad_text(env):
    from logbot import feedback

    html, token = _fb_preview(env, text="я" * (feedback.QUESTION_MAX + 1))
    assert token is None and admin._T["FEEDBACK_BAD_TEXT"].format(max=feedback.QUESTION_MAX) in html


def test_feedback_page_no_nick_no_id(env):
    env.control.allow_add("guest_two")
    env.control.allow_bind("guest_two", GUEST)
    ready_guest(env.control, 333)
    ready_guest(env.control, 444)
    _, token = _fb_preview(env)
    env.post("/feedback/send", {"token": token, "text": "Как вам vetka?"})
    for uid, text in ((GUEST, "Ответ первого"), (333, "Ответ второго")):
        env.control.feedback_answer(1, uid, text, "2026-12-13")
    html = env.get("/feedback")[1]
    assert "Ответ первого" in html and "Ответ второго" in html
    assert admin._T["FEEDBACK_ANSWER"].format(i=1, date="13 декабря") in html
    for secret in (str(GUEST), "333", "444", "guest_two", "owner_nick", "2026-12-13"):
        assert _absent(secret, html), secret
    assert admin._T["FEEDBACK_COUNTS"].format(recipients=4, sent=4, answered=2, declined=0) in html


def test_admin_feedback_delete(env):
    _, token = _fb_preview(env)
    env.post("/feedback/send", {"token": token, "text": "Как вам vetka?"})
    env.control.feedback_answer(1, GUEST, "Секретный ответ", "2026-12-13")
    html = env.post("/feedback/remove", {"id": "1"})[1]
    assert admin._T["FEEDBACK_REMOVED"].format(n=1) in html and "Секретный ответ" not in html
    assert env.control.feedback_list() == [] and "Секретный ответ" not in "\n".join(env.dump())
    assert admin._T["FEEDBACK_REMOVE_MISSING"] in env.post("/feedback/remove", {"id": "1"})[1]
    assert admin._T["FEEDBACK_REMOVE_MISSING"] in env.post("/feedback/remove", {"id": "x"})[1]
    assert env.get("/feedback/remove")[0] == 405  # только POST


def test_feedback_log_no_text(env, caplog):
    with caplog.at_level(logging.INFO):
        _, token = _fb_preview(env, text="Секретный вопрос")
        env.post("/feedback/send", {"token": token, "text": "Секретный вопрос"})
    logs = "\n".join(r.getMessage() for r in caplog.records if r.name != "aiohttp.access")
    assert "admin: feedback sent=2" in logs and "Секретный" not in logs and str(GUEST) not in logs


# --- LOG-38: несколько админов, журнал действий, передача близким ------------------------------------------------

def _journal(env) -> list[tuple[str, str, str]]:
    return [(r["actor"], r["action"], r["obj"]) for r in reversed(env.admin.journal.rows())]


def test_login_second_admin(env):
    """Вход — любой действующий админ; не админ — 403 и `login_denied` без id."""
    assert env.post("/login", json_body=signed(GUEST), auth=False)[0] == 403
    assert env.control.admin_add(GUEST, "second@example.org", 1) == 2
    status, _, headers = env.post("/login", json_body=signed(GUEST), auth=False)
    assert status == 200
    value = headers["Set-Cookie"].split(";")[0].split("=", 1)[1]
    assert str(GUEST) not in admin._unb64(value.split(".")[0]).decode()
    assert env.get("/", auth=value)[0] == 200
    log = _journal(env)
    assert ("vetka", "login_denied", "") in log and ("admin:2", "login", "") in log
    assert all(str(GUEST) not in "".join(r) for r in log)


def test_removed_admin_loses_session(env):
    env.control.admin_add(GUEST, None, 1)
    second = env.cookie(GUEST)
    assert env.get("/", auth=second)[0] == 200
    html = env.post("/admins/remove", {"id": "2"})[1]
    assert admin._T["ADMINS_REMOVED"].format(n=2) in html
    assert env.get("/", auth=second)[0] == 302
    assert env.post("/admins/email", {"id": "1", "email": "a@b.cd"}, auth=second)[0] == 403
    assert ("admin:1", "admin_remove", "admin:2") in _journal(env)


def test_last_admin_cannot_be_removed(env):
    html = env.post("/admins/remove", {"id": "1"})[1]
    assert admin._T["ADMINS_LAST"] in html
    assert env.control.admin_get(1)["removed_at"] is None and env.get("/")[0] == 200
    assert not any(a == "admin_remove" for _, a, _ in _journal(env))


def test_admins_add_and_email_validation(env):
    assert admin._T["ADMINS_BAD_TG"] in env.post("/admins/add", {"tg_id": "abc"})[1]
    assert admin._T["ADMINS_BAD_EMAIL"] in env.post("/admins/add", {"tg_id": "333", "email": "nope"})[1]
    assert admin._T["ADMINS_ADDED"].format(n=2) in env.post("/admins/add", {"tg_id": "333", "email": " X@Y.org "})[1]
    assert admin._T["ADMINS_EXISTS"] in env.post("/admins/add", {"tg_id": "333"})[1]
    row = env.control.admin_get(2)
    assert row["tg_id"] == 333 and row["email"] == "x@y.org" and row["added_by"] == 1
    assert admin._T["ADMINS_EMAIL_DONE"].format(n=1) in env.post("/admins/email", {"id": "1", "email": "o@x.org"})[1]
    assert env.control.admin_get(1)["email"] == "o@x.org"
    assert ("admin:1", "admin_add", "admin:2") in _journal(env) and ("admin:1", "admin_email", "admin:1") in _journal(env)


def test_every_change_post_is_journaled(env):
    env.control.allow_add("guest_two")
    env.control.allow_bind("guest_two", GUEST)
    ready_guest(env.control, GUEST)
    env.control.apply(333, lambda taken: "кедр")
    env.post("/access/invite", {"arg": "@new_nick"})
    env.post("/access/uninvite", {"arg": "@new_nick"})
    env.post("/access/approve", {"arg": "кедр"})
    env.post("/access/decline", {"arg": "кедр"})
    env.post("/people/extend", _extend_form(env))
    env.post("/settings", {"guest": "21", "pool": "100", "confirm": "yes"})
    env.post("/stop", {"action": "on", "confirm": admin.STOP_ON_WORD})
    env.post("/stop", {"action": "off", "confirm": admin.STOP_OFF_WORD})
    _, token = _preview(env)
    env.post("/broadcast/send", {"token": token, "text": "Привет, это тест"})
    html = env.post("/feedback/preview", {"text": "Как вам?", "target": "all"})[1]
    fb = html.split('name="token" value="')[1].split('"')[0]
    env.post("/feedback/send", {"token": fb, "text": "Как вам?"})
    rid = env.control.feedback_list()[0]["id"]
    env.post("/feedback/remove", {"id": str(rid)})
    env.post("/logout")
    actions = [a for _, a, _ in _journal(env)]
    for action in ("invite", "uninvite", "approve", "decline", "extend", "settings", "stop_on", "stop_off",
                   "broadcast", "feedback_send", "feedback_remove", "logout"):
        assert action in actions, action
    assert env.admin.journal.verify()[0]
    assert all(actor == "admin:1" for actor, _, _ in _journal(env))


def test_view_journaled_once_per_section(env):
    cookie = env.cookie()
    for _ in range(3):
        env.get("/people", auth=cookie)
    env.get("/spend", auth=cookie)
    views = [(a, o) for _, a, o in _journal(env) if a == "view"]
    assert views == [("view", "people"), ("view", "spend")]
    env.get("/people")  # другая сессия — своя запись
    env.clock.advance(admin.VIEW_EVERY + 1)
    env.get("/people", auth=cookie)
    assert [o for _, a, o in _journal(env) if a == "view"].count("people") == 3


def test_journal_page_and_verify(env):
    env.post("/access/invite", {"arg": "@new_nick"})
    html = env.get("/journal")[1]
    assert admin._T["AUDIT_TITLE"] in html and "invite" in html and "/journal?verify=1" in html
    html = env.get("/journal?verify=1")[1]
    n, h = env.admin.journal.head()
    assert admin._T["AUDIT_OK"].format(n=n - 1, hash=env.admin.journal.rows()[1]["hash"][:12]) in html
    assert _journal(env)[-1] == ("admin:1", "journal_verify", "")
    assert env.post("/journal", {})[0] in (404, 405)


def test_heirs_page_read_only_no_diary(env, box_factory=None):
    """`/heirs`: дело, псевдоним, адреса и статусы; POST-маршрутов нет, ника, uid и записей нет."""
    env.control.allow_add("guest_two")
    env.control.allow_bind("guest_two", GUEST)
    ready_guest(env.control, GUEST)
    env.control.heirs_propose(GUEST, ["near@example.org"], None)
    pid = env.control.heirs_pending(GUEST)["id"]
    env.control.heirs_apply(GUEST, pid)
    case = env.control.heirs_case_for(GUEST, 120 * 86400 * 1000)
    env.control.heirs_case_state(case["id"], "need_switch")

    class FakeQueue:
        configured = False

    from logbot import heirs as heirs_mod
    env.admin.notify = heirs_mod.Notify(env.control, None, FakeQueue(), env.admin.journal, b"k" * 32)
    status, html, _ = env.get("/heirs")
    assert status == 200 and "near@example.org" in html
    assert env.admin.notify.alias(GUEST) in html and admin._T["HEIRS_STATE"]["need_switch"] in html
    assert admin._T["MAIL_NOT_CONFIGURED"] in html
    for secret in ("guest_two", str(GUEST)):
        assert _absent(secret, html), secret
    assert env.post("/heirs", {})[0] in (404, 405)
    assert not any(r.resource.canonical.startswith("/heirs") and r.method == "POST"
                   for r in env.admin.app().router.routes())


def test_heirs_page_hides_emails_before_warning(env):
    """Дело заводится на каждом сигнале: пока предупреждение не ушло и передачи не было, адресов в `/heirs` нет;
    после предупреждения — есть."""
    ready_guest(env.control, GUEST)
    env.control.heirs_apply(GUEST, env.control.heirs_propose(GUEST, ["near@example.org"], None))
    case = env.control.heirs_case_for(GUEST, 120 * 86400 * 1000)
    assert case["warned_at"] is None and case["state"] == "quiet"
    status, html, _ = env.get("/heirs")
    assert status == 200 and "near@example.org" not in html and str(case["id"]) in html
    env.control.conn.execute("UPDATE heirs_case SET state='warned', warned_at=? WHERE id=?",
                             (env.clock(), case["id"]))
    assert "near@example.org" in env.get("/heirs")[1]


def test_feed_shows_notices_and_no_email_banner(env):
    html = env.get("/")[1]
    assert admin._T["ADMIN_NO_EMAIL"] in html and admin._T["FEED_NOTICES_NONE"] in html
    env.control.notice_add("due", "Дело 3: срок вышел", uid=GUEST, case_id=3)
    env.control.admin_set_email(1, "owner@example.org")
    html = env.get("/")[1]
    assert "Дело 3: срок вышел" in html and admin._T["ADMIN_NO_EMAIL"] not in html
    assert _absent(str(GUEST), html)


def test_admin_without_people_row_approves_own_application_then_guest_path(env):
    """LOG-40: OWNER_* дают только роль админа. Админ без строки `people` входит в админку и одобряет СВОЮ заявку по
    слову; дальше у него путь гостя: экран согласия, без онбординга ящика нет, Диск — только после онбординга, лимит
    гостя, а не $15."""
    from logbot import gdrive

    new = env.control.admin_add(555, None, None)
    assert new is not None and env.control.person(555) is None
    assert env.get("/access", auth=env.cookie(555))[0] == 200  # вход без допуска как пользователь
    env.control.apply(555, lambda taken: "ясень")
    status, html, _ = env.post("/access/approve", {"arg": "ясень"}, auth=env.cookie(555))
    assert status == 200 and texts.APPROVED.format(word="ясень") in html
    assert env.control.application(555).status == "approved" and env.control.profile(555).step == "consent"
    sent = env.tg.to(555)
    assert len(sent) == 2 and sent[-1]["text"] == access.T_CONSENT  # приветствие и согласие, как у гостя
    assert env.registry.admit(555) is None and env.control.person(555) is None  # без согласия ящика нет
    connect = gdrive.Connect(env.b.cfg, None, env.control, None)
    assert not connect._allowed(555)  # Диск — только после согласия и онбординга
    env.control.accept_consent(555)
    env.control.advance(555, "country", "done", country="cy", name="Админ", gender="n", tz="Asia/Nicosia")
    assert connect._allowed(555)
    box = env.registry.admit(555)
    assert box is not None and box.role == "guest" and box.cfg.persona.guest
    assert isinstance(box.budget, limits_mod.GuestBudget) and box.limit is not None
    assert box.budget.uid == 555 and env.limits.allowance(555) == 20.0  # лимит гостя, а не потолок $15
