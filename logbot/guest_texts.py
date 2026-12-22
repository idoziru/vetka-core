"""Тексты гостя (LOG-26 этап 4): обращение на «вы», vetka о себе в женском роде, без «Димы» и функций владельца.

Две таблицы:
- `SUBS` — точные замены во входах моделей ящика гостя (`persona.Persona.fill`): образцы и фразы на «ты» из
  шаблонов владельца (`texts`, `advisor`, `memory`, `proactive`) → на «вы», без мужского рода о человеке. Ключ —
  фрагмент шаблона дословно: если шаблон владельца поменяется, замена перестанет срабатывать, и это поймает тест-сито
  `tests/test_persona.py::test_guest_model_inputs_sieve` (образцы на «ты» во входах гостя);
- `VY` — видимые гостю строки бота по имени константы `texts` (`texts.view(persona)`): подписи, ошибки, вопросы,
  запасные тексты. Подстановки `{…}` те же, что у строки владельца.

Тон — `_todo/LOG-27-tov-fable.md` («Как голос звучит в боте»), `LOG-27-answers.md` п. 8: «вы» со строчной, коротко,
без восклицаний и эмодзи-украшений (служебные значки ✅ ⏳ ⚠️ ↩️ те же, что у владельца).
"""

from __future__ import annotations

from . import behavior

_B = behavior.data("guest_texts.json")  # LOG-26 этап 11: тексты поведения — в закрытом behavior/

SUBS: tuple[tuple[str, str], ...] = _B["SUBS"]

_ANSWER = _B["_ANSWER"]


def _answer(tail: str) -> str:
    """Подпись «ответьте на это сообщение…»; пустой конец — подписи нет (LOG-90 п. 2)."""
    return _ANSWER + tail if tail else ""


VY: dict[str, object] = {
    # приём записи (intake), бот, кнопки
    "ACK_WAIT": _B["VY.ACK_WAIT"],
    "ACK_FIRST": _B["VY.ACK_FIRST"],
    "ACK_NOW": _B["VY.ACK_NOW"],
    "ACK_NOW_FIRST": _B["VY.ACK_NOW_FIRST"],
    "ACK_OFF": _B["VY.ACK_OFF"],
    "ACK_BUDGET": _B["VY.ACK_BUDGET"],
    "ACK_BARE": _B["VY.ACK_BARE"],
    "DOWNLOAD_FAILED": _B["VY.DOWNLOAD_FAILED"],
    "CALLBACK_FAILED": _B["VY.CALLBACK_FAILED"],
    "UNSUPPORTED": _B["VY.UNSUPPORTED"],
    "START_AGAIN": _B["VY.START_AGAIN"],
    "ACK_FAILED": _B["VY.ACK_FAILED"],
    "SORRY": _B["VY.SORRY"],
    "PREVIOUS_UNHEARD": _B["VY.PREVIOUS_UNHEARD"],
    "HEAVY_QUIET": _B["VY.HEAVY_QUIET"],
    "FEAR_STEP": _B["VY.FEAR_STEP"],
    "MORNING": _B["VY.MORNING"],
    "KEEP_SAVED": _B["VY.KEEP_SAVED"],
    "KEEP_PHOTO": _B["VY.KEEP_PHOTO"],
    "PLACE_IN_WORDS": _B["VY.PLACE_IN_WORDS"],
    "QUEUE_STUCK": _B["VY.QUEUE_STUCK"],
    "QUEUE_RECOVERED": _B["VY.QUEUE_RECOVERED"],
    "STATUS": _B["VY.STATUS"],
    "SECTION_GONE": _B["VY.SECTION_GONE"],
    "JOB_FULL": _B["VY.JOB_FULL"],
    "JOB_FULL_SAVED": _B["VY.JOB_FULL_SAVED"],
    "JOB_ERR_TRUNCATED": _B["VY.JOB_ERR_TRUNCATED"],
    "JOB_ERR_TIMEOUT": _B["VY.JOB_ERR_TIMEOUT"],
    "JOB_ERR_FORGOTTEN": _B["VY.JOB_ERR_FORGOTTEN"],  # LOG-85
    "JOB_ERR_DRIVE": _B["VY.JOB_ERR_DRIVE"],
    "JOB_ERR_QUOTA": _B["VY.JOB_ERR_QUOTA"],  # LOG-51
    "ECHO_LATER": _B["VY.ECHO_LATER"],  # LOG-51
    "JOB_RETRY_GONE": _B["VY.JOB_RETRY_GONE"],
    "DIARY_INVITE": _B["VY.DIARY_INVITE"],
    "REVIEW_GONE": _B["VY.REVIEW_GONE"],
    "STEP_REMINDER": _B["VY.STEP_REMINDER"],
    "ADVISOR_OFF": _B["VY.ADVISOR_OFF"],
    "CLAUDE_REFUSED": _B["VY.CLAUDE_REFUSED"],
    "CLAUDE_REFUSED_HINT": _B["VY.CLAUDE_REFUSED_HINT"],
    "VOICE_QUESTION_FAILED": _B["VY.VOICE_QUESTION_FAILED"],
    "RECAP_NOTHING": _B["VY.RECAP_NOTHING"],  # LOG-65
    "ABOUT_READERS": _B["VY.ABOUT_READERS"],  # SPEC п. 63
    "ABOUT_PRICE": _B["VY.ABOUT_PRICE"],
    "ABOUT_ERASE": _B["VY.ABOUT_ERASE"],
    "ABOUT_BACK": _B["VY.ABOUT_BACK"],
    "ABOUT_HEIRS": _B["VY.ABOUT_HEIRS"],
    # мини-приложение
    "MINIAPP_FAILED": _B["VY.MINIAPP_FAILED"],
    "MINIAPP_UNKNOWN": _B["VY.MINIAPP_UNKNOWN"],
    "MINIAPP_BAD_PERIOD": _B["VY.MINIAPP_BAD_PERIOD"],
    "MEMORY_FORGOTTEN": _B["VY.MEMORY_FORGOTTEN"],
    "CARD_DRIVE_ON": _B["VY.CARD_DRIVE_ON"],
    "MINIAPP_SPENT": _B["VY.MINIAPP_SPENT"],
    # сообщения первым (proactive)
    "PRACTICE_CHECK": _B["VY.PRACTICE_CHECK"],
    "STOP": _B["VY.STOP"],
    "STOP_DONE": _B["VY.STOP_DONE"],
    "STOP_DONE_HEIRS": _B["VY.STOP_DONE_HEIRS"],
    "NOT_SO": _B["VY.NOT_SO"],
    "NOT_SO_ASK": _B["VY.NOT_SO_ASK"],
    "TIP_CHECK": _B["VY.TIP_CHECK"],
    "TIP_YES": _B["VY.TIP_YES"],
    "TIP_NO": _B["VY.TIP_NO"],
    "TIP_SKIP": _B["VY.TIP_SKIP"],
    "TIP_YES_DONE": _B["VY.TIP_YES_DONE"],
    "TIP_NO_DONE": _B["VY.TIP_NO_DONE"],
    "TIP_SKIP_DONE": _B["VY.TIP_SKIP_DONE"],
    "STORY_STARTERS": _B["VY.STORY_STARTERS"],
    "LEGACY_QUESTIONS": _B["VY.LEGACY_QUESTIONS"],
    "SELF_QUESTIONS": _B["VY.SELF_QUESTIONS"],
    "VOICE_ASK": _B["VY.VOICE_ASK"],
    "NEED_ASK": _B["VY.NEED_ASK"],
    "PORTRAIT_REPORT": _B["VY.PORTRAIT_REPORT"],
    # «Сказать близким»
    "LETTER_SELF": _B["VY.LETTER_SELF"],
    "LETTER_SELF_DONE": _B["VY.LETTER_SELF_DONE"],
    # подписи внизу сообщений (fmt.strip_caption знает и их)
    "CAPTION_ECHO": _answer(_B["VY.44"]),
    "CAPTION_REVIEW": (_ANSWER + _B["VY.45"]),
    "CAPTION_ADVISOR": _answer(_B["VY.46"]),
    "CAPTION_PROACTIVE": _answer(_B["VY.47"]),
    "CAPTION_STEP": _B["VY.CAPTION_STEP"],
    "CAPTION_BUTTONS": _B["VY.CAPTION_BUTTONS"],
    # LOG-26 этап 7, LOG-38: передача дневника близким по почте (heirs.py, мини-приложение)
    "HEIRS_WARN": _B["VY.HEIRS_WARN"],
    "HEIRS_WARN30": _B["VY.HEIRS_WARN30"],
    "HEIRS_NO_DRIVE": _B["VY.HEIRS_NO_DRIVE"],
    "HEIRS_FIRED": _B["VY.HEIRS_FIRED"],
    "HEIRS_SAVED": _B["VY.HEIRS_SAVED"],
    "HEIRS_NEED_EMAIL": _B["VY.HEIRS_NEED_EMAIL"],
    "HEIRS_ENABLED": _B["VY.HEIRS_ENABLED"],
    "HEIRS_DISCARDED": _B["VY.HEIRS_DISCARDED"],
    "HEIRS_STALE": _B["VY.HEIRS_STALE"],
    "HEIRS_REVIEW": _B["VY.HEIRS_REVIEW"],
    "HEIRS_REVIEWED": _B["VY.HEIRS_REVIEWED"],
    "HEIRS_BAD_EMAIL": _B["VY.HEIRS_BAD_EMAIL"],
    "HEIRS_TOO_MANY": _B["VY.HEIRS_TOO_MANY"],
}
GUEST_CAPTIONS = tuple(VY[k] for k in ("CAPTION_ECHO", "CAPTION_REVIEW", "CAPTION_ADVISOR", "CAPTION_STEP",
                                       "CAPTION_BUTTONS") if VY[k])
