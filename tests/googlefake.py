"""Подставной Google для тестов LOG-26 этапа 3: OAuth (token, revoke) и Drive v3 (метаданные, выгрузка) в памяти.

Живой Google в тестах не вызывается: адреса API — поля `Config` (`google_*`), их направляют сюда. Записывает каждый
запрос (`requests`: метод, путь, query, uid по токену) — по ним тесты проверяют, что содержимое с Диска не читается
(`alt=media`, `export`) и что токен одного человека не попадает в запросы другого. LOG-39: исключение — файлы,
выбранные человеком в Picker (`add_picked`): их метаданные, содержимое и экспорт Google Документа.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re
from urllib.parse import parse_qs

from aiohttp import web
from aiohttp.test_utils import TestServer

FOLDER = "application/vnd.google-apps.folder"
SCOPE = "https://www.googleapis.com/auth/drive.file"


class FakeGoogle:
    def __init__(self):
        self._n = itertools.count(1)
        self.codes: dict[str, int] = {}  # code → uid (кому выдан)
        self.refresh: dict[str, int] = {}  # refresh → uid
        self.access: dict[str, int] = {}  # действующий access → uid
        self.revoked: list[str] = []
        self.files: dict[str, dict] = {}  # id → {name, parents, mime, trashed, content, perms, uid}
        self.requests: list[dict] = []
        self.token_calls: list[dict] = []
        self.put_lengths: list[str | None] = []
        # переключатели сбоев
        self.exchange_status = 200
        self.scope = SCOPE
        self.give_refresh = True
        self.invalid_grant = False  # refresh отвечает invalid_grant
        self.refresh_status = 200  # 5xx — временный сбой обновления
        self.revoke_status = 200
        self.fail_folder = 0  # статус ответа на создание папки в корне (0 — без сбоя)
        self.fail_drive = 0  # статус ответа на любой запрос Drive (0 — без сбоя)
        self.always_401 = False  # Drive отвечает 401 на любой токен
        self.on_folder = None  # async-хук внутри запроса создания папки в корне (гонка callback и /forget)
        self.on_exchange = None  # async-хук внутри обмена кода на токены (гонка callback и /forget)
        self.about_status = 200  # статус ответа на about.get (чей это Диск)
        self.about_body: dict | None = None  # тело ответа about.get вместо обычного
        self.on_about = None  # async-хук внутри about.get (гонка с /forget и вторым подключением)
        self.server: TestServer | None = None
        self.created: list[str] = []  # LOG-26 этап 5: id каждого созданного файла (не папки) — счётчик дублей
        self.overwrites: list[str] = []  # id файлов, содержимое которых заменено (PATCH upload)
        self.fail_put_after: int | None = None  # сколько PUT выгрузки пройдёт до сбоя 503 (None — без сбоев)
        self.page_cap = 1000  # files.list отдаёт не больше стольких файлов на страницу
        self.no_account: set[str] = set()  # LOG-38: адреса без аккаунта Google (400 invalidSharingRequest без письма)
        self.perm_status = 0  # LOG-38: статус отказа permissions (0 — без отказа)
        self.unperm_status = 0  # LOG-38: статус отказа DELETE permissions (0 — без отказа)
        self.on_grant = None  # LOG-38: async-хук внутри выдачи доступа (гонка выдачи и изменений дела)
        self.lost_reply: set[str] = set()  # LOG-38: выдача этим адресам создаётся, но ответ теряется (обрыв связи)
        self.perm_page = 100  # LOG-38: сколько permissions на страницу списка
        self.meta_status = 0  # LOG-46: статус ответа на GET метаданных файла (0 — без сбоя)
        self.meta_drop = False  # LOG-46: GET метаданных файла — обрыв связи
        self.meta_reason = ""  # LOG-46: причина в теле отказа GET метаданных (403 rateLimitExceeded)
        self.on_upload = None  # LOG-46: async-хук внутри записи содержимого файла (запись «в пути»)

    # --- запуск ------------------------------------------------------------------------------------------------
    def app(self) -> web.Application:
        app = web.Application(client_max_size=64 * 1024 * 1024)
        app.router.add_post("/token", self.token)
        app.router.add_post("/revoke", self.revoke)
        app.router.add_get("/drive/v3/about", self.about)
        app.router.add_route("*", "/drive/v3/files", self.files_root)
        app.router.add_route("*", "/drive/v3/files/{id}", self.file_one)
        app.router.add_get("/drive/v3/files/{id}/export", self.export_one)  # LOG-39: Google Документ, выбранный в Picker
        app.router.add_post("/drive/v3/files/{id}/permissions", self.permissions)
        app.router.add_get("/drive/v3/files/{id}/permissions", self.permissions_list)
        app.router.add_delete("/drive/v3/files/{id}/permissions/{pid}", self.unpermission)
        app.router.add_route("*", "/upload/drive/v3/files", self.upload_root)
        app.router.add_route("*", "/upload/drive/v3/files/{id}", self.upload_one)
        app.router.add_put("/upload/session/{sid}", self.upload_session)
        return app

    async def start(self) -> str:
        self.server = TestServer(self.app())
        await self.server.start_server()
        return str(self.server.make_url("")).rstrip("/")

    async def close(self) -> None:
        if self.server is not None:
            await self.server.close()

    def configure(self, cfg, base: str) -> None:
        cfg.google_client_id = "cid-test"
        cfg.google_client_secret = "SECRET-client-0123456789"
        cfg.google_auth_url = base + "/auth"
        cfg.google_token_url = base + "/token"
        cfg.google_revoke_url = base + "/revoke"
        cfg.google_api = base

    # --- OAuth -------------------------------------------------------------------------------------------------
    def issue_code(self, uid: int) -> str:
        code = f"4/code-{next(self._n)}-{uid}"
        self.codes[code] = uid
        return code

    def _new_access(self, uid: int) -> str:
        token = f"ya29.acc-{next(self._n)}-{uid}"
        self.access[token] = uid
        return token

    async def token(self, request: web.Request) -> web.Response:
        form = dict(await request.post())
        self.token_calls.append(form)
        if form.get("client_id") != "cid-test" or form.get("client_secret") != "SECRET-client-0123456789":
            return web.json_response({"error": "invalid_client"}, status=401)
        if form.get("grant_type") == "authorization_code":
            uid = self.codes.pop(form.get("code", ""), None)
            if self.on_exchange is not None:
                await self.on_exchange()
            if self.exchange_status != 200:
                return web.json_response({"error": "server_error"}, status=self.exchange_status)
            if uid is None:
                return web.json_response({"error": "invalid_grant"}, status=400)
            body = {"access_token": self._new_access(uid), "expires_in": 3599, "scope": self.scope,
                    "token_type": "Bearer"}
            if self.give_refresh:
                ref = f"1//ref-{next(self._n)}-{uid}"
                self.refresh[ref] = uid
                body["refresh_token"] = ref
            return web.json_response(body)
        if form.get("grant_type") == "refresh_token":
            if self.refresh_status != 200:
                return web.json_response({"error": "backend"}, status=self.refresh_status)
            uid = self.refresh.get(form.get("refresh_token", ""))
            if self.invalid_grant or uid is None:
                return web.json_response({"error": "invalid_grant"}, status=400)
            return web.json_response({"access_token": self._new_access(uid), "expires_in": 3599, "scope": SCOPE})
        return web.json_response({"error": "unsupported_grant_type"}, status=400)

    async def revoke(self, request: web.Request) -> web.Response:
        """Как Google: отзыв любого токена снимает весь доступ этого аккаунта, а не один токен."""
        form = dict(await request.post())
        token = form.get("token", "")
        self.revoked.append(token)
        if self.revoke_status != 200:
            return web.json_response({}, status=self.revoke_status)
        account = self.refresh.get(token, self.access.get(token))
        for live in (self.refresh, self.access):
            for t in [t for t, uid in live.items() if uid == account]:
                del live[t]
        return web.json_response({})

    # --- Drive -------------------------------------------------------------------------------------------------
    def _auth(self, request: web.Request) -> int | None:
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        uid = None if self.always_401 else self.access.get(token)
        self.requests.append({"method": request.method, "path": request.path, "query": dict(request.query),
                              "uid": uid, "token": token})
        return uid

    @staticmethod
    def email(account: int) -> str:
        return f"person.{account}@gmail.com"

    async def about(self, request: web.Request) -> web.Response:
        uid = self._auth(request)
        if uid is None:
            return web.json_response({"error": {"code": 401}}, status=401)
        if self.on_about is not None:
            await self.on_about()
        if self.about_status != 200:
            return web.json_response({"error": {"code": self.about_status}}, status=self.about_status)
        assert request.query.get("fields") == "user(emailAddress)"  # ничего, кроме адреса, не спрашиваем
        return web.json_response(self.about_body if self.about_body is not None
                                 else {"user": {"emailAddress": self.email(uid)}})

    def expire_access(self) -> None:
        """Все access-токены недействительны (Google ответит 401)."""
        self.access.clear()

    def _new_file(self, uid, name, parents, mime, content=b"") -> dict:
        fid = f"F{next(self._n)}"
        self.files[fid] = {"id": fid, "name": name, "parents": list(parents), "mime": mime, "trashed": False,
                           "content": content, "perms": [], "uid": uid}
        if mime != FOLDER:
            self.created.append(fid)
        return self.files[fid]

    def trashed(self, f: dict) -> bool:
        """Как Drive: файл в корзине, если в корзине он сам или любая папка над ним (LOG-46)."""
        seen = set()
        while f is not None and f["id"] not in seen:
            if f["trashed"]:
                return True
            seen.add(f["id"])
            f = self.files.get(f["parents"][0]) if f["parents"] else None
        return False

    def _meta(self, f: dict) -> dict:
        # LOG-46: `explicitlyTrashed` — в корзину отправили сам файл, `trashed` — он или папка над ним
        out = {"id": f["id"], "webViewLink": f"https://drive.fake/{f['id']}", "trashed": self.trashed(f),
               "explicitlyTrashed": f["trashed"]}
        if f["mime"] != FOLDER:  # как Drive: size и md5Checksum есть только у файлов с содержимым
            out.update(size=str(len(f["content"])), md5Checksum=hashlib.md5(f["content"]).hexdigest())
        return out

    def _visible(self, f: dict, uid: int) -> bool:
        return f["uid"] == uid  # drive.file: только файлы, созданные этим приложением для этого человека

    def _fail(self):
        if self.fail_drive:
            return web.json_response({"error": {"code": self.fail_drive}}, status=self.fail_drive)
        return None

    async def files_root(self, request: web.Request) -> web.Response:
        uid = self._auth(request)
        if uid is None:
            return web.json_response({"error": {"code": 401}}, status=401)
        if (r := self._fail()) is not None:
            return r
        if request.method == "GET":  # files.list с q
            q = request.query.get("q", "")
            lm = re.fullmatch(r"'((?:[^'\\]|\\.)*)' in parents and trashed=false", q)
            if lm:  # этап 5: листинг папки (метаданные), страницами
                parent = re.sub(r"\\(.)", r"\1", lm.group(1))
                hits = [f for f in self.files.values() if self._visible(f, uid) and not self.trashed(f)
                        and parent in f["parents"]]
                size = min(int(request.query.get("pageSize", "1000")), self.page_cap)
                start = int(request.query.get("pageToken", "0"))
                page = hits[start:start + size]
                body = {"files": [{**self._meta(f), "name": f["name"], "mimeType": f["mime"]} for f in page]}
                if start + size < len(hits):
                    body["nextPageToken"] = str(start + size)
                return web.json_response(body)
            m = re.fullmatch(r"'((?:[^'\\]|\\.)*)' in parents and name='((?:[^'\\]|\\.)*)' and trashed=false"
                             r"( and mimeType='([^']+)')?", q)
            assert m, q
            unesc = lambda s: re.sub(r"\\(.)", r"\1", s)  # noqa: E731
            parent, name, mime = unesc(m.group(1)), unesc(m.group(2)), m.group(4)
            hits = [self._meta(f) for f in self.files.values() if self._visible(f, uid) and not self.trashed(f)
                    and parent in f["parents"] and f["name"] == name and (mime is None or f["mime"] == mime)]
            return web.json_response({"files": hits})
        if request.method == "POST":  # создание папки (метаданные)
            body = await request.json()
            if body.get("parents") == ["root"] and self.on_folder is not None:
                await self.on_folder()
            if body.get("parents") == ["root"] and self.fail_folder:
                return web.json_response({"error": {"code": self.fail_folder}}, status=self.fail_folder)
            f = self._new_file(uid, body["name"], body.get("parents") or ["root"], body.get("mimeType", ""))
            return web.json_response(self._meta(f))
        return web.json_response({}, status=405)

    async def file_one(self, request: web.Request) -> web.Response:
        uid = self._auth(request)
        if uid is None:
            return web.json_response({"error": {"code": 401}}, status=401)
        if (r := self._fail()) is not None:
            return r
        f = self.files.get(request.match_info["id"])
        if f is None or not self._visible(f, uid):
            return web.json_response({"error": {"code": 404}}, status=404)
        if "alt" in request.query:  # LOG-39: содержимое — только у файлов, которые человек выбрал в Picker
            assert f.get("picked") and request.query["alt"] == "media", "содержимое Диска не читается"
            return web.Response(body=f["content"])
        if request.method == "GET":
            if self.meta_drop:  # LOG-46: сеть оборвалась
                request.transport.close()
                raise ConnectionResetError("drop")
            if self.meta_status:
                err = {"code": self.meta_status, "errors": [{"reason": self.meta_reason}] if self.meta_reason else []}
                return web.json_response({"error": err}, status=self.meta_status)
            if f.get("shared_drive") and request.query.get("supportsAllDrives") != "true":
                # как Drive: файл в общем диске без supportsAllDrives=true не находится (LOG-46)
                return web.json_response({"error": {"code": 404}}, status=404)
            extra = {"name": f["name"], "mimeType": f["mime"], "modifiedTime": f["modified"]} if f.get("picked") else {}
            return web.json_response({**self._meta(f), "parents": list(f["parents"]), **extra})
        if request.method == "PATCH":
            body = await request.json()
            f["trashed"] = bool(body.get("trashed", f["trashed"]))
            return web.json_response({"id": f["id"]})
        return web.json_response({}, status=405)

    async def permissions(self, request: web.Request) -> web.Response:
        uid = self._auth(request)
        if uid is None:
            return web.json_response({"error": {"code": 401}}, status=401)
        f = self.files.get(request.match_info["id"])
        if f is None or not self._visible(f, uid):
            return web.json_response({"error": {"code": 404}}, status=404)
        body = await request.json()
        notify = request.query.get("sendNotificationEmail")
        email = body.get("emailAddress")
        if self.perm_status:  # LOG-38: другой отказ Google (домен запрещает внешний доступ и т. п.)
            return web.json_response({"error": {"code": self.perm_status}}, status=self.perm_status)
        if email in self.no_account and notify != "true":  # адрес без аккаунта Google: только с письмом Google
            return web.json_response({"error": {"code": 400, "errors": [{"reason": "invalidSharingRequest"}]}},
                                     status=400)
        if self.on_grant is not None:
            await self.on_grant(email)
        same = [p for p in f["perms"] if str(p.get("emailAddress", "")).lower() == str(email).lower()]
        if same:  # как Google: у адреса уже есть доступ — тот же permission, без дубля
            pid = same[0]["id"]
        else:
            pid = f"perm{next(self._n)}"
            f["perms"].append({**body, "id": pid, "notify": notify, "message": request.query.get("emailMessage")})
        if email in self.lost_reply:  # выдача у Google есть, а ответ до бота не дошёл
            request.transport.close()
            raise ConnectionResetError("lost reply")
        return web.json_response({"id": pid})

    async def permissions_list(self, request: web.Request) -> web.Response:
        """LOG-38: список доступов папки страницами по `perm_page`, `pageToken` — номер первой записи."""
        uid = self._auth(request)
        if uid is None:
            return web.json_response({"error": {"code": 401}}, status=401)
        if self.unperm_status:
            return web.json_response({"error": {"code": self.unperm_status}}, status=self.unperm_status)
        f = self.files.get(request.match_info["id"])
        if f is None or not self._visible(f, uid):
            return web.json_response({"error": {"code": 404}}, status=404)
        start = int(request.query.get("pageToken") or 0)
        chunk = f["perms"][start:start + self.perm_page]
        out = {"permissions": [{"id": p["id"], "type": p.get("type"), "role": p.get("role"),
                                "emailAddress": p.get("emailAddress")} for p in chunk]}
        if start + self.perm_page < len(f["perms"]):
            out["nextPageToken"] = str(start + self.perm_page)
        return web.json_response(out)

    async def unpermission(self, request: web.Request) -> web.Response:
        """LOG-38: отзыв доступа. Нет такого permission — 404, как у Google."""
        uid = self._auth(request)
        if uid is None:
            return web.json_response({"error": {"code": 401}}, status=401)
        if self.unperm_status:
            return web.json_response({"error": {"code": self.unperm_status}}, status=self.unperm_status)
        f = self.files.get(request.match_info["id"])
        if f is None or not self._visible(f, uid):
            return web.json_response({"error": {"code": 404}}, status=404)
        pid = request.match_info["pid"]
        before = len(f["perms"])
        f["perms"] = [p for p in f["perms"] if p.get("id") != pid]
        if len(f["perms"]) == before:
            return web.json_response({"error": {"code": 404}}, status=404)
        return web.Response(status=204)

    async def upload_root(self, request: web.Request) -> web.Response:
        uid = self._auth(request)
        if uid is None:
            return web.json_response({"error": {"code": 401}}, status=401)
        if (r := self._fail()) is not None:
            return r
        kind = request.query.get("uploadType")
        if kind == "multipart":
            ctype = request.headers["Content-Type"]
            boundary = ctype.split("boundary=", 1)[1]
            raw = await request.read()
            parts = raw.split(f"--{boundary}".encode())
            meta = json.loads(parts[1].split(b"\r\n\r\n", 1)[1].strip())
            content = parts[2].split(b"\r\n\r\n", 1)[1][:-2]
            f = self._new_file(uid, meta["name"], meta["parents"], meta["mimeType"], content)
            return web.json_response(self._meta(f))
        if kind == "resumable":
            meta = await request.json()
            sid = f"S{next(self._n)}"
            self._sessions = getattr(self, "_sessions", {})
            self._sessions[sid] = (uid, meta, int(request.headers["X-Upload-Content-Length"]))
            return web.Response(status=200, headers={"Location": str(self.server.make_url(f"/upload/session/{sid}"))})
        return web.json_response({}, status=400)

    async def upload_session(self, request: web.Request) -> web.Response:
        uid = self._auth(request)
        uid, meta, size = self._sessions.pop(request.match_info["sid"])
        self.put_lengths.append(request.headers.get("Content-Length"))
        content = await request.read()
        assert len(content) == size
        if self.fail_put_after is not None:
            if self.fail_put_after <= 0:
                return web.json_response({"error": {"code": 503}}, status=503)
            self.fail_put_after -= 1
        if "replace" in meta:  # PATCH resumable (этап 5): тот же fileId, новое содержимое
            f = self.files[meta["replace"]]
            f["content"] = content
            self.overwrites.append(f["id"])
            return web.json_response(self._meta(f))
        f = self._new_file(uid, meta["name"], meta["parents"], meta["mimeType"], content)
        return web.json_response(self._meta(f))

    async def upload_one(self, request: web.Request) -> web.Response:
        uid = self._auth(request)
        if uid is None:
            return web.json_response({"error": {"code": 401}}, status=401)
        if (r := self._fail()) is not None:
            return r
        f = self.files.get(request.match_info["id"])
        if f is None or not self._visible(f, uid):
            return web.json_response({"error": {"code": 404}}, status=404)
        assert request.method == "PATCH"
        if request.query.get("uploadType") == "resumable":  # этап 5: замена содержимого того же файла
            sid = f"S{next(self._n)}"
            self._sessions = getattr(self, "_sessions", {})
            self._sessions[sid] = (uid, {"replace": f["id"]}, int(request.headers["X-Upload-Content-Length"]))
            return web.Response(status=200, headers={"Location": str(self.server.make_url(f"/upload/session/{sid}"))})
        assert request.query.get("uploadType") == "media"
        body = await request.read()
        if self.on_upload is not None:
            await self.on_upload(f)
        f["content"] = body
        return web.json_response(self._meta(f))

    # --- для проверок ------------------------------------------------------------------------------------------
    def add_picked(self, uid: int, name: str, mime: str, content: bytes,
                   modified: str = "2023-05-20T10:00:00.000Z") -> str:
        """LOG-39: файл человека, созданный не ботом и выбранный им в Google Picker (выбор даёт `drive.file` доступ
        к нему). → id длиной, как у Drive (страница выбора принимает id от 10 знаков)."""
        fid = f"pick{next(self._n):012d}"
        self.files[fid] = {"id": fid, "name": name, "parents": ["root"], "mime": mime, "trashed": False,
                           "content": content, "perms": [], "uid": uid, "picked": True, "modified": modified}
        return fid

    async def export_one(self, request: web.Request) -> web.Response:
        uid = self._auth(request)
        if uid is None:
            return web.json_response({"error": {"code": 401}}, status=401)
        f = self.files.get(request.match_info["id"])
        if f is None or not self._visible(f, uid):
            return web.json_response({"error": {"code": 404}}, status=404)
        assert f.get("picked") and f["mime"] == "application/vnd.google-apps.document", "экспорт — только Google Документа"
        assert request.query.get("mimeType") == "text/plain"
        return web.Response(body=f["content"], content_type="text/plain")

    def path_of(self, f: dict) -> str:
        names = [f["name"]]
        parent = f["parents"][0]
        while parent != "root" and parent in self.files and self.files[parent]["name"] != "Vetka":
            names.append(self.files[parent]["name"])
            parent = self.files[parent]["parents"][0]
        return "/".join(reversed(names))

    def tree(self, uid: int, trashed: bool = False) -> dict[str, bytes]:
        """Файлы человека (кроме папок) по пути от «Vetka»."""
        return {self.path_of(f): f["content"] for f in self.files.values()
                if f["uid"] == uid and f["mime"] != FOLDER and f["trashed"] == trashed}

    def folders(self, uid: int, name: str = "Vetka") -> list[dict]:
        return [f for f in self.files.values() if f["uid"] == uid and f["mime"] == FOLDER and f["name"] == name]

    def content_reads(self) -> list[dict]:
        return [r for r in self.requests if "alt" in r["query"] or "export" in r["path"]]


def parse_query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(url.split("?", 1)[1]).items()}
