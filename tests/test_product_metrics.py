"""LOG-44: первая запись и активность, удержание по волнам (24-часовые окна от первой записи), DAU, себестоимость
на человека, источники (deep link с каналом и кодом круга) — «N из M» при базе от трёх, без псевдонимов в сводке."""

import csv
import io
import json
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from logbot import access, dashboard, reports, usage
from logbot.control import Control
from logbot.metrics import Metrics, cost_kind, wave_of
from fakes import Clock, ready_guest

DAY = 86400
T0 = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc).timestamp()  # понедельник, ISO-неделя 50


def env(tmp_path, uids=(501, 502, 503)):
    clock = Clock(T0)
    control = Control(tmp_path / "control.db", clock=clock)
    m = Metrics(control, b"k" * 32, clock=clock)
    for uid in uids:
        ready_guest(control, uid)
        m.track(uid, "invited")
    return control, m, clock


def kinds(control, m, uid):
    return [(r["kind"], json.loads(r["props"])) for r in control.conn.execute(
        "SELECT kind, props FROM events WHERE who=? ORDER BY seq", (m.who(uid),))]


def product(control):
    return reports.product(control.events(), control.life(), control.dau(reports.DAU_DAYS), control.costs())


def page(control, names=None):
    return dashboard.render(reports.report(control.events()), product(control), reports.hide_few(control.dau(14)),
                            control.active_people(7), datetime.fromtimestamp(control.clock(), timezone.utc).date(), names)


# --- deep link -----------------------------------------------------------------------------------------------------
def test_start_tags_and_legacy_labels():
    assert access.parse_start("/start apply_hero__vc") == (True, "hero")
    assert access.start_tags("/start apply_hero__vc") == {"ch": "vc"}
    assert access.parse_start("/start apply_final__vc__r_k7") == (True, "final")
    assert access.start_tags("/start apply_final__vc__r_k7") == {"ch": "vc", "ref": "k7"}
    assert access.start_tags("/start apply__r_k7") == {"ref": "k7"} and access.parse_start("/start apply__r_k7") == (
        True, "none")
    assert access.start_tags("/start apply_hero") == {} and access.parse_start("/start apply_privacy_footer") == (
        True, "privacy_footer")
    assert access.start_tags("/start apply_hero__Bad!__r_" + "x" * 13) == {"ch": "other"}  # код длиннее 12 — нет
    assert access.start_tags("/start apply_hero__r_k7__vc") == {"ref": "k7"}  # канал после кода — лишняя часть
    assert access.parse_start("/start apply_" + "a" * 58) == (True, "other")
    assert access.parse_start("/start apply_" + "a" * 57) == (True, "a" * 57)
    assert access.start_tags("/start other__vc") == {} and access.start_tags("привет") == {}


def test_long_place_kept_in_event(tmp_path):
    control, m, _ = env(tmp_path, uids=())
    m.track(601, "start_apply", src="a" * 57, outcome="new", ch="vc", ref="k7")
    assert kinds(control, m, 601) == [("start_apply", {"src": "a" * 57, "outcome": "new", "ch": "vc", "ref": "k7"})]
    control.close()


# --- первая запись, активность, DAU ----------------------------------------------------------------------------------
def test_first_entry_and_active_windows(tmp_path):
    control, m, clock = env(tmp_path, uids=(501,))
    m.entry(501, "voice")
    m.entry(501, "text")  # то же окно — без нового события
    clock.advance(DAY + 60)
    m.entry(501, "photo")
    clock.advance(DAY)
    m.entry(501, "nonsense")
    assert kinds(control, m, 501)[1:] == [("first_entry", {"via": "voice"}), ("active", {"d": 0}),
                                          ("active", {"d": 1}), ("active", {"d": 2})]
    (life,) = control.life()
    assert life == {"who": m.who(501), "wave": "2026-w50", "elapsed": 2, "entries": 4}
    assert set(life) == {"who", "wave", "elapsed", "entries"}  # время первой записи наружу не уходит
    control.close()


def test_wave_is_week_of_admission(tmp_path):
    control, m, clock = env(tmp_path, uids=(501,))
    clock.advance(10 * DAY)  # первая запись через полторы недели после допуска
    m.entry(501, "text")
    assert control.life()[0]["wave"] == wave_of(T0) == "2026-w50"
    control.close()


def test_dau_counts_people_per_utc_day(tmp_path):
    control, m, clock = env(tmp_path, uids=(501, 502))
    m.entry(501, "text")
    m.entry(501, "text")
    m.entry(502, "voice")
    clock.advance(DAY)
    m.entry(501, "text")
    assert control.dau(3) == [("2026-12-06", 0), ("2026-12-07", 2), ("2026-12-08", 1)]
    control.close()


def test_entry_never_raises(tmp_path, caplog):
    control, m, _ = env(tmp_path, uids=(501,))
    control.conn.execute("DROP TABLE event_life")
    m.entry(501, "text")
    assert "metrics: OperationalError" in caplog.text
    control.close()


# --- удержание по волнам ----------------------------------------------------------------------------------------------
def test_retention_by_wave_n_of_m(tmp_path):
    control, m, clock = env(tmp_path, uids=(501, 502, 503))
    for uid in (501, 502, 503):
        m.entry(uid, "text")
    clock.advance(DAY + 1)
    m.entry(501, "text")  # 2-й день
    m.entry(502, "text")
    clock.advance(DAY)
    m.entry(501, "text")  # 3-й день
    rep = product(control)
    (wave,) = rep["cohorts"]
    assert wave["wave"] == "2026-w50" and wave["people"] == 3 and not wave["hidden"]
    assert wave["d1"] == (2, 3)  # окно 1 прошло у всех
    assert wave["day3"] == (0, 0) and wave["d7"] == (0, 0) and wave["d30"] == (0, 0)  # окно 2 ещё идёт — «рано»
    clock.advance(DAY)
    rep = product(control)
    assert rep["cohorts"][0]["day3"] == (1, 3) and rep["cohorts"][0]["day2_3"] == (1, 3)
    html = page(control)
    assert reports._T["N_OF_M"].format(n=2, m=3) in html and reports._T["TOO_EARLY"] in html
    control.close()


def test_retention_d30_window_and_k_min(tmp_path):
    control, m, clock = env(tmp_path, uids=(501, 502, 503, 504))
    for uid in (501, 502, 503):
        m.entry(uid, "text")
    clock.advance(30 * DAY + 5)
    m.entry(501, "text")
    clock.advance(DAY - 10)  # окно 30 ещё не закрыто — база пустая
    assert product(control)["cohorts"][0]["d30"] == (0, 0)
    clock.advance(20)
    assert product(control)["cohorts"][0]["d30"] == (1, 3)
    m.entry(504, "text")  # новая волна (неделя первой записи другая, но волна — по допуску: та же)
    assert [c["wave"] for c in product(control)["cohorts"]] == ["2026-w50"]
    control.close()


def test_small_wave_hidden(tmp_path):
    control, m, clock = env(tmp_path, uids=(501, 502))
    for uid in (501, 502):
        m.entry(uid, "text")
    clock.advance(3 * DAY)
    rep = product(control)
    assert rep["cohorts"][0]["hidden"] and "d1" not in rep["cohorts"][0] and rep["total"]["hidden"]
    assert reports._T["LESS_K"] in dashboard._retention(rep)
    control.close()


# --- себестоимость ----------------------------------------------------------------------------------------------------
def test_recorder_on_cost_and_kinds(db):
    got = []
    rec = usage.Recorder(db, ZoneInfo("UTC"), clock=Clock(T0))
    rec.on_cost = lambda task, usd: got.append((task, usd))
    rec.record("transcribe", "m", None, 0.01, 1, "ok")
    rec.record("echo", "m", None, 0.0, 1, "ok")  # без траты — не зовётся
    usage.Recorder(db, ZoneInfo("UTC"), prefix="eval:", clock=Clock(T0)).record("echo", "m", None, 1.0, 1, "ok")
    assert got == [("transcribe", 0.01)]
    assert cost_kind("transcribe") == "transcribe" and cost_kind("echo") == "ai" and cost_kind("embed") == "ai"


def test_cost_per_person_month_and_wave(tmp_path):
    control, m, clock = env(tmp_path, uids=(501, 502, 503, 504))
    for uid in (501, 502, 503):
        m.entry(uid, "text")
        m.cost(uid, "advice", 0.30)
        m.cost(uid, "transcribe", 0.03)
    m.cost(504, "advice", 1.0)  # без записи — своя группа, меньше трёх: скрыта
    m.cost(501, "advice", 0.0)
    rows = {(r["month"], r["group"]): r for r in product(control)["costs"]}
    total = rows[("2026-12", "all")]
    assert total["people"] == 4 and round(total["ai"], 4) == round((0.9 + 1.0) / 4, 4)
    assert rows[("2026-12", "none")]["hidden"] and "ai" not in rows[("2026-12", "none")]
    wave = rows[("2026-12", "2026-w50")]  # LOG-63: «все» минус волна выдали бы расход одного человека — волна скрыта
    assert wave["hidden"] == reports.GUARD and "ai" not in wave
    text = reports.summary_csv(product(control), control.events())
    assert "people hidden" in text
    for uid in (505, 506):  # в скрытой группе стало трое — видно всё
        m.cost(uid, "advice", 1.0)
    rows = {(r["month"], r["group"]): r for r in product(control)["costs"]}
    wave = rows[("2026-12", "2026-w50")]
    assert wave["people"] == 3 and round(wave["ai"], 4) == 0.3 and round(wave["transcribe"], 4) == 0.03
    assert rows[("2026-12", "none")]["people"] == 3
    control.close()


def test_month_span_says_which_days_are_counted():
    """Период суммы: текущий месяц — по сегодня, первый месяц учёта — с 13 декабря, прошедший полный — без чисел."""
    t = reports._T
    def days(a, b):
        return t["DAYS_FROM_TO"].format(a=a, b=b)
    assert dashboard.month_days("2026-12", date(2026, 12, 16)) == days(13, 16)
    assert dashboard.month_days("2026-12", date(2026, 12, 13)) == t["DAYS_ONE"].format(a=13)
    assert dashboard.month_days("2026-12", date(2027, 1, 5)) == days(13, 31)
    assert dashboard.month_days("2027-01", date(2027, 1, 1)) == t["DAYS_ONE"].format(a=1)
    assert dashboard.month_days("2027-02", date(2027, 2, 28)) == days(1, 28)
    assert dashboard.month_days("2027-01", date(2027, 2, 1)) == ""
    assert dashboard.month_span("2027-01", date(2027, 2, 1)) == dashboard.month_name("2027-01")
    assert dashboard.month_days("2027-12", date(2028, 3, 1)) == ""


def test_cost_card_shows_period_next_to_sum():
    """Период и сумма — в тексте карточки; новый месяц без трат не выдаёт прошлый за текущий; скрытое — без чисел."""
    t = reports._T
    row = {"month": "2026-12", "group": "all", "people": 4, "hidden": False, "ai": 1.0, "transcribe": 0.25}
    html = dashboard._costs([row], date(2026, 12, 16))
    lead = html.split('class="chart')[0]
    assert dashboard.month_days("2026-12", date(2026, 12, 16)) in lead and t["MONTH_RUNS"] in lead and "$1.25" in lead
    assert t["COST_NOW"] in html
    html = dashboard._costs([row], date(2027, 1, 2))
    assert dashboard.month_days("2026-12", date(2027, 1, 2)) in html
    assert t["MONTH_RUNS"] not in html and t["COST_NOW"] not in html
    html = dashboard._costs([{"month": "2026-12", "group": "all", "people": 2, "hidden": True}], date(2026, 12, 16))
    assert t["COST_FEW"] in html and "$" not in html


def test_forget_erases_life_and_cost(tmp_path):
    control, m, _ = env(tmp_path, uids=(501,))
    m.entry(501, "text")
    m.cost(501, "advice", 0.1)
    assert control.knows(501, m.who(501))
    control.forget(501, m.who(501))
    assert control.life() == [] and control.costs() == [] and not control.knows(501, m.who(501))
    assert control.dau(1) == [("2026-12-07", 1)]  # агрегат без псевдонима остаётся
    control.close()


# --- источники и сводный CSV ------------------------------------------------------------------------------------------
def test_sources_channels_refs_places(tmp_path):
    control, m, clock = env(tmp_path, uids=())
    for uid in (601, 602, 603):
        m.track(uid, "start_apply", src="hero", outcome="new", ch="vc")
    for uid in (604, 605, 606):
        m.track(uid, "start_apply", src="final", outcome="new", ch="vc", ref="k7")
    m.track(607, "start_apply", src="nav", outcome="new")
    m.track(607, "start_apply", src="nav", outcome="repeat", ch="tg")  # повтор не меняет канал
    for uid in (601, 602, 604):
        ready_guest(control, uid)
        m.entry(uid, "text")
    rep = product(control)  # LOG-63: без канала пришёл один — «другие» вбирают соседнюю группу, иначе он виден точно
    assert {r["key"]: r["people"] for r in rep["channels"]} == {"other": 7}
    assert all(r["people"] >= reports.K_MIN for k in ("channels", "places", "refs") for r in rep[k])
    for uid in (608, 609):
        m.track(uid, "start_apply", src="nav", outcome="new")
    rep = product(control)
    channels = {r["key"]: r for r in rep["channels"]}
    assert set(channels) == {"vc", "none"}
    assert channels["vc"]["people"] == 6 and channels["vc"]["first"] == (3, 6) and channels["none"]["people"] == 3
    refs = {r["key"]: r for r in rep["refs"]}
    assert refs["k7"]["people"] == 3 and refs["k7"]["first"] == (1, 3) and refs["none"]["people"] == 6
    places = {r["key"]: r["people"] for r in rep["places"]}
    assert places == {"hero": 3, "final": 3, "nav": 3}
    html = page(control)
    assert reports._T["SRC_REF_H"] in html and "k7" in html
    control.close()


def test_summary_csv_aggregates_only(tmp_path):
    control, m, clock = env(tmp_path, uids=(501, 502, 503))
    for uid in (501, 502, 503):
        m.entry(uid, "text")
        m.cost(uid, "transcribe", 0.02)
    clock.advance(2 * DAY)
    text = reports.summary_csv(product(control), control.events())
    rows = list(csv.DictReader(io.StringIO(text)))
    assert tuple(rows[0]) == reports.SUMMARY_FIELDS
    for uid in (501, 502, 503):
        assert m.who(uid) not in text and str(uid) not in text
    assert {"section": "retention", "group": "2026-w50", "metric": "d1", "n": "0", "m": "3", "usd": ""} in rows
    assert {"section": "funnel", "group": "all", "metric": "first_entry", "n": "3", "m": "3", "usd": ""} in rows
    assert any(r["section"] == "cost" and r["metric"] == "transcribe_per_person" and r["usd"] == "0.0200"
               for r in rows)
    assert any(r["section"] == "dau" and r["metric"] == "dau" and r["n"] == "3" for r in rows)
    (tmp_path / "small").mkdir()
    control2, _, _ = env(tmp_path / "small", uids=(701, 702))
    assert reports.summary_csv(product(control2), control2.events()) is None  # меньше трёх участников
    control.close()
    control2.close()


def test_first_session_funnel_lost(tmp_path):
    control, m, _ = env(tmp_path, uids=(501, 502, 503))
    for uid in (501, 502, 503):
        m.track(uid, "start")
        m.track(uid, "consent_shown")
    for uid in (501, 502):
        m.track(uid, "consent_ok")
        m.track(uid, "onboarding_step", step="name")
    m.entry(501, "text")
    rep = reports.report(control.events())
    counts = dict(zip(reports.FUNNEL_KEYS, (n for _, n in rep["funnel"])))
    assert counts["approved"] == 3 and counts["consent_ok"] == 2 and counts["name"] == 2
    assert counts["first_entry"] == 1
    html = page(control)
    assert reports._T["FUNNEL_LOST"].format(n=1) in html
    control.close()


# --- ящик: запись → события, трата → себестоимость ----------------------------------------------
def test_box_entries_and_costs(cfg, tg, monkeypatch):
    from fakes import Boxes, run
    from test_isolation import say

    b = Boxes(cfg, tg, monkeypatch, metrics=True)
    try:
        guest, m = b.guest, b.metrics
        run(guest.bot.handle_update(say(guest.uid, 1, text="первая запись")))
        run(guest.bot.handle_update(say(guest.uid, 2, text="вторая")))
        b.tg.files["V1"] = b"voice-bytes"
        run(guest.bot.handle_update(say(guest.uid, 3, voice={"file_id": "V1", "duration": 30})))
        run(guest.drain())
        run(guest.outbox.step())
        rows = [(r["kind"], json.loads(r["props"])) for r in b.control.conn.execute(
            "SELECT kind, props FROM events WHERE who=? ORDER BY seq", (m.who(guest.uid),))]
        assert rows == [("first_entry", {"via": "text"}), ("active", {"d": 0})]
        assert b.control.life()[0]["entries"] == 3
        (cost,) = [c for c in b.control.costs() if c["who"] == m.who(guest.uid)]
        assert cost["kind"] == "transcribe" and cost["usd"] > 0
        assert not b.control.life()[0]["who"] == str(guest.uid)
        assert "share_link" not in guest.miniapp.info()  # «Поделиться с другом» убрана (14.12)
        run(guest.bot.handle_update(say(guest.uid, 4, text="/sos")))  # команда — не запись
        assert b.control.life()[0]["entries"] == 3
    finally:
        b.close()


def test_box_without_metrics_no_entry_metric(two_boxes):
    assert two_boxes.guest.bot.on_entry is None


# --- LOG-50: промокоды — строка на каждый код, точные числа без K_MIN ---------------------------------------------
def test_promo_row_per_code_exact(tmp_path):
    """Один человек по коду — своя строка (не «другие»): применили → первая запись → D7 → D30; метка ref — тоже."""
    control, m, clock = env(tmp_path, uids=(501, 502, 503))
    m.track(601, "start_apply", src="promo", outcome="new", ref="spring")
    ready_guest(control, 601)
    m.track(601, "promo_applied", code="spring", type="stock", via="pending")
    m.track(502, "promo_applied", code="весна", type="monthly", via="chat")
    m.entry(601, "text")
    rep = product(control)
    rows = {r["code"]: r for r in rep["promo"]}
    assert rows["spring"] == {"code": "spring", "applied": 1, "first": (1, 1), "d7": (0, 0), "d30": (0, 0)}
    assert rows["весна"]["applied"] == 1 and rows["весна"]["first"] == (0, 1)
    refs = {r["key"]: r for r in rep["refs"]}
    assert refs["spring"]["people"] == 1 and refs["spring"]["exact"] and refs["spring"]["first"] == (1, 1)
    clock.advance(8 * DAY)
    rows = {r["code"]: r for r in product(control)["promo"]}
    assert rows["spring"]["d7"] == (0, 1)  # окно D7 прошло, активности не было — точное «0 из 1»
    html = page(control, {"spring": "Spring"})
    assert reports._T["PROMO_H"] in html and "Spring" in html and "весна" in html
    text = reports.summary_csv(product(control), control.events())
    assert "promo,spring,applied,1" in text and m.who(601) not in text
    control.close()
