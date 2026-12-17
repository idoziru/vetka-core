"""LOG-51 (раньше LOG-26 этап 4): 100 ответов vetka и скрытый потолок $30 на человека, процент — меньшее из двух,
предупреждения, «лимит закончился» (текст сохраняется, голос — просьба написать текстом), /extend, «Попросить
продлить»; общий порог $300 в календарный месяц только предупреждает админов; владелец и его $15 не затронуты.
LOG-52: счёт — по личному 30-дневному периоду от якоря `guest_cycle` (здесь — DEC), а не по месяцу UTC."""

import json
import math
import time
from datetime import datetime, timezone

import pytest

from logbot import access, budget as budget_mod, helplines, limits, memory, openai_api, reports, texts, usage as usage_mod
from logbot.control import GONE_UID, Control
from logbot.db import Db
from logbot.limits import GuestBudget, GuestLimit, LimitReached, Limits
from logbot.persona import Persona
from logbot.telegram import Addressed
from fakes import Clock, FakeTelegram, run

GUEST = 222
DEC = datetime(2026, 12, 13, 12, tzinfo=timezone.utc).timestamp()
JAN = datetime(2027, 1, 1, 0, 30, tzinfo=timezone.utc).timestamp()  # новый календарный месяц, личный период тот же
NEXT = datetime(2027, 1, 12, 0, 30, tzinfo=timezone.utc).timestamp()  # LOG-52: DEC + 30 дней — второй личный период


def anchor(control, uid=GUEST, at=DEC):
    """Начало личного периода человека (`guest_cycle`, как первое согласие)."""
    control.conn.execute("INSERT OR REPLACE INTO guest_cycle(uid, anchor_at, source) VALUES(?, ?, 'consent')",
                         (uid, at))


class Env:
    def __init__(self, tmp_path):
        self.clock = Clock(DEC)
        self.control = Control(tmp_path / "control.db", clock=self.clock)
        self.control.admins_seed(111, "")  # LOG-40: OWNER_TELEGRAM_ID — только роль админа
        anchor(self.control)
        self.limits = Limits(self.control, clock=self.clock)
        self.db = Db(tmp_path / "log.db")
        self.tg = FakeTelegram()
        self.events = []
        self.budget = GuestBudget(self.db, GUEST, self.limits, clock=self.clock)
        self.limit = GuestLimit(GUEST, self.limits, self.tg, Persona(guest=True, country="de"), self, db=self.db)
        self.budget.on_block = self.limit.blocked_now
        self.budget.on_charge = self.limit.warn_if_low
        self.budget.usage = usage_mod.Recorder(self.db, timezone.utc, clock=self.clock)
        self.budget.usage.on_spend = self.limit.after_spend

    def track(self, uid, kind, **props):
        self.events.append((uid, kind, props))

    def answer(self, n=1, usd=0.0):
        """Ответ vetka доставлен (`advisor.Advisor.charge`): списать `n` ответов."""
        async def go():
            out = self.budget.charge_answers(n, usd)
            await self.limit.drain()
            return out
        return run(go())

    def kinds(self):
        return [k for _, k, _ in self.events]

    def spend(self, usd, task="echo"):
        """Вызов модели ящика гостя ценой `usd` (резерв = цена), как `usage.spend` у советчика."""
        async def go():
            async def call():
                return "ok", usd
            out = await usage_mod.spend(self.budget, task, "m", usd, call)
            await self.limit.drain()
            return out
        return run(go())


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.db.close()
    e.control.close()


def test_counts_usage_rows_utc_month(env):
    env.spend(1.5)
    ev = usage_mod.Recorder(env.db, timezone.utc, prefix="eval:", clock=env.clock)  # прогон эталонов
    ev.on_spend = env.limit.after_spend
    ev.record("echo", "m", None, 0.5, 1.0, "ok")
    assert env.limits.spent(GUEST) == 1.5
    assert env.control.spend_of(GUEST, "2026-12") == 1.5
    assert env.limits.answers_spent(GUEST) == 0  # трата в $ — не ответ: ответ списывает советчик после доставки
    env.clock.t = JAN  # 1 января 00:30 UTC: новый календарный месяц $ (общий порог), граница по UTC
    assert env.limits.month() == "2027-01" and env.control.spend_of(GUEST, "2027-01") == 0.0
    assert env.limits.spent(GUEST) == 1.5  # LOG-52: скрытый потолок — по личному периоду, он тот же
    env.clock.t = NEXT
    assert env.limits.spent(GUEST) == 0.0


def test_guest_budget_not_15(env):
    """Потолок $15 владельца у гостя не действует: $16 проходят, пороги 80 % Budget не срабатывают."""
    from logbot import echo as echo_mod

    assert env.budget.cap == math.inf
    for _ in range(4):
        env.spend(4.0)
    assert env.limits.spent(GUEST) == 16.0 and not env.limits.blocked(GUEST)
    # пороги 80 % откликов и сообщений первым (`spent > cap * BUDGET_SHARE`) у гостя не срабатывают
    assert not env.budget.spent() > env.budget.cap * echo_mod.BUDGET_SHARE


def test_review_weights():
    """Вес итогов по длине периода, даты включительно: до 7 дней — 1, до 31 — 3, длиннее — 10."""
    from datetime import date, timedelta

    d = date(2026, 12, 1)
    weights = {n: limits.review_weight(d, d + timedelta(days=n - 1)) for n in (1, 7, 8, 31, 32, 365)}
    assert weights == {1: 1, 7: 1, 8: 3, 31: 3, 32: 10, 365: 10}


def test_charge_cut_to_left_never_below_zero(env):
    """Вес больше остатка (ответ 2А): итоги идут, остаток уходит в 0, ниже — нет."""
    assert env.answer(98) == 98
    assert env.limits.answers_left(GUEST) == 2 and not env.limits.exhausted(GUEST)
    assert env.answer(limits.REVIEW_WEIGHTS[2]) == 2  # итоги за год при двух оставшихся ответах
    assert env.limits.answers_left(GUEST) == 0 and env.limits.answers_spent(GUEST) == 100
    assert env.answer(1) == 0 and env.limits.answers_spent(GUEST) == 100
    assert env.limits.exhausted(GUEST) and env.limits.left_percent(GUEST) == 0


def test_percent_is_min_of_answers_and_usd(env):
    """Процент человеку — меньшее из остатка ответов и остатка скрытого $-потолка, в обе стороны."""
    env.answer(10)  # ответов 90 %
    env.spend(15.0)  # $ — 50 %
    assert env.limits.left_percent(GUEST) == 50
    env.clock.t = NEXT
    env.answer(60)  # ответов 40 %
    env.spend(3.0)  # $ — 90 %
    assert env.limits.left_percent(GUEST) == 40
    assert env.limits.usage(GUEST) == {"spent": 60, "allowance": 100, "left": 40, "usd": 3.0, "cap": 30.0,
                                       "unlimited": False, "renew_days": 30, "renew_date": "11.02",
                                       "since": "12.01", "till": "10.02"}


def test_usd_cap_exhausts_with_answers_left(env):
    """Скрытый потолок $30 при оставшихся ответах — для человека тоже «ответы кончились», без $ в тексте."""
    env.answer(5)
    env.spend(29.0)
    with pytest.raises(LimitReached) as e:
        env.spend(2.0)  # резерв по худшему случаю не помещается в $30
    run(env.limit.drain())
    assert e.value.why == "own" and env.limits.answers_left(GUEST) == 95
    assert env.limits.exhausted(GUEST) and env.limits.left_percent(GUEST) == 0
    reached = [m["text"] for m in env.tg.to(GUEST) if m["text"] == access.T_LIMIT_REACHED.format(**env.limit.renew())]
    assert len(reached) == 1 and "$" not in reached[0]
    env.clock.t = JAN  # новый календарный месяц: личный период тот же, лимит по-прежнему закончился
    assert env.limits.exhausted(GUEST)
    env.clock.t = NEXT  # новый личный период: блок не липкий, ответы вернулись сами
    assert not env.limits.exhausted(GUEST) and env.limits.left_percent(GUEST) == 100


def test_warn_once_per_period(env):
    env.answer(79)
    assert env.kinds() == []
    env.answer(1)  # 80 из 100
    env.answer(1)
    assert env.kinds() == ["limit_warn"]
    warn = [m for m in env.tg.to(GUEST) if m["text"] == access.T_LIMIT_WARN.format(**env.limit.renew())]
    assert len(warn) == 1 and "lim:ask" in json.dumps(warn[0]["reply_markup"])
    assert "$" not in access.T_LIMIT_WARN and "{date}" in access.T_LIMIT_WARN
    env.clock.t = NEXT  # новый период — предупреждение снова возможно
    env.answer(80)
    assert env.kinds() == ["limit_warn", "limit_warn"]


def test_warn_by_usd_share(env):
    """80 % скрытого $-потолка ($24 из $30) при почти нетронутых ответах — то же одно предупреждение."""
    env.answer(1)
    env.spend(24.0)
    assert env.kinds() == ["limit_warn"]


def test_block_not_sticky_across_months(env):
    env.answer(100)
    with pytest.raises(LimitReached) as e:
        env.spend(0.01)  # вызов модели при 0 ответов не идёт
    run(env.limit.drain())
    assert e.value.why == "own" and env.limits.blocked(GUEST)
    assert env.kinds()[-1] == "limit_reached" and env.events[-1][2] == {"outcome": "own"}
    text = access.T_LIMIT_REACHED.format(days=access.days_text(30), date="12.01")
    assert access.T_LIMIT_REACHED.format(**env.limit.renew()) == text
    reached = [m for m in env.tg.to(GUEST) if m["text"] == text]
    assert len(reached) == 1
    with pytest.raises(LimitReached):  # второй раз текст не уходит
        env.spend(0.01)
    run(env.limit.drain())
    assert len([m for m in env.tg.to(GUEST) if m["text"] == text]) == 1
    env.clock.t = NEXT  # LOG-52: через 30 дней от начала периода ответы возвращаются сами, без /extend
    assert env.limits.answers_spent(GUEST) == 0 and not env.limits.blocked(GUEST) and not env.budget.blocked()
    env.spend(1.0)


def test_cycle_math():
    """LOG-52: номер периода — целые 30 дней от местной даты начала, обновление — в местную полночь D0 + 30(k+1)."""
    from datetime import date, timedelta

    d0 = date(2026, 12, 13)
    assert [limits.cycle_of(d0, d0 + timedelta(days=n)) for n in (0, 29, 30, 59, 60)] == [0, 0, 1, 1, 2]
    assert limits.cycle_of(d0, date(2026, 12, 1)) == 0  # часы раньше якоря — не минус
    assert limits.renew_day(d0, 0) == date(2027, 1, 12) and limits.renew_day(d0, 1) == date(2027, 2, 11)


def test_renew_info_days_and_date(env):
    """«Через N дней, DD.MM»: N — местных дат до дня обновления, не меньше 1."""
    assert env.limits.renew_info(GUEST) == (30, "12.01")  # 13.12 12:00 → 12.01
    env.clock.t = datetime(2027, 1, 11, 23, 59, tzinfo=timezone.utc).timestamp()
    assert env.limits.renew_info(GUEST) == (1, "12.01") and env.limits.period(GUEST) == 0
    env.clock.t = datetime(2027, 1, 12, 0, 0, tzinfo=timezone.utc).timestamp()
    assert env.limits.renew_info(GUEST) == (30, "11.02") and env.limits.period(GUEST) == 1
    assert env.limit.renew() == {"days": access.days_text(30), "date": "11.02"}


def test_period_in_person_zone(env):
    """Период считается по местным датам человека: в UTC+3 полночь 12.01 наступает на 3 часа раньше."""
    env.control.admit_guest(GUEST, "nick")
    env.control.profile_set(GUEST, tz="Europe/Moscow")
    env.clock.t = datetime(2027, 1, 11, 21, 30, tzinfo=timezone.utc).timestamp()  # 00:30 12.01 в Москве
    assert env.limits.period(GUEST) == 1 and env.limits.today(GUEST) == "2027-01-12"
    env.control.profile_set(GUEST, tz=None)
    assert env.limits.period(GUEST) == 0  # без пояса — пояс по умолчанию (UTC)


def test_anchor_fallbacks(tmp_path):
    """Якорь: строка `guest_cycle` (первое согласие, повторное не сдвигает) → `consent_at` → `people.created_at`."""
    clock = Clock(DEC)
    c = Control(tmp_path / "control.db", clock=clock)
    assert c.cycle_anchor(GUEST) == 0.0
    c.conn.execute("INSERT INTO people(uid, role, box_dir, created_at) VALUES(?, 'guest', 'users/x', ?)",
                   (GUEST, DEC - 86400))
    assert c.cycle_anchor(GUEST) == DEC - 86400
    c.admit_guest(GUEST, "nick")
    assert c.accept_consent(GUEST, True)
    assert c.cycle_anchor(GUEST) == DEC
    c.advance(GUEST, "name", "done")
    clock.t = DEC + 5 * 86400
    c.conn.execute("UPDATE guest_profile SET consent_version='old' WHERE uid=?", (GUEST,))
    assert c.reconsent(GUEST) and c.accept_consent(GUEST, True)  # новая редакция согласия якорь не двигает
    assert c.cycle_anchor(GUEST) == DEC
    c.close()


def test_allowance_formula_and_new_month(env):
    assert env.limits.answers_allowance(GUEST) == 100 and env.limits.cap_usd(GUEST) == 30.0
    env.limits.extend(GUEST)
    env.limits.extend(GUEST)
    assert env.limits.answers_allowance(GUEST) == 300  # 100 × (1 + 2)
    assert env.limits.cap_usd(GUEST) == pytest.approx(90.0)  # потолок растёт вместе с ответами
    env.answer(250)
    assert not env.limits.blocked(GUEST)
    env.clock.t = JAN
    assert env.limits.answers_allowance(GUEST) == 300  # календарный месяц не сбрасывает
    env.clock.t = NEXT
    assert env.limits.answers_allowance(GUEST) == 100


def test_pool_threshold_does_not_block(env, tmp_path):
    """Общий порог $300 никого не останавливает (ответ 1Б): ни людей, ни безлимит; владелец как был."""
    for uid in range(300, 312):
        env.control.spend_add(uid, "2026-12", 29.0)
    assert env.limits.pool_spent() > env.limits.pool_warn()
    env.spend(0.5)
    env.answer(1)
    assert env.limits.state(GUEST) == "ok" and env.kinds() == []
    own = budget_mod.Budget(Db(tmp_path / "owner.db"), timezone.utc, clock=env.clock)
    own.reserve(1.0)


def test_pool_watch_50_80_100_once(env):
    notify = Notify()
    watch = limits.PoolWatch(env.limits, notify, clock=env.clock)
    assert run(watch.step()) == 0
    env.control.spend_add(300, "2026-12", 150.0)
    assert run(watch.step()) == 50 and run(watch.step()) == 0
    env.control.spend_add(GONE_UID, "2026-12", 100.0)  # импорт и голос отзыва тоже в сумме: 250 → 83 %
    assert run(watch.step()) == 80
    env.control.spend_add(302, "2026-12", 60.0)  # 310 → 100 %
    assert run(watch.step()) == 100 and run(watch.step()) == 0
    assert [k for k, _, _ in notify.sent] == ["pool_warn"] * 3
    assert notify.sent[-1][1] == texts.POOL_WARN.format(p=100, spent=310.0, cap=300.0, month="2026-12")
    env.answer(1)
    assert env.limits.state(GUEST) == "ok"  # предупреждение никого не останавливает
    env.clock.t = JAN  # новый месяц — пороги заново
    env.control.spend_add(300, "2027-01", 400.0)
    assert run(watch.step()) == 100 and len(notify.sent) == 4


def test_pool_watch_jumps_to_top_once(env):
    """Сразу за 100 %: одно сообщение о 100, 50 и 80 следом не приходят."""
    notify = Notify()
    watch = limits.PoolWatch(env.limits, notify, clock=env.clock)
    env.control.spend_add(300, "2026-12", 301.0)
    assert run(watch.step()) == 100 and run(watch.step()) == 0 and len(notify.sent) == 1


def test_owner_budget_untouched():
    assert budget_mod.MONTHLY_CAP_USD == 15.0
    assert not issubclass(budget_mod.Budget, GuestBudget)


def test_gate_day_line_and_crisis_after_block(env):
    """LOG-52: лимит закончился — полный текст один раз за период, строка «сохранила, отвечу DD.MM» на первую запись
    следующих местных дней, остальные записи — только 👌 (бот), кризисные слова — контакты помощи."""
    env.control.limit_block(GUEST, env.limits.period(GUEST))
    r = env.limit.renew()
    assert r == {"days": access.days_text(30), "date": "12.01"}
    assert run(env.limit.gate("привет")) == "hold"  # первый — полный текст, запись сохраняется без отклика
    assert run(env.limit.gate("ещё")) == "hold"  # тот же местный день — без текста
    assert [m["text"] for m in env.tg.to(GUEST)] == [access.T_LIMIT_REACHED.format(**r)]
    assert run(env.limit.gate("я " + memory.CRISIS_ROOTS[0])) == "asked"  # кризисный корень из behavior
    crisis = env.tg.to(GUEST)[-1]["text"]
    assert crisis == helplines.crisis_fallback(env.limit.persona) and "TelefonSeelsorge 0800 111 0 111" in crisis
    env.clock.t += 86400  # следующий местный день
    r = env.limit.renew()
    assert run(env.limit.gate("снова")) == "hold" and run(env.limit.gate("и ещё")) == "hold"
    assert env.tg.to(GUEST)[-1]["text"] == access.T_LIMIT_DAY_LINE.format(**r)
    assert [m["text"] for m in env.tg.to(GUEST)].count(access.T_LIMIT_DAY_LINE.format(**r)) == 1
    assert run(env.limit.gate("/start")) == "done"  # команда — без записи, полный текст
    assert env.tg.to(GUEST)[-1]["text"] == access.T_LIMIT_REACHED.format(**r)
    # фото с подписью, место — без записи: подпись не сохраняется, текст говорит, что сообщение не сохранено
    assert run(env.limit.gate("", caption="кот на окне")) == "done" and run(env.limit.gate("")) == "done"
    assert [m["text"] for m in env.tg.to(GUEST)[-2:]] == [access.T_LIMIT_NOT_TEXT.format(**r)] * 2
    assert sum(k == "limit_reached" for k in env.kinds()) == 1
    env.limits.extend(GUEST)
    assert run(env.limit.gate("после продления")) == ""


def test_ask_extension_once_per_day(env):
    env.control.allow_add("guestnick")
    env.control.allow_bind("guestnick", GUEST)
    assert run(env.limit.on_ask("ask")) == access.T_LIMIT_ASKED
    assert run(env.limit.on_ask("ask")) == access.T_LIMIT_ASKED_ALREADY
    to_owner = env.tg.to(111)
    assert len(to_owner) == 1
    word = env.control.limit_word(GUEST, access.new_word)
    assert to_owner[0]["text"] == texts.LIMIT_ASK.format(word=word)
    assert f"ext:{word}" in json.dumps(to_owner[0]["reply_markup"], ensure_ascii=False)
    assert "guestnick" not in json.dumps(to_owner, ensure_ascii=False) and str(GUEST) not in to_owner[0]["text"].replace(word, "")  # слово случайное: в заглушках бывает «word222»
    env.control.conn.execute("UPDATE guest_limit SET ask_at = ask_at - 86401")
    assert run(env.limit.on_ask("ask")) == access.T_LIMIT_ASKED and len(env.tg.to(111)) == 2


def test_ask_send_fails_rolls_back(env, monkeypatch):
    """Просьба не дошла до владельца (сбой Telegram): «передала» не говорим, отметка откатывается — повтор сразу."""
    from logbot.telegram import TelegramError

    real = env.tg.send_message

    async def flaky(chat_id, text, **kw):
        if chat_id == 111:
            raise TelegramError("sendMessage: 502")
        return await real(chat_id, text, **kw)

    monkeypatch.setattr(env.tg, "send_message", flaky)
    assert run(env.limit.on_ask("ask")) == access.T_LIMIT_ASK_FAILED
    last = env.tg.to(GUEST)[-1]
    assert last["text"] == access.T_LIMIT_ASK_FAILED and "lim:ask" in json.dumps(last["reply_markup"])
    assert env.limits.row(GUEST)["ask_at"] is None
    monkeypatch.setattr(env.tg, "send_message", real)
    assert run(env.limit.on_ask("ask")) == access.T_LIMIT_ASKED and len(env.tg.to(111)) == 1


def test_ask_without_owner_not_asked(tmp_path):
    """Владелец ещё не записан в control.db: просьбу некому передать — честный текст, отметки нет."""
    clock = Clock(DEC)
    c = Control(tmp_path / "control.db", clock=clock)
    tg = FakeTelegram()
    lim = GuestLimit(GUEST, Limits(c, clock=clock), tg, Persona(guest=True, country="de"))
    assert run(lim.on_ask("ask")) == access.T_LIMIT_ASK_FAILED
    assert c.limit_row(GUEST, "2026-12")["ask_at"] is None
    c.close()


def test_gate_voice_asks_text_with_date(env):
    """Лимит закончился: голос не берём — просьба написать текстом, через сколько дней и какого числа он обновится;
    полный текст после этого в тот же день не повторяется."""
    env.answer(100)
    r = {"days": access.days_text(30), "date": "12.01"}
    assert run(env.limit.gate("", voice=True)) == "done"
    text = env.tg.to(GUEST)[-1]["text"]
    assert text == access.T_LIMIT_VOICE.format(**r) and "$" not in text
    assert run(env.limit.gate("", voice=False)) == "done"
    assert env.tg.to(GUEST)[-1]["text"] == access.T_LIMIT_NOT_TEXT.format(**r)
    assert run(env.limit.gate("текст после голоса")) == "hold"
    assert len(env.tg.to(GUEST)) == 2


def test_gate_caption_crisis_not_saved(env):
    """Ответы кончились, кризисные слова в подписи к фото: кризисный ответ без модели, записи нет (подпись не текст)."""
    env.answer(100)
    assert run(env.limit.gate("", caption="я " + memory.CRISIS_ROOTS[0])) == "done"
    assert env.tg.to(GUEST)[-1]["text"] == helplines.crisis_fallback(env.limit.persona)


def test_command_gets_full_text_not_day_line(env):
    """Команда при исчерпании — полный текст, записи нет, строку дня она не съедает: первая запись нового дня её
    получает."""
    env.control.limit_block(GUEST, env.limits.period(GUEST))
    run(env.limit.gate("первая"))  # полный текст
    env.clock.t += 86400
    r = env.limit.renew()
    run(env.limit.gate("/help"))
    run(env.limit.gate("вторая"))
    assert [m["text"] for m in env.tg.to(GUEST)][1:] == [access.T_LIMIT_REACHED.format(**r),
                                                         access.T_LIMIT_DAY_LINE.format(**r)]


def test_ask_nick_guest_gets_word(env):
    """Гость по нику (без заявки): слово генерируется при первой просьбе и дальше то же."""
    run(env.limit.on_ask("ask"))
    w1 = env.control.limit_word(GUEST, access.new_word)
    assert w1 and env.control.uid_by_word(w1) == GUEST
    assert env.control.limit_word(GUEST, access.new_word) == w1


def test_extend_by_word_and_nick(tmp_path):
    from logbot.access import Desk, Gate
    from logbot.metrics import Metrics

    clock = Clock(DEC)
    c = Control(tmp_path / "control.db", clock=clock)
    c.admins_seed(111, "")  # LOG-40: OWNER_TELEGRAM_ID — только роль админа
    tg = FakeTelegram()
    m = Metrics(c, b"k" * 32, clock=clock)
    anchor(c)
    lim = Limits(c, clock=clock)
    desk = Desk(Gate(Addressed(tg, c.owner_uid), c, timezone.utc, m, clock=clock), lim)
    c.allow_add("guestnick")
    c.allow_bind("guestnick", GUEST)
    c.limit_row(GUEST, "2026-12")
    c.answers_add_promo(GUEST, 0, 100, [])
    word = c.limit_word(GUEST, access.new_word)
    assert run(desk.extend("")) == texts.EXTEND_USAGE
    assert run(desk.extend("нетакого")) == texts.EXTEND_MISSING.format(word="нетакого")
    assert lim.blocked(GUEST)
    out = run(desk.extend(word))
    assert out == texts.EXTENDED.format(word=word, allowance=200, spent=100)
    assert not lim.blocked(GUEST) and lim.answers_allowance(GUEST) == 200
    assert tg.to(GUEST)[-1]["text"] == access.T_LIMIT_EXTENDED
    out = run(desk.extend("@GuestNick"))
    assert out == texts.EXTENDED.format(word=word, allowance=300, spent=100) and lim.answers_allowance(GUEST) == 300
    who = m.who(GUEST)
    kinds = [(r["kind"], json.loads(r["props"])) for r in
             c.conn.execute("SELECT kind, props FROM events WHERE who=? ORDER BY seq", (who,))]
    assert kinds == [("limit_extended", {"via": "word"}), ("limit_extended", {"via": "nick"})]
    # кнопка без открытой просьбы (ask_at пуст) не продлевает, а называет итог
    assert run(desk.on_extend(word)) == texts.EXTEND_ALREADY.format(word=word, allowance=300, spent=100)
    assert lim.answers_allowance(GUEST) == 300
    assert run(desk.extend("111")) == texts.EXTEND_MISSING.format(word="111")  # владельца не продлевают
    c.close()

def test_extend_button_double_click_once(tmp_path):
    """Двойное нажатие «Продлить» (два callback_query подряд): продление одно — 200 ответов, не 300; второй ответ —
    фактический итог, гостю одно сообщение, метрика одна. Набранная /extend после этого по-прежнему даёт +100."""
    from logbot.access import Desk, Gate
    from logbot.metrics import Metrics

    clock = Clock(DEC)
    c = Control(tmp_path / "control.db", clock=clock)
    c.admins_seed(111, "")  # LOG-40: OWNER_TELEGRAM_ID — только роль админа
    tg = FakeTelegram()
    m = Metrics(c, b"k" * 32, clock=clock)
    anchor(c)
    lim = Limits(c, clock=clock)
    desk = Desk(Gate(Addressed(tg, c.owner_uid), c, timezone.utc, m, clock=clock), lim)
    c.limit_row(GUEST, "2026-12")
    c.answers_add_promo(GUEST, 0, 100, [])
    word = c.limit_word(GUEST, access.new_word)
    assert c.limit_ask(GUEST, limits.ASK_EVERY)
    first = run(desk.on_extend(word))
    assert first == texts.EXTENDED.format(word=word, allowance=200, spent=100)
    second = run(desk.on_extend(word))
    assert second == texts.EXTEND_ALREADY.format(word=word, allowance=200, spent=100)
    assert lim.answers_allowance(GUEST) == 200 and not lim.blocked(GUEST)
    assert [x["text"] for x in tg.to(GUEST)] == [access.T_LIMIT_EXTENDED]
    n = c.conn.execute("SELECT count(*) FROM events WHERE kind='limit_extended'").fetchone()[0]
    assert n == 1
    assert run(desk.extend(word)) == texts.EXTENDED.format(word=word, allowance=300, spent=100)
    c.close()

def test_extend_owner_only(two_boxes):
    """/extend — команда владельца: у гостя её обработчика нет (UNSUPPORTED и не запись)."""
    from test_isolation import say

    b = two_boxes
    run(b.guest.bot.handle_update(say(GUEST, 1, text="/extend кедр")))
    run(b.guest.drain())
    assert b.tg.to(GUEST)[-1]["text"] == texts.view(b.guest.cfg.persona).UNSUPPORTED
    assert b.guest.db.one("SELECT count(*) AS n FROM entries")["n"] == 0


# --- ящик гостя: расшифровка в $20, вызовов после блока нет (эмбеддингов нет с этапа 5 LOG-26) ------

def test_transcribe_counted_with_usd(two_boxes):
    from test_isolation import say

    b = two_boxes
    b.tg.files["V1"] = b"voice-bytes"
    run(b.guest.bot.handle_update(say(GUEST, 1, voice={"file_id": "V1", "duration": 30})))
    run(b.guest.drain())
    run(b.guest.outbox.step())
    rows = {r["task"]: r for r in b.guest.db.q("SELECT * FROM usage")}
    assert rows["transcribe"]["usd"] > 0 and "embed" not in rows
    total = sum(r["usd"] or 0 for r in b.guest.db.q("SELECT usd FROM usage"))
    assert b.control.spend_of(GUEST, limits.month(b.shared.limits.clock())) == pytest.approx(total, abs=1e-6)


def test_admin_metered_like_guest(two_boxes):
    """LOG-40: расшифровка в ящике админа 111 считается, как у гостя: строка usage с ценой, трата месяца — его."""
    from test_isolation import say

    b = two_boxes
    b.tg.files["V1"] = b"owner-voice"
    run(b.owner.bot.handle_update(say(111, 1, voice={"file_id": "V1", "duration": 30})))
    run(b.owner.drain())
    run(b.owner.outbox.step())
    row = b.owner.db.one("SELECT * FROM usage WHERE task='transcribe'")
    assert row is not None and row["usd"] and b.owner.budget.spent() > 0
    assert b.control.conn.execute("SELECT count(*) FROM guest_spend WHERE uid=111").fetchone()[0] == 1


def test_transcribe_blocked_no_call(two_boxes):
    """Голос, пришедший до блока, при блоке не расшифровывается: вызова нет, попытки не растут, TRANSCRIBE_FAILED
    не шлётся."""
    from test_isolation import say

    b = two_boxes
    b.tg.files["V1"] = b"voice-before-block"
    run(b.guest.bot.handle_update(say(GUEST, 1, voice={"file_id": "V1", "duration": 30})))
    eid = b.guest.db.one("SELECT max(id) AS m FROM entries")["m"]
    b.guest.db.update_entry(eid, tr_next_at=0, created=time.time())  # моложе суток: подметание не трогает
    b.model.inputs.clear()
    b.shared.limits.mark_notified(GUEST)
    b.guest.db.x("UPDATE entries SET tr_state='pending', text='' WHERE id=?", eid)
    run(b.guest.outbox.step())
    row = b.guest.db.entry(eid)
    assert row["tr_state"] == "pending" and row["tr_attempts"] == 0 and row["voice_path"]
    assert [k for k, _ in b.model.inputs] == []
    assert texts.TRANSCRIBE_FAILED not in [m["text"] for m in b.tg.to(GUEST)]


def test_no_model_calls_after_block(two_boxes):
    """Лимит закончился: моделей нет; текст сохранён в дневник без строки «что дальше» и без отклика, сразу 👌, голос
    не скачан и не сохранён — просьба написать текстом."""
    from test_isolation import say

    b = two_boxes
    b.control.limit_block(GUEST, b.shared.limits.period(GUEST))
    b.tg.files["V2"] = b"voice-after-block"
    run(b.guest.bot.handle_update(say(GUEST, 1, text="Длинная запись после блока про работу и дом")))
    run(b.guest.bot.handle_update(say(GUEST, 2, voice={"file_id": "V2", "duration": 30})))
    run(b.guest.drain())
    run(b.guest.echo.tick())
    run(b.guest.proactive.tick())
    run(b.guest.outbox.step())
    assert b.model.inputs == []
    rows = b.guest.db.q("SELECT text FROM entries")
    assert [r["text"] for r in rows] == ["Длинная запись после блока про работу и дом"]
    assert b.guest.db.get("echo") is None  # в пачку отклика запись не попала
    assert not list(b.guest.cfg.media_dir.rglob("*.ogg"))  # голос не скачан
    r = b.guest.limit.renew()
    answers = [m["text"] for m in b.tg.to(GUEST)]
    assert answers == [access.T_LIMIT_REACHED.format(**r), access.T_LIMIT_VOICE.format(**r)]
    # LOG-52: на сохранённый текст — сразу 👌, запись ждёт общего ответа, когда лимит обновится
    assert [x["message_id"] for x in b.tg.reactions if x["chat_id"] == GUEST] == [1]
    eid = b.guest.db.one("SELECT id FROM entries")["id"]
    assert b.guest.limit.held() == [eid]
    # владелец работает как раньше
    run(b.owner.bot.handle_update(say(111, 3, text="Запись владельца")))
    run(b.owner.drain())
    assert b.owner.db.one("SELECT count(*) AS n FROM entries")["n"] == 1

def test_crisis_fallback_after_block(two_boxes):
    from logbot import helplines
    from test_isolation import say

    b = two_boxes
    b.control.limit_block(GUEST, b.shared.limits.period(GUEST))
    run(b.guest.bot.handle_update(say(GUEST, 1, text="я " + memory.CRISIS_ROOTS[0])))
    run(b.guest.drain())
    assert b.tg.to(GUEST)[-1]["text"] == helplines.crisis_fallback(b.guest.cfg.persona)
    assert "8000 7773" in b.tg.to(GUEST)[-1]["text"] and b.model.inputs == []


def test_prices_have_source():
    import inspect

    src = inspect.getsource(openai_api)
    assert "developers.openai.com/api/docs/pricing" in src or "platform.openai.com/docs/pricing" in src
    assert openai_api.transcribe_estimate(1000) >= openai_api.TRANSCRIBE_USD_PER_MIN  # минимум минута
    assert openai_api.transcribe_cost({"seconds": 120}, 9.0) == pytest.approx(2 * openai_api.TRANSCRIBE_USD_PER_MIN)
    assert openai_api.transcribe_cost(None, 0.5) == 0.5
    assert not hasattr(openai_api, "embed_cost") and not hasattr(openai_api, "speech")  # LOG-26 этап 5


# --- LOG-26 этап 8: лимиты — горячие настройки control.db ---------------------------------------------------------

def test_hot_limits_defaults(env):
    assert limits.answers_month(env.control) == 100 and limits.cap_month(env.control) == 30.0
    assert limits.pool_warn(env.control) == 300.0
    assert env.limits.answers_allowance(GUEST) == 100

def test_hot_limits_change_without_restart(env):
    env.answer(70)
    assert env.limits.state(GUEST) == "ok"
    env.control.set_setting(limits.ANSWERS_KEY, 80)  # тот же Limits, без пересборки
    assert env.limits.answers_allowance(GUEST) == 80 and env.limits.state(GUEST) == "warn"
    env.control.set_setting(limits.CAP_KEY, 5.0)
    assert env.limits.cap_usd(GUEST) == 5.0
    with pytest.raises(LimitReached):
        env.spend(6.0)
    env.control.set_setting(limits.POOL_KEY, 5.0)
    assert env.limits.pool_warn() == 5.0

def test_hot_limits_bad_values_fall_back(env):
    for bad in ("20", True, 0, -1, 100_000, None, 2.5):
        env.control.set_setting(limits.ANSWERS_KEY, bad)
        env.control.set_setting(limits.CAP_KEY, bad if bad != 2.5 else 1_000)
        env.control.set_setting(limits.POOL_KEY, bad if bad != 2.5 else 0.5)
        assert limits.answers_month(env.control) == 100 and limits.cap_month(env.control) == 30.0
        assert limits.pool_warn(env.control) == 300.0

def test_view_reads_only(env):
    assert env.limits.view(GUEST) == "ok"
    assert env.control.limit_peek(GUEST) is None  # строка лимита не создана
    env.budget.limits.control.answers_add_promo(GUEST, 0, 85, [])
    assert env.limits.view(GUEST) == env.limits.state(GUEST) == "warn"
    assert env.control.limit_peek(GUEST) is None
    env.control.limit_block(GUEST, 0)
    assert env.limits.view(GUEST) == "blocked"

# --- LOG-45: доступ, расширенный админом -------------------------------------------------------------------------

def test_grant_adds_to_period_and_unblocks(env):
    """«Добавить ответов»: + ответы к периоду (и $-потолок вместе с ними), блок снят; с нового периода прибавки нет."""
    env.answer(100)
    with pytest.raises(LimitReached):
        env.spend(0.1)
    run(env.limit.drain())
    assert env.limits.blocked(GUEST)
    assert env.limits.grant(GUEST, 50, 1) == (100, 150)
    assert not env.limits.blocked(GUEST) and env.limits.answers_allowance(GUEST) == 150
    assert env.limits.cap_usd(GUEST) == pytest.approx(45.0)
    env.answer(20)
    assert env.limits.answers_spent(GUEST) == 120
    assert env.limits.grant(GUEST, 5, 1) == (150, 155)  # прибавки месяца суммируются
    assert env.limits.extra(GUEST) == 55
    row = env.control.access_row(GUEST)
    assert row["set_by"] == 1 and row["set_at"] == DEC
    env.clock.t = NEXT
    assert env.limits.answers_allowance(GUEST) == 100 and env.limits.extra(GUEST) == 0

def test_unlimited_bypasses_answers_and_cap(env):
    env.answer(10)
    assert env.limits.set_unlimited(GUEST, True, 1)
    assert not env.limits.set_unlimited(GUEST, True, 1)  # повтор ничего не меняет
    assert env.limits.unlimited(GUEST) and env.limits.answers_allowance(GUEST) == math.inf
    env.answer(150)  # больше нормы: ответы считаются, но предела нет
    env.spend(40.0)  # больше $30: скрытый потолок тоже не действует
    run(env.limit.drain())
    assert not env.limits.blocked(GUEST) and "limit_warn" not in env.kinds()
    assert env.limits.answers_spent(GUEST) == 160 and env.limits.spent(GUEST) == 40.0
    assert env.limits.state(GUEST) == "unlimited" and env.limits.view(GUEST) == "unlimited"
    assert "inf" not in env.budget.spent_line()
    u = env.limits.usage(GUEST)
    assert u["unlimited"] and u["spent"] == 160 and u["usd"] == 40.0

def test_unlimited_off_restores_limit(env):
    env.answer(100)
    with pytest.raises(LimitReached):
        env.spend(0.5)
    run(env.limit.drain())
    assert env.limits.set_unlimited(GUEST, True, 1) and not env.limits.blocked(GUEST)  # включение снимает блок
    env.answer(5)
    assert env.limits.set_unlimited(GUEST, False, 2)
    assert env.control.access_row(GUEST)["set_by"] == 2
    assert env.limits.answers_allowance(GUEST) == 100 and env.limits.view(GUEST) == "blocked"
    with pytest.raises(LimitReached) as e:  # 105 из 100: снова «кончились»
        env.spend(0.5)
    run(env.limit.drain())
    assert e.value.why == "own" and env.limits.blocked(GUEST)

class Notify:
    """Подставной `heirs.Notify`: запоминает уведомления админам."""

    def __init__(self):
        self.sent = []

    async def deliver(self, kind, text, case_id=None, uid=None, tg=True, mail=True):
        self.sent.append((kind, text, uid))
        return True


def test_outlier_rule_once_a_day(env):
    """Безлимит тратит > 3 медиан остальных и больше скрытого потолка $30 — одно уведомление в день UTC; обычная
    трата и тяжёлая трата без безлимита — тишина."""
    notify = Notify()
    out = limits.Outliers(env.limits, notify, clock=env.clock)
    for uid, usd in ((300, 10.0), (301, 12.0), (302, 14.0)):  # медиана остальных $12 → порог max(36, 30)
        env.control.spend_add(uid, "2026-12", usd)
    env.control.spend_add(303, "2026-12", 60.0)  # тратит много, но без безлимита: не повод
    env.limits.set_unlimited(GUEST, True, 1)
    env.control.spend_add(GUEST, "2026-12", 31.0)  # больше потолка, но не больше 3 медиан
    assert run(out.step()) == 0 and notify.sent == []
    assert out.threshold(GUEST, env.control.spends("2026-12")) == (39.0, 13.0)  # с 303: медиана 13, порог 39
    env.control.spend_add(GUEST, "2026-12", 9.0)  # 40 > 39
    assert run(out.step()) == 1
    kind, text, uid = notify.sent[0]
    assert kind == "spend_outlier" and uid == GUEST
    word = env.control.limit_word(GUEST, access.new_word)
    assert text == texts.SPEND_OUTLIER.format(word=word, spent=40.0, median=13.0, ratio=limits.OUTLIER_RATIO,
                                              month=30.0)
    assert run(out.step()) == 0  # тот же день — не повторяется
    env.clock.t += 86400  # следующий день UTC — снова
    assert run(out.step()) == 1 and len(notify.sent) == 2
    env.limits.set_unlimited(GUEST, False, 1)
    env.clock.t += 86400
    assert run(out.step()) == 0  # безлимит выключен — уведомлений нет


def test_outlier_floor_alone(env):
    """Остальные не тратили: порог — скрытый потолок на человека в месяц ($30)."""
    notify = Notify()
    out = limits.Outliers(env.limits, notify, clock=env.clock)
    env.limits.set_unlimited(GUEST, True, 1)
    env.control.spend_add(GUEST, "2026-12", 30.0)
    assert run(out.step()) == 0
    env.control.spend_add(GUEST, "2026-12", 0.5)
    assert run(out.step()) == 1


def test_outlier_few_others_no_median(env):
    """Тративших остальных меньше `reports.K_MIN`: правило то же, но в тексте нет ни медианы, ни порога выше
    обычного потолка — только трата безлимитного и потолок."""
    notify = Notify()
    out = limits.Outliers(env.limits, notify, clock=env.clock)
    env.control.spend_add(300, "2026-12", 11.0)
    env.control.spend_add(301, "2026-12", 15.0)  # двое: медиана $13 выдала бы их траты, порог max(39, 30)
    env.limits.set_unlimited(GUEST, True, 1)
    env.control.spend_add(GUEST, "2026-12", 39.0)
    assert run(out.step()) == 0  # правило срабатывания прежнее: 39 не больше 39
    env.control.spend_add(GUEST, "2026-12", 1.0)
    assert run(out.step()) == 1
    word = env.control.limit_word(GUEST, access.new_word)
    text = notify.sent[0][1]
    assert text == texts.SPEND_OUTLIER_FEW.format(word=word, spent=40.0, month=30.0, k=reports.K_MIN)
    assert "13.00" not in text and "39.00" not in text


def test_no_daily_or_pool_names_left():
    """LOG-51: «разговоров», общего потолка для людей и дневного предела больше нет."""
    for name in ("conversations", "conversations_left", "guest_month", "pool_month", "GUEST_MONTH_USD"):
        assert not hasattr(limits, name)
    assert not hasattr(Limits, "pool_full")

# --- LOG-52: предупреждения, накопленное и «лимит обновился» ---------------------------------------------------

def test_warn_last_once_after_20(env):
    """Два предупреждения: 80 % — «осталось 20 %» с кнопкой, остался 1 ответ — «последний» без кнопки; каждое раз."""
    env.answer(80)
    env.answer(19)  # остался 1
    env.answer(0)
    assert env.kinds() == ["limit_warn", "limit_warn_last"]
    last = env.tg.to(GUEST)[-1]
    assert last["text"] == access.T_LIMIT_LAST.format(**env.limit.renew()) and not last.get("reply_markup")
    env.answer(1)  # последний ответ ушёл: лимит закончился, «последнего» второй раз нет
    assert env.kinds().count("limit_warn_last") == 1 and env.limits.exhausted(GUEST)


def test_warn_last_replaces_20_on_jump(env):
    """Сразу до одного ответа: только «последний», «20 %» следом не приходит."""
    env.answer(99)
    env.answer(0)
    assert env.kinds() == ["limit_warn_last"]


def test_no_last_when_jump_to_zero(env):
    """Итоги за год при трёх оставшихся ответах уводят в 0: «последнего» нет — сразу «лимит закончился» по делу."""
    env.answer(97)
    env.answer(limits.REVIEW_WEIGHTS[2])
    assert "limit_warn_last" not in env.kinds() and env.limits.exhausted(GUEST)


class FakeAdvisor:
    """Подставной советчик: общий ответ на накопленное списывает 1 ответ, как `advisor.Advisor.limit_back`."""

    def __init__(self, env, fail=None):
        self.env = env
        self.calls = []
        self.fail = fail

    async def limit_back(self, rows, total, header):
        if self.fail is not None:
            raise self.fail
        self.calls.append(([r["text"] for r in rows], total, header))
        self.env.budget.charge_answers(1)
        return [900 + len(self.calls)]


def held_env(env, texts_=("первая запись", "вторая запись")):
    """Лимит периода 0 закончился, записи накоплены, советчик подставлен."""
    env.answer(100)
    env.limits.mark_notified(GUEST)
    for t in texts_:
        env.limit.hold(env.db.add_entry(day="2026-12-14", time="10:00", text=t, created=env.clock()))
    env.limit.advisor = FakeAdvisor(env)
    return env.limit.advisor


AT_10 = datetime(2027, 1, 12, 10, 5, tzinfo=timezone.utc).timestamp()  # второй период, 10:05 по поясу человека


def test_back_in_window_once(env):
    """Период сменился ночью — общий ответ ближайшим утром в окне 10–22, один раз, и после рестарта не повторяется."""
    adv = held_env(env)
    env.clock.t = NEXT  # 00:30: период новый, но окно ещё не наступило
    assert run(env.limit.step()) == ""
    env.clock.t = AT_10
    assert run(env.limit.step()) == "answer"
    assert adv.calls == [(["первая запись", "вторая запись"], 2, access.T_LIMIT_RENEWED)]
    assert env.limit.held() == [] and env.limits.answers_spent(GUEST) == 1  # общий ответ — ровно 1 ответ
    assert env.events[-1][1:] == ("limit_back", {"outcome": "answer"})
    assert run(env.limit.step()) == ""
    again = GuestLimit(GUEST, env.limits, env.tg, env.limit.persona, env, db=env.db)  # рестарт процесса
    again.advisor = adv
    assert run(again.step()) == "" and len(adv.calls) == 1
    env.clock.t = datetime(2027, 1, 12, 22, 0, tzinfo=timezone.utc).timestamp()
    assert env.limit.back_due() is None  # 22:00 — вне окна


def test_back_empty_sends_template(env):
    """Накопленного нет — короткое «лимит ответов обновился» без модели."""
    adv = held_env(env, ())
    env.clock.t = AT_10
    assert run(env.limit.step()) == "none"
    assert env.tg.to(GUEST)[-1]["text"] == access.T_LIMIT_RENEWED and adv.calls == []
    assert env.limits.answers_spent(GUEST) == 0


def test_back_not_for_those_who_had_answers(env):
    """В прошлом периоде лимит не закончился — «обновился» не пишем."""
    env.answer(50)
    env.limit.advisor = FakeAdvisor(env)
    env.clock.t = AT_10
    assert env.limit.back_due() is None and run(env.limit.step()) == ""


def test_back_crisis_only_template(env):
    """Кризисные записи в общий ответ не идут (на них уже ушли контакты помощи): только они — шаблон."""
    adv = held_env(env, ("я " + memory.CRISIS_ROOTS[0],))
    env.clock.t = AT_10
    assert run(env.limit.step()) == "none" and adv.calls == []
    assert env.tg.to(GUEST)[-1]["text"] == access.T_LIMIT_RENEWED and env.limit.held() == []


def test_back_quiet_mode(env):
    """«Не отвечать» — общего ответа нет, только шаблон."""
    from logbot import echo as echo_mod

    adv = held_env(env)
    env.db.set(echo_mod.MODE_KEY, echo_mod.OFF)
    env.clock.t = AT_10
    assert run(env.limit.step()) == "none" and adv.calls == []
    assert env.tg.to(GUEST)[-1]["text"] == access.T_LIMIT_RENEWED


def test_back_limited_to_max(env):
    """Накоплено больше `LIMIT_BACK_MAX` — в модель последние, `total` — сколько всего."""
    from logbot.advisor import LIMIT_BACK_MAX

    adv = held_env(env, [f"запись номер {i}" for i in range(LIMIT_BACK_MAX + 3)])
    env.clock.t = AT_10
    assert run(env.limit.step()) == "answer"
    shown, total, _ = adv.calls[0]
    assert total == LIMIT_BACK_MAX + 3 and len(shown) == LIMIT_BACK_MAX and shown[-1].endswith(str(LIMIT_BACK_MAX + 2))


def test_back_quota_retries_in_hour(env):
    """Кабинет провайдера отказал: ничего не ушло, накопленное ждёт, повтор через час — тогда общий ответ."""
    from logbot.openai_api import ModelQuota

    adv = held_env(env)
    adv.fail = ModelQuota()
    env.clock.t = AT_10
    sent = len(env.tg.to(GUEST))
    assert run(env.limit.step()) == "quota"
    assert len(env.tg.to(GUEST)) == sent and len(env.limit.held()) == 2
    adv.fail = None
    assert run(env.limit.step()) == ""  # раньше часа — нет
    env.clock.t += limits.BACK_RETRY_S
    assert run(env.limit.step()) == "answer" and len(adv.calls) == 1


def test_back_error_sends_template_once(env):
    """Модель упала не из-за кабинета: уходит шаблон «обновился», накопленное очищается, ответ не списан, в журнале
    `limit_back/error`, повтора нет (допущение 8 ТЗ LOG-52)."""
    adv = held_env(env)
    adv.fail = RuntimeError("boom")
    env.clock.t = AT_10
    spent = env.limits.answers_spent(GUEST)
    assert run(env.limit.step()) == "error"
    assert env.tg.to(GUEST)[-1]["text"] == access.T_LIMIT_RENEWED and env.limit.held() == []
    assert env.limits.answers_spent(GUEST) == spent and adv.calls == []
    assert env.events[-1][1:] == ("limit_back", {"outcome": "error"})
    sent = len(env.tg.to(GUEST))
    assert run(env.limit.step()) == "" and len(env.tg.to(GUEST)) == sent


def test_back_after_last_answer_without_messages(env):
    """Лимит кончился на последнем доставленном ответе, а человек больше ничего не присылал (ни резерва, ни полного
    текста): в новом периоде в окне — «лимит ответов обновился», один раз."""
    env.answer(100)
    assert env.control.limit_flags(GUEST, 0)["notified_at"] is None
    env.clock.t = AT_10
    assert run(env.limit.step()) == "none"
    assert env.tg.to(GUEST)[-1]["text"] == access.T_LIMIT_RENEWED
    sent = len(env.tg.to(GUEST))
    assert run(env.limit.step()) == "" and len(env.tg.to(GUEST)) == sent


def test_back_after_usd_cap_without_messages(env):
    """То же, если первым кончился скрытый $-потолок периода."""
    env.spend(env.limits.cap_usd(GUEST))
    assert env.limits.exhausted(GUEST)
    env.clock.t = AT_10
    assert run(env.limit.step()) == "none" and env.tg.to(GUEST)[-1]["text"] == access.T_LIMIT_RENEWED


def test_back_early_on_extend(tmp_path):
    """Ответы вернулись раньше срока (/extend): накопленное есть — сразу общий ответ вместо прежнего текста."""
    from logbot.access import Desk, Gate
    from logbot.metrics import Metrics

    env = Env(tmp_path)
    adv = held_env(env)
    m = Metrics(env.control, b"k" * 32, clock=env.clock)
    desk = Desk(Gate(Addressed(env.tg, env.control.owner_uid), env.control, timezone.utc, m, clock=env.clock),
                env.limits)
    env.limits.row(GUEST)
    word = env.control.limit_word(GUEST, access.new_word)
    run(desk.extend(word))
    assert adv.calls == [(["первая запись", "вторая запись"], 2, access.T_LIMIT_ADDED_BACK)]
    assert access.T_LIMIT_EXTENDED not in [x["text"] for x in env.tg.to(GUEST)] and env.limit.held() == []
    assert run(env.limits.back_early(GUEST)) is False  # накопленного больше нет — вызывающий шлёт свой текст
    env.db.close()
    env.control.close()


def test_back_early_without_held_keeps_old_text(env):
    env.answer(100)
    env.limit.advisor = FakeAdvisor(env)
    env.limits.extend(GUEST)
    assert run(env.limits.back_early(GUEST)) is False and env.limit.advisor.calls == []


def test_promo_back_early_in_box(two_boxes):
    """Промокод вернул ответы, а записи накопились (ответ 3А): подтверждение без «рассказывайте» и сразу один общий
    ответ на накопленное с шапкой `T_LIMIT_ADDED_BACK`; голос при исчерпании не сохранён и в общий ответ не идёт."""
    from logbot import fmt
    from test_isolation import say

    b = two_boxes
    b.control.limit_block(GUEST, b.shared.limits.period(GUEST))
    b.tg.files["V3"] = b"voice"
    run(b.guest.bot.handle_update(say(GUEST, 1, text="Сегодня был длинный день на работе")))
    run(b.guest.bot.handle_update(say(GUEST, 2, voice={"file_id": "V3", "duration": 5})))
    run(b.guest.drain())
    assert len(b.guest.limit.held()) == 1 and b.model.inputs == []
    b.control.promo_create("Vesna7", "vesna7", "", "stock", 10, 0, None, None, False, 1)
    run(b.guest.bot.handle_update(say(GUEST, 3, text="vesna7")))
    run(b.guest.drain())
    run(b.guest.limit.drain())
    texts_ = [m["text"] for m in b.tg.to(GUEST)]
    confirm = access.T_PROMO_STOCK.format(answers=access.answers_text(10))
    assert confirm in texts_ and confirm + access.T_PROMO_GO not in texts_
    assert texts_[-1].startswith(fmt.esc(access.T_LIMIT_ADDED_BACK) + "\n\n")
    assert [k for k, _ in b.model.inputs] == ["respond"] * 2 and "длинный день" in b.model.inputs[1][1]  # отметка просьбы и ответ
    assert b.guest.limit.held() == [] and b.shared.limits.answers_spent(GUEST) == 1


def test_echo_batch_after_last_answer_held(two_boxes):
    """Гонка на последнем ответе: пачка прошла `gate`, пока ответ был, а к отклику Echo его потратил другой путь. Запись
    не выбрасывается: она в накопленном, текст «лимит закончился» уходит один раз, и когда лимит обновится, общий ответ
    (1 ответ) — и на неё (строка `ACK_BUDGET` обещает именно это)."""
    from logbot import echo as echo_mod
    from test_isolation import say

    b = two_boxes
    lim = b.shared.limits
    lim.charge(GUEST, int(lim.answers_left(GUEST)) - 1)  # остался 1 ответ
    run(b.guest.bot.handle_update(say(GUEST, 1, text="Длинная запись про работу и дом, которую надо разобрать")))
    run(b.guest.drain())
    eid = b.guest.db.one("SELECT id FROM entries")["id"]
    assert b.guest.db.get("echo")["ids"] == [eid] and b.guest.limit.held() == []
    lim.charge(GUEST, 1)  # последний ответ ушёл на другой путь (соседняя пачка, разговор)
    b.guest.echo.clock = lambda: time.time() + echo_mod.SILENCE_LONG + 5
    run(b.guest.echo.tick())
    run(b.guest.limit.drain())
    assert b.model.inputs == [] and b.guest.limit.held() == [eid]
    reached = access.T_LIMIT_REACHED.format(**b.guest.limit.renew())
    assert [m["text"] for m in b.tg.to(GUEST)].count(reached) == 1
    # период сменился: общий ответ на накопленное — ровно 1 ответ, запись в нём
    b.control.conn.execute("UPDATE guest_cycle SET anchor_at=? WHERE uid=?", (time.time() - 31 * 86400, GUEST))
    assert lim.period(GUEST) >= 1 and not lim.exhausted(GUEST)
    assert run(b.guest.limit.back()) == "answer"
    assert [k for k, _ in b.model.inputs] == ["respond"] * 2 and "работу и дом" in b.model.inputs[1][1]
    assert b.guest.limit.held() == [] and lim.answers_spent(GUEST) == 1
