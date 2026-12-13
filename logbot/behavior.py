"""Закрытое поведение vetka (LOG-26 этап 11): промпты, правила, тексты и триггеры лежат вне ядра, в `behavior/`.

Это только данные: файлы `.md` (длинные промпты, байт в байт) и `.json` (остальное). Кода в `behavior/` нет и быть
не может: загрузчик принимает только эти два расширения, читает их как текст и ничего не исполняет. Сеть, ключи,
адресаты Telegram и запись на Диск — только в коде ядра.

Хеши файлов — в открытом `behavior.lock` рядом с этим модулем (строки `sha256  путь`, в конце хеш всего набора).
`verify()` сверяет каталог с lock: лишний, пропавший или изменённый файл — `BehaviorError`, и бот не стартует.
`text()` и `data()` перед выдачей ещё раз сверяют хеш прочитанных байтов. Так работает ровно тот набор текстов, хеш
которого опубликован.

Где лежит `behavior/`: по умолчанию — в корне репозитория бота, рядом с `core/` (editable-установка на сервере).
Переопределение — `VETKA_BEHAVIOR_DIR` и `VETKA_BEHAVIOR_LOCK` (тесты ядра на заглушках).

    python -m logbot.behavior verify   # ok или список расхождений (только пути)
    python -m logbot.behavior lock     # пересчитать behavior.lock после правки текстов

В `.json` кортежи, множества и словари с нестроковыми ключами записаны метками `{"__tuple__": [...]}`,
`{"__set__": [...]}`, `{"__frozenset__": [...]}`, `{"__pairs__": [[ключ, значение], ...]}` — `data()` возвращает
их прежними типами.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

ALLOWED = (".md", ".json")
DEFAULT_DIR = Path(__file__).resolve().parents[2] / "behavior"
DEFAULT_LOCK = Path(__file__).resolve().with_name("behavior.lock")
_HEAD = "# sha256 файлов behavior/ — python -m logbot.behavior lock\n"
_TREE = "tree"

_verified: set[tuple[str, str]] = set()


class BehaviorError(RuntimeError):
    """Набор закрытых текстов не совпал с behavior.lock или в нём есть недопустимый файл."""


def directory() -> Path:
    return Path(os.environ.get("VETKA_BEHAVIOR_DIR") or DEFAULT_DIR)


def lock_path() -> Path:
    return Path(os.environ.get("VETKA_BEHAVIOR_LOCK") or DEFAULT_LOCK)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def scan(root: Path) -> dict[str, str]:
    """Хеши всех файлов каталога по относительным путям. Не `.md`/`.json`, ссылка или не файл — `BehaviorError`."""
    if not root.is_dir():
        raise BehaviorError(f"нет каталога закрытых текстов: {root}")
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_symlink():
            raise BehaviorError(f"ссылка в behavior/: {rel}")
        if p.is_dir():
            continue
        if not p.is_file() or p.suffix not in ALLOWED:
            raise BehaviorError(f"недопустимый файл в behavior/ (только {', '.join(ALLOWED)}): {rel}")
        out[rel] = _sha(p.read_bytes())
    return out


def tree_hash(hashes: dict[str, str]) -> str:
    return _sha("".join(f"{h}  {rel}\n" for rel, h in sorted(hashes.items())).encode())


def render_lock(hashes: dict[str, str]) -> str:
    lines = "".join(f"{h}  {rel}\n" for rel, h in sorted(hashes.items()))
    return _HEAD + lines + f"{tree_hash(hashes)}  {_TREE}\n"


def read_lock(path: Path) -> dict[str, str]:
    """Хеши из lock. Итоговая строка `tree` должна сходиться с остальными — иначе lock испорчен."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as e:
        raise BehaviorError(f"нет behavior.lock: {path}") from e
    out: dict[str, str] = {}
    tree = None
    for line in raw.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        h, _, rel = line.partition("  ")
        if rel == _TREE:
            tree = h
        else:
            out[rel] = h
    if tree is None or tree != tree_hash(out):
        raise BehaviorError("behavior.lock испорчен: итоговый хеш не сходится")
    return out


def verify() -> None:
    """Каталог закрытых текстов совпадает с lock. Один раз на процесс для пары (каталог, lock)."""
    root, lock = directory(), lock_path()
    key = (str(root.resolve()), str(lock.resolve()))
    if key in _verified:
        return
    want, have = read_lock(lock), scan(root)
    extra = sorted(set(have) - set(want))
    missing = sorted(set(want) - set(have))
    changed = sorted(rel for rel in set(want) & set(have) if want[rel] != have[rel])
    if extra or missing or changed:
        parts = [f"{name}: {', '.join(rels)}" for name, rels in
                 (("лишние", extra), ("пропали", missing), ("изменены", changed)) if rels]
        raise BehaviorError("behavior/ не совпадает с behavior.lock — " + "; ".join(parts))
    _verified.add(key)


def text(rel: str) -> str:
    """Файл из `behavior/` как текст, байт в байт (без strip). Хеш прочитанных байтов сверяется с lock."""
    verify()
    data = (directory() / rel).read_bytes()
    if read_lock(lock_path()).get(rel) != _sha(data):
        raise BehaviorError(f"behavior/{rel} изменился после проверки")
    return data.decode("utf-8")


def _tagged(obj: dict):
    if len(obj) == 1:
        (k, v), = obj.items()
        if k == "__tuple__":
            return tuple(v)
        if k == "__set__":
            return set(v)
        if k == "__frozenset__":
            return frozenset(v)
        if k == "__pairs__":
            return {key: val for key, val in v}
    return obj


def data(rel: str):
    """`.json` из `behavior/` с прежними типами (метки `__tuple__`, `__set__`, `__frozenset__`, `__pairs__`)."""
    return json.loads(text(rel), object_hook=_tagged)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args == ["verify"]:
        try:
            verify()
        except BehaviorError as e:
            print(e, file=sys.stderr)
            return 1
        print("ok")
        return 0
    if args == ["lock"]:
        lock_path().write_text(render_lock(scan(directory())), encoding="utf-8")
        print(f"записан {lock_path()}")
        return 0
    print("использование: python -m logbot.behavior verify|lock", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
