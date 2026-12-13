"""LOG-26 этап 7: передача дневника близким для всех — сигнал хранителю, заморозка, исполнение действий, предохранители.

Хранитель — фейковый `post` (ответ задаёт тест), Telegram — `FakeTelegram` (403 через `blocked`/`deactivated`),
папка «всем по ссылке» — фейковый `share` или подменённый `gdrive.Drive`. Сеть не нужна.
"""

import logging
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from logbot import access, heirs, texts
from logbot.guest_texts import VY
from logbot.metrics import Metrics
from logbot.telegram import Addressed
from fakes import Boxes, Clock, StubTokens, ready_guest, run

TZ = ZoneInfo("Europe/Nicosia")
DAY = 86400
NOW = datetime(2027, 3, 1, 12, 0, tzinfo=TZ).timestamp()
OWNER, GUEST, G_CONTACT, O_CONTACT = 111, 222, 777, 888
KEY = b"k" * 32


class Env:
    def __init__(self, b: Boxes, tokens=None):
        self.b, self.control, self.tg = b, b.control, b.tg
        self.clock = Clock(NOW)
        self.metrics = Metrics(self.control, KEY, clock=self.clock)
        self.shared: list[int] = []
        self.posts: list[tuple[str, dict]] = []
        self.actions: list[dict] = []  # действия следующего ответа хранителя
        self.reply_over: dict = {}
        self.status = 200
        self.fail: Exception | None = None

        async def share(uid):
            self.shared.append(uid)
            return f"https://drive.example/open/{uid}"

        async def post(path, body):
            self.posts.append((path, body))
            if self.fail is not None:
                raise self.fail
            reply = {"ok": True, "v": 2, "now_ms": int(self.clock() * 1000), "cron_ms": int(self.clock() * 1000),
                     "legacy": False, "actions": list(self.actions), **self.reply_over}
            self.actions = []
            return self.status, reply

        self.ex = heirs.Executor(b.cfg, self.control, Addressed(self.tg, lambda: None), b.registry.route, tokens=tokens, metrics=self.metrics,
                                 clock=self.clock, share=None if tokens is not None else share)
        self.sig = heirs.Signal(b.cfg, self.control, b.registry.route, self.ex, KEY, clock=self.clock, post=post)

    def confirm(self, uid: int, contact: int, flag: bool = True) -> None:
        self.control.set_feature(uid, "heirs", flag)
        assert self.control.heirs_claim(self.control.heirs_invite(uid), contact) == uid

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


@pytest.fixture
def env(cfg, tg, monkeypatch):
    b = Boxes(cfg, tg, monkeypatch)
    e = Env(b)
    b.guest.db.set("last_contact", NOW - 128 * DAY)
    b.owner.db.set("last_contact", NOW - 128 * DAY)
    yield e
    b.close()


LIFE = (NOW - 128 * DAY) * 1000


# --- сигнал: состав и умолчания ------------------------------------------------------------------------------
def test_no_confirmed_contact_not_in_signal(env):
    env.control.set_feature(GUEST, "heirs", True)
    assert env.body()["people"] == []  # флаг есть, близкого нет
    env.control.heirs_invite(GUEST)
    assert env.body()["people"] == []  # приглашение без «Старта»
    env.control.heirs_claim(env.control.heirs_invite(GUEST), G_CONTACT)
    assert env.person(GUEST) is not None
    env.control.set_feature(GUEST, "heirs", False)
    assert env.body()["people"] == []  # флаг выключен — выпадает (хранитель удалит запись)


def test_signal_body_no_ids_names_links(env):
    env.confirm(GUEST, G_CONTACT)
    body = env.body()
    assert body["v"] == 2 and body["now_ms"] == int(NOW * 1000)
    (p,) = body["people"]
    assert set(p) == {"p", "last_ms", "frozen", "done"} and re.fullmatch(r"[0-9a-f]{32}", p["p"])
    assert p["last_ms"] == int((NOW - 128 * DAY) * 1000) and p["frozen"] is False
    raw = str(body)
    for secret in (str(GUEST), str(G_CONTACT), "Гость", "http", "drive"):
        assert secret not in raw, secret


def test_defaults_new_person_off(env):
    """Новый гость: флаг выключен, в сигнале нет; включил флаг без «Старта» близкого — тоже нет."""
    ready_guest(env.control, 333)
    assert env.control.feature(333, "heirs") is False
    env.control.set_feature(333, "heirs", True)
    env.control.heirs_invite(333)
    assert env.body()["people"] == []


def test_owner_legacy_on_until_keeper_on(env):
    """Свежий владелец: heirs=1 засеян, старый Switch работает, в сигнале его нет даже с близким. После keeper on —
    наоборот. Выключил флаг до keeper on — Switch молчит, повтор ensure_owner выбор не перезаписывает."""
    assert env.control.feature(OWNER, "heirs") is True and env.b.owner.switch.enabled() is True
    env.confirm(OWNER, O_CONTACT)
    assert env.person(OWNER) is None
    env.control.set_setting("keeper_on_drive", True)
    assert env.b.owner.switch.enabled() is False and env.person(OWNER) is not None
    env.control.set_setting("keeper_on_drive", False)
    env.control.set_feature(OWNER, "heirs", False)
    env.control.ensure_owner(OWNER)
    assert env.control.feature(OWNER, "heirs") is False and env.b.owner.switch.enabled() is False


def test_owner_in_signal_only_after_keeper_on(env):
    env.confirm(OWNER, O_CONTACT)
    assert env.person(OWNER) is None
    env.act(OWNER, "fire", LIFE)
    env.signal()
    assert env.shared == [] and env.tg.to(O_CONTACT) == []  # и исполнитель не трогает владельца до keeper on
    env.control.set_setting("keeper_on_drive", True)
    assert env.person(OWNER)["last_ms"] == int((NOW - 128 * DAY) * 1000)


# --- заморозка (решение 16) ----------------------------------------------------------------------------------
def test_stop_freezes_guest_not_owner(env):
    env.confirm(GUEST, G_CONTACT)
    env.confirm(OWNER, O_CONTACT)
    env.control.set_setting("keeper_on_drive", True)
    env.control.set_setting("stop", True)
    g, o = env.person(GUEST), env.person(OWNER)
    assert g["frozen"] is True and "last_ms" not in g
    assert o["frozen"] is False and o["last_ms"] == int((NOW - 128 * DAY) * 1000)


def test_frozen_on_general_stop(env):
    """Стоп проверяется явно: даже если route отдаёт ящик гостя, при стопе он заморожен."""
    env.confirm(GUEST, G_CONTACT)
    guest_box = env.b.guest
    env.ex.route = env.sig.route = lambda uid: guest_box if uid == GUEST else env.b.registry.route(uid)
    env.control.set_setting("stop", True)
    p = env.person(GUEST)
    assert p["frozen"] is True and "last_ms" not in p
    env.control.set_setting("stop", False)
    assert env.person(GUEST)["frozen"] is False


def test_frozen_without_box(env):
    env.confirm(GUEST, G_CONTACT)
    env.confirm(OWNER, O_CONTACT)
    env.control.set_setting("keeper_on_drive", True)
    env.control.conn.execute("UPDATE people SET status='inactive' WHERE uid=?", (GUEST,))
    assert env.person(GUEST)["frozen"] is True
    env.control.conn.execute("UPDATE people SET status='inactive' WHERE uid=?", (OWNER,))  # технический сбой
    assert env.person(OWNER)["frozen"] is True and "last_ms" not in env.person(OWNER)


def test_owner_not_frozen_on_stop_after_keeper_on(env):
    env.confirm(OWNER, O_CONTACT)
    env.control.set_setting("keeper_on_drive", True)
    env.control.set_setting("stop", True)
    assert env.person(OWNER)["frozen"] is False
    env.act(OWNER, "warn14", LIFE)
    env.signal()
    assert env.tg.to(OWNER)[-1]["text"].startswith(texts.HEIRS_WARN.format(silent=128, left=1).split("\n")[0][:20])


def test_executor_skips_guest_on_stop(env):
    env.confirm(GUEST, G_CONTACT)
    body_aliases = env.sig.body(NOW)[1]
    assert env.alias(GUEST) in body_aliases
    env.control.set_setting("stop", True)  # стоп включили между сигналом и исполнением
    for act in ("warn14", "fire"):
        assert run(env.ex.run(GUEST, act, LIFE)) == "frozen"
    row = env.control.heirs_contact(GUEST)
    assert row["warn14_for"] is None and row["fired_for"] is None
    assert env.tg.sent == [] and env.tg.actions == [] and env.shared == []


# --- предупреждения -------------------------------------------------------------------------------------------
def test_warn14_guest_vy_and_mark(env):
    env.confirm(GUEST, G_CONTACT)
    env.act(GUEST, "warn14", LIFE)
    assert env.signal() == 1
    msg = env.tg.to(GUEST)[-1]
    assert msg["text"] == VY["HEIRS_WARN"].format(silent=128, left=1)
    assert msg["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "here"
    assert env.tg.actions == [{"chat_id": G_CONTACT, "action": "typing"}]  # близкий проверен, сообщения ему нет
    assert env.tg.to(G_CONTACT) == []
    assert env.control.heirs_contact(GUEST)["warn14_for"] == LIFE
    assert env.person(GUEST)["done"]["warn14"] == LIFE
    assert env.events() == [("heirs_warning", '{"step": "warn14"}')]


def test_warn_outside_window_not_marked(env):
    env.confirm(GUEST, G_CONTACT)
    env.clock.t = datetime(2027, 3, 1, 23, 0, tzinfo=TZ).timestamp()
    assert run(env.ex.run(GUEST, "warn3", LIFE)) == "window"
    assert env.tg.sent == [] and env.control.heirs_contact(GUEST)["warn3_for"] is None


def test_warn14_contact_blocked_line(env):
    env.confirm(GUEST, G_CONTACT)
    env.tg.blocked.add(G_CONTACT)
    assert run(env.ex.run(GUEST, "warn14", LIFE)) == "done"
    assert env.tg.to(GUEST)[-1]["text"].endswith(VY["HEIRS_CONTACT_BLOCKED"])
    assert env.control.heirs_contact(GUEST)["status"] == "blocked"
    assert env.body()["people"] == []  # дальше передача не работает до нового близкого


def test_warn3_marks_at(env):
    env.confirm(GUEST, G_CONTACT)
    assert run(env.ex.run(GUEST, "warn3", LIFE)) == "done"
    row = env.control.heirs_contact(GUEST)
    assert (row["warn14_for"], row["warn3_for"], row["warn3_at"]) == (LIFE, LIFE, NOW)
    assert env.person(GUEST)["done"] == {"warn14": LIFE, "warn3": LIFE, "warn3_at": int(NOW * 1000), "fired": None}


def test_person_blocked_excluded(env):
    env.confirm(GUEST, G_CONTACT)
    env.tg.blocked.add(GUEST)
    assert run(env.ex.run(GUEST, "warn14", LIFE)) == "blocked"
    assert env.control.heirs_contact(GUEST)["warn14_for"] is None  # не доставлено — не засчитано
    assert env.body()["people"] == []
    env.b.guest.db.set("last_contact", NOW + 60)  # написал после блокировки — снова в сигнале
    env.clock.advance(120)
    assert env.person(GUEST) is not None


def test_warn_person_deactivated_counts(env):
    env.confirm(GUEST, G_CONTACT)
    env.tg.deactivated.add(GUEST)
    assert run(env.ex.run(GUEST, "warn3", LIFE)) == "done"
    assert env.control.heirs_contact(GUEST)["warn3_for"] == LIFE


# --- срабатывание ---------------------------------------------------------------------------------------------
def test_fire_guest_sends_link_once(env, caplog):
    env.confirm(GUEST, G_CONTACT)
    env.act(GUEST, "fire", LIFE)
    with caplog.at_level(logging.INFO):
        assert env.signal() == 1
    assert env.shared == [GUEST]
    (to_contact,) = env.tg.to(G_CONTACT)
    # формулировки — в закрытом tests/test_texts.py::test_heirs_contact_fired_wording (LOG-26 этап 11)
    want = heirs.T_CONTACT_FIRED.format(name="Гость", link="https://drive.example/open/222", days=120,
                                        **access.GENDER_FORMS["n"])
    assert to_contact["text"] == want and "{" not in want  # срок из switch.DEADLINE_DAYS, имя и род из профиля
    assert env.tg.to(GUEST)[-1]["text"] == VY["HEIRS_FIRED"]
    assert env.control.heirs_contact(GUEST)["fired_for"] == LIFE
    assert ("heirs_fired", "{}") in env.events()
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "heirs: fired" in logs and "drive.example" not in logs and str(G_CONTACT) not in logs


def test_fire_idempotent(env):
    env.confirm(GUEST, G_CONTACT)
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "done"
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "skip"
    assert env.shared == [GUEST] and len(env.tg.to(G_CONTACT)) == 1


def test_share_only_at_fire(env):
    env.confirm(GUEST, G_CONTACT)
    for act in ("warn14", "warn3"):
        run(env.ex.run(GUEST, act, LIFE))
    env.signal()
    assert env.shared == []  # папка не открывается ни при предупреждениях, ни при сигнале
    run(env.ex.run(GUEST, "fire", LIFE))
    assert env.shared == [GUEST]


def test_person_blocked_after_warn3_no_fire(env):
    """warn3 доставлен, потом человек заблокировал vetka: fire не открывает папку и ничего не шлёт близкому."""
    env.confirm(GUEST, G_CONTACT)
    assert run(env.ex.run(GUEST, "warn3", LIFE)) == "done"
    env.tg.blocked.add(GUEST)
    env.clock.advance(DAY)
    env.act(GUEST, "fire", LIFE)
    env.signal()
    assert env.shared == [] and env.tg.to(G_CONTACT) == []
    row = env.control.heirs_contact(GUEST)
    assert row["fired_for"] is None and row["person_blocked_at"] == NOW + DAY
    assert env.body()["people"] == []
    assert not any(k == "heirs_fired" for k, _ in env.events())


def test_fire_person_deactivated_proceeds(env):
    env.confirm(GUEST, G_CONTACT)
    env.tg.deactivated.add(GUEST)
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "done"
    assert env.shared == [GUEST] and len(env.tg.to(G_CONTACT)) == 1


def test_fire_skipped_if_contact_after_signal(env):
    """Человек написал vetka после сборки сигнала, но до исполнения fire: передачи нет."""
    env.confirm(GUEST, G_CONTACT)
    env.act(GUEST, "fire", LIFE)
    body, _ = env.sig.body(env.clock())
    env.b.guest.db.set("last_contact", NOW - DAY)  # «Я здесь» / запись после сборки пакета

    async def post(path, b):
        return 200, {"ok": True, "v": 2, "now_ms": int(env.clock() * 1000), "cron_ms": int(env.clock() * 1000),
                     "legacy": False, "actions": [{"p": env.alias(GUEST), "act": "fire", "for": LIFE}]}

    env.sig.body = lambda now: (body, {env.alias(GUEST): GUEST})  # пакет собран до нового last_contact
    env.sig.post = post
    assert env.signal() == 0
    assert env.shared == [] and env.tg.to(G_CONTACT) == []
    assert env.control.heirs_contact(GUEST)["fired_for"] is None


@pytest.mark.parametrize("change", ["flag_off", "removed", "replaced", "contact_after"])
@pytest.mark.parametrize("during", ["probe", "share"])
def test_fire_rechecks_before_share_and_send(env, change, during):
    """Флаг выключен, близкий убран или сменён, человек вышел на связь — во время проверки или `share`:
    ссылка близкому не уходит, отметка снята."""
    env.confirm(GUEST, G_CONTACT)

    def mutate():
        if change == "flag_off":
            env.control.set_feature(GUEST, "heirs", False)
        elif change == "removed":
            env.control.heirs_remove(GUEST)
        elif change == "replaced":
            env.control.heirs_invite(GUEST)
        else:
            env.b.guest.db.set("last_contact", NOW)

    if during == "probe":
        orig = env.tg.send_chat_action

        async def probe(chat_id, *a, **kw):
            if chat_id == G_CONTACT:
                mutate()
            return await orig(chat_id, *a, **kw)

        env.tg.send_chat_action = probe
    else:
        async def share(uid):
            env.shared.append(uid)
            mutate()
            return f"https://drive.example/open/{uid}"

        env.ex.share = share
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "skip"
    assert env.tg.to(G_CONTACT) == []
    assert env.shared == ([] if during == "probe" else [GUEST])
    row = env.control.heirs_contact(GUEST)
    assert row is None or row["fired_for"] is None
    assert not any(k == "heirs_fired" for k, _ in env.events())


@pytest.mark.parametrize("change", ["stop", "no_route", "keeper_off"])
@pytest.mark.parametrize("during", ["probe", "share"])
def test_fire_rechecks_frozen_and_keeper_before_share_and_send(env, change, during):
    """Во время проверки или `share` у гостя включили общий стоп или пропал маршрут, у владельца — `migrate keeper
    off` из другого процесса: ни `share` (если не успел), ни ссылки близкому, отметка снята."""
    uid, contact = (OWNER, O_CONTACT) if change == "keeper_off" else (GUEST, G_CONTACT)
    env.confirm(uid, contact)
    if uid == OWNER:
        env.control.set_setting("keeper_on_drive", True)

    def mutate():
        if change == "stop":
            env.control.set_setting("stop", True)
        elif change == "no_route":
            env.control.conn.execute("UPDATE people SET status='inactive' WHERE uid=?", (GUEST,))
        else:
            env.control.set_setting("keeper_on_drive", False)

    if during == "probe":
        orig = env.tg.send_chat_action

        async def probe(chat_id, *a, **kw):
            if chat_id == contact:
                mutate()
            return await orig(chat_id, *a, **kw)

        env.tg.send_chat_action = probe
    else:
        async def share(u):
            env.shared.append(u)
            mutate()
            return f"https://drive.example/open/{u}"

        env.ex.share = share
    assert run(env.ex.run(uid, "fire", LIFE)) == "skip"
    assert env.tg.to(contact) == []
    assert env.shared == ([] if during == "probe" else [uid])
    assert env.control.heirs_contact(uid)["fired_for"] is None
    assert not any(k == "heirs_fired" for k, _ in env.events())


def test_contact_blocked_no_fire(env):
    env.confirm(GUEST, G_CONTACT)
    env.tg.blocked.add(G_CONTACT)
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "blocked"
    row = env.control.heirs_contact(GUEST)
    assert row["status"] == "blocked" and row["fired_for"] is None and env.shared == []
    assert env.body()["people"] == []


def test_fire_retry_on_telegram_or_share_failure(env):
    env.confirm(GUEST, G_CONTACT)
    env.tg.down = True
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "retry"
    assert env.control.heirs_contact(GUEST)["fired_for"] is None and env.shared == []
    env.tg.down = False

    async def broken(uid):
        raise RuntimeError("drive")

    env.ex.share = broken
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "retry"
    assert env.control.heirs_contact(GUEST)["fired_for"] is None and env.tg.to(G_CONTACT) == []


def test_fire_notice_blocked_still_counts(env, monkeypatch):
    """403 на уведомлении человеку после отправки ссылки: срабатывание засчитано, человек отмечен."""
    env.confirm(GUEST, G_CONTACT)
    real = env.tg.send_message

    async def send(chat_id, text, **kw):
        if chat_id == GUEST and text == VY["HEIRS_FIRED"]:
            env.tg.blocked.add(GUEST)
        return await real(chat_id, text, **kw)

    monkeypatch.setattr(env.tg, "send_message", send)
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "done"
    row = env.control.heirs_contact(GUEST)
    assert row["fired_for"] == LIFE and row["person_blocked_at"] == NOW


def test_never_writes_heirs_chat(env):
    env.confirm(GUEST, G_CONTACT)
    env.confirm(OWNER, O_CONTACT)
    env.control.set_setting("keeper_on_drive", True)
    for uid in (GUEST, OWNER):
        for act in ("warn14", "warn3", "fire"):
            env.act(uid, act, LIFE)
    env.signal()
    assert env.b.cfg.heirs_chat_id is not None and env.tg.to(env.b.cfg.heirs_chat_id) == []


def test_owner_fire_uses_heirs_message(env):
    env.confirm(OWNER, O_CONTACT)
    env.control.set_setting("keeper_on_drive", True)
    env.b.cfg.heirs_path.write_text("Личный текст владельца: {link}", encoding="utf-8")
    assert run(env.ex.run(OWNER, "fire", LIFE)) == "done"
    assert env.tg.to(O_CONTACT)[0]["text"] == "Личный текст владельца: https://drive.example/open/111"
    assert env.tg.to(OWNER)[-1]["text"] == texts.HEIRS_FIRED
    assert env.events() == []  # метрики — только гостей


# --- ссылка на папку ------------------------------------------------------------------------------------------
class FakeDrive:
    calls: list = []

    def __init__(self, session, tokens, uid, day_text):
        self.uid = uid

    async def call(self, op, **params):
        FakeDrive.calls.append((self.uid, op, params))
        return {"ok": True, "found": True, "url": f"https://drive.google.com/drive/folders/f{self.uid}"}


def test_owner_link_bridge_vs_drive(cfg, tg, monkeypatch):
    from logbot import gdrive

    FakeDrive.calls = []
    monkeypatch.setattr(gdrive, "Drive", FakeDrive)
    b = Boxes(cfg, tg, monkeypatch)
    try:
        e = Env(b, tokens=StubTokens(cfg, {OWNER: "fo", GUEST: "fg"}))
        b.control.set_setting("keeper_on_drive", True)
        assert run(e.ex.share(OWNER)) == cfg.drive_folder_url  # владелец на мосте — DRIVE_FOLDER_URL
        assert FakeDrive.calls == []
        b.control.set_setting("owner_storage", "drive")
        assert run(e.ex.share(OWNER)) == "https://drive.google.com/drive/folders/f111"
        assert run(e.ex.share(GUEST)) == "https://drive.google.com/drive/folders/f222"
        assert FakeDrive.calls == [(OWNER, "share", {"path": ""}), (GUEST, "share", {"path": ""})]
        e2 = Env(b, tokens=StubTokens(cfg, {}))  # Диск гостя отключён — ссылки нет, передача повторится
        assert run(e2.ex.share(GUEST)) == ""
    finally:
        b.close()


# --- ответ хранителя ------------------------------------------------------------------------------------------
def test_reply_skew_ignored(env, caplog):
    env.confirm(GUEST, G_CONTACT)
    env.act(GUEST, "fire", LIFE)
    env.reply_over = {"now_ms": int((NOW + 3600) * 1000)}
    with caplog.at_level(logging.WARNING):
        assert env.signal() == 0
    assert env.shared == [] and env.tg.sent == [] and env.control.get_state("keeper_seen") is None
    assert "keeper: clock skew" in caplog.text


def test_future_last_contact_clipped(env):
    env.confirm(GUEST, G_CONTACT)
    env.b.guest.db.set("last_contact", NOW + 30 * DAY)  # часы сервера уходили вперёд
    assert env.person(GUEST)["last_ms"] == int(NOW * 1000)


def test_keeper_unreachable_no_actions(env, caplog):
    env.confirm(GUEST, G_CONTACT)
    env.fail = TimeoutError()
    with caplog.at_level(logging.WARNING):
        assert env.signal() == 0
    env.fail = None
    env.status = 404  # старый хранитель без /signal
    env.act(GUEST, "fire", LIFE)
    with caplog.at_level(logging.WARNING):
        assert env.signal() == 0
    assert env.shared == [] and env.tg.sent == []
    assert "keeper: TimeoutError" in caplog.text and "keeper: http 404" in caplog.text


def test_unknown_alias_and_bad_act_skipped(env):
    env.confirm(GUEST, G_CONTACT)
    env.actions = [{"p": "0" * 32, "act": "fire", "for": LIFE}, {"p": env.alias(GUEST), "act": "boom", "for": LIFE},
                   {"p": env.alias(GUEST), "act": "fire", "for": "x"}, "junk"]
    assert env.signal() == 0 and env.shared == [] and env.tg.sent == []


def test_keeper_cron_stale_logged(env, caplog):
    env.control.set_setting("keeper_on_drive", True)
    env.reply_over = {"cron_ms": int((NOW - 3 * DAY) * 1000)}
    with caplog.at_level(logging.WARNING):
        env.signal()
    assert "keeper: cron stale" in caplog.text
    assert env.control.get_state("keeper_reply")["legacy"] is False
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


def test_signal_loop_spec():
    spec = heirs.Signal(None, None, None, None, KEY).loop_spec()
    assert spec.name == "heirs" and spec.next_interval() == 3 * 3600 and spec.first_delay > 0


def test_executor_writes_only_person_and_contact(env):
    """LOG-26 этап 11: исполнитель передачи пишет только человеку действия и его подтверждённому близкому; сырой
    клиент он не принимает."""
    from logbot.telegram import ForeignChat

    with pytest.raises(TypeError):
        heirs.Executor(env.b.cfg, env.control, env.tg, env.b.registry.route)
    out = env.ex.tg
    with out.to(GUEST, G_CONTACT):
        run(out.send_message(G_CONTACT, "x"))
        with pytest.raises(ForeignChat):
            run(out.send_message(OWNER, "x"))
    with pytest.raises(ForeignChat):
        run(out.send_chat_action(GUEST))  # вне действия — никому
    assert [m["chat_id"] for m in env.tg.sent] == [G_CONTACT] and env.tg.actions == []



def test_fire_to_foreign_contact_blocked(env):
    """Ошибка в коде передала `_fire` чужой chat_id вместо близкого: внутри действия разрешены только человек и его
    подтверждённый близкий, поэтому чужому не уходит ни проверка, ни ссылка, а передача откладывается."""
    env.confirm(GUEST, G_CONTACT)
    row = {**env.control.heirs_contact(GUEST), "contact_id": OWNER}
    with env.ex.tg.to(GUEST, G_CONTACT):
        result = run(env.ex._fire(env.control.person(GUEST), row, env.b.registry.route(GUEST), LIFE, env.clock()))
    assert result == "retry" and env.tg.to(OWNER) == [] and OWNER not in [a["chat_id"] for a in env.tg.actions]
    assert env.shared == [] and env.control.heirs_contact(GUEST)["fired_for"] is None


# --- LOG-26 этап 10: удаление человека -------------------------------------------------------------------------
def test_pending_erase_drops_from_signal_and_returns_on_cancel(env):
    """Попросил удалить данные: из сигнала выпадает (хранитель сотрёт `p:<alias>`), передача заморожена; отмена
    возвращает в сигнал с прежними отметками шагов; после стирания нет ни близкого, ни alias в теле."""
    env.confirm(GUEST, G_CONTACT)
    assert run(env.ex.run(GUEST, "warn14", LIFE)) == "done"
    env.control.erase_request(GUEST)
    assert env.person(GUEST) is None and env.alias(GUEST) not in str(env.body())
    env.act(GUEST, "fire", LIFE)  # старое действие хранителя по уже известному псевдониму
    assert env.signal() == 0 and env.shared == [] and env.tg.to(G_CONTACT) == []
    assert run(env.ex.run(GUEST, "fire", LIFE)) == "frozen"
    assert env.control.erase_cancel(GUEST)
    p = env.person(GUEST)
    assert p is not None and p["done"]["warn14"] == LIFE and p["frozen"] is False
    env.control.erase_request(GUEST)
    env.control.erase_final(GUEST, env.metrics.who(GUEST))
    assert env.control.heirs_contact(GUEST) is None and env.alias(GUEST) not in str(env.body())
