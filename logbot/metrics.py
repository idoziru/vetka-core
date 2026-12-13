"""Метрики LOG-33 с первого гостя (LOG-26 этап 2): поток событий по псевдониму в `control.db`.

Решение владельца 13.12 (`_todo/LOG-33-metrics.md`): событие — `who` (HMAC-SHA256 от Telegram id ключом
`METRICS_KEY`, первые 16 hex-знаков), `seq`, `day_n` (сутки от первого события человека), `hour_bucket`
(night 0–6, morning 6–12, day 12–18, evening 18–24 в поясе гостя; пояса ещё нет — unknown), `kind` и `props`.
Календарных дат, id, ников, слов-псевдонимов, имён, стран и текста в событиях нет.

Белый список: `kind` — только из `KINDS`, ключи `props` — только из `PROPS`, значения — `int`, `bool` или короткое
перечисление `[a-z0-9_]{1,24}`. Всё прочее отбрасывается молча (в журнал — `metrics: dropped` без значений):
даже ошибочный вызов не запишет имя или ник. Сбой записи не ломает ответ человеку: `track` ловит исключения
и пишет в журнал только имя ошибки.

Этап 3 (Google Диск гостя): `drive_connect_start` (переход по кнопке, `via`), `drive_connected`, `drive_failed`
(причина — `outcome`).

Этап 4 (советчик гостя): `sos_open` (`via`: `gate` | `box`), `limit_warn` (80 %), `limit_reached` (`outcome`:
`own` — лимит гостя, `pool` — общий потолок), `limit_extended` (`via`: `word` | `nick`). Сумма, страна и слово в
события не идут.

Этап 6 (мини-приложение по флагам): `app_open` (первое `info` после открытия мини-приложения), `heirs_on`, `heirs_off`
(человек включил или выключил «Оставить дневник близким»; пишется только при фактической смене флага). Без props.
Пишет `miniapp.MiniApp` только у гостя.

Этап 7 (передача дневника близким для всех): `heirs_contact_added` (гость создал ссылку-приглашение, `miniapp`),
`heirs_contact_confirmed` (близкий нажал «Старт» по ссылке, `access.Gate`; событие — на псевдоним человека, не близкого),
`heirs_warning` (`step`: `warn30` | `warn14` | `warn3`, предупреждение доставлено, `heirs.Executor`), `heirs_fired` (ссылка ушла
близкому). Только гости; ни id близкого, ни ссылки в событиях нет.

LOG-38 (передача по почте): `heirs_emails_saved` (`n` — число адресов; человек подтвердил новый список в чате),
`heirs_review` (`outcome`: `ok` — «Всё верно» на полугодовой проверке, `edit` — после проверки подтвердил новый
список). `heirs_fired` теперь значит «доступ выдан и письма поставлены в очередь». Адресов в событиях нет.
`heirs_contact_added` и `heirs_contact_confirmed` больше не пишутся (приглашений по ссылке нет), но остаются в белом
списке: старые события в отчётах читаются.

Этап 10 (удаление человека, `erase.py`): `delete_requested` — человек попросил удалить данные (на его псевдоним;
через 7 дней стирается вместе с остальными его событиями), `delete_done` — стирание выполнено: пишется обезличенно
(`track_anon`) под постоянным псевдонимом `ANON_WHO`, который не hex и не совпадёт ни с чьим `who`; `hour_bucket` —
`unknown`. `reports.py` не считает `ANON_WHO` участником. Отмена удаления метрикой не пишется.

Этап 12 (запрос отзыва, `feedback.py`): `feedback_sent` — вопрос доставлен гостю, `feedback_answered` — первый ответ
на вопрос (замена ответа не считается). Оба только обезличенно (`track_anon`, `ANON_WHO`, `unknown`, без props):
ответ на вопрос владельца не должен связываться с псевдонимом человека, его днём и частью суток. Отчёты `reports.py`
их не показывают; числа по запросам — в разделе «Отзывы» админки.

Ключ: `METRICS_KEY` из `.env`; пусто — `<LOG_DATA_DIR>/metrics.key` (создаётся один раз, права 0600, атомарно).
В ключ идёт строка как есть, поэтому содержимое файла можно перенести в `.env` без смены псевдонимов. Потеря ключа
не раскрывает данные, только рвёт связь старых псевдонимов с новыми. Пишут события шлюз допуска и сторона владельца
(`access.py`); владелец сам в метриках этапа 2 не участвует. Отчёты «N из M» и CSV — `reports.py` в веб-админке
(этап 8); «до отвала», удержание и «1-я запись» ждут событий записи, которых пока нет.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

log = logging.getLogger(__name__)

KINDS = frozenset({"start_apply", "start_stranger", "invited", "app_decided", "start", "consent_shown",
                   "consent_ok", "consent_later", "onboarding_step", "onboarding_done",
                   "drive_connect_start", "drive_connected", "drive_failed",  # этап 3: воронка «Диск»
                   "sos_open", "limit_warn", "limit_reached", "limit_extended",  # этап 4: /sos и лимит гостя
                   "app_open", "heirs_on", "heirs_off",  # этап 6: мини-приложение и передача близким
                   "heirs_contact_added", "heirs_contact_confirmed", "heirs_warning", "heirs_fired",  # этап 7
                   "delete_requested", "delete_done",  # этап 10: удаление человека
                   "feedback_sent", "feedback_answered",  # этап 12: запрос отзыва, только `track_anon`
                   "heirs_emails_saved", "heirs_review"})  # LOG-38: адреса близких
PROPS = frozenset({"src", "via", "step", "decision", "outcome", "n"})
VALUE = re.compile(r"[a-z0-9_]{1,24}")
WHO_LEN = 16
ANON_WHO = "erased"  # этап 10: псевдоним обезличенных событий (`delete_done`): не hex, с `who` людей не совпадёт


def file_key(path: Path) -> str:
    """Ключ из файла; нет файла — создать: 32 случайных байта hex, права 0600, запись через временный файл.
    Общая для `metrics.key` и `drive.key` (LOG-26 этап 3, `gdrive.load_key`)."""
    try:
        key = path.read_text().strip()
        if key:
            return key
    except FileNotFoundError:
        pass
    key = secrets.token_bytes(32).hex()
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, key.encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    return key


_file_key = file_key  # прежнее имя (этап 2)


async def load_key(cfg) -> bytes:
    """`METRICS_KEY` или ключ из `metrics.key` (файловый I/O — в потоке)."""
    key = cfg.metrics_key.strip() or await asyncio.to_thread(file_key, cfg.metrics_key_path)
    return key.encode()


def _ok(value) -> bool:
    if isinstance(value, bool) or (isinstance(value, int)):
        return True
    return isinstance(value, str) and bool(VALUE.fullmatch(value))


def bucket(hour: int) -> str:
    return ("night", "morning", "day", "evening")[hour // 6]


class Metrics:
    def __init__(self, control, key: bytes, clock: Callable[[], float] = time.time):
        if not key:
            raise ValueError("empty metrics key")
        self.control = control
        self._key = key
        self.clock = clock

    def who(self, uid: int) -> str:
        return hmac.new(self._key, str(uid).encode(), hashlib.sha256).hexdigest()[:WHO_LEN]

    def hour_bucket(self, uid: int) -> str:
        p = self.control.profile(uid)
        if p is None or not p.tz:
            return "unknown"
        try:
            tz = ZoneInfo(p.tz)
        except (ValueError, KeyError):
            return "unknown"
        return bucket(datetime.fromtimestamp(self.clock(), tz).hour)

    def track(self, uid: int, kind: str, **props) -> None:
        """Событие по белому списку; ошибки не выходят наружу."""
        try:
            if kind not in KINDS:
                log.info("metrics: dropped")
                return
            clean = {k: v for k, v in props.items() if k in PROPS and _ok(v)}
            if len(clean) != len(props):
                log.info("metrics: dropped")
            self.control.track_event(self.who(uid), self.hour_bucket(uid), kind,
                                     json.dumps(clean, sort_keys=True))
        except Exception as e:
            log.error("metrics: %s", type(e).__name__)

    def track_anon(self, kind: str) -> None:
        """Обезличенное событие (этап 10, `delete_done`): псевдоним `ANON_WHO`, часть суток `unknown`, без props."""
        try:
            if kind not in KINDS:
                log.info("metrics: dropped")
                return
            self.control.track_event(ANON_WHO, "unknown", kind, "{}")
        except Exception as e:
            log.error("metrics: %s", type(e).__name__)

    def forget(self, uid: int) -> str:
        """Псевдоним человека для `control.forget`: его события стираются вместе с остальными данными этапа 2."""
        return self.who(uid)
