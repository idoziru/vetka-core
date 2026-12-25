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
числом ушедших на каждом шаге; удержание по волнам (ISO-неделя допуска) — D1, D3, D7, D30, а в сводном CSV ещё D2: окно `d`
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

LOG-73: D3, кривая удержания (`curve`, D1–D360), MAU и Stickiness (`activity`). Новое число не выдаёт группу из
одного-двух человек, которую прежние числа не выдавали:
- базы D1, D3, D7… вложены: кто прошёл день 7, прошёл и день 3. Разница соседних баз — люди, начавшие в этом промежутке,
  поэтому база нового дня либо равна соседней показанной, либо отличается от неё хотя бы на `K_MIN` (`_opens`). D1, D7 и
  D30 были на странице раньше и остаются, уступают им новые: D3, за ним D2 сводки, за ним остальные дни кривой;
- спрятанный D3 волны не вычитается из «всех вместе»: вместе с ним скрыта ещё одна волна или само целое (`_guard_new`);
- вместо «скрыто» — округлённый процент без базы (`_rough`), если шаг округления не выдаёт и её;
- MAU не отличается на одного-двух человек ни от WAU, ни от DAU любого из 30 дней, ни от всех начавших (`activity`);
- Stickiness считается только из показанных чисел: скрытый день DAU — это «один или два», отсюда границы «от — до».
"""

from __future__ import annotations

import csv
import io
import json
import statistics
from collections import Counter
from datetime import date, timedelta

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
# ключ → окна `d`, в которых нужна активность (все). `d2` и `d1_d2` (2-й день, 2-й и 3-й вместе) — только в сводном CSV
DAYS = (("d1", (1,)), ("d3", (3,)), ("d7", (7,)), ("d30", (30,)), ("d2", (2,)), ("d1_d2", (1, 2)))
DAU_DAYS = 14
MAU_DAYS = 30
ACTIVE_SINCE = date(2026, 12, 13)  # с этого дня UTC пишется активность (LOG-44)
CURVE_DAYS = 360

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
    hours = Counter(e["hour_bucket"] for e in events if e["kind"] != SOS)
    out["hours"] = [(name, hours[key]) for key, name in HOURS if hours[key]]
    out["blocks"] = [(title, [(label, len(_who(events, lambda e, k=kind: e["kind"] == k))) for label, kind in rows])
                     for title, rows in BLOCKS]
    asked = [(e["who"], _props(e["props"]).get("outcome") == "nothing") for e in events if e["kind"] == "first_sent"]  # решение 19.12: дни, когда нечего сказать
    quiet = {w for w, none in asked if none}
    out["first"] = {"sent": sum(not none for _, none in asked), "quiet": sum(none for _, none in asked), "people": len(quiet)} \
        if len({w for w, _ in asked}) >= K_MIN and not 0 < len(quiet) < K_MIN else None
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


def _near(a: int, b: int) -> bool:
    """Разница двух показанных чисел — группа из одного-двух человек."""
    return 0 < abs(a - b) < K_MIN


def _opens(day: int, base: int, shown: dict[int, int]) -> bool:
    """LOG-73: можно ли показать базу дня рядом с уже показанными (`shown`: день → база, 0 — все начавшие). Базы вложены,
    поэтому хватает ближайших соседей с обеих сторон."""
    left, right = max((d for d in shown if d < day), default=None), min((d for d in shown if d > day), default=None)
    return base >= K_MIN and not any(_near(base, shown[d]) for d in (left, right) if d is not None)


def _shown(row: dict) -> dict[int, int]:
    """Показанные базы строки удержания: день → сколько человек; 0 — сколько всего начали."""
    if row["hidden"]:
        return {}
    return {0: row["people"]} | {ds[0]: row[key][1] for key, ds in DAYS if len(ds) == 1 and isinstance(row[key], tuple)}


def _rough(cell: tuple[int, int], floor: int) -> int | str:
    """Ячейка, базу которой показать нельзя: доля в процентах, округлённая так, чтобы и база из неё не вычислялась. У базы
    от 100 шаг долей не больше 1 %, от `PCT_MIN` — не больше 5 %, поэтому любой округлённый процент возможен при любой такой
    базе. `floor` — показанная база более позднего дня: настоящая не меньше. По настоящей шаг не выбираем: он выдал бы её."""
    step = 1 if floor >= 100 else 5 if floor >= PCT_MIN else 0
    return step * int(100 * cell[0] / cell[1] / step + .5) if step else GUARD


def _later(day: int, shown: dict[int, int]) -> int:
    """Ближайшая показанная база после дня; нет такой — 0."""
    return next((shown[d] for d in sorted(shown) if d > day), 0)


def _guard_new(cohorts: list[dict], total: dict, cells: list[dict], whole: dict) -> None:
    """LOG-73: D3, затем D2 (`d2` и `d1_d2` — одна база) по волнам и в целом. `cells` — настоящие ячейки волн, `whole` —
    целого. Ячейка, база которой на одного-двух человек отличается от соседней в своей строке, скрыта; чтобы она не
    вычиталась из целого, скрыта и ещё одна волна, а если скрыть больше нечего — целое."""
    bases, all_base = [{k: c[1] for k, c in r.items()} for r in cells], {k: c[1] for k, c in whole.items()}
    for day, keys, undecided in ((3, ("d3",), (2, 3)), (2, ("d2", "d1_d2"), (2,))):  # о D2 решаем после D3
        key = keys[0]

        def clash(row: dict, base: int) -> bool:
            near = {d: n for d, n in _shown(row).items() if d not in undecided}
            return isinstance(row.get(key), tuple) and base > 0 and not _opens(day, base, near)

        off = {i for i, b in enumerate(bases) if b[key] and not isinstance(cohorts[i].get(key), tuple)}
        bad = {i for i, b in enumerate(bases) if clash(cohorts[i], b[key])}
        gone = 0 < all_base[key] < K_MIN or clash(total, all_base[key])
        if bad or gone:
            off |= bad
            rest = sorted((b[key], i) for i, b in enumerate(bases) if b[key] and i not in off)
            while rest and len(off) < (1 if gone else 2):
                off.add(rest.pop(0)[1])
            gone = gone or len(off) < 2
        for row, hide in [(c, i in off) for i, c in enumerate(cohorts)] + [(total, gone)]:
            for k in keys:
                if hide and k in row and (isinstance(row[k], tuple) or row is total):
                    row[k] = GUARD
    for row, real in [*zip(cohorts, cells), (total, whole)]:
        shown = _shown(row)
        for day, key in ((3, "d3"), (2, "d2"), (2, "d1_d2")):
            if row.get(key) == GUARD:
                row[key] = _rough(real[key], _later(day, shown))


def _curve(life: list[dict], active: dict[str, set[int]], cohorts: list[dict], total: dict,
           waves: list[list[dict]]) -> list[tuple[int, tuple[int, int] | int | str]]:
    """LOG-73: удержание по дням D1…D360: (день, «n из m», процент `_rough` или `GUARD`). День n — как в таблице: в базе те, у кого окно n уже
    закончилось. Последняя точка — последний показанный день: докуда дошли один-два человека, по кривой не видно."""
    if total["hidden"]:
        return []
    shown, out, real = _shown(total), [], {}
    fixed = {ds[0]: key for key, ds in DAYS if len(ds) == 1}
    veiled = {sum(p["elapsed"] > d for p in life) for d, key in fixed.items() if not isinstance(total[key], tuple)}
    for day in range(1, CURVE_DAYS + 1):
        base = [p["who"] for p in life if p["elapsed"] > day]
        if len(base) < K_MIN:
            break
        real[day] = (sum(day in active.get(w, ()) for w in base), len(base))
        if day in fixed:
            cell = total[fixed[day]]
        else:
            here = [i for i, g in enumerate(waves) if any(p["elapsed"] > day for p in g)]
            alone = cohorts[here[0]] if len(here) == 1 else total  # дошла одна волна — это её база: сверяем и с её строкой
            ok = (not alone["hidden"] and len(base) not in veiled
                  and all(_opens(day, len(base), r) for r in (shown, _shown(alone))))
            cell = real[day] if ok else GUARD
        if isinstance(cell, tuple):
            shown[day] = cell[1]
        out.append((day, cell if isinstance(cell, tuple) else GUARD))
    out = [(d, _rough(real[d], _later(d, shown)) if c == GUARD else c) for d, c in out]
    while out and out[-1][1] == GUARD:
        out.pop()
    return out


def activity(dau: list[tuple[str, int]], week: int, month: int, started: int, today: date) -> dict:
    """LOG-73: WAU, MAU и Stickiness. `dau` — последние `MAU_DAYS` дней, `started` — сколько всего людей начали писать.
    `wau`, `mau` — число, None («меньше 3») или `GUARD`; `full` — накопились ли 30 дней данных. `stick` — None, пока нет, или
    (средний DAU от, до, MAU), или `GUARD`. Границы — из показанных дней; скрытый день считается как «один или два»."""
    full = today - timedelta(days=MAU_DAYS - 1) >= ACTIVE_SINCE
    days = [n for _, n in hide_few(dau[-MAU_DAYS:])]
    mau: int | str | None = None if 0 < month < K_MIN else month
    # пока 30 дней не накопилось, MAU — это все начавшие: число уже стоит рядом, нового оно не говорит
    if mau and (full or month != started) and any(_near(month, n) for n in (started, week, *days) if n is not None and n >= K_MIN):
        mau = GUARD
    stick: tuple[float, float, int] | str | None = None
    if full:
        few, seen = days.count(None), sum(n for n in days if n is not None)
        stick = ((seen + few) / MAU_DAYS, (seen + few * (K_MIN - 1)) / MAU_DAYS, mau) if isinstance(mau, int) else GUARD
    return {"wau": None if 0 < week < K_MIN else week, "mau": mau, "stick": stick, "full": full}


def spend_hidden(usd: float, n: int) -> bool:
    """Скрыть ли сумму трат на людей: тратили один-два человека, или остались только траты удалённых."""
    return 0 < n < K_MIN or n == 0 and usd > 0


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


def daily_prices(people: list[dict], days: list[str]) -> list[tuple[str, float | None, float | None, float | None]]:
    """LOG-85: средняя цена ответа и сообщения первой и доля входа, прочитанная из кэша, по дням: `people` — `Box.price_days` каждого,
    без имён. Число видно, только если в этот день такие сообщения получили хотя бы `K_MIN` человек, а сам день открыт по
    правилу `daily_spend`. None — скрыто или в этот день ничего не было."""
    out = []
    cells = {}
    for group in ("reply", "first"):
        mine = [p[group] for p in people]
        shown = dict(daily_spend([{d: row[0] for d, row in p.items()} for p in mine], days))
        for d in days:
            rows = [p[d] for p in mine if d in p]
            ok = shown[d] is not None and sum(1 for r in rows if r[1] > 0) >= K_MIN
            cells[group, d] = [sum(x) for x in zip(*rows)] if ok else None
    for d in days:
        got = [cells["reply", d], cells["first", d]]
        tin = sum(c[2] for c in got if c)
        out.append((d, *(c[0] / c[1] if c else None for c in got), sum(c[3] for c in got if c) / tin if tin else None))
    return out


def grounded(people: list[tuple[int, int]]) -> tuple[int, int] | None:
    """LOG-93: (с опорой, без опоры) по всем. Меньше `K_MIN` человек с сообщениями или одно из чисел дали один-два человека — None."""
    people = [p for p in people if any(p)]
    if len(people) < K_MIN or any(0 < sum(1 for p in people if p[i]) < K_MIN for i in (0, 1)):
        return None
    return sum(p[0] for p in people), sum(p[1] for p in people)


def _retention(group: list[dict], active: dict[str, set[int]]) -> dict:
    """Дни `DAYS` группы людей с первой записью: в базе — у кого окно `d` уже прошло целиком."""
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
            key = key_of(e)
            if name == "places" and key in NOT_BUTTON:  # LOG-74: в «Кнопках на сайте» — только кнопки (и ник, как было)
                continue
            groups.setdefault(key, []).append(who)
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


# --- LOG-74: ссылки генератора — источник и его размещения -------------------------------------------------------------
LINK_DAYS = ("d1", "d3", "d7", "d30")  # столбцы удержания в таблице ссылок, как в «Retention по когортам»
NOT_SITE = frozenset({"none", "promo", "other", "link"})  # места заявки, которые не кнопка сайта
# в таблицу «Кнопки на сайте» не идут: без места, промокод и прямая ссылка в бота. `other` (неверная метка кнопки)
# остаётся: это кнопка с испорченной ссылкой, она уходит в «другие»; `nick` — приглашение по нику, как до LOG-74
NOT_BUTTON = NOT_SITE - {"other"}


def _first_entries(events: list[dict]) -> dict[str, dict]:
    """Первый вход каждого человека в воронку (новая заявка или приглашение по нику)."""
    first: dict[str, dict] = {}
    for e in events:
        if _entered(e) and e["who"] not in first:
            first[e["who"]] = e
    return first


def link_groups(events: list[dict]) -> tuple[dict[str, list[str]], list[str]]:
    """LOG-74: код ссылки → псевдонимы, чей первый вход пришёл по ней (`link` в `start_apply`); и люди «до генератора»:
    первая заявка без `link` вовсе (событие записано до генератора) с места-кнопки сайта. После генератора `link` есть
    у каждой заявки (`none`, если ссылки нет), поэтому новые люди в «до генератора» не попадают."""
    groups: dict[str, list[str]] = {}
    before: list[str] = []
    for who, e in _first_entries(events).items():
        if e["kind"] != "start_apply":
            continue
        p = _props(e["props"])
        if "link" not in p:
            if str(p.get("src") or "none") not in NOT_SITE:
                before.append(who)
        elif p["link"] != "none":
            groups.setdefault(str(p["link"]), []).append(who)
    return groups, before


def _link_row(whos: list[str], by_who: dict[str, dict], active: dict[str, set[int]]) -> tuple[dict, dict]:
    """Строка таблицы ссылок и настоящие ячейки (для защиты от вычитания). `people` — Installs: число, None (1–2,
    «меньше 3») или `GUARD`; `new` — New Users, `cr` — «n из m», дни — «n из m» по правилу `K_MIN`."""
    started = [by_who[w] for w in whos if w in by_who]
    real = _exact_retention(started, active)
    n = len(whos)
    row = {"people": n, "hidden": False, "new": len(started), "cr": _cell(len(started), n), **_retention(started, active)}
    if 0 < n < K_MIN:
        row = {"people": None, "hidden": True}
    return row, real


def _guard_group(total: dict, parts: list[dict], total_real: dict, parts_real: list[dict]) -> None:
    """Защита от вычитания в источнике (как у волн и «всех вместе», LOG-63 и LOG-73): одно скрытое размещение
    вычислялось бы из суммы источника, поэтому вместе с ним скрывается ещё одно (`GUARD`); D3 — по правилу `_guard_new`."""
    for i in _guarded({i: r["_n"] for i, r in enumerate(parts)}):
        parts[i].update({"people": GUARD, "hidden": GUARD})
        for k in ("new", "cr", *[key for key, _ in DAYS]):
            parts[i].pop(k, None)
    _guard_cells(parts, {key: {i: r[key][1] for i, r in enumerate(parts_real)} for key, _ in DAYS},
                 tuple(key for key, _ in DAYS))
    # `_guard_new` ждёт строки как у волн: `people` — сколько начали, `hidden` — скрыта ли строка
    rows = [{**r, "people": r.get("new", 0), "hidden": bool(r["hidden"])} for r in parts]
    whole = {**total, "people": total.get("new", 0), "hidden": bool(total["hidden"])}
    if not whole["hidden"]:
        _guard_new(rows, whole, parts_real, total_real)
        for r, g in zip(parts + [total], rows + [whole]):
            for key in ("d3", "d2", "d1_d2"):
                if key in r:
                    r[key] = g[key]


def links(events: list[dict], life: list[dict], places: list[dict], sources: list[int] = ()) -> dict:
    """LOG-74, Acquisition по ссылкам генератора. `places` — размещения: `id`, `code`, `source_id`. → `sources`:
    номер источника → строка с суммой по всем его размещениям; `places`: номер размещения → строка; `before` —
    люди, пришедшие с кнопок сайтов до генератора, одной строкой (по событиям не различить, с какого сайта). `K_MIN`
    действует на каждую строку, строка источника складывает все его размещения, а `_guard_group` не даёт вычесть
    спрятанное. Переименование и перенос пересчитывают всё задним числом: события хранят только код. `sources` —
    номера всех источников: у источника без размещений строка с нулями."""
    events = [e for e in events if e["who"] != ANON_WHO]
    active = active_windows(events)
    by_who = {p["who"]: p for p in life}
    groups, before = link_groups(events)
    by_source: dict[int, list[dict]] = {sid: [] for sid in sources}
    for p in places:
        by_source.setdefault(p["source_id"], []).append(p)
    out_sources, out_places = {}, {}
    for sid, items in by_source.items():
        parts, parts_real, whos = [], [], []
        for p in items:
            row, real = _link_row(groups.get(p["code"], []), by_who, active)
            row["_n"] = len(groups.get(p["code"], []))
            parts.append(row)
            parts_real.append(real)
            whos += groups.get(p["code"], [])
        total, total_real = _link_row(whos, by_who, active)
        _guard_group(total, parts, total_real, parts_real)
        for p, row in zip(items, parts):
            row.pop("_n", None)
            out_places[p["id"]] = row
        out_sources[sid] = total
    row, real = _link_row(before, by_who, active)
    if not row["hidden"]:
        _guard_group(row, [], real, [])
    return {"sources": out_sources, "places": out_places, "before": row if before else None}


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
    groups = [waves[c["wave"]] for c in cohorts]
    if not total["hidden"]:
        _guard_new(cohorts, total, full, _exact_retention(life, active))
    return {"cohorts": cohorts, "total": total, "curve": _curve(life, active, cohorts, total, groups), "dau": hide_few(dau),
            "costs": _costs(costs, life), **_sources(events, life, active), "promo": promo(events, life, active),
            "first21": first21(events, life, active)}


GOAL_DAYS, GOAL_OF = 14, 21  # LOG-89: цель — сказал хоть что-то сам в 14 сутках из первых 21
GOAL_MIN = 5  # медиана и среднее по трём выдают одного человека: блок — от пяти


def first21(events: list[dict], life: list[dict], active: dict[str, set[int]]) -> dict | None:
    """LOG-89, цель первых 21 дня, только для админов: у тех, чьи первые 21 сутки от первой записи прошли, — сколько сказали хоть что-то
    сами в `GOAL_DAYS` сутках и больше («n из m», окна `active` 0–20) и сколько раз в среднем написали раньше vetka (`wrote_first`,
    дни 0–20). База меньше `GOAL_MIN` — None."""
    base = [p["who"] for p in life if p["elapsed"] >= GOAL_OF]
    if len(base) < GOAL_MIN:
        return None
    days = {w: len({d for d in active.get(w, ()) if 0 <= d < GOAL_OF}) for w in base}
    first: dict[str, set[int]] = {}
    for e in events:
        d = _props(e["props"]).get("d")
        if e["kind"] == "wrote_first" and e["who"] in days and isinstance(d, int) and not isinstance(d, bool) and 0 <= d < GOAL_OF:
            first.setdefault(e["who"], set()).add(d)
    return {"goal": (sum(n >= GOAL_DAYS for n in days.values()), len(base)),
            "days": round(statistics.median(days.values()), 1),
            "first": round(sum(len(first.get(w, ())) for w in base) / len(base), 1)}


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
    if isinstance(cell, int):
        return _T["ROUGH"].format(p=cell)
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
        elif isinstance(c, int):  # округлённый процент без базы
            w.writerow((section, group, metric + " rounded %", c, "", ""))
        else:
            w.writerow((section, group, metric, c[0], c[1], ""))

    def count(section, group, metric, n):
        w.writerow((section, group, metric + (" <3" if n is None else " hidden" if n == GUARD else ""),
                    "" if n is None or n == GUARD else n, "", ""))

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
    for day, c in rep["curve"]:  # LOG-73
        cell("curve", "all", f"d{day}", c)
    for day, n in rep["dau"]:
        count("dau", day, "dau", n)
    act = rep.get("activity")
    if act:
        count("active", "7d", "wau", act["wau"])
        count("active", "30d", "mau" if act["full"] else "mau (less than 30 days of data)", act["mau"])
        if act["stick"] is None:
            w.writerow(("active", "30d", "stickiness (too early)", "", "", ""))
        elif act["stick"] == GUARD:
            w.writerow(("active", "30d", "stickiness hidden", "", "", ""))
        else:  # n — средний DAU, m — MAU; границы разные, если среди 30 дней есть скрытые
            lo, hi, m = act["stick"]
            for metric, n in (("stickiness", lo),) if lo == hi else (("stickiness from", lo), ("stickiness to", hi)):
                w.writerow(("active", "30d", metric, f"{n:.1f}", m, ""))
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
