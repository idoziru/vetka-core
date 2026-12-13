"""LOG-39: проверочная страница Google Picker — есть только с ключом, ничего лишнего не отдаёт."""

import json

from aiohttp import web

from logbot import pickertest

from fakes import run
from webenv import client_for

CLIENT = "4242-abcdef.apps.googleusercontent.com"


def _get(app, path):
    async def go():
        c = await client_for(app)
        try:
            r = await c.get(path)
            return r.status, dict(r.headers), await r.text()
        finally:
            await c.close()
    return run(go())


def test_app_id_is_project_number():
    assert pickertest.app_id(CLIENT) == "4242"
    assert pickertest.app_id("not-a-number.apps.googleusercontent.com") == ""
    assert pickertest.app_id("") == ""


def test_no_route_without_key_or_client():
    for key, client in (("", CLIENT), ("K", ""), ("K", "abc-def.apps.googleusercontent.com")):
        app = web.Application()
        assert pickertest.add_routes(app, key, client) is False
        assert _get(app, pickertest.ROUTE)[0] == 404


def test_page_has_config_scope_and_csp():
    app = web.Application()
    assert pickertest.add_routes(app, "PICKER-KEY", CLIENT) is True
    status, headers, text = _get(app, pickertest.ROUTE)
    assert status == 200 and headers["Cache-Control"] == "no-store"
    csp = headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in csp and "https://docs.google.com" in csp
    raw = text.split("const CFG = ", 1)[1].split(";\n", 1)[0]
    assert json.loads(raw) == {"apiKey": "PICKER-KEY", "clientId": CLIENT, "appId": "4242",
                               "scope": "https://www.googleapis.com/auth/drive.file"}
    assert "drive.readonly" not in text and "auth/drive\"" not in text  # только drive.file


def test_config_value_cannot_close_script_tag():
    text = pickertest.page("</script><b>x", CLIENT)
    assert "</script><b>x" not in text and "<\\/script><b>x" in text
