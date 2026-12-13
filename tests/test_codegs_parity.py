"""Паритет моста и Python: `cutBlocks_` и `dayFile_` из apps-script/Code.gs против `diary.cut_blocks` и `diary.day_file`.

Code.gs исполняется в `node` (модуль `vm`) на тех же входах. Живой проверки `trash_entry` нет
(мок моста), поэтому совпадение алгоритма — защита от того, что настоящий мост вырежет не те строки.
Без `node` тест пропускается.
"""

import itertools
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from logbot import diary

CODE_GS = Path(__file__).resolve().parents[1] / "apps-script" / "Code.gs"
NODE = shutil.which("node")

RUNNER = r"""
const fs = require('fs');
const vm = require('vm');
const ctx = {};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const out = {
  cut: input.cut.map(([text, time]) => ctx.cutBlocks_(text, time)),
  files: input.files.map(([day, path]) => ctx.dayFile_(day, path)),
};
process.stdout.write(JSON.stringify(out));
"""

TEXTS = [
    "",
    "\n",
    "## 09:14\nтекст\n",
    "## 09:14\nтекст",
    "## 09:14\n",
    "## 09:14",
    "## 08:00\nпервая\n\n## 09:00\nсередина\n\n## 08:00\nвторая\n",
    "Заметка руками\n\n## 08:00\nутро\n\n## 09:14\nдень\n[голос](2026-12-08/0914.ogg)\n",
    "\n\nЗаметка\n## 08:00\nутро\n",
    "## 08:00\nутро\n\\## 09:14\nэкранированный заголовок\n\n## 10:00\nдесять\n",
    "## 08:00\r\nwindows\r\n\r\n## 09:14\r\nконец\r\n",
    "## 08:00\nутро   \n\n\n\n## 09:14\nс хвостом  \n\n\n",
    "## 8:00\nне заголовок\n## 08:00 \nтоже не заголовок\n## 08:00\nзаголовок\n",
    "## 08:00\nа\n## 08:00\nб\n## 09:00\nв",
    "   \n## 09:14\nпробелы до заголовка\n",
    "## 09:14\n\n\nпустые строки внутри\n\n\nи после\n\n## 10:00\nx\n",
]
TIMES = [None, "08:00", "09:14", "10:00", "07:00"]

PATHS = [
    ("2026-12-08", "2026/2026-12-08/0914.ogg"),
    ("2026-12-08", "2026/2026-12-08/1000-2.jpg"),
    ("2026-12-08", "2026/2026-12-07/0800.ogg"),
    ("2026-12-08", "2025/2026-12-08/0914.ogg"),
    ("2026-12-08", "2026/../../log.db"),
    ("2026-12-08", "2026/2026-12-08/../x"),
    ("2026-12-08", "2026/2026-12-08/.."),
    ("2026-12-08", "2026/2026-12-08/."),
    ("2026-12-08", "2026/2026-12-08/"),
    ("2026-12-08", "2026/2026-12-08//x"),
    ("2026-12-08", "2026/2026-12-08/sub/x.jpg"),
    ("2026-12-08", "2026/2026-12-08/a\\b.jpg"),
    ("2026-12-08", "2026/https://example.com/a.ogg"),
    ("2026-12-08", "2026/http:"),
    ("2026-12-08", "2026/2026-12-08"),
    ("2026-12-08", "/2026/2026-12-08/x"),
]


def _node(payload: dict) -> dict:
    r = subprocess.run([NODE, "-e", RUNNER, str(CODE_GS)], input=json.dumps(payload),
                       capture_output=True, text=True, timeout=60, check=True)
    return json.loads(r.stdout)


@pytest.mark.skipif(NODE is None, reason="node не установлен")
def test_cut_blocks_and_day_file_match_code_gs():
    cases = list(itertools.product(TEXTS, TIMES))
    out = _node({"cut": cases, "files": PATHS})
    assert len(out["cut"]) == len(cases) > 50
    for (text, time), js in zip(cases, out["cut"]):
        rest, removed = diary.cut_blocks(text, time)
        assert js["rest"] == rest, (text, time)
        # Мост возвращает сырые сегменты (с заголовком), Python — блоки; сравнение через разбор.
        assert [diary.parse_day(raw) for raw in js["removed"]] == [[b] for b in removed], (text, time)
    for (day, path), js in zip(PATHS, out["files"]):
        assert js == diary.day_file(day, path), (day, path)
    assert out["files"][:2] == [True, True] and not any(out["files"][2:])
