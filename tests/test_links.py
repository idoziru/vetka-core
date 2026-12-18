"""LOG-74: генератор ссылок с метками источника — коды без коллизий, уникальные названия, запрета удаления, правки
задним числом, перенос, поиск в другой раскладке, формат `start` (≤ 64 знаков со всеми частями, прежние форматы как
раньше), засев кнопок сайтов, Acquisition по ссылкам («меньше 3», защита от вычитания, «до генератора»), страницы
админки и журнал «было → стало».

Тексты страниц — заглушки поведения (`admin._T`, `reports._T`); формулировки проверяет закрытый `tests/`."""

import json
import re
import sqlite3
from datetime import datetime, timezone
from html import escape

import pytest

from logbot import access, admin, bots, dashboard, journal as journal_mod, links, metrics, reports
from logbot.control import Control
from logbot.journal import Journal
from logbot.metrics import Metrics
from fakes import Clock, ready_guest, run
from test_admin import Env

T0 = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc).timestamp()
SEED = admin._T["LINK_SEED"]
BUTTONS = [b for b, _ in SEED["buttons"]]


@pytest.fixture
def lk(tmp_path):
    clock = Clock(T0)
    control = Control(tmp_path / "control.db", clock=clock)
    control.admins_seed(111, "owner@example.org")
    yield links.Links(control, Journal(control.conn, clock), clock)
    control.close()


@pytest.fixture
def env(cfg, tg, monkeypatch):
    e = Env(cfg, tg, monkeypatch)
    yield e
    e.close()


# --- коды и названия --------------------------------------------------------------------------------------------
def test_code_format_and_no_collisions(lk):
    src = lk.create_source("vc.ru", 1)
    codes = {lk.create_place(src["id"], f"баннер {i}", "", 1)["code"] for i in range(300)}
    assert len(codes) == 300 and all(re.fullmatch(r"[a-hj-km-np-z2-9]{4}", c) for c in codes)


def test_code_skips_taken_and_grows():
    seq = iter("aaaa" + "aaaa" + "bbbb")
    assert links.new_code(lambda c: c == "aaaa", rand=lambda _: next(seq)) == "bbbb"
    assert len(links.new_code(lambda c: len(c) == 4)) == 5  # все короткие заняты — на знак длиннее


def test_names_unique_ignoring_case_and_spaces(lk):
    vc = lk.create_source("vc.ru", 1)
    for twin in ("VC.RU", "  vc.ru ", "Vc.Ru"):
        with pytest.raises(links.Error, match="taken"):
            lk.create_source(twin, 1)
    lk.create_place(vc["id"], "Баннер  сверху", "", 1)
    with pytest.raises(links.Error, match="taken"):
        lk.create_place(vc["id"], "баннер сверху", "", 1)
    tg = lk.create_source("Канал «Дневники»", 1)
    assert lk.create_place(tg["id"], "баннер сверху", "", 1)["name"] == "баннер сверху"  # в другом источнике — можно
    with pytest.raises(links.Error, match="taken"):
        lk.rename_source(tg["id"], "VC.ru", 1)
    with pytest.raises(links.Error, match="empty"):
        lk.create_source("   ", 1)
    assert lk.create_source("Ёлка", 1)["norm"] == "елка"
    with pytest.raises(links.Error, match="taken"):
        lk.create_source("елка", 1)


def test_no_delete_anywhere(lk, env):
    src = lk.create_source("vc.ru", 1)
    row = lk.create_place(src["id"], "баннер", "", 1)
    assert not [n for n in dir(links.Links) if "delete" in n or "remove" in n or "drop" in n]
    for sql in ("DELETE FROM link_places", "DELETE FROM link_sources", "UPDATE link_places SET code='zzzz'",
                "DELETE FROM link_changes", "UPDATE link_changes SET after='x'"):
        with pytest.raises(sqlite3.IntegrityError):
            lk.conn.execute(sql)
    assert lk.place(row["id"])["code"] == row["code"]
    # в админке нет маршрута удаления: любой путь с delete/remove — не найден
    for path in ("/links/delete", "/links/remove", "/links/source/delete"):
        assert env.post(path, {"id": "1"})[0] in (404, 405)
    assert not [r for r in env.admin.app().router.routes() if "links" in r.resource.canonical and r.method == "DELETE"]


# --- правки задним числом и журнал --------------------------------------------------------------------------------
def events_for(control, m, uid, link_code, src="link"):
    ready_guest(control, uid)
    m.track(uid, "start_apply", src=src, outcome="new", link=link_code)


def test_rename_and_move_are_retroactive_with_journal(lk):
    vc, tg = lk.create_source("БОРТ", 1), lk.create_source("канал", 1)
    p = lk.create_place(vc["id"], "баннер", "весь декабрь", 1)
    m = Metrics(lk.control, b"k" * 32, clock=lk.clock)
    for uid in (501, 502, 503):
        events_for(lk.control, m, uid, p["code"])
    before = reports.links(lk.control.events(), lk.control.life(), lk.places(), [s["id"] for s in lk.sources()])
    assert before["sources"][vc["id"]]["people"] == 3 and before["sources"][tg["id"]]["people"] == 0
    lk.rename_source(vc["id"], "СНЕГ", 1)
    lk.rename_place(p["id"], "баннер сверху", 1)
    assert lk.place(p["id"])["source_name"] == "СНЕГ" and lk.place(p["id"])["code"] == p["code"]
    lk.move_place(p["id"], tg["id"], 1)
    after = reports.links(lk.control.events(), lk.control.life(), lk.places(), [s["id"] for s in lk.sources()])
    assert after["sources"][vc["id"]]["people"] == 0 and after["sources"][tg["id"]]["people"] == 3
    assert after["places"][p["id"]]["people"] == 3
    lk.set_note(p["id"], "только 18.12", 1)
    rows = lk.journal.rows()
    got = [(r["actor"], r["action"], r["obj"], lk.journal.changes([r["n"]]).get(r["n"])) for r in reversed(rows)]
    assert got == [
        ("admin:1", "link_source_create", f"source:{vc['id']}", ("", "БОРТ")),
        ("admin:1", "link_source_create", f"source:{tg['id']}", ("", "канал")),
        ("admin:1", "link_create", f"link:{p['code']}", ("", "БОРТ / баннер")),
        ("admin:1", "link_source_rename", f"source:{vc['id']}", ("БОРТ", "СНЕГ")),
        ("admin:1", "link_rename", f"link:{p['code']}", ("баннер", "баннер сверху")),
        ("admin:1", "link_move", f"link:{p['code']}", ("СНЕГ", "канал")),
        ("admin:1", "link_note", f"link:{p['code']}", ("весь декабрь", "только 18.12"))]
    assert lk.journal.verify()[0]
    with pytest.raises(links.Error, match="same"):
        lk.rename_place(p["id"], "баннер сверху", 1)
    lk.create_place(vc["id"], "баннер сверху", "", 1)
    with pytest.raises(links.Error, match="taken"):  # в источнике уже есть размещение с таким названием
        lk.move_place(p["id"], vc["id"], 1)


def test_journal_change_is_atomic_and_whitelisted(lk):
    j = lk.journal
    with pytest.raises(ValueError):
        j.append("admin:1", "promo_edit", "promo:spring", change=("a", "b"))  # «было → стало» — только у ссылок
    with pytest.raises(ValueError):
        j.append("admin:1", "link_create", "link:Bad!")
    with pytest.raises(ValueError):
        j.append("admin:1", "link_rename", "link:abcd", change=("a", "x" * 401))

    def boom(conn):
        conn.execute("INSERT INTO link_sources(id, name, norm, created_at) VALUES(77, 'x', 'x', 0)")
        raise RuntimeError("сбой")

    n = j.head()[0]
    with pytest.raises(RuntimeError):
        j.append("admin:1", "link_source_create", "source:77", change=("", "x"), apply=boom)
    assert j.head()[0] == n and lk.source(77) is None  # ни записи, ни правки


# --- поиск ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("query,text", [("VC", "vc.ru"), ("мс.ru", "vc.ru"), ("мсюкг", "vc.ru"), ("ифттук", "Banner"), (",fyyth", "баннер"),
                                        ("БАННЕР", "Баннер сверху"), ("л7а3", "k7f3"), ("  сверху ", "баннер сверху"),
                                        ("елка", "Ёлка")])
def test_search_case_and_other_layout(query, text):
    assert links.matches(query, text)


def test_search_misses():
    assert not links.matches("tg", "vc.ru", "баннер", "", "k7f3") and links.matches("", "что угодно")


# --- формат start ------------------------------------------------------------------------------------------------
def test_start_formats_new_and_old():
    assert access.parse_start("/start l_k7f3") == (True, "link") and access.start_link("/start l_k7f3") == "k7f3"
    assert access.start_tags("/start l_k7f3") == {}
    text = "/start apply_hero__l_k7f3__vc__p_Spring__r_k7"
    assert access.parse_start(text) == (True, "hero") and access.start_link(text) == "k7f3"
    assert access.start_tags(text) == {"ch": "vc", "ref": "spring"} and access.start_promo(text) == "Spring"
    assert access.start_link("/start apply_hero__l_BAD!") is None and access.start_tags("/start apply_hero__l_x") == {}
    # прежние форматы — как раньше, кода ссылки в них нет
    for old, place, tags in (("apply", "none", {}), ("apply_hero", "hero", {}), ("apply_hero__vc", "hero", {"ch": "vc"}),
                             ("apply_final__vc__r_k7", "final", {"ch": "vc", "ref": "k7"}), ("apply__r_k7", "none", {"ref": "k7"}),
                             ("p_SPRING", "promo", {"ref": "spring"}), ("apply_final__p_Spring__r_k7", "final", {"ref": "spring"})):
        assert access.parse_start("/start " + old) == (True, place), old
        assert access.start_tags("/start " + old) == tags, old
        assert access.start_link("/start " + old) is None, old
    assert access.parse_start("/start move") == (True, None)  # не заявка


def test_start_fits_telegram_with_every_part():
    """Самая длинная кнопка сайта + код ссылки наибольшей длины + канал + промокод ≤ 64 знаков; ссылка в бота
    короче. Код круга сверх предела сайт отбрасывает (`landing/tests/ref.test.js`)."""
    longest = max(BUTTONS, key=len)
    payload = f"apply_{longest}__{links.PREFIX}{'a' * 8}__{'c' * 12}__p_{'P' * 12}"
    assert len(payload) <= 64, len(payload)
    assert access.parse_start("/start " + payload) == (True, longest)
    assert len(links.PREFIX + "a" * 8) <= 64 and metrics.VALUE.fullmatch("a" * 8)
    assert len(links.bot_link("k7f3", bots.DAY)) < 64 and len(links.site_link("k7f3")) < 64


# --- засев и заявка через шлюз ------------------------------------------------------------------------------------
def test_seed_once_and_resumes(lk):
    assert lk.seed(SEED) == 2 * len(BUTTONS)
    assert lk.seed(SEED) == 0
    srcs = {s["name"]: s for s in lk.sources()}
    assert [s["bot"] for s in srcs.values()] == ["day", "voice"] and all(s["places"] == len(BUTTONS) for s in srcs.values())
    assert all(r["actor"] == "vetka" for r in lk.journal.rows())
    assert {p["created_by"] for p in lk.places()} == {None}


def test_seed_resumes_after_crash(tmp_path):
    clock = Clock(T0)
    control = Control(tmp_path / "c.db", clock=clock)
    lk = links.Links(control, Journal(control.conn, clock), clock)
    src = lk.create_source(SEED["sources"][0][0], None, "day")
    lk.create_place(src["id"], SEED["buttons"][0][1], "", None, SEED["buttons"][0][0])
    assert lk.seed(SEED) == 2 * len(BUTTONS) - 1
    control.close()


def gate_start(env, uid, payload, bot):
    mid = 7 + (bots.SHIFT if bot == bots.DAY else 0)
    m = {"message_id": mid, "date": int(T0), "from": {"id": uid, "is_bot": False, "first_name": "X"},
         "chat": {"id": uid, "type": "private"}, "text": f"/start {payload}"}
    run(env.gate.handle({"update_id": uid, "message": m}))
    rows = env.control.conn.execute("SELECT props FROM events WHERE who=? AND kind='start_apply'", (env.metrics.who(uid),))
    return json.loads(rows.fetchone()[0])


def test_gate_writes_link_code(env):
    lk = links.Links(env.control, Journal(env.control.conn), env.clock)
    lk.seed(SEED)
    vc = lk.create_source("vc.ru", 1)
    banner = lk.create_place(vc["id"], "баннер", "", 1)
    site = {s["bot"]: {p["button"]: p["code"] for p in lk.places() if p["source_id"] == s["id"]} for s in lk.sources() if s["bot"]}
    assert gate_start(env, 9001, f"l_{banner['code']}", bots.DAY) == {"src": "link", "outcome": "new", "link": banner["code"]}
    assert gate_start(env, 9002, "apply_hero", bots.DAY)["link"] == site["day"]["hero"]  # новый лендинг
    assert gate_start(env, 9003, "apply_hero", bots.VOICE)["link"] == site["voice"]["hero"]  # прежний лендинг
    assert gate_start(env, 9004, f"apply_final__l_{banner['code']}__vc", bots.DAY) == {
        "src": "final", "outcome": "new", "ch": "vc", "link": banner["code"]}  # пришёл на сайт по ссылке — её код
    assert gate_start(env, 9005, "apply_hero__l_zzzz", bots.DAY)["link"] == site["day"]["hero"]  # чужой код — как кнопка
    assert gate_start(env, 9006, "l_zzzz", bots.DAY)["link"] == "none"
    assert gate_start(env, 9007, "apply", bots.DAY)["link"] == "none"
    assert gate_start(env, 9008, "p_SPRING", bots.DAY) == {"src": "promo", "outcome": "new", "ref": "spring", "link": "none"}


# --- Acquisition по ссылкам ---------------------------------------------------------------------------------------
def acq(tmp_path, sizes: dict[str, list[int]], before: int = 0, started: int | None = None):
    """Источник → размеры его размещений (людей с первым входом по ссылке) → (`reports.links`, размещения)."""
    clock = Clock(T0)
    control = Control(tmp_path / "a.db", clock=clock)
    lk = links.Links(control, Journal(control.conn, clock), clock)
    m = Metrics(control, b"k" * 32, clock=clock)
    uid, places = 1000, []
    for name, parts in sizes.items():
        src = lk.create_source(name, 1)
        for i, n in enumerate(parts):
            p = lk.create_place(src["id"], f"{name} {i}", "", 1)
            places.append(p)
            for _ in range(n):
                uid += 1
                events_for(control, m, uid, p["code"])
                if started is None or uid % started:
                    m.entry(uid, "text")  # первая запись: New Users
    for _ in range(before):
        uid += 1
        ready_guest(control, uid)
        m.track(uid, "start_apply", src="hero", outcome="new")  # до генератора: без `link`
    out = reports.links(control.events(), control.life(), lk.places(), [s["id"] for s in lk.sources()])
    return out, {p["name"]: p["id"] for p in places}, {s["name"]: s["id"] for s in lk.sources()}, control


def test_less_than_three_and_source_sum(tmp_path):
    out, p, s, _ = acq(tmp_path, {"vc": [5, 2, 4], "tg": [1, 1], "x": [0]})
    assert out["sources"][s["vc"]]["people"] == 11 and out["places"][p["vc 1"]]["people"] is None
    # одно «меньше 3» вычислялось бы из суммы: скрыто ещё самое маленькое из показанных
    assert out["places"][p["vc 2"]]["people"] == reports.GUARD and out["places"][p["vc 0"]]["people"] == 5
    assert out["sources"][s["tg"]]["people"] is None and out["places"][p["tg 0"]]["people"] is None
    assert out["sources"][s["x"]]["people"] == 0
    assert out["before"] is None


def test_two_small_placements_need_no_extra_guard(tmp_path):
    out, p, s, _ = acq(tmp_path, {"vc": [2, 2, 6]})
    assert [out["places"][p[f"vc {i}"]]["people"] for i in range(3)] == [None, None, 6]
    assert out["sources"][s["vc"]]["people"] == 10


def test_three_and_more_are_plain_numbers(tmp_path):
    out, p, s, _ = acq(tmp_path, {"vc": [3, 4]})
    row = out["places"][p["vc 0"]]
    assert row["people"] == 3 and row["new"] == 3 and row["cr"] == (3, 3) and row["hidden"] is False
    assert row["d1"] == (0, 0)  # сутки D1 ещё ни у кого не закончились — «ещё рано»
    assert set(reports.LINK_DAYS) <= set(row)


def test_before_generator_one_row(tmp_path):
    out, *_ = acq(tmp_path, {"vetka.day": [0]}, before=4)
    assert out["before"]["people"] == 4
    (tmp_path / "b").mkdir()
    assert acq(tmp_path / "b", {"vetka.day": [0]}, before=2)[0]["before"]["people"] is None


def test_before_ignores_unlabelled_and_new_events(tmp_path):
    clock = Clock(T0)
    control = Control(tmp_path / "c.db", clock=clock)
    m = Metrics(control, b"k" * 32, clock=clock)
    for uid, props in ((1, {"src": "none"}), (2, {"src": "promo"}), (3, {"src": "hero", "link": "none"}),
                       (4, {"src": "hero"}), (5, {"src": "final", "ch": "vc"}), (6, {"src": "nav"})):
        ready_guest(control, uid)
        m.track(uid, "start_apply", outcome="new", **props)
    groups, before = reports.link_groups(control.events())
    assert groups == {} and len(before) == 3


def test_metrics_page_shows_links_table_with_toggle(env):
    lk = env.admin.links
    vc = lk.create_source("vc.ru", 1)
    p = lk.create_place(vc["id"], "баннер сверху", "", 1)
    m = env.metrics
    for uid in range(3001, 3006):
        ready_guest(env.control, uid)
        m.track(uid, "start_apply", src="link", outcome="new", link=p["code"])
    for uid in range(3101, 3104):
        ready_guest(env.control, uid)
        m.track(uid, "start_apply", src="hero", outcome="new")
    status, html, _ = env.get("/metrics")
    assert status == 200
    assert escape(reports._T["LINKS_H"]) in html and 'class="link-toggle"' in html and 'aria-controls="ls-' in html
    assert "vc.ru" in html and escape("баннер сверху") in html and escape(reports._T["LINKS_BEFORE"]) in html
    lk.rename_source(vc["id"], "СНЕГ", 1)  # переименование — задним числом, в той же таблице
    html = env.get("/metrics")[1]
    assert "СНЕГ" in html and "vc.ru" not in html


# --- страницы админки ---------------------------------------------------------------------------------------------
def test_create_link_with_new_source_and_two_copy_buttons(env):
    status, html, _ = env.post("/links/new", {"source": "", "new_source": " vc.ru ", "name": "баннер сверху",
                                              "note": "главная, 18–25 декабря"})
    assert status == 200
    row = env.admin.links.places()[0]
    assert (row["source_name"], row["name"], row["note"]) == ("vc.ru", "баннер сверху", "главная, 18–25 декабря")
    bot_url, site_url = links.bot_link(row["code"]), links.site_link(row["code"])
    assert bot_url == f"https://t.me/{bots.NAMES[bots.main_key()]}?start=l_{row['code']}"
    assert site_url == f"https://vetka.day/?l={row['code']}"
    # две ссылки — две свои кнопки «Копировать» со своим «Скопировано» и два QR
    assert html.count("data-copy=") == 2 and f'data-copy="{escape(bot_url)}"' in html and f'data-copy="{escape(site_url)}"' in html
    assert html.count(f'data-done="{escape(admin._T["COPIED"])}"') == 2
    assert f'/links/qr?id={row["id"]}&amp;to=bot' in html and f'/links/qr?id={row["id"]}&amp;to=site' in html
    assert escape(admin._T["LINKS_BOT_H"]) in html and escape(admin._T["LINKS_SITE_H"]) in html
    # тот же источник другим регистром — не дубль, а он же
    env.post("/links/new", {"source": "", "new_source": "VC.RU", "name": "пост"})
    assert len(env.admin.links.sources()) == 1 and len(env.admin.links.places()) == 2
    status, html, _ = env.post("/links/new", {"source": str(row["source_id"]), "new_source": "", "name": "Баннер  Сверху"})
    assert len(env.admin.links.places()) == 2 and escape(admin._T["LINKS_ERR"]["taken"].split(" ")[0]) in html
    status, html, _ = env.post("/links/new", {"source": "", "new_source": "", "name": "x"})
    assert len(env.admin.links.places()) == 2 and escape(admin._T["LINKS_ERR"]["source_empty"]) in html


def test_qr_png_for_each_link(env, monkeypatch):
    monkeypatch.setattr(admin.qr_mod, "png", lambda url: url.encode())  # сам PNG — test_qr.py; здесь адрес и заголовки
    lk = env.admin.links
    p = lk.create_place(lk.create_source("vc.ru", 1)["id"], "баннер", "", 1)
    for to in ("bot", "site"):
        status, body, h = env.get(f"/links/qr?id={p['id']}&to={to}")
        assert status == 200 and h["Content-Type"] == "image/png"
        assert body == (links.bot_link(p["code"]) if to == "bot" else links.site_link(p["code"]))
        assert h["Content-Disposition"] == f'attachment; filename="vetka-{p["code"]}-{to}.png"'
    assert env.get(f"/links/qr?id={p['id']}&to=x")[0] == 404 and env.get("/links/qr?id=999&to=bot")[0] == 404


def test_list_search_filter_and_columns(env):
    lk = env.admin.links
    lk.seed(SEED)
    vc = lk.create_source("vc.ru", 1)
    p = lk.create_place(vc["id"], "баннер сверху", "статья про дневники", 1)
    html = env.get("/links")[1]
    assert html.count('class="who"') == 2 * len(BUTTONS) + 1
    for q in ("мс.ru", "БАННЕР", "ДНЕВНИКИ", p["code"].upper()):
        html = env.get("/links?q=" + q)[1]
        assert html.count('class="who"') == 1 and escape("баннер сверху") in html, q
    html = env.get(f"/links?s={vc['id']}")[1]
    assert html.count('class="who"') == 1
    html = env.get("/links?s=" + str(next(x["id"] for x in lk.sources() if x["bot"] == "day")))[1]
    assert html.count('class="who"') == len(BUTTONS) and escape(admin._T["LINKS_BY_VETKA"]) in html


def test_list_and_card_hide_one_or_two_people(env):
    lk = env.admin.links
    src = lk.create_source("vc.ru", 1)
    small, big, guarded = (lk.create_place(src["id"], name, "", 1) for name in ("пост", "баннер", "рассылка"))
    for n, (row, count) in enumerate(((small, 2), (big, 7), (guarded, 3))):
        for i in range(count):
            ready_guest(env.control, 4000 + 10 * n + i)
            env.metrics.track(4000 + 10 * n + i, "start_apply", src="link", outcome="new", link=row["code"])
    html = env.get("/links")[1]
    assert html.count(escape(reports._T["LESS_K"])) == 1 and html.count(escape(reports._T["GUARDED"])) == 1
    assert ">7<" in html and ">3<" not in html
    assert escape(reports._T["LESS_K"]) in env.get(f"/links?id={small['id']}")[1]


def test_edit_forms_and_journal_page(env):
    lk = env.admin.links
    a, b = lk.create_source("БОРТ", 1), lk.create_source("канал", 1)
    p = lk.create_place(a["id"], "баннер", "", 1)
    env.post("/links/rename", {"id": str(p["id"]), "name": "баннер сверху"})
    env.post("/links/source/rename", {"id": str(p["id"]), "source": str(a["id"]), "name": "СНЕГ"})
    env.post("/links/move", {"id": str(p["id"]), "source": str(b["id"])})
    env.post("/links/note", {"id": str(p["id"]), "note": "пост 18.12"})
    row = lk.place(p["id"])
    assert (row["name"], row["source_name"], row["note"], row["code"]) == ("баннер сверху", "канал", "пост 18.12", p["code"])
    assert lk.source(a["id"])["name"] == "СНЕГ"
    status, html, _ = env.post("/links/move", {"id": str(p["id"]), "source": str(b["id"])})
    assert escape(admin._T["LINKS_ERR"]["same"]) in html
    html = env.get("/journal")[1]
    for was, now in (("баннер", "баннер сверху"), ("БОРТ", "СНЕГ"), ("СНЕГ", "канал")):
        assert escape(admin._T["JOURNAL_CHANGE"].format(before=was, after=now)) in html, (was, now)
    assert escape(admin._T["JOURNAL_ACTIONS"]["link_move"]) in html


def test_links_in_menu(env):
    assert ("/links", admin.NAV_ICON["/links"]) and any(p == "/links" for _, g in admin.NAV_GROUPS for p in g)
    assert admin.SECTIONS["/links"] == "links" and env.get("/links")[0] == 200


def test_site_buttons_table_has_only_buttons(tmp_path):
    """«Кнопки на сайте»: прямая ссылка в бота (`link`), заявка без места (`none`) и промокод (`promo`) — не кнопки, в
    таблицу не идут; «другие» и защита от вычитания считаются уже без них. Приглашение по нику — как до LOG-74."""
    clock = Clock(T0)
    control = Control(tmp_path / "c.db", clock=clock)
    m = Metrics(control, b"k" * 32, clock=clock)
    uid = 100
    for src, n in (("link", 19), ("none", 4), ("promo", 3), ("hero", 5), ("final", 1)):
        for _ in range(n):
            uid += 1
            m.track(uid, "start_apply", src=src, outcome="new", link="none")
    for _ in range(3):
        uid += 1
        m.track(uid, "invited")
    rep = reports.product(control.events(), control.life(), control.dau(14), control.costs())
    places = {r["key"]: r["people"] for r in rep["places"]}
    assert places == {"hero": 5, "other": 4}  # final (1) не один в «других»: к нему ушла самая маленькая группа, ник (3)
    assert not {"link", "none", "promo"} & set(places)
    assert {r["key"] for r in rep["channels"]} >= {"none"}  # каналы прежние: там эти люди остаются
    control.close()


def test_generator_links_lead_to_new_bot():
    """На проде включены оба бота (`main` → `bots.pick_main`): главный — @vetka_day_bot, туда и ведут ссылки
    генератора. Без токена нового бота — прежний."""
    assert bots.pick_main({bots.VOICE: 1, bots.DAY: 2}) == bots.DAY == bots.pick_main({bots.DAY: 1})
    assert bots.pick_main({bots.VOICE: 1}) == bots.VOICE
    was = bots.main_key()
    try:
        bots.set_main(bots.pick_main({bots.VOICE: 1, bots.DAY: 2}))
        assert links.bot_link("k7f3") == "https://t.me/vetka_day_bot?start=l_k7f3"
    finally:
        bots.set_main(was)
