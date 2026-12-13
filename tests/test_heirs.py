"""LOG-38: передача дневника близким по почте (LOG-26 этап 7 — сигнал хранителю, заморозка, предохранители).

Хранитель — фейковый `post` (ответ задаёт тест), Telegram — `FakeTelegram` (403 через `blocked`/`deactivated`),
выдача доступа — фейковый `grant` (`gdrive.Drive.call("grant")` проверяет `test_gdrive.py`), Resend — `FakeMailer`
за настоящей очередью `mail.Queue`. Сеть не нужна, реальных писем нет.
"""

import json
import logging
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from logbot import heirs, mail, texts
from logbot.gdrive import GrantRefused
from logbot.guest_texts import VY
from logbot.journal import Journal
from logbot.metrics import Metrics
from logbot.telegram import Addressed, Scoped
from fakes import Boxes, Clock, StubTokens, ready_guest, run

TZ = ZoneInfo("Europe/Nicosia")
DAY = 86400
NOW = datetime(2027, 3, 1, 12, 0, tzinfo=TZ).timestamp()
OWNER, GUEST, ADMIN = 111, 222, 999
KEY = b"k" * 32
NEAR, FAR, SELF = "near@example.org", "far@example.org", "me@example.org"


class FakeMailer:
    """Resend без сети: пишет письма, ответ по адресу задаёт тест (`reply`)."""

    def __init__(self, configured: bool = True):
        self.configured = configured
        self.sent: list[dict] = []
        self.reply: dict[str, tuple] = {}

    async def send(self, to, subject, text, idem):
        self.sent.append({"to": to, "subject": subject, "text": text, "idem": idem})
        return self.reply.get(to, ("accepted", f"re{len(self.sent)}", None))


class Env:
    def __init__(self, b: Boxes, drive=(OWNER, GUEST), mail_on: bool = True):
        self.b, self.control, self.tg = b, b.control, b.tg
        self.clock = Clock(NOW)
        self.control.clock = self.clock  # отметки дел и адресов — по тем же часам, что исполнитель
        self.metrics = Metrics(self.control, KEY, clock=self.clock)
        self.control.admins_seed(ADMIN, "admin@example.org")
        self.journal = Journal(self.control.conn, self.clock)
        self.mailer = FakeMailer(mail_on)
        self.notify = heirs.Notify(self.control, Scoped(self.tg, self.control.admin_tg_ids), None, self.journal, KEY,
                                   self.clock)
        self.queue = mail.Queue(self.control, self.mailer, self.clock, on_failed=self.notify.mail_failed)
        self.notify.queue = self.queue
        self.tokens = StubTokens(b.cfg, {u: f"f{u}" for u in drive})
        self.granted: list[tuple[int, str]] = []
        self.refuse: set[str] = set()  # Google отказал адресу навсегда
        self.broken: set[str] = set()  # сбой сети или 5xx на этом адресе
        self.on_grant = None  # изменение «во время выдачи»
        self.hold = None  # asyncio.Event: выдача ждёт ответа Google
        self.waiting = None  # asyncio.Event: выдача началась и ждёт
        self.perms: dict[str, str] = {}  # доступы к папке у «Google»: адрес → permission id
        self.lost: set[str] = set()  # выдача этим адресам доходит до Google, а ответ теряется (таймаут)
        self.revoked: list[str] = []  # адреса, по которым вызван отзыв
        self.revoke_down = False  # сбой отзыва (5xx или сеть)
        self.posts: list[tuple[str, dict]] = []
        self.actions: list[dict] = []
        self.reply_over: dict = {}
        self.status = 200
        self.fail: Exception | None = None

        async def grant(uid, email, note):
            if self.on_grant is not None:
                self.on_grant(email)
            if self.hold is not None:  # ответ Google «в пути»: выдача ждёт, пока тест не отпустит
                self.waiting.set()
                await self.hold.wait()
            if email in self.broken:
                raise RuntimeError("drive")
            if email in self.refuse:
                raise GrantRefused("refused")
            if email not in self.perms:  # как Google: повторная выдача того же адреса — тот же permission
                self.granted.append((uid, email))
                self.perms[email] = f"perm{len(self.granted)}"
            if email in self.lost:
                raise TimeoutError("lost reply")
            return {"ok": True, "id": self.perms[email], "notify": False}

        async def ungrant(uid, email, pid):
            if self.revoke_down:
                raise RuntimeError("drive")
            assert pid is None or self.perms.get(email) in (pid, None)
            self.revoked.append(email)
            return {"ok": True, "removed": int(self.perms.pop(email, None) is not None)}  # нет доступа — тоже успех

        async def post(path, body):
            self.posts.append((path, body))
            if self.fail is not None:
                raise self.fail
            reply = {"ok": True, "v": 2, "now_ms": int(self.clock() * 1000), "cron_ms": int(self.clock() * 1000),
                     "legacy": False, "actions": list(self.actions), **self.reply_over}
            self.actions = []
            return self.status, reply

        self.ex = heirs.Executor(b.cfg, self.control, Addressed(self.tg, lambda: None), b.registry.route, self.notify,
                                 tokens=self.tokens, metrics=self.metrics, clock=self.clock, grant=grant,
                                 folder=lambda uid: f"https://drive.example/f{uid}", ungrant=ungrant)
        self.sig = heirs.Signal(b.cfg, self.control, b.registry.route, self.ex, KEY, clock=self.clock, post=post)

    def confirm(self, uid: int, emails=(NEAR,), own: str | None = None, flag: bool = True) -> None:
        """Флаг и подтверждённый список — как «Сохранить» в мини-приложении и «Подтвердить» в чате."""
        self.control.set_feature(uid, "heirs", flag)
        pid = self.control.heirs_propose(uid, list(emails), own)
        assert self.control.heirs_apply(uid, pid)

    def alias(self, uid: int) -> str:
        return heirs.pseudonym(KEY, uid)

    def body(self) -> dict:
        return self.sig.body(self.clock())[0]

    def person(self, uid: int) -> dict | None:
        return next((p for p in self.body()["people"] if p["p"] == self.alias(uid)), None)

    def act(self, uid: int, act: str, life: float) -> None:
        self.actions.append({"p": self.alias(uid), "act": act, "for": life})

    def signal(self) -> int:
        return run(self.sig.step())

    def events(self) -> list[tuple[str, str]]:
        return [(r["kind"], r["props"]) for r in self.control.conn.execute("SELECT kind, props FROM events")]

    def letters(self, kind: str = "heir") -> list[dict]:
        return [dict(r) for r in self.control.conn.execute("SELECT * FROM mail_out WHERE kind=? ORDER BY id", (kind,))]

    def notices(self) -> list[str]:
        return [n["kind"] for n in reversed(self.control.notices())]

    def journal_actions(self) -> list[tuple[str, str]]:
        return [(r["action"], r["obj"]) for r in reversed(self.journal.rows())]

    def case(self, uid: int) -> dict | None:
        return self.control.heirs_case(uid)


@pytest.fixture
def env(cfg, tg, monkeypatch):
    b = Boxes(cfg, tg, monkeypatch)
    e = Env(b)
    b.guest.db.set("last_contact", NOW - 128 * DAY)
    b.owner.db.set("last_contact", NOW - 128 * DAY)
    yield e
    b.close()


LIFE = (NOW - 128 * DAY) * 1000


def _owner_on(env) -> None:
    """LOG-40: владелец включает передачу так же, как гость, — флаг и подтверждённый список."""
    env.confirm(OWNER)


# --- сигнал: состав и умолчания ------------------------------------------------------------------------------
def test_no_confirmed_email_not_in_signal(env):
    env.control.set_feature(GUEST, "heirs", True)
    assert env.body()["people"] == []  # флаг есть, адресов нет
    env.control.heirs_propose(GUEST, [NEAR], None)
    assert env.body()["people"] == []  # список ждёт «Подтвердить» в чате
    env.control.heirs_apply(GUEST, env.control.heirs_pending(GUEST)["id"])
    assert env.person(GUEST) is not None
    env.control.set_feature(GUEST, "heirs", False)
    assert env.body()["people"] == []  # флаг выключен — выпадает (хранитель удалит запись)


def test_signal_body_no_ids_emails_links(env):
    env.confirm(GUEST, (NEAR, FAR), own=SELF)
    body = env.body()
    assert body["v"] == 2 and body["now_ms"] == int(NOW * 1000)
    (p,) = body["people"]
    assert set(p) == {"p", "last_ms", "frozen", "done"} and re.fullmatch(r"[0-9a-f]{32}", p["p"])
    assert p["last_ms"] == int((NOW - 128 * DAY) * 1000) and p["frozen"] is False
    raw = json.dumps(body)
    for secret in (str(GUEST), "Гость", "http", "drive", "@", "example"):
        assert secret not in raw, secret


def test_defaults_new_person_off(env):
    ready_guest(env.control, 333)
    assert env.control.feature(333, "heirs") is False
    env.control.set_feature(333, "heirs", True)
    assert env.body()["people"] == []


def test_owner_in_signal_like_guest(env):
    """LOG-40: флаг `heirs` владельца не засевается; с флагом и подтверждённым списком он в сигнале сразу, без
    `keeper on`. Старые ключи `keeper_on_drive` и `owner_storage` в `control.db` не читаются."""
    assert env.control.feature(OWNER, "heirs") is False and env.person(OWNER) is None
    env.confirm(OWNER)
    assert env.person(OWNER)["last_ms"] == int((NOW - 128 * DAY) * 1000)
    env.control.set_setting("keeper_on_drive", False)
    env.control.set_setting("owner_storage", "bridge")
    assert env.person(OWNER) is not None
    env.control.set_feature(OWNER, "heirs", False)
    env.control.admins_seed(OWNER, "")  # LOG-40: OWNER_TELEGRAM_ID — только роль админа
    assert env.control.feature(OWNER, "heirs") is False and env.person(OWNER) is None


# --- заморозка ----------------------------------------------------------------------------------------------
def test_stop_freezes_everyone_admin_too(env):
    """LOG-40: общий стоп замораживает таймер у всех — у админа-пользователя тоже."""
    env.confirm(GUEST)
    _owner_on(env)
    env.control.set_setting("stop", True)
    g, o = env.person(GUEST), env.person(OWNER)
    assert g["frozen"] is True and "last_ms" not in g
    assert o["frozen"] is True and "last_ms" not in o


def test_frozen_without_box(env):
    env.confirm(GUEST)
    _owner_on(env)
    env.control.conn.execute("UPDATE people SET status='inactive' WHERE uid=?", (GUEST,))
    assert env.person(GUEST)["frozen"] is True
    env.control.conn.execute("UPDATE people SET status='inactive' WHERE uid=?", (OWNER,))  # технический сбой
    assert env.person(OWNER)["frozen"] is True and "last_ms" not in env.person(OWNER)


def test_executor_skips_guest_on_stop(env):
    env.confirm(GUEST)
    assert env.alias(GUEST) in env.sig.body(NOW)[1]
    env.control.set_setting("stop", True)  # стоп включили между сигналом и исполнением
    for act in ("warn14", "fire"):
        assert run(env.ex.run(GUEST, act, LIFE)) == "frozen"
    assert env.case(GUEST) is None
    assert env.tg.sent == [] and env.tg.actions == [] and env.granted == [] and env.mailer.sent == []


# --- предупреждения -------------------------------------------------------------------------------------------
def test_warn14_guest_vy_mark_admins_journal(env):
    env.confirm(GUEST)
    env.act(GUEST, "warn14", LIFE)
    assert env.signal() == 1
    msg = env.tg.to(GUEST)[-1]
    assert msg["text"] == VY["HEIRS_WARN"].format(silent=128, left=1)
    assert msg["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "here"
    case = env.case(GUEST)
    assert case["warn14_for"] == LIFE and case["state"] == "warned" and case["warned_at"] == NOW
    assert env.person(GUEST)["done"]["warn14"] == LIFE
    assert env.events() == [("heirs_warning", '{"step": "warn14"}')]
    # близким ничего: ни доступа, ни писем; админам — «срок подходит» в ленте, Telegram и на почту
    assert env.granted == [] and env.letters() == []
    assert env.notices() == ["due"] and len(env.tg.to(ADMIN)) == 1
    assert [m["to"] for m in env.mailer.sent] == ["admin@example.org"]
    assert env.journal_actions() == [("heirs_due", f"case:{case['id']}")]
    note = env.control.notices()[0]["body"]
    assert env.notify.alias(GUEST) in note and str(GUEST) not in note and NEAR not in note


def test_warn_with_own_email_sends_alive_link(env):
    env.confirm(GUEST, own=SELF)
    assert run(env.ex.run(GUEST, "warn14", LIFE)) == "done"
    (letter,) = env.letters("person_warn")
    assert letter["to_addr"] == SELF and letter["status"] == "accepted"
    url = re.search(r"https://\S+/alive\?t=([\w-]+)", letter["body"])
    assert url and url.group(0).startswith(env.b.cfg.public_base + "/alive?t=")
    token = url.group(1)
    row = env.control.alive_peek(token)
    assert row["uid"] == GUEST and row["case_id"] == env.case(GUEST)["id"] and row["exp"] == NOW + heirs.ALIVE_TTL
    stored = [r[0] for r in env.control.conn.execute("SELECT hash FROM alive_tokens")]
    assert token not in stored  # в базе только хеш
    # повтор того же шага письма не дублирует (ключ идемпотентности)
    assert run(env.ex.run(GUEST, "warn14", LIFE)) == "done"
    assert len(env.letters("person_warn")) == 1


LIFE30 = (NOW - 90 * DAY) * 1000  # срок, у которого до передачи 30 дней


def test_warn30_person_only_no_admins(env):
    """Первое предупреждение (за 30 дней): человеку Telegram и письмо со ссылкой «Я на связи», отметка `warn30`;
    админам ни ленты, ни Telegram, ни почты, журнал и состояние дела не меняются."""
    env.confirm(GUEST, own=SELF)
    env.act(GUEST, "warn30", LIFE30)
    assert env.signal() == 1
    msg = env.tg.to(GUEST)[-1]
    assert msg["text"] == VY["HEIRS_WARN30"].format(silent=90, left=30) != VY["HEIRS_WARN"].format(silent=90, left=30)
    assert msg["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "here"
    (letter,) = env.letters("person_warn")
    assert letter["to_addr"] == SELF and letter["status"] == "accepted"
    token = re.search(r"https://\S+/alive\?t=([\w-]+)", letter["body"]).group(1)
    assert letter["body"] == heirs._M["PERSON_WARN30_VY"].format(
        silent=90, left=30, alive_url=f"{env.b.cfg.public_base}/alive?t={token}")
    assert env.control.alive_peek(token)["case_id"] == env.case(GUEST)["id"]
    case = env.case(GUEST)
    assert (case["state"], case["warned_at"], case["warn14_for"]) == ("quiet", None, None)
    assert env.person(GUEST)["done"]["warn30"] == LIFE30 and env.person(GUEST)["done"]["warn14"] is None
    assert env.events() == [("heirs_warning", '{"step": "warn30"}')]
    assert env.notices() == [] and env.tg.to(ADMIN) == [] and env.journal_actions() == []
    assert [m["to"] for m in env.mailer.sent] == [SELF]
    assert env.granted == [] and env.letters() == []
    # повтор того же шага письмо не дублирует; warn14 того же срока — уже с админами и своим письмом
    assert run(env.ex.run(GUEST, "warn30", LIFE30)) == "done"
    assert len(env.letters("person_warn")) == 1 and env.notices() == []
    assert run(env.ex.run(GUEST, "warn14", LIFE30)) == "done"
    assert len(env.letters("person_warn")) == 2 and env.notices() == ["due"]
    assert env.person(GUEST)["done"]["warn30"] == LIFE30 and env.case(GUEST)["state"] == "warned"


def test_warn30_admin_like_guest(env):
    """LOG-40: админ-пользователь получает то же предупреждение на «вы», событие пишется, как у гостя."""
    _owner_on(env)
    assert run(env.ex.run(OWNER, "warn30", LIFE30)) == "done"
    assert env.tg.to(OWNER)[-1]["text"] == VY["HEIRS_WARN30"].format(silent=90, left=30)
    assert env.notices() == [] and env.events() != []


def test_warn30_back_and_new_life_reset(env):
    """Выход на связь после warn30: админам «отбой» не нужен (о warn30 они не знали); новый срок — новое дело без
    отметки warn30, так что следующий срок предупредит заново."""
    env.confirm(GUEST)
    assert run(env.ex.run(GUEST, "warn30", LIFE30)) == "done"
    first = env.case(GUEST)["id"]
    env.clock.advance(3600)
    env.b.guest.db.set("last_contact", env.clock())  # «Я здесь»
    env.signal()
    assert env.notices() == [] and env.case(GUEST)["state"] == "quiet"
    new_life = int(env.clock() * 1000)
    assert env.person(GUEST)["last_ms"] == new_life  # хранитель увидит новый срок
    assert run(env.ex.run(GUEST, "warn14", new_life)) == "done"
    case = env.case(GUEST)
    assert case["id"] != first and env.person(GUEST)["done"]["warn30"] is None
    assert env.control.conn.execute("SELECT count(*) FROM heirs_warn30").fetchone()[0] == 0


def test_warn30_unknown_to_old_executor_is_skip(env):
    """Незнакомое действие — `skip` без побочных эффектов (так старый бот встречает warn30 нового хранителя)."""
    env.confirm(GUEST)
    assert run(env.ex.run(GUEST, "warn7", LIFE)) == "skip"
    assert env.case(GUEST) is None and env.tg.sent == []


def test_warn_outside_window_not_marked(env):
    env.confirm(GUEST)
    env.clock.t = datetime(2027, 3, 1, 23, 0, tzinfo=TZ).timestamp()
    assert run(env.ex.run(GUEST, "warn3", LIFE)) == "window"
    assert env.tg.sent == [] and env.case(GUEST) is None


def test_warn_without_drive_says_so(cfg, tg, monkeypatch):
    b = Boxes(cfg, tg, monkeypatch)
    try:
        e = Env(b, drive=())
        b.guest.db.set("last_contact", NOW - 128 * DAY)
        e.confirm(GUEST)
        assert run(e.ex.run(GUEST, "warn14", LIFE)) == "done"
        assert e.tg.to(GUEST)[-1]["text"].endswith(VY["HEIRS_NO_DRIVE"])
    finally:
        b.close()


def test_warn3_marks_at(env):
    env.confirm(GUEST)
    assert run(env.ex.run(GUEST, "warn3", LIFE)) == "done"
    case = env.case(GUEST)
    assert (case["warn14_for"], case["warn3_for"], case["warn3_at"]) == (LIFE, LIFE, NOW)
    assert env.person(GUEST)["done"] == {"warn30": None, "warn14": LIFE, "warn3": LIFE, "warn3_at": int(NOW * 1000),
                                         "fired": None}


def test_person_blocked_excluded(env):
    env.confirm(GUEST)
    env.tg.blocked.add(GUEST)
    assert run(env.ex.run(GUEST, "warn14", LIFE)) == "blocked"
    assert env.case(GUEST)["warn14_for"] is None  # не доставлено — не засчитано
    assert env.body()["people"] == [] and env.notices() == []
    env.b.guest.db.set("last_contact", NOW + 60)  # написал после блокировки — снова в сигнале
    env.clock.advance(120)
    assert env.person(GUEST) is not None


def test_warn_person_deactivated_counts(env):
    env.confirm(GUEST)
    env.tg.deactivated.add(GUEST)
    assert run(env.ex.run(GUEST, "warn3", LIFE)) == "done"
    assert env.case(GUEST)["warn3_for"] == LIFE


def test_back_after_warning_notifies_admins_once(env):
    env.confirm(GUEST)
    assert run(env.ex.run(GUEST, "warn14", LIFE)) == "done"
    env.signal()
    assert env.case(GUEST)["state"] == "warned"  # связи после предупреждения нет
    env.clock.advance(3600)
    env.b.guest.db.set("last_contact", env.clock())  # «Я здесь»
    env.signal()
    env.signal()
    cid = env.case(GUEST)["id"]
    assert env.case(GUEST)["state"] == "back"
    assert env.notices() == ["due", "back"] and ("heirs_back", f"case:{cid}") in env.journal_actions()


def test_new_life_opens_new_case(env):
    env.confirm(GUEST)
    assert run(env.ex.run(GUEST, "warn14", LIFE)) == "done"
    first = env.case(GUEST)["id"]
    assert run(env.ex.run(GUEST, "warn14", LIFE + 1000)) == "done"
    case = env.case(GUEST)
    assert case["id"] != first and case["life"] == LIFE + 1000 and case["warn14_for"] == LIFE + 1000


# --- срабатывание ---------------------------------------------------------------------------------------------
def test_fire_guest_grants_and_mails_each_email(env, caplog):
    env.confirm(GUEST, (NEAR, FAR), own=SELF)
    env.act(GUEST, "fire", LIFE)
    with caplog.at_level(logging.INFO):
        assert env.signal() == 1
    assert env.granted == [(GUEST, NEAR), (GUEST, FAR)]
    heir = env.letters()
    assert [(m["to_addr"], m["status"]) for m in heir] == [(NEAR, "accepted"), (FAR, "accepted")]
    want = heirs._M["HEIR_BODY"].format(link="https://drive.example/f222", days=120)
    assert all(m["body"] == want and m["subject"] == heirs._M["HEIR_SUBJECT"] for m in heir)
    assert len({m["idem_key"] for m in heir}) == 2
    case = env.case(GUEST)
    assert case["state"] == "fired" and case["fired_for"] == LIFE and case["fired_at"] == NOW
    assert env.tg.to(GUEST)[-1]["text"] == VY["HEIRS_FIRED"].format(emails=f"• {NEAR}\n• {FAR}")
    assert [m["to_addr"] for m in env.letters("person_fired")] == [SELF]
    assert ("heirs_fired", "{}") in env.events()
    assert env.notices() == ["sent"] and ("heirs_fired", f"case:{case['id']}") in env.journal_actions()
    sent = env.control.notices()[0]["body"]
    assert NEAR in sent and FAR in sent and heirs.MAIL_STATUS["accepted"] in sent and str(GUEST) not in sent
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "heirs: fired" in logs
    for secret in ("drive.example", NEAR, FAR, SELF, str(GUEST)):
        assert secret not in logs, secret
    # близким в Telegram — ничего, в группу — ничего
    assert {m["chat_id"] for m in env.tg.sent} <= {GUEST, OWNER, ADMIN}  # LOG-40: 111 — админ №1


def test_fire_idempotent(env):
    env.confirm(GUEST, (NEAR, FAR))
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "done"
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "skip"
    env.act(GUEST, "fire", LIFE)
    assert env.signal() == 0
    assert len(env.granted) == 2 and len(env.letters()) == 2 and len(env.mailer.sent) == 2 + 1  # + письмо админу


def test_grant_only_at_fire(env):
    env.confirm(GUEST)
    for act in ("warn14", "warn3"):
        run(env.ex.run(GUEST, act, LIFE))
    env.signal()
    assert env.granted == [] and env.letters() == []
    run(env.ex.run(GUEST, "fire", LIFE))
    assert env.granted == [(GUEST, NEAR)]


def test_person_blocked_after_warn3_no_fire(env):
    env.confirm(GUEST)
    assert run(env.ex.run(GUEST, "warn3", LIFE)) == "done"
    env.tg.blocked.add(GUEST)
    env.clock.advance(DAY)
    env.act(GUEST, "fire", LIFE)
    env.signal()
    assert env.granted == [] and env.letters() == []
    case = env.case(GUEST)
    assert case["fired_for"] is None and case["person_blocked_at"] == NOW + DAY and case["state"] != "fired"
    assert env.body()["people"] == []
    assert not any(k == "heirs_fired" for k, _ in env.events())


def test_fire_person_deactivated_proceeds(env):
    env.confirm(GUEST)
    env.tg.deactivated.add(GUEST)
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "done"
    assert env.granted == [(GUEST, NEAR)] and len(env.letters()) == 1


def test_fire_skipped_if_contact_after_signal(env):
    """Человек написал vetka после сборки сигнала, но до исполнения fire: передачи нет."""
    env.confirm(GUEST)
    body, _ = env.sig.body(env.clock())
    env.b.guest.db.set("last_contact", NOW - DAY)

    async def post(path, b):
        return 200, {"ok": True, "v": 2, "now_ms": int(env.clock() * 1000), "cron_ms": int(env.clock() * 1000),
                     "legacy": False, "actions": [{"p": env.alias(GUEST), "act": "fire", "for": LIFE}]}

    env.sig.body = lambda now: (body, {env.alias(GUEST): GUEST})
    env.sig.post = post
    assert env.signal() == 0
    assert env.granted == [] and env.letters() == [] and env.case(GUEST)["fired_for"] is None


@pytest.mark.parametrize("change", ["flag_off", "emails_cleared", "emails_replaced", "contact_after", "stop",
                                    "no_route"])
def test_fire_rechecks_during_grant(env, change):
    """Флаг выключен, список опустел или заменён, человек вышел на связь, общий стоп или нет ящика — во время выдачи
    первому адресу: выданный доступ отзывается, второму не выдаётся, писем нет, человеку «доступ открыт» не уходит,
    отметка снята."""
    env.confirm(GUEST, (NEAR, FAR))

    def mutate(email):
        if email != NEAR:
            return
        if change == "flag_off":
            env.control.set_feature(GUEST, "heirs", False)
        elif change == "emails_cleared":
            env.control.heirs_apply(GUEST, env.control.heirs_propose(GUEST, [], None))
        elif change == "emails_replaced":
            env.control.heirs_apply(GUEST, env.control.heirs_propose(GUEST, ["other@example.org"], None))
        elif change == "contact_after":
            env.b.guest.db.set("last_contact", NOW)
        elif change == "stop":
            env.control.set_setting("stop", True)
        else:
            env.control.conn.execute("UPDATE people SET status='inactive' WHERE uid=?", (GUEST,))

    env.on_grant = mutate
    sent_before = len(env.tg.to(GUEST))
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "skip"
    assert env.granted == [(GUEST, NEAR)] and env.revoked == [NEAR] and env.perms == {} and env.letters() == []
    cid = env.case(GUEST)["id"]
    assert env.control.heirs_grants(cid) == {}
    assert env.case(GUEST)["fired_for"] is None and env.case(GUEST)["state"] != "fired"
    assert not any(k == "heirs_fired" for k, _ in env.events())
    assert len(env.tg.to(GUEST)) == sent_before and env.mailer.sent == []
    assert ("heirs_revoked", f"case:{cid}") in env.journal_actions()
    assert "sent" not in env.notices()


def test_fire_rechecks_flag_off_for_owner(env):
    _owner_on(env)
    env.on_grant = lambda email: env.control.set_feature(OWNER, "heirs", False)
    assert run(env.ex.run(OWNER, "fire", LIFE)) == "skip"
    assert env.letters() == [] and env.case(OWNER)["fired_for"] is None
    assert env.revoked == [NEAR] and env.perms == {} and env.control.heirs_grants(env.case(OWNER)["id"]) == {}


def test_change_during_last_grant_revokes_all_unsent(env):
    """Изменение во время последней выдачи: отзываются все выдачи дела без писем (и прошлого неполного прохода)."""
    env.confirm(GUEST, (NEAR, FAR))
    env.broken.add(FAR)
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "retry"  # NEAR выдан, FAR — сбой
    env.broken.clear()
    env.on_grant = lambda email: env.control.set_feature(GUEST, "heirs", False) if email == FAR else None
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "skip"
    assert sorted(env.revoked) == sorted([NEAR, FAR]) and env.perms == {} and env.letters() == []
    assert env.control.heirs_grants(env.case(GUEST)["id"]) == {}


def test_revoke_failure_retried_by_cycle_when_case_dead(env):
    """Сбой отзыва: строка остаётся с `revoke_failed`, журнал и уведомление админам. Дело больше не ведёт к передаче
    (стоп так и стоит) — шаг цикла повторяет отзыв, после успеха строки нет, повторного уведомления нет."""
    env.confirm(GUEST, (NEAR, FAR))
    env.revoke_down = True
    env.on_grant = lambda email: env.control.set_setting("stop", True) if email == NEAR else None
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "skip"
    cid = env.case(GUEST)["id"]
    g = env.control.heirs_grants(cid)
    assert list(g) == [NEAR] and g[NEAR]["error"] == "revoke_failed" and env.perms == {NEAR: "perm1"}
    assert ("heirs_revoke_failed", f"case:{cid}") in env.journal_actions()
    assert "revoke_failed" in env.notices() and env.letters() == []
    env.signal()  # отзыв снова не удался — строка на месте
    assert env.control.heirs_grants(cid)[NEAR]["error"] == "revoke_failed"
    env.revoke_down = False
    env.signal()
    assert env.perms == {} and env.control.heirs_grants(cid) == {}
    assert ("heirs_revoked", f"case:{cid}") in env.journal_actions()
    assert env.notices().count("revoke_failed") == 1 and env.granted == [(GUEST, NEAR)]


def test_revoke_failed_then_case_live_regrants_without_duplicate(env):
    """Отзыв не удался, но изменение отменили (стоп снят): цикл адрес из списка не трогает, следующий `fire` выдаёт
    заново — Google отдаёт тот же доступ, дубля нет, письмо одно."""
    env.confirm(GUEST)
    env.revoke_down = True
    env.on_grant = lambda email: env.control.set_setting("stop", True)
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "skip"
    env.control.set_setting("stop", False)
    env.on_grant = None
    env.revoke_down = False
    env.signal()
    assert env.perms == {NEAR: "perm1"}  # дело живо и адрес в списке — цикл не отзывает
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "done"
    assert env.granted == [(GUEST, NEAR)] and [m["to_addr"] for m in env.letters()] == [NEAR]
    assert env.control.heirs_grants(env.case(GUEST)["id"])[NEAR]["error"] is None


@pytest.mark.parametrize("change", ["stop", "emails_replaced"])
def test_lost_grant_reply_then_change_revoked_by_email(env, change):
    """Выдача дошла до Google, ответ потерян (таймаут): строка `grant_pending`, отметка снята. Потом стоп или замена
    списка — следующий шаг цикла отзывает доступ по адресу; писем нет."""
    env.confirm(GUEST)
    env.lost.add(NEAR)
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "retry"
    cid = env.case(GUEST)["id"]
    g = env.control.heirs_grants(cid)[NEAR]
    assert (g["permission_id"], g["error"]) == (None, "grant_pending") and env.perms == {NEAR: "perm1"}
    assert env.case(GUEST)["fired_for"] is None
    if change == "stop":
        env.control.set_setting("stop", True)
    else:
        env.control.heirs_apply(GUEST, env.control.heirs_propose(GUEST, ["other@example.org"], None))
    env.signal()
    assert env.revoked == [NEAR] and env.perms == {} and env.control.heirs_grants(cid) == {}
    assert env.letters() == [] and ("heirs_revoked", f"case:{cid}") in env.journal_actions()


def test_lost_grant_reply_then_retry_no_duplicate_one_letter(env):
    """Ответ на выдачу потерян, но всё по-прежнему: цикл строку не трогает, следующий `fire` выдаёт заново — тот же
    доступ, без дубля, письмо одно."""
    env.confirm(GUEST)
    env.lost.add(NEAR)
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "retry"
    env.lost.clear()
    env.signal()
    assert env.revoked == []
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "done"
    assert env.granted == [(GUEST, NEAR)] and env.perms == {NEAR: "perm1"}
    assert [m["to_addr"] for m in env.letters()] == [NEAR]
    g = env.control.heirs_grants(env.case(GUEST)["id"])[NEAR]
    assert (g["permission_id"], g["error"]) == ("perm1", None)


def test_pending_grant_not_mailed(env):
    """Строка `grant_pending` не считается выданной: письма по ней нет, в статусах админам — «ещё не выдан»."""
    env.confirm(GUEST, (NEAR, FAR))
    env.lost.add(FAR)
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "retry"
    assert env.letters() == []
    cid = env.case(GUEST)["id"]
    assert heirs.MAIL_STATUS["pending"] in env.notify.statuses(cid, [FAR])


def test_fire_retry_on_probe_failure(env):
    env.confirm(GUEST)
    env.tg.down = True
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "retry"
    assert env.case(GUEST)["fired_for"] is None and env.granted == []


def test_partial_grant_failure_retried_without_duplicates(env):
    """Сбой Диска на втором адресе: первый доступ остаётся, отметка снята; повтор выдаёт только второй, письма по
    одному каждому."""
    env.confirm(GUEST, (NEAR, FAR))
    env.broken.add(FAR)
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "retry"
    assert env.granted == [(GUEST, NEAR)] and env.letters() == [] and env.case(GUEST)["fired_for"] is None
    env.broken.clear()
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "done"
    assert env.granted == [(GUEST, NEAR), (GUEST, FAR)]
    assert [m["to_addr"] for m in env.letters()] == [NEAR, FAR]


def test_grant_refused_address_marked_and_not_mailed(env):
    env.confirm(GUEST, (NEAR, FAR))
    env.refuse.add(FAR)
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "done"
    grants = env.control.heirs_grants(env.case(GUEST)["id"])
    assert grants[FAR]["permission_id"] is None and grants[FAR]["error"] == "grant_failed"
    assert [m["to_addr"] for m in env.letters()] == [NEAR]
    assert env.tg.to(GUEST)[-1]["text"] == VY["HEIRS_FIRED"].format(emails=f"• {NEAR}")
    assert heirs.MAIL_STATUS["grant_failed"] in env.control.notices()[0]["body"]


def test_mail_rejected_notifies_admins(env):
    env.confirm(GUEST)
    env.mailer.reply[NEAR] = ("failed", None, "http_403")
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "done"
    assert env.letters()[0]["status"] == "failed"
    assert "mail_failed" in env.notices() and ("mail_failed", f"case:{env.case(GUEST)['id']}") in env.journal_actions()


def test_mail_retried_by_loop_until_tries_end(env):
    env.confirm(GUEST)
    env.mailer.reply[NEAR] = ("queued", None, "http_503")
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "done"
    post = heirs.Post(env.control, env.queue, env.notify, env.clock)
    for _ in range(10):
        run(post.step())
    (letter,) = env.letters()
    assert letter["status"] == "failed" and letter["tries"] == mail.MAIL_TRIES
    assert env.notices().count("mail_failed") == 1


def test_no_mail_key_grants_holds_letters_and_sends_later(cfg, tg, monkeypatch):
    """Почта не настроена: доступ выдаётся, письма ждут (`held`), админам «почта не настроена» в Telegram и ленте
    (не чаще раза в сутки). Ключ появился — письма уходят, админам «статусы обновлены»."""
    b = Boxes(cfg, tg, monkeypatch)
    try:
        e = Env(b, mail_on=False)
        b.guest.db.set("last_contact", NOW - 128 * DAY)
        e.confirm(GUEST, (NEAR, FAR))
        assert run(e.ex.run(GUEST, "fire", LIFE)) == "done"
        assert e.granted == [(GUEST, NEAR), (GUEST, FAR)] and e.case(GUEST)["state"] == "fired"
        assert [m["status"] for m in e.letters()] == ["held", "held"] and e.mailer.sent == []
        assert "mail_off" in e.notices() and any(NEAR in m["text"] for m in e.tg.to(ADMIN))
        assert heirs._B["MAIL_OFF"] in e.control.notices()[0]["body"]
        post = heirs.Post(e.control, e.queue, e.notify, e.clock)
        run(post.step())
        run(post.step())
        assert e.notices().count("mail_off") == 2  # из Executor и раз в сутки из цикла
        e.clock.advance(DAY + 1)
        run(post.step())
        assert e.notices().count("mail_off") == 3
        e.mailer.configured = True
        assert run(post.step()) >= 2
        assert [m["status"] for m in e.letters()] == ["accepted", "accepted"]
        assert e.notices()[-1] == "sent_update"
        run(post.step())
        assert e.notices().count("sent_update") == 1
    finally:
        b.close()


def test_owner_fire_grants_like_guest(env):
    """LOG-40: у админа-пользователя нет старой ветки (`need_switch`): по fire доступ к его «Vetka» и письма — как у
    гостя, тексты на «вы», события пишутся."""
    _owner_on(env)
    env.control.set_setting("owner_storage", "bridge")  # старый ключ ничего не решает
    assert run(env.ex.run(OWNER, "fire", LIFE)) == "done"
    assert env.granted == [(OWNER, NEAR)] and env.case(OWNER)["state"] == "fired"
    assert env.tg.to(OWNER)[-1]["text"] == VY["HEIRS_FIRED"].format(emails=f"• {NEAR}")
    assert "need_switch" not in env.notices() and len(env.letters()) == 1
    assert ("heirs_fired", "{}") in env.events()


def test_no_drive_guest_notifies_admins_once(cfg, tg, monkeypatch):
    b = Boxes(cfg, tg, monkeypatch)
    try:
        e = Env(b, drive=())
        b.guest.db.set("last_contact", NOW - 128 * DAY)
        e.confirm(GUEST)
        assert run(e.ex.run(GUEST, "fire", LIFE)) == "retry"
        assert run(e.ex.run(GUEST, "fire", LIFE)) == "retry"
        assert e.notices() == ["no_drive"] and e.granted == [] and e.case(GUEST)["fired_for"] is None
    finally:
        b.close()


def test_fire_notice_blocked_still_counts(env, monkeypatch):
    env.confirm(GUEST)
    real = env.tg.send_message

    async def send(chat_id, text, **kw):
        if chat_id == GUEST and text.startswith(VY["HEIRS_FIRED"].split("{")[0]):
            env.tg.blocked.add(GUEST)
        return await real(chat_id, text, **kw)

    monkeypatch.setattr(env.tg, "send_message", send)
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "done"
    case = env.case(GUEST)
    assert case["state"] == "fired" and case["person_blocked_at"] == NOW


def test_writes_only_people_and_admins(env):
    """LOG-40: отдельного чата близких (`HEIRS_CHAT_ID`) нет — сообщения только людям и админам."""
    env.confirm(GUEST)
    _owner_on(env)
    for uid in (GUEST, OWNER):
        for act in ("warn14", "warn3", "fire"):
            env.act(uid, act, LIFE)
    env.signal()
    assert not hasattr(env.b.cfg, "heirs_chat_id")
    assert {m["chat_id"] for m in env.tg.sent} <= {GUEST, OWNER, ADMIN}


def test_admin_blocked_bot_marked(env):
    env.confirm(GUEST)
    env.tg.blocked.add(ADMIN)
    assert run(env.ex.run(GUEST, "warn14", LIFE)) == "done"
    assert env.control.admin_by_tg(ADMIN)["tg_blocked_at"] is not None
    assert env.notices() == ["due"]  # лента и почта есть и без Telegram


# --- ответ хранителя ------------------------------------------------------------------------------------------
def test_reply_skew_ignored(env, caplog):
    env.confirm(GUEST)
    env.act(GUEST, "fire", LIFE)
    env.reply_over = {"now_ms": int((NOW + 3600) * 1000)}
    with caplog.at_level(logging.WARNING):
        assert env.signal() == 0
    assert env.granted == [] and env.tg.sent == [] and env.control.get_state("keeper_seen") is None
    assert "keeper: clock skew" in caplog.text


def test_future_last_contact_clipped(env):
    env.confirm(GUEST)
    env.b.guest.db.set("last_contact", NOW + 30 * DAY)
    assert env.person(GUEST)["last_ms"] == int(NOW * 1000)


def test_keeper_unreachable_no_actions(env, caplog):
    env.confirm(GUEST)
    env.fail = TimeoutError()
    with caplog.at_level(logging.WARNING):
        assert env.signal() == 0
    env.fail = None
    env.status = 404
    env.act(GUEST, "fire", LIFE)
    with caplog.at_level(logging.WARNING):
        assert env.signal() == 0
    assert env.granted == [] and env.tg.sent == []
    assert "keeper: TimeoutError" in caplog.text and "keeper: http 404" in caplog.text


def test_unknown_alias_and_bad_act_skipped(env):
    env.confirm(GUEST)
    env.actions = [{"p": "0" * 32, "act": "fire", "for": LIFE}, {"p": env.alias(GUEST), "act": "boom", "for": LIFE},
                   {"p": env.alias(GUEST), "act": "fire", "for": "x"}, "junk"]
    assert env.signal() == 0 and env.granted == [] and env.tg.sent == []


def test_keeper_cron_stale_logged(env, caplog):
    env.reply_over = {"cron_ms": int((NOW - 3 * DAY) * 1000)}
    with caplog.at_level(logging.WARNING):
        env.signal()
    assert "keeper: cron stale" in caplog.text
    assert "legacy" not in env.control.get_state("keeper_reply")
    assert heirs.keeper_note(env.control, NOW) == heirs.KEEPER_CRON_STALE
    env.reply_over = {}
    env.signal()
    assert heirs.keeper_note(env.control, NOW) == ""
    assert heirs.keeper_note(env.control, NOW + 2 * DAY) == heirs.KEEPER_SILENT


def test_pseudonym_differs_from_metrics_who():
    m = Metrics(None, KEY)
    assert heirs.pseudonym(KEY, GUEST) != heirs.pseudonym(KEY, OWNER)
    assert not heirs.pseudonym(KEY, GUEST).startswith(m.who(GUEST))
    assert heirs.pseudonym(b"other" * 8, GUEST) != heirs.pseudonym(KEY, GUEST)


def test_loop_specs():
    spec = heirs.Signal(None, None, None, None, KEY).loop_spec()
    assert spec.name == "heirs" and spec.next_interval() == 3 * 3600 and spec.first_delay > 0
    assert heirs.Review(None, None, None).loop_spec().name == "heirs_review"
    assert heirs.Post(None, None, None).loop_spec().name == "mail"


def test_executor_writes_only_person(env):
    """LOG-26 этап 11: исполнитель пишет только человеку действия; сырой клиент не принимает. LOG-38: близких в
    Telegram больше нет вовсе."""
    from logbot.telegram import ForeignChat

    with pytest.raises(TypeError):
        heirs.Executor(env.b.cfg, env.control, env.tg, env.b.registry.route, env.notify)
    out = env.ex.tg
    with out.to(GUEST):
        run(out.send_message(GUEST, "x"))
        with pytest.raises(ForeignChat):
            run(out.send_message(OWNER, "x"))
    with pytest.raises(ForeignChat):
        run(out.send_chat_action(GUEST))  # вне действия — никому
    assert [m["chat_id"] for m in env.tg.sent] == [GUEST] and env.tg.actions == []


def test_no_anyone_links_and_no_old_invites():
    src = open(heirs.__file__, encoding="utf-8").read()
    assert '"anyone"' not in src and "contact_token" not in src and "T_CONTACT_FIRED" not in src


# --- LOG-26 этап 10: удаление человека -------------------------------------------------------------------------
def test_pending_erase_drops_from_signal_and_returns_on_cancel(env):
    env.confirm(GUEST, own=SELF)
    assert run(env.ex.run(GUEST, "warn14", LIFE)) == "done"
    env.control.erase_request(GUEST)
    assert env.person(GUEST) is None and env.alias(GUEST) not in str(env.body())
    env.act(GUEST, "fire", LIFE)
    assert env.signal() == 0 and env.granted == []
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "frozen"
    assert env.control.erase_cancel(GUEST)
    p = env.person(GUEST)
    assert p is not None and p["done"]["warn14"] == LIFE and p["frozen"] is False
    env.control.erase_request(GUEST)
    env.control.erase_final(GUEST, env.metrics.who(GUEST))
    assert env.control.heirs_emails(GUEST) == [] and env.case(GUEST) is None and env.control.heirs_self(GUEST) is None
    assert env.alias(GUEST) not in str(env.body())
    for table in ("heirs_emails", "heirs_self", "heirs_pending", "heirs_case", "mail_out", "alive_tokens",
                  "admin_notices"):
        assert env.control.conn.execute(f"SELECT count(*) FROM {table} WHERE uid=?", (GUEST,)).fetchone()[0] == 0
    assert env.journal.verify()[0] and env.journal.head()[0] >= 1  # журнал без персональных данных не стирается


# --- адреса близких: «Сохранить» → «Подтвердить» в чате (Contacts) ---------------------------------------------
def _contacts(env, uid=GUEST, track=None):
    box = env.b.registry.route(uid)
    return heirs.Contacts(env.control, uid, tg=box.tg, persona=box.cfg.persona,
                          drive_ok=lambda: True, tz=TZ, clock=env.clock, track=track)


def test_propose_sends_confirm_and_nothing_to_heirs(env):
    c = _contacts(env)
    ok, msg, status = run(c.propose([" Near@Example.org ", "", NEAR, FAR], SELF))
    assert ok and status == 200 and msg == VY["HEIRS_CHECK_CHAT"]
    pending = env.control.heirs_pending(GUEST)
    assert pending["emails"] == [NEAR, FAR] and pending["self_email"] == SELF
    msg = env.tg.to(GUEST)[-1]
    assert NEAR in msg["text"] and FAR in msg["text"] and SELF in msg["text"]
    data = [b["callback_data"] for row in msg["reply_markup"]["inline_keyboard"] for b in row]
    assert data == [f"hc:{pending['id']}:ok", f"hc:{pending['id']}:no"]
    assert env.control.heirs_emails(GUEST) == []  # до кнопки список не действует
    assert {m["chat_id"] for m in env.tg.sent} == {GUEST} and env.mailer.sent == []


def test_propose_validation(env):
    c = _contacts(env)
    ok, msg, status = run(c.propose(["not-an-email"], ""))
    assert not ok and status == 400 and msg == VY["HEIRS_BAD_EMAIL"].format(email="not-an-email")
    ok, msg, status = run(c.propose([f"a{i}@example.org" for i in range(6)], ""))
    assert not ok and status == 409 and msg == VY["HEIRS_TOO_MANY"].format(n=5)
    ok, _, status = run(c.propose([NEAR], "bad"))
    assert not ok and status == 400
    ok, _, status = run(c.propose("near@example.org", ""))
    assert not ok and status == 400
    assert env.control.heirs_pending(GUEST) is None and env.tg.sent == []


def test_confirm_apply_discard_and_stale(env):
    tracked = []
    c = _contacts(env, track=lambda kind, **p: tracked.append((kind, p)))
    run(c.propose([NEAR], ""))
    pid = env.control.heirs_pending(GUEST)["id"]
    assert run(c.on_confirm(f"{pid}:ok")) == VY["HEIRS_SAVED"]
    assert env.control.heirs_emails(GUEST) == [NEAR] and env.control.heirs_pending(GUEST) is None
    assert run(c.on_confirm(f"{pid}:ok")) == VY["HEIRS_STALE"]  # повтор кнопки
    run(c.propose([FAR], ""))
    pid2 = env.control.heirs_pending(GUEST)["id"]
    run(c.propose([NEAR, FAR], ""))  # новый список заменяет ждущий
    assert run(c.on_confirm(f"{pid2}:ok")) == VY["HEIRS_STALE"]
    pid3 = env.control.heirs_pending(GUEST)["id"]
    assert run(c.on_confirm(f"{pid3}:no")) == VY["HEIRS_DISCARDED"]
    assert env.control.heirs_emails(GUEST) == [NEAR]  # «Отменить» оставляет прежний
    assert tracked == [("heirs_emails_saved", {"n": 1})]
    view = c.view()
    assert view["emails"] == [NEAR] and view["pending"] is False and view["max"] == 5 and "legacy" not in view


def test_telegram_failure_discards_pending(env):
    c = _contacts(env)
    env.tg.down = True
    ok, _, status = run(c.propose([NEAR], ""))
    assert not ok and status == 502 and env.control.heirs_pending(GUEST) is None


def test_review_every_half_year(env):
    tracked = []
    env.confirm(GUEST)
    review = heirs.Review(env.control, env.b.registry.route, lambda box: "https://log.test/app?a=vy", env.clock)
    assert run(review.step()) == 0
    env.clock.advance(heirs.REVIEW_EVERY + DAY)  # +сутки: летнее время сдвигает полдень на час
    env.clock.t = datetime.fromtimestamp(env.clock(), TZ).replace(hour=12).timestamp()
    assert run(review.step()) == 1
    msg = env.tg.to(GUEST)[-1]
    assert msg["text"] == VY["HEIRS_REVIEW"].format(emails=f"• {NEAR}")
    kb = msg["reply_markup"]["inline_keyboard"]
    assert kb[0][0]["callback_data"] == "hr:ok" and kb[1][0]["web_app"]["url"].endswith("/app?a=vy")
    assert run(review.step()) == 0  # не чаще раза в полгода
    c = _contacts(env, track=lambda kind, **p: tracked.append((kind, p)))
    assert run(c.on_review("ok")) == VY["HEIRS_REVIEWED"]
    assert tracked == [("heirs_review", {"outcome": "ok"})]
    env.control.set_setting("stop", True)
    env.clock.advance(heirs.REVIEW_EVERY + 1)
    assert run(review.step()) == 0  # гостю при общем стопе не пишет


# --- LOG-38: стирание и выдача доступа одного человека не идут параллельно ------------------------------------

def _eraser(env):
    from logbot import erase
    from logbot.access import Gate

    gate = Gate(Addressed(env.tg, env.control.owner_uid), env.control, TZ, env.metrics)
    gate.on_admit = env.b.registry.admit
    eraser = gate.eraser = erase.Eraser(gate, env.b.registry, data_dir=env.b.cfg.data_dir, locks=env.ex.locks,
                                        heirs=env.ex)
    eraser.clock = lambda: env.clock() + 8 * DAY
    return eraser


def test_erase_during_grant_waits_and_access_revoked(env):
    """Просьба удалить данные пришла, пока выдача ждёт ответа Google: стирание ждёт замка; после ответа `_fire`
    видит просьбу, отзывает выданное, писем и «доступ открыт» нет; затем стирание проходит, доступа у адреса нет."""
    import asyncio

    env.confirm(GUEST)
    eraser = _eraser(env)

    async def go():
        env.hold, env.waiting = asyncio.Event(), asyncio.Event()
        fire = asyncio.create_task(env.ex.run(GUEST, "fire", LIFE))
        await env.waiting.wait()
        assert (await eraser.request(GUEST))[0] == "scheduled"
        erasing = asyncio.create_task(eraser.erase(GUEST))
        await asyncio.sleep(0.05)
        assert not erasing.done()  # ждёт, пока выдача не закончится
        env.hold.set()
        return await fire, await erasing

    sent_before = len(env.tg.to(GUEST))
    result, erased = run(go())
    assert result == "skip" and erased is True
    assert env.granted == [(GUEST, NEAR)] and env.perms == {} and env.letters() == []
    assert not any(VY["HEIRS_FIRED"].split("{")[0] in m["text"] for m in env.tg.to(GUEST)[sent_before:])
    assert env.control.heirs_case(GUEST) is None and env.control.person(GUEST) is None


def test_erase_waits_for_fire(env):
    """Стирание, начатое (по сроку) во время выдачи, не идёт, пока выдача не закончится; выдача после ответа Google
    видит просьбу и отзывает выданное, затем стирание завершается."""
    import asyncio

    env.confirm(GUEST)
    eraser = _eraser(env)

    async def go():
        env.hold, env.waiting = asyncio.Event(), asyncio.Event()
        fire = asyncio.create_task(env.ex.run(GUEST, "fire", LIFE))
        await env.waiting.wait()
        env.control.conn.execute("INSERT INTO deletions(uid, requested_at, due_at) VALUES(?, ?, ?)",
                                 (GUEST, env.clock(), env.clock()))
        erasing = asyncio.create_task(eraser.erase(GUEST))
        await asyncio.sleep(0.05)
        done_early = erasing.done()
        env.hold.set()
        return done_early, await fire, await erasing

    done_early, result, erased = run(go())
    assert done_early is False and erased is True
    assert result == "skip" and env.perms == {} and env.letters() == []


def test_erase_revoke_failure_does_not_block(env):
    """Отзыв при стирании не удался: стирание всё равно проходит, админам уведомление `revoke_failed`, журнал без
    адресов."""
    env.confirm(GUEST)
    env.lost.add(NEAR)
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "retry"  # строка grant_pending, доступ у Google есть
    eraser = _eraser(env)
    env.revoke_down = True
    assert run(eraser.request(GUEST))[0] == "scheduled"
    assert run(eraser.erase(GUEST)) is True
    assert env.control.person(GUEST) is None and env.control.heirs_case(GUEST) is None
    assert "revoke_failed" in env.notices()
    acts = env.journal_actions()
    assert any(a == "heirs_revoke_failed" for a, _ in acts) and not any(NEAR in o for _, o in acts)
    assert any(m["chat_id"] == ADMIN and NEAR in m["text"] for m in env.tg.sent)


def test_new_life_revokes_unsent_grants_of_old_case(env):
    """Новый срок открывает новое дело и стирает строки прежнего: недоведённая выдача прежнего дела сначала
    отзывается; не удалось — новое дело не открывается."""
    env.confirm(GUEST)
    env.lost.add(NEAR)
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "retry"
    old = env.case(GUEST)["id"]
    env.revoke_down = True
    assert run(env.ex.run(GUEST, "warn14", LIFE + DAY * 1000)) == "retry"
    assert env.case(GUEST)["id"] == old and env.perms == {NEAR: "perm1"}
    env.revoke_down = False
    env.lost.clear()
    run(env.ex.run(GUEST, "warn14", LIFE + DAY * 1000))
    assert env.case(GUEST)["id"] != old and env.perms == {}


def test_outlier_notice_feed_telegram_mail(env):
    """LOG-45: предупреждение о расходе безлимита идёт тем же каналом, что уведомления о передаче: лента админки,
    Telegram каждому действующему админу (через `Scoped`) и письмо на его почту; uid — только для стирания."""
    from logbot import limits

    lim = limits.Limits(env.control, clock=env.clock)
    lim.set_unlimited(GUEST, True, 1)
    env.control.spend_add(GUEST, lim.month(), 25.0)
    assert run(limits.Outliers(lim, env.notify, clock=env.clock).step()) == 1
    assert env.notices() == ["spend_outlier"]
    text = env.control.notices()[0]["body"]
    assert [m["text"] for m in env.tg.to(ADMIN)] == [text]
    assert [r["to_addr"] for r in env.letters("admin")] == ["admin@example.org"]
    assert str(GUEST) not in text
    env.control.forget(GUEST, env.metrics.who(GUEST))
    assert env.control.notices() == []  # стирается вместе с человеком
