"""Удаление человека (LOG-26 этап 10): просьба → 7 дней на отмену → стирание всего, что о нём хранит сервер.

Обещание политики vetka.day/privacy §10–11: «попросите удалить — предупредит и через 7 дней сотрёт ваши
данные у себя, до этого можно передумать; файлы на Диске ваши». Один `Eraser` на процесс (как `heirs.Signal`): это
уровень процесса, не ящика и не шлюза.

- `request(uid)` — кнопка «Удалить» под `/forget` (`access.Gate`) или действие `erase_me` мини-приложения. Владельцу —
  отказ. Если о человеке ничего не хранится (`Control.knows`) — `nothing`, строки не создаётся. Иначе сначала очередь
  записей на Диск подталкивается и ждёт до `FLUSH_TIMEOUT` (что не успело — число в предупреждении), потом строка
  `control.deletions` со сроком через 7 суток и событие `delete_requested`. С этой строкой гость не допущен: ящик
  спит, апдейты идут в шлюз, человек выпадает из сигнала хранителю (`heirs.Signal.body`), передача близким заморожена.
- `cancel(uid)` — «Отменить удаление» в чате или `erase_cancel` в мини-приложении: строка снимается, допуск
  возвращается (`Gate._admit`: ящик открывается, если его не было после рестарта), кнопка меню на месте. Сообщение
  человека во время ожидания удаление не отменяет. Во время самого стирания отмена невозможна (`busy`).
- `step()` — цикл `erase` диспетчера (метка `system`, первый шаг через `FIRST_DELAY` после старта, дальше раз в
  `EVERY`): стирает всех, чей срок наступил. Работает и при общем стопе: шаг не обёрнут допуском. Сбой одного
  человека — тип в журнал, остальные идут, его строка остаётся и следующий шаг повторит.
- `erase(uid)` — порядок, где каждый шаг идемпотентен, а состояние только в `control.db`, поэтому рестарт или сбой
  посреди стирания доводится следующим шагом:
  1. строки `deletions` нет — выход; строка прежнего владельца (роль `owner` или каталог «.», до уборки LOG-40) —
     просьба снимается, в журнал `erase: legacy refused`, ничего не стирается. LOG-40: админ стирает свои данные
     пользователя, как любой гость; роль админа (`admins`, `admin_journal`) стирание не трогает;
  2. ящик закрывается без рестарта (`box.Registry.remove`: циклы, воркер и очередь опроса, задачи, `log.db`);
  3. LOG-38: под замком человека (общим с `heirs.Executor`, стирание ждёт идущую выдачу доступа) выданный
     близким доступ без писем отзывается (`heirs.Executor.revoke_person`; сбой — журнал и уведомление админам,
     стирание идёт дальше); затем refresh-токен Google Диска (и Диска, о котором vetka ещё спрашивает) отзывается (`gdrive.Connect.revoke`; повтор безвреден, сбой Google — строка журнала,
     токен всё равно стирается у нас на шаге 5). Файлы на Диске человека не трогаются: папка остаётся у него;
  4. каталог ящика `users/<32 hex>` удаляется целиком (`log.db`, `media/`, прочее) — только если строка из базы
     проходит `control.GUEST_DIR` и путь после `resolve()` лежит прямо в `<data_dir>/users`; «.», `data_dir`, симлинк
     и всё, что ведёт наружу, не удаляются никогда (в журнал `erase: bad box dir`, строки стираются дальше);
  5. одна транзакция `Control.erase_final`: все строки человека во всех таблицах `control.db`, его события метрик,
     близкий, вопросы отзыва и его ответы (этап 12), с LOG-38 — адреса близких и своя почта (`heirs_emails`,
     `heirs_self`, `heirs_pending`), дело передачи и выданные доступы, его письма в `mail_out`, токены «Я на связи»
     (`alive_tokens`); журнал админки не трогается (в нём нет uid), строка `people` гостя и сама просьба; трата месяцев сворачивается в обезличенный `guest_spend(uid=0)`;
  6. память процесса: access-токен и замки Диска, ограничители шлюза;
  7. кнопка меню сбрасывается на стандартную и уходит `T_ERASED` (обе без гарантии доставки: данных уже нет);
  8. обезличенное событие `delete_done` (`metrics.Metrics.track_anon`), в журнал `erase: done`.
  Запись хранителя в KV (`p:<псевдоним>`) удаляет сам хранитель со следующим сигналом (до 3 часов): человека в
  сигнале больше нет. Повторный онбординг после стирания даёт новый ящик с новым каталогом.

`reset_owner(label)` (LOG-47) — одноразовый сброс гостевого состояния админа №1 (`Control.owner_uid`) по метке
`OWNER_GUEST_RESET` из настроек машины: тот же `erase` без 7 дней ожидания (просьба со сроком «сейчас»), чтобы админ
прошёл путь нового участника заново. Метка запоминается в `control.db` (`state.owner_guest_reset`): та же метка после
рестарта ничего не делает, новая — сбрасывает снова. Роль админа и его папка на Диске не трогаются; других людей сброс
не касается. В журнал — `erase: owner reset` без uid.

Служебные копии `control.db` перед выкладкой (`deploy/backup-db.sh`, 10 последних) живут дольше 7 дней — об этом
сказано человеку в предупреждении и в политике; `log.db` гостя в эти копии не попадает. Журнал — без id, ников,
слов и каталогов: только `erase: requested | cancelled | done | legacy refused | bad box dir` и типы ошибок.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from datetime import datetime
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from . import access, bots
from .control import GUEST_DIR, OWNER_DIR, safe_box_dir
from .loops import LoopSpec, UidLocks
from .telegram import error_note

log = logging.getLogger(__name__)

FIRST_DELAY = 30.0  # с после старта: доделать просроченные (рестарт посреди стирания или в срок)
EVERY = 600.0  # с между шагами: стирание не позже чем через 10 минут после срока
FLUSH_TIMEOUT = 20.0  # с на выгрузку очереди записей на Диск перед снятием допуска
RESET_KEY = "owner_guest_reset"  # control.db state: последняя выполненная метка `OWNER_GUEST_RESET`
MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
          "ноября", "декабря")


def day_text(ts: float, tz: ZoneInfo) -> str:
    """«20 декабря» в поясе человека."""
    d = datetime.fromtimestamp(ts, tz)
    return f"{d.day} {MONTHS[d.month - 1]}"


class Eraser:
    """Просьба, отмена и стирание человека. Зависимости — через шлюз (`access.Gate`): Telegram, `control.db`,
    метрики, подключение Диска, часы; ящики — `box.Registry` (None в тестах шлюза без ящиков)."""

    def __init__(self, gate, registry=None, data_dir: Path | None = None,
                 clock: Callable[[], float] | None = None, locks: UidLocks | None = None, heirs=None):
        self.gate = gate
        self.control = gate.control
        self.registry = registry
        self.data_dir = data_dir
        self.clock = clock or gate.clock
        self._erasing: set[int] = set()
        self.locks = locks or UidLocks()  # LOG-38: общий с `heirs.Executor` — стирание ждёт выдачу доступа
        self.heirs = heirs  # LOG-38: `heirs.Executor` (отзыв выданного без писем); None — хранитель не настроен

    # --- состояние ------------------------------------------------------------------------------------------
    def due(self, uid) -> float | None:
        return self.control.erase_due(uid)

    def busy(self, uid) -> bool:
        """Идёт стирание: отменить уже нельзя."""
        return uid in self._erasing

    def tz(self, uid) -> ZoneInfo:
        """Пояс человека из профиля; нет профиля или пояса — пояс владельца."""
        p = self.control.profile(uid)
        if p is not None and p.tz:
            try:
                return ZoneInfo(p.tz)
            except (ValueError, KeyError):
                pass
        return self.gate.owner_tz

    def date(self, uid, ts: float) -> str:
        return day_text(ts, self.tz(uid))

    def _legacy(self, uid: int) -> bool:
        """Строка прежнего владельца (до уборки `control.drop_legacy_owner`): её каталог «.» стирать нельзя."""
        p = self.control.person(uid)
        return p is not None and (p.owner or p.box_dir == OWNER_DIR)

    def _who(self, uid: int) -> str:
        m = self.gate.metrics
        return m.who(uid) if m is not None else ""

    # --- просьба и отмена -----------------------------------------------------------------------------------
    async def request(self, uid: int) -> tuple[str, float | None, int]:
        """→ (`nothing` | `already` | `scheduled`, срок, сколько записей не дошло до Диска)."""
        if type(uid) is not int:
            return "nothing", None, 0
        if self._legacy(uid):
            log.warning("erase: legacy refused")
            return "nothing", None, 0
        due = self.control.erase_due(uid)
        if due is not None:
            return "already", due, 0
        if not self.control.knows(uid, self._who(uid)):
            return "nothing", None, 0
        unsent = await self._flush(uid)
        fresh = self.control.erase_due(uid) is None  # пока ждали очередь, просьбу мог поставить второй путь
        due = self.control.erase_request(uid)
        if due is None:
            return "nothing", None, 0
        if not fresh:
            return "already", due, unsent
        if self.gate.metrics is not None:
            self.gate.metrics.track(uid, "delete_requested")
        log.info("erase: requested")
        return "scheduled", due, unsent

    async def _flush(self, uid: int) -> int:
        """Подтолкнуть очередь записей ящика на Диск и подождать до `FLUSH_TIMEOUT`. → сколько записей не дошло.
        Шаг очереди не отменяется по таймауту (`shield`): он под замком очереди и закончится сам."""
        box = self.registry.by_uid.get(uid) if self.registry is not None else None
        if box is None:
            return 0
        task = asyncio.ensure_future(box.outbox.step())
        try:
            await asyncio.wait_for(asyncio.shield(task), FLUSH_TIMEOUT)
        except TimeoutError:
            log.warning("erase: flush timeout")
        except Exception as e:
            log.warning("erase: flush: %s", type(e).__name__)
        return int(box.db.one("SELECT count(*) AS n FROM entries WHERE sent=0")["n"])

    async def cancel(self, uid: int) -> bool:
        """Отмена до срока: строка снимается, допуск и кнопка меню возвращаются. → была ли просьба (во время
        стирания — False)."""
        if self.busy(uid) or not self.control.erase_cancel(uid):
            return False
        log.info("erase: cancelled")
        self.gate._admit(uid)
        with self.gate.tg.to(uid):  # отмена из мини-приложения приходит вне апдейта Telegram: адресат — сам человек
            await self.gate._set_menu(uid)
        return True

    async def reset_owner(self, label: str) -> bool:
        """LOG-47: стереть гостевое состояние админа №1 сразу, один раз на метку (докстринг модуля). → стёрт ли."""
        label = (label or "").strip()
        if not label or self.control.get_state(RESET_KEY) == label:
            return False
        uid = self.control.owner_uid()
        done = False
        if type(uid) is int and not self._legacy(uid) and self.control.knows(uid, self._who(uid)):
            await self._flush(uid)
            self.control.erase_cancel(uid)  # прежняя просьба со сроком через 7 дней — заменяется сроком «сейчас»
            if self.control.erase_request(uid, delay=0) is not None:
                done = await self.erase(uid)
        self.control.set_state(RESET_KEY, label)
        log.info("erase: owner reset %s", "done" if done else "nothing")
        return done

    # --- стирание -------------------------------------------------------------------------------------------
    async def step(self) -> int:
        """Стереть всех, чей срок наступил. → сколько стёрто."""
        done = 0
        for uid in self.control.erase_ready(self.clock()):
            try:
                done += await self.erase(uid)
            except Exception as e:
                log.error("erase: %s", type(e).__name__)
        return done

    async def erase(self, uid: int) -> bool:
        """Стереть одного человека (порядок — в докстринге модуля). → стёрт ли сейчас."""
        if self.busy(uid) or self.control.erase_due(uid) is None:
            return False
        if self._legacy(uid):
            self.control.erase_cancel(uid)
            log.warning("erase: legacy refused")
            return False
        self._erasing.add(uid)
        try:
            async with self.locks(uid):  # LOG-38: выдача доступа этому человеку не идёт параллельно
                person = self.control.person(uid)
                if self.registry is not None:
                    await self.registry.remove(uid)
                await self._revoke_heirs(uid)
                await self._revoke(uid)
                if person is not None:
                    await asyncio.to_thread(self._remove_dir, person.box_dir)
                chats = self.control.bot_chats(uid)  # LOG-62: строки сейчас сотрутся, а прощание — в тот же чат
                self.control.erase_final(uid, self._who(uid))
                self._forget_memory(uid)
        finally:
            self._erasing.discard(uid)
        with bots.chats(uid, chats):
            await self._goodbye(uid)
        if self.gate.metrics is not None:
            self.gate.metrics.track_anon("delete_done")
        log.info("erase: done")
        return True

    async def _revoke_heirs(self, uid: int) -> None:
        """LOG-38: человек жив, передачи не будет — выданный близким доступ без писем отзывается (до отзыва токена
        Диска: потом отзывать нечем). Сбой не останавливает стирание: журнал и уведомление админам делает
        `heirs.Executor.revoke`."""
        if self.heirs is None:
            case = self.control.heirs_case(uid)
            if case is not None and self.control.heirs_grants_unsent(case["id"]):
                log.warning("erase: heirs grants not revoked")  # хранитель не настроен в этом процессе
            return
        try:
            await self.heirs.revoke_person(uid)
        except Exception as e:
            log.warning("erase: heirs revoke: %s", type(e).__name__)

    async def _revoke(self, uid: int) -> None:
        drive = self.gate.drive
        tokens = drive.tokens if drive is not None else None
        if tokens is None:
            return
        try:
            live = drive.live_tokens(uid)
        except Exception as e:  # не расшифровался — у Google отзывать нечем, у нас строка сотрётся
            log.warning("erase: token: %s", type(e).__name__)
            live = []
        for token in live:
            await drive.revoke(token)
        tokens.drop(uid)

    def _remove_dir(self, box_dir: str) -> bool:
        """Каталог ящика гостя — только `users/<32 hex>` строго внутри `<data_dir>/users`. → удалён ли (нет
        каталога — True: удалять нечего)."""
        if self.data_dir is None:
            raise RuntimeError("no data dir")
        if box_dir == OWNER_DIR or not safe_box_dir(box_dir) or not GUEST_DIR.fullmatch(box_dir):
            log.error("erase: bad box dir")
            return False
        root = Path(self.data_dir).resolve()
        users = (root / "users").resolve()
        path = Path(self.data_dir) / box_dir
        if path.is_symlink():
            log.error("erase: bad box dir")
            return False
        real = path.resolve()
        if real.parent != users or real == root or users == root or root not in users.parents:
            log.error("erase: bad box dir")
            return False
        if not real.exists():
            return True
        shutil.rmtree(real)
        return True

    def _forget_memory(self, uid: int) -> None:
        self.gate._refused.pop(uid, None)
        self.gate._later.pop(uid, None)
        drive = self.gate.drive
        if drive is not None:
            drive._locks.pop(uid, None)
            if drive.tokens is not None:
                drive.tokens.drop(uid)
                drive.tokens._locks.pop(uid, None)

    async def _goodbye(self, uid: int) -> None:
        """Стандартная кнопка меню и `T_ERASED` — без гарантии доставки: сбой — только тип в журнал. Адресат — сам
        стёртый человек (`Addressed.to`, LOG-26 этап 11): шаг стирания идёт из цикла, вне апдейта."""
        with self.gate.tg.to(uid):
            try:
                await self.gate.tg.set_chat_menu_default(uid)
            except Exception as e:
                log.warning("erase: menu: %s", type(e).__name__)
            try:
                await self.gate.tg.send_message(uid, access.erased_text())
            except Exception as e:
                log.warning("erase: send: %s", error_note(e))

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("erase", self.step, EVERY, first_delay=FIRST_DELAY, label="erase step")
