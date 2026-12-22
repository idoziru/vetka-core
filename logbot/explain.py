"""Объяснение человеку его самого (LOG-91, SPEC п. 91): когда его дать и когда нельзя.

Здесь только признаки, запреты и состояние; режим ответа ставит код, а не модель. Решение одно на запись и на Reply (`plan`), его зовут
`echo.Echo.tick` и `jobs.Jobs.talk`. Итог — `value.Frame.explain`: "" — обычный ответ, "give" — объяснение прямо в этом ответе;
`value.Frame.no_explain` — вид запрета (`BANS`), который действует сейчас. Регулярки, подсказки автору и готовые строки — в закрытом
`behavior/explain.json`. Разрешения объяснить vetka не спрашивает: предложение рассказать — нарушение в любом ответе (`proposes`).

Порядок: запрет → прямая просьба → «да» на готовую строку → обещанное или идущий короткий разговор → разговор об объяснении →
это уже объясняли → признак или черта → ничего.

`state.explain` — только номера и время, слов человека здесь нет:
- `retry`: готовая строка вместо объяснения, которая ждёт ответа `CONSENT_FOR`; новая заменяет прежнюю;
- `given`: удачные объяснения за `EXPLAINED_FOR` — о том же без просьбы не объясняем. `ids` — сообщения самого объяснения, `next` — ответы
  vetka в разговоре после него: по ним узнаём, что разговор о нём ещё идёт (`follows`);
- `told`: когда черту говорили вслух; `invites`: когда и после каких записей звали рассказать дальше. Неподхваченное приглашение
  хранится без срока: о том же второй раз не зовём (решение владельца), уходит только с записью и по /forget.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from . import behavior, card, fmt, helplines, value, warm

_B = behavior.data("explain.json")
_RE = {k: re.compile(v, re.I) for k, v in _B.items() if isinstance(v, str) and k not in ("_comment", "sample")}
HINTS: dict[str, str] = _B["hints"]
SAMPLE: str = _B["sample"]
_COMMON = frozenset(_B["common"])

KEY = "explain"
SIGNS = ("none", "pattern", "wonder", "joy_wonder", "asks")  # поле `about_self` лёгкого слоя
BANS = ("none", "crisis", "loss", "heavy", "ill", "household", "closed")  # поле `no_explain`
_ORDER = ("crisis", "loss", "ill", "heavy", "closed", "household")  # старший запрет называется первым
HARD = ("crisis", "loss", "ill", "heavy")

CONSENT_FOR = 86400
TALK_FOR = 12 * 3600
EXPLAINED_FOR = 30 * 86400
HEAVY_DAYS = 3
TRAIT_EVERY = 7 * 86400
INVITE_EVERY, INVITE_IGNORED = 2 * 86400, 7 * 86400
YES_CHARS = 60
SOURCE_CHARS = 1500

# Чужие для этого ответа подсказки: у объяснения свой состав и своя длина
_DROP = frozenset(("move", "need_ask", "guess", "deeper", "deeper_ok", "back_off", "pattern", "tired", "goal", "finding", "like_help", "invite",
                   "step", "stop", "stop_quiet", "unknown", "ask_last", "ask_enough", "confession", "dunno_why", "size", "f21_short", "f21_night",
                   "f21_good", "tip", "tip_heavy", "tip_joy", "tip_mark", "back"))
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

def _state(db) -> dict:
    raw = db.get(KEY)
    raw = raw if isinstance(raw, dict) else {}
    out = {k: [x for x in raw.get(k) or [] if isinstance(x, dict)] if isinstance(raw.get(k), list) else [] for k in ("given", "invites")}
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
    for key in ("given", "invites"):
        st[key] = [x for x in st[key] if not ids & set(x.get("entries") or [])]
    _save(db, st)


def _last_said(db, now: float):
    return db.one("SELECT message_id, at FROM bot_msgs WHERE text != '' AND kind != 'stub' AND at <= ? ORDER BY at DESC, message_id DESC LIMIT 1", now)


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
    return len(a & b) >= (1 if min(len(a), len(b)) <= 3 else 2)


def _given(db, now: float) -> list[dict]:
    return [x for x in _state(db)["given"] if 0 <= now - (x.get("at") or 0) < EXPLAINED_FOR]


def explained(db, words: str, trait: int, now: float) -> bool:
    """Это уже объясняли: без просьбы — не чаще раза в месяц."""
    return any(_same(db, words, trait, x) for x in _given(db, now))


def follows(db, entries, now: float, talk_to=None) -> int:
    """Номер объяснения, разговор о котором ещё идёт, или 0. Судим по месту реплики, а не по словам: в ответ на «что ближе» человек
    пишет что угодно. Reply на объяснение или на ответ vetka в разговоре о нём — весь месяц. Запись без Reply — если последнее сообщение
    vetka до неё было объяснением (`TALK_FOR`: вечером объяснили, утром ответил) или таким ответом (час, как у любой нити)."""
    given = _given(db, now)
    if not given:
        return 0
    gap = 0.0
    if talk_to is None:
        rows = [r for r in (db.entry(i) for i in entries if isinstance(i, int)) if r is not None]
        at = min((r["created"] for r in rows), default=now)  # пока пачка ждала, vetka могла написать другое
        last = _last_said(db, at)
        if last is None:
            return 0
        talk_to, gap = last["message_id"], at - last["at"]
    for x in reversed(given):
        ids, after = x.get("ids") or [], x.get("next") or []
        if ids and (talk_to in ids and gap < TALK_FOR or talk_to in after and gap < warm.THREAD_SECONDS):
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


# --- решение -------------------------------------------------------------------------------------

def sign(words: str, info: dict | None) -> str:
    """Признак (`SIGNS`): по словам или по отметке лёгкого слоя. «Не знаю почему» ведёт к догадке LOG-90, если нет ничего постоянного."""
    how = (info or {}).get("about_self") or "none"
    if how == "asks" or found("asks", words):
        return "asks"
    if found("pattern", words):
        return "pattern"
    if how in ("pattern", "joy_wonder"):
        return how
    if (how == "wonder" or found("wonder", words)) and not warm.found("dunno_why", words):
        return "wonder"
    return ""


def _ill(db, words: str, now: float) -> bool:
    """Болен близкий: в этих словах, за последние дни или по записям, после которых вестей не было."""
    from . import memory

    if value.sick(words) and value.kin(words):
        return True
    known = memory.health(db, now)
    if known is not None and known.kin:
        return True
    rows = db.q("SELECT text FROM entries WHERE source='tg' AND created > ? AND created <= ?", now - HEAVY_DAYS * 86400, now)
    return any(value.sick(r["text"]) and value.kin(r["text"]) for r in rows)


def banned(db, words: str, info: dict | None, frame: value.Frame, now: float, tz, crisis: bool = False, consent: bool = False) -> str:
    """Почему сейчас объяснять нельзя: вид запрета или "". Код или отметка лёгкого слоя — хватает одного. На согласии слово лёгкого слоя
    «бытовое» о самом «да» не в счёт: речь о том, что было предложено раньше."""
    from . import memory

    info = info or {}
    field = info.get("no_explain") or "none"
    found_ = {field} if field in BANS[1:] and not (consent and field == "household") else set()
    if crisis:
        found_.add("crisis")
    if value.fresh_loss(words) and (info.get("severity") or 0) >= 1 or memory._fresh_loss(db, now, tz):
        found_.add("loss")
    if _ill(db, words, now):
        found_.add("ill")
    if frame.still or warm.heavy_talk(db, words, frame, now) or db.one(
            "SELECT 1 FROM heavy_entries WHERE severity >= 2 AND created > ? AND created <= ?", now - HEAVY_DAYS * 86400, now):
        found_.add("heavy")
    if value.closes(words) or value.put_away(words):
        found_.add("closed")
    if info.get("why") == "household" and not consent:
        found_.add("household")
    return next((k for k in _ORDER if k in found_), "")


def plan(db, words: str, info: dict | None, frame: value.Frame, now: float, tz, *, entries=(), crisis: bool = False, busy: bool = False,
         talk_to=None, said: str = "") -> Plan:
    """Режим этого ответа. `busy` — vetka должна обещанное или идёт короткий разговор: объяснение, о котором не просили, ждёт следующей
    записи. `said` — чем эта реплика стала для готовой строки «не получилось» (`answer`). В разговоре о прежнем объяснении второго нет.
    Прямой просьбе и «да» прежние объяснения не мешают."""
    kind = sign(words, info)
    after = follows(db, entries, now, talk_to)
    nothing = Plan(entries=tuple(entries), follows=after)
    ban = "closed" if said == "no" and not crisis else ""
    ban = banned(db, words, info, frame, now, tz, crisis, consent=said == "yes") or ban
    if ban or (info or {}).get("outside") in ("matter", "whole"):  # работу, деньги и лекарства не объясняем (LOG-72)
        return replace(nothing, ban=ban, asked=bool(kind or said))
    trait = (info or {}).get("trait") or 0
    ready = trait if trait and trait_ok(db, now) else 0
    if kind == "asks":
        return replace(_made(db, ready, entries, words, now), wanted=True, follows=after)
    if said == "yes":
        was = _open(db, now, talk_to) or {}
        ids = was.get("entries") or []
        return replace(_made(db, was.get("trait") or 0, ids, _texts(db, ids), now), wanted=True, retry=True, follows=after)
    if busy or info is None or not (kind or ready) or after or explained(db, words, trait, now):
        return nothing
    p = _made(db, ready, entries, words, now)
    return p if kind or p.trait else nothing  # черты в карточке уже нет, другого признака тоже


def _made(db, trait: int, entries, source: str, now: float) -> Plan:
    row = card.get(db, trait) if trait else None
    text = row["text"] if row is not None and row["kind"] == card.TRAIT and row["state"] == card.LIVE else ""
    return Plan(mode="give", trait=trait if text else 0, trait_text=text, entries=tuple(entries), source=(source or "")[:SOURCE_CHARS],
                asked=True, invite=bool(entries) and invite_ok(db, source, now))


def shape(frame: value.Frame, p: Plan) -> value.Frame:
    """Рамка ответа с режимом: у объяснения самая большая длина, догадки LOG-80 и возврата при нём нет."""
    frame = replace(frame, no_explain=p.ban)
    if not p.mode:
        return frame
    return replace(frame, explain=p.mode, wanted=p.wanted, trait=p.trait_text, size="big", guess=False, back=False, wide=False)


def hints(old: list[tuple[str, str]], soft: dict, p: Plan, persona, asked: int = 0, owed: bool = False) -> tuple[list[tuple[str, str]], dict]:
    """Подсказки автору и правила LOG-90 под режим. Без режима и запрета — как были."""
    soft = dict(soft)
    if p.mode:
        keep = _KEEP_OWED if owed else frozenset()
        old = [h for h in old if h[0].partition(":")[0] not in _DROP - keep]
        for k in ("guess_why", "open_step"):
            soft.pop(k, None)
        soft["source"] = p.source
        old.append(hint("give", persona))
        if p.retry and p.source:
            old.append(hint("give_source", persona, text=p.source))
        elif not p.wanted:
            old.append(hint("give_first", persona))
        if p.trait:
            old.append(hint("give_trait", persona, text=p.trait_text))
        if owed:
            old.append(hint("give_owed", persona))
        elif asked >= value.ASKED_MAX:
            old.append(hint("give_quiet", persona))
        elif p.invite:
            old.append(hint("invite", persona))
        if not any(k == "no_back" for k, _ in old):
            from . import memory

            old.append(("no_back", persona.fill(memory.HINT_NO_BACK)))
        return old, soft
    if p.ban in ("closed", "loss", "crisis") and "guess_why" in soft:  # о закрытом и о потере догадок нет
        soft.pop("guess_why")
        old = [h for h in old if h[0] != "dunno_why"]
    if p.ban and (p.asked or soft.get("guess_why")):
        old = [*old, hint("ban_guess" if soft.get("guess_why") else "ban_closed" if p.ban == "closed" else "ban", persona)]
    return old, soft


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


# --- после отправки -----------------------------------------------------------------------------

def note_sent(db, p: Plan, ids: list[int], text: str, words: str, now: float, failed: bool = False, given: bool = False) -> None:
    """Состояние по тому, что действительно ушло. `failed` — готовая строка вместо ответа: по «да» попробуем ещё раз. `given` — ушло само
    объяснение; ни то ни другое — вместо него ушёл ответ об опасном или постороннем."""
    st = _state(db)
    if not ids or not (p.mode or p.ban or p.follows or st["retry"]):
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
        if p.trait:
            st["told"] = now
        if p.invite and found("invite", _bare(text)):
            st["invites"].append({"ids": list(ids), "entries": made["entries"], "at": now, "yes": False})
    elif p.follows and not p.mode:  # разговор об объяснении продолжается; месяц от этого не сдвигается
        for x in st["given"]:
            if p.follows in (x.get("ids") or []):
                x["next"] = [*(x.get("next") or []), *ids]
    _save(db, st)
