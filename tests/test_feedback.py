"""LOG-26 этап 12: запрос отзыва — вопрос гостям, перехват ответа до ящика, расшифровка за счёт пула гостей, ответ
владельцу без ника и id, сроки хранения. Тексты — заглушки ядра (`feedback.T_*`), формулировки проверяет закрытый
`tests/test_texts.py`."""

import ast
import logging
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from fakes import Clock, FakeTelegram, ready_guest, run
from logbot import feedback as fb
from logbot import openai_api
from logbot.control import GONE_UID, Control
from logbot.limits import Limits
from logbot.metrics import ANON_WHO, Metrics
from logbot.telegram import Addressed, ForeignChat, Scoped

OWNER, A, B, C = 111, 222, 333, 444
TZ = ZoneInfo("Europe/Nicosia")


class Env:
    def __init__(self, tmp_path):
        self.clock = Clock(datetime(2026, 12, 13, 14, 5, tzinfo=TZ).timestamp())
        self.tg = FakeTelegram()
        self.control = Control(tmp_path / "control.db", clock=self.clock)
        self.control.admins_seed(OWNER, "")  # LOG-40: OWNER_TELEGRAM_ID — только роль админа
        self.control.set_stop(False)  # по умолчанию стоп включён: голос не расшифровывался бы
        for uid in (A, B, C):
            ready_guest(self.control, uid)
        self.limits = Limits(self.control, clock=self.clock)
        self.metrics = Metrics(self.control, b"k" * 32, clock=self.clock)
        self.usage: list[tuple] = []
        self.transcribed: list[bytes] = []
        self.reply_text = "расшифровка ответа"
        self.fail: Exception | None = None
        self.tmp = tmp_path / "feedback-tmp"
        self.fb = self.make()
        self.n = 0

    def make(self, transcribe=True):
        return fb.Feedback(Addressed(self.tg, self.control.owner_uid), self.control, self.limits,
                           transcribe=self.transcribe if transcribe else None,
                           record_usage=lambda *a: self.usage.append(a), metrics=self.metrics, tmp_dir=self.tmp,
                           owner_tz=TZ, clock=self.clock)

    async def transcribe(self, path: Path, on_usage):
        assert path.parent == self.tmp and path.exists()
        self.transcribed.append(path.read_bytes())
        if self.fail is not None:
            raise self.fail
        on_usage({"seconds": 60})
        return self.reply_text

    def ask(self, uids=(A, B, C), text="Как вам vetka?") -> int:
        rid = self.control.feedback_create(text, "all", len(uids), self.clock() + fb.ACCEPT_DAYS * 86400)
        client = Scoped(self.tg, lambda: set(self.control.ready_guests()))
        run(fb.send_questions(client, self.control, rid, list(uids), text, self.metrics))
        return rid

    def question_id(self, uid) -> int:
        return [m for m in self.tg.to(uid) if m["reply_markup"] and "inline_keyboard" in m["reply_markup"]][-1][
            "message_id"]

    def upd(self, uid, **kw) -> dict:
        self.n += 1
        return {"update_id": self.n, "message": {"message_id": 5000 + self.n, "date": int(self.clock()),
                                                  "from": {"id": uid, "is_bot": False},
                                                  "chat": {"id": uid, "type": "private"}, **kw}}

    def cb(self, uid, data) -> dict:
        self.n += 1
        return {"update_id": self.n, "callback_query": {"id": f"cb{self.n}", "data": data,
                                                         "from": {"id": uid, "is_bot": False},
                                                         "message": {"message_id": 1, "chat": {"id": uid,
                                                                                               "type": "private"}}}}

    def reply(self, uid, mid, **kw) -> dict:
        return self.upd(uid, reply_to_message={"message_id": mid}, **kw)

    def go(self, upd) -> bool:
        claimed = self.fb.claims(upd)
        if claimed:
            run(self.fb.handle(upd))
        return claimed

    def voice(self, uid, data=b"ogg", duration=30, **kw) -> dict:
        fid = f"V{self.n + 1}"
        self.tg.files[fid] = data
        return self.upd(uid, voice={"file_id": fid, "duration": duration, "file_size": len(data)}, **kw)

    def texts(self, uid) -> list[str]:
        return [m["text"] for m in self.tg.to(uid)]


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.control.close()


# --- вопрос ------------------------------------------------------------------------------------------------------

def test_question_has_two_buttons(env):
    rid = env.ask()
    for uid in (A, B, C):
        (m,) = env.tg.to(uid)
        assert m["text"] == fb.question_text("Как вам vetka?")
        assert m["reply_markup"]["inline_keyboard"] == [[
            {"text": fb.T_FB_BTN_ANSWER, "callback_data": f"fb:a:{rid}"},
            {"text": fb.T_FB_BTN_DECLINE, "callback_data": f"fb:n:{rid}"}]]
        assert env.control.feedback_ask_of(rid, uid)["message_id"] == m["message_id"]
    assert env.tg.to(OWNER) == []
    req = env.control.feedback_request(rid)
    assert (req["sent"], req["blocked"], req["failed"]) == (3, 0, 0)


def test_send_counts_blocked_and_foreign(env):
    env.tg.blocked.add(B)
    rid = env.ask(uids=(A, B, OWNER))  # владелец в списке по ошибке — ограничитель рассылки не пускает
    req = env.control.feedback_request(rid)
    assert (req["sent"], req["blocked"], req["failed"]) == (1, 1, 1) and env.tg.to(OWNER) == []
    assert env.control.feedback_ask_of(rid, B) is None and env.control.feedback_ask_of(rid, OWNER) is None


def test_rejects_raw_client(tmp_path):
    c = Control(tmp_path / "c.db")
    with pytest.raises(TypeError):
        fb.Feedback(FakeTelegram(), c, Limits(c))
    c.close()


def test_feedback_addressing(env):
    """Ответ — только отправителю апдейта; вне блока — только владелец; третьему — `ForeignChat`."""
    async def go():
        with env.fb.tg.to(A):
            await env.fb.tg.send_message(A, "x")
            with pytest.raises(ForeignChat):
                await env.fb.tg.send_message(B, "x")
        with pytest.raises(ForeignChat):
            await env.fb.tg.send_message(A, "x")
        await env.fb.tg.send_message(OWNER, "x")

    run(go())
    assert env.tg.to(B) == []


# --- перехват ----------------------------------------------------------------------------------------------------

def test_claims_window(env):
    rid = env.ask()
    assert not env.fb.claims(env.upd(A, text="просто запись"))  # окна нет — в ящик
    assert env.go(env.cb(A, f"fb:a:{rid}"))
    assert env.fb.claims(env.upd(A, text="ответ"))
    assert env.fb.claims(env.voice(A))
    assert not env.fb.claims(env.upd(A, photo=[{"file_id": "P"}]))  # фото в окне не ответ
    assert not env.fb.claims(env.upd(A, text="/forget")) and not env.fb.claims(env.upd(A, text="/sos"))
    assert not env.fb.claims(env.upd(B, text="ответ"))  # окно у A, не у B


def test_claims_reply_to_question_and_prompt(env):
    rid = env.ask()
    qid = env.question_id(A)
    assert env.fb.claims(env.reply(A, qid, text="ответ на вопрос"))
    assert env.fb.claims(env.reply(A, qid, photo=[{"file_id": "P"}]))  # reply — при любом типе
    assert not env.fb.claims(env.reply(B, qid, text="чужой id сообщения"))
    assert not env.fb.claims(env.reply(A, 99999, text="reply на другое"))
    env.go(env.cb(A, f"fb:a:{rid}"))
    pid = env.tg.to(A)[-1]["message_id"]
    assert env.fb.claims(env.reply(A, pid, text="ответ на подсказку"))


def test_after_window_goes_to_box(env):
    rid = env.ask()
    env.go(env.cb(A, f"fb:a:{rid}"))
    env.clock.advance(fb.ANSWER_WINDOW + 1)
    assert not env.fb.claims(env.upd(A, text="уже запись дневника"))
    assert env.fb.claims(env.reply(A, env.question_id(A), text="но reply ещё ответ"))


def test_answer_closes_window(env):
    rid = env.ask()
    env.go(env.cb(A, f"fb:a:{rid}"))
    assert env.go(env.upd(A, text="ответ"))
    assert not env.fb.claims(env.upd(A, text="следующее — в дневник"))


def test_admin_claimed_like_guest(env):
    """LOG-40: админ (OWNER_TELEGRAM_ID) отвечает на вопрос отзыва, как любой гость: особого исключения нет."""
    rid = env.ask()
    env.control.feedback_sent(rid, OWNER, 77)
    assert env.fb.claims(env.reply(OWNER, 77, text="x")) and env.fb.claims(env.cb(OWNER, f"fb:a:{rid}"))


def test_erase_pending_not_claimed(env):
    rid = env.ask()
    qid = env.question_id(A)
    env.control.erase_request(A)
    assert not env.fb.claims(env.reply(A, qid, text="ответ"))  # в шлюз, к экрану удаления
    assert env.go(env.cb(A, f"fb:a:{rid}"))
    assert env.tg.answers[-1]["text"] == fb.T_FB_CLOSED and env.control.feedback_ask_of(rid, A)["prompt_id"] is None


def test_groups_and_bots_not_claimed(env):
    env.ask()
    upd = env.reply(A, env.question_id(A), text="x")
    upd["message"]["chat"] = {"id": -100, "type": "group"}
    assert not env.fb.claims(upd)
    assert not env.fb.claims({"update_id": 1, "edited_message": {}}) and not env.fb.claims("x")


# --- кнопки --------------------------------------------------------------------------------------------------------

def test_answer_button_sends_force_reply(env):
    rid = env.ask()
    env.go(env.cb(A, f"fb:a:{rid}"))
    prompt = env.tg.to(A)[-1]
    assert prompt["reply_markup"] == {"force_reply": True, "input_field_placeholder": fb.T_FB_PLACEHOLDER}
    assert prompt["reply_to"] == env.question_id(A)
    assert prompt["text"] == fb.T_FB_PROMPT.format(minutes=15, date="20 декабря")
    ask = env.control.feedback_ask_of(rid, A)
    assert ask["prompt_id"] == prompt["message_id"] and ask["wait_until"] == env.clock() + fb.ANSWER_WINDOW
    assert env.tg.answers[-1]["text"] == ""


def test_decline_then_answer(env, caplog):
    rid = env.ask()
    with caplog.at_level(logging.INFO):
        env.go(env.cb(A, f"fb:n:{rid}"))
    assert env.control.feedback_ask_of(rid, A)["status"] == "declined"
    assert env.texts(A)[-1] == fb.T_FB_DECLINED.format(date="20 декабря") and env.tg.to(OWNER) == []
    assert "feedback: declined" in caplog.text
    env.go(env.reply(A, env.question_id(A), text="передумала, отвечаю"))
    assert env.control.feedback_ask_of(rid, A)["status"] == "answered"
    assert [a["answer"] for a in env.control.feedback_answers(rid)] == ["передумала, отвечаю"]


def test_bad_or_unknown_callback(env):
    env.ask()
    for data in ("fb:x:1", "fb:a:abc", "fb:a:999", "fb:"):
        assert env.go(env.cb(A, data))
        assert env.tg.answers[-1]["text"] == fb.T_FB_CLOSED


# --- ответ текстом -----------------------------------------------------------------------------------------------

def test_text_answer_saved_and_thanked(env):
    rid = env.ask()
    env.go(env.reply(A, env.question_id(A), text="  Нравится\x07, но\nмедленно  "))
    assert [a["answer"] for a in env.control.feedback_answers(rid)] == ["Нравится, но\nмедленно"]
    assert env.texts(A)[-1] == fb.T_FB_THANKS


def test_last_answer_replaces(env):
    rid = env.ask()
    qid = env.question_id(A)
    env.go(env.reply(A, qid, text="первый"))
    env.go(env.reply(A, qid, text="второй"))
    assert [a["answer"] for a in env.control.feedback_answers(rid)] == ["второй"]


def test_answer_trimmed(env):
    rid = env.ask()
    env.go(env.reply(A, env.question_id(A), text="я" * (fb.ANSWER_MAX + 50)))
    assert len(env.control.feedback_answers(rid)[0]["answer"]) == fb.ANSWER_MAX


def test_answer_stored_day_only(env):
    rid = env.ask()
    env.go(env.reply(A, env.question_id(A), text="ответ"))
    row = env.control.conn.execute("SELECT * FROM feedback_asks WHERE request_id=? AND uid=?", (rid, A)).fetchone()
    assert row["answered_on"] == "2026-12-13" and env.control.feedback_answers(rid)[0]["answered_on"] == "2026-12-13"
    assert not any(isinstance(v, float) and abs(v - env.clock()) < 86400 for v in tuple(row))  # точного времени нет


def test_other_type_in_reply(env):
    rid = env.ask()
    env.go(env.reply(A, env.question_id(A), photo=[{"file_id": "P"}]))
    assert env.texts(A)[-1] == fb.T_FB_VOICE_OR_TEXT and env.control.feedback_answers(rid) == []


def test_closed_request_refuses(env):
    rid = env.ask()
    qid = env.question_id(A)
    env.clock.advance(fb.ACCEPT_DAYS * 86400 + 1)
    assert env.go(env.reply(A, qid, text="поздно"))
    assert env.texts(A)[-1] == fb.T_FB_CLOSED and env.control.feedback_answers(rid) == []
    env.go(env.cb(A, f"fb:a:{rid}"))
    assert env.tg.answers[-1]["text"] == fb.T_FB_CLOSED and env.tg.to(OWNER) == []


def test_stop_after_send_voice_refused_text_ok(env):
    rid = env.ask()
    qid = env.question_id(A)
    env.control.set_stop(True)
    env.go(env.reply(A, qid, **env.voice(A)["message"]))
    assert env.texts(A)[-1] == fb.T_FB_VOICE_STOPPED and env.transcribed == [] and env.usage == []
    env.go(env.reply(A, qid, text="текстом можно"))
    assert [a["answer"] for a in env.control.feedback_answers(rid)] == ["текстом можно"]


# --- ответ голосом -------------------------------------------------------------------------------------------------

def _voice_reply(env, uid=A, **kw):
    v = env.voice(uid, **kw)["message"]
    return env.reply(uid, env.question_id(uid), voice=v["voice"])


def test_voice_answer_transcribed(env):
    rid = env.ask()
    env.go(_voice_reply(env, data=b"voice-bytes"))
    assert env.transcribed == [b"voice-bytes"]
    assert [a["answer"] for a in env.control.feedback_answers(rid)] == ["расшифровка ответа"]
    assert list(env.tmp.iterdir()) == []  # временный файл удалён


def test_voice_charges_pool_not_guest(env):
    env.ask()
    env.go(_voice_reply(env))
    usd = 60 / 60 * openai_api.TRANSCRIBE_USD_PER_MIN
    month = env.limits.month()
    assert env.control.spend_of(GONE_UID, month) == pytest.approx(usd)
    assert env.control.spend_of(A, month) == 0.0 and env.control.limit_peek(A) is None
    assert env.limits.pool_spent() == pytest.approx(usd) and env.control.spenders(month) == 0


def test_usage_row_feedback_task(env):
    env.ask()
    env.go(_voice_reply(env))
    ((task, model, usage, usd, ms, status),) = env.usage
    assert (task, model, usage, status) == ("feedback_transcribe", "gpt-transcribe", {"seconds": 60}, "ok")
    assert usd == pytest.approx(openai_api.TRANSCRIBE_USD_PER_MIN) and ms >= 0


def test_pool_threshold_does_not_stop_voice(env):
    """LOG-51 (ответ 1Б): общий порог трат голос отзыва не останавливает — расшифровка идёт, трата в общей сумме."""
    env.ask()
    env.control.spend_add(GONE_UID, env.limits.month(), env.limits.pool_warn() + 1)
    env.go(_voice_reply(env))
    assert env.transcribed and not hasattr(fb, "T_FB_VOICE_POOL")


def test_voice_too_long(env):
    env.ask()
    env.go(_voice_reply(env, duration=fb.VOICE_MAX + 1))
    assert env.texts(A)[-1] == fb.T_FB_VOICE_LONG.format(minutes=10) and env.transcribed == []


def test_voice_without_key(env):
    rid = env.ask()
    env.fb = env.make(transcribe=False)
    env.go(_voice_reply(env))
    assert env.texts(A)[-1] == fb.T_FB_VOICE_FAILED and env.control.feedback_answers(rid) == []


@pytest.mark.parametrize("reply_text,fail", [("", None), ("  ", None), (None, RuntimeError("HTTP 500"))])
def test_voice_failure_nothing_saved_file_removed(env, reply_text, fail):
    rid = env.ask()
    env.reply_text, env.fail = reply_text, fail
    env.go(_voice_reply(env))
    assert env.texts(A)[-1] == fb.T_FB_VOICE_FAILED and env.control.feedback_answers(rid) == []
    assert list(env.tmp.iterdir()) == [] and env.tg.to(OWNER) == []
    assert env.usage and env.usage[-1][-1] == ("error" if fail else "ok")


def test_download_failure_file_removed(env):
    env.ask()
    upd = _voice_reply(env)
    env.tg.files.clear()  # Telegram не отдал файл
    env.go(upd)
    assert env.texts(A)[-1] == fb.T_FB_VOICE_FAILED and list(env.tmp.iterdir()) == [] and env.transcribed == []


def test_tmp_leftovers_cleared_on_start(env):
    (env.tmp / "old.ogg").write_bytes(b"x")
    env.make()
    assert list(env.tmp.iterdir()) == [] and oct(env.tmp.stat().st_mode & 0o777) == "0o700"


# --- владелец -----------------------------------------------------------------------------------------------------

def test_owner_notify_no_text_no_nick_no_id(env):
    rid = env.ask()
    env.go(env.reply(A, env.question_id(A), text="секретный ответ"))
    (m,) = env.tg.to(OWNER)
    assert m["text"] == fb.OWNER_NOTIFY.format(n=rid)
    assert "секретный" not in m["text"] and str(A) not in m["text"] and m["reply_markup"] is None


def test_owner_notified_every_answer(env):
    rid = env.ask()
    qid = env.question_id(A)
    env.go(env.reply(A, qid, text="первый"))
    env.go(env.reply(A, qid, text="замена"))
    env.go(env.cb(B, f"fb:n:{rid}"))  # отказ — не ответ
    assert len(env.tg.to(OWNER)) == 2


# --- метрики, журнал, сроки ------------------------------------------------------------------------------------------

def test_metrics_anonymous(env):
    rid = env.ask()
    qid = env.question_id(A)
    env.go(env.reply(A, qid, text="один"))
    env.go(env.reply(A, qid, text="два"))
    rows = [dict(r) for r in env.control.conn.execute("SELECT who, hour_bucket, kind, props FROM events")]
    assert sorted(r["kind"] for r in rows) == ["feedback_answered"] + ["feedback_sent"] * 3
    assert all(r["who"] == ANON_WHO and r["hour_bucket"] == "unknown" and r["props"] == "{}" for r in rows)
    assert rid


def test_journal_no_ids_no_text(env, caplog):
    with caplog.at_level(logging.INFO):
        rid = env.ask()
        env.go(env.cb(A, f"fb:a:{rid}"))
        env.go(env.upd(A, text="Секретный ответ"))
        env.go(_voice_reply(env, uid=B))
        env.control.set_stop(True)
        env.go(_voice_reply(env, uid=C))
    logs = caplog.text
    assert "feedback: answer saved" in logs and "feedback: voice refused stopped" in logs
    for secret in (str(A), str(B), str(C), "Секретный", "расшифровка", "Как вам"):
        assert secret not in logs, secret
    assert f"№{rid}" not in logs and f" {rid}\n" not in logs


def test_purge_answers_after_30_days(env):
    rid = env.ask()
    env.go(env.reply(A, env.question_id(A), text="ответ"))
    env.clock.advance(fb.KEEP_DAYS * 86400 - 3600)
    run(env.fb.purge())
    assert len(env.control.feedback_answers(rid)) == 1
    env.clock.advance(2 * 86400)
    run(env.fb.purge())
    assert env.control.feedback_answers(rid) == [] and env.control.feedback_request(rid) is not None
    env.clock.advance(fb.ACCEPT_DAYS * 86400)
    run(env.fb.purge())
    assert env.control.feedback_request(rid) is None
    assert not env.fb.claims(env.reply(A, 1001, text="reply на стёртый вопрос — в дневник"))
    spec = env.fb.loop_spec()
    assert (spec.name, spec.interval) == ("feedback", fb.PURGE_EVERY)


def test_question_max_fits_telegram():
    assert len(fb.question_text("я" * fb.QUESTION_MAX)) == 4096


def test_no_diary_imports():
    """У модуля отзывов нет путей к дневнику, базе ящика, очереди на Диск, Диску, памяти и портрету."""
    tree = ast.parse(Path(fb.__file__).read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names.add((node.module or "").split(".")[-1])
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.Import):
            names |= {a.name.split(".")[-1] for a in node.names}
    banned = {"db", "diary", "outbox", "gdrive", "memory", "portrait", "intake", "bot", "search", "Db", "Outbox"}
    assert not names & banned, names & banned
