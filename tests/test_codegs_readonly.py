"""LOG-26 этап 5: операции моста `list_dir` и `read_file` (apps-script/Code.gs) только читают.

Тела `listDir_`/`readFile_` не содержат записывающих методов DriveApp, блокировки и свойств; на подставном
DriveApp в `node` (модуль `vm`) обход и срез дают ожидаемое, а мутаторы не вызваны ни разу. md5 считается
у текстового файла любого размера, сбой `computeDigest` даёт `md5_err`, а не падение листинга.
Без `node` тест пропускается, как `test_codegs_parity.py`.
"""

import base64
import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

CODE_GS = Path(__file__).resolve().parents[1] / "apps-script" / "Code.gs"
NODE = shutil.which("node")

WRITERS = ("createFile", "createFolder", "setContent", "setTrashed", "moveTo", "setName", "addFile",
           "removeFile", "setProperty", "setProperties", "deleteProperty", "withLock_", "makeCopy", "setSharing")


def _body(name: str) -> str:
    text = CODE_GS.read_text()
    start = text.index(f"function {name}(")
    end = text.index("\n}\n", start)
    return text[start:end]


def test_bodies_have_no_writers():
    for name in ("listDir_", "readFile_", "isText_", "md5Hex_"):
        body = _body(name)
        for w in WRITERS:
            assert w not in body, (name, w)
    handle = _body("handle_")
    assert re.search(r"case 'list_dir': return listDir_\(root, req\);", handle)
    assert re.search(r"case 'read_file': return readFile_\(root, req\);", handle)


RUNNER = r"""
const fs = require('fs');
const vm = require('vm');
const crypto = require('crypto');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const mutations = [];
function mut(name) { return function () { mutations.push(name); throw new Error('write ' + name); }; }
function iter(list) { let i = 0; return {hasNext: () => i < list.length, next: () => list[i++]}; }
function mkFile(spec) {
  const bytes = Array.from(Buffer.from(spec.b64, 'base64')).map(b => (b > 127 ? b - 256 : b));
  return {
    getName: () => spec.name, getSize: () => bytes.length, getMimeType: () => spec.mime,
    getLastUpdated: () => new Date(spec.ms || 1000), isTrashed: () => !!spec.trashed,
    getBlob: () => ({getBytes: () => (spec.blob_err ? (() => { throw new Error('too big'); })() : bytes.slice()),
                     getDataAsString: () => Buffer.from(spec.b64, 'base64').toString('utf8')}),
    getId: () => 'id-' + spec.name,
    setContent: mut('setContent'), setTrashed: mut('setTrashed'), moveTo: mut('moveTo'), setName: mut('setName'),
  };
}
function mkFolder(spec) {
  const files = (spec.files || []).map(mkFile);
  const folders = (spec.folders || []).map(mkFolder);
  return {
    getName: () => spec.name, isTrashed: () => !!spec.trashed,
    getFiles: () => iter(files), getFolders: () => iter(folders),
    getFilesByName: n => iter(files.filter(f => f.getName() === n)),
    getFoldersByName: n => iter(folders.filter(f => f.getName() === n)),
    createFile: mut('createFile'), createFolder: mut('createFolder'), setTrashed: mut('setTrashed'),
    moveTo: mut('moveTo'), addFile: mut('addFile'), removeFile: mut('removeFile'),
  };
}
const ctx = {
  Utilities: {
    DigestAlgorithm: {MD5: 'MD5'},
    computeDigest: (alg, bytes) => {
      if (input.digest_fails) throw new Error('digest');
      const h = crypto.createHash('md5').update(Buffer.from(bytes.map(b => b & 0xff))).digest();
      return Array.from(h).map(b => (b > 127 ? b - 256 : b));
    },
    base64Encode: bytes => Buffer.from(bytes.map(b => b & 0xff)).toString('base64'),
  },
  LockService: {getScriptLock: mut('LockService')},
  PropertiesService: {getScriptProperties: mut('PropertiesService')},
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), ctx);
const root = mkFolder(input.tree);
const out = input.calls.map(([op, req]) => {
  try { return op === 'list_dir' ? ctx.listDir_(root, req) : ctx.readFile_(root, req); }
  catch (e) { return {thrown: String(e.message)}; }
});
process.stdout.write(JSON.stringify({out, mutations}));
"""


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


BIG_TEXT = ("строка дневника\n" * 200_000).encode()  # больше 5 МБ
TREE = {
    "name": "root",
    "files": [{"name": "Инструкция советчика.md", "mime": "text/markdown", "b64": _b64("инструкция".encode())},
              {"name": "Doc", "mime": "application/vnd.google-apps.document", "b64": ""},
              {"name": "old.md", "mime": "text/markdown", "b64": _b64(b"x"), "trashed": True}],
    "folders": [
        {"name": "2026", "files": [{"name": "2026-12-08.md", "mime": "text/markdown", "b64": _b64("## 09:14\nдень\n".encode())},
                                   {"name": "big.txt", "mime": "text/plain", "b64": _b64(BIG_TEXT)},
                                   {"name": "broken.md", "mime": "text/markdown", "b64": _b64(b"abc"), "blob_err": True}],
         "folders": [{"name": "2026-12-08", "files": [{"name": "0914.ogg", "mime": "audio/ogg", "b64": _b64(bytes(range(256)) * 10)}]},
                     {"name": "trash-dir", "trashed": True}]},
    ],
}


def _run(calls, digest_fails=False):
    payload = {"tree": TREE, "calls": calls, "digest_fails": digest_fails}
    r = subprocess.run([NODE, "-e", RUNNER, str(CODE_GS)], input=json.dumps(payload),
                       capture_output=True, text=True, timeout=120, check=True)
    return json.loads(r.stdout)


@pytest.mark.skipif(NODE is None, reason="нет node")
def test_list_dir_and_read_file_on_fake_drive():
    res = _run([["list_dir", {"path": ""}], ["list_dir", {"path": "2026"}], ["list_dir", {"path": "2026/2026-12-08"}],
                ["list_dir", {"path": "nope"}], ["read_file", {"path": "2026/2026-12-08/0914.ogg", "offset": 100, "length": 50}],
                ["read_file", {"path": "2026/none.md"}], ["list_dir", {"path": "../x"}]])
    out = res["out"]
    assert res["mutations"] == []
    top = out[0]
    assert top["ok"] and top["exists"] and top["folders"] == ["2026"]
    names = {f["name"]: f for f in top["files"]}
    assert set(names) == {"Инструкция советчика.md", "Doc"}  # корзина не видна
    assert names["Инструкция советчика.md"]["md5"] == hashlib.md5("инструкция".encode()).hexdigest()
    assert "md5" not in names["Doc"]
    year = {f["name"]: f for f in out[1]["files"]}
    assert out[1]["folders"] == ["2026-12-08"]  # папка в корзине не видна
    assert year["big.txt"]["size"] > 5 * 1024 * 1024
    assert year["big.txt"]["md5"] == hashlib.md5(BIG_TEXT).hexdigest()  # текст любого размера
    assert year["broken.md"]["md5"] is None and year["broken.md"]["md5_err"] is True  # сбой — не падение листинга
    media = out[2]["files"][0]
    assert media["name"] == "0914.ogg" and media["size"] == 2560 and "md5" not in media
    assert out[3] == {"ok": True, "exists": False}
    assert base64.b64decode(out[4]["data"]) == (bytes(range(256)) * 10)[100:150] and out[4]["size"] == 2560
    assert out[5] == {"ok": True, "exists": False}
    assert out[6] == {"thrown": "bad path"}


@pytest.mark.skipif(NODE is None, reason="нет node")
def test_digest_failure_gives_md5_err():
    res = _run([["list_dir", {"path": "2026"}]], digest_fails=True)
    assert res["mutations"] == []
    for f in res["out"][0]["files"]:
        assert f["md5"] is None and f["md5_err"] is True
