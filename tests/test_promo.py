"""LOG-50: промокоды — нормализация, генерация, проверки, применение, лимит с запасом и прибавкой «в месяц»,
ведомость по коду, снятие у всех. LOG-51: N кода — ответы vetka, ведомость — ответы и $. LOG-52: «в месяц» — M личных
периодов от периода применения, граница — местная полночь начала периода (у гостей здесь пояс Asia/Nicosia, UTC+2)."""

import json
import math
from datetime import datetime, timezone

import pytest

from logbot import promo
from logbot.control import Control
from logbot.limits import GuestBudget, LimitReached, Limits
from logbot.db import Db
from logbot.metrics import Metrics
from fakes import Clock, ready_guest

GUEST, OTHER = 222, 333
DEC = datetime(2026, 12, 13, 12, tzinfo=timezone.utc).timestamp()
DEC_LAST = datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc).timestamp()
JAN = datetime(2027, 1, 1, 0, 30, tzinfo=timezone.utc).timestamp()
FEB = datetime(2027, 2, 2, 12, tzinfo=timezone.utc).timestamp()
# LOG-52: личный период от согласия 13.12 (Никосия): 0 — до 12.01, 1 — до 11.02, 2 — дальше
P0_LAST = datetime(2027, 1, 11, 21, 59, tzinfo=timezone.utc).timestamp()  # 23:59 11.01 в Никосии
P1 = datetime(2027, 1, 11, 22, 30, tzinfo=timezone.utc).timestamp()  # 00:30 12.01 в Никосии
P2 = datetime(2027, 2, 11, 12, tzinfo=timezone.utc).timestamp()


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


def test_count_kept_whole_in_answers(env):
    """Применение хранит N целым — это ответы vetka как есть, без перевода в $ (LOG-51)."""
    cid = env.code(convs=10)
    assert env.promo.apply(GUEST, "abc234", "chat").status == "stock"
    use = env.control.promo_use(cid, GUEST)
    assert use["convs"] == 10 and isinstance(use["convs"], int) and use["until_month"] == promo.FOREVER
    assert env.limits.stock_left(GUEST) == 10
    env.control.promo_edit(cid, note="", convs=50, months=0, max_uses=None, until_day=None, new_only=False)
    assert env.control.promo_use(cid, GUEST)["convs"] == 10  # правка кода применённое не меняет
    assert not hasattr(promo, "usd_of")

def test_same_code_twice(env):
    env.code()
    assert env.promo.apply(GUEST, "ABC234", "link").ok
    res = env.promo.apply(GUEST, "abc234", "chat")
    assert res.status == "already" and env.control.promo_by_norm("abc234")["uses"] == 1
    assert env.limits.stock_left(GUEST) == 10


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


def test_stock_after_period_answers(env):
    """Запас тратится только после ответов периода; $ вызова делится в ведомость кода."""
    g = env.limits.answers_month()
    env.limits.charge(GUEST, g - 1, 0.3)
    env.code(convs=10)
    env.promo.apply(GUEST, "abc234", "chat")
    assert env.limits.answers_allowance(GUEST) == g + 10
    assert env.limits.cap_usd(GUEST) == pytest.approx(env.limits.cap_month() * (g + 10) / g)
    env.limits.charge(GUEST, 1, 0.2)
    assert env.control.promo_drawn(GUEST) == {}  # ещё ответы месяца
    env.limits.charge(GUEST, 3, 0.9)  # итоги за месяц — 3 ответа из запаса
    assert env.control.promo_drawn(GUEST) == {1: 3}
    assert env.control.promo_draws_by_code("2026-12") == {1: (3, pytest.approx(0.9))}
    assert env.limits.stock_left(GUEST) == 7
    assert env.limits.answers_allowance(GUEST) == g + 10
    assert env.limits.left_percent(GUEST) == 0 and env.limits.stock_percent(GUEST) == 70

def test_apply_unblocks(env, tmp_path):
    g = env.limits.answers_month()
    budget = GuestBudget(Db(tmp_path / "log.db"), GUEST, env.limits, clock=env.clock)
    env.limits.charge(GUEST, g)
    with pytest.raises(LimitReached):
        budget.reserve(0.1)
    assert env.limits.blocked(GUEST)
    env.code(convs=10)
    assert env.promo.apply(GUEST, "abc234", "chat").ok
    assert not env.limits.blocked(GUEST)
    budget.reserve(0.1)  # ответы снова есть

def test_stock_carries_over_period(env):
    """Запас без срока: остаток переходит в следующий личный период, граница — местная полночь, а не 1-е число."""
    g = env.limits.answers_month()
    env.code(convs=10)
    env.promo.apply(GUEST, "abc234", "chat")
    env.clock.t = JAN  # новый календарный месяц — период тот же
    env.limits.charge(GUEST, g + 2)
    env.clock.t = P0_LAST  # 23:59 11.01 в Никосии — из запаса ушло 2
    assert env.control.promo_drawn(GUEST, 0) == {1: 2} and env.limits.period(GUEST) == 0
    env.clock.t = P1  # 00:30 12.01 в Никосии — новый период: снова ответы периода, запаса осталось 8
    assert env.limits.period(GUEST) == 1
    assert env.limits.answers_spent(GUEST) == 0 and env.limits.stock_left(GUEST) == 8
    assert env.limits.answers_allowance(GUEST) == g + 8
    assert env.limits.left_percent(GUEST) == 100
    env.limits.charge(GUEST, g + 8)
    assert env.limits.stock_left(GUEST) == 0 and env.limits.answers_allowance(GUEST) == g + 8
    assert env.control.promo_drawn(GUEST, 1) == {1: 8} and env.control.promo_draws_by_code("2027-01") == {1: (10, 0.0)}

def test_monthly_for_m_periods(env):
    """«В месяц» на M = 2: период применения и следующий (ответ владельца 1А), календарный месяц не важен."""
    env.code(kind="monthly", convs=5, months=2)
    assert env.promo.apply(GUEST, "abc234", "chat").status == "monthly"
    use = env.control.promo_use(1, GUEST)
    assert (use["from_month"], use["until_month"]) == ("2026-12", "2027-01")  # месяцы — для истории
    cyc = env.control.promo_uses_of(GUEST)[0]
    assert (cyc["from_period"], cyc["until_period"]) == (0, 1)
    g = env.limits.answers_month()
    assert env.limits.month_answers(GUEST) == g + 5
    env.clock.t = FEB  # февраль, но период 1 ещё идёт
    assert env.limits.month_answers(GUEST) == g + 5
    env.clock.t = P2
    assert env.limits.month_answers(GUEST) == g

def test_monthly_applied_late_counts_from_own_period(env):
    """Применён во втором периоде — действует со второго по M-й от него."""
    env.code(kind="monthly", convs=5, months=1)
    env.clock.t = P1
    env.promo.apply(GUEST, "abc234", "chat")
    assert env.limits.month_bonus(GUEST) == 5
    env.clock.t = P2
    assert env.limits.month_bonus(GUEST) == 0

def test_monthly_next_period_not_accumulated(env):
    """Прибавка «в месяц» не копится: остаток периода в следующий не переходит."""
    env.code(kind="monthly", convs=5, months=3)
    env.promo.apply(GUEST, "abc234", "chat")
    g = env.limits.answers_month()
    env.clock.t = P0_LAST
    env.limits.charge(GUEST, g + 2)
    assert env.control.promo_drawn(GUEST, 0) == {1: 2}
    env.clock.t = P1
    assert env.limits.answers_allowance(GUEST) == g + 5

def test_stacking(env):
    """Запасы складываются, из прибавок «в месяц» действует большая; расход — на код с большей прибавкой."""
    env.code("STOCK2", convs=10)
    env.code("STOCK3", convs=5)
    env.code("MONTH2", kind="monthly", convs=5, months=1)
    env.code("MONTH3", kind="monthly", convs=15, months=1)
    for c in ("stock2", "stock3", "month2", "month3"):
        assert env.promo.apply(GUEST, c, "chat").ok
    g = env.limits.answers_month()
    assert env.limits.stock_left(GUEST) == 15
    assert env.limits.month_bonus(GUEST) == 15
    assert env.limits.answers_allowance(GUEST) == g + 30
    env.limits.charge(GUEST, g + 15 + 12)  # месяц, прибавка «в месяц», потом запасы по порядку
    assert env.control.promo_drawn(GUEST) == {4: 15, 1: 10, 2: 2}

def test_unlimited_does_not_draw(env):
    env.code(convs=10)
    env.promo.apply(GUEST, "abc234", "chat")
    env.limits.set_unlimited(GUEST, True, 1)
    env.limits.charge(GUEST, 250, 5.0)
    assert env.control.promo_drawn(GUEST) == {} and env.limits.stock_left(GUEST) == 10
    assert env.limits.answers_allowance(GUEST) == math.inf and env.limits.answers_spent(GUEST) == 250

def test_pool_threshold_does_not_stop(env, tmp_path):
    """LOG-51 (ответ 1Б): общий порог только предупреждает — человек с кодом тратит дальше."""
    env.code(convs=10)
    env.promo.apply(GUEST, "abc234", "chat")
    env.control.spend_add(OTHER, "2026-12", env.limits.pool_warn() + 1)
    budget = GuestBudget(Db(tmp_path / "log.db"), GUEST, env.limits, clock=env.clock)
    budget.reserve(0.01)

def test_edit_keeps_old_uses(env):
    cid = env.code(convs=10)
    env.promo.apply(GUEST, "abc234", "chat")
    env.control.promo_edit(cid, "друг", 50, 0, 1, None, True)
    assert env.limits.stock_left(GUEST) == 10  # правка не трогает уже применённое
    assert env.promo.apply(OTHER, "abc234", "chat").status in ("used_up", "not_new")
    env.control.promo_set_active(cid, False)
    assert env.limits.stock_left(GUEST) == 10  # выключение — тоже


def test_revoke_all(env):
    g = env.limits.answers_month()
    cid = env.code(convs=10)
    env.promo.apply(GUEST, "abc234", "chat")
    env.promo.apply(OTHER, "abc234", "chat")
    env.limits.charge(GUEST, g + 2)
    assert env.promo.revoke_all(cid) == [GUEST, OTHER]
    assert env.limits.stock_left(GUEST) == 0 and env.limits.stock_percent(GUEST) is None
    assert env.limits.answers_allowance(GUEST) == g + 2  # потраченное остаётся потраченным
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


def test_promo_draws_by_calendar_month(env):
    """Расход по коду в админке — за календарный месяц UTC списания (решение LOG-50), хотя ответы считаются по личным
    периодам: списание в декабре не попадает в январь, январское — только в январь."""
    env.code(convs=10)
    for uid in (GUEST, OTHER):
        env.promo.apply(uid, "abc234", "chat")
        env.limits.charge(uid, env.limits.answers_month() + 2, 0.6)
    n, usd = env.control.promo_draws_by_code("2026-12")[1]
    assert n == 4 and usd > 0
    env.clock.t = P1  # январь UTC и новый личный период
    env.limits.charge(GUEST, env.limits.answers_month() + 1)
    assert env.control.promo_draws_by_code("2027-01") == {1: (1, 0.0)}
    assert env.control.promo_draws_by_code("2026-12")[1][0] == 4
    assert env.control.promo_drawn(GUEST) == {1: 3}  # остаток запаса — по всем месяцам
