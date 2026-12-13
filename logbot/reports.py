"""Отчёты по метрикам LOG-33 для веб-админки (LOG-26 этап 8): «N из M», распределения, счётчики, CSV.

Источник — только таблица `events` в `control.db` (`Control.events`): псевдоним `who`, `seq`, `day_n`, часть суток,
`kind`, `props`. Ни id, ни ников, ни слов заявок, ни текстов здесь нет и взяться им неоткуда; псевдоним с ником
нигде не сопоставляется (раздел «Люди» админки показывает ники, но не `who`).

Правила приватности (решение владельца к этапу 8, privacy §2 и §8):
- всё только агрегатом и только при `K_MIN` = 3 участниках и больше: меньше — отчёт и CSV не показываются;
  блок, где база меньше трёх, тоже скрыт;
- время — в неделях от первого события человека (`day_n // 7`), календарных дат нет; в CSV вместо `day_n` — `week`;
- `/sos` — одним числом (сколько раз открыли), без разбивки и без строк в CSV.

Событий записи (`entry`, `pro_*`, `reply_to_bot`) этапы 2–7 не пишут, поэтому «1-я запись», «3 дня из 7»,
удержание, «до отвала» и реакции на сообщения бота честно помечены `NO_DATA` — без пустых графиков.

Этап 10: обезличенные события удаления (`metrics.ANON_WHO`, `delete_done`) участником не считаются и в CSV не идут;
страница показывает одним числом «Удалено по просьбе: N». `delete_requested` — обычное событие человека в блоке
«Удаление» (сколько попросили); через 7 дней оно стирается вместе с остальными его событиями.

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


def _props(raw) -> dict:
    try:
        value = json.loads(raw or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _entered(e: dict) -> bool:
    """Вход в воронку: приглашение по нику или новая заявка (повтор, отказ по лимиту — не вход)."""
    return e["kind"] == "invited" or (e["kind"] == "start_apply" and _props(e["props"]).get("outcome") == "new")


# Шаги воронки по порядку; подписи — `FUNNEL` в behavior/reports.json, по одной на шаг.
_FUNNEL_STEPS = (_entered,
                 lambda e: e["kind"] == "start",
                 lambda e: e["kind"] == "consent_ok",
                 lambda e: e["kind"] == "onboarding_done",
                 lambda e: e["kind"] == "drive_connected",
                 lambda e: e["kind"] == "app_open")
if len(_T["FUNNEL"]) != len(_FUNNEL_STEPS):
    raise behavior.BehaviorError("reports.json: FUNNEL — по подписи на каждый шаг воронки")
FUNNEL = tuple(zip(_T["FUNNEL"], _FUNNEL_STEPS))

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
    return out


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
            out.append("<table>" + "".join(f'<tr><td>{escape(label)}</td><td>{_T["N_OF_M"].format(n=n, m=m)}</td></tr>'
                                           for label, n in rep["funnel"]) + "</table>")
            out.append(bars(rep["funnel"]))
        out.append(f'<h2>{_T["WEEKS_H"]}</h2>' + bars(rep["weeks"]))
        out.append(f'<h2>{_T["HOURS_H"]}</h2>' + (bars(rep["hours"]) or f'<p>{_T["NO_EVENTS"]}</p>'))
        m = rep["participants"]
        for title, rows in rep["blocks"]:
            out.append(f"<h2>{escape(title)}</h2><table>" + "".join(
                f'<tr><td>{escape(label)}</td><td>{_T["N_OF_M"].format(n=n, m=m)}</td></tr>' for label, n in rows)
                       + "</table>")
        out.append(f'<h2>/sos</h2><p>{_T["SOS"].format(n=rep["sos"])}</p>')
    out.append(f'<p>{_T["ERASED"].format(n=int(rep.get("erased", 0)))}</p>')
    out.append(f'<h2>{_T["NOT_COUNTED_H"]}</h2><ul>' + "".join(
        f'<li>{_T["NOT_COUNTED"].format(name=escape(name), why=NO_DATA_WHY)}</li>' for name in rep["no_data"]) + "</ul>")
    return "".join(out)
