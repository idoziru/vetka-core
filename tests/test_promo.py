"""LOG-50: промокоды — нормализация, генерация, проверки, применение, лимит с запасом и прибавкой «в месяц»,
ведомость по коду, граница месяца UTC, снятие у всех."""

import json
import math
from datetime import datetime, timezone

import pytest

from logbot import promo
from logbot.control import Control
from logbot.limits import CONVERSATION_USD, GuestBudget, LimitReached, Limits
from logbot.db import Db
from logbot.metrics import Metrics
from fakes import Clock, ready_guest

GUEST, OTHER = 222, 333
DEC = datetime(2026, 12, 13, 12, tzinfo=timezone.utc).timestamp()
DEC_LAST = datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc).timestamp()
JAN = datetime(2027, 1, 1, 0, 30, tzinfo=timezone.utc).timestamp()
FEB = datetime(2027, 2, 2, 12, tzinfo=timezone.utc).timestamp()


class Env:
    def __init__(self, tmp_path, metrics=True):
        self.clock = Clock(DEC)
        self.control = Control(tmp_path / "control.db", clock=self.clock)
        self.control.admins_seed(111, "")
        self.limits = Limits(self.control, clock=self.clock)
        self.metrics = Metrics(self.control, b"k" * 32, clock=self.clock) if metrics else None
        self.promo = promo.Promo(self.control, self.limits, self.metrics, clock=self.clock)
        for uid in (GUEST, OTHER):
            ready_guest(self.control, uid)

    def code(self, code="ABC234", kind="stock", convs=10, months=0, max_uses=None, until_day=None, new_only=False):
        return self.control.promo_create(code, promo.norm(code), "блогер", kind, convs, months, max_uses, until_day,
                                         new_only, 1)

    def events(self, kind="promo_applied"):
        return [json.loads(e["props"]) for e in self.control.events() if e["kind"] == kind]


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.control.close()


def test_norm_case():
    assert promo.norm(" AbC234 ") == "abc234"
    assert promo.norm("Ёлка") == "елка" and promo.norm("ЕЛКА") == "елка"
    assert promo.norm("ab") is None and promo.norm("a" * 13) is None
    assert promo.norm("abc 234") is None and promo.norm("abc-234") is None and promo.norm(None) is None


def test_generate_alphabet():
    seen = set()
    for _ in range(200):
        code = promo.generate(lambda n: False)
        assert len(code) == promo.GEN_LEN and set(code) <= set(promo.ALPHABET)
        seen |= set(code)
    assert not seen & set("01OI")
    taken = {"x"}
    assert promo.generate(lambda n: n in taken)
    with pytest.raises(RuntimeError):
        promo.generate(lambda n: True)


def test_cyrillic_no_link():
    assert promo.linkable("ABC234") and promo.linkable("vesna")
    assert not promo.linkable("кедр") and not promo.linkable("abc_1")


def test_add_months():
    assert promo.add_months("2026-12", 1) == "2027-01" and promo.add_months("2026-12", 0) == "2026-12"
    assert promo.add_months("2027-01", 13) == "2028-02"


def test_count_kept_whole_converted_in_one_place(env, monkeypatch):
    """Применение хранит N целым; в $ его переводит только `promo.usd_of` по текущей оценке цены разговора."""
    cid = env.code(convs=10)
    assert env.promo.apply(GUEST, "abc234", "chat").status == "stock"
    use = env.control.promo_use(cid, GUEST)
    assert use["convs"] == 10 and isinstance(use["convs"], int) and use["until_month"] == promo.FOREVER
    assert env.limits.stock_left(GUEST) == promo.usd_of(10) == round(10 * CONVERSATION_USD, 2)
    env.control.promo_edit(cid, note="", convs=50, months=0, max_uses=None, until_day=None, new_only=False)
    assert env.control.promo_use(cid, GUEST)["convs"] == 10  # правка кода применённое не меняет
    monkeypatch.setattr("logbot.limits.CONVERSATION_USD", 1.0)  # единица меняется в одном месте
    assert env.limits.stock_left(GUEST) == 10.0


def test_same_code_twice(env):
    env.code()
    assert env.promo.apply(GUEST, "ABC234", "link").ok
    res = env.promo.apply(GUEST, "abc234", "chat")
    assert res.status == "already" and env.control.promo_by_norm("abc234")["uses"] == 1
    assert env.limits.stock_left(GUEST) == 2.0


def test_reply_statuses(env):
    env.code("OFF234")
    env.control.promo_set_active(env.control.promo_by_norm("off234")["id"], False)
    env.code("OLD234", until_day="2026-12-12")
    env.code("TODAY2", until_day="2026-12-13")
    assert env.promo.apply(GUEST, "off234", "chat").status == "off"
    assert env.promo.apply(GUEST, "old234", "chat").status == "expired"
    assert env.promo.apply(GUEST, "today2", "chat").ok  # последний день включительно
    assert env.promo.apply(GUEST, "nope99", "link").status == "unknown"


def test_max_uses(env):
    env.code(max_uses=1)
    assert env.promo.apply(GUEST, "abc234", "chat").ok
    assert env.promo.apply(OTHER, "abc234", "chat").status == "used_up"
    assert env.control.promo_by_norm("abc234")["uses"] == 1


def test_until_day(env):
    env.code(until_day="2026-12-31")
    env.clock.t = JAN
    assert env.promo.apply(GUEST, "abc234", "chat").status == "expired"


def test_new_only(env):
    env.code(new_only=True)
    env.metrics.entry(OTHER, "text")  # у OTHER уже есть первая запись
    assert env.promo.apply(OTHER, "abc234", "chat").status == "not_new"
    assert env.promo.apply(GUEST, "abc234", "chat").ok  # допущен, но записей ещё нет — новый


def test_tries_limit(env):
    env.code()
    for _ in range(promo.TRIES_DAY):
        assert env.promo.apply(GUEST, "zzz999", "link").status == "unknown"
    assert env.promo.apply(GUEST, "abc234", "link").status == "try_later"
    assert env.promo.apply(GUEST, "abc234", "chat", guard=False).ok  # слово в чате сюда приходит уже найденным
    env.clock.t = JAN
    assert env.control.promo_tries(GUEST, promo.day_of(JAN)) == 0


def test_metric_by_pseudonym(env):
    env.code("Кедр")
    env.promo.apply(GUEST, "кедр", "app")
    assert env.events() == [{"code": "кедр", "type": "stock", "via": "app"}]
    assert str(GUEST) not in json.dumps([dict(e) for e in env.control.events()])


def test_stock_after_month(env):
    """Запас тратится только после разговоров месяца; блок снимается при применении."""
    g = env.limits.guest_month()
    env.limits.add(GUEST, g - 1)
    env.code(convs=10)  # $2
    env.promo.apply(GUEST, "abc234", "chat")
    assert env.limits.allowance(GUEST) == pytest.approx(g + 2)
    env.limits.add(GUEST, 0.5)
    assert env.control.promo_drawn(GUEST) == {}  # ещё разговоры месяца
    env.limits.add(GUEST, 1.0)
    assert env.control.promo_drawn(GUEST) == {1: pytest.approx(0.5)}
    assert env.limits.stock_left(GUEST) == pytest.approx(1.5)
    assert env.limits.allowance(GUEST) == pytest.approx(g + 2)
    assert env.limits.left_percent(GUEST) == 0 and env.limits.stock_percent(GUEST) == 75


def test_apply_unblocks(env, tmp_path):
    g = env.limits.guest_month()
    budget = GuestBudget(Db(tmp_path / "log.db"), GUEST, env.limits, clock=env.clock)
    env.limits.add(GUEST, g)
    with pytest.raises(LimitReached):
        budget.reserve(0.1)
    assert env.limits.blocked(GUEST)
    env.code(convs=10)
    assert env.promo.apply(GUEST, "abc234", "chat").ok
    assert not env.limits.blocked(GUEST)
    budget.reserve(0.1)  # разговоры снова есть


def test_stock_carries_over_month_utc(env):
    g = env.limits.guest_month()
    env.code(convs=10)
    env.promo.apply(GUEST, "abc234", "chat")
    env.clock.t = DEC_LAST
    env.limits.add(GUEST, g + 0.5)  # 23:59 31.12 — из запаса ушло 0.5
    assert env.control.promo_drawn(GUEST, "2026-12") == {1: pytest.approx(0.5)}
    env.clock.t = JAN  # 00:30 1.01 — новый месяц: снова разговоры месяца, запаса осталось 1.5
    assert env.limits.spent(GUEST) == 0 and env.limits.stock_left(GUEST) == pytest.approx(1.5)
    assert env.limits.allowance(GUEST) == pytest.approx(g + 1.5)
    assert env.limits.left_percent(GUEST) == 100
    env.limits.add(GUEST, g + 1.5)
    assert env.limits.stock_left(GUEST) == 0 and env.limits.allowance(GUEST) == pytest.approx(g + 1.5)
    assert env.control.promo_spend_by_code("2027-01") == {1: pytest.approx(1.5)}


def test_monthly_until_month_m(env):
    env.code(kind="monthly", convs=5, months=2)  # $1 в месяц: декабрь и январь
    assert env.promo.apply(GUEST, "abc234", "chat").status == "monthly"
    use = env.control.promo_use(1, GUEST)
    assert (use["from_month"], use["until_month"]) == ("2026-12", "2027-01")
    g = env.limits.guest_month()
    assert env.limits.month_limit(GUEST) == pytest.approx(g + 1)
    env.clock.t = JAN
    assert env.limits.month_limit(GUEST) == pytest.approx(g + 1)
    env.clock.t = FEB
    assert env.limits.month_limit(GUEST) == pytest.approx(g)


def test_monthly_next_month_utc(env):
    """Прибавка «в месяц» не копится: остаток декабря в январь не переходит."""
    env.code(kind="monthly", convs=5, months=3)
    env.promo.apply(GUEST, "abc234", "chat")
    g = env.limits.guest_month()
    env.clock.t = DEC_LAST
    env.limits.add(GUEST, g + 0.4)
    assert env.control.promo_drawn(GUEST, "2026-12") == {1: pytest.approx(0.4)}
    env.clock.t = JAN
    assert env.limits.allowance(GUEST) == pytest.approx(g + 1)


def test_stacking(env):
    """Запасы складываются, из прибавок «в месяц» действует большая; расход — на код с большей прибавкой."""
    env.code("STOCK2", convs=10)
    env.code("STOCK3", convs=5)
    env.code("MONTH2", kind="monthly", convs=5, months=1)
    env.code("MONTH3", kind="monthly", convs=15, months=1)
    for c in ("stock2", "stock3", "month2", "month3"):
        assert env.promo.apply(GUEST, c, "chat").ok
    g = env.limits.guest_month()
    assert env.limits.stock_left(GUEST) == pytest.approx(3.0)
    assert env.limits.month_bonus(GUEST) == pytest.approx(3.0)
    assert env.limits.allowance(GUEST) == pytest.approx(g + 6)
    env.limits.add(GUEST, g + 3 + 2.5)  # месяц, прибавка «в месяц», потом запасы по порядку
    assert env.control.promo_drawn(GUEST) == {4: pytest.approx(3.0), 1: pytest.approx(2.0), 2: pytest.approx(0.5)}


def test_unlimited_does_not_draw(env):
    env.code(convs=10)
    env.promo.apply(GUEST, "abc234", "chat")
    env.control.access_unlimited(GUEST, True, 1, "2026-12")
    env.limits.add(GUEST, 50)
    assert env.control.promo_drawn(GUEST) == {} and env.limits.stock_left(GUEST) == 2.0
    assert env.limits.allowance(GUEST) == math.inf


def test_pool_cap_still_applies(env, tmp_path):
    env.code(convs=10)
    env.promo.apply(GUEST, "abc234", "chat")
    env.control.spend_add(OTHER, "2026-12", env.limits.pool_month())
    budget = GuestBudget(Db(tmp_path / "log.db"), GUEST, env.limits, clock=env.clock)
    with pytest.raises(LimitReached) as e:
        budget.reserve(0.01)
    assert e.value.why == "pool"


def test_edit_keeps_old_uses(env):
    cid = env.code(convs=10)
    env.promo.apply(GUEST, "abc234", "chat")
    env.control.promo_edit(cid, "друг", 50, 0, 1, None, True)
    assert env.limits.stock_left(GUEST) == 2.0  # правка не трогает уже применённое
    assert env.promo.apply(OTHER, "abc234", "chat").status in ("used_up", "not_new")
    env.control.promo_set_active(cid, False)
    assert env.limits.stock_left(GUEST) == 2.0  # выключение — тоже


def test_revoke_all(env):
    g = env.limits.guest_month()
    cid = env.code(convs=10)
    env.promo.apply(GUEST, "abc234", "chat")
    env.promo.apply(OTHER, "abc234", "chat")
    env.limits.add(GUEST, g + 0.5)
    assert env.promo.revoke_all(cid) == [GUEST, OTHER]
    assert env.limits.stock_left(GUEST) == 0 and env.limits.stock_percent(GUEST) is None
    assert env.limits.allowance(GUEST) == pytest.approx(g + 0.5)  # потраченное остаётся потраченным
    assert not env.control.promo_get(cid)["active"] and env.promo.revoke_all(cid) == []
    assert env.promo.apply(GUEST, "abc234", "chat").status == "revoked"


def test_pending(env):
    env.code()
    newbie = 444
    assert env.promo.hold(newbie, "ABC234")["norm"] == "abc234"
    assert env.promo.hold(newbie, "nope99") is None
    ready_guest(env.control, newbie)
    res = env.promo.take_pending(newbie)
    assert res.ok and env.events()[-1]["via"] == "pending"
    assert env.promo.take_pending(newbie) is None


def test_promo_spend_month(env):
    env.code(convs=10)
    for uid in (GUEST, OTHER):
        env.promo.apply(uid, "abc234", "chat")
        env.limits.add(uid, env.limits.guest_month() + 0.4)
    assert env.control.promo_spend_by_code("2026-12") == {1: pytest.approx(0.8)}
    assert env.control.promo_spend_by_code("2027-01") == {}
