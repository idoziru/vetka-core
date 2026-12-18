"""Генератор ссылок с метками источника (LOG-74): источник (сайт, канал, чат) и размещение (баннер, пост, кнопка).

Размещение — одна ссылка с коротким случайным кодом `CODE` (латиница и цифры без похожих 0/o, 1/l/i: `k7f3`). Ссылок две,
обе с одним кодом: в бота — `t.me/<бот>?start=l_<код>` (заявка, место `link`), на сайт — `https://vetka.day/?l=<код>`:
`landing/public/js/ref.js` дописывает `__l_<код>` к start-метке кнопки заявки, место кнопки остаётся (`apply_hero__l_k7f3`).
Код в ссылке не меняется никогда; название источника и размещения, заметка и источник размещения — меняются, и
Acquisition пересчитывается задним числом: события хранят только код (`metrics` prop `link`), названия — здесь.

Удалить нельзя ни источник, ни размещение: методов удаления нет, а триггеры `control.db` (`link_*_no_delete`,
`link_places_code_fixed`) отказывают и прямому SQL. Названия уникальны после `norm` (без регистра, лишних пробелов,
«ё» = «е»): два источника с одним названием нельзя, два размещения с одним названием в одном источнике — тоже.
Каждое создание, переименование, перенос и правка заметки — запись журнала админки (`journal.LINK_ACTIONS`, объект
`link:<код>` или `source:<номер>`) и «было → стало» в `link_changes`, в одной транзакции с самой правкой.

Кнопки сайтов. Засев (`seed`, один раз, метка `state.log74_links`) заводит источники-сайты из behavior
(`admin.json`, `LINK_SEED`: новый лендинг — бот `day`, прежний — бот `voice`) и в каждом — размещение на
каждую кнопку «Хочу в тест» (`button` — место из `apply_<место>`). Кнопки сайтов кода не несут: `resolve` находит
размещение по боту, в который пришёл человек (новый лендинг ведёт в @vetka_day_bot, прежний — в @vetka_voice_bot), и
месту кнопки. Пришёл на сайт по ссылке генератора (`?l=`) — побеждает её код.

Поиск (`matches`): по названию источника и размещения, заметке и коду, без регистра, и в другой раскладке клавиатуры
(«мс.ru» найдёт «vc.ru», «ифттук» — «banner»).
"""

from __future__ import annotations

import re
import secrets
import time
from typing import Callable

from . import bots

CODE_CHARS = "abcdefghjkmnpqrstuvwxyz23456789"
CODE_LEN = 4
CODE_TRIES = 30  # попыток на длину; все заняты — код длиннее на знак
CODE = re.compile(r"[a-z0-9]{4,8}")
PREFIX = "l_"  # `start=l_<код>` и часть `__l_<код>` в ссылке заявки
SITE = "https://vetka.day/"
SITE_PARAM = "l"
NONE = "none"  # значение `link` у заявки без ссылки генератора
NAME_MAX = 60
NOTE_MAX = 200
SEED_MARK = "log74_links"

_EN = "`qwertyuiop[]asdfghjkl;'zxcvbnm,./~QWERTYUIOP{}ASDFGHJKL:\"ZXCVBNM<>?"
_RU = "ёйцукенгшщзхъфывапролджэячсмитьбю.ЁЙЦУКЕНГШЩЗХЪФЫВАПРОЛДЖЭЯЧСМИТЬБЮ,"
TO_RU = str.maketrans(_EN, _RU)
TO_EN = str.maketrans(_RU, _EN)


def clean(text) -> str:
    """Название или заметка: только печатные знаки, пробелы схлопнуты."""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in str(text or "")).split())


def norm(name) -> str:
    """Сравнение названий: без регистра, лишних пробелов, «ё» = «е»."""
    return clean(name).casefold().replace("ё", "е")


def _letters(text: str, table: dict) -> str:
    """Другая раскладка только для букв: «мс.ru» → «vc.ru» (точку набрали уже в нужной раскладке)."""
    return "".join(ch.translate(table) if ch.isalpha() else ch for ch in text)


def layouts(query: str) -> set[str]:
    """Запрос как набран и в другой раскладке (русская ↔ английская) — целиком и только буквами, без регистра."""
    return {v for v in (norm(query), norm(query.translate(TO_RU)), norm(query.translate(TO_EN)),
                        norm(_letters(query, TO_RU)), norm(_letters(query, TO_EN))) if v}


def matches(query: str, *texts) -> bool:
    """Есть ли запрос (в любой из раскладок) хотя бы в одном тексте; пустой запрос подходит всему."""
    variants = layouts(query)
    if not variants:
        return True
    hay = [norm(t) for t in texts if t]
    return any(v in h for v in variants for h in hay)


def bot_link(code: str, bot: str | None = None) -> str:
    return f"https://{bots.link(bot)}?start={PREFIX}{code}"


def site_link(code: str) -> str:
    return f"{SITE}?{SITE_PARAM}={code}"


def new_code(taken: Callable[[str], bool], rand=secrets.choice) -> str:
    """Случайный код `CODE_LEN` знаков, которого ещё нет; не нашёлся за `CODE_TRIES` — на знак длиннее."""
    for size in range(CODE_LEN, 9):
        for _ in range(CODE_TRIES):
            code = "".join(rand(CODE_CHARS) for _ in range(size))
            if not taken(code):
                return code
    raise RuntimeError("links: no free code")


class Error(ValueError):
    """Отказ генератора; `args[0]` — ключ текста для админки: `empty`, `taken`, `same`, `missing`."""


class Links:
    """Источники и размещения в `control.db`; правки — через журнал админки (`journal.Journal`)."""

    def __init__(self, control, journal, clock: Callable[[], float] = time.time):
        self.conn = control.conn
        self.control = control
        self.journal = journal
        self.clock = clock

    # --- чтение ----------------------------------------------------------------------------------------------
    def sources(self) -> list[dict]:
        """Источники по алфавиту, с числом размещений."""
        rows = self.conn.execute("SELECT s.*, (SELECT count(*) FROM link_places p WHERE p.source_id=s.id) AS places "
                                 "FROM link_sources s").fetchall()
        return sorted((dict(r) for r in rows), key=lambda r: r["norm"])

    def source(self, source_id) -> dict | None:
        row = self.conn.execute("SELECT * FROM link_sources WHERE id=?", (source_id,)).fetchone() \
            if type(source_id) is int else None
        return dict(row) if row else None

    def places(self) -> list[dict]:
        """Все размещения, новые сверху, с названием источника."""
        return [dict(r) for r in self.conn.execute(
            "SELECT p.*, s.name AS source_name FROM link_places p JOIN link_sources s ON s.id=p.source_id "
            "ORDER BY p.created_at DESC, p.id DESC")]

    def place(self, place_id) -> dict | None:
        row = self.conn.execute(
            "SELECT p.*, s.name AS source_name FROM link_places p JOIN link_sources s ON s.id=p.source_id WHERE p.id=?",
            (place_id,)).fetchone() if type(place_id) is int else None
        return dict(row) if row else None

    def by_code(self, code: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM link_places WHERE code=?", (code,)).fetchone() if code else None
        return dict(row) if row else None

    def resolve(self, code: str | None, bot: str, button: str | None) -> str:
        """Код размещения для события заявки: код из ссылки, если такой есть; иначе размещение кнопки сайта, у которого
        кнопки ведут в бот `bot`; иначе `NONE`."""
        if code and CODE.fullmatch(code) and self.by_code(code) is not None:
            return code
        if button:
            row = self.conn.execute(
                "SELECT p.code FROM link_places p JOIN link_sources s ON s.id=p.source_id WHERE s.bot=? AND p.button=? "
                "ORDER BY p.id LIMIT 1", (bot, button)).fetchone()
            if row:
                return row["code"]
        return NONE

    # --- правки ----------------------------------------------------------------------------------------------
    @staticmethod
    def _actor(by: int | None) -> str:
        return "vetka" if by is None else f"admin:{by}"

    def _name(self, name) -> tuple[str, str]:
        name = clean(name)[:NAME_MAX]
        if not name:
            raise Error("empty")
        return name, norm(name)

    def create_source(self, name, by: int | None, bot: str | None = None) -> dict:
        """Новый источник → строка; такое название уже есть — `Error("taken")`."""
        name, key = self._name(name)
        if self.conn.execute("SELECT 1 FROM link_sources WHERE norm=?", (key,)).fetchone():
            raise Error("taken")
        sid = int(self.conn.execute("SELECT coalesce(max(id), 0) + 1 FROM link_sources").fetchone()[0])
        self._write(by, "link_source_create", f"source:{sid}", ("", name), lambda conn: conn.execute(
            "INSERT INTO link_sources(id, name, norm, bot, created_by, created_at) VALUES(?, ?, ?, ?, ?, ?)",
            (sid, name, key, bot, by, self.clock())))
        return self.source(sid)

    def _write(self, by, action: str, obj: str, change: tuple[str, str], apply) -> None:
        self.journal.append(self._actor(by), action, obj, change=change, apply=apply)

    def create_place(self, source_id: int, name, note, by: int | None, button: str | None = None) -> dict:
        """Новое размещение со случайным кодом → строка. Нет источника — `Error("missing")`; такое название в
        источнике уже есть — `Error("taken")`."""
        src = self.source(source_id)
        if src is None:
            raise Error("missing")
        name, key = self._name(name)
        if self.conn.execute("SELECT 1 FROM link_places WHERE source_id=? AND norm=?", (source_id, key)).fetchone():
            raise Error("taken")
        code = new_code(lambda c: self.by_code(c) is not None)
        note = clean(note)[:NOTE_MAX]

        def apply(conn):
            conn.execute("INSERT INTO link_places(source_id, name, norm, code, button, note, created_by, created_at) "
                         "VALUES(?, ?, ?, ?, ?, ?, ?, ?)", (source_id, name, key, code, button, note, by, self.clock()))

        self._write(by, "link_create", f"link:{code}", ("", f"{src['name']} / {name}"), apply)
        return self.place(self.by_code(code)["id"])

    def rename_source(self, source_id: int, name, by: int) -> dict:
        src = self.source(source_id)
        if src is None:
            raise Error("missing")
        name, key = self._name(name)
        if name == src["name"]:
            raise Error("same")
        if self.conn.execute("SELECT 1 FROM link_sources WHERE norm=? AND id != ?", (key, source_id)).fetchone():
            raise Error("taken")
        self._write(by, "link_source_rename", f"source:{source_id}", (src["name"], name), lambda conn: conn.execute(
            "UPDATE link_sources SET name=?, norm=? WHERE id=?", (name, key, source_id)))
        return self.source(source_id)

    def rename_place(self, place_id: int, name, by: int) -> dict:
        row = self.place(place_id)
        if row is None:
            raise Error("missing")
        name, key = self._name(name)
        if name == row["name"]:
            raise Error("same")
        if self.conn.execute("SELECT 1 FROM link_places WHERE source_id=? AND norm=? AND id != ?",
                             (row["source_id"], key, place_id)).fetchone():
            raise Error("taken")
        self._write(by, "link_rename", f"link:{row['code']}", (row["name"], name), lambda conn: conn.execute(
            "UPDATE link_places SET name=?, norm=? WHERE id=?", (name, key, place_id)))
        return self.place(place_id)

    def move_place(self, place_id: int, source_id: int, by: int) -> dict:
        """Перенести размещение в другой источник: в новом источнике такого названия быть не должно."""
        row, src = self.place(place_id), self.source(source_id)
        if row is None or src is None:
            raise Error("missing")
        if source_id == row["source_id"]:
            raise Error("same")
        if self.conn.execute("SELECT 1 FROM link_places WHERE source_id=? AND norm=?", (source_id, row["norm"])).fetchone():
            raise Error("taken")
        self._write(by, "link_move", f"link:{row['code']}", (row["source_name"], src["name"]), lambda conn: conn.execute(
            "UPDATE link_places SET source_id=? WHERE id=?", (source_id, place_id)))
        return self.place(place_id)

    def set_note(self, place_id: int, note, by: int) -> dict:
        row = self.place(place_id)
        if row is None:
            raise Error("missing")
        note = clean(note)[:NOTE_MAX]
        if note == row["note"]:
            raise Error("same")
        self._write(by, "link_note", f"link:{row['code']}", (row["note"], note), lambda conn: conn.execute(
            "UPDATE link_places SET note=? WHERE id=?", (note, place_id)))
        return self.place(place_id)

    def seed(self, plan: dict) -> int:
        """Разовый засев источников-сайтов и их кнопок (`LINK_SEED`); метка в `state` — повтор ничего не делает.
        Прерванный засев доделывается: источник с таким названием берётся как есть, кнопки, которых в нём нет, —
        добавляются. → сколько размещений заведено."""
        if self.control.get_state(SEED_MARK) is not None:
            return 0
        made = 0
        for name, bot in plan["sources"]:
            row = self.conn.execute("SELECT id FROM link_sources WHERE norm=?", (norm(name),)).fetchone()
            sid = row["id"] if row else self.create_source(name, None, bot)["id"]
            for button, label in plan["buttons"]:
                if not self.conn.execute("SELECT 1 FROM link_places WHERE source_id=? AND (button=? OR norm=?)",
                                         (sid, button, norm(label))).fetchone():
                    self.create_place(sid, label, "", None, button)
                    made += 1
        self.control.set_state(SEED_MARK, made)
        return made
