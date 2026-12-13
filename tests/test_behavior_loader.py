"""Загрузчик закрытых текстов (LOG-26 этап 11): совпадает с lock — грузит; лишний, пропавший, изменённый файл или файл
не `.md`/`.json` — `BehaviorError`, бот не стартует."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from logbot import behavior


@pytest.fixture
def tree(tmp_path, monkeypatch):
    root = tmp_path / "behavior"
    (root / "memory").mkdir(parents=True)
    (root / "memory" / "triage.md").write_bytes("Промпт\n\n  с пробелами в конце  \n".encode())
    (root / "texts.json").write_text(json.dumps({
        "S": "строка", "T": {"__tuple__": ["а", {"__tuple__": ["б", "в"]}]},
        "F": {"__frozenset__": ["x"]}, "P": {"__pairs__": [[1, "один"]]}, "L": ["список"]}, ensure_ascii=False))
    lock = tmp_path / "behavior.lock"
    monkeypatch.setenv("VETKA_BEHAVIOR_DIR", str(root))
    monkeypatch.setenv("VETKA_BEHAVIOR_LOCK", str(lock))
    lock.write_text(behavior.render_lock(behavior.scan(root)))
    monkeypatch.setattr(behavior, "_verified", set())
    return root, lock


def test_match_loads_bytes_and_types(tree):
    behavior.verify()
    assert behavior.text("memory/triage.md") == "Промпт\n\n  с пробелами в конце  \n"  # байт в байт, без strip
    d = behavior.data("texts.json")
    assert d["S"] == "строка" and d["T"] == ("а", ("б", "в")) and d["F"] == frozenset({"x"})
    assert d["P"] == {1: "один"} and d["L"] == ["список"]


@pytest.mark.parametrize("spoil", ["changed", "extra", "missing", "python", "lock"])
def test_mismatch_refuses(tree, spoil):
    root, lock = tree
    if spoil == "changed":
        (root / "texts.json").write_text((root / "texts.json").read_text() + " ")
    elif spoil == "extra":
        (root / "new.md").write_text("лишний")
    elif spoil == "missing":
        (root / "memory" / "triage.md").unlink()
    elif spoil == "python":
        (root / "hook.py").write_text("import os")
    else:
        lock.write_text(lock.read_text().replace("texts.json", "other.json"))
    with pytest.raises(behavior.BehaviorError):
        behavior.verify()


def test_error_names_paths_not_contents(tree):
    root, _ = tree
    (root / "texts.json").write_text('{"S": "секретная формулировка"}')
    with pytest.raises(behavior.BehaviorError) as e:
        behavior.verify()
    assert "texts.json" in str(e.value) and "секретная" not in str(e.value)


def test_change_after_verify_refused(tree):
    root, _ = tree
    behavior.verify()
    (root / "memory" / "triage.md").write_text("подмена")
    with pytest.raises(behavior.BehaviorError):
        behavior.text("memory/triage.md")


def test_symlink_refused(tree, tmp_path):
    root, lock = tree
    (tmp_path / "outside.md").write_text("x")
    (root / "link.md").symlink_to(tmp_path / "outside.md")
    with pytest.raises(behavior.BehaviorError):
        behavior.scan(root)


def test_default_dir_is_repo_root_next_to_core():
    """По умолчанию `behavior/` — рядом с пакетом через два уровня: `<repo>/core/logbot` → `<repo>/behavior`."""
    pkg = Path(behavior.__file__).resolve().parent
    assert behavior.DEFAULT_DIR == pkg.parents[1] / "behavior"
    assert behavior.DEFAULT_LOCK == pkg / "behavior.lock"


def test_env_override(tree):
    root, lock = tree
    assert behavior.directory() == root and behavior.lock_path() == lock


def test_cli_verify_and_lock(tree):
    root, lock = tree
    env_run = lambda *a: subprocess.run([sys.executable, "-m", "logbot.behavior", *a], capture_output=True, text=True)
    ok = env_run("verify")
    assert ok.returncode == 0 and ok.stdout.strip() == "ok"
    (root / "texts.json").write_text("{}")
    bad = env_run("verify")
    assert bad.returncode == 1 and "texts.json" in bad.stderr
    assert env_run("lock").returncode == 0
    assert env_run("verify").returncode == 0
