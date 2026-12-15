"""LOG-26 этап 11: граница открытого ядра. В ядре — код и шаблоны без текстов поведения; тексты приходят из
каталога `behavior/` рядом (только `.md` и `.json`, сверка по `behavior.lock`); тесты ядра идут на заглушках."""

import re
import tomllib
from pathlib import Path

from logbot import behavior

CORE = Path(__file__).resolve().parents[1]
FIXTURES = CORE / "tests" / "fixtures" / "behavior"


def _strip_comments(page: str) -> str:
    page = re.sub(r"<!--.*?-->", "", page, flags=re.S)
    page = re.sub(r"/\*.*?\*/", "", page, flags=re.S)

    def script(m: re.Match) -> str:  # `//` до конца строки — только внутри <script>, и не в адресах вида https://
        return re.sub(r"(?<![:\"'])//[^\n]*", "", m.group(0))

    return re.sub(r"<script>.*?</script>", script, page, flags=re.S)


def test_app_template_has_no_texts():
    """Видимые строки мини-приложения — в `behavior/miniapp.json`; в шаблоне ядра кириллица только в комментариях."""
    page = (CORE / "logbot" / "static" / "app.html").read_text(encoding="utf-8")
    assert "{{j:vy}}" in page and "{{h:" in page
    assert not re.search("[а-яА-ЯёЁ]", _strip_comments(page))


def test_no_behavior_inside_core_package():
    """Тексты не лежат в пакете: каталог по умолчанию — рядом с `core/`, в пакете только код, шаблон и lock."""
    pkg = CORE / "logbot"
    assert behavior.DEFAULT_DIR == CORE.parent / "behavior"
    assert not (pkg / "behavior").exists()
    data = sorted(p.relative_to(pkg).as_posix() for p in pkg.rglob("*")
                  if p.is_file() and p.suffix in (".md", ".json") and "__pycache__" not in p.parts)
    assert data == []
    assert (pkg / "behavior.lock").is_file()


def test_fixtures_are_data_only_and_locked():
    """Заглушки — только `.md`/`.json`, их lock сходится (на них идёт весь прогон `core/tests`)."""
    files = [p for p in FIXTURES.rglob("*") if p.is_file()]
    assert files and all(p.suffix in behavior.ALLOWED for p in files)
    assert behavior.directory() == FIXTURES and behavior.lock_path() == FIXTURES.parent / "behavior.lock"
    behavior.verify()


def test_core_pyproject_builds_logbot_with_lock():
    """`core/pyproject.toml` — сборка зеркала: пакет `logbot` в корне, шаблон и lock в данных пакета, тесты в tests/."""
    meta = tomllib.loads((CORE / "pyproject.toml").read_text(encoding="utf-8"))
    assert meta["project"]["name"] == "logbot" and meta["project"]["license"] == "MIT"
    assert meta["tool"]["setuptools"]["packages"] == ["logbot"]
    assert set(meta["tool"]["setuptools"]["package-data"]["logbot"]) == {
        "static/*.html", "static/admin/*", "static/fonts/*", "behavior.lock"}
    assert meta["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]
    assert (CORE / "LICENSE").is_file() and (CORE / "README.md").is_file()
