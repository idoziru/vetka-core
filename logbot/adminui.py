"""Вид веб-админки (LOG-59): статика набора Tabler и маленькие кирпичи его разметки. Логики и текстов здесь нет.

Набор — `@tabler/core` 1.8.1 (MIT), файлы `dist/` без правок лежат в `static/admin/` рядом с лицензией. Почему он, а не
Pico CSS: в нём уже есть боковое меню с группами, выдвижное меню с ловушкой фокуса, таблицы, которые на телефоне
становятся карточками по `data-label`, плашки и тёмная схема — с Pico всё это пришлось бы писать самим. Сборщик не нужен.
`admin.css` — цвета и шрифт vetka в переменных набора и несколько правил, которых в нём нет.

Статика отдаётся с домена админки по белому списку имён (`ASSETS`), читается один раз при старте. В адресе — отпечаток
содержимого (`url`), поэтому кэш на год безопасен. Доступна без входа: стили нужны странице входа, названий разделов в
этих файлах нет. CSP прежний: стили и скрипты подключаются с nonce, атрибутов `style` в разметке нет (доли — `<progress>`).
"""

from __future__ import annotations

import hashlib
import importlib.resources
from html import escape
from typing import Iterable

from aiohttp import web

_TYPES = {"css": "text/css", "js": "text/javascript", "svg": "image/svg+xml", "woff2": "font/woff2"}
_FILES = {"tabler.min.css": "admin", "tabler.min.js": "admin", "admin.css": "admin", "icons.svg": "admin",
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


def grid(items: list[tuple[str, str]]) -> str:
    """Подпись над значением, сколько колонок влезет."""
    return '<div class="datagrid">' + "".join(
        f'<div class="datagrid-item"><div class="datagrid-title">{escape(k)}</div>'
        f'<div class="datagrid-content">{v}</div></div>' for k, v in items) + "</div>"


def columns(cells: list[str], cls: str = "col-lg-6") -> str:
    """Поля формы в ряд на широком экране: форма занимает карточку целиком, а не левую половину."""
    return '<div class="row">' + "".join(f'<div class="{cls}">{c}</div>' for c in cells if c) + "</div>"


def row(cells: list[str], cls: str = "col-md-6") -> str:
    """Карточки в ряд; на телефоне — одна под другой."""
    return '<div class="row row-cards mb-3">' + "".join(f'<div class="{cls}">{c}</div>' for c in cells) + "</div>"
