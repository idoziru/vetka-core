"""Общий `control.db` (LOG-26 этапы 1–12): люди и ящики, допуск, согласие, настройки, общий стоп, `tg_offset`, метрики.

Один файл `data_dir/control.db` на процесс, рядом с `log.db` владельца. Данные дневника сюда не попадают: у каждого
человека свой ящик (`box.py`) со своей SQLite. Здесь только то, что нужно до выбора ящика:
- `people` — id Telegram, роль (`owner` | `guest`), каталог ящика от `data_dir` и статус. У владельца `box_dir = "."`:
  его ящик — прежний `log-data/log.db` без переноса и без смены схемы. У гостя `users/<uuid4>`: строку создаёт
  `add_guest` в момент допуска (этап 8, `box.Registry.admit` — онбординг `done`, снятие стопа, старт процесса);
- `invites` — заготовка этапа 1, пустая; её заменили `allow` и `applications` (этап 2). Таблица не удаляется:
  схема только растёт;
- `allow` (этап 2) — список допуска по никам: ник (`lower()`, без @) и Telegram id, привязанный при первом `/start`;
- `applications` (этап 2) — заявки по `/start apply`: одна на человека, слово-псевдоним (владелец видит только его),
  статус `pending` | `approved` | `declined`;
- `guest_profile` (этап 2) — допущенный гость до ящика: шаг согласия и онбординга, версия и время согласия
  (`CONSENT_VERSION`), страна, имя, род, часовой пояс;
- `event_who`, `events` (этап 2, метрики LOG-33) — поток событий по псевдониму `who` (HMAC от id, `metrics.py`)
  без календарных дат, имён и текста; пишет только `metrics.Metrics.track`;
- `drive`, `drive_oauth` (этап 3, `gdrive.py`) — Google Диск гостя и, с этапа 5, владельца: статус `connected` | `disconnected`, refresh-токен
  только зашифрованным (`refresh_enc`, AES-GCM ключом вне базы), id папки «Vetka»; одноразовые nonce подписанного
  state OAuth со сроком (не больше `MAX_NONCES` живых на человека). Access-токен в базе не хранится. Шаг онбординга
  (`guest_profile.step`) от Диска не зависит;
- `guest_spend`, `guest_limit` (этап 4, `limits.py`) — трата гостя по месяцам UTC и состояние его лимита: продления
  месяца, отметка предупреждения 80 %, липкий блок `blocked_at` (снимает только `/extend`), отметки текстов блока,
  потолка гостей и просьбы продлить, слово для просьбы, если заявки нет (`limit_word`). `forget` стирает и их;
- `migrate_files` (этап 5, `migrate.py`) — журнал копии архива владельца из старой папки (мост) в папку «Vetka»
  нового подключения: путь, размер, md5, состояние; содержимого и текста записей нет;
- `features` (этап 6) — флаги функций на человека: `uid`, ключ из `FEATURES`, `enabled`, время смены. Нет строки —
  значение по умолчанию из `FEATURES`. Сейчас флаг один: `heirs` («Оставить дневник близким»), по умолчанию выключен
  у всех; включает и выключает сам человек в мини-приложении. У владельца он управляет рубильником (`switch.Switch`):
  `ensure_owner` при каждом старте засевает его включённым (`INSERT OR IGNORE`), поэтому поведение владельца после
  выкладки не меняется, а его выбор «выкл» повторный старт не сбрасывает. `forget` стирает и его;
- `heirs_contact` (этап 7, `heirs.py`) — один близкий на человека: статус `pending` | `confirmed` | `blocked`,
  sha256 одноразового токена приглашения и его срок (сам токен не хранится), Telegram id близкого после «Старта»
  (имени и ника нет), отметка «человек заблокировал vetka» и отметки шагов передачи (`warn14_for`, `warn3_for`,
  `warn3_at`, `fired_for`, `fired_at`; `*_for` — значение срока хранителя в мс). Отметка срабатывания ставится
  условным `UPDATE` до открытия папки — повтор не даёт второй передачи. `forget` человека стирает его строку,
  `forget` близкого снимает связь у человека (статус `pending`, без близкого);
- `broadcasts` (этап 8) — журнал рассылок из веб-админки: время, вид адресатов (`all` | `list`), сколько
  получателей, отправлено, заблокировали (403), ошибки. Текста, ников, слов и id нет;
- `deletions` (этап 10, `erase.py`) — просьба человека удалить его данные: когда попросил и срок `due_at`
  (через `ERASE_DELAY` = 7 суток). Пока строка есть, гость не допущен (`guest_ready`, `admitted`, `ready_guests`):
  ящик спит, апдейты идут в шлюз. В срок `erase_final` одной транзакцией стирает все строки человека, сворачивает
  его трату в обезличенный `guest_spend(uid=0)` и удаляет строку `people` гостя и саму просьбу. Владельца эта
  таблица не касается: `erase_request` ему строку не создаёт, `erase_final` удаляет `people` только с `role='guest'`;
- `feedback_requests`, `feedback_asks` (этап 12, `feedback.py`) — запрос отзыва из веб-админки и вопрос каждому
  адресату. В запросе — номер («запрос №N»), время, текст вопроса владельца, вид адресатов и счётчики (доставлено,
  заблокировали, ошибки) и срок приёма ответов `closes_at` (7 суток). В строке адресата — uid, `message_id` вопроса и
  ForceReply-подсказки, окно ответа `wait_until`, статус `sent` | `declined` | `answered` и сам ответ гостя текстом с
  датой до дня (`answered_on`, пояс владельца) и случайным `shuffle` для порядка. Uid нужен только для замены ответа и
  стирания: функции чтения для админки (`feedback_answers`) отдают текст и день, без uid и порядка ответов. Ответы
  ожидающих удаления скрыты; `forget` и `erase_final` стирают строки человека, запрос со счётчиками остаётся
  (агрегат без uid). Ответ очищается через `KEEP_DAYS` дней, запрос со строками — через 30 суток после `closes_at`
  (`feedback_purge`) или раньше кнопкой владельца в админке (`feedback_delete`);
- `settings` — JSON-значения; `stop` (общий стоп) по умолчанию включён: нет ключа — значит включён; с этапа 8 его
  меняет только владелец явным действием в веб-админке (`set_stop`). Этап 8: `guest_month_usd`, `pool_month_usd` —
  лимит гостя и потолок гостей (`limits.guest_month`, `limits.pool_month`; нет ключа — $20 и $100). При общем стопе
  ящик есть только у владельца; апдейты остальных принимает шлюз допуска (`access.py`). Этап 5: `owner_storage`
  (`bridge` | `drive`, нет ключа — `bridge`: куда пишет ящик владельца, читает `box.build_box` при старте) и
  `keeper_on_drive` (этап 7: владелец перешёл на общую передачу близким через хранителя; ставит только команда
  `python -m logbot.migrate keeper on` после подтверждения хранителя, без него `migrate switch` отказывает);
- `state` — `tg_offset` опроса Telegram, флаг однократного переноса `tg_offset_migrated` и `gate_last_update`
  (последний апдейт, обработанный шлюзом допуска); этап 5 — `migrate_listed_at` и `migrate_verify` (итог последней
  сверки: `ok`, `at`, счётчики и пути проблем без содержимого); этап 7 — `keeper_seen` (последний ответ хранителя
  протоколом v2), `keeper_reply` (`legacy`, `now_ms`, `cron_ms`, `at` последнего ответа на сигнал, без действий)
  и `keeper_legacy` (подтверждение хранителя на `migrate keeper on|off`).

Переходы допуска — условный `UPDATE … WHERE` с проверкой `rowcount`: двойное нажатие или повтор после рестарта
второй раз ничего не делает. Гость допускается в ящик (`admitted`, `add_guest`) только с согласием текущей версии
и пройденным онбордингом.

`migrate_offset` переносит `tg_offset` из `state` в `log.db` владельца один раз и идемпотентно. Ключ в `log.db`
не удаляется: опрос (`box.Poller`) продолжает зеркалить туда то же значение, чтобы откат на прошлый коммит
не переобработал апдейты (README, «Откат»).
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .db import _Tx

SCHEMA = """
CREATE TABLE IF NOT EXISTS people (
    uid INTEGER PRIMARY KEY,                    -- id Telegram
    role TEXT NOT NULL CHECK (role IN ('owner', 'guest')),
    box_dir TEXT NOT NULL,                      -- от data_dir: "." у владельца, users/<uuid4> у гостя
    status TEXT NOT NULL DEFAULT 'active',      -- active | inactive
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS invites (            -- заготовка этапа 1, пустая: её заменили allow и applications
    code TEXT PRIMARY KEY,
    created_at REAL NOT NULL,
    used_by INTEGER,
    used_at REAL
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS allow (              -- список допуска по никам (этап 2)
    nick TEXT PRIMARY KEY,                      -- lower(), без @
    uid INTEGER UNIQUE,                         -- NULL, пока человек не нажал /start
    added_at REAL NOT NULL,
    bound_at REAL
);
CREATE TABLE IF NOT EXISTS applications (       -- заявки по /start apply (этап 2)
    uid INTEGER PRIMARY KEY,                    -- одна заявка на человека
    word TEXT NOT NULL UNIQUE,                  -- слово-псевдоним: владелец видит только его
    status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'declined')),
    created_at REAL NOT NULL,
    notified_at REAL,                           -- уведомление владельцу дошло
    decided_at REAL
);
CREATE TABLE IF NOT EXISTS guest_profile (      -- допущенный гость: согласие и онбординг (этап 2)
    uid INTEGER PRIMARY KEY,
    via TEXT NOT NULL CHECK (via IN ('nick', 'apply')),
    step TEXT NOT NULL,                         -- consent | country | country_text | name | name_text | gender | tz | tz_pick | done
    consent_version TEXT,
    consent_at REAL,
    country TEXT,
    name TEXT,
    gender TEXT CHECK (gender IN ('m', 'f', 'n')),
    tz TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS event_who (          -- метрики LOG-33: точка отсчёта day_n и счётчик seq
    who TEXT PRIMARY KEY,                       -- HMAC от id, не id
    t0 REAL NOT NULL,
    last_seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS events (             -- метрики LOG-33: поток событий без дат, имён и текста
    who TEXT NOT NULL,
    seq INTEGER NOT NULL,
    day_n INTEGER NOT NULL,
    hour_bucket TEXT NOT NULL CHECK (hour_bucket IN ('night', 'morning', 'day', 'evening', 'unknown')),
    kind TEXT NOT NULL,
    props TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (who, seq)
);
CREATE TABLE IF NOT EXISTS drive (              -- Google Диск гостя и владельца (этапы 3, 5)
    uid INTEGER PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('connected', 'disconnected')),
    refresh_enc BLOB,                           -- nonce12 || AES-GCM(refresh); NULL после отключения
    folder_id TEXT,                             -- папка «Vetka» в корне Диска гостя
    connected_at REAL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS drive_oauth (        -- одноразовые nonce state OAuth (этап 3)
    nonce TEXT PRIMARY KEY,
    uid INTEGER NOT NULL,
    exp REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS guest_spend (        -- этап 4: трата гостя по месяцам UTC (сумма usd строк usage его ящика)
    uid INTEGER NOT NULL,
    month TEXT NOT NULL,                        -- YYYY-MM по UTC
    usd REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (uid, month)
);
CREATE TABLE IF NOT EXISTS guest_limit (        -- этап 4: продления, предупреждение, блок, просьба продлить
    uid INTEGER PRIMARY KEY,
    month TEXT NOT NULL,                        -- месяц UTC, к которому относятся extensions и warned
    extensions INTEGER NOT NULL DEFAULT 0,
    warned INTEGER NOT NULL DEFAULT 0,          -- предупреждение 80 % ушло на текущем уровне лимита
    blocked_at REAL,                            -- «демо-доступ закончился»: держится до /extend (липкий)
    notified_at REAL,                           -- текст блока отправлен
    pool_month TEXT,                            -- месяц, в котором гость получил текст об общем потолке
    short_at REAL,                              -- последний полный текст лимита в ответ на сообщение (раз в 24 ч)
    ask_at REAL,                                -- последняя просьба продлить (раз в 24 ч)
    word TEXT UNIQUE                            -- слово для просьбы, если заявки нет (гость по нику)
);
CREATE TABLE IF NOT EXISTS migrate_files (      -- этап 5: журнал копии архива владельца (migrate.py), без содержимого
    path TEXT PRIMARY KEY,                      -- путь от корня старой папки (как на новом Диске)
    mime TEXT,
    size INTEGER,                               -- размер в старой папке по последнему листингу
    md5 TEXT,                                   -- md5 скопированных байтов (после done); до копии — md5 текста от моста
    src_ms INTEGER,                             -- время изменения в старой папке
    state TEXT NOT NULL,                        -- listed | done | failed | skipped (файлы Google)
    new_id TEXT,                                -- fileId копии в папке «Vetka»
    tries INTEGER NOT NULL DEFAULT 0,
    at REAL
);
CREATE TABLE IF NOT EXISTS features (           -- этап 6: флаги функций на человека; нет строки — FEATURES[key]
    uid INTEGER NOT NULL,
    key TEXT NOT NULL,
    enabled INTEGER NOT NULL,                   -- 1 | 0
    updated_at REAL NOT NULL,
    PRIMARY KEY (uid, key)
);
CREATE TABLE IF NOT EXISTS heirs_contact (      -- этап 7: один близкий на человека (heirs.py)
    uid INTEGER PRIMARY KEY,                    -- человек (гость или владелец)
    status TEXT NOT NULL CHECK (status IN ('pending', 'confirmed', 'blocked')),
    token_hash TEXT UNIQUE,                     -- sha256 токена приглашения; NULL после «Старта»
    token_exp REAL,
    contact_id INTEGER,                         -- Telegram id близкого; NULL, пока не подтвердил
    created_at REAL NOT NULL,
    confirmed_at REAL,
    updated_at REAL NOT NULL,
    person_blocked_at REAL,                     -- человек заблокировал vetka (403 на предупреждении или проверке)
    warn14_for REAL, warn3_for REAL, warn3_at REAL, fired_for REAL, fired_at REAL
);
CREATE TABLE IF NOT EXISTS broadcasts (         -- этап 8: журнал рассылок из админки, без текста, ников, слов и id
    at REAL NOT NULL,
    target TEXT NOT NULL CHECK (target IN ('all', 'list')),
    recipients INTEGER NOT NULL,
    sent INTEGER NOT NULL,
    blocked INTEGER NOT NULL,                   -- 403: заблокировал бота или удалил аккаунт
    failed INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS deletions (          -- этап 10: просьба удалить человека (erase.py)
    uid INTEGER PRIMARY KEY,
    requested_at REAL NOT NULL,
    due_at REAL NOT NULL                        -- requested_at + ERASE_DELAY
);
CREATE TABLE IF NOT EXISTS feedback_requests (  -- этап 12: запрос отзыва из админки; без ников и id
    id INTEGER PRIMARY KEY AUTOINCREMENT,       -- «запрос №N»
    at REAL NOT NULL,
    text TEXT NOT NULL,                         -- вопрос владельца
    target TEXT NOT NULL CHECK (target IN ('all', 'list')),
    recipients INTEGER NOT NULL,
    sent INTEGER NOT NULL DEFAULT 0,
    blocked INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    closes_at REAL NOT NULL                     -- at + 7 сут: приём ответов
);
CREATE TABLE IF NOT EXISTS feedback_asks (      -- этап 12: вопрос человеку и его ответ; стирается с человеком
    request_id INTEGER NOT NULL,
    uid INTEGER NOT NULL,
    message_id INTEGER NOT NULL,                -- сообщение с вопросом в чате человека
    prompt_id INTEGER,                          -- ForceReply-подсказка после «Ответить»
    wait_until REAL,                            -- окно ответа без reply; NULL — закрыто
    status TEXT NOT NULL DEFAULT 'sent' CHECK (status IN ('sent', 'declined', 'answered')),
    answer TEXT,                                -- текст или расшифровка; NULL после очистки
    answered_on TEXT,                           -- YYYY-MM-DD в поясе владельца, без времени
    shuffle INTEGER,                            -- случайный порядок ответов в админке
    PRIMARY KEY (request_id, uid)
);
CREATE INDEX IF NOT EXISTS feedback_asks_msg ON feedback_asks(uid, message_id);
"""

OWNER_DIR = "."
GUEST_DIR = re.compile(r"users/[0-9a-f]{32}")
CONSENT_VERSION = "2026-12-13"  # редакция политики vetka.dimafilatov.ru/privacy, на которую соглашается гость
ERASE_DELAY = 7 * 86400  # этап 10: с от просьбы удалить данные до стирания; до срока человек может передумать
GONE_UID = 0  # этап 10: `guest_spend` удалённых людей — обезличенной строкой uid=0, пул месяца не освобождается
MAX_PENDING = 20  # ожидающих заявок одновременно: сверх лимита заявка не создаётся, владельцу ничего не уходит
NICK = re.compile(r"[a-z0-9_]{5,32}")
PROFILE_FIELDS = ("country", "name", "gender", "tz")
WORD_TRIES = 5
MAX_NONCES = 5  # живых nonce OAuth на человека: при выдаче нового старые сверх лимита стираются
FEATURES = {"heirs": False}  # этап 6: допустимые флаги и значения по умолчанию («Оставить дневник близким» — выкл)
HEIRS_INVITE_TTL = 7 * 86400  # этап 7: срок ссылки-приглашения близкого, с


@dataclass(frozen=True)
class Person:
    uid: int
    role: str
    box_dir: str
    status: str

    @property
    def owner(self) -> bool:
        return self.role == "owner"


@dataclass(frozen=True)
class Application:
    uid: int
    word: str
    status: str
    created_at: float
    notified_at: float | None
    decided_at: float | None


@dataclass(frozen=True)
class DriveLink:
    uid: int
    status: str
    refresh_enc: bytes | None
    folder_id: str | None

    @property
    def connected(self) -> bool:
        return self.status == "connected" and bool(self.refresh_enc)


@dataclass(frozen=True)
class Profile:
    uid: int
    via: str
    step: str
    consent_version: str | None
    consent_at: float | None
    country: str | None
    name: str | None
    gender: str | None
    tz: str | None


def safe_box_dir(box_dir: str) -> bool:
    """Каталог ящика только «.» или `users/<uuid4 hex>`: строка из БД не уводит путь за пределы `data_dir`."""
    return box_dir == OWNER_DIR or bool(GUEST_DIR.fullmatch(box_dir))


def norm_nick(s: Any) -> str | None:
    """Ник из команды владельца или из `from.username`: без @ и `t.me/`, `lower()`; не похоже на ник — None."""
    if not isinstance(s, str):
        return None
    s = re.sub(r"^(https?://)?(www\.)?(t|telegram)\.me/", "", s.strip(), flags=re.IGNORECASE)
    s = s.removeprefix("@").lower()
    return s if NICK.fullmatch(s) else None


def norm_word(s: Any) -> str:
    """Слово-псевдоним из команды владельца: без кавычек, `lower()`, «ё» → «е»."""
    return str(s or "").strip().strip("«»\"'").lower().replace("ё", "е")


class FeatureFlags:
    """Флаги одного человека для мини-приложения (этап 6): uid берётся из ящика, а не из запроса."""

    def __init__(self, control: "Control", uid: int):
        self.control = control
        self.uid = uid

    def get(self) -> dict[str, bool]:
        return self.control.flags(self.uid)

    def on(self, key: str) -> bool:
        return self.control.feature(self.uid, key)

    def set(self, key: str, on: bool) -> bool:
        return self.control.set_feature(self.uid, key, on)


class Control:
    def __init__(self, path: str | Path, clock: Callable[[], float] = time.time):
        self.clock = clock
        self.conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    # --- люди -----------------------------------------------------------------------------------
    def ensure_owner(self, uid: int) -> None:
        """Владелец из `OWNER_TELEGRAM_ID`: его ящик — `data_dir` («.»). Сменился id — прежняя строка владельца
        становится `inactive` (ящик тот же: `log.db` один).

        Этап 6: флаг `heirs` владельца засевается включённым, если строки ещё нет. До этапа рубильник у владельца
        работал всегда, поэтому «вкл» — его текущее состояние. Выбор «выкл» повтор не трогает."""
        with _Tx(self.conn):
            self.conn.execute("UPDATE people SET status='inactive' WHERE role='owner' AND uid != ?", (uid,))
            self.conn.execute(
                "INSERT INTO people(uid, role, box_dir, status, created_at) VALUES(?, 'owner', ?, 'active', ?) "
                "ON CONFLICT(uid) DO UPDATE SET role='owner', box_dir=excluded.box_dir, status='active'",
                (uid, OWNER_DIR, self.clock()))
            self.conn.execute("INSERT OR IGNORE INTO features(uid, key, enabled, updated_at) VALUES(?, 'heirs', 1, ?)",
                              (uid, self.clock()))

    def add_guest(self, uid: int) -> str:
        """Гость с ящиком `users/<uuid4>` (этап 8: вызывает `box.Registry.admit`). Уже есть — каталог без изменений.
        Этап 2: без согласия текущей версии и пройденного онбординга — `ValueError`, ящик не создаётся."""
        row = self.conn.execute("SELECT box_dir FROM people WHERE uid=?", (uid,)).fetchone()
        if row is not None:
            return row["box_dir"]
        if not self.guest_ready(uid):
            raise ValueError("guest not ready")
        box_dir = f"users/{uuid.uuid4().hex}"
        self.conn.execute("INSERT INTO people(uid, role, box_dir, status, created_at) VALUES(?, 'guest', ?, 'active', ?)",
                          (uid, box_dir, self.clock()))
        return box_dir

    def person(self, uid: Any) -> Person | None:
        if type(uid) is not int:
            return None
        row = self.conn.execute("SELECT uid, role, box_dir, status FROM people WHERE uid=?", (uid,)).fetchone()
        return Person(row["uid"], row["role"], row["box_dir"], row["status"]) if row else None

    def people(self) -> list[Person]:
        """Активные люди, владелец первым."""
        rows = self.conn.execute("SELECT uid, role, box_dir, status FROM people WHERE status='active' "
                                 "ORDER BY role != 'owner', created_at, uid").fetchall()
        return [Person(r["uid"], r["role"], r["box_dir"], r["status"]) for r in rows]

    def owner_uid(self) -> int | None:
        """Id активного владельца — адрес уведомлений о заявках (шлюз допуска не знает `Config` владельца)."""
        row = self.conn.execute("SELECT uid FROM people WHERE role='owner' AND status='active'").fetchone()
        return row["uid"] if row else None

    def stopped(self) -> bool:
        """Общий стоп: по умолчанию включён."""
        return self.get_setting("stop", True) is not False

    def set_stop(self, on: bool) -> None:
        """Общий стоп вкл/выкл (этап 8): только явное действие владельца в веб-админке; при старте не вызывается."""
        self.set_setting("stop", bool(on))

    def ready_guests(self) -> list[int]:
        """Гости с согласием текущей версии и пройденным онбордингом (этап 8: допуск на ходу и рассылка). Этап 10:
        без тех, кто попросил удалить данные."""
        rows = self.conn.execute("SELECT uid FROM guest_profile WHERE step='done' AND consent_version=? "
                                 "AND uid NOT IN (SELECT uid FROM deletions) "
                                 "ORDER BY created_at, uid", (CONSENT_VERSION,)).fetchall()
        owner = self.owner_uid()
        return [r["uid"] for r in rows if r["uid"] != owner]

    def admitted(self, uid: Any) -> bool:
        """Владелец допущен всегда; гость — только активный, при выключенном общем стопе и (этап 2) с согласием
        текущей версии и пройденным онбордингом; этап 10 — и без просьбы удалить данные (`guest_ready`)."""
        p = self.person(uid)
        if p is None or p.status != "active":
            return False
        return p.owner or (not self.stopped() and self.guest_ready(uid))

    # --- допуск по нику (этап 2) ----------------------------------------------------------------
    def allow_add(self, nick: str) -> str:
        """→ `added` | `exists`. Ник уже нормализован (`norm_nick`)."""
        cur = self.conn.execute("INSERT OR IGNORE INTO allow(nick, added_at) VALUES(?, ?)", (nick, self.clock()))
        return "added" if cur.rowcount else "exists"

    def allow_remove(self, nick: str) -> str:
        """→ `removed` | `bound` (человек уже вошёл: строка остаётся; удалить себя может только сам человек —
        `/forget`, этап 10) | `missing`."""
        with _Tx(self.conn):
            row = self.conn.execute("SELECT uid FROM allow WHERE nick=?", (nick,)).fetchone()
            if row is None:
                return "missing"
            if row["uid"] is not None:
                return "bound"
            self.conn.execute("DELETE FROM allow WHERE nick=? AND uid IS NULL", (nick,))
            return "removed"

    def allow_bind(self, nick: str, uid: int) -> bool:
        """Привязать id к нику из списка: ник свободен или уже привязан к этому id. Ник занят другим id (или этот id
        уже привязан к другому нику) — False."""
        try:
            cur = self.conn.execute("UPDATE allow SET uid=?, bound_at=coalesce(bound_at, ?) "
                                    "WHERE nick=? AND (uid IS NULL OR uid=?)", (uid, self.clock(), nick, uid))
        except sqlite3.IntegrityError:
            return False
        return cur.rowcount > 0

    # --- заявки (этап 2) ------------------------------------------------------------------------
    @staticmethod
    def _app(row) -> Application | None:
        if row is None:
            return None
        return Application(row["uid"], row["word"], row["status"], row["created_at"], row["notified_at"],
                           row["decided_at"])

    def _app_of(self, uid: int) -> Application | None:
        return self._app(self.conn.execute("SELECT * FROM applications WHERE uid=?", (uid,)).fetchone())

    def apply(self, uid: int, word_fn: Callable[[set[str]], str]) -> tuple[bool, Application | None]:
        """Заявка человека → (создана сейчас, заявка). Уже есть — (False, прежняя): новая не создаётся.
        Ожидающих уже `MAX_PENDING` — (False, None). `word_fn(занятые слова)` даёт слово; коллизия — новая попытка."""
        with _Tx(self.conn):
            old = self._app_of(uid)
            if old is not None:
                return False, old
            pending = self.conn.execute("SELECT count(*) FROM applications WHERE status='pending'").fetchone()[0]
            if pending >= MAX_PENDING:
                return False, None
            taken = {r[0] for r in self.conn.execute(  # этап 4: и слова просьб продлить (`guest_limit.word`)
                "SELECT word FROM applications UNION SELECT word FROM guest_limit WHERE word IS NOT NULL")}
            for _ in range(WORD_TRIES):
                word = word_fn(taken)
                try:
                    self.conn.execute("INSERT INTO applications(uid, word, status, created_at) "
                                      "VALUES(?, ?, 'pending', ?)", (uid, word, self.clock()))
                except sqlite3.IntegrityError:
                    taken.add(word)
                    continue
                return True, self._app_of(uid)
            raise RuntimeError("no free word")

    def application(self, uid: Any) -> Application | None:
        return self._app_of(uid) if type(uid) is int else None

    def application_by_word(self, word: str) -> Application | None:
        return self._app(self.conn.execute("SELECT * FROM applications WHERE word=?", (norm_word(word),)).fetchone())

    def pending_applications(self) -> list[Application]:
        rows = self.conn.execute("SELECT * FROM applications WHERE status='pending' ORDER BY created_at, word")
        return [self._app(r) for r in rows]

    def unnotified(self) -> list[Application]:
        rows = self.conn.execute("SELECT * FROM applications WHERE status='pending' AND notified_at IS NULL "
                                 "ORDER BY created_at")
        return [self._app(r) for r in rows]

    def mark_notified(self, uid: int) -> None:
        self.conn.execute("UPDATE applications SET notified_at=? WHERE uid=? AND notified_at IS NULL",
                          (self.clock(), uid))

    def decide(self, word: str, status: str) -> Application | None:
        """Решение по ожидающей заявке. Уже решена, стёрта или нет такой — None (двойное нажатие безопасно)."""
        if status not in ("approved", "declined"):
            raise ValueError(status)
        word = norm_word(word)
        with _Tx(self.conn):
            cur = self.conn.execute("UPDATE applications SET status=?, decided_at=? WHERE word=? AND status='pending'",
                                    (status, self.clock(), word))
            if not cur.rowcount:
                return None
            return self._app(self.conn.execute("SELECT * FROM applications WHERE word=?", (word,)).fetchone())

    def close_application(self, uid: int) -> bool:
        """Ожидающая заявка человека, которого узнали по нику, закрывается одобренной без уведомления."""
        cur = self.conn.execute("UPDATE applications SET status='approved', decided_at=? "
                                "WHERE uid=? AND status='pending'", (self.clock(), uid))
        return cur.rowcount > 0

    # --- профиль гостя: согласие и онбординг (этап 2) ---------------------------------------------
    def admit_guest(self, uid: int, via: str) -> bool:
        """Профиль на шаге согласия. Уже есть — без изменений, False."""
        now = self.clock()
        cur = self.conn.execute("INSERT OR IGNORE INTO guest_profile(uid, via, step, created_at, updated_at) "
                                "VALUES(?, ?, 'consent', ?, ?)", (uid, via, now, now))
        return cur.rowcount > 0

    def profile(self, uid: Any) -> Profile | None:
        if type(uid) is not int:
            return None
        r = self.conn.execute("SELECT * FROM guest_profile WHERE uid=?", (uid,)).fetchone()
        if r is None:
            return None
        return Profile(r["uid"], r["via"], r["step"], r["consent_version"], r["consent_at"], r["country"], r["name"],
                       r["gender"], r["tz"])

    def advance(self, uid: int, expect: str, step: str, **fields: Any) -> bool:
        """Шаг `expect` → `step` с полями профиля; шаг уже другой (двойное нажатие, старая кнопка) — False."""
        bad = set(fields) - set(PROFILE_FIELDS)
        if bad:
            raise ValueError(sorted(bad))
        sets = "".join(f", {k}=?" for k in fields)
        cur = self.conn.execute(f"UPDATE guest_profile SET step=?, updated_at=?{sets} WHERE uid=? AND step=?",
                                (step, self.clock(), *fields.values(), uid, expect))
        return cur.rowcount > 0

    def accept_consent(self, uid: int) -> bool:
        """«Принимаю»: шаг `consent` → `country`, версия и время согласия. Повтор — False."""
        now = self.clock()
        cur = self.conn.execute("UPDATE guest_profile SET step='country', consent_version=?, consent_at=?, "
                                "updated_at=? WHERE uid=? AND step='consent'", (CONSENT_VERSION, now, now, uid))
        return cur.rowcount > 0

    def reconsent(self, uid: int) -> bool:
        """Онбординг пройден, но согласие старой редакции → снова шаг `consent`."""
        cur = self.conn.execute("UPDATE guest_profile SET step='consent', updated_at=? WHERE uid=? AND step='done' "
                                "AND (consent_version IS NULL OR consent_version != ?)",
                                (self.clock(), uid, CONSENT_VERSION))
        return cur.rowcount > 0

    def guest_ready(self, uid: Any) -> bool:
        """Согласие текущей версии и пройденный онбординг. Этап 10: человек, попросивший удалить данные, не готов —
        ящик спит, Диск не подключается (`gdrive.Connect._allowed`), записи не принимаются."""
        p = self.profile(uid)
        return (p is not None and p.step == "done" and p.consent_version == CONSENT_VERSION
                and self.erase_due(uid) is None)

    def forget(self, uid: int, who: str) -> bool:
        """Всё, что этапы 2–7 хранят о человеке (профиль, заявка, ник из списка, события метрик, токен Диска и nonce
        OAuth, лимит и трата, флаги функций, его близкий; этап 12 — вопросы отзыва и его ответы), — одной транзакцией. → было ли что стирать. Если человек
        сам чей-то близкий, связь у того снимается (статус `pending`). `people` и `deletions` не трогаются. Этап 10:
        `/forget` сюда больше не ведёт — шлюз ставит просьбу (`erase_request`), а через 7 дней `erase_final` зовёт
        эту же часть внутри своей транзакции. Отзыв токена у Google — забота вызывающего (`erase.Eraser`)."""
        with _Tx(self.conn):
            return self._forget_rows(uid, who)

    def _forget_rows(self, uid: int, who: str) -> bool:
        """Тело `forget` без своей транзакции (этап 10: часть `erase_final`)."""
        n = 0
        for sql, arg in (("DELETE FROM guest_profile WHERE uid=?", uid),
                         ("DELETE FROM applications WHERE uid=?", uid),
                         ("DELETE FROM allow WHERE uid=?", uid),
                         ("DELETE FROM drive WHERE uid=?", uid),
                         ("DELETE FROM drive_oauth WHERE uid=?", uid),
                         ("DELETE FROM guest_limit WHERE uid=?", uid),
                         ("DELETE FROM guest_spend WHERE uid=?", uid),
                         ("DELETE FROM features WHERE uid=?", uid),
                         ("DELETE FROM heirs_contact WHERE uid=?", uid),
                         ("DELETE FROM feedback_asks WHERE uid=?", uid),  # этап 12: вопросы и ответы
                         ("DELETE FROM events WHERE who=?", who),
                         ("DELETE FROM event_who WHERE who=?", who)):
            n += self.conn.execute(sql, (arg,)).rowcount
        # этап 7: человек сам чей-то близкий — связь у того снимается
        n += self.conn.execute("UPDATE heirs_contact SET status='pending', contact_id=NULL, confirmed_at=NULL, "
                               "updated_at=? WHERE contact_id=?", (self.clock(), uid)).rowcount
        return n > 0

    # --- удаление человека (этап 10, `erase.py`) ---------------------------------------------------------------
    def knows(self, uid: Any, who: str) -> bool:
        """Хранится ли о человеке хоть что-то: строка `people`, профиль, заявка, ник, Диск, лимит, флаги, близкий
        (его или он сам чей-то), вопросы отзыва и ответы (этап 12), события метрик по псевдониму `who`, просьба
        удалить."""
        if type(uid) is not int:
            return False
        for sql, arg in (("SELECT 1 FROM people WHERE uid=?", uid), ("SELECT 1 FROM guest_profile WHERE uid=?", uid),
                         ("SELECT 1 FROM applications WHERE uid=?", uid), ("SELECT 1 FROM allow WHERE uid=?", uid),
                         ("SELECT 1 FROM drive WHERE uid=?", uid), ("SELECT 1 FROM drive_oauth WHERE uid=?", uid),
                         ("SELECT 1 FROM guest_limit WHERE uid=?", uid), ("SELECT 1 FROM guest_spend WHERE uid=?", uid),
                         ("SELECT 1 FROM features WHERE uid=?", uid), ("SELECT 1 FROM heirs_contact WHERE uid=?", uid),
                         ("SELECT 1 FROM heirs_contact WHERE contact_id=?", uid),
                         ("SELECT 1 FROM feedback_asks WHERE uid=?", uid),
                         ("SELECT 1 FROM deletions WHERE uid=?", uid), ("SELECT 1 FROM event_who WHERE who=?", who)):
            if self.conn.execute(sql, (arg,)).fetchone() is not None:
                return True
        return False

    def erase_request(self, uid: Any) -> float | None:
        """Просьба удалить данные → срок стирания `due_at`. Повтор возвращает прежний срок (условный `INSERT OR
        IGNORE`). Владельцу (и неверному uid) строка не создаётся — None."""
        if type(uid) is not int:
            return None
        p = self.person(uid)
        if p is not None and (p.owner or p.box_dir == OWNER_DIR):
            return None
        now = self.clock()
        self.conn.execute("INSERT OR IGNORE INTO deletions(uid, requested_at, due_at) VALUES(?, ?, ?)",
                          (uid, now, now + ERASE_DELAY))
        return self.erase_due(uid)

    def erase_due(self, uid: Any) -> float | None:
        """Срок стирания человека, если он попросил удалить данные; иначе None."""
        if type(uid) is not int:
            return None
        row = self.conn.execute("SELECT due_at FROM deletions WHERE uid=?", (uid,)).fetchone()
        return float(row["due_at"]) if row else None

    def erase_cancel(self, uid: Any) -> bool:
        """Человек передумал: просьба снимается. → была ли (двойное нажатие — False)."""
        if type(uid) is not int:
            return False
        return self.conn.execute("DELETE FROM deletions WHERE uid=?", (uid,)).rowcount > 0

    def erase_ready(self, now: float) -> list[int]:
        """Чей срок стирания наступил (`due_at <= now`), по порядку срока."""
        rows = self.conn.execute("SELECT uid FROM deletions WHERE due_at <= ? ORDER BY due_at, uid", (now,))
        return [r["uid"] for r in rows]

    def erase_final(self, uid: int, who: str) -> bool:
        """Стирание человека одной транзакцией (этап 10): трата его месяцев сворачивается в `guest_spend(uid=0)`
        (пул $100 не освобождается, сумма больше не связана с человеком), затем всё, что стирает `forget`, строка
        `people` гостя и просьба `deletions`. Владельца не трогает: роль `owner` или каталог «.» — False без
        изменений. → было ли что стирать."""
        p = self.person(uid)
        if p is not None and (p.owner or p.box_dir == OWNER_DIR):
            return False
        with _Tx(self.conn):
            self.conn.execute(
                "INSERT INTO guest_spend(uid, month, usd) SELECT ?, month, usd FROM guest_spend WHERE uid=? AND true "
                "ON CONFLICT(uid, month) DO UPDATE SET usd = usd + excluded.usd", (GONE_UID, uid))
            n = int(self._forget_rows(uid, who))
            n += self.conn.execute("DELETE FROM people WHERE uid=? AND role='guest'", (uid,)).rowcount
            n += self.conn.execute("DELETE FROM deletions WHERE uid=?", (uid,)).rowcount
            return n > 0

    # --- флаги функций (этап 6) -------------------------------------------------------------------
    def feature(self, uid: int, key: str) -> bool:
        """Флаг человека: строка есть — её значение, иначе `FEATURES[key]`. Неизвестный ключ — `KeyError`."""
        default = FEATURES[key]
        row = self.conn.execute("SELECT enabled FROM features WHERE uid=? AND key=?", (uid, key)).fetchone()
        return default if row is None else bool(row["enabled"])

    def flags(self, uid: int) -> dict[str, bool]:
        return {k: self.feature(uid, k) for k in FEATURES}

    def set_feature(self, uid: int, key: str, on: bool) -> bool:
        """Включить или выключить флаг. → было ли изменение: то же значение (в том числе значение по умолчанию без
        строки) ничего не пишет."""
        if key not in FEATURES:
            raise KeyError(key)
        with _Tx(self.conn):
            if self.feature(uid, key) == bool(on):
                return False
            cur = self.conn.execute(
                "INSERT INTO features(uid, key, enabled, updated_at) VALUES(?, ?, ?, ?) "
                "ON CONFLICT(uid, key) DO UPDATE SET enabled=excluded.enabled, updated_at=excluded.updated_at "
                "WHERE features.enabled != excluded.enabled", (uid, key, int(bool(on)), self.clock()))
            return cur.rowcount > 0

    # --- близкий человека (этап 7, `heirs.py`) ---------------------------------------------------------------------
    @staticmethod
    def _token_hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def heirs_invite(self, uid: int) -> str:
        """Новое приглашение близкого → токен (`token_urlsafe(16)`, 128 бит). В базе только его sha256 и срок
        `HEIRS_INVITE_TTL`. Прежний близкий снимается сразу (статус `pending`, без близкого): один близкий на человека.
        Отметки шагов передачи не трогаются — они привязаны к значению срока, а не к близкому."""
        token = secrets.token_urlsafe(16)
        now = self.clock()
        self.conn.execute(
            "INSERT INTO heirs_contact(uid, status, token_hash, token_exp, created_at, updated_at) "
            "VALUES(?, 'pending', ?, ?, ?, ?) ON CONFLICT(uid) DO UPDATE SET status='pending', "
            "token_hash=excluded.token_hash, token_exp=excluded.token_exp, contact_id=NULL, confirmed_at=NULL, "
            "updated_at=excluded.updated_at",
            (uid, self._token_hash(token), now + HEIRS_INVITE_TTL, now, now))
        return token

    def heirs_claim(self, token: str, contact_id: int) -> int | None:
        """«Старт» близкого по ссылке: живой токен ожидающего приглашения → связь подтверждена, токен погашен.
        → uid человека; неверный, просроченный или уже использованный токен и приглашение самого себя — None."""
        if not isinstance(token, str) or not token or type(contact_id) is not int:
            return None
        h = self._token_hash(token)
        now = self.clock()
        with _Tx(self.conn):
            row = self.conn.execute("SELECT uid FROM heirs_contact WHERE token_hash=?", (h,)).fetchone()
            if row is None:
                return None
            cur = self.conn.execute(
                "UPDATE heirs_contact SET status='confirmed', contact_id=?, confirmed_at=?, token_hash=NULL, "
                "token_exp=NULL, updated_at=? WHERE uid=? AND token_hash=? AND token_exp > ? AND status='pending' "
                "AND uid != ?", (contact_id, now, now, row["uid"], h, now, contact_id))
            return row["uid"] if cur.rowcount else None

    def heirs_contact(self, uid: Any) -> dict | None:
        if type(uid) is not int:
            return None
        row = self.conn.execute("SELECT * FROM heirs_contact WHERE uid=?", (uid,)).fetchone()
        return dict(row) if row else None

    def heirs_remove(self, uid: int) -> bool:
        """«Убрать близкого»: строка человека стирается целиком."""
        return self.conn.execute("DELETE FROM heirs_contact WHERE uid=?", (uid,)).rowcount > 0

    def heirs_block(self, uid: int, contact_id: int) -> bool:
        """Близкий заблокировал vetka (403): `confirmed` → `blocked`, передача не сработает до нового близкого."""
        cur = self.conn.execute("UPDATE heirs_contact SET status='blocked', updated_at=? "
                                "WHERE uid=? AND contact_id=? AND status='confirmed'", (self.clock(), uid, contact_id))
        return cur.rowcount > 0

    def heirs_person_blocked(self, uid: int, at: float) -> bool:
        """Человек заблокировал vetka: из сигнала хранителю он выпадает, пока снова не выйдет на связь."""
        cur = self.conn.execute("UPDATE heirs_contact SET person_blocked_at=?, updated_at=? WHERE uid=?",
                                (at, self.clock(), uid))
        return cur.rowcount > 0

    def heirs_warned(self, uid: int, step: str, life: float, at: float) -> bool:
        """Предупреждение `warn14` | `warn3` доставлено для срока `life` (мс хранителя). `warn3` отмечает и `warn14`."""
        if step == "warn14":
            sql, args = "warn14_for=?", (life,)
        elif step == "warn3":
            sql, args = "warn14_for=?, warn3_for=?, warn3_at=?", (life, life, at)
        else:
            raise ValueError(step)
        cur = self.conn.execute(f"UPDATE heirs_contact SET {sql}, updated_at=? WHERE uid=?",
                                (*args, self.clock(), uid))
        return cur.rowcount > 0

    def heirs_fire_mark(self, uid: int, life: float) -> bool:
        """Отметка срабатывания до открытия папки: только у подтверждённого близкого и только один раз на значение
        срока. → поставлена ли сейчас (повтор, второй процесс, гонка — False)."""
        cur = self.conn.execute(
            "UPDATE heirs_contact SET fired_for=?, fired_at=?, updated_at=? WHERE uid=? AND status='confirmed' "
            "AND (fired_for IS NULL OR fired_for != ?)", (life, self.clock(), self.clock(), uid, life))
        return cur.rowcount > 0

    def heirs_fire_undo(self, uid: int, life: float) -> bool:
        """Передача не состоялась (проверка или Диск отказали до отправки) — снять свою отметку, хранитель повторит."""
        cur = self.conn.execute("UPDATE heirs_contact SET fired_for=NULL, fired_at=NULL, updated_at=? "
                                "WHERE uid=? AND fired_for=?", (self.clock(), uid, life))
        return cur.rowcount > 0

    def heirs_active(self) -> list[dict]:
        """Люди, у которых передача может работать: флаг `heirs` включён и близкий подтвердил «Стартом»."""
        rows = self.conn.execute(
            "SELECT h.* FROM heirs_contact h JOIN features f ON f.uid = h.uid AND f.key = 'heirs' AND f.enabled = 1 "
            "WHERE h.status = 'confirmed' AND h.contact_id IS NOT NULL ORDER BY h.uid").fetchall()
        return [dict(r) for r in rows]

    # --- Google Диск гостя и владельца (этапы 3, 5) ----------------------------------------------------------------
    def add_oauth_nonce(self, uid: int, nonce: str, exp: float) -> None:
        """Новый nonce state; просроченные стираются у всех, живых у человека остаётся не больше `MAX_NONCES`."""
        with _Tx(self.conn):
            self.conn.execute("DELETE FROM drive_oauth WHERE exp <= ?", (self.clock(),))
            self.conn.execute("INSERT INTO drive_oauth(nonce, uid, exp) VALUES(?, ?, ?)", (nonce, uid, exp))
            self.conn.execute("DELETE FROM drive_oauth WHERE uid=? AND nonce NOT IN (SELECT nonce FROM drive_oauth "
                              "WHERE uid=? ORDER BY exp DESC LIMIT ?)", (uid, uid, MAX_NONCES))

    def oauth_nonce_alive(self, uid: int, nonce: str) -> bool:
        """Nonce ещё не потрачен и не просрочен (переход на Google, nonce не тратится)."""
        row = self.conn.execute("SELECT 1 FROM drive_oauth WHERE nonce=? AND uid=? AND exp > ?",
                                (nonce, uid, self.clock())).fetchone()
        return row is not None

    def take_oauth_nonce(self, uid: int, nonce: str) -> bool:
        """Потратить nonce один раз (callback). Повтор, чужой uid или срок вышел — False."""
        cur = self.conn.execute("DELETE FROM drive_oauth WHERE nonce=? AND uid=? AND exp > ?",
                                (nonce, uid, self.clock()))
        return cur.rowcount > 0

    def drive_get(self, uid: Any) -> DriveLink | None:
        if type(uid) is not int:
            return None
        r = self.conn.execute("SELECT uid, status, refresh_enc, folder_id FROM drive WHERE uid=?", (uid,)).fetchone()
        return DriveLink(r["uid"], r["status"], r["refresh_enc"], r["folder_id"]) if r else None

    def drive_connect(self, uid: int, refresh_enc: bytes, folder_id: str) -> bool:
        """Подключение (первое или после `disconnected`): шифротекст и папка одной строкой, статус `connected`,
        все nonce OAuth человека гасятся — старые кнопки в чате больше не ведут на Google. Условный переход:
        уже подключённый Диск не перезаписывается (иначе прежний токен, возможно другого аккаунта Google, остался бы
        жив у Google без следа у нас, и `/forget` его не отозвал бы). → был ли переход."""
        now = self.clock()
        with _Tx(self.conn):
            cur = self.conn.execute(
                "INSERT INTO drive(uid, status, refresh_enc, folder_id, connected_at, updated_at) "
                "VALUES(?, 'connected', ?, ?, ?, ?) ON CONFLICT(uid) DO UPDATE SET status='connected', "
                "refresh_enc=excluded.refresh_enc, folder_id=excluded.folder_id, connected_at=excluded.connected_at, "
                "updated_at=excluded.updated_at WHERE drive.status != 'connected'",
                (uid, refresh_enc, folder_id, now, now))
            if cur.rowcount <= 0:
                return False
            self.conn.execute("DELETE FROM drive_oauth WHERE uid=?", (uid,))
            return True

    def drive_disconnect(self, uid: int) -> bool:
        """`connected` → `disconnected`, шифротекст стирается, папка остаётся (повторное подключение найдёт её).
        → был ли переход сейчас (второй вызов — False: просьба переподключить уходит один раз)."""
        cur = self.conn.execute("UPDATE drive SET status='disconnected', refresh_enc=NULL, updated_at=? "
                                "WHERE uid=? AND status='connected'", (self.clock(), uid))
        return cur.rowcount > 0

    def drive_folder(self, uid: int, folder_id: str) -> bool:
        """Новая папка «Vetka» подключённого Диска (человек удалил прежнюю)."""
        cur = self.conn.execute("UPDATE drive SET folder_id=?, updated_at=? WHERE uid=? AND status='connected'",
                                (folder_id, self.clock(), uid))
        return cur.rowcount > 0

    # --- лимит гостя (этап 4, `limits.py`) ----------------------------------------------------------
    def spend_add(self, uid: int, month: str, usd: float) -> None:
        self.conn.execute("INSERT INTO guest_spend(uid, month, usd) VALUES(?, ?, ?) "
                          "ON CONFLICT(uid, month) DO UPDATE SET usd = usd + excluded.usd", (uid, month, usd))

    def spend_of(self, uid: int, month: str) -> float:
        row = self.conn.execute("SELECT usd FROM guest_spend WHERE uid=? AND month=?", (uid, month)).fetchone()
        return float(row["usd"]) if row else 0.0

    def spend_pool(self, month: str) -> float:
        """Сумма трат всех гостей за месяц (владелец сюда не пишет), с этапа 10 — и удалённых (`uid=0`)."""
        return float(self.conn.execute("SELECT coalesce(sum(usd), 0) FROM guest_spend WHERE month=?",
                                       (month,)).fetchone()[0])

    def limit_row(self, uid: Any, month: str) -> dict:
        """Строка лимита гостя на месяц `month`: при смене месяца продления и предупреждение обнуляются, блок
        (`blocked_at`) остаётся — он снимается только `/extend`. Нет строки — создаётся."""
        if type(uid) is not int:
            raise ValueError("uid")
        with _Tx(self.conn):
            self.conn.execute("INSERT OR IGNORE INTO guest_limit(uid, month) VALUES(?, ?)", (uid, month))
            self.conn.execute("UPDATE guest_limit SET month=?, extensions=0, warned=0 WHERE uid=? AND month != ?",
                              (month, uid, month))
            return dict(self.conn.execute("SELECT * FROM guest_limit WHERE uid=?", (uid,)).fetchone())

    def limit_peek(self, uid: Any) -> dict | None:
        """Строка лимита как есть, без создания и сдвига месяца (этап 8, админка читает без записи)."""
        row = self.conn.execute("SELECT * FROM guest_limit WHERE uid=?", (uid,)).fetchone() if type(uid) is int \
            else None
        return dict(row) if row else None

    def spenders(self, month: str) -> int:
        """Сколько гостей тратили в месяце (этап 8: суммы в админке — только при трёх и больше). Этап 10: строка
        удалённых (`uid=0`) человеком не считается."""
        return int(self.conn.execute("SELECT count(*) FROM guest_spend WHERE month=? AND usd > 0 AND uid != ?",
                                     (month, GONE_UID)).fetchone()[0])

    def open_asks(self) -> list[str]:
        """Слова открытых просьб продлить (`ask_at` не пуст до продления) — лента админки, этап 8."""
        rows = self.conn.execute(
            "SELECT coalesce(a.word, g.word) AS word FROM guest_limit g LEFT JOIN applications a ON a.uid = g.uid "
            "WHERE g.ask_at IS NOT NULL ORDER BY g.ask_at").fetchall()
        return [r["word"] for r in rows if r["word"]]

    def _limit_set(self, sql: str, *args) -> bool:
        return self.conn.execute(f"UPDATE guest_limit SET {sql}", args).rowcount > 0

    def limit_warn(self, uid: int) -> bool:
        """Предупреждение 80 % — один раз на уровне лимита."""
        return self._limit_set("warned=1 WHERE uid=? AND warned=0", uid)

    def limit_block(self, uid: int) -> bool:
        return self._limit_set("blocked_at=? WHERE uid=? AND blocked_at IS NULL", self.clock(), uid)

    def limit_notify(self, uid: int) -> bool:
        """Текст «демо-доступ закончился» — один раз на блок."""
        return self._limit_set("notified_at=? WHERE uid=? AND blocked_at IS NOT NULL AND notified_at IS NULL",
                               self.clock(), uid)

    def limit_pool_notify(self, uid: int, month: str) -> bool:
        """Текст об общем потолке — один раз в месяц на гостя."""
        return self._limit_set("pool_month=? WHERE uid=? AND (pool_month IS NULL OR pool_month != ?)",
                               month, uid, month)

    def limit_short(self, uid: int, every: float) -> bool:
        """Полный текст лимита в ответ на сообщение — не чаще раза в `every` с; иначе короткий."""
        now = self.clock()
        return self._limit_set("short_at=? WHERE uid=? AND (short_at IS NULL OR short_at <= ?)", now, uid, now - every)

    def limit_ask(self, uid: int, every: float) -> bool:
        """Просьба продлить — не чаще раза в `every` с."""
        now = self.clock()
        return self._limit_set("ask_at=? WHERE uid=? AND (ask_at IS NULL OR ask_at <= ?)", now, uid, now - every)

    def limit_ask_undo(self, uid: int, at: float) -> bool:
        """Откат отметки просьбы, если она не дошла до владельца: повторить можно сразу. Только своя отметка `at`."""
        return self._limit_set("ask_at=NULL WHERE uid=? AND ask_at=?", uid, at)

    def limit_extend(self, uid: int, month: str, asked: bool = False) -> bool:
        """Продление: +1 к продлениям месяца, блок и отметки снимаются (лимит месяца — 20 × (1 + продлений)).
        `asked` — кнопка «Продлить» под просьбой гостя: продлевает только открытую просьбу (`ask_at` не пуст, само
        продление его обнуляет), поэтому повторное нажатие той же кнопки второй раз не продлевает."""
        self.limit_row(uid, month)
        return self._limit_set("extensions = extensions + 1, warned=0, blocked_at=NULL, notified_at=NULL, "
                               "short_at=NULL, ask_at=NULL WHERE uid=? AND month=?"
                               + (" AND ask_at IS NOT NULL" if asked else ""), uid, month)

    def limit_word(self, uid: int, word_fn: Callable[[set[str]], str]) -> str:
        """Слово гостя для просьбы продлить: слово заявки, иначе своё в `guest_limit.word` (создаётся один раз)."""
        app = self._app_of(uid)
        if app is not None:
            return app.word
        with _Tx(self.conn):
            row = self.conn.execute("SELECT word FROM guest_limit WHERE uid=?", (uid,)).fetchone()
            if row is not None and row["word"]:
                return row["word"]
            taken = {r[0] for r in self.conn.execute("SELECT word FROM applications UNION "
                                                     "SELECT word FROM guest_limit WHERE word IS NOT NULL")}
            for _ in range(WORD_TRIES):
                word = word_fn(taken)
                try:
                    if self.conn.execute("UPDATE guest_limit SET word=? WHERE uid=? AND word IS NULL",
                                         (word, uid)).rowcount:
                        return word
                except sqlite3.IntegrityError:
                    taken.add(word)
                    continue
                raise ValueError("no limit row")
            raise RuntimeError("no free word")

    def uid_by_word(self, word: str) -> int | None:
        """Гость по слову заявки или слову просьбы продлить."""
        word = norm_word(word)
        row = self.conn.execute("SELECT uid FROM applications WHERE word=? UNION "
                                "SELECT uid FROM guest_limit WHERE word=?", (word, word)).fetchone()
        return row["uid"] if row else None

    def uid_by_nick(self, nick: str) -> int | None:
        row = self.conn.execute("SELECT uid FROM allow WHERE nick=?", (nick,)).fetchone()
        return row["uid"] if row else None

    # --- метрики LOG-33 (этап 2) ----------------------------------------------------------------
    def track_event(self, who: str, hour_bucket: str, kind: str, props_json: str) -> int:
        """Событие по псевдониму: `seq` — следующий номер у человека, `day_n` — полных суток от его первого события
        (`event_who.t0`). Календарной даты в `events` нет. → `seq`. Вызывает только `metrics.Metrics.track`."""
        now = self.clock()
        with _Tx(self.conn):
            self.conn.execute("INSERT INTO event_who(who, t0, last_seq) VALUES(?, ?, 1) "
                              "ON CONFLICT(who) DO UPDATE SET last_seq = last_seq + 1", (who, now))
            row = self.conn.execute("SELECT t0, last_seq FROM event_who WHERE who=?", (who,)).fetchone()
            day_n = max(0, int((now - row["t0"]) // 86400))
            self.conn.execute("INSERT INTO events(who, seq, day_n, hour_bucket, kind, props) VALUES(?, ?, ?, ?, ?, ?)",
                              (who, row["last_seq"], day_n, hour_bucket, kind, props_json))
            return row["last_seq"]

    def events(self) -> list[dict]:
        """Все события по псевдонимам для отчётов админки (этап 8, `reports.py`): только `events`, без `event_who.t0`."""
        rows = self.conn.execute("SELECT who, seq, day_n, hour_bucket, kind, props FROM events ORDER BY who, seq")
        return [dict(r) for r in rows]

    # --- веб-админка (этап 8) ---------------------------------------------------------------------------
    def admin_people(self, limit_state: Callable[[int], str] | None = None) -> list[dict]:
        """Операционный список людей для владельца: ник из `allow` (с @) или слово заявки, путь, шаг онбординга,
        допущен ли, есть ли ящик, Диск, состояние лимита (`limit_state(uid)` — только у прошедших онбординг), с
        этапа 10 — срок стирания `erase_due`, если человек попросил удалить данные. Без uid, псевдонима метрик и
        сумм. Порядок: по нику по времени приглашения, потом заявки."""
        out: list[dict] = []
        seen: set[int] = set()
        for r in self.conn.execute("SELECT nick, uid FROM allow ORDER BY added_at, nick").fetchall():
            out.append(self._admin_row(r["uid"], "@" + r["nick"], "nick", None, limit_state))
            if r["uid"] is not None:
                seen.add(r["uid"])
        for r in self.conn.execute("SELECT uid, word, status FROM applications ORDER BY created_at, word").fetchall():
            if r["uid"] not in seen:
                out.append(self._admin_row(r["uid"], r["word"], "apply", r["status"], limit_state))
        return out

    def _admin_row(self, uid: int | None, label: str, via: str, app: str | None, limit_state) -> dict:
        p = self.profile(uid) if uid is not None else None
        ready = uid is not None and self.guest_ready(uid)
        link = self.drive_get(uid) if uid is not None else None
        return {"label": label, "via": via, "app": app, "step": p.step if p is not None else None,
                "ready": ready, "admitted": uid is not None and self.admitted(uid),
                "box": uid is not None and self.person(uid) is not None,
                "drive": bool(link is not None and link.connected),
                "limit": limit_state(uid) if ready and limit_state is not None else None,
                "erase_due": self.erase_due(uid) if uid is not None else None}

    def broadcast_log(self, target: str, recipients: int, sent: int, blocked: int, failed: int) -> None:
        """Строка журнала рассылки: только числа и вид адресатов (`all` | `list`)."""
        self.conn.execute("INSERT INTO broadcasts(at, target, recipients, sent, blocked, failed) "
                          "VALUES(?, ?, ?, ?, ?, ?)", (self.clock(), target, recipients, sent, blocked, failed))

    def broadcasts(self, limit: int = 20) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM broadcasts ORDER BY at DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    # --- запрос отзыва (этап 12, `feedback.py`) ---------------------------------------------------------------
    def feedback_create(self, text: str, target: str, recipients: int, closes_at: float) -> int:
        """Новый запрос → его номер («запрос №N»)."""
        cur = self.conn.execute("INSERT INTO feedback_requests(at, text, target, recipients, closes_at) "
                                "VALUES(?, ?, ?, ?, ?)", (self.clock(), text, target, recipients, closes_at))
        return int(cur.lastrowid)

    def feedback_sent(self, request_id: int, uid: int, message_id: int) -> None:
        """Вопрос доставлен человеку: `message_id` его сообщения — для reply. Повтор ничего не меняет."""
        self.conn.execute("INSERT OR IGNORE INTO feedback_asks(request_id, uid, message_id) VALUES(?, ?, ?)",
                          (request_id, uid, message_id))

    def feedback_tally(self, request_id: int, sent: int, blocked: int, failed: int) -> None:
        self.conn.execute("UPDATE feedback_requests SET sent=?, blocked=?, failed=? WHERE id=?",
                          (sent, blocked, failed, request_id))

    def feedback_request(self, request_id: Any) -> dict | None:
        if type(request_id) is not int:
            return None
        row = self.conn.execute("SELECT * FROM feedback_requests WHERE id=?", (request_id,)).fetchone()
        return dict(row) if row else None

    _ASK = ("SELECT a.request_id, a.uid, a.message_id, a.prompt_id, a.wait_until, a.status, r.closes_at "
            "FROM feedback_asks a JOIN feedback_requests r ON r.id = a.request_id ")

    def feedback_ask_of(self, request_id: Any, uid: Any) -> dict | None:
        """Вопрос человеку по номеру запроса (кнопки `fb:`), без текста ответа; нет такого — None."""
        if type(request_id) is not int or type(uid) is not int:
            return None
        row = self.conn.execute(self._ASK + "WHERE a.request_id=? AND a.uid=?", (request_id, uid)).fetchone()
        return dict(row) if row else None

    def feedback_find(self, uid: Any, now: float, reply_to: Any = None) -> dict | None:
        """Вопрос, на который сейчас отвечает человек. `reply_to` — id сообщения, на которое он ответил: вопрос или
        подсказка, в том числе закрытый запрос (ему нужен текст «уже не принимаю»). Без reply — открытое окно ответа
        (`wait_until > now`) у запроса, который ещё принимает ответы. Нет — None."""
        if type(uid) is not int:
            return None
        if reply_to is not None:
            if type(reply_to) is not int:
                return None
            row = self.conn.execute(self._ASK + "WHERE a.uid=? AND (a.message_id=? OR a.prompt_id=?) "
                                    "ORDER BY a.request_id DESC", (uid, reply_to, reply_to)).fetchone()
        else:
            row = self.conn.execute(self._ASK + "WHERE a.uid=? AND a.wait_until > ? AND r.closes_at > ? "
                                    "ORDER BY a.wait_until DESC", (uid, now, now)).fetchone()
        return dict(row) if row else None

    def feedback_wait(self, request_id: int, uid: int, prompt_id: int | None, until: float) -> bool:
        """«Ответить»: окно ответа до `until` и id подсказки. Окна под другими вопросами человека закрываются —
        окно одно на человека."""
        with _Tx(self.conn):
            self.conn.execute("UPDATE feedback_asks SET wait_until=NULL WHERE uid=? AND request_id != ?",
                              (uid, request_id))
            cur = self.conn.execute("UPDATE feedback_asks SET wait_until=?, prompt_id=coalesce(?, prompt_id) "
                                    "WHERE request_id=? AND uid=?", (until, prompt_id, request_id, uid))
            return cur.rowcount > 0

    def feedback_decline(self, request_id: int, uid: int) -> bool:
        """«Не хочу отвечать»: окно закрывается; статус `declined`, если ответа ещё нет (данный ответ остаётся)."""
        cur = self.conn.execute("UPDATE feedback_asks SET wait_until=NULL, "
                                "status=CASE WHEN status='answered' THEN status ELSE 'declined' END "
                                "WHERE request_id=? AND uid=?", (request_id, uid))
        return cur.rowcount > 0

    def feedback_answer(self, request_id: int, uid: int, text: str, day: str) -> bool:
        """Ответ человека: последний заменяет прежний, новый случайный `shuffle`, окно закрывается. → первый ли это
        ответ на вопрос (метрика `feedback_answered`)."""
        with _Tx(self.conn):
            row = self.conn.execute("SELECT status FROM feedback_asks WHERE request_id=? AND uid=?",
                                    (request_id, uid)).fetchone()
            if row is None:
                return False
            self.conn.execute("UPDATE feedback_asks SET status='answered', answer=?, answered_on=?, shuffle=?, "
                              "wait_until=NULL WHERE request_id=? AND uid=?",
                              (text, day, secrets.randbits(62), request_id, uid))
            return row["status"] != "answered"

    _HIDDEN = "a.uid NOT IN (SELECT uid FROM deletions)"  # ожидающие удаления: их ответы владелец не видит

    def feedback_list(self, limit: int = 50) -> list[dict]:
        """Запросы для админки, новые сверху: номер, время, текст, срок, счётчики и `answered`, `declined`."""
        rows = self.conn.execute(
            "SELECT r.*, (SELECT count(*) FROM feedback_asks a WHERE a.request_id = r.id AND a.status='answered' "
            f"AND {self._HIDDEN}) AS answered, (SELECT count(*) FROM feedback_asks a WHERE a.request_id = r.id "
            f"AND a.status='declined' AND {self._HIDDEN}) AS declined "
            "FROM feedback_requests r ORDER BY r.id DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def feedback_answers(self, request_id: int) -> list[dict]:
        """Ответы на запрос для админки: только текст и день, без uid; порядок случайный (`shuffle`), не по времени."""
        rows = self.conn.execute(
            "SELECT a.answer, a.answered_on FROM feedback_asks a WHERE a.request_id=? AND a.status='answered' "
            f"AND a.answer IS NOT NULL AND {self._HIDDEN} ORDER BY a.shuffle", (request_id,))
        return [{"answer": r["answer"], "answered_on": r["answered_on"]} for r in rows]

    def feedback_delete(self, request_id: Any) -> bool:
        """Владелец удаляет запрос целиком: вопрос, строки адресатов и ответы. Повтор — False."""
        if type(request_id) is not int:
            return False
        with _Tx(self.conn):
            self.conn.execute("DELETE FROM feedback_asks WHERE request_id=?", (request_id,))
            return self.conn.execute("DELETE FROM feedback_requests WHERE id=?", (request_id,)).rowcount > 0

    def feedback_purge(self, now: float, answers_before: str, keep_after_close: float) -> int:
        """Сроки хранения: ответы с днём раньше `answers_before` (YYYY-MM-DD) очищаются, запросы, закрытые раньше
        `now - keep_after_close`, удаляются со строками адресатов. → сколько строк изменено."""
        with _Tx(self.conn):
            n = self.conn.execute("UPDATE feedback_asks SET answer=NULL, shuffle=NULL "
                                  "WHERE answer IS NOT NULL AND answered_on < ?", (answers_before,)).rowcount
            old = "SELECT id FROM feedback_requests WHERE closes_at <= ?"
            n += self.conn.execute(f"DELETE FROM feedback_asks WHERE request_id IN ({old})",
                                   (now - keep_after_close,)).rowcount
            n += self.conn.execute("DELETE FROM feedback_requests WHERE closes_at <= ?",
                                   (now - keep_after_close,)).rowcount
            return n

    # --- журнал копии архива владельца (этап 5, migrate.py) --------------------------------------------
    def migrate_list(self, path: str, mime: str, size: int, md5: str | None, src_ms: int, skipped: bool) -> str:
        """Файл из листинга старой папки → журнал. Новый — `listed` (`skipped` у файлов Google). Уже `done`, но
        в старой папке изменился (размер, время или md5 текста) — снова `listed`. → итоговое состояние."""
        with _Tx(self.conn):
            row = self.conn.execute("SELECT state, size, md5, src_ms FROM migrate_files WHERE path=?",
                                    (path,)).fetchone()
            if row is None:
                state = "skipped" if skipped else "listed"
                self.conn.execute("INSERT INTO migrate_files(path, mime, size, md5, src_ms, state, at) "
                                  "VALUES(?, ?, ?, ?, ?, ?, ?)", (path, mime, size, md5, src_ms, state, self.clock()))
                return state
            if skipped:
                state = "skipped"
            elif row["state"] == "done" and row["size"] == size and row["src_ms"] == src_ms and (
                    md5 is None or row["md5"] == md5):
                return "done"
            else:  # изменился после копии или ещё не скопирован (`failed` остаётся `failed` со своими попытками)
                state = "failed" if row["state"] == "failed" else "listed"
            self.conn.execute("UPDATE migrate_files SET mime=?, size=?, md5=?, src_ms=?, state=?, at=? WHERE path=?",
                              (mime, size, md5, src_ms, state, self.clock(), path))
            return state

    def migrate_prune(self, seen: set[str]) -> int:
        """Строки журнала, которых больше нет в старой папке, стираются. → сколько."""
        paths = [r["path"] for r in self.conn.execute("SELECT path FROM migrate_files")]
        gone = [p for p in paths if p not in seen]
        with _Tx(self.conn):
            for p in gone:
                self.conn.execute("DELETE FROM migrate_files WHERE path=?", (p,))
        return len(gone)

    def migrate_retry_failed(self) -> int:
        """Новый прогон copy: сбойные файлы получают новые попытки."""
        return self.conn.execute("UPDATE migrate_files SET tries=0 WHERE state='failed'").rowcount

    def migrate_todo(self, limit: int, max_tries: int) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT rowid AS n, * FROM migrate_files WHERE state IN ('listed', 'failed') "
                                 "AND tries < ? ORDER BY path LIMIT ?", (max_tries, limit)).fetchall()

    def migrate_done(self, path: str, new_id: str, md5: str) -> bool:
        cur = self.conn.execute("UPDATE migrate_files SET state='done', new_id=?, md5=?, at=? "
                                "WHERE path=? AND state IN ('listed', 'failed')", (new_id, md5, self.clock(), path))
        return cur.rowcount > 0

    def migrate_fail(self, path: str) -> bool:
        cur = self.conn.execute("UPDATE migrate_files SET state='failed', tries=tries+1, at=? "
                                "WHERE path=? AND state IN ('listed', 'failed')", (self.clock(), path))
        return cur.rowcount > 0

    def migrate_rows(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM migrate_files ORDER BY path").fetchall()

    def migrate_counts(self) -> dict[str, int]:
        return {r["state"]: r["n"] for r in
                self.conn.execute("SELECT state, count(*) AS n FROM migrate_files GROUP BY state")}

    # --- настройки и состояние --------------------------------------------------------------------
    def _get(self, table: str, key: str, default: Any) -> Any:
        row = self.conn.execute(f"SELECT value FROM {table} WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def _set(self, table: str, key: str, value: Any) -> None:
        self.conn.execute(f"INSERT INTO {table}(key, value) VALUES(?, ?) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          (key, json.dumps(value, ensure_ascii=False)))

    def get_setting(self, key: str, default: Any = None) -> Any:
        return self._get("settings", key, default)

    def set_setting(self, key: str, value: Any) -> None:
        self._set("settings", key, value)

    def get_state(self, key: str, default: Any = None) -> Any:
        return self._get("state", key, default)

    def set_state(self, key: str, value: Any) -> None:
        self._set("state", key, value)

    def migrate_offset(self, owner_db) -> bool:
        """`tg_offset` из `log.db` владельца → `control.db`, один раз. True — перенос сделан сейчас.

        Нет значения в `log.db` (первый запуск) — переносить нечего, флаг всё равно ставится. Ключ в `log.db`
        остаётся: его зеркалит опрос ради отката."""
        if self.get_state("tg_offset_migrated"):
            return False
        value = owner_db.get("tg_offset")
        with _Tx(self.conn):
            if value is not None:
                self._set("state", "tg_offset", value)
            self._set("state", "tg_offset_migrated", True)
        return True
