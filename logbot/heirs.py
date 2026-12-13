"""Передача дневника близким для всех (LOG-26 этап 7): сторож — хранитель на Cloudflare, исполняет vetka.

Человек (гость или владелец после `migrate keeper on`) включает «Оставить дневник близким» в мини-приложении и
приглашает одного близкого ссылкой `t.me/logdiary_bot?start=c_<токен>` (`Contact.invite`). Близкий жмёт «Старт»,
связь ложится в `control.heirs_contact` (`access.Gate._contact`). Без подтверждённого близкого передачи нет.

`Signal` — цикл диспетчера раз в `SIGNAL_EVERY` (и сразу после старта): один пакетный `POST /signal` хранителю
(`KEEPER_URL`, секрет `KEEPER_SIGNAL_SECRET` заголовком `X-Keeper-Signal`). В теле — «бот жив» (`now_ms`) и по каждому
человеку с включённым флагом и подтверждённым близким: псевдоним `pseudonym` (HMAC ключом метрик с меткой домена
`keeper:`), время последней связи из его `log.db` (обрезано до «сейчас») и отметки уже сделанных шагов. Имён, id,
chat_id и ссылок в теле нет. Таймер гостя замораживается (`frozen`), пока общий стоп или у него нет допуска/ящика:
писать он тогда не может, и тишина не его. Владелец общим стопом не замораживается (он допущен всегда).
Хранитель держит в KV запись на псевдоним, решает «предупредить» (`warn14`, `warn3`) или «пора» (`fire`) и отвечает
списком действий. Ответ с часами дальше `CLOCK_SKEW` от своих не исполняется.

`Executor` исполняет действия, повторяя все проверки по `control.db` (флаг, близкий, стоп, допуск), только в окне
10–22 по поясу человека:
- `warn14`/`warn3` — человеку текст с кнопкой «Я здесь»; перед `warn14` — проверка близкого (`sendChatAction`),
  403 переводит его в `blocked`, и человек узнаёт об этом в том же сообщении. Отметка — после доставки;
- `fire` — отметка `fired_for` до отправки (условный `UPDATE`, повтор не даёт второй передачи) → проверка человека
  (403 «blocked» отменяет передачу) → проверка близкого → папка «всем по ссылке» (гость и владелец на Диске —
  `gdrive.Drive.call("share", path="")`, владелец на мосте — `DRIVE_FOLDER_URL`) → ссылка близкому → уведомление
  человеку. Всё, что может отменить передачу, проверяется до открытия папки: ссылку, ушедшую близкому, не отозвать.
Пропал бот — нет и передачи: хранитель только сообщает владельцу (как оператору сервиса) о пропаже бота.

LOG-26 этап 10 (удаление человека): кто попросил удалить данные (`control.deletions`), в сигнал не попадает —
хранитель удаляет его запись `p:<псевдоним>` сам, как у всех, кого нет в сигнале, — а `Executor` для него `frozen`:
пока ждёт стирания, передачи нет. Отмена просьбы возвращает человека в сигнал с прежними отметками шагов. После
стирания строки близкого нет вовсе.

Метрики (только гости): `heirs_contact_added`, `heirs_warning` (`step`), `heirs_fired`; `heirs_contact_confirmed`
пишет шлюз. Журнал — только имя события и тип ошибки, без id, ссылок и токенов. В группу `log_diary` модуль не пишет.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from datetime import datetime
from typing import Any, Awaitable, Callable

import aiohttp

from . import access, behavior, switch, texts
from .loops import LoopSpec
from .telegram import Addressed, TelegramBlocked, TelegramDeactivated, TelegramError, split_text

log = logging.getLogger(__name__)

PROTOCOL = 2
SIGNAL_EVERY = 3 * 3600  # с между сигналами хранителю
FIRST_DELAY = 30.0  # с после старта: ящики собраны, опрос пошёл
CLOCK_SKEW = 600.0  # с: допуск расхождения часов бота и хранителя
KEEPER_STALE = 86400.0  # с без ответа хранителя — строка в статусе владельца
CRON_STALE = 48 * 3600.0  # с без cron хранителя — строка в статусе владельца
HTTP_TIMEOUT = 30.0
DAY = switch.DAY
ALIAS_LEN = 32
HEADER = "X-Keeper-Signal"
ACTS = frozenset({"warn14", "warn3", "fire"})

# Текст близкому при передаче (гость). У владельца — его `heirs_message.md` (`switch.Heirs`). {days} — срок
# `switch.DEADLINE_DAYS`, подставляет `contact_text`.
_B = behavior.data("heirs.json")  # LOG-26 этап 11: тексты поведения — в закрытом behavior/
T_CONTACT_FIRED = _B["T_CONTACT_FIRED"]
KEEPER_SILENT = _B["KEEPER_SILENT"]
KEEPER_CRON_STALE = _B["KEEPER_CRON_STALE"]


def pseudonym(key: bytes, uid: int) -> str:
    """Псевдоним человека для хранителя: HMAC-SHA256 ключом метрик с меткой домена — не совпадает с `who` метрик."""
    return hmac.new(key, f"keeper:{uid}".encode(), hashlib.sha256).hexdigest()[:ALIAS_LEN]


def invite_link(token: str) -> str:
    return f"https://{access.BOT_LINK}?start={access.CONTACT_PREFIX}{token}"


def _ms(ts: float | None) -> int | None:
    return None if ts is None else int(ts * 1000)


def _num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


async def keeper_post(session, url: str, secret: str, path: str, body: dict) -> tuple[int, Any]:
    """POST хранителю с секретом в заголовке. → (HTTP-код, JSON или None). Сеть — исключение aiohttp/TimeoutError."""
    async with session.post(url.rstrip("/") + path, json=body, headers={HEADER: secret},
                            timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT)) as resp:
        try:
            data = await resp.json(content_type=None)
        except ValueError:
            data = None
        return resp.status, data


def keeper_on(control) -> bool:
    """Владелец перешёл на общую передачу (`migrate keeper on`)."""
    return bool(control.get_setting("keeper_on_drive", False))


def keeper_note(control, now: float) -> str:
    """Строка о хранителе для владельца после `keeper on`: молчит больше суток или его cron стоит. Иначе ""."""
    if not keeper_on(control):
        return ""
    seen = control.get_state("keeper_seen")
    if not _num(seen) or now - seen > KEEPER_STALE:
        return KEEPER_SILENT
    cron = (control.get_state("keeper_reply") or {}).get("cron_ms")
    if not _num(cron) or now - cron / 1000 > CRON_STALE:
        return KEEPER_CRON_STALE
    return ""


class Contact:
    """Близкий одного человека для мини-приложения: uid — из ящика, не из запроса."""

    def __init__(self, control, uid: int, owner: bool, drive_ok: Callable[[], bool] = lambda: False,
                 tz=None, clock: Callable[[], float] = time.time):
        self.control = control
        self.uid = uid
        self.owner = owner
        self.drive_ok = drive_ok
        self.tz = tz
        self.clock = clock

    def view(self) -> dict:
        """Состояние для `info.heirs`: статус близкого, дата подтверждения, жива ли ссылка, есть ли куда передавать.
        `legacy` — владелец ещё на старом рубильнике (до `keeper on`), `keeper` — строка о хранителе владельцу."""
        row = self.control.heirs_contact(self.uid)
        now = self.clock()
        status = row["status"] if row else "none"
        confirmed = None
        if row and row["confirmed_at"] and status == "confirmed":
            confirmed = datetime.fromtimestamp(row["confirmed_at"], self.tz).strftime("%d.%m.%Y")
        try:
            drive_ok = bool(self.drive_ok())
        except Exception as e:
            log.warning("heirs drive_ok: %s", type(e).__name__)
            drive_ok = False
        out = {"status": status, "confirmed": confirmed,
               "invite_alive": bool(row and row["token_hash"] and (row["token_exp"] or 0) > now),
               "drive_ok": drive_ok}
        if self.owner:
            out["legacy"] = not keeper_on(self.control)
            out["keeper"] = keeper_note(self.control, now)
        return out

    def invite(self) -> str:
        return invite_link(self.control.heirs_invite(self.uid))

    def remove(self) -> bool:
        return self.control.heirs_remove(self.uid)


class Executor:
    """Исполнение действий хранителя по одному человеку. Все проверки — заново по `control.db`."""

    def __init__(self, cfg, control, tg, route: Callable[[int], Any], tokens=None, session=None, metrics=None,
                 clock: Callable[[], float] = time.time,
                 share: Callable[[int], Awaitable[str]] | None = None):
        self.cfg = cfg  # базовый Config процесса: DRIVE_FOLDER_URL и heirs_message.md владельца
        self.control = control
        if not isinstance(tg, Addressed):  # LOG-26 этап 11: пишет только человеку действия и его близкому (`run`)
            raise TypeError("heirs.Executor ждёт telegram.Addressed, а не сырой клиент")
        self.tg = tg
        self.route = route
        self.tokens = tokens  # gdrive.Tokens; None — Диска нет ни у кого
        self.session = session
        self.metrics = metrics
        self.clock = clock
        self.share = share or self._share

    # --- проверки ---------------------------------------------------------------------------------------------
    def frozen(self, person) -> bool:
        """Таймер стоит: гость при общем стопе (явная проверка), человек ждёт стирания (этап 10, явная проверка) или
        без допуска/ящика."""
        if not person.owner and (self.control.stopped() or self.control.erase_due(person.uid) is not None):
            return True
        return self.route(person.uid) is None

    def _track(self, person, kind: str, **props) -> None:
        if self.metrics is not None and not person.owner:
            self.metrics.track(person.uid, kind, **props)

    async def _probe(self, chat_id: int) -> str:
        """`sendChatAction` к человеку → `ok` | `blocked` | `gone` (аккаунт удалён) | `error` (сеть, прочее)."""
        try:
            await self.tg.send_chat_action(chat_id)
            return "ok"
        except TelegramBlocked:
            return "blocked"
        except TelegramDeactivated:
            return "gone"
        except TelegramError:
            return "error"

    # --- исполнение -------------------------------------------------------------------------------------------
    async def run(self, uid: int, act: str, life: float) -> str:
        """Одно действие. → итог для журнала и тестов: done | skip | frozen | window | retry | blocked."""
        if act not in ACTS or not _num(life):
            return "skip"
        person = self.control.person(uid)
        row = self.control.heirs_contact(uid)
        if (person is None or row is None or row["status"] != "confirmed" or not row["contact_id"]
                or not self.control.feature(uid, "heirs") or (person.owner and not keeper_on(self.control))):
            return "skip"
        if self.frozen(person):
            return "frozen"
        box = self.route(uid)
        now = self.clock()
        if not switch.in_window(now, box.cfg.tz):
            return "window"  # не подтверждаем: хранитель повторит в следующем сигнале
        with self.tg.to(uid, row["contact_id"]):  # этап 11: адресаты действия — человек и его подтверждённый близкий
            if act == "fire":
                return await self._fire(person, row, box, life, now)
            return await self._warn(person, row, box, act, life, now)

    async def _warn(self, person, row, box, act: str, life: float, now: float) -> str:
        t = texts.view(box.cfg.persona)
        extra = ""
        if act == "warn14":
            state = await self._probe(row["contact_id"])
            if state == "error":
                return "retry"
            if state != "ok":
                self.control.heirs_block(person.uid, row["contact_id"])
                log.info("heirs: contact blocked")
                extra = "\n\n" + t.HEIRS_CONTACT_BLOCKED
        silent = max(0, int((now - life / 1000) / DAY))
        left = max(1, round((life / 1000 + switch.DEADLINE_DAYS * DAY - now) / DAY))
        try:
            await self.tg.send_message(person.uid, t.HEIRS_WARN.format(silent=silent, left=left) + extra,
                                       reply_markup=switch.here_markup())
        except TelegramBlocked:
            self.control.heirs_person_blocked(person.uid, now)
            log.info("heirs: person blocked")
            return "blocked"
        except TelegramDeactivated:
            pass  # аккаунт удалён: попытка доставки засчитывается, иначе передача закрылась бы навсегда
        except TelegramError as e:
            log.warning("heirs: warn: %s", type(e).__name__)
            return "retry"
        self.control.heirs_warned(person.uid, act, life, now)
        self._track(person, "heirs_warning", step=act)
        return "done"

    async def _fire(self, person, row, box, life: float, now: float) -> str:
        uid = person.uid
        lc = box.db.get("last_contact")
        blocked_at = row["person_blocked_at"]
        if row["fired_for"] == life or (blocked_at is not None and (lc is None or blocked_at > lc)) \
                or (_num(lc) and _ms(lc) > life):
            return "skip"  # уже передано, человек заблокировал vetka или вышел на связь после сборки сигнала
        if not self.control.heirs_fire_mark(uid, life):  # до отправки: повтор не даст второй передачи
            return "skip"

        def undo(result: str) -> str:
            self.control.heirs_fire_undo(uid, life)
            return result

        def still() -> bool:
            """Между сетевыми шагами мини-приложение, сам человек и владелец могли всё изменить: флаг, близкий,
            связь, общий стоп или допуск гостя, `migrate keeper off` у владельца. Перед `share` и перед ссылкой
            близкому — заново все предусловия `run` по `control.db` и `last_contact`."""
            if self.frozen(person) or (person.owner and not keeper_on(self.control)):
                return False
            cur = self.control.heirs_contact(uid)
            if (cur is None or cur["status"] != "confirmed" or cur["contact_id"] != contact
                    or cur["fired_for"] != life or not self.control.feature(uid, "heirs")):
                return False
            lc_now = box.db.get("last_contact")
            if _num(lc_now) and _ms(lc_now) > life:
                return False
            b_at = cur["person_blocked_at"]
            return b_at is None or (lc_now is not None and b_at <= lc_now)

        # 1. Человек: мог заблокировать vetka уже после warn3 — тогда передачи нет
        state = await self._probe(uid)
        if state == "blocked":
            self.control.heirs_person_blocked(uid, now)
            log.info("heirs: person blocked")
            return undo("blocked")
        if state == "error":
            return undo("retry")
        # 2. Близкий
        contact = row["contact_id"]
        state = await self._probe(contact)
        if state in ("blocked", "gone"):
            self.control.heirs_block(uid, contact)
            log.info("heirs: contact blocked")
            return undo("blocked")
        if state == "error":
            return undo("retry")
        # 3. Папка «всем по ссылке» — только сейчас, после всех проверок
        if not still():
            log.info("heirs: changed before share")
            return undo("skip")
        try:
            link = await self.share(uid)
        except Exception as e:
            log.warning("heirs: share: %s", type(e).__name__)
            return undo("retry")
        if not link:
            log.warning("heirs: share: no link")
            return undo("retry")
        # 4. Ссылка близкому — только если за время `share` ничего не изменилось
        if not still():
            log.info("heirs: changed before send")
            return undo("skip")
        try:
            for chunk in split_text(self.contact_text(person, link)):
                await self.tg.send_message(contact, chunk)
        except (TelegramBlocked, TelegramDeactivated):
            self.control.heirs_block(uid, contact)
            log.info("heirs: contact blocked")
            return undo("blocked")
        except TelegramError as e:
            log.warning("heirs: fire: %s", type(e).__name__)
            return undo("retry")
        log.warning("heirs: fired")
        self._track(person, "heirs_fired")
        # 5. Уведомление человеку: передача уже состоялась
        try:
            await self.tg.send_message(uid, texts.view(box.cfg.persona).HEIRS_FIRED)
        except TelegramBlocked:
            self.control.heirs_person_blocked(uid, now)
            log.info("heirs: person blocked after fire")
        except TelegramError as e:
            log.warning("heirs: fired notice: %s", type(e).__name__)
        return "done"

    def contact_text(self, person, link: str) -> str:
        if person.owner:  # личный текст владельца из heirs_message.md, как у прежнего рубильника
            return switch.Heirs(self.cfg.heirs_path, link, None, None, person.uid).text()
        name, forms = access.person_words(self.control, person.uid)
        return T_CONTACT_FIRED.format(name=name, link=link, days=switch.DEADLINE_DAYS, **forms)

    async def _share(self, uid: int) -> str:
        """Ссылка на папку дневника «всем по ссылке»: Диск человека — право выдаётся сейчас; владелец на мосте —
        `DRIVE_FOLDER_URL` (старая папка уже открыта по ссылке, как у прежнего рубильника)."""
        person = self.control.person(uid)
        on_drive = self.tokens is not None and self.tokens.connected(uid) and (
            not person.owner or self.control.get_setting("owner_storage", "bridge") == "drive")
        if person.owner and not on_drive:
            return self.cfg.drive_folder_url
        if not on_drive:
            return ""
        from .gdrive import Drive

        reply = await Drive(self.session, self.tokens, uid, day_text=_no_day_text).call("share", path="")
        return str(reply.get("url") or "")


def _no_day_text(day: str) -> str:
    raise RuntimeError("heirs does not write day files")


class Signal:
    """Пакетный сигнал хранителю и разбор его ответа (цикл `heirs` общего диспетчера)."""

    def __init__(self, cfg, control, route: Callable[[int], Any], executor: Executor, key: bytes,
                 session=None, clock: Callable[[], float] = time.time,
                 post: Callable[[str, dict], Awaitable[tuple[int, Any]]] | None = None):
        self.cfg = cfg
        self.control = control
        self.route = route
        self.executor = executor
        self.key = key
        self.session = session
        self.clock = clock
        self.post = post or self._post

    async def _post(self, path: str, body: dict) -> tuple[int, Any]:
        return await keeper_post(self.session, self.cfg.keeper_url, self.cfg.keeper_signal_secret, path, body)

    def body(self, now: float) -> tuple[dict, dict[str, int]]:
        """Тело сигнала и карта псевдоним → uid (остаётся у бота)."""
        people, aliases = [], {}
        owner_on = keeper_on(self.control)
        for row in self.control.heirs_active():
            uid = row["uid"]
            person = self.control.person(uid)
            if person is None or (person.owner and not owner_on):
                continue  # владелец до `keeper on` — на старом рубильнике
            if self.control.erase_due(uid) is not None:
                continue  # этап 10: попросил удалить данные — хранитель сотрёт его запись, передачи нет
            frozen = self.executor.frozen(person)
            box = None if frozen else self.route(uid)
            lc = box.db.get("last_contact") if box is not None else None
            blocked_at = row["person_blocked_at"]
            if blocked_at is not None and (lc is None or blocked_at > lc):
                continue  # человек заблокировал vetka и с тех пор не выходил на связь
            alias = pseudonym(self.key, uid)
            aliases[alias] = uid
            item: dict[str, Any] = {"p": alias, "frozen": frozen,
                                    "done": {"warn14": row["warn14_for"], "warn3": row["warn3_for"],
                                             "warn3_at": _ms(row["warn3_at"]), "fired": row["fired_for"]}}
            if not frozen:
                item["last_ms"] = _ms(min(lc, now)) if _num(lc) else None
            people.append(item)
        return {"v": PROTOCOL, "now_ms": _ms(now), "people": people}, aliases

    async def step(self) -> int:
        """Сигнал → действия. → сколько действий исполнено (`done`). Сбой хранителя — журнал, без действий."""
        now = self.clock()
        body, aliases = self.body(now)
        try:
            status, reply = await self.post("/signal", body)
        except Exception as e:
            log.warning("keeper: %s", type(e).__name__)
            return 0
        if status != 200:
            log.warning("keeper: http %s", status)
            return 0
        if not isinstance(reply, dict) or reply.get("v") != PROTOCOL or not reply.get("ok") \
                or not _num(reply.get("now_ms")):
            log.warning("keeper: bad reply")
            return 0
        now = self.clock()
        if abs(reply["now_ms"] / 1000 - now) > CLOCK_SKEW:
            log.warning("keeper: clock skew")  # чужие часы: действия по ним не исполняются
            return 0
        cron = reply.get("cron_ms")
        self.control.set_state("keeper_seen", now)
        self.control.set_state("keeper_reply", {"legacy": reply.get("legacy"), "now_ms": reply["now_ms"],
                                                "cron_ms": cron if _num(cron) else None, "at": now})
        if not _num(cron) or now - cron / 1000 > CRON_STALE:
            log.warning("keeper: cron stale")
        done = 0
        for a in reply.get("actions") or []:
            if not isinstance(a, dict):
                continue
            uid = aliases.get(a.get("p"))
            if uid is None:
                continue  # неизвестный псевдоним — пропуск
            try:
                result = await self.executor.run(uid, str(a.get("act")), a.get("for"))
            except Exception as e:
                log.error("heirs: %s: %s", a.get("act") if a.get("act") in ACTS else "act", type(e).__name__)
                continue
            done += result == "done"
        return done

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("heirs", self.step, SIGNAL_EVERY, first_delay=FIRST_DELAY, label="heirs signal")
