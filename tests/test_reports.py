"""LOG-26 этап 8: отчёты LOG-33 — «N из M» при трёх участниках и больше, недели вместо дней, /sos только числом,
CSV без id, ников и слов, «нет данных» по записям без графиков."""

import csv
import io
from datetime import datetime, timezone

from logbot import charts, dashboard, reports
from logbot.control import Control
from logbot.metrics import Metrics
from fakes import Clock, ready_guest

NICKS = {501: "nick_one", 502: "nick_two", 503: "nick_three", 504: "nick_four"}


def env(tmp_path, uids=(501, 502, 503)):
    clock = Clock()
    control = Control(tmp_path / "control.db", clock=clock)
    control.admins_seed(111, "")  # LOG-40: OWNER_TELEGRAM_ID — только роль админа
    m = Metrics(control, b"k" * 32, clock=clock)
    for uid in uids:
        control.allow_add(NICKS[uid])
        control.allow_bind(NICKS[uid], uid)
        ready_guest(control, uid)
        for kind in ("invited", "start", "consent_ok", "onboarding_done"):
            m.track(uid, kind)
    return control, m, clock


def page(rep, control):
    today = datetime.fromtimestamp(control.clock(), timezone.utc).date()
    prod = {} if rep["hidden"] else reports.product(control.events(), control.life(), control.dau(14), control.costs())
    act = reports.activity(control.dau(30), control.active_people(7), control.active_people(30), len(control.life()), today)
    return dashboard.render(rep, prod, reports.hide_few(control.dau(14)), act, today)


def test_k_min(tmp_path):
    control, m, _ = env(tmp_path, uids=(501, 502))
    rep = reports.report(control.events())
    assert rep["hidden"] and rep["participants"] == 2 and set(rep) == {"participants", "hidden", "no_data", "erased"}
    assert reports.csv_text(control.events()) is None
    html = page(rep, control)
    assert reports.FEW in html and "<svg" not in html
    m.track(503, "invited")
    rep = reports.report(control.events())
    assert not rep["hidden"] and rep["funnel_base"] == 3
    control.close()


def test_funnel_n_of_m(tmp_path):
    control, m, _ = env(tmp_path)
    m.track(501, "drive_connected")
    m.track(501, "app_open")
    m.track(502, "app_open")
    m.track(504, "start_apply", src="landing", outcome="repeat")  # повтор заявки — не вход в воронку
    rep = reports.report(control.events())
    counts = dict(zip(reports.FUNNEL_KEYS, (n for _, n in rep["funnel"])))
    assert counts == {"entered": 3, "approved": 3, "start": 3, "consent_shown": 0, "consent_ok": 3,
                      "name": 0, "onboarding_done": 3, "drive_start": 0, "drive_connected": 1,
                      "first_entry": 0}
    assert dict(dict(rep["blocks"])[reports.BLOCKS[-2][0]]) == {reports.BLOCKS[-2][1][0][0]: 2}  # app_open
    assert [label for label, _ in rep["funnel"]] == list(reports._T["FUNNEL"])
    html = page(rep, control)
    n_of_m = reports._T["N_OF_M"]
    assert n_of_m.format(n=0, m=3) in html and "<b>1</b>" in html and "<progress" in html  # Диск — только числом
    control.close()


def test_weeks_not_days(tmp_path):
    control, m, clock = env(tmp_path)
    clock.advance(9 * 86400)
    m.track(501, "app_open")
    rows = list(csv.DictReader(io.StringIO(reports.csv_text(control.events()))))
    assert tuple(rows[0]) == reports.CSV_FIELDS and "day_n" not in rows[0]
    assert {r["week"] for r in rows} == {"1", "2"}
    control.close()


def test_sos_only_count(tmp_path):
    control, m, _ = env(tmp_path)
    for uid in (501, 501, 502):
        m.track(uid, "sos_open", via="box")
    rep = reports.report(control.events())
    assert rep["sos"] == 3
    assert "sos_open" not in reports.csv_text(control.events())
    assert sum(n for _, n in rep["hours"]) == len(control.events()) - 3  # sos не в распределении
    control.close()


def test_csv_weeks_no_ids(tmp_path):
    control, m, _ = env(tmp_path)
    control.apply(504, lambda taken: "кедр")
    m.track(504, "start_apply", src="landing", outcome="new")
    text = reports.csv_text(control.events())
    for secret in ("501", "502", "503", "504", "111", "кедр", *NICKS.values(), "Гость", "Кипр"):
        assert secret not in text.replace(",", " ").split() and secret not in text
    rows = list(csv.DictReader(io.StringIO(text)))
    assert {r["who"] for r in rows} == {m.who(u) for u in (501, 502, 503, 504)}
    assert any(r["props"] == '{"outcome": "new", "src": "landing"}' for r in rows)
    control.close()


def test_no_data_marked(tmp_path):
    control, _, _ = env(tmp_path)
    html = page(reports.report(control.events()), control)
    for name in reports.NO_DATA:
        assert f"<li>{name}</li>" in html
    assert reports.NO_DATA_WHY in html
    control.close()


def test_chart_escape_and_empty():
    """Чужой HTML в подписи не становится разметкой; пустой и нулевой график рисуются без деления на ноль."""
    assert "<svg" in charts.columns([], "x") and "<svg" in charts.columns([charts.Bar("a", "a", "0", (0.0,))], "x")
    html = charts.columns([charts.Bar("<script>", "<b>", '"><i>', (2.0,)), charts.Bar("b", "b", "1", (1.0,))], "<u>")
    assert not any(x in html for x in ("<script>", "<b>", "<i>", "<u>")) and "&lt;script&gt;" in html


def test_erased_anonymous_not_participant(tmp_path):
    """LOG-26 этап 10: обезличенные `delete_done` не участники и не строки CSV; на странице — одно число."""
    from logbot.metrics import ANON_WHO

    control, m, _ = env(tmp_path, uids=(501, 502))
    m.track_anon("delete_done")
    m.track_anon("delete_done")
    rep = reports.report(control.events())
    assert rep["participants"] == 2 and rep["hidden"] and rep["erased"] == 2
    assert reports._T["ERASED"].format(n=2) in page(rep, control)
    m.track(503, "invited")
    m.track(503, "delete_requested")
    rep = reports.report(control.events())
    (title, ((label, kind),)) = reports.BLOCKS[-1]
    assert kind == "delete_requested"
    assert rep["participants"] == 3 and dict(dict(rep["blocks"])[title]) == {label: 1}
    text = reports.csv_text(control.events())
    assert ANON_WHO not in text and "delete_done" not in text and "delete_requested" in text
    control.close()
