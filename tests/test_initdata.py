"""miniapp.py разделён: проверка подписи initData — в initdata.py, старое имя из miniapp — тот же объект."""

from logbot import initdata, miniapp


def test_reexport_same_object():
    assert miniapp.check_init_data is initdata.check_init_data
    assert initdata.INIT_DATA_TTL == 24 * 3600 and initdata.FUTURE_SKEW == 60


def test_init_data_user_any_signed_uid():
    """LOG-26: `init_data_user` — id любого человека с валидной подписью; `check_init_data` — только заданный."""
    from fakes import NOW, TOKEN, init_data

    assert initdata.init_data_user(init_data(uid=222), TOKEN, NOW) == 222
    assert initdata.check_init_data(init_data(uid=222), TOKEN, 111, NOW) is None
    assert initdata.check_init_data(init_data(uid=222), TOKEN, 222, NOW) == 222
    assert initdata.init_data_user(init_data(uid=222), "OTHER", NOW) is None
    assert initdata.init_data_user(init_data(uid=222, auth=NOW - 25 * 3600), TOKEN, NOW) is None
    assert initdata.init_data_user(init_data(uid="222"), TOKEN, NOW) is None  # id не целое
    assert initdata.init_data_user(init_data(uid=True), TOKEN, NOW) is None
    assert initdata.init_data_user(None, TOKEN, NOW) is None
