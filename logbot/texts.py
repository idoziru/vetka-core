"""Тексты бота и инструкции советчика (LOG-40: текст группы наследников и инструкция на Диске удалены)."""

from . import behavior

_B = behavior.data("texts.json")  # LOG-26 этап 11: тексты поведения — в закрытом behavior/

REACTION = "👌"  # запись легла на Диск (intake.on_sent); Telegram не допускает ✓ в реакциях

# Строка сразу после записи (intake._ack_text, решение владельца 14.12): получила, что дальше и когда, ждёт ли vetka
# чего-то. Вид — по прогнозу пачки (echo.Echo.forecast); {minutes} — «2 минуты», формы слова — ACK_MINUTES
ACK_WAIT = _B["ACK_WAIT"]  # отклик, скорее всего, будет; лёгкий слой может промолчать
ACK_FIRST = _B["ACK_FIRST"]  # первая запись человека: отклик будет (LOG-47)
ACK_NOW = _B["ACK_NOW"]  # режим «Сразу» (п. 272): отклик без тишины; лёгкий слой может промолчать
ACK_NOW_FIRST = _B["ACK_NOW_FIRST"]  # режим «Сразу», первая запись человека: отклик будет
ACK_OFF = _B["ACK_OFF"]  # режим «Не отвечать»
ACK_BUDGET = _B["ACK_BUDGET"]  # расход выше echo.BUDGET_SHARE месячного лимита или ответы кончились (LOG-51)
ECHO_LATER = _B["ECHO_LATER"]  # LOG-51: провайдер ИИ отказал из-за лимита кабинета — отклик позже (echo)
ACK_BARE = _B["ACK_BARE"]  # отклика не будет: короткая запись, фото без подписи, нет ключа
ACK_MINUTES = tuple(_B["ACK_MINUTES"])  # «минуту», «минуты», «минут»
TRANSCRIBE_FAILED = _B["TRANSCRIBE_FAILED"]
PLACE_IN_WORDS = _B["PLACE_IN_WORDS"]  # на точку на карте: она не сохраняется, место — словами (16.12)
QUEUE_STUCK = _B["QUEUE_STUCK"]
QUEUE_RECOVERED = _B["QUEUE_RECOVERED"]
UNSUPPORTED = _B["UNSUPPORTED"]
# LOG-90: фразы вместо вопросов в тяжёлом разговоре, /start знакомому, сбой ответа и «это должно сохраниться»
START_AGAIN = _B["START_AGAIN"]
ACK_FAILED = _B["ACK_FAILED"]  # ответ обещан, но не вышел
SORRY = _B["SORRY"]
PREVIOUS_UNHEARD = _B["PREVIOUS_UNHEARD"]
HEAVY_QUIET = _B["HEAVY_QUIET"]
FEAR_STEP = _B["FEAR_STEP"]
MORNING = _B["MORNING"]
KEEP_SAVED = _B["KEEP_SAVED"]
KEEP_PHOTO = _B["KEEP_PHOTO"]
DOWNLOAD_FAILED = _B["DOWNLOAD_FAILED"]

STATUS = _B["STATUS"]

HERE_BUTTON = _B["HERE_BUTTON"]
HERE_THANKS = _B["HERE_THANKS"]
CALLBACK_FAILED = _B["CALLBACK_FAILED"]  # сбой обработчика кнопки, ответ answerCallbackQuery

# LOG-26 этап 2: допуск гостей — владельцу, на «ты». Ника, имени и id в этих текстах нет: только слово-псевдоним.
APPLICATION_NEW = _B["APPLICATION_NEW"]
APPLICATION_APPROVE_BUTTON = _B["APPLICATION_APPROVE_BUTTON"]
APPLICATION_DECLINE_BUTTON = _B["APPLICATION_DECLINE_BUTTON"]
APPLICATIONS_LIST = _B["APPLICATIONS_LIST"]
APPLICATIONS_LINE = "• «{word}» · {date}"
APPLICATIONS_EMPTY = _B["APPLICATIONS_EMPTY"]
APPLICATION_USAGE = _B["APPLICATION_USAGE"]
APPROVED = _B["APPROVED"]
APPROVED_NOT_SENT = _B["APPROVED_NOT_SENT"]
DECLINED = _B["DECLINED"]
DECLINED_NOT_SENT = _B["DECLINED_NOT_SENT"]
APPLICATION_ALREADY_APPROVED = _B["APPLICATION_ALREADY_APPROVED"]
APPLICATION_ALREADY_DECLINED = _B["APPLICATION_ALREADY_DECLINED"]
APPLICATION_MISSING = _B["APPLICATION_MISSING"]
INVITE_ADDED = _B["INVITE_ADDED"]
INVITE_EXISTS = _B["INVITE_EXISTS"]
INVITE_BAD = _B["INVITE_BAD"]
UNINVITE_DONE = _B["UNINVITE_DONE"]
UNINVITE_MISSING = _B["UNINVITE_MISSING"]
UNINVITE_BOUND = _B["UNINVITE_BOUND"]
# LOG-26 этап 10: одобрить или продлить того, кто ждёт стирания, нельзя — ничего не меняется, человеку не пишем
ERASE_WAITING = _B["ERASE_WAITING"]

# Голос советчика (LOG-22, решения владельца п. 2, 3, 9, 10, 15). Блоки входят по одному разу в обе серверные
# инструкции (SERVER_INSTRUCTION, SHORT_INSTRUCTION); сервер берёт их из кода (LOG-26).
# LOG-23 п. 1, 2, 3, 9, 10: «зачем» — три последние строки VOICE_RULES и польза с выходом в DEEPER_RULES; отдельного
# блока нет, чтобы правило не протекало в разборы, совет, ответ и раздел (и во внешний агент шире трёх мест).
PRACTICES = _B["PRACTICES"]

HEIRS_SWAP = _B["HEIRS_SWAP"]  # пары «передача выключена → включена» для `for_heirs`
VOICE_RULES = behavior.text("texts/VOICE_RULES.md")
SAMPLES = "\n".join(line for line in VOICE_RULES.split("\n") if line.startswith("- На «"))  # одобренные ответы: автору и проверке (`value`)

DEEPER_RULES = behavior.text("texts/DEEPER_RULES.md")

PRACTICES_RULES = behavior.text("texts/PRACTICES_RULES.md")

CRISIS_RULES = behavior.text("texts/CRISIS_RULES.md")

SCOPE_RULES = behavior.text("texts/SCOPE_RULES.md")  # о чём vetka говорит (SPEC п. 61): во всех ответах человеку

# Инструкция советчика по разделам (LOG-26 этап 0). Из одних и тех же разделов собираются два текста
# (LOG-40: третий, файл «Инструкция советчика» на Диске для внешних агентов, удалён):
# - `SERVER_INSTRUCTION` — разбор, совет, вопрос и пункт разбора на сервере: без инструментов и разделов ChatGPT;
# - `SHORT_INSTRUCTION` — отклик, разговор и сообщения первым: роль, отклик, голос, вглубь, практики, кризис.
# Сервер берёт инструкцию из кода, а не с Диска (`advisor.Advisor._system`): правило правится здесь, в одном месте.
_INTRO = _B["_INTRO"]

_SHORT_INTRO = _B["_SHORT_INTRO"]

# «Разборы по запросу»: форма ответа и шаги сервера
_ON_REQUEST_FORM = _B["_ON_REQUEST_FORM"]

_ON_REQUEST_SERVER = _B["_ON_REQUEST_SERVER.1"] + _ON_REQUEST_FORM + _B["_ON_REQUEST_SERVER.2"]

_REVIEW_FORM = behavior.text("texts/_REVIEW_FORM.md")

_REVIEW_FORM_TAIL = _B["_REVIEW_FORM_TAIL"]

_ECHO_HEAD = _B["_ECHO_HEAD"]

_ECHO_BODY = behavior.text("texts/_ECHO_BODY.md")

# «Как писать» по строкам: сервер отвечает HTML (`advisor.SERVER_RULES`), поэтому строки про Markdown у него нет;
# коротким задачам не нужны строки о разделах и объёме разбора
_WRITE_STYLE = _B["_WRITE_STYLE"]
_WRITE_SELF = _B["_WRITE_SELF"]
_WRITE_FACTS = _B["_WRITE_FACTS"]
_WRITE_PRIVACY = _B["_WRITE_PRIVACY"]
_WRITE_ONCE = _B["_WRITE_ONCE"]
_WRITE_SIZE = _B["_WRITE_SIZE"]

_CRISIS_TAIL = _B["_CRISIS_TAIL"]


def _rules(writing: str) -> str:
    """Голос, вглубь, практики, «Как писать» (`writing` — набор строк) и «Если тяжело» с отменой формы."""
    return (VOICE_RULES + "\n" + DEEPER_RULES + "\n" + PRACTICES_RULES + _B["_rules.writing_head"] + writing + "\n"
            + SCOPE_RULES + "\n" + CRISIS_RULES + "\n" + _CRISIS_TAIL)


# Сервер: разбор, совет, вопрос, пункт разбора (LOG-26 п. 2, 3) — без инструментов, каждый блок голоса один раз
SERVER_INSTRUCTION = (_INTRO + _ON_REQUEST_SERVER + _REVIEW_FORM + _REVIEW_FORM_TAIL + _ECHO_HEAD + _ECHO_BODY
                      + _rules(_WRITE_STYLE + _WRITE_SELF + _WRITE_FACTS + _WRITE_PRIVACY + _WRITE_ONCE + _WRITE_SIZE))
# Сервер: отклик, разговор, сообщения первым (LOG-26 п. 4) — без формы и объёмов разбора
SHORT_INSTRUCTION = (_SHORT_INTRO + _ECHO_HEAD + _ECHO_BODY
                     + _rules(_WRITE_STYLE + _WRITE_SELF + _WRITE_FACTS + _WRITE_PRIVACY))


def for_heirs(s: str, on: bool) -> str:
    """Шаблон по состоянию передачи близким. В файлах поведения лежит вид для выключенной: ни слова о том, что записи кто-то
    прочтёт. Включена — короткие места заменяются парами `HEIRS_SWAP`. Применяется до `Persona.fill`."""
    for off, on_ in HEIRS_SWAP if on else ():
        s = s.replace(off, on_)
    return s


class _View:
    """Видимые строки гостя: ключи из `guest_texts.VY` на «вы», остальное — из модуля `texts`."""

    def __init__(self, persona):
        self.persona = persona

    def __getattr__(self, name: str):
        from .guest_texts import VY

        if name in VY:
            return VY[name]
        return globals()[name]


def view(persona):
    """Тексты для человека ящика: владельцу — сам модуль `texts`, гостю — `_View` с вариантами на «вы»."""
    import sys

    return _View(persona) if persona.guest else sys.modules[__name__]


# Разговор с советчиком (LOG-22): п. 14 — один раз; кризис без модели — когда модель недоступна или лимит кончился
HEIRS_TALK_NOTICE = _B["HEIRS_TALK_NOTICE"]
CRISIS_FALLBACK = _B["CRISIS_FALLBACK"]

# Подсказки «о чём рассказать» (hints.py): {topics} — три темы, по одной на строке с номером
HINT = _B["HINT"]
HINT_GENTLE = _B["HINT_GENTLE"]

# Советчик на сервере и мини-приложение (advisor.py, miniapp.py; SPEC §5б)
BUDGET_EXHAUSTED = _B["BUDGET_EXHAUSTED"]
ADVISOR_MODEL_UNAVAILABLE = _B["ADVISOR_MODEL_UNAVAILABLE"]
SECTION_STARTED = _B["SECTION_STARTED"]
SECTION_GONE = _B["SECTION_GONE"]
ADVISOR_OFF = _B["ADVISOR_OFF"]
# Ошибки Claude (LOG-21, alerts.owner_text): у задач — с «⚠️», в автоматических сценариях — после ALERT_WHERE
CLAUDE_MODEL_UNAVAILABLE = _B["CLAUDE_MODEL_UNAVAILABLE"]
CLAUDE_KEY_INVALID = _B["CLAUDE_KEY_INVALID"]
CLAUDE_REFUSED = _B["CLAUDE_REFUSED"]
CLAUDE_REFUSED_HINT = _B["CLAUDE_REFUSED_HINT"]
CLAUDE_QUOTA = _B["CLAUDE_QUOTA"]  # LOG-51: кабинет провайдера ИИ упёрся в лимит (alerts.reason "quota")
ALERT_WHERE = _B["ALERT_WHERE"]
REVIEW_EMPTY = _B["REVIEW_EMPTY"]
ASK_NOTHING = _B["ASK_NOTHING"]
RECAP_NOTHING = _B["RECAP_NOTHING"]
# SPEC п. 63: готовые ответы о самой vetka (`advisor.Advisor.about`), вид — из `scope.ABOUT`
ABOUT_READERS = _B["ABOUT_READERS"]
ABOUT_PRICE = _B["ABOUT_PRICE"]
ABOUT_ERASE = _B["ABOUT_ERASE"]
ABOUT_BACK = _B["ABOUT_BACK"]
ABOUT_HEIRS = _B["ABOUT_HEIRS"]
VOICE_QUESTION_FAILED = _B["VOICE_QUESTION_FAILED"]
TOPICS_ON_DEMAND = _B["TOPICS_ON_DEMAND"]
STATUS_NO_ENTRIES = _B["STATUS_NO_ENTRIES"]
MINIAPP_SPENT = _B["MINIAPP_SPENT"]
MINIAPP_DONE = _B["MINIAPP_DONE"]

# Задачи советчика (jobs.py, LOG-15): заглушка в чате, метка кнопки в приложении, повтор, ошибки
JOB_STUB_REVIEW = _B["JOB_STUB_REVIEW"]
JOB_STUB_ADVICE = _B["JOB_STUB_ADVICE"]
JOB_STUB_ASK = _B["JOB_STUB_ASK"]
JOB_STUB_FOLLOWUP = _B["JOB_STUB_FOLLOWUP"]
JOB_STUB_SECTION = _B["JOB_STUB_SECTION"]
JOB_STUB_TOPICS = _B["JOB_STUB_TOPICS"]
JOB_STUB_ONTHISDAY = _B["JOB_STUB_ONTHISDAY"]
JOB_STUB_VOICE = _B["JOB_STUB_VOICE"]
MINIAPP_JOB_REVIEW = _B["MINIAPP_JOB_REVIEW"]
MINIAPP_JOB_ADVICE = _B["MINIAPP_JOB_ADVICE"]
MINIAPP_JOB_ASK = _B["MINIAPP_JOB_ASK"]
JOB_DUPLICATE_REVIEW = _B["JOB_DUPLICATE_REVIEW"]
JOB_DUPLICATE = _B["JOB_DUPLICATE"]
JOB_FULL = _B["JOB_FULL"]
JOB_FULL_SAVED = _B["JOB_FULL_SAVED"]  # реплика советчику сохранена записью: строки подтверждения у неё нет
JOB_ERR_TIMEOUT = _B["JOB_ERR_TIMEOUT"]
JOB_ERR_FORGOTTEN = _B["JOB_ERR_FORGOTTEN"]  # LOG-85: пока писали ответ, человек что-то стёр
JOB_ERR_TRUNCATED = _B["JOB_ERR_TRUNCATED"]
JOB_ERR_DRIVE = _B["JOB_ERR_DRIVE"]
JOB_ERR_OTHER = _B["JOB_ERR_OTHER"]
JOB_ERR_QUOTA = _B["JOB_ERR_QUOTA"]  # LOG-51: openai_api.ModelQuota — повтор через час
FEATURE_OFF = _B["FEATURE_OFF"]  # LOG-26 этап 4: функция не из набора гостя
JOB_ERR_PREFIX = "⚠️ "
JOB_INTERRUPTED = _B["JOB_INTERRUPTED"]
JOB_RETRY_GONE = _B["JOB_RETRY_GONE"]
JOB_RETRY_STARTED = _B["JOB_RETRY_STARTED"]
RETRY_BUTTON = _B["RETRY_BUTTON"]
PERIOD_WEEK = _B["PERIOD_WEEK"]
PERIOD_MONTH = _B["PERIOD_MONTH"]
PERIOD_YEAR = _B["PERIOD_YEAR"]

# Кнопки под разбором (LOG-15)
DIARY_BUTTON = _B["DIARY_BUTTON"]
STEP_BUTTON = _B["STEP_BUTTON"]
DIARY_INVITE = _B["DIARY_INVITE"]
DIARY_INVITE_SENT = _B["DIARY_INVITE_SENT"]
REVIEW_GONE = _B["REVIEW_GONE"]
STEP_ADDED = _B["STEP_ADDED"]
STEP_NONE = _B["STEP_NONE"]
STEP_REMINDER = _B["STEP_REMINDER"]
MINIAPP_SENT = _B["MINIAPP_SENT"]
MINIAPP_FAILED = _B["MINIAPP_FAILED"]
MINIAPP_UNKNOWN = _B["MINIAPP_UNKNOWN"]
MINIAPP_BAD_PERIOD = _B["MINIAPP_BAD_PERIOD"]
# Мини-приложение, LOG-22: «Что бот помнит» и журнал пользы в «Сервисе»
MEMORY_FORGOTTEN = _B["MEMORY_FORGOTTEN"]
# LOG-17 (советчик, этап 3): портрет в «Памяти» мини-приложения
PORTRAIT_WRONG_DONE = _B["PORTRAIT_WRONG_DONE"]
PORTRAIT_FORGOT = _B["PORTRAIT_FORGOT"]
PORTRAIT_RESTORED = _B["PORTRAIT_RESTORED"]  # LOG-49: «Вернуть» после «Забыть»
CARD_DRIVE_ON = _B["CARD_DRIVE_ON"]  # LOG-85 этап 3: согласие на выгрузку карточки на Диск
CARD_DRIVE_OFF = _B["CARD_DRIVE_OFF"]
# LOG-17 п. 1 и п. 7: ссылка на запись-источник — кнопка под находкой и в строке портрета присылает саму запись
# reply на её сообщение в чате (тап по цитате reply открывает оригинал); у сообщений личного чата нет ссылок t.me
SOURCE_BUTTON = _B["SOURCE_BUTTON"]  # день ДД.ММ; год и время — в присланной записи
SOURCE_ENTRY = _B["SOURCE_ENTRY"]
SOURCE_SENT = _B["SOURCE_SENT"]
SOURCE_GONE = _B["SOURCE_GONE"]
SOURCE_SENT_APP = _B["SOURCE_SENT_APP"]  # мини-приложение: «Запись» у строки портрета
PORTRAIT_SOURCE = _B["PORTRAIT_SOURCE"]
PORTRAIT_LABELS = _B["PORTRAIT_LABELS"]

# LOG-22 этап 2: сообщения первым (proactive.py)
PRACTICE_CHECK = _B["PRACTICE_CHECK"]  # фраза владельца, п. 4
PRO_EVENT_FALLBACK = _B["PRO_EVENT_FALLBACK"]
PRO_CHAPTER = _B["PRO_CHAPTER"]
STORY_BUTTON = _B["STORY_BUTTON"]
STORY_OTHER_DONE = _B["STORY_OTHER_DONE"]
STORY_OTHER_LIMIT = _B["STORY_OTHER_LIMIT"]
TIP_CHECK = _B["TIP_CHECK"]
TIP_YES = _B["TIP_YES"]
TIP_NO = _B["TIP_NO"]
TIP_SKIP = _B["TIP_SKIP"]
TIP_YES_DONE = _B["TIP_YES_DONE"]
TIP_NO_DONE = _B["TIP_NO_DONE"]
TIP_SKIP_DONE = _B["TIP_SKIP_DONE"]
NOT_SO = _B["NOT_SO"]
NOT_SO_ASK = _B["NOT_SO_ASK"]
STOP = _B["STOP"]
STOP_DONE = _B["STOP_DONE"]
STOP_DONE_HEIRS = _B["STOP_DONE_HEIRS"]  # то же, когда у человека включена передача близким
# Вопрос-история (п. 12): один вопрос о конкретной сцене. Запасные, если модель недоступна или потолок близко
STORY_STARTERS = _B["STORY_STARTERS"]
# Вопросы наследия (п. 13): раз в месяц, в тоне «чтобы тебя знали»
LEGACY_QUESTIONS = _B["LEGACY_QUESTIONS"]
# LOG-17 п. 13 «о себе»: раз в месяц, по кругу, в слоте вопроса-истории
SELF_QUESTIONS = _B["SELF_QUESTIONS"]
VOICE_ASK = _B["VOICE_ASK"]
NEED_ASK = _B["NEED_ASK"]  # п. 4: прямой вопрос о нужде, раз в неделю
# «Сказать близким» (п. 10, 11): кнопки под черновиком; бот никогда не отправляет письмо сам
LETTER_SELF = _B["LETTER_SELF"]
LETTER_SAVE = _B["LETTER_SAVE"]
LETTER_SAVE_HEIRS = _B["LETTER_SAVE_HEIRS"]  # при включённой передаче
LETTER_LATER = _B["LETTER_LATER"]
LETTER_SELF_DONE = _B["LETTER_SELF_DONE"]
LETTER_SAVE_DONE = _B["LETTER_SAVE_DONE"]
LETTER_LATER_DONE = _B["LETTER_LATER_DONE"]
LETTER_GONE = _B["LETTER_GONE"]
LETTER_PREFIX = _B["LETTER_PREFIX"]  # запись дня: находится поиском по слову «Письмо»
LETTER_WHO_DEFAULT = _B["LETTER_WHO_DEFAULT"]
# Ежемесячный отчёт о портрете (п. 15): запасной текст без модели (выше 80 % потолка или сбой)
PORTRAIT_REPORT = _B["PORTRAIT_REPORT"]
# Файл портрета для близких (п. 14, ответ 1): в папке дневника на Диске
PORTRAIT_FILE_HEAD = _B["PORTRAIT_FILE_HEAD"]
PORTRAIT_FILE_NOTE = _B["PORTRAIT_FILE_NOTE"]
PORTRAIT_FILE_EMPTY = _B["PORTRAIT_FILE_EMPTY"]
MONTHS_NOM = ("январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь",
              "ноябрь", "декабрь")  # заголовок главы месяца
# Режим отклика в мини-приложении (п. 272): сообщение после выбора, одинаково для «ты» и «вы»
ECHO_WAIT = _B["ECHO_WAIT"]
ECHO_NOW = _B["ECHO_NOW"]
ECHO_OFF = _B["ECHO_OFF"]
# LOG-26 этап 6: ответ на переключатель «Оставить дневник близким» (одинаково для «ты» и «вы»)
HEIRS_ON = _B["HEIRS_ON"]
HEIRS_OFF = _B["HEIRS_OFF"]
# LOG-26 этап 7, LOG-38: передача близким по почте (heirs.py). Гостю — варианты на «вы» в guest_texts.VY
HEIRS_WARN = _B["HEIRS_WARN"]
HEIRS_WARN30 = _B["HEIRS_WARN30"]  # первое предупреждение, за 30 дней: админам о нём не сообщается
HEIRS_NO_DRIVE = _B["HEIRS_NO_DRIVE"]
HEIRS_FIRED = _B["HEIRS_FIRED"]
HEIRS_SAVED = _B["HEIRS_SAVED"]
HEIRS_NEED_EMAIL = _B["HEIRS_NEED_EMAIL"]  # LOG-49: шаг 2 без адреса
HEIRS_ENABLED = _B["HEIRS_ENABLED"]  # LOG-49: «Включить» на шаге 3
HEIRS_DISCARDED = _B["HEIRS_DISCARDED"]
HEIRS_STALE = _B["HEIRS_STALE"]
HEIRS_REVIEW = _B["HEIRS_REVIEW"]
HEIRS_REVIEWED = _B["HEIRS_REVIEWED"]
HEIRS_BAD_EMAIL = _B["HEIRS_BAD_EMAIL"]
HEIRS_TOO_MANY = _B["HEIRS_TOO_MANY"]
# кнопки под списком адресов и под полугодовой проверкой — одинаковые для «ты» и «вы»
HEIRS_BTN_REVIEW_OK = _B["HEIRS_BTN_REVIEW_OK"]
HEIRS_BTN_EDIT = _B["HEIRS_BTN_EDIT"]
MENU_BUTTON = _B["MENU_BUTTON"]

# Подписи внизу сообщений бота (LOG-18): что даст ответ на сообщение. Добавляет бот при отправке, не модель.
# LOG-19: разговор с советчиком сохраняется в дневник — подписи разговора говорят об этом
# LOG-22: reply на отклик — разговор с советчиком (прежняя подпись — LEGACY_ECHO_CAPTION)
CAPTION_ECHO = _B["CAPTION_ECHO"]
CAPTION_REVIEW = _B["CAPTION_REVIEW"]
# недельный разбор из ChatGPT (send_advice): кнопок под ним нет, поэтому без последнего предложения
CAPTION_REVIEW_PLAIN = _B["CAPTION_REVIEW_PLAIN"]
CAPTION_ADVISOR = _B["CAPTION_ADVISOR"]
CAPTION_HINT = _B["CAPTION_HINT"]
CAPTION_ON_THIS_DAY = _B["CAPTION_ON_THIS_DAY"]
CAPTION_STEP = _B["CAPTION_STEP"]
# LOG-22 этап 2: reply на сообщение первым — разговор с советчиком, как reply на отклик
CAPTION_PROACTIVE = CAPTION_ECHO
CAPTION_BUTTONS = _B["CAPTION_BUTTONS"]
# Подписи LOG-18 до LOG-19: уже стоят под отправленными сообщениями. `fmt.strip_caption` вырезает и их, чтобы
# «В дневник не попадёт» не ушло в цитату записи и в контекст модели. Владельцу больше не показываются.
LEGACY_CAPTIONS = _B["LEGACY_CAPTIONS"]
# подпись отклика LOG-18 — LOG-21: стоит под уже отправленными откликами, вырезается из цитаты и контекста модели
LEGACY_ECHO_CAPTION = _B["LEGACY_ECHO_CAPTION"]
CAPTIONS = tuple(c for c in (CAPTION_ECHO, CAPTION_REVIEW, CAPTION_REVIEW_PLAIN, CAPTION_ADVISOR, CAPTION_HINT,
                             CAPTION_ON_THIS_DAY, CAPTION_STEP, CAPTION_BUTTONS, LEGACY_ECHO_CAPTION)
                 + LEGACY_CAPTIONS if c)  # LOG-90: пустая подпись — подписи нет, `strip_caption` её не ищет

# LOG-26 этап 4: контакты помощи и лимит гостей — владельцу, на «ты» (в текстах только слово-псевдоним)
SOS = _B["SOS"]
LIMIT_ASK = _B["LIMIT_ASK"]
LIMIT_ASK_BUTTON = _B["LIMIT_ASK_BUTTON"]
EXTENDED = _B["EXTENDED"]
EXTENDED_NOT_SENT = _B["EXTENDED_NOT_SENT"]
EXTEND_ALREADY = _B["EXTEND_ALREADY"]
EXTEND_USAGE = _B["EXTEND_USAGE"]
EXTEND_MISSING = _B["EXTEND_MISSING"]
POOL_WARN = _B["POOL_WARN"]  # LOG-51: общий порог трат $300 — 50/80/100 % (limits.PoolWatch)
SPEND_OUTLIER = _B["SPEND_OUTLIER"]  # LOG-45: безлимит тратит заметно больше остальных (limits.Outliers)
SPEND_OUTLIER_FEW = _B["SPEND_OUTLIER_FEW"]  # то же, когда тративших меньше reports.K_MIN: без медианы
