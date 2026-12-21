"""Метрики LOG-33 с первого гостя (LOG-26 этап 2): поток событий по псевдониму в `control.db`.

Решение владельца 13.12 (`_todo/LOG-33-metrics.md`): событие — `who` (HMAC-SHA256 от Telegram id ключом
`METRICS_KEY`, первые 16 hex-знаков), `seq`, `day_n` (сутки от первого события человека), `hour_bucket`
(night 0–6, morning 6–12, day 12–18, evening 18–24 в поясе гостя; пояса ещё нет — unknown), `kind` и `props`.
Календарных дат, id, ников, слов-псевдонимов, имён, стран и текста в событиях нет.

Белый список: `kind` — только из `KINDS`, ключи `props` — только из `PROPS`, значения — `int`, `bool` или короткое
перечисление `[a-z0-9_]{1,64}` (LOG-44; было до 24 знаков). Всё прочее отбрасывается молча (в журнал — `metrics: dropped` без значений):
даже ошибочный вызов не запишет имя или ник. Сбой записи не ломает ответ человеку: `track` ловит исключения
и пишет в журнал только имя ошибки.

Этап 3 (Google Диск гостя): `drive_connect_start` (переход по кнопке, `via`), `drive_connected`, `drive_failed`
(причина — `outcome`).

Этап 4 (советчик гостя): `sos_open` (`via`: `gate` | `box`), `limit_warn` (80 %), `limit_reached` (`outcome`:
`own` — лимит гостя, `pool` — общий потолок), `limit_extended` (`via`: `word` | `nick`). Сумма, страна и слово в
события не идут. LOG-52: `limit_warn_last` («последний ответ»), `limit_back` (начался новый период или прибавка пришла
до срока; `outcome`: `answer` — общий ответ на накопленное, `none` | `error` — только «лимит обновился», `early` —
общий ответ после прибавки).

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

LOG-44 (недостающие метрики продукта):
- `first_entry` (`via`: `voice` | `text` | `photo`; `place` — до 16.12.2026) — первая запись человека в чате (`Metrics.entry`, его зовёт
  `intake.EntryIntake._new_entry` через `Bot.on_entry`). Ящик есть только после согласия и онбординга, поэтому это
  первая запись после согласия. Её время — точка старта ретеншена `t1` в `event_life` (`control.db`); в события
  время не идёт;
- `active` (`d` — номер 24-часового окна от `t1`: 0 — первые сутки, 1 — вторые…) — человек сам что-то сказал или
  написал (любая запись в чате, в том числе реплика в разговоре); пишется один раз на окно. `info` мини-приложения
  и `/start` сюда не ведут. DAU — счётчик `dau` по дням UTC без псевдонима (`Control.life_entry`);
- волна — ISO-неделя UTC допуска человека (`guest_profile.created_at`: одобрение заявки или привязка ника), строка
  `event_life.wave`; в события и CSV событий не идёт;
- себестоимость: `Metrics.cost` (`usage.Recorder.on_cost`) копит траты человека по месяцам UTC и видам `ai` |
  `transcribe` в `cost` по псевдониму;
- источник заявки: в `start_apply` к `src` (кнопка) добавляются `ch` (канал) и `ref` (код круга друзей или канала,
  не человека) из deep link (`access.start_tags`).

LOG-45 (доступ, расширенный админом в веб-админке): `access_extended` («Добавить разговоров»), `access_unlimited_on`,
`access_unlimited_off` («Безлимит»), `access_extra_removed` («Убрать добавленные разговоры»). Пишутся на псевдоним человека, без props: сумма, слово и номер админа в события не
идут. По ним анализ отделяет людей с расширенным доступом от остальных.

LOG-46 (удаление дня через Google Диск, `dayfiles.py`): `day_purged` — vetka стёрла день, файл которого человек удалил
на Диске (или ответил «да» на вопрос о папке в корзине). Только обезличенно (`track_anon`, `ANON_WHO`,
`unknown`, без props): удаление — жест приватности, с псевдонимом, днём и частью суток оно не связывается.

LOG-39 (импорт старого дневника, `importer.py`): `import_started` (импорт поставлен: файлы с Диска выбраны или zip
принят, без props), `import_done` (записи импорта созданы; `files` — сколько файлов перенесено, `days` — сколько дней
получилось, только числа). На псевдоним человека; имён файлов, дат и текста в событиях нет.

LOG-50 (промокоды, `promo.py`): `promo_applied` — человек применил код (`code` — нормализованный код, у него своё
правило значения: `[a-z0-9а-я]{3,12}`, кириллица допустима; `type` — `stock` | `monthly`; `via` — `link` | `chat` |
`app` | `pending`). Код — не человек, но код может быть выдан одному человеку: по решению владельца отчёт по коду
показывает точные числа (`reports.promo`), видят его только админы.

LOG-74 (генератор ссылок, `links.py`): в `start_apply` — `link`, код размещения из ссылки (`[a-z0-9]{4,8}`) или
`none`. Код — у баннера, поста, кнопки, не у человека; название источника и размещения в события не идёт, оно в
`control.link_*` и меняется задним числом. Заявки, записанные до генератора, `link` не несут вовсе.

LOG-58 (сообщения первой, `proactive.py`): `first_sent` (`step` — вид, `via` — вид пользы, `outcome` — `ask` | `say`;
`nothing` — сегодня решили не писать (LOG-81), ничего не ушло, `step` и `via` — `none`),
`first_reply` (`step`, `outcome` — `yes` | `no`: ответил ли за сутки), `first_weak` (`step`, `outcome` — чем не прошло проверку
пользы), `first_wrong` (`step`: нажал «Не так»), `tip_answer` (`outcome` — `helped` | `not_helped` | `untried`), `pace_set`
(`decision` — `stop`; в прежних событиях ещё `more`, `same`, `less`, `rare`). Ни текстов, ни советов, ни тем.

LOG-89 (первые 21 день, `proactive.py`, `newcomer.py`): `wrote_first` (`d` — день знакомства 0–20, день первой записи — 0) — в этот день
он написал раньше, чем vetka написала первой; раз в день. Шаги `newcomer`: `ask_time`, `time_set`, `ask_evening`, `evening_yes`,
`evening_no`, `evening_stop`; `first_sent` со `step=evening` — вечерний вопрос. Ни часа, ни текстов.

Ключ: `METRICS_KEY` из `.env`; пусто — `<LOG_DATA_DIR>/metrics.key` (создаётся один раз, права 0600, атомарно).
В ключ идёт строка как есть, поэтому содержимое файла можно перенести в `.env` без смены псевдонимов. Потеря ключа
не раскрывает данные, только рвёт связь старых псевдонимов с новыми. Пишут события шлюз допуска и сторона владельца
(`access.py`); владелец сам в метриках этапа 2 не участвует. Отчёты «N из M» и CSV — `reports.py` в веб-админке
(этап 8); «до отвала» ждёт событий отдельных записей (`entry`), их пока нет.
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
from datetime import datetime, timezone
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
                   "heirs_emails_saved", "heirs_review",  # LOG-38: адреса близких
                   "first_entry", "active",  # LOG-44: первая запись и активность
                   "access_extended", "access_unlimited_on", "access_unlimited_off",
                   "access_extra_removed",  # LOG-45: доступ от админа
                   "day_purged",  # LOG-46: день стёрт после удаления файла на Диске, только `track_anon`
                   "import_started", "import_done",  # LOG-39: импорт старого дневника
                   "promo_applied",  # LOG-50: промокод применён (`code`, `type`, `via`)
                   "limit_warn_last", "limit_back",  # LOG-52: «последний ответ» и «лимит обновился» (`outcome`)
                   "newcomer"})  # LOG-47: шаги первых дней (`step`: nudge1, hint, ask, legacy, tip, ask_tz, tz_ok, country …)
KINDS |= {"first_sent", "first_reply", "first_weak", "first_wrong", "tip_answer", "pace_set"}  # LOG-58: сообщения первой
KINDS |= {"wrote_first"}  # LOG-89: в первые 21 день он написал в этот день раньше vetka (`d` — день знакомства)
PROPS = frozenset({"src", "via", "step", "decision", "outcome", "n",
                   "d", "ch", "ref",  # LOG-44: окно активности, канал и код круга из deep link
                   "files", "days",  # LOG-39: числа файлов и дней импорта
                   "code", "type",  # LOG-50: промокод и его вид
                   "link"})  # LOG-74: код ссылки генератора в `start_apply` (`none` — без ссылки)
ENTRY_VIA = frozenset({"voice", "text", "photo"})
VALUE = re.compile(r"[a-z0-9_]{1,64}")  # LOG-44: место кнопки в deep link — до 57 знаков
CODE_VALUE = re.compile(r"[a-z0-9а-я]{3,12}")  # LOG-50: значение `code` — промокод после `promo.norm`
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


def _ok(value, key: str = "") -> bool:
    if isinstance(value, bool) or (isinstance(value, int)):
        return True
    return isinstance(value, str) and bool((CODE_VALUE if key == "code" else VALUE).fullmatch(value))


def wave_of(ts: float) -> str:
    """Волна — ISO-неделя UTC: `2026-w50`."""
    y, w, _ = datetime.fromtimestamp(ts, timezone.utc).isocalendar()
    return f"{y}-w{w:02d}"


def cost_kind(task: str) -> str:
    """Вид траты строки `usage`: расшифровка голоса или всё остальное (модели, эмбеддинги)."""
    return "transcribe" if task.startswith("transcribe") else "ai"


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
            clean = {k: v for k, v in props.items() if k in PROPS and _ok(v, k)}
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

    def entry(self, uid: int, via: str) -> None:
        """Запись человека в чате (LOG-44): первая → `first_entry`, первая в 24-часовом окне → `active(d)`, счётчик DAU.
        Ошибки не выходят наружу: запись в дневник важнее метрики."""
        try:
            via = via if via in ENTRY_VIA else "text"
            admitted = self.control.admitted_at(uid)
            now = self.clock()
            first, d = self.control.life_entry(self.who(uid), now, wave_of(admitted if admitted else now))
            if first:
                self.track(uid, "first_entry", via=via)
            if d is not None:
                self.track(uid, "active", d=d)
        except Exception as e:
            log.error("metrics: %s", type(e).__name__)

    def cost(self, uid: int, task: str, usd: float) -> None:
        """Трата строки `usage` человека → `cost` по псевдониму, месяцу UTC и виду (LOG-44)."""
        try:
            if usd and usd > 0:
                month = datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m")
                self.control.cost_add(self.who(uid), month, cost_kind(task), float(usd))
        except Exception as e:
            log.error("metrics: %s", type(e).__name__)

    def forget(self, uid: int) -> str:
        """Псевдоним человека для `control.forget`: его события стираются вместе с остальными данными этапа 2."""
        return self.who(uid)
