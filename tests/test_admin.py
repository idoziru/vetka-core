"""LOG-26 этап 8: веб-админка — вход только владельца, сессия, CSRF и Origin, изменения только POST, разделы,
те же действия, что команды бота, общий стоп со словом подтверждения, расход без сумм на человека, метрики и CSV,
рассылка в два шага, журнал без id и текстов, в основном приложении маршрутов админки нет.

LOG-50: «Промокоды» — создание, «Сгенерировать», ссылка только у латиницы, правка и вкл/выкл только для новых
применений, «Снять у всех» в два шага, расход за месяц, журнал с объектом `promo:<код>` без заметки.

LOG-26 этап 11: тесты ядра на заглушках поведения — тексты страниц берутся из `admin._T` (`behavior/admin.json`),
формулировки проверяет закрытый `tests/test_admin_texts.py`, байт в байт — `tests/test_behavior_regression.py`."""

import asyncio
import dataclasses
import hashlib
import hmac
import json
import logging
import re
import time
from datetime import datetime
from html import escape
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import pytest
from aiohttp.test_utils import TestClient, TestServer

from logbot import access, admin, adminui, dashboard, limits as limits_mod, oidc, reports, texts
from logbot.access import Desk, Gate
from logbot.metrics import Metrics
from logbot.telegram import Addressed
from logbot.web import make_app
from fakes import Boxes, Clock, ready_guest, run
from oidcfake import AUTH_URL, CLIENT_ID, CLIENT_SECRET, JWKS_URL, TOKEN_URL, FakeOidc, query

TOKEN = "123456:TEST-TOKEN"
KEY = b"admin-key-" * 4
NOW = 1_765_000_000.0
OWNER, GUEST = 111, 222
OWNER_EMAIL, GUEST_EMAIL = "owner@example.org", "guest@example.org"
MENU = "https://log.test/app?a=vy"


def signed(uid: int, auth_date: float = NOW, token: str = TOKEN) -> dict:
    """Поля прежнего Telegram Login Widget — LOG-41: вход через Telegram убран, такие поля больше ничего не дают."""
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
        self.control.admins_seed(OWNER, OWNER_EMAIL)  # LOG-38: админ №1 — владелец, как засев в `main.run`
        # LOG-41: вход через подставной Google (`oidcfake`): сети нет, ключ RSA — свой
        self.google = FakeOidc(self.clock)
        gcfg = dataclasses.replace(cfg, google_client_id=CLIENT_ID, google_client_secret=CLIENT_SECRET,
                                   admin_host="admin.test", google_auth_url=AUTH_URL, google_token_url=TOKEN_URL,
                                   google_jwks_url=JWKS_URL)
        self.login = oidc.GoogleLogin(gcfg, self.google.fetch, self.clock)
        self.admin = admin.Admin(self.registry, "admin.test", KEY, self.login, clock=self.clock, pause=0)
        self.client: TestClient | None = None

    def close(self):
        self.b.close()

    # --- HTTP ---------------------------------------------------------------------------------------------
    def cookie(self, uid: int = OWNER) -> str:
        """Сессия админа с Telegram id `uid` (метка — его почта); не админ — подписанная, но под номером, которого нет."""
        row = self.control.admin_by_tg(uid)
        return self.admin.session.issue(row["id"], row["email"]) if row else self.admin.session.issue(999, "x@x.org")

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

    def start_login(self) -> tuple[dict, str]:
        """«Войти через Google» → (параметры экрана Google, значение cookie входа)."""
        status, _, h = self.get("/login/google", auth=False)
        assert status == 302, status
        assert h["Location"].startswith(AUTH_URL + "?")
        return query(h["Location"]), h["Set-Cookie"].split(";")[0].split("=", 1)[1]

    def callback(self, params: dict, oidc_cookie: str | None):
        headers = {"Cookie": f"{admin.OIDC_COOKIE}={oidc_cookie}"} if oidc_cookie else {}
        return self.get("/login/google/callback?" + urlencode(params), auth=False, headers=headers)

    def google_login(self, email: str = OWNER_EMAIL, **over):
        """Полный вход: экран Google с почтой `email` (`over` — подмена полей id_token) → ответ callback."""
        auth, value = self.start_login()
        code = self.google.issue(auth, email, **over)
        return self.callback({"state": auth["state"], "code": code}, value)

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


PAGES = ("/", "/people", "/access", "/promo", "/links", "/settings", "/spend", "/money", "/health-view", "/metrics", "/metrics.csv",
         "/metrics-summary.csv", "/broadcast", "/feedback", "/heirs", "/admins", "/journal")


# --- сеть: админки нет в основном приложении --------------------------------------------------------------------

def test_main_app_has_no_admin_routes():
    async def go():
        client = TestClient(TestServer(make_app(lambda: {"ok": True})))
        await client.start_server()
        try:
            out = []
            for path in ("/login", "/login/google", "/login/google/callback", "/people", "/settings", "/broadcast",
                         "/metrics.csv", "/health-view"):
                out.append((await client.get(path)).status)
            for path in ("/login", "/stop", "/broadcast/send", "/access/approve"):
                out.append((await client.post(path, data={})).status)
            return out
        finally:
            await client.close()

    assert set(run(go())) == {404}


# --- вход через Google (LOG-41) ----------------------------------------------------------------------------------

def _cookies(headers) -> dict[str, str]:
    """Все Set-Cookie ответа: имя → строка целиком."""
    return {c.split("=", 1)[0]: c for c in headers.getall("Set-Cookie", [])}


def _value(set_cookie: str) -> str:
    return set_cookie.split(";")[0].split("=", 1)[1]


def _denied(env) -> list[str]:
    return [o for _, a, o in _journal(env) if a == "login_denied"]


def test_login_page_google_only(env):
    status, html, headers = env.get("/login", auth=False)
    assert status == 200 and 'href="/login/google"' in html and admin._T["LOGIN_BUTTON"] in html
    assert "telegram" not in html.lower() and "TEST-TOKEN" not in html
    csp = headers["Content-Security-Policy"]
    assert "telegram" not in csp and "frame-src 'none'" in csp
    nonce = csp.split("'nonce-")[1].split("'")[0]
    assert html.count(f'nonce="{nonce}"') == 2  # два файла стилей; скриптов без входа нет
    assert "<script" not in html


def test_login_start_sets_lax_cookie_state_nonce_pkce(env):
    status, _, h = env.get("/login/google", auth=False)
    assert status == 302
    auth = query(h["Location"])
    assert auth["client_id"] == CLIENT_ID and auth["scope"] == "openid email" and auth["response_type"] == "code"
    assert auth["redirect_uri"] == "https://admin.test/login/google/callback"
    assert auth["code_challenge_method"] == "S256" and len(auth["code_challenge"]) == 43
    assert len(auth["state"]) >= 32 and len(auth["nonce"]) >= 32 and auth["state"] != auth["nonce"]
    cookie = h["Set-Cookie"]
    assert cookie.startswith(admin.OIDC_COOKIE + "=") and "SameSite=Lax" in cookie and "Secure" in cookie
    assert "HttpOnly" in cookie and "Path=/" in cookie and f"Max-Age={admin.OIDC_TTL}" in cookie
    assert "Domain" not in cookie
    assert CLIENT_SECRET not in h["Location"] and env.google.token_calls == []


def test_login_success_sets_strict_session(env):
    status, html, h = env.google_login()
    assert status == 200
    cookies = _cookies(h)
    session = cookies[admin.COOKIE]
    assert "Secure" in session and "HttpOnly" in session and "SameSite=Strict" in session and "Path=/" in session
    assert f"Max-Age={admin.SESSION_TTL}" in session and "Domain" not in session
    assert "Max-Age=0" in cookies[admin.OIDC_COOKIE]  # cookie входа стёрта
    # не 302: переход на `/` — со своей страницы, тогда Strict-cookie сессии уходит и на первом запросе
    assert '<meta http-equiv="refresh" content="0;url=/">' in html and 'href="/"' in html
    value = _value(session)
    body = admin._unb64(value.split(".")[0]).decode()
    assert OWNER_EMAIL not in body and str(OWNER) not in body  # ни почты, ни id в cookie
    assert env.get("/", auth=value)[0] == 200
    assert ("admin:1", "login", "") in _journal(env)
    call = env.google.token_calls[0]
    assert call["client_secret"] == CLIENT_SECRET and call["code_verifier"]  # PKCE и секрет — в обмене кода


def test_login_email_case_insensitive(env):
    assert env.google_login(email="Owner@Example.ORG")[0] == 200


def test_login_second_admin(env):
    """Вход — любой действующий админ; не админ — 403 и `login_denied not_admin` без почты."""
    status, _, h = env.google_login(email=GUEST_EMAIL)
    assert status == 403 and admin.COOKIE not in _cookies(h)
    assert env.control.admin_add(GUEST, GUEST_EMAIL, 1) == 2
    status, _, h = env.google_login(email=GUEST_EMAIL)
    assert status == 200
    value = _value(_cookies(h)[admin.COOKIE])
    assert env.get("/", auth=value)[0] == 200
    log = _journal(env)
    assert ("vetka", "login_denied", "not_admin") in log and ("admin:2", "login", "") in log
    assert all(GUEST_EMAIL not in "".join(r) and str(GUEST) not in "".join(r) for r in log)


@pytest.mark.parametrize("over, reason", [
    ({"aud": "other-client.apps.example"}, "aud"),
    ({"aud": [CLIENT_ID, "other"], "azp": "other"}, "aud"),
    ({"iss": "https://evil.example"}, "iss"),
    ({"exp": int(NOW) - oidc.SKEW - 1, "iat": int(NOW) - 4000}, "expired"),
    ({"iat": int(NOW) + oidc.SKEW + 60}, "expired"),
    ({"email_verified": False}, "unverified"),
    ({"email_verified": ...}, "unverified"),
    ({"nonce": "not-the-nonce"}, "nonce"),
    ({"exp": ...}, "bad_token"),
])
def test_login_rejects_bad_claims(env, over, reason):
    status, html, h = env.google_login(**over)
    assert status == 403 and admin.COOKIE not in _cookies(h) and "Max-Age=0" in _cookies(h)[admin.OIDC_COOKIE]
    assert admin._T["LOGIN_DENIED"] in html and _denied(env) == [reason]


def test_login_rejects_forged_signature_and_algs(env):
    from oidcfake import new_key

    other = new_key()
    assert env.google_login(key=other)[0] == 403  # подпись чужим ключом с тем же kid
    auth, value = env.start_login()
    good = env.google.sign(env.google.claims(auth, OWNER_EMAIL))
    head, body, sig = good.split(".")
    tampered = head + "." + admin._b64(admin._unb64(body).replace(b"owner@", b"other@")) + "." + sig
    code = env.google.issue(auth, OWNER_EMAIL, token=tampered)
    assert env.callback({"state": auth["state"], "code": code}, value)[0] == 403
    for header in ({"alg": "none", "kid": env.google.kid}, {"alg": "HS256", "kid": env.google.kid}, {"alg": "RS256"},
                   {"alg": "RS256", "kid": "unknown-kid"}):
        assert env.google_login(header=header)[0] == 403, header
    auth, value = env.start_login()
    code = env.google.issue(auth, OWNER_EMAIL, token="not.a.jwt")
    assert env.callback({"state": auth["state"], "code": code}, value)[0] == 403
    assert set(_denied(env)) == {"bad_token"} and len(_denied(env)) == 7
    assert not any(a == "login" for _, a, _ in _journal(env))


def test_login_removed_admin_refused(env):
    env.control.admin_add(GUEST, GUEST_EMAIL, 1)
    assert env.google_login(email=GUEST_EMAIL)[0] == 200
    assert env.control.admin_remove(2) == "removed"
    assert env.google_login(email=GUEST_EMAIL)[0] == 403 and _denied(env) == ["not_admin"]


def test_login_state_mismatch_missing_cookie_and_replay(env):
    auth, value = env.start_login()
    code = env.google.issue(auth, OWNER_EMAIL)
    assert env.callback({"state": "x" * 43, "code": code}, value)[0] == 400  # state не тот, что в cookie
    assert env.callback({"state": auth["state"], "code": code}, None)[0] == 400  # нет cookie (другой браузер)
    forged = admin.Session(b"other-key" * 4, env.clock).pack("oidc", {"s": auth["state"], "n": auth["nonce"],
                                                                      "v": "v", "exp": int(NOW) + 60})
    assert env.callback({"state": auth["state"], "code": code}, forged)[0] == 400  # cookie не нашей подписи
    assert env.google.token_calls == []  # до Google не дошло
    status, _, h = env.callback({"state": auth["state"], "code": code}, value)
    assert status == 200
    # повтор того же ответа Google (назад в браузере, перехваченный адрес) — state уже потрачен
    code2 = env.google.issue(auth, OWNER_EMAIL)
    status, html, h = env.callback({"state": auth["state"], "code": code2}, value)
    assert status == 400 and admin.COOKIE not in _cookies(h) and admin._T["LOGIN_FAILED"] in html
    assert len(env.google.token_calls) == 1
    assert _denied(env) == ["state"] * 4


def test_login_state_cookie_expires(env):
    auth, value = env.start_login()
    code = env.google.issue(auth, OWNER_EMAIL)
    env.clock.advance(admin.OIDC_TTL + 1)
    assert env.callback({"state": auth["state"], "code": code}, value)[0] == 400 and _denied(env) == ["state"]


def test_login_cancelled_and_exchange_failure(env):
    auth, value = env.start_login()
    status, html, _ = env.callback({"state": auth["state"], "error": "access_denied"}, value)
    assert status == 400 and admin._T["LOGIN_CANCELLED"] in html
    env.google.token_status = 500
    status, html, _ = env.google_login()
    assert status == 502 and admin._T["LOGIN_FAILED"] in html
    assert _denied(env) == ["denied", "exchange"]


def test_login_not_configured(env):
    env.admin.google = None
    assert admin._T["LOGIN_NOT_CONFIGURED"] in env.get("/login", auth=False)[1]
    assert env.get("/login/google", auth=False)[0] == 503
    assert env.get("/login/google/callback?state=x&code=y", auth=False)[0] == 503


def test_login_not_blocked_by_failures(env):
    """Отказы без cookie (кто угодно шлёт `curl …/callback?state=x&code=y`) вход не запирают: 429 нет, верный вход
    проходит; журнал не растёт сверх `DENIED_LOG_MAX` строк за окно, и у отказов до cookie и после — свои пределы."""
    for _ in range(100):
        assert env.callback({"state": "x", "code": "y"}, None)[0] == 400
    for _ in range(5):
        auth, value = env.start_login()
        assert env.callback({"state": auth["state"], "error": "access_denied"}, value)[0] == 400
    assert env.google.token_calls == [] and len(_denied(env)) == admin.DENIED_LOG_MAX
    status, _, h = env.google_login()
    assert status == 200 and admin.COOKIE in _cookies(h)
    for _ in range(admin.DENIED_LOG_MAX + 10):  # отказы после проверки cookie — свой предел строк журнала
        assert env.google_login(email="stranger@example.org")[0] == 403
    assert _denied(env).count("not_admin") == admin.DENIED_LOG_MAX
    assert len(_denied(env)) == 2 * admin.DENIED_LOG_MAX
    assert env.google_login()[0] == 200
    env.clock.advance(admin.DENIED_WINDOW + 1)
    env.callback({"state": "x", "code": "y"}, None)
    assert len(_denied(env)) == 2 * admin.DENIED_LOG_MAX + 1  # новое окно — снова пишется


def test_jwks_outage_stale_keys_then_fail_closed(env):
    """Google не отдаёт ключи после срока кэша: прежние ключи действуют ещё `JWKS_STALE_MAX`, перезапрос — не чаще раза
    в минуту; дальше вход закрыт, пока Google не ответит."""
    assert env.google_login()[0] == 200 and env.google.jwks_calls == 1
    env.google.jwks_status = 503
    env.clock.advance(19000)  # срок кэша — max-age подставного Google
    assert env.google_login()[0] == 200 and env.google.jwks_calls == 2
    for _ in range(3):
        assert env.google_login()[0] == 200
    assert env.google.jwks_calls == 2  # не чаще раза в минуту
    env.clock.advance(oidc.JWKS_MIN_REFRESH)
    assert env.google_login()[0] == 200 and env.google.jwks_calls == 3
    env.clock.advance(oidc.JWKS_STALE_MAX)
    assert env.google_login()[0] == 403 and _denied(env) == ["bad_token"]
    env.google.jwks_status = 200
    env.clock.advance(oidc.JWKS_MIN_REFRESH)
    assert env.google_login()[0] == 200


def test_jwks_first_fetch_fails_closed(env):
    env.google.jwks_status = 500
    assert env.google_login()[0] == 403 and _denied(env) == ["bad_token"]


@pytest.mark.parametrize("over", [{"exp": float("nan")}, {"exp": float("inf")}, {"iat": float("nan")},
                                  {"iat": float("-inf")}, {"exp": 10 ** 400}])
def test_login_rejects_non_finite_times(env, over):
    assert env.google_login(**over)[0] == 403 and _denied(env) == ["bad_token"]


def test_login_rejects_deeply_nested_token(env):
    import json

    from oidcfake import b64

    raw = b"[" * 10000  # в пределах TOKEN_MAX после base64; разбор упирается в предел рекурсии
    with pytest.raises(RecursionError):  # без перехвата разбор упал бы этим, а не ValueError
        json.loads(raw)
    deep = b64(raw)
    for token in (deep + ".e30.c2ln", b64(b'{"alg":"RS256"}') + "." + deep + ".c2ln", b64(b"\xff\xfe") + ".e30.c2ln"):
        auth, value = env.start_login()
        code = env.google.issue(auth, OWNER_EMAIL, token=token)
        assert env.callback({"state": auth["state"], "code": code}, value)[0] == 403
    assert _denied(env) == ["bad_token"] * 3


def test_jwks_cached_and_refreshed_on_new_kid(env):
    assert env.google_login()[0] == 200 and env.google_login()[0] == 200
    assert env.google.jwks_calls == 1  # кэш
    from oidcfake import new_key

    env.clock.advance(oidc.JWKS_MIN_REFRESH)
    env.google.key, env.google.kid = new_key(), "kid-2"  # Google сменил ключ
    env.google.published["kid-2"] = env.google.key
    assert env.google_login()[0] == 200 and env.google.jwks_calls == 2
    for _ in range(3):  # неизвестный kid не обновляет JWKS чаще раза в минуту
        assert env.google_login(header={"alg": "RS256", "kid": "kid-unknown"})[0] == 403
    assert env.google.jwks_calls == 2
    env.clock.advance(oidc.JWKS_MIN_REFRESH)
    assert env.google_login(header={"alg": "RS256", "kid": "kid-unknown"})[0] == 403
    assert env.google.jwks_calls == 3


def test_session_expires_after_12_hours(env):
    value = _value(_cookies(env.google_login()[2])[admin.COOKIE])
    env.clock.advance(admin.SESSION_TTL - 1)
    assert env.get("/", auth=value)[0] == 200
    env.clock.advance(2)
    status, _, h = env.get("/", auth=value)
    assert status == 302 and h["Location"] == "/login"


def test_telegram_login_gone(env):
    """LOG-41: входа через Telegram нет — ни POST /login с подписанными полями, ни виджета, ни модуля."""
    status, _, h = env.post("/login", json_body=signed(OWNER), auth=False)
    assert status in (404, 405) and "Set-Cookie" not in h
    assert not any(r.method == "POST" and r.resource.canonical.startswith("/login")
                   for r in env.admin.app().router.routes())
    with pytest.raises(ImportError):
        __import__("logbot.loginwidget")


def test_session_flow_against_real_http_fetch():
    """`oidc.session_fetch` на настоящем aiohttp: обмен кода и JWKS — HTTP-запросы к локальному серверу."""
    import aiohttp
    from aiohttp import web as aweb

    from logbot.config import Config

    async def go():
        fake = FakeOidc(lambda: NOW)
        app = aweb.Application()

        async def token(request):
            status, body, _ = await fake.fetch("POST", TOKEN_URL, dict(await request.post()))
            return aweb.json_response(body, status=status)

        async def certs(request):
            status, body, headers = await fake.fetch("GET", JWKS_URL, None)
            return aweb.json_response(body, status=status, headers=headers)

        app.router.add_post("/token", token)
        app.router.add_get("/certs", certs)
        server = TestServer(app)
        await server.start_server()
        base = str(server.make_url("")).rstrip("/")
        try:
            async with aiohttp.ClientSession() as session:
                cfg = Config(google_client_id=CLIENT_ID, google_client_secret=CLIENT_SECRET, admin_host="admin.test",
                             google_token_url=base + "/token", google_jwks_url=base + "/certs")
                login = oidc.GoogleLogin(cfg, oidc.session_fetch(session), lambda: NOW)
                auth = query(login.auth_url("st", "nn", oidc.challenge("ver")))
                code = fake.issue(auth, OWNER_EMAIL)
                token_value = await login.exchange(code, "ver")
                return await login.verify(token_value, "nn")
        finally:
            await server.close()

    assert run(go()) == OWNER_EMAIL


def test_forms_busy_script_on_every_page(env):
    """Общий скрипт: на время отправки кнопка выключена и «Идёт…», повторная отправка формы отменяется."""
    for path in [p for p in PAGES if not p.endswith(".csv")]:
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
    assert env.get("/", auth=admin.Session(KEY, env.clock).issue(1, GUEST_EMAIL))[0] == 302  # №1, чужая почта
    assert env.control.admin_add(GUEST, GUEST_EMAIL, 1) == 2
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
    assert env.get("/", headers={"Host": "app.vetka.day"})[0] == 421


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
    """Выход стирает cookie, и копия той же cookie после выхода не действует (LOG-41); выход — только POST с CSRF."""
    value = _value(_cookies(env.google_login()[2])[admin.COOKIE])
    assert env.get("/", auth=value)[0] == 200
    assert env.post("/logout", auth=value, csrf=False)[0] == 403  # без CSRF не выходит
    assert env.get("/", auth=value)[0] == 200
    status, _, h = env.post("/logout", auth=value)
    assert status == 303 and h["Location"] == "/login" and "Max-Age=0" in h["Set-Cookie"]
    assert "SameSite=Strict" in h["Set-Cookie"]
    assert env.get("/", auth=value)[0] == 302
    assert ("admin:1", "logout", "") in _journal(env)
    assert env.get("/", auth=env.cookie())[0] == 200  # другая сессия того же админа живёт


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


def _card(env, label: str = "@guest_two") -> str:
    """Карточка человека (LOG-63): действия и пометки — там, в списке только ссылка."""
    return env.get("/people?card=" + env.admin.session.person(label))[1]


def _row_form(env, action: str) -> dict:
    """Поля формы с карточки человека (`/people/extend` или `/people/unlimited`): кто и значение по умолчанию."""
    html = _card(env)
    form = html.split(f'action="{action}"')[1].split("</form>")[0]
    out = {"who": form.split('name="who" value="')[1].split('"')[0]}
    for name in ("answers", "on"):
        if f'name="{name}"' in form:
            out[name] = form.split(f'name="{name}"')[1].split('value="')[1].split('"')[0]
    return out


def _extend_form(env) -> dict:
    """Форма «Добавить ответов» строки человека (LOG-45: вместо одноразовой «Продлить»; LOG-51: в ответах)."""
    return _row_form(env, "/people/extend")


def _confirm_fields(html: str) -> dict:
    """Скрытые поля формы подтверждения (токен и значение)."""
    form = html.split('action="/people/')[1].split("</form>")[0]
    return {m.group(1): m.group(2) for m in re.finditer(r'name="(token|answers|on)" value="([^"]*)"', form)}


def _add(env, answers: str | None = None) -> tuple[str, str]:
    """«Добавить ответов» до конца: подтверждение → итог. → (страница подтверждения, итог)."""
    form = _extend_form(env)
    if answers is not None:
        form["answers"] = answers
    preview = env.post("/people/extend", form)[1]
    return preview, env.post("/people/extend/confirm", _confirm_fields(preview))[1]


def _switch(env) -> tuple[str, str]:
    preview = env.post("/people/unlimited", _row_form(env, "/people/unlimited"))[1]
    return preview, env.post("/people/unlimited/confirm", _confirm_fields(preview))[1]


def _blocked_guest(env):
    """Лимит периода закончился: 100 из 100, себестоимость $7.50 из скрытых $30."""
    env.control.allow_add("guest_two")
    env.control.allow_bind("guest_two", GUEST)
    ready_guest(env.control, GUEST)
    env.limits.charge(GUEST, 100)
    env.limits.add(GUEST, 7.5)
    env.control.limit_row(GUEST, env.limits.month())
    env.control.limit_block(GUEST, env.limits.period(GUEST))


def _answers_spent(env, n: int) -> None:
    env.control.conn.execute("UPDATE cycle_answers SET n=? WHERE uid=? AND period=?", (n, GUEST, env.limits.period(GUEST)))


def _renew(env) -> dict:
    """LOG-52: «через N дней» и «DD.MM» — когда обновится лимит личного периода."""
    return env.limits.renew_texts(GUEST)


def _access_events(env) -> list[tuple[str, str]]:
    return [(r[0], r[1]) for r in env.control.conn.execute(
        "SELECT kind, props FROM events WHERE kind LIKE 'access_%' ORDER BY rowid")]


def test_add_needs_confirmation(env):
    """LOG-45/51: «Добавить ответов» — сначала подтверждение (ответы и скрытый $-потолок до и после, LOG-52 — до
    какого числа действует прибавка), ничего не меняется."""
    _blocked_guest(env)
    form = _extend_form(env)
    assert form == {"who": "@guest_two", "answers": "100"}  # по умолчанию — норма месяца, как у /extend
    status, html, _ = env.post("/people/extend", {**form, "answers": "10"})
    word = env.desk.word(GUEST)
    assert status == 200 and _prefix(admin._T["ADD_CONFIRM"]) in html and word in html
    assert escape(admin._T["ADD_CONFIRM"].format(word="@guest_two", n=10, before=100, after=110, cap_before="30",
                                                 cap_after="33", date=_renew(env)["date"])) in html
    assert 'action="/people/extend/confirm"' in html and 'name="token"' in html
    assert env.limits.blocked(GUEST) and env.limits.answers_allowance(GUEST) == 100 and env.tg.to(GUEST) == []
    assert env.control.access_row(GUEST) is None and _access_events(env) == []
    assert [a for _, a, _ in _journal(env) if a == "extend"] == []


def test_add_confirmed_person_continues(env):
    """Подтверждение: + ответы к месяцу, блок снят, человек продолжает; ему — «прибавилось, теперь осталось p%»
    через `Addressed` (человеку не числа, а остаток в %: 10 из 110 ответов → 9 %, меньше, чем по $ — 77 %);
    журнал — кто, кому (слово) и было → стало; метрика на псевдоним без props."""
    _blocked_guest(env)
    assert isinstance(env.desk.gate.tg, Addressed)
    _, done = _add(env, "10")
    word = env.desk.word(GUEST)
    assert _prefix(admin._T["ADD_DONE"]) in done and word in done
    assert not env.limits.blocked(GUEST) and env.limits.answers_allowance(GUEST) == 110
    assert env.tg.to(GUEST)[-1]["text"] == access.added_text(9) and len(env.tg.to(GUEST)) == 1
    assert ("admin:1", "extend", f"{word}:100>110") in _journal(env)
    assert _access_events(env) == [("access_extended", "{}")]
    who = env.control.conn.execute("SELECT who FROM events WHERE kind='access_extended'").fetchone()[0]
    assert who == env.metrics.who(GUEST)
    budget = limits_mod.GuestBudget(None, GUEST, env.limits, clock=env.clock)
    budget.reserve(4.0)  # 7.5 + 4 ≤ 33 и 10 ответов: модель снова вызывается


def test_add_twice_same_confirm_once(env):
    """Двойной клик «Подтвердить»: одна прибавка, одно сообщение, одна строка журнала; второй ответ — тот же итог."""
    _blocked_guest(env)
    preview = env.post("/people/extend", _extend_form(env))[1]
    fields = _confirm_fields(preview)
    first = env.post("/people/extend/confirm", fields)[1]
    second = env.post("/people/extend/confirm", fields)[1]
    assert _prefix(admin._T["ADD_DONE"]) in first and _prefix(admin._T["ADD_DONE"]) in second
    assert env.limits.answers_allowance(GUEST) == 200 and len(env.tg.to(GUEST)) == 1
    assert [a for _, a, _ in _journal(env)].count("extend") == 1


def test_add_parallel_same_confirm_once(env):
    """Два одинаковых POST подтверждения одновременно (второй пришёл, пока первый ждёт Telegram) — одна прибавка."""
    _blocked_guest(env)
    fields, cookie = _confirm_fields(env.post("/people/extend", _extend_form(env))[1]), env.cookie()
    fields["csrf"] = env.admin.session.csrf(env.sid(cookie))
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
            rs = await asyncio.gather(*(client.post("/people/extend/confirm", data=fields, headers=h)
                                        for _ in range(2)))
            return [await r.text() for r in rs]
        finally:
            await client.close()

    for html in run(go()):
        assert _prefix(admin._T["ADD_DONE"]) in html
    assert env.limits.answers_allowance(GUEST) == 200 and len(env.tg.to(GUEST)) == 1 and len(calls) == 1


def test_add_new_confirm_adds_again(env):
    _blocked_guest(env)
    _add(env)
    _add(env, "5")
    assert env.limits.answers_allowance(GUEST) == 205 and len(env.tg.to(GUEST)) == 2


def test_add_without_token_or_changed_amount_does_nothing(env):
    _blocked_guest(env)
    assert admin._T["ACCESS_STALE"] in env.post("/people/extend/confirm", {"answers": "100"})[1]
    fields = _confirm_fields(env.post("/people/extend", _extend_form(env))[1])
    html = env.post("/people/extend/confirm", {**fields, "answers": "200"})[1]  # не то число, что подтверждали
    assert admin._T["ACCESS_STALE"] in html
    assert admin._T["ACCESS_STALE"] in env.post("/people/extend/confirm", fields)[1]  # токен уже потрачен
    assert env.limits.blocked(GUEST) and env.tg.to(GUEST) == [] and env.control.access_row(GUEST) is None


def test_add_bad_amount_and_unknown_person(env):
    """Поле «Добавить ответов» — целое число в `ADD_RANGE`."""
    _blocked_guest(env)
    for n in ("", "0", "abc", "1001", "-5", "2.5", "1e3"):
        html = env.post("/people/extend", {"who": "@guest_two", "answers": n})[1]
        assert _prefix(admin._T["ADD_BAD"]) in html and 'name="token"' not in html, n
    assert admin._T["EXTEND_NO_WHO"] in env.post("/people/extend", {"who": "", "answers": "5"})[1]
    assert admin._T["ACCESS_MISSING"] in env.post("/people/extend", {"who": "@nobody_here", "answers": "5"})[1]
    env.control.apply(333, lambda taken: "кедр")  # заявка не одобрена — не допущен
    assert admin._T["ACCESS_NOT_READY"] in env.post("/people/unlimited", {"who": "кедр", "on": "1"})[1]
    assert env.limits.answers_allowance(GUEST) == 100 and env.tg.to(GUEST) == []


@pytest.mark.parametrize("limit,spent,p", [(20, 0, 100), (20, 5, 75), (20, 15.8, 21), (30, 25, 16), (20, 19.9, 1),
                                           (20, 20, 0), (20, 25, 0), (0, 0, 0), (20, 0.01, 99)])
def test_percent_left(limit, spent, p):
    """Решение 14.12: остаток месяца человеку — в %, вниз; пока хоть что-то осталось — не меньше 1 %."""
    assert limits_mod.percent_left(limit, spent) == p


def test_left_percent_blocked_is_zero(env):
    """Отметка «кончились» этого месяца (резерв не поместился в $-потолок) при оставшихся ответах — 0 %."""
    _blocked_guest(env)
    _answers_spent(env, 0)
    assert env.limits.blocked(GUEST) and env.limits.left_percent(GUEST) == 0


def test_access_undelivered_mark(env):
    """Telegram не принял сообщение о доступе: доступ выдан, в «Людях» — пометка с датой; следующая удачная
    отправка её снимает. Пометка только про сообщение, без текста и суммы."""
    _blocked_guest(env)
    mark = _prefix(admin._T["ACCESS_UNDELIVERED"])
    assert mark not in _card(env)
    env.tg.blocked.add(GUEST)
    _, done = _add(env, "10")
    assert _prefix(admin._T["ADD_DONE_NOT_SENT"]) in done
    assert env.limits.answers_allowance(GUEST) == 110 and not env.limits.blocked(GUEST)  # доступ всё равно выдан
    people = _card(env)
    at = env.control.access_undelivered(GUEST)
    assert at is not None and admin._T["ACCESS_UNDELIVERED"].format(date=env.admin._stamp(at)) in people
    _, done = _switch(env)  # безлимит тоже не доставлен — пометка остаётся
    assert env.limits.unlimited(GUEST) and mark in _card(env)
    env.tg.blocked.discard(GUEST)
    _switch(env)
    assert env.tg.to(GUEST)[-1]["text"] == access.T_ACCESS_LIMITED["left"].format(p=9)  # 10 из 110 ответов
    assert mark not in _card(env)


def test_access_waiting_erase_not_changed(env):
    """Человек попросил удалить данные между подтверждением и нажатием: ничего не меняется, ему не пишем."""
    _blocked_guest(env)
    fields = _confirm_fields(env.post("/people/extend", _extend_form(env))[1])
    env.control.erase_request(GUEST)
    assert admin._T["ACCESS_NOT_READY"] in env.post("/people/extend/confirm", fields)[1]
    assert env.limits.blocked(GUEST) and env.tg.to(GUEST) == [] and _access_events(env) == []


def test_unlimited_on_off(env):
    """«Безлимит»: подтверждение → ни ответы, ни скрытый $-потолок не действуют, человеку спокойное сообщение,
    журнал и метрика; выключение возвращает предел. Повтор того же состояния ничего не меняет."""
    _blocked_guest(env)
    assert _row_form(env, "/people/unlimited") == {"who": "@guest_two", "on": "1"}
    preview = env.post("/people/unlimited", _row_form(env, "/people/unlimited"))[1]
    assert _prefix(admin._T["UNLIMITED_ON_CONFIRM"]) in preview and not env.limits.unlimited(GUEST)
    assert env.tg.to(GUEST) == []
    done = env.post("/people/unlimited/confirm", _confirm_fields(preview))[1]
    word = env.desk.word(GUEST)
    assert _prefix(admin._T["UNLIMITED_ON_DONE"]) in done
    assert env.limits.unlimited(GUEST) and not env.limits.blocked(GUEST)
    assert env.tg.to(GUEST)[-1]["text"] == access.T_ACCESS_UNLIMITED
    budget = limits_mod.GuestBudget(None, GUEST, env.limits, clock=env.clock)
    budget.reserve(30.0)  # 7.5 + 30 > 30 и ответов 0: личный предел не действует
    for uid in (500, 501, 502):  # общий порог только предупреждает (LOG-51)
        env.control.spend_add(uid, env.limits.month(), 200.0)
    budget.reserve(1.0)
    env.control.conn.execute("DELETE FROM guest_spend WHERE uid IN (500, 501, 502)")
    people = _card(env)
    assert admin._T["PEOPLE_UNLIMITED"].format(n=100) in people and "<progress" not in people
    assert _row_form(env, "/people/unlimited")["on"] == "0"
    _, off = _switch(env)
    assert _prefix(admin._T["UNLIMITED_OFF_DONE"]) in off and not env.limits.unlimited(GUEST)
    # 100 из 100: ответы месяца уже израсходованы — сразу отметка и NONE с днями и кнопкой «Попросить продлить»;
    # следующий резерв «ответы кончились» не повторяет
    last = env.tg.to(GUEST)[-1]
    assert last["text"] == access.T_ACCESS_LIMITED["none"].format(**_renew(env))
    assert access.B_LIMIT_ASK in json.dumps(last["reply_markup"], ensure_ascii=False)
    assert env.limits.answers_allowance(GUEST) == 100 and env.limits.blocked(GUEST)
    assert env.control.limit_notify(GUEST, env.limits.period(GUEST), env.limits.today(GUEST)) is False  # текст уже отмечен как отправленный
    with pytest.raises(limits_mod.LimitReached) as e:
        limits_mod.GuestBudget(None, GUEST, env.limits, clock=env.clock).reserve(1.0)
    assert e.value.why == "own"
    j = _journal(env)
    assert ("admin:1", "unlimited_on", f"{word}:off>on") in j and ("admin:1", "unlimited_off", f"{word}:on>off") in j
    assert _access_events(env) == [("access_unlimited_on", "{}"), ("access_unlimited_off", "{}")]
    # два подтверждения подряд на «выключить» — второе ничего не меняет и человеку не пишет
    sent = len(env.tg.to(GUEST))
    preview = env.post("/people/unlimited", {"who": "@guest_two", "on": "0"})[1]
    same = env.post("/people/unlimited/confirm", _confirm_fields(preview))[1]
    assert _prefix(admin._T["UNLIMITED_SAME_OFF"]) in same and len(env.tg.to(GUEST)) == sent
    assert [a for _, a, _ in _journal(env)].count("unlimited_off") == 1


def test_unlimited_off_under_limit_says_limit_back(env):
    """Выключение безлимита, пока ответы месяца есть: «снова обычный предел» с процентом, без блока."""
    _blocked_guest(env)
    _switch(env)
    _answers_spent(env, 25)  # ответов 75 %, по $ ($7.50 из $30) — тоже 75 %
    _switch(env)
    assert env.tg.to(GUEST)[-1]["text"] == access.T_ACCESS_LIMITED["left"].format(p=75) and not env.limits.blocked(GUEST)
    assert env.tg.to(GUEST)[-1]["reply_markup"] is None


def _remove(env) -> tuple[str, str]:
    preview = env.post("/people/extra-remove", {"who": "@guest_two"})[1]
    return preview, env.post("/people/extra-remove/confirm", _confirm_fields(preview))[1]


def test_remove_button_only_with_extra(env):
    """«Убрать добавленные ответы» видна только при прибавке этого месяца; без неё — отказ без изменений."""
    _blocked_guest(env)
    assert _prefix(admin._T["REMOVE_BUTTON"]) not in _card(env)
    html = env.post("/people/extra-remove", {"who": "@guest_two"})[1]
    assert _prefix(admin._T["REMOVE_NONE"]) in html and "/people/extra-remove/confirm" not in html
    _add(env, "10")
    assert _prefix(admin._T["REMOVE_BUTTON"]) in _card(env)


def test_remove_needs_confirmation_and_tells_left(env):
    """Подтверждение обязательно; после — прибавка 0, человеку сколько осталось через `Addressed`, журнал
    `extra_removed слово:было>стало`, метрика без props; кнопка пропадает."""
    _blocked_guest(env)
    _answers_spent(env, 79)
    _add(env, "10")
    sent = len(env.tg.to(GUEST))
    preview = env.post("/people/extra-remove", {"who": "@guest_two"})[1]
    assert _prefix(admin._T["REMOVE_CONFIRM"]) in preview and env.limits.extra(GUEST) == 10
    assert len(env.tg.to(GUEST)) == sent
    fields = _confirm_fields(preview)
    assert admin._T["ACCESS_STALE"] in env.post("/people/extra-remove/confirm",
                                                {"token": "x" * 20, "answers": "10"})[1]
    done = env.post("/people/extra-remove/confirm", fields)[1]
    again = env.post("/people/extra-remove/confirm", fields)[1]  # двойной клик — тот же итог, один раз
    assert _prefix(admin._T["REMOVE_DONE"]) in done and _prefix(admin._T["REMOVE_DONE"]) in again
    assert env.limits.extra(GUEST) == 0 and env.limits.month_answers(GUEST) == 100
    assert isinstance(env.desk.gate.tg, Addressed)
    assert [m["text"] for m in env.tg.to(GUEST)][sent:] == [access.T_ACCESS_REMOVED["left"].format(p=21)]  # 79 из 100
    word = env.desk.word(GUEST)
    assert [r for r in _journal(env) if r[1] == "extra_removed"] == [("admin:1", "extra_removed", f"{word}:110>100")]
    assert _access_events(env)[-1] == ("access_extra_removed", "{}")
    assert _prefix(admin._T["REMOVE_BUTTON"]) not in _card(env)


def test_remove_none_left_blocks_with_button(env):
    """Без прибавки ответов не осталось: сразу отметка, NONE с днями и кнопкой «Попросить продлить», «ответы
    кончились» потом не повторяется."""
    _blocked_guest(env)
    _add(env, "10")
    _remove(env)
    last = env.tg.to(GUEST)[-1]
    assert last["text"] == access.T_ACCESS_REMOVED["none"].format(**_renew(env))
    assert access.B_LIMIT_ASK in json.dumps(last["reply_markup"], ensure_ascii=False)
    assert env.limits.blocked(GUEST) and env.control.limit_notify(GUEST, env.limits.period(GUEST), env.limits.today(GUEST)) is False
    with pytest.raises(limits_mod.LimitReached):
        limits_mod.GuestBudget(None, GUEST, env.limits, clock=env.clock).reserve(0.1)


def test_remove_with_unlimited_no_block_no_message(env):
    """Безлимит включён: «Убрать добавленные ответы» только обнуляет прибавку — без блока, без сообщения человеку
    и без строки `access_notice`; резерв проходит; админ видит, что человеку не писали."""
    _blocked_guest(env)
    _add(env, "10")
    _switch(env)  # безлимит вкл
    sent = len(env.tg.to(GUEST))
    env.control.conn.execute("DELETE FROM access_notice")
    _, done = _remove(env)
    assert _prefix(admin._T["REMOVE_DONE_UNLIMITED"]) in done and env.limits.extra(GUEST) == 0
    assert not env.limits.blocked(GUEST) and len(env.tg.to(GUEST)) == sent
    assert env.control.conn.execute("SELECT count(*) FROM access_notice").fetchone()[0] == 0
    limits_mod.GuestBudget(None, GUEST, env.limits, clock=env.clock).reserve(1.0)
    word = env.desk.word(GUEST)
    assert ("admin:1", "extra_removed", f"{word}:110>100") in _journal(env)


def test_unlimited_off_under_one_answer_no_block(env):
    """99 из 100 ответов: остаток — «1 %», без блока и без кнопки; блок — когда ответов не осталось."""
    _blocked_guest(env)
    _switch(env)  # безлимит вкл
    _answers_spent(env, 99)
    _switch(env)  # выкл
    last = env.tg.to(GUEST)[-1]
    assert last["text"] == access.T_ACCESS_LIMITED["left"].format(p=1) and last["reply_markup"] is None
    assert not env.limits.blocked(GUEST)
    limits_mod.GuestBudget(None, GUEST, env.limits, clock=env.clock).reserve(0.05)


def test_remove_undelivered_mark(env):
    """Telegram не принял сообщение — прибавка всё равно убрана, пометка в «Людях»; `access_notice` хранит действие."""
    _blocked_guest(env)
    _add(env, "10")
    env.tg.blocked.add(GUEST)
    _, done = _remove(env)
    assert _prefix(admin._T["REMOVE_DONE_NOT_SENT"]) in done and env.limits.extra(GUEST) == 0
    assert _prefix(admin._T["ACCESS_UNDELIVERED"]) in _card(env)
    row = env.control.conn.execute("SELECT action, ok FROM access_notice WHERE uid=?", (GUEST,)).fetchone()
    assert tuple(row) == ("extra_removed", 0)


def test_unlimited_token_not_valid_for_add(env):
    """Токен «Безлимита» не подходит к «Добавить ответов» и наоборот: подпись включает вид действия."""
    _blocked_guest(env)
    fields = _confirm_fields(env.post("/people/unlimited", _row_form(env, "/people/unlimited"))[1])
    assert admin._T["ACCESS_STALE"] in env.post("/people/extend/confirm",
                                                {"token": fields["token"], "answers": "100"})[1]
    assert not env.limits.unlimited(GUEST) and env.limits.blocked(GUEST)


# --- люди --------------------------------------------------------------------------------------------------------

def test_people_no_ids(env):
    env.control.allow_add("guest_two")
    env.control.allow_bind("guest_two", GUEST)
    env.control.apply(333, lambda taken: "кедр")
    _, html, _ = env.get("/people")
    assert "@guest_two" in html and "кедр" in html
    for secret in (str(OWNER), str(GUEST), "333", env.metrics.who(GUEST), env.metrics.who(333)):
        assert _absent(secret, html), secret


def test_people_shows_answers_and_usd(env):
    """LOG-51 (решение владельца 14.12): в «Людях» K_MIN снят — у каждого ответы и себестоимость месяца."""
    env.control.allow_add("guest_two")
    env.control.allow_bind("guest_two", GUEST)
    env.limits.charge(GUEST, 8)
    env.limits.add(GUEST, 1.6)
    _, html, _ = env.get("/people")
    of = admin._T["PEOPLE_OF"]
    assert f'<span class="of">{of.format(spent=8, allowance=100)}</span>' in html and "$1.60" in html
    assert admin._T["PEOPLE_OUT"] not in html and "is-out" not in html
    card = _card(env)
    assert admin._T["PEOPLE_ANSWERS"].format(spent=8, allowance=100) in card
    assert admin._T["PEOPLE_LEFT"].format(p=92).replace(" %", "\u00a0%") in card
    assert escape(admin._T["PEOPLE_USD"].format(usd="$1.60", cap="30")) in card
    r = env.limits.renew_texts(GUEST)  # LOG-52: когда обновится лимит личного периода
    assert r["date"] in html and r["date"] in card
    env.limits.charge(GUEST, 92)  # лимит закончился — словом и цветом
    html = env.get("/people")[1]
    assert of.format(spent=100, allowance=100) in html and admin._T["PEOPLE_OUT"] in html and "is-out" in html


def test_people_blocked_by_money_says_so(env):
    """Ответы ещё есть, а потолок в $ пройден: по цифрам ответов не понять, поэтому «лимит закончился» — словами."""
    env.control.allow_add("guest_two")
    env.control.allow_bind("guest_two", GUEST)
    env.admin.limits.view = lambda uid: "blocked"
    env.admin.limits.usage = lambda uid: {"spent": 5, "allowance": 100, "left": 95, "usd": 30.0, "cap": 30.0,
                                          "unlimited": False, "renew_days": 3, "renew_date": "01.01",
                                          "since": "02.12", "till": "31.12"}
    assert escape(admin.LIMIT_LABEL["blocked"]) in _card(env) and "is-out" in _card(env)
    html = env.get("/people")[1]
    assert "is-out" in html and admin._T["PEOPLE_OUT"] in html  # и в строке списка — словом, не только цветом


class _Held:
    """Подставной ящик с накопленным: досрочный общий ответ вместо сообщения о доступе (LOG-52, ответ 3А)."""

    def __init__(self):
        self.calls = 0

    async def back_early(self):
        self.calls += 1
        return True


def test_add_and_unlimited_answer_held_early(env):
    """«Добавить ответов» и «Безлимит» при накопленных записях: сразу общий ответ ящика, прежний текст не уходит,
    доставка отмечена как у сообщения о доступе."""
    _blocked_guest(env)
    held = env.limits.backs[GUEST] = _Held()
    _add(env, "10")
    assert held.calls == 1 and env.tg.to(GUEST) == [] and env.control.access_undelivered(GUEST) is None
    _switch(env)
    assert held.calls == 2 and env.tg.to(GUEST) == []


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
    """LOG-51: три поля — ответов в месяц, скрытый потолок на человека, порог предупреждения для всех."""
    _, html, _ = env.get("/settings")
    assert 'name="answers" value="100"' in html and 'name="guest_cap" value="30"' in html
    assert 'name="pool" value="300"' in html
    before = env.dump()
    form = {"answers": "120", "guest_cap": "40", "pool": "500,5"}
    assert admin._T["NOT_CONFIRMED"] in env.post("/settings", form)[1]
    assert env.dump() == before
    for bad in ({"answers": "5000"}, {"answers": "1.5"}, {"guest_cap": "0"}, {"pool": "x"}):
        assert admin._T["OUT_OF_RANGE"] in env.post("/settings", {**form, **bad, "confirm": "yes"})[1], bad
    assert env.dump() == before
    saved = admin._T["SAVED"].format(answers=120, cap=40.0, pool=500.5)
    assert saved in env.post("/settings", {**form, "confirm": "yes"})[1]
    assert limits_mod.answers_month(env.control) == 120 and limits_mod.cap_month(env.control) == 40.0
    assert limits_mod.pool_warn(env.control) == 500.5
    assert env.limits.answers_allowance(GUEST) == 120  # тот же процесс, без рестарта


def test_no_owner_cap(env):
    """LOG-40: потолка владельца нет — в настройках только пределы людей, у ящика админа тот же предел."""
    _, html, _ = env.get("/settings")
    assert 'name="cap"' not in html and 'name="owner' not in html
    env.post("/settings", {"answers": "100", "guest_cap": "30", "pool": "300", "confirm": "yes", "cap": "99"})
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
    assert {m["chat_id"] for m in env.tg.menu} == {OWNER, GUEST, 333}
    # Переключение общего стопа не начинает онбординг заново и ничего не пишет людям.
    assert env.tg.sent == []
    assert unchanged in env.post("/stop", {"action": "on", "confirm": admin.STOP_OFF_WORD})[1]
    assert admin._T["STOP_ON_DONE"] in env.post("/stop", {"action": "on", "confirm": admin.STOP_ON_WORD})[1]
    assert env.control.stopped() and env.registry.route(333) is None
    assert env.tg.sent == []


# --- расход ------------------------------------------------------------------------------------------------------

def test_spend_k_min(env):
    for uid in (GUEST, 333):
        ready_guest(env.control, uid)
        env.limits.add(uid, 1.5)
    _, html, _ = env.get("/spend")
    assert admin._T["SPEND_FEW"].format(few=reports.FEW, k=reports.K_MIN) in html and "$" not in html
    ready_guest(env.control, 444)
    env.limits.add(444, 2.0)
    _, html, _ = env.get("/spend")
    assert '<div class="hero-value">$5.00</div>' in html
    assert admin._T["SPEND_PEOPLE"].format(k=3, avg="$1.67") in html and "$1.50" not in html and "$2.00" not in html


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
    """Пункт 274: задача — названием и подписью из behavior, чья — словом. Светофоры — в `test_health.py`."""
    status, html, _ = env.get("/health-view")
    assert status == 200
    title, what = admin.LOOP_NAMES["outbox"]
    assert f"<b>{title}</b>" in html and what in html and ">outbox<" not in html
    assert admin.LOOP_OWNER["guest"] in html


def test_health_view_unknown_loop_and_due(env, monkeypatch):
    """Незнакомый цикл — своим именем; срок до запуска — минутами, часами и днями (пункт 274)."""
    snap = [{"label": "other", "name": "new_loop", "runs": 1, "running": False, "due_in": 90000, "errors": 2,
             "last_error": "TimeoutError", "fails": 0, "done": True, "busy": 0, "late": 0}]
    monkeypatch.setattr(env.admin, "_snapshot", lambda: snap)
    html = env.get("/health-view")[1]
    assert "<b>new_loop</b>" in html and "other" in html and admin.duration(90000) in html
    assert "90000" not in html
    feed = env.get("/")[1]
    assert admin._T["FEED_ERROR"].format(label="other", name="new_loop", errors=2, last="TimeoutError") in feed


@pytest.mark.parametrize("seconds, key, args", [
    (0, "soon", {}), (29, "soon", {}), (45, "min", {"m": 1}), (3540, "min", {"m": 59}), (3600, "hours", {"h": 1, "m": 0}),
    (86326, "hours", {"h": 23, "m": 59}), (86400, "days", {"d": 1, "h": 0}), (90000, "days", {"d": 1, "h": 1}),
    (400000, "days", {"d": 4, "h": 15}), (-5, "soon", {})])
def test_duration(seconds, key, args):
    """Пункт 274: срок в «Здоровье» — не «86326 с», а минуты, часы и дни (округление до минут, от суток — до часов)."""
    assert admin.duration(seconds) == admin.DUR[key].format(**args)


def test_table_cards_labels():
    """Пункт 274: у каждой ячейки — подпись столбца для карточек на телефоне; столбец без заголовка — кнопки."""
    html = adminui.table(("Кто", ""), [["@a", "<form></form>"]])
    assert 'table-mobile-md' in html
    assert '<td data-label="Кто">@a</td><td class="act"><form></form></td>' in html


def test_people_columns(env):
    """LOG-63: в строке списка — только сведения, формы — на карточке; путь и шаг знакомства — тоже там."""
    env.control.allow_add("guest_two")
    env.control.allow_bind("guest_two", GUEST)
    env.control.apply(333, lambda taken: "кедр")
    html = env.get("/people")[1]
    assert list(admin._T["PEOPLE_HEAD"]) == list(admin.PEOPLE_SORTS)
    for name in admin._T["PEOPLE_HEAD"].values():
        assert f'data-label="{name}"' in html
    assert 'method="post" action="/people' not in html
    assert admin._T["STAGES"]["open"] in html and admin._T["STAGES"]["apply"] in html
    card = _card(env, "кедр")
    assert admin._T["VIA_APPLICATION"].format(state=admin.APP_LABEL["pending"]) in card
    assert admin._T["CARD_NO_LIMIT"] in card and 'action="/people/' not in card  # не допущен — действий нет
    assert 'action="/people/extend"' in _card(env) and admin._T["DRIVE_NO"] in _card(env)


def test_page_marks_current_section(env):
    html = env.get("/spend")[1]
    assert re.findall(r'href="([^"]+)" aria-current="page"', html) == ["/spend"]
    assert 'class="nav-link" href="/people">' in html and "<nav " in html and '<main id="main"' in html


def test_feed_no_telegram(env):
    env.control.apply(333, lambda taken: "кедр")
    env.control.limit_row(GUEST, env.limits.month())
    env.control.limit_word(GUEST, lambda taken: "дуб")
    env.control.limit_ask(GUEST, 0)
    _, html, _ = env.get("/")
    tiles = [re.search(rf'<b>{re.escape(admin._T[t])}: (\d+)</b><div class="text-secondary">(\w+)<', html).groups()
             for t in ("FEED_APPS", "FEED_ASKS")]
    assert tiles == [("1", "кедр"), ("1", "дуб")]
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


def test_summary_csv_and_product_sections(env):
    """LOG-44: сводный CSV и разделы удержания, DAU, себестоимости и источников — только агрегаты, без псевдонимов."""
    _, text, _ = env.get("/metrics-summary.csv")
    assert text == admin._T["CSV_NONE"].format(few=reports.FEW)
    for uid in (GUEST, 333, 444):
        ready_guest(env.control, uid)
        env.metrics.track(uid, "invited")
        env.metrics.entry(uid, "text")
        env.metrics.cost(uid, "advice", 0.2)
    status, text, h = env.get("/metrics-summary.csv")
    assert status == 200 and h["Content-Type"].startswith("text/csv") and "vetka-summary.csv" in h["Content-Disposition"]
    assert text.splitlines()[0] == ",".join(reports.SUMMARY_FIELDS)
    page = env.get("/metrics")[1]
    for title in ("COHORT_H", "DAU_H", "COST_H", "SRC_H", "SRC_PLACE_H"):
        assert reports._T[title] in page
    assert "/metrics-summary.csv" in page
    for whole in (text, page):
        for uid in (GUEST, 333, 444):
            assert env.metrics.who(uid) not in whole and _absent(str(uid), whole)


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
        env.google_login()
        env.google_login(email=GUEST_EMAIL)
        env.google_login(nonce="bad")
        for path in PAGES:
            env.get(path)
        env.post("/access/approve", {"arg": "кедр"})
        _add(env)
        _switch(env)
        _, token = _preview(env, text="Секретный текст")
        env.post("/broadcast/send", {"token": token, "text": "Секретный текст"})
    # журнал тестового сервера aiohttp (размер ответа вроде «3336») не считается: в проде у админки `access_log` выключен
    logs = "\n".join(r.getMessage() for r in caplog.records if r.name != "aiohttp.access")
    assert "admin: GET /people 200" in logs and "admin: login ok" in logs and "admin: login not_admin" in logs
    for secret in ("hash", str(OWNER), str(GUEST), "333", "guest_two", "кедр", "Секретный", "owner_nick", "TEST-TOKEN",
                   OWNER_EMAIL, GUEST_EMAIL, "code-", "eyJ", CLIENT_SECRET, "state="):
        assert secret not in logs, secret


# --- LOG-26 этап 10: кто ждёт удаления ---------------------------------------------------------------------------

def test_people_shows_erase_due_no_buttons(env):
    """«Удаление: до <дата>» у того, кто попросил удалить данные; ни кнопок, ни маршрутов ускорить или отменить."""
    env.control.allow_add("guest_two")
    env.control.allow_bind("guest_two", GUEST)
    env.control.apply(333, lambda taken: "кедр")
    due = env.control.erase_request(GUEST)
    _, html, _ = env.get("/people")
    assert admin._T["STAGES"]["erase"] in html
    card = _card(env)
    assert admin._T["ERASE_DUE"].format(date=datetime.fromtimestamp(due, env.admin.shared.cfg.tz).strftime("%d.%m.%Y")) in card
    assert 'action="/people/' not in card and not re.search(r'(?:action|href)="[^"]*erase', html + card)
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
    assert status == 200 and 'href="/feedback" aria-current="page"' in html and admin._T["FEEDBACK_NONE"] in html
    assert 'href="/feedback">' in env.get("/")[1]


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
    assert admin._T["FEEDBACK_ANSWER"].format(i=1, date="13.12.2026") in html
    for secret in (str(GUEST), "333", "444", "guest_two", "owner_nick", "2026-12-13"):
        assert _absent(secret, html), secret
    for name, n in zip(admin._T["FEEDBACK_STATS"], (4, 4, 2, 0)):
        assert f'{name}</div><div class="datagrid-content">{n}</div>' in html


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


def test_removed_admin_loses_session(env):
    env.control.admin_add(GUEST, GUEST_EMAIL, 1)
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
    assert admin._T["ADMINS_BAD_TG"] in env.post("/admins/add", {"tg_id": "abc", "email": "a@b.org"})[1]
    assert admin._T["ADMINS_BAD_EMAIL"] in env.post("/admins/add", {"tg_id": "333", "email": "nope"})[1]
    assert admin._T["ADMINS_NEED_EMAIL"] in env.post("/admins/add", {"tg_id": "333"})[1]  # LOG-41: почта обязательна
    assert admin._T["ADMINS_EMAIL_TAKEN"] in env.post("/admins/add", {"tg_id": "333", "email": "OWNER@example.org"})[1]
    assert len(env.control.admins()) == 1
    assert admin._T["ADMINS_ADDED"].format(n=2) in env.post("/admins/add", {"tg_id": "333", "email": " X@Y.org "})[1]
    assert admin._T["ADMINS_EXISTS"] in env.post("/admins/add", {"tg_id": "333", "email": "z@y.org"})[1]
    row = env.control.admin_get(2)
    assert row["tg_id"] == 333 and row["email"] == "x@y.org" and row["added_by"] == 1
    assert admin._T["ADMINS_EMAIL_DONE"].format(n=2) in env.post("/admins/email", {"id": "2", "email": "n@y.org"})[1]
    assert env.control.admin_get(2)["email"] == "n@y.org"
    assert admin._T["ADMINS_NEED_EMAIL"] in env.post("/admins/email", {"id": "2", "email": ""})[1]
    assert admin._T["ADMINS_EMAIL_TAKEN"] in env.post("/admins/email", {"id": "2", "email": OWNER_EMAIL})[1]
    # почту админа №1 задаёт только OWNER_EMAIL: формы нет, POST отказывает
    html = env.post("/admins/email", {"id": "1", "email": "o@x.org"})[1]
    assert admin._T["ADMINS_EMAIL_OWNER"] in html and env.control.admin_get(1)["email"] == OWNER_EMAIL
    assert html.count('action="/admins/email"') == 1  # форма почты только у №2
    assert ("admin:1", "admin_add", "admin:2") in _journal(env) and ("admin:1", "admin_email", "admin:2") in _journal(env)
    assert ("admin:1", "admin_email", "admin:1") not in _journal(env)
    assert env.google_login(email="n@y.org")[0] == 200  # новый админ входит по своей почте


def test_every_change_post_is_journaled(env):
    env.control.allow_add("guest_two")
    env.control.allow_bind("guest_two", GUEST)
    ready_guest(env.control, GUEST)
    env.control.apply(333, lambda taken: "кедр")
    env.post("/access/invite", {"arg": "@new_nick"})
    env.post("/access/uninvite", {"arg": "@new_nick"})
    env.post("/access/approve", {"arg": "кедр"})
    env.post("/access/decline", {"arg": "кедр"})
    _add(env)
    _switch(env)
    env.post("/settings", {"answers": "120", "guest_cap": "30", "pool": "300", "confirm": "yes"})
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
    for action in ("invite", "uninvite", "approve", "decline", "extend", "unlimited_on", "settings", "stop_on", "stop_off",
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


class _Mailer:
    configured, sender = True, "vetka <info@vetka.test>"

    def __init__(self, *results):
        self.sent, self.results = [], list(results)

    async def send(self, to, subject, text, idem):
        self.sent.append((to, subject, text, idem))
        return self.results.pop(0) if self.results else ("accepted", "re_1", None)


def _with_mail(env, mailer):
    from types import SimpleNamespace

    env.admin.notify = SimpleNamespace(queue=SimpleNamespace(configured=mailer.configured, mailer=mailer))
    return mailer


def test_mail_test_goes_only_to_logged_in_admin(env):
    """LOG-62: адрес — почта вошедшего админа из базы, подставить другой через форму нельзя; итог и отправитель на
    странице, запись в журнале от его имени, очередь писем не тронута."""
    mailer = _with_mail(env, _Mailer())
    env.control.admin_add(GUEST, GUEST_EMAIL, 1)
    second = env.cookie(GUEST)
    html = env.get("/settings", auth=second)[1]
    assert GUEST_EMAIL in html and "info@vetka.test" in html and 'action="/settings/mail"' in html
    _, html, _ = env.post("/settings/mail", {"to": "evil@example.org", "email": "evil@example.org"}, auth=second)
    assert [m[0] for m in mailer.sent] == [GUEST_EMAIL]
    assert admin._T["MAIL_TEST_OK"].format(to=GUEST_EMAIL, id="re_1") in html
    assert ("admin:2", "mail_test", "") in _journal(env)
    assert env.control.conn.execute("SELECT count(*) FROM mail_out").fetchone()[0] == 0


def test_first_messages_switch(env):
    """SPEC п. 60: сообщения первой выключаются у всех сразу и так же включаются; по умолчанию включены."""
    html = env.get("/settings")[1]
    assert admin._T["FIRST_ON_NOTE"] in html and env.control.first_off() is False
    assert admin._T["NOT_CONFIRMED"] in env.post("/settings/first", {"on": "0"})[1] and env.control.first_off() is False
    assert env.post("/settings/first", {"on": "0", "confirm": "yes"}, csrf=False)[0] in (400, 403)
    html = env.post("/settings/first", {"on": "0", "confirm": "yes"})[1]
    assert admin._T["FIRST_OFF_DONE"] in html and admin._T["FIRST_OFF_NOTE"] in html and env.control.first_off() is True
    env.post("/settings/first", {"on": "0", "confirm": "yes"})  # повтор ничего не меняет и в журнал не пишется
    assert [a for _, a, _ in _journal(env)].count("first_off") == 1
    env.post("/settings/first", {"on": "1", "confirm": "yes"})
    assert env.control.first_off() is False and "first_on" in [a for _, a, _ in _journal(env)]


def test_mail_test_is_rate_limited(env):
    """Не чаще раза в минуту и не больше пяти в час на всех; неудачная попытка тоже считается."""
    mailer = _with_mail(env, _Mailer(("failed", None, "http_403")))
    wait = admin._T["MAIL_TEST_WAIT"].format(n=admin.MAIL_TEST_HOUR)
    env.post("/settings/mail")
    assert wait in env.post("/settings/mail")[1] and len(mailer.sent) == 1
    for _ in range(admin.MAIL_TEST_HOUR + 2):
        env.clock.advance(admin.MAIL_TEST_EVERY)
        html = env.post("/settings/mail")[1]
    assert wait in html and len(mailer.sent) == admin.MAIL_TEST_HOUR
    assert len({m[3] for m in mailer.sent}) == len(mailer.sent)  # свой ключ у каждого: Resend не сочтёт повтором
    env.clock.advance(3600)
    assert wait not in env.post("/settings/mail")[1] and len(mailer.sent) == admin.MAIL_TEST_HOUR + 1


@pytest.mark.parametrize("result, reason", [(("failed", None, "http_403"), "http_403"),
                                            (("failed", None, "http_400"), "other"),
                                            (("queued", None, "TimeoutError"), "TimeoutError"),
                                            (("queued", None, "ClientConnectorError"), "net")])
def test_mail_test_shows_failure(env, result, reason):
    _with_mail(env, _Mailer(result))
    html = env.post("/settings/mail")[1]
    assert admin._T["MAIL_TEST_BAD"].format(reason=admin._T["MAIL_TEST_REASONS"][reason], code=result[2]) in html
    actions = [a for _, a, _ in _journal(env)]
    assert "mail_test_failed" in actions and "mail_test" not in actions


def test_mail_test_needs_login_csrf_and_settings(env):
    mailer = _with_mail(env, _Mailer())
    assert env.post("/settings/mail", auth=False)[0] != 200
    assert env.post("/settings/mail", csrf=False)[0] in (400, 403)
    mailer.configured = False
    for html in (env.get("/settings")[1], env.post("/settings/mail")[1]):
        assert admin._T["MAIL_TEST_OFF"] in html and 'action="/settings/mail"' not in html
    assert mailer.sent == []


def test_feed_shows_notices_and_no_email_banner(env):
    """Плашку «у админа №1 нет почты» видит другой админ: сам №1 без почты войти не может (LOG-41)."""
    env.control.admin_add(GUEST, GUEST_EMAIL, 1)
    second = env.cookie(GUEST)
    env.control.admin_set_email(1, None)
    assert env.get("/", auth=env.cookie(OWNER))[0] == 302  # без почты сессии нет
    html = env.get("/", auth=second)[1]
    assert admin._T["ADMIN_NO_EMAIL"] in html and admin._T["FEED_NOTICES_NONE"] in html
    env.control.notice_add("due", "Дело 3: срок вышел", uid=GUEST, case_id=3)
    env.control.admin_set_email(1, "owner@example.org")
    html = env.get("/", auth=second)[1]
    assert "Дело 3: срок вышел" in html and admin._T["ADMIN_NO_EMAIL"] not in html
    assert _absent(str(GUEST), html)


def test_admin_without_people_row_approves_own_application_then_guest_path(env):
    """LOG-40: OWNER_* дают только роль админа. Админ без строки `people` входит в админку и одобряет СВОЮ заявку по
    слову; дальше у него путь гостя: экран согласия, без онбординга ящика нет, Диск — только после онбординга, лимит
    гостя, а не $15."""
    from logbot import gdrive

    new = env.control.admin_add(555, "five@example.org", 1)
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
    env.control.accept_consent(555, adult=True)
    env.control.advance(555, "name", "done", country="cy", name="Админ", gender="n", tz="Asia/Nicosia")
    assert connect._allowed(555)
    box = env.registry.admit(555)
    assert box is not None and box.role == "guest" and box.cfg.persona.guest
    assert isinstance(box.budget, limits_mod.GuestBudget) and box.limit is not None
    assert box.budget.uid == 555 and env.limits.answers_allowance(555) == 100  # ответы человека, а не потолок $15


# --- LOG-50: промокоды ------------------------------------------------------------------------------------------
def _promo_new(env, **over) -> str:
    data = {"code": "Spring", "note": "блогер Аня", "kind": "stock", "convs": "10", "months": "", "max_uses": "",
            "until_day": ""}
    data.update(over)
    return env.post("/promo/new", data)[1]


def _promo_id(env, norm: str) -> str:
    return str(env.control.promo_by_norm(norm)["id"])


def test_promo_create_list_and_link(env):
    """Новый код из латиницы — в списке со ссылкой на бота; кириллический — без ссылки; заметка не в журнале."""
    html = _promo_new(env)
    assert _prefix(admin._T["PROMO_CREATED"]) in html
    row = env.control.promo_by_norm("spring")
    assert row["code"] == "Spring" and row["kind"] == "stock" and row["convs"] == 10 and row["active"] == 1
    html = _promo_new(env, code="Весна", kind="monthly", convs="5", months="3", max_uses="2", until_day="2026-12-31")
    assert env.control.promo_by_norm("весна")["months"] == 3
    page = env.get("/promo")[1]
    assert "Spring" in page and "Весна" in page and 'name="code"' not in page  # форма нового кода — по кнопке
    assert 'name="code"' in env.get("/promo?new=1")[1]
    spring, other = (env.get("/promo?edit=" + _promo_id(env, k))[1] for k in ("spring", "весна"))
    assert "start=p_Spring" in spring and "p_Весна" not in other and admin._T["PROMO_NO_LINK"] in other
    assert "блогер Аня" in page
    journal = [(a, o) for _, a, o in _journal(env) if a.startswith("promo")]
    assert journal == [("promo_create", "promo:spring"), ("promo_create", "promo:весна")]
    assert all("Аня" not in o for _, _, o in _journal(env))


def test_promo_create_rejects(env):
    """Занятый код (регистр и «ё» не различаются), плохой код и плохие поля — ничего не создают."""
    _promo_new(env, code="Ёлка")
    assert _prefix(admin._T["PROMO_TAKEN"]) in _promo_new(env, code="ЕЛКА")
    assert admin._T["PROMO_BAD_CODE"] in _promo_new(env, code="no space")
    assert _prefix(admin._T["PROMO_BAD_FIELDS"]) in _promo_new(env, code="abc1", convs="0")
    assert _prefix(admin._T["PROMO_BAD_FIELDS"]) in _promo_new(env, code="abc2", kind="monthly", months="")
    assert _prefix(admin._T["PROMO_BAD_FIELDS"]) in _promo_new(env, code="abc3", until_day="2026-02-30")
    assert [r["norm"] for r in env.control.promo_list()] == ["елка"]


def test_promo_generate_fills_form_only(env):
    html = env.post("/promo/generate")[1]
    code = html.split('name="code" maxlength="12" value="')[1].split('"')[0]
    assert len(code) == 8 and not set(code) & set("01OI")
    assert env.control.promo_list() == []


def test_promo_edit_and_toggle_new_uses_only(env):
    """Правка и выключение — только для новых применений: у применившего прибавка прежняя."""
    _promo_new(env)
    cid = _promo_id(env, "spring")
    ready_guest(env.control, GUEST)
    assert env.desk.promo.apply(GUEST, "spring", "chat").ok
    left = env.limits.answers_allowance(GUEST)
    html = env.post("/promo/edit", {"id": cid, "note": "", "convs": "50", "months": "", "max_uses": "",
                                    "until_day": ""})[1]
    assert _prefix(admin._T["PROMO_SAVED"]) in html and env.control.promo_get(int(cid))["convs"] == 50
    assert env.limits.answers_allowance(GUEST) == left
    assert _prefix(admin._T["PROMO_TURNED_OFF"]) in env.post("/promo/toggle", {"id": cid, "on": "0"})[1]
    assert _prefix(admin._T["PROMO_SAME"]) in env.post("/promo/toggle", {"id": cid, "on": "0"})[1]
    assert env.limits.answers_allowance(GUEST) == left
    assert env.desk.promo.apply(OWNER + 5, "spring", "chat").status != "ok"
    assert [a for _, a, _ in _journal(env) if a.startswith("promo")] == ["promo_create", "promo_edit", "promo_off"]


def test_promo_revoke_two_steps(env):
    """«Снять у всех»: первый POST — только подтверждение; второй — снимает, пишет человеку, повтор не снимает
    второй раз."""
    _promo_new(env)
    cid = _promo_id(env, "spring")
    ready_guest(env.control, GUEST)
    assert env.desk.promo.apply(GUEST, "spring", "chat").ok
    before = env.limits.answers_allowance(GUEST)
    preview = env.post("/promo/revoke", {"id": cid})[1]
    assert _prefix(admin._T["PROMO_REVOKE_CONFIRM"]) in preview and env.tg.to(GUEST) == []
    assert env.limits.answers_allowance(GUEST) == before
    fields = {m.group(1): m.group(2) for m in re.finditer(r'name="(token|id)" value="([^"]*)"',
                                                          preview.split('action="/promo/revoke/confirm"')[1])}
    done = env.post("/promo/revoke/confirm", fields)[1]
    assert _prefix(admin._T["PROMO_REVOKED"]) in done
    assert env.limits.answers_allowance(GUEST) < before and len(env.tg.to(GUEST)) == 1
    assert env.control.promo_get(int(cid))["active"] == 0
    again = env.post("/promo/revoke/confirm", fields)[1]
    assert _prefix(admin._T["PROMO_REVOKED"]) in again and len(env.tg.to(GUEST)) == 1
    assert _prefix(admin._T["PROMO_REVOKE_NONE"]) in env.post("/promo/revoke", {"id": cid})[1]
    assert admin._T["PROMO_STALE"] in env.post("/promo/revoke/confirm", {"token": "x" * 20, "id": cid})[1]
    assert [a for _, a, _ in _journal(env) if a == "promo_revoke"] == ["promo_revoke"]


def test_promo_spend_shown(env):
    """Расход по коду за календарный месяц — в ответах и $ из ведомости `cycle_promo_draws` (LOG-51, LOG-52)."""
    _promo_new(env)
    ready_guest(env.control, GUEST)
    assert env.desk.promo.apply(GUEST, "spring", "chat").ok
    env.limits.charge(GUEST, env.limits.base_answers(GUEST))
    env.limits.charge(GUEST, 3, 0.6)  # итоги за месяц из запаса кода
    assert "$0.60" in env.get("/promo")[1]
    page = env.get("/promo?edit=" + _promo_id(env, "spring"))[1]
    assert admin._T["PROMO_SPEND"].format(n=3, usd="0.60") in page


def test_promo_end_to_end(env):
    """Сквозной путь: админ заводит код → человек применяет словом → тратит сверх месяца → в «Промокодах» видны
    применения, расход кода и воронка с первой записью."""
    _promo_new(env, code="Spring", max_uses="5")
    ready_guest(env.control, GUEST)
    blocked_at = env.limits.base_answers(GUEST)
    env.limits.charge(GUEST, blocked_at)
    assert env.limits.answers_allowance(GUEST) == blocked_at and env.limits.blocked(GUEST)
    assert env.desk.promo.apply(GUEST, "SPRING", "chat").ok
    assert env.limits.answers_allowance(GUEST) > blocked_at and not env.limits.blocked(GUEST)
    env.metrics.entry(GUEST, "text")
    env.limits.charge(GUEST, 2, 0.4)
    assert admin._T["PROMO_USES"].format(n=1, m=5) in env.get("/promo")[1]
    page = env.get("/promo?edit=" + _promo_id(env, "spring"))[1]
    assert admin._T["PROMO_USES"].format(n=1, m=5) in page
    assert admin._T["PROMO_SPEND"].format(n=2, usd="0.40") in page
    assert reports._T["N_OF_M"].format(n=1, m=1) in page  # первая запись — 1 из 1, точное число при базе 1


# --- LOG-59: вход без меню, набор Tabler, статика ---------------------------------------------------------------

LOGOUT_WORDS = ("LOGOUT", "MENU")


def _sessionless(env) -> dict[str, tuple[int, str]]:
    """Все страницы, которые видит человек без сессии → (статус, HTML)."""
    out = {"вход": env.get("/login", auth=False)}
    for name, params in (("чужой state", {"state": "x", "code": "y"}),):
        out[name] = env.callback(params, None)
    auth, value = env.start_login()
    out["отменил в Google"] = env.callback({"state": auth["state"], "error": "access_denied"}, value)
    out["почта не из списка"] = env.google_login(email="stranger@example.org")
    out["вошёл, переход дальше"] = env.google_login()
    env.google.token_status = 500
    out["Google не ответил"] = env.google_login()
    env.google.token_status = 200
    out["форма без сессии"] = env.post("/stop", {"action": "on"}, auth=False)
    out["чужой Origin"] = env.post("/stop", {"action": "on"}, auth=False, headers={"Origin": "https://evil.example"})
    out["чужой Origin с сессией"] = env.post("/stop", {"action": "on"}, headers={"Origin": "https://evil.example"})
    good = env.cookie()
    env.clock.advance(admin.SESSION_TTL + 1)
    out["сессия истекла"] = env.post("/stop", {"action": "on"}, auth=good)
    env.admin.google = None
    out["вход не настроен"] = env.get("/login", auth=False)
    out["вход не настроен: Google"] = env.get("/login/google", auth=False)
    return {k: v[:2] for k, v in out.items()}


def _assert_no_menu(name: str, html: str) -> None:
    assert "<nav" not in html and "<aside" not in html and "offcanvas" not in html, name
    assert "/logout" not in html and not any(escape(admin._T[k]) in html for k in LOGOUT_WORDS), name
    shown = re.sub(r"<(style|script)\b.*?</\1>", "", html, flags=re.S)
    for href, label in admin.NAV:
        assert not re.search(rf">\s*{re.escape(escape(label))}\s*<", shown), (name, label)
        assert href == "/" or f'"{href}"' not in shown, (name, href)
    for title, _ in admin.NAV_GROUPS:
        assert not title or escape(title) not in shown, (name, title)


def test_no_menu_before_login(env):
    pages = _sessionless(env)
    assert {k: v[0] for k, v in pages.items()} == {
        "вход": 200, "чужой state": 400, "отменил в Google": 400, "почта не из списка": 403,
        "вошёл, переход дальше": 200, "Google не ответил": 502, "форма без сессии": 403, "чужой Origin": 403,
        "чужой Origin с сессией": 403, "сессия истекла": 403, "вход не настроен": 200, "вход не настроен: Google": 503}
    for name, (_, html) in pages.items():
        _assert_no_menu(name, html)
        assert "logo.svg" in html and '<main class="page page-center' in html, name


def test_no_menu_after_logout(env):
    value = env.cookie()
    status, _, h = env.post("/logout", auth=value)
    assert status in (302, 303) and h["Location"] == "/login"
    _assert_no_menu("после выхода", env.get(h["Location"], auth=value)[1])


def test_nav_groups_cover_every_section(env):
    """Меню по группам: каждый раздел ровно один раз, у каждого значок; адреса прежние."""
    paths = [p for _, group in admin.NAV_GROUPS for p in group]
    assert sorted(paths) == sorted(h for h, _ in admin.NAV) and len(paths) == 15
    assert set(admin.NAV_ICON) == set(paths)
    html = env.get("/")[1]
    for path, label in admin.NAV:
        assert html.count(f'class="nav-link" href="{path}"') == 1 and escape(label) in html, path
    assert html.count('action="/logout"') == 1


def test_pages_open_with_session_and_stay_local(env):
    """Все страницы открываются; стили, скрипты и картинки — только со своего домена и только известные файлы."""
    for path in [p for p in PAGES if not p.endswith(".csv")] + ["/login"]:
        status, html, h = env.get(path)
        assert status == 200, path
        refs = re.findall(r'(?:src|href)="([^"]+)"', html)
        assert not [r for r in refs if re.match(r"(?:https?:)?//", r)], path
        names = {re.split(r"[?#]", r.removeprefix(adminui.PREFIX))[0] for r in refs if r.startswith(adminui.PREFIX)}
        assert {"tabler.min.css", "admin.css", "logo.svg"} <= names <= set(adminui.ASSETS), path
        assert " style=" not in html and " onclick=" not in html, path  # CSP такие атрибуты не пропустит
        csp = h["Content-Security-Policy"]
        assert "unsafe" not in csp and "http" not in csp and "default-src 'self'" in csp, path


def test_icons_used_exist_in_sprite(env):
    have = set(re.findall(r'id="([\w-]+)"', adminui.ASSETS["icons.svg"].decode()))
    assert set(admin.NAV_ICON.values()) <= have
    for path in [p for p in PAGES if not p.endswith(".csv")] + ["/login"]:
        assert set(re.findall(r'icons\.svg[^"#]*#([\w-]+)"', env.get(path)[1])) <= have, path


@pytest.mark.parametrize("name,kind", [
    ("tabler.min.css", "text/css"), ("admin.css", "text/css"), ("tabler.min.js", "text/javascript"),
    ("icons.svg", "image/svg+xml"), ("logo.svg", "image/svg+xml"),
    ("golos-text-cyrillic-wght-normal.woff2", "font/woff2"), ("golos-text-latin-wght-normal.woff2", "font/woff2")])
def test_static_types(env, name, kind):
    async def go():
        async with TestClient(TestServer(env.admin.app())) as c:
            r = await c.get(adminui.url(name))  # без сессии: стили нужны странице входа
            return r.status, r.headers, await r.read()

    status, h, body = run(go())
    assert status == 200 and h["Content-Type"].split(";")[0] == kind and body == adminui.ASSETS[name]
    assert h["X-Content-Type-Options"] == "nosniff" and "immutable" in h["Cache-Control"]


def test_menu_scrolls_by_itself_in_low_window(env):
    """Меню выше окна прокручивается само, «Выйти» — вне прокрутки; открытый раздел и края ставит admin.js."""
    html = env.get("/journal")[1]
    menu = html.split('id="menu"')[1].split("</aside>")[0]
    nav, rest = menu.split("<nav ")[1].split("</nav>")
    assert len(re.findall(r'class="nav-link"', nav)) == len(admin.NAV) and nav.count("aria-current") == 1
    assert 'action="/logout"' in rest
    css, js = (adminui.ASSETS[n].decode() for n in ("admin.css", "admin.js"))
    rule = re.search(r"#menu nav \{([^}]*)\}", css)[1]
    assert "overflow-y: auto" in rule and "min-height: 0" in rule and "overscroll-behavior: contain" in rule
    for cls in ("more-up", "more-down"):
        assert f"#menu nav.{cls}" in css and f'"{cls}"' in js
    assert "[aria-current]" in js and "\n  menu();" in js


def test_static_whitelist_only(env):
    for name in ("LICENSE-tabler.txt", "app.html", "nope.css", "..%2Fadmin.py", "%2e%2e/behavior.lock"):
        assert env.get(adminui.PREFIX + name, auth=False)[0] in (302, 404), name
    assert env.get(adminui.PREFIX + "nope.css", auth=False)[0] == 404


def test_static_needs_no_outside_hosts():
    """Ни один файл не грузит чужое: в стилях нет @import и внешних url(), шрифты — наши; лицензия набора рядом."""
    for name in ("tabler.min.css", "admin.css"):
        css = adminui.ASSETS[name].decode()
        assert "@import" not in css, name
        assert not re.search(r"url\(\s*[\"']?(?:https?:)?//", css), name
    for url in re.findall(r"url\(\s*[\"']?([^\"')]+)", adminui.ASSETS["admin.css"].decode()):
        assert url.startswith("data:") or url.split("?")[0].removeprefix(adminui.PREFIX) in adminui.ASSETS, url
    folder = adminui._ROOT.joinpath("admin")
    assert "MIT" in folder.joinpath("LICENSE-tabler.txt").read_text(encoding="utf-8")
    assert b"1.8.1" in adminui.ASSETS["tabler.min.css"][:400]  # версия закреплена


def test_journal_shown_in_words_codes_kept(env):
    """Журнал на странице — словами; в базе, а значит и в хеше, остаются коды; незнакомый код виден как есть."""
    words = admin.Admin._journal_words
    t = admin._T
    assert words("admin:1", "view", "people") == (t["JOURNAL_ACTOR"].format(n=1), t["JOURNAL_ACTIONS"]["view"],
                                                  dict(admin.NAV)["/people"])
    assert words("vetka", "login_denied", "state") == ("vetka", t["JOURNAL_ACTIONS"]["login_denied"],
                                                       t["JOURNAL_REASONS"]["state"])
    assert words("vetka", "heirs_due", "case:12")[2] == t["JOURNAL_OBJECTS"]["case"].format(n=12)
    assert words("admin:1", "extend", "кедр:100>150")[2] == "кедр: 100 → 150"
    assert words("admin:1", "unlimited_on", "кедр:off>on")[2] == (
        f"кедр: {t['JOURNAL_SWITCH']['off']} → {t['JOURNAL_SWITCH']['on']}")
    assert words("robot", "new_code", "thing:7") == ("robot", "new_code", "thing:7")
    assert words("vetka", "login_denied", "brand_new")[2] == "brand_new" and words("admin:1", "logout", "")[2] == "—"
    env.get("/people")
    html = env.get("/journal?verify=1&show=all")[1]
    assert escape(t["JOURNAL_ACTIONS"]["view"]) in html and ">journal_verify<" not in html and ">view<" not in html
    assert ("admin:1", "view", "people") in _journal(env) and env.admin.journal.verify()[0]


def test_journal_has_words_for_every_code():
    from logbot import journal

    assert set(admin._T["JOURNAL_ACTIONS"]) == set(journal.ACTIONS)
    assert set(admin.SECTION_NAME) == set(admin.SECTIONS.values())


def test_dates_look_the_same(env):
    """LOG-59: даты — ДД.ММ.ГГГГ, месяц — словом; срок кода вводят так же, прежний вид формы тоже принимается."""
    for code, until in (("КОДОДИН", "01.11.2027"), ("КОДДВА", "2027-11-01")):
        _promo_new(env, code=code, until_day=until)
    assert {r["until_day"] for r in env.control.promo_list()} == {"2027-11-01"}
    assert _prefix(admin._T["PROMO_BAD_FIELDS"]) in _promo_new(env, code="КОДТРИ", until_day="31.02.2027")
    month = dashboard.month_span(env.limits.month(), env.limits.utc_today())
    assert month.capitalize() in env.get("/spend")[1]
    assert 'value="01.11.2027"' in env.get("/promo?edit=1")[1]
    for path in [p for p in PAGES if not p.endswith(".csv")] + ["/promo?edit=1"]:
        assert not re.search(r">[^<]*\b20\d\d-\d\d\b", re.sub(r"<script.*?</script>", "", env.get(path)[1], flags=re.S)), path


def test_transcription_switch(env):
    """LOG-677: кто расшифровывает голос — по умолчанию своя программа; переключатель для всех, с записью в журнал."""
    from logbot import asr as asr_mod

    html = env.get("/settings")[1]
    assert admin._T["ASR_ON_NOTE"] in html and admin._T["ASR_COUNT_NONE"] in html and env.control.asr_local() is True
    assert admin._T["NOT_CONFIRMED"] in env.post("/settings/asr", {"on": "0"})[1] and env.control.asr_local() is True
    assert env.post("/settings/asr", {"on": "0", "confirm": "yes"}, csrf=False)[0] in (400, 403)
    html = env.post("/settings/asr", {"on": "0", "confirm": "yes"})[1]
    assert admin._T["ASR_OFF_DONE"] in html and admin._T["ASR_OFF_NOTE"] in html and env.control.asr_local() is False
    env.post("/settings/asr", {"on": "0", "confirm": "yes"})  # повтор ничего не меняет и в журнал не пишется
    assert [a for _, a, _ in _journal(env)].count("asr_local_off") == 1
    env.post("/settings/asr", {"on": "1", "confirm": "yes"})
    assert env.control.asr_local() is True and "asr_local_on" in [a for _, a, _ in _journal(env)]
    day = time.strftime("%Y-%m-%d")
    env.control.set_state(asr_mod.DAYS_KEY, {day: {"local": 7, "empty": 2, "timeout": 1, "direct": 4, "audio": 60, "took": 9}})
    html = env.get("/settings")[1]
    assert admin._T["ASR_COUNT"].format(own=7, reserve=3, direct=4) in html
    assert admin._T["ASR_REASONS"]["empty"].format(n=2) in html and admin._T["ASR_REASONS"]["error"].format(n=0) not in html
    assert admin._T["ASR_SPEED"].format(s="9,0") in html
