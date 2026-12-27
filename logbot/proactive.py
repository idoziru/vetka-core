"""Сообщения первым (LOG-22 этап 2, решения владельца п. 4–7, 12, 13; SPEC §5б): один планировщик на все поводы.

Раз в день; нечего сказать — молчим, но не больше двух дней подряд (решения владельца 16.12 и 19.12; где ниже сказано иначе, действует этот раздел):
- одно сообщение первой в день (`DAY_MAX`), недельного потолка нет; служебные первых дней — в том же счёте (`service_ok`). У тех, кто
  прежде просил писать реже, сохраняется своя частота (`pace`, `PACE_WEEK`); новых кнопок частоты нет, старые гаснут молча;
- время — окна человека (`rhythm`), а если в них не вышло — до 22 (`_moment`). Написал сегодня сам — сообщение всё равно придёт: через
  `TALKING` после его последней записи (поздно вечером — `TALKING_LATE`), с учётом свежих записей и уже данных сегодня ответов (`_said_today`);
- в день не больше `TRIES_DAY` черновиков, каждый проверяет `value.check`; следующий — о другом. Черновик о человеке обязан опираться на его
  запись: модель называет её и дословный кусок, сервер сверяет и пересчитывает числа (`grounds`, `GROUNDED`). Ни один не годится —
  `_from_stock` берёт повод из копилки (`hook`, LOG-93, `hooks.py`), при пустой копилке — строку о его же истории (`line`, LOG-81), потом готовый
  вопрос (`stock`), в трудные дни — о самом человеке. Дней, когда «нечего сказать», нет; `_hush` остался тем, кто ждёт вечернего вопроса (LOG-89).
  Готовых советов и пожеланий нет. О чём договорились (`FIXED`, нить возврата) — приходит всегда.
  Кроме того, ничего не уходит по ритму молчащих, рядом с кризисной записью (`_crisis_near`), после «Пока не пишите» и без ответов в лимите;
- свежая новость (`news`: хорошее или перемена в последних записях) — первый повод дня, раньше прежних забот (`now`, режим `news`).
  Пока о ней не написали, вопросы о прошлом её не обходят: не вышло черновика — к ней не возвращаемся. Раньше неё только первый вечер;
- то, о чём первой уже писали на этой неделе, уступает новой теме (`_new_topics`, `data["stale"]`);
- старая запись о том, как дела сейчас, не говорит: о деле человека пишем только по записям за `HOT_DAYS` дней. Старое — только как
  воспоминание, в прошедшем времени и с датой (`past`: спокойная законченная история, и из импорта; `_cand_past`). Исключения — событие, срок
  которого вчера вышел, договорённости и периодический взгляд назад
  (`LOOK_BACK`): он говорит о том, что было, а не о том, как дела сейчас (`HINT_THEN`). Если после записи, на которую опирается текст, есть
  более новые, их видят и автор, и сильная проверка (`_later_rows`). Сбой модели повод не снимает: ещё попытка через `ERROR_WAIT`;
- `now` не вытесняет остальное: после `DAILY_RUN` таких подряд общие вопросы и рассказы (`GENERAL`) идут раньше него;
- осторожный тон (`hard`, состояние `_mood`, решения владельца 18.12): после трудной записи продолжаем разговор о самом человеке (`care`) и
  идём за ним: заговорил о другом — пишем о другом. О том, с кем беда, не спрашиваем и ничего не утверждаем (`value.careful`, в коде).
  Кончается, когда человек `PLAIN_DAYS` дня подряд говорит о другом, а после потери — не раньше `LOSS_DAYS` дней; потом пишем только по записям
  после него (`_floor`). Вторая линия — `value.sick`: текст о болезни и лечении первой не уходит;
- модель не ответила или оборвалась — тона это не меняет: пробуем через `ERROR_WAIT` до конца окна человека (`_last_chance`), потом вопрос о нём
  самом (`_safe`);
- записей нет третий день (`_records_old`) — до трёх раз последнее, что известно (`last`), каждый раз о другом, дальше давняя история (`past`) или готовый вопрос.
  Отзывается кнопкой или реакцией — ещё и готовые фразы `FIXED`. Молчит `SILENT_FROM` и дольше — под каждым
  сообщением кнопка «Пока не пишите»: после неё молчим, пока человек не напишет сам. Ритм от
  последнего отклика (`_rhythm_ok`): первую неделю на 1-й, 3-й и 7-й день (`QUIET_FIRST`, LOG-89; до него — каждый день), до `QUIET_RARE`-го — через `QUIET_GAP` дня, потом одно сообщение через
  `QUIET_LAST_GAP` дней после предыдущего — и всё, до нового отклика (`last_word`: сообщение, кнопка, реакция). Telegram
  ответил, что бот заблокирован, — не пишем, пока человек не появится снова (`blocked_at`);
- реакция (👍) под сообщением первой — ответ человека (`on_reaction`): какая именно, не хранится.

LOG-58 (решения владельца 15.12). Каждое сообщение даёт человеку новое:
- виды пользы (`WAYS`, `value.WAYS`) по поводу, недавние не повторяются, подходящий к записям выбирает автор текста; текст проходит проверку `value` (вычеркнуть
  его слова — осталось ли полезное), ни один вариант не прошёл — берётся другой повод; этот при этом не сгорает, завтра ещё одна
  попытка (`_weak`, `FAILS_MAX`);
- поводы: `first` (первый вечер: от 4 часов после первой записи и до 22, поздняя запись — на следующий день), `now` (то, что
  занимает сейчас; трудности нет — `_calm`: свой набор видов пользы), `week1` (письмо первой
  недели, записи хотя бы за 3 дня, кнопка «Не так»), `insight` (взгляд со стороны, `lookback`);
- возврат к предложенному (SPEC п. 62) — не повод, а строка с кнопками в конце сообщения дня (`_tip`, `_send`): один раз на совет, через
  несколько дней, только к мысли без вопроса (`BACK_KINDS`) и в очередь вопроса. Пока строка ждёт, само сообщение не спрашивает и
  нового не советует. Тяжёлое время или кризис снимают возврат совсем (`helps.cancel`), замолчавшего не спрашиваем;
- сообщение — о человеке: справка о мире не чаще раза в `FACT_EVERY` и только если она что-то даёт ему (`value`, поле `fact`); об
  одном и том же без новой записи об этом — не больше `TOPIC_MAX` раз за `TOPIC_WINDOW`, а той же мысли другими словами — ни разу
  (`_worn`, `_about_worn`; важное событие и договорённость — по его же слову, их это не касается); записи, где он
  сам что-то убрал, поводом не бывают;
- один вызов модели даёт два варианта, уходит первый, прошедший проверку (`value.choose`); переписывание вторым вызовом
  осталось только у письма недели (`ONE_DRAFT`). Пишет тексты своя модель (`Models.first`);
- лёгкий вопрос — в любой день, после `EASY_RUN` подряд ищем другую пользу (`ask_ok`); над которым надо подумать — не два подряд (`think_ok`);
  вопрос о важном событии не в счёт. Молчание в ответ на
  сообщение без вопроса интервал вида не меняет (`_verdicts`);
- первые две недели — без вопросов «для близких» (`HEIRS_FROM_DAYS`); находки из прошлого — со второй недели, у кого есть импорт — сразу.
Метрики (`track`): вид, был ли ответ, помог ли совет, просьба не писать — без текстов.

Поводы (`KINDS`, приоритет `PRIORITY` — решение п. 6):
- `event` — незакрытая нить: в день `due + 1`, а нить без срока (важная или нет) — на следующий день после записи;
  `important` решает порядок и исключение «уже рассказал сам» (`over`);
- `practice` — договорённость `agreed` в день `check_day`: фиксированная фраза владельца `texts.PRACTICE_CHECK`;
- `story` — вопрос-история раз в неделю в постоянный слот (день недели и час, `state.proactive.slot`); источник:
  текущая нить или сюжет последних дней (LOG-17, только спокойно) → вопрос наследия раз в месяц (прошло `LEGACY_EVERY`
  = 30 дней) → вопрос «о себе» раз в месяц (LOG-17) → мост к прошлому (семя старше `BRIDGE_AFTER_DAYS`, без тяжёлых записей за 2 дня и
  открытой нити) → свежее семя →
  стартовый список `texts.STORY_STARTERS`. Кнопка «Другой вопрос» (`other_question`) — до `STORY_OTHER_MAX` замен;
- `chapter` — глава прошлого месяца с 1-го по 7-е число, если в нём от `CHAPTER_MIN_DAYS` дней с записями.
Итога недели, годовщин и ежедневного чек-ина нет (не-цели).

LOG-17 (советчик, этап 3): ещё три вида — `finding` (находка недели: раз в 7 дней, от открытых нитей и сюжетов
последних дней; архив не моложе 30 дней и лёгкий слой с высоким порогом, `memory.pick_weekly_finding`; сильной нет — ничего),
`close` («сказать близким»: незакрытое с человеком из портрета, не из больных тем, одному человеку раз в 14 дней;
reply ведёт к черновику с кнопками в `jobs.Jobs.talk`) и `portrait` (отчёт о портрете раз в 30 дней, если за 30 дней
что-то добавилось; выше 80 % и при сбое модели — `texts.PORTRAIT_REPORT`). Порядок — `PRIORITY`. Перед сильной моделью
каждый повод проходит `memory.plan_proactive` (нужда, ход, больная тема; `practice` — план без вызова, выше 80 % —
план по умолчанию), ход уходит в задание и пишется под id сообщения (`memory.note_move`); больная тема у `SORE_SKIP`
снимает повод на день. Пропуск без ответа за 24 ч — вес хода вниз (`memory.react`). Вопрос-история: текущая
нить (только спокойно) → наследие → «о себе» (`texts.SELF_QUESTIONS`, раз в 30 дней) → мост → семя → стартовый
список; раз в 30 дней, если голосовых записей меньше половины, — `texts.VOICE_ASK`.

Откат (п. 7, `state.proactive.types`): через 24 ч после отправки — вердикт (`answered`: reply на сообщение, реакция под ним или любая
запись владельца за 24 ч); 2 вопроса без ответа подряд — интервал вида вдвое (`factor`). Совсем вид не замолкает: место дня
занимает другой повод, меньше сообщений от этого не становится.
Выше `BUDGET_SHARE` потолка молчит всё, кроме важного события. Пока рубильник предупреждает
(`hints.switch_warning`), молчит всё. Сообщение первым не признак связи (SPEC §6): `life.touch` не вызывается.
Пока ждёт пачка отклика (`state.echo.ids`), повод не выбирается: сначала лёгкий слой обновит память
(«если человек уже написал сам — не спрашивать»). Ещё защиты: сильная модель видит записи после повода и
отвечает `SKIP`, если исход уже известен (повод снимается); запасной текст без модели у `event` уходит, только
если после повода записей нет. И последняя: пока модель пишет текст (десятки секунд), владелец мог написать сам — после
`compose` у `event` и `return` снова проверяются новые записи с начала шага и пачка отклика; если они есть,
повод в этот шаг не уходит и не помечается, а вернётся в следующий уже после разбора пачки.

Тексты: модель сообщений первой (`claude_api.FIRST_MODEL`, без ключа Anthropic — `gpt-5.6-terra`) по `advisor.TASKS["proactive_*"]`
через `Advisor.compose_proactive` (общий потолок $15). Ошибка модели — запасной текст вида, у `return` и `chapter`
его нет: повод снимается. Отправка — `fmt.send_html` с подписью `texts.CAPTION_PROACTIVE`; id — в `advisor_msgs`
(reply — разговор с советчиком, `jobs.Jobs.talk`), текст — в `bot_msgs` видом `pro_<повод>` (цитата и журнал пользы).
LOG-51: отправленный текст модели — ответ vetka, 1 ответ из лимита человека (`Advisor.charge` после отправки, и у
«Другой вопрос», если его написала модель); запасной текст, SKIP и отказ лимита ответов не тратят.
Отметка повода и лимита ставится до отправки: сбой Telegram не даёт серии. После вопроса-истории первый рассказ
(reply или запись за 24 ч) получает один вопрос вглубь (`take_deeper` → `memory.HINT_DEEPER`).

Состояние `state.proactive` (владелец — этот модуль; только id, время и счётчики, без текстов):
`{"sent": [{"kind", "at", "over"}], "pending": [{"kind", "msg", "at"}], "types": {вид: {"miss", "factor",
"last_at"}}, "slot": {"weekday", "hour"}, "pace", "legacy_at", "legacy_n", "starter_n",
"chapter_month", "skip": {вид: день}, "deeper": {"msg", "at", "used"}, "other": {"<msg>": n}, "migrated",
"self_at", "self_n", "voice_at", "finding_at", "close": {"<msg>": человек}, "return_wait": {"<нить>": день},
"return_at": {"<нить>": время}}`; LOG-58: у `sent` ещё `q` (кончается вопросом) и `way`, а также `"word_at"` (нажал кнопку под
сообщением первой), `"stop_at"`, `"first"`, `"week1"` (сделано), `"hot_id"` (последняя запись, по которой был `now`), `"fails"` ({повод: неудач}), `"tries"` ({"day", "n"}), `"tips"` (id советов, о которых
метрика уже ушла), `"v58"` (миграция прошла)
(LOG-17: у `pending` ещё `move`). Ежедневные сообщения: у `tries` ещё `err` и `sore`, а также `"stock"` (id готовых
сообщений, которые уже уходили, навсегда), `"news"` (свежая новость, см. `news`; `top` — последняя запись, которую уже смотрели, `sent` — о
новости написали), `"mood"` (осторожный тон, см. `_mood`), `"same"` (сколько сообщений по одним и тем же записям), `"past"` (рассказанные истории), `"used"` ([id записи, время]: на что опирались сообщения первой), `"before"` (id нитей, о которых написали утром в день плана), `"err_at"`, `"blocked_at"`, `"quiet_at"` (когда решили сегодня молчать),
`"rest"` ({повод: [день, id записей]} — по ним автор ответил, что дать нечего); у `tries` — `lost` (сбоев, после которых попытку не вернуть).
Меняется только короткими синхронными правками (`_update`): между чтением и записью нет `await`, поэтому нажатия
кнопок и отклик не теряются.

LOG-26 этап 5: «В этот день» (`onthisday`) и пробелы карты жизни (`lifemap.gaps`) убраны вместе с модулями. Старое
состояние читается мягко: отправки и ожидания вида `onthisday` отбрасываются `load`, `skip` прежнего вида и
`map_n` — при следующей записи.

LOG-23 (зачем спрашиваю): у вопроса-истории в поводе строка «Источник» (`STORY_WHY`), только когда вопрос вырос из
его записи; иначе вопрос задаётся прямо, без повода. Нить возврата («Вернуться к разговору о …», `memory.is_return_thread`) — повод `event` в общем лимите:
не «ровно вчера», а со дня после записи (или с `due`) и дальше, пока нить жива, и только когда люди из её текста не в
`memory.hot_people`. Наступило ли его условие, решает модель; её SKIP, ошибка и нехватка бюджета нить не снимают, а
откладывают на завтра (`state.proactive.return_wait`), запасного текста у неё нет. LOG-26 этап 0: без пустых
вызовов сильной модели — нить возврата проверяется, только если после записи нити и после момента прошлой проверки
(`return_at`) появилась новая запись владельца (`_has_new_entries`); исключение — первый день после `due` (условие по сроку).
Оценка цены до вызова (`SYSTEM_CHARS`) — по длине короткой серверной инструкции, которую получают сообщения первым.

LOG-47 (первые дни, `newcomer.py`): ящик ставит `self.newcomer`. Пока первой записи нет, планировщик молчит
(`Newcomer.holds`: пишут только напоминания первых дней); сообщения первым этого модуля (`Newcomer.sent_times`, `asked_times`)
считаются вместе с поводами планировщика. Отчёт о портрете — не раньше 30-го дня (`Newcomer.first_note_due`).

Проверка на проде без Telegram: `python -m logbot.proactive --dry-run [--no-model]` — кандидаты, лимиты и (без
`--no-model`) тексты; state, `bot_msgs` и отметки поводов не пишутся, расход — в общий потолок, как у voice_eval.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Callable

from . import card, diary, echo, facts, first21, fmt, grounds, helps, hooks, lookback, marks, memory, life, moments, news, rhythm, stock, texts, value, warm
from .advisor import SERVER_RULES, fit_days, fit_texts, plain_text
from .hints import FALLBACK_HOUR, HOUR_LAST_ENTRIES, HOUR_LOOKBACK_DAYS, switch_warning, usual_hour
from .loops import LoopSpec, run_loop
from .openai_api import estimate
from .persona import OWNER
from .telegram import TelegramBlocked, TelegramDeactivated, buttons, error_note
from . import behavior

_B = behavior.data("proactive.json")  # LOG-26 этап 11: тексты поведения — в закрытом behavior/

log = logging.getLogger(__name__)

KINDS = ("care", "event", "first", "week1", "week3", "practice", "insight", "finding", "chapter", "now", "back", "last", "close",
         "story", "portrait", "past", "hook", "line", "stock")
# Осторожный тон (там только `care`). Событие → первый вечер и письмо недели → то, что помогает (договорённость, взгляд со стороны, находка,
# глава, то, что занимает; у замолчавшего — последнее, что известно) → общие вопросы (`GENERAL`) → старая спокойная история → вопрос
PRIORITY = KINDS[1:-3]  # `care` — единственный повод осторожного тона; повод из копилки (`hooks`), строка о его истории и готовый вопрос — не поводы: они последние (`_from_stock`)
SENT_KINDS = KINDS + ("tip", "return", "thought", "heavy", "quiet", "pace", "notice", "evening", "morning", "contrast")  # evening — LOG-89, готовый вечерний вопрос; morning, contrast — LOG-90  # прежние виды: в общем счёте, пока не уйдут из истории
DAILY, DAILY_RUN = ("now",), 2  # повод, который есть почти каждый день: после стольких подряд пропускает вперёд остальное
GENERAL = ("close", "story", "portrait")
EVENT_WORDS = 5  # длиннее — не название события, а рассказ: в запасной вопрос не встанет
GENERAL_FRESH = 36 * 3600  # общих вопросов нет после такого молчания
DAY_MAX = 1
PACE_WEEK = {2: 2, 4: 1}  # кто раньше выбрал «Реже» или «Пореже» — не больше стольких за 7 суток
BASE_GAP_DAYS = {"event": 1, "practice": 1, "finding": 7, "story": 7, "close": 1,
                 "chapter": 30, "portrait": 30, "insight": 1}  # о закономерности — сразу, как нашлась (SPEC п. 83)
NO_GAP = ("story", "chapter", "first", "week1", "week3", "now", "back", "care", "last", "past", "hook", "line", "stock")  # свои правила в кандидатах
# LOG-58
ASKING = ("story", "practice", "close", "portrait", "past")  # вид сам по себе — вопрос: нужна очередь лёгкого вопроса
UNCHECKED = ("chapter", "portrait")  # рассказ о месяце и отчёт: проверка пользы не про них
EASY_RUN = 2  # после стольких сообщений с лёгким вопросом подряд ищем другую пользу (LOG-81)
TALKING, TALKING_LATE = 3600, 1800  # человек писал недавно: разговор идёт, сообщение первой подождёт; поздно вечером — меньше
LATE_HOUR = 21
FIRST_AFTER, FIRST_UNTIL = 4 * 3600, 2 * 86400  # первый вечер: не раньше и не позже после первой записи
WEEK1_DAYS = (6, 13)  # письмо недели: с 7-го дня (первый день — 0); кто рассказывает сам каждый день, получит его позже
WEEK1_MIN_DAYS = 3
WEEK3_DAYS = (20, 24)  # LOG-89: письмо на 21-й день (первый день — 0); не вышло в свой день — ещё несколько дней
WEEK3_MIN_DAYS = 7  # дней с записями за три недели — иначе письма нет
HOT_DAYS = 3  # «занимает сейчас» — записи стольких последних дней
EARLIER_DAYS, EARLIER_ROWS, EARLIER_CHARS = 365, 25, 4000  # прежние записи при поводе: для связи, счёта и прежних решений
STORY_FROM_DAY = 4  # в первые четыре дня — помощь с тем, что занимает, а не вопросы о прошлом
HEIRS_FROM_DAYS = 14  # первые две недели — без вопросов «для близких»
FINDING_FROM_DAYS = 7  # похожее из прошлого — со второй недели; с импортом — сразу
SILENT_FROM = 3 * 86400  # человек молчит: ответа не просим
# Ритм тишины в днях от последнего отклика: столько дней — каждый день; до этого дня — с таким промежутком; потом одно сообщение с
# таким промежутком. Не вышло годного текста — ещё несколько дней попыток, и всё
QUIET_DAILY, QUIET_RARE, QUIET_GAP, QUIET_LAST_GAP, QUIET_END = 7, 14, 3, 7, 27
QUIET_FIRST = (1, 3, 7)  # LOG-89: первую неделю молчания — только в эти дни, а не каждый день: сообщения без ответа не копятся
OLD_DAYS = 3  # записей нет столько календарных дней — по ним больше не сочиняем
OLD_KINDS = ("last", "past")  # поводы для того, от кого давно нет записей; ещё план, чей день настал, и незакрытая тема (`back`)
REST_KINDS = ("back", "last", "past", "line")  # поводы из прежних записей: второй раз подряд по тем же — тот же отказ
FIXED = ("practice",)  # готовая фраза о том, о чём договорились: модель её не пишет
FAILS_MAX = 2  # столько дней повод не прошёл проверку — снимается
SORE_DAY = 4  # столько раз в день лёгкий слой может остановить повод из-за больной темы до черновика
TRIES_DAY, TRIES_HARD = 2, 3  # попыток написать по записям в день, в трудные дни — больше; следующая — на другую тему, дальше строка о его истории
QUIET_MAX = 2  # сообщений не было столько дней подряд — слабую, но не ранящую строку о его истории берём и без одобрения (`_must_write`)
QUIET_FROM_DAY = 3  # новому человеку в первые три дня — тоже
START_DAYS = 7  # первая неделя: помощь начать важнее молчания
REST_DAYS = 3  # автор увидел, что по этим записям дать нечего: столько дней о них же не спрашиваем снова
LOSS_DAYS, CRISIS_DAYS, PLAIN_DAYS = 30, 14, 2  # осторожный тон: после потери близкого и после кризисной записи не меньше стольких дней; столько дней подряд человек говорит о другом — обычный
PAST_QUIET = 14  # дней после последней трудной записи без давних историй, даже если тон уже обычный (решение 18.12)
IMPORT_HARD_DAYS = 14  # трудная запись старого дневника осторожный тон включает, только если к переносу она моложе
MOOD_ROWS, MOOD_OLD, MOOD_KEEP = 30, 20, 200  # новых и прежних записей за одно чтение; сколько тяжёлых помним
ERRORS_DAY, ERROR_WAIT = 3, 1800  # сбой модели — не ответ: пробуем снова через полчаса, не меньше стольких раз и до конца окна человека
RAW_DAYS = 2  # так долго признания без нового достаточно
CARE_DAYS, CARE_ROWS = 7, 12  # осторожный тон: за сколько дней до последнего разговора и сколько записей видно автору
SAME_MAX = {"care": 3, "last": 3}  # столько сообщений по одним и тем же записям, пока новых нет
PAST_FAILS = 4  # давних историй у человека немного: снимаем показанные позже, чем прочие поводы
LAST_DAYS, LINE_DAYS = 14, 14  # за сколько дней до последней записи берём его истории для `last` и `line`
PAST_FROM, PAST_SHOWN, PAST_CHARS, PAST_KEEP = 21, 5, 60, 400  # воспоминание: не моложе стольких дней, столько на выбор, не короче; сколько помним
RECENT_MSGS, RECENT_SHOWN = 5, 10  # с чем сверяются начало и обороты; что из написанного видит модель
LATER_CHARS, LATER_ROWS = 12_000, 100  # более новых записей в задании и у проверки: длинные — началом; больше ста — самые новые
SERVICE_EVERY = 3  # дней между служебными сообщениями первых недель: место дня нужнее полезному
# LOG-81: виды пользы по поводу, в том порядке, в каком модель их примеряет: лёгкий вопрос годится всегда, поэтому он последний. Приём есть и в
# спокойный день: мысль, которая не отпускает, бывает и тогда
WAYS = {"first": ("step", "words", "think", "relief", "light"), "news": ("link", "light", "ending"), "hot": ("link", *(w for w in value.WAYS if w != "link")),
        "good": ("link", "decision", "ending", "step", "notice", "light"),
        "back": ("link", "decision", "step", "words", "think", "relief", "start")}
BACK_DAYS, BACK_ROWS = 45, 20  # незакрытая тема: из записей за столько дней
TOPIC_GAP, TOPIC_TIMES = 3, 2  # об одном деле без новых слов о нём — не чаще раза в столько дней и не больше стольких раз
NEW_ENTRIES, NEW_DAYS, START_MAX = 3, 14, 3  # «новый человек»: записей не больше и дней с первой меньше; помощь начать ему — не больше стольких раз
PLAN_NOON = 14  # в день плана до этого часа он ещё впереди, позже — может быть и позади
TALK_BEFORE = 2  # LOG-89: о трудном разговоре с известным часом — за столько часов до него, вместо сообщения дня
TASK_WAYS = value.STEPS  # виды пользы, где человеку предлагают что-то сделать или сказать
TASK_KINDS = ("week1", "week3", "practice", "tip")  # тоже просят что-то сделать: приём на следующий день после них не идёт
TIP_EVERY = 4 * 86400  # «пригодилось ли» — не чаще
NOTICE_EVERY = 7 * 86400  # наблюдение за собой — редко
BACK_KINDS = ("now", "insight", "finding")  # к чему приписывается возврат к предложенному; к новости — никогда
TIP_KEEP = 30  # скольким последним сообщениям с возвратом помним совет
TASK_FREE = ("news",)  # с новостью он помощи не просил
NEWS_HOURS, NEWS_ROWS = 12, 5  # последние записи — это записи стольких часов до самой последней, не больше стольких
PAST_KINDS = GENERAL + ("insight", "finding", "past")  # разговор о прежнем: ждёт, пока не написали о свежей новости
CALM_KINDS = ("first", "now", "insight")  # поводы, которые бывают и о хорошем
ABOUT = ("event",)  # повод — одно событие: сообщение о нём самом, без советов
LOOK_BACK = ("insight", "finding", "close", "portrait", "chapter", "past")  # взгляд назад: что было, а не как дела сейчас
ABOUT_MOVES = ("scene", "be_with", "his_important", "rejoice", "other_view")
WAY_BACK = 2  # виды пользы стольких последних сообщений не повторяются
FACT_EVERY = 14 * 86400  # справка о мире (слово, растение, вещь) — не чаще
TOPIC_MAX, TOPIC_WINDOW = 2, 7 * 86400  # сообщений первой об одном и том же за неделю без новой записи об этом
ROW_SHARED = 2  # записи или запись и сообщение — об одном: столько общих значимых слов, если нет общего имени
SAME_SHARED, SAME_SHARE = 5, 0.5  # та же мысль другими словами: столько общих слов и такая их доля — за всё время, что храним
TOPIC_SHARED, TOPIC_HEARD = 3, 2  # тема без имени: общих значимых слов у двух сообщений; у записи, которая её продолжает
TOPIC_WIDE = ("pro_chapter", "pro_portrait", "pro_stock")  # рассказ о месяце и портрет — обо всём сразу, готовый вопрос — ни о чём из записей
TOPIC_FREE = ("practice", "chapter", "portrait")  # договорённость — по его же слову
ONE_DRAFT = ("week1", "week3")  # длинное письмо: один вариант и, если не прошёл, одна попытка переписать
GROUNDED = ("first", "now", "back", "care", "last", "past", "line", "insight", "week1", "week3")  # текст обязан опираться на названную запись (`grounds`); у остальных опору ставит сервер
BY_DAY = ("care", "last", "past", "line")  # задание целиком в поводе
OWN_HINTS = UNCHECKED + ("story",)  # у этих своё задание: подсказки о справках и двух вариантах не для них
INSIGHT_TRY_DAYS = 1  # не вышло текста — пробуем назавтра
NEVER_ASK = ("week1", "week3")  # это сообщение ответа не просит
NOT_SO_PREFIX, TIP_PREFIX = "notso", "tip"
HOOK_TRIES = 2  # LOG-93: по стольким поводам из копилки пишем, когда черновики не прошли; дальше — готовый вопрос к поводу
BODY_ASKED = ("first", "now", "care", "back", "last", "line")  # LOG-93: здесь о сне, еде и отдыхе спрашиваем только по его словам
HOOK_SAME = 0.7  # столько общих слов с прежним сообщением первой — тот же текст
UNGROUNDED = ("stock", "evening", "story")  # без опоры на запись (кроме `body` из `stock`: он — по словам человека): для журнала и счёта в админке
FACTOR_MAX = 4
BUDGET_SHARE = echo.BUDGET_SHARE
ANSWER_WINDOW = 86400  # ответ 1: reply или любая запись за 24 ч
MISS_HALF = 2
LEGACY_EVERY = 30 * 86400
BRIDGE_AFTER_DAYS = 3
CALM_DAYS = 2
CHAPTER_LAST_DAY = 7
CHAPTER_MIN_DAYS = 3
CHAPTER_CHARS = 60_000
CONTEXT_CHARS = 6000  # записей после повода в задании
STORY_OTHER_MAX = 3
OTHER_KEEP = 20
SENT_KEEP = rhythm.LOOKBACK_DAYS * 86400  # LOG-58: по ним же видно, в какие часы человек отвечает
SLOT_MIN_ENTRIES = 5
# оценка system для проверки цены до вызова (LOG-26): короткая инструкция + SERVER_RULES + запас на правки текста
SYSTEM_CHARS = len(texts.SHORT_INSTRUCTION) + len(SERVER_RULES) + 2000
OWNER_SOURCES = ("tg", "wp")  # записи владельца (как `Advisor.archive_for`): письма и ответы советчика — не его слова
CHECK_EVERY = 600
FIRST_DELAY = 120
STATE_KEY = "proactive"
# LOG-17 (советчик, этап 3)
SORE_SKIP = ("finding", "story", "close")  # больная тема → повод снимается на день
FINDING_ARCHIVE_AGE = 7 * 86400  # LOG-58 (было 30 дней): фрагменты архива для находки недели — не моложе
CLOSE_EVERY = 14 * 86400  # «сказать близким» одному человеку — не чаще
PORTRAIT_SINCE = 30 * 86400  # отчёт о портрете — о наблюдениях за 30 дней
SELF_EVERY = 30 * 86400  # вопрос «о себе»
VOICE_EVERY = 30 * 86400  # просьба ответить голосом
VOICE_SHARE = 0.5  # …если голосовых записей за 30 дней меньше половины
CLOSE_KEEP = 20
STORY_PREFIX = "story"
PACE_PREFIX = "pace"
# LOG-23 п. 4: откуда вопрос-история — для половины фразы в задании (без упрёка и без счёта)
STORY_WHY = _B["STORY_WHY"]


def _same_matter(a: str, b: str) -> bool:
    """Два текста об одном деле или человеке: общее имя или `ROW_SHARED` общих значимых слов."""
    return any(value.named(b, n) for n in value.names(a)) or any(value.named(a, n) for n in value.names(b)) \
        or len(value.stems(a) & value.stems(b)) >= ROW_SHARED


@dataclass
class Cand:
    """Повод: вид, id строки (нить, тяжёлая запись, практика, сюжет, семя) и данные для задания."""
    kind: str
    ref: int | None = None
    over: bool = False  # важное событие: можно, и когда человек сегодня уже рассказал
    data: dict = field(default_factory=dict)


# --- состояние --------------------------------------------------------------------------------

def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _int(v, default: int = 0) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else default


def _type(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    return {"miss": _int(raw.get("miss")), "factor": min(max(_int(raw.get("factor"), 1), 1), FACTOR_MAX),
            "last_at": raw.get("last_at") if _num(raw.get("last_at")) else None}


def load(raw) -> dict:
    """`state.proactive` → полный словарь с проверенными типами; мусор читается мягко."""
    raw = raw if isinstance(raw, dict) else {}
    sent = [x for x in raw.get("sent") or [] if isinstance(x, dict) and x.get("kind") in SENT_KINDS and _num(x.get("at"))]
    pending = [x for x in raw.get("pending") or [] if isinstance(x, dict) and x.get("kind") in KINDS
               and _num(x.get("at")) and _int(x.get("msg"), -1) >= 0]
    types = raw.get("types") if isinstance(raw.get("types"), dict) else {}
    slot = raw.get("slot")
    if not (isinstance(slot, dict) and _int(slot.get("weekday"), -1) in range(7) and _int(slot.get("hour"), -1) in
            range(24)):
        slot = None
    deeper = raw.get("deeper")
    if not (isinstance(deeper, dict) and _num(deeper.get("at"))):
        deeper = None
    pace = _int(raw.get("pace"), 1)
    return {"sent": sent, "pending": pending, "types": {k: _type(types.get(k)) for k in KINDS}, "slot": slot,
            "pace": pace if pace in (1, 2, 4) else 1,
            "legacy_at": raw.get("legacy_at") if _num(raw.get("legacy_at")) else None,
            "legacy_n": _int(raw.get("legacy_n")), "starter_n": _int(raw.get("starter_n")),
            "chapter_month": raw.get("chapter_month") if isinstance(raw.get("chapter_month"), str) else None,
            "skip": {k: v for k, v in (raw.get("skip") or {}).items() if k in KINDS and isinstance(v, str)}
            if isinstance(raw.get("skip"), dict) else {},
            "deeper": deeper,
            "other": {k: v for k, v in (raw.get("other") or {}).items() if isinstance(v, int)}
            if isinstance(raw.get("other"), dict) else {},
            "migrated": raw.get("migrated") is True,
            # LOG-17: «о себе» и вопрос о голосе раз в месяц; кому было «Сказать близким» ({id сообщения: имя})
            "self_at": raw.get("self_at") if _num(raw.get("self_at")) else None, "self_n": _int(raw.get("self_n")),
            "voice_at": raw.get("voice_at") if _num(raw.get("voice_at")) else None,
            "finding_at": raw.get("finding_at") if _num(raw.get("finding_at")) else None,  # поиск находки недели
            "close": {k: v for k, v in (raw.get("close") or {}).items() if isinstance(v, str)}
            if isinstance(raw.get("close"), dict) else {},
            # LOG-23 п. 6б: нить возврата, у которой условие не наступило, — {id нити: день отсрочки}
            "return_wait": {k: v for k, v in (raw.get("return_wait") or {}).items() if isinstance(v, str)}
            if isinstance(raw.get("return_wait"), dict) else {},
            # LOG-26 этап 0: момент последней проверки нити возврата — {id нити: время}
            "return_at": {k: v for k, v in (raw.get("return_at") or {}).items() if _num(v)}
            if isinstance(raw.get("return_at"), dict) else {},
            **_load58(raw)}


def _load58(raw: dict) -> dict:
    """Поля LOG-58 и ежедневных сообщений с проверенными типами."""
    t = raw.get("tries")
    t = t if isinstance(t, dict) else {}
    return {**{k: raw.get(k) if _num(raw.get(k)) else None for k in ("word_at", "stop_at", "v58", "insight_at", "err_at",
                                                                              "blocked_at")},
            **{k: raw.get(k) is True for k in ("first", "week1", "week3")},
            "hot_id": _int(raw.get("hot_id")),
            "fails": {k: v for k, v in (raw.get("fails") or {}).items() if _int(v)}
            if isinstance(raw.get("fails"), dict) else {},
            "same": _same(raw.get("same")), "past": [i for i in raw.get("past") or [] if _int(i)] if isinstance(raw.get("past"), list) else [],
            "used": [x for x in raw.get("used") or [] if isinstance(x, list) and len(x) == 2 and _int(x[0]) and _num(x[1])] if isinstance(raw.get("used"), list) else [],
            "before": [i for i in raw.get("before") or [] if _int(i)] if isinstance(raw.get("before"), list) else [],
            "tries": {"day": t.get("day") if isinstance(t.get("day"), str) else "", **{k: _int(t.get(k)) for k in ("n", "err", "sore", "lost")}},
            "quiet_at": raw.get("quiet_at") if _num(raw.get("quiet_at")) else None, "rest": _rest(raw.get("rest")),
            "news": _news(raw.get("news")), "mood": _mood(raw.get("mood")),
            "stock": [i for i in raw.get("stock") or [] if isinstance(i, str)] if isinstance(raw.get("stock"), list) else [],
            "tip_msg": {k: v for k, v in (raw.get("tip_msg") or {}).items() if _int(v)} if isinstance(raw.get("tip_msg"), dict) else {},
            "tips": [i for i in raw.get("tips") or [] if _int(i)] if isinstance(raw.get("tips"), list) else []}


def _rest(raw) -> dict:
    """Поле `rest`: повод → [день отказа, id записей], по которым автору нечего было дать (`REST_DAYS`)."""
    return {k: v for k, v in raw.items() if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str) and isinstance(v[1], list)
            and all(_int(i) for i in v[1])} if isinstance(raw, dict) else {}


def _same(raw) -> dict:
    """Поле `same`: сколько сообщений (`SAME_MAX`) ушло по записям до `top` включительно."""
    raw = raw if isinstance(raw, dict) else {}
    return {"top": _int(raw.get("top")), "n": _int(raw.get("n"))}


def _news(raw) -> dict:
    """Поле `news`: что уже смотрели и где лежит новость. Не сошлось хоть что-то — новости нет, `top` остаётся."""
    raw = raw if isinstance(raw, dict) else {}
    out = {"top": _int(raw.get("top"))}
    if raw.get("kind") in news.KINDS[:-1] and isinstance(raw.get("sum"), str) and all(_int(raw.get(k), -1) >= 0 for k in ("id", "from", "to")):
        out |= {k: raw[k] for k in ("id", "kind", "from", "to", "sum")} | {"sent": raw.get("sent") is True}
    return out


def _mood(raw) -> dict:
    """Поле `mood`: осторожный тон. `hard` — id трудных записей (таблица `heavy_entries` живёт неделю), `loss` — из них о потере; `better` — где
    человек написал, что стало лучше: это не трудная запись, но и не разговор о другом; `over` — время последней трудной записи, после которой
    человек перешёл к другому; `calm` — записи со словами из того же ряда, которые оказались о другом, {id: отпечаток}; `at` — когда завели."""
    raw = raw if isinstance(raw, dict) else {}
    calm = raw.get("calm")
    return {**{k: [i for i in raw.get(k) or [] if _int(i)] if isinstance(raw.get(k), list) else [] for k in ("hard", "loss", "better")},
            "calm": {k: v for k, v in calm.items() if isinstance(v, str)} if isinstance(calm, dict) else {},
            "over": raw.get("over") if _num(raw.get("over")) else 0, "at": raw.get("at") if _num(raw.get("at")) else None}


def take_deeper(db, now: float) -> bool:
    """п. 12: первый рассказ после вопроса-истории (за 24 ч) получает один вопрос вглубь. True — один раз."""
    st = load(db.get(STATE_KEY))
    d = st["deeper"]
    if not d or d.get("used") or not 0 <= now - d["at"] <= ANSWER_WINDOW:
        return False
    d["used"] = True
    db.set(STATE_KEY, st)
    return True


def close_person(db, message_id) -> str | None:
    """LOG-17: человек, которому предлагали «Сказать близким» сообщением `message_id` (любая его часть)."""
    return load(db.get(STATE_KEY))["close"].get(str(message_id))


def tip_asked(db, message_id) -> bool:
    """В этом сообщении первой был вопрос, пригодилось ли предложенное: ответ на него — с подсказкой `memory.HINT_TIP_REPLY`."""
    return str(message_id) in load(db.get(STATE_KEY))["tip_msg"]


def _months_between(a: str, b: str) -> int:
    ya, ma = (int(x) for x in a.split("-"))
    yb, mb = (int(x) for x in b.split("-"))
    return (yb - ya) * 12 + (mb - ma)


# --- планировщик ------------------------------------------------------------------------------

class Proactive:
    def __init__(self, cfg, db, tg, advisor, budget, clock: Callable[[], float] = time.time, dry: bool = False,
                 track: Callable[..., None] | None = None, off: Callable[[], bool] = lambda: False):
        self.cfg = cfg
        self.db = db
        self.tg = tg
        self.advisor = advisor
        self.budget = budget
        self.clock = clock
        self.dry = dry  # --dry-run: ничего не пишет и не шлёт
        self.persona = getattr(cfg, "persona", None) or OWNER  # LOG-26 этап 4: поводы и тексты по человеку
        self.t = texts.view(self.persona)
        self._hurts: dict[tuple[int, int], bool] = {}  # (запись, её текст) → трудная ли: разбор всего дневника дорог (`_hurt`)
        self.newcomer = None  # LOG-47: newcomer.Newcomer ящика — молчание до первой записи, его сообщения в общем счёте
        self.track = track  # LOG-58: обезличенные счётчики (`metrics.Metrics.track` человека)
        self.off = off  # выключатель для всех в админке (`control.first_off`): спрашиваем на каждом шаге
        self.kinds = PRIORITY
        self._grave: dict[int, tuple[int, bool]] = {}  # запись → (отпечаток, есть ли в ней слова о беде)
        self._banned: tuple = (None, None)  # (отпечаток записей, о чём просил не писать)
        self._failed: tuple[str, str] = ("", "")  # сегодняшний неудачный черновик: день, текст

    def _metric(self, kind: str, **props) -> None:
        if self.track is None or self.dry:
            return
        try:
            self.track(kind, **props)
        except Exception as e:
            log.warning("proactive: metric %s", type(e).__name__)

    # --- state ----------------------------------------------------------------------------------
    def state(self) -> dict:
        return load(self.db.get(STATE_KEY))

    def _update(self, fn: Callable[[dict], None]) -> None:
        """Синхронно: прочитать, поправить, записать (без `await` внутри — гонки с кнопками и откликом нет)."""
        if self.dry:
            return
        st = self.state()
        fn(st)
        self.db.set(STATE_KEY, st)

    def _local(self, ts: float) -> datetime:
        return datetime.fromtimestamp(ts, self.cfg.tz)

    def _day(self, ts: float) -> date:
        return self._local(ts).date()

    def _recent_created(self, now: float) -> list[float]:
        return [r["created"] for r in self.db.q(
            "SELECT created FROM entries WHERE source='tg' AND created >= ? ORDER BY created DESC LIMIT ?",
            now - HOUR_LOOKBACK_DAYS * life.DAY, HOUR_LAST_ENTRIES)]

    def usual_hour(self, now: float) -> int:
        return usual_hour(self._recent_created(now), self.cfg.tz)

    def _slot(self, now: float) -> dict:
        """п. 12: самый частый день недели записей за 60 дней и обычный час; мало записей — сегодня в 20:00."""
        rows = [r["created"] for r in self.db.q("SELECT created FROM entries WHERE source='tg' AND created >= ?",
                                                now - HOUR_LOOKBACK_DAYS * life.DAY)]
        if len(rows) < SLOT_MIN_ENTRIES:
            return {"weekday": self._day(now).weekday(), "hour": FALLBACK_HOUR}
        days = Counter(self._day(t).weekday() for t in rows)
        top = max(days.values())
        return {"weekday": min(d for d, n in days.items() if n == top), "hour": self.usual_hour(now)}

    def _init(self, now: float) -> None:
        def go(st):
            if st["slot"] is None:
                st["slot"] = self._slot(now)
            st["migrated"] = True  # до LOG-26 этап 5 здесь переносился ритм «В этот день»
            if st["v58"] is None:
                self._migrate58(st, now)
            self._keep_hard(st, now)
        self._update(go)

    def _keep_hard(self, st: dict, now: float) -> None:
        """Тяжёлые записи лёгкого слоя — в `mood`, пока таблицу не почистили. Первый раз — и последняя запись каждого тяжёлого дня.
        Удалённые записи забываем: их номер база может отдать новой."""
        mood = st["mood"]
        ids = {r["entry_id"] for r in self.db.q("SELECT entry_id FROM heavy_entries")}
        if mood["at"] is None:
            mood["at"] = now
            for day in (d for d, v in memory._severity(self.db).items() if v >= memory.HEAVY):
                row = self.db.one("SELECT max(id) AS id FROM entries WHERE source='tg' AND day=?", day)
                ids |= {row["id"]} if row["id"] else set()
        known = [*mood["hard"], *sorted(ids - set(mood["hard"]))][-MOOD_KEEP:]
        alive = {r["id"] for r in self.db.q(f"SELECT id FROM entries WHERE id IN ({','.join('?' * len(known))})", *known)} if known else set()
        mood["hard"] = [i for i in known if i in alive]
        for k in ("loss", "better"):
            mood[k] = [i for i in mood[k] if self.db.one("SELECT 1 FROM entries WHERE id=?", i)]
        st["news"]["top"] = min(st["news"]["top"], self._top_id())

    # --- осторожный тон ----------------------------------------------------------------------------------------
    def _mood_rows(self, st: dict) -> tuple[list, list, list]:
        """Записи после последнего перехода к другому (`mood.over`), новые сверху: трудные — [(время, о потере ли, запись)], из них те, где есть
        слова о беде, а модель их ещё не смотрела (сомнение — это «да»), и обычные записи человека. Записи импорта стоят по своему дню;
        старше срока уже при переносе — не в счёт."""
        mood, found, doubtful, plain = st["mood"], [], [], []
        heavy = set(mood["hard"]) | {r["entry_id"] for r in self.db.q("SELECT entry_id FROM heavy_entries")}
        rows = [(r["created"], r) for r in self.db.q(
            "SELECT id, day, time, text, created, source FROM entries WHERE source='tg' AND trim(text) != '' AND created > ?", mood["over"])]
        rows += [(at, r) for r in self.db.q("SELECT id, day, time, text, created, source FROM entries WHERE source='import' AND trim(text) != '' "
                                            "AND day >= date(created, 'unixepoch', ?)", f"-{LOSS_DAYS + 1} days")
                 if (at := self._written(r)) > mood["over"]]
        for at, r in sorted(rows, key=lambda x: (x[0], x[1]["id"]), reverse=True):
            key = hash(r["text"])
            if self._grave.get(r["id"], (None, False))[0] != key:
                self._grave[r["id"]] = key, value.grave(r["text"]) or memory.crisis_hint(r["text"])
            sure = r["id"] in heavy or self._grave[r["id"]][1] and memory.crisis_hint(r["text"])
            if not sure and r["id"] in mood["better"]:
                continue
            if not sure and (not self._grave[r["id"]][1] or mood["calm"].get(str(r["id"])) == news.mark_sum(r["text"])):
                if r["source"] == "tg":
                    plain.append(r)
                continue
            lost = r["id"] in mood["loss"] or value.loss(r["text"])
            if r["source"] == "import" and r["created"] - at >= (LOSS_DAYS if lost else IMPORT_HARD_DAYS) * life.DAY:
                continue
            found.append((at, lost, r))
            if not sure:
                doubtful.append(r)
        return found, doubtful, plain

    def _written(self, r) -> float:
        """Когда запись импорта сделана на самом деле: `created` у неё — время переноса."""
        try:
            return datetime.fromisoformat(f"{r['day']}T{r['time'] or '12:00'}").replace(tzinfo=self.cfg.tz).timestamp()
        except ValueError:
            return r["created"]

    def hard(self, st: dict | None = None) -> bool:
        """Осторожный тон: пишем только о самом человеке (`_cand_care`), без шуток, заданий и вопросов на знакомство. Кончается, когда человек сам
        перешёл к другому: `PLAIN_DAYS` дня подряд, когда он писал, — о другом (дни молчания не в счёт), а после потери — и не раньше
        `LOSS_DAYS` дней, после кризисной записи — `CRISIS_DAYS`."""
        st = st or self.state()
        found, _, plain = self._mood_rows(st)
        if not found:
            return False
        lost = max((at for at, loss, _ in found if loss), default=None)
        if lost is not None and self.clock() - lost < LOSS_DAYS * life.DAY:
            return True
        if any(memory.crisis_hint(r["text"]) and self.clock() - at < CRISIS_DAYS * life.DAY for at, _, r in found):
            return True  # рядом с кризисом всё как прежде: два спокойных дня его не отменяют
        last = max(at for at, _, _ in found)
        days = {self._day(r["created"]) for r in plain if r["created"] > last and r["id"] <= st["news"]["top"]}  # непрочитанная — ещё не обычная
        return len(days - {self._day(last)}) < PLAIN_DAYS

    def _raw(self, st: dict, now: float) -> tuple[str, float] | None:
        """Первые дни после беды (`RAW_DAYS`): («loss» — умер близкий, «acute» — стало резко хуже; когда). Нет — None."""
        rows = self._mood_rows(st)[0]
        for kind, found in (("loss", [at for at, lost, r in rows if lost and (r["id"] in st["mood"]["loss"] or value.fresh_loss(r["text"]))][-1:]),  # от первой записи о потере: похороны срока не продлевают
                            ("acute", [at for at, lost, r in rows if not lost and value.acute(r["text"])][:1])):
            if found and (self._day(now) - self._day(found[0])).days <= RAW_DAYS:
                return kind, found[0]
        return None

    def _unsettled(self, st: dict, now: float) -> bool:
        """Недавно была беда, а чем кончилась, человек не написал: и когда он уже говорит о другом, милая мелочь из прошлого может ранить.
        Раньше срока — только после записи, что стало лучше (`better`)."""
        ids = {*st["mood"]["hard"], *st["mood"]["loss"], *(r["entry_id"] for r in self.db.q("SELECT entry_id FROM heavy_entries"))}
        when = lambda found: max((self._written(r) if r["source"] == "import" else r["created"] for i in found  # noqa: E731
                                  if (r := self.db.one("SELECT day, time, created, source FROM entries WHERE id=?", i)) is not None), default=None)
        last, better = when(ids), when(set(st["mood"]["better"]) - ids)
        return last is not None and now - last < PAST_QUIET * life.DAY and (better is None or better <= last)

    def _deciding(self, st: dict, now: float) -> bool:
        """Сегодня или вчера у близкого что-то решалось (операция, ответ): до исхода верна не всякая мысль, поэтому — только простой вопрос о
        самом человеке. По словам записи и по сроку нити из неё."""
        today = self._day(now)
        for at, _, r in self._mood_rows(st)[0]:
            days = {self._day(at) + timedelta(days=n) for n in value.decides(r["text"])}
            for t in self.db.q("SELECT due, src FROM card WHERE kind='plan' AND state=? AND due IS NOT NULL", card.LIVE):
                if r["id"] in card.parse_src(t["src"]):
                    days.add(date.fromisoformat(t["due"]))
            if any(0 <= (today - d).days <= 1 for d in days):
                return True
        return False

    def _before(self, now: float) -> str:
        """Текст вчерашнего сообщения первой: тот же вопрос о самом человеке два дня подряд не уходит."""
        row = self.db.one("SELECT text, at FROM bot_msgs WHERE kind LIKE 'pro\\_%' ESCAPE '\\' AND text != '' ORDER BY at DESC, message_id DESC LIMIT 1")
        return row["text"] if row is not None and (self._day(now) - self._day(row["at"])).days <= 1 else ""

    def _lately(self, now: float) -> list[str]:
        """Тексты сообщений первой за последние `stock.AGAIN` дня, новые раньше; первый — вчерашний (`_before`), пустой, если вчера не писали."""
        rows = self.db.q("SELECT text, at FROM bot_msgs WHERE kind LIKE 'pro\\_%' ESCAPE '\\' AND text != '' AND at > ? ORDER BY at DESC, message_id DESC",
                         now - (stock.AGAIN + 1) * life.DAY)
        return [self._before(now)] + [r["text"] for r in rows if (self._day(now) - self._day(r["at"])).days < stock.AGAIN]

    def _troubled(self, st: dict) -> tuple[frozenset, frozenset]:
        """Кто назван в трудных записях: в осторожном тоне о них ни слова."""
        rows = [r["text"] for _, _, r in self._mood_rows(st)[0]]
        return (frozenset().union(*(value.kin(t) for t in rows)), frozenset().union(*(value.names(t) for t in rows)))

    def _floor(self, st: dict | None = None) -> float:
        """Человек перешёл к другому — по записям до этого момента (и ни по чему, что из них выведено) первой больше не пишем. 0 — не было."""
        st = st or self.state()
        return max([st["mood"]["over"]] + [at for at, _, _ in self._mood_rows(st)[0]])

    def _end_hard(self) -> None:
        """Человек перешёл к другому — запоминаем: осторожный тон вернёт только новая трудная запись."""
        st = self.state()
        found, doubtful, _ = self._mood_rows(st)
        if found and not self.hard(st):
            self._update(lambda s: s["mood"].update(over=max(at for at, _, _ in found), hard=[
                *s["mood"]["hard"], *(r["id"] for r in doubtful if r["id"] not in s["mood"]["hard"])][-MOOD_KEEP:]))

    def _later(self, rows, floor: float | None = None) -> list:
        """Строки памяти, выведенные из записей человека после `_floor`; трудных записей не было — все."""
        floor = self._floor() if floor is None else floor
        if not floor:
            return list(rows)
        new = {r["id"] for r in self.db.q("SELECT id FROM entries WHERE source='tg' AND created > ?", floor)}
        return [r for r in rows if r["entry_id"] in new]

    def _recent_rows(self, rows, now: float) -> list:
        """Строки памяти, выведенные из записей последних дней: что у человека сейчас, по старой записи не судим."""
        new = {r["id"] for r in self._said(now - HOT_DAYS * life.DAY, limit=1000)}
        return [r for r in self._later(rows) if r["entry_id"] in new]

    def _later_rows(self, c: Cand) -> list:
        """Записи человека, сделанные после самой ранней из тех, на которые опирается повод, кроме самих этих: дело могло измениться."""
        ids = self._source_ids(c, earlier=False)
        about = [c.data["news"]["id"]] if c.data.get("news") else ids  # прежние записи при новости — только для сравнения
        marks_ = ",".join("?" * len(about))
        since = self.db.one(f"SELECT min(created) AS t FROM entries WHERE id IN ({marks_})", *about)["t"] if about else None
        return [] if since is None else [r for r in self.db.q(
            "SELECT id, day, time, text, created FROM entries WHERE source='tg' AND created > ? AND trim(text) != '' ORDER BY created, id",
            since) if r["id"] not in ids]

    @staticmethod
    def _dated(rows) -> list[str]:
        rows = rows[-LATER_ROWS:]
        return [f"{r['day']} {r['time']}\n{t}" for r, t in zip(rows, fit_texts([r["text"].strip() for r in rows], LATER_CHARS))]

    def _names_lost(self, text: str) -> bool:
        """В тексте назван тот, о чьей потере человек писал: первой о нём не напоминаем."""
        mood = self.state()["mood"]
        for i in mood["hard"]:
            row = self.db.entry(i)
            lost = row["text"] if row is not None and (i in mood["loss"] or value.loss(row["text"])) else ""
            if lost and (value.kin(lost) & value.kin(text) or any(value.named(text, n) for n in value.names(lost))
                         or any(value.named(lost, n) for n in value.names(text))):
                return True
        return False

    def _migrate58(self, st: dict, now: float) -> None:
        """LOG-58: человек был до выкладки — первый вечер и письмо недели не догоняются, а «то, что
        занимает» ждёт новой записи. Серии сообщений после выкладки нет."""
        st["v58"] = now
        first = self.first_at()
        if first is None:
            return
        st["first"] = st["first"] or now - first > FIRST_AFTER
        st["week1"] = st["week1"] or (self._day(now) - self._day(first)).days > WEEK1_DAYS[0]
        if now - first > FIRST_AFTER:
            st["hot_id"] = self._top_id()

    # --- человек: первая запись, последнее слово, окна (LOG-58) -------------------------------------------------
    def first_at(self) -> float | None:
        return self.db.one("SELECT min(created) AS t FROM entries WHERE source='tg'")["t"]

    def _last_entry(self) -> float | None:
        return self.db.one("SELECT max(created) AS t FROM entries WHERE source='tg'")["t"]

    def _top_id(self) -> int:
        return self.db.one("SELECT max(id) AS id FROM entries WHERE source='tg'")["id"] or 0

    def day_n(self, now: float) -> int:
        """Который день знакомства: 0 — день первой записи. Записей нет — −1."""
        first = self.first_at()
        return -1 if first is None else (self._day(now) - self._day(first)).days

    def _day_start(self, now: float) -> float:
        return datetime.combine(self._day(now), datetime.min.time(), self.cfg.tz).timestamp()

    def _room_mode(self, now: float) -> bool:
        """LOG-89: третья неделя знакомства, и он сам говорил не меньше `ROOM_DAYS` из последних семи дней."""
        if not first21.ROOM_DAY[0] <= self.day_n(now) <= first21.ROOM_DAY[1]:
            return False
        today = self._day(now)
        rows = self.db.q("SELECT created FROM entries WHERE source='tg' AND created >= ?", now - 9 * life.DAY)
        return len({(today - self._day(r["created"])).days for r in rows} & set(range(1, 8))) >= first21.ROOM_DAYS

    def wrote_first(self, now: float, st: dict | None = None) -> bool | None:
        """Сегодня он написал раньше, чем vetka написала первой: True; vetka раньше — False; сам сегодня не писал — None."""
        start = self._day_start(now)
        his = self.db.one("SELECT min(created) AS t FROM entries WHERE source='tg' AND created >= ?", start)["t"]
        if his is None:
            return None
        mine = [t for t, _, _ in self._history(st or self.state()) if t >= start]
        return not mine or his < min(mine)

    def last_word(self, st: dict) -> float | None:
        """Последний отклик человека: запись, любое сообщение или нажатие кнопки (`last_contact`), реакция. Записей ещё нет — None."""
        last = self._last_entry()
        return None if last is None else max(last, st["word_at"] or 0, self.db.get("last_contact") or 0)

    def _history(self, st: dict) -> list[tuple[float, bool, bool]]:
        """Все сообщения первой, старые сверху: (время, кончается вопросом, важное событие)."""
        out = [(x["at"], x.get("q") is True, x.get("over") is True) for x in st["sent"]]
        if self.newcomer is not None:
            asked = set(self.newcomer.asked_times())
            out += [(t, t in asked, False) for t in self.newcomer.sent_times()]
        return sorted(out)

    def windows(self, now: float, st: dict) -> list[tuple[int, int]]:
        """Окна этого человека сегодня. Без данных — вечер, как раньше. LOG-89: час, который он назвал сам (`first21`), — его окно;
        на третьей неделе тому, кто говорит почти каждый день, окна на `ROOM_SHIFT` час позже."""
        rows = [r["created"] for r in self.db.q("SELECT created FROM entries WHERE source='tg' AND created >= ?",
                                                now - rhythm.LOOKBACK_DAYS * life.DAY)]
        if not rows and self.first_at() is not None:
            rows = [self._last_entry()]
        hour, hi = first21.state(self.db)["hour"], life.WINDOW_HOURS[1]
        wins = [(hour, min(hour + rhythm.WINDOW_AFTER, hi))] if hour is not None else \
            rhythm.windows(rows, self.cfg.tz, now, [t for t, _, _ in self._history(st)]) or [(FALLBACK_HOUR - 1, hi)]
        if self._room_mode(now):  # LOG-89: третья неделя, говорит почти каждый день — на час позже, чтобы успел написать первым
            wins = [(min(a + first21.ROOM_SHIFT, hi - 1), min(b + first21.ROOM_SHIFT, hi)) for a, b in wins]
        return wins

    def ask_ok(self, st: dict) -> bool:
        """Можно ли закончить лёгким вопросом: подошла его очередь, и она не занята возвратом к предложенному (`_tip`)."""
        return self._turn(st) and self._tip(self.clock(), st) is None

    def _turn(self, st: dict) -> bool:
        """Очередь лёгкого вопроса: последние `EASY_RUN` сообщений (без важных событий) были не только такими вопросами."""
        return self._moves(st)[-EASY_RUN:] != ["easy"] * EASY_RUN

    def think_ok(self, st: dict) -> bool:
        """Можно ли вопрос, над которым надо подумать: не два сообщения подряд, и ответа не ждёт возврат к предложенному."""
        return self._moves(st)[-1:] != ["think"] and self._tip(self.clock(), st) is None

    def _moves(self, st: dict) -> list[str]:
        """Чем кончались сообщения первой, старые раньше, без важных событий: easy — лёгкий вопрос, think — вопрос, над которым надо подумать,
        "" — не вопрос или вопрос внутри другой пользы (его прежнее решение, связь)."""
        out = [(x["at"], "think" if x.get("way") in ("think", "question") else "" if x.get("way") in ("decision", "link", *TASK_WAYS) else "easy")
               if x.get("q") is True else (x["at"], "") for x in st["sent"] if x.get("over") is not True]
        if self.newcomer is not None:
            asked = set(self.newcomer.asked_times())
            out += [(t, "easy" if t in asked else "") for t in self.newcomer.sent_times()]
        return [move for _, move in sorted(out)]

    def silence(self, st: dict, now: float) -> float:
        word = self.last_word(st)
        return 0 if word is None else now - word

    def _quiet_days(self, st: dict, now: float) -> bool:
        """Третий календарный день без единого отклика или дольше: ответа не просим."""
        word = self.last_word(st)
        return word is not None and (self._day(now) - self._day(word)).days >= OLD_DAYS

    def _records_old(self, now: float) -> bool:
        """Третий календарный день без записей или дольше, хотя человек, может быть, и отзывался. По дням, а не по часам: иначе
        на третий день утром ещё сочиняли бы по старому."""
        last = self._last_entry()
        return last is None or (self._day(now) - self._day(last)).days >= OLD_DAYS

    # --- откат (п. 7) ----------------------------------------------------------------------------
    def answered(self, msg: int, at: float) -> bool:
        """Ответ 1: reply или реакция на сообщение (`bot_msgs.answered`) или любая запись владельца за 24 ч после него."""
        row = self.db.one("SELECT answered FROM bot_msgs WHERE message_id=?", msg)
        if row is not None and row["answered"]:
            return True
        return self.db.one("SELECT 1 FROM entries WHERE source='tg' AND created > ? AND created <= ?",
                           at, at + ANSWER_WINDOW) is not None

    def _verdicts(self, now: float) -> None:
        verdicts = [(p, self.answered(p["msg"], p["at"])) for p in self.state()["pending"]
                    if now - p["at"] >= ANSWER_WINDOW]
        if not verdicts:
            return

        def go(st):
            done = {(p["kind"], p["msg"]) for p, _ in verdicts}
            st["pending"] = [p for p in st["pending"] if (p["kind"], p["msg"]) not in done]
            for p, ok in verdicts:
                t = st["types"][p["kind"]]
                if ok:
                    t.update(miss=0, factor=1)
                    continue
                if p.get("q") is False:  # LOG-58: мысль без вопроса ответа не ждала
                    continue
                t["miss"] += 1
                if t["miss"] >= MISS_HALF:
                    t["factor"] = 2
        self._update(go)
        if not self.dry:
            for p, ok in verdicts:  # LOG-17 п. 3: пропуск сообщения первым — вес его хода вниз
                self._metric("first_reply", step=p["kind"], outcome="yes" if ok else "no")
                if not ok and p.get("q") is not False:
                    memory.react(self.db, p.get("move"), "skipped")

    # --- когда можно -------------------------------------------------------------------------------
    def quiet_reason(self, now: float, st: dict | None = None) -> str | None:
        """Почему сейчас нельзя писать первым никому и ничего: выключено в админке, рубильник, ночь, просьба не писать, бот заблокирован, идущий
        разговор. None — можно."""
        st = st or self.state()
        if self.off():
            return "off"
        if switch_warning(now, self.db.get("last_contact"), self.db.get("switch") or {}):
            return "switch"
        if not life.in_window(now, self.cfg.tz):
            return "window"
        last = self._last_entry()
        if st["stop_at"] is not None and (last is None or last <= st["stop_at"]):
            return "stopped"
        if st["blocked_at"] is not None and max(last or 0, self.db.get("last_contact") or 0) <= st["blocked_at"]:
            return "blocked"
        if last is not None and 0 <= now - last < (TALKING_LATE if self._local(now).hour >= LATE_HOUR else TALKING):
            return "talking"
        return None

    def _moment(self, c: Cand | None, now: float, st: dict) -> str | None:
        """Подходит ли час этому поводу: окно человека, а после последнего окна — до конца дня, чтобы день не остался пустым.
        Первый вечер идёт по своим часам. `c=None` — обычный повод."""
        if c is not None and c.kind == "first":
            return None
        if c is not None and c.data.get("phase") == "talk":  # LOG-89: своё время — за пару часов до разговора, не окно человека
            return None if c.data["from"] <= now < c.data["until"] else "hour"
        wins = self.windows(now, st)
        return None if rhythm.in_window(now, self.cfg.tz, wins) or self._local(now).hour >= max(b for _, b in wins) else "hour"

    def _room(self, st: dict, now: float, over: bool = False, firm: bool = False) -> bool:
        """Есть ли место сообщению первой: одно в день. Кто раньше выбрал реже — в пределах своей частоты, не подряд; важное событие
        (`over`) ждать промежутка не обязано."""
        week, day = self.counts(st, now)
        if day >= DAY_MAX:
            return False
        if not self._rhythm_ok(st, now, firm=over or firm or self.hard(st)):
            return False
        cap = PACE_WEEK.get(st["pace"])
        if cap is None:
            return True
        last = max((t for t, _, _ in self._history(st)), default=None)
        return week < cap and (over or last is None or (self._day(now) - self._day(last)).days >= 7 // cap)

    def _rhythm_ok(self, st: dict, now: float, firm: bool = False) -> bool:
        """Подходит ли день тому, кто молчит: 1-й, 3-й и 7-й (LOG-89; до него — дни 1–7 подряд), потом 10-й, 13-й, 20-й — и тишина
        до нового отклика. `firm` (важное событие, фаза плана, `FIXED`, `hard`) — первая неделя по-прежнему подряд."""
        word = self.last_word(st)
        if word is None:
            return True
        day = (self._day(now) - self._day(word)).days
        if day <= QUIET_DAILY:
            return firm or day == 0 or day in QUIET_FIRST
        mine = [t for t, _, _ in self._history(st)] + [st["quiet_at"] or 0]  # день, когда было нечего сказать, ритма не сдвигает
        last = max(((self._day(t) - self._day(word)).days for t in mine if t > word), default=0)
        if day <= QUIET_RARE:
            return day - last >= QUIET_GAP
        return day <= QUIET_END and last <= QUIET_RARE and day - last >= QUIET_LAST_GAP

    def cold_ok(self, now: float, ask: bool) -> bool:
        """Можно ли сейчас одно обычное сообщение первой — для `newcomer` (вопрос «чего не хватает», посмертие)."""
        st = self.state()
        return (self.quiet_reason(now, st) is None and self._moment(None, now, st) is None and not self.hard(st)
                and self.silence(st, now) < SILENT_FROM and self._room(st, now) and (not ask or self.ask_ok(st)))

    def service_ok(self, now: float, ask: bool) -> bool:
        """Можно ли сейчас служебное сообщение первых дней (`newcomer`): оно приходит вслед за записью человека и занимает место
        дня, поэтому не чаще раза в `SERVICE_EVERY` и не в день первого сообщения по делу."""
        st = self.state()
        first = self.first_at()
        mine = max(self.newcomer.sent_times(), default=None) if self.newcomer is not None else None
        return (not self.off() and self._room(st, now) and not self.hard(st) and (not ask or self.ask_ok(st))
                and (mine is None or (self._day(now) - self._day(mine)).days >= SERVICE_EVERY)
                and (st["first"] or first is None or now - first > FIRST_UNTIL))

    def heard(self, now: float) -> None:
        """Человек ответил кнопкой под служебным сообщением: это его слово, как и под сообщением первой."""
        self._update(lambda st: st.update(word_at=now))

    def counts(self, st: dict, now: float) -> tuple[int, int]:
        """(за 7 суток, за сегодня): все сообщения первой, с важными событиями и первыми днями."""
        today = self._day(now)
        mine = [t for t, _, _ in self._history(st)]
        return (sum(now - t < 7 * 86400 for t in mine), sum(self._day(t) == today for t in mine))

    def _gap_ok(self, kind: str, st: dict, now: float) -> bool:
        if kind in NO_GAP:  # свои правила в кандидатах: слот недели, месяц, один раз
            return True
        t = st["types"][kind]
        last = t["last_at"]
        if kind == "finding" and st["finding_at"] is not None:  # п. 9: поиск без сильной находки тоже раз в неделю
            last = st["finding_at"] if last is None else max(last, st["finding_at"])
        if kind == "insight" and st["insight_at"] is not None and \
                (self._day(now) - self._day(st["insight_at"])).days < INSIGHT_TRY_DAYS:
            return False
        if last is None:
            return True
        gap = BASE_GAP_DAYS[kind] * t["factor"]
        return (self._day(now) - self._day(last)).days >= gap

    def allowed(self, cands: list[Cand], st: dict, now: float) -> list[Cand]:
        """Отбор по месту дня, очереди вопроса, интервалу вида (откат) и порогу 80 % (кроме важного события)."""
        over80 = self.budget.spent() > self.budget.cap * BUDGET_SHARE
        ask = self.ask_ok(st)
        out = []
        for c in cands:
            if not self._room(st, now, c.over, firm=c.kind in FIXED or bool(c.data.get("phase"))):
                continue
            if not ask and c.kind in ASKING and c.kind not in FIXED:
                continue  # LOG-58: очередь вопроса не подошла; обычное событие — полезным к нему, без вопроса; о чём договорились — всегда
            if st["skip"].get(c.kind) == self._day(now).isoformat():
                continue
            if not c.data.get("phase") and not self._gap_ok(c.kind, st, now):
                continue
            if self._resting(c, st, now):
                continue
            if over80 and not c.over and c.kind != "portrait":
                continue  # отчёт о портрете выше 80 % уходит запасным текстом (LOG-17, допущение 8)
            out.append(c)
        return out

    def _order(self, st: dict, now: float) -> tuple[str, ...]:
        """Порядок поводов. Последние `DAILY_RUN` сообщений были о том, что занимает, — общие вопросы раньше них.
        Иначе, пока человеку трудно, мысль по его записям раньше вопросов о прошлом; после тяжёлой записи — всегда так."""
        rest = tuple(k for k in self.kinds if k not in DAILY)
        last = [x["kind"] for x in st["sent"]][-DAILY_RUN:]
        if len(last) == DAILY_RUN and all(k in DAILY for k in last) and not self._no_tip(now):
            return rest + DAILY
        if not self._trouble(now):
            return self.kinds
        return tuple(k for k in rest if k not in GENERAL) + DAILY + GENERAL

    # --- кандидаты (только чтение) -------------------------------------------------------------------
    def candidates(self, now: float, st: dict | None = None) -> list[Cand]:
        st = st or self.state()
        today = self._day(now)
        out = []
        if self.hard(st):
            c = self._cand_care(now, today, st)
            return [c] if c is not None else []
        if self._crisis_near(now):
            return []
        fresh = self._fresh_news(now, st) is not None
        silent = self.silence(st, now)
        old = self._records_old(now)
        for kind in self._order(st, now):
            if fresh and kind in PAST_KINDS:
                continue  # у человека новость, о ней ещё не написали: прежнее подождёт
            if old and kind not in (*OLD_KINDS, "back", "event", *FIXED):
                continue  # о замолчавшем мы знаем только старое: ему — последнее, что известно, давняя спокойная история и то, о чём договорились
            if kind == "past" and not old:
                continue  # пока есть свежие записи, они важнее: давняя история — после строки о них (`_from_stock`, LOG-81)
            if kind in GENERAL and silent >= GENERAL_FRESH:
                continue  # тому, кто замолчал, общий вопрос не к месту
            c = getattr(self, f"_cand_{kind}")(now, today, st)
            if c is not None and not (old and kind == "event" and not c.data.get("phase") and not c.data.get("return")):
                out.append(c)
        # день плана важнее всего; потом новость; тема, о которой на этой неделе уже писали, — после остальных. Вопрос «как прошло» о деле без срока уступает тому, что
        # занимает: мысль, которая не отпускает, ждёт приёма, а не вопроса
        late = lambda c: c.data.get("stale") or c.kind == "event" and not c.over and not c.data.get("return")  # noqa: E731
        return sorted(out, key=lambda c: -1 if c.data.get("phase") else 0 if c.kind == "first" and fresh else 1 if c.data.get("news") else 3 if late(c) else 2)

    async def _read_news(self, now: float) -> bool:
        """Появились записи, которых ещё не смотрели: не тяжёлое ли время, а если нет — есть ли в них хорошее или перемена (`news.read`, один
        вызов на запись). Новостью не станет запись тяжёлая, кризисная, о потере, о больной теме и убранная самим человеком. Заодно
        смотрим прежние записи, о которых по словам судить нельзя. → прочитано ли: сбой модели тона не меняет, попробуем позже (`tick`)."""
        st, top, last = self.state(), self._top_id(), self._last_entry()
        if last is None or now - last >= SILENT_FROM:
            return True
        seen, earlier = st["news"]["top"], self._mood_rows(st)[1][:MOOD_OLD]
        rows = []
        if top > seen:
            since = last - NEWS_HOURS * 3600
            rows = [r for r in self._said(0, limit=MOOD_ROWS) if r["id"] > (seen or st["hot_id"]) or r["created"] >= since and r["id"] > st["hot_id"]]
        ids = {r["id"] for r in rows}
        earlier = [r for r in earlier[::-1] if r["id"] not in ids]
        found, marks_ = None, {}
        if rows or earlier:
            try:
                found, marks_ = await news.read(self.advisor, rows, earlier)
            except Exception as e:  # бюджет, сеть, JSON
                log.warning("proactive: news: %s", type(e).__name__)
                return False
        heavy = {r["entry_id"] for r in self.db.q("SELECT entry_id FROM heavy_entries")} | set(st["mood"]["hard"])
        texts_ = {r["id"]: r["text"] for r in (*earlier, *rows)}
        better = {i for i, m in marks_.items() if m == "better" and i not in heavy and not (  # рядом с хорошим — потеря или «хуже»: рано радоваться
            memory.crisis_hint(texts_[i]) or value.loss(texts_[i]) or value.worse(texts_[i]))}
        sore = memory.sore_people(self.db)
        told = {r["id"] for r in [r for r in rows if r["created"] >= last - NEWS_HOURS * 3600][-NEWS_ROWS:]
                if r["id"] > st["hot_id"] and marks_[r["id"]] == "calm" and r["id"] not in heavy and not memory.crisis_hint(r["text"])
                and not value.loss(r["text"]) and not memory.mentions(r["text"], sore) and not value.put_away(r["text"])}

        def go(st):
            mood, good = st["mood"], found if found and found["id"] in told else None
            mood["hard"] = [*mood["hard"], *(i for i, m in marks_.items() if i not in mood["hard"] and m != "calm" and i not in better)][-MOOD_KEEP:]
            mood["better"] = [*mood["better"], *(i for i in better if i not in mood["better"])][-MOOD_KEEP:]
            mood["loss"] = [*mood["loss"], *(i for i, m in marks_.items() if m == "loss" and i not in mood["loss"])][-MOOD_KEEP:]
            mood["calm"] |= {str(i): news.mark_sum(texts_[i]) for i, m in marks_.items() if m == "calm" and value.grave(texts_[i])}
            if rows:
                same = good is not None and st["news"].get("id") == good["id"]  # о новости этой записи могли уже написать
                st["news"] = {"top": top, **({**good, "sent": same and st["news"].get("sent") is True} if good else {})}
        self._update(go)
        return True

    def _fresh_news(self, now: float, st: dict) -> dict | None:
        """Новость, о которой первой ещё не писали: `{"id", "kind", "quote"}`. Нет, устарела, запись исправили или удалили, тон
        осторожный — None. После двух лёгких вопросов подряд — тоже: о новости просится третий, а нужна другая польза."""
        if self._records_old(now) or self.hard(st) or not self._turn(st):
            return None
        n = st["news"]
        if "id" not in n or n["sent"]:
            return None
        row = self.db.entry(n["id"])
        words = news.quote(self.db, n)
        if words is None or now - row["created"] > HOT_DAYS * life.DAY or not self._known([row], now):
            return None
        return {"id": n["id"], "kind": n["kind"], "quote": words}

    def _known(self, rows, now: float) -> list:
        """Записи не о здоровье и не о том из родных, кто болел и о ком с тех пор ничего не слышно: о больном первой не сочиняем. Из
        трудных дней и раньше них — ни одной (`_floor`), и ни одной о том, кого человек потерял."""
        floor = self._floor()
        h = memory.health(self.db, now)
        people = h.kin if h is not None else frozenset()
        ban = self._ban()
        return [r for r in rows if r["created"] > floor and not (value.sick(r["text"]) or value.kin(r["text"]) & people or self._names_lost(r["text"])
                                                                  or value.is_banned(r["text"], ban))]

    def _ban(self) -> tuple:
        """О чём человек просил не писать: ни поводом, ни в тексте этого нет."""
        mark = tuple(self.db.one("SELECT count(*), max(id), total(length(text)) FROM entries"))
        if self._banned[0] != mark:
            self._banned = mark, value.ban([r["text"] for r in self.db.q("SELECT text FROM entries WHERE source IN ('tg', 'import') AND trim(text) != ''")])
        return self._banned[1]

    def _topic_ok(self, rows, now: float, st: dict) -> list:
        """Записи о делах, к которым можно вернуться: об этом же деле первой писали меньше `TOPIC_TIMES` раз после последней записи о нём и не
        позже чем `TOPIC_GAP` дня назад."""
        seen = [(at, r["text"]) for i, at in st["used"] if (r := self.db.entry(i)) is not None] + [(at, t) for t, at in self._firsts()]
        said = self._said(now - BACK_DAYS * life.DAY, limit=500)

        def ok(row) -> bool:
            heard = max([r["created"] for r in said if r["id"] == row["id"] or _same_matter(r["text"], row["text"])], default=row["created"])
            days = {self._day(at) for at, text in seen if at > heard and (text == row["text"] or _same_matter(text, row["text"]))}
            return len(days) < TOPIC_TIMES and all((self._day(now) - d).days >= TOPIC_GAP for d in days)
        return [r for r in rows if ok(r)]

    def _planned(self) -> set[int]:
        """Записи о планах, чей день ещё впереди: спрашивать о них, чем кончилось, рано."""
        today = self._day(self.clock()).isoformat()
        out: set[int] = set()
        for r in self.db.q("SELECT src FROM card WHERE kind='plan' AND state=? AND due IS NOT NULL AND due >= ?", card.LIVE, today):
            out.update(card.parse_src(r["src"]))
        return out

    def _new_topics(self, rows, now: float) -> list:
        """Записи не о том, о чём первой уже писали на этой неделе."""
        week = self._week(now)
        return [r for r in rows if not any(_same_matter(r["text"], t) for t in week)]

    # --- LOG-58: первый вечер, то, что занимает, письмо недели, взгляд со стороны, мысль дня, «помогло ли» -----------------
    def _said(self, since: float, until: float | None = None, limit: int = 12) -> list:
        """Записи человека за срок, старые сверху (последние `limit`)."""
        rows = self.db.q("SELECT id, day, time, text, created FROM entries WHERE source='tg' AND created >= ? AND created <= ? "
                         "AND trim(text) != '' ORDER BY created DESC, id DESC LIMIT ?", since,
                         self.clock() if until is None else until, limit)
        return rows[::-1]

    def _alarm(self, rows) -> bool:
        """Среди записей есть кризисная: первой об этом не пишем, действуют кризисные правила."""
        return any(memory.crisis_hint(r["text"]) for r in rows)

    def _no_tip(self, now: float) -> bool:
        """Сегодня или вчера была тяжёлая запись: сообщение первой — без совета."""
        today = self._day(now)
        return memory.heavy_today(self.db, today) or memory.heavy_today(self.db, today - timedelta(days=1))

    def _cand_first(self, now, today, st) -> Cand | None:
        first = self.first_at()
        if st["first"] or first is None or not FIRST_AFTER <= now - first <= FIRST_UNTIL:
            return None
        if self._day(first) != today and self._local(now).hour < max(
                life.WINDOW_HOURS[0], min(self._local(first).hour, life.WINDOW_HOURS[1]) - rhythm.WINDOW_BEFORE):
            return None  # запись была вечером: на следующий день, к её часу
        rows = self._said(first)
        if not rows or self._alarm(rows) or memory.heavy_today(self.db, today) or memory.heavy_today(self.db, self._day(first)):
            return None  # тяжёлый первый день: поддержка уже была в ответе
        rows = self._known(rows, now)
        if not rows:
            return None
        return Cand("first", rows[0]["id"], data={"entries": rows})

    def _cand_now(self, now, today, st) -> Cand | None:
        n = self.day_n(now)
        if n < 1 or self._top_id() <= st["hot_id"]:
            return None  # по этим записям уже писали или пробовали
        rows = self._said(now - HOT_DAYS * life.DAY)
        if not rows or self._alarm(rows):
            return None
        rows = self._known(self._fresh(rows), now)
        if not rows:
            return None
        found = self._fresh_news(now, st)
        if found is not None:
            mine = [r for r in rows if r["id"] == found["id"]]
            return Cand("now", found["id"], data={"entries": mine, "mode": "news", "news": found, "top": self._top_id()}) if mine else None
        new = self._new_topics(rows, now)
        rows, stale = new or rows, not new
        sore = memory.sore_people(self.db)
        threads = [t["text"] for t in self._later(memory.open_threads(self.db))
                   if not memory.is_return_thread(t["text"]) and not memory.mentions(t["text"], sore)]
        mode = "good" if self._calm("now", rows, now) else "hot"
        return Cand("now", rows[-1]["id"], data={"entries": rows, "mode": mode, "threads": threads, "stale": stale, "top": self._top_id()})

    def _last_day(self, rows) -> list:
        """Записи последнего дня, когда человек писал."""
        return [r for r in rows if r["day"] == rows[-1]["day"]] if rows else []

    def _again_ok(self, kind: str, st: dict) -> bool:
        """По этим записям ещё не писали `SAME_MAX` раз."""
        return st["same"]["top"] != self._top_id() or st["same"]["n"] < SAME_MAX[kind]

    def _cand_care(self, now, today, st) -> Cand | None:
        """Осторожный тон: продолжить разговор о самом человеке. Последний раз он говорил о другом — идём за ним: повод только из записей того дня,
        прежнюю тему модель не видит. Замолчал — по последнему, что сказал, до `SAME_MAX` раз; дальше вопрос о нём самом (`_from_stock`)."""
        first = self.first_at()
        if first is None or self._crisis_near(now) or not self._again_ok("care", st) or not st["first"] and now - first < FIRST_AFTER:
            return None
        if self._deciding(st, now):
            return None
        said = self._said(0, limit=CARE_ROWS)
        rows = self._last_day(said)
        if not rows or self._alarm(said[-CARE_ROWS // 2:]) or said[-1]["id"] in moments.asked_about(self.db):  # LOG-90 п. 9
            return None
        hard = {r["id"] for _, _, r in self._mood_rows(st)[0]} | set(st["mood"]["better"])
        other = not any(r["id"] in hard for r in rows)
        edge = rows[0]["created"] - CARE_DAYS * life.DAY  # к последнему дню — то же из дней перед ним: трудное к трудному, другое к другому
        last_hard = max((r["created"] for r in said if r["id"] in hard), default=0)
        rows = [r for r in said if r["created"] >= edge and (r["created"] > last_hard if other else r["id"] in hard or r in rows)
                and not value.put_away(r["text"]) and not memory.crisis_hint(r["text"]) and r["id"] not in moments.asked_about(self.db)]
        return Cand("care", rows[-1]["id"], data={"entries": rows, "mode": "other" if other else "same", "top": self._top_id()}) if rows else None

    def _cand_last(self, now, today, st) -> Cand | None:
        """Человек молчит: последнее, что мы знаем, — в прошедшем времени, до `SAME_MAX` раз, каждый раз о другом. О больном, ссоре и том, что он
        убрал, — нет."""
        if not self._records_old(now) or not self._again_ok("last", st):
            return None
        ahead = self._planned()
        rows = [r for r in self._topic_ok(self._stories((self._last_entry() or now) - LAST_DAYS * life.DAY, now), now, st) if r["id"] not in ahead]
        return Cand("last", rows[-1]["id"], data={"entries": rows, "top": self._top_id()}) if rows else None

    def _cand_line(self, now, today, st, simple: bool = False, must: bool = False) -> Cand | None:
        """Полезного сегодня не вышло: короткая строка о его же истории — чем кончилось дело или лёгкий вопрос о последней записи (LOG-81).
        `simple` — и по давним записям, и тому, кто замолчал. `must` — молчать уже нельзя: тема может и повториться, и «слабо» проверка прощает."""
        if self.hard(st) or self._crisis_near(now) or not simple and self._records_old(now):
            return None
        rows = self._stories((self._last_entry() or now) - BACK_DAYS * life.DAY if simple else now - LINE_DAYS * life.DAY, now)
        rows = rows if must else self._topic_ok(rows, now, st)
        return Cand("line", rows[-1]["id"], data={"entries": rows, "simple": must}) if rows else None

    def _cand_good(self, now, today, st) -> Cand | None:
        """LOG-90 п. 5: вместо общего вопроса — о хорошем или намеченном из его же записей."""
        if self.hard(st) or self._crisis_near(now):
            return None
        rows = [r for r in self._stories((self._last_entry() or now) - BACK_DAYS * life.DAY, now)
                if warm.found("good", r["text"]) or warm.found("planned", r["text"])]
        return Cand("line", rows[-1]["id"], data={"entries": rows[-3:], "good": True}) if rows else None

    def _cand_back(self, now, today, st) -> Cand | None:
        """Новых записей нет, а прежнее не закрыто: мысль, сомнение, отложенный разговор. Возвращаемся с пользой, а не с вопросом «как дела с
        этим»; как с этим сейчас, неизвестно. Всё, о чём первой не пишут, — мимо: болезнь, потеря, ссора, расставание, деньги, тяжёлые дни,
        убранное и то, о чём просил не писать. Новому человеку — ещё и помощь начать, из его же слов."""
        last, first = self._last_entry(), self.first_at()
        if last is None or not st["first"] and now - first <= FIRST_UNTIL or self._crisis_near(now) or not self._records_old(now) and self._cand_now(now, today, st) is not None:
            return None  # по свежей записи сначала `now`
        sev = memory._severity(self.db)
        stories = [r for r in self._stories(last - BACK_DAYS * life.DAY, now) if sev.get(r["day"], 0) < memory.HEAVY and not value.own_death(r["text"])
                   and not memory.crisis_hint(r["text"])]
        ahead = self._planned()
        rows = [r for r in self._topic_ok(stories, now, st) if r["id"] not in ahead][-BACK_ROWS:]
        start = self._may_start(st, now)
        if not rows and not start:
            return None
        return Cand("back", (rows or stories)[-1]["id"], data={"entries": rows or stories[-BACK_ROWS:], "start": start, "only_start": not rows}) if stories else None

    def _may_start(self, st: dict, now: float) -> bool:
        """Помощь начать: записей всего одна-три, первая — недавно, переноса дневника не было; не два дня подряд и не больше `START_MAX` раз."""
        n = self.db.one("SELECT count(*) AS n, sum(source='import') AS old FROM entries WHERE trim(text) != ''")
        ways = [x.get("way") for x in st["sent"]]
        return n["n"] <= NEW_ENTRIES and self.day_n(now) < NEW_DAYS and not n["old"] and ways.count("start") < START_MAX and not (
            ways[-1:] == ["start"] and (self._day(now) - self._day(st["sent"][-1]["at"])).days <= 1)

    def _cand_start(self, now, st) -> Cand | None:
        """Первая неделя, а сказать нечего: помощь начать важнее молчания."""
        if self.day_n(now) >= START_DAYS or not self._may_start(st, now):
            return None
        rows = self._stories(0, now)
        return Cand("back", rows[-1]["id"], data={"entries": rows, "start": True, "only_start": True}) if rows else None

    def _resting(self, c: Cand, st: dict, now: float) -> bool:
        """По этим же записям автор недавно ответил, что дать нечего (`_note_rest`): второй раз о том же не спрашиваем. Новая запись, другой набор
        или прошло `REST_DAYS` дня — снова можно."""
        got = st["rest"].get(self._rest_key(c))
        return got is not None and (self._day(now) - date.fromisoformat(got[0])).days < REST_DAYS and {r["id"] for r in c.data["entries"]} <= set(got[1])

    @staticmethod
    def _rest_key(c: Cand) -> str:
        return "start" if c.data.get("only_start") else c.kind

    def _note_rest(self, c: Cand, now: float) -> None:
        """Автор посмотрел записи и ответил SKIP. Запись, в которой ничего не нашёл `now`, и для `back` уже не новая."""
        ids, day = [r["id"] for r in c.data.get("entries") or []], self._day(now).isoformat()

        def go(st):
            if c.kind in REST_KINDS:
                st["rest"][self._rest_key(c)] = [day, ids]
            elif c.kind == "now" and c.data["mode"] != "news" and "back" in st["rest"]:
                st["rest"]["back"][1] = sorted({*st["rest"]["back"][1], *ids})
        self._update(go)

    def _stories(self, since: float, now: float) -> list:
        """Записи, о которых можно легко спросить: без болезни, ссор, больных тем и того, что он сам убрал."""
        sore, mood = memory.sore_people(self.db), self.state()["mood"]
        hard = {*mood["hard"], *mood["loss"]}  # и то, что трудным или потерей назвала модель, а по словам не видно
        return [r for r in self._known(self._fresh(self._said(since, limit=40)), now) if r["id"] not in hard and not value.raw(r["text"])
                and not value.delicate(r["text"]) and not memory.mentions(r["text"], sore)]

    def _earlier(self, c: Cand, now: float) -> list:
        """Прежние записи к поводу `now`: по ним видно связь, счёт и прежнее решение. Сначала о том же, что в свежих, потом последние. Без болезни,
        потерь, расставаний, ссор, денег и лечения, без тяжёлых дней, а в спокойные дни — только спокойные."""
        mine = c.data["entries"]
        before, calm = min(r["created"] for r in mine), c.kind == "now" and c.data["mode"] != "hot"
        sev, sore, ids = memory._severity(self.db), memory.sore_people(self.db), {r["id"] for r in mine}
        rows = [r for r in self._known(self._fresh(self._said(now - EARLIER_DAYS * life.DAY, before, limit=500)), now)
                if r["id"] not in ids and not (value.raw(r["text"]) or value.delicate(r["text"]) or value.own_death(r["text"]) or memory.crisis_hint(r["text"])
                                               or memory.mentions(r["text"], sore))
                and (sev.get(r["day"], 1) == 0 if calm else sev.get(r["day"], 0) < memory.HEAVY)]
        near = [r for r in rows if any(_same_matter(r["text"], m["text"]) for m in mine)][-EARLIER_ROWS // 2:]
        rest = [r for r in rows if r not in near][-(EARLIER_ROWS - len(near)):] if len(near) < EARLIER_ROWS else []
        return sorted(near + rest, key=lambda r: (r["created"], r["id"]))

    def _cand_past(self, now, today, st) -> Cand | None:
        """Давняя спокойная и законченная история самого человека, в том числе из импорта: несколько на выбор из разного времени. Не берём
        беду, ссоры, то, что он убрал, незаконченное и всех, о ком хоть раз была трудная запись: с ними могло случиться что угодно.
        `PAST_QUIET` дней после трудной записи историй нет совсем (`_unsettled`)."""
        if self._unsettled(st, now):
            return None
        before = (today - timedelta(days=PAST_FROM)).isoformat()
        sev, sore, heavy = memory._severity(self.db), memory.sore_people(self.db), set(st["mood"]["hard"]) | set(st["mood"]["loss"])
        every = self.db.q("SELECT id, day, time, text, created FROM entries WHERE source IN ('tg', 'import') AND trim(text) != '' ORDER BY day, time, id")
        kin, called = self._hurt(every, heavy)
        rows = []
        for r in every:
            if (r["day"] < before and r["id"] not in st["past"] and r["id"] not in heavy and len(r["text"].strip()) >= PAST_CHARS and not sev.get(r["day"])
                    and value.past_ok(r["text"]) and not memory.crisis_hint(r["text"]) and not value.kin(r["text"]) & kin
                    and not any(value.named(r["text"], n) for n in called) and not memory.mentions(r["text"], sore)):
                rows.append(r)
        if not rows:
            return None
        step = max(len(rows) / PAST_SHOWN, 1)
        picked = [rows[int(i * step)] for i in range(min(len(rows), PAST_SHOWN))]
        return Cand("past", picked[-1]["id"], data={"entries": picked})

    def _hurt(self, rows, heavy: set[int]) -> tuple[set, set]:
        """Все, о ком хоть раз была трудная запись: номера `value._KIN` и имена."""
        kin, called = set(), set()
        for r in rows:
            key = r["id"], hash(r["text"])
            if key not in self._hurts:
                self._hurts[key] = value.grave(r["text"]) or value.closed(r["text"]) or memory.crisis_hint(r["text"])
            if r["id"] in heavy or self._hurts[key]:
                kin |= value.kin(r["text"])
                called |= value.names(r["text"])
        return kin, called

    def _cand_week1(self, now, today, st) -> Cand | None:
        if st["week1"] or not WEEK1_DAYS[0] <= self.day_n(now) <= WEEK1_DAYS[1]:
            return None
        first = self.first_at()  # письмо о первой неделе, даже если уходит позже
        rows = self._said(first, first + 8 * life.DAY, limit=40)
        if len({r["day"] for r in rows}) < WEEK1_MIN_DAYS or self._alarm(rows):
            return None
        rows = self._known(rows, now)
        return Cand("week1", data={"entries": rows}) if rows else None

    def _cand_week3(self, now, today, st) -> Cand | None:
        """LOG-89: короткое письмо на 21-й день — одно наблюдение, которого он ещё не слышал, и маленький шаг. Записей меньше чем за
        `WEEK3_MIN_DAYS` дней — письма нет."""
        if st["week3"] or not WEEK3_DAYS[0] <= self.day_n(now) <= WEEK3_DAYS[1]:
            return None
        first = self.first_at()
        rows = self._said(first, first + 22 * life.DAY, limit=120)
        if len({r["day"] for r in rows}) < WEEK3_MIN_DAYS or self._alarm(rows):
            return None
        rows = self._known(rows, now)
        return Cand("week3", data={"entries": rows}) if rows else None

    def _cand_insight(self, now, today, st) -> Cand | None:
        f = facts.candidate(self.db, now)  # LOG-85: закономерность счётом, о которой в ответах ещё не сказали
        rows = facts.rows_of(self.db, f) if f is not None else []
        if not rows or self._about_worn(facts.what(f)) or len(self._known(rows, now)) < len(rows):
            return None
        return Cand("insight", f.id, data={"pattern": f, "entries": rows})

    def _tip(self, now: float, st: dict):
        """Совет, к которому пора вернуться в сообщении дня, или None: не в трудные дни и не рядом с кризисом, не замолчавшему, в
        очередь вопроса и не чаще, чем любой совет."""
        h = helps.due(self.db, self._day(now), now)
        if h is None or not self._turn(st) or self._quiet_days(st, now) or self._no_tip(now) or self.hard(st) or self._crisis_near(now):
            return None
        if any(now - x["at"] < TIP_EVERY and (x.get("tip") is True or x["kind"] == "tip") for x in st["sent"]):
            return None
        return h if self._later([h]) and not self._about_worn(h["text"]) else None

    def can_return(self) -> bool:
        """Вернётся ли vetka сама к тому, что предложит сейчас: сообщения первой идут каждый день и тон не осторожный. Иначе не обещает."""
        now, st = self.clock(), self.state()
        last = self._last_entry()
        stopped = st["stop_at"] is not None and (last is None or last <= st["stop_at"])
        return not (self.off() or stopped or st["pace"] in PACE_WEEK or self.hard(st) or self._crisis_near(now))

    def _cand_event(self, now, today, st) -> Cand | None:
        yest = (today - timedelta(days=1)).isoformat()
        before = (today - timedelta(days=2)).isoformat()
        floor = self._floor(st)
        hot = None
        # «Следующий день» у плана без due считается от времени самой записи (entries.created), а не от
        # разбора: запись в 23:59, разобранная после полуночи, — вопрос назавтра после записи.
        plans = []
        for r in self.db.q("SELECT * FROM card WHERE kind='plan' AND state=?", card.LIVE):
            meta = card.parse_meta(r["meta"])
            if meta.get("practice") or meta.get("asked") is not None:
                continue
            eid = card.primary_entry_id(r)
            ent = self.db.entry(eid) if eid else None
            plans.append({
                "id": r["id"], "entry_id": eid, "text": r["text"], "due": r["due"], "created": r["created"],
                "important": 1 if meta.get("important") else 0, "asked": None,
                "said": ent["created"] if ent is not None else r["created"],
                "talk": meta.get("talk") is True, "hour": meta.get("hour") if type(meta.get("hour")) is int else None,
            })
        plans.sort(key=lambda t: (t["due"] != today.isoformat(), -t["important"], t["id"]))
        for t in plans:
            if t["said"] <= floor:
                continue
            if memory.is_return_thread(t["text"]):
                # LOG-23 п. 6б, допущения 6–7: не «ровно вчера», а с этого дня и дальше, пока нить жива; только когда
                # люди из её текста остыли (не в `hot_people`) и не в день отсрочки; в общем лимите (over=False).
                # Наступило ли его условие, решает модель по «Записям после повода» (SKIP — отсрочка на завтра).
                start = t["due"] or self._day(t["said"]).isoformat()
                waited = st["return_wait"].get(str(t["id"]))
                if start > yest or waited == today.isoformat():
                    continue
                # LOG-26: без новых записей владельца модели нечего проверять — кроме первого дня после срока
                if t["due"] != yest and not self._has_new_entries(t["said"], st["return_at"].get(str(t["id"]))):
                    continue
                hot = memory.hot_people(self.db) if hot is None else hot
                if memory.mentions(t["text"], hot):
                    continue
                return Cand("event", t["id"], data={"row": t, "return": True})
            got = self.db.entry(t["entry_id"])
            words = f"{t['text']}\n{got['text'] if got is not None else ''}"
            if t["due"] and value.no_plan(words) or value.is_banned(words, self._ban()):
                continue
            if t["due"] == today.isoformat() and t["talk"] and t["hour"] is not None:  # LOG-89: трудный разговор в названный час
                until = datetime.combine(today, datetime.min.time(), self.cfg.tz).timestamp() + t["hour"] * 3600
                if t["id"] in st["before"] or now >= until or self._wrote_of(t, today):
                    continue  # уже написали, разговор начался или он уже рассказал — завтра спросим, как прошло
                return Cand("event", t["id"], over=bool(t["important"]),
                            data={"row": t, "phase": "talk", "from": until - TALK_BEFORE * 3600, "until": until})
            if t["due"] in (today.isoformat(), yest) and not self._wrote_of(t, today):
                phase = "after" if t["due"] == yest else "before" if self._local(now).hour < PLAN_NOON else "today"
                if phase != "before" or t["id"] not in st["before"]:
                    return Cand("event", t["id"], over=bool(t["important"]), data={"row": t, "phase": phase})
                continue
            if t["due"]:
                if not (t["due"] == before and (f"event:{t['id']}" in st["fails"] or any(
                        x.get("news") is True and self._day(x["at"]).isoformat() == yest for x in st["sent"]))):
                    continue
            day = t["due"] or self._day(t["said"]).isoformat()
            # LOG-58: вчера текст не вышел (`_weak`) — ещё одна попытка сегодня
            # или место дня вчера заняла свежая новость
            if day == yest or (day == before and (f"event:{t['id']}" in st["fails"] or any(
                    x.get("news") is True and self._day(x["at"]).isoformat() == yest for x in st["sent"]))):
                if self._asked_about(t):
                    continue
                return Cand("event", t["id"], over=bool(t["important"]), data={"row": t})
        return None

    def _wrote_of(self, t, today: date) -> bool:
        """В день плана или назавтра о нём уже спросили другим поводом. Утреннее сообщение до самого дела (`before`) не в счёт."""
        if t["id"] in self.state()["before"]:
            return False
        return any(self._day(at) >= date.fromisoformat(t["due"]) and _same_matter(t["text"], text) for text, at in self._firsts())

    def _asked_about(self, t) -> bool:
        """Об этом деле первой уже писали после его записи: второй раз «как прошло» не спрашиваем."""
        return any(at > t["said"] and (_same_matter(t["text"], text) or len(value.stems(t["text"]) & value.stems(text)) >= len(value.stems(t["text"])) > 0)
                   for text, at in self._firsts())

    def _has_new_entries(self, said: float, checked: float | None) -> bool:
        """LOG-26: есть ли запись владельца после записи нити и после момента прошлой проверки моделью (`return_at`).
        Запись до проверки (в том числе в тот же день) модель уже видела в «Записях после повода» — второй раз она
        повода не даёт. Нет `return_at` (модель нить ещё не проверяла: ошибка, бюджет, отсрочка до LOG-26) — отсчёт от
        записи нити, чтобы не потерять записи, которых модель не видела."""
        since = said if checked is None else max(said, checked)
        marks_ = ",".join("?" * len(OWNER_SOURCES))
        return self.db.one(f"SELECT 1 FROM entries WHERE created > ? AND source IN ({marks_}) LIMIT 1",
                           since, *OWNER_SOURCES) is not None

    def _cand_practice(self, now, today, st) -> Cand | None:
        rows = [p for p in memory.active_practices(self.db)
                if p["checked"] is None and p["check_day"] and p["check_day"] <= today.isoformat()]
        rows.sort(key=lambda p: (p["check_day"], p["id"]))
        rows = self._later(rows)
        return Cand("practice", rows[0]["id"], data={"row": rows[0]}) if rows else None

    def _cand_finding(self, now, today, st) -> Cand | None:
        """LOG-17 п. 9: находка недели — от открытых планов и незакрытых строк карточки последних дней."""
        if self.day_n(now) < FINDING_FROM_DAYS and self.db.one(
                "SELECT 1 FROM entries WHERE source='import' LIMIT 1") is None:
            return None
        since = now - HOT_DAYS * life.DAY
        raw = self.db.q("SELECT * FROM card WHERE kind IN ('plan','unknown') AND state=? AND created >= ?", card.LIVE, since)
        rows = []
        for r in raw:
            meta = card.parse_meta(r["meta"])
            if meta.get("practice") or meta.get("asked") is not None or not r["text"].strip():
                continue
            eid = card.primary_entry_id(r)
            if eid:
                rows.append({"entry_id": eid, "text": r["text"], "created": r["created"]})
        hot = memory.hot_people(self.db)
        rows = [r for r in self._recent_rows(rows, now) if not memory.mentions(r["text"], hot) and not memory.is_return_thread(r["text"])]
        if not rows:
            return None
        return Cand("finding", data={"texts": [r["text"] for r in rows][:5],
                                     "exclude": sorted({r["entry_id"] for r in rows})})

    def _cand_close(self, now, today, st) -> Cand | None:
        """LOG-17 п. 10: незакрытое с человеком из карточки, не из больных тем, ему не предлагали 14 дней."""
        if self.day_n(now) < HEIRS_FROM_DAYS:
            return None
        sore = memory.sore_people(self.db)
        offered = memory.close_people(self.db)
        cand_rows = []
        for r in self.db.q("SELECT * FROM card WHERE kind='unknown' AND state=? AND person != '' ORDER BY updated DESC, id DESC", card.LIVE):
            d, hm = card.row_day_time(self.db, r)
            cand_rows.append({"id": r["id"], "entry_id": card.primary_entry_id(r), "person": r["person"],
                              "text": r["text"], "day": d, "time": hm, "created": r["created"]})
        for r in self._recent_rows(cand_rows, now):
            key = memory._norm_obs(r["person"])
            if not key or key in sore or now - offered.get(key, -CLOSE_EVERY) < CLOSE_EVERY:
                continue
            return Cand("close", r["id"], data={"row": r, "person": r["person"]})
        return None

    def _cand_portrait(self, now, today, st) -> Cand | None:
        """LOG-17 п. 14: раз в 30 дней — что добавлено в портрет за 30 дней (без больных тем). Нечего — нет повода."""
        first = st["types"]["portrait"]["last_at"] is None
        if first and self.newcomer is not None and not self.newcomer.first_note_due(now):
            return None  # LOG-47: первое «что я заметила» — на 7-й день после первой записи и при двух записях
        rows = [r for r in self._later(memory.portrait_rows(self.db, first=True, since=now - PORTRAIT_SINCE))
                if r["category"] not in (memory.STYLE, "plan", "unknown")]
        return Cand("portrait", data={"rows": rows, "first": first and self.newcomer is not None}) if rows else None

    def _cand_story(self, now, today, st) -> Cand | None:
        slot = st["slot"]
        if slot is None or 0 <= self.day_n(now) < STORY_FROM_DAY:
            return None
        week_start = today - timedelta(days=(today.weekday() - slot["weekday"]) % 7)
        if today == week_start and self._local(now).hour < slot["hour"]:
            return None
        last = st["types"]["story"]["last_at"]
        if last is not None:
            ld = self._day(last)
            last_start = ld - timedelta(days=(ld.weekday() - slot["weekday"]) % 7)
            if (week_start - last_start).days // 7 < st["types"]["story"]["factor"]:
                return None
        src = self.story_source(now, st)
        if src["source"] == "starter":
            return None  # вопрос из готового списка — не повод: он уходит, только когда сказать нечего, а молчать уже нельзя (решение 19.12)
        return Cand("story", data={**src, "voice": self.voice_due(now, st)})

    def voice_due(self, now: float, st: dict) -> bool:
        """LOG-17: раз в 30 дней просьба ответить голосом, если голосовых записей за 30 дней меньше половины."""
        if st["voice_at"] is not None and now - st["voice_at"] < VOICE_EVERY:
            return False
        rows = self.db.q("SELECT attachments FROM entries WHERE source='tg' AND created >= ?", now - VOICE_EVERY)
        if not rows:
            return False
        voice = sum('"voice"' in (r["attachments"] or "") for r in rows)
        return voice / len(rows) < VOICE_SHARE

    def story_source(self, now: float, st: dict) -> dict:
        """Источник вопроса-истории (LOG-17 п.12: «от текущей нити, иначе от самого большого пробела»): текущая нить
        (только спокойно) → наследие (раз в месяц) → «о себе» (раз в месяц, LOG-17) → мост → свежее семя →
        стартовый список. Пробелы карты жизни убраны в LOG-26 этап 5."""
        calm = self.db.one("SELECT 1 FROM heavy_entries WHERE created > ?", now - CALM_DAYS * 86400) is None
        hot = memory.hot_people(self.db)
        open_plan_eids = set()
        for p in self.db.q("SELECT src, meta FROM card WHERE kind='plan' AND state=?", card.LIVE):
            if not card.parse_meta(p["meta"]).get("practice"):
                open_plan_eids.update(card.parse_src(p["src"]))
        seeds = []
        if calm:
            for r in self.db.q("SELECT * FROM card WHERE kind='unknown' AND state=? ORDER BY created", card.LIVE):
                meta = card.parse_meta(r["meta"])
                eid = card.primary_entry_id(r)
                if meta.get("asked") is not None or (eid and eid in open_plan_eids):
                    continue
                seeds.append({"id": r["id"], "entry_id": eid, "text": r["text"], "created": r["created"]})
        seeds = [s_ for s_ in self._later(seeds) if not memory.mentions(s_["text"], hot)]
        if calm:
            since = now - HOT_DAYS * life.DAY
            ts = []
            for r in self.db.q("SELECT * FROM card WHERE kind='plan' AND state=? AND created >= ? ORDER BY id DESC", card.LIVE, since):
                meta = card.parse_meta(r["meta"])
                eid = card.primary_entry_id(r)
                if meta.get("practice") or not r["text"].strip() or not eid:
                    continue
                ts.append({"entry_id": eid, "text": r["text"], "created": r["created"]})
            t = next((r for r in self._recent_rows(ts, now) if not memory.mentions(r["text"], hot) and not memory.is_return_thread(r["text"])),
                     None)
            if t is not None:
                return {"source": "thread", "text": t["text"], "entry_id": t["entry_id"]}
        # Наследие раньше моста: п.13 этапа 2 требует его раз в месяц, а мост созревает почти каждую неделю
        # и иначе забирал бы недельный слот навсегда. Мост ждёт следующей недели — семя не пропадает.
        # LOG-58: в первые две недели вопросов «для близких» нет — ни наследия, ни «о себе для тех, кто будет читать»
        # Передача близким выключена — этих источников нет совсем: записи никто, кроме человека, не прочтёт.
        settled = self._heirs() and self.day_n(now) >= HEIRS_FROM_DAYS
        if settled and (st["legacy_at"] is None or now - st["legacy_at"] >= LEGACY_EVERY):
            qs = self.t.LEGACY_QUESTIONS
            return {"source": "legacy", "text": qs[st["legacy_n"] % len(qs)]}
        if settled and (st["self_at"] is None or now - st["self_at"] >= SELF_EVERY):
            return {"source": "self", "text": self.t.SELF_QUESTIONS[st["self_n"] % len(self.t.SELF_QUESTIONS)]}
        bridge = [s for s in seeds if s["created"] <= now - BRIDGE_AFTER_DAYS * 86400]
        if bridge:
            return {"source": "bridge", "seed": bridge[0]["id"], "text": bridge[0]["text"],
                    "entry_id": bridge[0]["entry_id"]}
        if seeds:
            return {"source": "seed", "seed": seeds[-1]["id"], "text": seeds[-1]["text"],
                    "entry_id": seeds[-1]["entry_id"]}
        return {"source": "starter", "text": self.t.STORY_STARTERS[st["starter_n"] % len(self.t.STORY_STARTERS)]}

    def _cand_chapter(self, now, today, st) -> Cand | None:
        if today.day > CHAPTER_LAST_DAY:
            return None
        end = today.replace(day=1) - timedelta(days=1)
        start = end.replace(day=1)
        if datetime(start.year, start.month, 1, tzinfo=self.cfg.tz).timestamp() <= self._floor(st):
            return None  # в этом месяце ещё были трудные дни
        key = start.strftime("%Y-%m")
        last = st["chapter_month"]
        if last is not None and _months_between(last, key) < st["types"]["chapter"]["factor"]:
            return None
        n = self.db.one("SELECT count(*) AS n FROM days WHERE day BETWEEN ? AND ? AND trim(text) != ''",
                        start.isoformat(), end.isoformat())["n"]
        if n < CHAPTER_MIN_DAYS:
            return None
        return Cand("chapter", data={"month": key, "start": start.isoformat(), "end": end.isoformat()})

    # --- задание и запасной текст ----------------------------------------------------------------------
    def _entry_text(self, eid: int) -> tuple[str, float] | None:
        row = self.db.entry(eid)
        if row is None:
            return None
        return f"{row['day']} {row['time']}\n{(row['text'] or '').strip()}", row["created"]

    def _after(self, since: float) -> list[str]:
        rows = self.db.q("SELECT day, time, text FROM entries WHERE source='tg' AND created > ? AND trim(text) != '' "
                         "ORDER BY created, id", since)
        return self._dated(rows)

    def _newer(self, since: float) -> bool:
        return self.db.one("SELECT 1 FROM entries WHERE source='tg' AND created > ?", since) is not None

    def _wrote_since(self, since: float) -> bool:
        """Новая запись владельца с начала шага или неразобранная пачка отклика (запись в ту же секунду, что и начало
        шага, `created > since` не ловит — её ловит пачка)."""
        return self._newer(since) or bool(echo.load(self.db.get(echo.STATE_KEY))["ids"])

    def body(self, c: Cand, now: float) -> str | None:
        """Тело задания сильной модели. None — повода уже нет (запись удалена)."""
        today = self._day(now)
        topic = self._topic(c)
        if not topic and c.data.get("entries"):
            topic = " ".join((r["text"] or "") for r in c.data["entries"][-3:])
        elif not topic and c.data.get("row") and isinstance(c.data["row"], dict):
            topic = str(c.data["row"].get("text") or "")
        calm = not self.hard(self.state()) and c.kind != "care"
        ctx = memory.context_block(self.db, today, first=True, since=self._floor(),
                                   now=None if c.kind in ("insight", "week1", "week3") else now,
                                   topic=topic, calm=calm) if c.kind not in BY_DAY else memory.style_block(self.db)
        parts = [ctx] if ctx and c.kind != "chapter" else []
        if c.kind in GROUNDED:
            return self._body58(c, parts, now)
        if c.kind == "event":
            row = c.data["row"]
            got = self._entry_text(row["entry_id"])
            if got is None:
                return None
            text, created = got
            parts.append(_B["body.event"].format(text=row["text"])
                         + (_B["body.event_due"].format(due=row["due"]) if row["due"] else "")
                         + (_B[f"body.plan_{c.data['phase']}"] if c.data.get("phase") else ""))
            parts.append(_B["body.entry"] + text)
            after = self._after(created)
            parts.append(_B["body.after"] + ("\n\n".join(after) if after else _B["body.after_none"]))
        elif c.kind == "story":
            parts.append(self._story_body(c.data))
        elif c.kind == "finding":
            f = c.data.get("finding")
            if f is None:
                return None
            parts.append(self.persona.fill(_B["body.now"]) + "; ".join(c.data["texts"]) +
                         _B["body.finding"].format(day=f["day"], time=f["time"],
                                                   kind=memory.FINDING_LABELS[f["kind"]], quote=f["quote"]))
        elif c.kind == "close":
            row = c.data["row"]
            if self.db.one("SELECT 1 FROM card WHERE id=? AND state=?", row["id"], card.LIVE) is None:
                return None  # строка убрана или запись удалена
            parts.append(_B["body.close"].format(person=row["person"], text=row["text"], day=row["day"]))
        elif c.kind == "portrait":
            head = _B["body.portrait_first"] if c.data.get("first") else _B["body.portrait"]
            parts.append(head + memory.portrait_block(c.data["rows"], numbered=False))
        elif c.kind == "chapter":
            rows = self.db.q("SELECT day, text FROM days WHERE day BETWEEN ? AND ? AND trim(text) != '' ORDER BY day",
                             c.data["start"], c.data["end"])
            y, m = (int(x) for x in c.data["month"].split("-"))
            parts.append(_B["body.chapter"].format(month=texts.MONTHS_NOM[m - 1], year=y)
                         + fit_days([(r["day"], own) for r in rows if (own := diary.owner_day(r["text"]))], CHAPTER_CHARS)[0])
        if c.kind in ("finding", "close"):
            parts += self._later_part(c, now)
        return "\n\n".join(parts)

    def _body58(self, c: Cand, parts: list[str], now: float) -> str | None:
        """Задание новых поводов LOG-58: повод и записи человека, по которым он собран."""
        rows = [r for r in c.data["entries"] if self.db.one("SELECT 1 FROM entries WHERE id=?", r["id"])]
        if not rows:
            return None
        if c.kind == "now":
            key = {"hot": "body.hot", "good": "body.hot_good", "news": "body.hot_news"}[c.data["mode"]]
            head = self.persona.fill(_B[key])  # сначала имя, потом его слова: «Дима» из записи — не он сам
            if c.data["mode"] == "hot":
                head = head.format(threads="; ".join(c.data["threads"]))
            elif c.data["mode"] == "news":
                head = head.format(quote=c.data["news"]["quote"])
        elif c.kind == "care":
            head = self.persona.fill(_B["body.care_" + c.data["mode"]])
        elif c.kind == "insight":
            head = self.persona.fill(_B["body.insight"]).replace("{text}", facts.hint(self.db, c.data["pattern"], self.persona.fill))
        else:
            head = self.persona.fill(_B[f"body.{c.kind}"])
        texts_ = fit_texts([r["text"].strip() for r in rows], CONTEXT_CHARS * (3 if c.kind in ("week1", "week3") else 1))
        parts.append(head)
        parts.append(self.persona.fill(_B["body.recent"]) + "\n\n".join(
            f"[{r['id']}] {r['day']} {r['time']}\n{t}" for r, t in zip(rows, texts_)))
        if earlier := c.data.get("earlier"):
            cut = fit_texts([r["text"].strip() for r in earlier], EARLIER_CHARS)
            parts.append(self.persona.fill(_B["body.earlier"]) + "\n\n".join(f"[{r['id']}] {r['day']} {r['time']}\n{t}" for r, t in zip(earlier, cut)))
        return "\n\n".join(parts + (self._later_part(c, now) if c.kind != "care" else []))

    def _counted_rows(self) -> list:
        return self.db.q("SELECT day, time, text FROM entries WHERE source='tg' AND trim(text) != '' ORDER BY day, time")

    def _later_part(self, c: Cand, now: float) -> list[str]:
        """Записи новее тех, из которых повод, — автору. О больном и о потере не показываем: первой об этом не пишем."""
        later = self._known(self._later_rows(c), now)
        return [self.persona.fill(_B["body.later"]) + "\n\n".join(self._dated(later))] if later else []

    def _story_body(self, src: dict) -> str:
        """Повод вопроса-истории. Строка «Источник» (LOG-23 п. 4) есть, только когда вопрос вырос из его записи, и назвать её модель
        может, только если она сама к нему ведёт; остальные вопросы задаются прямо, без повода (решение владельца 16.12)."""
        s = src["source"]
        why = STORY_WHY.get(s, "")
        if s in ("bridge", "seed"):
            got = self._entry_text(src["entry_id"])
            return (self.persona.fill(_B["story.bridge"]) + _B["story.bridge_ask"].format(text=src["text"])
                    + (_B["story.bridge_entry"].format(entry=got[0]) if got else "")
                    + "\n" + _B["story.source"].format(why=why))
        if s == "legacy":
            body = self.persona.fill(_B["story.legacy"]) + src["text"]
        elif s == "self":
            body = _B["story.self"].format(text=src["text"])
        elif s == "thread":
            body = self.persona.fill(_B["body.now"]) + _B["story.thread_ask"].format(text=src["text"])
        else:
            body = _B["story.starter"].format(text=src["text"])
        return body + (_B["story.source"].format(why=why) if why else "")

    def fallback(self, c: Cand, now: float) -> str | None:
        """Запасной текст без модели (HTML). None — у вида его нет или повод мог устареть. У нити возврата его нет:
        он спросил бы, не проверив условие (LOG-23 п. 6б)."""
        if c.kind == "event" and c.data.get("return"):
            return None
        if c.kind == "event":
            row = c.data["row"]
            return None if c.data.get("phase") in ("before", "today", "talk") or self._newer(row["created"]) or len(row["text"].split()) > EVENT_WORDS else \
                texts.PRO_EVENT_FALLBACK.format(thread=fmt.esc(value.undated(row["text"])))
        if c.kind == "story":
            src = c.data
            text = src["text"] if src["source"] in ("legacy", "starter", "self") else \
                self.t.STORY_STARTERS[self.state()["starter_n"] % len(self.t.STORY_STARTERS)]
            return fmt.esc(text)
        if c.kind == "portrait":  # LOG-17, допущение 8: выше 80 % и при сбое модели
            return self.t.PORTRAIT_REPORT.format(lines="\n".join("— " + fmt.esc(r["text"])
                                                                  for r in c.data["rows"][:5]))
        return None

    def _wrap(self, c: Cand, html: str, from_model: bool) -> str:
        """Сообщение целиком: у главы сервер ставит заголовок."""
        if c.kind == "chapter":
            y, m = (int(x) for x in c.data["month"].split("-"))
            return texts.PRO_CHAPTER.format(month=f"{texts.MONTHS_NOM[m - 1]} {y}", text=html)
        if c.kind == "story" and c.data.get("voice"):
            return html + "\n\n" + fmt.esc(self.t.VOICE_ASK)
        if c.kind == "finding" and from_model and not memory.finding_used(html, c.data.get("finding")):
            return html + "\n\n" + memory.finding_html(c.data["finding"])  # без метки — цитата в конце
        return html

    async def compose(self, c: Cand, now: float) -> tuple[str | None, str]:
        """→ (HTML сообщения или None, итог: model | fallback | fixed | skip | sore | gone | budget | error | wait | weak).

        LOG-58: автору показаны виды пользы этого повода без недавних; готовый текст проверяет `value` (два
        варианта из одного вызова), не прошёл — «weak»: молчим, повод остаётся на завтра (`_weak`).

        LOG-23 п. 6б: нить возврата при SKIP модели (условие не наступило), ошибке и нехватке бюджета — «wait»: нить не
        снимается, а откладывается на завтра (`_wait_return`).

        LOG-17: перед сильной моделью — план лёгкого слоя (`memory.plan_proactive`: нужда, ход, больная тема) в
        `c.data["plan"]`; у `practice` план без вызова, выше 80 % — по умолчанию. Больная тема у `SORE_SKIP` — «sore».
        Находку недели ищет здесь же (`_pick_finding`): нет сильной — «skip»."""
        over80 = self.budget.spent() > self.budget.cap * BUDGET_SHARE
        if c.kind == "practice":
            c.data["plan"] = await memory.plan_proactive(self.advisor, c.kind, "", call_model=False, log_it=not self.dry,
                                                         entry_ids=self._source_ids(c))
            row = c.data["row"]
            what = helps.to_person(row["text"], self.persona.gender, row["practice"])
            return fmt.esc(self.t.PRACTICE_CHECK.format(what=what)), "fixed"
        if c.kind == "finding" and "finding" not in c.data:
            if not over80 and not self.dry:  # п. 9: поиск раз в неделю, и когда сильной нет (`_gap_ok`)
                self._update(lambda st: st.__setitem__("finding_at", now))
            c.data["finding"] = None if over80 else await self._pick_finding(c)
            if c.data["finding"] is None:
                return None, "skip"
        if c.kind == "now" or c.kind == "back" and not c.data["only_start"]:
            c.data["earlier"] = self._earlier(c, now)
        body = self.body(c, now)
        if body is None:
            return None, "gone"
        if c.data.get("good"):
            body += "\n\n" + self.persona.fill(warm.HINTS["good_or_planned"])
        if c.kind == "insight":
            self._update(lambda st: st.__setitem__("insight_at", now))
        st = self.state()
        # событие, последнее известное, давняя история и строка о его истории — вопрос по сути: без них ушёл бы готовый вопрос, тоже вне очереди
        always = c.over or c.kind in (*OLD_KINDS, *ABOUT, "line") or c.data.get("ask") is True
        may = c.kind not in NEVER_ASK and not (c.kind == "care" and self._deciding(st, now + life.DAY))  # завтра спросим о нём самом
        easy, think = always or may and self.ask_ok(st), may and c.kind in value.GAIN_KINDS and self.think_ok(st)
        ask = easy or think
        ways = self._ways(c, now, easy, think)
        if c.kind == "back":
            if not ways:
                return None, "skip"
            easy = False  # сюда возвращаются с пользой, а не с ещё одним вопросом
        plan = c.data["plan"] = await memory.plan_proactive(
            self.advisor, c.kind, body, call_model=not over80 and c.kind not in BY_DAY and not ways, log_it=not self.dry, entry_ids=self._source_ids(c))
        if plan["sore"] and c.kind in SORE_SKIP:
            return None, "sore"
        m = self.advisor.models
        task = f"proactive_{c.kind}"
        est = estimate(m.for_task(task), SYSTEM_CHARS + len(body), m.max_output[task])
        limit = self.budget.cap if c.over else self.budget.cap * BUDGET_SHARE
        wait = c.data.get("return") is True
        if self.budget.spent() + est > limit:
            fb = self.fallback(c, now) if c.over or c.kind == "portrait" else None
            return (self._wrap(c, fb, False), "fallback") if fb else (None, "wait" if wait else "budget")
        raw = self._raw(st, now) if c.kind == "care" else None
        c.data["mourn"] = raw is not None and raw[0] == "loss" and not any(value.mourns(t) for t, _ in self._firsts())
        c.data["raw"] = raw is not None
        paid: list = []
        hints = self._hints(c, plan, ask, now, easy, think, ways)
        try:
            html = await self.advisor.compose_proactive(task, body, hints=hints, finding=c.data.get("finding"), paid=paid)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # BudgetExhausted, AdvisorError: в журнал только тип
            log.warning("proactive %s: %s", c.kind, type(e).__name__)
            fb = self.fallback(c, now)
            return (self._wrap(c, fb, False), "fallback") if fb else (None, "wait" if wait else "error")
        if html is None:
            c.data["seen"] = True  # автор видел записи и ответил SKIP
            if wait:  # LOG-26: модель видела записи и сказала SKIP — момент проверки для `return_at`
                c.data["checked"] = True
            return None, "wait" if wait else "skip"
        c.data["paid"] = paid  # LOG-51: текст модели — после отправки списывается 1 ответ (`_send`)
        if c.kind in UNCHECKED:
            html, _ = helps.take(html)
            if not self._may_send(c, html) or (c.kind not in TOPIC_FREE and self._about_worn(plain_text(html))):
                fb = self._wrap(c, self.fallback(c, now), False) if c.kind == "story" else None
                return (fb, "fallback") if fb and self._may_send(c, fb) and not self._about_worn(plain_text(fb)) \
                    else (None, "weak")
            if not ask and value.asks(html):
                return None, "weak"
        else:
            calm = self._calm(self._as(c), c.data.get("entries"), now)
            entries = [*c.data.get("earlier", ()), *c.data.get("entries", ())]
            rules = value.Rules(c.kind, self._words(c), ask, tailed=memory.tailed(self.db, now), pattern=c.kind == "insight", easy_ok=easy, think_ok=think, simple=c.data.get("simple") is True,
                                banned=lambda t, what=self._ban(): value.is_banned(t, what), refused=tuple(helps.refused(self.db)),
                                heirs=self._heirs(),
                                recent=tuple(self._recent()), past=tuple(self._recent(RECENT_SHOWN)),
                                later=self._dated(self._later_rows(c)) if c.kind != "care" else [], today=self._day(now).isoformat(),
                                hard=c.kind == "care", follow=c.data.get("mode") == "other", ack=c.data["raw"], mourn=c.data["mourn"],
                                no_how=value.how(self._before(now)), fresh=self._fresh_words(c, now),
                                troubled=self._troubled(st) if c.kind == "care" else (frozenset(), frozenset()),
                                sources={r["id"]: r["text"] for r in entries} if c.kind in GROUNDED else None, dated=self._dated(entries),
                                known="" if c.kind == "care" else self._known_block(now),
                                history=self._counted_rows() if c.kind in GROUNDED else [], wishes=tuple(memory.wishes(self.db)),
                                health=memory.health(self.db, now),
                                topic=self._topic(c), fact_ok=self.fact_ok(now), task_ok=c.kind in BY_DAY or self.task_ok(self._as(c), now) and not self._no_tip(now),
                                uninvited=self._uninvited(self._words(c), now) if c.kind in BODY_ASKED else None,
                                worn=None if c.over or c.kind in TOPIC_FREE else self._about_worn)

            async def again(why: str, text: str) -> str | None:
                return await self.advisor.compose_proactive(task, body, hints=f"{hints}\n- {value.fix_hint(why, text, first=True)}",
                                                            finding=c.data.get("finding"), paid=paid)
            raw = html
            if c.kind in ONE_DRAFT:
                html, c.data["tip"], outcome = await value.improve(self.advisor, html, rules, again)
            else:
                html, c.data["tip"], outcome = await value.choose(self.advisor, html, rules)
            if html is None and value.drafts(raw):
                self._failed = (self._day(now).isoformat(), plain_text(value.drafts(raw)[0]))
            if html is not None and rules.used:
                c.data["used"] = rules.used
            c.data["fact"], c.data["task"] = html is not None and rules.fact, html is not None and rules.task
            if html is not None and rules.gives in value.WAYS and c.kind in value.GAIN_KINDS:
                plan["way"] = rules.gives  # каким вид пользы вышел на самом деле: по нему чередуем
            if calm or c.kind in ABOUT + BY_DAY:  # «помогло ли» спрашивают только о совете к трудности
                c.data["tip"] = None
            if html is None:
                self._metric("first_weak", step=c.kind, outcome=outcome)
                c.data["unchecked"] = outcome == "unchecked"  # проверка не ответила: это сбой, а не «нечего сказать»
                fb = self.fallback(c, now) if (c.over or c.data.get("phase")) and outcome != "again" else None  # важное событие и план — вовремя
                return (self._wrap(c, fb, False), "fallback") if fb else (None, "weak")
        return self._wrap(c, html, True), "model"

    @staticmethod
    def _as(c: Cand) -> str:
        """Вид повода для правил о совете: новость — не трудность, хоть и приходит поводом `now`."""
        return "news" if c.data.get("news") else c.kind

    def _ways(self, c: Cand, now: float, easy: bool, think: bool) -> tuple[str, ...]:
        """Какой пользой может быть это сообщение: в тяжёлый день и назавтра после приёма — не приёмом, без очереди вопроса — не вопросом."""
        ways = WAYS.get(c.data.get("mode") if c.kind == "now" else c.kind, ())
        tasks = self.task_ok(self._as(c), now) and not self._no_tip(now)
        sent = [x for x in self.state()["sent"] if x.get("way")]
        rare = any(x["way"] == "notice" and now - x["at"] < NOTICE_EVERY for x in sent)
        ways = tuple(w for w in ways if (tasks or w not in TASK_WAYS) and (easy or w not in value.EASY) and (think or w != "think")
                     and (easy or think or w != "decision") and not (rare and w == "notice") and (w != "start" or c.data.get("start")))
        if c.data.get("only_start"):
            return tuple(w for w in ways if w == "start")
        skip = {x["way"] for x in sent[-WAY_BACK:]} - {"link"}  # закономерность каждый раз новая: мысль второй раз не уходит (`past`)
        return tuple(w for w in ways if w not in skip) or ways

    def _calm(self, kind: str, rows, now: float) -> bool:
        """Повод собран из записей, в которых нет трудности: помогать не с чем, совет был бы инструкцией к хорошему. «То, что
        занимает» смотрит все последние дни и важные открытые нити; у старых записей без оценки тяжести — False."""
        if kind == "news":
            return True
        if kind not in CALM_KINDS:
            return False
        if kind == "now":
            return not self._trouble(now) and not any(
                t["important"] and not memory.is_return_thread(t["text"]) for t in memory.open_threads(self.db))
        sev = memory._severity(self.db)
        known = [sev[r["day"]] for r in rows or [] if r["day"] in sev]
        return bool(known) and not any(known)

    def _known_block(self, now: float) -> str:
        """Что ещё видел автор текста: без этого проверка считает верное выдумкой."""
        return memory.context_block(self.db, self._day(now), first=True, since=self._floor(), now=now)

    def _topic(self, c: Cand) -> str:
        """О чём обязано быть сообщение: событие своими словами и запись о нём."""
        if c.kind not in ABOUT or c.data.get("return"):
            return ""
        got = self._entry_text(c.data["row"]["entry_id"])
        return f"{c.data['row']['text']}\n{got[0] if got else ''}"

    def _recent(self, limit: int = RECENT_MSGS) -> list[str]:
        return [r["text"] for r in self.db.q("SELECT text FROM bot_msgs WHERE kind LIKE 'pro\\_%' ESCAPE '\\' AND text != '' "
                                             "ORDER BY at DESC LIMIT ?", limit)]

    def _said_today(self, now: float) -> list[str]:
        """Что vetka уже ответила сегодня в разговоре: сообщение первой этого не повторяет."""
        start = self._local(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        return [r["text"] for r in self.db.q("SELECT text FROM bot_msgs WHERE kind IN ('echo', 'followup') AND at >= ? AND text != '' "
                                             "ORDER BY at DESC LIMIT 3", start)]

    def _worn(self) -> dict[str, float]:
        """Имена и названия, о которых первой писали `TOPIC_MAX` раза и больше за неделю, а человек с тех пор о них не написал →
        {основа: сколько сообщений}."""
        said = self.db.q("SELECT text, created FROM entries WHERE source='tg' AND trim(text) != '' ORDER BY created DESC LIMIT 200")
        since = self.clock() - TOPIC_WINDOW
        mine = [(t, at) for t, at in self._firsts() if at >= since]
        known = set().union(*(value.names(t) for t in [r["text"] for r in said] + [t for t, _ in mine]), set())
        out, most = {}, TOPIC_MAX
        for name in known:
            heard = next((r["created"] for r in said if value.named(r["text"], name)), 0)
            n = sum(at > heard and value.named(t, name) for t, at in mine)
            if n >= most:
                out[name] = n
        return out

    def _firsts(self) -> list[tuple[str, float]]:
        """Сообщения первой за 30 дней, кроме тех, что обо всём сразу: (текст, время), новые сверху."""
        return [(r["text"], r["at"]) for r in self.db.q(
            "SELECT text, at, kind FROM bot_msgs WHERE kind LIKE 'pro\\_%' ESCAPE '\\' AND text != '' ORDER BY at DESC")
            if r["kind"] not in TOPIC_WIDE]

    def _uninvited(self, words, now: float) -> Callable[[str], bool]:
        """Проверка: вопрос о сне, еде или отдыхе — только по его словам в записях повода и за последние дни."""
        texts_ = [*words, *(r["text"] for r in self._said(now - HOT_DAYS * life.DAY))]
        return lambda t: stock.uninvited(t, texts_)

    def _about_worn(self, text: str, worn=None) -> bool:
        """О том ли текст, о чём первой писали уже дважды без новой записи: по имени, а темы без имён — по общим словам."""
        if any(value.named(text, n) for n in (self._worn() if worn is None else worn)):
            return True
        mine, since = value.stems(text), self.clock() - TOPIC_WINDOW
        past = [(at, value.stems(t)) for t, at in self._firsts()]
        if any(len(mine & old) >= max(SAME_SHARED, SAME_SHARE * min(len(mine), len(old))) for _, old in past):
            return True  # та же мысль другими словами, хоть и давно
        near = [(at, mine & old) for at, old in past if at >= since and len(mine & old) >= TOPIC_SHARED]
        if len(near) < TOPIC_MAX:
            return False
        keys = set().union(*(shared for _, shared in near))
        heard = next((r["created"] for r in self.db.q(
            "SELECT text, created FROM entries WHERE source='tg' ORDER BY created DESC LIMIT 200")
            if len(keys & value.stems(r["text"])) >= TOPIC_HEARD), 0)
        return sum(at > heard for at, _ in near) >= TOPIC_MAX

    def _fresh(self, rows) -> list:
        """Записи повода без исчерпанных тем и без тех, где человек что-то сам убрал или не стал открывать."""
        worn, asked = self._worn(), moments.asked_about(self.db)  # LOG-90 п. 9: о вечере уже спросили наутро
        return [r for r in rows if r["id"] not in asked and not value.put_away(r["text"])
                and not any(value.named(r["text"], n) for n in worn)]

    def fact_ok(self, now: float) -> bool:
        """Справка о мире возможна: за `FACT_EVERY` её ещё не было."""
        return not any(x.get("fact") is True and now - x["at"] < FACT_EVERY for x in self.state()["sent"])

    def task_ok(self, kind: str, now: float) -> bool:
        """Приём возможен: повод — не новость, вчера и сегодня vetka ничего не предлагала и о предложенном не спрашивала, и такой вопрос
        не стоит сегодня в очереди."""
        st = self.state()
        return kind not in TASK_FREE and not any(
            (self._day(now) - self._day(x["at"])).days <= 1 and (x.get("task") is True or x.get("tip") is True or x.get("way") in TASK_WAYS or x["kind"] in TASK_KINDS)
            for x in st["sent"]) and self._tip(now, st) is None

    def _week(self, now: float) -> list[str]:
        """Тексты сообщений первой за `TOPIC_WINDOW`."""
        return [t for t, at in self._firsts() if now - at < TOPIC_WINDOW]

    def _trouble(self, now: float) -> bool:
        """В записях последних дней есть трудность: тяжесть от 1 по оценке лёгкого слоя."""
        since = (self._day(now) - timedelta(days=HOT_DAYS)).isoformat()
        return any(v for d, v in memory._severity(self.db).items() if d >= since)

    def _hints(self, c: Cand, plan: dict, ask: bool, now: float, easy: bool = True, think: bool = True, ways: tuple[str, ...] = ()) -> str:
        """Подсказки сильной модели: вид пользы или ход, можно ли вопрос и приём, что уже писали недавно."""
        fill = self.persona.fill
        out = [fill(_B["HINT_WAYS"]).format(ways="\n".join(f"  {n}) {fill(_B['WAY_HINTS'][w])}" for n, w in enumerate(ways, 1)))] if ways else \
            [] if c.kind in BY_DAY or c.kind in ABOUT and plan["move"] not in ABOUT_MOVES else [memory.plan_hint(plan, self.persona)]
        if c.kind == "care" and c.data["mode"] == "same":
            out.append(fill(_B["HINT_ASK_SELF" if ask else "HINT_NO_ASK"]))
        elif c.kind in BY_DAY:
            out.append(fill(_B["HINT_ASK_OLD" if ask else "HINT_NO_ASK"]))
        elif c.kind not in ASKING and not (c.kind == "event" and c.over):
            out.append(fill(_B["HINT_NO_ASK" if not ask else "HINT_ASK_BACK" if c.kind == "back" else "HINT_ASK_OK" if easy and think else "HINT_ASK_LIGHT" if easy else "HINT_ASK_THINK"]))
        if c.kind == "care":
            pass  # что можно в осторожном тоне, сказано в самом задании
        elif self._no_tip(now):
            out.append(fill(_B["HINT_NO_TIP"]))
        elif c.kind in value.GAIN_KINDS and not self.task_ok(self._as(c), now):
            out.append(fill(_B["HINT_NO_TASK"]))
        out += [fill(h) for h in memory.worn_endings(self.db, now)]
        if c.kind not in OWN_HINTS:
            out.append(fill(_B["HINT_FACT_OK" if self.fact_ok(now) and c.kind != "event" else "HINT_NO_FACT"]))
        if c.kind not in ("chapter", "care") and any(value.sick(r["text"]) for r in self._said(now - value.HEALTH_KIN, limit=100)):
            out.append(fill(_B["HINT_STALE"]))
        worn = {} if c.over or c.kind in TOPIC_FREE else self._worn()
        if worn:
            out.append(fill(_B["HINT_WORN"]).format(names=", ".join(self._full_name(n) for n in sorted(worn))))
        if c.kind in LOOK_BACK or c.data.get("mode") == "good":
            out.append(fill(_B["HINT_THEN"]))
        today = self._said_today(now)
        if today:
            out.append(fill(_B["HINT_TODAY"]).format(items="\n".join(f"  «{memory._clip(t, 300)}»" for t in today)))
        recent = self._recent(RECENT_SHOWN)
        if recent:
            out.append(fill(_B["HINT_RECENT"]).format(items="\n".join(f"  «{memory._clip(t, 300)}»" for t in recent)))
            starts = sorted({w for w in map(value.start, recent[:RECENT_MSGS]) if w})
            if starts and c.kind not in value.OWN_FORM:
                out.append(fill(_B["HINT_STARTS"]).format(words=", ".join(f"«{w.capitalize()}»" for w in starts)))
        if self._failed[0] == self._day(now).isoformat() and c.kind in DAILY + ("insight",):
            out.append(fill(_B["HINT_OTHER"]).format(text=memory._clip(self._failed[1], 300)))
        if c.data.get("mourn") or c.data.get("raw"):
            out.append(fill(_B["HINT_LOSS" if c.data["mourn"] else "HINT_ACUTE"]))
        elif c.kind == "care" or c.kind in value.GAIN_KINDS:
            out.append(fill(_B["HINT_NEW_CARE" if c.kind == "care" else "HINT_NEW"]))
        if c.kind in value.NEW_KINDS and ask and value.how(self._before(now)):
            out.append(fill(_B["HINT_NO_HOW"]))
        if c.kind in GROUNDED:
            out.append(fill(_B["HINT_REF"]))
        if c.kind not in OWN_HINTS + ONE_DRAFT:
            out.append(fill(_B["HINT_DRAFTS_CARE" if c.kind in BY_DAY else "HINT_DRAFTS"]))
        return "\n".join(f"- {h}" for h in out)

    def _full_name(self, stem: str) -> str:
        """Основа → слово, как оно стоит в сообщениях и записях (самое короткое)."""
        texts_ = [t for t, _ in self._firsts()]
        found = {m for t in texts_ for m in re.findall(rf"(?<!\w){stem}\w*", t.replace("ё", "е"), re.I)}
        return min(found, key=len, default=stem)

    def _words(self, c: Cand) -> list[str]:
        """Слова человека, по которым проверяется пересказ: записи повода и записи после него."""
        rows = list(c.data.get("entries") or [])
        ids = [i for i in self._source_ids(c, earlier=False) if i not in {r["id"] for r in rows}]
        out = [r["text"] for r in rows] + [e["text"] for e in (self.db.entry(i) for i in ids[:20]) if e is not None]
        return [t for t in out if (t or "").strip()]

    @staticmethod
    def _fresh_words(c: Cand, now: float) -> list[str]:
        """Самые свежие записи повода: позже разговор с врачом уже прошёл, и чем он кончился, неизвестно."""
        return [r["text"] for r in c.data.get("entries") or [] if now - r["created"] <= value.TALK_FRESH]

    async def _pick_finding(self, c: Cand) -> dict | None:
        """Находка недели: архив по текстам нитей (записи не моложе 30 дней, без записей самих нитей) и лёгкий слой
        с высоким порогом (`memory.pick_weekly_finding`)."""
        now_text = "\n".join(c.data["texts"])
        exclude, floor = set(c.data["exclude"]), self._floor()
        if floor:
            exclude |= {r["id"] for r in self.db.q("SELECT id FROM entries WHERE source != 'tg' OR created <= ?", floor)}
        archive = await self.advisor.archive_for(now_text, exclude, min_age=FINDING_ARCHIVE_AGE)
        return await memory.pick_weekly_finding(self.advisor, self.persona.fill(_B["finding.now"]) + now_text, archive,
                                                log_it=not self.dry, entry_ids=c.data["exclude"])

    def _source_ids(self, c: Cand, earlier: bool = True) -> list[int]:
        """id записей (`earlier` — и прежних, показанных рядом), из которых собран повод (строка нити, тяжёлой записи, практики, сюжета, портрета; записи нитей и
        находки; месяц главы): удаление любой из них стирает разбор лёгкого слоя (`triage_log`)."""
        d = c.data
        rows = ([d["row"]] if d.get("row") is not None else []) + list(d.get("rows") or [])
        ids = {r["entry_id"] for r in rows if "entry_id" in r.keys()}
        ids.update(r["id"] for key in ("entries", *(("earlier",) if earlier else ())) for r in d.get(key) or [])  # LOG-58: записи, по которым собран повод
        ids.update(d.get("exclude") or [])
        if isinstance(d.get("entry_id"), int):  # вопрос-история от нити, моста или семени
            ids.add(d["entry_id"])
        if isinstance(d.get("finding"), dict):
            ids.add(d["finding"]["entry_id"])
        if c.kind == "chapter":
            ids.update(r["id"] for r in self.db.q("SELECT id FROM entries WHERE day BETWEEN ? AND ?",
                                                  d["start"], d["end"]))
        return sorted(i for i in ids if isinstance(i, int))

    def _skip_day(self, c: Cand, now: float) -> None:
        """Повод снят на сегодня без отметок в таблицах (больная тема, нет сильной находки)."""
        self._update(lambda st: st["skip"].__setitem__(c.kind, self._day(now).isoformat()))

    def _weak(self, c: Cand, now: float) -> None:
        """LOG-58: текста, который стоит отправить, не вышло (проверка пользы или SKIP модели). Сегодня берём другой повод, этот не
        сгорает: завтра ещё одна попытка, после `FAILS_MAX` неудач — снимается. «То, что занимает» ждёт новой записи."""
        key = f"{c.kind}:{c.ref}"
        if c.kind == "now" or self.state()["fails"].get(key, 0) + 1 >= (PAST_FAILS if c.kind == "past" else FAILS_MAX):
            self._mark(c, now, sent=False)
            self._update(lambda st: st["fails"].pop(key, None))
            return

        def go(st):
            st["fails"] = dict(list({**st["fails"], key: st["fails"].get(key, 0) + 1}.items())[-30:])
            st["skip"][c.kind] = self._day(now).isoformat()
        self._update(go)

    def _wait_return(self, c: Cand, now: float) -> None:
        """LOG-23 п. 6б: нить возврата не снята (`asked` пуст), сегодня её больше не берём, завтра — снова кандидат.
        Отсрочки исчезнувших нитей при этом отбрасываются."""
        alive = {str(r["id"]) for r in self.db.q("SELECT id, meta FROM card WHERE kind='plan' AND state=?", card.LIVE)
                 if card.parse_meta(r["meta"]).get("asked") is None}

        def go(st):
            st["return_wait"] = {k: v for k, v in st["return_wait"].items() if k in alive}
            st["return_wait"][str(c.ref)] = self._day(now).isoformat()
            # LOG-26: момент проверки моделью (SKIP) — новыми для следующей считаются только записи после него.
            # Ошибка, нехватка бюджета и сбой Telegram момент не сдвигают: модель записи не проверила или ответ не дошёл.
            st["return_at"] = {k: v for k, v in st["return_at"].items() if k in alive}
            if c.data.get("checked"):
                st["return_at"][str(c.ref)] = now
        self._update(go)

    # --- отметки ----------------------------------------------------------------------------------------
    def _mark(self, c: Cand, now: float, sent: bool) -> None:
        """Повод снят (отправлен или SKIP/ошибка без запасного текста). Одной транзакцией с state."""
        db = self.db
        def _set_card_meta(cid, key, val):
            row = db.one("SELECT meta FROM card WHERE id=?", cid)
            if row is not None:
                m = card.parse_meta(row["meta"])
                m[key] = val
                db.x("UPDATE card SET meta=? WHERE id=?", json.dumps(m, ensure_ascii=False), cid)

        with db.tx():
            if c.kind == "event" and c.data.get("phase") not in ("before", "today", "talk") or c.kind == "event" and c.data["phase"] == "today" and sent:
                _set_card_meta(c.ref, "asked", now)
            elif c.kind == "practice":
                _set_card_meta(c.ref, "checked", now)
            elif c.kind == "story" and c.data.get("seed") is not None:
                # LOG-85 этап 3: «чего не знаем» живёт 60 дней или один вопрос -> стирается
                db.x("DELETE FROM card WHERE id=? AND kind='unknown'", c.data["seed"])
                card.mark_card_drive_dirty(db)
            elif c.kind == "insight":
                if sent:
                    facts.mark_told(db, c.data["pattern"], now)
            elif c.kind == "close" and not self.dry:  # и SKIP модели: этому человеку — снова через 2 недели
                memory.mark_close_person(db, c.data["person"], now)
            if sent and c.data.get("back") is not None:
                helps.mark_checked(db, c.data["back"]["id"], now)

            def go(st):
                if c.kind == "story":
                    src = c.data["source"]
                    if src == "legacy":
                        st["legacy_at"], st["legacy_n"] = now, st["legacy_n"] + 1
                    elif src == "self":
                        st["self_at"], st["self_n"] = now, st["self_n"] + 1
                    st["starter_n"] += 1 if src in ("starter", "bridge", "seed", "thread") else 0
                    if sent and c.data.get("voice"):
                        st["voice_at"] = now
                if c.kind == "chapter":
                    st["chapter_month"] = c.data["month"]
                if c.kind in ("first", "week1", "week3"):
                    st[c.kind] = True
                if c.kind in SAME_MAX:
                    again = st["same"]["n"] if st["same"]["top"] == c.data["top"] else 0
                    st["same"] = {"top": c.data["top"], "n": again + 1 if sent else SAME_MAX[c.kind]}
                    st["hot_id"], st["first"] = max(st["hot_id"], c.data["top"]), st["first"] or c.kind == "care"
                if c.kind == "event" and c.data.get("phase") in ("before", "talk"):
                    st["before"] = [*st["before"], c.ref][-30:]
                if c.kind == "event" and c.data.get("phase") == "today" and not sent:
                    st["skip"]["event"] = self._day(now).isoformat()  # ещё рано или уже рассказал: назавтра посмотрим снова
                if sent:
                    st["used"] = [*st["used"], *([i, now] for i in c.data.get("used") or ([c.data["row"]["entry_id"]] if c.kind == "event" else []))][-100:]
                if c.kind == "past":  # отправили — эта история больше не нужна; не вышло — не годится ни одна из показанных
                    st["past"] = [*st["past"], *(sent and c.data.get("used") or [r["id"] for r in c.data["entries"]])][-PAST_KEEP:]
                if c.kind == "hook":
                    hooks.mark(db, c.ref, now, used=sent)
                if c.kind == "stock":
                    used = c.data["item"]["id"]
                    st["stock"] = [i for i in st["stock"] if i != used] + [used]
                if c.kind in ("first", "now", "week1", "week3"):
                    st["hot_id"] = max([st["hot_id"], c.data.get("top", 0)] + [r["id"] for r in c.data["entries"]])
                if c.data.get("news") and st["news"].get("id") == c.data["news"]["id"]:  # и не вышло — тоже закрыта
                    st["news"]["sent"] = True
                if not sent:
                    if c.kind in ("story", "finding", "close", "portrait", "back"):
                        st["skip"][c.kind] = self._day(now).isoformat()
                    return
                st["sent"] = [x for x in st["sent"] if now - x["at"] < SENT_KEEP] + [
                    {"kind": c.kind, "at": now, "over": c.over, "q": c.data.get("q") is True,
                     "way": (c.data.get("plan") or {}).get("way") or "", "fact": c.data.get("fact") is True,
                     "task": c.data.get("task") is True, **({"news": True} if c.data.get("news") else {}),
                     **({"tip": True} if c.data.get("back") is not None else {})}]
                st["types"][c.kind]["last_at"] = now
            self._update(go)

    def _after_send(self, c: Cand, ids: list[int], html: str, now: float) -> None:
        back = c.data.get("back")
        with self.db.tx():
            marks.mark_sent(self.db, ids, now)  # reply — разговор с советчиком
            marks.remember(self.db, ids, "pro_now" if c.data.get("news") else f"pro_{c.kind}", plain_text(html), now, now,
                           self._source_ids(c) + ([back["entry_id"]] if back is not None else []))

            plan = c.data.get("plan") or memory.default_plan(c.kind)
            memory.note_move(self.db, ids, plan["move"], now)  # LOG-17: reply — реакция на этот ход
            if value.invites(html):
                memory.note_invite(self.db, ids[0], now)
            f = c.data.get("finding")
            if f and memory.finding_used(html, f):  # разговор от находки недели других находок не получит
                memory.mark_finding(self.db, f, [str(ids[0])], now)

            def go(st):
                st["pending"].append({"kind": c.kind, "msg": ids[0], "at": now, "move": plan["move"],
                                      "q": c.data.get("q") is True and back is None})  # о совете промолчали — это не отказ от вида сообщений
                if back is not None:
                    st["tip_msg"] = dict(list({**st["tip_msg"], **{str(i): back["id"] for i in ids}}.items())[-TIP_KEEP:])
                if c.kind == "story":
                    st["deeper"] = {"msg": ids[0], "at": now, "used": False}
                if c.kind == "close":
                    st["close"] = dict(list({**st["close"], **{str(i): c.data["person"] for i in ids}}.items())
                                       [-CLOSE_KEEP:])
            self._update(go)

    # --- слово человека без записи ----------------------------------------------------------------------------
    async def on_pace(self, rest: str) -> str:
        """Кнопка `stop` («Пока не пишите», `bot.callbacks["pace"]`): молчим, пока человек сам не расскажет. Прежние кнопки частоты
        («Чаще / Как сейчас / Реже», «Пореже») остались под старыми сообщениями: нажатие гаснет молча и ничего не меняет."""
        if rest not in ("more", "less", "same", "rare", "stop"):
            return ""
        now = self.clock()
        self._update(lambda st: st.update(word_at=now))
        if rest != "stop":
            return ""
        self._metric("pace_set", decision=rest)
        self._update(lambda st: st.update(stop_at=now))
        return self.t.STOP_DONE_HEIRS if self._heirs() else self.t.STOP_DONE

    async def on_reaction(self, message_id) -> None:
        """Реакция под сообщением — отклик: человек не считается молчащим; под сообщением первой — ещё и ответ на него. Просьбу не
        писать она не отменяет. Какая реакция, не хранится."""
        if type(message_id) is not int:
            return
        row = self.db.one("SELECT kind FROM bot_msgs WHERE message_id=?", message_id)  # текст старше 30 дней уже стёрт
        now = self.clock()
        with self.db.tx():
            if row is not None and row["kind"].startswith("pro_"):
                marks.note_answer(self.db, message_id, now)
            self._update(lambda st: st.update(word_at=now))

    def _heirs(self) -> bool:
        """Включена ли у человека передача близким: её предупреждения приходят и после «Пока не пишите»."""
        return self.advisor.heirs()

    async def on_tip(self, rest: str) -> str:
        """LOG-58: кнопки под вопросом, пригодилось ли (`bot.callbacks["tip"]`): `yes|no|skip:<id>`. Ответ дописывается в сообщение."""
        how, _, num = rest.partition(":")
        h = helps.row(self.db, int(num)) if num.isdigit() else None
        if how not in ("yes", "no", "skip") or h is None:
            return ""
        now = self.clock()
        if how != "skip":
            helps.set_status(self.db, h["id"], "helped" if how == "yes" else "not_helped", now)
        else:
            self._metric("tip_answer", outcome="untried")

        def go(st):
            st["word_at"] = now
            st["pending"] = [p for p in st["pending"] if st["tip_msg"].get(str(p["msg"])) != h["id"]]
        self._update(go)
        self._tip_metrics()
        return {"yes": self.t.TIP_YES_DONE, "no": self.t.TIP_NO_DONE, "skip": self.t.TIP_SKIP_DONE}[how]

    def _tip_metrics(self) -> None:
        """«Помогло / нет» — кнопкой или словами (лёгкий слой): по разу на совет, без текста."""
        rows = helps.rows(self.db, "helped", 500) + helps.rows(self.db, "not_helped", 500)
        new = [r for r in rows if r["id"] not in self.state()["tips"]]
        if new:
            self._update(lambda st: st.update(tips=[r["id"] for r in rows]))
            for r in new:
                self._metric("tip_answer", outcome=r["status"])

    async def on_not_so(self, rest: str, msg: dict) -> str:
        """LOG-58: «Не так» под письмом недели и выводом (`bot.msg_callbacks["notso"]`): вывод больше не используется, а ответ
        человека на просьбу поправить — обычный разговор с подсказкой `memory.HINT_NOT_SO`."""
        now = self.clock()
        if rest.isdigit():
            facts.wrong(self.db, int(rest))
        self._update(lambda st: st.update(word_at=now))
        self._metric("first_wrong", step="insight" if rest.isdigit() else "week1")
        q = marks.quote_for(self.db, msg.get("message_id"), now)
        src = self.db.one("SELECT src FROM bot_msgs WHERE message_id=?", msg.get("message_id"))
        sent = await self.tg.send_message(self.cfg.owner_id, self.t.NOT_SO_ASK, reply_to=msg.get("message_id"))
        mid = sent.get("message_id") if isinstance(sent, dict) else None
        if mid is not None:
            with self.db.tx():
                marks.mark_sent(self.db, [mid], now)
                marks.remember(self.db, [mid], "not_so", self.t.NOT_SO_ASK + (f"\n\n{q.text}" if q else ""), now, now,
                               lookback._ids(src["src"]) if src and src["src"] else [])
        return ""

    # --- «Другой вопрос» (п. 12) ------------------------------------------------------------------------------
    async def other_question(self, rest: str, msg: dict) -> str:
        """Кнопка под вопросом-историей (`bot.msg_callbacks["story"]`): сообщение правится новым вопросом, до
        `STORY_OTHER_MAX` раз. В лимит не входит, откат не трогает. Выше 80 % потолка — стартовый список.
        Прошлый вопрос мог быть о близких, а передачу с тех пор выключили: модели он тогда не показывается."""
        mid = msg.get("message_id")
        now = self.clock()
        q = marks.quote_for(self.db, mid, now)
        st = self.state()
        n = st["other"].get(str(mid), 0)
        if q is None or q.kind != "pro_story" or n >= STORY_OTHER_MAX:
            return texts.STORY_OTHER_LIMIT
        starter = self.t.STORY_STARTERS[st["starter_n"] % len(self.t.STORY_STARTERS)]
        html = None
        paid: list = []
        if self.budget.spent() <= self.budget.cap * BUDGET_SHARE:
            body = self.persona.fill(_B["other.why"]) + _B["other.ask"].format(
                question=q.text if self._heirs() else value.without_readers(q.text) or starter, starter=starter)
            try:
                html = await self.advisor.compose_proactive("proactive_story", body, paid=paid)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("proactive other: %s", type(e).__name__)
        html, _ = helps.take(html or "")
        if not self._heirs() and value.readers(html) or value.sick(plain_text(html)):
            html = ""
        from_model = bool(html)
        html = html or fmt.esc(starter)

        def go(s):
            s["starter_n"] += 1
            s["other"][str(mid)] = n + 1
            s["other"] = dict(list(s["other"].items())[-OTHER_KEEP:])
        self._update(go)
        markup = buttons([(texts.STORY_BUTTON, f"{STORY_PREFIX}:x")]) if n + 1 < STORY_OTHER_MAX else None
        await self.tg.edit_message_text(self.cfg.owner_id, mid, fmt.html_caption(html, self.t.CAPTION_PROACTIVE),
                                        reply_markup=markup, parse_mode="HTML")
        self.db.x("UPDATE bot_msgs SET text=?, at=? WHERE message_id=?", plain_text(html), now, mid)
        if from_model:  # LOG-51: новый вопрос написала модель — 1 ответ; стартовый список не тратит
            self._charge(paid)
        return texts.STORY_OTHER_DONE

    def _charge(self, paid) -> None:
        """Сообщение первой от модели — ответ vetka (LOG-51). LOG-89: первые 30 дней человека — без списания (`GuestBudget.free_first`)."""
        if getattr(self.budget, "free_first", lambda: False)():
            return
        self.advisor.charge(1, paid)

    # --- шаг -----------------------------------------------------------------------------------------------------
    async def tick(self) -> str | None:
        memory.watch(self.db)
        return await self._tick()

    async def _tick(self) -> str | None:
        """Одна проверка. → вид отправленного сообщения первым или None."""
        now = self.clock()
        if getattr(self.budget, "blocked", lambda: False)():  # LOG-26 этап 4: лимит гостя — тихо, без запасных
            return None
        if self.newcomer is not None and self.newcomer.holds(now):
            return None  # LOG-47: до первой записи пишут только напоминания первых дней
        self._init(now)
        self._verdicts(now)
        self._tip_metrics()
        st = self.state()
        await self._first21(now, st)
        if self.quiet_reason(now, st) is not None:
            return None
        if echo.load(self.db.get(echo.STATE_KEY))["ids"]:
            return None  # сначала лёгкий слой разберёт пачку и обновит память
        if self._quiet_today(now, st):
            return await self._evening(now)  # сегодня уже решили, что сказать нечего: вечерний вопрос, если он согласился (LOG-89)
        roomed = self._room_mode(now) and self.wrote_first(now, st) is True
        if roomed:  # LOG-89: третья неделя, он сегодня написал первым — сообщения дня нет, кроме дня его плана и важного события
            day = self._day(now).isoformat()
            if first21.state(self.db)["room_day"] != day:
                first21.update(self.db, lambda f: f.__setitem__("room_day", day))
        late = self._last_chance(now, st)
        if st["err_at"] is not None and 0 <= now - st["err_at"] < ERROR_WAIT and not late:
            return None  # модель не ответила: повод тот же, попытка позже
        if (self._moment(None, now, st) is None or not st["first"]) and self._room(st, now):
            if not await self._read_news(now):
                if not late:
                    self._failed_call(now)
                    return None
                return await self._safe(now)
        self._end_hard()
        st = self.state()
        if self._crisis_near(now) or self.hard(st):
            helps.cancel(self.db, now)  # трудные дни или кризис: к предложенному раньше не возвращаемся
        if sent := await moments.morning(self, now, st):  # LOG-90 п. 9: наутро после тяжёлого вечера
            return sent
        cands = self.allowed(self.candidates(now, st), st, now)
        if any(c.data.get("phase") == "talk" and now < c.data["from"] for c in cands):
            return None  # LOG-89: сегодня он сам назвал час трудного разговора — сообщение дня придёт перед ним, а не раньше
        if not roomed and not any(c.over or c.data.get("phase") or c.kind in ("first", "week1", "week3") for c in cands):
            if sent := await moments.contrast(self, now, st):  # LOG-90 п. 11
                return sent
            st = self.state()
        for c in cands:
            if self._moment(c, now, st) is not None or roomed and not (c.over or c.data.get("phase") or c.kind == "week3"):
                continue
            fixed = c.kind in FIXED
            if not fixed and not self._try(now, c.kind):
                continue
            gen = memory.generation(self.db)
            html, how = await self.compose(c, self.clock())
            if self._changed(now, gen):
                return None  # не помечаем: повод вернётся, если ещё годится
            if html is None:
                self._note_failure(c, "lost" if how == "error" and late else how, now)
                if how == "sore":
                    self._untry(now, c.kind, sore=True)
                    self._skip_day(c, self.clock())  # больная тема: первым не поднимаем, повод не снят
                elif how == "wait":
                    self._wait_return(c, self.clock())  # LOG-23: условие нити возврата не наступило — завтра
                elif how == "error" and not late:
                    self._again_later(now, c.kind)
                    return None
                elif how in ("weak", "error") or (how == "skip" and c.kind in ("first", "week1", "week3", "now", "back", *BY_DAY)):
                    self._weak(c, self.clock())  # LOG-58: повод не сгорает, завтра ещё попытка
                elif how != "budget":
                    self._mark(c, self.clock(), sent=False)
                if c.kind == "finding" and how == "skip" and c.data.get("finding") is None:
                    self._untry(now, c.kind)  # похожего не нашла лёгкая модель, автора не звали
                continue
            if not self._may_send(c, html):  # передачу выключили, пока текст готовился, или о ней заговорила модель
                if c.kind != "story":
                    self._weak(c, self.clock())
                continue
            if await self._send(c, html):
                return c.kind
        return None if roomed else await self._from_stock(late)

    def _last_chance(self, now: float, st: dict) -> bool:
        """Модель не отвечает, а ждать больше нельзя: кончается день или окно человека прошло и попыток уже `ERRORS_DAY`."""
        hour = self._local(now + ERROR_WAIT).hour
        return hour >= life.WINDOW_HOURS[1] or hour >= max(b for _, b in self.windows(now, st)) and self._tries(st, now)["err"] >= ERRORS_DAY

    async def _safe(self, now: float) -> str | None:
        """Записи прочитать так и не вышло: самое безопасное — вопрос о самом человеке. Рядом с кризисом молчим."""
        c = self._cand_stock(now, self._day(now), self.state())
        if c is None:
            return None
        if sent := await self._ready_hook(now, self._hooks(now, self.state())):
            return sent
        c.data["item"] = stock.warm(c.data["who"], self.state()["stock"], self._lately(now))
        return c.kind if await self._send(c, fmt.esc(stock.text(c.data["item"], self.persona.guest))) else None

    async def _from_stock(self, late: bool) -> str | None:
        """Полезного сегодня не вышло. Сначала — повод из копилки (LOG-93, `_from_hooks`): фраза от лёгкой модели, за ней готовый
        вопрос, который уже прошёл проверку, а не прошли оба — общий вопрос. Поводов на сегодня нет — как раньше: в спокойные дни
        строка о его же истории (`line`, LOG-81), давняя история, новому человеку — помощь начать, простая строка; в трудные — продолжение разговора о нём самом. Не вышло и это — общий вопрос: на знакомство или о нём
        самом (LOG-93). Чем кончилась беда, мы не знаем, и вопрос о милой мелочи из прошлого ранит.
        Сначала ждём, пока не кончатся попытки (или день)."""
        now, st = self.clock(), self.state()
        if self.quiet_reason(now, st) is not None or self._moment(None, now, st) is not None or not self._room(st, now):
            return None
        if not late and self._left(st, now) and self.allowed(self.candidates(now, st), st, now):
            return None
        c = self._cand_stock(now, self._day(now), st)
        if c is None:
            return None
        hard, today, must = self.hard(st), self._day(now), self._must_write(now)
        if hard:
            own = [self._cand_care(now, today, st)]
        else:
            own = [self._cand_good(now, today, st), self._cand_line(now, today, st), self._cand_past(now, today, st) if st["skip"].get("past") != today.isoformat() else None,
                   self._cand_start(now, st) if st["skip"].get("back") != today.isoformat() else None, self._cand_line(now, today, st, simple=True, must=must)]
        rich = self.budget.spent() <= self.budget.cap * BUDGET_SHARE
        if not rich:
            self._lost(now)
        if rich:
            gen = memory.generation(self.db)
            await self._read_hooks(now)
            if self._changed(now, gen):
                return None
        found = self._hooks(now, st)
        if found:
            got = await self._from_hooks(now, found, write=rich)
            if got is not None:
                return got or None
            rich = False  # по его записям уже пробовали: сильного автора второй раз не зовём
        lined = False  # по строке о его истории сегодня уже отказ: в обычный день второй раз не пробуем, в последний — пробуем
        for own in filter(None, own if rich else []):
            last = own.data.get("simple") is True
            if not hard and not last and (self._resting(own, self.state(), now) or own.kind == "line" and lined):
                continue
            lined = lined or own.kind == "line"
            gen = memory.generation(self.db)  # вопрос сегодня всё равно уйдёт вне очереди: лучше по его же словам, чем готовый
            own.data["ask"] = True
            html, how = await self.compose(own, now)
            if self._changed(now, gen):
                return None
            if html is not None and self._may_send(own, html):
                return own.kind if await self._send(own, html) else None
            self._note_failure(own, "lost" if how == "error" else how, now)
            if how != "error" and not last:
                self._weak(own, self.clock())
        if not hard and first21.state(self.db)["evening"] == "yes" and not self._tries(self.state(), now)["lost"]:
            self._hush()  # LOG-89: он согласился на вечерний вопрос — сегодня он, а не готовый вопрос; до вечера ждём
            return await self._evening(self.clock())
        item = None
        if c.data["items"]:
            gen = memory.generation(self.db)
            item = await stock.choose(self.advisor, c.data["items"], c.data["who"], c.data["seen"])
            if self._changed(now, gen):
                return None
        before = self._before(now)
        if item is None and not hard and value.how(before):  # спокойные дни: не второе «Как вы?» и не вопрос про сон, а знакомство
            item = next(iter(stock.shortlist(replace(c.data["who"], trouble=False), st["stock"])), None)
        c.data["item"] = item or stock.warm(c.data["who"], self.state()["stock"], self._lately(now))
        return c.kind if await self._send(c, fmt.esc(stock.text(c.data["item"], self.persona.guest))) else None

    # --- копилка поводов (LOG-93, `hooks.py`) ---------------------------------------------------------------------
    async def _read_hooks(self, now: float) -> None:
        """Свежие записи — в копилку до отбора: фоновый разбор мог до них ещё не дойти."""
        since = (self._day(now) - timedelta(days=HOT_DAYS)).isoformat()
        if any(r["day"] >= since for r in hooks.unread(self.db, self._day(now), 1)):
            try:
                await hooks.read(self.advisor, now)
            except Exception as e:  # бюджет, сеть, JSON
                log.warning("proactive: hooks: %s", type(e).__name__)

    def _hooks(self, now: float, st: dict) -> list[tuple[hooks.Hook, object]]:
        """Поводы, о которых можно написать сейчас, с их записями: лучшие раньше. Рядом с кризисом, в первые дни беды и пока у близкого что-то
        решается — ни одного: там прежние правила."""
        hard = self.hard(st)
        if self._crisis_near(now) or self._deciding(st, now) or hard and self._raw(st, now) is not None:
            return []
        found = hooks.alive(self.db, now, self._day(now), hard, self.cfg.tz)
        if not found:
            return []
        trouble = self._mood_rows(st)[0]
        heavy = set(st["mood"]["hard"]) | set(st["mood"]["loss"]) | {r["id"] for _, _, r in trouble}
        # с чего началась эта полоса; умер близкий или стало резко хуже — считаем заново: радость до такой вести уже ранит
        since = max([min((at for at, _, _ in trouble), default=0), *[at for at, lost, _ in trouble if lost][-1:],  # от первой вести о потере, как в `_raw`
                     *(at for at, lost, row in trouble if not lost and value.acute(row["text"]))])
        ahead = any((self._day(now) - self._day(at)).days <= n + 1 for at, _, row in trouble for n in value.decides(row["text"]))  # завтра операция, ответ
        worse = trouble and self._day(trouble[0][0]) == self._day(now)  # сегодня снова тревожно: о приятных мелочах — не сегодня
        hurt_kin = hurt_names = ()
        if any(h.span in ("month", "year") or h.kind == "person" for h in found):
            hurt_kin, hurt_names = self._hurt(self.db.q("SELECT id, text FROM entries WHERE source IN ('tg', 'import') AND trim(text) != ''"), heavy)
        near_kin, near_names = self._troubled(st)
        health, sore, worn = memory.health(self.db, now), memory.sore_people(self.db), self._worn()
        ill = health.kin if health is not None else frozenset()
        asked, ban, sev = moments.asked_about(self.db), self._ban(), memory._severity(self.db)
        floor, unsettled = self._floor(st), self._unsettled(st, now)

        def ok(h: hooks.Hook, row) -> bool:
            if row is None or row["id"] in asked or memory.crisis_hint(row["text"]) or value.put_away(row["text"]):
                return False
            words, at = f"{h.words}\n{h.ready}", self._written(row) if row["source"] == "import" else row["created"]
            people, called = value.kin(words), value.names(words)
            if value.sick(words) or value.loss(words) or self._names_lost(words) or value.is_banned(words, ban) or memory.mentions(words, sore) \
                    or people & (ill | near_kin) or any(value.named(words, n) for n in (*near_names, *worn)):
                return False
            if ahead and h.kind not in hooks.BODY or worse and h.kind not in (*hooks.BODY, "helps"):
                return False
            if h.kind in hooks.BODY:
                return not people and (not hard or at >= since)  # о своём сне он мог сказать и в самой трудной записи
            if not value.askable(words) or row["id"] in heavy and h.kind != "helps" or h.kind != "helps" and sev.get(row["day"], 0) >= memory.HEAVY:
                return False
            if h.span in ("month", "year") or h.kind == "person":  # о давнем и о людях — только те, о ком трудной записи не было ни разу
                if any(k in hurt_kin for k in people) or any(value.named(words, n) for n in hurt_names):
                    return False
            if hard:  # после начала этой полосы — или то, что ему помогает, если это не человек
                return at > since or h.kind == "helps" and not people and not called
            return at > floor or not unsettled
        return [(h, row) for h in found if ok(h, row := self.db.entry(h.entry_id))]

    def _hook_rules(self, c: Cand, now: float, hard: bool) -> value.Rules:
        """Повтор темы копилка считает сама (`hooks.COOLDOWN`), поэтому здесь — только имена, о которых писали слишком часто, и почти тот же текст."""
        rows, worn = c.data["entries"], self._worn()
        old = [value.stems(t) for t, _ in self._firsts()]
        again = lambda t: any(value.named(t, n) for n in worn) or any(len(value.stems(t) & o) >= HOOK_SAME * max(len(value.stems(t)), len(o), 1) for o in old)  # noqa: E731
        return value.Rules("hook", [r["text"] for r in rows], hard=hard, follow=hard, fact_ok=False,
                           banned=lambda t, what=self._ban(): value.is_banned(t, what), refused=tuple(helps.refused(self.db)), heirs=self._heirs(),
                           recent=tuple(self._recent()), today=self._day(now).isoformat(),
                           later=[] if hard else self._dated(self._later_rows(c)[-RECENT_SHOWN:]), dated=self._dated(rows), fresh=self._fresh_words(c, now),
                           troubled=self._troubled(self.state()) if hard else (frozenset(), frozenset()), wishes=tuple(memory.wishes(self.db)),
                           health=memory.health(self.db, now), worn=again, uninvited=self._uninvited([r["text"] for r in rows], now))

    async def _from_hooks(self, now: float, found: list, write: bool = True) -> str | None:
        """Новая фраза по поводу из копилки: пишет лёгкая модель, проверяет сильная. Не прошла — следующий повод, потом готовый вопрос. → вид
        отправленного, "" — сейчас писать нельзя (он написал сам), None — по копилке не вышло."""
        hard = self.hard()
        for h, row in found[:HOOK_TRIES] if write else []:
            if not hooks.affordable(self.db, now, self.cfg.tz):
                log.info("proactive: hooks: month cap")
                break
            c, gen = Cand("hook", h.id, data={"entries": [row], "path": f"hook:{h.span}:{h.kind}"}), memory.generation(self.db)
            wishes = memory.style_block(self.db)
            raw = await hooks.write(self.advisor, h, row["text"], self.clock(), hard, tuple(self._recent()), wishes and wishes + "\n\n")
            if self._changed(now, gen):
                return ""
            if raw is None:
                break
            how = "weak"
            if raw:
                rules = self._hook_rules(c, now, hard)
                html, c.data["tip"], how = await value.choose(self.advisor, fmt.esc(raw), rules)
                if self._changed(now, gen):
                    return ""
                if how == "unchecked":
                    break
                if html is not None and hooks.off(html, h, row["text"]) is None and self._may_send(c, html):
                    c.data["task"], c.data["tip"] = rules.task, None
                    return "hook" if await self._send(c, html) else ""
            hooks.mark(self.db, h.id, now, used=False)
            self._metric("first_weak", step="hook", outcome=how)
        return await self._ready_hook(now, found)

    async def _ready_hook(self, now: float, found: list) -> str | None:
        """Вопрос к поводу, который сильная модель уже проверила: без вызова модели. В трудные дни — только проверенный для них."""
        hard = self.hard()
        for h, row in found:
            if h.ok != "any" and (hard or h.ok != "calm"):
                continue
            c = Cand("hook", h.id, data={"entries": [row], "path": f"ready:{h.span}:{h.kind}"})
            html = fmt.esc(value.spoken(h.ready, rules := self._hook_rules(c, now, hard)))
            if value.local(html, rules) is None and self._may_send(c, html):
                return "hook" if await self._send(c, html) else ""
        return None

    async def prepare_hooks(self) -> int:
        """Заранее проверить готовые вопросы, когда годных осталось мало: они нужны при сбое модели и после потолка месяца."""
        now, st = self.clock(), self.state()
        at, last = self.db.get(hooks.STATE_KEY), self._last_entry()
        if _num(at) and now - at < hooks.APPROVE_EVERY or last is None or now - last > LAST_DAYS * life.DAY or self.off() or st["stop_at"] is not None \
                or self.budget.spent() > self.budget.cap * BUDGET_SHARE or not hooks.affordable(self.db, now, self.cfg.tz):
            return 0
        found, hard = self._hooks(now, st), self.hard(st)
        good = ("any",) if hard else ("any", "calm")
        if sum(h.ok in good for h, _ in found) >= hooks.READY_LOW:
            self.db.set(hooks.STATE_KEY, now - hooks.APPROVE_EVERY + hooks.LOOK_EVERY)  # хватает: снова смотрим завтра
            return 0
        left = [(h, row) for h, row in found if h.ready and (h.ok == "" or hard and h.ok == "calm")]
        left = sorted(left, key=lambda x: x[0].span in ("day", "body"))[:hooks.APPROVE_BATCH]  # свежее уйдёт раньше, чем пригодится
        if not left:
            self.db.set(hooks.STATE_KEY, now - hooks.APPROVE_EVERY + hooks.LOOK_EVERY)
            return 0
        self.db.set(hooks.STATE_KEY, now)
        return await hooks.approve(self.advisor, [(h, row["text"], self._hook_rules(Cand("hook", h.id, data={"entries": [row]}), now, hard)) for h, row in left], hard)

    # --- сказать нечего (LOG-93: не молчим) ---------------------------------------------------------------
    def _must_write(self, now: float) -> bool:
        """Сегодня годится и слабая строка о его истории: без сообщения первой прошло уже `QUIET_MAX` дня (молчал ритм или был кризис),
        человек здесь меньше трёх дней или замолчал и сегодня его 3-й или 7-й день (LOG-89: ритм и так пропускает дни между ними). Сообщение, которое Telegram не принял, не в счёт: человек его не видел."""
        got = [self.db.one("SELECT max(at) AS at FROM bot_msgs WHERE kind LIKE 'pro\\_%' ESCAPE '\\'")["at"]]
        got += self.newcomer.sent_times() if self.newcomer is not None else []
        room = first21.state(self.db)["room_day"]  # LOG-89: день, когда он написал первым и сообщения дня не было, — не молчание
        got.append(datetime.combine(date.fromisoformat(room), datetime.min.time(), self.cfg.tz).timestamp() + 12 * 3600 if room else None)
        last = max(filter(None, got), default=None)
        word = self.last_word(self.state())
        gap = word is not None and (self._day(now) - self._day(word)).days in QUIET_FIRST[1:]  # LOG-89: замолчавшему на 3-й и 7-й день пишем всегда
        return last is None or gap or self.day_n(now) < QUIET_FROM_DAY or (self._day(now) - self._day(last)).days > QUIET_MAX

    def _quiet_today(self, now: float, st: dict) -> bool:
        at = st["quiet_at"]
        return at is not None and self._day(at) == self._day(now) and (self._last_entry() or 0) <= at

    def _hush(self) -> None:
        """До вечернего вопроса молчим: ни сообщения, ни списания. Причина — в журнале и в метрике, раз в день."""
        now, before = self.clock(), self.state()["quiet_at"]
        self._update(lambda st: st.update(quiet_at=now))
        if before is None or self._day(before) != self._day(now):
            log.info("proactive: nothing to say today")
            self._metric("first_sent", step="none", via="none", outcome="nothing")

    def _note_failure(self, c: Cand, how: str, now: float) -> None:
        """Текста нет: автору нечего дать по этим записям или второй раз не вышло годного — даём им отдохнуть (`rest`); не ответила модель или проверка — день не «нечего»."""
        again = how == "weak" and not c.data.get("unchecked") and self.state()["fails"].get(f"{c.kind}:{c.ref}", 0) > 0  # и вчера по ним не вышло
        if how == "skip" and c.data.get("seen") or again and c.kind in REST_KINDS:
            self._note_rest(c, now)
        elif how in ("lost", "budget") or c.data.get("unchecked"):
            self._lost(now)

    def _lost(self, now: float) -> None:
        self._update(lambda st: st.update(tries={**(t := self._tries(st, now)), "lost": t["lost"] + 1}))

    def _cand_stock(self, now, today, st) -> Cand | None:
        """Готовые вопросы под этого человека (`items`). None — молчим: недавно был кризис (действуют его правила) или первый вечер ещё впереди."""
        first = self.first_at()
        if first is None or (not st["first"] and now - first < FIRST_AFTER) or self._crisis_near(now):
            return None
        who = stock.Person(self._local(now).hour, few=hooks.count(self.db) < stock.FEW_HOOKS, known=bool(self._said(0, limit=1)), hard=self.hard(st), trouble=bool(memory._severity(self.db).get((self._last_day(self._said(0)) or [{"day": ""}])[-1]["day"])),
                           texts=[r["text"] for r in self._said(now - HOT_DAYS * life.DAY)],
                           today=[r["text"] for r in self._said(now - life.DAY) if r["day"] == self._day(now).isoformat()], seed=str(first))
        return Cand("stock", data={"who": who, "items": stock.shortlist(who, st["stock"], lambda t: not self._about_worn(t)),
                                   "seen": [r for r in self._said(0, limit=stock.ENTRIES) if r["created"] > self._floor(st)]})

    # --- первые 21 день (LOG-89, `first21.py`) ---------------------------------------------------------------------
    async def _evening(self, now: float) -> str | None:
        """Вечерний вопрос тому, кто на него согласился, в день, когда сказать нечего: с `EVENING_FROM`, готовым текстом (без модели и
        без списания), с кнопкой «Не спрашивать». Трудные дни и кризис рядом — молчим."""
        st = self.state()
        f21 = first21.state(self.db)
        if f21["evening"] != "yes" or self._local(now).hour < first21.EVENING_FROM or self.hard(st) or self._crisis_near(now):
            return None
        if self.quiet_reason(now, st) is not None or not self._room(st, now):
            return None
        if self.db.one("SELECT 1 FROM heavy_entries WHERE created >= ?", self._day_start(now)) is not None:
            return None  # сегодня была тяжёлая запись: «что хорошего» не к месту
        variants = first21._B["EVENING_Q"]
        text = variants[f21["ev_n"] % len(variants)]
        markup = buttons([(first21._B["B_EVENING_STOP"], f"{first21.PREFIX}:stop")])

        def go(s):
            s["sent"] = [x for x in s["sent"] if now - x["at"] < SENT_KEEP] + [{"kind": "evening", "at": now, "over": False, "q": True, "way": "light"}]
        self._update(go)  # до отправки: сбой Telegram не даст серии
        first21.update(self.db, lambda f: f.__setitem__("ev_n", f["ev_n"] + 1))
        try:
            ids = await fmt.send_html(self.tg, self.cfg.owner_id, fmt.html_caption(fmt.esc(text), self.t.CAPTION_PROACTIVE), reply_markup=markup)
        except Exception as e:
            log.warning("proactive evening: send: %s", error_note(e))
            if isinstance(e, (TelegramBlocked, TelegramDeactivated)):
                self._update(lambda s: s.update(blocked_at=now))
            return None
        first21.update(self.db, lambda f: f.__setitem__("ev_q", [*f["ev_q"], now][-first21.ANSWERS_KEEP:]))  # только доставленный вопрос
        with self.db.tx():
            marks.mark_sent(self.db, ids, now)
            marks.remember(self.db, ids, "pro_evening", text, now, now)
        self._metric("first_sent", step="evening", via="light", outcome="ask")
        return "evening"

    async def on_evening(self, rest: str) -> str:
        """Кнопка «Не спрашивать» под вечерним вопросом (`ev:stop`)."""
        if rest != "stop":
            return ""
        self._update(lambda st: st.update(word_at=self.clock()))
        first21.update(self.db, lambda f: f.__setitem__("evening", "no"))
        self._metric("newcomer", step="evening_stop")
        return first21._B["EVENING_STOP_DONE"]

    async def _first21(self, now: float, st: dict) -> None:
        """Каждую проверку: ответы на вечерний вопрос (id записей, без текста) и отказ от него словами; метрика «написал раньше vetka»."""
        f21 = first21.state(self.db)
        if f21["ev_q"] and f21["evening"] == "yes":  # после отказа ответов больше не собираем
            q = f21["ev_q"][-1]
            rows = self.db.q("SELECT id, text, created FROM entries WHERE source='tg' AND created > ? AND created <= ? ORDER BY created",
                             q, q + first21.STOP_WAIT)
            if any(first21.stops(r["text"]) for r in rows):
                first21.update(self.db, lambda f: f.update(evening="no"))
                try:
                    await self.tg.send_message(self.cfg.owner_id, first21._B["EVENING_STOP_DONE"])
                except Exception as e:
                    log.warning("proactive evening: stop: %s", error_note(e))
                self._metric("newcomer", step="evening_stop")
            else:  # ответ — одна первая запись в течение `EVENING_WAIT`, и только годная как «хорошее»
                first = rows[0] if rows and rows[0]["created"] <= q + first21.EVENING_WAIT else None
                if first is not None and first["id"] not in f21["answers"] and first21.good_answer(self.db, first["id"], first["text"]):
                    first21.update(self.db, lambda f: f.__setitem__("answers", [*f["answers"], first["id"]][-first21.ANSWERS_KEEP:]))
        n = self.day_n(now)
        day = self._day(now).isoformat()
        if 0 <= n <= first21.FIRST21 and f21["wf_day"] != day:
            first = self.wrote_first(now, st)
            if first is not None:
                first21.update(self.db, lambda f: f.__setitem__("wf_day", day))
                if first:
                    self._metric("wrote_first", d=n)

    def _crisis_near(self, now: float) -> bool:
        """Среди записей последних дней (а у замолчавшего — среди последних записей) есть кризисная: сами об отвлечённом не пишем."""
        return self._alarm(self._said(now - HOT_DAYS * life.DAY, limit=100) or self._said(0, limit=8))

    def _changed(self, since: float, gen: int) -> bool:
        """Пока модель писала текст, человек написал сам, удалил записи или попросил не писать, либо ему уже ушло другое
        сообщение первой: этот текст не отправляется."""
        now, st = self.clock(), self.state()
        return (self._wrote_since(since) or memory.generation(self.db) != gen or self.quiet_reason(now, st) is not None
                or not self._room(st, now, over=True))

    def _may_send(self, c: Cand, html: str) -> bool:
        """Последняя проверка перед отправкой, у всех поводов: раздумья модели вслух, зачин открытки и слова о болезни и лечении не
        уходят никогда (врач — только собеседник самого человека, `value.doctor`), близкие как читатели — только при включённой сейчас передаче."""
        if value.thinks(html):
            return False
        text = plain_text(html)
        if value.opener(text) or value.sick(text) and not (c.kind == "care" and value.doctor(text, "\n".join(self._fresh_words(c, self.clock())))):
            return False
        if c.kind != "stock" and (not c.data.get("mourn") and self._names_lost(text) or value.is_banned(text, self._ban())):
            return False
        return self._heirs() or not (value.readers(html) or c.data.get("source") in ("legacy", "self"))

    def _tries(self, st: dict, now: float) -> dict:
        today = self._day(now).isoformat()
        return st["tries"] if st["tries"]["day"] == today else {"day": today, "n": 0, "err": 0, "sore": 0, "lost": 0}

    def _try(self, now: float, kind: str) -> bool:
        """Есть ли ещё попытка написать по записям: всего `TRIES_DAY` в день, дальше — `_from_stock`."""
        if not self._left(self.state(), now):
            return False
        t = self._tries(self.state(), now)
        self._update(lambda st: st.update(tries={**t, "n": t["n"] + 1}))
        return True

    def _failed_call(self, now: float) -> None:
        """Сбой модели: следующая проба — через `ERROR_WAIT`."""
        self._update(lambda st: st.update(err_at=now, tries={**(t := self._tries(st, now)), "err": t["err"] + 1}))

    def _again_later(self, now: float, kind: str) -> None:
        """Модель не ответила: попытка возвращается."""
        self._untry(now, kind)
        self._failed_call(now)

    def _left(self, st: dict, now: float) -> bool:
        t = self._tries(st, now)
        return t["n"] < (TRIES_HARD if self.hard(st) else TRIES_DAY) and t["sore"] < SORE_DAY

    def _untry(self, now: float, kind: str, sore: bool = False) -> None:
        """Сильная модель не звалась или не ответила: попытка дня возвращается."""
        def go(st):
            t = self._tries(st, now)
            st["tries"] = {**t, "n": max(t["n"] - 1, 0), "sore": t["sore"] + sore}
        self._update(go)

    def _markup(self, c: Cand, now: float) -> dict | None:
        """Кнопки под сообщением первой: «Другой вопрос», «пригодилось ли», «Не так», а тому, кто молчит, — «Пока не
        пишите»: других способов остановить сообщения, кроме блокировки бота, у него нет."""
        rows = []
        if c.kind == "story":
            rows.append([(texts.STORY_BUTTON, f"{STORY_PREFIX}:x")])
        if c.data.get("back") is not None:
            i = c.data["back"]["id"]
            rows += [[(self.t.TIP_YES, f"{TIP_PREFIX}:yes:{i}"), (self.t.TIP_NO, f"{TIP_PREFIX}:no:{i}")],
                     [(self.t.TIP_SKIP, f"{TIP_PREFIX}:skip:{i}")]]
        last = [(self.t.NOT_SO, f"{NOT_SO_PREFIX}:{c.ref if c.kind == 'insight' else 'w'}")] \
            if c.kind in ("week1", "insight") else []
        if self.silence(self.state(), now) >= SILENT_FROM:
            last.append((self.t.STOP, f"{PACE_PREFIX}:stop"))
        rows += [last] if last else []
        return buttons(*rows) if rows else None

    async def _send(self, c: Cand, html: str) -> bool:
        now = self.clock()
        c.data["q"] = c.kind in FIXED or c.kind == "stock" or value.asks(html)  # приглашение рассказать — тоже вопрос, пусть и без знака
        if c.kind in BACK_KINDS and not c.data["q"] and not c.data.get("news") and (back := self._tip(now, self.state())) is not None:
            c.data["back"], c.data["q"] = back, True
            html += "\n\n" + fmt.esc(self.t.TIP_CHECK.format(what=back["text"]))
        html = fmt.without_colons(html)
        if memory.changed(self.db):  # LOG-85: пока писали, человек что-то стёр: этот текст мог опираться на стёртое
            log.info("proactive %s: not sent, memory changed", c.kind)
            return False
        markup = self._markup(c, now)
        self._mark(c, now, sent=True)  # до отправки: сбой Telegram не даст серии
        markup = memory.source_markup(self.db, html, c.data.get("finding"), markup,  # находка недели: «📖 Запись …» (п. 7)
                                      datetime.fromtimestamp(now, self.cfg.tz).date().isoformat())
        try:
            ids = await fmt.send_html(self.tg, self.cfg.owner_id, fmt.html_caption(html, self.t.CAPTION_PROACTIVE),
                                      reply_markup=markup)
        except Exception as e:
            log.warning("proactive %s: send: %s", c.kind, error_note(e))
            if isinstance(e, (TelegramBlocked, TelegramDeactivated)):
                self._update(lambda st: st.update(blocked_at=now))
            if c.data.get("return"):
                # LOG-23 п. 6б: нить возврата снимается только отправкой. Сбой Telegram — `asked` назад в NULL.
                row = self.db.one("SELECT meta FROM card WHERE id=?", c.ref)
                if row is not None:
                    m = card.parse_meta(row["meta"])
                    m.pop("asked", None)
                    self.db.x("UPDATE card SET meta=? WHERE id=?", json.dumps(m, ensure_ascii=False), c.ref)
                self._wait_return(c, now)
            return True
        if ids:
            self._after_send(c, ids, html, now)
            self._metric("first_sent", step=c.kind, via=(c.data.get("plan") or {}).get("way") or "none",
                         outcome="ask" if c.data["q"] else "say")
            log.info("proactive: path %s, grounded %s, ready question %s", c.data.get("path", f"draft:{c.kind}"), "no" if c.kind in UNGROUNDED and c.data.get("item", {}).get("kind") != "body" else "yes",
                     c.data.get("item", {}).get("id", "-"))  # LOG-93: вид пути, без текста и без человека
            helps.offer(self.db, c.data.get("tip"), max(self._source_ids(c, earlier=False), default=None), self._day(now), now,
                        self._source_ids(c), back=self.can_return())
            if "paid" in c.data:  # LOG-51: сообщение первым от модели — ответ vetka; запасной текст не тратит
                self._charge(c.data["paid"])
        return True

    def loop_spec(self) -> LoopSpec:
        """Планировщик (LOG-26: исполняет `loops.Dispatcher`): через `FIRST_DELAY`, затем раз в `CHECK_EVERY`."""
        return LoopSpec("proactive", self.tick, CHECK_EVERY, first_delay=FIRST_DELAY, label="proactive tick")

    async def run(self, stop: asyncio.Event) -> None:
        await run_loop(self.loop_spec(), stop)

    # --- dry-run ------------------------------------------------------------------------------------------------
    async def preview(self, model: bool = True) -> list[str]:
        """Что планировщик сделал бы сейчас: лимиты, кандидаты, допуск и (с `model`) тексты. Ничего не пишет."""
        now = self.clock()
        st = self.state()
        if st["slot"] is None:  # планировщик ещё не запускался: слот считается так же, но не сохраняется
            st["slot"] = self._slot(now)
        week, day = self.counts(st, now)
        out = [f"сейчас {self._local(now):%Y-%m-%d %H:%M}; молчит: {self.quiet_reason(now, st) or self._moment(None, now, st) or 'нет'}; окна "
               f"{', '.join(f'{a}–{b}' for a, b in self.windows(now, st))}; "
               f"за 7 суток {week}{'/' + str(PACE_WEEK[st['pace']]) if st['pace'] in PACE_WEEK else ''}, сегодня {day}/{DAY_MAX}; "
               f"потрачено ${self.budget.spent():.2f} из ${self.budget.cap:.0f}"]
        cands = self.candidates(now, st)
        ok = {id(c) for c in self.allowed(cands, st, now)}
        if not cands:
            out.append("поводов нет")
        for c in cands:
            src = f", источник {c.data['source']}" if c.kind == "story" else ""
            out.append(f"--- {c.kind}{' (важное)' if c.over else ''}{src}: "
                       f"{'допущен' if id(c) in ok else 'не допущен (лимит, откат или порог)'}")
            if model:
                html, how = await self.compose(c, now)
                plan = c.data.get("plan")
                if plan:
                    out.append(f"  план: нужда — {plan['need']}, ход — {plan['move']}, больная тема — "
                               f"{'да' if plan['sore'] else 'нет'}{'' if plan['model'] else ' (по умолчанию)'}")
                out.append(f"  [{how}] " + (plain_text(html) if html else "—"))
        return out


# --- запуск dry-run --------------------------------------------------------------------------------------

async def _dry_run(cfg, model: bool) -> int:
    import aiohttp

    from . import claude_api, openai_api
    from .advisor import OPENAI_MODELS, Advisor
    from .budget import Budget
    from .db import Db
    from .search import Search
    from .usage import Recorder
    from .voice_eval import NoTelegram

    db = Db(cfg.db_path)  # LOG-40: `cfg` — ящик человека (`box.cli_config`), не корневой `data_dir/log.db`
    budget = Budget(db, cfg.tz)
    budget.usage = Recorder(db, cfg.tz, prefix="eval:")  # LOG-26: прогон не смешивается с расходом бота
    use_claude = bool(cfg.anthropic_key)  # как в voice_eval
    claude = claude_api.client(cfg.anthropic_key, cfg.anthropic_api) if use_claude else None
    before = budget.spent()
    try:
        async with aiohttp.ClientSession() as session:
            async def ask(m, instructions, text, max_output, effort, timeout=openai_api.MODEL_TIMEOUT,
                          output_format=None, common=""):
                if claude is not None:
                    return await claude_api.respond(claude, m, instructions, text, max_output, effort, timeout,
                                                    output_format=output_format, common=common)
                return await openai_api.respond(session, cfg.openai_key, m, instructions, text, max_output, effort,
                                                cfg.openai_api, timeout=timeout, output_format=output_format)

            tg = NoTelegram()
            adv = Advisor(cfg, db, tg, Search(db), budget, ask,
                          models=claude_api.MODELS if use_claude else OPENAI_MODELS)
            p = Proactive(cfg, db, tg, adv, budget, dry=True)
            print(f"Поставщик: {'claude' if use_claude else 'openai'}")
            for line in await p.preview(model):
                print(line)
    finally:
        print(f"Потрачено на прогон: ${budget.spent() - before:.3f}")
        db.close()
    return 0


def main(argv: list[str] | None = None) -> None:
    from .config import load_config

    ap = argparse.ArgumentParser(prog="python -m logbot.proactive", description="Сообщения первым (LOG-22).")
    ap.add_argument("--dry-run", action="store_true", help="показать поводы и тексты без Telegram и без записи state")
    ap.add_argument("--no-model", action="store_true", help="без вызова модели: только поводы и лимиты")
    ap.add_argument("--uid", help="чей ящик: Telegram id, слово заявки или @ник (LOG-40)")
    args = ap.parse_args(argv)
    if not args.dry_run or not args.uid:
        ap.print_help()
        return
    cfg = load_config()
    if not cfg.openai_key:
        raise SystemExit("Нет OPENAI_API_KEY: советчик выключен, планировщик не запускается.")
    from .box import cli_config

    raise SystemExit(asyncio.run(_dry_run(cli_config(cfg, args.uid), not args.no_model)))


if __name__ == "__main__":
    main()
