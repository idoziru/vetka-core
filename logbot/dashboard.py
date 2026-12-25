"""Страница «Метрики» админки (LOG-63): вид отчётов `reports.py` — главные числа, DAU по дням, воронка, удержание по
волнам и кривой (LOG-73), источники, себестоимость; остальное свёрнуто. Здесь только разметка: определения метрик, правило «меньше
трёх» и защита от вычитания — в `reports.py`, сюда приходят уже готовые ячейки. Скрытого числа здесь нет, поэтому его
нет и в графике, и в подсказке, и в таблице под ним.

LOG-73: названия метрик — как принято в мобильных играх, без расшифровки рядом; определение — по «?» у каждой (`TIPS` в
behavior/reports.json, `term`).
"""

from __future__ import annotations

from datetime import date, timedelta
from html import escape

from . import adminui as ui, charts, reports
from .reports import GUARD, K_MIN, PCT_MIN

_T = reports._T
RANGES = (14, 30, 90)  # дней на графике активных людей
DRIVE_STEPS = frozenset({"drive_start", "drive_connected"})  # Диск подключать не обязательно: в потерях не участвует
WAVES_SHOWN = 12  # недельных волн на виду, остальные — под раскрытием
MONEY_SINCE = date(2026, 12, 13)  # с этого дня считаются траты по месяцам (`guest_spend`, `cost`): первый месяц неполный


def plural(n: int, forms) -> str:
    """«1 человек», «2 человека», «5 человек»: `forms` — три формы."""
    i = 0 if n % 10 == 1 and n % 100 != 11 else 1 if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else 2
    return f"{n} {forms[i]}"


def day_name(day: str, year: bool = False) -> str:
    """`2026-12-07` → «7 декабря»."""
    d = date.fromisoformat(day)
    return f"{d.day} {_T['MONTHS_OF'][d.month - 1]}" + (f" {d.year}" if year else "")


def month_name(month: str) -> str:
    y, m = month.split("-")
    return f"{_T['MONTHS'][int(m) - 1]} {y}"


def month_days(month: str, today: date) -> str:
    """Какие числа месяца UTC вошли в сумму: «с 13 по 16», «1-е число»; прошедший полный месяц — пусто. `today` — по UTC."""
    y, m = (int(x) for x in month.split("-"))
    first, last = date(y, m, 1), date(y + m // 12, m % 12 + 1, 1) - timedelta(days=1)
    a, b = first, last
    if first < MONEY_SINCE <= last:
        a = MONEY_SINCE
    running = first <= today <= last
    if running:
        b = max(a, today)
    if a == first and not running:
        return ""
    return _T["DAYS_ONE"].format(a=a.day) if a == b else _T["DAYS_FROM_TO"].format(a=a.day, b=b.day)


def month_span(month: str, today: date) -> str:
    """Месяц, за который посчитана сумма: «декабрь 2026, с 13 по 16», а полный — просто «январь 2027»."""
    days = month_days(month, today)
    return month_name(month) + (f", {days}" if days else "")


def wave_name(wave: str) -> str:
    """`2026-w51` → «14–20 декабря 2026»: люди не помнят номера недель."""
    if wave == "all":
        return _T["ALL_WAVES"]
    y, _, w = wave.partition("-w")
    a = date.fromisocalendar(int(y), int(w), 1)
    b = a + timedelta(days=6)
    left = str(a.day) if a.month == b.month else day_name(a.isoformat())
    return f"{left}–{day_name(b.isoformat(), year=True)}"


def few(n: int) -> str:
    """Число людей, которое не складывается из группы: один-два — «меньше 3»."""
    return _T["LESS_K"] if 0 < n < K_MIN else str(n)


def active_bars(dau: list[tuple[str, int | None]]) -> list[charts.Bar]:
    """Дни `Control.dau` после правила «меньше трёх» → столбики; последний день ещё идёт."""
    return [charts.Bar(day_name(day, year=True) + (f", {_T['DAU_NOW']}" if i == len(dau) - 1 else ""),
                       f"{day[8:]}.{day[5:7]}", _T["DAU_FEW"] if n is None else plural(n, _T["PEOPLE"]),
                       None if n is None else (float(n),), now=i == len(dau) - 1) for i, (day, n) in enumerate(dau)]


def active_chart(dau: list[tuple[str, int | None]], small: bool = False) -> str:
    whole = charts.columns(active_bars(dau), _T["DAU_ARIA"].format(n=len(dau)), axis=lambda v: str(int(v)), small=small,
                           few=_T["DAU_FEW"], now="" if small else _T["DAU_NOW"], value=lambda v: str(int(v)))
    if small:
        return whole
    return charts.with_table(whole, _T["AS_TABLE"], _T["DAU_HEAD"], [
        [escape(day_name(day, year=True)), _T["LESS_K"] if n is None else str(n)] for day, n in reversed(dau)])


def _tip(text: str, name: str = "") -> str:
    return ui.tip(text, f'{_T["TIP"]}: {name}' if name else _T["TIP"])


def term(key: str, name: str) -> str:
    """Кнопка «?» с определением метрики из `TIPS`; `name` — как метрика подписана рядом."""
    return _tip(_T["TIPS"][key], name)


def _cols(head: tuple[str, ...], kinds: tuple[str, ...], tips: tuple[str, ...]) -> list[tuple]:
    """Столбцы списка с подсказками: `tips` — ключ `TIPS` на столбец, пусто — без подсказки."""
    return [(h, kind, "", "", ((h, term(tip, h)),) if tip else ()) for h, kind, tip in zip(head, kinds, tips)]


def _hero(total: dict) -> str:
    """Главная метрика: удержание 30-го дня по всем, у кого этот день уже прошёл."""
    cell = None if total["hidden"] else total["d30"]
    early = cell is not None and cell[1] == 0
    value = _T["HERO_EARLY"] if early else reports._nm(cell)
    meter = "" if cell is None or early else ui.meter(cell[0], cell[1], _T["HERO_H"])
    return ui.card(f'<div class="stat-label">{escape(_T["HERO_H"])}{_tip(_T["HERO_TIP"], _T["HERO_H"])}</div>'
                   f'<div class="hero-value{" is-word" if early or cell is None else ""}">{escape(value)}</div>{meter}'
                   f'<div class="text-secondary small">{escape(_T["HERO_EARLY_NOTE"] if early else _T["HERO_NOTE"])} '
                   f'{escape(_T["HERO_GOAL"])}</div>', cls="hero h-100")


def _funnel(rep: dict) -> str:
    if rep["funnel"] is None:
        return ui.card(ui.empty(_T["FUNNEL_FEW"].format(few=reports.FEW)), _T["FUNNEL_H"])
    base, steps = rep["funnel_base"], list(zip(reports.FUNNEL_KEYS, rep["funnel"]))
    lost, prev = {}, None
    for key, (_, n) in steps:  # прошлый шаг — последний обязательный: без Диска тоже пишут
        if key in DRIVE_STEPS:
            continue
        if prev is not None and prev > n:
            lost[key] = prev - n
        prev = n
    worst = max(lost, key=lambda k: lost[k]) if lost else None
    rows, prev = [], None
    for key, (label, n) in steps:
        name = f'<span>{escape(label)}</span>'
        step = ""
        if key in DRIVE_STEPS:
            name += ui.sub(_T["FUNNEL_OPTIONAL"])
        else:
            if prev is not None and prev > 0 and n <= prev:
                step = f"{round(100 * n / prev)} %" if prev >= PCT_MIN else _T["N_OF_M"].format(n=n, m=prev)
            if key in lost:
                step += ui.sub(_T["FUNNEL_LOST"].format(n=lost[key]))
            if key == worst:
                name += " " + ui.badge(_T["FUNNEL_WORST"], "warning")
            prev = n
        meter = ui.meter(n, base, label, out=key == worst)
        rows.append(("", [name, meter, f"<b>{n}</b>", step]))
    head, drop = _T["FUNNEL_HEAD"], _T["FUNNEL_DROP"]
    cols = _cols(head[:3], ("c-name", "c-bar", "c-n"), ("", "", "")) + [
        (head[3], "c-step", "", "", ((head[3], term("cr", head[3])), (drop, term("drop", drop))))]
    return ui.card(ui.listing(cols, rows, "funnel"), _T["FUNNEL_H"], side=_tip(_T["FUNNEL_TIP"]), flush=True)


DAY_KEYS = ("d1", "d3", "d7", "d30")  # столбцы удержания; D2 и «2-й и 3-й вместе» — только в файле сводки


def _cell(cell, strong: bool = False) -> str:
    """«3 из 7» с тонкой полоской; нечего показать — приглушённое слово."""
    text = escape(reports._nm(cell))
    if isinstance(cell, int):  # база не показана, только округлённый процент
        return f'{f"<b>{text}</b>" if strong else text}{ui.meter(cell, 100, text)}'
    if cell is None or cell == GUARD or cell[1] == 0:
        return f'<span class="text-secondary">{text}</span>'
    return f'{f"<b>{text}</b>" if strong else text}{ui.meter(cell[0], cell[1], text)}'


def _retention(prod: dict) -> str:
    head = _T["COHORT_HEAD"]
    cols = _cols(head, ("c-name", "c-n") + ("c-cell",) * len(DAY_KEYS), ("", "new_users", *DAY_KEYS))

    def row(c: dict, strong: bool = False) -> tuple[str, list[str]]:
        name = escape(wave_name(c["wave"]))
        if c["hidden"]:
            word = _T["GUARDED"] if c["hidden"] == GUARD else _T["LESS_K"]
            return "", [name, f'<span class="text-secondary">{word}</span>'] + [""] * len(DAY_KEYS)
        return "", [f"<b>{name}</b>" if strong else name, str(c["people"])] + [_cell(c[k], strong) for k in DAY_KEYS]

    waves = list(reversed(prod["cohorts"]))
    shown = [row(prod["total"], True)] + [row(c) for c in waves[:WAVES_SHOWN]]
    body = ui.listing(cols, shown, "retention")
    if len(waves) > WAVES_SHOWN:
        body += '<div class="card-body py-2">' + ui.fold(_T["OLDER_WAVES"].format(n=len(waves) - WAVES_SHOWN), ui.listing(
            cols, [row(c) for c in waves[WAVES_SHOWN:]], "retention", legend=False)) + "</div>"
    return ui.card(body, _T["COHORT_H"], side=_tip(_T["COHORT_TIP"]), flush=True)


def _first21(got: dict | None) -> str:
    """LOG-89: цель первых 21 дня — только админам. Тех, у кого 21 сутки прошли, меньше трёх — словами."""
    if got is None:
        return ui.card(f'<div class="card-body text-secondary">{escape(_T["F21_EARLY"])}</div>', _T["F21_H"], side=_tip(_T["F21_TIP"]))
    return ui.card(ui.stats([(_T["F21_GOAL"], reports._nm(got["goal"]), _T["F21_GOAL_NOTE"]),
                             (_T["F21_DAYS"], str(got["days"]).replace(".", ","), _T["F21_DAYS_NOTE"]),
                             (_T["F21_FIRST"], str(got["first"]).replace(".", ","), _T["F21_FIRST_NOTE"])], "mb-0"),
                   _T["F21_H"], side=_tip(_T["F21_TIP"]), flush=True)


def curve_pct(cell) -> str:
    """Точка кривой — только процент, при любой базе: «67 %», округлённая доля «≈ 65 %» или «скрыто». Решение владельца
    18.12: «N из M» и правило `PCT_MIN` на кривой не нужны, «я и так вижу, что людей мало». Правило «меньше трёх» и
    защита от вычитания — прежние, в `reports._curve`."""
    if cell == GUARD:
        return _T["GUARDED"]
    if isinstance(cell, int):
        return _T["ROUGH"].format(p=cell)
    return f"{round(100 * cell[0] / cell[1])} %"


def _curve(prod: dict) -> str:
    """Кривая удержания D1–D360 (LOG-73). До первой точки — словами: ещё рано или людей меньше трёх."""
    side, days = _tip(_T["CURVE_TIP"], _T["CURVE_H"]), prod["curve"]
    if not days:
        early = not prod["total"]["hidden"] and prod["total"]["d1"] == (0, 0)
        return ui.card(ui.empty(escape(_T["CURVE_EARLY"] if early else _T["CURVE_FEW"])), _T["CURVE_H"], side=side)
    points = [charts.Point(f"D{d}", curve_pct(c), None if c == GUARD else c / 100 if isinstance(c, int) else c[0] / c[1])
              for d, c in days]
    chart = charts.curve(points, _T["CURVE_ARIA"].format(n=days[-1][0]), _T["CURVE_HIDDEN"])
    return ui.card(charts.with_table(chart, _T["AS_TABLE"], _T["CURVE_HEAD"], [[p.name, escape(p.text)] for p in points]),
                   _T["CURVE_H"], side=side)


def _source_rows(table: list[dict], names: dict[str, str]) -> list[tuple[str, list[str]]]:
    top = max([r["people"] for r in table if r.get("exact") or r["people"] >= K_MIN] or [1])
    rows = []
    for r in sorted(table, key=lambda r: (r["key"] == "other", -r["people"], r["key"])):
        label = escape(names.get(r["key"], reports._label(r["key"])))
        if r.get("exact"):  # промокод: точные числа при любой базе (решение владельца, LOG-50)
            cells = [reports._exact(r[k]) for k in ("first", "d7", "d30")]
        elif r["people"] < K_MIN:
            rows.append(("", [label, f'<span class="text-secondary">{_T["LESS_K"]}</span>', "", "", ""]))
            continue
        else:
            cells = [reports._nm(r[k]) for k in ("first", "d7", "d30")]
        rows.append(("", [label, f'<b>{r["people"]}</b>{ui.meter(r["people"], top, label)}'] + [escape(c) for c in cells]))
    return rows


def _sources(prod: dict, names: dict[str, str]) -> str:
    head = _T["SRC_HEAD"]
    cols = _cols(head, ("c-name", "c-cell", "c-mid", "c-mid", "c-mid"), ("", "installs", "cr_new", "src_d7", "src_d30"))
    parts = [f'<h3 class="sub-h">{escape(_T["LINKS_H"])}</h3>' + links_table(prod["links"])] if prod.get("links") else []
    for title, key in ((_T["SRC_H"], "channels"), (_T["SRC_PLACE_H"], "places"), (_T["SRC_REF_H"], "refs")):
        rows = _source_rows(prod[key], names)
        parts.append(f'<h3 class="sub-h">{escape(title)}</h3>' + (
            ui.listing(cols, rows, "sources", legend=key == "channels" and not prod.get("links")) if rows else ui.empty(_T["NO_EVENTS"])))
    return ui.card("".join(parts), _T["SOURCES_H"], side=_tip(_T["SRC_TIP"]), flush=True)


def _link_cells(row: dict) -> list[str]:
    """LOG-74: Installs, New Users, CR в New Users, D1, D3, D7, D30 строки ссылок — уже в HTML."""
    if row["people"] == 0:
        return ["0"] + ['<span class="text-secondary">—</span>'] * (2 + len(reports.LINK_DAYS))
    if row["hidden"]:
        word = _T["LESS_K"] if row["people"] is None else _T["GUARDED"]
        return [f'<span class="text-secondary">{escape(word)}</span>'] + [""] * (2 + len(reports.LINK_DAYS))
    return [f'<b>{row["people"]}</b>', str(row["new"])] + [escape(reports._nm(row[k])) for k in ("cr", *reports.LINK_DAYS)]


def links_table(data: dict) -> str:
    """LOG-74, Acquisition по ссылкам генератора: строка источника с суммой, под ней его размещения. Без скрипта
    размещения видны сразу; со скриптом (`admin.js`) свёрнуты и раскрываются кнопкой в строке источника. `data` —
    `rows` (`reports.links`), `sources` — [(номер, название)], `places` — номер источника → [(номер, название)]."""
    rows, head = data["rows"], _T["LINKS_HEAD"]
    tips = ("", "installs", "new_users", "cr_new", "d1", "d3", "d7", "d30")
    kinds = ("c-name", "c-n", "c-n", "c-mid", "c-mid", "c-mid", "c-mid", "c-mid")
    cols = [(h, k, term(t, h) if t else "") for h, k, t in zip(head, kinds, tips)]
    th = "".join(f'<th scope="col" class="{k}">{escape(h)}{tip}</th>' for h, k, tip in cols)

    def tr(name: str, cells: list[str], cls: str = "") -> str:
        return (f'<tr{f" class={chr(34)}{cls}{chr(34)}" if cls else ""}>' + "".join(
            f'<td class="{k}" data-label="{escape(h)}">{c}</td>' for (h, k, _), c in zip(cols, [name] + cells)) + "</tr>")

    def order(items, table):
        return sorted(items, key=lambda it: (-(table[it[0]]["people"] or 0) if isinstance(table[it[0]]["people"], int) else 0,
                                             it[1].casefold()))

    body = ""
    for sid, name in order(data["sources"], rows["sources"]):
        places = data["places"].get(sid, [])
        count = escape(_T["LINKS_PLACES"].format(n=len(places)))
        toggle = (f'<button type="button" class="link-toggle" aria-expanded="true" aria-controls="ls-{sid}" '
                  f'aria-label="{escape(_T["LINKS_OPEN"].format(name=name))}" hidden>{ui.icon("chevron-right")}</button>')
        label = f'{toggle}<b>{escape(name)}</b> <span class="text-secondary small">{count}</span>'
        body += f'<tbody class="link-src">{tr(label, _link_cells(rows["sources"][sid]))}</tbody>'
        body += (f'<tbody class="link-places" id="ls-{sid}">' + "".join(
            tr(f'<span class="link-place">{escape(pname)}</span>', _link_cells(rows["places"][pid]))
            for pid, pname in order(places, rows["places"])) + "</tbody>")
    if rows["before"] is not None:
        body += f'<tbody class="link-src">{tr(escape(_T["LINKS_BEFORE"]), _link_cells(rows["before"]))}</tbody>'
    if not body:
        return ui.empty(_T["LINKS_NONE"])
    return (f'<div class="terms">{"".join(f"<span>{escape(h)}{tip}</span>" for h, _, tip in cols if tip)}</div>'
            f'<table class="table list num sources links"><thead><tr>{th}</tr></thead>{body}</table>')


def _promo(rows: list[dict], names: dict[str, str]) -> str:
    if not rows:
        return ""
    head = _T["PROMO_HEAD"]
    cols = _cols(head, ("c-name", "c-n", "c-mid", "c-mid", "c-mid"), ("", "", "", "promo_d7", "promo_d30"))
    body = ui.listing(cols, [("", [
        escape(names.get(r["code"], r["code"])), f'<b>{r["applied"]}</b>', *(escape(reports._exact(r[k])) for k in ("first", "d7", "d30"))])
        for r in sorted(rows, key=lambda r: (-r["applied"], r["code"]))], "sources")
    return ui.card(body, _T["PROMO_H"], side=_tip(_T["PROMO_NOTE"]), flush=True)


def usd(x: float) -> str:
    return f"${x:,.2f}".replace(",", " ")


def _cost_lead(r: dict, today: date) -> str:
    """Главная сумма словами: за какие числа, сколько на человека, на скольких поделено и из чего сложилось."""
    running = r["month"] == today.isoformat()[:7]
    span = month_span(r["month"], today).capitalize() + (f", {_T['MONTH_RUNS']}" if running else "")
    if r["hidden"]:
        value, note = f'<div class="hero-value is-word">{escape(_T["GUARDED"])}</div>', _T["COST_FEW"]
    else:
        value = f'<div class="hero-value">{usd(r["ai"] + r["transcribe"])}</div>'
        note = _T["COST_LEAD"].format(n=r["people"], ai=usd(r["ai"]), voice=usd(r["transcribe"]))
    return f'<div class="stat-label">{escape(span)}</div>{value}<p class="text-secondary mb-3">{escape(note)}</p>'


def _costs(rows: list[dict], today: date) -> str:
    if not rows:
        return ui.card(ui.empty(_T["COST_NONE"]), _T["COST_H"])
    months = [r for r in rows if r["group"] == "all"][-12:]
    bars = [charts.Bar(month_span(r["month"], today), _T["MONTHS_SHORT"][int(r["month"][5:]) - 1],
                       _T["DAU_FEW"] if r["hidden"] else _T["COST_TEXT"].format(
                           all=usd(r["ai"] + r["transcribe"]), ai=usd(r["ai"]), voice=usd(r["transcribe"])),
                       None if r["hidden"] else (r["ai"], r["transcribe"]), now=r["month"] == today.isoformat()[:7])
            for r in months]
    head = _T["COST_HEAD"]
    cols = [(head[0], "c-name"), (head[1], "c-mid"), (head[2], "c-n")] + [(h, "c-n") for h in head[3:]]
    table = ui.listing(cols, [("", [
        escape(month_span(r["month"], today)), escape(_T["COST_GROUPS"].get(r["group"]) or _T["COST_WAVE"].format(week=wave_name(r["group"])))] + (
        [f'<span class="text-secondary">{_T["GUARDED"] if r["hidden"] == GUARD else _T["LESS_K"]}</span>', "", "", ""]
        if r["hidden"] else [str(r["people"]), usd(r["ai"]), usd(r["transcribe"]), f'<b>{usd(r["ai"] + r["transcribe"])}</b>']))
        for r in sorted(rows, key=lambda r: (r["month"], r["group"] == "all", r["group"]), reverse=True)], "costs")
    chart = charts.columns(pad_months(bars, months[-1]["month"]), _T["COST_ARIA"], axis=lambda v: f"${v:g}", whole=False,
                           legend=_T["COST_LEGEND"], few=_T["DAU_FEW"], now=_T["COST_NOW"], value=usd)
    return ui.card(_cost_lead(months[-1], today) + chart + ui.fold(_T["COST_WAVES"], table), _T["COST_H"], side=_tip(_T["COST_NOTE"]))


MONTHS_MIN = 6  # мест на графике месяцев, даже если данных меньше: один-два столбика не растягиваются


def pad_months(bars: list[charts.Bar], last: str) -> list[charts.Bar]:
    """Месяцы до первых трат — пустыми местами слева, чтобы график из одного-двух месяцев не выглядел сломанным."""
    y, m = (int(x) for x in last.split("-"))
    out = list(bars)
    while len(out) < MONTHS_MIN:
        i = y * 12 + m - 1 - len(out)
        month = f"{i // 12}-{i % 12 + 1:02d}"
        out.insert(0, charts.Bar(month_name(month), _T["MONTHS_SHORT"][i % 12], _T["NO_SPEND"], (0.0,)))
    return out


def _rest(rep: dict) -> str:
    """Мелкие счётчики: что было — строками, чего не было ни у кого — под раскрытием."""
    m, seen, zero = rep["participants"], [], []
    for title, rows in rep["blocks"]:
        for label, n in rows:
            if n:
                seen.append(("", [f'<span class="text-secondary">{escape(title)}:</span> {escape(label)}',
                                  _T["N_OF_M"].format(n=n, m=m)]))
            else:
                zero.append(f"{title}: {label}")
    body = ui.listing([(_T["REST_HEAD"][0], "c-name"), (_T["REST_HEAD"][1], "c-n")], seen, "rest") if seen else ""
    lines = [_T["IMPORTS"].format(**rep["imports"])] if rep["imports"]["runs"] else []
    if rep["first"]:
        lines.append(_T["FIRST_QUIET"].format(**rep["first"]))
    if rep.get("grounded"):
        lines.append(_T["FIRST_GROUNDED"].format(yes=rep["grounded"][0], no=rep["grounded"][1]))
    if rep["sos"]:
        lines.append(_T["SOS"].format(n=rep["sos"]))
    if rep.get("erased"):
        lines.append(_T["ERASED"].format(n=int(rep["erased"])))
    return ui.card(body + '<div class="card-body">' + "".join(f'<p class="measure mb-2">{escape(x)}</p>' for x in lines)
                   + (ui.fold(_T["ZERO"].format(n=len(zero)), '<ul class="mb-0 text-secondary">' + "".join(
                       f"<li>{escape(x)}</li>" for x in zero) + "</ul>") if zero else "")
                   + ui.fold(_T["NOT_COUNTED_H"], '<ul class="mb-0 text-secondary">' + "".join(
                       f"<li>{escape(name)}</li>" for name in rep["no_data"])
                       + f'</ul><p class="text-secondary mb-0 mt-2">{escape(reports.NO_DATA_WHY)}</p>') + "</div>",
                   _T["REST_H"], flush=True)


def _hours(rep: dict) -> str:
    total = sum(n for _, n in rep["hours"]) or 1
    hours = ui.table(("", "", ""), [[escape(name), ui.meter(n, total, name), f"{round(100 * n / total)} %"] for name, n in rep["hours"]],
                     stack="", cls="bars") if rep["hours"] else ui.empty(_T["NO_EVENTS"])
    return ui.card(hours, _T["HOURS_H"], flush=True)


def people(n) -> str:
    """Число людей после правил `reports.activity`: None — «меньше 3», `GUARD` — «скрыто»."""
    return _T["LESS_K"] if n is None else _T["GUARDED"] if n == GUARD else str(n)


def stickiness(stick) -> str:
    """«22 %», а при базе меньше `PCT_MIN` — «4,4 из 12». Границы «21–22 %» — среди 30 дней есть скрытые."""
    if stick is None:
        return _T["TOO_EARLY"]
    if stick == GUARD:
        return _T["GUARDED"]
    lo, hi, m = stick
    if m >= PCT_MIN:
        ends = [str(round(100 * v / m)) for v in (lo, hi)]
    else:
        ends = [f"{v:.1f}".replace(".", ",") for v in (lo, hi)]
    span = "–".join(dict.fromkeys(ends))
    return f"{span} %" if m >= PCT_MIN else _T["N_OF_M"].format(n=span, m=m)


def ranges(days: int) -> str:
    return ui.chips([(_T["DAYS"].format(n=n), None, ui.link("/metrics", days=n) + "#active", n == days) for n in RANGES],
                    _T["DAU_RANGE"])


def hidden_page(rep: dict) -> str:
    """Участников меньше трёх: вместо цифр — одно объяснение."""
    erased = f'<p class="mt-3 mb-0">{escape(_T["ERASED"].format(n=int(rep["erased"])))}</p>' if rep.get("erased") else ""
    return ui.card(ui.empty(escape(_T["HIDDEN"].format(few=reports.FEW, k=K_MIN)) + erased))


def month_tiles(act: dict, href: str = "") -> list[tuple[str, ...]]:
    """Плитки MAU и Stickiness — одни и те же на главной и в «Метриках»; `act` — `reports.activity`."""
    full = act["full"]
    return [(_T["KPI_MONTH"], people(act["mau"]), "" if full else _T["KPI_MONTH_EARLY"], href,
             term("mau" if full else "mau_early", _T["KPI_MONTH"])),
            (_T["KPI_STICK"], stickiness(act["stick"]), "" if full else _T["KPI_STICK_EARLY"], href,
             term("stickiness", _T["KPI_STICK"]))]


def render(rep: dict, prod: dict, dau: list[tuple[str, int | None]], act: dict, today: date,
           names: dict[str, str] | None = None) -> str:
    """Страница целиком. `dau` — дни графика после правила «меньше трёх», `act` — WAU, MAU и Stickiness
    (`reports.activity`), `today` — сегодня по UTC (до какого числа посчитан текущий месяц), `names` — промокод для показа
    по нормализованному."""
    if rep["hidden"]:
        return hidden_page(rep)
    names = names or {}

    def tile(label: str, value: str, note: str, tip: str, href: str = "") -> tuple[str, ...]:
        return _T[label], value, note, href, term(tip, _T[label])

    facts = ui.stats([
        tile("KPI_CAME", few(rep["funnel_base"]), _T["ALL_TIME"], "installs", "/people"),
        tile("KPI_STARTED", few(prod["total"]["people"]), _T["ALL_TIME"], "new_users"),
        tile("KPI_TODAY", people(dau[-1][1]), _T["KPI_TODAY_NOTE"], "dau"),
        tile("KPI_WEEK", people(act["wau"]), "", "wau"),
        *month_tiles(act)], "facts six h-100 mb-0")
    top = f'<div class="top-row mb-3">{_hero(prod["total"])}{facts}</div>'
    chart = f'<section id="active">{ui.card(active_chart(dau), _T["DAU_H"], side=ranges(len(dau)), cls="with-ranges")}</section>'
    return (top + chart + _funnel(rep) + _retention(prod) + _first21(prod.get("first21")) + _curve(prod) + _sources(prod, names)
            + _promo(prod.get("promo", []), names)
            + _costs(prod["costs"], today) + _hours(rep) + _rest(rep))
