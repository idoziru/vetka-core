"""LOG-26 этап 8: подпись Telegram Login Widget (секрет SHA256(токен)), срок, повтор ключа, формат id."""

import hashlib
import hmac

from logbot.loginwidget import LOGIN_TTL, check_login

TOKEN = "123:TEST-TOKEN"
NOW = 1_765_000_000


def signed(fields: dict, token: str = TOKEN) -> dict:
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hashlib.sha256(token.encode()).digest()
    return {**fields, "hash": hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()}


def base(**over) -> dict:
    return {"id": 111, "first_name": "Test", "username": "owner_nick", "auth_date": NOW, **over}


def test_valid_signature():
    assert check_login(signed(base()), TOKEN, NOW) == 111
    assert check_login(list(signed(base()).items()), TOKEN, NOW + LOGIN_TTL) == 111  # пары из JSON


def test_foreign_token():
    assert check_login(signed(base(), "999:OTHER"), TOKEN, NOW) is None


def test_webappdata_key_rejected():
    """Подпись по ключу мини-приложения (HMAC("WebAppData", токен)) для Login Widget не подходит."""
    fields = base()
    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    assert check_login(fields, TOKEN, NOW) is None


def test_changed_field():
    f = signed(base())
    f["id"] = 112
    assert check_login(f, TOKEN, NOW) is None


def test_expired_and_future():
    assert check_login(signed(base()), TOKEN, NOW + LOGIN_TTL + 1) is None
    assert check_login(signed(base(auth_date=NOW + 61)), TOKEN, NOW) is None
    assert check_login(signed(base(auth_date=NOW + 60)), TOKEN, NOW) == 111


def test_repeated_key():
    pairs = list(signed(base()).items()) + [("id", 222)]
    assert check_login(pairs, TOKEN, NOW) is None


def test_no_hash_and_no_token():
    assert check_login(base(), TOKEN, NOW) is None
    assert check_login(signed(base()), "", NOW) is None


def test_bad_id_and_values():
    assert check_login(signed(base(id="11a")), TOKEN, NOW) is None
    assert check_login(signed(base(id="-5")), TOKEN, NOW) is None
    assert check_login({**signed(base()), "extra": {"a": 1}}, TOKEN, NOW) is None
    assert check_login({**signed(base()), "flag": True}, TOKEN, NOW) is None
    assert check_login("id=111", TOKEN, NOW) is None
    assert check_login(signed(base(auth_date="soon")), TOKEN, NOW) is None
