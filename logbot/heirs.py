"""Передача дневника близким по почте (LOG-38; LOG-26 этап 7 — сигнал хранителю). Сторож — хранитель на Cloudflare,
исполняет vetka сама, без участия администраторов.

Адреса близких (`Contacts`). Человек (гость или владелец после `migrate keeper on`) включает «Оставить дневник
близким» в мини-приложении и вписывает до `control.MAX_HEIRS` адресов почты близких — только почту, без имён — и по
желанию свою почту. Список вступает в силу только после кнопки «Подтвердить» в его чате с ботом (`hc:<номер>:ok`,
`Contacts.on_confirm`); близким заранее ничего не приходит. Раз в полгода (`Review`, `REVIEW_EVERY`) vetka просит
проверить адреса: «Всё верно» (`hr:ok`) или «Изменить» (мини-приложение). Без подтверждённого адреса передачи нет.

`Signal` — цикл диспетчера раз в `SIGNAL_EVERY` (и сразу после старта): один пакетный `POST /signal` хранителю
(`KEEPER_URL`, секрет `KEEPER_SIGNAL_SECRET` заголовком `X-Keeper-Signal`). В теле — «бот жив» (`now_ms`) и по каждому
человеку с включённым флагом и подтверждённым адресом: псевдоним `pseudonym` (HMAC ключом метрик с меткой домена
`keeper:`), время последней связи из его `log.db` (обрезано до «сейчас») и отметки уже сделанных шагов из его дела
`control.heirs_case`. Имён, id, адресов и ссылок в теле нет. Таймер гостя замораживается (`frozen`), пока общий стоп
или у него нет допуска/ящика. Владелец общим стопом не замораживается. Протокол v2; отметка `warn30` в `done` —
необязательное поле: прежний Worker её не читает, а прежний бот её не шлёт, и новый Worker тогда выдаёт warn14 и warn3
по сроку, как раньше.
Перед сигналом `Signal` замечает, что человек вышел на связь после предупреждения (`warned` → `back`), и сообщает
админам. Хранитель отвечает действиями `warn30`, `warn14`, `warn3`, `fire` (за 30, 14 и 3 дня до срока и сам срок,
`PERSON_WARN_DAYS`); незнакомое действие — `skip`; ответ с часами дальше `CLOCK_SKEW` не исполняется.

`Executor` исполняет действия, повторяя все проверки по `control.db`, только в окне 10–22 по поясу человека. Близким
в Telegram бот больше не пишет: адресат `Addressed` — только сам человек.
- `warn30`/`warn14`/`warn3` — человеку текст с кнопкой «Я здесь» и, если указана его почта, письмо со ссылкой «Я на
  связи» (`Alive`); после доставки — отметка в деле. На `warn14` и `warn3` ещё уведомление админам «срок подходит»
  (`Notify`), запись журнала и `state='warned'`; на `warn30` — только отметка (`control.heirs_warn30`), админам ничего;
- `fire` — отметка `fired_for` условным `UPDATE` (повтор не даёт второй передачи) → проверка человека (403 «blocked»
  отменяет передачу: он жив и ушёл сам) → владелец не на Диске (`owner_storage != drive`) — «нужен switch», без
  выдачи → по каждому подтверждённому адресу доступ reader к папке «Vetka» (`gdrive.Drive.call("grant")`, тип `user`,
  идемпотентно по `control.heirs_grants`) → письмо близкому через Resend (`mail.Queue`, `Idempotency-Key`) →
  `state='fired'`, журнал, уведомление админам «письма отправлены» с адресами и статусами, человеку — кому открыт
  доступ (Telegram и его почта). Почта не настроена — доступ всё равно выдаётся, письма ждут (`held`), админы получают
  «почта не настроена» с адресами близких. Сбой сети — отметка снимается, хранитель повторит; выданное остаётся.

`Notify` — уведомления админам в три канала: лента админки (`control.admin_notices`), Telegram каждому действующему
админу (`Scoped` по `control.admin_tg_ids`) и письмо на его почту. В текстах — короткий псевдоним человека, номер
дела, сроки и (в «письма отправлены») адреса близких; ника, имени и записей нет.

`Alive` — ссылка «Я на связи» из письма-предупреждения: случайный токен (256 бит), в `control.alive_tokens` только его
sha256, срок `ALIVE_TTL`. `GET /alive` только показывает страницу с кнопкой (почтовые сканеры открывают ссылки сами);
срок продлевает `POST /alive`: условное погашение токена, `switch.touch` ящика (у владельца ещё отметка на мосте,
как «Я здесь») и немедленный сигнал хранителю. Повтор, чужой, испорченный, просроченный токен и токен после
передачи ничего не меняют.

Метрики (только гости): `heirs_emails_saved` (`n`), `heirs_review` (`outcome`), `heirs_warning` (`step`),
`heirs_fired` (доступ открыт). Журнал процесса — только имя события и тип ошибки, без id, адресов, ссылок и токенов.
В группу `log_diary` модуль не пишет.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import logging
import secrets
import time
from datetime import datetime
from typing import Any, Awaitable, Callable

import aiohttp
from aiohttp import web

from . import behavior, switch, texts
from .control import EMAIL_MAX, EMAIL_RE, MAX_HEIRS
from .loops import LoopSpec, UidLocks
from .telegram import Addressed, TelegramBlocked, TelegramDeactivated, TelegramError, buttons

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
ALIAS_SHORT = 8  # знаков псевдонима в уведомлениях админам
HEADER = "X-Keeper-Signal"
PERSON_WARN_DAYS = (30, 14, 3)  # дни до срока, за которые хранитель поручает предупреждения (keeper/logic.js)
ACTS = frozenset({"warn30", "warn14", "warn3", "fire"})
ADMIN_WARNS = frozenset({"warn14", "warn3"})  # на этих шагах админам «срок подходит»; warn30 — только человеку
REVIEW_EVERY = 182 * DAY  # с: полугодовая проверка адресов
REVIEW_TICK = 86400.0  # с: цикл проверки
ALIVE_TTL = 7 * DAY  # с: срок ссылки «Я на связи»
MAIL_OFF_EVERY = 86400.0  # с: «почта не настроена» админам — не чаще
ALIVE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"}

_B = behavior.data("heirs.json")  # LOG-26 этап 11: тексты поведения — в закрытом behavior/
_M = behavior.data("mail.json")  # LOG-38: письма и страницы «Я на связи»
KEEPER_SILENT = _B["KEEPER_SILENT"]
KEEPER_CRON_STALE = _B["KEEPER_CRON_STALE"]
MAIL_STATUS = _B["MAIL_STATUS"]  # статус письма или выдачи → подпись для админов
NOTICE_KINDS = frozenset({"due", "back", "sent", "sent_update", "need_switch", "no_drive", "mail_off",
                          "mail_failed", "revoke_failed"})


def pseudonym(key: bytes, uid: int) -> str:
    """Псевдоним человека для хранителя: HMAC-SHA256 ключом метрик с меткой домена — не совпадает с `who` метрик."""
    return hmac.new(key, f"keeper:{uid}".encode(), hashlib.sha256).hexdigest()[:ALIAS_LEN]


def idem(*parts: Any) -> str:
    """Ключ идемпотентности письма: sha256 от частей (номер дела, адрес, вид)."""
    return hashlib.sha256(":".join(str(p) for p in parts).encode()).hexdigest()


def clean_email(raw: Any) -> str | None:
    """Адрес: trim, lower, простая проверка (`control.EMAIL_RE`, не длиннее `EMAIL_MAX`). Не похоже — None."""
    if not isinstance(raw, str):
        return None
    s = raw.strip().lower()
    return s if s and len(s) <= EMAIL_MAX and EMAIL_RE.fullmatch(s) else None


def clean_emails(raw: Any) -> tuple[list[str] | None, str]:
    """Список адресов из формы → (адреса без пустых и дублей, "") или (None, причина: `bad:<адрес>` | `many`)."""
    if not isinstance(raw, list):
        return None, "bad:"
    out: list[str] = []
    for item in raw:
        if isinstance(item, str) and not item.strip():
            continue
        email = clean_email(item)
        if email is None:
            return None, "bad:" + (item.strip()[:EMAIL_MAX] if isinstance(item, str) else "")
        if email not in out:
            out.append(email)
    if len(out) > MAX_HEIRS:
        return None, "many"
    return out, ""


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


def _lines(emails: list[str]) -> str:
    return "\n".join(f"• {e}" for e in emails)


class Contacts:
    """Адреса близких одного человека для мини-приложения и кнопок в его чате: uid — из ящика, не из запроса.
    `tg` — клиент ящика (`Scoped`: только сам человек)."""

    def __init__(self, control, uid: int, owner: bool, tg=None, persona=None,
                 drive_ok: Callable[[], bool] = lambda: False, tz=None, clock: Callable[[], float] = time.time,
                 track: Callable[..., None] | None = None):
        self.control = control
        self.uid = uid
        self.owner = owner
        self.tg = tg
        self.persona = persona
        self.drive_ok = drive_ok
        self.tz = tz
        self.clock = clock
        self.track = track  # метрика гостя (kind, **props); у владельца None

    @property
    def t(self):
        return texts.view(self.persona) if self.persona is not None else texts

    def _date(self, ts: float | None) -> str | None:
        return datetime.fromtimestamp(ts, self.tz).strftime("%d.%m.%Y") if ts else None

    def view(self) -> dict:
        """Состояние для `info.heirs`: подтверждённые адреса, своя почта, дата подтверждения, ждёт ли список кнопки,
        прежний близкий этапа 7 без адресов (`legacy_contact`), есть ли куда передавать. Владельцу ещё `legacy`
        (до `keeper on` работает прежний рубильник) и `keeper` (строка о хранителе)."""
        emails = self.control.heirs_emails(self.uid)
        own = self.control.heirs_self(self.uid) or {}
        old = self.control.heirs_contact(self.uid)
        try:
            drive_ok = bool(self.drive_ok())
        except Exception as e:
            log.warning("heirs drive_ok: %s", type(e).__name__)
            drive_ok = False
        pending = self.control.heirs_pending(self.uid)
        out = {"emails": emails, "self": own.get("email") or "", "confirmed": self._date(own.get("confirmed_at")),
               "pending": pending is not None, "pending_emails": pending["emails"] if pending else [],
               "pending_self": (pending["self_email"] or "") if pending else "", "max": MAX_HEIRS,
               "legacy_contact": bool(old and old["status"] == "confirmed" and not emails), "drive_ok": drive_ok}
        if self.owner:
            out["legacy"] = not keeper_on(self.control)
            out["keeper"] = keeper_note(self.control, self.clock())
        return out

    async def propose(self, raw_emails: Any, raw_self: Any) -> tuple[bool, str, int]:
        """«Сохранить» в мини-приложении → (ok, текст, HTTP-код). Список ложится в `heirs_pending`, человеку в его чат
        уходит сообщение со списком и кнопками; близким — ничего."""
        t = self.t
        emails, why = clean_emails(raw_emails)
        if emails is None:
            if why == "many":
                return False, t.HEIRS_TOO_MANY.format(n=MAX_HEIRS), 409
            return False, t.HEIRS_BAD_EMAIL.format(email=why[4:]), 400
        own = None
        if isinstance(raw_self, str) and raw_self.strip():
            own = clean_email(raw_self)
            if own is None:
                return False, t.HEIRS_BAD_EMAIL.format(email=raw_self.strip()[:EMAIL_MAX]), 400
        elif raw_self not in (None, ""):
            return False, t.HEIRS_BAD_EMAIL.format(email=""), 400
        pid = self.control.heirs_propose(self.uid, emails, own)
        body = t.HEIRS_CONFIRM.format(emails=_lines(emails) if emails else t.HEIRS_EMPTY_LIST,
                                      self=t.HEIRS_SELF_LINE.format(email=own) if own else "")
        markup = buttons([(texts.HEIRS_BTN_OK, f"hc:{pid}:ok"), (texts.HEIRS_BTN_NO, f"hc:{pid}:no")])
        try:
            sent = await self.tg.send_message(self.uid, body, reply_markup=markup)
        except TelegramError as e:
            log.warning("heirs: confirm: %s", type(e).__name__)
            self.control.heirs_discard(self.uid, pid)
            return False, t.MINIAPP_FAILED, 502
        if isinstance(sent, dict) and isinstance(sent.get("message_id"), int):
            self.control.heirs_pending_msg(pid, sent["message_id"])
        return True, t.HEIRS_CHECK_CHAT, 200

    async def on_confirm(self, rest: str) -> str:
        """Кнопка `hc:<номер>:ok|no` под списком (ящик человека: нажать может только он сам)."""
        t = self.t
        raw, _, verdict = rest.partition(":")
        pid = int(raw) if raw.isdigit() else None
        pending = self.control.heirs_pending(self.uid, pid) if pid is not None else None
        if pending is None or verdict not in ("ok", "no"):
            return t.HEIRS_STALE
        if verdict == "no":
            self.control.heirs_discard(self.uid, pid)
            return t.HEIRS_DISCARDED
        own = self.control.heirs_self(self.uid) or {}
        review_open = bool(own.get("review_sent_at")) and own["review_sent_at"] > max(
            own.get("confirmed_at") or 0, own.get("reviewed_at") or 0)
        if not self.control.heirs_apply(self.uid, pid):
            return t.HEIRS_STALE
        if self.track is not None:
            self.track("heirs_emails_saved", n=len(pending["emails"]))
            if review_open:
                self.track("heirs_review", outcome="edit")
        log.info("heirs: emails saved")
        return t.HEIRS_SAVED

    async def on_review(self, rest: str) -> str:
        """«Всё верно» под полугодовой проверкой (`hr:ok`)."""
        if rest != "ok" or not self.control.heirs_reviewed(self.uid):
            return self.t.HEIRS_STALE
        if self.track is not None:
            self.track("heirs_review", outcome="ok")
        return self.t.HEIRS_REVIEWED


class Review:
    """Полугодовая проверка адресов (цикл `heirs_review` раз в сутки): человеку с подтверждённым списком, если с
    подтверждения или «Всё верно» прошло `REVIEW_EVERY` и прошлая проверка ушла раньше. Только окно 10–22; гостям при
    общем стопе, ожидающим стирания и без ящика не пишет. Пишет клиентом ящика человека."""

    def __init__(self, control, route: Callable[[int], Any], app_url: Callable[[Any], str],
                 clock: Callable[[], float] = time.time):
        self.control = control
        self.route = route
        self.app_url = app_url  # ящик → адрес мини-приложения для кнопки «Изменить»
        self.clock = clock

    async def step(self) -> int:
        now = self.clock()
        sent = 0
        for row in self.control.heirs_active():
            uid = row["uid"]
            person = self.control.person(uid)
            if person is None or (not person.owner and (self.control.stopped()
                                                        or self.control.erase_due(uid) is not None)):
                continue
            if person.owner and not keeper_on(self.control):
                continue
            own = self.control.heirs_self(uid) or {}
            base = max(own.get("confirmed_at") or 0, own.get("reviewed_at") or 0)
            last = own.get("review_sent_at")
            if now - base < REVIEW_EVERY or (last is not None and now - last < REVIEW_EVERY):
                continue
            box = self.route(uid)
            if box is None or box.tg is None or not switch.in_window(now, box.cfg.tz):
                continue
            t = texts.view(box.cfg.persona)
            markup = {"inline_keyboard": [[{"text": texts.HEIRS_BTN_REVIEW_OK, "callback_data": "hr:ok"}],
                                          [{"text": texts.HEIRS_BTN_EDIT, "web_app": {"url": self.app_url(box)}}]]}
            try:
                await box.tg.send_message(uid, t.HEIRS_REVIEW.format(emails=_lines(self.control.heirs_emails(uid))),
                                          reply_markup=markup)
            except TelegramError as e:
                log.warning("heirs: review: %s", type(e).__name__)
                continue
            self.control.heirs_review_sent(uid)
            sent += 1
        return sent

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("heirs_review", self.step, REVIEW_TICK, first_delay=600.0, label="heirs review")


class Notify:
    """Уведомления админам: лента админки, Telegram каждому действующему админу, письмо на его почту."""

    def __init__(self, control, tg, queue, journal, key: bytes, clock: Callable[[], float] = time.time):
        self.control = control
        self.tg = tg  # telegram.Scoped по control.admin_tg_ids
        self.queue = queue  # mail.Queue
        self.journal = journal  # journal.Journal
        self.key = key
        self.clock = clock

    def alias(self, uid: int | None) -> str:
        return pseudonym(self.key, uid)[:ALIAS_SHORT] if type(uid) is int else "—"

    def statuses(self, case_id: int, emails: list[str]) -> str:
        """Строки «адрес — статус» по делу: выдача доступа и письмо каждому адресу."""
        grants = self.control.heirs_grants(case_id)
        letters = self.control.mail_of_case(case_id)
        out = []
        for email in emails:
            g = grants.get(email)
            if g is None or g["error"] in ("grant_pending", "revoke_failed"):
                status = "pending"
            elif not g["permission_id"]:
                status = "grant_failed"
            else:
                status = letters[email]["status"] if email in letters else "pending"
            out.append(_B["ADMIN_LINE"].format(email=email, status=MAIL_STATUS.get(status, status)))
        return "\n".join(out)

    async def admins(self, kind: str, case_id: int | None = None, uid: int | None = None, once: bool = False,
                     tg: bool = True, mail: bool = True, **fields) -> bool:
        """Одно уведомление `kind` → строка ленты, сообщения и письма админам. `once` — не повторять для того же
        дела. → ушло ли."""
        if kind not in NOTICE_KINDS:
            raise ValueError(kind)
        if once and self.control.notice_exists(kind, case_id):
            return False
        text = _B["ADMIN_" + kind.upper()].format(case=case_id if case_id is not None else "—",
                                                  alias=self.alias(uid), **fields)
        if not self.queue.configured:
            text += "\n\n" + _B["MAIL_OFF"]
        nid = self.control.notice_add(kind, text, uid=uid, case_id=case_id)
        for a in self.control.admins(active_only=True):
            if tg and self.tg is not None:
                try:
                    await self.tg.send_message(a["tg_id"], text)
                    self.control.admin_tg_blocked(a["tg_id"], False)
                except (TelegramBlocked, TelegramDeactivated):
                    self.control.admin_tg_blocked(a["tg_id"], True)
                    log.info("heirs: admin tg blocked")
                except TelegramError as e:
                    log.warning("heirs: admin tg: %s", type(e).__name__)
            if mail and a["email"]:
                try:
                    await self.queue.add("admin", a["email"], _M["ADMIN_SUBJECT"], text, idem("notice", nid, a["id"]),
                                         uid=uid, case_id=case_id)
                except Exception as e:
                    log.warning("heirs: admin mail: %s", type(e).__name__)
        log.info("heirs: notice %s", kind)
        return True

    async def mail_failed(self, row: dict) -> None:
        """Колбэк `mail.Queue.on_failed`: письмо так и не ушло. Письмо самому админу — только лента."""
        own = row["kind"] == "admin"
        await self.admins("mail_failed", row.get("case_id"), row.get("uid"), tg=not own, mail=not own,
                          to=row["to_addr"] if row["kind"] == "heir" else "—")
        if row.get("case_id") is not None:
            self.journal.append("vetka", "mail_failed", f"case:{row['case_id']}")


class Post:
    """Цикл `mail`: очередь писем (`mail.Queue.step`) и итоги для админов. Письма близким, ждавшие настройки почты
    (`held`), после отправки дают «статусы обновлены» по делу; пока они ждут, «почта не настроена» повторяется не
    чаще `MAIL_OFF_EVERY`."""

    def __init__(self, control, queue, notify: Notify, clock: Callable[[], float] = time.time):
        self.control = control
        self.queue = queue
        self.notify = notify
        self.clock = clock

    async def step(self) -> int:
        held = [r for r in self.control.mail_held() if r["kind"] == "heir"]
        if not self.queue.configured:
            now = self.clock()
            last = self.control.get_state("mail_off_at")
            if held and (not _num(last) or now - last >= MAIL_OFF_EVERY):
                self.control.set_state("mail_off_at", now)
                for case_id in sorted({r["case_id"] for r in held if r["case_id"] is not None}):
                    emails = [r["to_addr"] for r in held if r["case_id"] == case_id]
                    await self.notify.admins("mail_off", case_id, self.control.heirs_case_uid(case_id), mail=False,
                                             emails=", ".join(emails))
            return 0
        n = await self.queue.step()
        for case_id in sorted({r["case_id"] for r in held if r["case_id"] is not None}):
            emails = [r["to_addr"] for r in held if r["case_id"] == case_id]
            await self.notify.admins("sent_update", case_id, self.control.heirs_case_uid(case_id),
                                     list=self.notify.statuses(case_id, emails))
        return n

    def loop_spec(self) -> LoopSpec:
        return LoopSpec("mail", self.step, 300.0, first_delay=60.0, label="mail")


def _no_day_text(day: str) -> str:
    raise RuntimeError("heirs does not write day files")


class Executor:
    """Исполнение действий хранителя по одному человеку. Все проверки — заново по `control.db`."""

    def __init__(self, cfg, control, tg, route: Callable[[int], Any], notify: Notify, tokens=None, session=None,
                 metrics=None, clock: Callable[[], float] = time.time,
                 grant: Callable[[int, str, str], Awaitable[dict]] | None = None,
                 folder: Callable[[int], str] | None = None,
                 ungrant: Callable[[int, str, str | None], Awaitable[dict]] | None = None,
                 locks: UidLocks | None = None):
        self.cfg = cfg  # базовый Config процесса: адрес ссылки «Я на связи» (`public_base`)
        self.control = control
        if not isinstance(tg, Addressed):  # LOG-26 этап 11: пишет только человеку действия (`run`)
            raise TypeError("heirs.Executor ждёт telegram.Addressed, а не сырой клиент")
        self.tg = tg
        self.route = route
        self.notify = notify
        self.queue = notify.queue
        self.journal = notify.journal
        self.tokens = tokens  # gdrive.Tokens; None — Диска нет ни у кого
        self.session = session
        self.metrics = metrics
        self.clock = clock
        self.grant = grant or self._grant
        self.ungrant = ungrant or self._ungrant  # отзыв выданного доступа (дело изменилось до писем)
        self.locks = locks or UidLocks()  # общий с `erase.Eraser`: выдача и стирание одного человека не параллельно
        self.folder = folder or self._folder

    # --- проверки ---------------------------------------------------------------------------------------------
    def frozen(self, person) -> bool:
        """Таймер стоит: гость при общем стопе, человек ждёт стирания (этап 10) или без допуска/ящика."""
        if not person.owner and (self.control.stopped() or self.control.erase_due(person.uid) is not None):
            return True
        return self.route(person.uid) is None

    def _track(self, person, kind: str, **props) -> None:
        if self.metrics is not None and not person.owner:
            self.metrics.track(person.uid, kind, **props)

    def drive_ready(self, person) -> bool:
        """Есть куда выдавать доступ: Диск человека подключён; у владельца — ещё и после `migrate switch`."""
        return self.tokens is not None and self.tokens.connected(person.uid) and (
            not person.owner or self.control.get_setting("owner_storage", "bridge") == "drive")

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

    async def _grant(self, uid: int, email: str, note: str) -> dict:
        from .gdrive import Drive

        return await Drive(self.session, self.tokens, uid, day_text=_no_day_text).call("grant", email=email, note=note)

    async def _ungrant(self, uid: int, email: str, permission_id: str | None) -> dict:
        from .gdrive import Drive

        return await Drive(self.session, self.tokens, uid, day_text=_no_day_text).call(
            "ungrant", email=email, permission_id=permission_id)

    async def revoke(self, uid: int, cid: int, only: set[str] | None = None,
                     issued: list[tuple[str, str]] = (), erasing: bool = False) -> bool:
        """Отозвать выдачи дела, по которым письмо близкому ещё не создано (`only` — только эти адреса), и стереть их
        строки. Есть id — отзыв по id; нет (`grant_pending`: ответ Google потерян) — по адресу. Отказ Google
        (`grant_failed`) отзывать нечего. `issued` — (адрес, id), выданные в текущем проходе `_fire`: отзываются, даже
        если их строк уже нет. Вызывающий держит замок человека (`locks`). Сбой отзыва — строка остаётся с
        `error='revoke_failed'` (повторит `revoke_pending`), журнал и уведомление админам; при стирании (`erasing`)
        уведомление без uid — строки человека сейчас сотрутся. → всё отозвано."""
        unsent = {e: g for e, g in self.control.heirs_grants_unsent(cid).items() if only is None or e in only}
        todo = [(e, g["permission_id"], g["error"]) for e, g in unsent.items()]
        todo += [(e, pid, None) for e, pid in dict(issued).items() if e not in unsent]
        if not todo:
            return True
        failed = []
        for email, pid, error in todo:
            if error != "grant_failed":
                try:
                    await self.ungrant(uid, email, pid if pid and pid != "granted" else None)
                except Exception as e:
                    log.warning("heirs: ungrant: %s", type(e).__name__)
                    self.control.heirs_grant_error(cid, email, "revoke_failed")
                    failed.append(email)
                    continue
            self.control.heirs_grant_del(cid, email)
        if failed:
            self.journal.append("vetka", "heirs_revoke_failed", f"case:{cid}")
            await self.notify.admins("revoke_failed", cid, None if erasing else uid, once=not erasing,
                                     emails=", ".join(failed))
            return False
        self.journal.append("vetka", "heirs_revoked", f"case:{cid}")
        log.info("heirs: revoked")
        return True

    def _case_live(self, uid: int, cid: int) -> bool:
        """Дело ещё может закончиться передачей: человек готов, не заморожен, не вернулся, дело текущее."""
        person = self.control.person(uid)
        if person is None or not self.control.heirs_ready(uid) or self.frozen(person) \
                or (person.owner and not keeper_on(self.control)):
            return False
        cur = self.control.heirs_case(uid)
        if cur is None or cur["id"] != cid:
            return False
        box = self.route(uid)
        lc = box.db.get("last_contact") if box is not None else None
        if _num(lc) and _ms(lc) > cur["life"]:
            return False
        b_at = cur["person_blocked_at"]
        return b_at is None or (lc is not None and b_at <= lc)

    async def revoke_pending(self) -> int:
        """Шаг цикла `heirs` до сигнала: доводит неудавшиеся отзывы (`revoke_failed`) и недоведённые выдачи
        (`grant_pending`). Дело больше не ведёт к передаче — отзыв всего выданного в нём без писем; дело живо —
        отзыв только адресов, которых нет в текущем списке (остальные доведёт следующий `fire`). Каждое дело — под
        замком человека. → сколько дел очищено."""
        done = 0
        for cid, uid in dict.fromkeys((r["case_id"], r["uid"]) for r in self.control.heirs_revoke_pending()):
            try:
                async with self.locks(uid):
                    done += await self._revoke_case(uid, cid)
            except Exception as e:
                log.warning("heirs: revoke retry: %s", type(e).__name__)
        return done

    async def _revoke_case(self, uid: int, cid: int) -> bool:
        """Под замком человека: строки могли смениться, пока ждали замок (стирание) — читаются заново."""
        rows = [r for r in self.control.heirs_revoke_pending() if r["case_id"] == cid]
        if not rows:
            return False
        if self._case_live(uid, cid):
            stale = {r["email"] for r in rows} - set(self.control.heirs_emails(uid))
            return bool(stale) and await self.revoke(uid, cid, only=stale)
        return await self.revoke(uid, cid)

    async def revoke_person(self, uid: int) -> bool:
        """Стирание человека (`erase.Eraser`, под его замком): всё выданное без писем отзывается — человек жив,
        передачи нет. → всё отозвано."""
        case = self.control.heirs_case(uid)
        return case is None or await self.revoke(uid, case["id"], erasing=True)

    async def _old_case_revoked(self, uid: int, life: float) -> bool:
        """Новый срок откроет новое дело и сотрёт строки прежнего (`heirs_case_for`): выданное в прежнем без писем
        сначала отзывается. → можно открывать новое дело."""
        cur = self.control.heirs_case(uid)
        if cur is None or cur["life"] == life or not self.control.heirs_grants_unsent(cur["id"]):
            return True
        return await self.revoke(uid, cur["id"])

    def _folder(self, uid: int) -> str:
        from .gdrive import folder_url

        fid = self.tokens.folder(uid) if self.tokens is not None else None
        return folder_url(fid) if fid else ""

    # --- исполнение -------------------------------------------------------------------------------------------
    async def run(self, uid: int, act: str, life: float) -> str:
        """Одно действие. → итог для журнала и тестов: done | skip | frozen | window | retry | blocked. Под замком
        человека: стирание (`erase.Eraser`) ждёт, пока выдача и отзыв не закончатся, и наоборот."""
        if act not in ACTS or not _num(life):
            return "skip"
        async with self.locks(uid):
            return await self._run(uid, act, life)

    async def _run(self, uid: int, act: str, life: float) -> str:
        person = self.control.person(uid)
        if person is None or not self.control.heirs_ready(uid) or (person.owner and not keeper_on(self.control)):
            return "skip"
        if self.frozen(person):
            return "frozen"
        box = self.route(uid)
        now = self.clock()
        if not switch.in_window(now, box.cfg.tz):
            return "window"  # не подтверждаем: хранитель повторит в следующем сигнале
        if not await self._old_case_revoked(uid, life):
            return "retry"  # отзыв в прежнем деле не удался: новое дело не открывается, цикл повторит отзыв
        with self.tg.to(uid):  # этап 11: адресат действия — только сам человек
            if act == "fire":
                return await self._fire(person, box, life, now)
            return await self._warn(person, box, act, life, now)

    async def _person_mail(self, person, box, case: dict, kind: str, step: str, **fields) -> None:
        """Письмо человеку на его почту (если указана): предупреждение со ссылкой «Я на связи» или «доступ открыт»."""
        own = (self.control.heirs_self(person.uid) or {}).get("email")
        if not own:
            return
        vy = box.cfg.persona.guest
        if kind == "person_warn":
            token = secrets.token_urlsafe(32)
            self.control.alive_add(token, person.uid, case["id"], self.clock() + ALIVE_TTL)
            fields["alive_url"] = f"{self.cfg.public_base}/alive?t={token}"
            key = "PERSON_WARN30" if step == "warn30" else "PERSON_WARN"
            subject, body = _M["PERSON_WARN_SUBJECT"], _M[key + ("_VY" if vy else "_TY")]
        else:
            subject, body = _M["PERSON_FIRED_SUBJECT"], _M["PERSON_FIRED_VY" if vy else "PERSON_FIRED_TY"]
        try:
            await self.queue.add(kind, own, subject, body.format(**fields), idem(case["id"], own, step),
                                 uid=person.uid, case_id=case["id"])
        except Exception as e:
            log.warning("heirs: person mail: %s", type(e).__name__)

    async def _warn(self, person, box, act: str, life: float, now: float) -> str:
        case = self.control.heirs_case_for(person.uid, life)
        if case["state"] == "fired":
            return "skip"
        t = texts.view(box.cfg.persona)
        silent = max(0, int((now - life / 1000) / DAY))
        left = max(1, round((life / 1000 + switch.DEADLINE_DAYS * DAY - now) / DAY))
        text = (t.HEIRS_WARN30 if act == "warn30" else t.HEIRS_WARN).format(silent=silent, left=left)
        if not self.drive_ready(person):
            text += "\n\n" + t.HEIRS_NO_DRIVE
        try:
            await self.tg.send_message(person.uid, text, reply_markup=switch.here_markup())
        except TelegramBlocked:
            self.control.heirs_case_blocked(case["id"], now)
            log.info("heirs: person blocked")
            return "blocked"
        except TelegramDeactivated:
            pass  # аккаунт удалён: попытка доставки засчитывается, иначе передача закрылась бы навсегда
        except TelegramError as e:
            log.warning("heirs: warn: %s", type(e).__name__)
            return "retry"
        await self._person_mail(person, box, case, "person_warn", act, silent=silent, left=left)
        self.control.heirs_case_warned(case["id"], act, life, now)
        self._track(person, "heirs_warning", step=act)
        if act in ADMIN_WARNS:
            await self.notify.admins("due", case["id"], person.uid, left=left)
            self.journal.append("vetka", "heirs_due", f"case:{case['id']}")
        return "done"

    async def _fire(self, person, box, life: float, now: float) -> str:
        uid = person.uid
        case = self.control.heirs_case_for(uid, life)
        cid = case["id"]
        lc = box.db.get("last_contact")
        blocked_at = case["person_blocked_at"]
        if case["state"] == "fired" or case["fired_for"] == life \
                or (blocked_at is not None and (lc is None or blocked_at > lc)) or (_num(lc) and _ms(lc) > life):
            return "skip"  # уже передано, человек заблокировал vetka или вышел на связь после сборки сигнала
        if not self.control.heirs_fire_mark(cid, life):  # до выдачи: повтор не даст второй передачи
            return "skip"

        def undo(result: str) -> str:
            self.control.heirs_fire_undo(cid, life)
            return result


        def still() -> bool:
            """Между сетевыми шагами всё могло измениться: флаг, адреса, связь, общий стоп, допуск гостя,
            `migrate keeper off` у владельца. Перед каждой выдачей — заново все предусловия `run`."""
            if self.frozen(person) or (person.owner and not keeper_on(self.control)):
                return False
            cur = self.control.heirs_case(uid)
            if cur is None or cur["id"] != cid or cur["fired_for"] != life or not self.control.heirs_ready(uid):
                return False
            lc_now = box.db.get("last_contact")
            if _num(lc_now) and _ms(lc_now) > life:
                return False
            b_at = cur["person_blocked_at"]
            return b_at is None or (lc_now is not None and b_at <= lc_now)

        # 1. Человек: мог заблокировать vetka уже после warn3 — тогда передачи нет
        state = await self._probe(uid)
        if state == "blocked":
            self.control.heirs_case_blocked(cid, now)
            log.info("heirs: person blocked")
            return undo("blocked")
        if state == "error":
            return undo("retry")
        # 2. Куда выдавать: владелец до `migrate switch` — «нужен switch», гость без Диска — админам
        if person.owner and self.control.get_setting("owner_storage", "bridge") != "drive":
            if self.control.heirs_case_state(cid, "need_switch"):
                await self.notify.admins("need_switch", cid, uid)
                self.journal.append("vetka", "heirs_need_switch", f"case:{cid}")
                try:
                    await self.tg.send_message(uid, texts.HEIRS_NEED_SWITCH)
                except TelegramError as e:
                    log.warning("heirs: need switch: %s", type(e).__name__)
            return undo("retry")
        if not self.drive_ready(person):
            await self.notify.admins("no_drive", cid, uid, once=True)
            return undo("retry")
        # 3. Доступ reader по каждому подтверждённому адресу — только сейчас, после всех проверок
        emails = self.control.heirs_emails(uid)
        done = self.control.heirs_grants(cid)
        from .gdrive import GrantRefused

        def same() -> bool:
            return still() and self.control.heirs_emails(uid) == emails

        issued: list[tuple[str, str]] = []  # выдано в этом проходе: отзывается и без строк в базе

        async def abort(where: str) -> str:
            """Изменилось во время выдачи: выданное в этом деле без писем отзывается, писем и «доступ открыт» нет."""
            log.info("heirs: changed %s", where)
            await self.revoke(uid, cid, issued=issued)
            return undo("skip")

        for email in emails:
            g = done.get(email)
            if g is not None and (g["error"] == "grant_failed" or (g["permission_id"] and g["error"] is None)):
                continue  # выдано или Google отказал навсегда; `grant_pending` и `revoke_failed` выдаются заново
            if not same():
                return await abort("before grant")
            self.control.heirs_grant_pending(cid, email)  # намерение — до запроса: потерянный ответ не потеряет выдачу
            try:
                r = await self.grant(uid, email, _M["GOOGLE_NOTE"])
            except GrantRefused:
                self.control.heirs_grant_error(cid, email, "grant_failed")
                log.warning("heirs: grant refused")
                continue
            except Exception as e:  # выдача могла дойти: строка остаётся `grant_pending`
                log.warning("heirs: grant: %s", type(e).__name__)
                return undo("retry")
            pid = str(r.get("id") or "") or "granted"
            issued.append((email, pid))
            self.control.heirs_grant_set(cid, email, pid, bool(r.get("notify")))
            if not same():  # изменилось, пока шла выдача: отозвать всё выданное в деле без писем
                return await abort("during grant")
        if not same():
            return await abort("before mail")
        # 4. Письма близким: адрес с выданным доступом; почта не настроена — письма ждут, доступ уже открыт
        grants = self.control.heirs_grants(cid)
        link = self.folder(uid)
        opened = [e for e in emails if grants.get(e) and grants[e]["permission_id"] and grants[e]["error"] is None]
        for email in opened:
            try:
                await self.queue.add("heir", email, _M["HEIR_SUBJECT"],
                                     _M["HEIR_BODY"].format(link=link, days=switch.DEADLINE_DAYS),
                                     idem(cid, email, "heir"), uid=uid, case_id=cid)
            except Exception as e:
                log.warning("heirs: heir mail: %s", type(e).__name__)
        if opened and not self.queue.configured:
            await self.notify.admins("mail_off", cid, uid, once=True, mail=False, emails=", ".join(opened))
        # 5. Дело исполнено
        self.control.heirs_case_state(cid, "fired")
        log.warning("heirs: fired")
        self._track(person, "heirs_fired")
        self.journal.append("vetka", "heirs_fired", f"case:{cid}")
        at = datetime.fromtimestamp(now, box.cfg.tz).strftime("%d.%m.%Y %H:%M")
        await self.notify.admins("sent", cid, uid, at=at, list=self.notify.statuses(cid, emails))
        # 6. Человеку: кому открыт доступ — в Telegram и на его почту
        t = texts.view(box.cfg.persona)
        try:
            await self.tg.send_message(uid, t.HEIRS_FIRED.format(emails=_lines(opened)))
        except TelegramBlocked:
            self.control.heirs_case_blocked(cid, now)
            log.info("heirs: person blocked after fire")
        except TelegramError as e:
            log.warning("heirs: fired notice: %s", type(e).__name__)
        await self._person_mail(person, box, case, "person_fired", "fired", emails=_lines(opened))
        return "done"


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
        self._lock = asyncio.Lock()  # шаг цикла и сигнал после «Я на связи» не идут одновременно

    async def _post(self, path: str, body: dict) -> tuple[int, Any]:
        return await keeper_post(self.session, self.cfg.keeper_url, self.cfg.keeper_signal_secret, path, body)

    def _lc(self, uid: int, frozen: bool):
        box = None if frozen else self.route(uid)
        return box.db.get("last_contact") if box is not None else None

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
            lc = self._lc(uid, frozen)
            blocked_at = row["person_blocked_at"]
            if blocked_at is not None and (lc is None or blocked_at > lc):
                continue  # человек заблокировал vetka и с тех пор не выходил на связь
            alias = pseudonym(self.key, uid)
            aliases[alias] = uid
            item: dict[str, Any] = {"p": alias, "frozen": frozen,
                                    "done": {"warn30": row["warn30_for"], "warn14": row["warn14_for"],
                                             "warn3": row["warn3_for"], "warn3_at": _ms(row["warn3_at"]),
                                             "fired": row["fired_for"]}}
            if not frozen:
                item["last_ms"] = _ms(min(lc, now)) if _num(lc) else None
            people.append(item)
        return {"v": PROTOCOL, "now_ms": _ms(now), "people": people}, aliases

    async def backs(self) -> int:
        """Человек вышел на связь после предупреждения: `warned` → `back`, админам «отбой» (один раз)."""
        n = 0
        for row in self.control.heirs_active():
            if row["state"] != "warned" or not _num(row["warned_at"]):
                continue
            person = self.control.person(row["uid"])
            if person is None:
                continue
            lc = self._lc(row["uid"], self.executor.frozen(person))
            if _num(lc) and lc > row["warned_at"] and self.control.heirs_case_back(row["case_id"]):
                await self.executor.notify.admins("back", row["case_id"], row["uid"])
                self.executor.journal.append("vetka", "heirs_back", f"case:{row['case_id']}")
                n += 1
        return n

    async def step(self) -> int:
        async with self._lock:
            return await self._step()

    async def _step(self) -> int:
        """Сигнал → действия. → сколько действий исполнено (`done`). Сбой хранителя — журнал, без действий."""
        try:
            await self.backs()
        except Exception as e:
            log.warning("heirs: back: %s", type(e).__name__)
        try:
            await self.executor.revoke_pending()  # неудавшиеся отзывы доступа — до любых новых выдач
        except Exception as e:
            log.warning("heirs: revoke: %s", type(e).__name__)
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


class Alive:
    """Ссылка «Я на связи» из письма-предупреждения (маршруты `/alive` основного приложения)."""

    def __init__(self, control, route: Callable[[int], Any], clock: Callable[[], float] = time.time,
                 signal: Callable[[], Awaitable[Any]] | None = None):
        self.control = control
        self.route = route
        self.clock = clock
        self.signal = signal  # Signal.step: немедленный сигнал хранителю; None — хранитель не настроен

    def add_routes(self, app: web.Application) -> None:
        app.router.add_get("/alive", self.get)
        app.router.add_post("/alive", self.post)

    @staticmethod
    def _page(key: str, token: str = "", status: int = 200) -> web.Response:
        body = f"<p>{html.escape(_M[key])}</p>"
        if token:
            body += (f'<form method="post" action="/alive"><input type="hidden" name="t" '
                     f'value="{html.escape(token, quote=True)}"><button type="submit">'
                     f"{html.escape(_M['ALIVE_BUTTON'])}</button></form>")
        page = (f'<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" '
                f'content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">'
                f"<title>{html.escape(_M['ALIVE_TITLE'])}</title></head><body>{body}</body></html>")
        return web.Response(text=page, content_type="text/html", status=status, headers=ALIVE_HEADERS)

    def _state(self, token: Any) -> tuple[str, dict | None]:
        """Токен → (`ok` | `bad` | `expired` | `used` | `fired`, строка токена)."""
        if not isinstance(token, str) or not 20 <= len(token) <= 100:
            return "bad", None
        row = self.control.alive_peek(token)
        if row is None or self.control.person(row["uid"]) is None:
            return "bad", None
        case = self.control.heirs_case(row["uid"])
        if case is not None and case["id"] == row["case_id"] and case["state"] == "fired":
            return "fired", row
        if row["used_at"] is not None:
            return "used", row
        if row["exp"] <= self.clock() or case is None or case["id"] != row["case_id"]:
            return "expired", row
        return "ok", row

    _PAGES = {"bad": "ALIVE_BAD", "expired": "ALIVE_EXPIRED", "used": "ALIVE_USED", "fired": "ALIVE_FIRED"}

    async def get(self, request: web.Request) -> web.Response:
        """Только страница: GET срок не продлевает (почтовые сканеры открывают ссылки сами)."""
        token = request.query.get("t", "")
        state, _ = self._state(token)
        log.info("alive: view %s", state)
        if state == "ok":
            return self._page("ALIVE_ASK", token)
        return self._page(self._PAGES[state])

    async def post(self, request: web.Request) -> web.Response:
        form = await request.post()
        token = str(form.get("t", ""))
        state, row = self._state(token)
        if state == "ok":
            now = self.clock()
            row = self.control.alive_use(token, now)
            if row is None:
                state, _ = self._state(token)
                state = "used" if state == "ok" else state
            else:
                box = self.route(row["uid"])
                if box is None:
                    state = "bad"
                else:
                    switch.touch(box.db, now)
                    if box.owner:  # как «Я здесь» владельца: отметка в старой папке
                        box.outbox.enqueue("mark", {"ts_ms": int(now * 1000)})
                    if self.signal is not None:
                        try:
                            await self.signal()
                        except Exception as e:  # сигнал уйдёт обычным циклом
                            log.warning("alive: signal: %s", type(e).__name__)
        log.info("alive: %s", state)
        return self._page("ALIVE_OK" if state == "ok" else self._PAGES[state])
