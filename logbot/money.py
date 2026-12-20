"""Страница «Все траты» админки (LOG-78, переименована из «Денег» в LOG-88): все траты vetka за месяц одной суммой и из чего она состоит.

Части месяца (`Money.view`):
- ИИ на людей — та же сумма, что в «ИИ и лимитах» (`control.guest_spend`), и то же правило «меньше трёх»;
- ИИ не на людей — `money_ai` видов `self` (самопроверка) и `service`. Пишет их `ai_sink(limits, вид)`, подвешенный к
  `usage.Recorder.on_provider`;
- сервер Google — `money_cloud`: суммы счёта по месяцам и сервисам, их приносит `CloudFeed`;
- строки админа — `money_items` и `money_sums`.

Строка админа: `month` — сумма каждый месяц, `year` — раз в год (в месяц 1/12), `once` — один раз. Сумма с отметкой
`only=0` действует с выбранного месяца, пока её не сменит следующая такая же; `only=1` заменяет один месяц, у годовой
строки это сумма месяца, без деления на 12. Валюта — доллар, евро или рубль, курс — сколько единиц валюты за 1 $.

Счета Anthropic и OpenAI (`money_bills`). Внесён счёт — в итог идёт он, а не расчёт этого поставщика. Разница стоит
отдельной строкой «поправка», поэтому строки всегда складываются в итог. Деление расчёта по поставщикам — `money_ai`
(модель вызова, `usage.provider_of`).

Скрытые суммы. Расчёт трат на людей скрыт — скрыто всё, из чего его можно получить вычитанием: ИИ не на людей, расчёт
по поставщикам, разница со счётом и итог месяца. Итог виден, только когда внесены оба счёта: тогда расчёта в нём нет.
Расчёт по поставщикам показан, если и на Claude, и на OpenAI тратили хотя бы трое; иначе при одном внесённом счёте
итог выдал бы чужую часть, и он скрыт.

Каждая правка — запись журнала админки с «было → стало» в одной транзакции (`journal.Journal.append`). Удалённая строка
помечается `removed_at`, из базы не стирается. Людям эти суммы не видны: их читает только админка.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Callable

from . import behavior, reports
from .db import _Tx
from .links import clean, norm
from .loops import LoopSpec

log = logging.getLogger(__name__)
_T = behavior.data("admin.json")["MONEY"]

PROVIDERS = ("anthropic", "openai")
CURRENCIES = {"USD": "$", "EUR": "€", "RUB": "₽"}
EVERY = ("month", "year", "once")
FIRST_MONTH = "2026-12"  # первый месяц vetka: с него действуют засеянные строки
NAME_MAX, NOTE_MAX = 60, 200
CENTS_MAX = 10 ** 11  # миллиард в валюте счёта: больше — опечатка
RATE_RANGE = (0.0001, 1_000_000.0)
BACK = 24  # за сколько прошлых месяцев можно дописать
SPLIT_MARK, SEED_MARK, FEED_KEY = "log78_split", "log78_items", "money_cloud"
FEED_EVERY = 6 * 3600.0  # с: запрос складывает суммы раз в сутки, чаще читать незачем
FEED_STALE = 3 * 86400.0  # с: столько нет свежих данных Google — страница предупреждает
MONTH = re.compile(r"20\d{2}-(0[1-9]|1[0-2])")


def ai_sink(limits, kind: str) -> Callable[[str, float], None]:
    """Куда писать трату на ИИ вида `kind` (`people` | `self` | `service`): (поставщик, $) → `money_ai` текущего месяца
    UTC. `people` не добавляет к итогу ничего: это деление уже посчитанного `guest_spend`."""
    return lambda provider, usd: limits.control.ai_add(limits.month(), kind, provider, usd)


def shift(month: str, by: int) -> str:
    n = int(month[:4]) * 12 + int(month[5:]) - 1 + by
    return f"{n // 12}-{n % 12 + 1:02d}"


def month_of(raw, last: str) -> str | None:
    """Месяц из формы: не позже `last` и не старше `BACK` месяцев; иначе None."""
    raw = str(raw or "")
    return raw if MONTH.fullmatch(raw) and shift(last, -BACK) <= raw <= last else None


def number(raw) -> float | None:
    """«1 250,50» → 1250.5; не число, отрицательное или бесконечное — None."""
    text = re.sub(r"[\s\u00a0\u202f]", "", str(raw or "")).replace(",", ".")
    return float(text) if re.fullmatch(r"\d{1,12}(\.\d{1,8})?", text) else None


def month_name(month: str, key: str = "MONTHS") -> str:
    """`2026-12` → «декабрь 2026», с ключом `MONTHS_OF` — «декабря 2026»."""
    return f"{reports._T[key][int(month[5:]) - 1]} {month[:4]}"


def plain(x: float, digits: int = 2) -> str:
    return f"{x:,.{digits}f}".replace(",", " ")


def usd(cents: int) -> str:
    return ("−" if cents < 0 else "") + "$" + plain(abs(cents) / 100)


def rate_text(rate: float) -> str:
    return f"{rate:.6g}" if rate < 1000 else plain(rate)


def original(amount: float, currency: str) -> str:
    """Сумма в валюте счёта: «€12.50»; незнакомая валюта — кодом после числа."""
    sign = CURRENCIES.get(currency)
    return ("−" if amount < 0 else "") + (f"{sign}{plain(abs(amount))}" if sign else f"{plain(abs(amount))} {currency}")


class Error(ValueError):
    """Отказ; `args[0]` — ключ текста `MONEY.ERR`."""


@dataclass
class Line:
    """Строка месяца. `cents` — сотые доли доллара; None — скрыто или данных ещё нет (`state`: `hidden` | `none`)."""
    key: str  # people | extra | bill:<поставщик> | fix | google | item:<номер>
    cents: int | None
    state: str = ""
    source: dict = field(default_factory=dict)


@dataclass
class View:
    month: str
    lines: list[Line]
    total: int | None  # None — скрыт, причина в `why`
    why: str = ""  # few | split
    ai: int | None = None  # весь ИИ, как он вошёл в итог
    check: dict[str, dict] = field(default_factory=dict)  # поставщик → calc, bill, diff, used
    unsplit: int = 0

    @property
    def google(self) -> Line:
        return next(x for x in self.lines if x.key == "google")

    @property
    def rest(self) -> int:
        return sum(x.cents or 0 for x in self.lines if x.key.startswith("item:"))


class Money:
    def __init__(self, control, journal, clock: Callable[[], float] = time.time):
        self.control, self.conn, self.journal, self.clock = control, control.conn, journal, clock

    def now(self) -> str:
        return datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m")

    # --- строки админа -------------------------------------------------------------------------------------------
    def items(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM money_items WHERE side='cost' AND removed_at IS NULL ORDER BY id")]

    def item(self, item_id) -> dict:
        row = self.conn.execute("SELECT * FROM money_items WHERE id=? AND removed_at IS NULL",
                                (item_id,)).fetchone() if type(item_id) is int else None
        if row is None:
            raise Error("missing")
        return dict(row)

    def value(self, item: dict, month: str) -> dict | None:
        """Сумма строки в месяце: правка этого месяца, иначе последняя «с такого-то месяца»; `usd` — в центах. Строка в
        этом месяце ещё не действует — None."""
        row = self.conn.execute("SELECT * FROM money_sums WHERE item_id=? AND (only=1 AND month=? OR only=0 AND month<=?) "
                                "ORDER BY only DESC, month DESC LIMIT 1", (item["id"], month, month)).fetchone()
        if row is None:
            return None
        part = 12 if item["every"] == "year" and not row["only"] else 1
        return {**dict(row), "part": part, "usd": round(row["cents"] / row["rate"] / part)}

    def _sum(self, cents, currency, rate) -> tuple[int, str, float]:
        if currency not in CURRENCIES:
            raise Error("currency")
        if type(cents) is not int or not 0 <= cents <= CENTS_MAX:
            raise Error("sum")
        if currency == "USD":
            rate = 1.0
        if rate is None or not RATE_RANGE[0] <= rate <= RATE_RANGE[1]:
            raise Error("rate")
        return cents, currency, float(rate)

    def _month(self, month) -> str:
        if month_of(month, self.now()) is None:
            raise Error("month")
        return month

    def _name(self, name, item_id: int = 0) -> tuple[str, str]:
        name = clean(name)[:NAME_MAX]
        if not name:
            raise Error("name")
        if self.conn.execute("SELECT 1 FROM money_items WHERE norm=? AND removed_at IS NULL AND id != ?",
                             (norm(name), item_id)).fetchone():
            raise Error("taken")
        return name, norm(name)

    @staticmethod
    def _words(row: dict) -> str:
        """«€25.00 по курсу 0.92»: сумма для журнала и страницы."""
        out = original(row["cents"] / 100, row["currency"])
        return out if row["currency"] == "USD" else _T["SUM_RATE"].format(sum=out, rate=rate_text(row["rate"]))

    def _about(self, name: str, every: str, month: str, row: dict | None, only: bool = False) -> str:
        if row is None:
            return _T["LOG_NONE"].format(name=name)
        key = "once" if every == "once" else "only" if only else every
        return _T["LOG_SUM"][key].format(name=name, sum=self._words(row), month=month_name(month), since=month_name(month, "MONTHS_OF"))

    def _write(self, by, action: str, obj: str, change: tuple[str, str], apply) -> None:
        self.journal.append("vetka" if by is None else f"admin:{by}", action, obj, change=change, apply=apply)

    def add(self, name, every: str, month, cents, currency, rate, by: int | None) -> dict:
        if every not in EVERY:
            raise Error("every")
        name, key = self._name(name)
        month, (cents, currency, rate) = self._month(month), self._sum(cents, currency, rate)
        number_ = int(self.conn.execute("SELECT coalesce(max(id), 0) + 1 FROM money_items").fetchone()[0])
        only, now = int(every == "once"), self.clock()

        def apply(conn):
            conn.execute("INSERT INTO money_items(id, name, norm, every, created_by, created_at) VALUES(?,?,?,?,?,?)",
                         (number_, name, key, every, by, now))
            conn.execute("INSERT INTO money_sums(item_id, month, only, cents, currency, rate, by, at) VALUES(?,?,?,?,?,?,?,?)",
                         (number_, month, only, cents, currency, rate, by, now))

        row = {"cents": cents, "currency": currency, "rate": rate}
        self._write(by, "money_add", f"cost:{number_}", ("", self._about(name, every, month, row)), apply)
        return self.item(number_)

    def rename(self, item_id, name, by: int) -> dict:
        item = self.item(item_id)
        name, key = self._name(name, item["id"])
        if name == item["name"]:
            raise Error("same")
        self._write(by, "money_rename", f"cost:{item_id}", (item["name"], name), lambda conn: conn.execute(
            "UPDATE money_items SET name=?, norm=? WHERE id=?", (name, key, item_id)))
        return self.item(item_id)

    def change(self, item_id, month, only: bool, cents, currency, rate, by: int) -> str | None:
        """Сумма с месяца `month` и дальше или только в нём (`only`). Разовая строка правится в своём месяце. → месяц,
        с которого уже стоит другая сумма (новая действует до него), или None."""
        item = self.item(item_id)
        cents, currency, rate = self._sum(cents, currency, rate)
        if item["every"] == "once":
            only = True
            month = self.conn.execute("SELECT month FROM money_sums WHERE item_id=?", (item_id,)).fetchone()[0]
        else:
            month = self._month(month)
        was = self.value(item, month)
        mine = was is not None and was["only"] == int(only) and was["month"] == month
        if mine and (was["cents"], was["currency"], was["rate"]) == (cents, currency, rate):
            raise Error("same")
        row = {"cents": cents, "currency": currency, "rate": rate}
        before = self._about(item["name"], item["every"], was["month"], was, bool(was["only"])) if was else ""
        self._write(by, "money_month" if only else "money_sum", f"cost:{item_id}",
                    (before, self._about(item["name"], item["every"], month, row, only)), lambda conn: conn.execute(
                "INSERT OR REPLACE INTO money_sums(item_id, month, only, cents, currency, rate, by, at) VALUES(?,?,?,?,?,?,?,?)",
                (item_id, month, int(only), cents, currency, rate, by, self.clock())))
        if only:
            return None
        return self.conn.execute("SELECT min(month) FROM money_sums WHERE item_id=? AND only=0 AND month>?",
                                 (item_id, month)).fetchone()[0]

    def clear(self, item_id, month, by: int) -> None:
        """Убрать правку одного месяца: снова действует обычная сумма. У разовой строки такой суммы нет."""
        item = self.item(item_id)
        was = self.value(item, str(month))
        if item["every"] == "once" or was is None or not was["only"]:
            raise Error("same")
        usual = self.conn.execute("SELECT * FROM money_sums WHERE item_id=? AND only=0 AND month<=? ORDER BY month DESC LIMIT 1",
                                  (item_id, month)).fetchone()
        after = self._about(item["name"], item["every"], usual["month"], dict(usual)) if usual else _T["LOG_NONE"].format(name=item["name"])
        self._write(by, "money_clear", f"cost:{item_id}", (self._about(item["name"], item["every"], month, was, True), after),
                    lambda conn: conn.execute("DELETE FROM money_sums WHERE item_id=? AND month=? AND only=1", (item_id, month)))

    def remove(self, item_id, by: int) -> dict:
        """Удалить строку: она уходит из всех месяцев. Данные остаются в базе, последняя сумма — в журнале."""
        item = self.item(item_id)
        last = dict(self.conn.execute("SELECT * FROM money_sums WHERE item_id=? ORDER BY month DESC, only LIMIT 1", (item_id,)).fetchone())
        self._write(by, "money_remove", f"cost:{item_id}",
                    (self._about(item["name"], item["every"], last["month"], last, bool(last["only"])), _T["LOG_REMOVED"]),
                    lambda conn: conn.execute("UPDATE money_items SET removed_at=? WHERE id=?", (self.clock(), item_id)))
        return item

    def seed(self, names) -> int:
        """Разовый засев строк из `MONEY.SEED` нулём с первого месяца; метка в `state`, повтор ничего не делает."""
        if self.control.get_state(SEED_MARK) is not None:
            return 0
        have = {i["norm"] for i in self.items()}
        fresh = [n for n in names if norm(n) not in have]
        for name in fresh:
            self.add(name, "month", FIRST_MONTH, 0, "USD", 1.0, None)
        self.control.set_state(SEED_MARK, len(fresh))
        return len(fresh)

    # --- счета поставщиков ИИ ------------------------------------------------------------------------------------
    def bills(self, month: str) -> dict[str, dict]:
        return {r["provider"]: {**dict(r), "usd": round(r["cents"] / r["rate"])} for r in self.conn.execute(
            "SELECT * FROM money_bills WHERE month=?", (month,))}

    def bill(self, month, provider: str, cents: int | None, currency, rate, note, by: int) -> None:
        """Сумма по счёту поставщика; `cents=None` — убрать, в итог снова идёт расчёт."""
        if provider not in PROVIDERS:
            raise Error("missing")
        month, was = self._month(month), self.bills(month).get(provider)
        name = _T["PROVIDERS"][provider]

        def about(row) -> str:
            return _T["LOG_BILL"].format(name=name, month=month_name(month), sum=self._words(row)) + (
                f" ({row['note']})" if row["note"] else "")

        obj = "bill:" + month.replace("-", "")
        if cents is None:
            if was is None:
                raise Error("same")
            self._write(by, "money_unbill", obj, (about(was), _T["LOG_NO_BILL"].format(name=name)), lambda conn: conn.execute(
                "DELETE FROM money_bills WHERE month=? AND provider=?", (month, provider)))
            return
        cents, currency, rate = self._sum(cents, currency, rate)
        row = {"cents": cents, "currency": currency, "rate": rate, "note": clean(note)[:NOTE_MAX]}
        if was is not None and all(was[k] == v for k, v in row.items()):
            raise Error("same")
        self._write(by, "money_bill", obj, (about(was) if was else "", about(row)), lambda conn: conn.execute(
            "INSERT OR REPLACE INTO money_bills(month, provider, cents, currency, rate, note, by, at) VALUES(?,?,?,?,?,?,?,?)",
            (month, provider, cents, currency, rate, row["note"], by, self.clock())))

    # --- счёт Google ---------------------------------------------------------------------------------------------
    def cloud(self, month: str) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT service, amount, currency, usd FROM money_cloud WHERE month=? ORDER BY usd DESC, service", (month,))]

    def cloud_state(self) -> dict | None:
        """Что известно о выгрузке: `as_of`, `made` (время), `shared`; None — данных ещё не было."""
        return self.control.get_state(FEED_KEY)

    def cloud_save(self, data: dict) -> None:
        """Суммы из файла выгрузки: месяцы, которые в нём есть, заменяются целиком, остальные остаются."""
        rows = [(r["month"], str(r["service"])[:100], float(r["amount"]), str(r["currency"])[:3], float(r["usd"])) for r in data["lines"]]
        if any(not MONTH.fullmatch(r[0]) for r in rows) or not all(abs(v) < 1e9 for r in rows for v in (r[2], r[4])):
            raise ValueError("bad rows")
        state = {"as_of": date.fromisoformat(data["as_of"]).isoformat(), "made": float(data["made"]), "shared": bool(data["shared"])}
        with _Tx(self.conn):
            for month in {r[0] for r in rows}:
                self.conn.execute("DELETE FROM money_cloud WHERE month=?", (month,))
            self.conn.executemany("INSERT INTO money_cloud(month, service, amount, currency, usd) VALUES(?,?,?,?,?)", rows)
            self.control.set_state(FEED_KEY, state)

    # --- месяц целиком -------------------------------------------------------------------------------------------
    def months(self) -> list[str]:
        """Месяцы, о которых есть что сказать, подряд до текущего."""
        first = self.conn.execute(
            "SELECT min(m) FROM (SELECT min(month) AS m FROM money_sums s JOIN money_items i ON i.id=s.item_id WHERE i.removed_at IS NULL "
            "UNION ALL SELECT min(month) FROM money_bills UNION ALL SELECT min(month) FROM money_cloud "
            "UNION ALL SELECT min(month) FROM guest_spend UNION ALL SELECT min(month) FROM money_ai)").fetchone()[0]
        last, out = self.now(), []
        month = min(first or last, last)
        while month <= last:
            out.append(month)
            month = shift(month, 1)
        return out

    def _split_shown(self, month: str, split: dict[tuple[str, str], float]) -> bool:
        """Можно ли показать расчёт по поставщикам: на каждого, у кого есть траты людей, тратили хотя бы трое."""
        people = self.control.cost_people(month)
        claude = split.get(("people", "anthropic"), 0) > 0
        kind = {"anthropic": "ai", "openai": "transcribe" if claude else "ai"}
        return all(people.get(kind[p], 0) >= reports.K_MIN for p in PROVIDERS if split.get(("people", p), 0) > 0)

    def view(self, month: str) -> View:
        spent, n = self.control.spend_month(month)
        split, bills = self.control.ai_split(month), self.bills(month)
        few = reports.spend_hidden(spent, n)
        people = round(spent * 100)
        extra = round(sum(v for (kind, _), v in split.items() if kind != "people") * 100)
        calc = {p: round(sum(v for (_, q), v in split.items() if q == p) * 100) for p in PROVIDERS}
        shown = not few and self._split_shown(month, split)
        both, why, ai = len(bills) == len(PROVIDERS), "", people + extra
        if both:
            ai = sum(b["usd"] for b in bills.values())
        elif few:
            why = "few"
        elif bills and not shown:
            why = "split"
        else:
            ai += sum(b["usd"] - calc[p] for p, b in bills.items())
        if why:
            ai = None
        hidden = "hidden" if few else ""
        lines = [Line("people", None if few else people, hidden)]
        if extra or few:
            lines.append(Line("extra", None if few else extra, hidden))
        if few and both:
            lines += [Line(f"bill:{p}", bills[p]["usd"]) for p in PROVIDERS]
        elif bills and ai is not None and ai != people + extra:
            lines.append(Line("fix", ai - people - extra))
        cloud = self.cloud(month)
        lines.append(Line("google", round(sum(r["usd"] for r in cloud) * 100) if cloud else None, "" if cloud else "none"))
        for item in self.items():
            value = self.value(item, month)
            if value is not None:
                lines.append(Line(f"item:{item['id']}", value["usd"], source={**value, "name": item["name"], "every": item["every"]}))
        total = None if ai is None else ai + sum(x.cents or 0 for x in lines if x.key == "google" or x.key.startswith("item:"))
        check = {p: {"calc": calc[p] if shown else None, "bill": bills.get(p),
                     "diff": bills[p]["usd"] - calc[p] if shown and p in bills else None} for p in PROVIDERS}
        unsplit = people - round(sum(v for (kind, _), v in split.items() if kind == "people") * 100)
        return View(month, lines, total, why, ai, check, 0 if few or abs(unsplit) <= 1 else unsplit)


# --- выгрузка счёта Google ---------------------------------------------------------------------------------------------
class CloudFeed:
    """Читает один файл с суммами счёта (`tee.Google.costs`) и кладёт их в `money_cloud`. Файл раз в сутки пишет
    запланированный запрос BigQuery (`deploy/gcp/billing-export.sh`): у машины нет доступа ни к платёжному аккаунту, ни к
    самой выгрузке. Файла нет или он не читается — остаются прежние суммы, страница говорит, на какое они число."""

    def __init__(self, store, money: Money):
        self.store, self.money = store, money

    async def step(self) -> None:
        try:
            raw = await self.store.costs()
            data = json.loads(raw) if raw else None
            if data and data.get("lines"):  # пустая выгрузка: запрос уже работает, а строк счёта ещё нет
                self.money.cloud_save(data)
        except Exception as e:
            log.warning("money: cloud costs: %s", type(e).__name__)

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("cloud_costs", self.step, FEED_EVERY, first_delay=20.0)
