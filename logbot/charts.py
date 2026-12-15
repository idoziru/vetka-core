"""Графики админки (LOG-63): столбики в SVG, которые рисует сервер. Без внешних библиотек и без атрибутов `style`
(их запрещает CSP): ширина и положение — проценты в атрибутах SVG, высота — пиксели, поэтому график тянется по экрану, а
подписи не искажаются. Подсказку при наведении, касании и с клавиатуры показывает `static/admin/admin.js` по
`data-t` и `data-v`; всё, что есть в подсказке, есть и в таблице под графиком.

Правило «меньше трёх» (`reports.K_MIN`): у скрытого дня нет числа нигде — ни в высоте (штриховка одной высоты для любого
скрытого значения), ни в подсказке, ни в таблице, ни в шкале. Число сюда не приходит: `Bar.parts is None`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from html import escape

from . import adminui as ui

HEIGHT, SMALL = 176, 112  # px: высота поля большого и маленького графика
FEW_PX = 14  # высота штриховки «скрыто»: одна для любого значения
RX = ' rx="3"'
HEAD_PX = 18  # место над самым высоким столбиком под его подпись


@dataclass
class Bar:
    """Один столбик: `name` — полная подпись в подсказке, `short` — под осью, `text` — значение словами. `parts` —
    части столбика снизу вверх (один ряд — одна часть); None — значение скрыто. `now` — период ещё не закончился."""
    name: str
    short: str
    text: str
    parts: tuple[float, ...] | None
    now: bool = False

    @property
    def total(self) -> float:
        return sum(self.parts or ())


def ticks(top: float, whole: bool) -> list[float]:
    """Деления оси от нуля: 3–5 круглых чисел, последнее не меньше `top`. `whole` — только целые (люди)."""
    top = max(top, 4.0 if whole else 1.0)
    raw = top / 4
    power = 10 ** math.floor(math.log10(raw))
    step = next(m * power for m in (1, 2, 2.5, 5, 10) if m * power >= raw - 1e-9 and not (whole and (m * power) % 1))
    return [step * i for i in range(math.ceil(top / step - 1e-9) + 1)]


def _labels(n: int, most: int) -> set[int]:
    """Номера столбиков с подписью под осью: последний всегда, остальные через равный шаг от него."""
    step = max(1, math.ceil(n / most))
    return set(range(n - 1, -1, -step))


def columns(bars: list[Bar], label: str, axis=str, whole: bool = True, small: bool = False,
            legend: tuple[str, ...] = (), few: str = "", now: str = "", value=None) -> str:
    """Столбчатый график. `label` — что на нём (для программ чтения с экрана), `axis` — число → подпись оси, `legend` —
    названия частей столбика, `few` и `now` — подписи легенды для скрытых значений и незаконченного периода, `value` —
    число → подпись над самым высоким и последним столбиком."""
    n, high = len(bars), SMALL if small else HEIGHT
    bare = not any(b.total for b in bars)  # показать нечего, кроме нулей и «скрыто»: поле ниже и без шкалы
    if bare:
        high = SMALL
    scale = ticks(max((b.total for b in bars), default=0), whole)
    room = high - (0 if small else HEAD_PX)
    slot = 100 / max(1, n)
    width = slot * (.72 if n > 1 else .3)

    def px(v: float) -> float:
        return room * v / scale[-1]

    out, caps = [], []
    if not (small or bare):
        out += [f'<line x1="0" x2="100%" y1="{high - px(t):.1f}" y2="{high - px(t):.1f}" class="grid"/>' for t in scale[1:]]
    out.append(f'<line x1="0" x2="100%" y1="{high - .5:g}" y2="{high - .5:g}" class="base"/>')
    named = _capped(bars) if not small and value is not None else set()
    for i, b in enumerate(bars):
        x = i * slot + (slot - width) / 2
        box = f'x="{x:.3f}%" width="{width:.3f}%"'
        if b.parts is None:
            out.append(f'<rect {box} y="{high - FEW_PX}" height="{FEW_PX - 1}" fill="url(#few)" class="few"/>')
        elif not b.total:
            out.append(f'<rect {box} y="{high - 3}" height="3" class="zero"/>')
        else:
            y = float(high)
            shown = [(k, v) for k, v in enumerate(b.parts) if v > 0]
            for j, (k, v) in enumerate(shown):
                h = max(2.0, px(v))
                last = j == len(shown) - 1
                # 2px воздуха между частями; у нижней части скруглённый низ уходит за край поля, у основания она прямая
                low = y + (4 if j == 0 else -2)
                y -= h
                out.append(f'<rect {box} y="{y:.1f}" height="{max(1.0, low - y):.1f}"{RX if last else ""} '
                           f'class="s{k}{" now" if b.now else ""}"/>')
            if i in named:
                caps.append(f'<text x="{x + width / 2:.3f}%" y="{y - 5:.1f}" class="cap{_edge(i, n)}">{escape(value(b.total))}</text>')
        out.append(f'<rect x="{i * slot:.3f}%" width="{slot:.3f}%" y="0" height="{high}" class="hit" '
                   f'data-t="{escape(b.name)}" data-v="{escape(b.text)}"/>')
    plot = (f'<svg class="plot" width="100%" height="{high}" aria-hidden="true">'
            f'{HATCH}<svg width="100%" height="{high}">{"".join(out)}</svg>{"".join(caps)}</svg>')
    wide, thin = ({0, n - 1}, {0, n - 1}) if small else (_labels(n, 8), _labels(n, 4))
    under = "".join(
        f'<text x="{(i + .5) * slot:.3f}%" y="14" class="tick{_edge(i, n)}{"" if i in thin else " far"}">{escape(b.short)}</text>'
        for i, b in enumerate(bars) if i in wide | thin)
    under = f'<svg class="under" width="100%" height="20" aria-hidden="true">{under}</svg>'
    side = "" if small else (f'<svg class="side" width="100%" height="{high}" aria-hidden="true">' + "".join(
        f'<text x="100%" y="{high - px(t) + (4 if t else 0):.1f}" class="tick end">{escape(axis(t))}</text>' for t in ([] if bare else scale))
        + "</svg>")
    keys = [f'<li><svg class="key" aria-hidden="true"><rect width="12" height="12" rx="3" class="s{k}"/></svg>{escape(name)}</li>'
            for k, name in enumerate(legend)]
    if now and any(b.now and b.total for b in bars):
        keys.append(f'<li><svg class="key" aria-hidden="true"><rect width="12" height="12" rx="3" class="s0 now"/></svg>{escape(now)}</li>')
    if few and any(b.parts is None for b in bars):
        keys.append(f'<li><svg class="key" aria-hidden="true"><rect x=".5" y=".5" width="11" height="11" fill="url(#few)" class="few"/></svg>{escape(few)}</li>')
    return (f'<div class="chart{" small-chart" if small else ""}" tabindex="0" role="group" aria-label="{escape(label)}">'
            f'<div class="field">{side}{plot}{under}</div>'
            + (f'<ul class="keys">{"".join(keys)}</ul>' if keys else "")
            + '<div class="tip-box" role="status" hidden></div></div>')


# штриховка «скрыто» — одна на страницу не нужна: узор в каждом графике свой, но одинаковый, и id повторяется без вреда
HATCH = ('<defs><pattern id="few" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">'
         '<line x1="0" y1="0" x2="0" y2="5" class="hatch"/></pattern></defs>')


def _edge(i: int, n: int) -> str:
    """Крайние подписи на густом графике прижаты внутрь поля, чтобы не обрезались."""
    if n < 10:
        return ""
    return " start" if i == 0 else " end" if i == n - 1 else ""


def _capped(bars: list[Bar]) -> set[int]:
    """Какие столбики подписаны числом: самый высокий и последний, если они не рядом."""
    seen = [i for i, b in enumerate(bars) if b.total]
    if not seen:
        return set()
    best, last = max(seen, key=lambda i: (bars[i].total, i)), seen[-1]
    return {best, last} if abs(best - last) / len(bars) > .15 else {best}


def with_table(chart: str, title: str, head: tuple[str, ...], rows: list[list[str]]) -> str:
    """График и под ним — раскрываемая таблица с теми же данными."""
    return (chart + f'<details class="data"><summary>{escape(title)}</summary>'
            + ui.table(head, rows, stack="", cls="pairs data-table") + "</details>")


def parts(items: list[tuple[str, int, str]], label: str) -> str:
    """Целое, разделённое на части: полоса и список с числами. `items` — (название уже в HTML, число, класс цвета)."""
    total = sum(n for _, n, _ in items)
    x, rects = 0.0, []
    for _, n, cls in items:
        if n:
            w = 100 * n / total
            rects.append(f'<rect x="{x:.3f}%" width="{w:.3f}%" height="12" class="{cls}"/>')
            x += w
    bar = f'<svg class="parts" width="100%" height="12" role="img" aria-label="{escape(label)}">{"".join(rects)}</svg>'
    rows = "".join(f'<li><svg class="key" aria-hidden="true"><rect width="12" height="12" rx="3" class="{cls}"/></svg>'
                   f'<span class="flex-fill">{name}</span><b>{n}</b></li>' for name, n, cls in items)
    return bar + f'<ul class="parts-list">{rows}</ul>'
