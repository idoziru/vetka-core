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

LOG-44 (`product`, `summary_csv`): воронка первой сессии до первой записи (`first_entry`) — с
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

LOG-63: вид страницы — в `dashboard.py`; здесь только счёт, CSV и правила приватности. К `K_MIN` добавлена защита от
вычитания: рядом с группами стоит целое («все волны», «все» в себестоимости, сумма месяца у расхода по дням), и одна
скрытая группа из одного-двух человек вычислялась бы. Поэтому вместе с ней скрывается ещё одна самая маленькая
(`_guarded`, `GUARD` — «скрыто», в CSV — `hidden`), а в источниках «другие» всегда от трёх человек.
"""

from __future__ import annotations

import csv
import io
import json
from collections import Counter

from . import behavior
from .metrics import ANON_WHO

_T = behavior.data("reports.json")  # LOG-26 этап 11: подписи отчётов — в закрытом behavior/

K_MIN = 3
NO_DATA_WHY = _T["NO_DATA_WHY"]
NO_DATA = _T["NO_DATA"]
FEW = _T["FEW"]
LESS_K = _T["LESS_K"]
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
    out["weeks"] = [(w + 1, len(weeks[w])) for w in sorted(weeks)]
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


# --- LOG-44: удержание, DAU, себестоимость, источники ------------------------------------------------------------------
def _cell(n: int, m: int) -> tuple[int, int] | None:
    """Ячейка «n из m»: база меньше `K_MIN` (и не ноль) — None, показывается «меньше 3»."""
    return (n, m) if m == 0 or m >= K_MIN else None


# LOG-63: рядом с частями стоит целое («все волны», «заявок всего»), поэтому одной скрытой маленькой группы мало: её
# число получается вычитанием. `GUARD` — ячейка, скрытая только ради этого; показывается «скрыто», а не «меньше 3».
GUARD = "guard"


def _guarded(sizes: dict) -> set:
    """Какие группы скрыть сверх маленьких, чтобы скрытые вместе были не меньше `K_MIN` человек. `sizes` — ключ →
    размер всех групп, из которых складывается показанное целое."""
    small = {k for k, n in sizes.items() if 0 < n < K_MIN}
    rest = sorted((n, str(k), k) for k, n in sizes.items() if n >= K_MIN)
    more, total = set(), sum(sizes[k] for k in small)
    while small and total < K_MIN and rest:
        n, _, k = rest.pop(0)
        more.add(k)
        total += n
    return more


def _guard_cells(rows: list[dict], sizes: dict, keys: tuple[str, ...]) -> None:
    """Столбцы `keys` таблицы групп: `sizes[ключ][номер строки]` — настоящая база ячейки (её самой в строке может не
    быть). Ячейки, по которым считалась бы скрытая соседняя, заменяются на `GUARD`."""
    for key in keys:
        for i in _guarded(sizes[key]):
            if isinstance(rows[i].get(key), tuple):
                rows[i][key] = GUARD


def daily_spend(people: list[dict[str, float]], days: list[str]) -> list[tuple[str, float | None]]:
    """LOG-63: траты всех вместе по дням: `people` — по словарю «день → $» на человека, без имён. День, когда тратили
    один-два человека, — None. Рядом стоит сумма месяца, поэтому скрытые дни вместе должны принадлежать хотя бы
    `K_MIN` людям; не хватает — скрывается ещё день с самой маленькой суммой."""
    spent = {d: {i: p[d] for i, p in enumerate(people) if p.get(d, 0) > 0} for d in days}
    hidden = {d for d in days if 0 < len(spent[d]) < K_MIN}
    while hidden and (len(hidden) < 2 or len(set().union(*(spent[d] for d in hidden))) < K_MIN):
        rest = [d for d in days if spent[d] and d not in hidden]
        if not rest:
            break
        hidden.add(min(rest, key=lambda d: (sum(spent[d].values()), d)))
    return [(d, None if d in hidden else sum(spent[d].values())) for d in days]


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
        exact = {k for k in groups if name == "refs" and k in codes}
        merged = _guarded({k: len(v) for k, v in groups.items() if k not in exact})  # LOG-63: «другие» — от трёх человек
        for key in sorted(groups):
            if key in exact or (len(groups[key]) >= K_MIN and key not in merged):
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
        full = [_exact_retention([by_who[w] for w in whos if w in by_who], active) for _, whos in rows]
        _guard_cells(table, {k: {i: r[k][1] for i, r in enumerate(full) if not table[i].get("exact")}
                             for k in ("d7", "d30")}, ("d7", "d30"))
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
    for month in {r["month"] for r in rows}:  # LOG-63: среднее по всем × людей − видимые волны = скрытая волна
        part = {i: r["people"] for i, r in enumerate(rows) if r["month"] == month and r["group"] != "all"}
        for i in _guarded(part):
            rows[i] = {k: rows[i][k] for k in ("month", "group", "people")} | {"hidden": GUARD}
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
    hide = _guarded({i: c["people"] for i, c in enumerate(cohorts)})  # LOG-63: рядом стоит «все волны»
    full = [_exact_retention(waves[c["wave"]], active) for c in cohorts]
    _guard_cells(cohorts, {key: {i: r[key][1] for i, r in enumerate(full)} for key, _ in DAYS},
                 tuple(key for key, _ in DAYS))
    for i in hide:
        cohorts[i] = {"wave": cohorts[i]["wave"], "people": cohorts[i]["people"], "hidden": GUARD}
    total = {"wave": "all", "people": len(life), "hidden": len(life) < K_MIN,
             **({} if len(life) < K_MIN else _retention(life, active))}
    return {"cohorts": cohorts, "total": total, "dau": hide_few(dau),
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
    if cell == GUARD:
        return _T["GUARDED"]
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


def _label(key: str) -> str:
    return _T["SRC_LABELS"].get(key, key)


SUMMARY_FIELDS = ("section", "group", "metric", "n", "m", "usd")


def hide_few(days: list[tuple[str, int]]) -> list[tuple[str, int | None]]:
    """Люди по дням: один-два человека — None. Дальше этого места точного числа нет: ни в графике, ни в подсказке."""
    return [(day, n if n == 0 or n >= K_MIN else None) for day, n in days]


def _few(hidden) -> str:
    return "people hidden" if hidden == GUARD else "people <3"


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
        elif c == GUARD:
            w.writerow((section, group, metric + " hidden", "", "", ""))
        else:
            w.writerow((section, group, metric, c[0], c[1], ""))

    if base["funnel"] is not None:
        for key, (_, n) in zip(FUNNEL_KEYS, base["funnel"]):
            w.writerow(("funnel", "all", key, n, base["funnel_base"], ""))
    for c in rep["cohorts"] + [rep["total"]]:
        if c["hidden"]:
            w.writerow(("retention", c["wave"], _few(c["hidden"]), "", "", ""))
            continue
        w.writerow(("retention", c["wave"], "people", c["people"], "", ""))
        for key, _ in DAYS:
            cell("retention", c["wave"], key, c[key])
    for day, n in rep["dau"]:
        w.writerow(("dau", day, "dau" if n is not None else "dau <3", "" if n is None else n, "", ""))
    for r in rep["costs"]:
        group = f'{r["month"]}/{r["group"]}'
        if r["hidden"]:
            w.writerow(("cost", group, _few(r["hidden"]), "", "", ""))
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
