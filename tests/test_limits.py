"""LOG-26 этап 4: лимит гостя $20 в месяц UTC, предупреждение 80 %, блок «демо-доступ закончился», /extend,
«Попросить продлить», общий потолок гостей $100; владелец и его $15 не затронуты."""

import json
import math
import time
from datetime import datetime, timezone

import pytest

from logbot import access, budget as budget_mod, helplines, limits, memory, openai_api, reports, texts, usage as usage_mod
from logbot.control import Control
from logbot.db import Db
from logbot.limits import GuestBudget, GuestLimit, LimitReached, Limits
from logbot.persona import Persona
from logbot.telegram import Addressed
from fakes import Clock, FakeTelegram, run

GUEST = 222
DEC = datetime(2026, 12, 13, 12, tzinfo=timezone.utc).timestamp()
JAN = datetime(2027, 1, 1, 0, 30, tzinfo=timezone.utc).timestamp()


class Env:
    def __init__(self, tmp_path):
        self.clock = Clock(DEC)
        self.control = Control(tmp_path / "control.db", clock=self.clock)
        self.control.admins_seed(111, "")  # LOG-40: OWNER_TELEGRAM_ID — только роль админа
        self.limits = Limits(self.control, clock=self.clock)
        self.db = Db(tmp_path / "log.db")
        self.tg = FakeTelegram()
        self.events = []
        self.budget = GuestBudget(self.db, GUEST, self.limits, clock=self.clock)
        self.limit = GuestLimit(GUEST, self.limits, self.tg, Persona(guest=True, country="de"), self)
        self.budget.on_block = self.limit.blocked_now
        self.budget.usage = usage_mod.Recorder(self.db, timezone.utc, clock=self.clock)
        self.budget.usage.on_spend = self.limit.after_spend

    def track(self, uid, kind, **props):
        self.events.append((uid, kind, props))

    def kinds(self):
        return [k for _, k, _ in self.events]

    def spend(self, usd, task="echo"):
        """Вызов модели ящика гостя ценой `usd` (резерв = цена), как `usage.spend` у советчика."""
        async def go():
            async def call():
                return "ok", usd
            out = await usage_mod.spend(self.budget, task, "m", usd, call)
            await self.limit.drain()
            return out
        return run(go())


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.db.close()
    e.control.close()


def test_counts_usage_rows_utc_month(env):
    env.spend(1.5)
    ev = usage_mod.Recorder(env.db, timezone.utc, prefix="eval:", clock=env.clock)  # прогон эталонов
    ev.on_spend = env.limit.after_spend
    ev.record("echo", "m", None, 0.5, 1.0, "ok")
    assert env.limits.spent(GUEST) == 1.5
    assert env.control.spend_of(GUEST, "2026-12") == 1.5
    env.clock.t = JAN  # 1 января 00:30 UTC: новый месяц, хотя на Кипре уже 02:30 — граница по UTC
    assert env.limits.month() == "2027-01" and env.limits.spent(GUEST) == 0.0


def test_guest_budget_not_15(env):
    """Потолок $15 владельца у гостя не действует: $16 проходят, пороги 80 % Budget не срабатывают."""
    from logbot import echo as echo_mod

    assert env.budget.cap == math.inf
    for _ in range(4):
        env.spend(4.0)
    assert env.limits.spent(GUEST) == 16.0 and not env.limits.blocked(GUEST)
    # пороги 80 % откликов и сообщений первым (`spent > cap * BUDGET_SHARE`) у гостя не срабатывают
    assert not env.budget.spent() > env.budget.cap * echo_mod.BUDGET_SHARE


def test_warn_once_per_month(env):
    env.spend(15.0)
    assert env.kinds() == []
    env.spend(1.0)  # 16 из 20 = 80 %
    env.spend(1.0)
    assert env.kinds() == ["limit_warn"]
    warn = [m for m in env.tg.to(GUEST) if m["text"] == access.T_LIMIT_WARN]
    assert len(warn) == 1 and "lim:ask" in json.dumps(warn[0]["reply_markup"])


def test_block_sticky_until_extend(env):
    env.spend(19.0)
    with pytest.raises(LimitReached) as e:
        env.spend(2.0)
    run(env.limit.drain())
    assert e.value.why == "own" and env.limits.blocked(GUEST)
    assert env.kinds()[-1] == "limit_reached" and env.events[-1][2] == {"outcome": "own"}
    reached = [m for m in env.tg.to(GUEST) if m["text"] == access.T_LIMIT_REACHED]
    assert len(reached) == 1
    # дешёвый вызов после блока тоже не идёт; текст блока второй раз не уходит
    with pytest.raises(LimitReached):
        env.spend(0.01)
    run(env.limit.drain())
    assert len([m for m in env.tg.to(GUEST) if m["text"] == access.T_LIMIT_REACHED]) == 1
    env.clock.t = JAN  # новый месяц: трата 0, но блок держится до /extend
    assert env.limits.spent(GUEST) == 0 and env.limits.blocked(GUEST) and env.budget.blocked()
    assert env.limits.extend(GUEST) and not env.limits.blocked(GUEST)
    env.spend(1.0)


def test_allowance_formula_and_new_month(env):
    assert env.limits.allowance(GUEST) == 20
    env.limits.extend(GUEST)
    env.limits.extend(GUEST)
    assert env.limits.allowance(GUEST) == 60  # 20 × (1 + 2)
    env.spend(39.0)
    assert not env.limits.blocked(GUEST)
    env.clock.t = JAN
    assert env.limits.allowance(GUEST) == 20


def test_pool_100_blocks_all_guests_not_owner(env, tmp_path):
    for uid in range(300, 305):
        env.control.spend_add(uid, "2026-12", 19.99)
    env.control.spend_add(305, "2026-12", 0.06)
    assert env.limits.pool_full()
    with pytest.raises(LimitReached) as e:
        env.spend(0.01)
    run(env.limit.drain())
    assert e.value.why == "pool" and not env.limits.blocked(GUEST)  # своё не исчерпано: не липкий блок
    assert env.limits.state(GUEST) == "pool" and env.events[-1][2] == {"outcome": "pool"}
    # владелец пишет только в свой log.db: его Budget о потолке гостей не знает
    own = budget_mod.Budget(Db(tmp_path / "owner.db"), timezone.utc, clock=env.clock)
    own.reserve(1.0)
    env.clock.t = JAN
    assert not env.limits.pool_full() and env.limits.state(GUEST) == "ok"


def test_owner_budget_untouched():
    assert budget_mod.MONTHLY_CAP_USD == 15.0
    assert not issubclass(budget_mod.Budget, GuestBudget)


def test_gate_short_and_crisis_after_block(env):
    env.control.limit_row(GUEST, "2026-12")
    env.control.limit_block(GUEST)
    assert run(env.limit.gate("привет"))  # первый ответ — полный текст блока
    assert run(env.limit.gate("ещё"))  # раньше суток — короткий
    assert [m["text"] for m in env.tg.to(GUEST)] == [access.T_LIMIT_REACHED, access.T_LIMIT_SHORT]
    assert run(env.limit.gate("я " + memory.CRISIS_ROOTS[0]))  # кризисный корень из behavior (в ядре — заглушка)
    crisis = env.tg.to(GUEST)[-1]["text"]
    assert crisis == helplines.crisis_fallback(env.limit.persona) and "TelefonSeelsorge 0800 111 0 111" in crisis
    env.control.conn.execute("UPDATE guest_limit SET short_at = short_at - 86401")
    assert run(env.limit.gate("снова"))
    assert env.tg.to(GUEST)[-1]["text"] == access.T_LIMIT_REACHED
    env.limits.extend(GUEST)
    assert not run(env.limit.gate("после продления"))


def test_ask_extension_once_per_day(env):
    env.control.allow_add("guestnick")
    env.control.allow_bind("guestnick", GUEST)
    assert run(env.limit.on_ask("ask")) == access.T_LIMIT_ASKED
    assert run(env.limit.on_ask("ask")) == access.T_LIMIT_ASKED_ALREADY
    to_owner = env.tg.to(111)
    assert len(to_owner) == 1
    word = env.control.limit_word(GUEST, access.new_word)
    assert to_owner[0]["text"] == texts.LIMIT_ASK.format(word=word)
    assert f"ext:{word}" in json.dumps(to_owner[0]["reply_markup"], ensure_ascii=False)
    assert "guestnick" not in json.dumps(to_owner, ensure_ascii=False) and str(GUEST) not in to_owner[0]["text"].replace(word, "")  # слово случайное: в заглушках бывает «word222»
    env.control.conn.execute("UPDATE guest_limit SET ask_at = ask_at - 86401")
    assert run(env.limit.on_ask("ask")) == access.T_LIMIT_ASKED and len(env.tg.to(111)) == 2


def test_ask_send_fails_rolls_back(env, monkeypatch):
    """Просьба не дошла до владельца (сбой Telegram): «передала» не говорим, отметка откатывается — повтор сразу."""
    from logbot.telegram import TelegramError

    real = env.tg.send_message

    async def flaky(chat_id, text, **kw):
        if chat_id == 111:
            raise TelegramError("sendMessage: 502")
        return await real(chat_id, text, **kw)

    monkeypatch.setattr(env.tg, "send_message", flaky)
    assert run(env.limit.on_ask("ask")) == access.T_LIMIT_ASK_FAILED
    last = env.tg.to(GUEST)[-1]
    assert last["text"] == access.T_LIMIT_ASK_FAILED and "lim:ask" in json.dumps(last["reply_markup"])
    assert env.limits.row(GUEST)["ask_at"] is None
    monkeypatch.setattr(env.tg, "send_message", real)
    assert run(env.limit.on_ask("ask")) == access.T_LIMIT_ASKED and len(env.tg.to(111)) == 1


def test_ask_without_owner_not_asked(tmp_path):
    """Владелец ещё не записан в control.db: просьбу некому передать — честный текст, отметки нет."""
    clock = Clock(DEC)
    c = Control(tmp_path / "control.db", clock=clock)
    tg = FakeTelegram()
    lim = GuestLimit(GUEST, Limits(c, clock=clock), tg, Persona(guest=True, country="de"))
    assert run(lim.on_ask("ask")) == access.T_LIMIT_ASK_FAILED
    assert c.limit_row(GUEST, "2026-12")["ask_at"] is None
    c.close()


def test_extend_when_pool_full_no_false_promise(tmp_path):
    """/extend при исчерпанном общем потолке $100: гостю не «можно продолжать», а честно — с 1-го числа."""
    from logbot.access import Desk, Gate
    from logbot.metrics import Metrics

    clock = Clock(DEC)
    c = Control(tmp_path / "control.db", clock=clock)
    c.admins_seed(111, "")  # LOG-40: OWNER_TELEGRAM_ID — только роль админа
    tg = FakeTelegram()
    lim = Limits(c, clock=clock)
    desk = Desk(Gate(Addressed(tg, c.owner_uid), c, timezone.utc, Metrics(c, b"k" * 32, clock=clock), clock=clock), lim)
    c.allow_add("guestnick")
    c.allow_bind("guestnick", GUEST)
    c.limit_row(GUEST, "2026-12")
    c.limit_block(GUEST)
    c.spend_add(GUEST, "2026-12", 20.5)
    c.spend_add(333, "2026-12", 80)  # другие гости добрали потолок
    assert lim.pool_full()
    out = run(desk.extend("@guestnick"))
    assert out.endswith(texts.EXTENDED_POOL.format(pool=limits.POOL_MONTH_USD))
    msg = tg.to(GUEST)[-1]["text"]
    assert msg == access.T_LIMIT_EXTENDED_POOL and "Можно продолжать" not in msg
    assert lim.state(GUEST) == "pool"  # следующее сообщение гостя — тот же текст об окончании, без противоречия
    c.close()


def test_ask_nick_guest_gets_word(env):
    """Гость по нику (без заявки): слово генерируется при первой просьбе и дальше то же."""
    run(env.limit.on_ask("ask"))
    w1 = env.control.limit_word(GUEST, access.new_word)
    assert w1 and env.control.uid_by_word(w1) == GUEST
    assert env.control.limit_word(GUEST, access.new_word) == w1


def test_extend_by_word_and_nick(tmp_path):
    from logbot.access import Desk, Gate
    from logbot.metrics import Metrics

    clock = Clock(DEC)
    c = Control(tmp_path / "control.db", clock=clock)
    c.admins_seed(111, "")  # LOG-40: OWNER_TELEGRAM_ID — только роль админа
    tg = FakeTelegram()
    m = Metrics(c, b"k" * 32, clock=clock)
    lim = Limits(c, clock=clock)
    desk = Desk(Gate(Addressed(tg, c.owner_uid), c, timezone.utc, m, clock=clock), lim)
    c.allow_add("guestnick")
    c.allow_bind("guestnick", GUEST)
    c.limit_row(GUEST, "2026-12")
    c.limit_block(GUEST)
    c.spend_add(GUEST, "2026-12", 20.5)
    word = c.limit_word(GUEST, access.new_word)
    assert run(desk.extend("")) == texts.EXTEND_USAGE
    assert run(desk.extend("нетакого")) == texts.EXTEND_MISSING.format(word="нетакого")
    out = run(desk.extend(word))
    assert out == texts.EXTENDED.format(word=word, allowance=40, spent=20.5)
    assert not lim.blocked(GUEST) and lim.allowance(GUEST) == 40
    assert tg.to(GUEST)[-1]["text"] == access.T_LIMIT_EXTENDED
    out = run(desk.extend("@GuestNick"))
    assert out.startswith(texts.EXTENDED.format(word=word, allowance=60, spent=20.5)[:20]) and lim.allowance(GUEST) == 60
    who = m.who(GUEST)
    kinds = [(r["kind"], json.loads(r["props"])) for r in
             c.conn.execute("SELECT kind, props FROM events WHERE who=? ORDER BY seq", (who,))]
    assert kinds == [("limit_extended", {"via": "word"}), ("limit_extended", {"via": "nick"})]
    # кнопка без открытой просьбы (ask_at пуст) не продлевает, а называет итог
    assert run(desk.on_extend(word)) == texts.EXTEND_ALREADY.format(word=word, allowance=60, spent=20.5)
    assert lim.allowance(GUEST) == 60
    assert run(desk.extend("111")) == texts.EXTEND_MISSING.format(word="111")  # владельца не продлевают
    c.close()


def test_extend_button_double_click_once(tmp_path):
    """Двойное нажатие «Продлить» (два callback_query подряд): продление одно — лимит $40, не $60; второй ответ —
    фактический итог, гостю одно сообщение, метрика одна. Набранная /extend после этого по-прежнему даёт +$20."""
    from logbot.access import Desk, Gate
    from logbot.metrics import Metrics

    clock = Clock(DEC)
    c = Control(tmp_path / "control.db", clock=clock)
    c.admins_seed(111, "")  # LOG-40: OWNER_TELEGRAM_ID — только роль админа
    tg = FakeTelegram()
    m = Metrics(c, b"k" * 32, clock=clock)
    lim = Limits(c, clock=clock)
    desk = Desk(Gate(Addressed(tg, c.owner_uid), c, timezone.utc, m, clock=clock), lim)
    c.limit_row(GUEST, "2026-12")
    c.limit_block(GUEST)
    c.spend_add(GUEST, "2026-12", 20.5)
    word = c.limit_word(GUEST, access.new_word)
    assert c.limit_ask(GUEST, limits.ASK_EVERY)
    first = run(desk.on_extend(word))
    assert first == texts.EXTENDED.format(word=word, allowance=40, spent=20.5)
    second = run(desk.on_extend(word))
    assert second == texts.EXTEND_ALREADY.format(word=word, allowance=40, spent=20.5)
    assert lim.allowance(GUEST) == 40 and not lim.blocked(GUEST)
    assert [x["text"] for x in tg.to(GUEST)] == [access.T_LIMIT_EXTENDED]
    n = c.conn.execute("SELECT count(*) FROM events WHERE kind='limit_extended'").fetchone()[0]
    assert n == 1
    assert run(desk.extend(word)).startswith(texts.EXTENDED.format(word=word, allowance=60, spent=20.5))
    assert lim.allowance(GUEST) == 60
    c.close()


def test_extend_owner_only(two_boxes):
    """/extend — команда владельца: у гостя её обработчика нет (UNSUPPORTED и не запись)."""
    from test_isolation import say

    b = two_boxes
    run(b.guest.bot.handle_update(say(GUEST, 1, text="/extend кедр")))
    run(b.guest.drain())
    assert b.tg.to(GUEST)[-1]["text"] == texts.view(b.guest.cfg.persona).UNSUPPORTED
    assert b.guest.db.one("SELECT count(*) AS n FROM entries")["n"] == 0


# --- ящик гостя: расшифровка в $20, вызовов после блока нет (эмбеддингов нет с этапа 5 LOG-26) ------

def test_transcribe_counted_with_usd(two_boxes):
    from test_isolation import say

    b = two_boxes
    b.tg.files["V1"] = b"voice-bytes"
    run(b.guest.bot.handle_update(say(GUEST, 1, voice={"file_id": "V1", "duration": 30})))
    run(b.guest.drain())
    run(b.guest.outbox.step())
    rows = {r["task"]: r for r in b.guest.db.q("SELECT * FROM usage")}
    assert rows["transcribe"]["usd"] > 0 and "embed" not in rows
    total = sum(r["usd"] or 0 for r in b.guest.db.q("SELECT usd FROM usage"))
    assert b.control.spend_of(GUEST, limits.month(b.shared.limits.clock())) == pytest.approx(total, abs=1e-6)


def test_admin_metered_like_guest(two_boxes):
    """LOG-40: расшифровка в ящике админа 111 считается, как у гостя: строка usage с ценой, трата месяца — его."""
    from test_isolation import say

    b = two_boxes
    b.tg.files["V1"] = b"owner-voice"
    run(b.owner.bot.handle_update(say(111, 1, voice={"file_id": "V1", "duration": 30})))
    run(b.owner.drain())
    run(b.owner.outbox.step())
    row = b.owner.db.one("SELECT * FROM usage WHERE task='transcribe'")
    assert row is not None and row["usd"] and b.owner.budget.spent() > 0
    assert b.control.conn.execute("SELECT count(*) FROM guest_spend WHERE uid=111").fetchone()[0] == 1


def test_transcribe_blocked_no_call(two_boxes):
    """Голос, пришедший до блока, при блоке не расшифровывается: вызова нет, попытки не растут, TRANSCRIBE_FAILED
    не шлётся."""
    from test_isolation import say

    b = two_boxes
    b.tg.files["V1"] = b"voice-before-block"
    run(b.guest.bot.handle_update(say(GUEST, 1, voice={"file_id": "V1", "duration": 30})))
    eid = b.guest.db.one("SELECT max(id) AS m FROM entries")["m"]
    b.guest.db.update_entry(eid, tr_next_at=0, created=time.time())  # моложе суток: подметание не трогает
    b.model.inputs.clear()
    b.control.limit_row(GUEST, limits.month(b.shared.limits.clock()))
    b.control.limit_block(GUEST)
    b.control.limit_notify(GUEST)
    b.guest.db.x("UPDATE entries SET tr_state='pending', text='' WHERE id=?", eid)
    run(b.guest.outbox.step())
    row = b.guest.db.entry(eid)
    assert row["tr_state"] == "pending" and row["tr_attempts"] == 0 and row["voice_path"]
    assert [k for k, _ in b.model.inputs] == []
    assert texts.TRANSCRIBE_FAILED not in [m["text"] for m in b.tg.to(GUEST)]


def test_no_model_calls_after_block(two_boxes):
    from test_isolation import say

    b = two_boxes
    b.control.limit_row(GUEST, limits.month(b.shared.limits.clock()))
    b.control.limit_block(GUEST)
    b.tg.files["V2"] = b"voice-after-block"
    run(b.guest.bot.handle_update(say(GUEST, 1, text="Длинная запись после блока про работу и дом")))
    run(b.guest.bot.handle_update(say(GUEST, 2, voice={"file_id": "V2", "duration": 30})))
    run(b.guest.drain())
    run(b.guest.echo.tick())
    run(b.guest.proactive.tick())
    run(b.guest.outbox.step())
    assert b.model.inputs == []
    assert b.guest.db.one("SELECT count(*) AS n FROM entries")["n"] == 0
    assert not list(b.guest.cfg.media_dir.rglob("*.ogg"))  # голос не скачан
    answers = [m["text"] for m in b.tg.to(GUEST)]
    assert answers[0] == access.T_LIMIT_REACHED and answers[1] == access.T_LIMIT_SHORT
    # владелец работает как раньше
    run(b.owner.bot.handle_update(say(111, 3, text="Запись владельца")))
    run(b.owner.drain())
    assert b.owner.db.one("SELECT count(*) AS n FROM entries")["n"] == 1


def test_crisis_fallback_after_block(two_boxes):
    from logbot import helplines
    from test_isolation import say

    b = two_boxes
    b.control.limit_row(GUEST, limits.month(b.shared.limits.clock()))
    b.control.limit_block(GUEST)
    run(b.guest.bot.handle_update(say(GUEST, 1, text="я " + memory.CRISIS_ROOTS[0])))
    run(b.guest.drain())
    assert b.tg.to(GUEST)[-1]["text"] == helplines.crisis_fallback(b.guest.cfg.persona)
    assert "8000 7773" in b.tg.to(GUEST)[-1]["text"] and b.model.inputs == []


def test_prices_have_source():
    import inspect

    src = inspect.getsource(openai_api)
    assert "developers.openai.com/api/docs/pricing" in src or "platform.openai.com/docs/pricing" in src
    assert openai_api.transcribe_estimate(1000) >= openai_api.TRANSCRIBE_USD_PER_MIN  # минимум минута
    assert openai_api.transcribe_cost({"seconds": 120}, 9.0) == pytest.approx(2 * openai_api.TRANSCRIBE_USD_PER_MIN)
    assert openai_api.transcribe_cost(None, 0.5) == 0.5
    assert not hasattr(openai_api, "embed_cost") and not hasattr(openai_api, "speech")  # LOG-26 этап 5


# --- LOG-26 этап 8: лимиты — горячие настройки control.db ---------------------------------------------------------

def test_hot_limits_defaults(env):
    assert limits.guest_month(env.control) == 20.0 and limits.pool_month(env.control) == 100.0
    assert env.limits.allowance(GUEST) == 20.0


def test_hot_limits_change_without_restart(env):
    env.spend(9.0)
    assert env.limits.state(GUEST) == "ok"
    env.control.set_setting(limits.GUEST_KEY, 10.0)  # тот же Limits, без пересборки
    assert env.limits.allowance(GUEST) == 10.0 and env.limits.state(GUEST) == "warn"
    with pytest.raises(LimitReached):
        env.spend(2.0)
    env.control.set_setting(limits.POOL_KEY, 5.0)
    assert env.limits.pool_full()


def test_hot_limits_bad_values_fall_back(env):
    for bad in ("20", True, 0, -1, 10_000, None):
        env.control.set_setting(limits.GUEST_KEY, bad)
        env.control.set_setting(limits.POOL_KEY, bad)
        assert limits.guest_month(env.control) == 20.0 and limits.pool_month(env.control) == 100.0


def test_view_reads_only(env):
    assert env.limits.view(GUEST) == "ok"
    assert env.control.limit_peek(GUEST) is None  # строка лимита не создана
    env.spend(17.0)
    assert env.limits.view(GUEST) == env.limits.state(GUEST) == "warn"
    env.control.limit_block(GUEST)
    assert env.limits.view(GUEST) == "blocked"


# --- LOG-45: доступ, расширенный админом -------------------------------------------------------------------------

def test_grant_adds_to_month_and_unblocks(env):
    """«Добавить разговоров»: +$ к лимиту месяца, блок снят, человек продолжает; с нового месяца прибавки нет."""
    env.spend(19.0)
    with pytest.raises(LimitReached):
        env.spend(2.0)
    run(env.limit.drain())
    assert env.limits.blocked(GUEST)
    assert env.limits.grant(GUEST, 10.0, 1) == (20.0, 30.0)
    assert not env.limits.blocked(GUEST) and env.limits.allowance(GUEST) == 30.0
    env.spend(5.0)  # продолжает: 24 из 30
    assert env.limits.spent(GUEST) == 24.0
    assert env.limits.grant(GUEST, 2.5, 1) == (30.0, 32.5)  # прибавки месяца суммируются
    row = env.control.access_row(GUEST)
    assert row["extra_usd"] == 12.5 and row["set_by"] == 1 and row["set_at"] == DEC
    env.clock.t = JAN
    assert env.limits.allowance(GUEST) == 20.0 and env.limits.extra(GUEST) == 0.0


def test_unlimited_bypasses_own_limit_not_pool(env):
    env.spend(10.0)
    assert env.limits.set_unlimited(GUEST, True, 1)
    assert not env.limits.set_unlimited(GUEST, True, 1)  # повтор ничего не меняет
    assert env.limits.unlimited(GUEST) and env.limits.allowance(GUEST) == math.inf
    env.spend(15.0)  # 25 > 20: личный лимит не действует, предупреждения 80 % и блока нет
    run(env.limit.drain())
    assert not env.limits.blocked(GUEST) and "limit_warn" not in env.kinds()
    assert env.limits.state(GUEST) == "ok" and env.limits.view(GUEST) == "unlimited"
    assert "inf" not in env.budget.spent_line()
    for uid in range(300, 304):  # общий потолок $100 действует и для безлимита
        env.control.spend_add(uid, "2026-12", 18.9)
    with pytest.raises(LimitReached) as e:
        env.spend(1.0)
    run(env.limit.drain())
    assert e.value.why == "pool" and not env.limits.blocked(GUEST)


def test_unlimited_off_restores_limit(env):
    env.spend(19.0)
    with pytest.raises(LimitReached):
        env.spend(2.0)
    run(env.limit.drain())
    assert env.limits.set_unlimited(GUEST, True, 1) and not env.limits.blocked(GUEST)  # включение снимает блок
    env.spend(6.0)
    assert env.limits.set_unlimited(GUEST, False, 2)
    assert env.control.access_row(GUEST)["set_by"] == 2
    assert env.limits.allowance(GUEST) == 20.0 and env.limits.view(GUEST) == "warn"
    with pytest.raises(LimitReached) as e:  # 25 > 20: снова блок по личному лимиту
        env.spend(0.5)
    run(env.limit.drain())
    assert e.value.why == "own" and env.limits.blocked(GUEST)


class Notify:
    """Подставной `heirs.Notify`: запоминает уведомления админам."""

    def __init__(self):
        self.sent = []

    async def deliver(self, kind, text, case_id=None, uid=None, tg=True, mail=True):
        self.sent.append((kind, text, uid))
        return True


def test_outlier_rule_once_a_day(env):
    """Безлимит тратит > 3 медиан остальных и больше обычного лимита — одно уведомление в день UTC; обычная трата и
    тяжёлая трата без безлимита — тишина."""
    notify = Notify()
    out = limits.Outliers(env.limits, notify, clock=env.clock)
    for uid, usd in ((300, 6.0), (301, 8.0), (302, 10.0)):  # медиана остальных $8 → порог max(24, 20)
        env.control.spend_add(uid, "2026-12", usd)
    env.control.spend_add(303, "2026-12", 40.0)  # тратит много, но без безлимита: не повод
    env.limits.set_unlimited(GUEST, True, 1)
    env.control.spend_add(GUEST, "2026-12", 21.0)  # больше лимита, но не больше 3 медиан
    assert run(out.step()) == 0 and notify.sent == []
    assert out.threshold(GUEST, env.control.spends("2026-12")) == (27.0, 9.0)  # с 303: медиана 9, порог 27
    env.control.spend_add(GUEST, "2026-12", 7.0)  # 28 > 27
    assert run(out.step()) == 1
    kind, text, uid = notify.sent[0]
    assert kind == "spend_outlier" and uid == GUEST
    word = env.control.limit_word(GUEST, access.new_word)
    assert text == texts.SPEND_OUTLIER.format(word=word, spent=28.0, median=9.0, ratio=limits.OUTLIER_RATIO,
                                              month=20.0)
    assert run(out.step()) == 0  # тот же день — не повторяется
    env.clock.t += 86400  # следующий день UTC — снова
    assert run(out.step()) == 1 and len(notify.sent) == 2
    env.limits.set_unlimited(GUEST, False, 1)
    env.clock.t += 86400
    assert run(out.step()) == 0  # безлимит выключен — уведомлений нет


def test_outlier_floor_alone(env):
    """Остальные не тратили: порог — обычный лимит гостя на месяц."""
    notify = Notify()
    out = limits.Outliers(env.limits, notify, clock=env.clock)
    env.limits.set_unlimited(GUEST, True, 1)
    env.control.spend_add(GUEST, "2026-12", 20.0)
    assert run(out.step()) == 0
    env.control.spend_add(GUEST, "2026-12", 0.5)
    assert run(out.step()) == 1


def test_outlier_few_others_no_median(env):
    """Тративших остальных меньше `reports.K_MIN`: правило то же, но в тексте нет ни медианы, ни порога выше
    обычного лимита — только трата безлимитного и обычный лимит."""
    notify = Notify()
    out = limits.Outliers(env.limits, notify, clock=env.clock)
    env.control.spend_add(300, "2026-12", 7.0)
    env.control.spend_add(301, "2026-12", 11.0)  # двое: медиана $9 выдала бы их траты, порог max(27, 20)
    env.limits.set_unlimited(GUEST, True, 1)
    env.control.spend_add(GUEST, "2026-12", 27.0)
    assert run(out.step()) == 0  # правило срабатывания прежнее: 27 не больше 27
    env.control.spend_add(GUEST, "2026-12", 1.0)
    assert run(out.step()) == 1
    word = env.control.limit_word(GUEST, access.new_word)
    text = notify.sent[0][1]
    assert text == texts.SPEND_OUTLIER_FEW.format(word=word, spent=28.0, month=20.0, k=reports.K_MIN)
    assert "9.00" not in text and "27.00" not in text


def test_conversations_estimate():
    assert limits.conversations(20.0) == round(20.0 / limits.CONVERSATION_USD)
    assert limits.conversations(-1) == 0
