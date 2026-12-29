"""Общий `control.db` (LOG-26 этапы 1–12): люди и ящики, допуск, согласие, настройки, общий стоп, `tg_offset`, метрики.

Один файл `data_dir/control.db` на процесс. Данные дневника сюда не попадают: у каждого
человека свой ящик (`box.py`) со своей SQLite. Здесь только то, что нужно до выбора ящика:
- `people` — id Telegram, роль, каталог ящика от `data_dir` и статус. Каталог — `users/<uuid4>`, строку создаёт
  `add_guest` в момент допуска (этап 8, `box.Registry.admit` — онбординг `done`, снятие стопа, старт процесса).
  LOG-40: роль у всех `guest`, владелец — обычный пользователь; `OWNER_TELEGRAM_ID` — только админ №1 в `admins`.
  Строку прежнего владельца (`role='owner'`, `box_dir = "."`) и её строки в других таблицах один раз стирает
  `drop_legacy_owner` при старте; файлы прежнего ящика (`log.db`, `media/`, `wp/`) код не открывает и не удаляет;
- `invites` — заготовка этапа 1, пустая; её заменили `allow` и `applications` (этап 2). Таблица не удаляется:
  схема только растёт;
- `allow` (этап 2) — список допуска по никам: ник (`lower()`, без @) и Telegram id, привязанный при первом `/start`;
- `applications` (этап 2) — заявки по `/start apply`: одна на человека, слово-псевдоним (владелец видит только его),
  статус `pending` | `approved` | `declined`;
- `guest_profile` (этап 2) — допущенный гость до ящика: шаг согласия и онбординга, версия и время согласия
  (`CONSENT_VERSION`), страна, имя, род, часовой пояс;
- `guest_tz_guess` (LOG-47) — часовой пояс в `guest_profile.tz` угадан шлюзом (по языку Telegram), а не выбран
  человеком: строка есть — vetka позже уточняет его одной кнопкой (`newcomer.py`), подтверждение или выбор стирает
  строку. Прошедшие онбординг до LOG-47 выбирали пояс сами — строки у них нет. Стирает `forget`;
- `consent_age` (LOG-42) — человек подтвердил «мне есть 18» вместе с согласием: только факт и редакция согласия, с
  которой он подтверждён, и время; возраст и дата рождения не хранятся. Пишет только `accept_consent`, стирает `forget`;
- `event_who`, `events` (этап 2, метрики LOG-33) — поток событий по псевдониму `who` (HMAC от id, `metrics.py`)
  без календарных дат, имён и текста; пишет только `metrics.Metrics.track`;
- `event_life`, `dau`, `cost` (LOG-44, `metrics.py`) — по псевдониму: волна (ISO-неделя допуска), время первой записи
  и последнее окно активности; число людей с записью по дням UTC (без псевдонимов); траты по месяцам UTC и видам
  `ai` | `transcribe`. Отчёты получают только прошедшие сутки, не время. `forget` стирает строки псевдонима, `dau`
  остаётся агрегатом;
- `drive`, `drive_oauth` (этап 3, `gdrive.py`) — Google Диск человека: статус `connected` | `disconnected`, refresh-токен
  только зашифрованным (`refresh_enc`, AES-GCM ключом вне базы), id папки «Vetka»; одноразовые nonce подписанного
  state OAuth со сроком (не больше `MAX_NONCES` живых на человека). Access-токен в базе не хранится. Шаг онбординга
  (`guest_profile.step`) от Диска не зависит;
- `drive_ask` — Диск, о котором vetka спросила «это ваш?» и ещё не получила ответ (`gdrive.Connect`): номер попытки,
  токен и адрес аккаунта Google одним шифротекстом, состояние, срок. Подключённым такой Диск не считается: на
  подключение все смотрят только по `drive`. Токен и адрес живут до ответа или срока; после «Да» в строке остаётся
  только отметка `done`, пока не ушло сообщение о подключении. `forget` её стирает;
- `drive_revoke` — токены, которые Google не отозвал с первого раза (сбой сети): шифротекст, следующая попытка, срок.
  Адреса в них нет, `forget` их стирает;
- `guest_spend`, `guest_limit` (этап 4, `limits.py`) — трата гостя по месяцам UTC (общий порог, `/spend`,
  себестоимость) и строка лимита: с LOG-52 в ней пишутся только отметка просьбы продлить `ask_at` и слово для просьбы,
  если заявки нет (`limit_word`); остальные столбцы — наследие месячного лимита, не читаются. `forget` стирает и их;
- LOG-52 (`limits.py`): лимит человека — по личному 30-дневному периоду. `guest_cycle` — неизменяемое начало периодов
  (первое согласие, у тех, кто был в тесте, — день выкладки; без строки — `cycle_anchor`), `cycle_answers` — ответы vetka
  за период, `cycle_usd` — $ за период (скрытый потолок), `cycle_extra` — «Добавить ответов» к периоду, `cycle_flags` —
  продления, предупреждения 20 % и «последний», «лимит закончился», полный текст и строка дня, захват «лимит обновился»,
  `promo_cycles` — срок прибавки кода в периодах, `cycle_promo_draws` — ответы и их $, ушедшие из кода, по периоду и
  календарному месяцу UTC списания (расход кода за месяц в /promo; стирание человека переносит их на `GONE_UID`). Разовый перевод — `migrate_cycles` (метка `state.log52_cycles`); `extra_usd` и
  `promo_spend` после него не пишутся и не читаются. Таблицы LOG-51 (`guest_answers`, `guest_access_answers`,
  `promo_draws`) на проде не появлялись — из схемы убраны;
- `guest_access` (LOG-45, `limits.py`) — доступ, расширенный админом в веб-админке: прибавка к лимиту текущего месяца
  в $ («Добавить разговоров», `extra_usd` с месяцем `extra_month`), флаг «Безлимит» (личный лимит не действует, общий
  потолок гостей — да; «Убрать добавленные разговоры» обнуляет прибавку месяца), кто из админов (номер) и когда менял, день последнего предупреждения админам о расходе
  безлимита. Обе правки снимают блок `blocked_at`, как `/extend`. `forget` и `erase_final` стирают строку;
- `access_notice` (LOG-45) — результат последнего сообщения человеку о доступе из веб-админки (действие, время,
  доставлено ли): недоставленное видно в «Людях», следующая удачная отправка снимает пометку; стирается с человеком;
- LOG-50 (промокоды, `promo.py`): `promo_codes` — коды админки: как показывать и нормализованный вид, заметка
  «кому выдан» (только здесь, в журнал админки не идёт), вид `stock` | `monthly`, число разговоров и месяцев, предел и
  счёт применений, последний день применения, «только для новых», вкл/выкл, кто и когда завёл; uid людей нет;
  `promo_uses` — кто применил код: N (целое) и месяцы на момент применения (правка кода их не трогает), отметка снятия;
  `promo_spend` — ведомость: сколько $ сверх обычного лимита месяца ушло из кода у человека в месяце UTC;
  `promo_pending` — код из ссылки человека, которого ещё не пустили в тест; `promo_tries` — неудачные попытки за
  сутки UTC (ссылка и мини-приложение). `forget`, `erase_final` и `drop_legacy_owner` стирают строки человека, а его
  строки `promo_spend` переписывают на `GONE_UID`: расход по коду не теряется и с человеком больше не связан;
- `migrate_files` (этап 5) — журнал копии архива владельца из старой папки в папку «Vetka». LOG-40: перенос
  (`migrate.py`) удалён, строки один раз стирает `drop_legacy_owner`; схема только растёт, поэтому таблица остаётся;
- `features` (этап 6) — флаги функций на человека: `uid`, ключ из `FEATURES`, `enabled`, время смены. Нет строки —
  значение по умолчанию из `FEATURES`. Сейчас флаг один: `heirs` («Оставить дневник близким»), по умолчанию выключен
  у всех (LOG-40: строку прежнего владельца стирает `drop_legacy_owner`); включает и выключает сам человек в мини-приложении. `forget` стирает и его;
- `heirs_contact` (этап 7) — прежний близкий по «Старту». С LOG-38 код таблицу не пишет: её читают только подсказка
  мини-приложения «впишите почту» и стирание (`forget`, `knows`); схема только растёт, поэтому таблица остаётся;
- LOG-38 (передача близким по почте, `heirs.py`): `heirs_emails` — до `MAX_HEIRS` подтверждённых адресов близких
  (только почта, без имён); `heirs_self` — своя почта человека (необязательна) и сроки подтверждения списка и
  полугодовой проверки; `heirs_pending` — список, который ждёт кнопки «Подтвердить» в чате; `heirs_case` — дело
  передачи текущего срока хранителя (отметки `warn14_for`, `warn3_for`, `fired_for` в мс срока, состояние `quiet` |
  `warned` | `back` | `fired`; `need_switch` — только у дел до LOG-40); `heirs_warn30` — отметка первого предупреждения (за 30 дней) по делу:
  схема только растёт, поэтому не столбец `heirs_case`, а своя таблица; админов и `state` она не трогает; `heirs_grants` — выданный доступ reader по адресу; `mail_out` —
  письма через Resend со статусом `held` | `queued` | `accepted` | `failed` и `Idempotency-Key`; `admins` —
  администраторы (Telegram id и почта Google — по ней вход в админку, LOG-41; строка не удаляется, снятие — `removed_at`); `admin_notices` — лента
  админки (uid — только для стирания); `admin_journal` — журнал только на дописывание с цепочкой хешей (`journal.py`,
  UPDATE и DELETE запрещены триггерами, uid, имён и почт в нём нет); `alive_tokens` — sha256 токена ссылки «Я на
  связи» из письма, срок и отметка погашения. `forget` стирает всё по uid, кроме `admins` и `admin_journal`;
- `broadcasts` (этап 8) — журнал рассылок из веб-админки: время, вид адресатов (`all` | `list`), сколько
  получателей, отправлено, заблокировали (403), ошибки. Текста, ников, слов и id нет;
- LOG-78 (страница «Все траты», `money.py`): `money_ai` — траты на ИИ по поставщикам без людей, `money_items` и `money_sums` —
  строки, которые ведёт админ, `money_bills` — суммы из счетов Anthropic и OpenAI, `money_cloud` — счёт Google;
- LOG-74 (генератор ссылок, `links.py`): `link_sources` — источники (сайт, канал, чат), `link_places` — размещения с
  кодом ссылки, `link_changes` — «было → стало» к записям журнала админки о ссылках. Только добавление таблиц; uid людей
  в них нет. Триггеры запрещают удалять источники и размещения, менять код, править и удалять `link_changes`;
- `bot_chats` (LOG-62, `bots.py`) — в каком из двух ботов человек нажал «Старт» и когда был там последний раз: по
  ней выбирается чат для сообщений первой. `broadcast_moves` — какие рассылки были о переезде в новый бот;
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
  меняет только владелец явным действием в веб-админке (`set_stop`). LOG-51: `guest_month_answers`, `guest_cap_usd`,
  `pool_warn_usd` — ответов на человека за период (LOG-52: личные 30 дней, имя ключа прежнее), скрытый потолок на
  человека за тот же период и порог предупреждения для всех за календарный месяц
  (`limits.answers_month`, `cap_month`, `pool_warn`; нет ключа — 100, $30 и $300; прежние `guest_month_usd`,
  `pool_month_usd` не читаются). При общем стопе
  ящиков нет ни у кого (LOG-40: и у админов); апдейты принимает шлюз допуска (`access.py`). Ключи `owner_storage` и
  `keeper_on_drive` (этапы 5 и 7, старый режим владельца) один раз стирает `drop_legacy_owner`;
- `state` — `tg_offset` опроса Telegram и `gate_last_update`, `feedback_last_update`, `desk_last_update` (последний
  апдейт, обработанный шлюзом допуска, очередью отзыва и, LOG-40, очередью команд админа); этап 7 — `keeper_seen` (последний ответ хранителя протоколом v2)
  и `keeper_reply` (`now_ms`, `cron_ms`, `at` последнего ответа на сигнал, без действий); `claude_alerts` (LOG-40) —
  когда админу последний раз ушёл сигнал о сбое Claude; LOG-51 — `pool_warn` (какие пороги общего
  предупреждения $300 этого месяца уже ушли админам) и `log52_cycles` (сводка разового перевода на личные периоды LOG-52; прежняя метка `log51_answers` не пишется). Ключи `tg_offset_migrated`, `migrate_listed_at`,
  `migrate_verify` и `keeper_legacy` (старый режим) один раз стирает `drop_legacy_owner`; `health_ai` и `health_voice` —
  последний удачный вызов модели и расшифровки, сбоев подряд и причина (`health.Watch`), без id и текста.

Переходы допуска — условный `UPDATE … WHERE` с проверкой `rowcount`: двойное нажатие или повтор после рестарта
второй раз ничего не делает. Гость допускается в ящик (`admitted`, `add_guest`) только с согласием текущей версии
и пройденным онбордингом.
"""

from __future__ import annotations

import hashlib
import json
import math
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
    box_dir TEXT NOT NULL,                      -- от data_dir: users/<uuid4> (до LOG-40 у владельца ".")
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
    step TEXT NOT NULL,                         -- consent | name | name_text | done (LOG-47); у начавших до LOG-47 ещё country | country_text | gender | tz | tz_pick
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
CREATE TABLE IF NOT EXISTS event_life (         -- LOG-44: старт ретеншена по псевдониму; схема растёт, не столбцы event_who
    who TEXT PRIMARY KEY,                       -- HMAC от id, как в events
    wave TEXT NOT NULL,                         -- ISO-неделя UTC допуска: 2026-w50
    t1 REAL NOT NULL,                           -- время первой записи; наружу не отдаётся, только прошедшие сутки
    entries INTEGER NOT NULL DEFAULT 1,
    active_d INTEGER NOT NULL DEFAULT 0,        -- последнее 24-часовое окно с событием active
    active_day TEXT NOT NULL                    -- последний день UTC, посчитанный в dau
);
CREATE TABLE IF NOT EXISTS dau (                -- LOG-44: сколько людей сделали запись за день UTC; без псевдонимов
    day TEXT PRIMARY KEY,                       -- YYYY-MM-DD по UTC
    n INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS cost (               -- LOG-44: себестоимость по псевдониму: месяц UTC и вид траты
    who TEXT NOT NULL,
    month TEXT NOT NULL,                        -- YYYY-MM по UTC
    kind TEXT NOT NULL CHECK (kind IN ('ai', 'transcribe')),
    usd REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (who, month, kind)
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
CREATE TABLE IF NOT EXISTS drive_ask (          -- Диск ждёт ответа «это ваш?»: одна попытка на человека
    uid INTEGER PRIMARY KEY,
    attempt TEXT NOT NULL,                      -- номер попытки: он же в кнопках вопроса
    enc BLOB NOT NULL,                          -- nonce12 || AES-GCM(refresh-токен и адрес), привязан к uid и попытке
    state TEXT NOT NULL CHECK (state IN ('new', 'asked', 'yes', 'no', 'late', 'done')),
    exp REAL NOT NULL,
    asked_at REAL,
    reminded INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS drive_revoke (       -- доступ, который осталось отозвать у Google
    key TEXT PRIMARY KEY,                       -- случайный, к нему привязан шифротекст
    uid INTEGER NOT NULL,
    enc BLOB NOT NULL,
    due REAL NOT NULL,                          -- когда пробовать снова
    exp REAL NOT NULL                           -- когда перестать
);
CREATE TABLE IF NOT EXISTS guest_spend (        -- этап 4: трата гостя по месяцам UTC (сумма usd строк usage его ящика)
    uid INTEGER NOT NULL,
    month TEXT NOT NULL,                        -- YYYY-MM по UTC
    usd REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (uid, month)
);
CREATE TABLE IF NOT EXISTS guest_limit (        -- этап 4; с LOG-52 — только просьба продлить и слово (флаги — cycle_flags)
    uid INTEGER PRIMARY KEY,
    month TEXT NOT NULL,                        -- месяц UTC создания строки; с LOG-52 не читается
    extensions INTEGER NOT NULL DEFAULT 0,      -- с LOG-52 не пишется (cycle_flags)
    warned INTEGER NOT NULL DEFAULT 0,          -- с LOG-52 не пишется (cycle_flags)
    blocked_at REAL,                            -- с LOG-52 не пишется (cycle_flags)
    notified_at REAL,                           -- с LOG-52 не пишется (cycle_flags)
    pool_month TEXT,                            -- до LOG-51: текст об общем потолке; не пишется
    short_at REAL,                              -- до LOG-52: короткий текст лимита; не пишется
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
CREATE TABLE IF NOT EXISTS heirs_emails (       -- LOG-38: подтверждённые адреса близких (до MAX_HEIRS)
    uid INTEGER NOT NULL,
    pos INTEGER NOT NULL,                       -- 0..4, порядок формы
    email TEXT NOT NULL,
    PRIMARY KEY (uid, pos)
);
CREATE TABLE IF NOT EXISTS heirs_self (         -- LOG-38: своя почта человека и сроки подтверждения списка
    uid INTEGER PRIMARY KEY,
    email TEXT,                                 -- NULL — не указана
    confirmed_at REAL,                          -- последнее подтверждение списка в чате
    reviewed_at REAL,                           -- «Всё верно» на полугодовой проверке
    review_sent_at REAL                         -- последняя полугодовая проверка ушла
);
CREATE TABLE IF NOT EXISTS heirs_pending (      -- LOG-38: список ждёт кнопки «Подтвердить» в чате
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid INTEGER NOT NULL,
    emails TEXT NOT NULL,                       -- JSON-список адресов
    self_email TEXT,
    created_at REAL NOT NULL,
    message_id INTEGER
);
CREATE TABLE IF NOT EXISTS heirs_case (         -- LOG-38: дело передачи текущего срока хранителя
    id INTEGER PRIMARY KEY AUTOINCREMENT,       -- «дело №N»
    uid INTEGER NOT NULL UNIQUE,
    life REAL NOT NULL,                         -- значение срока хранителя (мс), к которому относится дело
    warn14_for REAL, warn3_for REAL, warn3_at REAL, warned_at REAL, fired_for REAL, fired_at REAL,
    person_blocked_at REAL,                     -- человек заблокировал vetka (403)
    state TEXT NOT NULL DEFAULT 'quiet' CHECK (state IN ('quiet', 'warned', 'back', 'fired', 'need_switch')),
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS heirs_grants (       -- LOG-38: доступ reader по адресу в деле (идемпотентность выдачи)
    case_id INTEGER NOT NULL,
    email TEXT NOT NULL,
    permission_id TEXT,                         -- NULL — Google отказал (error)
    notify INTEGER NOT NULL DEFAULT 0,          -- 1 — выдан с письмом Google
    granted_at REAL NOT NULL,
    error TEXT,
    PRIMARY KEY (case_id, email)
);
CREATE TABLE IF NOT EXISTS mail_out (           -- LOG-38: письма через Resend (близким, человеку, админам)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid INTEGER,                                -- человек, о котором письмо (стирается с ним); NULL — служебное
    case_id INTEGER,
    kind TEXT NOT NULL,                         -- heir | person_warn | person_fired | admin
    to_addr TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    idem_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (status IN ('held', 'queued', 'accepted', 'failed')),
    tries INTEGER NOT NULL DEFAULT 0,
    resend_id TEXT,
    created_at REAL NOT NULL,
    sent_at REAL,
    error TEXT
);
CREATE TABLE IF NOT EXISTS admins (             -- LOG-38: администраторы; строка не удаляется (журнал ссылается)
    id INTEGER PRIMARY KEY AUTOINCREMENT,       -- «админ №N»
    tg_id INTEGER NOT NULL,
    email TEXT,
    added_at REAL NOT NULL,
    added_by INTEGER,                           -- номер админа; NULL — засев при старте
    removed_at REAL,
    tg_blocked_at REAL                          -- Telegram не доставляет (403)
);
CREATE TABLE IF NOT EXISTS admin_notices (      -- LOG-38: лента уведомлений админки
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    kind TEXT NOT NULL,
    uid INTEGER,                                -- только для стирания вместе с человеком; в ленту не выводится
    case_id INTEGER,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS admin_journal (      -- LOG-38: журнал действий только на дописывание (journal.py)
    n INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    obj TEXT NOT NULL,
    prev TEXT NOT NULL,
    hash TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS admin_journal_no_update BEFORE UPDATE ON admin_journal
BEGIN SELECT RAISE(ABORT, 'append-only'); END;
CREATE TRIGGER IF NOT EXISTS admin_journal_no_delete BEFORE DELETE ON admin_journal
BEGIN SELECT RAISE(ABORT, 'append-only'); END;
CREATE TABLE IF NOT EXISTS alive_tokens (       -- LOG-38: ссылка «Я на связи» из письма; хранится только sha256
    hash TEXT PRIMARY KEY,
    uid INTEGER NOT NULL,
    case_id INTEGER,
    exp REAL NOT NULL,
    used_at REAL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS heirs_warn30 (       -- LOG-38: первое предупреждение (за 30 дней) доставлено в деле
    case_id INTEGER PRIMARY KEY,                -- heirs_case.id; стирается вместе с делом
    life REAL NOT NULL,                         -- срок хранителя (мс), как warn14_for
    at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS guest_tz_guess (     -- LOG-47: пояс в guest_profile.tz угадан, человек его ещё не подтвердил
    uid INTEGER PRIMARY KEY,
    at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS consent_age (        -- LOG-42: человек подтвердил «мне есть 18» вместе с согласием
    uid INTEGER PRIMARY KEY,                    -- возраст и дата рождения не хранятся, только факт подтверждения
    consent_version TEXT NOT NULL,              -- редакция согласия, с которой подтверждено (CONSENT_VERSION)
    at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS guest_access (       -- LOG-45: доступ, расширенный админом вручную (limits.py)
    uid INTEGER PRIMARY KEY,
    extra_month TEXT,                           -- месяц UTC, к которому относится extra_usd
    extra_usd REAL NOT NULL DEFAULT 0,          -- LOG-45 в $; не пишется (cycle_extra), читает миграция LOG-52
    unlimited INTEGER NOT NULL DEFAULT 0,       -- «Безлимит»: личный лимит не действует, общий потолок действует
    set_by INTEGER,                             -- номер админа (admins.id) последнего изменения
    set_at REAL,
    outlier_day TEXT                            -- день UTC последнего предупреждения админам о расходе безлимита
);
CREATE TABLE IF NOT EXISTS access_notice (      -- LOG-45: последнее сообщение человеку о доступе из веб-админки
    uid INTEGER PRIMARY KEY,
    action TEXT NOT NULL,                       -- extend | unlimited_on | unlimited_off | extra_removed | promo_revoked
    at REAL NOT NULL,
    ok INTEGER NOT NULL                         -- 1 — доставлено, 0 — Telegram не принял (доступ всё равно выдан)
);
CREATE TABLE IF NOT EXISTS promo_codes (        -- LOG-50: промокоды (promo.py); uid людей здесь нет
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL,                         -- как показывать: сгенерированный — заглавными, введённый — как ввели
    norm TEXT NOT NULL UNIQUE,                  -- promo.norm: нижний регистр, «ё» → «е»; по нему ищется код
    note TEXT NOT NULL DEFAULT '',              -- «кому выдан»: только для админки, в журнал не попадает
    kind TEXT NOT NULL CHECK (kind IN ('stock', 'monthly')),
    convs INTEGER NOT NULL,                     -- +N разговоров: запас — всего, «в месяц» — каждый месяц
    months INTEGER NOT NULL DEFAULT 0,          -- «в месяц»: сколько месяцев, считая месяц применения
    max_uses INTEGER,                           -- сколько раз можно применить; NULL — без предела
    uses INTEGER NOT NULL DEFAULT 0,            -- сколько раз применён; стирание человека счёт не уменьшает
    until_day TEXT,                             -- последний день применения UTC (YYYY-MM-DD); NULL — без срока
    new_only INTEGER NOT NULL DEFAULT 0,        -- только для новых людей
    active INTEGER NOT NULL DEFAULT 1,          -- выключенный код не применяется; применённое раньше остаётся
    created_by INTEGER,                         -- номер админа (admins.id)
    created_at REAL NOT NULL,
    updated_at REAL,
    revoked_at REAL                             -- последний раз «Снять у всех»
);
CREATE TABLE IF NOT EXISTS promo_uses (         -- LOG-50: кто применил код; N и месяцы — на момент применения
    code_id INTEGER NOT NULL,
    uid INTEGER NOT NULL,
    at REAL NOT NULL,
    kind TEXT NOT NULL,                         -- stock | monthly
    convs INTEGER NOT NULL,                     -- +N целым числом: запас — всего, «в месяц» — каждый месяц
    from_month TEXT NOT NULL,                   -- месяц UTC применения
    until_month TEXT NOT NULL,                  -- «в месяц» — последний месяц прибавки; запас — 9999-12
    via TEXT NOT NULL,                          -- link | chat | app | pending
    revoked_at REAL,                            -- «Снять у всех»: остаток больше не действует
    PRIMARY KEY (code_id, uid)
);
CREATE TABLE IF NOT EXISTS promo_spend (        -- LOG-50: $ из кода; с LOG-51 не пишется, читает только миграция
    code_id INTEGER NOT NULL,
    uid INTEGER NOT NULL,                       -- после стирания человека — GONE_UID
    month TEXT NOT NULL,
    usd REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (code_id, uid, month)
);
CREATE TABLE IF NOT EXISTS guest_cycle (       -- LOG-52: начало личного периода человека; не меняется
    uid INTEGER PRIMARY KEY,
    anchor_at REAL NOT NULL,                    -- момент якоря; период считается по местным датам (limits.py)
    source TEXT NOT NULL                        -- launch (день выкладки LOG-52) | consent (первое согласие)
);
CREATE TABLE IF NOT EXISTS cycle_answers (      -- LOG-52: ответы vetka человека за личный период (limits.py)
    uid INTEGER NOT NULL,
    period INTEGER NOT NULL,                    -- номер 30-дневного периода от якоря: 0, 1, …
    n INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (uid, period)
);
CREATE TABLE IF NOT EXISTS cycle_usd (          -- LOG-52: $ человека за личный период — для скрытого потолка
    uid INTEGER NOT NULL,
    period INTEGER NOT NULL,
    usd REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (uid, period)
);
CREATE TABLE IF NOT EXISTS cycle_extra (        -- LOG-52: «Добавить ответов» — прибавка админа к периоду
    uid INTEGER NOT NULL,
    period INTEGER NOT NULL,
    n INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (uid, period)
);
CREATE TABLE IF NOT EXISTS cycle_flags (        -- LOG-52: состояние лимита человека в периоде
    uid INTEGER NOT NULL,
    period INTEGER NOT NULL,
    extensions INTEGER NOT NULL DEFAULT 0,      -- продления /extend и «Продлить»
    warned INTEGER NOT NULL DEFAULT 0,          -- предупреждение «осталось 20 %» ушло
    warned_last INTEGER NOT NULL DEFAULT 0,     -- предупреждение «последний ответ» ушло
    blocked_at REAL,                            -- лимит закончился (резерв не поместился или ответов нет)
    notified_at REAL,                           -- полный текст «лимит закончился» ушёл
    line_day TEXT,                              -- местный день последней строки «сохранила, отвечу DD.MM»
    back_at REAL,                               -- «лимит обновился» этого периода захвачен (один раз)
    PRIMARY KEY (uid, period)
);
CREATE TABLE IF NOT EXISTS promo_cycles (       -- LOG-52: срок прибавки кода в личных периодах человека
    code_id INTEGER NOT NULL,
    uid INTEGER NOT NULL,
    from_period INTEGER NOT NULL,
    until_period INTEGER NOT NULL,              -- запас — FOREVER_PERIOD
    PRIMARY KEY (code_id, uid)
);
CREATE TABLE IF NOT EXISTS cycle_promo_draws (  -- LOG-52: ответы и их себестоимость, ушедшие из кода, по периодам
    code_id INTEGER NOT NULL,
    uid INTEGER NOT NULL,                       -- после стирания человека — GONE_UID
    period INTEGER NOT NULL,                    -- −1 — ушедшее до LOG-52 (promo_spend, миграция)
    month TEXT NOT NULL,                        -- календарный месяц UTC списания: расход кода за месяц в /promo (LOG-50)
    answers INTEGER NOT NULL DEFAULT 0,
    usd REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (code_id, uid, period, month)
);
CREATE TABLE IF NOT EXISTS promo_pending (      -- LOG-50: код из ссылки ждёт, пока человека пустят в тест
    uid INTEGER PRIMARY KEY,
    code_id INTEGER NOT NULL,
    at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS promo_tries (        -- LOG-50: неудачные попытки ввести код за сутки UTC
    uid INTEGER PRIMARY KEY,
    day TEXT NOT NULL,
    n INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS bot_chats (          -- LOG-62: в каком из двух ботов человек нажал «Старт» (bots.py)
    uid INTEGER NOT NULL,
    bot TEXT NOT NULL,                          -- ключ `bots.KEYS`
    started_at REAL NOT NULL,
    last_at REAL NOT NULL,                      -- последнее действие человека в этом боте; 0 — до LOG-62
    PRIMARY KEY (uid, bot)
);
CREATE TABLE IF NOT EXISTS broadcast_moves (    -- LOG-62: какие строки broadcasts — рассылка о переезде в новый бот
    at REAL PRIMARY KEY                         -- broadcasts.at: схема только растёт, поэтому не столбец
);
CREATE TABLE IF NOT EXISTS link_sources (       -- LOG-74: источник ссылок (сайт, канал, чат); uid людей нет
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,                         -- как показывать; можно кириллицу
    norm TEXT NOT NULL UNIQUE,                  -- links.norm: без регистра и лишних пробелов
    bot TEXT,                                   -- day | voice: сайт, кнопки которого ведут в этот бот (засев); иначе NULL
    created_by INTEGER,                         -- номер админа (admins.id); NULL — vetka (засев)
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS link_places (        -- LOG-74: размещение (баннер, пост, кнопка) — одна ссылка с кодом
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES link_sources(id),
    name TEXT NOT NULL,
    norm TEXT NOT NULL,
    code TEXT NOT NULL UNIQUE,                  -- в ссылке: `start=l_<код>`, `?l=<код>`; не меняется никогда
    button TEXT,                                -- место кнопки сайта (`apply_<место>`) у засеянных размещений; иначе NULL
    note TEXT NOT NULL DEFAULT '',              -- «где и когда размещена», только для админки
    created_by INTEGER,
    created_at REAL NOT NULL,
    UNIQUE (source_id, norm)
);
CREATE TABLE IF NOT EXISTS link_changes (       -- LOG-74: «было → стало» к записи журнала (journal.py) о ссылке
    journal_n INTEGER PRIMARY KEY,              -- admin_journal.n
    before TEXT NOT NULL,
    after TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS link_sources_no_delete BEFORE DELETE ON link_sources
BEGIN SELECT RAISE(ABORT, 'links: no delete'); END;
CREATE TRIGGER IF NOT EXISTS link_places_no_delete BEFORE DELETE ON link_places
BEGIN SELECT RAISE(ABORT, 'links: no delete'); END;
CREATE TRIGGER IF NOT EXISTS link_places_code_fixed BEFORE UPDATE OF code ON link_places WHEN NEW.code IS NOT OLD.code
BEGIN SELECT RAISE(ABORT, 'links: code is fixed'); END;
CREATE TRIGGER IF NOT EXISTS link_changes_no_update BEFORE UPDATE ON link_changes
BEGIN SELECT RAISE(ABORT, 'append-only'); END;
CREATE TRIGGER IF NOT EXISTS link_changes_no_delete BEFORE DELETE ON link_changes
BEGIN SELECT RAISE(ABORT, 'append-only'); END;
CREATE TABLE IF NOT EXISTS money_ai (           -- LOG-78: траты на ИИ по поставщикам, без людей и псевдонимов
    month TEXT NOT NULL,                        -- YYYY-MM по UTC
    kind TEXT NOT NULL,                         -- people (часть guest_spend) | self (самопроверка) | service
    provider TEXT NOT NULL,                     -- anthropic | openai
    usd REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (month, kind, provider)
);
CREATE TABLE IF NOT EXISTS money_items (        -- LOG-78: строка «Денег», которую ведёт админ
    id INTEGER PRIMARY KEY,
    side TEXT NOT NULL DEFAULT 'cost',          -- cost; income — место под выручку, пока не пишется
    name TEXT NOT NULL,
    norm TEXT NOT NULL,                         -- links.norm; у живых строк не повторяется
    every TEXT NOT NULL CHECK (every IN ('month', 'year', 'once')),
    created_by INTEGER,                         -- номер админа; NULL — vetka (засев)
    created_at REAL NOT NULL,
    removed_at REAL                             -- удалена: в расчёт не входит, данные и журнал остаются
);
CREATE UNIQUE INDEX IF NOT EXISTS money_items_norm ON money_items(norm) WHERE removed_at IS NULL;
CREATE TABLE IF NOT EXISTS money_sums (         -- LOG-78: суммы строки
    item_id INTEGER NOT NULL REFERENCES money_items(id),
    month TEXT NOT NULL,
    only INTEGER NOT NULL CHECK (only IN (0, 1)),  -- 0 — с этого месяца и дальше, 1 — только этот месяц
    cents INTEGER NOT NULL,                     -- сотые доли валюты счёта; у годовой строки при only=0 — за год
    currency TEXT NOT NULL,                     -- USD | EUR | RUB
    rate REAL NOT NULL CHECK (rate > 0),        -- сколько единиц валюты за 1 $
    by INTEGER,
    at REAL NOT NULL,
    PRIMARY KEY (item_id, month, only)
);
CREATE TABLE IF NOT EXISTS money_bills (        -- LOG-78: сумма из счёта поставщика ИИ
    month TEXT NOT NULL,
    provider TEXT NOT NULL,
    cents INTEGER NOT NULL,
    currency TEXT NOT NULL,
    rate REAL NOT NULL CHECK (rate > 0),
    note TEXT NOT NULL DEFAULT '',
    by INTEGER,
    at REAL NOT NULL,
    PRIMARY KEY (month, provider)
);
CREATE TABLE IF NOT EXISTS money_cloud (        -- LOG-78: счёт Google по месяцам и сервисам (`money.CloudFeed`)
    month TEXT NOT NULL,                        -- месяц счёта Google
    service TEXT NOT NULL,
    amount REAL NOT NULL,                       -- в валюте платёжного аккаунта: со скидками, кредитами и налогом
    currency TEXT NOT NULL,
    usd REAL NOT NULL,
    PRIMARY KEY (month, service)
);
"""

OWNER_DIR = "."  # каталог прежнего ящика владельца (до LOG-40): ящиком больше не бывает, только уборка и отказы
LEGACY_SETTINGS = ("owner_storage", "keeper_on_drive")  # LOG-40: ключи старого режима владельца
LEGACY_STATE = ("tg_offset_migrated", "migrate_listed_at", "migrate_verify", "keeper_legacy")
CYCLES_MIGRATED = "log52_cycles"  # LOG-52: state — якоря «день выкладки», коды и прибавки переведены в периоды
FOREVER_PERIOD = 10 ** 9  # LOG-52: `promo_cycles.until_period` у запаса без срока
GUEST_DIR = re.compile(r"users/[0-9a-f]{32}")
CONSENT_VERSION = "2026-12-15"  # редакция политики vetka.day/privacy, на которую соглашается гость
ERASE_DELAY = 7 * 86400  # этап 10: с от просьбы удалить данные до стирания; до срока человек может передумать
GONE_UID = 0  # этап 10: `guest_spend` удалённых людей — обезличенной строкой uid=0, пул месяца не освобождается
MAX_PENDING = 20  # ожидающих заявок одновременно: сверх лимита заявка не создаётся, владельцу ничего не уходит
NICK = re.compile(r"[a-z0-9_]{5,32}")
IMPORT_PAID_KEY = "import_paid"  # LOG-39: settings — расходы импорта старого дневника в лимит человека (по умолчанию нет)
PROFILE_FIELDS = ("country", "name", "gender", "tz")
WORD_TRIES = 5
MAX_NONCES = 5  # живых nonce OAuth на человека: при выдаче нового старые сверх лимита стираются
DONE_TTL = 1800  # сколько повторять сообщение «Диск подключён», если Telegram не отвечает
ASR_LOCAL_KEY = "asr_local"  # settings: голос сначала расшифровывает сама vetka (LOG-677)
FIRST_OFF_KEY = "first_off"  # settings: сообщения первой выключены у всех (SPEC п. 60)
FEATURES = {"heirs": False}  # этап 6: допустимые флаги и значения по умолчанию («Оставить дневник близким» — выкл)
MAX_HEIRS = 5  # LOG-38: адресов близких у человека
EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")  # LOG-38: простая проверка адреса (fullmatch)
EMAIL_MAX = 254
MAIL_STATUSES = frozenset({"held", "queued", "accepted", "failed"})  # LOG-38: статусы `mail_out`
MAIL_TRIES = 5  # LOG-38: попыток отправки письма до `failed`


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
class DriveAsk:
    uid: int
    attempt: str
    enc: bytes
    state: str  # new — вопрос ещё не ушёл | asked | yes | no | late — срок вышел | done — подключён, сообщение не ушло
    exp: float
    asked_at: float | None
    reminded: bool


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


def _new_box_dir() -> str:
    return f"users/{uuid.uuid4().hex}"


def safe_box_dir(box_dir: str) -> bool:
    """Каталог ящика только `users/<uuid4 hex>` (LOG-40: «.» прежнего ящика владельца — больше не ящик): строка из
    БД не уводит путь за пределы `data_dir`."""
    return bool(GUEST_DIR.fullmatch(box_dir))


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
    def drop_legacy_owner(self) -> bool:
        """LOG-40, разовая уборка при старте: владелец больше не пользователь по особому пути, `OWNER_TELEGRAM_ID` даёт
        только роль админа (`admins`). Строка `people` с ролью `owner` или каталогом «.» (прежний ящик владельца) и всё,
        что `control.db` хранит по этому uid как о пользователе (профиль, заявка, Диск и nonce OAuth, лимит, флаги,
        близкие, дела передачи, просьба удалить), удаляются одной транзакцией; ещё — ключи старого режима в
        `settings` и `state`. `admins` и `admin_journal` не трогаются; файлы в `data_dir` (`log.db`, `media/`, `wp/`)
        и папка на Диске — тоже; токен Google не отзывается, удаляется только строка. Схема не меняется. Строки нет —
        ничего не делает. → было ли что убирать."""
        with _Tx(self.conn):
            uids = [r["uid"] for r in self.conn.execute(
                "SELECT uid FROM people WHERE role='owner' OR box_dir=?", (OWNER_DIR,))]
            n = 0
            for uid in uids:
                self._forget_rows(uid, "")  # событий метрик у владельца не было: псевдоним не нужен
                n += self.conn.execute("DELETE FROM deletions WHERE uid=?", (uid,)).rowcount
                n += self.conn.execute("DELETE FROM people WHERE uid=?", (uid,)).rowcount
            for table, keys in (("settings", LEGACY_SETTINGS), ("state", LEGACY_STATE)):
                n += self.conn.execute(f"DELETE FROM {table} WHERE key IN ({','.join('?' * len(keys))})",
                                       keys).rowcount
            n += self.conn.execute("DELETE FROM migrate_files").rowcount
            return n > 0

    def add_guest(self, uid: int) -> str:
        """Гость с ящиком `users/<uuid4>` (этап 8: вызывает `box.Registry.admit`). Уже есть — каталог без изменений.
        Этап 2: без согласия текущей версии и пройденного онбординга — `ValueError`, ящик не создаётся."""
        row = self.conn.execute("SELECT box_dir FROM people WHERE uid=?", (uid,)).fetchone()
        if row is not None:
            return row["box_dir"]
        if not self.guest_ready(uid):
            raise ValueError("guest not ready")
        box_dir = _new_box_dir()
        self.conn.execute("INSERT INTO people(uid, role, box_dir, status, created_at) VALUES(?, 'guest', ?, 'active', ?)",
                          (uid, box_dir, self.clock()))
        return box_dir

    def person(self, uid: Any) -> Person | None:
        if type(uid) is not int:
            return None
        row = self.conn.execute("SELECT uid, role, box_dir, status FROM people WHERE uid=?", (uid,)).fetchone()
        return Person(row["uid"], row["role"], row["box_dir"], row["status"]) if row else None

    def people(self) -> list[Person]:
        """Активные люди по времени допуска."""
        rows = self.conn.execute("SELECT uid, role, box_dir, status FROM people WHERE status='active' "
                                 "ORDER BY created_at, uid").fetchall()
        return [Person(r["uid"], r["role"], r["box_dir"], r["status"]) for r in rows]

    def owner_uid(self) -> int | None:
        """Telegram id админа №1 (`OWNER_TELEGRAM_ID`, `admins_seed`) — адрес уведомлений о заявках и просьбах
        продлить лимит. LOG-40: это только роль админа, не пользователь — ящик у него есть, лишь если он сам прошёл
        путь гостя."""
        row = self.conn.execute("SELECT tg_id FROM admins WHERE removed_at IS NULL ORDER BY id").fetchone()
        return row["tg_id"] if row else None

    def stopped(self) -> bool:
        """Общий стоп: по умолчанию включён."""
        return self.get_setting("stop", True) is not False

    def import_paid(self) -> bool:
        """LOG-39: `settings.import_paid` — вызовы моделей при импорте старого дневника идут в лимит человека и общий
        потолок. По умолчанию выключен: импорт не съедает лимит. Только учёт; кнопки в админке нет."""
        return self.get_setting(IMPORT_PAID_KEY, False) is True

    def set_stop(self, on: bool) -> None:
        """Общий стоп вкл/выкл (этап 8): только явное действие владельца в веб-админке; при старте не вызывается."""
        self.set_setting("stop", bool(on))

    def first_off(self) -> bool:
        """Сообщения первой выключены у всех (SPEC п. 60). По умолчанию — включены."""
        return self.get_setting(FIRST_OFF_KEY, False) is True

    def set_first_off(self, off: bool) -> bool:
        """Выключатель в админке, действует сразу. → было ли изменение."""
        if self.first_off() == bool(off):
            return False
        self.set_setting(FIRST_OFF_KEY, bool(off))
        return True

    def asr_local(self) -> bool:
        """Голос сначала расшифровывает сама vetka (LOG-677, `asr.py`). По умолчанию — да."""
        return self.get_setting(ASR_LOCAL_KEY, True) is not False

    def set_asr_local(self, on: bool) -> bool:
        """Переключатель в админке, действует со следующего голосового. → было ли изменение."""
        if self.asr_local() == bool(on):
            return False
        self.set_setting(ASR_LOCAL_KEY, bool(on))
        return True

    def ready_guests(self) -> list[int]:
        """Гости с согласием текущей версии и пройденным онбордингом (этап 8: допуск на ходу и рассылка). Этап 10:
        без тех, кто попросил удалить данные. LOG-40: админы — такие же гости, без исключений."""
        rows = self.conn.execute("SELECT uid FROM guest_profile WHERE step='done' AND consent_version=? "
                                 "AND uid NOT IN (SELECT uid FROM deletions) "
                                 "ORDER BY created_at, uid", (CONSENT_VERSION,)).fetchall()
        return [r["uid"] for r in rows]

    def admitted(self, uid: Any) -> bool:
        """Человек допущен, только если он активный, общий стоп выключен и (этап 2) есть согласие текущей версии и
        пройденный онбординг; этап 10 — и нет просьбы удалить данные (`guest_ready`). LOG-40: исключений нет — и для
        админов."""
        p = self.person(uid)
        if p is None or p.status != "active" or p.owner:
            return False
        return not self.stopped() and self.guest_ready(uid)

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

    def accept_consent(self, uid: int, adult: bool) -> bool:
        """«Мне есть 18 лет, принимаю»: шаг `consent` → `name` (LOG-47; до него — `country`), версия и время согласия. LOG-42: без явного
        подтверждения возраста (`adult is True`) согласие не записывается; с ним — одной транзакцией и отметка
        `consent_age` (факт и редакция согласия, без возраста). Повтор — False."""
        if adult is not True:
            return False
        now = self.clock()
        with _Tx(self.conn):
            cur = self.conn.execute("UPDATE guest_profile SET step='name', consent_version=?, consent_at=?, "
                                    "updated_at=? WHERE uid=? AND step='consent'", (CONSENT_VERSION, now, now, uid))
            if cur.rowcount == 0:
                return False
            self.conn.execute("INSERT OR REPLACE INTO consent_age(uid, consent_version, at) VALUES(?, ?, ?)",
                              (uid, CONSENT_VERSION, now))
            # LOG-52: начало личного периода — первое согласие; повторное согласие (новая редакция) его не сдвигает
            self.conn.execute("INSERT OR IGNORE INTO guest_cycle(uid, anchor_at, source) VALUES(?, ?, 'consent')",
                              (uid, now))
        return True

    def profile_set(self, uid: int, **fields: Any) -> bool:
        """LOG-47: поле профиля без смены шага — страна, род или пояс, которые vetka спросила позже онбординга."""
        bad = set(fields) - set(PROFILE_FIELDS)
        if bad or not fields:
            raise ValueError(sorted(bad))
        sets = ", ".join(f"{k}=?" for k in fields)
        cur = self.conn.execute(f"UPDATE guest_profile SET {sets}, updated_at=? WHERE uid=?",
                                (*fields.values(), self.clock(), uid))
        return cur.rowcount > 0

    def tz_guess_mark(self, uid: int) -> None:
        """LOG-47: пояс профиля угадан, а не выбран — vetka уточнит его позже."""
        self.conn.execute("INSERT OR REPLACE INTO guest_tz_guess(uid, at) VALUES(?, ?)", (uid, self.clock()))

    def tz_guessed(self, uid: Any) -> bool:
        if type(uid) is not int:
            return False
        return self.conn.execute("SELECT 1 FROM guest_tz_guess WHERE uid=?", (uid,)).fetchone() is not None

    def tz_confirm(self, uid: int, tz: str | None = None) -> bool:
        """LOG-47: человек подтвердил пояс («Да, верно») или выбрал другой (`tz`). → изменилось ли что-то."""
        with _Tx(self.conn):
            n = self.conn.execute("DELETE FROM guest_tz_guess WHERE uid=?", (uid,)).rowcount
            if tz is not None:
                n += self.conn.execute("UPDATE guest_profile SET tz=?, updated_at=? WHERE uid=?",
                                       (tz, self.clock(), uid)).rowcount
        return n > 0

    def consent_age(self, uid: Any) -> str | None:
        """LOG-42: редакция согласия, с которой человек подтвердил «мне есть 18»; не подтверждал — None."""
        if type(uid) is not int:
            return None
        row = self.conn.execute("SELECT consent_version FROM consent_age WHERE uid=?", (uid,)).fetchone()
        return row["consent_version"] if row else None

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
        OAuth, лимит и трата, флаги функций, его близкий; этап 12 — вопросы отзыва и его ответы; LOG-38 — адреса
        близких, своя почта, дела передачи, выдачи, письма, уведомления админам о нём и токены «Я на связи»), — одной
        транзакцией. Журнал админов не трогается: в нём нет uid, имён и почт. → было ли что стирать. Если человек
        сам чей-то близкий, связь у того снимается (статус `pending`). `people` и `deletions` не трогаются. Этап 10:
        `/forget` сюда больше не ведёт — шлюз ставит просьбу (`erase_request`), а через 7 дней `erase_final` зовёт
        эту же часть внутри своей транзакции. Отзыв токена у Google — забота вызывающего (`erase.Eraser`)."""
        with _Tx(self.conn):
            return self._forget_rows(uid, who)

    def _forget_rows(self, uid: int, who: str) -> bool:
        """Тело `forget` без своей транзакции (этап 10: часть `erase_final`). LOG-50: расход человека по промокодам
        сначала переписывается на `GONE_UID` — расход по коду остаётся, связь с человеком пропадает."""
        if type(uid) is int and uid != GONE_UID:
            self.conn.execute(
                "INSERT INTO promo_spend(code_id, uid, month, usd) SELECT code_id, ?, month, usd FROM promo_spend "
                "WHERE uid=? AND true ON CONFLICT(code_id, uid, month) DO UPDATE SET usd = usd + excluded.usd",
                (GONE_UID, uid))
            self.conn.execute(  # LOG-52: ведомость ответов по кодам и периодам — так же
                "INSERT INTO cycle_promo_draws(code_id, uid, period, month, answers, usd) SELECT code_id, ?, period, "
                "month, answers, usd FROM cycle_promo_draws WHERE uid=? AND true ON CONFLICT(code_id, uid, period, "
                "month) DO UPDATE SET answers = answers + excluded.answers, usd = usd + excluded.usd", (GONE_UID, uid))
        n = 0
        for sql, arg in (("DELETE FROM guest_profile WHERE uid=?", uid),
                         ("DELETE FROM consent_age WHERE uid=?", uid),  # LOG-42
                         ("DELETE FROM bot_chats WHERE uid=?", uid),  # LOG-62
                         ("DELETE FROM guest_tz_guess WHERE uid=?", uid),  # LOG-47
                         ("DELETE FROM applications WHERE uid=?", uid),
                         ("DELETE FROM allow WHERE uid=?", uid),
                         ("DELETE FROM drive WHERE uid=?", uid),
                         ("DELETE FROM drive_oauth WHERE uid=?", uid),
                         ("DELETE FROM drive_ask WHERE uid=?", uid),
                         ("DELETE FROM drive_revoke WHERE uid=?", uid),
                         ("DELETE FROM guest_limit WHERE uid=?", uid),
                         ("DELETE FROM guest_spend WHERE uid=?", uid),
                         ("DELETE FROM guest_access WHERE uid=?", uid),  # LOG-45
                         ("DELETE FROM access_notice WHERE uid=?", uid),  # LOG-45
                         ("DELETE FROM promo_uses WHERE uid=?", uid),  # LOG-50
                         ("DELETE FROM promo_spend WHERE uid=?", uid),  # перед этим переписаны на GONE_UID
                         ("DELETE FROM cycle_promo_draws WHERE uid=?", uid),  # LOG-52: тоже
                         ("DELETE FROM guest_cycle WHERE uid=?", uid),
                         ("DELETE FROM cycle_answers WHERE uid=?", uid),
                         ("DELETE FROM cycle_usd WHERE uid=?", uid),
                         ("DELETE FROM cycle_extra WHERE uid=?", uid),
                         ("DELETE FROM cycle_flags WHERE uid=?", uid),
                         ("DELETE FROM promo_cycles WHERE uid=?", uid),
                         ("DELETE FROM promo_pending WHERE uid=?", uid),
                         ("DELETE FROM promo_tries WHERE uid=?", uid),
                         ("DELETE FROM features WHERE uid=?", uid),
                         ("DELETE FROM heirs_contact WHERE uid=?", uid),
                         ("DELETE FROM feedback_asks WHERE uid=?", uid),  # этап 12: вопросы и ответы
                         # LOG-38: адреса близких, своя почта, дела, выдачи, письма, лента и токены «Я на связи»
                         ("DELETE FROM heirs_emails WHERE uid=?", uid),
                         ("DELETE FROM heirs_self WHERE uid=?", uid),
                         ("DELETE FROM heirs_pending WHERE uid=?", uid),
                         ("DELETE FROM heirs_grants WHERE case_id IN (SELECT id FROM heirs_case WHERE uid=?)", uid),
                         ("DELETE FROM heirs_warn30 WHERE case_id IN (SELECT id FROM heirs_case WHERE uid=?)", uid),
                         ("DELETE FROM heirs_case WHERE uid=?", uid),
                         ("DELETE FROM mail_out WHERE uid=?", uid),
                         ("DELETE FROM admin_notices WHERE uid=?", uid),
                         ("DELETE FROM alive_tokens WHERE uid=?", uid),
                         ("DELETE FROM events WHERE who=?", who),
                         ("DELETE FROM event_who WHERE who=?", who),
                         ("DELETE FROM event_life WHERE who=?", who),  # LOG-44
                         ("DELETE FROM cost WHERE who=?", who)):
            n += self.conn.execute(sql, (arg,)).rowcount
        # этап 7: человек сам чей-то близкий — связь у того снимается
        n += self.conn.execute("UPDATE heirs_contact SET status='pending', contact_id=NULL, confirmed_at=NULL, "
                               "updated_at=? WHERE contact_id=?", (self.clock(), uid)).rowcount
        return n > 0

    # --- удаление человека (этап 10, `erase.py`) ---------------------------------------------------------------
    def knows(self, uid: Any, who: str) -> bool:
        """Хранится ли о человеке хоть что-то: строка `people`, профиль, заявка, ник, Диск, лимит, флаги, близкий
        (его или он сам чей-то), вопросы отзыва и ответы (этап 12), события метрик по псевдониму `who`, просьба
        удалить. LOG-62: `bot_chats` не спрашиваем — строка есть только у того, о ком хранится что-то ещё, и у админов."""
        if type(uid) is not int:
            return False
        for sql, arg in (("SELECT 1 FROM people WHERE uid=?", uid), ("SELECT 1 FROM guest_profile WHERE uid=?", uid),
                         ("SELECT 1 FROM consent_age WHERE uid=?", uid),
                         ("SELECT 1 FROM guest_tz_guess WHERE uid=?", uid),
                         ("SELECT 1 FROM applications WHERE uid=?", uid), ("SELECT 1 FROM allow WHERE uid=?", uid),
                         ("SELECT 1 FROM drive WHERE uid=?", uid), ("SELECT 1 FROM drive_oauth WHERE uid=?", uid),
                         ("SELECT 1 FROM drive_ask WHERE uid=?", uid),
                         ("SELECT 1 FROM drive_revoke WHERE uid=?", uid),
                         ("SELECT 1 FROM guest_limit WHERE uid=?", uid), ("SELECT 1 FROM guest_spend WHERE uid=?", uid),
                         ("SELECT 1 FROM guest_access WHERE uid=?", uid),
                         ("SELECT 1 FROM access_notice WHERE uid=?", uid),
                         ("SELECT 1 FROM promo_uses WHERE uid=?", uid), ("SELECT 1 FROM promo_spend WHERE uid=?", uid),
                         ("SELECT 1 FROM cycle_promo_draws WHERE uid=?", uid),
                         ("SELECT 1 FROM guest_cycle WHERE uid=?", uid), ("SELECT 1 FROM cycle_answers WHERE uid=?", uid),
                         ("SELECT 1 FROM cycle_usd WHERE uid=?", uid), ("SELECT 1 FROM cycle_extra WHERE uid=?", uid),
                         ("SELECT 1 FROM cycle_flags WHERE uid=?", uid), ("SELECT 1 FROM promo_cycles WHERE uid=?", uid),
                         ("SELECT 1 FROM promo_pending WHERE uid=?", uid),
                         ("SELECT 1 FROM promo_tries WHERE uid=?", uid),
                         ("SELECT 1 FROM features WHERE uid=?", uid), ("SELECT 1 FROM heirs_contact WHERE uid=?", uid),
                         ("SELECT 1 FROM heirs_contact WHERE contact_id=?", uid),
                         ("SELECT 1 FROM feedback_asks WHERE uid=?", uid),
                         ("SELECT 1 FROM heirs_emails WHERE uid=?", uid), ("SELECT 1 FROM heirs_self WHERE uid=?", uid),
                         ("SELECT 1 FROM heirs_pending WHERE uid=?", uid), ("SELECT 1 FROM heirs_case WHERE uid=?", uid),
                         ("SELECT 1 FROM mail_out WHERE uid=?", uid), ("SELECT 1 FROM admin_notices WHERE uid=?", uid),
                         ("SELECT 1 FROM alive_tokens WHERE uid=?", uid),
                         ("SELECT 1 FROM deletions WHERE uid=?", uid), ("SELECT 1 FROM event_who WHERE who=?", who),
                         ("SELECT 1 FROM event_life WHERE who=?", who), ("SELECT 1 FROM cost WHERE who=?", who)):
            if self.conn.execute(sql, (arg,)).fetchone() is not None:
                return True
        return False

    def erase_request(self, uid: Any, delay: float = ERASE_DELAY) -> float | None:
        """Просьба удалить данные → срок стирания `due_at`. Повтор возвращает прежний срок (условный `INSERT OR
        IGNORE`). Неверному uid и строке прежнего владельца (до уборки LOG-40) строка не создаётся — None; админ-гость
        удаляется как любой гость, роль админа остаётся. `delay` = 0 — только сброс админа (`Eraser.reset_owner`)."""
        if type(uid) is not int:
            return None
        p = self.person(uid)
        if p is not None and (p.owner or p.box_dir == OWNER_DIR):
            return None
        now = self.clock()
        self.conn.execute("INSERT OR IGNORE INTO deletions(uid, requested_at, due_at) VALUES(?, ?, ?)",
                          (uid, now, now + delay))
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
        `people` гостя и просьба `deletions`. Строку прежнего владельца (роль `owner` или каталог «.», до уборки LOG-40)
        не трогает — False без изменений; `admins` не трогает никогда. → было ли что стирать."""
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

    # --- адреса близких и передача (LOG-38, `heirs.py`) ---------------------------------------------------------
    @staticmethod
    def _token_hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def heirs_contact(self, uid: Any) -> dict | None:
        """Строка близкого этапа 7 (схема только растёт): читают только подсказка мини-приложения и стирание."""
        if type(uid) is not int:
            return None
        row = self.conn.execute("SELECT * FROM heirs_contact WHERE uid=?", (uid,)).fetchone()
        return dict(row) if row else None

    def heirs_emails(self, uid: Any) -> list[str]:
        """Подтверждённые адреса близких человека по порядку формы."""
        if type(uid) is not int:
            return []
        return [r["email"] for r in self.conn.execute("SELECT email FROM heirs_emails WHERE uid=? ORDER BY pos",
                                                      (uid,))]

    def heirs_self(self, uid: Any) -> dict | None:
        """Своя почта человека и сроки подтверждения (`heirs_self`); нет строки — None."""
        if type(uid) is not int:
            return None
        row = self.conn.execute("SELECT * FROM heirs_self WHERE uid=?", (uid,)).fetchone()
        return dict(row) if row else None

    def heirs_propose(self, uid: int, emails: list[str], self_email: str | None) -> int:
        """Новый список ждёт кнопки в чате → номер предложения; прежнее ждущее предложение снимается. Адреса уже
        проверены (`heirs.clean_emails`)."""
        if len(emails) > MAX_HEIRS:
            raise ValueError("too many emails")
        with _Tx(self.conn):  # действует только последнее предложение: кнопки под прежним — «устарело»
            self.conn.execute("DELETE FROM heirs_pending WHERE uid=?", (uid,))
            cur = self.conn.execute("INSERT INTO heirs_pending(uid, emails, self_email, created_at) "
                                    "VALUES(?, ?, ?, ?)", (uid, json.dumps(emails), self_email or None, self.clock()))
            return int(cur.lastrowid)

    def heirs_pending_msg(self, pid: int, message_id: int) -> None:
        self.conn.execute("UPDATE heirs_pending SET message_id=? WHERE id=?", (message_id, pid))

    def heirs_pending(self, uid: Any, pid: Any = None) -> dict | None:
        """Ждущее предложение человека: по номеру или последнее. Чужое или погашенное — None."""
        if type(uid) is not int or (pid is not None and type(pid) is not int):
            return None
        if pid is None:
            row = self.conn.execute("SELECT * FROM heirs_pending WHERE uid=? ORDER BY id DESC", (uid,)).fetchone()
        else:
            row = self.conn.execute("SELECT * FROM heirs_pending WHERE uid=? AND id=?", (uid, pid)).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["emails"] = json.loads(out["emails"])
        return out

    def heirs_apply(self, uid: int, pid: int) -> bool:
        """«Подтвердить»: предложение заменяет список одной транзакцией, ставит `confirmed_at`, прочие ждущие
        предложения человека гасятся. Чужое, повторное или устаревшее — False без изменений."""
        with _Tx(self.conn):
            row = self.conn.execute("SELECT emails, self_email FROM heirs_pending WHERE id=? AND uid=?",
                                    (pid, uid)).fetchone()
            if row is None:
                return False
            emails = json.loads(row["emails"])[:MAX_HEIRS]
            self.conn.execute("DELETE FROM heirs_emails WHERE uid=?", (uid,))
            for pos, email in enumerate(emails):
                self.conn.execute("INSERT INTO heirs_emails(uid, pos, email) VALUES(?, ?, ?)", (uid, pos, email))
            now = self.clock()
            self.conn.execute(
                "INSERT INTO heirs_self(uid, email, confirmed_at) VALUES(?, ?, ?) ON CONFLICT(uid) DO UPDATE SET "
                "email=excluded.email, confirmed_at=excluded.confirmed_at", (uid, row["self_email"], now))
            self.conn.execute("DELETE FROM heirs_pending WHERE uid=?", (uid,))
            return True

    def heirs_discard(self, uid: int, pid: int) -> bool:
        """«Отменить»: предложение стирается, подтверждённый список остаётся прежним."""
        return self.conn.execute("DELETE FROM heirs_pending WHERE id=? AND uid=?", (pid, uid)).rowcount > 0

    def heirs_reviewed(self, uid: int) -> bool:
        """«Всё верно» на полугодовой проверке."""
        return self.conn.execute("UPDATE heirs_self SET reviewed_at=? WHERE uid=?", (self.clock(), uid)).rowcount > 0

    def heirs_review_sent(self, uid: int) -> bool:
        return self.conn.execute("UPDATE heirs_self SET review_sent_at=? WHERE uid=?",
                                 (self.clock(), uid)).rowcount > 0

    def heirs_ready(self, uid: Any) -> bool:
        """Передача может работать: флаг `heirs` включён и есть хотя бы один подтверждённый адрес."""
        if type(uid) is not int or not self.feature(uid, "heirs"):
            return False
        return self.conn.execute("SELECT 1 FROM heirs_emails WHERE uid=?", (uid,)).fetchone() is not None

    def heirs_active(self) -> list[dict]:
        """Люди, у которых передача может работать (`heirs_ready`), с отметками шагов их дела (`heirs_case`)."""
        rows = self.conn.execute(
            "SELECT DISTINCT e.uid, c.id AS case_id, c.life, w.life AS warn30_for, c.warn14_for, c.warn3_for, "
            "c.warn3_at, c.warned_at, c.fired_for, c.fired_at, c.person_blocked_at, c.state FROM heirs_emails e "
            "JOIN features f ON f.uid = e.uid AND f.key = 'heirs' AND f.enabled = 1 "
            "LEFT JOIN heirs_case c ON c.uid = e.uid LEFT JOIN heirs_warn30 w ON w.case_id = c.id "
            "ORDER BY e.uid").fetchall()
        return [dict(r) for r in rows]

    def heirs_case(self, uid: Any) -> dict | None:
        if type(uid) is not int:
            return None
        row = self.conn.execute("SELECT * FROM heirs_case WHERE uid=?", (uid,)).fetchone()
        return dict(row) if row else None

    def heirs_case_by_id(self, case_id: Any) -> dict | None:
        if type(case_id) is not int:
            return None
        row = self.conn.execute("SELECT * FROM heirs_case WHERE id=?", (case_id,)).fetchone()
        return dict(row) if row else None

    def heirs_case_for(self, uid: int, life: float) -> dict:
        """Дело человека для срока `life`. Новое значение срока открывает новое дело (новый номер, отметки и выдачи
        прежнего стираются: хранитель считает новый срок с нуля). Отметка «заблокировал vetka» переносится."""
        with _Tx(self.conn):
            row = self.conn.execute("SELECT * FROM heirs_case WHERE uid=?", (uid,)).fetchone()
            if row is not None and row["life"] == life:
                return dict(row)
            blocked = row["person_blocked_at"] if row is not None else None
            if row is not None:
                self.conn.execute("DELETE FROM heirs_grants WHERE case_id=?", (row["id"],))
                self.conn.execute("DELETE FROM heirs_warn30 WHERE case_id=?", (row["id"],))
                self.conn.execute("DELETE FROM heirs_case WHERE id=?", (row["id"],))
            self.conn.execute("INSERT INTO heirs_case(uid, life, person_blocked_at, updated_at) VALUES(?, ?, ?, ?)",
                              (uid, life, blocked, self.clock()))
            return dict(self.conn.execute("SELECT * FROM heirs_case WHERE uid=?", (uid,)).fetchone())

    def heirs_cases(self, limit: int = 100) -> list[dict]:
        """Дела для админки, новые сверху: без uid."""
        rows = self.conn.execute("SELECT id, life, warned_at, warn3_at, fired_at, state, updated_at FROM heirs_case "
                                 "ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def heirs_case_uid(self, case_id: Any) -> int | None:
        """Uid дела — только для псевдонима в админке и стирания; наружу не отдаётся."""
        row = self.heirs_case_by_id(case_id)
        return row["uid"] if row else None

    def heirs_case_warned(self, case_id: int, step: str, life: float, at: float) -> bool:
        """Предупреждение `warn14` | `warn3` доставлено: отметка, `state='warned'`. `warn3` отмечает и `warn14`.
        `warn30` — только отметка в `heirs_warn30`: состояние дела и `warned_at` не меняются (админов не касается)."""
        if step == "warn30":
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO heirs_warn30(case_id, life, at) SELECT id, ?, ? FROM heirs_case "
                "WHERE id=? AND state != 'fired'", (life, at, case_id))
            return cur.rowcount > 0
        if step == "warn14":
            sql, args = "warn14_for=?", (life,)
        elif step == "warn3":
            sql, args = "warn14_for=?, warn3_for=?, warn3_at=?", (life, life, at)
        else:
            raise ValueError(step)
        cur = self.conn.execute(f"UPDATE heirs_case SET {sql}, warned_at=?, state='warned', updated_at=? "
                                "WHERE id=? AND state != 'fired'", (*args, at, self.clock(), case_id))
        return cur.rowcount > 0

    def heirs_case_back(self, case_id: int) -> bool:
        """Человек вышел на связь после предупреждения: `warned` → `back` один раз."""
        cur = self.conn.execute("UPDATE heirs_case SET state='back', updated_at=? WHERE id=? AND state='warned'",
                                (self.clock(), case_id))
        return cur.rowcount > 0

    def heirs_case_blocked(self, case_id: int, at: float) -> bool:
        cur = self.conn.execute("UPDATE heirs_case SET person_blocked_at=?, updated_at=? WHERE id=?",
                                (at, self.clock(), case_id))
        return cur.rowcount > 0

    def heirs_fire_mark(self, case_id: int, life: float) -> bool:
        """Отметка срабатывания до выдачи доступа: один раз на значение срока. → поставлена ли сейчас."""
        cur = self.conn.execute(
            "UPDATE heirs_case SET fired_for=?, updated_at=? WHERE id=? AND (fired_for IS NULL OR fired_for != ?) "
            "AND state != 'fired'", (life, self.clock(), case_id, life))
        return cur.rowcount > 0

    def heirs_fire_undo(self, case_id: int, life: float) -> bool:
        """Передача не закончена (проверка, сеть, «нужен switch») — снять свою отметку, хранитель повторит."""
        cur = self.conn.execute("UPDATE heirs_case SET fired_for=NULL, updated_at=? WHERE id=? AND fired_for=? "
                                "AND state != 'fired'", (self.clock(), case_id, life))
        return cur.rowcount > 0

    def heirs_case_state(self, case_id: int, state: str, expect: str | None = None) -> bool:
        """Смена состояния дела (`need_switch`, `fired`); `expect` — условный переход."""
        sql = "UPDATE heirs_case SET state=?, updated_at=?" + (", fired_at=?" if state == "fired" else "")
        args: list = [state, self.clock()] + ([self.clock()] if state == "fired" else [])
        sql += " WHERE id=?"
        args.append(case_id)
        if expect is not None:
            sql += " AND state=?"
            args.append(expect)
        elif state != "fired":
            sql += " AND state != ?"
            args.append(state)
        return self.conn.execute(sql, args).rowcount > 0

    def heirs_grants(self, case_id: int) -> dict[str, dict]:
        rows = self.conn.execute("SELECT * FROM heirs_grants WHERE case_id=?", (case_id,))
        return {r["email"]: dict(r) for r in rows}

    def heirs_grant_pending(self, case_id: int, email: str) -> None:
        """Намерение выдать доступ — до запроса к Google: если ответ потеряется, а выдача дошла, строка покажет, что
        отзывать (по адресу). Прежняя строка (неудавшийся отзыв) сохраняет свой id."""
        self.conn.execute("INSERT INTO heirs_grants(case_id, email, permission_id, notify, granted_at, error) "
                          "VALUES(?, ?, NULL, 0, ?, 'grant_pending') ON CONFLICT(case_id, email) DO UPDATE SET "
                          "error='grant_pending'", (case_id, email, self.clock()))

    def heirs_grant_set(self, case_id: int, email: str, permission_id: str, notify: bool) -> None:
        """Google подтвердил выдачу: id доступа, строка считается выданной."""
        self.conn.execute("UPDATE heirs_grants SET permission_id=?, notify=?, granted_at=?, error=NULL "
                          "WHERE case_id=? AND email=?", (permission_id, int(bool(notify)), self.clock(), case_id, email))

    def heirs_grants_unsent(self, case_id: int) -> dict[str, dict]:
        """Выдачи дела, по которым письмо близкому ещё не создано (кандидаты на отзыв, если дело изменилось)."""
        rows = self.conn.execute(
            "SELECT g.* FROM heirs_grants g WHERE g.case_id=? AND NOT EXISTS (SELECT 1 FROM mail_out m "
            "WHERE m.case_id=g.case_id AND m.kind='heir' AND m.to_addr=g.email)", (case_id,))
        return {r["email"]: dict(r) for r in rows}

    def heirs_grant_del(self, case_id: int, email: str) -> bool:
        """Доступ отозван (или его не было) — строки выдачи больше нет, повторная передача выдаст заново."""
        return self.conn.execute("DELETE FROM heirs_grants WHERE case_id=? AND email=?",
                                 (case_id, email)).rowcount > 0

    def heirs_grant_error(self, case_id: int, email: str, error: str) -> bool:
        return self.conn.execute("UPDATE heirs_grants SET error=? WHERE case_id=? AND email=?",
                                 (error, case_id, email)).rowcount > 0

    def heirs_revoke_pending(self) -> list[dict]:
        """Выдачи с неудавшимся отзывом (`revoke_failed`) и недоведённые (`grant_pending`: ответ Google потерян) по
        всем делам: их доводит цикл `heirs`."""
        rows = self.conn.execute("SELECT g.*, c.uid FROM heirs_grants g JOIN heirs_case c ON c.id=g.case_id "
                                 "WHERE g.error IN ('revoke_failed', 'grant_pending') ORDER BY g.case_id")
        return [dict(r) for r in rows]

    # --- письма (LOG-38, `mail.py`)--------------------------------------------------------------------------------
    def mail_add(self, kind: str, to: str, subject: str, body: str, idem: str, status: str,
                 uid: int | None = None, case_id: int | None = None) -> dict:
        """Письмо в очередь. Тот же `idem` второй раз не создаёт письма → строка (новая или прежняя)."""
        if status not in MAIL_STATUSES:  # `INSERT OR IGNORE` молча пропустил бы и нарушение CHECK
            raise ValueError(status)
        self.conn.execute(
            "INSERT OR IGNORE INTO mail_out(uid, case_id, kind, to_addr, subject, body, idem_key, status, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)", (uid, case_id, kind, to, subject, body, idem, status, self.clock()))
        return dict(self.conn.execute("SELECT * FROM mail_out WHERE idem_key=?", (idem,)).fetchone())

    def mail_get(self, mail_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM mail_out WHERE id=?", (mail_id,)).fetchone()
        return dict(row) if row else None

    def mail_due(self, limit: int = 50) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM mail_out WHERE status='queued' AND tries < ? ORDER BY id LIMIT ?",
                                 (MAIL_TRIES, limit))
        return [dict(r) for r in rows]

    def mail_held(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute("SELECT * FROM mail_out WHERE status='held' ORDER BY id")]

    def mail_set(self, mail_id: int, status: str, tries: int | None = None, resend_id: str | None = None,
                 error: str | None = None) -> None:
        self.conn.execute(
            "UPDATE mail_out SET status=?, tries=coalesce(?, tries), resend_id=coalesce(?, resend_id), "
            "sent_at=CASE WHEN ?='accepted' THEN ? ELSE sent_at END, error=? WHERE id=?",
            (status, tries, resend_id, status, self.clock(), error, mail_id))

    def mail_stats(self, since: float) -> dict:
        """Для «Здоровья»: писем не ушло с `since` (`failed`), из них после последнего принятого (`streak`), ждут
        отправки (`waiting`). Только числа. `stale` — устаревшие письма админам, их и не отправляли."""
        row = self.conn.execute(
            "SELECT coalesce(sum(bad), 0) AS failed, coalesce(sum(bad AND id > (SELECT coalesce(max(id), 0) FROM mail_out "
            "WHERE status='accepted')), 0) AS streak, (SELECT count(*) FROM mail_out WHERE status IN ('held', 'queued')) "
            "AS waiting FROM (SELECT id, status='failed' AND coalesce(error, '')<>'stale' AS bad FROM mail_out "
            "WHERE created_at>=?)", (since,)).fetchone()
        return dict(row)

    def mail_of_case(self, case_id: int, kind: str = "heir") -> dict[str, dict]:
        rows = self.conn.execute("SELECT * FROM mail_out WHERE case_id=? AND kind=? ORDER BY id", (case_id, kind))
        return {r["to_addr"]: dict(r) for r in rows}

    # --- администраторы, лента и ссылка «Я на связи» (LOG-38) -----------------------------------------------------
    def admins_seed(self, tg_id: Any, email: str) -> int | None:
        """Админ №1 — владелец: строки с его Telegram id нет вовсе — добавить активной с почтой `email`. LOG-41:
        `OWNER_EMAIL` главнее записи в базе — у действующей строки почта заменяется, если задана и отличается
        (так владелец восстанавливает вход, потеряв доступ к прежнему Google). Пустая `email` почту не стирает,
        снятого засев не возвращает и не трогает. → номер админа, если его почта сменилась (для журнала), иначе None."""
        if type(tg_id) is not int:
            return None
        email = (email or "").strip().lower() or None
        with _Tx(self.conn):
            row = self.conn.execute("SELECT id, email, removed_at FROM admins WHERE tg_id=? ORDER BY id",
                                    (tg_id,)).fetchone()
            if row is None:
                self.conn.execute("INSERT INTO admins(tg_id, email, added_at) VALUES(?, ?, ?)",
                                  (tg_id, email, self.clock()))
            elif email and row["removed_at"] is None and row["email"] != email:
                self.conn.execute("UPDATE admins SET email=? WHERE id=?", (email, row["id"]))
                return int(row["id"])
        return None

    def admins(self, active_only: bool = False) -> list[dict]:
        sql = "SELECT * FROM admins" + (" WHERE removed_at IS NULL" if active_only else "") + " ORDER BY id"
        return [dict(r) for r in self.conn.execute(sql)]

    def admin_tg_ids(self) -> set[int]:
        """Telegram id действующих админов — набор клиента уведомлений (`telegram.Scoped`)."""
        return {r["tg_id"] for r in self.conn.execute("SELECT tg_id FROM admins WHERE removed_at IS NULL")}

    def admin_by_tg(self, tg_id: Any) -> dict | None:
        if type(tg_id) is not int:
            return None
        row = self.conn.execute("SELECT * FROM admins WHERE tg_id=? AND removed_at IS NULL ORDER BY id",
                                (tg_id,)).fetchone()
        return dict(row) if row else None

    def admin_by_email(self, email: Any) -> dict | None:
        """LOG-41: действующий админ с этой почтой (без учёта регистра и пробелов по краям) — вход в админку."""
        if not isinstance(email, str) or not email.strip():
            return None
        row = self.conn.execute("SELECT * FROM admins WHERE lower(email)=? AND removed_at IS NULL ORDER BY id",
                                (email.strip().lower(),)).fetchone()
        return dict(row) if row else None

    def admin_get(self, admin_id: Any) -> dict | None:
        if type(admin_id) is not int:
            return None
        row = self.conn.execute("SELECT * FROM admins WHERE id=?", (admin_id,)).fetchone()
        return dict(row) if row else None

    def admin_add(self, tg_id: int, email: str | None, by: int | None) -> int | None:
        """Новый админ → номер; такой Telegram id уже среди действующих — None."""
        with _Tx(self.conn):
            if self.conn.execute("SELECT 1 FROM admins WHERE tg_id=? AND removed_at IS NULL",
                                 (tg_id,)).fetchone() is not None:
                return None
            cur = self.conn.execute("INSERT INTO admins(tg_id, email, added_at, added_by) VALUES(?, ?, ?, ?)",
                                    (tg_id, email or None, self.clock(), by))
            return int(cur.lastrowid)

    def admin_remove(self, admin_id: int) -> str:
        """Снять админа → `removed` | `last` (последнего действующего снять нельзя) | `missing`. Строка остаётся."""
        with _Tx(self.conn):
            row = self.conn.execute("SELECT 1 FROM admins WHERE id=? AND removed_at IS NULL", (admin_id,)).fetchone()
            if row is None:
                return "missing"
            active = self.conn.execute("SELECT count(*) FROM admins WHERE removed_at IS NULL").fetchone()[0]
            if active <= 1:
                return "last"
            self.conn.execute("UPDATE admins SET removed_at=? WHERE id=?", (self.clock(), admin_id))
            return "removed"

    def admin_set_email(self, admin_id: int, email: str | None) -> bool:
        return self.conn.execute("UPDATE admins SET email=? WHERE id=?", (email or None, admin_id)).rowcount > 0

    def admin_tg_blocked(self, tg_id: int, blocked: bool) -> None:
        self.conn.execute("UPDATE admins SET tg_blocked_at=? WHERE tg_id=? AND removed_at IS NULL",
                          (self.clock() if blocked else None, tg_id))

    def notice_add(self, kind: str, body: str, uid: int | None = None, case_id: int | None = None) -> int:
        cur = self.conn.execute("INSERT INTO admin_notices(at, kind, uid, case_id, body) VALUES(?, ?, ?, ?, ?)",
                                (self.clock(), kind, uid, case_id, body))
        return int(cur.lastrowid)

    def notice_exists(self, kind: str, case_id: int | None) -> bool:
        return self.conn.execute("SELECT 1 FROM admin_notices WHERE kind=? AND case_id IS ?",
                                 (kind, case_id)).fetchone() is not None

    def notices(self, limit: int = 50) -> list[dict]:
        """Лента админки, новые сверху: без uid."""
        rows = self.conn.execute("SELECT id, at, kind, case_id, body FROM admin_notices ORDER BY id DESC LIMIT ?",
                                 (limit,))
        return [dict(r) for r in rows]

    def alive_add(self, token: str, uid: int, case_id: int | None, exp: float) -> None:
        self.conn.execute("INSERT INTO alive_tokens(hash, uid, case_id, exp, created_at) VALUES(?, ?, ?, ?, ?)",
                          (self._token_hash(token), uid, case_id, exp, self.clock()))

    def alive_peek(self, token: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM alive_tokens WHERE hash=?", (self._token_hash(token),)).fetchone()
        return dict(row) if row else None

    def alive_use(self, token: str, now: float) -> dict | None:
        """Погасить живой токен один раз (условный UPDATE) → его строка; повтор, срок или чужой — None."""
        h = self._token_hash(token)
        with _Tx(self.conn):
            cur = self.conn.execute("UPDATE alive_tokens SET used_at=? WHERE hash=? AND used_at IS NULL AND exp > ?",
                                    (now, h, now))
            if not cur.rowcount:
                return None
            return dict(self.conn.execute("SELECT * FROM alive_tokens WHERE hash=?", (h,)).fetchone())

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

    def oauth_link_alive(self, uid: int) -> bool:
        """В чате у человека уже есть действующая кнопка «Подключить»."""
        return self.conn.execute("SELECT 1 FROM drive_oauth WHERE uid=? AND exp > ?",
                                 (uid, self.clock())).fetchone() is not None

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
            self.conn.execute("UPDATE drive_ask SET state='done', enc=x'', exp=? WHERE uid=?", (now + DONE_TTL, uid))
            return True

    # --- Диск ждёт ответа «это ваш?» (`gdrive.Connect`) ---------------------------------------------------------
    def drive_ask(self, uid: Any) -> DriveAsk | None:
        if type(uid) is not int:
            return None
        r = self.conn.execute("SELECT * FROM drive_ask WHERE uid=?", (uid,)).fetchone()
        return DriveAsk(r["uid"], r["attempt"], r["enc"], r["state"], r["exp"], r["asked_at"],
                        bool(r["reminded"])) if r else None

    def drive_asks(self) -> list[int]:
        return [r["uid"] for r in self.conn.execute("SELECT uid FROM drive_ask ORDER BY uid")]

    def drive_ask_put(self, uid: int, attempt: str, enc: bytes, exp: float) -> DriveAsk | None:
        """Новая попытка: прежняя, если была, заменяется, остальные ссылки подключения человека гаснут. → прежняя."""
        with _Tx(self.conn):
            old = self.drive_ask(uid)
            self.conn.execute("INSERT OR REPLACE INTO drive_ask(uid, attempt, enc, state, exp) VALUES(?, ?, ?, 'new', ?)",
                              (uid, attempt, enc, exp))
            self.conn.execute("DELETE FROM drive_oauth WHERE uid=?", (uid,))
        return old

    def drive_ask_sent(self, uid: int, attempt: str) -> bool:
        cur = self.conn.execute("UPDATE drive_ask SET state='asked', asked_at=? WHERE uid=? AND attempt=? AND "
                                "state='new'", (self.clock(), uid, attempt))
        return cur.rowcount > 0

    def drive_ask_answer(self, uid: int, attempt: str, yes: bool) -> bool:
        """Ответ человека — один раз, только на эту попытку и до срока. → принят ли."""
        cur = self.conn.execute("UPDATE drive_ask SET state=? WHERE uid=? AND attempt=? AND state IN ('new', 'asked') "
                                "AND exp > ?", ("yes" if yes else "no", uid, attempt, self.clock()))
        return cur.rowcount > 0

    def drive_ask_late(self, uid: int, attempt: str) -> bool:
        cur = self.conn.execute("UPDATE drive_ask SET state='late' WHERE uid=? AND attempt=? AND "
                                "state IN ('new', 'asked') AND exp <= ?", (uid, attempt, self.clock()))
        return cur.rowcount > 0

    def drive_ask_remind(self, uid: int, attempt: str) -> bool:
        """Место единственного напоминания: занимается до отправки. → можно ли напомнить."""
        cur = self.conn.execute("UPDATE drive_ask SET reminded=1 WHERE uid=? AND attempt=? AND state='asked' "
                                "AND reminded=0", (uid, attempt))
        return cur.rowcount > 0

    def drive_ask_drop(self, uid: int, attempt: str) -> bool:
        cur = self.conn.execute("DELETE FROM drive_ask WHERE uid=? AND attempt=?", (uid, attempt))
        return cur.rowcount > 0

    # --- доступ, который осталось отозвать ------------------------------------------------------------------------
    def drive_revoke_add(self, uid: int, key: str, enc: bytes, due: float, exp: float) -> None:
        self.conn.execute("INSERT INTO drive_revoke(key, uid, enc, due, exp) VALUES(?, ?, ?, ?, ?)",
                          (key, uid, enc, due, exp))

    def drive_revokes(self, uid: int | None = None) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM drive_revoke WHERE ? IS NULL OR uid=? ORDER BY exp",
                                 (uid, uid)).fetchall()

    def drive_revoke_later(self, key: str, due: float) -> None:
        self.conn.execute("UPDATE drive_revoke SET due=? WHERE key=?", (due, key))

    def drive_revoke_drop(self, key: str) -> None:
        self.conn.execute("DELETE FROM drive_revoke WHERE key=?", (key,))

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

    def drive_connected(self) -> list[int]:
        """Люди с подключённым Диском (LOG-38: keepalive refresh-токенов `gdrive.Keepalive`)."""
        return [r["uid"] for r in self.conn.execute("SELECT uid FROM drive WHERE status='connected' "
                                                     "AND refresh_enc IS NOT NULL ORDER BY uid")]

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

    # --- ответы vetka по личному периоду (LOG-51, LOG-52, `limits.py`) ---------------------------------------------
    def cycle_anchor(self, uid: Any) -> float:
        """LOG-52: начало личного периода человека — момент. Строка `guest_cycle` (первое согласие или день выкладки
        LOG-52) не меняется. Её нет — первое согласие (`consent_at` ещё не перезаписан, раз строки нет), иначе
        создание строки человека или профиля; этот запасной якорь не сохраняется. Ничего нет — 0."""
        if type(uid) is not int:
            return 0.0
        for sql in ("SELECT anchor_at FROM guest_cycle WHERE uid=?", "SELECT consent_at FROM guest_profile WHERE uid=?",
                    "SELECT created_at FROM people WHERE uid=?", "SELECT created_at FROM guest_profile WHERE uid=?"):
            row = self.conn.execute(sql, (uid,)).fetchone()
            if row is not None and row[0] is not None:
                return float(row[0])
        return 0.0

    def answers_of(self, uid: int, period: int) -> int:
        row = self.conn.execute("SELECT n FROM cycle_answers WHERE uid=? AND period=?", (uid, period)).fetchone()
        return int(row["n"]) if row else 0

    def answers_add_promo(self, uid: int, period: int, n: int, draws: list[tuple[int, int, float]],
                          month: str = "") -> None:
        """Ответы периода и их части из кодов (`limits.Limits.charge`): (код, ответов, $ вызова) — одной
        транзакцией; `month` — календарный месяц UTC списания (расход кода за месяц в /promo)."""
        with _Tx(self.conn):
            self.conn.execute("INSERT INTO cycle_answers(uid, period, n) VALUES(?, ?, ?) "
                              "ON CONFLICT(uid, period) DO UPDATE SET n = n + excluded.n", (uid, period, int(n)))
            for code_id, part, usd in draws:
                if part > 0:
                    self.conn.execute(
                        "INSERT INTO cycle_promo_draws(code_id, uid, period, month, answers, usd) "
                        "VALUES(?, ?, ?, ?, ?, ?) ON CONFLICT(code_id, uid, period, month) DO UPDATE SET "
                        "answers = answers + excluded.answers, usd = usd + excluded.usd",
                        (code_id, uid, period, month, int(part), float(usd)))

    def person_start(self, uid: Any) -> float | None:
        """LOG-89: начало знакомства — минимум из `people.created_at`, `guest_profile.created_at`, `consent_at` и `guest_cycle.anchor_at`.
        Якорь «день выкладки LOG-52» у давних людей позже их прихода, поэтому берётся минимум. Ничего нет — None."""
        if type(uid) is not int:
            return None
        got = [row[0] for sql in ("SELECT created_at FROM people WHERE uid=?", "SELECT created_at FROM guest_profile WHERE uid=?",
                                  "SELECT consent_at FROM guest_profile WHERE uid=?", "SELECT anchor_at FROM guest_cycle WHERE uid=?")
               for row in [self.conn.execute(sql, (uid,)).fetchone()] if row is not None and row[0] is not None]
        return float(min(got)) if got else None

    def cycle_usd_add(self, uid: int, period: int, usd: float) -> None:
        """LOG-52: $ человека за личный период — для скрытого потолка (календарный `guest_spend` пишется отдельно)."""
        self.conn.execute("INSERT INTO cycle_usd(uid, period, usd) VALUES(?, ?, ?) "
                          "ON CONFLICT(uid, period) DO UPDATE SET usd = usd + excluded.usd", (uid, period, usd))

    def cycle_usd_of(self, uid: int, period: int) -> float:
        row = self.conn.execute("SELECT usd FROM cycle_usd WHERE uid=? AND period=?", (uid, period)).fetchone()
        return float(row["usd"]) if row else 0.0

    def migrate_cycles(self, now: float, month: str, conversation_usd: float) -> dict | None:
        """LOG-52, разовый перевод при старте, одной транзакцией с меткой `state.log52_cycles` (повтор — None):
        - якорь личного периода «день выкладки» (`source='launch'`) всем строкам `people` и профилям с согласием —
          у всех новый полный период 0, без пересчёта трат месяца (4Б);
        - применённые коды → `promo_cycles`: запас — без срока, «в месяц» — столько периодов, сколько календарных
          месяцев от `month` до `until_month` включительно осталось (ответ 1А; истёкший — ни одного);
        - ушедшее из кодов в $ (`promo_spend`) → `cycle_promo_draws` периода −1 с месяцем списания (ответы по месяцам —
          нарастающим итогом, в сумме ceil всех $): остаток запаса меньше, а ответы периода 0 не растут; прибавка админа месяца `month` в $ (`guest_access.extra_usd`) → `cycle_extra` периода 0.
        Ответы и $ — ceil($ / `conversation_usd`). → сводка без uid."""
        def n(usd) -> int:
            return max(0, math.ceil(float(usd) / conversation_usd - 1e-9))

        def months_left(until: str) -> int:
            return (int(until[:4]) * 12 + int(until[5:7])) - (int(month[:4]) * 12 + int(month[5:7])) + 1

        with _Tx(self.conn):
            if self.conn.execute("SELECT 1 FROM state WHERE key=?", (CYCLES_MIGRATED,)).fetchone():
                return None
            people = self.conn.execute(
                "INSERT OR IGNORE INTO guest_cycle(uid, anchor_at, source) SELECT uid, ?, 'launch' FROM people "
                "UNION SELECT uid, ?, 'launch' FROM guest_profile WHERE consent_at IS NOT NULL", (now, now)).rowcount
            codes = draws = extras = 0
            for r in self.conn.execute("SELECT code_id, uid, kind, until_month FROM promo_uses").fetchall():
                until = FOREVER_PERIOD if r["kind"] == "stock" else months_left(r["until_month"]) - 1
                codes += self.conn.execute("INSERT OR IGNORE INTO promo_cycles(code_id, uid, from_period, until_period) "
                                           "VALUES(?, ?, 0, ?)", (r["code_id"], r["uid"], until)).rowcount
            cum: dict[tuple[int, int], float] = {}  # нарастающий итог: ответы по месяцам в сумме = ceil(всех $)
            for r in self.conn.execute("SELECT code_id, uid, month, usd FROM promo_spend WHERE usd > 0 "
                                       "ORDER BY code_id, uid, month").fetchall():
                key = (r["code_id"], r["uid"])
                before = cum.get(key, 0.0)
                cum[key] = before + float(r["usd"])
                draws += self.conn.execute("INSERT OR IGNORE INTO cycle_promo_draws(code_id, uid, period, month, "
                                           "answers, usd) VALUES(?, ?, -1, ?, ?, ?)",
                                           (r["code_id"], r["uid"], r["month"], n(cum[key]) - n(before),
                                            float(r["usd"]))).rowcount
            for r in self.conn.execute("SELECT uid, extra_usd FROM guest_access WHERE extra_month=? AND extra_usd > 0",
                                       (month,)).fetchall():
                extras += self.conn.execute("INSERT OR IGNORE INTO cycle_extra(uid, period, n) VALUES(?, 0, ?)",
                                            (r["uid"], n(r["extra_usd"]))).rowcount
            out = {"month": month, "people": people, "codes": codes, "draws": draws, "extras": extras}
            self._set("state", CYCLES_MIGRATED, out)
            return out

    def limit_row(self, uid: Any, month: str) -> dict:
        """Строка `guest_limit` человека (создаётся): с LOG-52 в ней живут только слово для просьбы продлить и
        отметка просьбы `ask_at`; флаги лимита — в `cycle_flags` по периоду. `month` — только для столбца `NOT NULL`
        новой строки."""
        if type(uid) is not int:
            raise ValueError("uid")
        with _Tx(self.conn):
            self.conn.execute("INSERT OR IGNORE INTO guest_limit(uid, month) VALUES(?, ?)", (uid, month))
            return dict(self.conn.execute("SELECT * FROM guest_limit WHERE uid=?", (uid,)).fetchone())

    def limit_peek(self, uid: Any) -> dict | None:
        """Строка `guest_limit` как есть, без создания (этап 8, админка читает без записи)."""
        row = self.conn.execute("SELECT * FROM guest_limit WHERE uid=?", (uid,)).fetchone() if type(uid) is int \
            else None
        return dict(row) if row else None

    def limit_flags(self, uid: Any, period: int) -> dict | None:
        """LOG-52: флаги лимита человека в периоде как есть (только чтение); строки нет — None."""
        row = self.conn.execute("SELECT * FROM cycle_flags WHERE uid=? AND period=?", (uid, period)).fetchone() \
            if type(uid) is int else None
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

    def _flag_set(self, uid: int, period: int, sql: str, *args) -> bool:
        """LOG-52: условный `UPDATE` флагов периода (строка создаётся) → изменилось ли: двойной вызов не повторяет."""
        if type(uid) is not int:
            raise ValueError("uid")
        self.conn.execute("INSERT OR IGNORE INTO cycle_flags(uid, period) VALUES(?, ?)", (uid, period))
        return self.conn.execute(f"UPDATE cycle_flags SET {sql}", (*args, uid, period)).rowcount > 0

    def limit_warn(self, uid: int, period: int) -> bool:
        """Предупреждение «осталось 20 %» — один раз на уровне лимита в периоде."""
        return self._flag_set(uid, period, "warned=1 WHERE uid=? AND period=? AND warned=0")

    def limit_warn_last(self, uid: int, period: int) -> bool:
        """LOG-52: предупреждение «последний ответ» — один раз на уровне лимита; заодно гасит «20 %»."""
        return self._flag_set(uid, period, "warned_last=1, warned=1 WHERE uid=? AND period=? AND warned_last=0")

    def limit_block(self, uid: int, period: int) -> bool:
        return self._flag_set(uid, period, "blocked_at=? WHERE uid=? AND period=? AND blocked_at IS NULL", self.clock())

    def limit_notify(self, uid: int, period: int, day: str) -> bool:
        """Полный текст «лимит закончился» — один раз на блок в периоде; `day` — местный день: в этот день строки
        «сохранила, отвечу DD.MM» уже не будет."""
        return self._flag_set(uid, period, "notified_at=?, line_day=? WHERE uid=? AND period=? AND blocked_at IS NOT "
                              "NULL AND notified_at IS NULL", self.clock(), day)

    def limit_line(self, uid: int, period: int, day: str) -> bool:
        """LOG-52: строка «сохранила, отвечу DD.MM» — на первую запись местного дня `day`."""
        return self._flag_set(uid, period, "line_day=? WHERE coalesce(line_day, '') != ? AND uid=? AND period=?",
                              day, day)

    def limit_claim_back(self, uid: int, period: int) -> bool:
        """LOG-52: «лимит обновился» периода `period` — захват до отправки: второй раз (повтор, рестарт) — False."""
        return self._flag_set(uid, period, "back_at=? WHERE uid=? AND period=? AND back_at IS NULL", self.clock())

    def limit_unclaim_back(self, uid: int, period: int) -> bool:
        """LOG-52: провайдер ИИ отказал до отправки «лимит обновился» — захват снимается, цикл повторит позже."""
        return self._flag_set(uid, period, "back_at=NULL WHERE uid=? AND period=?")

    def limit_ask(self, uid: int, every: float) -> bool:
        """Просьба продлить — не чаще раза в `every` с."""
        now = self.clock()
        return self._limit_set("ask_at=? WHERE uid=? AND (ask_at IS NULL OR ask_at <= ?)", now, uid, now - every)

    def limit_ask_undo(self, uid: int, at: float) -> bool:
        """Откат отметки просьбы, если она не дошла до владельца: повторить можно сразу. Только своя отметка `at`."""
        return self._limit_set("ask_at=NULL WHERE uid=? AND ask_at=?", uid, at)

    def limit_extend(self, uid: int, period: int, month: str, asked: bool = False) -> bool:
        """Продление: +1 к продлениям периода, блок и отметки снимаются (ответов периода — норма × (1 + продлений)).
        `asked` — кнопка «Продлить» под просьбой гостя: продлевает только открытую просьбу (`ask_at` не пуст, само
        продление его обнуляет), поэтому повторное нажатие той же кнопки второй раз не продлевает."""
        self.limit_row(uid, month)
        with _Tx(self.conn):
            if not self._limit_set("ask_at=NULL WHERE uid=?" + (" AND ask_at IS NOT NULL" if asked else ""), uid):
                return False
            self._flag_set(uid, period, "extensions = extensions + 1 WHERE uid=? AND period=?")
            self._unblock(uid, period)
        return True

    # --- доступ, расширенный админом (LOG-45, `limits.py`) ----------------------------------------------
    def access_row(self, uid: Any) -> dict | None:
        """Строка `guest_access` как есть (только чтение): нет строки — None."""
        row = self.conn.execute("SELECT * FROM guest_access WHERE uid=?", (uid,)).fetchone() if type(uid) is int \
            else None
        return dict(row) if row else None

    def _unblock(self, uid: int, period: int) -> None:
        """Снять блок и отметки текстов лимита периода, как продление (`limit_extend`), без +1 к продлениям; открытая
        просьба продлить закрывается."""
        self._flag_set(uid, period, "warned=0, warned_last=0, blocked_at=NULL, notified_at=NULL, line_day=NULL "
                                    "WHERE uid=? AND period=?")
        self.conn.execute("UPDATE guest_limit SET ask_at=NULL WHERE uid=?", (uid,))

    def _rewarn(self, uid: int, period: int) -> None:
        """Предупреждения периода — заново: лимит снова стал меньше (безлимит выключен, прибавка убрана)."""
        self._flag_set(uid, period, "warned=0, warned_last=0 WHERE uid=? AND period=?")

    def access_answers(self, uid: Any, period: int) -> int:
        """«Добавить ответов» к периоду `period` (прошлые периоды не переносятся)."""
        if type(uid) is not int:
            return 0
        row = self.conn.execute("SELECT n FROM cycle_extra WHERE uid=? AND period=?", (uid, period)).fetchone()
        return int(row["n"]) if row else 0

    def access_add_answers(self, uid: int, period: int, month: str, n: int, by: int) -> tuple[int, int]:
        """«Добавить ответов»: +`n` к прибавке периода, отметки исчерпания и предупреждений снимаются. Кто и когда —
        в `guest_access.set_by/set_at`. → (прибавка до, после)."""
        self.limit_row(uid, month)
        with _Tx(self.conn):
            old = self.access_answers(uid, period)
            self.conn.execute("INSERT INTO cycle_extra(uid, period, n) VALUES(?, ?, ?) "
                              "ON CONFLICT(uid, period) DO UPDATE SET n = n + excluded.n", (uid, period, int(n)))
            self.conn.execute("INSERT INTO guest_access(uid, set_by, set_at) VALUES(?, ?, ?) ON CONFLICT(uid) DO "
                              "UPDATE SET set_by=excluded.set_by, set_at=excluded.set_at", (uid, by, self.clock()))
            self._unblock(uid, period)
        return old, old + int(n)

    def access_unlimited(self, uid: int, on: bool, by: int, period: int, month: str) -> bool:
        """«Безлимит» вкл/выкл. Включение снимает блок; выключение сбрасывает отметки предупреждений, чтобы
        вернувшийся лимит предупредил заново. → изменился ли флаг (повтор — False, ничего не меняется)."""
        self.limit_row(uid, month)
        with _Tx(self.conn):
            row = self.conn.execute("SELECT unlimited FROM guest_access WHERE uid=?", (uid,)).fetchone()
            if bool(row["unlimited"] if row is not None else 0) == bool(on):
                return False
            self.conn.execute(
                "INSERT INTO guest_access(uid, unlimited, set_by, set_at) VALUES(?, ?, ?, ?) "
                "ON CONFLICT(uid) DO UPDATE SET unlimited=excluded.unlimited, set_by=excluded.set_by, "
                "set_at=excluded.set_at", (uid, int(bool(on)), by, self.clock()))
            if on:
                self._unblock(uid, period)
            else:
                self._rewarn(uid, period)
            return True

    def access_remove_answers(self, uid: int, period: int, month: str, by: int) -> int:
        """«Убрать добавленные ответы»: прибавка периода → 0 (отметку «закончился» здесь не ставим — её ставит
        `access.Desk`, если ответов не осталось). → прибавка до (0 — убирать нечего, ничего не меняется)."""
        self.limit_row(uid, month)
        with _Tx(self.conn):
            old = self.access_answers(uid, period)
            if old <= 0:
                return 0
            self.conn.execute("UPDATE cycle_extra SET n=0 WHERE uid=? AND period=?", (uid, period))
            self.conn.execute("INSERT INTO guest_access(uid, set_by, set_at) VALUES(?, ?, ?) ON CONFLICT(uid) DO "
                              "UPDATE SET set_by=excluded.set_by, set_at=excluded.set_at", (uid, by, self.clock()))
            self._rewarn(uid, period)
        return old

    def unlimited_uids(self) -> list[int]:
        return [r["uid"] for r in self.conn.execute("SELECT uid FROM guest_access WHERE unlimited=1 ORDER BY uid")]

    def access_notice_set(self, uid: int, action: str, ok: bool) -> None:
        """Результат последнего сообщения человеку о доступе (LOG-45): неудача видна в «Людях», успех её снимает."""
        self.conn.execute("INSERT INTO access_notice(uid, action, at, ok) VALUES(?, ?, ?, ?) ON CONFLICT(uid) DO "
                          "UPDATE SET action=excluded.action, at=excluded.at, ok=excluded.ok",
                          (uid, action, self.clock(), int(ok)))

    def access_undelivered(self, uid: int) -> float | None:
        """Время последнего недоставленного сообщения о доступе; доставлено или не было — None."""
        row = self.conn.execute("SELECT at FROM access_notice WHERE uid=? AND ok=0", (uid,)).fetchone()
        return row["at"] if row else None

    def access_outlier_mark(self, uid: int, day: str) -> bool:
        """Предупреждение о расходе безлимита — не чаще раза в день `day` (UTC) на человека."""
        return self.conn.execute("UPDATE guest_access SET outlier_day=? WHERE uid=? AND unlimited=1 "
                                 "AND (outlier_day IS NULL OR outlier_day != ?)", (day, uid, day)).rowcount > 0

    def spends(self, month: str) -> dict[int, float]:
        """Траты гостей за месяц с тратой больше нуля, без строки удалённых (`uid=0`): uid → $."""
        rows = self.conn.execute("SELECT uid, usd FROM guest_spend WHERE month=? AND usd > 0 AND uid != ?",
                                 (month, GONE_UID))
        return {r["uid"]: float(r["usd"]) for r in rows}

    def limit_unblock(self, uid: int, period: int) -> None:
        """LOG-50: снять блок и отметки текстов лимита периода (как `access_add_answers`) — промокод вернул ответы."""
        with _Tx(self.conn):
            self._unblock(uid, period)

    # --- промокоды (LOG-50, `promo.py`) ------------------------------------------------------------------------
    def promo_create(self, code: str, norm: str, note: str, kind: str, convs: int, months: int,
                     max_uses: int | None, until_day: str | None, new_only: bool, by: int | None) -> int | None:
        """Новый код → его номер; такой `norm` уже есть — None."""
        try:
            cur = self.conn.execute(
                "INSERT INTO promo_codes(code, norm, note, kind, convs, months, max_uses, until_day, new_only, "
                "created_by, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (code, norm, note, kind, int(convs), int(months), max_uses, until_day, int(bool(new_only)), by,
                 self.clock()))
        except sqlite3.IntegrityError:
            return None
        return int(cur.lastrowid)

    def promo_get(self, code_id: Any) -> dict | None:
        row = self.conn.execute("SELECT * FROM promo_codes WHERE id=?", (code_id,)).fetchone() \
            if type(code_id) is int else None
        return dict(row) if row else None

    def promo_by_norm(self, norm: str | None) -> dict | None:
        row = self.conn.execute("SELECT * FROM promo_codes WHERE norm=?", (norm,)).fetchone() if norm else None
        return dict(row) if row else None

    def promo_list(self) -> list[dict]:
        """Все коды, новые сверху."""
        return [dict(r) for r in self.conn.execute("SELECT * FROM promo_codes ORDER BY id DESC")]

    def promo_edit(self, code_id: int, note: str, convs: int, months: int, max_uses: int | None,
                   until_day: str | None, new_only: bool) -> bool:
        """Правка кода: касается только новых применений (`promo_uses` хранит своё). → была ли строка."""
        return self.conn.execute(
            "UPDATE promo_codes SET note=?, convs=?, months=?, max_uses=?, until_day=?, new_only=?, updated_at=? "
            "WHERE id=?", (note, int(convs), int(months), max_uses, until_day, int(bool(new_only)), self.clock(),
                           code_id)).rowcount > 0

    def promo_set_active(self, code_id: int, on: bool) -> bool:
        """Вкл/выкл кода. → изменилось ли (повтор — False)."""
        return self.conn.execute("UPDATE promo_codes SET active=?, updated_at=? WHERE id=? AND active != ?",
                                 (int(bool(on)), self.clock(), code_id, int(bool(on)))).rowcount > 0

    def promo_use(self, code_id: int, uid: Any) -> dict | None:
        row = self.conn.execute("SELECT * FROM promo_uses WHERE code_id=? AND uid=?", (code_id, uid)).fetchone() \
            if type(uid) is int else None
        return dict(row) if row else None

    def promo_apply(self, code_id: int, uid: int, kind: str, convs: int, from_month: str, until_month: str,
                    via: str, from_period: int = 0, until_period: int = FOREVER_PERIOD) -> str:
        """Применение одной транзакцией: счёт применений +1 (если код включён и предел не исчерпан), строка
        `promo_uses` (месяцы — для истории) и срок в личных периодах `promo_cycles` (LOG-52), ожидание кода
        снимается. → `ok` | `already` | `off` | `used_up`."""
        with _Tx(self.conn):
            if self.conn.execute("SELECT 1 FROM promo_uses WHERE code_id=? AND uid=?", (code_id, uid)).fetchone():
                return "already"
            if not self.conn.execute("UPDATE promo_codes SET uses = uses + 1 WHERE id=? AND active=1 AND "
                                     "(max_uses IS NULL OR uses < max_uses)", (code_id,)).rowcount:
                row = self.conn.execute("SELECT active FROM promo_codes WHERE id=?", (code_id,)).fetchone()
                return "off" if row is None or not row["active"] else "used_up"
            self.conn.execute("INSERT INTO promo_uses(code_id, uid, at, kind, convs, from_month, until_month, via) "
                              "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                              (code_id, uid, self.clock(), kind, int(convs), from_month, until_month, via))
            self.conn.execute("INSERT OR REPLACE INTO promo_cycles(code_id, uid, from_period, until_period) "
                              "VALUES(?, ?, ?, ?)", (code_id, uid, int(from_period), int(until_period)))
            self.conn.execute("DELETE FROM promo_pending WHERE uid=?", (uid,))
            return "ok"

    def promo_uses_of(self, uid: Any) -> list[dict]:
        """Применённые человеком коды по порядку применения (для лимита): строки `promo_uses` со сроком в личных
        периодах (`from_period`, `until_period`, LOG-52; нет строки `promo_cycles` — None)."""
        if type(uid) is not int:
            return []
        return [dict(r) for r in self.conn.execute(
            "SELECT u.*, c.from_period, c.until_period FROM promo_uses u LEFT JOIN promo_cycles c "
            "ON c.code_id = u.code_id AND c.uid = u.uid WHERE u.uid=? ORDER BY u.at, u.code_id", (uid,))]

    def promo_drawn(self, uid: int, period: int | None = None) -> dict[int, int]:
        """Сколько ответов ушло из каждого кода у человека (`cycle_promo_draws`): за всё время или за период."""
        sql, args = "SELECT code_id, sum(answers) AS n FROM cycle_promo_draws WHERE uid=?", [uid]
        if period is not None:
            sql, args = sql + " AND period=?", args + [period]
        return {r["code_id"]: int(r["n"]) for r in self.conn.execute(sql + " GROUP BY code_id", args)}

    def promo_holders(self, code_id: int) -> int:
        """Сколько людей держат код (применён и не снят) — для подтверждения «Снять у всех»."""
        return int(self.conn.execute("SELECT count(*) FROM promo_uses WHERE code_id=? AND revoked_at IS NULL",
                                     (code_id,)).fetchone()[0])

    def promo_draws_by_code(self, month: str) -> dict[int, tuple[int, float]]:
        """Расход по кодам за календарный месяц UTC `month` (вместе со стёртыми людьми; решение LOG-50, личные
        периоды LOG-52 его не меняют): номер кода → (ответов, себестоимость $)."""
        return {r["code_id"]: (int(r["n"]), float(r["usd"])) for r in self.conn.execute(
            "SELECT code_id, sum(answers) AS n, sum(usd) AS usd FROM cycle_promo_draws WHERE month=? GROUP BY code_id",
            (month,))}

    def promo_revoke(self, code_id: int) -> list[int]:
        """«Снять у всех»: у всех применивших остаток кода больше не действует, код выключается (включить снова
        можно — это касается только новых применений). → uid, у кого было что снимать."""
        now = self.clock()
        with _Tx(self.conn):
            uids = [r["uid"] for r in self.conn.execute(
                "SELECT uid FROM promo_uses WHERE code_id=? AND revoked_at IS NULL ORDER BY at, uid", (code_id,))]
            self.conn.execute("UPDATE promo_uses SET revoked_at=? WHERE code_id=? AND revoked_at IS NULL",
                              (now, code_id))
            self.conn.execute("UPDATE promo_codes SET active=0, revoked_at=?, updated_at=? WHERE id=?",
                              (now, now, code_id))
        return uids

    def promo_pending_set(self, uid: int, code_id: int) -> None:
        self.conn.execute("INSERT INTO promo_pending(uid, code_id, at) VALUES(?, ?, ?) ON CONFLICT(uid) DO UPDATE "
                          "SET code_id=excluded.code_id, at=excluded.at", (uid, code_id, self.clock()))

    def promo_pending_take(self, uid: int) -> int | None:
        """Код, ждавший допуска, → его номер; строка снимается."""
        with _Tx(self.conn):
            row = self.conn.execute("SELECT code_id FROM promo_pending WHERE uid=?", (uid,)).fetchone()
            if row is None:
                return None
            self.conn.execute("DELETE FROM promo_pending WHERE uid=?", (uid,))
            return int(row["code_id"])

    def promo_tries(self, uid: int, day: str) -> int:
        row = self.conn.execute("SELECT day, n FROM promo_tries WHERE uid=?", (uid,)).fetchone()
        return int(row["n"]) if row is not None and row["day"] == day else 0

    def promo_try_fail(self, uid: int, day: str) -> None:
        self.conn.execute("INSERT INTO promo_tries(uid, day, n) VALUES(?, ?, 1) ON CONFLICT(uid) DO UPDATE SET "
                          "n = CASE WHEN day = excluded.day THEN n + 1 ELSE 1 END, day=excluded.day", (uid, day))

    def life_started(self, who: str) -> bool:
        """LOG-50: была ли у человека первая запись (`event_life`, LOG-44)."""
        return self.conn.execute("SELECT 1 FROM event_life WHERE who=?", (who,)).fetchone() is not None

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

    def admitted_at(self, uid: Any) -> float | None:
        """Когда человек допущен (профиль создан при одобрении заявки или привязке ника) — для волны LOG-44."""
        if type(uid) is not int:
            return None
        row = self.conn.execute("SELECT created_at FROM guest_profile WHERE uid=?", (uid,)).fetchone()
        return float(row["created_at"]) if row else None

    def life_entry(self, who: str, now: float, wave: str) -> tuple[bool, int | None]:
        """Запись человека (LOG-44): первая — строка `event_life` с `t1 = now` и волной; день UTC, которого ещё не было
        у человека, — +1 в `dau`. → (первая ли запись, номер 24-часового окна от `t1`, если в нём записи ещё не было)."""
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        with _Tx(self.conn):
            row = self.conn.execute("SELECT t1, active_d, active_day FROM event_life WHERE who=?", (who,)).fetchone()
            if row is None:
                self.conn.execute("INSERT INTO event_life(who, wave, t1, entries, active_d, active_day) "
                                  "VALUES(?, ?, ?, 1, 0, ?)", (who, wave, now, day))
                self._dau_add(day)
                return True, 0
            d = max(0, int((now - row["t1"]) // 86400))
            new_window = d != row["active_d"]
            self.conn.execute("UPDATE event_life SET entries = entries + 1, active_d=?, active_day=? WHERE who=?",
                              (d, day, who))
            if day != row["active_day"]:
                self._dau_add(day)
            return False, (d if new_window else None)

    def _dau_add(self, day: str) -> None:
        self.conn.execute("INSERT INTO dau(day, n) VALUES(?, 1) ON CONFLICT(day) DO UPDATE SET n = n + 1", (day,))

    def life(self) -> list[dict]:
        """Для отчётов LOG-44: псевдоним, волна, сколько полных суток прошло от первой записи, число записей.
        Само время `t1` наружу не отдаётся."""
        now = self.clock()
        rows = self.conn.execute("SELECT who, wave, t1, entries FROM event_life ORDER BY who")
        return [{"who": r["who"], "wave": r["wave"], "elapsed": max(0, int((now - r["t1"]) // 86400)),
                 "entries": r["entries"]} for r in rows]

    def dau(self, days: int) -> list[tuple[str, int]]:
        """DAU за последние `days` дней UTC по порядку, включая сегодня; дни без записей — 0."""
        now = self.clock()
        keys = [time.strftime("%Y-%m-%d", time.gmtime(now - i * 86400)) for i in range(days - 1, -1, -1)]
        got = {r["day"]: r["n"] for r in self.conn.execute(
            f"SELECT day, n FROM dau WHERE day IN ({','.join('?' * len(keys))})", keys)}
        return [(k, int(got.get(k, 0))) for k in keys]

    def active_people(self, days: int) -> int:
        """LOG-63: сколько разных людей писали за последние `days` дней UTC, включая сегодня, — одно число по
        `event_life.active_day`, без псевдонимов. Правило «меньше трёх» применяет админка."""
        since = time.strftime("%Y-%m-%d", time.gmtime(self.clock() - (days - 1) * 86400))
        return int(self.conn.execute("SELECT count(*) FROM event_life WHERE active_day >= ?", (since,)).fetchone()[0])

    def spend_months(self, limit: int) -> list[tuple[str, float, int]]:
        """LOG-63: последние месяцы UTC с тратами по порядку: (месяц, $ всех вместе, сколько человек тратили). Сумма — как
        `spend_pool`, люди — как `spenders`: строка удалённых (`uid=0`) в сумме есть, человеком не считается."""
        rows = self.conn.execute("SELECT month, sum(usd) AS usd, sum(uid != ? AND usd > 0) AS n FROM guest_spend "
                                 "GROUP BY month ORDER BY month DESC LIMIT ?", (GONE_UID, limit)).fetchall()
        return [(r["month"], float(r["usd"]), int(r["n"])) for r in reversed(rows)]

    def spend_month(self, month: str) -> tuple[float, int]:
        """LOG-78: (все траты на людей за месяц, сколько человек тратили) — одна строка `spend_months`."""
        return self.spend_pool(month), self.spenders(month)

    def ai_add(self, month: str, kind: str, provider: str, usd: float) -> None:
        """LOG-78: трата на ИИ по виду и поставщику, без человека. `people` только делит `guest_spend` по поставщикам."""
        self.conn.execute("INSERT INTO money_ai(month, kind, provider, usd) VALUES(?, ?, ?, ?) ON CONFLICT(month, kind, "
                          "provider) DO UPDATE SET usd = usd + excluded.usd", (month, kind, provider, usd))

    def ai_split(self, month: str) -> dict[tuple[str, str], float]:
        return {(r["kind"], r["provider"]): float(r["usd"]) for r in self.conn.execute(
            "SELECT kind, provider, usd FROM money_ai WHERE month=?", (month,))}

    def cost_people(self, month: str) -> dict[str, int]:
        """LOG-78: сколько человек тратили в месяце на каждый вид (`ai`, `transcribe`) — только числа."""
        return {r["kind"]: int(r["n"]) for r in self.conn.execute(
            "SELECT kind, count(*) AS n FROM cost WHERE month=? AND usd > 0 GROUP BY kind", (month,))}

    def cost_add(self, who: str, month: str, kind: str, usd: float) -> None:
        self.conn.execute("INSERT INTO cost(who, month, kind, usd) VALUES(?, ?, ?, ?) "
                          "ON CONFLICT(who, month, kind) DO UPDATE SET usd = usd + excluded.usd", (who, month, kind, usd))

    def costs(self) -> list[dict]:
        """Траты по псевдонимам для отчётов LOG-44: `who`, `month`, `kind`, `usd`."""
        return [dict(r) for r in self.conn.execute("SELECT who, month, kind, usd FROM cost ORDER BY month, who, kind")]

    def events(self) -> list[dict]:
        """Все события по псевдонимам для отчётов админки (этап 8, `reports.py`): только `events`, без `event_who.t0`."""
        rows = self.conn.execute("SELECT who, seq, day_n, hour_bucket, kind, props FROM events ORDER BY who, seq")
        return [dict(r) for r in rows]

    def people_counts(self) -> tuple[int, int]:
        """(сколько строк в «Людях», у скольких из них открыт дневник) — те же люди, что в `admin_people`, без списка."""
        nicks = [r["uid"] for r in self.conn.execute("SELECT uid FROM allow").fetchall()]
        listed = set(nicks) - {None}
        apps = {r["uid"] for r in self.conn.execute("SELECT uid FROM applications").fetchall()} - listed
        return len(nicks) + len(apps), sum(self.admitted(uid) for uid in listed | apps)

    # --- веб-админка (этап 8) ---------------------------------------------------------------------------
    def admin_people(self, limit_state: Callable[[int], str] | None = None,
                     extra: Callable[[int], float] | None = None,
                     usage: Callable[[int], dict] | None = None) -> list[dict]:
        """Операционный список людей для владельца: ник из `allow` (с @) или слово заявки, путь, шаг онбординга,
        допущен ли, есть ли ящик, Диск, состояние лимита (`limit_state(uid)` — только у прошедших онбординг), с
        этапа 10 — срок стирания `erase_due`, если человек попросил удалить данные. Без uid и псевдонима метрик
        (LOG-45: `extra(uid)` — есть ли прибавка текущего личного периода, LOG-52). LOG-51 (решение владельца 14.12, K_MIN
        здесь снят): `usage(uid)` — ответы и себестоимость текущего личного периода человека (`limits.Limits.usage`),
        только у прошедших онбординг.
        Порядок: по нику по времени приглашения, потом заявки."""
        out: list[dict] = []
        seen: set[int] = set()
        for r in self.conn.execute("SELECT nick, uid FROM allow ORDER BY added_at, nick").fetchall():
            out.append(self._admin_row(r["uid"], "@" + r["nick"], "nick", None, limit_state, extra, usage))
            if r["uid"] is not None:
                seen.add(r["uid"])
        for r in self.conn.execute("SELECT uid, word, status FROM applications ORDER BY created_at, word").fetchall():
            if r["uid"] not in seen:
                out.append(self._admin_row(r["uid"], r["word"], "apply", r["status"], limit_state, extra, usage))
        return out

    def _admin_row(self, uid: int | None, label: str, via: str, app: str | None, limit_state, extra=None,
                   usage=None) -> dict:
        p = self.profile(uid) if uid is not None else None
        ready = uid is not None and self.guest_ready(uid)
        link = self.drive_get(uid) if uid is not None else None
        return {"label": label, "via": via, "app": app, "step": p.step if p is not None else None,
                "ready": ready, "admitted": uid is not None and self.admitted(uid),
                "box": uid is not None and self.person(uid) is not None,
                "drive": bool(link is not None and link.connected),
                "limit": limit_state(uid) if ready and limit_state is not None else None,
                "unlimited": bool(ready and (self.access_row(uid) or {}).get("unlimited")),  # LOG-45
                "undelivered": self.access_undelivered(uid) if uid is not None else None,  # LOG-45
                "ask": bool(uid is not None and (self.limit_peek(uid) or {}).get("ask_at")),  # LOG-63: просит продлить
                "extra": bool(ready and extra is not None and extra(uid) > 0),  # LOG-45: есть прибавка месяца
                "usage": usage(uid) if ready and usage is not None else None,  # LOG-51: ответы и $ месяца
                "erase_due": self.erase_due(uid) if uid is not None else None}

    def broadcast_log(self, target: str, recipients: int, sent: int, blocked: int, failed: int) -> None:
        """Строка журнала рассылки: только числа и вид адресатов (`all` | `list` | `move`, LOG-62: переезд — `list` с
        отметкой в `broadcast_moves`)."""
        now = self.clock()
        with _Tx(self.conn):
            self.conn.execute(
                "INSERT INTO broadcasts(at, target, recipients, sent, blocked, failed) VALUES(?, ?, ?, ?, ?, ?)",
                (now, "list" if target == "move" else target, recipients, sent, blocked, failed))
            if target == "move":
                self.conn.execute("INSERT OR IGNORE INTO broadcast_moves(at) VALUES(?)", (now,))

    def broadcasts(self, limit: int = 20) -> list[dict]:
        rows = self.conn.execute(
            "SELECT at, CASE WHEN at IN (SELECT at FROM broadcast_moves) THEN 'move' ELSE target END AS target, "
            "recipients, sent, blocked, failed FROM broadcasts ORDER BY at DESC LIMIT ?",
            (limit,))
        return [dict(r) for r in rows]

    # --- чаты человека с двумя ботами (LOG-62, `bots.py`) ------------------------------------------------------
    _KNOWN = ("SELECT uid FROM guest_profile UNION SELECT uid FROM applications UNION SELECT uid FROM people "
              "UNION SELECT tg_id FROM admins WHERE removed_at IS NULL")

    def bot_chats(self, uid: Any) -> list[str]:
        """Боты, где человек нажал «Старт»: последний — первым."""
        return [r["bot"] for r in self.conn.execute(
            "SELECT bot FROM bot_chats WHERE uid=? ORDER BY last_at DESC, started_at DESC", (uid,))]

    def bot_touch(self, uid: Any, bot: str, at: float) -> bool:
        """Человек написал боту или нажал кнопку. Пишется только о тех, кого процесс и так знает (заявка, профиль,
        ящик, админ): о незнакомце ничего не хранится. → True — в этом боте он впервые."""
        if type(uid) is not int:
            return False
        if self.bot_seen(uid, bot, at):
            return False
        return self.conn.execute(
            f"INSERT INTO bot_chats(uid, bot, started_at, last_at) SELECT ?, ?, ?, ? WHERE ? IN ({self._KNOWN})",
            (uid, bot, self.clock(), at, uid)).rowcount > 0

    def bot_seen(self, uid: Any, bot: str, at: float) -> bool:
        """Отметить действие в уже известном чате. Время только растёт: после простоя очереди двух ботов разбираются
        вперемешку. → есть ли такой чат."""
        return self.conn.execute("UPDATE bot_chats SET last_at=max(last_at, ?) WHERE uid=? AND bot=?",
                                 (at, uid, bot)).rowcount > 0

    def bot_seed(self, bot: str) -> int:
        """Знакомые люди без единого чата — до LOG-62 бот был один, значит, они в нём. → сколько строк добавлено."""
        return self.conn.execute(
            f"INSERT INTO bot_chats(uid, bot, started_at, last_at) SELECT uid, ?, 0, 0 FROM ({self._KNOWN}) "
            "WHERE uid NOT IN (SELECT uid FROM bot_chats)", (bot,)).rowcount

    def bot_move(self, old: str, new: str) -> tuple[list[int], int, int]:
        """Переезд из `old` в `new`: (допущенные, кто ещё не открыл новый; сколько допущенных уже открыли; сколько
        людей с незаконченной заявкой или знакомством ещё в старом — рассылку они не получают)."""
        chats: dict[int, set[str]] = {}
        for r in self.conn.execute("SELECT uid, bot FROM bot_chats"):
            chats.setdefault(r["uid"], set()).add(r["bot"])
        ready = self.ready_guests()
        stay = [u for u in ready if old in chats.get(u, ()) and new not in chats[u]]
        moved = sum({old, new} <= chats.get(u, set()) for u in ready)
        rows = self.conn.execute("SELECT uid FROM guest_profile WHERE step != 'done' UNION SELECT uid FROM applications "
                                 "WHERE status='pending'")
        waiting = {r["uid"] for r in rows} - set(ready)
        return stay, moved, sum(old in chats.get(u, ()) and new not in chats[u] for u in waiting)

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

    def feedback_bump(self, request_id: int) -> None:
        """LOG-47: ещё один адресат общего запроса «чего не хватает» первой недели (`newcomer.py`) — вопрос доставлен."""
        self.conn.execute("UPDATE feedback_requests SET recipients=recipients+1, sent=sent+1 WHERE id=?",
                          (request_id,))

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
