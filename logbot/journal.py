"""Журнал действий администраторов и шагов передачи (LOG-38): только дописывание, цепочка хешей.

Таблица `control.admin_journal` (`n`, `at`, `actor`, `action`, `obj`, `prev`, `hash`). Триггеры SQLite запрещают
`UPDATE` и `DELETE` любому коду vetka, включая владельца через админку. Каждая запись несёт хеш предыдущей:
`hash = sha256(prev + "\\n" + json([n, at, actor, action, obj]))`, у первой `prev` — 64 нуля. `verify()` пересчитывает
цепочку и называет первую битую запись.

Персональных данных в журнале нет, поэтому стирание человека его не трогает. `append` принимает только:
- `actor` — `admin:<номер>` (номер строки `control.admins`, не Telegram id) или `vetka`;
- `action` — из белого списка `ACTIONS`;
- `obj` — пусто или `<слово>` / `<слово>:<число>` (`admin:3`, `case:12`, `section:people`), не длиннее 40 знаков;
  LOG-45, только у `extend`, `unlimited_on`, `unlimited_off` — `<слово человека>:<было>><стало>` (`кедр:20>30`,
  `кедр:off>on`): слово-псевдоним из заявки или просьбы продлить (`ACCESS_OBJ`).
  LOG-50, только у `promo_create`, `promo_edit`, `promo_off`, `promo_on`, `promo_revoke` — `promo:<код>`
  (`PROMO_OBJ`, код после `promo.norm`, кириллица допустима); заметка «кому выдан» и uid в журнал не идут.
  LOG-74, только у действий генератора ссылок `LINK_ACTIONS` — `link:<код ссылки>` или `source:<номер источника>`
  (`LINK_OBJ`). Названия — текст админа, поэтому в цепочку идут не они, а запись `link_changes` («было → стало») с тем
  же номером, в той же транзакции (`append(change=…)`). Сама правка ссылки — `apply`, тоже в этой транзакции: правка
  без записи журнала или запись без правки не остаются.
  LOG-78, действия страницы «Все траты» (`MONEY_ACTIONS`) — `cost:<номер строки>` или `bill:<ГГГГММ>`; суммы и названия —
  тем же порядком, в `link_changes`.
Всё прочее — `ValueError`: uid, почту или имя туда не передать.

Слово человека (LOG-45) — случайный псевдоним, из id не выводится; ника, имени и uid в журнале по-прежнему нет. Журнал
не стирается: после стирания человека слово в базе ни с кем не связано, но может позже достаться другому человеку —
читать такие строки вместе со временем.

Границы: триггеры и цепочка защищают от кода vetka и от правки отдельной записи. Владелец файла `control.db` может
удалить триггеры или отрезать хвост: правка середины видна по цепочке, отрезанный хвост — только по сравнению с
головой, которую бот раз в сутки пишет в журнал процесса (`journal: head N <hash12>`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from typing import Callable

from .db import _Tx
from .loops import LoopSpec

log = logging.getLogger(__name__)

GENESIS = "0" * 64
ACTIONS = frozenset({
    "login", "login_denied", "logout", "view", "invite", "uninvite", "approve", "decline", "extend", "settings",
    "stop_on", "stop_off", "broadcast", "feedback_send", "feedback_remove", "admin_add", "admin_remove",
    "admin_email", "journal_verify",
    "unlimited_on", "unlimited_off",  # LOG-45: «Безлимит» человека; «Добавить разговоров» — `extend`
    "first_on", "first_off",  # SPEC п. 60: сообщения первой всем
    "asr_local_on", "asr_local_off",  # LOG-677: кто расшифровывает голос
    "mail_test", "mail_test_failed",  # LOG-62: пробное письмо себе
    "extra_removed",  # LOG-45: «Убрать добавленные разговоры»
    "promo_create", "promo_edit", "promo_off", "promo_on", "promo_revoke",  # LOG-50: промокоды
    "link_source_create", "link_source_rename", "link_create", "link_rename", "link_move", "link_note",  # LOG-74
    "money_add", "money_rename", "money_sum", "money_month", "money_clear", "money_remove", "money_bill", "money_unbill",  # LOG-78
    # системные шаги передачи (актор `vetka`, объект — номер дела)
    "heirs_due", "heirs_back", "heirs_fired", "heirs_need_switch", "mail_failed", "heirs_revoked",
    "heirs_revoke_failed"})
ACTOR = re.compile(r"vetka|admin:\d{1,9}")
OBJ = re.compile(r"[a-z_]{1,30}(:\d{1,9})?")
_USD = r"\d{1,7}(\.\d{1,2})?"
ACCESS_OBJ = re.compile(rf"[а-яa-z]{{1,14}}\d{{0,3}}:({_USD}>{_USD}|off>on|on>off)")  # LOG-45: слово:было>стало
ACCESS_ACTIONS = frozenset({"extend", "unlimited_on", "unlimited_off", "extra_removed"})
PROMO_OBJ = re.compile(r"promo:[a-z0-9а-я]{3,12}")  # LOG-50: промокод, без заметки и uid
PROMO_ACTIONS = frozenset({"promo_create", "promo_edit", "promo_off", "promo_on", "promo_revoke"})
LINK_OBJ = re.compile(r"link:[a-z0-9]{4,8}|source:\d{1,9}")  # LOG-74: код ссылки или номер источника
LINK_ACTIONS = frozenset({"link_source_create", "link_source_rename", "link_create", "link_rename", "link_move",
                          "link_note"})
MONEY_ACTIONS = frozenset({"money_add", "money_rename", "money_sum", "money_month", "money_clear", "money_remove",
                           "money_bill", "money_unbill"})  # LOG-78: объект `cost:<номер строки>` или `bill:<ГГГГММ>`
CHANGE_ACTIONS = LINK_ACTIONS | MONEY_ACTIONS  # у них есть «было → стало»
CHANGE_MAX = 400  # знаков в «было» и «стало» записи `link_changes`
OBJ_MAX = 40
HEAD_EVERY = 86400.0  # с: голова цепочки — в журнал процесса раз в сутки


def _hash(prev: str, n: int, at: float, actor: str, action: str, obj: str) -> str:
    body = json.dumps([n, at, actor, action, obj], separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256((prev + "\n" + body).encode()).hexdigest()


class Journal:
    def __init__(self, conn, clock: Callable[[], float] = time.time):
        self.conn = conn
        self.clock = clock

    def append(self, actor: str, action: str, obj: str = "", change: tuple[str, str] | None = None,
               apply: Callable | None = None) -> int:
        """Новая запись → её номер. Значения вне белых списков — `ValueError` до записи. LOG-74: `change` — «было →
        стало» (только у `CHANGE_ACTIONS`) в `link_changes`; `apply(conn)` — правка данных в той же транзакции до записи."""
        if not isinstance(actor, str) or not ACTOR.fullmatch(actor):
            raise ValueError("journal: bad actor")
        if action not in ACTIONS:
            raise ValueError("journal: bad action")
        if not isinstance(obj, str) or len(obj) > OBJ_MAX or (obj and not OBJ.fullmatch(obj) and not (
                action in ACCESS_ACTIONS and ACCESS_OBJ.fullmatch(obj)) and not (
                action in PROMO_ACTIONS and PROMO_OBJ.fullmatch(obj)) and not (
                action in LINK_ACTIONS and LINK_OBJ.fullmatch(obj))):
            raise ValueError("journal: bad obj")
        if change is not None and (action not in CHANGE_ACTIONS or len(change) != 2 or not all(
                isinstance(x, str) and len(x) <= CHANGE_MAX for x in change)):
            raise ValueError("journal: bad change")
        with _Tx(self.conn):
            if apply is not None:
                apply(self.conn)
            last = self.conn.execute("SELECT n, hash FROM admin_journal ORDER BY n DESC LIMIT 1").fetchone()
            n, prev = (last[0] + 1, last[1]) if last else (1, GENESIS)
            at = round(float(self.clock()), 3)
            self.conn.execute("INSERT INTO admin_journal(n, at, actor, action, obj, prev, hash) "
                              "VALUES(?, ?, ?, ?, ?, ?, ?)",
                              (n, at, actor, action, obj, prev, _hash(prev, n, at, actor, action, obj)))
            if change is not None:
                self.conn.execute("INSERT INTO link_changes(journal_n, before, after) VALUES(?, ?, ?)", (n, *change))
        return n

    def changes(self, numbers: list[int]) -> dict[int, tuple[str, str]]:
        """LOG-74: «было → стало» записей журнала с этими номерами."""
        out: dict[int, tuple[str, str]] = {}
        for i in range(0, len(numbers), 500):
            part = numbers[i:i + 500]
            for n, before, after in self.conn.execute(
                    f"SELECT journal_n, before, after FROM link_changes WHERE journal_n IN ({','.join('?' * len(part))})",
                    part):
                out[n] = (before, after)
        return out

    def rows(self, limit: int = 200) -> list[dict]:
        """Последние записи, новые сверху."""
        cur = self.conn.execute("SELECT n, at, actor, action, obj, hash FROM admin_journal ORDER BY n DESC LIMIT ?",
                                (limit,))
        return [dict(zip(("n", "at", "actor", "action", "obj", "hash"), r)) for r in cur]

    def page(self, kind: str = "acts", actor: str = "", since: float | None = None, until: float | None = None,
             limit: int = 50, offset: int = 0) -> tuple[int, list[dict]]:
        """LOG-63, только чтение: (сколько записей подходит, нужная страница, новые сверху). `kind` — `acts` (всё, кроме
        просмотров разделов), `views` (только просмотры) или `all`; `since` включительно, `until` — нет."""
        where, args = {"acts": ["action != 'view'"], "views": ["action = 'view'"]}.get(kind, []), []
        for cond, value in (("actor = ?", actor or None), ("at >= ?", since), ("at < ?", until)):
            if value is not None:
                where.append(cond)
                args.append(value)
        sql = " FROM admin_journal" + (" WHERE " + " AND ".join(where) if where else "")
        total = int(self.conn.execute("SELECT count(*)" + sql, args).fetchone()[0])
        cur = self.conn.execute("SELECT n, at, actor, action, obj, hash" + sql + " ORDER BY n DESC LIMIT ? OFFSET ?",
                                (*args, limit, offset))
        return total, [dict(zip(("n", "at", "actor", "action", "obj", "hash"), r)) for r in cur]

    def head(self) -> tuple[int, str]:
        row = self.conn.execute("SELECT n, hash FROM admin_journal ORDER BY n DESC LIMIT 1").fetchone()
        return (row[0], row[1]) if row else (0, GENESIS)

    def verify(self) -> tuple[bool, int | None, int, str]:
        """Пересчёт цепочки → (цела ли, номер первой битой записи или None, номер головы, хеш головы)."""
        prev, expect = GENESIS, 1
        for n, at, actor, action, obj, p, h in self.conn.execute(
                "SELECT n, at, actor, action, obj, prev, hash FROM admin_journal ORDER BY n"):
            if n != expect or p != prev or h != _hash(prev, n, at, actor, action, obj):
                head = self.head()
                return False, n, head[0], head[1]
            prev, expect = h, n + 1
        head = self.head()
        return True, None, head[0], head[1]

    async def log_head(self) -> None:
        n, h = self.head()
        log.info("journal: head %s %s", n, h[:12])

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("journal", self.log_head, HEAD_EVERY, first_delay=60.0, label="journal head")
