"""LOG-26 этап 11: сырой клиент Telegram не утекает мимо ограничителей (`Scoped`, `Addressed`). Проверка по AST
`logbot/*.py`: где создаётся `Telegram(...)`, где читают `shared.tg`, и что на сыром клиенте нет отправок."""

import ast
from pathlib import Path

import logbot
from logbot.telegram import CHAT_METHODS

ROOT = Path(logbot.__file__).resolve().parent
GUARDS = {"Scoped", "Addressed"}


def _modules() -> dict[str, ast.Module]:
    return {p.name: ast.parse(p.read_text(encoding="utf-8")) for p in sorted(ROOT.glob("*.py"))}


def _scopes(tree: ast.AST, prefix: str = ""):
    """(«класс.функция», узел) для всех функций и классов, включая вложенные."""
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = f"{prefix}{node.name}"
            yield name, node
            yield from _scopes(node, name + ".")
        else:
            yield from _scopes(node, prefix)


def _owner(tree: ast.Module) -> dict[int, str]:
    """id узла → самая внутренняя функция или класс, где он лежит («» — уровень модуля)."""
    out: dict[int, str] = {}
    for name, scope in _scopes(tree):
        for node in ast.walk(scope):
            if id(node) not in out or len(name) > len(out[id(node)]):
                out[id(node)] = name
    return out


def _call_name(node: ast.Call) -> str | None:
    f = node.func
    return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None


def _parents(tree: ast.Module) -> dict[int, ast.AST]:
    return {id(child): node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}


def test_telegram_constructed_only_in_main_or_wrapped():
    """`Telegram(...)` — только в `main.run`; в CLI — сразу первым аргументом `Scoped(...)`."""
    bad = []
    for mod, tree in _modules().items():
        owner, parents = _owner(tree), _parents(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _call_name(node) == "Telegram":
                where = owner.get(id(node), "")
                parent = parents.get(id(node))
                wrapped = isinstance(parent, ast.Call) and _call_name(parent) in GUARDS and parent.args[:1] == [node]
                if not (wrapped or (mod, where) == ("main.py", "run")):
                    bad.append(f"{mod}:{node.lineno} {where}")
    assert bad == []


SHARED_TG_PLACES = {("box.py", "build_box"), ("box.py", "broadcast_client"),
                    ("box.py", "shared_alerts")}  # LOG-40: сбои Claude — `Scoped` только на админа №1


def _is_shared_tg(node: ast.AST) -> bool:
    """`shared.tg` и `<что угодно>.shared.tg` (например, `self.shared.tg`)."""
    if not (isinstance(node, ast.Attribute) and node.attr == "tg"):
        return False
    v = node.value
    return (isinstance(v, ast.Name) and v.id == "shared") or (isinstance(v, ast.Attribute) and v.attr == "shared")


def test_shared_tg_only_in_box_guards():
    """`shared.tg` (в том числе `self.shared.tg`) читается только в `box.build_box`, `box.broadcast_client` и
    `box.shared_alerts`, и только как первый аргумент ограничителя."""
    bad = []
    for mod, tree in _modules().items():
        owner, parents = _owner(tree), _parents(tree)
        for node in ast.walk(tree):
            if _is_shared_tg(node):
                parent = parents.get(id(node))
                wrapped = isinstance(parent, ast.Call) and _call_name(parent) in GUARDS and parent.args[:1] == [node]
                if not (wrapped and (mod, owner.get(id(node))) in SHARED_TG_PLACES):
                    bad.append(f"{mod}:{node.lineno}")
    assert bad == []


def test_shared_tg_check_sees_attribute_chain():
    """Самопроверка: `self.shared.tg` вне ограничителя — находка (так рассылка этапа 8 брала сырой клиент)."""
    tree = ast.parse("class A:\n    def f(self):\n        self.tg = self.shared.tg\n")
    assert [n for n in ast.walk(tree) if _is_shared_tg(n)]


def test_guard_internals_not_touched_outside_telegram():
    bad = [f"{mod}:{node.lineno}" for mod, tree in _modules().items() if mod != "telegram.py"
           for node in ast.walk(tree) if isinstance(node, ast.Attribute) and node.attr == "_tg"]
    assert bad == []


def test_no_sends_on_raw_client():
    """В `main.run` сырой `tg` уходит только в `Addressed`, `Shared` и `Poller`; отправок на нём нет. `Poller`
    зовёт только `get_updates` и `delete_webhook`."""
    tree = _modules()["main.py"]
    run = next(n for name, n in _scopes(tree) if name == "run")
    sends = [n.lineno for n in ast.walk(run) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr in CHAT_METHODS]
    assert sends == []
    poller = next(n for name, n in _scopes(_modules()["box.py"]) if name == "Poller")
    used = {n.attr for n in ast.walk(poller) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Attribute)
            and n.value.attr == "tg"}
    assert used <= {"get_updates", "delete_webhook"}


def test_checks_see_real_code():
    """Самопроверка: обход видит создание клиента в `main.run` и ограничители в `build_box`."""
    mods = _modules()
    main_calls = {_call_name(n) for n in ast.walk(mods["main.py"]) if isinstance(n, ast.Call)}
    box_calls = {_call_name(n) for n in ast.walk(mods["box.py"]) if isinstance(n, ast.Call)}
    assert {"Telegram", "Addressed"} <= main_calls and "Scoped" in box_calls
