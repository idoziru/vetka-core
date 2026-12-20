"""LOG-63: админка на сотни людей — поиск, фильтры, сортировка, страницы и карточка в «Людях», фильтры «Журнала»,
графики «ИИ и лимитов» и «Метрик» с правилом «меньше трёх» (и без возможности вычесть), чужой HTML в именах."""

import re
from datetime import datetime, timedelta
from html import escape
from urllib.parse import quote, unquote

import pytest

from logbot import admin, adminui, charts, dashboard, marks as marks_mod, reports
from fakes import ready_guest
from test_admin import GUEST, OWNER, PAGES, env  # noqa: F401 — фикстура

T = admin._T


def crowd(env, n: int) -> None:
    """`n` человек по приглашению, у каждого i потрачено i % 100 ответов."""
    for i in range(n):
        uid, nick = 10_000 + i, f"person_{i:03d}"
        env.control.allow_add(nick)
        env.control.allow_bind(nick, uid)
        ready_guest(env.control, uid)
        env.control.add_guest(uid)
        if i % 100:
            env.limits.charge(uid, i % 100)
            env.limits.add(uid, (i % 100) / 10)
    env.control.conn.commit()


def names(html: str) -> list[str]:
    return re.findall(r'<a class="who" href="[^"]*">([^<]*)</a>', html)


def chip(html: str, key: str) -> int:
    return int(re.search(rf'>{re.escape(T["PEOPLE_FILTERS"][key])} <span class="chip-n">(\d+)</span>', html).group(1))


# --- «Люди» ---------------------------------------------------------------------------------------------------------

def test_people_pages_sort_and_state_in_address(env):  # noqa: F811
    crowd(env, 120)
    first = env.get("/people")[1]
    assert len(names(first)) == 50 and names(first)[0] == "@person_099"  # сначала те, у кого ответы на исходе
    assert T["PAGER"]["range"].format(a=1, b=50, n=120) in first
    second, third = env.get("/people?p=2")[1], env.get("/people?p=3")[1]
    assert len(names(third)) == 20 and len({*names(first), *names(second), *names(third)}) == 120
    assert names(env.get("/people?p=999")[1]) == names(third)  # за краем — последняя страница
    assert names(env.get("/people?s=name")[1])[:2] == ["@person_000", "@person_001"]
    assert names(env.get("/people?s=name&d=desc")[1])[0] == "@person_119"
    assert names(env.get("/people?s=usd&d=desc")[1])[0] == "@person_099"
    html = env.get("/people?s=name&d=desc")[1]
    assert 'aria-sort="descending"' in html and "s=name&amp;d=asc" in html  # повторное нажатие — обратный порядок
    assert "s=name&amp;d=desc&amp;p=2" in html  # страница помнит сортировку
    for junk in ("p=-1", "p=abc", "s=uid", "d=up", "f=zzz", "p=" + "9" * 40, "q=" + "x" * 500):
        assert env.get("/people?" + junk)[0] == 200, junk


def test_people_search(env):  # noqa: F811
    crowd(env, 60)
    env.control.apply(333, lambda taken: "ёлка")
    assert names(env.get("/people?q=@PERSON_05")[1]) == [f"@person_0{n}" for n in range(59, 49, -1)]
    assert names(env.get("/people?q=" + quote("ЕЛКА"))[1]) == ["ёлка"]
    html = env.get("/people?q=nobody")[1]
    assert names(html) == [] and T["NOT_FOUND"] in html and 'value="nobody"' in html


def test_people_filters_and_counts(env):  # noqa: F811
    crowd(env, 10)
    for uid, n in ((10_001, 90), (10_002, 98)):  # 91 и 100 из 100
        env.limits.charge(uid, n)
    env.control.access_unlimited(10_003, True, 1, env.limits.period(10_003), env.limits.month())
    env.control.limit_row(10_002, env.limits.month())
    env.control.limit_word(10_002, lambda taken: "дуб")
    env.control.limit_ask(10_002, 0)
    env.control.drive_connect(10_004, b"x", "folder")
    env.control.admit_guest(555, "apply")
    env.control.apply(555, lambda taken: "кедр")
    env.control.decide("кедр", "approved")
    html = env.get("/people")[1]
    got = {key: chip(html, key) for key in admin.PEOPLE_FILTERS}
    assert got == {"": 11, "ask": 1, "low": 2, "unlimited": 1, "nodrive": 9, "unfinished": 1}
    for key, want in (("ask", {"@person_002"}), ("low", {"@person_001", "@person_002"}), ("unlimited", {"@person_003"}),
                      ("unfinished", {"кедр"})):
        assert set(names(env.get("/people?f=" + key)[1])) == want, key
    assert T["PEOPLE_ASKS"] in env.get("/people?f=ask")[1]


def test_person_card_keeps_list_state(env):  # noqa: F811
    """Карточка открывается по непрозрачному номеру; «К списку» и итог действия возвращают тот же фильтр и страницу."""
    crowd(env, 60)
    html = env.get("/people?q=person&s=name&p=2")[1]
    href = re.search(r'<tr data-href="([^"]+)"', html).group(1).replace("&amp;", "&")
    assert "person_050" not in unquote(href)
    status, card, _ = env.get(href)
    assert status == 200 and "@person_050</h1>" in card and 'href="/people?q=person&amp;s=name&amp;p=2"' in card
    back = re.search(r'name="back" value="([^"]*)"', card).group(1).replace("&amp;", "&")
    preview = env.post("/people/extend", {"who": "@person_050", "answers": "10", "back": back})[1]
    assert "@person_050" in preview and "q=person&amp;s=name&amp;p=2&amp;card=" in preview  # «Отмена» — на карточку
    token = re.search(r'name="token" value="([^"]*)"', preview).group(1)
    done = env.post("/people/extend/confirm", {"token": token, "answers": "10", "who": "@person_050", "back": back})[1]
    assert "@person_050</h1>" in done and T["PEOPLE_ANSWERS"].format(spent=50, allowance=110) in done
    assert 'href="/people?q=person&amp;s=name&amp;p=2"' in done
    evil = env.post("/people/extend", {"who": "@person_050", "answers": "10", "back": "q=%22%3E%3Cscript%3E&s=//evil.test"})[1]
    assert "<script>&" not in evil and "evil.test" not in evil and 'q="><' not in evil


def test_person_card_unknown_and_rights(env):  # noqa: F811
    crowd(env, 3)
    card = env.admin.session.person("@person_001")
    assert T["CARD_MISSING"] in env.get("/people?card=nope")[1]
    status, html, headers = env.get("/people?card=" + card, auth=False)
    assert status == 302 and "person_001" not in html
    env.control.admin_add(GUEST, "second@example.org", 1)
    cookie = env.cookie(GUEST)
    env.control.admin_remove(2)
    assert env.get("/people?q=person", auth=cookie)[0] == 302  # снятый админ
    form = {"who": "@person_001", "answers": "10"}
    assert env.post("/people/extend", form, csrf=False)[0] == 403
    assert env.post("/people/extend", form, headers={"Origin": "https://evil.test"})[0] == 403
    assert env.limits.answers_allowance(10_001) == 100


def test_foreign_html_is_text_everywhere(env):  # noqa: F811
    evil = '<img src=x onerror=alert(1)>"\''
    env.control.apply(333, lambda taken: evil)
    for path in ("/", "/people", "/people?q=" + quote(evil), "/people?card=" + env.admin.session.person(evil), "/access",
                 "/access?q=" + quote(evil), "/promo?q=" + quote(evil), "/journal?who=" + quote(evil) + "&from=" + quote(evil)):
        status, html, _ = env.get(path)
        assert status == 200 and "<img src=x" not in html, path
    assert escape(evil) in env.get("/people")[1]


@pytest.mark.parametrize("n", [0, 1, 7, 100, 300])
def test_pages_open_for_any_number_of_people(env, n):  # noqa: F811
    crowd(env, n)
    for i in range(n):
        env.metrics.track(10_000 + i, "invited")
        if i % 3 == 0:
            env.metrics.entry(10_000 + i, "text")
    for path in PAGES:
        status, html, _ = env.get(path)
        assert status == 200, path
        assert " style=" not in html and html.count("<tr data-href") <= admin.PAGE, path
    if not n:
        assert T["PEOPLE_EMPTY"] in env.get("/people")[1]


def test_home_calm_and_broken(env):  # noqa: F811
    """Решать нечего — спокойная строка; поломка — первой и без «решать нечего»."""
    item = {"key": "x", "title": "Связь", "line": "", "todo": "Подождите", "details": "", "age": None, "loop": False}
    env.admin.notify = None
    env.admin._health = lambda: [{**item, "level": "ok"}]
    html = env.get("/")[1]
    assert T["FEED_CALM"] in html and T["HEALTH_TOTAL"]["ok"] in html and T["FEED_TODO_H"] not in html
    env.admin._health = lambda: [{**item, "level": "bad"}]
    html = env.get("/")[1]
    assert T["FEED_CALM"] not in html and T["HEALTH_TOTAL"]["bad"].format(names="Связь") in html and "Подождите" in html


def test_home_counts_same_people_as_list(env):  # noqa: F811
    crowd(env, 5)
    env.control.apply(333, lambda taken: "кедр")
    rows = env.admin._people_rows()
    assert env.control.people_counts() == (len(rows), sum(p["stage"] == "open" for p in rows)) == (6, 5)


def test_home_mau_and_stickiness_same_as_metrics(env, monkeypatch):  # noqa: F811
    """LOG-73: MAU и Stickiness на главной — те же значения, пояснения и подсказки, что в «Метриках»; скрытое скрыто и там, и там."""
    for uid in (GUEST, 333, 444):
        ready_guest(env.control, uid)
        env.metrics.track(uid, "invited")
        env.metrics.entry(uid, "text")
    t = reports._T

    def tiles(path):
        out = {}
        for label in (t["KPI_MONTH"], t["KPI_STICK"]):
            part = env.get(path)[1].split(f'<span class="stat-label">{escape(label)}')[1]
            out[label] = part[:re.search(r'<(?:a|div) class="stat"|</div></div>(?:<section|</div>)', part).start()]
        return {k: (re.search(r'class="stat-value[^>]*>([^<]*)<', v)[1], re.findall(r'class="stat-note">([^<]*)<', v),
                    re.search(r'class="tip-text">([^<]*)<', v)[1]) for k, v in out.items()}

    early = {"wau": 3, "mau": 3, "stick": None, "full": False}
    full = early | {"full": True}
    for act, mau, stick in ((early, "3", t["TOO_EARLY"]), (full | {"mau": 12, "stick": (4, 4.5, 12)}, "12", "4,0–4,5"),
                            (full | {"mau": None, "stick": reports.GUARD}, t["LESS_K"], t["GUARDED"]),
                            (full | {"mau": reports.GUARD, "stick": reports.GUARD}, t["GUARDED"], t["GUARDED"])):
        monkeypatch.setattr(env.admin, "_activity", lambda a=act: a)
        home = tiles("/")
        assert home == tiles("/metrics")
        got = home[t["KPI_MONTH"]], home[t["KPI_STICK"]]
        assert got[0][0] == mau and stick in got[1][0]
        notes = ([], []) if act["full"] else ([t["KPI_MONTH_EARLY"]], [t["KPI_STICK_EARLY"]])
        assert (got[0][1], got[1][1]) == notes
        assert got[0][2] == t["TIPS"]["mau" if act["full"] else "mau_early"] and got[1][2] == t["TIPS"]["stickiness"]
    monkeypatch.undo()
    assert tiles("/") == tiles("/metrics") and env.get("/")[1].count('class="stat"') == 6
    assert env.get("/")[1].count('href="/metrics" aria-label=') == 4


# --- «Журнал» -------------------------------------------------------------------------------------------------------

def test_journal_filters(env):  # noqa: F811
    j, start = env.admin.journal, env.clock.t
    for i in range(130):
        j.append("admin:1", "view", "spend")
    j.append("admin:1", "invite")
    j.append("vetka", "heirs_due", "case:7")
    env.clock.advance(3 * 86400)
    j.append("admin:2", "approve")
    env.control.admin_add(GUEST, "second@example.org", 1)
    before = list(map(tuple, env.control.conn.execute("SELECT * FROM admin_journal ORDER BY n")))
    words = T["JOURNAL_ACTIONS"]

    def rows(query=""):
        return re.findall(r'<td class="c-name" data-label="[^"]*">([^<]*)</td>', env.get("/journal" + query)[1])

    assert rows() == [words["approve"], words["heirs_due"], words["invite"]]  # просмотры по умолчанию не видны
    assert set(rows("?show=views")) == {words["view"]} and len(rows("?show=views")) == admin.PAGE
    assert len(rows("?show=all&p=3")) > 30
    assert rows("?who=2") == [words["approve"]] and rows("?who=vetka") == [words["heirs_due"]]
    day = datetime.fromtimestamp(start, env.admin.shared.cfg.tz).date()
    assert rows(f"?to={day}") == [words["heirs_due"], words["invite"]]
    assert rows(f"?from={day + timedelta(days=1)}") == [words["approve"]]
    assert len(rows("?from=31.02.2026&who=77")) == 3  # мусор — как без фильтра
    after = list(map(tuple, env.control.conn.execute("SELECT * FROM admin_journal ORDER BY n")))
    assert after[:len(before)] == before and j.verify()[0]  # записи и цепочка не тронуты


# --- графики и «меньше трёх» ------------------------------------------------------------------------------------------

def marks(html: str) -> list[str]:
    return re.findall(r'class="hit" data-t="[^"]*" data-v="([^"]*)"', html)


def test_active_chart_never_shows_one_or_two():
    raw = [("2026-12-01", 0), ("2026-12-02", 1), ("2026-12-03", 2), ("2026-12-04", 3), ("2026-12-05", 12)]
    html = dashboard.active_chart(reports.hide_few(raw))
    few, people = reports._T["DAU_FEW"], reports._T["PEOPLE"]
    assert marks(html) == [dashboard.plural(0, people), few, few, dashboard.plural(3, people), dashboard.plural(12, people)]
    other = dashboard.active_chart(reports.hide_few([(d, {1: 2, 2: 1}.get(n, n)) for d, n in raw]))
    assert html == other  # ни высота, ни подсказка, ни таблица не выдают, один там человек или два
    assert html.count(f"<td data-label=\"{reports._T['DAU_HEAD'][1]}\">{reports.LESS_K}</td>") == 2
    assert 'tabindex="0"' in html and "<details" in html


def test_chart_without_visible_values_has_no_scale():
    """Два скрытых дня: шкала с придуманными числами выглядела бы как данные."""
    html = charts.columns([charts.Bar("a", "a", "x", None), charts.Bar("b", "b", "0", (0.0,))], "l", axis=lambda v: f"${v:g}")
    assert "$" not in html and html.count('class="few"') == 1 and 'class="zero"' in html


def spend(env, uid: int, day: str, usd: float) -> None:  # noqa: F811
    env.registry.by_uid[uid].db.ins("INSERT INTO usage(hour, task, model, usd, ms, status) VALUES(?,?,?,?,?,?)",
                                    day + "T12", "echo", "m", usd, 1, "ok")


def test_spend_by_day_hides_few_and_subtraction():
    """Один скрытый день вычислялся бы как месяц минус остальные — прячется и второй."""
    days = [f"2026-12-{d:02d}" for d in range(1, 6)]
    three = {d: 1.0 for d in days[:4]}
    rows = dict(reports.daily_spend([three, three, {**three, days[4]: 7.77}], days))
    assert rows[days[4]] is None and sum(v is None for v in rows.values()) >= 2
    assert all(v is None or abs(v - 3) < 1e-9 for v in rows.values())
    full = dict(reports.daily_spend([three, three, three], days))
    assert full == {**{d: 3.0 for d in days[:4]}, days[4]: 0.0}


def test_spend_page_days_from_boxes(env):  # noqa: F811
    for uid in (333, 444):
        ready_guest(env.control, uid)
        env.control.add_guest(uid)
    env.registry.admit_ready()
    today = datetime.fromtimestamp(env.clock.t, env.admin.shared.cfg.tz).date()
    days = [(today - timedelta(days=i)).isoformat() for i in (3, 2, 1)]
    for uid in (GUEST, 333, 444):
        env.limits.add(uid, 4.0)
        for d in days[:2]:
            spend(env, uid, d, 1.0)
    spend(env, GUEST, days[2], 1.23)
    html = env.get("/spend")[1]
    assert T["SPEND_HIDDEN"] in marks(html) and "1.23" not in html
    assert "eval" not in html and html.count("$12.00") >= 1


def test_spend_under_three_people_has_no_money(env):  # noqa: F811
    for uid in (GUEST, 333):
        ready_guest(env.control, uid)
        env.limits.add(uid, 2.5)
    for path in ("/spend", "/"):
        html = re.sub(r"<script.*?</script>", "", env.get(path)[1], flags=re.S)
        assert "2.5" not in html and "$5" not in html, path
    assert "$" not in re.sub(r"<script.*?</script>", "", env.get("/spend")[1], flags=re.S)


def test_metrics_ranges(env):  # noqa: F811
    for uid in (GUEST, 333, 444):
        ready_guest(env.control, uid)
        env.metrics.track(uid, "invited")
        env.metrics.entry(uid, "text")
    for query, n in (("", 30), ("?days=14", 14), ("?days=90", 90), ("?days=9999", 30), ("?days=x", 30)):
        html = env.get("/metrics" + query)[1]
        section = html.split('id="active"')[1].split("</section>")[0]
        assert len(marks(section)) == n, query


def test_group_next_to_small_one_is_hidden_too():
    """Целое минус видимые группы выдало бы группу из одного человека: самая маленькая из видимых тоже скрыта."""
    assert reports._guarded({"a": 4, "b": 9, "c": 1}) == {"a"}
    assert reports._guarded({"a": 4, "b": 1, "c": 2}) == set()  # скрытых уже трое
    assert reports._guarded({"a": 4, "b": 9}) == set()
    assert reports._few(reports.GUARD) == "people hidden"


# --- кирпичи --------------------------------------------------------------------------------------------------------

def test_pager_and_page_of():
    words = T["PAGER"]
    assert adminui.pager(1, 50, 50, str, words) == ""
    html = adminui.pager(2, 50, 120, lambda n: f"/x?p={n}&q=<", words)
    assert words["range"].format(a=51, b=100, n=120) in html and 'href="/x?p=3&amp;q=&lt;"' in html
    assert [adminui.page_of(x, 50, 120) for x in ("", "0", "2", "9", "-1", "²")] == [1, 1, 2, 3, 1, 1]


def test_owner_absent_from_addresses(env):  # noqa: F811
    crowd(env, 2)
    html = env.get("/people")[1]
    assert not re.search(r'href="[^"]*(?:10000|10001|' + str(OWNER) + r')', html)
    assert all("person" not in h for h in re.findall(r'data-href="([^"]+)"', html))


def test_action_calls_the_person_as_the_list_does(env):  # noqa: F811
    """Приглашённый по нику в подтверждении и в итоге назван ником; слово, которое пойдёт в журнал, — отдельной строкой."""
    crowd(env, 2)
    word = env.admin.desk.word(10_001)
    html = env.post("/people/extend", {"who": "@person_001", "answers": "50"})[1]
    facts = html[html.index('<div class="prose measure">'):html.index('name="token"')]
    assert "@person_001" in facts and facts.count(word) == 1
    assert escape(T["CONFIRM_JOURNAL_WORD"].format(word=word)) in facts
    token = re.search(r'name="token" value="([^"]+)"', html)[1]
    done = env.post("/people/extend/confirm", {"who": "@person_001", "answers": "50", "token": token})[1]
    assert any(escape(T[k].format(word="@person_001", n=50, after=150)) in done for k in ("ADD_DONE", "ADD_DONE_NOT_SENT"))
    row = next(r for r in env.admin.journal.rows() if r["action"] == "extend")
    assert row["obj"].startswith(word + ":") and "person_001" not in row["obj"]


def _prices(*people):
    return [{"reply": {"2026-12-01": list(r)}, "first": {}} for r in people]


def test_price_per_message_hides_one_or_two_people():
    """LOG-85: цена сообщения — деньги дня на число дошедших; меньше трёх получивших — прочерк."""
    days = ["2026-12-01"]
    three = _prices((0.10, 1, 1000, 900), (0.20, 3, 1000, 0), (0.30, 2, 2000, 1100))
    ((day, reply, first, hit),) = reports.daily_prices(three, days)
    assert (day, round(reply, 6), first, hit) == ("2026-12-01", 0.1, None, 0.5)
    assert reports.daily_prices(three[:2], days) == [("2026-12-01", None, None, None)]
    silent = _prices((0.10, 1, 1, 0), (0.20, 3, 1, 0), (0.30, 0, 1, 0))  # третьему ответ не дошёл
    assert reports.daily_prices(silent, days)[0][1] is None


def test_price_table_from_boxes(env):  # noqa: F811
    for uid in (333, 444):
        ready_guest(env.control, uid)
        env.control.add_guest(uid)
    env.registry.admit_ready()
    now = env.clock()
    day = datetime.fromtimestamp(now, env.registry.shared.cfg.tz).strftime("%Y-%m-%d")
    assert admin._T["SPEND_PRICE_FEW"] in env.get("/spend")[1]
    for n, uid in enumerate((GUEST, 333, 444)):
        db = env.registry.by_uid[uid].db
        for task, usd in (("echo", 0.03), ("judge:reply", 0.01), ("triage:batch", 0.002), ("proactive_now", 0.05), ("lookback:days", 9.0)):
            db.ins("INSERT INTO usage(hour, task, model, input, cache_write, cache_read, usd, ms, status) VALUES(?,?,?,?,?,?,?,?,?)",
                   day + "T12", task, "m", 100, 0, 300, usd, 1, "ok")
        marks_mod.remember(db, [10 * n + 1, 10 * n + 2], "echo", "Ответ", now, now)
        marks_mod.remember(db, [10 * n + 3], "pro_now", "Первой", now, now)
    html = env.get("/spend")[1]
    assert "$0.042" in html and "$0.050" in html and "75 %" in html and "Ответ<" not in html
