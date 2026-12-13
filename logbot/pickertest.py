"""Проверочная страница Google Picker перед импортом с Диска (LOG-39, шаг 1 ТЗ). Временная: уйдёт вместе с импортом.

Вопрос, на который она отвечает: даёт ли выбор файлов в Picker нашему OAuth-клиенту (`drive.file`) чтение именно
этих файлов, а выбор папки — чтение её содержимого или нет. От ответа зависит, как человек отдаёт папку в импорт.

`GET /import/picker-test` есть, только когда заданы `PICKER_API_KEY` (браузерный ключ Picker API с ограничением по
referrer) и `GOOGLE_CLIENT_ID`; иначе маршрута нет (404). Всё происходит в браузере проверяющего: вход Google Identity
Services (token client, scope только `drive.file`), Picker с `setAppId` = номер проекта (числовая часть client id),
затем запросы Drive v3 из браузера: `files.get` каждого выбранного элемента, у папки — `files.list` детей и чтение
первого файла. Дети, выбранные в Picker за этот сеанс, не считаются: под `drive.file` доступ к ним дал сам выбор, и папка
выглядела бы открытой. Поэтому папку проверяют первой, новой, с файлами, которые здесь ещё не выбирали. Токен, имена и содержимое файлов на сервер не уходят: сервер отдаёт только саму страницу.
Ключ Picker браузерный (виден любому, кто открыл страницу, — так устроен Picker), его защищает ограничение по referrer.
"""

from __future__ import annotations

import json

from aiohttp import web

ROUTE = "/import/picker-test"
SCOPE = "https://www.googleapis.com/auth/drive.file"
CSP = ("default-src 'self'; script-src 'unsafe-inline' https://accounts.google.com https://apis.google.com "
       "https://www.gstatic.com; frame-src https://accounts.google.com https://docs.google.com "
       "https://drive.google.com; connect-src https://www.googleapis.com https://accounts.google.com; style-src 'unsafe-inline' https://www.gstatic.com https://accounts.google.com; "
       "img-src https: data:; frame-ancestors 'none'")

_PAGE = """<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Picker test</title>
<style>body{font:15px system-ui,sans-serif;margin:24px;max-width:860px}button{font-size:15px;padding:8px 14px}
table{border-collapse:collapse;margin-top:12px}td,th{border:1px solid #ccc;padding:4px 8px;text-align:left}
.ok{color:#070}.no{color:#a00}</style></head><body>
<h3>LOG-39: Google Picker + drive.file</h3>
<ol><li>Run 1: in Drive create a NEW folder, upload 2-3 files that were never picked here (not from Vetka).
Reload this page and pick ONLY that folder. <b>children</b> = how many files the app sees inside and whether it reads one.
Compare the count with the real number of files.</li>
<li>Run 2 (reload): pick 1-2 other files. <b>read</b> = can the app read them.</li></ol>
<button id="go" disabled>Sign in and pick</button> <span id="st">loading…</span>
<table id="out" hidden><tr><th>name</th><th>type</th><th>read</th><th>children (folder)</th></tr></table>
<script>
const CFG = __CFG__;
const API = "https://www.googleapis.com/drive/v3/files";
const ALL = "supportsAllDrives=true";
const GDOC = "application/vnd.google-apps.document", FOLDER = "application/vnd.google-apps.folder";
const pickedIds = new Set();
let token = null, tokenClient = null, pickerReady = false;
const st = s => document.getElementById("st").textContent = s;
function ready(){ if (pickerReady && tokenClient){ document.getElementById("go").disabled = false; st("ready"); } }
window.gisLoaded = () => { tokenClient = google.accounts.oauth2.initTokenClient({client_id: CFG.clientId,
  scope: CFG.scope, callback: r => { if (r.error){ st("sign-in error: " + r.error); return; } token = r.access_token; pick(); }});
  ready(); };
window.gapiLoaded = () => gapi.load("picker", () => { pickerReady = true; ready(); });
document.getElementById("go").onclick = () => token ? pick() : tokenClient.requestAccessToken({prompt: "consent"});
function pick(){
  const files = new google.picker.DocsView(google.picker.ViewId.DOCS).setIncludeFolders(true).setSelectFolderEnabled(true);
  new google.picker.PickerBuilder().setDeveloperKey(CFG.apiKey).setAppId(CFG.appId).setOAuthToken(token)
    .addView(files).enableFeature(google.picker.Feature.MULTISELECT_ENABLED).enableFeature(google.picker.Feature.SUPPORT_DRIVES)
    .setCallback(d => picked(d).catch(e => st("error: " + e))).build().setVisible(true);
}
async function get(url, text){ const h = {Authorization: "Bearer " + token};
  if (url.includes("alt=media")) h.Range = "bytes=0-1023";  // only a piece of the file; JSON calls go whole
  const r = await fetch(url, {headers: h});
  return {ok: r.ok, code: r.status, body: r.ok ? (text ? await r.text() : await r.json()) : null}; }
function cell(tr, text, ok){ const td = tr.insertCell(); td.textContent = text; if (ok !== undefined) td.className = ok ? "ok" : "no"; }
const readable = m => m === GDOC || !m.startsWith("application/vnd.google-apps.");
async function readFile(f){  // only Google Docs (export) and ordinary files: Sheets/Slides cannot be downloaded as is
  const u = f.mimeType === GDOC ? `${API}/${f.id}/export?mimeType=text/plain` : `${API}/${f.id}?alt=media&${ALL}`;
  const r = await get(u, true); return r.ok || r.code === 416 ? `yes (${(r.body || "").length} chars read)` : `no (${r.code})`;
}
async function picked(d){
  if (d.action !== google.picker.Action.PICKED) return;
  const out = document.getElementById("out"); out.hidden = false;
  const docs = d.docs || [];
  for (const doc of docs) pickedIds.add(doc.id);
  for (const doc of docs){
    const tr = out.insertRow(); cell(tr, doc.name); cell(tr, doc.mimeType);
    const meta = await get(`${API}/${doc.id}?fields=id,name,mimeType&${ALL}`);
    if (doc.mimeType === FOLDER){
      cell(tr, meta.ok ? "metadata yes" : `metadata no (${meta.code})`, meta.ok);
      const q = encodeURIComponent(`'${doc.id}' in parents and trashed=false`);
      const list = await get(`${API}?q=${q}&fields=files(id,name,mimeType)&pageSize=100&${ALL}&includeItemsFromAllDrives=true`);
      if (!list.ok){ cell(tr, `list no (${list.code})`, false); continue; }
      const kids = (list.body.files || []).filter(k => !pickedIds.has(k.id));  // picked ones would fake a folder grant
      const first = kids.find(k => k.mimeType !== FOLDER && readable(k.mimeType));
      const read = first ? await readFile(first) : "no readable file";
      cell(tr, `app sees ${kids.length} not-picked item(s); first file read: ${read}`, kids.length > 0 && read.startsWith("yes"));
    } else {
      const r = readable(doc.mimeType) ? await readFile(doc) : "skipped (Sheet/Slides/other Google type)";
      cell(tr, `metadata ${meta.ok ? "yes" : "no (" + meta.code + ")"}; content ${r}`, meta.ok && r.startsWith("yes"));
      cell(tr, "-");
    }
  }
  st("done — reload for the next run");
}
</script>
<script async defer src="https://apis.google.com/js/api.js" onload="gapiLoaded()"></script>
<script async defer src="https://accounts.google.com/gsi/client" onload="gisLoaded()"></script>
</body></html>"""


def app_id(client_id: str) -> str:
    """Номер проекта Google — числовая часть OAuth client id до первого «-» (нужен Picker для `drive.file`)."""
    head = client_id.split("-", 1)[0]
    return head if head.isdigit() else ""


def page(api_key: str, client_id: str) -> str:
    cfg = {"apiKey": api_key, "clientId": client_id, "appId": app_id(client_id), "scope": SCOPE}
    # `</` экранируется, чтобы значение не закрыло тег <script>
    return _PAGE.replace("__CFG__", json.dumps(cfg).replace("</", "<\\/"))


def add_routes(app: web.Application, api_key: str, client_id: str) -> bool:
    """Регистрирует страницу, только если есть ключ Picker, client id и из него читается номер проекта."""
    if not (api_key and client_id and app_id(client_id)):
        return False
    body = page(api_key, client_id)

    async def handler(_request):
        return web.Response(text=body, content_type="text/html", headers={
            "Cache-Control": "no-store", "Referrer-Policy": "strict-origin-when-cross-origin",
            "X-Content-Type-Options": "nosniff", "Content-Security-Policy": CSP})

    app.router.add_get(ROUTE, handler)
    return True


__all__ = ["ROUTE", "add_routes", "app_id", "page"]
