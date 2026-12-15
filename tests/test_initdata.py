"""Проверка подписей initData — в initdata.py: hash (ключ от токена бота) и signature (ключ Telegram)."""

import json
from urllib.parse import parse_qsl, urlencode

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fakes import FIRST_NAME, NOW, PRODUCTION_KEY, TOKEN, init_data, telegram_signature

from logbot import initdata, miniapp

BOT_ID = TOKEN.split(":")[0]


def fields(uid, auth=NOW) -> dict:
    """Те же поля, что подписывает `init_data`."""
    return {"auth_date": str(int(auth)), "query_id": "AAHq",
            "user": json.dumps({"id": uid, "first_name": FIRST_NAME}, ensure_ascii=False)}


def user(raw, token=TOKEN, now=NOW):
    return initdata.init_data_user(raw, token, now)


def test_miniapp_reexports_init_data_check():
    assert miniapp.check_init_data is initdata.check_init_data
    assert initdata.INIT_DATA_TTL == 24 * 3600 and initdata.FUTURE_SKEW == 60


def test_init_data_user_any_signed_uid():
    """LOG-26: `init_data_user` — id любого человека с валидной подписью; `check_init_data` — только заданный."""
    assert user(init_data(uid=222)) == 222
    assert initdata.check_init_data(init_data(uid=222), TOKEN, 111, NOW) is None
    assert initdata.check_init_data(init_data(uid=222), TOKEN, 222, NOW) == 222
    assert user(init_data(uid=222), "OTHER") is None
    assert user(init_data(uid="222")) is None  # id не целое
    assert user(init_data(uid=True)) is None
    assert user(None) is None


def test_production_key_from_telegram_docs():
    """Ключ — Production со страницы https://core.telegram.org/bots/webapps; ключ тестовой среды — не он."""
    assert PRODUCTION_KEY.hex() == "e7bf03a2fa4602af4580703d88dda5bb59f32ed8b02a56c187fe7d34caed242d"


def test_test_key_refused_by_production_key(monkeypatch):
    """Подпись тестовой парой проходит только потому, что тесты подставили свой ключ."""
    monkeypatch.setattr(initdata, "TELEGRAM_PUBLIC_KEY", PRODUCTION_KEY)
    assert user(init_data(uid=222)) is None


def test_valid_hash_is_not_enough():
    """Всё, что можно собрать, зная токен бота: `hash` верный, подписи Telegram нет или она чужая."""
    own = Ed25519PrivateKey.from_private_bytes(b"k" * 32)
    good = telegram_signature(fields(222), BOT_ID)
    for signature in (None, "", "sig", "A" * 86, good[:-1], good + "A", "!" + good, good + "=", " " + good,
                      good + "\n",
                      telegram_signature(fields(222), BOT_ID, key=own),       # подписано своим ключом
                      telegram_signature(fields(222), "1002"),                # настоящая, но для другого бота
                      telegram_signature(fields(111), BOT_ID),                # настоящая, но от другого человека
                      telegram_signature(fields(222, NOW - 60), BOT_ID)):     # настоящая, но с другим временем
        assert user(init_data(uid=222, signature=signature)) is None, signature
    assert user(init_data(uid=222, signature=good)) == 222
    assert user(init_data(uid=222, signature=good + "==")) == 222  # base64url с дополнением — та же подпись


def test_signature_is_not_enough_without_hash():
    raw = dict(parse_qsl(init_data(uid=222)))
    for value in (None, "", "0" * 64):
        bad = {k: v for k, v in raw.items() if k != "hash"} | ({} if value is None else {"hash": value})
        assert user(urlencode(bad)) is None


def test_changed_user_refused():
    """`user` подменён: и без пересчёта `hash`, и с пересчётом под чужую настоящую подпись."""
    other = fields(111)["user"]
    assert user(init_data(uid=222, tamper={"user": other})) is None
    assert user(init_data(uid=111, signature=telegram_signature(fields(222), BOT_ID))) is None


def test_extra_signed_fields_accepted():
    """Новые поля Telegram входят в обе подписи; поле, добавленное после подписи, — отказ."""
    extra = {"chat_instance": "81", "chat_type": "private", "start_param": "move"}
    assert user(init_data(uid=222, extra=extra)) == 222
    assert user(init_data(uid=222, extra=extra, signature=telegram_signature(fields(222), BOT_ID))) is None


def test_auth_date_window():
    for delta, ok in ((-24 * 3600, True), (-24 * 3600 - 1, False), (60, True), (61, False)):
        assert (user(init_data(uid=222, auth=NOW + delta)) == 222) is ok, delta


@pytest.mark.parametrize("key", ["auth_date", "user", "hash", "signature", "query_id"])
def test_repeated_key_refused(key):
    raw = init_data(uid=222)
    value = dict(parse_qsl(raw))[key]
    assert user(raw + "&" + urlencode({key: value})) is None
    assert user(urlencode({key: value}) + "&" + raw) is None


@pytest.mark.parametrize("token", ["TEST-TOKEN", ":TEST", "", "x1:TEST", "1001 :TEST", "\u0661:TEST"],
                         ids=["no_colon", "empty_id", "empty", "letter", "space", "not_ascii_digit"])
def test_token_without_bot_id_refused(token):
    """`bot_id` берётся из токена; токен другого вида — отказ, а не проверка без привязки к боту."""
    assert user(init_data(uid=222, token=token or TOKEN), token) is None


@pytest.mark.parametrize("rest", ["value_newline", "key_equals"])
def test_signed_text_has_one_reading(rest):
    """Подписанные байты нельзя прочитать вторым способом: перевод строки внутри значения и «=» в имени поля —
    отказ, хотя строка проверки у обоих прочтений одна."""
    victim, own = json.dumps({"id": 111}), json.dumps({"id": 222, "first_name": "a=b"})
    base = {"auth_date": str(int(NOW)), "query_id": "AAHq"}
    if rest == "value_newline":
        signed = base | {"start_param": f"x\nuser={victim}\nuserz=1", "user": own}
        second = {"start_param": "x", "user": victim, "userz": f"1\nuser={own}"}
    else:
        signed = base | {"start_param": f"x\nuser={victim}", "user": own}
        head, _, tail = own.partition("=")
        second = {"start_param": "x", "user": victim, f"user={head}": tail}
    signature = telegram_signature(signed, BOT_ID)
    assert signature == telegram_signature(base | second, BOT_ID)  # байты одни и те же
    assert user(init_data(extra=second, signature=signature)) is None
