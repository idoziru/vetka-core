"""Объяснение человеку его самого (LOG-91, SPEC п. 91): когда его дать и когда нельзя.

Здесь только признаки, запреты и состояние; режим ответа ставит код, а не модель. Решение одно на запись и на Reply (`plan`), его зовут
`echo.Echo.tick` и `jobs.Jobs.talk`. Итог — `value.Frame.explain`: "" — обычный ответ, "give" — объяснение прямо в этом ответе;
`value.Frame.no_explain` — вид запрета (`BANS`), который действует сейчас. Регулярки, подсказки автору и готовые строки — в закрытом
`behavior/explain.json`. Разрешения объяснить vetka не спрашивает: предложение рассказать — нарушение в любом ответе (`proposes`).

Порядок: запрет → прямая просьба → «да» на готовую строку → обещанное или идущий короткий разговор → разговор об объяснении →
это уже объясняли → признак или черта → ничего. LOG-92: запрет судит каждую запись отдельно, прежние записи его не продлевают; прямая
просьба сильнее запретов `YIELD`; в самую тяжёлую минуту вместо объяснения одна бережная фраза (`Plan.ease`).

`state.explain` — только номера и время, слов человека здесь нет:
- `retry`: готовая строка вместо объяснения, которая ждёт ответа `CONSENT_FOR`; новая заменяет прежнюю;
- `given`: удачные объяснения за `EXPLAINED_FOR` — о том же без просьбы не объясняем. `ids` — сообщения самого объяснения, `next` — ответы
  vetka в разговоре после него: по ним узнаём, что разговор о нём ещё идёт (`follows`);
- `loss`: записи, которые лёгкий слой отметил свежей потерей, и их время (`mark_loss`): слов кода для неё не хватает;
- `old`: записи, которые лёгкий слой отметил давней потерей (`mark_old`): свежей их больше не считаем;
- `links`: догадки о связи с давней потерей (LOG-94): `who` — номер родного (`value._KIN`), `ids` — сообщения, `tip` — совет, отложенный на
  следующее сообщение, уже дан;
- `told`: когда черту говорили вслух; `invites`: когда и после каких записей звали рассказать дальше. Неподхваченное приглашение
  хранится без срока: о том же второй раз не зовём (решение владельца), уходит только с записью и по /forget.

LOG-94: догадку о прошлом горе разрешает `link`, когда выполнены все его условия; иначе автору и проверке сказано о нём молчать
(`no_loss`), а текст сверяет `link_bad`. Решение по каждой записи — одна строка журнала с кодом, без слов человека (`note_plan`).
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from . import behavior, card, fmt, helplines, value, warm

_B = behavior.data("explain.json")
_RE = {k: re.compile(v, re.I) for k, v in _B.items() if isinstance(v, str) and k not in ("_comment", "sample")}
HINTS: dict[str, str] = _B["hints"]
SAMPLE: str = _B["sample"]
_COMMON = frozenset(_B["common"])
_WORN = {k: re.compile(v, re.I) for k, v in _B["worn"].items()}

log = logging.getLogger(__name__)

KEY = "explain"
SIGNS = ("none", "pattern", "wonder", "joy_wonder", "self", "asks")  # поле `about_self` лёгкого слоя
BANS = ("none", "crisis", "loss", "heavy", "ill", "household", "closed", "listen")  # поле `no_explain`
_ORDER = ("crisis", "loss", "ill", "heavy", "listen", "closed", "household")  # старший запрет называется первым
HARD = ("crisis", "loss", "ill", "heavy")
YIELD = ("ill", "heavy")  # прямой просьбе эти запреты уступают (LOG-92), кроме рамки `still`: рядом кризис или потеря

LOSS_AGES = ("none", "fresh", "old")  # поле `loss_age`: давность потери, о которой сказано в записи

LINK_DAYS = 60  # столько дней от записи о потере связь с ней не называем (решение владельца, LOG-94)
LINK_EVERY = 30 * 86400
TIP_FOR = 3 * 86400  # столько отложенный совет ждёт первого ответа не о потере
ONLY_KIN = frozenset(range(4))  # мать, отец, муж, жена: второй такой потери обычно не бывает, а дедушек двое
LINK_SCAN, LINK_CHARS = 3000, 400
WORN_EVERY = 7 * 86400  # одну формулу одному человеку — не чаще
CONSENT_FOR = 86400
TALK_FOR = 12 * 3600
EXPLAINED_FOR = 30 * 86400
TRAIT_EVERY = 7 * 86400
INVITE_EVERY, INVITE_IGNORED = 2 * 86400, 7 * 86400
YES_CHARS = 60
SOURCE_CHARS = 1500
SAME_SHARE = 0.3  # такая доля общих слов — о том же: в длинных рассказах пара общих слов есть всегда
RECORDS_FOUND, RECORDS_LAST, RECORDS_DAYS = 3, 5, 30  # его прежние записи автору: по словам и просто последние
RECORDS_LEAST, RECORDS_CHARS = 40, 400

# Чужие для этого ответа подсказки: у объяснения свой состав и своя длина
_DROP = frozenset(("move", "need_ask", "guess", "deeper", "deeper_ok", "back_off", "pattern", "tired", "goal", "finding", "like_help", "invite",
                   "step", "stop", "stop_quiet", "unknown", "ask_last", "ask_enough", "confession", "dunno_why", "size", "f21_short", "f21_night",
                   "f21_good", "tip", "tip_heavy", "tip_joy", "tip_mark", "back"))
_DROP_EASE = _DROP - {"size"} | {"recall_ok"}
_DROP_TIP = frozenset(("size", "move", "need_ask", "guess", "tip", "tip_heavy", "tip_joy", "tired", "pattern", "deeper", "deeper_ok", "f21_short"))
_OTHER_TASK = ("owed", "session_step", "session_choice", "specialist", "close")  # у этих подсказок свой вопрос или шаг, он важнее
_KEEP_OWED = frozenset(("ask_enough",))


@dataclass(frozen=True)
class Plan:
    """Что делаем с объяснением в этом ответе."""
    mode: str = ""  # "" | "give"
    ban: str = ""  # действующий запрет
    trait: int = 0  # черта, о которой говорим
    trait_text: str = ""
    entries: tuple[int, ...] = ()  # записи, о которых речь
    source: str = ""  # их слова — автору и проверке, в состояние не идут
    wanted: bool = False  # человек сам попросил: словами или «да» на готовую строку
    retry: bool = False  # «да» на готовую строку: объясняем прежнюю запись
    follows: int = 0  # номер объяснения, разговор о котором ещё идёт
    asked: bool = False  # в словах есть признак или просьба: при запрете автору нужна подсказка
    invite: bool = False
    glad: bool = False  # радость: перед объяснением нужна живая фраза
    tender: bool = False  # объяснить просят в тяжёлую минуту: бережно, без шага и вопроса
    ease: bool = False  # самая тяжёлая минута: одна фраза «так бывает» вместо объяснения
    kin_ill: bool = False  # рядом названо нездоровье родного: о нём самом молчим
    deal: bool = False  # речь о работе или деньгах: объясняем чувство, а не дело
    trouble: bool = False  # сам назвал свою постоянную трудность трудной или грустной: живая фраза впереди, в конце — что выручает (LOG-94)
    link: str = ""  # его слова о давней потере, связь с которой можно назвать догадкой
    link_who: int = -1  # о ком они: номер родного
    link_why: str = ""  # код: "yes" или почему связи нет
    tip: str = ""  # трудность, о которой обещанный совет приходит этим ответом
    tip_of: int = 0  # номер сообщения с догадкой, к которой этот совет
    hush: bool = False  # догадку о потере он не подхватил: молчим о ней
    code: str = ""  # решение одним словом — в журнал


# --- слова ---------------------------------------------------------------------------------------

def found(key: str, text) -> bool:
    raw = str(text or "")
    return bool(_RE[key].search(raw) or _RE[key].search(raw.replace("ё", "е").replace("Ё", "Е")))


def _bare(text: str) -> str:
    return value._QUOTED.sub(" ", value.plain(text))


def yes(text: str) -> bool:
    """Вся реплика — согласие; с новым рассказом внутри — уже нет."""
    said = (text or "").strip()
    return 0 < len(said) <= YES_CHARS and found("yes", said) and not no(said)


def no(text: str) -> bool:
    """Вся реплика — отказ. Рассказ, который начинается с отрицания («нет сил…»), — рассказ: без слов отказа и вежливого хвоста ничего
    не должно остаться."""
    said = _bare((text or "").strip()).replace("ё", "е").replace("Ё", "Е")
    if not 0 < len(said) <= YES_CHARS or not (found("no", said) or value.closes(said)):
        return False
    return bool(_RE["no_tail"].search(value.without_closing(_RE["no"].sub(" ", value.without_closing(said)))))


def offers(text: str) -> bool:
    """В сообщении есть предложение объяснить."""
    return found("offer", _bare(text))


def _about_him(s: str) -> bool:
    """Предложение рассказать — о самом человеке (`offer_self`), а не помощь с делом: `offer` шире, запретам так и нужно."""
    s = s.replace("ё", "е").replace("Ё", "Е")
    return any(m.start() <= q.start() < m.end() for m in _RE["offer"].finditer(s) for q in _RE["offer_self"].finditer(s))


def proposes(text: str) -> bool:
    """vetka предлагает объяснить человека или спрашивает на это разрешения. Догадка, которая начинается теми же словами (`supposes`), и
    обещание помочь с делом — не такое предложение."""
    return any(_about_him(s if "?" in s else _RE["supposes"].sub(" ", s)) for s in value._split(_bare(text)))


def without_offer(html: str) -> str:
    """Текст без предложений объяснить и без короткого вопроса следом (`offer_tail`)."""
    after = False

    def bad(s: str) -> bool:
        nonlocal after
        after = proposes(s) or after and found("offer_tail", value.plain(s))
        return after

    return value.without(html, bad)


def blind(text: str) -> bool:
    """Сказано, что источник привычки неизвестен (`blind`): такое человеку не пишем."""
    return found("blind", _bare(text))


def _only_guess(s: str) -> bool:
    """Предложение целиком о том, что это лишь догадка (`blind_only`), без самой догадки."""
    return found("blind_only", _bare(s)) and not blind(s)


def _capital(s: str) -> str:
    return s[:1].upper() + s[1:]


def _seen(s: str, force: bool) -> str:
    """Предложение без оборота `blind`: "" — уходит целиком, полезное продолжение после «но» остаётся. Иначе как было, а с `force` — ""."""
    if not blind(s):
        return s
    if len(re.findall(r"<\w", s)) != len(re.findall(r"</", s)):  # разметка рвётся
        return s
    if found("blind_only", _bare(s)):
        return ""
    if "<" not in s:
        bare = value._QUOTED.sub(lambda m: "\0" * len(m.group(0)), s)
        for m in _RE["but"].finditer(bare):
            rest = s[m.end():]
            if found("blind_only", bare[:m.start()] + ".") and rest.strip() and not blind(rest) and not _only_guess(rest):
                return _capital(rest)
    return "" if force else s


def _line_seen(line: str, force: bool) -> str:
    kept: list[str] = []
    gone = False
    for s in (s for part in value._AFTER_TAG.sub(r"\1\n", line).split("\n") for s in value._split(part)):
        new = _seen(s, force)
        if not new:
            if kept and _only_guess(kept[-1]):
                kept.pop()
            gone = True
            continue
        if gone:
            if _only_guess(new):
                continue
            m = _RE["but"].match(new)
            new = _capital(new[m.end():]) if m else new
        gone = False
        kept.append(new)
    return " ".join(kept)


def unblind(html: str, force: bool = False) -> str:
    """Текст без оборота `blind` и без пустого `blind_only` рядом. Спорное предложение (вопрос, полезное начало)
    остаётся, и вариант идёт на переписывание (`value`, причина `explain_blind`); `force` убирает и его. Остаток слишком мал — как было."""
    if not blind(html):
        return html
    out = [b if value._BLOCKQUOTE.fullmatch(b) else "\n".join(_line_seen(line, force) for line in b.split("\n")) for b in value._BLOCKQUOTE.split(html)]
    cut = re.sub(r"\n{3,}", "\n\n", "".join(out)).strip()
    return cut if len(value.plain(cut)) >= value.TRIM_MIN else html


def label_bad(text: str, words: str = "", strict: bool = False) -> bool:
    """Диагноз, расстройство, ярлык или физиология как причина. Слово, которое человек написал сам, не в счёт; `strict` — в счёт и оно."""
    bare = value.plain(text)
    his = {w[:5] for w in re.findall(r"\w+", (words or "").lower().replace("ё", "е"))}
    for key in ("label", "physio", *(("label_mode",) if strict else ())):
        for m in _RE[key].finditer(bare):
            said = [w[:5] for w in re.findall(r"\w{3,}", m.group(0).lower().replace("ё", "е"))]
            if strict or not said or not any(w in his for w in said):
                return True
    return False


def general(text: str) -> bool:
    """Обороты самого объяснения: общая картина, название явления, откуда это в человеке."""
    return found("general", _bare(text))


def explains(text: str) -> bool:
    """Явные обороты объяснения: общая картина, название явления, откуда это в человеке — или предложение объяснить."""
    return general(text) or offers(text)


def said_part(text: str) -> tuple[str, ...]:
    """Предложения с такими оборотами — их и вырезать."""
    return tuple(s for s in value._split(value.plain(text)) if explains(s))


def hedged(text: str) -> bool:
    """Есть оговорка: догадка названа догадкой."""
    return found("hedge", _bare(text)) or value.doubts(text)


def say(group: str, key: str, persona) -> str:
    return _B[group][key]["vy" if getattr(persona, "guest", False) else "ty"]


def hint(key: str, persona, **kw) -> tuple[str, str]:
    text = persona.fill(HINTS[key])
    for name, val in {"invite": say("says", "invite", persona), "sample": SAMPLE, **kw}.items():
        text = text.replace("{" + name + "}", val)
    return f"explain_{key}", text


# --- состояние -----------------------------------------------------------------------------------

_LISTS = ("given", "invites", "loss", "old", "links")


def _state(db) -> dict:
    raw = db.get(KEY)
    raw = raw if isinstance(raw, dict) else {}
    out = {k: [x for x in raw.get(k) or [] if isinstance(x, dict)] if isinstance(raw.get(k), list) else [] for k in _LISTS}
    out["retry"] = raw.get("retry") if isinstance(raw.get("retry"), dict) else None
    out["told"] = raw.get("told") if isinstance(raw.get("told"), (int, float)) else None
    return out


def _save(db, st: dict) -> None:
    db.set(KEY, st)


def forget_entries(db, ids: set[int]) -> None:
    """Запись стёрта — о ней не помним ни объяснения, ни готовой строки, ни приглашения."""
    st = _state(db)
    if db.get(KEY) is None:
        return
    if st["retry"] and ids & set(st["retry"].get("entries") or []):
        st["retry"] = None
    for key in _LISTS:
        st[key] = [x for x in st[key] if not ids & set(x.get("entries") or [])]
    _save(db, st)


def _mark(db, key: str, ids, keep: int) -> None:
    rows = [r for r in (db.entry(i) for i in ids) if r is not None]
    if rows:
        st = _state(db)
        st[key] = [*(x for x in st[key] if x.get("entries") != sorted(ids)), {"entries": sorted(ids), "at": max(r["created"] for r in rows)}][-keep:]
        _save(db, st)


def mark_loss(db, ids) -> None:
    """Лёгкий слой увидел в записях свежую потерю: запрет на неё держится `loss_days` дней и тогда, когда слова знакомы только ему."""
    _mark(db, "loss", ids, 20)


def mark_old(db, ids) -> None:
    """Лёгкий слой увидел, что потеря давняя: двухнедельный запрет такая запись не включает (LOG-94)."""
    _mark(db, "old", ids, 100)


def lost(db, now: float, since: float) -> bool:
    """Была ли запись с такой отметкой не раньше `since`."""
    return any(since <= (x.get("at") or 0) <= now for x in _state(db)["loss"])


def _last_said(db, now: float):
    return db.one("SELECT message_id, at, text FROM bot_msgs WHERE text != '' AND kind != 'stub' AND at <= ? ORDER BY at DESC, message_id DESC LIMIT 1", now)


def _open(db, now: float, talk_to=None) -> dict | None:
    """Готовая строка вместо объяснения, на которую отвечает человек: последнее сообщение vetka или то, на которое он ответил Reply."""
    retry = _state(db)["retry"]
    if retry is None or not 0 <= now - (retry.get("at") or 0) < CONSENT_FOR:
        return None
    if talk_to is None:
        last = _last_said(db, now)
        talk_to = last["message_id"] if last is not None else None
    return retry if talk_to in (retry.get("ids") or []) else None


def answer(db, text: str, now: float, talk_to=None) -> str:
    """Что реплика значит для готовой строки «не получилось»: "yes" — попробовать ещё раз, "no" или "" (не о ней)."""
    if _open(db, now, talk_to) is None:
        return ""
    return "yes" if yes(text) else "no" if no(text) else ""


def drop_retry(db) -> None:
    """Не надо — второй раз не пробуем."""
    st = _state(db)
    if st["retry"]:
        st["retry"] = None
        _save(db, st)


def heard(db, text: str, now: float, talk_to=None) -> None:
    """Отметить, что человек подхватил приглашение рассказать: ответил на него по существу."""
    st = _state(db)
    last = st["invites"][-1] if st["invites"] else None
    if last is None or last.get("yes") or now - (last.get("at") or 0) > CONSENT_FOR:
        return
    if talk_to is None:
        said = _last_said(db, now)
        talk_to = said["message_id"] if said is not None else None
    if talk_to in (last.get("ids") or []) and not no(text) and not value.bare_ack(text) and not value.unknown(text) and len((text or "").split()) > 2:
        last["yes"] = True
        _save(db, st)


def _texts(db, ids) -> str:
    rows = [db.entry(i) for i in ids if isinstance(i, int)]
    return "\n".join((r["text"] or "").strip() for r in rows if r is not None)


def _same(db, words: str, trait: int, was: dict) -> bool:
    """О том же ли это: та же черта или общие значимые слова с прошлой записью."""
    if trait and trait == was.get("trait"):
        return True
    a, b = value.stems(words) - _COMMON, value.stems(_texts(db, was.get("entries") or [])) - _COMMON
    n = min(len(a), len(b))
    return len(a & b) >= (1 if n <= 3 else max(2, math.ceil(n * SAME_SHARE)))


def _given(db, now: float) -> list[dict]:
    return [x for x in _state(db)["given"] if 0 <= now - (x.get("at") or 0) < EXPLAINED_FOR]


def explained(db, words: str, trait: int, now: float) -> bool:
    """Это уже объясняли: без просьбы — не чаще раза в месяц."""
    return any(_same(db, words, trait, x) for x in _given(db, now))


def follows(db, entries, now: float, talk_to=None) -> int:
    """Номер объяснения, разговор о котором ещё идёт, или 0. Судим по месту реплики, а не по словам: в ответ на «что ближе» человек
    пишет что угодно. Reply на объяснение или на ответ vetka в разговоре о нём — весь месяц. Запись без Reply — если последнее сообщение
    vetka до неё было объяснением с вопросом (`TALK_FOR`: вечером спросили, утром ответил), объяснением без вопроса или таким ответом
    (час, как у любой нити)."""
    given = _given(db, now)
    if not given:
        return 0
    gap, room = 0.0, TALK_FOR
    if talk_to is None:
        rows = [r for r in (db.entry(i) for i in entries if isinstance(i, int)) if r is not None]
        at = min((r["created"] for r in rows), default=now)  # пока пачка ждала, vetka могла написать другое
        last = _last_said(db, at)
        if last is None:
            return 0
        talk_to, gap = last["message_id"], at - last["at"]
        room = TALK_FOR if value.asks(last["text"]) else warm.THREAD_SECONDS
    for x in reversed(given):
        ids, after = x.get("ids") or [], x.get("next") or []
        if ids and (talk_to in ids and gap < room or talk_to in after and gap < warm.THREAD_SECONDS):
            return ids[0]
    return 0


def trait_ok(db, now: float) -> bool:
    """Черту вслух — не чаще раза в неделю."""
    told = _state(db)["told"]
    return told is None or now - told >= TRAIT_EVERY


def invite_ok(db, words: str, now: float) -> bool:
    """Можно ли позвать рассказать дальше: раз в два дня; не подхватил — неделю нет, а о том же — совсем."""
    got = _state(db)["invites"]
    if not got:
        return True
    if now - (got[-1].get("at") or 0) < (INVITE_EVERY if got[-1].get("yes") else INVITE_IGNORED):
        return False
    return not any(not x.get("yes") and _same(db, words, 0, x) for x in got)


# --- давняя потеря (LOG-94) ----------------------------------------------------------------------

def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?…])\s+|\n+", text or "") if s.strip()]


def _lost_kin(text: str, sure: bool = False) -> frozenset[int]:
    """Кто назван в предложениях о потере. `sure` — смерть уже случилась: «умирает» не в счёт."""
    return frozenset(k for s in _sentences(text) if value.loss(_RE["dying"].sub(" ", s) if sure else s) for k in value.kin(s))


def _rows(db) -> list:
    return db.q("SELECT id, day, created, text FROM entries WHERE source IN ('tg', 'wp', 'import') AND trim(text) != '' "
                "ORDER BY created DESC, id DESC LIMIT ?", LINK_SCAN)


def _day(row) -> date | None:
    try:
        return date.fromisoformat(row["day"])
    except (TypeError, ValueError):
        return None


def _said_old(text: str, who: int) -> bool:
    """Он сам сказал о давности этой потери: в том же предложении или в соседнем («прошёл год»), где других родных нет."""
    parts = _sentences(text)
    return any(value.loss(_RE["dying"].sub(" ", s)) and who in value.kin(s) and (
        found("long_loss", s) or any(found("elapsed", x) and not found("elapsed_else", x) and value.kin(x) <= {who} for x in parts[max(0, i - 1):i + 2]))
        for i, s in enumerate(parts))


def _is_old(row, who: int, today: date, marked: set[int]) -> bool:
    """Потеря давняя: со дня записи о ней прошло `LINK_DAYS` или он сам назвал её давней."""
    day = _day(row)
    return day is not None and (today - day).days >= LINK_DAYS or _said_old(row["text"], who) or row["id"] in marked


def _marked_old(db) -> set[int]:
    return {i for x in _state(db)["old"] for i in x.get("entries") or []}


def fresh(db, text: str, now: float, tz, info: dict | None = None, entry: int = 0, rows=None) -> bool:
    """Свежая потеря: слова о ней без давности (`value.fresh_loss`), и ни лёгкий слой, ни прежние записи не говорят, что она давняя.
    «Вчера не стало» — всегда свежая. По прежним записям узнаём только потерю, которая бывает одна (`ONLY_KIN`), и ту, о которой с ним уже
    говорили. `rows` — уже прочитанные записи."""
    if not value.fresh_loss(text):
        return False
    if found("just_now", text):
        return True
    marked = _marked_old(db)
    if (info or {}).get("loss_age") == "old" or entry in marked:
        return False
    who = _lost_kin(text)
    if not who:
        return True
    if all(_said_old(text, k) for k in who):
        return False
    today = datetime.fromtimestamp(now, tz).date()
    one = who & (ONLY_KIN | {x.get("who") for x in _state(db)["links"]})
    known = {k for r in ((_rows(db) if rows is None else rows) if one == who else ()) if r["id"] != entry and value.loss(r["text"])
             for k in _lost_kin(r["text"], sure=True) & who
             if _is_old(r, k, today, marked)}
    return known != who


def _own_words(text: str, who: int) -> str:
    """Предложения, где он сам говорит, что эта потеря с ним до сих пор: о ней и с соседним. Чужое горе («папа не пережил…», имена) — ""."""
    parts = _sentences(text)
    for i, s in enumerate(parts):
        if not value.loss(s) or value.kin(s) != {who}:
            continue
        near = [x for x in parts[max(0, i - 1):i + 2] if not value.kin(x) - {who}]
        if any(found("still_hurts", x) for x in near) and not any(found("other_grief", x) or value.names(x) for x in near):
            return " ".join(near)
    return ""


def _shuts(text: str, who: int) -> bool:
    """Он сам закрыл или убрал эту тему: слова об этом стоят рядом с тем, кого не стало."""
    parts = _sentences(text)
    return who in value.kin(value.put_away(text)) or any(
        value.closes(s) and who in value.kin(" ".join(parts[max(0, i - 1):i + 2])) for i, s in enumerate(parts))


def _link(db, words: str, now: float, tz) -> tuple[str, int, str]:
    """Его слова о давней потере, связь с которой сейчас можно назвать → (слова, о ком, "yes") или ("", -1, код отказа)."""
    from . import memory

    today, marked = datetime.fromtimestamp(now, tz).date(), _marked_old(db)
    rows = _rows(db)
    deaths = [r for r in rows if value.loss(r["text"]) and _lost_kin(r["text"], sure=True)]
    if not deaths:
        return "", -1, "no_loss"
    if not found("parting", words):
        return "", -1, "topic"
    edge = today - timedelta(days=LINK_DAYS)
    recent = [r for r in rows if value.loss(r["text"]) and (d := _day(r)) and d > edge]
    if lost(db, now, now - LINK_DAYS * 86400) or any(fresh(db, r["text"], now, tz, entry=r["id"], rows=deaths) for r in recent):
        return "", -1, "fresh"
    links, why = _state(db)["links"], "own"
    for r in deaths:  # новые сверху
        for who in _lost_kin(r["text"], sure=True):
            text = _own_words(r["text"], who)
            if not text or memory.crisis_hint(r["text"]) or value.own_death(r["text"]) or _shuts(r["text"], who):
                continue
            about = [x for x in deaths if who in _lost_kin(x["text"], sure=True)]
            if not any(_is_old(x, who, today, marked) for x in about):
                why = "days"
                continue
            named = max((x.get("at") or 0 for x in links if x.get("who") == who), default=0)
            shut = max([named, *(x["created"] for x in rows if _shuts(x["text"], who))])
            if shut and max(x["created"] for x in about if not _shuts(x["text"], who)) <= shut or named and now - named < LINK_EVERY:
                why = "closed"
                continue
            return memory._clip(text, LINK_CHARS), who, "yes"
    return "", -1, why


def link(db, p: Plan, words: str, frame: value.Frame, now: float, tz) -> Plan:
    """Можно ли в этом объяснении назвать связь с давней потерей (решения владельца, LOG-94): день спокойный, запись о нём самом и о
    расставании, он сам говорил, что потеря с ним до сих пор, ей не меньше `LINK_DAYS` дней, связь ещё не называли и тему он не закрывал."""
    from . import memory

    if p.tender or frame.heavy or frame.still or p.kin_ill or memory.heavy_today(db, datetime.fromtimestamp(now, tz).date()):
        return replace(p, link_why="heavy")
    if p.glad or p.deal or value.loss(words):  # в радости не к месту, о деле — тоже; сам заговорил о потере — отвечаем на его слова
        return replace(p, link_why="joy" if p.glad else "deal" if p.deal else "his")
    text, who, why = _link(db, words, now, tz)
    return replace(p, link=text, link_who=who, link_why=why, invite=p.invite and not text)


def without_link(p: Plan) -> Plan:
    return replace(p, link="", link_who=-1, link_why="ask") if p.link else p


def _link_after(db, follows_: int, now: float) -> dict | None:
    """Догадка о связи, разговор о которой ещё идёт или совет к которой ещё не дан (`TIP_FOR`)."""
    return next((x for x in reversed(_state(db)["links"]) if follows_ and follows_ in (x.get("ids") or [])
                 or not x.get("tip") and 0 <= now - (x.get("at") or 0) < TIP_FOR), None)


def says_loss(text: str) -> bool:
    return value.loss(value.plain(text)) or found("loss_said", _bare(text))


def link_bad(text: str, words: str, given: str) -> bool:
    """Объяснение говорит о потере, когда нельзя: связь не разрешена, сказана без «могу ошибаться» или рядом с советом. Он сам пишет о
    потере — это его тема."""
    if not says_loss(text) or says_loss(words):
        return False
    return not given or not value.doubts(text) or value.acts(text)


def stats(text: str, words: str) -> bool:
    """Проценты, исследования, учёные: проверить их нечем. Его собственные слова не в счёт."""
    return found("stats", _bare(text)) and not found("stats", words)


def worn(db, now: float) -> tuple[str, ...]:
    """Какие общие формулы vetka за неделю уже говорила (LOG-94)."""
    said = [value.plain(r["text"]) for r in db.q("SELECT text FROM bot_msgs WHERE at > ? AND text != ''", now - WORN_EVERY)]
    return tuple(k for k, rx in _WORN.items() if any(rx.search(t) for t in said))


def repeats(text: str, keys: tuple[str, ...]) -> bool:
    bare = _bare(text)
    return any(_WORN[k].search(bare) for k in keys)


# --- решение -------------------------------------------------------------------------------------

def sign(words: str, info: dict | None) -> str:
    """Признак (`SIGNS`): по словам или по отметке лёгкого слоя. `self` — человек говорит о своём чувстве, сравнивает себя с другими или
    спрашивает себя «почему» — видит только лёгкий слой. «Не знаю почему» без отметки ведёт к догадке LOG-90."""
    how = (info or {}).get("about_self") or "none"
    if how == "asks" or found("asks", words):
        return "asks"
    if found("pattern", words):
        return "pattern"
    if how in SIGNS[1:]:
        return how
    return "wonder" if found("wonder", words) and not warm.found("dunno_why", words) else ""


def _kin_ill(words: str) -> bool:
    """Болен близкий: болезнь и родной человек в одном предложении."""
    return any(value.sick(s) and value.kin(s) for s in value._split(words or ""))


def _heavy(info: dict, frame: value.Frame) -> bool:
    """Самая тяжёлая минута: тяжела сама запись."""
    return frame.heavy or info.get("no_explain") == "heavy"


def _heavy_talk(db, frame: value.Frame, now: float) -> bool:
    """Часа после тяжёлой записи не прошло: это тот же разговор (LOG-90), если новая не о радости. Дальше запрет не тянется (LOG-92)."""
    return not frame.joy and db.one(
        "SELECT 1 FROM heavy_entries WHERE severity >= 2 AND created > ? AND created <= ?", now - warm.THREAD_SECONDS, now) is not None


def _listen(db, words: str, now: float) -> bool:
    """Просит только послушать: сейчас или в этом же разговоре, за последний час."""
    asks_ = lambda t: found("listen", t) or value.asks_vent(t)  # noqa: E731
    return asks_(words) or any(asks_(r["text"]) for r in db.q(
        "SELECT text FROM entries WHERE source='tg' AND created > ? AND created <= ?", now - warm.THREAD_SECONDS, now))


def banned(db, words: str, info: dict | None, frame: value.Frame, now: float, tz, crisis: bool = False, consent: bool = False,
           wanted: bool = False) -> str:
    """Почему сейчас объяснять нельзя: вид запрета или "". Код или отметка лёгкого слоя — хватает одного. `wanted` — человек просит сам:
    запреты `YIELD` уступают. Болезнь близкого, названную мимоходом, отличает от рассказа о ней лёгкий слой: отметил, что человек говорит
    о себе, — слова запрета не ставят. На согласии слово лёгкого слоя «бытовое» о самом «да» не в счёт: речь о предложенном раньше."""
    from . import memory

    info = info or {}
    field = info.get("no_explain") or "none"
    found_ = {field} if field in BANS[1:] and not (consent and field == "household") else set()
    if crisis:
        found_.add("crisis")
    if (info.get("severity") or 0) >= 1 and fresh(db, words, now, tz, info) or memory._fresh_loss(db, now, tz):
        found_.add("loss")
    if lost(db, now, now - memory.FRAME["loss_days"] * 86400):
        found_.add("loss")
    if _kin_ill(words) and (info.get("about_self") or "none") == "none":
        found_.add("ill")
    if frame.still or _heavy(info, frame):
        found_.add("heavy")
    if value.closes(words) or value.put_away(words):
        found_.add("closed")
    if _listen(db, words, now):
        found_.add("listen")
    if info.get("why") == "household" and not consent:
        found_.add("household")
    if not found_ & {"closed", "household"} and _heavy_talk(db, frame, now):  # быт и закрытая тема через полчаса — уже не тяжёлая минута
        found_.add("heavy")
    if wanted and not frame.still:
        found_ -= {*YIELD, "listen"}
    return next((k for k in _ORDER if k in found_), "")


def of_work(info: dict | None) -> bool:
    """Просьба о деле, а в ней ещё и он сам (отметка лёгкого слоя): чувство объяснить можно, дело — нет (LOG-92)."""
    info = info or {}
    return info.get("outside") == "matter" and (info.get("about_self") or "none") != "none"


def plan(db, words: str, info: dict | None, frame: value.Frame, now: float, tz, *, entries=(), crisis: bool = False, busy: bool = False,
         talk_to=None, said: str = "") -> Plan:
    """Режим этого ответа. `busy` — vetka должна обещанное или идёт короткий разговор: объяснение, о котором не просили, ждёт следующей
    записи. `said` — чем эта реплика стала для готовой строки «не получилось» (`answer`). В разговоре о прежнем объяснении второго нет.
    Прямой просьбе и «да» прежние объяснения не мешают."""
    kind = sign(words, info)
    after = follows(db, entries, now, talk_to)
    wanted = kind == "asks" or said == "yes"
    ban = banned(db, words, info, frame, now, tz, crisis, consent=said == "yes", wanted=wanted) or ("closed" if said == "no" and not crisis else "")
    heavy = _heavy(info or {}, frame) or _heavy_talk(db, frame, now)
    advice = value.asks_help(words) or found("advise", words) or (info or {}).get("need") == "decide"
    nothing = Plan(entries=tuple(entries), follows=after, ban=ban, asked=bool(kind or said),
                   ease=ban in YIELD and heavy and not frame.still and not advice, code=f"ban {ban}" if ban else "")
    if ban:
        return nothing
    outside = (info or {}).get("outside")
    if outside == "whole" or outside == "matter" and not of_work(info):  # само дело не объясняем (LOG-72)
        return replace(nothing, code="outside")
    said_link = _link_after(db, after, now)
    if said_link is not None and kind != "asks" and not says_loss(words):  # догадку о потере он не подхватил
        tip = "" if said_link.get("tip") or busy or info is None else _texts(db, said_link.get("entries") or [])
        nothing = replace(nothing, hush=True, tip=tip[:SOURCE_CHARS], tip_of=next(iter(said_link.get("ids") or []), 0) if tip else 0)
    trait = (info or {}).get("trait") or 0
    ready = trait if trait and trait_ok(db, now) else 0
    trouble = kind == "pattern" and found("hard_said", words)
    how = {"tender": heavy, "kin_ill": (info or {}).get("no_explain") == "ill" or _kin_ill(words), "deal": outside == "matter"}
    if kind == "asks":
        return link(db, replace(_made(db, ready, entries, words, now), wanted=True, follows=after, code="give asks", **how), words, frame, now, tz)
    if said == "yes":
        was = _open(db, now, talk_to) or {}
        ids = was.get("entries") or []
        source = _texts(db, ids)
        return replace(_made(db, was.get("trait") or 0, ids, source, now), wanted=True, retry=True, follows=after, code="give retry", link_why="retry",
                       **{**how, "kin_ill": how["kin_ill"] or _kin_ill(source)})
    why = "no layer" if info is None else "no sign" if not (kind or ready) else "busy" if busy else "talk" if after else \
        "again" if explained(db, words, trait, now) else ""
    if why:
        return replace(nothing, code=why)
    glad = kind == "joy_wonder" or frame.joy
    p = replace(_made(db, ready, entries, words, now), glad=glad, trouble=trouble and not glad, code=f"give {kind or 'trait'}", **how)
    if not kind and not p.trait:  # черты в карточке уже нет, другого признака тоже
        return replace(nothing, code="no sign")
    return link(db, p, words, frame, now, tz) if kind else replace(p, link_why="today")


def note_plan(p: Plan) -> None:
    """Одна строка журнала на запись: только коды. По ней видно, почему объяснение или связь были или не были."""
    if p.code or p.ban:
        log.info("explain: %s%s%s", p.code or f"ban {p.ban}", f", link {p.link_why}" if p.mode and p.link_why else "", ", tip" if p.tip else "")


def records(db, p: Plan, hits: list[dict], now: float) -> str:
    """Его прежние записи, с которыми можно связать объяснение (LOG-92): хватает одной подходящей, подходит ли она, решает автор. `hits` —
    найденные по словам; к ним последние по времени. Болезнь, потерю, ссору, вину, слёзы, кризис и то, что он убрал сам, не поднимаем, как и
    всё из тяжёлых дней (тяжесть помним 30 дней, старше судим только по словам)."""
    from . import memory

    def calm(r) -> bool:
        t = r["text"] or ""
        return len(t.strip()) >= RECORDS_LEAST and not (
            value.grave(t) or value.raw(t) or value.closed(t) or value.put_away(t) or value.closes(t) or value.admits(t) or value.angry(t)
            or value.own_death(t) or memory.crisis_hint(t) or warm.found("evening_cue", t))

    if not p.mode:
        return ""
    hard = {day for day, sev in memory._severity(db).items() if sev >= memory.HEAVY}
    lost_ = {i for key in ("loss", "old") for x in _state(db)[key] for i in x.get("entries") or []}  # потерю видел только лёгкий слой
    out: dict[int, tuple] = {}
    last = db.q("SELECT id, day, text FROM entries WHERE source='tg' AND created > ? AND created <= ? ORDER BY created DESC LIMIT 40",
                now - RECORDS_DAYS * 86400, now)
    for rows, limit in (([{**h, "id": h["entry_id"]} for h in hits], RECORDS_FOUND), (last, RECORDS_LAST)):
        good = [r for r in rows if r["id"] not in out and r["id"] not in p.entries and r["id"] not in lost_ and r["day"] not in hard and calm(r)]
        out.update({r["id"]: (r["day"], memory._clip(r["text"], RECORDS_CHARS)) for r in good[:limit]})
    return "\n".join(f"{day} {text}" for day, text in sorted(out.values()))


def _made(db, trait: int, entries, source: str, now: float) -> Plan:
    row = card.get(db, trait) if trait else None
    text = row["text"] if row is not None and row["kind"] == card.TRAIT and row["state"] == card.LIVE else ""
    return Plan(mode="give", trait=trait if text else 0, trait_text=text, entries=tuple(entries), source=(source or "")[:SOURCE_CHARS],
                asked=True, invite=bool(entries) and invite_ok(db, source, now))


def shape(frame: value.Frame, p: Plan) -> value.Frame:
    """Рамка ответа с режимом: у объяснения самая большая длина, догадки LOG-80 и возврата при нём нет."""
    frame = replace(frame, no_explain=p.ban)
    if not p.mode:
        return replace(frame, size="day") if p.tip and frame.size == "small" else frame
    return replace(frame, explain=p.mode, wanted=p.wanted, trait=p.trait_text, size="big", guess=False, back=False, wide=False)


def hints(old: list[tuple[str, str]], soft: dict, p: Plan, persona, asked: int = 0, owed: bool = False,
          past: str = "") -> tuple[list[tuple[str, str]], dict]:
    """Подсказки автору и правила LOG-90 под режим. Без режима и запрета — как были. `past` — прежние записи (`records`)."""
    soft = dict(soft)
    if p.mode:
        if owed or asked >= value.ASKED_MAX:  # связь кончается вопросом, а он здесь запрещён
            p = without_link(p)
        if p.link:  # одна связь на ответ
            past = ""
        keep = _KEEP_OWED if owed else frozenset()
        drop = _DROP | {"outside", "recall_ok"} if p.deal else _DROP | {"recall_ok"}
        old = [h for h in old if h[0].partition(":")[0] not in drop - keep]
        for k in ("guess_why", "open_step"):
            soft.pop(k, None)
        soft["source"] = p.source
        old.append(hint("give", persona))
        if p.retry and p.source:
            old.append(hint("give_source", persona, text=p.source))
        if not p.tender:
            old.append(hint("give_glad" if p.glad else "give_hard" if p.trouble else "give_first", persona))
            soft["trouble"] = p.trouble and not p.link and not owed
        if past:
            soft["past_records"] = past
            old.append(hint("give_records", persona, text=past))
        if p.trait:
            old.append(hint("give_trait", persona, text=p.trait_text))
        if p.kin_ill:
            old.append(hint("give_kin_ill", persona))
        if p.deal:
            old.append(hint("give_deal", persona))
        if owed:
            old.append(hint("give_owed", persona))
        elif p.tender:  # последней: она сильнее «спроси, что ближе» из прежних записей
            old.append(hint("give_tender", persona))
            if not any(k.partition(":")[0] in _OTHER_TASK for k, _ in old):
                soft.update(ease=True, ask_cap=0)
        elif asked >= value.ASKED_MAX:
            old.append(hint("give_quiet", persona))
        elif p.invite and not p.trouble:
            old.append(hint("invite", persona))
        if p.link:
            soft["link"] = p.link
            old.append(hint("give_link", persona, text=p.link))
        elif p.link_why not in ("", "no_loss", "his"):
            soft["no_loss"] = True
            old.append(hint("no_loss", persona))
        if not any(k == "no_back" for k, _ in old):
            from . import memory

            old.append(("no_back", persona.fill(memory.HINT_NO_BACK)))
        return old, soft
    if p.ban in ("closed", "loss", "crisis") and "guess_why" in soft:  # о закрытом и о потере догадок нет
        soft.pop("guess_why")
        old = [h for h in old if h[0] != "dunno_why"]
    ease = eases(p, old, owed)
    if ease:
        old = [h for h in old if h[0].partition(":")[0] not in _DROP_EASE]
        for k in ("open_step", "guess_why"):
            soft.pop(k, None)
        soft.update(ease=True, ask_cap=0)
    if soft.get("guess_why") and p.ban:
        old = [*old, hint("ban_guess", persona)]
    elif ease:
        old = [*old, hint("ease", persona)]
    elif p.ban and p.asked:
        old = [*old, hint(f"ban_{p.ban}" if p.ban in ("closed", "listen") else "ban", persona)]
    if p.tip and not owed and not any(k.partition(":")[0] in _OTHER_TASK for k, _ in old):
        old = [h for h in old if h[0].partition(":")[0] not in _DROP_TIP]
        soft.pop("open_step", None)
        old += [("size", persona.fill(_size_hint())), hint("link_tip", persona, text=p.tip)]
    elif p.hush:
        old = [*old, hint("link_quiet", persona)]
    return old, soft


def _size_hint() -> str:
    from . import memory

    return memory.HINT_SIZE["day"]


def tip_due(p: Plan, hints_: list[tuple[str, str]]) -> Plan:
    """Совет ушёл в подсказки — отметим после отправки; места ему не нашлось — ждёт следующего сообщения."""
    return p if any(k == "explain_link_tip" for k, _ in hints_) else replace(p, tip="")


def eases(p: Plan, old: list[tuple[str, str]], owed: bool = False) -> bool:
    """Бережная фраза без вопроса и шага уместна: обещанного нет, и другая подсказка не ведёт к специалисту или близким."""
    return p.ease and not owed and not any(k.partition(":")[0] in _OTHER_TASK for k, _ in old)


# --- готовые строки и последняя сверка ----------------------------------------------------------

def line(rules, persona, t) -> str:
    """Что уходит, когда оба варианта нарушают абсолютный запрет (`value.BARRED`), HTML. Ответ не вышел — так и говорим (LOG-90)."""
    f = rules.frame
    words = value._words(rules.entries)
    if f.explain and f.wanted:
        return fmt.esc(say("lines", "give", persona))
    if f.no_explain == "crisis":
        return fmt.esc(helplines.crisis_fallback(persona))
    if f.no_explain in HARD or f.heavy or f.still:
        return fmt.esc(t.HEAVY_QUIET)
    if f.no_explain == "closed" and (value.closes(words) or no(words)) and not value.told(words):
        return fmt.esc(say("lines", "closed", persona))
    # объяснения он не просил: ответа нет, так и говорим
    return fmt.esc(t.ACK_FAILED if rules.saved else say("lines", "answer", persona))


def unanswered(text: str, persona, t) -> bool:
    """Готовая строка «ответить не получилось»: ответа не было, с лимита не списывается."""
    return text in (t.ACK_FAILED, say("lines", "answer", persona))


def crisis_bad(text: str) -> bool:
    """Текст кризиса идёт мимо `value.improve`: ярлык и явное объяснение здесь видит код."""
    return label_bad(text, strict=True) or explains(text)


def _named_link(text: str, who: int) -> bool:
    """В отправленном тексте связь с потерей действительно названа."""
    return says_loss(text) or who in value.kin(value.plain(text))


# --- после отправки -----------------------------------------------------------------------------

def note_sent(db, p: Plan, ids: list[int], text: str, words: str, now: float, failed: bool = False, given: bool = False) -> None:
    """Состояние по тому, что действительно ушло. `failed` — готовая строка вместо ответа: по «да» попробуем ещё раз. `given` — ушло само
    объяснение; ни то ни другое — вместо него ушёл ответ об опасном или постороннем."""
    st = _state(db)
    if not ids or not (p.mode or p.ban or p.follows or p.tip or st["retry"]):
        return
    st["given"] = _given(db, now)
    st["invites"] = [x for x in st["invites"] if not x.get("yes") or now - (x.get("at") or 0) < INVITE_EVERY]  # не подхватил — помним без срока
    made = {"ids": list(ids), "entries": [i for i in p.entries if isinstance(i, int)], "trait": p.trait, "at": now}
    if p.mode and failed:
        st["retry"] = made
    elif p.mode and given or p.ban:
        st["retry"] = None
    elif st["retry"] and found("yes_start", words) and len(words) > YES_CHARS:  # «да, а ещё…» с новым рассказом: повтор снят
        st["retry"] = None
    if p.mode and given:
        st["given"].append({**made, "next": []})
        if p.link and _named_link(text, p.link_who):
            st["links"] = [*st["links"], {"ids": list(ids), "entries": made["entries"], "who": p.link_who, "at": now, "tip": False}]
        if p.trait:
            st["told"] = now
        if p.invite and found("invite", _bare(text)):
            st["invites"].append({"ids": list(ids), "entries": made["entries"], "at": now, "yes": False})
    elif p.follows and not p.mode:  # разговор об объяснении продолжается; месяц от этого не сдвигается
        for x in st["given"]:
            if p.follows in (x.get("ids") or []):
                x["next"] = [*(x.get("next") or []), *ids]
    if p.tip and not failed:  # и тогда, когда разговор об объяснении уже закончился: совет даём один раз
        for x in st["links"]:
            if p.tip_of in (x.get("ids") or []):
                x["tip"] = True
    _save(db, st)
