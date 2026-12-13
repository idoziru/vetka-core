"""LOG-26 этап 8: отчёты LOG-33 — «N из M» при трёх участниках и больше, недели вместо дней, /sos только числом,
CSV без id, ников и слов, «нет данных» по записям без графиков."""

import csv
import io

from logbot import reports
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


def test_k_min(tmp_path):
    control, m, _ = env(tmp_path, uids=(501, 502))
    rep = reports.report(control.events())
    assert rep["hidden"] and rep["participants"] == 2 and set(rep) == {"participants", "hidden", "no_data", "erased"}
    assert reports.csv_text(control.events()) is None
    html = reports.render(rep)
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
    assert counts == {"entered": 3, "approved": 3, "start": 3, "consent_shown": 0, "consent_ok": 3, "country": 0,
                      "name": 0, "gender": 0, "onboarding_done": 3, "drive_start": 0, "drive_connected": 1,
                      "first_entry": 0}
    assert dict(dict(rep["blocks"])[reports.BLOCKS[-2][0]]) == {reports.BLOCKS[-2][1][0][0]: 2}  # app_open
    assert [label for label, _ in rep["funnel"]] == list(reports._T["FUNNEL"])
    html = reports.render(rep)
    n_of_m = reports._T["N_OF_M"]
    assert n_of_m.format(n=1, m=3) in html and n_of_m.format(n=0, m=3) in html and "<svg" in html
    control.close()


def test_weeks_not_days(tmp_path):
    control, m, clock = env(tmp_path)
    clock.advance(9 * 86400)
    m.track(501, "app_open")
    rep = reports.report(control.events())
    assert rep["weeks"] == [(reports._T["WEEK"].format(n=1), 3), (reports._T["WEEK"].format(n=2), 1)]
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
    html = reports.render(reports.report(control.events()))
    for name in reports.NO_DATA:
        assert reports._T["NOT_COUNTED"].format(name=name, why=reports.NO_DATA_WHY) in html
    assert html.count("<svg") == 3  # воронка, недели, части суток — у «нет данных» графиков нет
    control.close()


def test_bars_escape_and_empty():
    assert reports.bars([]) == "" and reports.bars([("x", 0)]) == ""
    svg = reports.bars([("<script>", 2), ("b", 1)])
    assert "<script>" not in svg and "&lt;script&gt;" in svg and svg.startswith("<svg")


def test_erased_anonymous_not_participant(tmp_path):
    """LOG-26 этап 10: обезличенные `delete_done` не участники и не строки CSV; на странице — одно число."""
    from logbot.metrics import ANON_WHO

    control, m, _ = env(tmp_path, uids=(501, 502))
    m.track_anon("delete_done")
    m.track_anon("delete_done")
    rep = reports.report(control.events())
    assert rep["participants"] == 2 and rep["hidden"] and rep["erased"] == 2
    assert reports._T["ERASED"].format(n=2) in reports.render(rep)
    m.track(503, "invited")
    m.track(503, "delete_requested")
    rep = reports.report(control.events())
    (title, ((label, kind),)) = reports.BLOCKS[-1]
    assert kind == "delete_requested"
    assert rep["participants"] == 3 and dict(dict(rep["blocks"])[title]) == {label: 1}
    text = reports.csv_text(control.events())
    assert ANON_WHO not in text and "delete_done" not in text and "delete_requested" in text
    control.close()
