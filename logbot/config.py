"""Настройки из окружения. Значения секретов никогда не логируются.

LOG-40: `BRIDGE_URL`, `BRIDGE_SECRET`, `HEIRS_CHAT_ID`, `DRIVE_FOLDER_URL` и `keep_voice` убраны вместе со старым
режимом владельца: эти переменные в `.env` больше не читаются, голос не хранится ни у кого."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from .bots import DAY, VOICE
from .persona import OWNER, Persona

DEFAULT_TZ = "Europe/Nicosia"
DEFAULT_DATA_DIR = "/home/web/log-data"


def _int_or_none(value: str | None) -> int | None:
    value = (value or "").strip()
    return int(value) if value else None


@dataclass
class Config:
    telegram_token: str = ""
    telegram_token_day: str = ""  # TELEGRAM_BOT_TOKEN_DAY: @vetka_day_bot (LOG-62); пусто — бот один, как раньше
    old_bot: bool = True  # TELEGRAM_OLD_BOT=0: @vetka_voice_bot выключен, работает только новый (LOG-62)
    owner_id: int = 0
    openai_key: str = ""
    anthropic_key: str = ""  # ANTHROPIC_API_KEY: есть вместе с openai_key — советчик на Claude (LOG-21)
    tz_name: str = DEFAULT_TZ
    telegram_poll: bool = True  # TELEGRAM_POLL=0: без опроса Telegram (бот удалён в BotFather, админка работает)
    public_host: str = "app.vetka.day"
    data_dir: Path = field(default_factory=lambda: Path(DEFAULT_DATA_DIR))
    host: str = "127.0.0.1"
    port: int = 8787
    telegram_api: str = "https://api.telegram.org"
    openai_api: str = "https://api.openai.com"
    anthropic_api: str = "https://api.anthropic.com"
    metrics_key: str = ""  # METRICS_KEY: ключ псевдонимов метрик (LOG-26 этап 2); пусто — файл metrics.key
    # LOG-26 этапы 3 и 5: Google Диск гостей и владельца через OAuth drive.file (`gdrive.py`)
    google_client_id: str = ""  # GOOGLE_CLIENT_ID; без него и секрета кнопки подключения нет, /google/* — 503
    google_client_secret: str = ""  # GOOGLE_CLIENT_SECRET
    drive_token_key: str = ""  # DRIVE_TOKEN_KEY: 64 hex-знака, шифрует refresh-токены; пусто — файл drive.key
    google_auth_url: str = "https://accounts.google.com/o/oauth2/v2/auth"
    google_token_url: str = "https://oauth2.googleapis.com/token"
    google_revoke_url: str = "https://oauth2.googleapis.com/revoke"
    google_api: str = "https://www.googleapis.com"  # Drive v3 и выгрузка (/drive/v3, /upload/drive/v3)
    google_jwks_url: str = "https://www.googleapis.com/oauth2/v3/certs"  # LOG-41: ключи подписи id_token (`oidc.py`)
    owner_guest_reset: str = ""  # OWNER_GUEST_RESET: метка одноразового сброса гостевого состояния админа №1 (LOG-47)
    picker_api_key: str = ""  # PICKER_API_KEY: браузерный ключ Picker API (LOG-39, `importer.py`); пусто — импорт с Диска выключен
    # LOG-26 этап 7: хранитель на Cloudflare — сигнал живости и передача близким (`heirs.py`); пусто — цикла нет
    keeper_url: str = ""  # KEEPER_URL: адрес Worker (https://….workers.dev)
    keeper_signal_secret: str = ""  # KEEPER_SIGNAL_SECRET: общий секрет сигнала, заголовок X-Keeper-Signal
    # LOG-26 этап 8: веб-админка на 127.0.0.1:admin_port (`admin.py`), наружу — Cloudflare Tunnel на admin_host
    admin_port: int = 8788  # ADMIN_PORT: 0 — админки нет (тесты, локальный запуск)
    admin_host: str = "mng.vetka.day"  # ADMIN_HOST: домен туннеля (Host, Origin и redirect URI входа Google)
    admin_session_key: str = ""  # ADMIN_SESSION_KEY: ключ подписи cookie и CSRF; пусто — файл admin.key
    # LOG-38: письма близким, человеку и админам через Resend (`mail.py`); без ключа или отправителя письма ждут
    resend_api_key: str = ""  # RESEND_API_KEY: ключ только на отправку
    resend_api_url: str = ""  # RESEND_API_URL: пусто — адрес по умолчанию `mail.API` (тесты — фейк)
    mail_from: str = ""  # MAIL_FROM: отправитель с подтверждённого в Resend домена, «vetka <noreply@…>»
    owner_email: str = ""  # OWNER_EMAIL: почта Google админа №1 — вход в админку и уведомления; главнее записи в `admins`
    selftest: bool = False  # LOG-76: самопроверка после запуска и раз в сутки; только на защищённой машине (`VETKA_CONFIDENTIAL=1`)
    persona: Persona = OWNER  # LOG-26 этап 4: человек ящика для текстов; у гостя — из guest_profile (box.box_config)

    @property
    def bot_tokens(self) -> dict[str, str]:
        """Включённые боты: ключ `bots` → токен (LOG-62). Один и тот же токен дважды — один бот: два опроса с одним
        токеном мешали бы друг другу. Без второго токена выключатель старого бота не действует, иначе не осталось бы
        ни одного."""
        day = self.telegram_token_day if self.telegram_token_day != self.telegram_token else ""
        out = {VOICE: self.telegram_token} if self.telegram_token and (self.old_bot or not day) else {}
        if day:
            out[DAY] = day
        return out

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.tz_name)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "log.db"

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    @property
    def metrics_key_path(self) -> Path:
        """Ключ псевдонимов метрик, если `METRICS_KEY` не задан: создаётся один раз с правами 0600 (`metrics.py`)."""
        return self.data_dir / "metrics.key"

    @property
    def drive_key_path(self) -> Path:
        """Ключ шифрования refresh-токенов Диска гостей и владельца, если `DRIVE_TOKEN_KEY` не задан: 0600, как `metrics.key`."""
        return self.data_dir / "drive.key"

    @property
    def admin_key_path(self) -> Path:
        """Ключ сессии веб-админки, если `ADMIN_SESSION_KEY` не задан: 0600, как `metrics.key` (LOG-26 этап 8)."""
        return self.data_dir / "admin.key"

    @property
    def google_redirect(self) -> str:
        """Redirect URI OAuth Google: тот же адрес должен стоять в Google Cloud (README, «Google Диск гостей и владельца»)."""
        return self.public_base + "/google/callback"

    @property
    def admin_google_redirect(self) -> str:
        """LOG-41: redirect URI входа в админку через Google — добавить к тому же клиенту OAuth в Google Cloud (README,
        «Веб-админка»)."""
        return f"https://{self.admin_host}/login/google/callback"

    @property
    def public_base(self) -> str:
        return f"https://{self.public_host}"


def load_config(env: dict[str, str] | None = None) -> Config:
    env = dict(os.environ if env is None else env)
    return Config(
        telegram_token=env.get("TELEGRAM_BOT_TOKEN", ""),
        telegram_token_day=env.get("TELEGRAM_BOT_TOKEN_DAY", "").strip(),
        old_bot=env.get("TELEGRAM_OLD_BOT", "1").strip() != "0",
        owner_id=_int_or_none(env.get("OWNER_TELEGRAM_ID")) or 0,
        openai_key=env.get("OPENAI_API_KEY", ""),
        anthropic_key=env.get("ANTHROPIC_API_KEY", ""),
        tz_name=env.get("TZ_NAME") or DEFAULT_TZ,
        telegram_poll=env.get("TELEGRAM_POLL", "1").strip() != "0",
        public_host=env.get("PUBLIC_HOST") or "app.vetka.day",
        data_dir=Path(env.get("LOG_DATA_DIR") or DEFAULT_DATA_DIR),
        port=int(env.get("PORT") or 8787),
        metrics_key=env.get("METRICS_KEY", ""),
        google_client_id=env.get("GOOGLE_CLIENT_ID", ""),
        google_client_secret=env.get("GOOGLE_CLIENT_SECRET", ""),
        drive_token_key=env.get("DRIVE_TOKEN_KEY", ""),
        picker_api_key=env.get("PICKER_API_KEY", "").strip(),
        owner_guest_reset=env.get("OWNER_GUEST_RESET", "").strip(),
        keeper_url=env.get("KEEPER_URL", ""),
        keeper_signal_secret=env.get("KEEPER_SIGNAL_SECRET", ""),
        admin_port=int(env.get("ADMIN_PORT") or 8788),
        admin_host=env.get("ADMIN_HOST") or "mng.vetka.day",
        admin_session_key=env.get("ADMIN_SESSION_KEY", ""),
        resend_api_key=env.get("RESEND_API_KEY", "").strip(),
        resend_api_url=env.get("RESEND_API_URL", "").strip(),
        mail_from=env.get("MAIL_FROM", "").strip(),
        owner_email=env.get("OWNER_EMAIL", "").strip().lower(),
        selftest=env.get("VETKA_CONFIDENTIAL") == "1",  # ставит entrypoint образа: локальный запуск денег не тратит
    )
