"""Шлюз допуска (LOG-26 этап 2): список ников, заявки, согласие и короткий онбординг гостя до ящика.

Обещания лендинга vetka.day и политики приватности (редакция 12.12.2026), которые здесь становятся правдой:
кнопка «Хочу в тест» ведёт на `t.me/vetka_day_bot?start=apply`, «Старт» сразу передаёт заявку владельцу без ника —
вместо ника он видит случайное слово; когда владелец одобрит заявку, vetka сама пишет человеку. Тексты гостям — на «вы»,
vetka о себе в женском роде, имя латиницей (`_todo/LOG-27-answers.md`, тон — `_todo/LOG-27-tov-fable.md`). Тексты
владельцу — в `texts.py` на «ты».

Два класса на общем `control.Control`:
- `Gate` принимает апдейты без ящика (незнакомцы, гости при общем стопе), их подаёт `box.Poller` по одному
  в одной очереди. Порядок `/start`: известный гость продолжает с текущего шага → ник из списка привязывается
  к id → `apply` создаёт заявку → по заявке — текст статуса → иначе вежливый отказ. Дальше согласие («Мне есть 18
  лет, принимаю» / «Мне нет 18» / «Подумаю», версия и время — в `control.db`; LOG-42: принять можно только вместе
  с подтверждением возраста, хранится факт подтверждения и редакция согласия, не возраст) и один шаг онбординга —
  имя (LOG-47; до него ещё страна, род и часовой пояс, см. ниже). При общем стопе после онбординга записи гостей не принимаются
  (общий стоп до этапов 3–4): на любое сообщение — честный текст, ящика нет, голос не скачивается, к моделям
  ничего не уходит. `/forget` у любого без ящика стирает всё, что этап 2 о нём хранит (после подтверждения кнопкой).
- `Desk` — сторона админа: команды `/invite`, `/uninvite`, `/approve`, `/decline`, `/applications`, `/extend` и
  кнопки `apl:` и `ext:` под уведомлениями. LOG-40: в Telegram её подаёт `DeskChat` — своя очередь `box.Poller`
  до шлюза и ящиков, только от действующих админов (`control.admins`) в личном чате; ящик и строка `people`
  админу для этого не нужны. Остальные апдейты админа идут обычным путём гостя: `/start` в шлюз, записи в его
  ящик, если он сам прошёл заявку, согласие и онбординг.

LOG-26 этап 3: после часового пояса — шаг «Подключить Google Диск» (`offer_drive`: URL-кнопка на `/google/start`,
`gdrive.Connect`); пока Диск не подключён, то же предлагается на любое сообщение гостя, в том числе тем, кто прошёл
онбординг на этапе 2. Шаг онбординга (`step=done`) и событие `onboarding_done` от Диска не зависят. Итог OAuth
приходит колбэком `drive_result`, потеря доступа — `drive_lost`. Перед подключением vetka спрашивает, ваш ли это Диск
(`drive_ask`, адрес аккаунта Google и кнопки `acc:dr:`): до «Да, мой» он не подключён, новая ссылка не шлётся. `/forget` отзывает токен Диска у Google и стирает его;
папка «Vetka» остаётся у человека. Без ключей Google (`Connect` не настроен) всё как на этапе 2.

Приватность: ник и id — только в `control.db`; владельцу уходит только слово и дата до дня; в журнал — только имя
события из фиксированного набора и `type(e).__name__`, без id, ника, слова, имени и страны. Метрики LOG-33 —
`metrics.Metrics.track` по псевдониму.

LOG-26 этап 4: `/sos` шлюз обрабатывает до всего остального (работает при общем стопе; контакты страны из профиля,
у незнакомца — запасной вариант, `helplines.py`). `Desk.extend` (`/extend слово|@ник`, кнопка `ext:`) продлевает
лимит гостя (`limits.Limits.extend`). Тексты гостю об этом — `T_SOS`, `T_CRISIS_FALLBACK`, `T_LIMIT_*`,
`T_VOICE_EXPIRED*` (на «вы», «Демо-доступ закончился» дословно).

LOG-26 этап 6: сразу после успешного перехода онбординга в шаг `done` (допуск гостя) `Gate` ставит гостю кнопку меню
мини-приложения (`setChatMenuButton`, адрес `menu_url` — `miniapp.guest_menu_url`), до сообщения «готово»
и предложения Диска: их сбой не оставит гостя без кнопки. При общем стопе кнопка не ставится; сбой Telegram — в
журнал только тип, онбординг продолжается; сообщений нет. LOG-26 этап 8: перед кнопкой `Gate.on_admit`
(`box.Registry.admit`) открывает ящик гостя без рестарта; при общем стопе ящика нет.

LOG-38: приглашений близких по ссылке `/start c_<токен>` больше нет (адреса близких — почтой в мини-приложении,
`heirs.Contacts`). Такой `/start` идёт обычным путём: в ящик, если он есть, иначе в шлюз как обычный `/start`.

LOG-26 этап 10 (удаление человека, `erase.Eraser`): `/forget` больше не стирает сразу. «Удалить» под `T_FORGET_ASK`
ставит просьбу (`Eraser.request`): предупреждение `T_ERASE_SCHEDULED` с датой, числом записей, не дошедших до Диска,
честным «что останется» (папка на Диске, переписка в Telegram, служебные копии базы) и кнопкой «Отменить удаление».
Через 7 дней стиратель удаляет всё; человек получает `T_ERASED`. Пока просьба стоит, любое сообщение и `/forget`
получают `T_ERASE_PENDING` с той же кнопкой (сообщение удаление не отменяет); работает только `/sos`. Отмена —
только кнопкой `acc:fg:undo` (или в мини-приложении). LOG-40: админ стирает свои данные пользователя так же, роль
админа (`control.admins`) при этом остаётся. `Desk.approve` и `extend` для ожидающего отвечают админу, что человек
ждёт стирания, и ничего не меняют. Согласие сказало «стираю сразу» — новая редакция `CONSENT_VERSION` 2026-12-13.

LOG-44 (источники): deep link заявки `t.me/vetka_day_bot?start=apply[_<место>][__<канал>][__r_<код>]` (`parse_start`,
`start_tags`): место — кнопка лендинга, канал — откуда пришли (соцсеть, рассылка), код — круг друзей или канал, не
человек. Метки идут только в событие `start_apply` (`src`, `ch`, `ref`); в `control.db` к заявке ничего не добавляется.

LOG-47 (первая сессия): шаги шлюза — `consent` → `name` (`T_NAME`) → `done`, затем `offer_drive` и после Диска
`T_GO` (темы в тексте, без кнопок). Страну, род и часовой пояс
шлюз не спрашивает: пояс угадывается по языку Telegram (`guess_zone`, отметка `Control.tz_guess_mark`), страну и
род, а также уточнение пояса одной кнопкой vetka спрашивает позже, в ящике (`newcomer.py`). Пока страна неизвестна,
/sos показывает общие контакты (`helplines.UNKNOWN`), род — «без рода». Человек на старом шаге (`country`,
`country_text`, `gender`, `tz`, `tz_pick`) продолжает по новому пути: страна без имени → шаг имени, остальное — сразу
`done`; старые кнопки этих шагов ещё принимаются и сохраняют выбор. Приветствие `T_WELCOME` — одно короткое
сообщение о пользе, под ним согласие в трёх строках со ссылкой на политику (`T_CONSENT`).

LOG-45: доступ, расширенный админом в веб-админке (`admin.py`, после подтверждения) — `Desk.add` («Добавить
ответов»: LOG-51 — прибавка ответов к личному периоду, `limits.Limits.grant`) и `Desk.unlimited` («Безлимит» вкл/выкл,
`limits.Limits.set_unlimited`). Человеку — сообщение через `Addressed.to` (при прибавке — «прибавилось, теперь
осталось p %», `added_text`; при безлимите — `T_ACCESS_UNLIMITED`, при снятии безлимита и
`Desk.remove_extra` («Убрать добавленные ответы») — сколько % ответов периода осталось, `T_ACCESS_LIMITED` и
`T_ACCESS_REMOVED`; не осталось — сразу блок и вариант NONE с кнопкой «Попросить продлить»). LOG-52 (ответ 3А):
если, пока лимит был закончен, накопились записи, `Desk.extend`, `Desk.add` и включение безлимита вместо своего
текста шлют общий ответ на накопленное (`limits.Limits.back_early`), промокод — подтверждение без «рассказывайте»
и следом общий ответ (`promo_hook(on_ok=…)`). Метрика `access_extended` или
`access_unlimited_on` / `access_unlimited_off` / `access_extra_removed` на псевдоним, без props. Повтор того же флага ничего не меняет и не пишет.
Не доставленное сообщение доступ не отменяет: результат пишется в `control.access_notice`, неудача видна в «Людях».

LOG-50 (промокоды, `promo.py`): `start=p_<код>` и часть `__p_<код>` в ссылке заявки (её дописывает сайт). Код из
ссылки становится и меткой источника `ref` в `start_apply` (поверх `r_`). У того, кого ещё не пустили, ссылка с кодом —
обычная заявка (место `promo`), код ждёт допуска (`Promo.hold`, ответ `T_PROMO_PENDING`) и применяется в `_finish`
сразу после допуска. Допущенный при общем стопе (его апдейты идут сюда) применяет код сразу. В ящике ссылку и слово
в чате разбирает `promo_hook` (`bot.Bot.on_promo`, до шлюза лимита). Ответ человеку — `promo_text`: проценты периода,
без $. `Desk.promo_revoke` («Снять у всех» из админки): у каждого применившего — `_left_text` с
`T_ACCESS_PROMO_REVOKED*` через `_notice` (`access_notice.action` = `promo_revoked`), пауза между сообщениями.

LOG-74 (генератор ссылок, `links.py`): ссылка в бота `start=l_<код>` — заявка, место `link`; ссылка на сайт `?l=<код>`
— часть `__l_<код>` в ссылке кнопки (`apply_hero__l_k7f3`, её дописывает сайт). В `start_apply` идёт `link` — код
размещения (`Links.resolve`): из ссылки, а без кода у кнопки сайта — размещение этой кнопки на сайте, кнопки которого
ведут в бот, получивший `/start`; иначе `none`. Части `l_` в канал (`ch`) не попадают. Прежние форматы — как раньше.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
import unicodedata
from datetime import datetime
from html import escape
from typing import Awaitable, Callable
from zoneinfo import ZoneInfo

from . import bots, fmt, links as links_mod, promo, texts
from .control import Application, Control, Profile, norm_nick, norm_word
from .telegram import Addressed, TelegramError, buttons, error_note
from . import behavior

_B = behavior.data("access.json")  # LOG-26 этап 11: тексты поведения — в закрытом behavior/

log = logging.getLogger(__name__)

SITE = "vetka.day"
PRIVACY = f"{SITE}/privacy"
PROOF = f"https://{SITE}/privacy#who"  # /privacy: «Кто что видит» и «Обещания можно проверить» (до LOG-55 — /#privacy)
GATE_LAST_KEY = "gate_last_update"
REFUSE_EVERY = 3600.0  # с: отказ незнакомцу на не-/start — не чаще раза в час
REFUSE_MAX = 10_000  # uid в памяти ограничителя; переполнение — очистка
NAME_MAX = 40
COUNTRY_MAX = 60
PLACE = re.compile(r"[a-z0-9_]{1,57}")  # место кнопки: весь payload Telegram — до 64 знаков, «apply_» — 6
TAG = re.compile(r"[a-z0-9_]{1,12}")  # LOG-44: канал и код круга в deep link заявки


# --- ссылки на бота: LOG-62 — на главного из включённых (`bots.main_key`), его имя известно только при старте ---------
def apply_link() -> str:
    return f"{bots.link()}?start=apply"


def stranger_text() -> str:
    return _B["T_STRANGER"].format(APPLY_LINK=apply_link(), SITE=SITE)


def erased_text() -> str:
    return _B["T_ERASED"].format(APPLY_LINK=apply_link())


# --- тексты гостям: «вы», vetka в женском роде, без восклицательных знаков и эмодзи ------------------------------
T_APPLIED = _B["T_APPLIED"]
T_PENDING = _B["T_PENDING"]
T_LIMIT = _B["T_LIMIT"]
T_DECLINED = _B["T_DECLINED"]
T_WELCOME = _B["T_WELCOME"]
T_WELCOME_APPROVED = _B["T_WELCOME_APPROVED"]
# согласие — HTML (ссылка «Тут» на `PROOF`, правило marketing.md: рядом с «ни один человек не читает» — доказательство)
T_CONSENT = behavior.text("access/T_CONSENT.md").format(PRIVACY=PRIVACY, PROOF=PROOF)
T_NEED_CONSENT = _B["T_NEED_CONSENT"]
T_LATER = _B["T_LATER"]
T_UNDER18 = _B["T_UNDER18"]  # LOG-42: «Мне нет 18» — согласие не принимается
T_NAME = _B["T_NAME"]
T_NAME_TEXT = _B["T_NAME_TEXT"]
T_DONE = _B["T_DONE"]
T_STOPPED = _B["T_STOPPED"]
T_ALREADY = _B["T_ALREADY"]
# этап 10: удаление человека через 7 дней (`erase.Eraser`)
T_FORGET_ASK = _B["T_FORGET_ASK"]
T_ERASE_SCHEDULED = _B["T_ERASE_SCHEDULED"]
T_ERASE_UNSENT = _B["T_ERASE_UNSENT"]
T_ERASE_PENDING = _B["T_ERASE_PENDING"]
T_ERASE_CANCELLED = _B["T_ERASE_CANCELLED"]
T_ERASE_TOO_LATE = _B["T_ERASE_TOO_LATE"]
T_FORGET_KEPT = _B["T_FORGET_KEPT"]
T_NOTHING_KEPT = _B["T_NOTHING_KEPT"]
# этап 3: Google Диск
T_DRIVE = _B["T_DRIVE"]
T_DRIVE_OK = _B["T_DRIVE_OK"]
T_GO = _B["T_GO"]  # можно начинать: что делать и зачем — после Диска при снятом стопе и при снятии стопа
T_DRIVE_DENIED = _B["T_DRIVE_DENIED"]
T_DRIVE_FAILED = _B["T_DRIVE_FAILED"]
T_DRIVE_EXPIRED = _B["T_DRIVE_EXPIRED"]
T_DRIVE_LOST = _B["T_DRIVE_LOST"]
T_DRIVE_ASK = _B["T_DRIVE_ASK"]  # {email} — адрес аккаунта Google
T_DRIVE_ASK_AGAIN = _B["T_DRIVE_ASK_AGAIN"]  # одно напоминание, тоже с {email} и кнопками
T_DRIVE_NOT_MINE = _B["T_DRIVE_NOT_MINE"]
T_DRIVE_UNANSWERED = _B["T_DRIVE_UNANSWERED"]
T_DRIVE_NO_EMAIL = _B["T_DRIVE_NO_EMAIL"]
T_DRIVE_STALE = _B["T_DRIVE_STALE"]  # всплывающий ответ на кнопку вопроса, который уже закрыт
DRIVE_QUESTIONS = (T_DRIVE_ASK, T_DRIVE_ASK_AGAIN)

# этап 4: контакты помощи (`helplines`), лимит гостя (`limits`), голос, не расшифрованный за сутки (`outbox`)
T_SOS = _B["T_SOS"]
T_CRISIS_FALLBACK = _B["T_CRISIS_FALLBACK"]
# LOG-52: поля текстов лимита — {days} («12 дней») и {date} («27.12»): когда лимит обновится, от личного периода
T_LIMIT_WARN = _B["T_LIMIT_WARN"]  # осталось 20 %
T_LIMIT_LAST = _B["T_LIMIT_LAST"]  # LOG-52: перед последним ответом
T_LIMIT_REACHED = _B["T_LIMIT_REACHED"]  # лимит закончился — полный текст, раз за период
T_LIMIT_DAY_LINE = _B["T_LIMIT_DAY_LINE"]  # LOG-52: первая текстовая запись дня, пока лимит закончился
T_LIMIT_RENEWED = _B["T_LIMIT_RENEWED"]  # LOG-52: vetka пишет первой — лимит обновился (шапка общего ответа)
T_LIMIT_ADDED_BACK = _B["T_LIMIT_ADDED_BACK"]  # LOG-52: ответы вернулись раньше срока — шапка общего ответа
T_LIMIT_ASKED = _B["T_LIMIT_ASKED"]
T_LIMIT_ASKED_ALREADY = _B["T_LIMIT_ASKED_ALREADY"]
T_LIMIT_EXTENDED = _B["T_LIMIT_EXTENDED"]
T_LIMIT_ASK_FAILED = _B["T_LIMIT_ASK_FAILED"]
T_VOICE_EXPIRED = _B["T_VOICE_EXPIRED"]
T_VOICE_EXPIRED_LIMIT = _B["T_VOICE_EXPIRED_LIMIT"]
# LOG-51, LOG-52: лимит закончился — голосовое не сохраняется, просьба написать словами и {date} обновления
# (`GuestLimit.gate`); {days} и {answers} — числа со словом (`days_text`, `answers_text`)
T_LIMIT_VOICE = _B["T_LIMIT_VOICE"]
# то же на фото, место и прочее не-текстовое: в дневник сейчас идёт только текст, сообщение не сохранено
T_LIMIT_NOT_TEXT = _B["T_LIMIT_NOT_TEXT"]
DAYS_FORMS = _B["DAYS_FORMS"]
ANSWERS_FORMS = _B["ANSWERS_FORMS"]
B_LIMIT_ASK = _B["B_LIMIT_ASK"]
# LOG-45: админ снял личный лимит («Безлимит») или вернул его; «Добавить ответов» — T_ACCESS_ADDED с остатком
# периода в % (`added_text`); /extend шлёт T_LIMIT_EXTENDED. Человеку — ни $, ни числа ответов периода: только остаток
# в % (решения владельца 14.12, LOG-51). Общего потолка для человека нет — хвостов `*_POOL` больше нет
T_ACCESS_UNLIMITED = _B["T_ACCESS_UNLIMITED"]
# после снятия безлимита и после «Убрать добавленные ответы» — сколько % ответов периода осталось
# (`Desk._left_text`): «left» с {p}, не осталось — «none» с блоком и кнопкой «Попросить продлить»
T_ACCESS_LIMITED = {"left": _B["T_ACCESS_LIMITED"], "none": _B["T_ACCESS_LIMITED_NONE"]}
T_ACCESS_REMOVED = {"left": _B["T_ACCESS_REMOVED"], "none": _B["T_ACCESS_REMOVED_NONE"]}
T_ACCESS_ADDED = _B["T_ACCESS_ADDED"]  # {p} — остаток периода после прибавки
T_SPENT_UNLIMITED = _B["T_SPENT_UNLIMITED"]
# LOG-50: ответы на промокод (`promo_text`), строка запаса, снятие кода у всех (`Desk.promo_revoke`)
T_PROMO_STOCK = _B["T_PROMO_STOCK"]  # {answers} — «+N ответов vetka» (LOG-51)
T_PROMO_MONTHLY = _B["T_PROMO_MONTHLY"]  # {answers}, {months} — сколько периодов всего, {p} — остаток периода
T_PROMO_GO = _B["T_PROMO_GO"]  # приглашение после ответа
T_PROMO_ALREADY = _B["T_PROMO_ALREADY"]
T_PROMO_OFF = _B["T_PROMO_OFF"]
T_PROMO_EXPIRED = _B["T_PROMO_EXPIRED"]
T_PROMO_USED_UP = _B["T_PROMO_USED_UP"]
T_PROMO_NOT_NEW = _B["T_PROMO_NOT_NEW"]
T_PROMO_UNKNOWN = _B["T_PROMO_UNKNOWN"]
T_PROMO_TRY_LATER = _B["T_PROMO_TRY_LATER"]
T_PROMO_PENDING = _B["T_PROMO_PENDING"]
T_PROMO_STOCK_LINE = _B["T_PROMO_STOCK_LINE"]
T_ACCESS_PROMO_REVOKED = {"left": _B["T_ACCESS_PROMO_REVOKED"], "none": _B["T_ACCESS_PROMO_REVOKED_NONE"]}
PROMO_REFUSALS = {"already": T_PROMO_ALREADY, "revoked": T_PROMO_OFF, "off": T_PROMO_OFF, "expired": T_PROMO_EXPIRED,
                  "used_up": T_PROMO_USED_UP, "not_new": T_PROMO_NOT_NEW, "unknown": T_PROMO_UNKNOWN,
                  "try_later": T_PROMO_TRY_LATER}
PROMO_PAUSE = 0.1  # с между сообщениями «Снять у всех»

# подписи кнопок
B_ACCEPT, B_LATER = _B["B_ACCEPT"], _B["B_LATER"]  # LOG-42: B_ACCEPT — «Мне есть 18 лет, принимаю»
B_UNDER18 = _B["B_UNDER18"]
B_OWN_NAME = _B["B_OWN_NAME"]
B_ERASE, B_KEEP = _B["B_ERASE"], _B["B_KEEP"]
B_ERASE_UNDO = _B["B_ERASE_UNDO"]  # этап 10
B_DRIVE = _B["B_DRIVE"]
B_DRIVE_YES, B_DRIVE_NO = _B["B_DRIVE_YES"], _B["B_DRIVE_NO"]
GENDERS = _B["GENDERS"]

# --- страны и часовые пояса (допущение 19 ТЗ этапа 2: список легко поменять здесь) ----------------------------
RU_ZONES = _B["RU_ZONES"]
WORLD_ZONES = _B["WORLD_ZONES"]
COUNTRIES = {  # код кнопки → (название, пояса страны)
    "ru": (_B["COUNTRIES.1"], RU_ZONES),
    "cy": _B["COUNTRIES.cy"],
    "ge": _B["COUNTRIES.ge"],
    "am": _B["COUNTRIES.am"],
    "kz": _B["COUNTRIES.kz"],
    "rs": _B["COUNTRIES.rs"],
    "de": _B["COUNTRIES.de"],
}
OTHER_COUNTRY = _B["OTHER_COUNTRY"]
# LOG-47: пояс до уточнения — по языку Telegram (`from.language_code`); языка нет в списке — пояс владельца
LANG_ZONES = {"ru": "Europe/Moscow", "be": "Europe/Minsk", "uk": "Europe/Kyiv", "kk": "Asia/Almaty",
              "hy": "Asia/Yerevan", "ka": "Asia/Tbilisi", "sr": "Europe/Belgrade", "de": "Europe/Berlin",
              "el": "Asia/Nicosia"}
LEGACY_STEPS = ("country", "country_text", "gender", "tz", "tz_pick")  # шаги онбординга до LOG-47

# слова-псевдонимы заявок: русские существительные о природе, без «ё», не длиннее 12 букв (callback_data ≤ 64 байт)
WORDS = tuple(behavior.text("access/WORDS.1.md").replace(_B["WORDS.2"], _B["WORDS.3"]).split())


def new_word(taken: set[str]) -> str:
    """Случайное свободное слово (`secrets`); из id не выводится. Свободных нет — слово с двузначным числом."""
    free = [w for w in WORDS if w not in taken]
    if free:
        return secrets.choice(free)
    return f"{secrets.choice(WORDS)}{10 + secrets.randbelow(90)}"


def _payload(text: str) -> tuple[bool, str]:
    parts = text.split(maxsplit=1)
    if not parts or parts[0].split("@", 1)[0].lower() != "/start":
        return False, ""
    return True, parts[1].strip() if len(parts) > 1 else ""


def _split_apply(payload: str) -> list[str] | None:
    """Payload заявки → части через `__` (первая — `apply` или `apply_<место>`); не заявка — None."""
    parts = payload.split("__")
    if parts[0] == "apply" or parts[0].startswith("apply_") or parts[0].startswith(links_mod.PREFIX):
        return parts
    return None


def start_link(text: str) -> str | None:
    """LOG-74: код ссылки генератора из `/start l_<код>` или из части `__l_<код>` — первый, только по форме
    `links.CODE` (есть ли такой — решает `Links.resolve`); нет — None."""
    is_start, payload = _payload(text)
    for part in (_split_apply(payload) or []) if is_start else []:
        if part.startswith(links_mod.PREFIX):
            code = part[len(links_mod.PREFIX):]
            return code if links_mod.CODE.fullmatch(code) else None
    return None


def start_promo(text: str) -> str | None:
    """LOG-50: промокод из `/start p_<код>` или из части `__p_<код>` ссылки заявки — как пришёл, без проверки; нет —
    None."""
    is_start, payload = _payload(text)
    if not is_start:
        return None
    if payload.startswith(promo.LINK_PREFIX):
        return payload[len(promo.LINK_PREFIX):] or None
    for part in (_split_apply(payload) or [])[1:]:
        if part.startswith(promo.LINK_PREFIX):
            return part[len(promo.LINK_PREFIX):] or None
    return None


def parse_start(text: str) -> tuple[bool, str | None]:
    """`/start [payload]` → (это /start, метка источника заявки). Метка: `apply` → `none`, `apply_<место>` → место
    по `PLACE`, иначе `other`; не заявка — None. LOG-44: после места через `__` могут идти канал и код (`start_tags`).
    LOG-50: `p_<код>` — тоже заявка, место `promo`."""
    is_start, payload = _payload(text)
    if not is_start:
        return False, None
    if payload.startswith(promo.LINK_PREFIX):
        return True, "promo"
    parts = _split_apply(payload)
    if parts is None:
        return True, None
    if parts[0] == "apply":
        return True, "none"
    if parts[0].startswith(links_mod.PREFIX):  # LOG-74: прямая ссылка генератора в бота
        return True, "link"
    place = parts[0][len("apply_"):]
    return True, place if PLACE.fullmatch(place) else "other"


def start_tags(text: str) -> dict[str, str]:
    """Канал и код круга из deep link заявки (LOG-44): `/start apply[_<место>][__<канал>][__r_<код>]`. Канал и код —
    `TAG` (`[a-z0-9_]`, до 12 знаков); неверный канал — `other`, неверный код отбрасывается, лишние части и повтор
    отбрасываются. Код — на канал или круг друзей, не на человека. Telegram ограничивает payload 64 знаками."""
    is_start, payload = _payload(text)
    parts = _split_apply(payload) if is_start else None
    out: dict[str, str] = {}
    for part in (parts or [])[1:]:
        if part.startswith(promo.LINK_PREFIX) or part.startswith(links_mod.PREFIX):
            continue  # LOG-50: промокод — ниже, поверх кода круга; LOG-74: код ссылки — `start_link`
        if part.startswith("r_"):
            if "ref" not in out and TAG.fullmatch(part[2:]):
                out["ref"] = part[2:]
        elif "ch" not in out and "ref" not in out:
            out["ch"] = part if TAG.fullmatch(part) else "other"
    code = promo.norm(start_promo(text) or "")
    if code is not None and TAG.fullmatch(code):  # LOG-50: промокод из ссылки — сам себе метка источника
        out["ref"] = code
    return out


def is_forget(upd: dict) -> bool:
    """Апдейт — `/forget` или его кнопки `acc:fg:*` (этап 8; этап 10 — и «Отменить удаление» `acc:fg:undo`): у гостя
    с ящиком `box.Poller` отдаёт их шлюзу, иначе ящик записал бы `/forget` в дневник и ничего не стёр бы."""
    if not isinstance(upd, dict) or not Gate.accept(upd):
        return False
    if "callback_query" in upd:
        return (upd["callback_query"].get("data") or "").startswith("acc:fg:")
    return command((upd["message"].get("text") or "").strip()) == "/forget"


def is_drive_answer(upd: dict) -> bool:
    """Апдейт — кнопка вопроса «это ваш Диск?» (`acc:dr:*`): `box.Poller` отдаёт её шлюзу и у человека с ящиком."""
    return (isinstance(upd, dict) and "callback_query" in upd and Gate.accept(upd)
            and (upd["callback_query"].get("data") or "").startswith("acc:dr:"))


# то, что Telegram сам находит в тексте сообщения: текст при этом виден целиком
_AUTO_MARKS = frozenset(("email", "url", "mention", "hashtag", "cashtag", "bot_command", "phone_number"))


def _drive_buttons(attempt: str) -> dict:
    return buttons([(B_DRIVE_YES, f"acc:dr:y:{attempt}"), (B_DRIVE_NO, f"acc:dr:n:{attempt}")])


def _drive_shown(msg: dict, attempt: str, email: str) -> bool:
    """Сообщение под нажатой кнопкой — ровно наш вопрос: текст с этим адресом без разметки (кроме `_AUTO_MARKS`,
    которые Telegram ставит сам) и обе кнопки со своими подписями."""
    rows = (msg.get("reply_markup") or {}).get("inline_keyboard") or []
    keys = [[(b.get("text"), b.get("callback_data")) for b in row] for row in rows]
    want = [[(b["text"], b["callback_data"]) for b in row] for row in _drive_buttons(attempt)["inline_keyboard"]]
    return (" ".join((msg.get("text") or "").split()) in [" ".join(t.format(email=email).split()) for t in DRIVE_QUESTIONS]
            and all(x.get("type") in _AUTO_MARKS for x in msg.get("entities") or []) and keys == want)


def is_drive_question(text: str | None) -> bool:
    """Текст сообщения — вопрос о Диске: в нём адрес, в дневник цитатой он не попадает (`intake`)."""
    return any((text or "").startswith(t.split("{email}")[0]) for t in DRIVE_QUESTIONS)


def command(text: str) -> str:
    """Первое слово сообщения без `@имя_бота`, в нижнем регистре."""
    parts = text.split(maxsplit=1)
    return parts[0].split("@", 1)[0].lower() if parts else ""


def clean_text(s: str, limit: int) -> str:
    """Свободный ответ гостя (имя, страна): без управляющих символов и угловых скобок, пробелы схлопнуты, обрезка."""
    s = "".join(ch for ch in s if unicodedata.category(ch)[0] != "C" and ch not in "<>")
    return " ".join(s.split())[:limit].strip()


def guess_zone(lang, fallback: str) -> str:
    """LOG-47: угаданный пояс по языку Telegram (`ru`, `ru-RU`); неизвестный язык — `fallback` (пояс владельца)."""
    code = str(lang or "").split("-", 1)[0].lower()
    return LANG_ZONES.get(code, fallback)


def utc_offset(zone: str, ts: float) -> str:
    off = datetime.fromtimestamp(ts, ZoneInfo(zone)).utcoffset()
    minutes = int(off.total_seconds() // 60)
    sign = "+" if minutes >= 0 else "−"
    h, m = divmod(abs(minutes), 60)
    return f"UTC{sign}{h}" + (f":{m:02d}" if m else "")


def zone_choices(p: Profile) -> tuple[tuple[str, str], ...]:
    """Пояса для выбора: несколько у страны (Россия) — её; иначе мировой список."""
    for name, zones in COUNTRIES.values():
        if p.country == name and len(zones) > 1:
            return zones
    return WORLD_ZONES


def default_zone(p: Profile) -> tuple[str, str] | None:
    for name, zones in COUNTRIES.values():
        if p.country == name and len(zones) == 1:
            return zones[0]
    return None


def _sender(obj: dict) -> dict:
    return obj.get("from") or {}


class Gate:
    """Апдейты людей без ящика. Состояние — в `control.db`, переходы условные: двойное нажатие и повтор безопасны."""

    def __init__(self, tg, control: Control, owner_tz: ZoneInfo, metrics=None, clock: Callable[[], float] = time.time,
                 drive=None, menu_url: str | None = None):
        # LOG-26 этап 11: шлюз пишет только через `Addressed` — человеку, чей апдейт, OAuth-колбэк или решение
        # владельца сейчас обрабатывается (`self.tg.to(uid)`), и владельцу. Сырой клиент — ошибка сборки.
        if not isinstance(tg, Addressed):
            raise TypeError("Gate: нужен telegram.Addressed")
        self.tg = tg
        self.control = control
        self.menu_url = menu_url  # этап 6: адрес кнопки меню гостя; None — кнопка не ставится
        self.on_admit: Callable[[int], object] | None = None  # этап 8: `box.Registry.admit` — ящик без рестарта
        self.owner_tz = owner_tz  # даты заявок для владельца (до дня)
        self.metrics = metrics
        self.clock = clock
        self.drive = drive  # gdrive.Connect (этап 3); None или не настроен — Диск не предлагается
        if drive is not None:
            drive.on_result = self.drive_result
            drive.on_ask = self.drive_ask
            if drive.tokens is not None:
                drive.tokens.on_lost = self.drive_lost
        self.promo: promo.Promo | None = None  # LOG-50: промокоды; `Desk` ставит общий, иначе — свой (`_promo`)
        self.links = links_mod.Links(control, None, clock)  # LOG-74: только `resolve` — код ссылки для события заявки
        self._refused: dict[int, float] = {}
        self._later: dict[int, int] = {}  # uid → message_id экрана согласия, где «Подумаю» или «Мне нет 18» обработано
        from .erase import Eraser  # поздний импорт: erase импортирует этот модуль

        self.eraser = Eraser(self)  # этап 10; `main.run` заменяет на стиратель с реестром ящиков и data_dir

    # --- приём ----------------------------------------------------------------------------------
    @staticmethod
    def accept(upd: dict) -> bool:
        """Берём только личный чат человека с ботом: сообщение или нажатие кнопки. Группы, каналы, правки, боты —
        нет (опрос сбросит их молча, как раньше)."""
        if "message" in upd:
            obj = upd["message"]
            chat = obj.get("chat") if isinstance(obj, dict) else None
        elif "callback_query" in upd:
            obj = upd["callback_query"]
            chat = (obj.get("message") or {}).get("chat") if isinstance(obj, dict) else None
        else:
            return False
        if not isinstance(obj, dict) or not isinstance(chat, dict):
            return False
        sender = _sender(obj)
        uid = sender.get("id")
        return (type(uid) is int and not sender.get("is_bot") and chat.get("type") == "private"
                and chat.get("id") == uid)

    async def handle(self, upd: dict) -> None:
        obj = upd.get("callback_query") or upd.get("message") or {}
        with self.tg.to(_sender(obj).get("id")):  # адресат — отправитель апдейта (`accept`: личный чат с ним)
            try:
                if "callback_query" in upd:
                    await self._callback(upd["callback_query"])
                else:
                    await self._message(upd["message"])
            finally:
                await self.flush_notifications()

    def _track(self, uid: int, kind: str, **props) -> None:
        if self.metrics is not None:
            self.metrics.track(uid, kind, **props)

    @staticmethod
    def _event(name: str) -> None:
        log.info("access: %s", name)

    # --- отправка -------------------------------------------------------------------------------
    async def _send(self, uid: int, text: str, markup: dict | None = None) -> None:
        await self.tg.send_message(uid, text, reply_markup=markup)

    async def _try_send(self, uid: int, text: str, markup: dict | None = None) -> bool:
        try:
            await self._send(uid, text, markup)
            return True
        except TelegramError as e:
            log.warning("access: send: %s", error_note(e))
            return False

    def _date(self, ts: float) -> str:
        return datetime.fromtimestamp(ts, self.owner_tz).strftime("%d.%m")

    async def flush_notifications(self) -> None:
        """Уведомления админу №1 о заявках, которые ещё не дошли (одна попытка на апдейт шлюза)."""
        owner = self.control.owner_uid()
        if owner is None:
            return
        for app in self.control.unnotified():
            markup = buttons([(texts.APPLICATION_APPROVE_BUTTON, f"apl:a:{app.word}"),
                              (texts.APPLICATION_DECLINE_BUTTON, f"apl:d:{app.word}")])
            try:
                await self.tg.send_message(owner, texts.APPLICATION_NEW.format(word=app.word,
                                                                               date=self._date(app.created_at)),
                                           reply_markup=markup)
            except TelegramError as e:
                log.error("access: notify: %s", type(e).__name__)
                return
            self.control.mark_notified(app.uid)

    # --- Google Диск (этап 3) ----------------------------------------------------------------------
    def _drive_pending(self, uid: int) -> bool:
        """Диск можно и нужно предложить: подключение настроено, гость прошёл онбординг, Диск не подключён."""
        return (self.drive is not None and self.drive.configured and self.control.guest_ready(uid)
                and not self.drive.connected(uid))

    async def offer_drive(self, uid: int, via: str, text: str = T_DRIVE) -> bool:
        """Текст и URL-кнопка «Подключить Google Диск» с новым одноразовым state. → отправлено ли. Пока vetka ждёт
        ответа, ваш ли это Диск, новой ссылки нет: дело за ответом."""
        if not self._drive_pending(uid) or self.drive.awaiting(uid):
            return False
        url = self.drive.issue(uid, via)
        try:
            await self._send(uid, text, {"inline_keyboard": [[{"text": B_DRIVE, "url": url}]]})
        except TelegramError:  # кнопки в чате нет — и ссылка не считается действующей
            self.drive.recall(url)
            raise
        return True

    async def drive_result(self, uid: int, outcome: str) -> bool:
        """Итог подключения (`gdrive.Connect`): `ok` → `T_DRIVE_OK`; остальное (`denied`, `not_mine` …) → честный текст
        и новая кнопка. Человек стёрся или Диск уже подключён — молча. LOG-40: у админа те же тексты, что у всех.
        Адресат — `uid` из подписанного state (проверен в `gdrive.Connect` до вызова). → False, если не ушло."""
        with self.tg.to(uid):
            return await self._drive_result(uid, outcome)

    async def _drive_result(self, uid: int, outcome: str) -> bool:
        if outcome == "ok":
            if self.control.guest_ready(uid):  # стоп снят — сразу «можно начинать», иначе обещание написать позже
                return await self._try_send(uid, T_DRIVE_OK if self.control.stopped() else T_GO)
            return True
        text = {"denied": T_DRIVE_DENIED, "expired": T_DRIVE_EXPIRED, "email": T_DRIVE_NO_EMAIL,
                "not_mine": T_DRIVE_NOT_MINE, "unanswered": T_DRIVE_UNANSWERED}.get(outcome, T_DRIVE_FAILED)
        try:
            await self.offer_drive(uid, "retry", text)
            return True
        except TelegramError as e:
            log.warning("access: send: %s", error_note(e))
            return False

    async def drive_ask(self, uid: int, attempt: str, email: str, again: bool) -> bool:
        """Вопрос «это ваш Диск?» (`again` — напоминание) с кнопками этой попытки. → ушло ли. Адресат — `uid` из
        подписанного state, как у `drive_result`."""
        markup = _drive_buttons(attempt)
        with self.tg.to(uid):
            return await self._try_send(uid, (T_DRIVE_ASK_AGAIN if again else T_DRIVE_ASK).format(email=email), markup)

    async def _drive_answer(self, uid: int, cq: dict, arg: str) -> None:
        """Кнопки вопроса. «Да» подключает ровно тот Диск, чей адрес человек видит в сообщении, и только под теми же
        подписями кнопок; вопрос уже закрыт или сообщение выглядит иначе — ничего не происходит."""
        kind, _, attempt = arg.partition(":")
        if self.drive is None or not self.drive.configured or kind not in ("y", "n"):
            await self._answer(cq, T_DRIVE_STALE)
            return
        email = self.drive.asked_address(uid, attempt)
        if kind == "y" and email is not None and not _drive_shown(cq.get("message") or {}, attempt, email):
            log.warning("access: drive question differs")
            await self._answer(cq, T_DRIVE_STALE)
            return
        if not self.drive.answer(uid, attempt, kind == "y"):
            await self._answer(cq, T_DRIVE_STALE)
            return
        await self._answer(cq)
        await self._mark(uid, cq, B_DRIVE_YES if kind == "y" else B_DRIVE_NO)

    async def go(self, uid: int) -> bool:
        """«Можно начинать» (`T_GO`) готовому гостю при снятии общего стопа — обещание из `T_DONE`, `T_DRIVE_OK` и
        `T_STOPPED`. Без Диска молчит: `T_GO` придёт после подключения. → отправлено ли."""
        if self.control.stopped() or not self.control.guest_ready(uid):
            return False
        if self.drive is not None and self.drive.configured and not self.drive.connected(uid):
            return False
        with self.tg.to(uid):
            return await self._try_send(uid, T_GO)

    async def drive_lost(self, uid: int) -> None:
        """Доступ к Диску отозван или истёк (`gdrive.Tokens.lose`, один раз на переход): просьба переподключить.
        Адресат — владелец токена из таблицы токенов Диска."""
        with self.tg.to(uid):
            await self._drive_lost(uid)

    async def _drive_lost(self, uid: int) -> None:
        try:
            await self.offer_drive(uid, "lost", T_DRIVE_LOST)
        except TelegramError as e:
            log.warning("access: send: %s", error_note(e))

    # --- экраны ---------------------------------------------------------------------------------
    def _consent_markup(self) -> dict:
        """LOG-42: согласие даётся только кнопкой с подтверждением возраста (`acc:ok18`); у старой `acc:ok` (экраны
        до LOG-42) подтверждения возраста нет — она снова показывает этот экран."""
        return buttons([(B_ACCEPT, "acc:ok18")], [(B_UNDER18, "acc:u18"), (B_LATER, "acc:later")])

    async def show_consent(self, uid: int) -> None:
        await self.tg.send_message(uid, T_CONSENT, reply_markup=self._consent_markup(), parse_mode="HTML")
        self._track(uid, "consent_shown")

    async def welcome(self, uid: int) -> None:
        """Приветствие и экран согласия (после привязки ника или одобрения заявки). `TelegramError` — наружу."""
        p = self.control.profile(uid)
        via = p.via if p is not None else "apply"
        self._track(uid, "start", via=via)
        await self._send(uid, T_WELCOME.format(approved=T_WELCOME_APPROVED if via == "apply" else ""))
        await self.show_consent(uid)

    async def _ask(self, uid: int, p: Profile, sender: dict | None = None) -> None:
        """Вопрос текущего шага онбординга (или экран согласия). LOG-47: старые шаги (`LEGACY_STEPS`) не
        спрашиваются — человек продолжает по новому пути (`_legacy`)."""
        sender = sender or {}
        step = p.step
        if step == "consent":
            await self.show_consent(uid)
        elif step == "name":
            name = clean_text(sender.get("first_name") or "", NAME_MAX)
            row = ([(name, "acc:n:tg")] if name else []) + [(B_OWN_NAME, "acc:n:own")]
            await self._send(uid, T_NAME, buttons(row))
        elif step == "name_text":
            await self._send(uid, T_NAME_TEXT)
        elif step in LEGACY_STEPS:
            await self._legacy(uid, p, sender)
        elif step == "done":
            await self._send(uid, T_STOPPED)

    async def _legacy(self, uid: int, p: Profile, sender: dict) -> None:
        """LOG-47: человек начал онбординг до LOG-47 и стоит на шаге страны, рода или пояса — эти вопросы больше не
        задаются. Имени ещё нет (страна) — шаг имени; имя есть — онбординг завершается (пояс — прежний выбор или
        угаданный). Переход условный: гонка двух апдейтов оставит один."""
        if not p.name:
            if self.control.advance(uid, p.step, "name"):
                await self._ask(uid, self.control.profile(uid), sender)
            return
        await self._finish(uid, p.step, sender)

    async def _finish(self, uid: int, expect: str, sender: dict, cq: dict | None = None, label: str = "",
                      step: str | None = None, **fields) -> bool:
        """Шаг `expect` → `done` (LOG-47: после имени). Пояса в профиле нет — угаданный по языку Telegram с отметкой
        `tz_guess` (vetka уточнит его позже). Дальше, как прежде: ящик, кнопка меню, Диск или «можно начинать»."""
        p = self.control.profile(uid)
        guessed = "tz" not in fields and not (p is not None and p.tz)
        if guessed:
            zone = guess_zone(sender.get("language_code"), str(self.owner_tz))  # str(ZoneInfo) — имя пояса
            fields.update(tz=zone)
        if not self.control.advance(uid, expect, "done", **fields):
            return False
        if guessed:
            self.control.tz_guess_mark(uid)
        self._admit(uid)  # этап 8: ящик гостя на ходу, до кнопки меню (при общем стопе — ни того, ни другого)
        await self._set_menu(uid)  # этап 6: допуск — кнопка меню сразу, до сообщений ниже
        if step is not None:
            self._track(uid, "onboarding_step", step=step)
        self._track(uid, "onboarding_done")
        self._event("onboarded")
        if cq is not None:
            await self._answer(cq)
            if label:
                await self._mark(uid, cq, label)
        if self.control.stopped():
            await self._send(uid, T_DONE)
            await self.offer_drive(uid, "onboarding")  # этап 3: следующий шаг — Google Диск
        elif not await self.offer_drive(uid, "onboarding") and not self._drive_pending(uid):  # стоп снят, Диск есть
            await self._send(uid, T_GO)
        await self._pending_promo(uid)
        return True

    async def _pending_promo(self, uid: int) -> None:
        """LOG-50: человека допустили — код, ждавший допуска, применяется, человеку — обычный ответ на код."""
        res = self._promo().take_pending(uid)
        if res is not None:
            await self._try_send(uid, promo_text(res, self._promo().limits, uid))

    # --- сообщения ------------------------------------------------------------------------------
    async def _message(self, m: dict) -> None:
        sender = _sender(m)
        uid = sender["id"]
        text = (m.get("text") or "").strip()
        if command(text) == "/sos":  # этап 4: контакты помощи — всем и при общем стопе, без модели
            await self._sos(uid)
            return
        due = self.control.erase_due(uid)
        if due is not None:  # этап 10: ждёт стирания — сообщение не отменяет, ответ с датой и кнопкой отмены
            await self._erase_pending(uid, due)
            return
        if command(text) == "/forget":
            await self._send(uid, T_FORGET_ASK, buttons([(B_ERASE, "acc:fg:yes"), (B_KEEP, "acc:fg:no")]))
            return
        is_start, src = parse_start(text)
        code = start_promo(text) if is_start else None
        held = False
        if code is not None:  # LOG-50: допущенный (общий стоп) — код сразу; остальные — код ждёт допуска
            if self.control.guest_ready(uid):
                res = self._promo().apply(uid, code, "link")
                await self._send(uid, promo_text(res, self._promo().limits, uid))
                return
            held = self._promo().hold(uid, code) is not None
        await self._route(uid, sender, m, text, is_start, src)
        if held:
            await self._try_send(uid, T_PROMO_PENDING)

    def _promo(self) -> promo.Promo:
        if self.promo is None:
            from .limits import Limits  # limits импортирует этот модуль

            self.promo = promo.Promo(self.control, Limits(self.control, self.clock), self.metrics, self.clock)
        return self.promo

    async def _route(self, uid: int, sender: dict, m: dict, text: str, is_start: bool, src: str | None) -> None:
        p = self.control.profile(uid)
        if p is not None:  # известный гость: продолжает с текущего шага, apply не важен
            await self._known(uid, p, m, text, is_start)
            return
        if is_start:
            await self._start(uid, sender, src, self._tags(text, src, m) if src is not None else {})
            return
        app = self.control.application(uid)
        if app is not None:
            await self._status(uid, app)
            return
        last = self._refused.get(uid)
        if last is not None and self.clock() - last < REFUSE_EVERY:
            return
        self._refusing(uid)
        self._event("refuse")
        await self._send(uid, stranger_text())

    def _tags(self, text: str, src: str, m: dict) -> dict[str, str]:
        """Метки источника заявки (LOG-44) и код ссылки генератора (LOG-74): бот — по номеру сообщения (`bots.bot_of`),
        место кнопки — `src` заявки с сайта."""
        tags = start_tags(text)
        button = None if src in ("none", "promo", "link", "other") else src
        tags["link"] = self.links.resolve(start_link(text), bots.bot_of(m.get("message_id")), button)
        return tags

    async def _sos(self, uid: int) -> None:
        """`/sos`: контакты помощи по стране из профиля; профиля нет — экстренный номер и findahelpline.com."""
        from . import helplines
        from .persona import Persona

        self._track(uid, "sos_open", via="gate")
        await self._send(uid, helplines.sos_text(Persona.from_profile(self.control.profile(uid))))

    def _refusing(self, uid: int) -> None:
        """Запомнить время отказа (ограничитель «раз в час» для не-/start); переполнение — очистка."""
        if len(self._refused) >= REFUSE_MAX:
            self._refused.clear()
        self._refused[uid] = self.clock()

    async def _start(self, uid: int, sender: dict, src: str | None, tags: dict | None = None) -> None:
        tags = tags or {}
        nick = norm_nick(sender.get("username"))
        if nick is not None and self.control.allow_bind(nick, uid):
            self.control.close_application(uid)
            self.control.admit_guest(uid, "nick")
            self._event("bind")
            self._track(uid, "invited")
            await self.welcome(uid)
            return
        if src is not None:
            created, app = self.control.apply(uid, new_word)
            if app is None:
                self._event("apply_limit")
                self._track(uid, "start_apply", src=src, outcome="limit", **tags)
                await self._send(uid, T_LIMIT)
                return
            if created:
                self._event("apply")
                self._track(uid, "start_apply", src=src, outcome="new", **tags)
                await self._send(uid, T_APPLIED)
                return
            self._track(uid, "start_apply", src=src, outcome="declined" if app.status == "declined" else "repeat",
                    **tags)
            await self._status(uid, app)
            return
        app = self.control.application(uid)
        if app is not None:
            await self._status(uid, app)
            return
        self._event("refuse")
        self._track(uid, "start_stranger")
        self._refusing(uid)
        await self._send(uid, stranger_text())

    async def _status(self, uid: int, app: Application) -> None:
        if app.status == "pending":
            await self._send(uid, T_PENDING)
        elif app.status == "declined":
            await self._send(uid, T_DECLINED)
        else:  # одобрена, а профиля нет (сбой между решением и профилем) — допустить сейчас
            self.control.admit_guest(uid, "apply")
            await self.welcome(uid)

    async def _known(self, uid: int, p: Profile, m: dict, text: str, is_start: bool) -> None:
        if p.step == "done":
            if self.control.reconsent(uid):  # новая редакция согласия
                await self.show_consent(uid)
                return
            # общий стоп: ящика нет, ничего не сохраняется; Диск не подключён — предложить (этап 3)
            if not await self.offer_drive(uid, "message", T_STOPPED + "\n\n" + T_DRIVE):
                await self._send(uid, T_STOPPED)
            return
        if p.step == "consent" and not is_start:
            await self._send(uid, T_NEED_CONSENT)
            await self.show_consent(uid)
            return
        if text and not is_start and not text.startswith("/") and p.step in ("country_text", "name_text"):
            await self._typed(uid, p, text, _sender(m))
            return
        await self._ask(uid, p, _sender(m))

    async def _typed(self, uid: int, p: Profile, text: str, sender: dict) -> None:
        if p.step == "country_text":  # LOG-47: человек на старом шаге прислал страну — сохраняем и идём дальше
            country = clean_text(text, COUNTRY_MAX)
            if country and self.control.advance(uid, "country_text", "name", country=country):
                self._track(uid, "onboarding_step", step="country")
                await self._ask(uid, self.control.profile(uid), sender)
            elif not country:
                await self._ask(uid, p, sender)
            return
        name = clean_text(text, NAME_MAX)
        if not name:
            await self._ask(uid, p, sender)
            return
        await self._finish(uid, "name_text", sender, step="name", name=name)

    # --- кнопки ---------------------------------------------------------------------------------
    async def _answer(self, cq: dict, text: str = "") -> None:
        try:
            await self.tg.answer_callback(cq["id"], text)
        except TelegramError as e:
            log.warning("access: answer: %s", type(e).__name__)

    async def _mark(self, uid: int, cq: dict, label: str, html: str | None = None) -> None:
        """Убрать кнопки у нажатого сообщения и дописать выбор, как `Bot._callback`. `html` — исходный HTML экрана
        (согласие): Telegram отдаёт текст без ссылок, поэтому экран собирается заново из него, ссылка остаётся."""
        msg = cq.get("message") or {}
        if not msg.get("message_id"):
            return
        try:
            if html is not None:
                await self.tg.edit_message_text(uid, msg["message_id"], html + f"\n\n→ {escape(label)}",
                                                parse_mode="HTML")
                return
            await self.tg.edit_message_text(uid, msg["message_id"], (msg.get("text") or "") + f"\n\n→ {label}")
        except TelegramError:
            pass

    async def _callback(self, cq: dict) -> None:
        sender = _sender(cq)
        uid = sender["id"]
        prefix, _, rest = (cq.get("data") or "").partition(":")
        if prefix != "acc":  # чужие кнопки (apl:, here:, src: …) шлюз не исполняет
            await self._answer(cq)
            return
        if rest.startswith("fg:"):
            await self._forget(uid, cq, rest[3:])
            return
        due = self.control.erase_due(uid)
        if due is not None:  # этап 10: кнопки онбординга в ожидании стирания не исполняются
            await self._answer(cq)
            await self._erase_pending(uid, due)
            return
        p = self.control.profile(uid)
        if p is None:
            await self._answer(cq)
            return
        if rest.startswith("dr:"):
            await self._drive_answer(uid, cq, rest[3:])
            return
        kind, _, arg = rest.partition(":")
        handler = {"ok18": self._consent_ok, "ok": self._consent_stale, "u18": self._consent_under18,
                   "later": self._consent_later, "c": self._country, "n": self._name, "g": self._gender,
                   "z": self._zone}.get(kind)
        if handler is None:
            await self._answer(cq)
            return
        if p.step == "done" or not await handler(uid, p, cq, arg, sender):
            await self._answer(cq, T_ALREADY)

    async def _consent_ok(self, uid, p, cq, arg, sender) -> bool:
        """«Мне есть 18 лет, принимаю» (LOG-42): возраст подтверждён самой кнопкой, согласие — вместе с отметкой."""
        if not self.control.accept_consent(uid, adult=True):
            return False
        self._event("consent")
        self._track(uid, "consent_ok")
        await self._answer(cq)
        await self._mark(uid, cq, B_ACCEPT, html=T_CONSENT)
        p = self.control.profile(uid)
        if p is not None and p.name:  # новая редакция согласия у прошедшего онбординг: имя уже есть — сразу дальше
            await self._finish(uid, "name", sender)
        else:
            await self._ask(uid, p, sender)
        return True

    async def _consent_stale(self, uid, p, cq, arg, sender) -> bool:
        """Старая кнопка «Принимаю» (`acc:ok`, экран до LOG-42) без подтверждения возраста: согласие не записывается,
        экран согласия приходит заново — с кнопкой «Мне есть 18 лет, принимаю»."""
        if p.step != "consent":
            return False
        await self._answer(cq)
        await self.show_consent(uid)
        return True

    def _first_press(self, uid: int, p: Profile, cq: dict) -> bool:
        """«Подумаю» и «Мне нет 18» шаг не меняют, поэтому повтор (второе нажатие до снятия кнопок) отсекается по
        message_id экрана согласия: один ответ и одно событие. Новый экран после /start — новое сообщение."""
        if p.step != "consent":
            return False
        mid = (cq.get("message") or {}).get("message_id")
        if mid is not None and self._later.get(uid) == mid:
            return False
        if mid is not None:
            if len(self._later) >= REFUSE_MAX:
                self._later.clear()
            self._later[uid] = mid
        return True

    async def _consent_under18(self, uid, p, cq, arg, sender) -> bool:
        """«Мне нет 18» (LOG-42): согласие не принимается, шаг остаётся `consent` — записи не принимаются, ящика нет.
        Что уже хранится о человеке, стирает `/forget` (о нём говорит `T_UNDER18`)."""
        if not self._first_press(uid, p, cq):
            return False
        await self._answer(cq)
        await self._mark(uid, cq, B_UNDER18, html=T_CONSENT)
        await self._send(uid, T_UNDER18)
        return True

    async def _consent_later(self, uid, p, cq, arg, sender) -> bool:
        if not self._first_press(uid, p, cq):
            return False
        self._track(uid, "consent_later")
        await self._answer(cq)
        await self._mark(uid, cq, B_LATER, html=T_CONSENT)
        await self._send(uid, T_LATER)
        return True

    async def _country(self, uid, p, cq, arg, sender) -> bool:
        """Кнопка страны под экраном до LOG-47: выбор сохраняется, дальше — новый путь (имя или `done`). «Другая» —
        страну спросит vetka позже, в ящике."""
        if p.step != "country":
            return False
        entry = COUNTRIES.get(arg)
        if entry is None and arg != "other":
            return False
        fields = {"country": entry[0]} if entry is not None else {}
        nxt = "done" if p.name else "name"
        await self._answer(cq)
        await self._mark(uid, cq, entry[0] if entry is not None else OTHER_COUNTRY)
        if nxt == "done":
            return await self._finish(uid, "country", sender, **fields) or True
        if not self.control.advance(uid, "country", "name", **fields):
            return True
        self._track(uid, "onboarding_step", step="country")
        await self._ask(uid, self.control.profile(uid), sender)
        return True

    async def _name(self, uid, p, cq, arg, sender) -> bool:
        name = clean_text(sender.get("first_name") or "", NAME_MAX) if arg == "tg" else ""
        if arg == "tg" and name:  # имя берётся из профиля Telegram в момент нажатия, не из callback_data
            return await self._finish(uid, "name", sender, cq, name, step="name", name=name)
        elif arg in ("tg", "own"):
            if not self.control.advance(uid, "name", "name_text"):
                return False
            label = B_OWN_NAME
        else:
            return False
        await self._answer(cq)
        await self._mark(uid, cq, label)
        await self._ask(uid, self.control.profile(uid), sender)
        return True

    async def _gender(self, uid, p, cq, arg, sender) -> bool:
        """Кнопка рода под экраном до LOG-47: выбор сохраняется, онбординг завершается (пояс угадывается)."""
        if arg not in GENDERS or p.step != "gender":
            return False
        return await self._finish(uid, "gender", sender, cq, GENDERS[arg], gender=arg)

    async def _zone(self, uid, p, cq, arg, sender) -> bool:
        """Кнопки пояса под экраном до LOG-47: «Да» и город — выбор сохраняется (пояс подтверждён человеком),
        «Выбрать другой» — пояс угадывается, его vetka уточнит позже. Онбординг завершается."""
        if p.step not in ("tz", "tz_pick"):
            return False
        if arg == "ok":
            zone = default_zone(p)
        elif arg == "pick":
            zone = None
        else:
            choices = zone_choices(p)
            zone = choices[int(arg)] if arg.isdigit() and int(arg) < len(choices) else None
            if zone is None:
                return False
        fields = {"tz": zone[0]} if zone is not None else {}
        return await self._finish(uid, p.step, sender, cq, zone[1] if zone is not None else "", **fields)

    def _admit(self, uid: int) -> None:
        """Ящик допущенного гостя без рестарта (этап 8). Сбой сборки — в журнал только тип: онбординг продолжается,
        следующий старт процесса или снятие стопа повторят попытку (`Registry.admit_ready`)."""
        if self.on_admit is None:
            return
        try:
            self.on_admit(uid)
        except Exception as e:
            log.error("access: admit: %s", type(e).__name__)

    async def _set_menu(self, uid: int) -> None:
        """Кнопка меню мини-приложения допущенному гостю (этап 6). При общем стопе и (этап 10, отмена удаления) у
        неготового гостя — нет; сбой — только в журнал."""
        if self.menu_url is None or self.control.stopped() or not self.control.guest_ready(uid):
            return
        try:
            await self.tg.set_chat_menu_button(uid, texts.MENU_BUTTON, self.menu_url)
        except Exception as e:
            log.warning("menu guest: %s", type(e).__name__)

    def _undo_markup(self) -> dict:
        return buttons([(B_ERASE_UNDO, "acc:fg:undo")])

    async def _erase_pending(self, uid: int, due: float) -> None:
        """Этап 10: человек ждёт стирания — дата и кнопка «Отменить удаление»."""
        await self._send(uid, T_ERASE_PENDING.format(date=self.eraser.date(uid, due)), self._undo_markup())

    async def _forget(self, uid: int, cq: dict, arg: str) -> None:
        """Кнопки `/forget` (этап 10): «Удалить» ставит просьбу через `erase.Eraser`, «Оставить» — ничего (если
        стирание уже назначено — экран ожидания с кнопкой отмены, а не «ничего не стираю»), «Отменить удаление»
        снимает просьбу до срока."""
        if arg == "no":
            await self._answer(cq)
            due = self.control.erase_due(uid)
            if due is not None:  # «Оставить» под старым вопросом не отменяет назначенное стирание — только явная отмена
                await self._erase_pending(uid, due)
                return
            await self._mark(uid, cq, B_KEEP)
            await self._send(uid, T_FORGET_KEPT)
            return
        if arg == "undo":
            if await self.eraser.cancel(uid):
                self._event("forget_cancel")
                await self._answer(cq)
                await self._mark(uid, cq, B_ERASE_UNDO)
                await self._send(uid, T_ERASE_CANCELLED)
            else:
                await self._answer(cq, T_ERASE_TOO_LATE if self.eraser.busy(uid) else T_ALREADY)
            return
        if arg != "yes":
            await self._answer(cq)
            return
        outcome, due, unsent = await self.eraser.request(uid)
        if outcome == "already":
            await self._answer(cq, T_ALREADY)
            return
        await self._answer(cq)
        await self._mark(uid, cq, B_ERASE)
        if outcome == "nothing":
            self._refused.pop(uid, None)
            self._later.pop(uid, None)
            await self._send(uid, T_NOTHING_KEPT)
            return
        self._event("forget")
        await self._send(uid, T_ERASE_SCHEDULED.format(
            date=self.eraser.date(uid, due), unsent=T_ERASE_UNSENT.format(n=unsent) if unsent else ""),
            self._undo_markup())


def plural(n: int, forms) -> str:
    """«1 день», «3 дня», «12 дней»: число и форма слова из `forms` (одна, несколько, много)."""
    one, few, many = forms
    if n % 10 == 1 and n % 100 != 11:
        word = one
    elif 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        word = few
    else:
        word = many
    return f"{n} {word}"


def days_text(n: int) -> str:
    return plural(n, DAYS_FORMS)


def answers_text(n: int) -> str:
    return plural(n, ANSWERS_FORMS)


def promo_text(res: promo.Result, limits, uid: int, go: bool = True) -> str:
    """LOG-50: ответ человеку на промокод — «+N ответов vetka» (LOG-51) и остаток периода в процентах, без $; отказ —
    почему. `go=False` (LOG-52) — без приглашения «рассказывайте»: следом идёт общий ответ на накопленное."""
    if not res.ok:
        return PROMO_REFUSALS.get(res.status, T_PROMO_UNKNOWN)
    n = answers_text(int(res.code["convs"]))
    if res.status == promo.STOCK:
        out = T_PROMO_STOCK.format(answers=n)
    else:
        out = T_PROMO_MONTHLY.format(answers=n, months=max(1, int(res.code["months"])), p=limits.left_percent(uid),
                                     **limits.renew_texts(uid))
    return out + (T_PROMO_GO if go else "")


def promo_hook(codes: promo.Promo, uid: int,
               on_ok: Callable[[], bool] | None = None) -> Callable[[str], Awaitable[str | None]]:
    """LOG-50: `bot.Bot.on_promo` ящика — `/start p_<код>` (ссылка) или сообщение из одного слова, совпавшего с
    существующим кодом. → текст ответа; не код — None, и сообщение идёт дальше обычным путём (слово, не совпавшее с
    кодом, — запись, без подсказки «код неверный»). `on_ok` (LOG-52, `limits.GuestLimit.back_soon`) — код сработал:
    True — следом придёт общий ответ на накопленное, подтверждение без «рассказывайте»."""
    def answer(res: promo.Result) -> str:
        back = res.ok and on_ok is not None and on_ok()
        return promo_text(res, codes.limits, uid, go=not back)

    async def hook(text: str) -> str | None:
        code = start_promo(text)
        if code is not None:
            return answer(codes.apply(uid, code, "link"))
        if text.startswith("/") or len(text.split()) != 1:
            return None
        row = codes.find(text)
        if row is None:
            return None
        return answer(codes.apply_row(uid, row, "chat"))
    return hook


def added_text(p: int) -> str:
    """LOG-45: «Ответов на этот период стало больше: осталось p%» — остаток личного периода после прибавки
    (`limits.Limits.left_percent`); $ и число ответов человеку не показываем (решения владельца 14.12)."""
    return T_ACCESS_ADDED.format(p=p)


class Desk:
    """Сторона админа: команды и кнопки `apl:`, `ext:`. Ответ — текст админу (на «ты»), в нём только слово."""

    COMMANDS = ("/invite", "/uninvite", "/approve", "/decline", "/applications", "/extend")

    def __init__(self, gate: Gate, limits=None):
        from .limits import Limits  # поздний импорт: limits импортирует этот модуль

        self.gate = gate
        self.control = gate.control
        self.limits = limits or Limits(gate.control)  # этап 4: продление лимита гостя
        # LOG-50: промокоды — один объект у шлюза, ящиков (`box.build_box`) и админки
        self.promo = gate.promo or promo.Promo(gate.control, self.limits, gate.metrics, gate.clock)
        gate.promo = self.promo
        self.pause = PROMO_PAUSE

    def commands(self) -> dict[str, Callable[[str], Awaitable[str]]]:
        return {"/invite": self.invite, "/uninvite": self.uninvite, "/approve": self.approve,
                "/decline": self.decline, "/applications": self.list, "/extend": self.extend}

    # --- этап 4: продление лимита гостя --------------------------------------------------------------
    async def extend(self, rest: str, asked: bool = False) -> str:
        """`/extend <слово или ник>`: снять «лимит закончился» и дать ещё норму ответов (и скрытого $-потолка) до конца
        личного периода; гостю — «можно продолжать» или, если записи накопились, общий ответ на них (LOG-52). Админу —
        только слово (ник он ввёл сам), ответы периода и сколько потрачено
        (LOG-45: веб-админка продлевает своим путём — `add`). Набранная команда продлевает
        на каждый вызов; `asked` (кнопка) — только открытую просьбу, повтор называет фактический итог."""
        arg = rest.split()[0] if rest.split() else ""
        if not arg:
            return texts.EXTEND_USAGE
        uid, via = self.resolve(arg)
        if uid is None:  # LOG-40: админ-гость продлевается, как любой гость
            return texts.EXTEND_MISSING.format(word=norm_word(arg))
        due = self.control.erase_due(uid)
        if due is not None:  # этап 10: человек попросил удалить данные — ничего не меняем и ему не пишем
            return texts.ERASE_WAITING.format(word=norm_word(arg), date=self.gate.eraser.date(uid, due))
        extended = self.limits.extend(uid, asked)
        word = self.control.limit_word(uid, new_word)
        if not extended:  # повторное нажатие «Продлить»: просьба уже закрыта, второй раз не продлеваем
            return texts.EXTEND_ALREADY.format(word=word, allowance=self.limits.month_answers(uid),
                                               spent=self.limits.answers_spent(uid))
        self.gate._event("extend")
        self.gate._track(uid, "limit_extended", via=via)
        # LOG-52 (ответ 3А): записи накопились, пока лимит был закончен, — общий ответ на них вместо «можно продолжать»
        sent = await self.limits.back_early(uid)
        if not sent:
            with self.gate.tg.to(uid):  # адресат — гость из control.db по слову или нику, команду дал владелец
                sent = await self.gate._try_send(uid, T_LIMIT_EXTENDED)
        return (texts.EXTENDED if sent else texts.EXTENDED_NOT_SENT).format(
            word=word, allowance=self.limits.month_answers(uid), spent=self.limits.answers_spent(uid))

    def resolve(self, arg: str) -> tuple[int | None, str]:
        """Слово (заявки или просьбы продлить) или ник (`@ник`, ссылка t.me, ник без @) → (uid или None, `word` |
        `nick`)."""
        nick = norm_nick(arg) if arg.startswith("@") or "t.me/" in arg else None
        uid, via = (self.control.uid_by_nick(nick), "nick") if nick else (self.control.uid_by_word(arg), "word")
        if uid is None and nick is None and norm_nick(arg):  # ник без @
            uid, via = self.control.uid_by_nick(norm_nick(arg)), "nick"
        return uid, via

    def word(self, uid: int) -> str:
        """Слово человека для админов: слово заявки, иначе своё слово (создаётся один раз, LOG-45)."""
        if self.control.application(uid) is None:
            self.limits.row(uid)  # своё слово живёт в строке лимита
        return self.control.limit_word(uid, new_word)

    # --- LOG-45: доступ, расширенный админом в веб-админке ---------------------------------------------------
    async def _notice(self, uid: int, action: str, text: str, markup: dict | None = None) -> bool:
        """Сообщение человеку о доступе через `Addressed.to`; результат — в `control.access_notice` (неудача видна
        в «Людях»). Доступ выдан в любом случае."""
        with self.gate.tg.to(uid):  # адресат — допущенный человек из control.db, действие дал админ
            sent = await self.gate._try_send(uid, text, markup)
        self.control.access_notice_set(uid, action, sent)
        return sent

    async def add(self, uid: int, answers: int, by: int) -> dict:
        """«Добавить ответов»: +`answers` к ответам периода, отметки сняты, человеку — «стало больше: осталось p%»
        (`added_text`) или, если записи накопились, общий ответ на них (LOG-52). → ответов периода до и после, ушло ли
        сообщение."""
        before, after = self.limits.grant(uid, answers, by)
        self.gate._event("access_add")
        self.gate._track(uid, "access_extended")
        sent = await self._back(uid, "extend") or await self._notice(uid, "extend",
                                                                     added_text(self.limits.left_percent(uid)))
        return {"before": before, "after": after, "sent": sent}

    async def _back(self, uid: int, action: str) -> bool:
        """LOG-52 (ответ 3А): ответы вернулись раньше срока, а записи накопились — общий ответ на них вместо
        прежнего сообщения о доступе. → ушёл ли он (результат — в `access_notice`, как у `_notice`)."""
        if not await self.limits.back_early(uid):
            return False
        self.control.access_notice_set(uid, action, True)
        return True

    async def unlimited(self, uid: int, on: bool, by: int) -> dict:
        """«Безлимит» вкл/выкл. Флаг уже такой — ничего не меняется и человеку не пишется. → изменился ли флаг,
        ушло ли сообщение."""
        if not self.limits.set_unlimited(uid, on, by):
            return {"changed": False, "sent": False}
        kind = "access_unlimited_on" if on else "access_unlimited_off"
        self.gate._event(kind)
        self.gate._track(uid, kind)
        if on and await self._back(uid, kind.removeprefix("access_")):
            return {"changed": True, "sent": True}
        if on:
            text, markup = T_ACCESS_UNLIMITED, None
        else:
            text, markup = self._left_text(uid, T_ACCESS_LIMITED)
        sent = await self._notice(uid, kind.removeprefix("access_"), text, markup)
        return {"changed": True, "sent": sent}

    async def remove_extra(self, uid: int, by: int) -> dict | None:
        """«Убрать добавленные ответы»: прибавка этого периода → 0, человеку — сколько процентов ответов осталось
        (`T_ACCESS_REMOVED_*`). Прибавки нет — None, ничего не меняется и не пишется. Включён безлимит — только
        обнуление: для человека ничего не меняется, поэтому ни блока, ни сообщения, ни строки `access_notice`."""
        res = self.limits.remove_extra(uid, by)
        if res is None:
            return None
        self.gate._event("access_extra_removed")
        self.gate._track(uid, "access_extra_removed")
        if self.limits.unlimited(uid):
            return {"before": res[0], "after": res[1], "sent": False, "unlimited": True}
        text, markup = self._left_text(uid, T_ACCESS_REMOVED)
        sent = await self._notice(uid, "extra_removed", text, markup)
        return {"before": res[0], "after": res[1], "sent": sent}

    def _left_text(self, uid: int, forms: dict) -> tuple[str, dict | None]:
        """Текст «сколько % ответов периода осталось» (только при выключенном безлимите). Ответы ещё есть — p =
        `limits.Limits.left_percent` (меньшее из ответов и скрытого $-потолка), вниз, но не меньше 1 %, и строка запаса
        по промокоду. Закончились (`Limits.exhausted`) — сразу отметка исчерпания и текст NONE с тем, через сколько
        дней и какого числа лимит обновится (личный период, LOG-52), и кнопкой «Попросить продлить», отметки как у
        `limits.GuestLimit.notify`, чтобы следующий вызов модели не прислал «лимит закончился» ещё раз."""
        from .limits import LIMIT_PREFIX  # limits импортирует access: импорт здесь, без цикла

        if not self.limits.exhausted(uid):  # LOG-50: вместе с запасом по промокоду
            stock = self.limits.stock_percent(uid)
            return (forms["left"].format(p=self.limits.left_percent(uid))
                    + (f"\n\n{T_PROMO_STOCK_LINE.format(p=stock)}." if stock is not None else "")), None
        self.limits.mark_notified(uid)
        self.gate._track(uid, "limit_reached", outcome="own")
        return (forms["none"].format(**self.limits.renew_texts(uid)), buttons([(B_LIMIT_ASK, f"{LIMIT_PREFIX}:ask")]))

    async def promo_revoke(self, code_id: int) -> dict:
        """LOG-50 «Снять у всех»: остаток кода у применивших больше не действует, код выключен. Сообщение — только
        допущенным и не ждущим стирания, у кого нет безлимита (иначе для человека ничего не меняется); пауза между
        сообщениями. → сколько людей затронуто, сколько сообщений ушло и не ушло."""
        uids = self.promo.revoke_all(code_id)
        sent = failed = 0
        for uid in uids:
            if not self.control.guest_ready(uid) or self.limits.unlimited(uid):
                continue
            if (sent or failed) and self.pause:
                await asyncio.sleep(self.pause)
            text, markup = self._left_text(uid, T_ACCESS_PROMO_REVOKED)
            if await self._notice(uid, "promo_revoked", text, markup):
                sent += 1
            else:
                failed += 1
        self.gate._event("promo_revoke")
        return {"people": len(uids), "sent": sent, "failed": failed}

    async def on_extend(self, rest: str) -> str:
        """Кнопка «Продлить» под просьбой гостя (`ext:<слово>`): продлевает одну открытую просьбу. Повторный
        callback (двойное нажатие) не продлевает второй раз, а называет лимит, как `_not_decided` у заявок."""
        return await self.extend(rest, asked=True)

    async def invite(self, rest: str) -> str:
        nick = norm_nick(rest.split()[0]) if rest.split() else None
        if nick is None:
            return texts.INVITE_BAD
        return texts.INVITE_ADDED if self.control.allow_add(nick) == "added" else texts.INVITE_EXISTS

    async def uninvite(self, rest: str) -> str:
        nick = norm_nick(rest.split()[0]) if rest.split() else None
        if nick is None:
            return texts.INVITE_BAD
        return {"removed": texts.UNINVITE_DONE, "bound": texts.UNINVITE_BOUND,
                "missing": texts.UNINVITE_MISSING}[self.control.allow_remove(nick)]

    def _not_decided(self, word: str) -> str:
        """Повтор решения называет фактический итог: второе нажатие кнопки правит уведомление этим текстом
        (`Bot._callback`), и владелец по-прежнему видит, одобрил он или отказал."""
        app = self.control.application_by_word(word)
        status = app.status if app is not None else None
        if status == "approved":
            return texts.APPLICATION_ALREADY_APPROVED.format(word=word)
        if status == "declined":
            return texts.APPLICATION_ALREADY_DECLINED.format(word=word)
        return texts.APPLICATION_MISSING.format(word=word)

    async def approve(self, rest: str) -> str:
        word = norm_word(rest)
        if not word:
            return texts.APPLICATION_USAGE
        waiting = self.control.application_by_word(word)
        due = self.control.erase_due(waiting.uid) if waiting is not None else None
        if due is not None:  # этап 10: заявитель попросил удалить данные — заявку не трогаем, ему не пишем
            return texts.ERASE_WAITING.format(word=word, date=self.gate.eraser.date(waiting.uid, due))
        app = self.control.decide(word, "approved")
        if app is None:
            return self._not_decided(word)
        self.control.admit_guest(app.uid, "apply")
        self.gate._event("approve")
        self.gate._track(app.uid, "app_decided", decision="approved")
        try:
            with self.gate.tg.to(app.uid):  # адресат — заявитель из control.db по слову, решение дал владелец
                await self.gate.welcome(app.uid)
        except TelegramError as e:
            log.warning("access: welcome: %s", type(e).__name__)
            return texts.APPROVED_NOT_SENT.format(word=app.word)
        return texts.APPROVED.format(word=app.word)

    async def decline(self, rest: str) -> str:
        word = norm_word(rest)
        if not word:
            return texts.APPLICATION_USAGE
        app = self.control.decide(word, "declined")
        if app is None:
            return self._not_decided(word)
        self.gate._event("decline")
        self.gate._track(app.uid, "app_decided", decision="declined")
        with self.gate.tg.to(app.uid):
            sent = await self.gate._try_send(app.uid, T_DECLINED)
        if not sent:
            return texts.DECLINED_NOT_SENT.format(word=app.word)
        return texts.DECLINED.format(word=app.word)

    async def list(self, rest: str = "") -> str:
        pending = self.control.pending_applications()
        if not pending:
            return texts.APPLICATIONS_EMPTY
        lines = "\n".join(texts.APPLICATIONS_LINE.format(word=a.word, date=self.gate._date(a.created_at))
                          for a in pending)
        return texts.APPLICATIONS_LIST.format(lines=lines)

    async def on_callback(self, rest: str) -> str:
        """Кнопки под уведомлением о заявке: `a:<слово>` — одобрить, `d:<слово>` — отказать."""
        action, _, word = rest.partition(":")
        if action == "a":
            return await self.approve(word)
        if action == "d":
            return await self.decline(word)
        return ""


class DeskChat:
    """LOG-40: команды и кнопки админа в Telegram (`Desk`) мимо ящиков. `box.Poller` спрашивает `claims` до шлюза
    и ящиков: команда из `Desk.COMMANDS` или кнопка `apl:` / `ext:` от действующего админа (`control.admins`) в его
    личном чате. Строка `people`, допуск и ящик админу для этого не нужны; всё остальное от админа идёт обычным путём
    гостя. Ответ пишется только ему (`Addressed.to`), кнопка правит сообщение с уведомлением, как в `bot.Bot`."""

    PREFIXES = ("apl", "ext")

    def __init__(self, desk: Desk):
        self.desk = desk
        self.control = desk.control
        self.tg = desk.gate.tg
        self._commands = desk.commands()

    def _admin(self, obj: dict, chat: dict) -> int | None:
        uid = (obj.get("from") or {}).get("id")
        if type(uid) is not int or chat.get("type") != "private" or chat.get("id") != uid:
            return None
        return uid if uid in self.control.admin_tg_ids() else None

    def claims(self, upd: dict) -> bool:
        cq = upd.get("callback_query")
        if isinstance(cq, dict):
            if (cq.get("data") or "").partition(":")[0] not in self.PREFIXES:
                return False
            return self._admin(cq, (cq.get("message") or {}).get("chat") or {}) is not None
        m = upd.get("message")
        if not isinstance(m, dict) or command((m.get("text") or "").strip()) not in self._commands:
            return False
        return self._admin(m, m.get("chat") or {}) is not None

    async def handle(self, upd: dict) -> None:
        cq = upd.get("callback_query")
        if isinstance(cq, dict):
            await self._callback(cq)
            return
        m = upd["message"]
        uid = self._admin(m, m.get("chat") or {})
        if uid is None:  # админа сняли, пока апдейт ждал в очереди
            return
        parts = (m.get("text") or "").strip().split(maxsplit=1)
        try:
            answer = await self._commands[command(parts[0])](parts[1].strip() if len(parts) > 1 else "")
        except Exception as e:
            log.error("desk: command: %s", type(e).__name__)
            answer = texts.CALLBACK_FAILED
        with self.tg.to(uid):
            try:
                await self.tg.send_message(uid, answer, reply_to=m.get("message_id"))
            except TelegramError as e:
                log.warning("desk: reply: %s", type(e).__name__)

    async def _callback(self, cq: dict) -> None:
        msg = cq.get("message") or {}
        uid = self._admin(cq, msg.get("chat") or {})
        prefix, _, rest = (cq.get("data") or "").partition(":")
        answer, edit = "", False
        try:
            if uid is not None:
                handler = self.desk.on_callback if prefix == "apl" else self.desk.on_extend
                answer, edit = await handler(rest), True
        except Exception as e:  # действие могло частично выполниться: сообщение не трогаем
            log.error("desk: callback: %s", type(e).__name__)
            answer, edit = texts.CALLBACK_FAILED, False
        finally:  # нажатие всегда получает ответ, иначе у кнопки остаются «часики»
            try:
                await self.tg.answer_callback(cq.get("id"), answer)
            except TelegramError as e:
                log.warning("desk: answerCallbackQuery: %s", type(e).__name__)
        if edit and answer and msg.get("message_id"):
            with self.tg.to(uid):
                try:  # убрать кнопки, чтобы не нажать второй раз
                    await self.tg.edit_message_text(uid, msg["message_id"],
                                                    fmt.strip_caption(msg.get("text") or "") + f"\n\n→ {answer}")
                except TelegramError:
                    pass
