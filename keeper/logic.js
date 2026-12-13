// Чистая логика хранителя (docs/SPEC.md §6): даты, решения, тексты. Без I/O, время — аргумент `now` в мс.
// Две ветки. Старая (владелец до `migrate keeper on`): мост старой папки, 134 дня, группа log_diary — правила
// повторяют logbot/switch.py, «один раз на значение признака жизни». Общая (этап 7, любой человек): бот vetka
// присылает пакетный сигнал по псевдонимам, хранитель ведёт срок 120 дней и решает «пора» — warn30, warn14, warn3, fire;
// исполняет решение сам бот. Хранитель не знает ни имён, ни chat_id, ни ссылок людей.

export const DAY_MS = 86_400_000;
export const HOUR_MS = 3_600_000;
export const DEADLINE_DAYS = 134;
export const WARN_DAYS = [7, 2];
export const BRIDGE_SILENT_DAYS = 3;
export const TG_LIMIT = 4096;
export const TZ = "Europe/Nicosia";

/** Время в мс из моста или KV: конечное число > 0, не позже `now`. Иначе null. */
export function validMs(x, now) {
  const n = typeof x === "number" ? x : typeof x === "string" && x.trim() !== "" ? Number(x) : NaN;
  if (!Number.isFinite(n) || n <= 0) return null;
  return Math.min(n, now);
}

/**
 * Новый признак жизни: max(прежний, первый запуск, last_modified моста, last_here моста, «Я здесь» хранителя).
 * Значение только растёт: сбой моста, null и 0 (пустая папка нового года) срок не приближают.
 */
export function mergeLife(st, { lastModified, lastHere, here } = {}, now) {
  const vals = [st.life_ms, st.started_ms, lastModified, lastHere, here].map((x) => validMs(x, now));
  const best = Math.max(...vals.filter((x) => x !== null));
  return Number.isFinite(best) ? best : now;
}

export function daysLeft(now, life) {
  return (life + DEADLINE_DAYS * DAY_MS - now) / DAY_MS;
}

/** От какого момента считается молчание моста: последний успешный ответ, иначе первый запуск. */
export function bridgeRef(st) {
  return st.bridge_ok_ms ?? st.started_ms;
}

/** Что сделать сейчас: fire | warn2 | warn7 | bridge_silent. */
export function plan(now, st) {
  const life = st.life_ms;
  const left = daysLeft(now, life);
  const acts = [];
  if (left <= 0) {
    if (st.fired_for !== life) acts.push("fire");
  } else if (left <= WARN_DAYS[1]) {
    if (st.warn2_for !== life) acts.push("warn2");
  } else if (left <= WARN_DAYS[0]) {
    if (st.warn7_for !== life) acts.push("warn7");
  }
  // Час допуска — на дрожание cron: третий суточный прогон без ответа моста должен предупредить.
  const ref = bridgeRef(st);
  if (ref != null && now - ref >= BRIDGE_SILENT_DAYS * DAY_MS - HOUR_MS && st.silent_for !== ref) {
    acts.push("bridge_silent");
  }
  return acts;
}

// --- общая передача близким (этап 7) ------------------------------------------------

export const PROTOCOL = 2;
export const PERSON_DEADLINE_DAYS = 120;
/** Предупреждения человеку за 30, 14 и 3 дня до срока: шаги `warn30`, `warn14`, `warn3`. */
export const PERSON_WARN_DAYS = [30, 14, 3];
/** Между последним предупреждением и передачей — не меньше суток: человек успеет ответить. */
export const FIRE_AFTER_WARN3_MS = DAY_MS;
/** Сигнала от бота нет дольше — бот пропал: владельцу одно сообщение, у людей после возврата пол срока «сейчас». */
export const BOT_GAP_MS = 20 * HOUR_MS;
/** Допуск расхождения часов бота и хранителя. */
export const CLOCK_SKEW_MS = 10 * 60_000;
export const ALIAS = /^[0-9a-f]{32}$/;

/** Часы бота и хранителя расходятся не больше допуска. Иначе сигнал отвергается без записи. */
export function checkClock(botNow, now) {
  return typeof botNow === "number" && Number.isFinite(botNow) && Math.abs(botNow - now) <= CLOCK_SKEW_MS;
}

/** Признак жизни из сигнала: дальше допуска в будущем — отброшен, в пределах допуска — обрезан до `now`. */
export function signalMs(x, now) {
  if (typeof x !== "number" || !Number.isFinite(x) || x <= 0 || x > now + CLOCK_SKEW_MS) return null;
  return Math.min(x, now);
}

/**
 * Новая запись KV человека `{life_ms, floor_ms, frozen}` по прежней и пункту сигнала.
 * `life_ms` только растёт. Пол срока `floor_ms = now` — при первом появлении, разморозке и возврате бота после
 * перерыва (`botBack`): пока человек не мог писать или бот лежал, тишина не его.
 */
export function mergePerson(rec, item, now, botBack) {
  const prev = rec && typeof rec === "object" ? rec : null;
  const frozen = item?.frozen === true;
  const last = frozen ? null : signalMs(item?.last_ms, now);
  const known = typeof prev?.life_ms === "number" ? prev.life_ms : null;
  const life = last === null ? known : known === null ? last : Math.max(known, last);
  let floor = typeof prev?.floor_ms === "number" ? prev.floor_ms : null;
  if (floor === null || (prev?.frozen && !frozen) || botBack) floor = now;
  return { life_ms: life, floor_ms: floor, frozen };
}

/** Срок человека, от которого считаются 120 дней: позднее из признака жизни и пола. */
export function personLife(rec) {
  return Math.max(rec.life_ms ?? 0, rec.floor_ms ?? 0);
}

/**
 * Что поручить боту сейчас: [] | ["warn30"] | ["warn14"] | ["warn3"] | ["fire"]. Отметки шагов (`done`) хранит бот и
 * присылает в сигнале. Передача — только после доставленного warn3 для того же срока и не раньше суток после него.
 * Предупреждения выбираются только по оставшемуся сроку и своей отметке: недоставленный warn30 (бот его не знает —
 * старый бот отвечает skip) не задерживает warn14 и warn3; отметки `warn30` в сигнале может не быть.
 */
export function planPerson(now, rec, done = {}) {
  if (!rec || rec.frozen) return [];
  const d = done && typeof done === "object" ? done : {};
  const L = personLife(rec);
  const left = L + PERSON_DEADLINE_DAYS * DAY_MS - now;
  if (left <= 0 && d.warn3 === L) {
    const at = typeof d.warn3_at === "number" ? d.warn3_at : null;
    return at !== null && now - at >= FIRE_AFTER_WARN3_MS && d.fired !== L ? ["fire"] : [];
  }
  if (left <= PERSON_WARN_DAYS[2] * DAY_MS) return d.warn3 !== L ? ["warn3"] : [];
  if (left <= PERSON_WARN_DAYS[1] * DAY_MS) return d.warn14 !== L ? ["warn14"] : [];
  if (left <= PERSON_WARN_DAYS[0] * DAY_MS) return d.warn30 !== L ? ["warn30"] : [];
  return [];
}

// --- тексты -------------------------------------------------------------------
// LOG-26 этап 11: формулировки хранителя закрыты, как тексты бота: лежат в behavior/keeper.json закрытой части и
// приходят в Worker переменной KEEPER_TEXTS (JSON). Её кладёт deploy.sh после сверки sha256 файла с
// core/logbot/behavior.lock. Здесь только ключи и подстановки: {silent}, {left}, {date}, {life}, {bridge}, {days},
// {bot}, {link}. Нет переменной, ключа или лишний ключ — ошибка до любой отправки.
export const TEXT_KEYS = Object.freeze([
  "FALLBACK_HEIRS", "HERE_BUTTON", "HERE_THANKS", "HERE_THANKS_NO_BRIDGE", "WARN", "BRIDGE_SILENT", "STATUS",
  "FIRED_OWNER", "FIRED_NO_GROUP", "BOT_SILENT", "STATUS_VETKA", "BRIDGE_NEVER", "SIGNAL_NEVER",
]);
export const T = {};
let loadedTexts = null;

/** Тексты из KEEPER_TEXTS → `T`. Разбирается один раз на значение; неполный или лишний набор — исключение. */
export function useTexts(raw) {
  if (raw === loadedTexts) return T;
  let parsed;
  try {
    parsed = JSON.parse(raw);
  } catch {
    throw new Error("KEEPER_TEXTS: нет переменной или это не JSON");
  }
  const ok = parsed && typeof parsed === "object" && !Array.isArray(parsed);
  const missing = TEXT_KEYS.filter((k) => !ok || typeof parsed[k] !== "string" || !parsed[k]);
  const extra = ok ? Object.keys(parsed).filter((k) => !TEXT_KEYS.includes(k)) : [];
  if (missing.length || extra.length) {
    throw new Error(`KEEPER_TEXTS: нет ключей [${missing}], лишние [${extra}]`);
  }
  Object.assign(T, parsed);
  loadedTexts = raw;
  return T;
}

export function hereMarkup() {
  return { inline_keyboard: [[{ text: T.HERE_BUTTON, callback_data: "here" }]] };
}

/** «Я здесь» текстом: без регистра, точки и восклицательного знака. */
export function isHereText(text) {
  return (text || "").trim().toLowerCase().replace(/[.!]+$/, "") === T.HERE_BUTTON.toLowerCase();
}

export function fmtDate(ms) {
  return new Intl.DateTimeFormat("ru-RU", {
    timeZone: TZ, day: "numeric", month: "long", year: "numeric", hour: "2-digit", minute: "2-digit",
  }).format(new Date(ms));
}

function fill(tpl, vals) {
  return tpl.replace(/\{(\w+)\}/g, (m, k) => (k in vals ? String(vals[k]) : m));
}

export function warnText(now, life) {
  return fill(T.WARN, {
    silent: Math.floor((now - life) / DAY_MS),
    left: Math.max(1, Math.round(daysLeft(now, life))),
  });
}

export function silentText(life) {
  return fill(T.BRIDGE_SILENT, { date: fmtDate(life) });
}

export function statusText(now, st) {
  return fill(T.STATUS, {
    life: fmtDate(st.life_ms),
    bridge: st.bridge_ok_ms ? fmtDate(st.bridge_ok_ms) : T.BRIDGE_NEVER,
    days: Math.max(0, Math.floor(daysLeft(now, st.life_ms))),
  });
}

/** Статус после `migrate keeper on`: старая ветка выключена, «Я здесь» — в основном боте. */
export function vetkaStatusText(lastSignal) {
  return fill(T.STATUS_VETKA, { bot: typeof lastSignal === "number" ? fmtDate(lastSignal) : T.SIGNAL_NEVER });
}

/** Текст наследникам: из KV или запасной, `{link}` → ссылка на папку дневника. */
export function heirsText(raw, link) {
  const base = typeof raw === "string" && raw.trim() ? raw : T.FALLBACK_HEIRS;
  return base.replaceAll("{link}", link || "");
}

/** Длинный текст → куски не длиннее limit: по абзацам, затем по строкам, затем жёстко (как logbot/telegram.py). */
export function splitText(text, limit = TG_LIMIT) {
  text = text.trim();
  if (text.length <= limit) return text ? [text] : [];
  const units = [];
  for (let para of text.split("\n\n")) {
    para += "\n\n";
    if (para.length <= limit) {
      units.push(para);
      continue;
    }
    for (let line of para.split("\n")) {
      line += "\n";
      while (line.length > limit) {
        units.push(line.slice(0, limit));
        line = line.slice(limit);
      }
      units.push(line);
    }
  }
  const parts = [];
  let cur = "";
  for (const u of units) {
    if (cur && cur.length + u.length > limit) {
      parts.push(cur.trimEnd());
      cur = "";
    }
    cur += u;
  }
  if (cur.trim()) parts.push(cur.trimEnd());
  return parts.filter((p) => p);
}
