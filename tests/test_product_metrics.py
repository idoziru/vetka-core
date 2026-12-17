"""LOG-44: первая запись и активность, удержание по волнам (24-часовые окна от первой записи), DAU, себестоимость
на человека, источники (deep link с каналом и кодом круга) — «N из M» при базе от трёх, без псевдонимов в сводке."""

import csv
import io
import json
import random
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from logbot import access, charts, dashboard, reports, usage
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
    today = datetime.fromtimestamp(control.clock(), timezone.utc).date()
    act = reports.activity(control.dau(30), control.active_people(7), control.active_people(30), len(control.life()), today)
    return dashboard.render(reports.report(control.events()), product(control), reports.hide_few(control.dau(14)), act,
                            today, names)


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
    assert wave["d2"] == wave["d3"] == (0, 0) and wave["d7"] == (0, 0) and wave["d30"] == (0, 0)  # окно 2 ещё идёт — «рано»
    clock.advance(DAY)
    rep = product(control)
    assert rep["cohorts"][0]["d2"] == (1, 3) and rep["cohorts"][0]["d1_d2"] == (1, 3) and rep["cohorts"][0]["d3"] == (0, 0)
    text = reports.summary_csv(rep, control.events())
    assert "retention,all,d2,1,3" in text and "retention,all,d1_d2,1,3" in text and "day3" not in text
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


# --- LOG-73: D3, кривая удержания, MAU и Stickiness ---------------------------------------------------------------------
def rows_of(elapsed, active=(), wave="2026-w51"):
    """Люди по числу прошедших суток; `active` — окна, в которых писал каждый."""
    tag = f"{wave}-{len(elapsed)}"
    life = [{"who": f"{tag}-{i}", "wave": wave, "elapsed": e, "entries": 1} for i, e in enumerate(elapsed)]
    events = [{"who": p["who"], "seq": d, "day_n": d, "hour_bucket": "day", "kind": "active", "props": json.dumps({"d": d})}
              for p in life for d in active if d <= p["elapsed"]]
    return life, events


def made(*groups):
    life, events = [p for g in groups for p in g[0]], [e for g in groups for e in g[1]]
    return reports.product(events, life, [], []) | {"events": events}


def curve(prod):
    return dict(prod["curve"])


def test_d3_is_window_three(tmp_path):
    control, m, clock = env(tmp_path)
    for uid in (501, 502, 503):
        m.entry(uid, "text")
    clock.advance(3 * DAY + 5)
    m.entry(501, "text")
    assert product(control)["total"]["d3"] == (0, 0)  # окно 3 ещё идёт
    clock.advance(DAY)
    total = product(control)["total"]
    assert total["d3"] == (1, 3) and total["d2"] == (0, 3)
    html = page(control)
    assert all(f'data-label="{h}"' in html for h in reports._T["COHORT_HEAD"])
    control.close()


def test_curve_empty_and_one_day():
    prod = made(rows_of([0, 0, 0, 1]))
    assert prod["curve"] == [] and reports._T["CURVE_EARLY"] in dashboard._curve(prod)
    prod = made(rows_of([2, 0, 0, 0]))  # день 1 закончился у одного
    assert prod["curve"] == [] and reports._T["CURVE_FEW"] in dashboard._curve(prod) and "<svg" not in dashboard._curve(prod)
    prod = made(rows_of([5, 5]))
    assert prod["total"]["hidden"] and prod["curve"] == [] and reports._T["CURVE_FEW"] in dashboard._curve(prod)
    prod = made(rows_of([2, 2, 2, 2], active=(0, 1)))
    assert prod["curve"] == [(1, (4, 4))]
    html = dashboard._curve(prod)
    assert html.count("<circle") == 1 and ">D7</text>" in html and "100 %</text>" in html  # ось до D7, в процентах и при базе 4
    assert 'class="curve"' not in html


def test_curve_matches_table_and_spans():
    prod = made(rows_of([400] * 25, active=(0, 1, 7, 359, 360, 400)))
    got = curve(prod)
    assert list(got) == list(range(1, 361))  # не дальше D360
    assert [got[d] for d in (1, 3, 7, 30)] == [prod["total"][k] for k in ("d1", "d3", "d7", "d30")]
    assert got[360] == (25, 25) and got[2] == (0, 25)
    html = dashboard._curve(prod)
    assert ">D360</text>" in html and "100 %</text>" in html and html.count('class="hit"') == 360
    for last, span in ((7, 7), (8, 30), (31, 90), (91, 180), (181, 360)):
        points = [charts.Point(f"D{i}", "x", .5) for i in range(1, last + 1)]
        assert f">D{span}</text>" in charts.curve(points, "l"), last


def test_curve_small_base_ends_line():
    """Ни точки, ни подсказки, ни строки таблицы после того, как в базе осталось меньше трёх."""
    prod = made(rows_of([20] * 6 + [100] * 2, active=(1, 50)))
    assert max(curve(prod)) == 19 and curve(prod)[19] == (0, 8)
    html, text = dashboard._curve(prod), reports.summary_csv(prod | {"dau": []}, prod["events"])
    assert "D20<" not in html and 'data-t="D20"' not in html and "curve,all,d19,0,8" in text and "curve,all,d20" not in text


def test_curve_hides_base_one_or_two_apart():
    """Десять человек, один из них начал на день позже: соседняя база 9 выдала бы одного."""
    prod = made(rows_of([20] * 9 + [10], active=(1,)))
    got = curve(prod)
    assert got[9] == (0, 10) and prod["total"]["d7"] == (0, 10) and max(got) == 9  # дальше база 9 — не показана
    prod = made(rows_of([30] * 5 + [20] * 2 + [12] + [10] * 2, active=(1,)))
    got = curve(prod)
    assert got[9][1] == 10 and got[10] == got[11] == reports.GUARD and got[12][1] == 7
    assert got[19][1] == 7 and max(got) == 19  # база 5 рядом с 7 — не показана
    html, text = dashboard._curve(prod), reports.summary_csv(prod, prod["events"])
    assert f'data-t="D10" data-v="{reports._T["GUARDED"]}"' in html and "curve,all,d10 hidden,,," in text
    assert html.count('fill="url(#few)"') == 3  # два дня и легенда
    assert f'D10 {reports._T["GUARDED"]}' in table_of(html)
    assert f'data-t="D9" data-v="0 %"' in html and reports._T["N_OF_M"].format(n=0, m=10) not in html


def table_of(html: str) -> str:
    """Таблица под кривой: «D10 скрыто; D9 0 %» — по строке на день, без разметки."""
    data = html[html.index('<details class="data">'):]
    return "; ".join(" ".join(re.findall(r">([^<>]+)</td>", row)) for row in re.findall(r"<tr[^>]*>(.*?)</tr>", data))


def test_curve_percent_only_at_base_three():
    """Решение владельца 18.12: на кривой только проценты — на оси, у точки, в подсказке и в таблице, даже при базе 3."""
    prod = made(rows_of([5, 5], (1, 3)), rows_of([5], (3,)))
    assert curve(prod) == {1: (2, 3), 2: (0, 3), 3: (3, 3), 4: (0, 3)} and prod["total"]["d1"] == (2, 3)
    html = dashboard._curve(prod)
    assert 'data-t="D1" data-v="67 %"' in html and 'data-t="D3" data-v="100 %"' in html and 'data-v="0 %"' in html
    assert "D1 67 %; D2 0 %; D3 100 %; D4 0 %" in table_of(html)
    assert "100 %</text>" in html and not any(f in html for f in ("¼", "½", "¾"))
    for n in range(4):
        assert reports._T["N_OF_M"].format(n=n, m=3) not in html
    assert reports._T["N_OF_M"].format(n=2, m=3) in dashboard._retention(prod)  # таблица D1–D30 — как была
    assert "curve,all,d1,2,3" in reports.summary_csv(prod, prod["events"])  # в сводном CSV — по-прежнему n и m


def test_d3_hidden_next_to_d1_and_not_subtractable():
    """D1 — 10, D3 — 9: D3 скрыт; при нескольких волнах он не вычисляется из «всех вместе»."""
    prod = made(rows_of([5] * 9 + [2], active=(1,)))
    assert prod["total"]["d1"] == (10, 10) and prod["total"]["d3"] == prod["cohorts"][0]["d3"] == reports.GUARD
    assert curve(prod) == {1: (10, 10)}
    old = rows_of([40] * 12, wave="2026-w49")
    prod = made(old, rows_of([40] * 8, wave="2026-w50"), rows_of([5] * 9 + [2]))
    d3 = {c["wave"]: c["d3"] for c in prod["cohorts"]}
    assert prod["total"]["d1"] == (0, 30) and prod["total"]["d3"] == 0  # 30 − 29 — снова один человек: «≈ 0 %» без базы
    assert d3 == {"2026-w49": (0, 12), "2026-w50": (0, 8), "2026-w51": reports.GUARD}  # база целого не видна — вычитать не из чего
    prod = made(old, rows_of([5] * 8 + [2] * 3, (0,), "2026-w50"), rows_of([5] * 9 + [2]))
    d3 = {c["wave"]: c["d3"] for c in prod["cohorts"]}
    assert prod["total"]["d1"] == (0, 33) and prod["total"]["d3"] == (0, 29)  # целое видно — скрыта и вторая волна
    assert d3 == {"2026-w49": (0, 12), "2026-w50": reports.GUARD, "2026-w51": reports.GUARD}
    assert "retention,2026-w51,d3 hidden" in reports.summary_csv(prod, prod["events"])


def test_rough_share_says_nothing_about_base():
    """Округлённый процент вместо «скрыто»: любое его значение возможно при любой базе от порога, поэтому база не видна."""
    for floor, step, most in ((20, 5, 99), (100, 1, 140)):
        for m in range(floor, most):
            assert {reports._rough((n, m), floor) for n in range(m + 1)} == set(range(0, 101, step)), m
    assert reports._rough((7, 19), 19) == reports._rough((7, 300), 0) == reports.GUARD
    prod = made(rows_of([50] * 40 + [5], (1, 3)), rows_of([5] + [2], (), "2026-w50"))
    assert prod["total"]["d1"] == (41, 43) and prod["total"]["d7"] == (0, 40) and prod["total"]["d3"] == 100  # 41 из 42
    prod = made(rows_of([50] * 40 + [5] + [2], (3,)))
    assert prod["total"]["d3"] == prod["cohorts"][0]["d3"] == curve(prod)[3] == 100
    rough = reports._T["ROUGH"].format(p=100)
    assert rough in dashboard._retention(prod) and f'data-t="D3" data-v="{rough}"' in dashboard._curve(prod)
    assert f"D3 {rough}" in table_of(dashboard._curve(prod))
    text = reports.summary_csv(prod, prod["events"])
    assert "retention,all,d3 rounded %,100,," in text and "curve,all,d3 rounded %,100,," in text and ",41," not in text


def test_new_numbers_never_split_off_one_or_two():
    """Случайные волны: ни одно новое число не отличается от соседнего показанного на одного-двух человек, а скрытый D3 или
    D2 волны не получается вычесть из целого."""
    rnd, opened = random.Random(73), 0
    for _ in range(400):
        groups = [rows_of([max(0, rnd.randint(0, 9) + 7 * w) for _ in range(rnd.randint(1, 14))], (1, 2), f"2026-w{50 - w}")
                  for w in range(rnd.randint(1, 5))]
        prod = made(*groups)
        total = prod["total"]
        if total["hidden"]:
            continue
        shown = reports._shown(total) | {d: c[1] for d, c in prod["curve"] if isinstance(c, tuple)}
        days = sorted(shown)
        for a, b in zip(days, days[1:]):
            if {a, b} <= {0, 1, 7, 30}:  # эти числа стояли рядом и до LOG-73
                continue
            assert not 0 < shown[a] - shown[b] < 3, (shown, a, b)
            opened += shown[b] > 0
        for key, day in (("d3", 3), ("d2", 2)):
            real = {g[0][0]["wave"]: sum(p["elapsed"] > day for p in g[0]) for g in groups}
            hidden = [c["wave"] for c in prod["cohorts"] if real[c["wave"]] and not isinstance(c.get(key), tuple)]
            if isinstance(total[key], tuple):
                assert len(hidden) != 1 or real[hidden[0]] >= 3 and not any(
                    0 < abs(real[hidden[0]] - n) < 3 for c in prod["cohorts"] if c["wave"] == hidden[0]
                    for d, n in reports._shown(c).items() if n and d), (key, real)
            else:
                assert hidden or not sum(real.values())
    assert opened > 300  # защита не прячет всё подряд


def flat(n, today=date(2027, 1, 20)):
    return [((today - timedelta(days=i)).isoformat(), n) for i in range(29, -1, -1)]


def test_mau_and_stickiness_before_thirty_days():
    act = reports.activity(flat(4), 6, 9, 9, date(2027, 1, 10))
    assert act == {"wau": 6, "mau": 9, "stick": None, "full": False}
    assert dashboard.stickiness(act["stick"]) == reports._T["TOO_EARLY"]
    assert reports.activity(flat(4), 4, 9, 9, date(2027, 1, 11))["full"]  # 13 декабря — первый из 30 дней
    act = reports.activity(flat(4), 8, 9, 9, date(2027, 1, 10))
    assert act["mau"] == 9  # пока это все начавшие: число стоит рядом и ничего нового не говорит


def test_mau_hidden_when_small_or_subtractable():
    today = date(2027, 1, 20)
    assert reports.activity(flat(1), 1, 2, 12, today) == {"wau": None, "mau": None, "stick": reports.GUARD, "full": True}
    for week, month, started, day in ((8, 9, 30, 4), (8, 10, 30, 4), (4, 10, 11, 4), (4, 10, 30, 9)):
        act = reports.activity(flat(day), week, month, started, today)
        assert act["mau"] == act["stick"] == reports.GUARD, (week, month, started, day)
        assert dashboard.people(act["mau"]) == dashboard.stickiness(act["stick"]) == reports._T["GUARDED"]
    act = reports.activity(flat(4), 8, 11, 30, today)
    assert act["mau"] == 11 and act["stick"] == (4, 4, 11)
    assert dashboard.stickiness(act["stick"]) == reports._T["N_OF_M"].format(n="4,0", m=11)  # база меньше 20 — без процента
    assert dashboard.stickiness((5, 5, 25)) == "20 %"


def test_stickiness_says_nothing_about_hidden_days():
    """Один или два человека в скрытый день — Stickiness одна и та же: границы, а не точное число."""
    today, days = date(2027, 1, 20), flat(6)
    one, two = ([(d, v if i in (3, 9) else n) for i, (d, n) in enumerate(days)] for v in (1, 2))
    a, b = (reports.activity(x, 12, 30, 60, today) for x in (one, two))
    assert a == b and a["stick"][0] < a["stick"][1] and dashboard.stickiness((5, 6, 25)) == "20–24 %"


def test_activity_in_summary_csv(tmp_path):
    control, m, clock = env(tmp_path)
    for uid in (501, 502, 503):
        m.entry(uid, "text")
    prod = product(control)
    acts = (({"wau": 3, "mau": 3, "stick": None, "full": False}, ("active,7d,wau,3,,", "stickiness (too early)", "less than 30 days")),
            ({"wau": None, "mau": reports.GUARD, "stick": reports.GUARD, "full": True},
             ("active,7d,wau <3,,,", "active,30d,mau hidden,,,", "active,30d,stickiness hidden,,,")),
            ({"wau": 9, "mau": 20, "stick": (5, 5, 20), "full": True}, ("active,30d,stickiness,5.0,20,",)),
            ({"wau": 9, "mau": 20, "stick": (5, 5.5, 20), "full": True}, ("stickiness from,5.0,20,", "stickiness to,5.5,20,")))
    for act, want in acts:
        text = reports.summary_csv(prod | {"activity": act}, control.events())
        assert all(w in text for w in want), want
    control.close()


def test_every_metric_has_definition(tmp_path):
    """Плитка, столбец, CR и Drop-off — с кнопкой «?» и своим определением; в ссылку кнопка не вложена; на телефоне, где
    шапки таблицы нет, те же кнопки стоят строкой над ней."""
    control, m, _ = env(tmp_path)
    for uid in (501, 502, 503):
        m.entry(uid, "text")
    html, t = page(control), reports._T
    tips = t["TIPS"]
    for key in ("installs", "new_users", "dau", "wau", "mau_early", "stickiness", "d1", "d3", "d7", "d30", "cr", "drop", "cr_new",
                "src_d7", "src_d30"):
        assert tips[key] in html, key
    assert tips["mau"] not in html.replace(tips["mau_early"], "")
    assert not re.search(r"<a [^>]*>(?:(?!</a>).)*<details", html)
    terms = re.findall(r'<div class="terms">(.*?)</div><table', html, flags=re.S)
    assert len(terms) == 3 and all(f"{t['TIP']}: {h}" in terms[1] for h in t["COHORT_HEAD"][1:])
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
