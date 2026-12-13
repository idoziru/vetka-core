"""Бэкап баз перед выкладкой (LOG-26 этапы 1 и 11): `sqlite3 .backup` и запасной путь через python, проверка
`integrity_check`, ротация. Скрипт читает и копирует control.db — поэтому он в открытом ядре. LOG-40: log.db в корне
каталога данных — прежний ящик владельца, он не копируется, и его старые копии ротация не трогает."""

import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

BACKUP = Path(__file__).resolve().parents[1] / "scripts" / "backup-db.sh"


def test_backup_syntax_and_body():
    subprocess.run(["bash", "-n", str(BACKUP)], check=True)
    body = BACKUP.read_text()
    assert "set -euo pipefail" in body and ".backup" in body and "Connection.backup" in body
    code = "\n".join(ln for ln in body.splitlines() if not ln.lstrip().startswith("#"))
    assert "integrity_check" in code and "sudo" not in code and "python3" not in code  # только python из .venv


def _db(path: Path, rows: int) -> None:
    c = sqlite3.connect(path)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE state(key TEXT PRIMARY KEY, value TEXT)")
    c.executemany("INSERT INTO state VALUES(?, ?)", [(f"k{i}", "v" * 100) for i in range(rows)])
    c.commit()
    c.close()


def _path_without_sqlite(tmp: Path) -> str:
    """PATH только с нужными скрипту утилитами — без `sqlite3`."""
    bin_ = tmp / "bin"
    bin_.mkdir()
    for tool in ("bash", "mkdir", "stat", "df", "awk", "date", "ls", "tail", "rm"):
        found = shutil.which(tool)
        assert found, tool
        (bin_ / tool).symlink_to(found)
    return str(bin_)


@pytest.mark.parametrize("cli", [True, False])
def test_backup_runs_and_rotates(tmp_path, cli):
    if cli and shutil.which("sqlite3") is None:
        pytest.skip("нет sqlite3 CLI")
    data, bk = tmp_path / "log-data", tmp_path / "log-backups"
    data.mkdir()
    bk.mkdir()
    _db(data / "log.db", 500)
    _db(data / "control.db", 3)
    for i in range(12):  # старые копии: останутся 9 самых новых + новая
        for name in ("log", "control"):
            old = bk / f"{name}-2026010{i % 10}-00000{i}-old{i}.db"
            old.write_text("x")
            os.utime(old, (1_000_000 + i, 1_000_000 + i))
    env = dict(os.environ)
    if not cli:
        env["PATH"] = _path_without_sqlite(tmp_path)
    out = subprocess.run(["bash", str(BACKUP), str(data), str(bk), "abc1234", sys.executable],
                         env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr
    assert sorted(p.name for p in bk.glob("log-*.db")) == sorted(f"log-2026010{i % 10}-00000{i}-old{i}.db"
                                                                 for i in range(12))  # старый ящик: ни копии, ни ротации
    for name, rows in (("control", 3),):
        copies = sorted(bk.glob(f"{name}-*.db"))
        assert len(copies) == 10
        new = [p for p in copies if p.name.endswith("-abc1234.db")]
        assert len(new) == 1
        c = sqlite3.connect(new[0])
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert c.execute("SELECT count(*) FROM state").fetchone()[0] == rows
        c.close()
        assert not (bk / f"{name}-20260100-000000-old0.db").exists()  # самая старая удалена


def test_backup_skips_without_control_db(tmp_path):
    out = subprocess.run(["bash", str(BACKUP), str(tmp_path / "none"), str(tmp_path / "bk"), "t", sys.executable],
                         capture_output=True, text=True)
    assert out.returncode == 0 and "пропущен" in out.stdout and not (tmp_path / "bk").exists()


def test_backup_fails_on_bad_python(tmp_path):
    """Сбой копии (здесь — нет python для проверки) даёт код ≠ 0: выкладка падает до restart."""
    data = tmp_path / "log-data"
    data.mkdir()
    _db(data / "control.db", 5)
    out = subprocess.run(["bash", str(BACKUP), str(data), str(tmp_path / "bk"), "t", str(tmp_path / "no-python")],
                         capture_output=True, text=True, env={**os.environ, "PATH": _path_without_sqlite(tmp_path)})
    assert out.returncode != 0
