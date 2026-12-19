"""SQLite (WAL): записи бота, очередь на Диск, копия дней, индекс поиска, OAuth, состояние,
предложенные темы подсказок (`hint_topics`), 5 последних серверных разборов (`reviews`, LOG-15),
тексты сообщений бота для цитаты в записи (`bot_msgs`, 30 дней, LOG-19), память советчика (`threads`,
`practices`, `story_seeds`, LOG-22, `memory.py`), этап 2 LOG-22: тяжёлые записи (`heavy_entries`, 7 дней),
сюжеты для возврата (`arcs`, 35 дней), аудио-главы (`audio_chapters`), карта жизни (`life_map`,
`life_map_days`, `lifemap.py`); колонки `threads.important/asked`, `practices.checked`, `story_seeds.asked`, `entries.voice_s`.
LOG-17 (советчик, этап 3): портрет (`portrait`), стоп-лист «Неверно» (`portrait_rejected`) и разбор лёгкого слоя
для отладки (`triage_log`, 30 дней) — `memory.py`; письмо близким — запись `entries.source='letter'`.
LOG-26: расход по шагам (`usage`, 30 дней, `usage.py`) — без текста, id записей и id человека.
LOG-46: файлы дней на Диске (`day_files`: день → id файла и папки «Vetka») и id файлов стёртых дней (`day_files_gone`)
— `dayfiles.py`; удаление дня (`dayfiles.purge_day`) стирает записи дня и всё, что из них выведено.
LOG-39: импорт старого дневника (`import_runs`, `import_files`, `import_entries`, `import_tokens`) — `importer.py`;
записи импорта — `entries.source='import'`.
LOG-26 этап 5: таблицы `oauth_*`, `imported` (WordPress), `emb` (эмбеддинги), `audio_chapters` и `life_map*` остаются
в схеме с прежними данными, но кодом больше не пишутся: их функции убраны. Удаление дня (LOG-46) и «Забыть всё»
стирают их строки обычным SQL.

LOG-19: у записи `entries.quote_label`/`entries.quote` — метка и текст сообщения бота, на которое владелец ответил
(в `text` цитату не кладём: голосовую запись затирает расшифровка, а `text` читают отклик и подсказки).
Ответ советчика в разговоре — отдельная запись `source='advisor'`, всегда `quiet=1`, с днём и временем реплики.

`secure_delete` включён: удалённый текст (вытесненный разбор, удалённая запись) затирается нулями,
а не остаётся в свободных страницах файла. Копии страниц могут жить в `-wal` до checkpoint.
Миграции — только добавление колонок (`_migrate`), идемпотентно при каждом открытии.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL DEFAULT 'tg',          -- tg | wp | advisor (ответ советчика, LOG-19) | letter (LOG-17) | import (LOG-39)
    day TEXT NOT NULL,
    time TEXT NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    place TEXT NOT NULL DEFAULT '',
    attachments TEXT NOT NULL DEFAULT '[]',     -- [{kind, name}]
    tg_msg_id INTEGER,
    created REAL NOT NULL,
    voice_path TEXT,                            -- локальный файл для расшифровки
    tr_state TEXT NOT NULL DEFAULT '',          -- '' | pending | done
    tr_attempts INTEGER NOT NULL DEFAULT 0,
    tr_next_at REAL NOT NULL DEFAULT 0,
    tr_notified INTEGER NOT NULL DEFAULT 0,
    sent INTEGER NOT NULL DEFAULT 0,
    sent_block TEXT,                            -- блок, который реально ушёл на Диск
    ack_state TEXT NOT NULL DEFAULT 'none',     -- none | new | waiting | done
    ack_msg_id INTEGER,
    quiet INTEGER NOT NULL DEFAULT 0,           -- 1: ответ на напоминание о шаге или советчика, не продлевает рубильники
    quote_label TEXT NOT NULL DEFAULT '',       -- LOG-19: метка сообщения бота, на которое ответили
    quote TEXT NOT NULL DEFAULT '',             -- LOG-19: его текст (цитата в блоке записи)
    safety INTEGER                              -- LOG-65: vetka спросила о безопасности после этой записи (`recap.mark`)
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,                         -- put_file | append | patch_entry | put_text (до LOG-40 ещё put_text_if_absent, mark)
    day TEXT,
    payload TEXT NOT NULL DEFAULT '{}',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_at REAL NOT NULL DEFAULT 0,
    done_at REAL,
    error TEXT,
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_open ON jobs(done_at, id);
CREATE TABLE IF NOT EXISTS days (
    day TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    modified_ms INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    day TEXT NOT NULL,
    time TEXT,
    text TEXT NOT NULL,
    hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_day ON chunks(day);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text, tokenize = 'unicode61 remove_diacritics 2'
);
CREATE TABLE IF NOT EXISTS emb (
    hash TEXT PRIMARY KEY,
    vec BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    path TEXT PRIMARY KEY,
    file_id TEXT,
    url TEXT
);
CREATE TABLE IF NOT EXISTS state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_clients (
    client_id TEXT PRIMARY KEY,
    secret_hash TEXT,
    auth_method TEXT NOT NULL,
    name TEXT NOT NULL,
    redirect_uris TEXT NOT NULL,
    created REAL NOT NULL,
    last_token_at REAL
);
CREATE TABLE IF NOT EXISTS oauth_requests (
    rid_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    challenge TEXT NOT NULL,
    state TEXT,
    scope TEXT,
    created REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'      -- pending | approved | denied | issued
);
CREATE TABLE IF NOT EXISTS oauth_codes (
    code_hash TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    challenge TEXT NOT NULL,
    scope TEXT,
    created REAL NOT NULL,
    used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS oauth_tokens (
    token_hash TEXT PRIMARY KEY,
    kind TEXT NOT NULL,                         -- access | refresh
    client_id TEXT NOT NULL,
    scope TEXT,
    created REAL NOT NULL,
    expires REAL NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS imported (
    post_id TEXT PRIMARY KEY,
    entry_id INTEGER,
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS hint_topics (         -- темы подсказок: только текст и время, ответ модели не храним
    id INTEGER PRIMARY KEY,
    text TEXT NOT NULL,
    sent_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews (             -- 5 последних серверных разборов (LOG-15); не на Диске, не в backup
    id INTEGER PRIMARY KEY,
    created REAL NOT NULL,
    start TEXT NOT NULL,
    end TEXT NOT NULL,
    html TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bot_msgs (            -- тексты сообщений бота для цитаты (LOG-19); 30 дней, не на Диске
    message_id INTEGER PRIMARY KEY,
    grp INTEGER NOT NULL,                       -- id первой части сообщения; полный текст — в строке message_id = grp
    kind TEXT NOT NULL,                         -- review | advice | answer | followup | section | chatgpt | echo | ...
    at REAL NOT NULL,                           -- когда бот отправил сообщение (время в метке цитаты)
    marked REAL NOT NULL,                       -- когда запомнили (TTL)
    text TEXT NOT NULL DEFAULT '',
    entry_id INTEGER,                           -- запись советчика с этим текстом («ответ выше»)
    answered INTEGER NOT NULL DEFAULT 0         -- LOG-22: владелец ответил на сообщение (журнал пользы, один раз)
);
CREATE TABLE IF NOT EXISTS threads (             -- нити памяти советчика (LOG-22): 7 дней, с датой — до неё; не на Диске, не в backup
    id INTEGER PRIMARY KEY,
    entry_id INTEGER NOT NULL,                  -- запись, из которой нить извлечена
    text TEXT NOT NULL,
    due TEXT,                                   -- YYYY-MM-DD ожидаемого исхода или NULL
    created REAL NOT NULL,
    closed REAL                                 -- исход известен
);
CREATE TABLE IF NOT EXISTS practices (           -- договорённости о практике (LOG-22): до check_day + 7, ≤ 30 дней
    id INTEGER PRIMARY KEY,
    entry_id INTEGER NOT NULL,                  -- реплика или запись с согласием владельца
    practice TEXT NOT NULL,                     -- название из texts.PRACTICES
    text TEXT NOT NULL,
    check_day TEXT NOT NULL,                    -- когда спросить, как идёт (проверку шлёт этап 2)
    status TEXT NOT NULL DEFAULT 'agreed',      -- agreed | done | dropped
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS story_seeds (         -- семена вопросов-историй (LOG-22): 60 дней
    id INTEGER PRIMARY KEY,
    entry_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS heavy_entries (       -- тяжёлые записи (LOG-22 этап 2): проверка через сутки; 7 дней
    entry_id INTEGER PRIMARY KEY,
    severity INTEGER NOT NULL,
    created REAL NOT NULL,                      -- время записи (отсчёт суток)
    asked REAL                                  -- когда ушла проверка или повод снят
);
CREATE TABLE IF NOT EXISTS arcs (                -- сюжеты для возврата через 2–4 недели (LOG-22 этап 2): 35 дней
    id INTEGER PRIMARY KEY,
    entry_id INTEGER NOT NULL,
    source TEXT NOT NULL,                       -- thread | heavy (у heavy text пустой: модель читает запись)
    text TEXT NOT NULL,
    important INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL,
    asked REAL                                  -- когда ушёл возврат или повод снят (SKIP)
);
CREATE TABLE IF NOT EXISTS audio_chapters (      -- аудио-главы (LOG-22 этап 2; не пишется с LOG-26 этап 5): чистятся удалением и «Забыть всё»
    entry_id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS life_map (            -- карта жизни «десятилетия × сферы» (LOG-22 этап 2; не пишется с LOG-26 этап 5)
    day TEXT NOT NULL,                          -- день дневника, в котором рассказ
    decade INTEGER NOT NULL,                    -- десятилетие, о котором рассказ (календарное: 1990, 2000…)
    sphere TEXT NOT NULL,                       -- сфера жизни (прежний lifemap.SPHERES)
    PRIMARY KEY(day, decade, sphere)
);
CREATE TABLE IF NOT EXISTS life_map_days (       -- размеченные дни карты
    day TEXT PRIMARY KEY,
    done REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS portrait (            -- портрет (LOG-17, советчик, этап 3): наблюдения лёгкого слоя; не в
    id INTEGER PRIMARY KEY,                     -- backup; файл наследникам на Диске собирает portrait.py
    entry_id INTEGER NOT NULL,                  -- запись-источник
    day TEXT NOT NULL,                          -- день и время записи-источника (дата и ссылка в портрете)
    time TEXT NOT NULL,
    category TEXT NOT NULL,                     -- из memory.PORTRAIT_CATEGORIES
    person TEXT NOT NULL DEFAULT '',            -- о ком наблюдение, как в записи («Оля», «папа»); пусто — не о человеке
    text TEXT NOT NULL,
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS portrait_rejected (   -- стоп-лист «Неверно» (LOG-17): не выводить то же снова; не на Диске
    id INTEGER PRIMARY KEY,
    entry_id INTEGER NOT NULL,
    category TEXT NOT NULL,
    text TEXT NOT NULL,
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS triage_log (          -- разбор лёгкого слоя для отладки (LOG-17): 30 дней; не на Диске,
    id INTEGER PRIMARY KEY,                     -- не в backup, не в журнале, владельцу не показывается
    at REAL NOT NULL,
    mode TEXT NOT NULL,                         -- batch | talk | proactive:<вид> | weekly_finding
    entry_ids TEXT NOT NULL DEFAULT '[]',       -- JSON: записи пачки или реплики и запись находки
    need TEXT NOT NULL DEFAULT '',
    move TEXT NOT NULL DEFAULT '',              -- ход после проверки сервера
    model_move TEXT NOT NULL DEFAULT '',        -- ход, который выбрала модель
    reaction TEXT NOT NULL DEFAULT '',
    finding TEXT NOT NULL DEFAULT '',           -- JSON находки модели или ''
    finding_ok INTEGER NOT NULL DEFAULT 0       -- находка прошла проверку сервера
);
CREATE TABLE IF NOT EXISTS helps (               -- LOG-58: что vetka советовала и помогло ли (`helps.py`); не на Диске
    id INTEGER PRIMARY KEY AUTOINCREMENT,      -- номер стоит в кнопках: повторяться не должен
    entry_id INTEGER NOT NULL,                  -- запись, к которой был совет: удаление записи стирает и совет
    src TEXT NOT NULL DEFAULT '[]',             -- JSON: id всех записей повода; удалили любую — совета нет
    text TEXT NOT NULL,                         -- что попробовать, коротко
    situation TEXT NOT NULL DEFAULT '',         -- когда пригодится
    status TEXT NOT NULL DEFAULT 'offered',     -- offered | helped | not_helped
    check_day TEXT NOT NULL,                    -- когда спросить, помогло ли
    checked REAL,                               -- вопрос «помогло ли» задан или снят
    created REAL NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS digests (             -- LOG-58: сводки взгляда со стороны (`lookback.py`); не на Диске
    id INTEGER PRIMARY KEY,
    scale TEXT NOT NULL,                        -- week | month | quarter | year
    start TEXT NOT NULL,
    end TEXT NOT NULL,
    lines TEXT NOT NULL,                        -- JSON [{"text", "ids"}]
    src TEXT NOT NULL,                          -- JSON: id всех прочитанных записей; удалили любую — сводки нет
    created REAL NOT NULL,
    UNIQUE (scale, start)
);
CREATE TABLE IF NOT EXISTS facts (               -- LOG-85: что человек сам назвал о своём дне (`facts.py`); 120 дней, не на Диске
    id INTEGER PRIMARY KEY,
    entry_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    kind TEXT NOT NULL,                         -- sleep | energy | mood | doing | person
    value TEXT NOT NULL,
    quote TEXT NOT NULL,                        -- дословный кусок записи, сверен кодом; стирается вместе с фактом
    created REAL NOT NULL,
    UNIQUE(entry_id, kind, value, day)
);
CREATE INDEX IF NOT EXISTS facts_day ON facts(day);
CREATE TABLE IF NOT EXISTS fact_reads (          -- какие записи уже разобраны на факты
    entry_id INTEGER PRIMARY KEY,
    done INTEGER NOT NULL DEFAULT 0,
    tries INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS fact_months (         -- счёт старше 120 дней: 12 месяцев; слов записи и имён здесь нет
    month TEXT NOT NULL,                        -- YYYY-MM
    pair TEXT NOT NULL,                         -- ключ `facts.PAIRS`
    hit INTEGER NOT NULL, n INTEGER NOT NULL, base INTEGER NOT NULL, m INTEGER NOT NULL,
    src TEXT NOT NULL,                          -- JSON: id записей; удалили любую — счёта месяца нет
    PRIMARY KEY(month, pair)
);
CREATE TABLE IF NOT EXISTS pairs (               -- о каких закономерностях говорили
    id INTEGER PRIMARY KEY AUTOINCREMENT,      -- номер стоит в кнопке «Не так»: повторяться не должен
    pair TEXT NOT NULL UNIQUE,                  -- ключ `facts.PAIRS`, у человека — ещё имя
    status TEXT NOT NULL DEFAULT '',            -- '' | maybe | sure | closed | gone
    n INTEGER NOT NULL DEFAULT 0,               -- дней с занятием, когда сказали
    told_at REAL,
    src TEXT NOT NULL DEFAULT '[]'              -- JSON: id записей-случаев
);
CREATE TABLE IF NOT EXISTS usage (               -- расход по шагам (LOG-26, `usage.py`): 30 дней; без текста и id,
    id INTEGER PRIMARY KEY,                     -- не на Диске, не в backup, владельцу не показывается
    hour TEXT NOT NULL,                         -- YYYY-MM-DDTHH по cfg.tz
    task TEXT NOT NULL,                         -- review | echo | followup | proactive_* | triage:<mode> | … | eval:…
    model TEXT NOT NULL,
    input INTEGER,                              -- токены входа без кэша; NULL — API не вернул
    cache_write INTEGER,
    cache_read INTEGER,
    output INTEGER,
    usd REAL,                                   -- сколько списал бюджет; NULL — вне потолка или вызова не было
    ms INTEGER NOT NULL,
    status TEXT NOT NULL                        -- ok | error | timeout | cancelled | refused | truncated | budget
);
CREATE INDEX IF NOT EXISTS usage_hour ON usage(hour);
CREATE TABLE IF NOT EXISTS day_files (           -- LOG-46: файл дня на Диске человека (`dayfiles.py`)
    day TEXT PRIMARY KEY,
    file_id TEXT NOT NULL,                      -- id файла Drive; запись идёт по нему, а не по имени
    folder_id TEXT NOT NULL,                    -- папка «Vetka», в которой файл создан или найден
    created REAL NOT NULL,
    parent_id TEXT NOT NULL DEFAULT ''          -- папка года, в которой лежит файл (её удаление — не удаление дня)
);
CREATE INDEX IF NOT EXISTS day_files_folder ON day_files(folder_id);
CREATE TABLE IF NOT EXISTS day_files_gone (      -- LOG-46: id файлов стёртых дней, без даты: найденный по имени
    file_id TEXT PRIMARY KEY                    -- такой файл (восстановлен из корзины) бот не перезаписывает
);
CREATE TABLE IF NOT EXISTS import_runs (         -- LOG-39: импорт старого дневника (importer.py); один идёт за раз
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,                       -- drive | zip
    created REAL NOT NULL,
    state TEXT NOT NULL,                        -- read | ask | date | write | process | notice | done
    msg_id INTEGER,                             -- сообщение прогресса (правится)
    shown TEXT NOT NULL DEFAULT '',             -- текст прогресса в нём
    total INTEGER NOT NULL DEFAULT 0,
    stats TEXT NOT NULL DEFAULT '{}',           -- JSON: время вопроса, шаги обработки
    finished REAL
);
CREATE TABLE IF NOT EXISTS import_files (        -- LOG-39: файл импорта; текст — только до записи в дни
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL,
    drive_id TEXT NOT NULL DEFAULT '',          -- id на Диске (повтор не дублирует); у zip пусто
    name TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL,                        -- new | read | wait | done | skipped | failed
    kind TEXT NOT NULL DEFAULT '',              -- text | portrait
    mode TEXT NOT NULL DEFAULT '',              -- name | heads | file | own: откуда дата
    day TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',            -- почему пропущен (importer.SKIP_REASONS)
    hash TEXT NOT NULL DEFAULT '',              -- sha256 имени и текста: повтор не дублирует
    body TEXT,                                  -- текст файла до записи, затем NULL
    entries INTEGER NOT NULL DEFAULT 0,
    portrait INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS import_files_run ON import_files(run_id, state);
CREATE TABLE IF NOT EXISTS import_entries (      -- LOG-39: запись, созданная импортом; processed — разобрана лёгким слоем
    entry_id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL,
    file_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    processed REAL
);
CREATE INDEX IF NOT EXISTS import_entries_run ON import_entries(run_id, processed, day);
CREATE TABLE IF NOT EXISTS import_tokens (       -- LOG-39: nonce одноразовой ссылки на страницу выбора файлов
    nonce TEXT PRIMARY KEY,
    exp REAL NOT NULL,
    used REAL
);
"""

# Колонки, добавленные после первой выкладки: (таблица, колонка, определение).
MIGRATIONS = (("entries", "quiet", "INTEGER NOT NULL DEFAULT 0"),
              ("entries", "quote_label", "TEXT NOT NULL DEFAULT ''"),  # LOG-19: «Бот (отклик, 14:30)»
              ("entries", "quote", "TEXT NOT NULL DEFAULT ''"),  # LOG-19: текст сообщения бота
              ("bot_msgs", "answered", "INTEGER NOT NULL DEFAULT 0"),  # LOG-22: журнал пользы
              ("threads", "important", "INTEGER NOT NULL DEFAULT 0"),  # LOG-22 этап 2: важное событие сверх лимита
              ("threads", "asked", "REAL"),  # LOG-22 этап 2: вопрос по событию задан или снят
              ("practices", "checked", "REAL"),  # LOG-22 этап 2: проверка практики ушла
              ("story_seeds", "asked", "REAL"),  # LOG-22 этап 2: семя стало вопросом-историей
              ("bot_msgs", "src", "TEXT NOT NULL DEFAULT ''"),  # LOG-58: JSON id записей, по которым написано
              ("entries", "voice_s", "INTEGER"),  # LOG-22 этап 2: длительность голосового, с
              ("entries", "safety", "INTEGER"))  # LOG-65: вопрос о безопасности после записи задан
REVIEWS_KEEP = 5


class Db:
    def __init__(self, path: str | Path):
        self.conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA secure_delete=ON")
        self.conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        self.x("DROP TABLE IF EXISTS insights")  # LOG-85: выводы лёгкой модели заменил счёт (`facts.py`)
        for table, column, decl in MIGRATIONS:
            if column not in {r["name"] for r in self.q(f"PRAGMA table_info({table})")}:
                self.x(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")

    def close(self) -> None:
        self.conn.close()

    # --- общее --------------------------------------------------------------
    def q(self, sql: str, *args: Any) -> list[sqlite3.Row]:
        return self.conn.execute(sql, args).fetchall()

    def one(self, sql: str, *args: Any) -> sqlite3.Row | None:
        return self.conn.execute(sql, args).fetchone()

    def x(self, sql: str, *args: Any) -> int:
        """Выполнить запрос; вернуть число затронутых строк."""
        return self.conn.execute(sql, args).rowcount

    def ins(self, sql: str, *args: Any) -> int:
        """INSERT; вернуть id новой строки."""
        return self.conn.execute(sql, args).lastrowid

    def tx(self):
        """Транзакция: `with db.tx(): ...`."""
        return _Tx(self.conn)

    # --- состояние ----------------------------------------------------------
    def get(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM state WHERE key=?", key)
        return json.loads(row["value"]) if row else default

    def set(self, key: str, value: Any) -> None:
        self.x(
            "INSERT INTO state(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            key, json.dumps(value, ensure_ascii=False),
        )

    # --- записи и очередь ---------------------------------------------------
    def add_entry(self, **fields: Any) -> int:
        fields.setdefault("created", time.time())
        if "attachments" in fields and not isinstance(fields["attachments"], str):
            fields["attachments"] = json.dumps(fields["attachments"], ensure_ascii=False)
        cols = ", ".join(fields)
        marks = ", ".join("?" for _ in fields)
        return self.ins(f"INSERT INTO entries({cols}) VALUES({marks})", *fields.values())

    def entry(self, entry_id: int) -> sqlite3.Row | None:
        return self.one("SELECT * FROM entries WHERE id=?", entry_id)

    def update_entry(self, entry_id: int, **fields: Any) -> None:
        sets = ", ".join(f"{k}=?" for k in fields)
        self.x(f"UPDATE entries SET {sets} WHERE id=?", *fields.values(), entry_id)

    def add_job(self, kind: str, payload: dict, day: str | None = None) -> int:
        return self.ins(
            "INSERT INTO jobs(kind, day, payload, created) VALUES(?, ?, ?, ?)",
            kind, day, json.dumps(payload, ensure_ascii=False), time.time(),
        )

    def open_jobs(self) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM jobs WHERE done_at IS NULL ORDER BY id")

    def queue_len(self) -> int:
        return self.one("SELECT count(*) AS n FROM jobs WHERE done_at IS NULL")["n"]

    def days_with_open_jobs(self) -> set[str]:
        rows = self.q("SELECT DISTINCT day FROM jobs WHERE done_at IS NULL AND day IS NOT NULL")
        return {r["day"] for r in rows}

    # --- последние разборы (LOG-15) -------------------------------------------
    def add_review(self, start: str, end: str, html: str, created: float) -> int:
        """Сохранить разбор и в той же транзакции удалить всё, что не входит в 5 последних."""
        with self.tx():
            rid = self.ins("INSERT INTO reviews(created, start, end, html) VALUES(?,?,?,?)", created, start, end, html)
            self.x("DELETE FROM reviews WHERE id NOT IN (SELECT id FROM reviews ORDER BY id DESC LIMIT ?)",
                   REVIEWS_KEEP)
        return rid

    def recent_reviews(self, limit: int = REVIEWS_KEEP) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM reviews ORDER BY id DESC LIMIT ?", limit)

    def review(self, rid: Any) -> sqlite3.Row | None:
        try:
            return self.one("SELECT * FROM reviews WHERE id=?", int(rid))
        except (TypeError, ValueError):
            return None

    def drop_reviews_covering(self, day: str) -> int:
        """Удалить разборы, чей период включает день (удалённая запись не должна цитироваться). Без своей транзакции."""
        return self.x("DELETE FROM reviews WHERE start<=? AND end>=?", day, day)


class _Tx:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        return False
