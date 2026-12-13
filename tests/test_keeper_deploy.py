"""LOG-26 этап 11: в `keeper/wrangler.toml` ядра — плейсхолдеры, `deploy.sh` подставляет аккаунт и KV из файла
закрытой части во временный `wrangler.deploy.toml` и удаляет его. Wrangler и curl подменены, сети нет."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

KEEPER = Path(__file__).resolve().parents[1] / "keeper"
FIXTURES = Path(__file__).resolve().parent / "fixtures"
ACC, KV = "a" * 32, "b" * 32

FAKE_NPX = """#!/usr/bin/env bash
# подменённый `npx --yes wrangler@… <args>`: пишет аргументы и копию конфига, отвечает как wrangler
shift 2
echo "$*" >> "$LOG"
cfg=""
if [ "$1" = "--config" ]; then cfg="$2"; shift 2; fi
[ -n "$cfg" ] && cp "$cfg" "$LOG.config"
case "$1" in
  deploy) echo "Deployed https://log-keeper.test.workers.dev" ;;
  secret) cat > /dev/null ;;
  kv) [ "$2 $3" = "namespace list" ] && echo '[{"title":"log-keeper","id":"%s"}]' ;;
esac
exit 0
""" % KV


def _env(tmp_path: Path, env_file: Path) -> dict:
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "npx").write_text(FAKE_NPX)
    (bin_ / "curl").write_text("#!/usr/bin/env bash\ncat > /dev/null\n")
    for f in bin_.iterdir():
        f.chmod(0o755)
    return {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "LOG": str(tmp_path / "wrangler.log"),
            "KEEPER_ENV": str(env_file), "KEEPER_TEXTS_FILE": str(FIXTURES / "behavior" / "keeper.json"),
            "KEEPER_TEXTS_LOCK": str(FIXTURES / "behavior.lock")}


def _keeper(tmp_path: Path) -> Path:
    k = tmp_path / "keeper"
    shutil.copytree(KEEPER, k, ignore=shutil.ignore_patterns("node_modules", ".wrangler", ".secrets.env"))
    # тесты хранителя читают заглушки текстов по пути ../tests/fixtures/behavior/keeper.json — та же раскладка
    shutil.copytree(FIXTURES / "behavior", tmp_path / "tests" / "fixtures" / "behavior")
    names = ("KEEPER_BOT_TOKEN", "OWNER_TELEGRAM_ID", "TG_WEBHOOK_SECRET", "KEEPER_SIGNAL_SECRET")
    (k / ".secrets.env").write_text("".join(f"{n}=test-{i}\n" for i, n in enumerate(names)))
    return k


def test_wrangler_toml_has_only_placeholders():
    t = (KEEPER / "wrangler.toml").read_text()
    assert 'account_id = "<CF_ACCOUNT_ID>"' in t and 'id = "<KEEPER_KV_ID>"' in t


@pytest.mark.skipif(shutil.which("node") is None, reason="нужен node для шага тестов хранителя")
def test_deploy_renders_temp_config(tmp_path):
    k = _keeper(tmp_path)
    env_file = tmp_path / "keeper.env"
    env_file.write_text(f"CF_ACCOUNT_ID={ACC}\nKEEPER_KV_ID={KV}\n")
    r = subprocess.run(["bash", str(k / "deploy.sh")], env=_env(tmp_path, env_file), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-500:]
    cfg = (tmp_path / "wrangler.log.config").read_text()
    assert f'account_id = "{ACC}"' in cfg and f'id = "{KV}"' in cfg and "<" not in cfg.split("[triggers]")[0]
    log = (tmp_path / "wrangler.log").read_text().splitlines()
    assert all("--config wrangler.deploy.toml" in line for line in log)
    # LOG-40: четыре секрета, секретов старой ветки владельца (группа, мост, ссылка на папку) нет
    put = [line.split()[-1] for line in log if " secret put " in f" {line} "]
    assert put == ["KEEPER_BOT_TOKEN", "OWNER_TELEGRAM_ID", "TG_WEBHOOK_SECRET", "KEEPER_SIGNAL_SECRET"]
    assert not (k / "wrangler.deploy.toml").exists()  # временный конфиг удалён
    assert "<CF_ACCOUNT_ID>" in (k / "wrangler.toml").read_text()  # исходник не тронут
    assert ACC not in r.stdout + r.stderr and "test-" not in r.stdout + r.stderr
    # закрытые тексты (этап 11): переменная KEEPER_TEXTS — JSON строкой, байт в байт как файл, сверенный с lock
    import json
    import tomllib

    texts = tomllib.loads(cfg)["vars"]["KEEPER_TEXTS"]
    assert texts == (FIXTURES / "behavior" / "keeper.json").read_text(encoding="utf-8") and json.loads(texts)


def test_deploy_without_account_explains(tmp_path):
    k = _keeper(tmp_path)
    r = subprocess.run(["bash", str(k / "deploy.sh")], env=_env(tmp_path, tmp_path / "missing.env"),
                       capture_output=True, text=True)
    assert r.returncode == 1 and "CF_ACCOUNT_ID" in r.stderr and not (tmp_path / "wrangler.log").exists()


@pytest.mark.skipif(shutil.which("node") is None, reason="нужен node для шага тестов хранителя")
def test_deploy_creates_kv_id_in_env_file(tmp_path):
    k = _keeper(tmp_path)
    env_file = tmp_path / "keeper.env"
    env_file.write_text(f"CF_ACCOUNT_ID={ACC}\n")
    r = subprocess.run(["bash", str(k / "deploy.sh")], env=_env(tmp_path, env_file), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-500:]
    assert f"KEEPER_KV_ID={KV}" in env_file.read_text() and f"CF_ACCOUNT_ID={ACC}" in env_file.read_text()
    assert f'id = "{KV}"' in (tmp_path / "wrangler.log.config").read_text()


def test_deploy_refuses_texts_not_in_lock(tmp_path):
    """Тексты хранителя не совпали с behavior.lock — выход до тестов, входа и выкладки, wrangler не вызывался."""
    k = _keeper(tmp_path)
    env_file = tmp_path / "keeper.env"
    env_file.write_text(f"CF_ACCOUNT_ID={ACC}\nKEEPER_KV_ID={KV}\n")
    bad = tmp_path / "keeper.json"
    bad.write_text((FIXTURES / "behavior" / "keeper.json").read_text(encoding="utf-8") + " ")
    env = {**_env(tmp_path, env_file), "KEEPER_TEXTS_FILE": str(bad)}
    r = subprocess.run(["bash", str(k / "deploy.sh")], env=env, capture_output=True, text=True)
    assert r.returncode == 1 and "behavior.lock" in r.stderr and not (tmp_path / "wrangler.log").exists()
