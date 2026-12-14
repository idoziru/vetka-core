"""Характеризация настроек: умолчания и разбор окружения (секреты — только из env)."""

from pathlib import Path
from zoneinfo import ZoneInfo

from logbot.config import DEFAULT_DATA_DIR, Config, load_config


def test_defaults_from_empty_env():
    c = load_config({})
    assert c == Config()
    assert c.owner_id == 0 and c.openai_key == "" and c.anthropic_key == ""
    assert c.data_dir == Path(DEFAULT_DATA_DIR) and c.port == 8787 and c.host == "127.0.0.1"
    assert c.tz == ZoneInfo("Europe/Nicosia")
    assert c.anthropic_api == "https://api.anthropic.com"
    assert c.openai_api == "https://api.openai.com" and c.telegram_api == "https://api.telegram.org"
    assert c.public_base == "https://vetkaapp.dimafilatov.ru"
    assert c.db_path == Path(DEFAULT_DATA_DIR) / "log.db"
    assert c.media_dir == Path(DEFAULT_DATA_DIR) / "media"
    assert not hasattr(c, "backup_repo") and not hasattr(c, "mcp_api_key")  # LOG-26 этап 5: копии и MCP нет
    for gone in ("heirs_chat_id", "drive_folder_url", "bridge_url", "bridge_secret", "keep_voice", "heirs_path"):
        assert not hasattr(c, gone), gone  # LOG-40: старого режима владельца нет


def test_values_from_env():
    c = load_config({
        "TELEGRAM_BOT_TOKEN": "T", "OWNER_TELEGRAM_ID": " 42 ", "HEIRS_CHAT_ID": "-100", "OPENAI_API_KEY": "O",
        "ANTHROPIC_API_KEY": "A", "DRIVE_FOLDER_URL": "https://d", "TZ_NAME": "Europe/Moscow",
        "PUBLIC_HOST": "log.example:9443",
        "MCP_API_KEY": "M", "BRIDGE_URL": "https://b", "BRIDGE_SECRET": "S", "LOG_DATA_DIR": "/tmp/x", "PORT": "9000",
    })
    assert (c.telegram_token, c.owner_id, c.openai_key) == ("T", 42, "O")
    assert c.anthropic_key == "A"
    assert c.tz == ZoneInfo("Europe/Moscow") and c.public_base == "https://log.example:9443"
    assert c == load_config({"TELEGRAM_BOT_TOKEN": "T", "OWNER_TELEGRAM_ID": "42", "OPENAI_API_KEY": "O",
                             "ANTHROPIC_API_KEY": "A", "TZ_NAME": "Europe/Moscow", "PUBLIC_HOST": "log.example:9443",
                             "LOG_DATA_DIR": "/tmp/x", "PORT": "9000"})  # MCP_API_KEY, HEIRS_CHAT_ID, мост — не читаются
    assert c.data_dir == Path("/tmp/x") and c.port == 9000


def test_empty_values_fall_back_to_defaults():
    c = load_config({"OWNER_TELEGRAM_ID": "", "HEIRS_CHAT_ID": "  ", "TZ_NAME": "", "PUBLIC_HOST": "",
                     "LOG_DATA_DIR": "", "PORT": ""})
    assert c.owner_id == 0 and c.tz_name == "Europe/Nicosia"
    assert c.public_host == "vetkaapp.dimafilatov.ru" and c.data_dir == Path(DEFAULT_DATA_DIR) and c.port == 8787


def test_reads_process_env_when_none(monkeypatch):
    monkeypatch.setenv("OWNER_TELEGRAM_ID", "7")
    assert load_config().owner_id == 7


def test_anthropic_api_not_from_env():
    """Адрес API Claude из окружения не читается (как openai_api): только для тестов."""
    assert load_config({"ANTHROPIC_BASE_URL": "https://evil"}).anthropic_api == "https://api.anthropic.com"


def test_google_fields():
    """LOG-26 этап 3: ключи Google и ключ токенов — из env; адреса API Google из env не читаются (только тесты)."""
    c = load_config({"GOOGLE_CLIENT_ID": "cid", "GOOGLE_CLIENT_SECRET": "csec", "DRIVE_TOKEN_KEY": "ab" * 32,
                     "GOOGLE_API": "https://evil", "GOOGLE_TOKEN_URL": "https://evil"})
    assert (c.google_client_id, c.google_client_secret, c.drive_token_key) == ("cid", "csec", "ab" * 32)
    assert c.google_api == "https://www.googleapis.com" and c.google_token_url == "https://oauth2.googleapis.com/token"
    assert c.google_auth_url == "https://accounts.google.com/o/oauth2/v2/auth"
    assert c.google_revoke_url == "https://oauth2.googleapis.com/revoke"
    assert c.drive_key_path == c.data_dir / "drive.key"
    empty = load_config({})
    assert empty.google_client_id == "" and empty.google_client_secret == "" and empty.drive_token_key == ""


def test_google_redirect_from_public_host():
    c = load_config({"PUBLIC_HOST": "vetkaapp.dimafilatov.ru:9443"})
    assert c.google_redirect == "https://vetkaapp.dimafilatov.ru:9443/google/callback"


def test_admin_fields():
    """LOG-26 этап 8: админка по умолчанию на 8788, ADMIN_PORT=0 выключает; ключ сессии — файл admin.key."""
    from logbot.config import Config

    c = load_config({})
    assert (c.admin_port, c.admin_host, c.admin_session_key) == (8788, "vetkamng.dimafilatov.ru", "")
    assert c.admin_key_path == c.data_dir / "admin.key"
    c = load_config({"ADMIN_PORT": "0", "ADMIN_HOST": "adm.example", "ADMIN_SESSION_KEY": "k"})
    assert (c.admin_port, c.admin_host, c.admin_session_key) == (0, "adm.example", "k")
    assert Config().admin_port == 8788


def test_telegram_poll_off_only_with_zero():
    """TELEGRAM_POLL=0 выключает опрос Telegram (бот удалён до переезда); пусто, `1` и прочее — опрос как обычно."""
    assert load_config({}).telegram_poll is True
    assert load_config({"TELEGRAM_POLL": "1"}).telegram_poll is True
    assert load_config({"TELEGRAM_POLL": ""}).telegram_poll is True
    assert load_config({"TELEGRAM_POLL": " 0 "}).telegram_poll is False
