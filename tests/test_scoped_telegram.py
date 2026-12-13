"""LOG-26 этап 11: ограничители клиента Telegram `Scoped` и `Addressed` — чужой адресат не уходит в сеть."""

import asyncio
import logging

import pytest

from fakes import FakeTelegram, run
from logbot.telegram import CHAT_METHODS, FREE_METHODS, Addressed, ForeignChat, Scoped, TelegramError

OWNER, A, B = 111, 500, 600


def test_scoped_allows_listed_chat():
    tg = FakeTelegram()
    s = Scoped(tg, {A})
    run(s.send_message(A, "hi"))
    run(s.set_chat_menu_button(A, "menu", "https://x.example/app"))
    assert [m["chat_id"] for m in tg.sent] == [A] and tg.menu[0]["chat_id"] == A


@pytest.mark.parametrize("method", CHAT_METHODS)
def test_scoped_blocks_foreign_chat_every_method(method, caplog):
    tg = FakeTelegram()
    s = Scoped(tg, {A})
    calls = []

    async def spy(*args, **kwargs):
        calls.append(args)

    setattr(tg, method, spy)
    with caplog.at_level(logging.ERROR), pytest.raises(ForeignChat):
        run(getattr(s, method)(B, "secret-text", "x"))
    assert calls == []  # в сеть (в клиент) ничего не ушло
    assert method in caplog.text and str(B) not in caplog.text and "secret-text" not in caplog.text


def test_foreign_chat_is_telegram_error():
    """Вызывающий код ловит `TelegramError` как сбой отправки и продолжает работу."""
    assert issubclass(ForeignChat, TelegramError)


def test_scoped_rejects_non_int_and_none():
    tg = FakeTelegram()
    s = Scoped(tg, {A, None})
    for bad in (None, str(A), float(A), True):
        with pytest.raises(ForeignChat):
            run(s.send_message(bad, "x"))
    assert tg.sent == []


def test_scoped_free_methods_pass():
    tg = FakeTelegram()
    s = Scoped(tg, set())
    run(s.answer_callback("cb1", "ok"))
    assert tg.answers and set(FREE_METHODS) == {"answer_callback", "download_to"}


@pytest.mark.parametrize("name", ["call", "get_updates", "delete_webhook", "send_document", "session", "base"])
def test_scoped_unknown_or_raw_methods_unavailable(name):
    s = Scoped(FakeTelegram(), {A})
    with pytest.raises(AttributeError):
        getattr(s, name)


def test_scoped_set_is_live():
    """Набор считается при каждой отправке: владелец сменился — новый адресат разрешён."""
    tg, allowed = FakeTelegram(), {A}
    s = Scoped(tg, lambda: allowed)
    run(s.send_message(A, "1"))
    allowed = {B}
    run(s.send_message(B, "2"))
    with pytest.raises(ForeignChat):
        run(s.send_message(A, "3"))
    assert [m["chat_id"] for m in tg.sent] == [A, B]


def test_nested_guard_unwraps():
    """Ограничитель поверх ограничителя не складывает наборы: действует только внешний."""
    tg = FakeTelegram()
    outer = Scoped(Scoped(tg, {A}), {B})
    run(outer.send_message(B, "x"))
    with pytest.raises(ForeignChat):
        run(outer.send_message(A, "x"))
    assert [m["chat_id"] for m in tg.sent] == [B]


def test_addressed_owner_only_outside_block():
    tg = FakeTelegram()
    out = Addressed(tg, lambda: OWNER)
    run(out.send_message(OWNER, "x"))
    with pytest.raises(ForeignChat):
        run(out.send_message(A, "x"))
    with out.to(A):
        run(out.send_message(A, "y"))
        run(out.send_message(OWNER, "z"))
        with pytest.raises(ForeignChat):
            run(out.send_message(B, "x"))
    with pytest.raises(ForeignChat):
        run(out.send_message(A, "x"))
    assert [m["chat_id"] for m in tg.sent] == [OWNER, A, OWNER]


def test_addressed_without_owner():
    """Владельца ещё нет в control.db — вне блока не разрешён никто."""
    out = Addressed(FakeTelegram(), lambda: None)
    with pytest.raises(ForeignChat):
        run(out.send_message(OWNER, "x"))


def test_addressed_several_addressees():
    """Этап 7 + 11: действие передачи близким — человек и его близкий; блоки вкладываются и восстанавливаются."""
    tg = FakeTelegram()
    out = Addressed(tg, lambda: None)
    with out.to(A, B):
        run(out.send_message(A, "x"))
        run(out.send_chat_action(B))
        with out.to(A):
            with pytest.raises(ForeignChat):
                run(out.send_message(B, "x"))
        run(out.send_message(B, "y"))
        with pytest.raises(ForeignChat):
            run(out.send_message(OWNER, "x"))
    assert [m["chat_id"] for m in tg.sent] == [A, B] and [a["chat_id"] for a in tg.actions] == [B]


def test_addressed_parallel_tasks_isolated():
    """Два параллельных обработчика не видят адресатов друг друга (contextvars)."""
    tg = FakeTelegram()
    out = Addressed(tg, lambda: OWNER)
    errors = {}

    async def handler(me, other):
        with out.to(me):
            await asyncio.sleep(0.01)
            await out.send_message(me, "mine")
            await asyncio.sleep(0.01)
            try:
                await out.send_message(other, "theirs")
            except ForeignChat:
                errors[me] = True

    async def main():
        await asyncio.gather(handler(A, B), handler(B, A))

    run(main())
    assert errors == {A: True, B: True}
    assert sorted(m["chat_id"] for m in tg.sent) == [A, B]
