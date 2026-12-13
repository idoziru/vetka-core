"""Тексты гостя (LOG-26 этап 4): обращение на «вы», vetka о себе в женском роде, без «Димы» и функций владельца.

Две таблицы:
- `SUBS` — точные замены во входах моделей ящика гостя (`persona.Persona.fill`): образцы и фразы на «ты» из
  шаблонов владельца (`texts`, `advisor`, `memory`, `proactive`) → на «вы», без мужского рода о человеке. Ключ —
  фрагмент шаблона дословно: если шаблон владельца поменяется, замена перестанет срабатывать, и это поймает тест-сито
  `tests/test_persona.py::test_guest_model_inputs_sieve` (образцы на «ты» во входах гостя);
- `VY` — видимые гостю строки бота по имени константы `texts` (`texts.view(persona)`): подписи, ошибки, вопросы,
  опрос частоты, запасные тексты. Подстановки `{…}` те же, что у строки владельца.

Тон — `_todo/LOG-27-tov-fable.md` («Как голос звучит в боте»), `LOG-27-answers.md` п. 8: «вы» со строчной, коротко,
без восклицаний и эмодзи-украшений (служебные значки ✅ ⏳ ⚠️ ↩️ те же, что у владельца).
"""

from __future__ import annotations

from . import behavior

_B = behavior.data("guest_texts.json")  # LOG-26 этап 11: тексты поведения — в закрытом behavior/

SUBS: tuple[tuple[str, str], ...] = _B["SUBS"]

_ANSWER = _B["_ANSWER"]
VY: dict[str, object] = {
    # приём записи (intake), бот, кнопки
    "ACK_ECHO": _B["VY.ACK_ECHO"],
    "DOWNLOAD_FAILED": _B["VY.DOWNLOAD_FAILED"],
    "CALLBACK_FAILED": _B["VY.CALLBACK_FAILED"],
    "UNSUPPORTED": _B["VY.UNSUPPORTED"],
    "QUEUE_STUCK": _B["VY.QUEUE_STUCK"],
    "QUEUE_RECOVERED": _B["VY.QUEUE_RECOVERED"],
    "STATUS": _B["VY.STATUS"],
    "SECTION_GONE": _B["VY.SECTION_GONE"],
    "ASK_INVITE": _B["VY.ASK_INVITE"],
    "JOB_FULL": _B["VY.JOB_FULL"],
    "JOB_ERR_TRUNCATED": _B["VY.JOB_ERR_TRUNCATED"],
    "JOB_ERR_TIMEOUT": _B["VY.JOB_ERR_TIMEOUT"],
    "JOB_ERR_BRIDGE": _B["VY.JOB_ERR_BRIDGE"],
    "JOB_RETRY_GONE": _B["VY.JOB_RETRY_GONE"],
    "DIARY_INVITE": _B["VY.DIARY_INVITE"],
    "REVIEW_GONE": _B["VY.REVIEW_GONE"],
    "STEP_REMINDER": _B["VY.STEP_REMINDER"],
    "ADVISOR_OFF": _B["VY.ADVISOR_OFF"],
    "CLAUDE_REFUSED": _B["VY.CLAUDE_REFUSED"],
    "CLAUDE_REFUSED_HINT": _B["VY.CLAUDE_REFUSED_HINT"],
    "VOICE_QUESTION_FAILED": _B["VY.VOICE_QUESTION_FAILED"],
    # мини-приложение
    "MINIAPP_FAILED": _B["VY.MINIAPP_FAILED"],
    "MINIAPP_UNKNOWN": _B["VY.MINIAPP_UNKNOWN"],
    "MINIAPP_BAD_PERIOD": _B["VY.MINIAPP_BAD_PERIOD"],
    "MINIAPP_EMPTY_QUESTION": _B["VY.MINIAPP_EMPTY_QUESTION"],
    "MINIAPP_SPENT": _B["VY.MINIAPP_SPENT"],
    "STATUS_FULL": _B["VY.STATUS_FULL"],
    "DELETE_LAST_NONE": _B["VY.DELETE_LAST_NONE"],
    "DELETE_LAST_NOT_SYNCED": _B["VY.DELETE_LAST_NOT_SYNCED"],
    "USEFUL_KIND": _B["VY.USEFUL_KIND"],
    "USEFUL_PRACTICES": _B["VY.USEFUL_PRACTICES"],
    # сообщения первым (proactive)
    "PRACTICE_CHECK": _B["VY.PRACTICE_CHECK"],
    "PRO_HEAVY_FALLBACK": _B["VY.PRO_HEAVY_FALLBACK"],
    "PRO_MUTED": _B["VY.PRO_MUTED"],
    "PACE_ASK": _B["VY.PACE_ASK"],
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
    "CAPTION_ECHO": _ANSWER + _B["VY.44"],
    "CAPTION_REVIEW": (_ANSWER + _B["VY.45"]),
    "CAPTION_ADVISOR": _ANSWER + _B["VY.46"],
    "CAPTION_PROACTIVE": _ANSWER + _B["VY.47"],
    "CAPTION_STEP": _B["VY.CAPTION_STEP"],
    "CAPTION_BUTTONS": _B["VY.CAPTION_BUTTONS"],
    # LOG-26 этап 7, LOG-38: передача дневника близким по почте (heirs.py, мини-приложение)
    "HEIRS_WARN": _B["VY.HEIRS_WARN"],
    "HEIRS_WARN30": _B["VY.HEIRS_WARN30"],
    "HEIRS_NO_DRIVE": _B["VY.HEIRS_NO_DRIVE"],
    "HEIRS_FIRED": _B["VY.HEIRS_FIRED"],
    "HEIRS_NEED_ON": _B["VY.HEIRS_NEED_ON"],
    "HEIRS_CONFIRM": _B["VY.HEIRS_CONFIRM"],
    "HEIRS_SELF_LINE": _B["VY.HEIRS_SELF_LINE"],
    "HEIRS_EMPTY_LIST": _B["VY.HEIRS_EMPTY_LIST"],
    "HEIRS_SAVED": _B["VY.HEIRS_SAVED"],
    "HEIRS_DISCARDED": _B["VY.HEIRS_DISCARDED"],
    "HEIRS_STALE": _B["VY.HEIRS_STALE"],
    "HEIRS_REVIEW": _B["VY.HEIRS_REVIEW"],
    "HEIRS_REVIEWED": _B["VY.HEIRS_REVIEWED"],
    "HEIRS_CHECK_CHAT": _B["VY.HEIRS_CHECK_CHAT"],
    "HEIRS_BAD_EMAIL": _B["VY.HEIRS_BAD_EMAIL"],
    "HEIRS_TOO_MANY": _B["VY.HEIRS_TOO_MANY"],
}
GUEST_CAPTIONS = tuple(VY[k] for k in ("CAPTION_ECHO", "CAPTION_REVIEW", "CAPTION_ADVISOR", "CAPTION_STEP",
                                       "CAPTION_BUTTONS"))
