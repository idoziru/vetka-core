/**
 * Мост дневника: веб-приложение Apps Script под Google-аккаунтом владельца.
 * Сервер и хранитель ходят сюда POST-запросом с JSON {secret, op, ...}.
 * Все пути — относительно папки дневника (FOLDER_ID), выйти за неё нельзя.
 *
 * Script Properties: SECRET, FOLDER_ID (ставит операция init один раз), LAST_HERE_MS, QUIET_WRITES.
 * Операции: append, put_file, put_text, patch, read, read_range, changed, last_entry, mark, file_url,
 * trash_entry (удаление записи после «Да» владельца: в обычную корзину Google Диска, setTrashed),
 * list_dir и read_file (LOG-26 этап 5: перенос архива, только чтение — без блокировки, свойств и записи на Диск).
 * append и patch с quiet: true — тихая запись (ответ на напоминание о шаге, LOG-15): её время изменения
 * файла last_entry не отдаёт хранителю как признак жизни (QUIET_WRITES, lifeModified_).
 * Ответ всегда JSON {ok: true, ...} или {ok: false, error}.
 */

var MAX_RANGE_DAYS = 400;
var READ_FILE_MAX = 8 * 1024 * 1024; // байт за один read_file
var QUIET_KEY = 'QUIET_WRITES';
var QUIET_MAX = 60;                  // путей в QUIET_WRITES; лишние (самые старые) забываются
var QUIET_PENDING_MS = 10 * 60000;   // тихая запись без after_ms считается незаконченной не дольше 10 минут
var QUIET_SLACK_MS = 120000;         // допуск задержки getLastUpdated после setContent

function doPost(e) {
  var out;
  try {
    var req = JSON.parse((e && e.postData && e.postData.contents) || '{}');
    out = handle_(req);
  } catch (err) {
    out = {ok: false, error: String((err && err.message) || err)};
  }
  return ContentService.createTextOutput(JSON.stringify(out))
    .setMimeType(ContentService.MimeType.JSON);
}

function doGet() {
  return ContentService.createTextOutput(JSON.stringify({ok: false, error: 'use POST'}))
    .setMimeType(ContentService.MimeType.JSON);
}

function handle_(req) {
  var props = PropertiesService.getScriptProperties();
  if (req.op === 'init') return init_(props, req);

  var secret = props.getProperty('SECRET');
  var folderId = props.getProperty('FOLDER_ID');
  if (!secret || !folderId) return {ok: false, error: 'not initialized'};
  if (!secretEquals_(String(req.secret || ''), secret)) return {ok: false, error: 'forbidden'};

  var root = DriveApp.getFolderById(folderId);
  switch (req.op) {
    case 'ping': return {ok: true};
    case 'append': return withLock_(function () { return append_(root, req, props); });
    case 'put_file': return withLock_(function () { return putFile_(root, req); });
    case 'put_text': return withLock_(function () { return putText_(root, req); });
    case 'patch': return withLock_(function () { return patch_(root, req, props); });
    case 'read': return read_(root, req);
    case 'read_range': return readRange_(root, req);
    case 'changed': return changed_(root, req);
    case 'last_entry': return lastEntry_(root, props);
    case 'mark': return withLock_(function () { return mark_(props, req); });
    case 'file_url': return fileUrl_(root, req);
    case 'trash_entry': return withLock_(function () { return trashEntry_(root, req, props); });
    case 'list_dir': return listDir_(root, req);
    case 'read_file': return readFile_(root, req);
    default: return {ok: false, error: 'unknown op'};
  }
}

/** Первичная настройка: принимается один раз, пока свойства пусты. */
function init_(props, req) {
  if (props.getProperty('SECRET') || props.getProperty('FOLDER_ID')) {
    return {ok: false, error: 'already initialized'};
  }
  var secret = String(req.secret || '');
  var folderId = String(req.folder_id || '');
  if (secret.length < 32) return {ok: false, error: 'secret must be at least 32 chars'};
  if (!folderId) return {ok: false, error: 'folder_id required'};
  DriveApp.getFolderById(folderId).getName(); // упадёт, если папки нет или нет доступа
  props.setProperties({SECRET: secret, FOLDER_ID: folderId});
  return {ok: true};
}

/** Сравнение без раннего выхода: время не зависит от того, где строки разошлись. */
function secretEquals_(a, b) {
  var n = Math.max(a.length, b.length);
  var diff = a.length ^ b.length;
  for (var i = 0; i < n; i++) {
    diff |= (a.charCodeAt(i) | 0) ^ (b.charCodeAt(i) | 0);
  }
  return diff === 0;
}

/** Путь от корня папки дневника → сегменты. Пустые, `.`, `..`, `\` и ведущий `/` запрещены. */
function safePath_(path) {
  if (typeof path !== 'string' || !path || path.charAt(0) === '/' || path.indexOf('\\') >= 0) {
    throw new Error('bad path');
  }
  var parts = path.split('/');
  for (var i = 0; i < parts.length; i++) {
    if (!parts[i] || parts[i] === '.' || parts[i] === '..') throw new Error('bad path');
  }
  return parts;
}

function withLock_(fn) {
  var lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    return fn();
  } finally {
    lock.releaseLock();
  }
}

function folderFor_(root, parts, create) {
  var folder = root;
  for (var i = 0; i < parts.length - 1; i++) {
    var it = folder.getFoldersByName(parts[i]);
    var next = null;
    while (it.hasNext()) {  // папка дня в корзине (после удаления) — не наша: новая запись идёт в новую папку
      var f = it.next();
      if (!f.isTrashed()) { next = f; break; }
    }
    if (next) {
      folder = next;
    } else if (create) {
      folder = folder.createFolder(parts[i]);
    } else {
      return null;
    }
  }
  return folder;
}

function findFile_(root, path) {
  var parts = safePath_(path);
  var folder = folderFor_(root, parts, false);
  if (!folder) return null;
  var it = folder.getFilesByName(parts[parts.length - 1]);
  while (it.hasNext()) {
    var f = it.next();
    if (!f.isTrashed()) return f;
  }
  return null;
}

function readText_(file) {
  return file.getBlob().getDataAsString('UTF-8');
}

function createText_(root, path, text) {
  var parts = safePath_(path);
  var folder = folderFor_(root, parts, true);
  return folder.createFile(parts[parts.length - 1], text, 'text/markdown');
}

/** Блоки дня разделяются одной пустой строкой. quiet — тихая запись (см. quietBegin_). */
function append_(root, req, props) {
  var text = String(req.text || '');
  if (req.quiet) quietBegin_(root, props, req.path);
  var file = findFile_(root, req.path);
  if (!file) {
    file = createText_(root, req.path, text);
  } else {
    var old = readText_(file);
    file.setContent(old ? old.replace(/\n*$/, '\n\n') + text : text);
  }
  quietEnd_(props, req.path, req.quiet ? file : null);
  return {ok: true};
}

/** Идемпотентно по пути: если файл уже есть, возвращает его. */
function putFile_(root, req) {
  var file = findFile_(root, req.path);
  if (!file) {
    var parts = safePath_(req.path);
    var folder = folderFor_(root, parts, true);
    var bytes = Utilities.base64Decode(String(req.base64 || ''));
    var blob = Utilities.newBlob(bytes, String(req.mime || 'application/octet-stream'), parts[parts.length - 1]);
    file = folder.createFile(blob);
  }
  return {ok: true, id: file.getId(), url: file.getUrl()};
}

function putText_(root, req) {
  var file = findFile_(root, req.path);
  if (file && req.if_absent) return {ok: true, created: false};
  if (file) {
    file.setContent(String(req.text || ''));
    return {ok: true, created: false};
  }
  createText_(root, req.path, String(req.text || ''));
  return {ok: true, created: true};
}

function patch_(root, req, props) {
  var file = findFile_(root, req.path);
  if (!file) return {ok: true, found: false};
  var text = readText_(file);
  var find = String(req.find || '');
  var idx = find ? text.indexOf(find) : -1;
  if (idx < 0) return {ok: true, found: false};
  if (req.quiet) quietBegin_(root, props, req.path);
  file.setContent(text.slice(0, idx) + String(req.replace || '') + text.slice(idx + find.length));
  quietEnd_(props, req.path, req.quiet ? file : null);
  return {ok: true, found: true};
}

function read_(root, req) {
  var file = findFile_(root, req.path);
  if (!file) return {ok: true, exists: false};
  return {ok: true, exists: true, text: readText_(file), modified_ms: file.getLastUpdated().getTime()};
}

function readRange_(root, req) {
  var from = parseDay_(req.from);
  var to = parseDay_(req.to);
  if (to < from) return {ok: false, error: 'to < from'};
  var days = [];
  for (var d = from, n = 0; d <= to && n < MAX_RANGE_DAYS; d = new Date(d.getTime() + 86400000), n++) {
    var day = Utilities.formatDate(d, 'UTC', 'yyyy-MM-dd');
    var file = findFile_(root, day.slice(0, 4) + '/' + day + '.md');
    if (file) days.push({day: day, text: readText_(file)});
  }
  return {ok: true, days: days};
}

function parseDay_(s) {
  if (!/^\d{4}-\d\d-\d\d$/.test(String(s))) throw new Error('bad day');
  return new Date(String(s) + 'T00:00:00Z');
}

/** Изменённые .md в корне и папках лет после since_ms. */
function changed_(root, req) {
  var since = new Date(Number(req.since_ms || 0));
  var query = 'modifiedDate > "' + Utilities.formatDate(since, 'UTC', "yyyy-MM-dd'T'HH:mm:ss") + '" and trashed = false';
  var out = [];
  collectMd_(root.searchFiles(query), '', out);
  var years = root.getFolders();
  while (years.hasNext()) {
    var y = years.next();
    if (/^\d{4}$/.test(y.getName())) collectMd_(y.searchFiles(query), y.getName() + '/', out);
  }
  return {ok: true, files: out};
}

function collectMd_(it, prefix, out) {
  while (it.hasNext()) {
    var f = it.next();
    if (/\.md$/.test(f.getName())) out.push({path: prefix + f.getName(), modified_ms: f.getLastUpdated().getTime()});
  }
}

/** Файлы дней последнего года: {lastDay, files: [{path, ms}]}. */
function dayFiles_(root) {
  var lastYear = null;
  var years = root.getFolders();
  while (years.hasNext()) {
    var y = years.next();
    if (/^\d{4}$/.test(y.getName()) && (!lastYear || y.getName() > lastYear.getName())) lastYear = y;
  }
  var lastDay = null;
  var out = [];
  if (lastYear) {
    var files = lastYear.getFiles();
    while (files.hasNext()) {
      var f = files.next();
      var m = /^(\d{4}-\d\d-\d\d)\.md$/.exec(f.getName());
      if (!m || f.isTrashed()) continue;
      if (!lastDay || m[1] > lastDay) lastDay = m[1];
      out.push({path: lastYear.getName() + '/' + f.getName(), ms: f.getLastUpdated().getTime()});
    }
  }
  return {lastDay: lastDay, files: out};
}

/**
 * Признак жизни по файлам дней: максимум времени изменения, но у файла с тихой записью (quiet[path])
 * вместо его времени берётся before_ms — признак жизни до тихой записи:
 *  - запись ещё идёт (after_ms нет) и началась меньше 10 минут назад;
 *  - время файла не позже after_ms + 120 с (задержка getLastUpdated).
 * Файл правили позже (руками на Диске) — его время честный признак жизни. Чистая функция, проверяется в node.
 */
function lifeModified_(files, quiet, now) {
  var best = 0;
  for (var i = 0; i < files.length; i++) {
    var ms = files[i].ms;
    var q = quiet && Object.prototype.hasOwnProperty.call(quiet, files[i].path) ? quiet[files[i].path] : null;
    if (q) {
      var pending = q.after_ms === null || q.after_ms === undefined;
      if ((pending && now - q.started_ms < QUIET_PENDING_MS) || (!pending && ms <= q.after_ms + QUIET_SLACK_MS)) {
        ms = q.before_ms;
      }
    }
    best = Math.max(best, ms);
  }
  return best;
}

function readQuiet_(props) {
  try {
    var q = JSON.parse(props.getProperty(QUIET_KEY) || '{}');
    return q && typeof q === 'object' ? q : {};
  } catch (err) {
    return {};
  }
}

function writeQuiet_(props, q) {
  var paths = Object.keys(q).sort(function (a, b) { return q[b].started_ms - q[a].started_ms; });
  for (var i = QUIET_MAX; i < paths.length; i++) delete q[paths[i]];
  props.setProperty(QUIET_KEY, JSON.stringify(q));
}

/**
 * До изменения файла запомнить признак жизни без этой записи. last_entry идёт без блокировки,
 * поэтому отметка ставится раньше setContent: время тихой записи не попадёт в ответ даже на миг.
 * Повторная тихая запись того же файла сохраняет прежний before_ms.
 */
function quietBegin_(root, props, path) {
  var q = readQuiet_(props);
  var before = q[path] ? q[path].before_ms : lifeModified_(dayFiles_(root).files, q, Date.now());
  q[path] = {before_ms: before, started_ms: Date.now(), after_ms: null};
  writeQuiet_(props, q);
}

/** После записи: тихая — дописать after_ms; обычная (file === null) — снять отметку пути. */
function quietEnd_(props, path, file) {
  var q = readQuiet_(props);
  if (!q[path]) return;
  if (file) q[path].after_ms = file.getLastUpdated().getTime();
  else delete q[path];
  writeQuiet_(props, q);
}

/** Последний день с записью и отметка «Я здесь» — признак жизни для рубильников (без тихих записей). */
function lastEntry_(root, props) {
  var days = dayFiles_(root);
  return {
    ok: true,
    last_day: days.lastDay,
    last_modified_ms: lifeModified_(days.files, readQuiet_(props), Date.now()),
    last_here_ms: Number(props.getProperty('LAST_HERE_MS') || 0)
  };
}

/** Отметка «Я здесь»: время нажатия (ts_ms), но не позже текущего. */
function mark_(props, req) {
  var now = Date.now();
  var ts = Math.min(Number(req.ts_ms) || now, now);
  var value = Math.max(Number(props.getProperty('LAST_HERE_MS') || 0), ts);
  props.setProperty('LAST_HERE_MS', String(value));
  return {ok: true, last_here_ms: value};
}

function fileUrl_(root, req) {
  var file = findFile_(root, req.path);
  if (!file) return {ok: true, exists: false};
  return {ok: true, exists: true, id: file.getId(), url: file.getUrl()};
}

/**
 * Вырезать из файла дня блоки `## HH:MM` с этим временем (time === null — весь день).
 * Тот же алгоритм, что diary.cut_blocks: остальные блоки — строка в строку, между ними одна пустая строка,
 * текст до первого заголовка уходит только вместе со всем днём. Нет совпадений — rest равен исходному тексту.
 */
function cutBlocks_(text, time) {
  var segs = [{time: null, lines: []}];
  var lines = String(text).replace(/\r\n/g, '\n').split('\n');
  for (var i = 0; i < lines.length; i++) {
    var m = /^## (\d\d):(\d\d)$/.exec(lines[i]);
    if (m) segs.push({time: m[1] + ':' + m[2], lines: [lines[i]]});
    else segs[segs.length - 1].lines.push(lines[i]);
  }
  var keep = [];
  var removed = [];
  for (var j = 0; j < segs.length; j++) {
    var raw = segs[j].lines.join('\n').replace(/\s+$/, '');
    if (segs[j].time === null) {
      raw = raw.replace(/^\n+/, '');
      if (!raw.trim()) continue;
    }
    if (time === null || (segs[j].time !== null && segs[j].time === time)) removed.push(raw);
    else keep.push(raw);
  }
  if (time !== null && !removed.length) return {rest: String(text), removed: []};
  return {rest: keep.length ? keep.join('\n\n') + '\n' : '', removed: removed};
}

/**
 * Удаление записи (time) или всего дня: файлы перемещаются в корзину Диска, Google хранит их там 30 дней.
 * Остались другие записи — вырезанный фрагмент сохраняется отдельным файлом `ГГГГ/ГГГГ-ММ-ДД удалено ЧЧММ.md`
 * и сразу уходит в корзину, файл дня переписывается без него. Вложения (ссылки вырезанных блоков и req.files)
 * уходят в корзину, только если лежат в папке этого дня. Идемпотентно: повтор после потерянного ответа
 * найдёт found=false и доберёт вложения из req.files.
 */
function trashEntry_(root, req, props) {
  var path = String(req.path || '');
  safePath_(path);
  var pm = /^(\d{4})\/((\d{4})-\d\d-\d\d)\.md$/.exec(path);
  if (!pm || pm[1] !== pm[3]) return {ok: false, error: 'bad day path'};
  var year = pm[1];
  var day = pm[2];
  var time = req.time ? String(req.time) : null;
  if (time !== null && !/^\d\d:\d\d$/.test(time)) return {ok: false, error: 'bad time'};

  var found = false;
  var removedCount = 0;
  var dayTrashed = false;
  var trashed = [];
  var attachments = [];
  var file = findFile_(root, path);
  if (file) {
    var cut = cutBlocks_(readText_(file), time);
    removedCount = cut.removed.length;
    if (removedCount || time === null) {
      found = true;
      for (var i = 0; i < cut.removed.length; i++) {
        var re = /!?\[[^\]]*\]\(([^)]+)\)/g;
        var lm;
        while ((lm = re.exec(cut.removed[i])) !== null) attachments.push(year + '/' + lm[1]);
      }
      if (!cut.rest.trim()) {
        file.setTrashed(true);
        dayTrashed = true;
        trashed.push(path);
      } else {
        var frag = createText_(root, year + '/' + day + ' удалено ' + time.replace(':', '') + '.md',
          cut.removed.join('\n\n') + '\n');
        frag.setTrashed(true);
        file.setContent(cut.rest);
      }
    }
  }

  var dayDir = year + '/' + day + '/';
  var extra = Array.isArray(req.files) ? req.files : [];
  var seen = {};
  var all = attachments.concat(extra);
  for (var k = 0; k < all.length; k++) {
    var p = String(all[k]);
    if (seen[p] || !dayFile_(day, p)) continue;
    seen[p] = true;
    var att;
    try {
      att = findFile_(root, p);
    } catch (err) {
      continue; // bad path: `..` и подобное не трогаем
    }
    if (att) {
      att.setTrashed(true);
      trashed.push(p);
    }
  }

  if (time === null) {
    var folder = folderFor_(root, safePath_(dayDir + 'x'), false);
    if (folder && !hasLiveItems_(folder)) folder.setTrashed(true);
  }
  if (found) quietEnd_(props, path, null);  // файл переписан или в корзине: его время снова честное
  return {ok: true, found: found, removed: removedCount, trashed: trashed, day_trashed: dayTrashed};
}

/**
 * Путь вложения этого дня: строго `ГГГГ/ГГГГ-ММ-ДД/<имя>` (тот же фильтр, что diary.day_file).
 * Ссылка на другой день, веб-ссылка, `..`, `\\` и пустые сегменты в корзину не уходят.
 */
function dayFile_(day, path) {
  var parts = String(path).split('/');
  return parts.length === 3 && parts[0] === day.slice(0, 4) && parts[1] === day &&
    parts[2] !== '' && parts[2] !== '.' && parts[2] !== '..' && String(path).indexOf('\\') < 0;
}

/** В папке есть файлы или папки не в корзине. */
function hasLiveItems_(folder) {
  var files = folder.getFiles();
  while (files.hasNext()) {
    if (!files.next().isTrashed()) return true;
  }
  var folders = folder.getFolders();
  while (folders.hasNext()) {
    if (!folders.next().isTrashed()) return true;
  }
  return false;
}

/** Текстовый файл для сверки переноса: `.md` или mime `text/*`. */
function isText_(name, mime) {
  return /\.md$/.test(String(name)) || /^text\//.test(String(mime || ''));
}

/** md5 байтов в hex (как md5Checksum Drive API). */
function md5Hex_(bytes) {
  var digest = Utilities.computeDigest(Utilities.DigestAlgorithm.MD5, bytes);
  var out = '';
  for (var i = 0; i < digest.length; i++) {
    var b = (digest[i] & 0xff).toString(16);
    out += b.length < 2 ? '0' + b : b;
  }
  return out;
}

/**
 * LOG-26 этап 5, только чтение: непосредственные дети папки path ('' — корень), без корзины.
 * У текстовых файлов md5 содержимого; сбой подсчёта (большой blob, лимит) — md5: null, md5_err: true,
 * листинг при этом не падает. Нет папки — exists: false.
 */
function listDir_(root, req) {
  var path = String(req.path || '');
  var folder = path ? folderFor_(root, safePath_(path + '/x'), false) : root;
  if (!folder) return {ok: true, exists: false};
  var files = [];
  var it = folder.getFiles();
  while (it.hasNext()) {
    var f = it.next();
    if (f.isTrashed()) continue;
    var item = {name: f.getName(), size: f.getSize(), mime: f.getMimeType(), modified_ms: f.getLastUpdated().getTime()};
    if (isText_(item.name, item.mime)) {
      try {
        item.md5 = md5Hex_(f.getBlob().getBytes());
      } catch (err) {
        item.md5 = null;
        item.md5_err = true;
      }
    }
    files.push(item);
  }
  var folders = [];
  var dirs = folder.getFolders();
  while (dirs.hasNext()) {
    var d = dirs.next();
    if (!d.isTrashed()) folders.push(d.getName());
  }
  return {ok: true, exists: true, files: files, folders: folders};
}

/** LOG-26 этап 5, только чтение: байты файла [offset, offset + length) в base64, length не больше 8 МБ. */
function readFile_(root, req) {
  var file = findFile_(root, String(req.path || ''));
  if (!file) return {ok: true, exists: false};
  var offset = Math.max(0, Math.floor(Number(req.offset) || 0));
  var length = Math.min(READ_FILE_MAX, Math.max(1, Math.floor(Number(req.length) || READ_FILE_MAX)));
  var bytes = file.getBlob().getBytes();
  return {ok: true, exists: true, size: bytes.length,
    data: Utilities.base64Encode(bytes.slice(offset, offset + length))};
}
