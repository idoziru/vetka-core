"""Вид веб-админки (LOG-59): статика набора Tabler и маленькие кирпичи его разметки. Логики и текстов здесь нет.

Набор — `@tabler/core` 1.8.1 (MIT), файлы `dist/` без правок лежат в `static/admin/` рядом с лицензией. Почему он, а не
Pico CSS: в нём уже есть боковое меню с группами, выдвижное меню с ловушкой фокуса, таблицы, которые на телефоне
становятся карточками по `data-label`, плашки и тёмная схема — с Pico всё это пришлось бы писать самим. Сборщик не нужен.
`admin.css` — цвета и шрифт vetka в переменных набора и несколько правил, которых в нём нет.

Статика отдаётся с домена админки по белому списку имён (`ASSETS`), читается один раз при старте. В адресе — отпечаток
содержимого (`url`), поэтому кэш на год безопасен. Доступна без входа: стили нужны странице входа, названий разделов в
этих файлах нет. CSP прежний: стили и скрипты подключаются с nonce, атрибутов `style` в разметке нет (доли — `<progress>`).

LOG-63: списки рассчитаны на сотни строк (`listing`, `chips`, `find`, `pager`): состояние списка — в адресе. Графики —
`charts.py`, их подсказки — `static/admin/admin.js`.
"""

from __future__ import annotations

import hashlib
import importlib.resources
import math
from html import escape
from typing import Callable, Iterable
from urllib.parse import urlencode

from aiohttp import web

_TYPES = {"css": "text/css", "js": "text/javascript", "svg": "image/svg+xml", "woff2": "font/woff2"}
_FILES = {"tabler.min.css": "admin", "tabler.min.js": "admin", "admin.css": "admin", "admin.js": "admin", "icons.svg": "admin",
          "logo.svg": "admin", "golos-text-cyrillic-wght-normal.woff2": "fonts",
          "golos-text-latin-wght-normal.woff2": "fonts"}
_ROOT = importlib.resources.files("logbot").joinpath("static")
ASSETS: dict[str, bytes] = {name: _ROOT.joinpath(folder, name).read_bytes() for name, folder in _FILES.items()}
_STAMP = {name: hashlib.sha256(body).hexdigest()[:12] for name, body in ASSETS.items()}
PREFIX = "/static/"
ASSET_CACHE = "public, max-age=31536000, immutable"


def url(name: str) -> str:
    return f"{PREFIX}{name}?v={_STAMP[name]}"


async def asset(request: web.Request) -> web.Response:
    """`GET /static/<имя>` — только имена из `ASSETS`; файловая система в запросе не участвует."""
    name = request.match_info["name"]
    body = ASSETS.get(name)
    if body is None:
        raise web.HTTPNotFound()
    kind = name.rsplit(".", 1)[1]
    resp = web.Response(body=body, content_type=_TYPES[kind], charset=None if kind == "woff2" else "utf-8",
                        headers={"Cache-Control": ASSET_CACHE})
    if kind != "woff2":
        resp.enable_compression()
    return resp


# --- кирпичи: `*_html` и тело приходят уже экранированными, остальное экранируется здесь ------------------------------
def icon(name: str) -> str:
    return f'<svg class="icon" aria-hidden="true"><use href="{url("icons.svg")}#{name}"></use></svg>'


def alert(body: str, kind: str = "info") -> str:
    return f'<div class="alert alert-{kind} prose" role="{"alert" if kind == "danger" else "status"}">{body}</div>'


def card(body: str, title: str = "", side: str = "", status: str = "", flush: bool = False, cls: str = "") -> str:
    """Карточка; `side` — справа в шапке, `status` — цветная кромка, `flush` — тело без полей (таблица)."""
    head = (f'<div class="card-header"><h2 class="card-title">{escape(title)}</h2>'
            + (f'<div class="ms-auto ps-3 text-end">{side}</div>' if side else "") + "</div>") if title else ""
    edge = f'<div class="card-status-start bg-{status}"></div>' if status else ""
    inner = body if flush else f'<div class="card-body">{body}</div>'
    return f'<section class="card mb-3{" " + cls if cls else ""}">{edge}{head}{inner}</section>'


def badge(text: str, kind: str = "secondary") -> str:
    return f'<span class="badge bg-{kind}-lt text-wrap text-start">{escape(text)}</span>'


def empty(text: str) -> str:
    return f'<div class="empty py-4"><p class="empty-subtitle text-secondary mb-0">{text}</p></div>'


def sub(text: str) -> str:
    """Вторая строка ячейки: мелкое пояснение под главным."""
    return f'<div class="text-secondary small fw-normal">{escape(text)}</div>'


def hint(text: str) -> str:
    return f'<p class="text-secondary small measure mb-3">{text}</p>'


def meter(value: float, top: float, label: str, out: bool = False) -> str:
    """Доля полоской: `<progress>` набора — ширина без атрибута `style`, который запрещает CSP."""
    return (f'<progress class="progress{" is-out" if out else ""}" value="{min(value, top):g}" max="{top or 1:g}" '
            f'aria-label="{escape(label)}"></progress>')


def field(label: str, control: str, note: str = "") -> str:
    """Подпись над полем; `control` — поле целиком, подпись оборачивает его, поэтому `id` не нужен."""
    return (f'<label class="d-block mb-3"><span class="form-label">{escape(label.strip().rstrip(":"))}</span>{control}'
            + (f'<span class="form-hint d-block mt-1">{escape(note)}</span>' if note else "") + "</label>")


def check(kind: str, name: str, value: str, label: str, on: bool = False) -> str:
    return (f'<label class="form-check py-2 mb-0"><input class="form-check-input" type="{kind}" name="{name}" '
            f'value="{value}"{" checked" if on else ""}><span class="form-check-label">{escape(label.strip().rstrip(":"))}'
            "</span></label>")


def table(head: Iterable[str], rows: list[list[str]], stack: str = "md", cls: str = "") -> str:
    """Ячейки `rows` уже экранированы. `stack` — ширина, ниже которой строки становятся карточками с подписями из
    `data-label`; пусто — таблица остаётся таблицей (две-три короткие колонки). Столбец без заголовка — кнопки строки."""
    labels = [escape(h) for h in head]
    th = "".join(f"<th>{h}</th>" if h else '<th class="w-1"></th>' for h in labels)

    def td(i: int, c: str) -> str:
        if not any(labels):
            return f"<td>{c}</td>"
        return f'<td data-label="{labels[i]}">{c}</td>' if labels[i] else f'<td class="act">{c}</td>'

    body = "".join("<tr>" + "".join(td(i, c) for i, c in enumerate(r)) + "</tr>" for r in rows)
    mobile = f" table-mobile-{stack}" if stack else ""
    return (f'<div class="table-responsive"><table class="table table-vcenter card-table num{mobile}'
            f'{" " + cls if cls else ""}">' + (f"<thead><tr>{th}</tr></thead>" if any(labels) else "")
            + f"<tbody>{body}</tbody></table></div>")


def grid(items: Iterable[tuple[str, ...]]) -> str:
    """Подпись над значением, сколько колонок влезет; третьим в паре может идти готовая подсказка «?»."""
    return '<div class="datagrid">' + "".join(
        f'<div class="datagrid-item"><div class="datagrid-title">{escape(k)}{"".join(tip)}</div>'
        f'<div class="datagrid-content">{v}</div></div>' for k, v, *tip in items) + "</div>"


def columns(cells: list[str], cls: str = "col-lg-6") -> str:
    """Поля формы в ряд на широком экране: форма занимает карточку целиком, а не левую половину."""
    return '<div class="row">' + "".join(f'<div class="{cls}">{c}</div>' for c in cells if c) + "</div>"


def row(cells: list[str], cls: str = "col-md-6") -> str:
    """Карточки в ряд; на телефоне — одна под другой."""
    return '<div class="row row-cards mb-3">' + "".join(f'<div class="{cls}">{c}</div>' for c in cells) + "</div>"


# --- LOG-63: списки на сотни строк, сводка, фильтры, страницы -------------------------------------------------------------
def link(path: str, **params) -> str:
    """Адрес с параметрами состояния; пустые и None в адрес не идут."""
    kept = {k: str(v) for k, v in params.items() if v not in (None, "")}
    return path + ("?" + urlencode(kept) if kept else "")


def tip(text: str, label: str) -> str:
    """«?» рядом с названием: пояснение раскрывается по нажатию; `label` — что это за кнопка."""
    return (f'<details class="tip"><summary aria-label="{escape(label)}">?</summary>'
            f'<div class="tip-text">{escape(text)}</div></details>')


def stats(items: Iterable[tuple], cls: str = "") -> str:
    """Плашка главных чисел: (подпись, значение, пояснение, адрес, подсказка «?» уже в HTML). Значение — текст, последние
    три можно опустить. Подсказка — кнопка, внутри ссылки ей нельзя: тогда ссылка — само число, растянутое на плитку."""
    out = ""
    for label, value, *rest in items:
        note, href, tip_html = (*rest, "", "", "")[:3]
        short = str(value)[:1].isdigit() and len(str(value)) < 10 or str(value)[:1] == "$"  # «3,4–3,7 из 15» — мельче, в строку
        kind = "stat-value" + ("" if short else " is-word")
        number = f'<b class="{kind}">{escape(str(value))}</b>'
        if href and tip_html:
            number = f'<a class="{kind}" href="{escape(href)}" aria-label="{escape(f"{label}: {value}")}">{escape(str(value))}</a>'
        body = (f'<span class="stat-label">{escape(label)}{tip_html}</span>{number}'
                + (f'<span class="stat-note">{escape(note)}</span>' if note else ""))
        out += f'<a class="stat" href="{escape(href)}">{body}</a>' if href and not tip_html else f'<div class="stat">{body}</div>'
    return f'<div class="stats card mb-3{" " + cls if cls else ""}">{out}</div>'


def chips(items: Iterable[tuple[str, int | None, str, bool]], label: str) -> str:
    """Переключатели над списком: (подпись, счётчик или None, адрес, выбран)."""
    return f'<nav class="chips" aria-label="{escape(label)}">' + "".join(
        f'<a class="chip{" on" if on else ""}{" none" if n == 0 and not on else ""}" href="{escape(href)}"'
        f'{" aria-current=" + chr(34) + "true" + chr(34) if on else ""}>{escape(text)}'
        + (f' <span class="chip-n">{n}</span>' if n is not None else "") + "</a>" for text, n, href, on in items) + "</nav>"


def find(action: str, value: str, placeholder: str, button: str, clear: str, hidden: dict[str, str], lead: str = "",
         narrowed: bool = False) -> str:
    """Поиск — форма GET: запрос остаётся в адресе. `hidden` — остальное состояние списка. LOG-74: `lead` — поля перед
    строкой поиска (выбор источника), `narrowed` — список сужен ими: «Сбросить» видна и без запроса и сбрасывает всё."""
    keep = "".join(f'<input type="hidden" name="{k}" value="{escape(str(v))}">' for k, v in hidden.items() if v)
    reset = (f'<a class="btn btn-outline-secondary" href="{escape(link(action, **hidden))}">{escape(clear)}</a>'
             if value or narrowed else "")
    return (f'<form class="find{" find-lead" if lead else ""}" method="get" action="{action}" role="search">{keep}{lead}'
            f'<input type="search" class="form-control" '
            f'name="q" value="{escape(value)}" placeholder="{escape(placeholder)}" aria-label="{escape(placeholder)}" maxlength="64" '
            f'autocapitalize="none" autocorrect="off" spellcheck="false"><button type="submit" class="btn btn-outline-primary">'
            f'{escape(button)}</button>{reset}</form>')


def pager(page: int, size: int, total: int, href: Callable[[int], str], words: dict[str, str]) -> str:
    """«1–50 из 120», «Назад», «Дальше». Всё влезло на одну страницу — пусто. `words` — `range`, `prev`, `next`, `label`."""
    pages = max(1, math.ceil(total / size))
    if pages == 1:
        return ""

    def step(to: int, text: str) -> str:
        return (f'<a class="btn btn-outline-secondary" href="{escape(href(to))}">{escape(text)}</a>' if 1 <= to <= pages
                else f'<span class="btn btn-outline-secondary disabled" aria-disabled="true">{escape(text)}</span>')

    shown = words["range"].format(a=(page - 1) * size + 1, b=min(total, page * size), n=total)
    return (f'<nav class="pager" aria-label="{escape(words["label"])}"><span class="text-secondary">{escape(shown)}</span>'
            f'<span class="d-flex gap-2">{step(page - 1, words["prev"])}{step(page + 1, words["next"])}</span></nav>')


def page_of(raw: str, size: int, total: int) -> int:
    """Номер страницы из адреса; мусор и выход за край — ближайшая существующая."""
    n = int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 7 else 1
    return min(max(1, n), max(1, math.ceil(total / size)))


def listing(cols: list[tuple], rows: list[tuple[str, list[str]]], cls: str, legend: bool = True) -> str:
    """Плотный список: липкая шапка, строка 44px, на телефоне — две-три строки текста (раскладка — в `admin.css` по
    `cls`). `cols` — (подпись, класс ячейки, адрес сортировки, порядок `asc`/`desc`/пусто, подсказки «?»); `rows` — (адрес
    строки или пусто, ячейки уже в HTML). Подсказки столбца — пары (название, кнопка «?» в HTML): первая — к подписи,
    остальные — следом. На телефоне шапки нет, поэтому те же подсказки стоят строкой над списком; `legend=False` — без неё
    (такая же строка уже есть выше)."""
    th, terms = "", ""
    for label, kind, *rest in cols:
        href, order, tips = (*rest, "", "", ())[:3]
        aria = f' aria-sort="{"ascending" if order == "asc" else "descending"}"' if order else ""
        body = (f'<a href="{escape(href)}">{escape(label)}<span class="arrow" aria-hidden="true">'
                f'{ {"asc": "↑", "desc": "↓"}.get(order, "") }</span></a>' if href else escape(label))
        if tips:
            named = "".join(f"<span>{escape(name)}{button}</span>" for name, button in tips)
            body, terms = f'<span class="terms-in">{named}</span>', terms + named
        th += f'<th scope="col" class="{kind}"{aria}>{body}</th>'
    tr = "".join(
        (f'<tr data-href="{escape(href)}">' if href else "<tr>")
        + "".join(f'<td class="{c[1]}" data-label="{escape(c[0])}">{cell}</td>' for c, cell in zip(cols, cells)) + "</tr>"
        for href, cells in rows)
    return ((f'<div class="terms">{terms}</div>' if terms and legend else "")
            + f'<table class="table list num {cls}"><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table>')


def fold(title: str, body: str, cls: str = "", open_: bool = False) -> str:
    """Второстепенное — за раскрытием; `body` уже в HTML."""
    return f'<details class="fold{" " + cls if cls else ""}"{" open" if open_ else ""}><summary>{escape(title)}</summary>{body}</details>'
