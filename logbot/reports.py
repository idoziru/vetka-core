"""Отчёты по метрикам LOG-33 для веб-админки (LOG-26 этап 8): «N из M», распределения, счётчики, CSV.

Источник — только таблица `events` в `control.db` (`Control.events`): псевдоним `who`, `seq`, `day_n`, часть суток,
`kind`, `props`. Ни id, ни ников, ни слов заявок, ни текстов здесь нет и взяться им неоткуда; псевдоним с ником
нигде не сопоставляется (раздел «Люди» админки показывает ники, но не `who`).

Правила приватности (решение владельца к этапу 8, privacy §2 и §8):
- всё только агрегатом и только при `K_MIN` = 3 участниках и больше: меньше — отчёт и CSV не показываются;
  блок, где база меньше трёх, тоже скрыт;
- время — в неделях от первого события человека (`day_n // 7`), календарных дат нет; в CSV вместо `day_n` — `week`;
- `/sos` — одним числом (сколько раз открыли), без разбивки и без строк в CSV.

Событий отдельных записей и сообщений бота (`entry`, `pro_*`, `reply_to_bot`) нет, поэтому «до отвала» и реакции
на сообщения бота честно помечены `NO_DATA` — без пустых графиков.

LOG-44 (`product`, `render_product`, `summary_csv`): воронка первой сессии до первой записи (`first_entry`) — с
числом ушедших на каждом шаге; удержание по волнам (ISO-неделя допуска) — D1, D7, D30 и 2-й, 3-й день: окно `d`
события `active` против прошедших полных суток от первой записи (`Control.life`, время не приходит); DAU по дням
UTC (`Control.dau`, агрегат без псевдонимов); себестоимость — траты ИИ и расшифровки в среднем на человека за месяц
UTC, всего и по волнам (`Control.costs`); источники — канал, код круга и кнопка лендинга из первой новой заявки
человека (приглашение по нику — `nick`, без метки — `none`), группы меньше `K_MIN` сливаются в `other`. Правило `K_MIN` — на каждую ячейку: база меньше трёх — «меньше 3», ещё
не прошло окно ни у кого — «рано»; процент — только при базе от `PCT_MIN`. Сводный CSV — те же агрегаты, без
псевдонимов.

Этап 10: обезличенные события удаления (`metrics.ANON_WHO`, `delete_done`) участником не считаются и в CSV не идут;
страница показывает одним числом «Удалено по просьбе: N». `delete_requested` — обычное событие человека в блоке
«Удаление» (сколько попросили); через 7 дней оно стирается вместе с остальными его событиями.

LOG-39: импорт старого дневника — блок «Импорт» (сколько людей начали и записали импорт) и одна строка счётчиков: всего
импортов, перенесённых файлов и получившихся дней (сумма чисел из `import_done`). Имён файлов и дат в событиях нет.

LOG-50 (промокоды): `promo` — строка на каждый код из событий `promo_applied`: применили → первая запись → D7 → D30.
Решение владельца: по коду — точные числа при любой базе, правило `K_MIN` к промокодам не применяется, даже если код
выдан одному человеку (страницу и CSV видят только админы). В источниках (`_sources`) метка `ref`, совпавшая с
применённым кодом, тоже не сливается в `other` и показывается точно (`exact`); для кодов круга `r_` всё как раньше.

Графики — горизонтальные столбики inline SVG (`bars`), без сборщиков и внешних скриптов; подписи экранируются.
"""

from __future__ import annotations

import csv
import io
import json
from collections import Counter
from html import escape

from . import behavior
from .metrics import ANON_WHO

_T = behavior.data("reports.json")  # LOG-26 этап 11: подписи отчётов — в закрытом behavior/

K_MIN = 3
NO_DATA_WHY = _T["NO_DATA_WHY"]
NO_DATA = _T["NO_DATA"]
FEW = _T["FEW"]
HOURS = _T["HOURS"]  # (часть суток из событий, подпись)
CSV_FIELDS = ("who", "seq", "week", "hour_bucket", "kind", "props")
SOS = "sos_open"
IMPORT_DONE = "import_done"  # LOG-39: импорт старого дневника — числа импортов, файлов и дней одной строкой


def _props(raw) -> dict:
    try:
        value = json.loads(raw or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _entered(e: dict) -> bool:
    """Вход в воронку: приглашение по нику или новая заявка (повтор, отказ по лимиту — не вход)."""
    return e["kind"] == "invited" or (e["kind"] == "start_apply" and _props(e["props"]).get("outcome") == "new")


def _kind(kind: str, **props):
    return lambda e: e["kind"] == kind and all(_props(e["props"]).get(k) == v for k, v in props.items())


def _approved(e: dict) -> bool:
    return e["kind"] == "invited" or (e["kind"] == "app_decided" and _props(e["props"]).get("decision") == "approved")


# Шаги первой сессии до первой записи (LOG-44), по порядку; ключ — для сводного CSV, подписи — `FUNNEL` в
# behavior/reports.json, по одной на шаг. Шаг онбординга — пройденный (событие пишется после ответа).
_FUNNEL_STEPS = (("entered", _entered),
                 ("approved", _approved),
                 ("start", _kind("start")),
                 ("consent_shown", _kind("consent_shown")),
                 ("consent_ok", _kind("consent_ok")),
                 ("name", _kind("onboarding_step", step="name")),  # LOG-47: страна и род из онбординга убраны
                 ("onboarding_done", _kind("onboarding_done")),
                 ("drive_start", _kind("drive_connect_start")),
                 ("drive_connected", _kind("drive_connected")),
                 ("first_entry", _kind("first_entry")))
if len(_T["FUNNEL"]) != len(_FUNNEL_STEPS):
    raise behavior.BehaviorError("reports.json: FUNNEL — по подписи на каждый шаг воронки")
FUNNEL = tuple((label, pred) for label, (_, pred) in zip(_T["FUNNEL"], _FUNNEL_STEPS))
FUNNEL_KEYS = tuple(key for key, _ in _FUNNEL_STEPS)
PCT_MIN = 20  # процент рядом с «N из M» — только при базе от 20 человек
# ключ → окна `d`, в которых нужна активность (все). D1 — это и есть 2-й день; «первые 3 дня» — 3-й день и оба сразу
DAYS = (("d1", (1,)), ("d7", (7,)), ("d30", (30,)), ("day3", (2,)), ("day2_3", (1, 2)))
DAU_DAYS = 14

BLOCKS = _T["BLOCKS"]  # (заголовок, ((подпись, kind события), ...))


def _who(events, pred) -> set[str]:
    return {e["who"] for e in events if pred(e)}


def report(events: list[dict]) -> dict:
    """Агрегаты для страницы метрик. `hidden` — участников меньше `K_MIN`: показывать нечего, кроме этого факта.
    `erased` — сколько людей стёрто по просьбе (обезличенные `delete_done`, этап 10), показывается всегда."""
    erased = sum(1 for e in events if e["who"] == ANON_WHO and e["kind"] == "delete_done")
    events = [e for e in events if e["who"] != ANON_WHO]
    everyone = {e["who"] for e in events}
    out = {"participants": len(everyone), "hidden": len(everyone) < K_MIN, "no_data": NO_DATA, "erased": erased}
    if out["hidden"]:
        return out
    base = _who(events, FUNNEL[0][1])
    out["funnel_base"] = len(base)
    out["funnel"] = [(label, len(_who(events, pred))) for label, pred in FUNNEL] if len(base) >= K_MIN else None
    weeks: dict[int, set[str]] = {}
    for e in events:
        weeks.setdefault(int(e["day_n"]) // 7, set()).add(e["who"])
    out["weeks"] = [(_T["WEEK"].format(n=w + 1), len(weeks[w])) for w in sorted(weeks)]
    hours = Counter(e["hour_bucket"] for e in events if e["kind"] != SOS)
    out["hours"] = [(name, hours[key]) for key, name in HOURS if hours[key]]
    out["blocks"] = [(title, [(label, len(_who(events, lambda e, k=kind: e["kind"] == k))) for label, kind in rows])
                     for title, rows in BLOCKS]
    out["sos"] = sum(1 for e in events if e["kind"] == SOS)
    done = [_props(e["props"]) for e in events if e["kind"] == IMPORT_DONE]  # LOG-39: только счётчики
    out["imports"] = {"runs": len(done), "files": sum(_int(p.get("files")) for p in done),
                      "days": sum(_int(p.get("days")) for p in done)}
    return out


def _int(v) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0


def csv_text(events: list[dict]) -> str | None:
    """CSV событий по псевдонимам: `who, seq, week, hour_bucket, kind, props`, без `sos_open`. Участников меньше
    `K_MIN` — None (выгрузки нет). Обезличенные события удаления (`ANON_WHO`, этап 10) в CSV не идут."""
    events = [e for e in events if e["who"] != ANON_WHO]
    if len({e["who"] for e in events}) < K_MIN:
        return None
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(CSV_FIELDS)
    for e in events:
        if e["kind"] == SOS:
            continue
        w.writerow((e["who"], e["seq"], int(e["day_n"]) // 7 + 1, e["hour_bucket"], e["kind"],
                    json.dumps(_props(e["props"]), sort_keys=True)))
    return buf.getvalue()


def bars(items: list[tuple[str, int]], width: int = 440) -> str:
    """Горизонтальные столбики inline SVG. Пусто — пустая строка (пустых графиков нет)."""
    items = [(label, n) for label, n in items if n]
    if not items:
        return ""
    top = max(n for _, n in items)
    row, left = 22, 190
    parts = [f'<svg class="bars" width="{width}" height="{row * len(items)}" viewBox="0 0 {width} {row * len(items)}" '
             f'role="img" xmlns="http://www.w3.org/2000/svg">']
    for i, (label, n) in enumerate(items):
        y = i * row
        w = max(2, round((width - left - 40) * n / top))
        parts.append(f'<text x="0" y="{y + 15}">{escape(label)}</text>'
                     f'<rect x="{left}" y="{y + 4}" width="{w}" height="14"></rect>'
                     f'<text x="{left + w + 6}" y="{y + 15}">{n}</text>')
    parts.append("</svg>")
    return "".join(parts)


def render(rep: dict) -> str:
    """HTML-фрагмент страницы метрик (без обёртки страницы)."""
    out = []
    if rep["hidden"]:
        out.append(f'<p>{_T["HIDDEN"].format(few=FEW, k=K_MIN)}</p>')
    else:
        out.append(f'<p>{_T["SHOWN"].format(n=rep["participants"])}</p>')
        out.append(f'<h2>{_T["FUNNEL_H"]}</h2>')
        if rep["funnel"] is None:
            out.append(f'<p>{_T["FUNNEL_FEW"].format(few=FEW)}</p>')
        else:
            m = rep["funnel_base"]
            rows, prev = [], None
            for label, n in rep["funnel"]:
                lost = _T["FUNNEL_LOST"].format(n=prev - n) if prev is not None and prev > n else ""
                rows.append(f'<tr><td>{escape(label)}</td><td>{_T["N_OF_M"].format(n=n, m=m)}</td><td>{lost}</td></tr>')
                prev = n
            out.append("<table>" + "".join(rows) + "</table>")
            out.append(bars(rep["funnel"]))
        out.append(f'<h2>{_T["WEEKS_H"]}</h2>' + bars(rep["weeks"]))
        out.append(f'<h2>{_T["HOURS_H"]}</h2>' + (bars(rep["hours"]) or f'<p>{_T["NO_EVENTS"]}</p>'))
        m = rep["participants"]
        for title, rows in rep["blocks"]:
            out.append(f"<h2>{escape(title)}</h2><table>" + "".join(
                f'<tr><td>{escape(label)}</td><td>{_T["N_OF_M"].format(n=n, m=m)}</td></tr>' for label, n in rows)
                       + "</table>")
        if rep.get("imports"):
            out.append(f'<p>{_T["IMPORTS"].format(**rep["imports"])}</p>')
        out.append(f'<h2>/sos</h2><p>{_T["SOS"].format(n=rep["sos"])}</p>')
    out.append(f'<p>{_T["ERASED"].format(n=int(rep.get("erased", 0)))}</p>')
    out.append(f'<h2>{_T["NOT_COUNTED_H"]}</h2><ul>' + "".join(
        f'<li>{_T["NOT_COUNTED"].format(name=escape(name), why=NO_DATA_WHY)}</li>' for name in rep["no_data"]) + "</ul>")
    return "".join(out)


# --- LOG-44: удержание, DAU, себестоимость, источники ------------------------------------------------------------------
def _cell(n: int, m: int) -> tuple[int, int] | None:
    """Ячейка «n из m»: база меньше `K_MIN` (и не ноль) — None, показывается «меньше 3»."""
    return (n, m) if m == 0 or m >= K_MIN else None


def _retention(group: list[dict], active: dict[str, set[int]]) -> dict:
    """D1, D7, D30, 2-й и 3-й день группы людей с первой записью: в базе — у кого окно `d` уже прошло целиком."""
    out = {}
    for key, ds in DAYS:
        base = [p["who"] for p in group if p["elapsed"] >= max(ds) + 1]
        out[key] = _cell(sum(1 for w in base if set(ds) <= active.get(w, set())), len(base))
    return out


def _tag(e: dict, key: str) -> str:
    """Канал (`ch`) или код круга (`ref`) первого входа человека: приглашение по нику — `nick`, метки нет — `none`."""
    if e["kind"] == "invited":
        return "nick"
    return str(_props(e["props"]).get(key) or "none")


def _exact_retention(group: list[dict], active: dict[str, set[int]]) -> dict:
    """Как `_retention`, но без правила `K_MIN` (LOG-50: промокоды): ячейка — всегда (n, m)."""
    out = {}
    for key, ds in DAYS:
        base = [p["who"] for p in group if p["elapsed"] >= max(ds) + 1]
        out[key] = (sum(1 for w in base if set(ds) <= active.get(w, set())), len(base))
    return out


def promo_codes(events: list[dict]) -> dict[str, set[str]]:
    """LOG-50: код → псевдонимы применивших (события `promo_applied`)."""
    out: dict[str, set[str]] = {}
    for e in events:
        if e["kind"] == "promo_applied":
            code = _props(e["props"]).get("code")
            if isinstance(code, str) and code:
                out.setdefault(code, set()).add(e["who"])
    return out


def promo(events: list[dict], life: list[dict], active: dict[str, set[int]]) -> list[dict]:
    """LOG-50: строка на каждый код — применили, первая запись, D7, D30; точные числа при любой базе."""
    by_who = {p["who"]: p for p in life}
    rows = []
    for code, whos in sorted(promo_codes(events).items()):
        started = [by_who[w] for w in sorted(whos) if w in by_who]
        ret = _exact_retention(started, active)
        rows.append({"code": code, "applied": len(whos), "first": (len(started), len(whos)), "d7": ret["d7"],
                     "d30": ret["d30"]})
    return rows


def _sources(events: list[dict], life: list[dict], active: dict[str, set[int]]) -> dict:
    """Канал и кнопка каждого человека — по первому входу в воронку (новая заявка или приглашение по нику).
    LOG-50: метка `ref`, совпавшая с применённым промокодом, — своя строка с точными числами."""
    codes = set(promo_codes(events))
    first: dict[str, dict] = {}
    for e in events:
        if _entered(e) and e["who"] not in first:
            first[e["who"]] = e
    by_who = {p["who"]: p for p in life}
    out = {}
    for name, key_of in (("channels", lambda e: _tag(e, "ch")), ("refs", lambda e: _tag(e, "ref")),
                         ("places", lambda e: _tag(e, "src"))):
        groups: dict[str, list[str]] = {}
        for who, e in first.items():
            groups.setdefault(key_of(e), []).append(who)
        rows, other = [], []
        for key in sorted(groups):
            if len(groups[key]) >= K_MIN or (name == "refs" and key in codes):
                rows.append((key, groups[key]))
            else:
                other.extend(groups[key])
        if other:
            rows.append(("other", other))
        table = []
        for key, whos in rows:
            started = [by_who[w] for w in whos if w in by_who]
            if name == "refs" and key in codes:  # LOG-50: промокод — точные числа при любой базе
                ret = _exact_retention(started, active)
                table.append({"key": key, "people": len(whos), "first": (len(started), len(whos)),
                              "d7": ret["d7"], "d30": ret["d30"], "exact": True})
                continue
            ret = _retention(started, active) if len(whos) >= K_MIN else {}
            table.append({"key": key, "people": len(whos), "first": _cell(len(started), len(whos)),
                          "d7": ret.get("d7"), "d30": ret.get("d30")})
        out[name] = table
    return out


def _costs(costs: list[dict], life: list[dict]) -> list[dict]:
    """Средняя трата на человека с тратами за месяц UTC: всего и по волнам (волна — по первой записи; без записи —
    отдельная группа). Группы меньше `K_MIN` не показываются."""
    wave = {p["who"]: p["wave"] for p in life}
    per: dict[tuple[str, str], dict[str, dict[str, float]]] = {}
    for c in costs:
        for group in ("all", wave.get(c["who"], "none")):
            per.setdefault((c["month"], group), {}).setdefault(c["who"], {"ai": 0.0, "transcribe": 0.0})
            per[(c["month"], group)][c["who"]][c["kind"]] += float(c["usd"])
    rows = []
    for (month, group), people in sorted(per.items(), key=lambda kv: (kv[0][0], kv[0][1] != "all", kv[0][1])):
        people = {w: v for w, v in people.items() if v["ai"] + v["transcribe"] > 0}
        n = len(people)
        row = {"month": month, "group": group, "people": n, "hidden": n < K_MIN}
        if n >= K_MIN:
            row["ai"] = sum(v["ai"] for v in people.values()) / n
            row["transcribe"] = sum(v["transcribe"] for v in people.values()) / n
        rows.append(row)
    return rows


def product(events: list[dict], life: list[dict], dau: list[tuple[str, int]], costs: list[dict]) -> dict:
    """Агрегаты LOG-44 для админки и сводного CSV. Каждая цифра — «n из m» при базе от `K_MIN` (иначе None)."""
    events = [e for e in events if e["who"] != ANON_WHO]
    active = active_windows(events)
    waves: dict[str, list[dict]] = {}
    for p in life:
        waves.setdefault(p["wave"], []).append(p)
    cohorts = []
    for wave in sorted(waves):
        group = waves[wave]
        cohorts.append({"wave": wave, "people": len(group), "hidden": len(group) < K_MIN,
                        **({} if len(group) < K_MIN else _retention(group, active))})
    total = {"wave": "all", "people": len(life), "hidden": len(life) < K_MIN,
             **({} if len(life) < K_MIN else _retention(life, active))}
    return {"cohorts": cohorts, "total": total,
            "dau": [(day, n if n == 0 or n >= K_MIN else None) for day, n in dau],
            "costs": _costs(costs, life), **_sources(events, life, active), "promo": promo(events, life, active)}


def active_windows(events: list[dict]) -> dict[str, set[int]]:
    """Окна `d` активности по псевдонимам (события `active`)."""
    active: dict[str, set[int]] = {}
    for e in events:
        if e["kind"] == "active":
            d = _props(e["props"]).get("d")
            if isinstance(d, int) and not isinstance(d, bool):
                active.setdefault(e["who"], set()).add(d)
    return active


def _nm(cell) -> str:
    if cell is None:
        return _T["LESS_K"]
    n, m = cell
    if m == 0:
        return _T["TOO_EARLY"]
    if m >= PCT_MIN:
        return _T["N_OF_M_PCT"].format(n=n, m=m, p=round(100 * n / m))
    return _T["N_OF_M"].format(n=n, m=m)


def _exact(cell) -> str:
    """LOG-50: ячейка промокода — «n из m» без порога; окно ещё ни у кого не прошло — «рано»."""
    n, m = cell
    return _T["TOO_EARLY"] if m == 0 else _T["N_OF_M"].format(n=n, m=m)


def render_promo(rows: list[dict], names: dict[str, str] | None = None) -> str:
    """LOG-50: таблица воронки по промокодам; `names` — код для показа (как его завели) по нормализованному."""
    out = f'<h2>{_T["PROMO_H"]}</h2><p>{_T["PROMO_NOTE"]}</p>'
    if not rows:
        return out + f'<p>{_T["NO_EVENTS"]}</p>'
    names = names or {}
    return out + "<table>" + _head(_T["PROMO_HEAD"]) + "".join(
        _row([escape(names.get(r["code"], r["code"])), str(r["applied"]), _exact(r["first"]), _exact(r["d7"]),
              _exact(r["d30"])]) for r in rows) + "</table>"


def _row(cells) -> str:
    return "<tr>" + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"


def _head(cells) -> str:
    return "<tr>" + "".join(f"<th>{escape(c)}</th>" for c in cells) + "</tr>"


def _label(key: str) -> str:
    return _T["SRC_LABELS"].get(key, key)


def _usd(x: float) -> str:
    return f"{x:.2f}"


def render_product(rep: dict, names: dict[str, str] | None = None) -> str:
    """HTML-фрагмент LOG-44: удержание по волнам, DAU, себестоимость, источники; LOG-50 — воронка промокодов
    (`names` — как в `render_promo`)."""
    out = [f'<h2>{_T["COHORT_H"]}</h2><p>{_T["COHORT_NOTE"]}</p><table>' + _head(_T["COHORT_HEAD"])]
    for c in rep["cohorts"] + [rep["total"]]:
        name = _T["ALL_WAVES"] if c["wave"] == "all" else escape(c["wave"])
        if c["hidden"]:
            out.append(_row([name, _T["LESS_K"]] + [""] * len(DAYS)))
        else:
            out.append(_row([name, str(c["people"])] + [_nm(c[key]) for key, _ in DAYS]))
    out.append("</table>")
    out.append(f'<h2>{_T["DAU_H"]}</h2><table>' + _head(_T["DAU_HEAD"]) + "".join(
        _row([escape(day), _T["LESS_K"] if n is None else str(n)]) for day, n in reversed(rep["dau"])) + "</table>")
    out.append(f'<h2>{_T["COST_H"]}</h2><p>{_T["COST_NOTE"]}</p>')
    if rep["costs"]:
        out.append("<table>" + _head(_T["COST_HEAD"]))
        for r in rep["costs"]:
            group = _T["COST_GROUPS"].get(r["group"], r["group"])
            if r["hidden"]:
                out.append(_row([escape(r["month"]), escape(group), _T["LESS_K"], "", "", ""]))
            else:
                out.append(_row([escape(r["month"]), escape(group), str(r["people"]), _usd(r["ai"]),
                                 _usd(r["transcribe"]), _usd(r["ai"] + r["transcribe"])]))
        out.append("</table>")
    else:
        out.append(f'<p>{_T["NO_EVENTS"]}</p>')
    for title, name in ((_T["SRC_H"], "channels"), (_T["SRC_REF_H"], "refs"), (_T["SRC_PLACE_H"], "places")):
        out.append(f"<h2>{title}</h2>")
        if not rep[name]:
            out.append(f'<p>{_T["NO_EVENTS"]}</p>')
            continue
        out.append("<table>" + _head(_T["SRC_HEAD"]))
        for r in rep[name]:
            if r.get("exact"):  # LOG-50: промокод — точные числа
                out.append(_row([escape(_label(r["key"])), str(r["people"]), _exact(r["first"]), _exact(r["d7"]),
                                 _exact(r["d30"])]))
                continue
            out.append(_row([escape(_label(r["key"])), str(r["people"]) if r["people"] >= K_MIN else _T["LESS_K"],
                             _nm(r["first"]),
                             "" if r["d7"] is None and r["people"] < K_MIN else _nm(r["d7"]),
                             "" if r["d30"] is None and r["people"] < K_MIN else _nm(r["d30"])]))
        out.append("</table>")
    out.append(render_promo(rep.get("promo", []), names))
    return "".join(out)


SUMMARY_FIELDS = ("section", "group", "metric", "n", "m", "usd")


def summary_csv(rep: dict, events: list[dict]) -> str | None:
    """Сводный CSV LOG-44: только агрегаты, без псевдонимов. Участников меньше `K_MIN` — None. Ячейка с базой меньше
    `K_MIN` — `n` и `m` пустые, `metric` с пометкой `<3`."""
    base = report(events)
    if base["hidden"]:
        return None
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(SUMMARY_FIELDS)

    def cell(section, group, metric, c):
        if c is None:
            w.writerow((section, group, metric + " <3", "", "", ""))
        else:
            w.writerow((section, group, metric, c[0], c[1], ""))

    if base["funnel"] is not None:
        for key, (_, n) in zip(FUNNEL_KEYS, base["funnel"]):
            w.writerow(("funnel", "all", key, n, base["funnel_base"], ""))
    for c in rep["cohorts"] + [rep["total"]]:
        if c["hidden"]:
            w.writerow(("retention", c["wave"], "people <3", "", "", ""))
            continue
        w.writerow(("retention", c["wave"], "people", c["people"], "", ""))
        for key, _ in DAYS:
            cell("retention", c["wave"], key, c[key])
    for day, n in rep["dau"]:
        w.writerow(("dau", day, "dau" if n is not None else "dau <3", "" if n is None else n, "", ""))
    for r in rep["costs"]:
        group = f'{r["month"]}/{r["group"]}'
        if r["hidden"]:
            w.writerow(("cost", group, "people <3", "", "", ""))
            continue
        w.writerow(("cost", group, "people", r["people"], "", ""))
        w.writerow(("cost", group, "ai_per_person", "", "", f'{r["ai"]:.4f}'))
        w.writerow(("cost", group, "transcribe_per_person", "", "", f'{r["transcribe"]:.4f}'))
    for name in ("channels", "refs", "places"):
        for r in rep[name]:
            if r.get("exact"):  # LOG-50: промокод — точные числа
                w.writerow((name, r["key"], "people", r["people"], "", ""))
                for metric, c in (("first_entry", r["first"]), ("d7", r["d7"]), ("d30", r["d30"])):
                    w.writerow((name, r["key"], metric, c[0], c[1], ""))
                continue
            if r["people"] < K_MIN:
                w.writerow((name, r["key"], "people <3", "", "", ""))
            else:
                w.writerow((name, r["key"], "people", r["people"], "", ""))
                cell(name, r["key"], "first_entry", r["first"])
                cell(name, r["key"], "d7", r["d7"])
                cell(name, r["key"], "d30", r["d30"])
    for r in rep.get("promo", []):  # LOG-50: воронка по промокоду — точные числа
        w.writerow(("promo", r["code"], "applied", r["applied"], "", ""))
        for metric, c in (("first_entry", r["first"]), ("d7", r["d7"]), ("d30", r["d30"])):
            w.writerow(("promo", r["code"], metric, c[0], c[1], ""))
    return buf.getvalue()
