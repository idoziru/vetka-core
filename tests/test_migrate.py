"""LOG-26 этап 5: перенос архива владельца (`logbot/migrate.py`) на подставных мосте (`FakeBridge`) и Google
(`FakeGoogle`): копия всего дерева, обрыв и возобновление без дублей, потоковое чтение кусками, сверка ловит
расхождения, switch закрыт без перехода владельца на хранителя (этап 7) и без свежей сверки, unswitch, ни одного
записывающего вызова в мост. Этап 7: `keeper on|off` с подтверждением хранителя (фейковый POST)."""

from __future__ import annotations

import contextlib
import re
from pathlib import Path

import aiohttp
import pytest

from logbot import gdrive, migrate
from logbot.control import Control
from logbot.db import Db
from fakes import Clock, FakeBridge, run
from googlefake import FakeGoogle

OWNER = 111
SECRET_TEXT = "Секретная запись про море"


class Env:
    def __init__(self, cfg, tmp_path):
        self.cfg = cfg
        self.cfg.drive_token_key = "ab" * 32
        self.tmp = tmp_path
        self.clock = Clock()
        self.google = FakeGoogle()
        self.bridge = FakeBridge()
        self.out: list[str] = []
        self.bot = ["inactive"]  # ActiveState log-bot по очереди вызовов (последнее значение повторяется)

    async def bot_state(self) -> str:
        return self.bot.pop(0) if len(self.bot) > 1 else self.bot[0]

    async def start(self) -> "Env":
        base = await self.google.start()
        self.google.configure(self.cfg, base)
        self.session = aiohttp.ClientSession()
        self.control = Control(self.tmp / "control.db", clock=self.clock)
        self.control.ensure_owner(OWNER)
        self.tokens = gdrive.Tokens(self.cfg, self.session, self.control, await gdrive.load_key(self.cfg),
                                    clock=self.clock)
        self.google.refresh["1//ref-owner"] = OWNER
        assert self.tokens.store(OWNER, "1//ref-owner", "no-folder-yet")
        self.drive = gdrive.Drive(self.session, self.tokens, OWNER, day_text=lambda d: "")
        self.ctx = migrate.Ctx(self.control, migrate.ReadOnlyBridge(self.bridge), self.drive, OWNER,
                               self.tmp / "migrate", self.cfg.db_path, out=self.out.append, clock=self.clock,
                               pause=0, bot_state=self.bot_state)
        return self

    async def close(self) -> None:
        await self.session.close()
        await self.google.close()
        self.control.close()

    def tree(self) -> dict[str, bytes]:
        return self.google.tree(OWNER)

    def ops(self) -> set[str]:
        return {op for op, _ in self.bridge.calls}


def menv(cfg, tmp_path):
    @contextlib.asynccontextmanager
    async def ctx():
        e = await Env(cfg, tmp_path).start()
        try:
            yield e
        finally:
            await e.close()
    return ctx()


def archive(b: FakeBridge) -> dict[str, bytes]:
    """Старая папка: дни разных лет, медиа, портрет, инструкция, файл владельца в подпапке и файл Google."""
    b.files.update({
        "2006/2006-01-02.md": "## 21:00\nПервая запись\n",
        "2026/2026-12-08.md": f"## 09:14\n{SECRET_TEXT}\n[голос](2026-12-08/0914.ogg)\n",
        "Инструкция советчика.md": "# Инструкция\n",
        "Портрет.md": "Портрет для наследников\n",
    })
    b.blobs.update({
        "2026/2026-12-08/0914.ogg": b"OggS" + bytes(range(256)) * 4,
        "2026/2026-12-08/1000.jpg": b"\xff\xd8JPEG",
        "Мои/заметки/план.pdf": b"%PDF-1.4",
    })
    b.google_files["Мои/Таблица"] = "application/vnd.google-apps.spreadsheet"
    for p in b.files:
        b.modified[p] = 5_000
    return {**{k: v.encode() for k, v in b.files.items()}, **b.blobs}


# --- copy ---------------------------------------------------------------------------------------------------------

def test_copy_full_tree(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            expect = archive(e.bridge)
            code = await migrate.copy(e.ctx)
            return code, expect, e.tree(), e.control.migrate_counts(), e.out, list((tmp_path / "migrate").iterdir())

    code, expect, tree, counts, out, parts = run(go())
    assert code == 0 and tree == expect
    assert counts == {"done": 7, "skipped": 1} and parts == []
    assert any("пропущено 1 (файлы Google)" in line for line in out)


def test_copy_resume_after_crash(cfg, tmp_path, monkeypatch):
    """Обрыв процесса после выгрузки, до записи `done`: повтор не создаёт второго файла, все файлы `done`."""
    async def go():
        async with menv(cfg, tmp_path) as e:
            expect = archive(e.bridge)
            real = Control.migrate_done
            state = {"n": 0}

            def crash(self, *a):
                state["n"] += 1
                if state["n"] == 3:
                    raise RuntimeError("killed")
                return real(self, *a)
            monkeypatch.setattr(Control, "migrate_done", crash)
            with pytest.raises(RuntimeError):
                await migrate.copy(e.ctx)
            created_before = len(e.google.created)
            code = await migrate.copy(e.ctx)
            return code, expect, e.tree(), len(e.google.created), created_before, e.control.migrate_counts()

    code, expect, tree, created, created_before, counts = run(go())
    assert code == 0 and tree == expect and counts == {"done": 7, "skipped": 1}
    assert created_before == 3 and created == 7  # третий файл не загружен второй раз


def test_copy_twice_no_duplicates(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            archive(e.bridge)
            await migrate.copy(e.ctx)
            puts, created = len(e.google.put_lengths), len(e.google.created)
            reads = sum(1 for op, _ in e.bridge.calls if op == "read_file")
            code = await migrate.copy(e.ctx)
            reads2 = sum(1 for op, _ in e.bridge.calls if op == "read_file")
            return code, puts, created, len(e.google.put_lengths), len(e.google.created), reads, reads2

    code, puts, created, puts2, created2, reads, reads2 = run(go())
    assert code == 0 and puts2 == puts and created2 == created and reads2 == reads  # второй прогон: 0 загрузок


def test_copy_resumes_after_source_change(cfg, tmp_path):
    """День изменился в старой папке после копии: перезапись того же fileId, нового файла нет."""
    async def go():
        async with menv(cfg, tmp_path) as e:
            archive(e.bridge)
            await migrate.copy(e.ctx)
            ids = {p: r["new_id"] for p in ["2026/2026-12-08.md"] for r in e.control.migrate_rows() if r["path"] == p}
            e.bridge.files["2026/2026-12-08.md"] += "\n## 22:00\nдописано руками\n"
            e.bridge.modified["2026/2026-12-08.md"] = 9_000
            created = len(e.google.created)
            code = await migrate.copy(e.ctx)
            return code, ids, created, e.google, e.tree(), e.bridge.files["2026/2026-12-08.md"]

    code, ids, created, google, tree, text = run(go())
    assert code == 0 and len(google.created) == created
    assert google.overwrites == [ids["2026/2026-12-08.md"]] and tree["2026/2026-12-08.md"] == text.encode()


def test_copy_streams_in_chunks(cfg, tmp_path, monkeypatch):
    """Файл 10 МБ: `read_file` кусками ≤ 4 МБ, `.part` удалён, `Drive.put_file` получает путь, а не байты."""
    seen = []
    real_put = gdrive.Drive.put_file

    async def spy(self, path, mime, local, **kw):
        seen.append((type(local), Path(local).exists()))
        return await real_put(self, path, mime, local, **kw)

    async def go():
        async with menv(cfg, tmp_path) as e:
            big = bytes(range(256)) * (10 * 1024 * 4)  # 10 МБ
            e.bridge.blobs["2026/2026-12-08/video.mp4"] = big
            monkeypatch.setattr(gdrive.Drive, "put_file", spy)
            code = await migrate.copy(e.ctx)
            reads = [p for op, p in e.bridge.calls if op == "read_file"]
            return code, reads, e.tree()["2026/2026-12-08/video.mp4"] == big, list((tmp_path / "migrate").iterdir())

    code, reads, same, parts = run(go())
    assert code == 0 and same and parts == []
    assert len(reads) == 3 and all(r["length"] <= 4 * 1024 * 1024 for r in reads)
    assert [r["offset"] for r in reads] == [0, 4 * 1024 * 1024, 8 * 1024 * 1024]
    assert seen and all(issubclass(t, Path) and exists for t, exists in seen)


def test_copy_old_bridge_message(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            archive(e.bridge)
            e.bridge.unknown_ops.add("list_dir")
            return await migrate.copy(e.ctx), e.out, e.tree()

    code, out, tree = run(go())
    assert code == 2 and out == [migrate.OLD_BRIDGE] and tree == {}


def test_copy_file_failure_continues(cfg, tmp_path):
    """Сбой чтения одного файла: 3 попытки, `failed`, остальные скопированы, код 1; новый прогон повторяет его."""
    async def go():
        async with menv(cfg, tmp_path) as e:
            archive(e.bridge)
            e.bridge.read_fails.add("Портрет.md")
            code = await migrate.copy(e.ctx)
            tries = [r["tries"] for r in e.control.migrate_rows() if r["path"] == "Портрет.md"]
            counts = e.control.migrate_counts()
            e.bridge.read_fails.clear()
            code2 = await migrate.copy(e.ctx)
            return code, tries, counts, code2, e.control.migrate_counts()

    code, tries, counts, code2, counts2 = run(go())
    assert code == 1 and tries == [3] and counts == {"done": 6, "failed": 1, "skipped": 1}
    assert code2 == 0 and counts2 == {"done": 7, "skipped": 1}


def test_copy_drive_lost_stops(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            archive(e.bridge)
            e.google.invalid_grant = True
            e.tokens.drop(OWNER)
            code = await migrate.copy(e.ctx)
            return code, e.out, e.control.drive_get(OWNER).connected

    code, out, connected = run(go())
    assert code == 1 and out[-1] == migrate.LOST and not connected


def test_copy_needs_drive(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            e.control.drive_disconnect(OWNER)
            return await migrate.copy(e.ctx), e.out, e.bridge.calls

    code, out, calls = run(go())
    assert code == 2 and out == [migrate.NO_DRIVE] and calls == []


# --- только чтение моста ------------------------------------------------------------------------------------------

def test_no_bridge_writes(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            archive(e.bridge)
            await migrate.copy(e.ctx)
            await migrate.verify(e.ctx)
            await migrate.status(e.ctx)
            _keeper_ok(e)
            await migrate.switch(e.ctx)
            await migrate.unswitch(e.ctx)
            before = len(e.bridge.calls)
            for op in ("put_text", "append", "patch", "put_file", "trash_entry", "mark", "read"):
                with pytest.raises(PermissionError):
                    await e.ctx.bridge.call(op, path="2026/2026-12-08.md", text="x")
            return e.ops(), before, len(e.bridge.calls), dict(e.bridge.files)

    ops, before, after, files = run(go())
    assert ops <= migrate.READ_OPS and {"list_dir", "read_file", "changed"} <= ops
    assert before == after  # запрещённые операции не дошли до моста
    assert files["2026/2026-12-08.md"].startswith("## 09:14")
    assert not hasattr(migrate.ReadOnlyBridge, "put_file")


# --- verify -------------------------------------------------------------------------------------------------------

async def _copied(e) -> None:
    archive(e.bridge)
    assert await migrate.copy(e.ctx) == 0
    e.out.clear()


def _problems(e) -> dict:
    return {k: v["paths"] for k, v in e.control.get_state("migrate_verify")["problems"].items()}


def test_verify_ok(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _copied(e)
            code = await migrate.verify(e.ctx)
            return code, e.control.get_state("migrate_verify"), e.out, e.google.content_reads()

    code, state, out, reads = run(go())
    assert code == 0 and state["ok"] and state["problems"] == {} and reads == []
    assert state["counts"]["old_files"] == state["counts"]["new_files"] == 7
    assert state["counts"]["skipped_google"] == 1 and out[-1] == "Сверка пройдена."


def test_verify_missing_file(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _copied(e)
            e.bridge.files["2026/2026-12-09.md"] = "## 08:00\nновое\n"
            return await migrate.verify(e.ctx), _problems(e)

    code, problems = run(go())
    assert code == 1 and problems["missing"] == ["2026/2026-12-09.md"]
    assert problems["not_copied"] == ["2026/2026-12-09.md"]


def test_verify_changed_text(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _copied(e)
            e.bridge.files["2026/2026-12-08.md"] += "ещё"
            return await migrate.verify(e.ctx), _problems(e)

    code, problems = run(go())
    assert code == 1 and problems == {"size": ["2026/2026-12-08.md"]}


def test_verify_size_mismatch_media(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _copied(e)
            e.bridge.blobs["2026/2026-12-08/1000.jpg"] += b"tail"
            return await migrate.verify(e.ctx), _problems(e)

    code, problems = run(go())
    assert code == 1 and problems == {"size": ["2026/2026-12-08/1000.jpg"]}


def test_verify_media_hash_mismatch(cfg, tmp_path):
    """Медиа той же длины, но другие байты на новой стороне: md5 журнала копии ≠ md5Checksum."""
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _copied(e)
            for f in e.google.files.values():
                if f["name"] == "1000.jpg":
                    f["content"] = b"\x00" * len(f["content"])
            return await migrate.verify(e.ctx), _problems(e)

    code, problems = run(go())
    assert code == 1 and problems == {"hash": ["2026/2026-12-08/1000.jpg"]}


def test_verify_extra_file(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _copied(e)
            local = tmp_path / "x"
            local.write_bytes(b"x")
            await e.drive.put_file("лишний.txt", "text/plain", local)
            return await migrate.verify(e.ctx), _problems(e)

    code, problems = run(go())
    assert code == 1 and problems == {"extra": ["лишний.txt"]}


def test_verify_duplicate_name_in_new_folder(cfg, tmp_path):
    """Drive допускает два файла с одним именем в папке: второй экземпляр дня в «Vetka» — `duplicate`, сверка не
    проходит, а число файлов новой стороны считает оба."""
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _copied(e)
            fid, f = next((k, v) for k, v in e.google.files.items()
                          if v["uid"] == OWNER and v["name"] == "2026-12-08.md")
            e.google.files[fid + "-dup"] = {**f, "perms": []}
            code = await migrate.verify(e.ctx)
            return code, _problems(e), e.control.get_state("migrate_verify")["counts"]

    code, problems, counts = run(go())
    assert code == 1 and problems == {"duplicate": ["2026/2026-12-08.md"]}
    assert counts["new_files"] == counts["old_files"] + 1


def test_verify_large_text_same_size_changed(cfg, tmp_path):
    """Мост не посчитал md5 текста (`md5_err`), содержимое изменено при том же размере: потоковый md5 ловит."""
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _copied(e)
            path = "Инструкция советчика.md"
            e.bridge.md5_err.add(path)
            e.bridge.files[path] = "# Инструкциё\n"  # та же длина в байтах
            assert len(e.bridge.files[path].encode()) == len("# Инструкция\n".encode())
            return await migrate.verify(e.ctx), _problems(e), [p for op, p in e.bridge.calls if op == "read_file"]

    code, problems, reads = run(go())
    assert code == 1 and problems == {"hash": ["Инструкция советчика.md"]}
    assert reads[-1]["path"] == "Инструкция советчика.md"


def test_verify_text_hash_unavailable(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _copied(e)
            e.bridge.md5_err.add("Портрет.md")
            e.bridge.read_fails.add("Портрет.md")
            return await migrate.verify(e.ctx), _problems(e)

    code, problems = run(go())
    assert code != 0 and problems == {"hash_unchecked": ["Портрет.md"]}


def test_verify_text_md5_err_same_content_ok(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _copied(e)
            e.bridge.md5_err.add("Портрет.md")
            return await migrate.verify(e.ctx)

    assert run(go()) == 0


def test_verify_report_has_no_content(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _copied(e)
            e.bridge.files["2026/2026-12-09.md"] = f"## 08:00\n{SECRET_TEXT}\n"
            await migrate.verify(e.ctx)
            await migrate.status(e.ctx)
            ids = [f["id"] for f in e.google.files.values()]
            return "\n".join(e.out), str(e.control.get_state("migrate_verify")), ids

    out, state, ids = run(go())
    for blob in (out, state):
        assert SECRET_TEXT not in blob and "Первая запись" not in blob and "1//ref" not in blob
        assert not any(re.search(rf"\b{i}\b", blob) for i in ids)
    assert "2026/2026-12-09.md" in out


# --- switch / unswitch --------------------------------------------------------------------------------------------

def _heir_email(e, uid=None) -> None:
    """LOG-38: подтверждённый адрес близкого (как «Сохранить» в мини-приложении и «Да» в чате)."""
    uid = OWNER if uid is None else uid
    e.control.heirs_propose(uid, ["near@example.org"], None)
    e.control.heirs_apply(uid, e.control.heirs_pending(uid)["id"])


def _keeper_ok(e) -> None:
    """Состояние после `migrate keeper on` и свежего ответа хранителя на сигнал с `legacy=false`; передача владельца
    готова (флаг `heirs` включён засевом, подтверждённый адрес близкого)."""
    if not e.control.heirs_ready(OWNER):
        _heir_email(e)
    e.control.set_setting("keeper_on_drive", True)
    e.control.set_state("keeper_legacy", {"legacy": False, "at": e.clock()})
    e.control.set_state("keeper_reply", {"legacy": False, "now_ms": int(e.clock() * 1000), "cron_ms": None,
                                         "at": e.clock()})


async def _verified(e) -> None:
    await _copied(e)
    assert await migrate.verify(e.ctx) == 0
    e.out.clear()


def test_switch_refuses_until_keeper_moved(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _verified(e)
            calls = len(e.bridge.calls)
            code = await migrate.switch(e.ctx)
            return code, e.out, e.control.get_setting("owner_storage"), len(e.bridge.calls) - calls

    code, out, storage, calls = run(go())
    assert code == 3 and out == [migrate.R_KEEPER] and storage is None and calls == 0


def test_switch_refuses_without_verify(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _copied(e)
            _keeper_ok(e)
            code = await migrate.switch(e.ctx)
            e.bridge.files["2026/2026-12-09.md"] = "x"
            await migrate.verify(e.ctx)  # неуспешная сверка тоже не пускает
            e.out.clear()
            code2 = await migrate.switch(e.ctx)
            return code, code2, e.out, e.control.get_setting("owner_storage")

    code, code2, out, storage = run(go())
    assert code == code2 == 3 and out == [migrate.R_VERIFY] and storage is None


def test_switch_refuses_stale_verify(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _verified(e)
            e.clock.advance(migrate.VERIFY_TTL + 1)
            _keeper_ok(e)  # ответ хранителя свежий, сверка — нет
            return await migrate.switch(e.ctx), e.out, e.control.get_setting("owner_storage")

    code, out, storage = run(go())
    assert code == 3 and out == [migrate.R_STALE] and storage is None


def test_switch_refuses_changed_after_verify(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _verified(e)
            _keeper_ok(e)
            e.bridge.clock_ms = int(e.clock() * 1000)
            e.bridge._do("append", {"path": "2026/2026-12-08.md", "text": "## 23:00\nпосле сверки"})  # день изменён
            return await migrate.switch(e.ctx), e.out, e.control.get_setting("owner_storage")

    code, out, storage = run(go())
    assert code == 3 and out == [migrate.R_CHANGED] and storage is None


def test_switch_refuses_nonempty_outbox(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _verified(e)
            _keeper_ok(e)
            db = Db(cfg.db_path)
            db.add_job("mark", {"ts_ms": 1})
            db.close()
            return await migrate.switch(e.ctx), e.out, e.control.get_setting("owner_storage")

    code, out, storage = run(go())
    assert code == 3 and out == [migrate.R_OUTBOX] and storage is None


def test_switch_refuses_days_behind_sync(cfg, tmp_path):
    """Запись ушла в старую папку после последнего Sync: `days.text` ещё без её блока — switch ждёт синхронизации."""
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _verified(e)
            _keeper_ok(e)
            db = Db(cfg.db_path)
            db.set("last_sync", 100.0)
            jid = db.add_job("append", {"entry_id": 1}, day="2026-12-09")
            db.x("UPDATE jobs SET done_at=? WHERE id=?", 200.0, jid)
            db.close()
            code = await migrate.switch(e.ctx)
            db = Db(cfg.db_path)
            db.set("last_sync", 300.0)
            db.set("sync_pending_days", ["2026-12-09"])  # Sync отложил день
            db.close()
            code2 = await migrate.switch(e.ctx)
            db = Db(cfg.db_path)
            db.set("sync_pending_days", [])
            db.close()
            code3 = await migrate.switch(e.ctx)
            return code, code2, code3, e.out, e.control.get_setting("owner_storage")

    code, code2, code3, out, storage = run(go())
    assert code == code2 == 3 and out[:2] == [migrate.R_SYNC, migrate.R_SYNC]
    assert code3 == 0 and storage == "drive"


def test_switch_ok_all_conditions(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _verified(e)
            _keeper_ok(e)
            Db(cfg.db_path).close()
            return await migrate.switch(e.ctx), e.out, e.control.get_setting("owner_storage")

    code, out, storage = run(go())
    assert code == 0 and storage == "drive" and "start log-bot" in out[0] and "unswitch" in out[0]


def test_switch_refuses_running_bot(cfg, tmp_path):
    """Бот работает (или состояние юнита неизвестно) — switch отказывает до любых обращений к мосту: запись через мост
    между проверками и рестартом не попала бы ни в сверку, ни в новую папку."""
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _verified(e)
            _keeper_ok(e)
            Db(cfg.db_path).close()
            codes = []
            for state in ("active", "activating", "deactivating", "unknown"):
                e.bot = [state]
                calls = len(e.bridge.calls)
                codes.append((await migrate.switch(e.ctx), len(e.bridge.calls) - calls))
            return codes, e.out, e.control.get_setting("owner_storage")

    codes, out, storage = run(go())
    assert codes == [(3, 0)] * 4 and out == [migrate.R_RUNNING] * 4 and storage is None


def test_switch_reverts_if_bot_started_meanwhile(cfg, tmp_path):
    """Бота запустили, пока шли проверки: он уже читает флаг «мост» — switch возвращает флаг и отказывает."""
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _verified(e)
            _keeper_ok(e)
            Db(cfg.db_path).close()
            e.bot = ["inactive", "active"]
            return await migrate.switch(e.ctx), e.out, e.control.get_setting("owner_storage")

    code, out, storage = run(go())
    assert code == 3 and out == [migrate.R_RUNNING] and storage == "bridge"


def test_switch_refuses_change_during_verify(cfg, tmp_path):
    """Правка дня в старой папке, пока идёт обход сверки (уже после листинга её папки): сверка проходит по старому
    листингу, но метка сверки — время её начала, и switch видит правку через `changed`."""
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _copied(e)
            _keeper_ok(e)
            Db(cfg.db_path).close()
            orig = e.bridge.call

            async def call(op, **params):
                result = await orig(op, **params)
                if op == "list_dir" and params.get("path") == "2026":
                    e.bridge.clock_ms = int(e.clock() * 1000)
                    e.bridge._do("append", {"path": "2026/2026-12-08.md", "text": "## 23:00\nво время сверки"})
                    e.clock.advance(migrate.CLOCK_SKEW + 300)  # обход большой папки идёт минуты
                return result

            e.bridge.call = call
            code_v = await migrate.verify(e.ctx)
            e.out.clear()
            return code_v, await migrate.switch(e.ctx), e.out, e.control.get_setting("owner_storage")

    code_v, code, out, storage = run(go())
    assert code_v == 0 and code == 3 and out == [migrate.R_CHANGED] and storage is None


def test_unswitch_back_to_bridge(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            e.control.set_setting("owner_storage", "drive")
            code = await migrate.unswitch(e.ctx)
            return code, e.out, e.control.get_setting("owner_storage"), e.bridge.calls

    code, out, storage, calls = run(go())
    assert code == 0 and storage == "bridge" and "restart log-bot" in out[0] and calls == []


def test_status_read_only(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            code = await migrate.status(e.ctx)
            return code, e.out, e.bridge.calls, e.google.requests

    code, out, calls, requests = run(go())
    assert code == 0 and calls == [] and requests == []
    assert out[0] == "Диск владельца: подключён" and out[1] == "журнал копии: пуст"
    assert out[-2] == "owner_storage=bridge, keeper_on_drive=False"
    assert out[-1] == "keeper_seen=нет, keeper_reply legacy=None, keeper_legacy=None (нет)"



# --- этап 7: keeper on|off ----------------------------------------------------------------------------------------
class Keeper:
    """Фейковый хранитель для `ctx.keeper`: пишет вызовы и состояние флага в момент вызова."""

    def __init__(self, e, status=200, reply=None, exc=None):
        self.e, self.status, self.reply, self.exc = e, status, reply, exc
        self.calls: list[tuple[str, dict, bool]] = []

    async def __call__(self, path, body):
        self.calls.append((path, body, bool(self.e.control.get_setting("keeper_on_drive", False))))
        if self.exc is not None:
            raise self.exc
        reply = self.reply if self.reply is not None else {"ok": True, "legacy": body.get("legacy")}
        return self.status, reply


def _owner_ready(e) -> None:
    """Хранитель отвечал на сигнал, флаг владельца включён (засев), подтверждён адрес близкого."""
    e.control.set_state("keeper_seen", e.clock())
    _heir_email(e)


def test_keeper_on_confirms_keeper_first(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            _owner_ready(e)
            results = []
            for k in (Keeper(e, status=404, reply={"error": "not found"}), Keeper(e, exc=TimeoutError()),
                      Keeper(e, reply={"ok": True, "legacy": True}), Keeper(e, reply={"ok": True})):
                e.ctx.keeper = k
                results.append((await migrate.keeper(e.ctx, "on"), len(k.calls),
                                e.control.get_setting("keeper_on_drive"), e.control.get_state("keeper_legacy")))
            ok = Keeper(e)
            e.ctx.keeper = ok
            code = await migrate.keeper(e.ctx, "on")
            again = await migrate.keeper(e.ctx, "on")  # повтор идемпотентен
            return results, code, again, ok.calls, e.control.get_setting("keeper_on_drive"), \
                e.control.get_state("keeper_legacy"), e.out

    results, code, again, calls, flag, confirm, out = run(go())
    assert results == [(3, 1, None, None)] * 4  # ни 404, ни таймаут, ни чужой ответ не ставят флаг
    assert code == again == 0 and flag is True and confirm["legacy"] is False
    assert calls[0] == ("/owner-legacy", {"legacy": False}, False)  # хранитель — до локального флага
    assert out[-1] == migrate.K_ON


def test_keeper_on_needs_flag_and_email(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            outs = []
            k = Keeper(e)
            e.ctx.keeper = None
            outs.append(await migrate.keeper(e.ctx, "on"))
            e.ctx.keeper = k
            outs.append(await migrate.keeper(e.ctx, "on"))  # хранитель ещё не отвечал на сигнал
            e.control.set_state("keeper_seen", e.clock() - migrate.KEEPER_TTL - 1)
            outs.append(await migrate.keeper(e.ctx, "on"))  # отвечал давно
            e.control.set_state("keeper_seen", e.clock())
            e.control.set_feature(OWNER, "heirs", False)
            outs.append(await migrate.keeper(e.ctx, "on"))
            e.control.set_feature(OWNER, "heirs", True)
            outs.append(await migrate.keeper(e.ctx, "on"))  # адресов нет
            e.control.heirs_propose(OWNER, ["near@example.org"], None)
            outs.append(await migrate.keeper(e.ctx, "on"))  # список ждёт подтверждения в чате
            refused_calls = list(k.calls)
            e.control.heirs_apply(OWNER, e.control.heirs_pending(OWNER)["id"])
            outs.append(await migrate.keeper(e.ctx, "on"))  # «Старта» близкого не нужно
            return outs, e.out, refused_calls, e.control.get_setting("keeper_on_drive")

    codes, out, calls, flag = run(go())
    assert codes == [3] * 6 + [0] and calls == [] and flag is True
    assert out == [migrate.K_CONFIG, migrate.K_SEEN, migrate.K_SEEN, migrate.K_FLAG, migrate.K_CONTACT,
                   migrate.K_CONTACT, migrate.K_ON]
    assert "до switch передача по почте не работает" in migrate.K_ON


def test_keeper_off_local_first_and_refused_after_switch(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            _owner_ready(e)
            e.ctx.keeper = Keeper(e)
            assert await migrate.keeper(e.ctx, "on") == 0
            off = Keeper(e)
            e.ctx.keeper = off
            code = await migrate.keeper(e.ctx, "off")
            flag = e.control.get_setting("keeper_on_drive")
            down = Keeper(e, exc=TimeoutError())
            e.ctx.keeper = down
            code_down = await migrate.keeper(e.ctx, "off")  # хранитель молчит — локально всё равно откат
            e.control.set_setting("owner_storage", "drive")
            e.ctx.keeper = Keeper(e)
            code_drive = await migrate.keeper(e.ctx, "off")
            return code, flag, off.calls, code_down, code_drive, e.out, e.control.get_state("keeper_legacy")

    code, flag, calls, code_down, code_drive, out, confirm = run(go())
    assert code == 0 and flag is False and calls == [("/owner-legacy", {"legacy": True}, False)]
    assert code_down == 3 and code_drive == 3 and out[-1] == migrate.K_OFF_DRIVE and confirm["legacy"] is True


def test_switch_refused_until_keeper_confirms_legacy_off(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _verified(e)
            Db(cfg.db_path).close()
            e.control.set_setting("keeper_on_drive", True)
            codes = [await migrate.switch(e.ctx)]  # флаг есть, подтверждения хранителя нет
            _keeper_ok(e)
            e.control.set_state("keeper_reply", {"legacy": True, "at": e.clock()})  # хранитель перевыложен старым
            codes.append(await migrate.switch(e.ctx))
            _keeper_ok(e)
            e.control.set_state("keeper_reply", {"legacy": False, "at": e.clock() - migrate.KEEPER_TTL - 1})
            codes.append(await migrate.switch(e.ctx))
            return codes, e.out, e.control.get_setting("owner_storage")

    codes, out, storage = run(go())
    assert codes == [3, 3, 3] and out == [migrate.R_KEEPER_LEGACY] * 3 and storage is None


def test_switch_not_refused_after_keeper_on(cfg, tmp_path):
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _verified(e)
            Db(cfg.db_path).close()
            _owner_ready(e)
            e.ctx.keeper = Keeper(e)
            assert await migrate.keeper(e.ctx, "on") == 0
            e.control.set_state("keeper_reply", {"legacy": False, "at": e.clock()})  # сигнал после keeper on
            e.out.clear()
            return await migrate.switch(e.ctx), e.out, e.control.get_setting("owner_storage")

    code, out, storage = run(go())
    assert code == 0 and storage == "drive"
    assert migrate.R_KEEPER not in out and migrate.R_KEEPER_LEGACY not in out


def test_switch_refuses_without_heirs_ready(cfg, tmp_path):
    """LOG-38: после успешного keeper on и сверки switch требует флаг `heirs` и подтверждённый адрес (`R_HEIRS`)."""
    async def go():
        async with menv(cfg, tmp_path) as e:
            await _verified(e)
            Db(cfg.db_path).close()
            _owner_ready(e)
            e.ctx.keeper = Keeper(e)
            assert await migrate.keeper(e.ctx, "on") == 0
            e.control.set_state("keeper_reply", {"legacy": False, "at": e.clock()})
            e.out.clear()
            codes = []
            e.control.set_feature(OWNER, "heirs", False)
            codes.append(await migrate.switch(e.ctx))  # флаг выключен
            e.control.set_feature(OWNER, "heirs", True)
            e.control.conn.execute("DELETE FROM heirs_emails WHERE uid=?", (OWNER,))
            codes.append(await migrate.switch(e.ctx))  # адресов нет
            _heir_email(e)
            uid, e.ctx.uid = e.ctx.uid, None
            codes.append(await migrate.switch(e.ctx))  # владелец не известен
            storage = e.control.get_setting("owner_storage")
            e.ctx.uid = uid
            codes.append(await migrate.switch(e.ctx))  # флаг и подтверждённый адрес — проходит
            return codes, e.out, storage, e.control.get_setting("owner_storage")

    codes, out, storage, after = run(go())
    assert codes == [3, 3, 3, 0] and out[:3] == [migrate.R_HEIRS] * 3
    assert storage is None and after == "drive"


def test_keeper_on_only_by_command():
    """keeper_on_drive=True пишет только `migrate keeper` — бот сам флаг не ставит (решение 22)."""
    root = Path(migrate.__file__).parent
    hits = [f.name for f in root.glob("*.py")
            if re.search(r"set_setting\(\s*\"keeper_on_drive\",\s*True", f.read_text(encoding="utf-8"))]
    assert hits == ["migrate.py"]
