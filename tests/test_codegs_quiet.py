"""Тихая запись в мосте (LOG-15): `lifeModified_` из apps-script/Code.gs в `node` и та же логика в FakeBridge.

Ответ на напоминание о шаге не должен сдвигать `last_modified_ms`, который мост отдаёт хранителю:
хранитель запоминает максимум навсегда, поэтому ошибка вверх не откатывается. Живой проверки моста нет,
поэтому чистая функция гоняется на тех же входах, что и Python-двойник `FakeBridge`. Без `node` — пропуск.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from fakes import FakeBridge, life_modified, run

CODE_GS = Path(__file__).resolve().parents[1] / "apps-script" / "Code.gs"
NODE = shutil.which("node")
MIN = 60_000

RUNNER = r"""
const fs = require('fs');
const vm = require('vm');
const ctx = {};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
const cases = JSON.parse(fs.readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(cases.map(c => ctx.lifeModified_(c.files, c.quiet, c.now))));
"""

A, B = "2026/2026-12-08.md", "2026/2026-12-09.md"
NOW = 1_000 * MIN

# (название, файлы, QUIET_WRITES, now, ожидание)
CASES = [
    ("без тихих записей — прежний максимум", [{"path": A, "ms": 5 * MIN}, {"path": B, "ms": 9 * MIN}], {}, NOW, 9 * MIN),
    ("тихая запись не сдвигает", [{"path": A, "ms": 5 * MIN}, {"path": B, "ms": 900 * MIN}],
     {B: {"before_ms": 5 * MIN, "started_ms": 899 * MIN, "after_ms": 900 * MIN}}, NOW, 5 * MIN),
    ("задержка getLastUpdated в пределах 2 минут", [{"path": B, "ms": 902 * MIN - 1}],
     {B: {"before_ms": 5 * MIN, "started_ms": 899 * MIN, "after_ms": 900 * MIN}}, NOW, 5 * MIN),
    ("правка руками позже допуска засчитывается", [{"path": B, "ms": 950 * MIN}],
     {B: {"before_ms": 5 * MIN, "started_ms": 899 * MIN, "after_ms": 900 * MIN}}, NOW, 950 * MIN),
    ("незаконченная тихая (меньше 10 минут) не учитывается", [{"path": B, "ms": 999 * MIN}],
     {B: {"before_ms": 5 * MIN, "started_ms": 995 * MIN, "after_ms": None}}, NOW, 5 * MIN),
    ("незаконченная тихая старше 10 минут — время файла", [{"path": B, "ms": 980 * MIN}],
     {B: {"before_ms": 5 * MIN, "started_ms": 980 * MIN, "after_ms": None}}, NOW, 980 * MIN),
    ("несколько тихих путей", [{"path": A, "ms": 800 * MIN}, {"path": B, "ms": 900 * MIN}],
     {A: {"before_ms": 7 * MIN, "started_ms": 799 * MIN, "after_ms": 800 * MIN},
      B: {"before_ms": 7 * MIN, "started_ms": 899 * MIN, "after_ms": 900 * MIN}}, NOW, 7 * MIN),
    ("отметка пути без файла не мешает", [{"path": A, "ms": 5 * MIN}],
     {B: {"before_ms": 1 * MIN, "started_ms": 1 * MIN, "after_ms": 2 * MIN}}, NOW, 5 * MIN),
    ("пусто", [], {}, NOW, 0),
]


def _node(cases) -> list:
    payload = [{"files": f, "quiet": q, "now": n} for _, f, q, n, _ in cases]
    r = subprocess.run([NODE, "-e", RUNNER, str(CODE_GS)], input=json.dumps(payload),
                       capture_output=True, text=True, timeout=60, check=True)
    return json.loads(r.stdout)


@pytest.mark.skipif(NODE is None, reason="node не установлен")
def test_life_modified_matches_code_gs():
    out = _node(CASES)
    for (name, files, quiet, now, want), js in zip(CASES, out):
        assert js == want, name
        assert life_modified([(f["path"], f["ms"]) for f in files], quiet, now) == want, name


def test_fake_bridge_quiet_write_not_life():
    """Тот же сценарий на FakeBridge: обычная запись, тихая не сдвигает, обычная после неё — сдвигает."""
    b = FakeBridge()

    async def go():
        await b.call("append", path=A, text="обычная")
        life = (await b.call("last_entry"))["last_modified_ms"]
        await b.call("append", path=B, text="ответ на напоминание", quiet=True)
        await b.call("patch", path=B, find="ответ", replace="Ответ", quiet=True)
        assert (await b.call("last_entry"))["last_modified_ms"] == life
        await b.call("append", path=B, text="обычная после тихой")
        assert (await b.call("last_entry"))["last_modified_ms"] == b.modified[B] > life

    run(go())
