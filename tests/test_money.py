"""LOG-78/LOG-88: страница «Все траты» (бывшая «Деньги») — итог месяца, повторяющиеся, годовые и разовые суммы, правка одного месяца, валюта и курс,
сверка со счетами, скрытые суммы и вычитание, счёт Google (нет данных, задержка, налог и кредиты), журнал, деление трат
ИИ по поставщикам. Тексты — заглушки поведения (`money._T`), формулировки проверяет закрытый `tests/`."""

import json
import re
import sqlite3
from datetime import datetime, timezone
from html import escape
from itertools import product

import pytest

from logbot import admin, money, reports, tee
from logbot.control import GONE_UID, Control
from logbot.journal import Journal
from logbot.limits import Limits
from logbot.money import CloudFeed, Money, month_name
from logbot.usage import Recorder, provider_of
from fakes import Clock, run
from teefake import FakeCloud, FakeLauncher
from test_admin import Env

T0 = datetime(2027, 2, 18, 10, 0, tzinfo=timezone.utc).timestamp()
DEC, JAN, FEB = "2026-12", "2027-01", "2027-02"
T = money._T


@pytest.fixture
def mn(tmp_path):
    clock = Clock(T0)
    control = Control(tmp_path / "control.db", clock=clock)
    control.admins_seed(111, "owner@example.org")
    yield Money(control, Journal(control.conn, clock), clock)
    control.close()


@pytest.fixture
def env(cfg, tg, monkeypatch):
    e = Env(cfg, tg, monkeypatch)
    e.clock.t = T0
    yield e
    e.close()


def people(m: Money, month: str, claude, voice=()) -> None:
    """Траты людей: суммы на Claude и на расшифровку по человеку — как их пишут `Limits`, `Metrics` и `ai_sink`."""
    for i, usd in enumerate(claude):
        m.control.spend_add(500 + i, month, usd)
        m.control.cost_add(f"w{i}", month, "ai", usd)
        m.control.ai_add(month, "people", "anthropic", usd)
    for i, usd in enumerate(voice):
        m.control.spend_add(500 + i, month, usd)
        m.control.cost_add(f"w{i}", month, "transcribe", usd)
        m.control.ai_add(month, "people", "openai", usd)


def cloud(lines, as_of="2027-02-17", made=T0, shared=False) -> dict:
    return {"made": str(int(made)), "as_of": as_of, "shared": shared, "lines": [
        dict(zip(("month", "service", "currency", "amount", "usd"), x)) for x in lines]}


def cents(v, key: str):
    return next((x.cents for x in v.lines if x.key == key), "нет строки")


# --- строки админа ------------------------------------------------------------------------------------------------
def test_total_is_sum_of_lines(mn):
    people(mn, FEB, (10, 5, 3), (1, 1, 1))
    mn.control.ai_add(FEB, "self", "anthropic", 2.5)
    mn.control.ai_add(FEB, "service", "openai", .25)
    mn.cloud_save(cloud([(FEB, "Compute Engine", "USD", 60, 60), (FEB, "#tax", "USD", 11.4, 11.4)]))
    a = mn.add("Почта", "month", JAN, 2000, "USD", None, 1)
    v = mn.view(FEB)
    assert (cents(v, "people"), cents(v, "extra"), v.google.cents, cents(v, f"item:{a['id']}")) == (2100, 275, 7140, 2000)
    assert v.total == sum(x.cents for x in v.lines) == 2100 + 275 + 7140 + 2000 and v.ai == 2375 and v.rest == 2000


def test_repeating_sum_until_changed_and_one_month_override(mn):
    i = mn.add("Cloudflare", "month", DEC, 500, "USD", None, 1)["id"]
    assert [mn.value(mn.item(i), m)["usd"] for m in (DEC, JAN, FEB)] == [500] * 3
    assert mn.value(mn.item(i), "2026-11") is None  # до первого месяца строки нет
    assert mn.change(i, JAN, True, 900, "USD", None, 1) is None  # только январь
    assert [mn.value(mn.item(i), m)["usd"] for m in (DEC, JAN, FEB)] == [500, 900, 500]
    mn.change(i, FEB, False, 700, "USD", None, 1)
    assert [mn.value(mn.item(i), m)["usd"] for m in (DEC, JAN, FEB)] == [500, 900, 700]
    assert mn.change(i, DEC, False, 600, "USD", None, 1) == FEB  # действует до февраля: там своя сумма
    assert [mn.value(mn.item(i), m)["usd"] for m in (DEC, JAN, FEB)] == [600, 900, 700]
    mn.clear(i, JAN, 1)
    assert [mn.value(mn.item(i), m)["usd"] for m in (DEC, JAN, FEB)] == [600, 600, 700]
    with pytest.raises(money.Error, match="same"):
        mn.clear(i, JAN, 1)


def test_year_is_twelfth_and_once_is_one_month(mn):
    y = mn.add("Домен", "year", DEC, 12000, "USD", None, 1)
    o = mn.add("Логотип", "once", JAN, 5000, "USD", None, 1)
    assert [mn.view(m).rest for m in (DEC, JAN, FEB)] == [1000, 6000, 1000]
    mn.change(y["id"], FEB, True, 300, "USD", None, 1)  # правка месяца у годовой — сумма месяца, без 1/12
    assert mn.view(FEB).rest == 300
    mn.change(o["id"], "", False, 7000, "USD", None, 1)  # разовая правится в своём месяце
    assert [mn.view(m).rest for m in (DEC, JAN, FEB)] == [1000, 8000, 300]


def test_currency_and_rate(mn):
    e = mn.add("Хостинг", "month", FEB, 920, "EUR", .92, 1)
    r = mn.add("Реклама", "once", FEB, 800000, "RUB", 80.0, 1)
    v = mn.view(FEB)
    assert (cents(v, f"item:{e['id']}"), cents(v, f"item:{r['id']}")) == (1000, 10000)
    src = next(x.source for x in v.lines if x.key == f"item:{e['id']}")
    assert (src["cents"], src["currency"], src["rate"]) == (920, "EUR", .92)
    for args, why in (((100, "EUR", None), "rate"), ((100, "EUR", 0.0), "rate"), ((100, "GBP", 1.0), "currency"),
                      ((None, "USD", None), "sum"), ((-5, "USD", None), "sum")):
        with pytest.raises(money.Error, match=why):
            mn.add("x", "month", FEB, *args, by=1)
    assert mn.change(e["id"], FEB, False, 1000, "USD", 5.0, 1) is None and mn.view(FEB).rest == 11000  # у доллара курс 1


@pytest.mark.parametrize("raw,want", [("12.50", 12.5), ("1 250,5", 1250.5), ("1\u00a0000", 1000.0), ("", None), ("-3", None),
                                      ("1e5", None), ("nan", None), ("1.2.3", None), ("0", 0.0)])
def test_number(raw, want):
    assert money.number(raw) == want


def test_old_months_can_be_filled_but_not_future(mn):
    assert mn.months()[-1] == FEB
    mn.add("Старое", "once", "2026-03", 100, "USD", None, 1)
    assert mn.months()[0] == "2026-03" and mn.view("2026-03").total == 100 and len(mn.months()) == 12
    for bad in ("2027-03", "2025-01", "2027-13", "", "x"):
        with pytest.raises(money.Error, match="month"):
            mn.add("Плохой месяц", "month", bad, 1, "USD", None, 1)


def test_seed_once(mn):
    assert mn.seed(["Письма", "Облако"]) == 2 and mn.seed(["Письма", "Облако"]) == 0
    assert [(i["name"], mn.value(i, DEC)["usd"]) for i in mn.items()] == [("Письма", 0), ("Облако", 0)]
    mn.remove(mn.items()[0]["id"], 1)
    assert mn.seed(["Письма", "Облако"]) == 0 and len(mn.items()) == 1  # удалённая не возвращается
    assert {r["actor"] for r in mn.journal.rows() if r["action"] == "money_add"} == {"vetka"}


# --- журнал ---------------------------------------------------------------------------------------------------------
def test_every_edit_is_in_journal_with_before_and_after(mn):
    i = mn.add("Почта", "month", DEC, 2000, "USD", None, 1)["id"]
    mn.change(i, JAN, False, 2500, "EUR", .9, 2)
    mn.change(i, FEB, True, 100, "USD", None, 1)
    mn.clear(i, FEB, 1)
    mn.rename(i, "Письма", 1)
    mn.bill(JAN, "anthropic", 3000, "USD", None, "и другие проекты", 1)
    mn.bill(JAN, "anthropic", None, "", None, "", 1)
    mn.remove(i, 2)
    rows = list(reversed(mn.journal.rows()))
    assert [(r["actor"], r["action"], r["obj"]) for r in rows] == [
        ("admin:1", "money_add", f"cost:{i}"), ("admin:2", "money_sum", f"cost:{i}"), ("admin:1", "money_month", f"cost:{i}"),
        ("admin:1", "money_clear", f"cost:{i}"), ("admin:1", "money_rename", f"cost:{i}"), ("admin:1", "money_bill", "bill:202701"),
        ("admin:1", "money_unbill", "bill:202701"), ("admin:2", "money_remove", f"cost:{i}")]
    ch = mn.journal.changes([r["n"] for r in rows])
    was, now = ch[rows[1]["n"]]
    assert "$20.00" in was and "€25.00" in now and "0.9" in now
    assert ch[rows[2]["n"]][0] == now and "$1.00" in ch[rows[2]["n"]][1] and ch[rows[3]["n"]] == ch[rows[2]["n"]][::-1]
    assert ch[rows[4]["n"]] == ("Почта", "Письма") and "и другие проекты" in ch[rows[5]["n"]][1]
    assert "€25.00" in ch[rows[7]["n"]][0] and ch[rows[7]["n"]][1] == T["LOG_REMOVED"]
    assert mn.journal.verify()[0] and len(ch) == len(rows)
    assert mn.conn.execute("SELECT count(*) FROM money_items").fetchone()[0] == 1  # удалённая строка осталась в базе


def test_edit_without_journal_is_impossible(mn, monkeypatch):
    i = mn.add("Почта", "month", DEC, 2000, "USD", None, 1)["id"]

    def broken(*a):
        raise sqlite3.OperationalError("disk")

    monkeypatch.setattr("logbot.journal._hash", broken)
    for edit in (lambda: mn.change(i, JAN, False, 1, "USD", None, 1), lambda: mn.remove(i, 1), lambda: mn.add("y", "month", DEC, 1, "USD", None, 1),
                 lambda: mn.bill(JAN, "openai", 1, "USD", None, "", 1)):
        with pytest.raises(sqlite3.OperationalError):
            edit()
    assert mn.value(mn.item(i), JAN)["usd"] == 2000 and len(mn.items()) == 1 and mn.bills(JAN) == {}


def test_names_unique_and_free_after_removal(mn):
    i = mn.add("Почта", "month", DEC, 0, "USD", None, 1)["id"]
    with pytest.raises(money.Error, match="taken"):
        mn.add(" ПОЧТА ", "month", DEC, 0, "USD", None, 1)
    mn.remove(i, 1)
    with pytest.raises(money.Error, match="missing"):
        mn.change(i, DEC, False, 1, "USD", None, 1)
    assert mn.add("Почта", "month", DEC, 0, "USD", None, 1)["id"] != i


# --- сверка со счетами ------------------------------------------------------------------------------------------------
def test_bill_replaces_calculated_in_total(mn):
    people(mn, JAN, (10, 10, 10), (2, 2, 2))
    mn.control.ai_add(JAN, "self", "anthropic", 4)
    assert mn.view(JAN).total == 4000
    mn.bill(JAN, "anthropic", 5000, "USD", None, "кабинет общий", 1)
    v = mn.view(JAN)
    assert v.check["anthropic"] | {"bill": 0} == {"calc": 3400, "bill": 0, "diff": 1600}
    assert v.ai == 5000 + 600 and cents(v, "fix") == 1600 and v.total == sum(x.cents or 0 for x in v.lines)
    mn.bill(JAN, "openai", 460, "EUR", .92, "", 1)  # $5.00
    v = mn.view(JAN)
    assert v.ai == 5500 and v.check["openai"]["diff"] == -100 and v.total == sum(x.cents or 0 for x in v.lines) == 5500
    mn.bill(JAN, "anthropic", None, "", None, "", 1)
    assert mn.view(JAN).ai == 3400 + 500


def test_zero_bill_counts_as_bill(mn):
    people(mn, JAN, (1, 1, 1))
    mn.bill(JAN, "anthropic", 0, "USD", None, "", 1)
    assert mn.view(JAN).total == 0


def test_unsplit_past_is_reported(mn):
    for uid in (1, 2, 3):
        mn.control.spend_add(uid, JAN, 5)
    v = mn.view(JAN)
    assert v.total == 1500 and v.unsplit == 1500
    people(mn, FEB, (1, 1, 1))
    assert mn.view(FEB).unsplit == 0


# --- скрытые суммы ------------------------------------------------------------------------------------------------------
def _shown(v) -> list[int]:
    """Все числа, которые видит админ: строки, итог, весь ИИ, расчёт по поставщикам, разница, внесённые счета."""
    out = [x.cents for x in v.lines] + [v.total, v.ai, v.unsplit]
    for c in v.check.values():
        out += [c["calc"], c["diff"], c["bill"]["usd"] if c["bill"] else None]
    return [x for x in out if x]


def _combos(nums: list[int]) -> set[int]:
    """Всё, что получается сложением и вычитанием показанных чисел."""
    sums = {0}
    for n in set(nums):
        sums |= {s + k * n for s, k in product(sums, (1, -1))}
    return sums


@pytest.mark.parametrize("bills", [(), ("anthropic",), ("openai",), ("anthropic", "openai")])
def test_hidden_spend_not_derivable(mn, bills):
    people(mn, JAN, (1234.57, 890.13))  # двое: их сумма — 212470
    mn.control.ai_add(JAN, "self", "anthropic", 3.11)
    mn.cloud_save(cloud([(JAN, "Compute Engine", "USD", 61.07, 61.07)]))
    mn.add("Почта", "month", DEC, 1303, "USD", None, 1)
    for p in bills:
        mn.bill(JAN, p, {"anthropic": 301900, "openai": 771}[p], "USD", None, "", 1)
    v = mn.view(JAN)
    assert cents(v, "people") is None and cents(v, "extra") is None
    assert (v.total is None) == (len(bills) < 2) and (v.why == "few") == (len(bills) < 2)
    secret = {212470, 123457, 89013, 212470 + 311}
    assert not secret & {abs(x) for x in _combos(_shown(v))}
    if len(bills) == 2:
        assert v.total == 301900 + 771 + 6107 + 1303 == sum(x.cents or 0 for x in v.lines)


def test_one_voice_user_not_derivable_from_single_bill(mn):
    """Claude тратили четверо, а расшифровку — один: при одном счёте Anthropic итог выдал бы его расшифровку."""
    people(mn, JAN, (100.01, 50.02, 25.04, 12.08), (7.77,))
    v = mn.view(JAN)
    assert v.total == 19492 and all(c["calc"] is None for c in v.check.values())
    mn.bill(JAN, "anthropic", 33333, "USD", None, "", 1)
    v = mn.view(JAN)
    assert v.total is None and v.why == "split" and 777 not in {abs(x) for x in _combos(_shown(v))}
    mn.bill(JAN, "openai", 999, "USD", None, "", 1)
    v = mn.view(JAN)
    assert v.total == 33333 + 999 and 777 not in {abs(x) for x in _combos(_shown(v))}


def test_only_erased_people_hidden_and_three_shown(mn):
    mn.control.spend_add(GONE_UID, JAN, 9)
    assert mn.view(JAN).why == "few"
    for uid in (1, 2, 3):
        mn.control.spend_add(uid, JAN, 1)
    assert mn.view(JAN).total == 1200
    assert reports.spend_hidden(0, 0) is False and mn.view(DEC).total == 0


# --- счёт Google --------------------------------------------------------------------------------------------------------
def test_google_absent_is_not_zero(mn):
    v = mn.view(FEB)
    assert v.google.cents is None and v.google.state == "none" and v.total == 0
    mn.cloud_save(cloud([(JAN, "Compute Engine", "USD", 70, 70)]))
    assert mn.view(JAN).google.cents == 7000 and mn.view(FEB).google.cents is None


def test_google_net_of_credits_with_tax_in_account_currency(mn):
    """Итог — сумма строк файла: скидки и кредиты уже вычтены запросом, налог — своей строкой; курс — из счёта."""
    mn.cloud_save(cloud([(JAN, "Compute Engine", "EUR", 80.10, 89), (JAN, "#tax", "EUR", 15.3, 17), (JAN, "Cloud KMS", "EUR", -.9, -1)]))
    assert mn.view(JAN).google.cents == 10500 and round(sum(r["amount"] for r in mn.cloud(JAN)), 2) == 94.5


class Store:
    def __init__(self, raw):
        self.raw = raw

    async def costs(self):
        if isinstance(self.raw, Exception):
            raise self.raw
        return self.raw


def test_feed_replaces_month_and_survives_failures(mn):
    def step(raw):
        run(CloudFeed(Store(raw), mn).step())

    step(None)
    step(json.dumps({"made": "1", "shared": False, "lines": []}).encode())
    assert mn.cloud_state() is None
    step(json.dumps(cloud([(DEC, "A", "USD", 1, 1), (JAN, "A", "USD", 2, 2), (JAN, "B", "USD", 3, 3)])).encode())
    step(json.dumps(cloud([(JAN, "A", "USD", 4, 4)], as_of="2027-02-18")).encode())
    good = ([r["usd"] for r in mn.cloud(DEC)], [r["usd"] for r in mn.cloud(JAN)], mn.cloud_state()["as_of"])
    assert good == ([1], [4], "2027-02-18")
    for bad in (b"{", b"[]", tee.TeeError("gcs get costs: HTTP 403"), json.dumps(cloud([("2027-1", "A", "USD", 1, 1)])).encode(),
                json.dumps(cloud([(JAN, "A", "USD", 9, 9), (JAN, "A", "USD", 9, 9)])).encode()):
        step(bad)
        assert ([r["usd"] for r in mn.cloud(DEC)], [r["usd"] for r in mn.cloud(JAN)], mn.cloud_state()["as_of"]) == good


def test_machine_reads_one_fixed_object():
    keys = tee.KeyProject("key-proj-test", "123")

    async def go():
        launcher, fake = FakeLauncher(), FakeCloud(keys)
        await launcher.start()
        import aiohttp
        try:
            api = await fake.start()
            async with aiohttp.ClientSession() as s:
                g = tee.Google(s, keys, api, launcher.token_file)
                absent = await g.costs()
                fake.costs = b'{"lines": []}'
                return absent, await g.costs()
        finally:
            await fake.close()
            await launcher.close()

    assert run(go()) == (None, b'{"lines": []}')
    assert keys.costs_bucket == "key-proj-test-costs" != keys.bucket


# --- учёт ИИ по поставщикам -----------------------------------------------------------------------------------------------
def test_recorder_reports_provider(mn, db):
    limits = Limits(mn.control, clock=mn.clock)
    rec = Recorder(db, timezone.utc)
    rec.on_provider = money.ai_sink(limits, "self")
    rec.record("selftest", "claude-opus-5-5", None, 1.5, 1, "ok")
    rec.record("selftest", "gpt-5.6-terra", None, .5, 1, "ok")
    rec.record("selftest", "claude-opus-5-5", None, None, 1, "budget")
    assert mn.control.ai_split(FEB) == {("self", "anthropic"): 1.5, ("self", "openai"): .5}
    assert mn.view(FEB).total == 200 and limits.pool_spent() == 0  # порог $300 — по-прежнему только люди
    assert provider_of("gpt-transcribe") == "openai"
    ev = Recorder(db, timezone.utc, prefix="eval:")
    ev.on_provider = rec.on_provider
    ev.record("review", "claude-opus-5-5", None, 9, 1, "ok")
    assert mn.control.ai_split(FEB)[("self", "anthropic")] == 1.5


def test_box_and_import_spend_split(two_boxes):
    b = two_boxes
    b.owner.advisor.budget.usage.record("review", "claude-opus-5-5", None, 2, 1, "ok")
    b.owner.miniapp.importer.advisor.budget.usage.record("import", "gpt-5.6-terra", None, 3, 1, "ok")
    month = b.shared.limits.month()
    assert b.control.ai_split(month) == {("people", "anthropic"): 2, ("people", "openai"): 3}
    assert b.control.spend_pool(month) == 5  # деление не прибавляет к итогу


def test_past_spend_split_once(two_boxes):
    b = two_boxes
    for box, hour, task, model, usd in (
            (b.owner, "2026-12-14T10", "review", "claude-opus-5-5", 2), (b.guest, "2026-12-15T10", "transcribe", "gpt-transcribe", .5),
            (b.guest, "2027-01-01T01", "review", "claude-opus-5-5", 1),  # по Кипру январь, по UTC ещё декабрь
            (b.guest, "2026-12-15T10", "eval:review", "claude-opus-5-5", 50)):
        box.db.ins("INSERT INTO usage(hour, task, model, usd, ms, status) VALUES(?,?,?,?,1,'ok')", hour, task, model, usd)
    assert b.registry.split_past() is True and b.registry.split_past() is False
    assert b.control.ai_split(DEC) == {("people", "anthropic"): 3, ("people", "openai"): .5} and b.control.ai_split(JAN) == {}


# --- схема -----------------------------------------------------------------------------------------------------------------
def test_migration_only_adds_tables(tmp_path):
    from logbot import control as control_mod

    path = tmp_path / "control.db"
    start = control_mod.SCHEMA.index("CREATE TABLE IF NOT EXISTS money_ai")
    conn = sqlite3.connect(path)
    conn.executescript(control_mod.SCHEMA[:start])
    conn.execute("INSERT INTO guest_spend VALUES(7, '2026-12', 4.5)")
    conn.commit()
    before = dict(conn.execute("SELECT name, sql FROM sqlite_master"))
    conn.close()
    c = Control(path)
    after = dict(c.conn.execute("SELECT name, sql FROM sqlite_master").fetchall())
    new = {n for n in after if n not in before and not n.startswith("sqlite_")}
    assert {n: after[n] for n in before} == before and {n for n in new if n.startswith("money_")} >= {
        "money_ai", "money_items", "money_sums", "money_bills", "money_cloud"}
    assert c.spend_of(7, DEC) == 4.5
    c.close()


# --- страницы ----------------------------------------------------------------------------------------------------------------
def _add(env, **over):
    return env.post("/money/add", {"name": "Хостинг", "sum": "9,20", "currency": "EUR", "rate": "0,92", "every": "month", "month": JAN, "m": JAN, **over})


def test_page_add_edit_remove_and_journal(env):
    status, html, _ = _add(env)
    assert status == 200 and escape(T["DONE"]["add"].format(name="Хостинг")) in html
    assert "$10.00" in html and "€9.20" in html and "0.92" in html  # в долларах, исходная сумма и курс рядом
    assert T["ERR"]["taken"] in _add(env)[1]  # повтор той же формы строку не удваивает
    item = env.admin.money.items()[0]["id"]
    page = env.get(f"/money?id={item}&m={JAN}")[1]
    assert 'value="9.20"' in page and "/money/remove" in page and 'value="0.92"' in page
    html = env.post("/money/sum", {"id": item, "m": JAN, "sum": "5", "currency": "USD", "rate": "", "month": FEB, "only": "1"})[1]
    assert T["DONE"]["sum"] in html and "$5.00" in html and T["NOTE"]["only"] in html
    for month, only in ((FEB, "1"), (JAN, "0")):  # у месяца своя сумма — форма открыта на «только в этом месяце»
        assert f'name="only" value="{only}" checked' in env.get(f"/money?id={item}&m={month}")[1]
    assert T["ERR"]["same"] in env.post("/money/sum", {"id": item, "m": JAN, "sum": "5", "currency": "USD", "rate": "", "month": FEB, "only": "1"})[1]
    assert T["DONE"]["clear"] in env.post("/money/clear", {"id": item, "m": FEB})[1]
    assert "Сервер" in env.post("/money/rename", {"id": item, "m": FEB, "name": "Сервер"})[1]
    html = env.post("/money/remove", {"id": item, "m": FEB})[1]
    assert escape(T["DONE"]["remove"].format(name="Сервер")) in html and env.admin.money.items() == []
    assert T["ERR"]["missing"] in env.post("/money/remove", {"id": item, "m": FEB})[1]
    log = env.get("/journal")[1]
    for action in ("money_add", "money_month", "money_clear", "money_rename", "money_remove"):
        assert escape(admin._T["JOURNAL_ACTIONS"][action]) in log, action
    assert "€9.20" in log


def test_bad_form_keeps_typed_values(env):
    html = _add(env, rate="", sum="77,70")[1]
    assert T["ERR"]["rate"] in html and 'value="77,70"' in html and 'value="Хостинг"' in html and env.admin.money.items() == []
    assert T["ERR"]["sum"] in _add(env, sum="много")[1]
    html = env.post("/money/bill", {"m": JAN, "provider": "openai", "sum": "abc", "currency": "USD", "rate": "", "note": "n1"})[1]
    assert T["ERR"]["sum"] in html and 'value="abc"' in html and env.admin.money.bills(JAN) == {}
    assert env.post("/money/bill", {"m": JAN, "provider": "x", "sum": "1", "currency": "USD"})[0] == 200


def test_bill_on_page(env):
    people(env.admin.money, JAN, (10, 10, 10), (1, 1, 1))
    html = env.post("/money/bill", {"m": JAN, "provider": "anthropic", "sum": "41", "currency": "USD", "rate": "", "note": "общий <кабинет>"})[1]
    assert T["DONE"]["bill"] in html and "$41.00" in html and "+$11.00" in html and "общий &lt;кабинет&gt;" in html
    assert "$44.00" in html and T["USED"]["bill"] in html and T["USED"]["calc"] in html
    assert T["DONE"]["unbill"] in env.post("/money/bill", {"m": JAN, "provider": "anthropic", "sum": " ", "currency": "USD", "note": ""})[1]


def test_changes_need_csrf_origin_and_admin(env):
    data = {"name": "x", "sum": "1", "currency": "USD", "rate": "", "every": "month", "month": JAN}
    for action in ("add", "sum", "clear", "rename", "remove", "bill"):
        path = f"/money/{action}"
        assert env.post(path, data, csrf=False)[0] == 403 and env.post(path, data, origin=False)[0] == 403, path
        assert env.post(path, data, auth=False)[0] == 403 and env.get(path)[0] in (404, 405), path
    assert env.admin.money.items() == [] and env.get("/money", auth=False)[0] == 302


def test_get_changes_nothing(env):
    _add(env)
    before = env.dump()
    for path in ("/money", f"/money?m={DEC}", "/money?new=1", "/money?id=1", "/money?id=99&m=zzz", "/money?m=1999-01"):
        assert env.get(path)[0] == 200, path
    assert env.dump() == before


def test_hidden_month_has_no_number_on_page(env):
    people(env.admin.money, FEB, (12.34, 5.43))
    _add(env, month=DEC)
    html = env.get("/money")[1]
    assert T["WHY"]["few"].split("{")[0] in html and "$17.77" not in html and "$27.77" not in html and "17.77" not in html
    assert 'class="few"' in html  # столбик месяца — штриховка одной высоты


def test_google_dates_and_stale_warning(env):
    assert T["GOOGLE_NONE"] in env.get("/money")[1] and T["TOTAL_NO_GOOGLE"] in env.get("/money")[1]
    env.admin.money.cloud_save(cloud([(FEB, "Compute Engine", "EUR", 46, 50), (FEB, "#tax", "EUR", 9.2, 10)], shared=True))
    html = env.get("/money")[1]
    assert escape(T["GOOGLE_AS_OF"].format(day="17.02")) in html and T["GOOGLE_SHARED"] in html
    assert "$60.00" in html and "€55.20" in html and T["SERVICES"]["#tax"] in html and "Compute Engine" in html
    stale = T["GOOGLE_STALE"].format(day="17.02")
    assert stale not in html
    env.clock.t += 5 * 86400
    assert stale in env.get("/money")[1]


def test_people_page_costs_unchanged(env):
    """Себестоимость на человека и «ИИ и лимиты» про сервер и чужие строки не знают."""
    people(env.admin.money, env.limits.month(), (1, 1, 1))
    before = [re.sub(r'(nonce|value)="[^"]*"|nonce-\S+', "", env.get(p)[1]) for p in ("/spend", "/metrics")]
    env.admin.money.cloud_save(cloud([(FEB, "Compute Engine", "USD", 500, 500)]))
    env.admin.money.add("Большая", "month", DEC, 99900, "USD", None, 1)
    env.control.ai_add(env.limits.month(), "self", "anthropic", 77)
    assert before == [re.sub(r'(nonce|value)="[^"]*"|nonce-\S+', "", env.get(p)[1]) for p in ("/spend", "/metrics")]


def test_month_names():
    assert month_name(DEC).endswith("2026") and money.shift(DEC, 1) == JAN and money.shift(JAN, -1) == DEC
