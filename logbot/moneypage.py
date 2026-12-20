"""Вид страницы «Все траты» админки (LOG-78, переименована из «Денег» в LOG-88): разметка готового расчёта `money.View`. Чисел, которые скрыты, здесь нет: в
`money.Line.cents` и `View.total` вместо них None.

Выручка, когда появится, — строки `money_items.side = 'income'`: своя карточка над тратами и разница под ними. Пустого
места под неё на странице нет.
"""

from __future__ import annotations

from html import escape

from . import adminui as ui, charts, dashboard, money, reports
from .money import CURRENCIES, EVERY, PROVIDERS, Money, View, month_name, original, rate_text, usd

_T = money._T
KEYS = {"people": 0, "extra": 0, "fix": 0, "bill": 0, "google": 1, "item": 2}  # строка → цвет её части на графике
BARS = 12


def key(n: int) -> str:
    return f'<svg class="key" aria-hidden="true"><rect width="12" height="12" rx="3" class="s{n}"/></svg>'


def muted(text: str) -> str:
    return f'<span class="text-secondary">{escape(text)}</span>'


def signed(cents: int) -> str:
    return ("+" if cents > 0 else "") + usd(cents)


def day(iso: str) -> str:
    return f"{iso[8:]}.{iso[5:7]}"


def title(m: str, now: str) -> str:
    return month_name(m) + (f", {_T['RUNS']}" if m == now else "")


def sum_words(row: dict) -> str:
    """«€25.00 по курсу 0.92 за $1»; у доллара — только сумма."""
    out = original(row["cents"] / 100, row["currency"])
    return out if row["currency"] == "USD" else _T["ROW_RATE"].format(sum=out, rate=rate_text(row["rate"]))


def _item_note(src: dict) -> str:
    if src["every"] == "once":
        out = _T["NOTE"]["once"]
    elif src["only"]:
        out = _T["NOTE"]["only"]
    else:
        out = _T["NOTE"][src["every"]].format(since=month_name(src["month"], "MONTHS_OF"))
    if src["currency"] != "USD" or src["part"] > 1:
        out = f"{sum_words(src)}, {out}"
    return out


def _google_note(view: View, data: Money) -> str:
    rows, state = data.cloud(view.month), data.cloud_state()
    if not rows:
        return _T["GOOGLE_NONE"] if state is None else _T["GOOGLE_NO_MONTH"].format(day=day(state["as_of"]))
    out = []
    if rows[0]["currency"] != "USD":
        amount, total = sum(r["amount"] for r in rows), sum(r["usd"] for r in rows)
        out.append(_T["ROW_RATE"].format(sum=original(amount, rows[0]["currency"]), rate=rate_text(round(amount / total, 4)))
                   if amount * total > 0 else original(amount, rows[0]["currency"]))
    if view.month == data.now() or view.month == money.shift(data.now(), -1):
        out.append(_T["GOOGLE_AS_OF"].format(day=day(state["as_of"])))
    if state["shared"]:
        out.append(_T["GOOGLE_SHARED"])
    return ", ".join(out)


def _row(line: money.Line, view: View, data: Money) -> tuple[str, list[str]]:
    kind, _, tail = line.key.partition(":")
    href = ""
    if kind == "item":
        href = ui.link("/money", id=tail, m=view.month)
        name, note = f'<a class="who" href="{escape(href)}">{escape(line.source["name"])}</a>', _item_note(line.source)
    elif kind == "bill":
        name, note = escape(_T["LINES"]["bill"].format(name=_T["PROVIDERS"][tail])), ""
    else:
        name, note = escape(_T["LINES"][kind]), _google_note(view, data) if kind == "google" else _T["LINE_NOTES"].get(kind, "")
    value = muted(_T["HIDDEN"] if line.state == "hidden" else _T["NO_DATA"]) if line.cents is None else (
        f"<b>{signed(line.cents) if kind == 'fix' else usd(line.cents)}</b>")
    return href, [f'<span class="money-name">{key(KEYS[kind])}<span>{name}{ui.sub(note) if note else ""}</span></span>', value]


def stale(data: Money) -> str:
    """Предупреждение, если суммы Google давно не обновлялись: запрос остановился или выгрузка отстала."""
    state = data.cloud_state()
    if state is None:
        return ""
    old = data.clock() - min(state["made"], money.datetime.fromisoformat(state["as_of"]).replace(tzinfo=money.timezone.utc).timestamp() + 86400)
    return ui.alert(escape(_T["GOOGLE_STALE"].format(day=day(state["as_of"]))), "warning") if old > money.FEED_STALE else ""


def _total(view: View, now: str) -> str:
    if view.total is None:
        return (f'<div class="hero-value is-word">{escape(_T["TOTAL_HIDDEN"])}</div>'
                f'<p class="text-secondary mb-0">{escape(_T["WHY"][view.why].format(k=reports.K_MIN))}</p>')
    notes = [_T["TOTAL_NO_GOOGLE"]] if view.google.cents is None else []
    if view.unsplit and len(view.check) and any(c["bill"] for c in view.check.values()):
        notes.append(_T["UNSPLIT"].format(sum=usd(view.unsplit)))
    return f'<div class="hero-value">{usd(view.total)}</div>' + "".join(
        f'<p class="text-secondary mb-0">{escape(n)}</p>' for n in notes)


def _services(data: Money, month: str) -> str:
    rows = data.cloud(month)
    if not rows:
        return ""
    foreign = rows[0]["currency"] != "USD"
    cols = [(h, k) for h, k in zip(_T["SERVICES_HEAD"], ("c-name", "c-n", "c-n")) if foreign or h != _T["SERVICES_HEAD"][1]]
    body = [("", [escape(_T["SERVICES"].get(r["service"], r["service"]))] + (
        [original(r["amount"], r["currency"])] if foreign else []) + [usd(round(r["usd"] * 100))]) for r in rows]
    return '<div class="card-body">' + ui.fold(_T["SERVICES_H"], ui.listing(cols, body, "services")) + "</div>"


def _chart(data: Money, month: str, now: str) -> str:
    views = [data.view(m) for m in data.months()]
    bars = []
    for v in views[-BARS:]:
        google = v.google.cents
        text = _T["HIDDEN"] if v.total is None else _T["BAR"].format(
            total=usd(v.total), ai=usd(v.ai), google=_T["NO_DATA"] if google is None else usd(google), rest=usd(v.rest))
        bars.append(charts.Bar(title(v.month, now), reports._T["MONTHS_SHORT"][int(v.month[5:]) - 1], text,
                               None if v.total is None else tuple(max(0, x) / 100 for x in (v.ai, google or 0, v.rest)), now=v.month == now))
    chart = charts.columns(dashboard.pad_months(bars, views[-1].month), _T["CHART_H"], axis=lambda x: f"${x:g}", whole=False,
                           legend=tuple(_T["PARTS"]), few=_T["HIDDEN"], now=_T["RUNS"], value=dashboard.usd)
    cols = [(h, k) for h, k in zip(_T["TABLE_HEAD"], ("c-name", "c-n", "c-n", "c-n", "c-n"))]

    def cell(cents, word: str) -> str:
        return muted(word) if cents is None else usd(cents)

    rows = [(ui.link("/money", m=v.month), [
        f'<a class="who" href="{ui.link("/money", m=v.month)}">{escape(title(v.month, now))}</a>', cell(v.ai, _T["HIDDEN"]),
        cell(v.google.cents, _T["NO_DATA"]), usd(v.rest), "<b>" + cell(v.total, _T["HIDDEN"]) + "</b>"]) for v in reversed(views)]
    return ui.card(f'<div class="card-body">{chart}</div>' + ui.listing(cols, rows, "months"), _T["CHART_H"], flush=True)


def months_options(chosen: str, now: str) -> str:
    return "".join(f'<option value="{m}"{" selected" if m == chosen else ""}>{escape(month_name(m))}</option>'
                   for m in (money.shift(now, -i) for i in range(money.BACK + 1)))


def picker(month: str, now: str) -> str:
    return (f'<form class="find money-pick" method="get" action="/money"><select class="form-select" name="m" aria-label="{escape(_T["MONTH"])}">'
            f'{months_options(month, now)}</select><button type="submit" class="btn btn-outline-primary">{escape(_T["SHOW"])}</button></form>')


def sum_fields(values: dict, label: str, note: str = "", required: bool = True) -> str:
    """Сумма, валюта и курс — одинаково во всех формах."""
    def text(name: str, need: bool, hint: str) -> str:
        return (f'<input type="text" inputmode="decimal" class="form-control" name="{name}" value="{escape(str(values.get(name, "")))}" '
                f'maxlength="20" autocomplete="off"{" required" if need else ""}>')

    options = "".join(f'<option value="{c}"{" selected" if c == values.get("currency", "USD") else ""}>{escape(_T["CURRENCIES"][c])}</option>'
                      for c in CURRENCIES)
    return ui.columns([ui.field(label, text("sum", required, ""), note),
                       ui.field(_T["FIELD_CURRENCY"], f'<select class="form-select" name="currency">{options}</select>'),
                       ui.field(_T["FIELD_RATE"], text("rate", False, ""), _T["FIELD_RATE_NOTE"])], "col-sm-4")


def row_values(row: dict | None) -> dict:
    """Строка из базы → значения полей формы."""
    if row is None:
        return {}
    return {"sum": f'{row["cents"] / 100:.2f}', "currency": row["currency"],
            "rate": "" if row["currency"] == "USD" else rate_text(row["rate"]).replace(" ", "")}


def _check(view: View, data: Money, form, typed: dict | None) -> str:
    """Сверка со счетами: расчёт vetka, сумма из счёта, разница и то, что взято в итог; под таблицей — формы."""
    cols = [(h, k) for h, k in zip(_T["CHECK_HEAD"], ("c-name", "c-n", "c-n", "c-n", "c-mid"))]
    rows, forms = [], ""
    for p in PROVIDERS:
        c, name = view.check[p], _T["PROVIDERS"][p]
        bill = c["bill"]
        shown = "—"
        if bill:
            shown = usd(bill["usd"]) + (ui.sub(sum_words(bill)) if bill["currency"] != "USD" else "")
        rows.append(("", [escape(name) + (ui.sub(bill["note"]) if bill and bill["note"] else ""),
                          muted(_T["HIDDEN"]) if c["calc"] is None else usd(c["calc"]), shown,
                          "—" if not bill else muted(_T["HIDDEN"]) if c["diff"] is None else signed(c["diff"]),
                          escape(_T["USED"]["bill" if bill else "calc"])]))
        mine = typed if typed and typed.get("provider") == p else None
        values = mine or {**row_values(bill), "note": bill["note"] if bill else ""}
        inner = (f'<input type="hidden" name="m" value="{view.month}"><input type="hidden" name="provider" value="{p}">'
                 + sum_fields(values, _T["FIELD_BILL"], _T["FIELD_BILL_NOTE"], required=not bill)
                 + ui.field(_T["FIELD_NOTE"], f'<input type="text" class="form-control" name="note" value="{escape(values.get("note", ""))}" '
                                              f'maxlength="{money.NOTE_MAX}">', _T["FIELD_NOTE_NOTE"]))
        forms += ui.fold(_T["BILL_EDIT" if bill else "BILL_ADD"].format(name=name), f'<div class="pt-2">{form("/money/bill", inner, _T["SAVE"])}</div>',
                         "big", open_=mine is not None)
    return ui.card(ui.listing(cols, rows, "check") + f'<div class="card-body money-bills">{forms}</div>',
                   _T["CHECK_H"].format(month=month_name(view.month)), side=ui.tip(_T["CHECK_TIP"], _T["TIP"]), flush=True)


def render(data: Money, month: str, form, typed: dict | None = None) -> str:
    """Страница месяца; `form(адрес, поля, кнопка)` — форма с CSRF, `typed` — не принятые значения формы счёта."""
    now, view = data.now(), data.view(month)
    lines = ui.listing([(_T["LINES_HEAD"][0], "c-name"), (_T["LINES_HEAD"][1], "c-n")], [_row(x, view, data) for x in view.lines], "money", legend=False)
    top = (f'<div class="top-row money-top mb-3">{ui.card(_total(view, now), title(month, now).capitalize(), side=ui.tip(_T["TOTAL_TIP"], _T["TIP"]), cls="hero")}'
           f'{ui.card(lines + _services(data, month), _T["LINES_H"], flush=True)}</div>')
    return stale(data) + picker(month, now) + top + _chart(data, month, now) + _check(view, data, form, typed)


# --- формы строки -----------------------------------------------------------------------------------------------------
def new_form(month: str, now: str, v: dict, form) -> str:
    every = v.get("every") if v.get("every") in EVERY else "month"
    inner = (ui.field(_T["FIELD_NAME"], f'<input type="text" class="form-control" name="name" value="{escape(v.get("name", ""))}" '
                                        f'maxlength="{money.NAME_MAX}" required>', _T["FIELD_NAME_NOTE"])
             + sum_fields(v, _T["FIELD_SUM"])
             + f'<fieldset class="mb-3"><legend class="form-label">{escape(_T["FIELD_EVERY"])}</legend>'
             + "".join(ui.check("radio", "every", e, _T["EVERY"][e], e == every) for e in EVERY) + "</fieldset>"
             + ui.field(_T["FIELD_SINCE"], f'<select class="form-select" name="month">{months_options(v.get("month") or month, now)}</select>',
                        _T["FIELD_SINCE_NOTE"]))
    return ui.card(form("/money/add", f'<input type="hidden" name="m" value="{month}">' + inner, _T["ADD"]), _T["NEW_H"])


def item_page(data: Money, item: dict, month: str, form, reveal, v: dict | None = None) -> str:
    now, value = data.now(), data.value(item, month)
    hidden = f'<input type="hidden" name="id" value="{item["id"]}"><input type="hidden" name="m" value="{month}">'
    once = item["every"] == "once"
    fields = sum_fields(v if v is not None else row_values(value), _T["FIELD_SUM_YEAR" if item["every"] == "year" else "FIELD_SUM"])
    if not once:
        only = v.get("only") == "1" if v is not None else bool(value and value["only"])  # своя сумма месяца правится как своя
        fields += (ui.field(_T["MONTH"], f'<select class="form-select" name="month">{months_options((v or {}).get("month") or month, now)}</select>')
                   + f'<fieldset class="mb-3"><legend class="form-label">{escape(_T["FIELD_SCOPE"])}</legend>'
                   + ui.check("radio", "only", "0", _T["SCOPE"]["since"], not only)
                   + ui.check("radio", "only", "1", _T["SCOPE"]["only_year" if item["every"] == "year" else "only"], only) + "</fieldset>")
    body = ui.card(form("/money/sum", hidden + fields, _T["SAVE"]), _T["EDIT_H"])
    if value is not None and value["only"] and not once:
        body += ui.card(f'<p class="measure">{escape(_T["CLEAR_NOTE"].format(month=month_name(month)))}</p>'
                        + form("/money/clear", hidden, _T["CLEAR"], "outline-primary"))
    sums = data.conn.execute("SELECT * FROM money_sums WHERE item_id=? ORDER BY month DESC, only DESC", (item["id"],)).fetchall()
    body += ui.card(ui.listing([(_T["SUMS_HEAD"][0], "c-name"), (_T["SUMS_HEAD"][1], "c-n")], [("", [
        escape(_T["SUMS_ROW"]["once" if once else "only" if r["only"] else item["every"]].format(
            month=month_name(r["month"]), since=month_name(r["month"], "MONTHS_OF"))), escape(sum_words(dict(r)))]) for r in sums], "sums"), _T["SUMS_H"], flush=True)
    name = ui.field(_T["FIELD_NAME"], f'<input type="text" class="form-control" name="name" value="{escape(item["name"])}" '
                                      f'maxlength="{money.NAME_MAX}" required>')
    return body + ui.card(form("/money/rename", hidden + name, _T["SAVE"], "outline-primary") + '<hr class="my-4">'
                          + reveal(_T["REMOVE"], _T["REMOVE_NOTE"], form("/money/remove", hidden, _T["REMOVE_BUTTON"], "danger")), _T["OTHER_H"])
