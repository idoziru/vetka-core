// Бот-хранитель: независимый от сервера сторож передачи дневника близким (docs/SPEC.md §6, docs/architecture.md).
// Общая передача (этап 7): бот vetka раз в 3 часа шлёт POST /signal с псевдонимами людей и признаками жизни,
// хранитель ведёт сроки в KV (`p:<псевдоним>`) и отвечает, кому пора warn30 / warn14 / warn3 / fire; исполняет бот.
// Пропал бот — владельцу одно сообщение на перерыв, срабатываний нет. Старая ветка владельца (мост `last_entry`,
// «Я здесь» в боте-хранителе, 134 дня, группа log_diary) работает, пока `migrate keeper on` не записал
// через POST /owner-legacy ключ KV `legacy=false`; сигналы этот ключ не меняют.
// В журнал не пишутся тела запросов, токены, адрес моста, псевдонимы и ссылка на папку: только тип ошибки.

import {
  bridgeRef, mergeLife, plan, validMs, heirsText, splitText, hereMarkup, isHereText,
  warnText, silentText, statusText, T, useTexts,
  ALIAS, BOT_GAP_MS, PROTOCOL, checkClock, mergePerson, planPerson, personLife, vetkaStatusText,
} from "./logic.js";

const TG_API = "https://api.telegram.org";
const BRIDGE_TIMEOUT_MS = { last_entry: 60_000 };
const BRIDGE_TIMEOUT_DEFAULT_MS = 30_000;
const TG_TIMEOUT_MS = 30_000;

export class BridgeError extends Error {
  name = "BridgeError";
}

export class TelegramError extends Error {
  name = "TelegramError";
}

// --- состояние в KV -----------------------------------------------------------

export async function loadState(env) {
  const raw = await env.KEEPER.get("state");
  if (!raw) return {};
  try {
    const st = JSON.parse(raw);
    return st && typeof st === "object" ? st : {};
  } catch {
    return {};
  }
}

export async function saveState(env, st) {
  await env.KEEPER.put("state", JSON.stringify(st));
}

/** JSON из KV или null (нет ключа, мусор). */
async function getJSON(env, key) {
  const raw = await env.KEEPER.get(key);
  if (raw === null || raw === undefined) return null;
  try {
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

/** Ведёт ли хранитель старую ветку владельца. Нет ключа — да (как до этапа 7); `false` ставит только /owner-legacy. */
export async function readLegacy(env) {
  return (await getJSON(env, "legacy")) !== false;
}

/** Прочитать состояние; на пустом KV первый запуск становится полом срока (как Switch.started()). */
async function currentState(env, now) {
  const st = await loadState(env);
  if (validMs(st.started_ms, now) === null) st.started_ms = now;
  st.life_ms = mergeLife(st, {}, now);
  return st;
}

// --- мост и Telegram -----------------------------------------------------------

/** Вызов моста (эталон — logbot/bridge.py). /exec отвечает 302: без redirect "follow" запрос не дойдёт. */
export async function callBridge(env, op, params = {}) {
  if (!env.BRIDGE_URL || !env.BRIDGE_SECRET) throw new BridgeError("bridge not configured");
  let resp;
  try {
    resp = await fetch(env.BRIDGE_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ secret: env.BRIDGE_SECRET, op, ...params }),
      redirect: "follow",
      signal: AbortSignal.timeout(BRIDGE_TIMEOUT_MS[op] ?? BRIDGE_TIMEOUT_DEFAULT_MS),
    });
  } catch (e) {
    throw new BridgeError(`${op}: ${e?.name || "fetch failed"}`);
  }
  if (resp.status !== 200) throw new BridgeError(`${op}: HTTP ${resp.status}`);
  let data;
  try {
    data = await resp.json();
  } catch {
    throw new BridgeError(`${op}: not JSON`);
  }
  if (!data || typeof data !== "object" || !data.ok) throw new BridgeError(`${op}: not ok`);
  return data;
}

/** Метод Bot API. Ошибка — TelegramError с кодом, без токена (он в адресе запроса). */
export async function tg(env, method, payload) {
  let resp;
  try {
    resp = await fetch(`${TG_API}/bot${env.KEEPER_BOT_TOKEN}/${method}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: AbortSignal.timeout(TG_TIMEOUT_MS),
    });
  } catch (e) {
    throw new TelegramError(`${method}: ${e?.name || "fetch failed"}`);
  }
  let data = null;
  try {
    data = await resp.json();
  } catch {
    // ниже — ошибка по статусу
  }
  if (!data || !data.ok) {
    const desc = data && typeof data.description === "string" ? ` ${data.description.slice(0, 200)}` : "";
    throw new TelegramError(`${method}: ${data?.error_code ?? resp.status}${desc}`);
  }
  return data.result;
}

/** Сообщение владельцу. Ошибку не пробрасывает, а возвращает false. */
async function sendOwner(env, text, markup) {
  try {
    const payload = { chat_id: env.OWNER_TELEGRAM_ID, text };
    if (markup) payload.reply_markup = markup;
    await tg(env, "sendMessage", payload);
    return true;
  } catch (e) {
    console.warn("keeper owner message:", e.name);
    return false;
  }
}

// --- суточный прогон -------------------------------------------------------------

/** Перечитать состояние из KV, применить `change` и сохранить. Возвращает новое состояние. */
async function updateState(env, now, change) {
  const st = await currentState(env, now);
  change(st);
  await saveState(env, st);
  return st;
}

/**
 * Один прогон cron. Возвращает список выполненных решений (для тестов).
 *
 * Пока прогон ждёт мост (до минуты) или Telegram, владелец может нажать «Я здесь», и onHere
 * запишет отметку в KV. Поэтому состояние не держится в памяти через сетевые вызовы:
 * перед каждой записью оно перечитывается, а перед срабатыванием план считается заново.
 * Отметка позже `now` прогона обрезается до `now` (validMs): признак сдвигается не больше чем на таймаут моста.
 */
export async function tick(env, now) {
  await env.KEEPER.put("cron", String(now));
  const done = (await readLegacy(env)) ? await legacyTick(env, now) : [];
  if (await botSilent(env, now)) done.push("bot_silent");
  return done;
}

/**
 * Пропал бот vetka: сигнала нет дольше BOT_GAP_MS — одно сообщение владельцу на перерыв, без данных людей.
 * Пока бот ни разу не присылал сигнал (новая схема не включена), молчит. → отправлено ли сообщение.
 */
async function botSilent(env, now) {
  const last = (await getJSON(env, "bot"))?.last_signal_ms;
  if (typeof last !== "number" || now - last < BOT_GAP_MS) return false;
  if ((await getJSON(env, "silent")) === last) return false;
  if (!(await sendOwner(env, T.BOT_SILENT))) return false;
  await env.KEEPER.put("silent", JSON.stringify(last));
  return true;
}

/** Прогон старой ветки владельца (до `migrate keeper on`): мост → план → fire | warn | bridge_silent. */
async function legacyTick(env, now) {
  let fromBridge = null;
  try {
    const d = await callBridge(env, "last_entry");
    fromBridge = { lastModified: d.last_modified_ms, lastHere: d.last_here_ms };
  } catch (e) {
    // Сбой моста признак жизни не меняет: срок считается от последнего известного значения.
    console.warn("keeper bridge:", e instanceof BridgeError ? e.message : e?.name);
  }
  const st = await updateState(env, now, (s) => {
    if (!fromBridge) return;
    s.bridge_ok_ms = now;
    s.life_ms = mergeLife(s, fromBridge, now);
  });

  const done = [];
  for (const act of plan(now, st)) {
    if (act === "fire") {
      // Отметка до отправки: сбой после отправки не даст второго сообщения в группу.
      // План проверяется на свежем состоянии: «Я здесь», пришедшее во время прогона, отменяет передачу.
      let life = null;
      await updateState(env, now, (s) => {
        if (plan(now, s).includes("fire")) life = s.fired_for = s.life_ms;
      });
      if (life === null) continue;
      done.push(act);
      try {
        await fire(env);
      } catch (e) {
        // Telegram явно не принял сообщение — повторим на следующем прогоне:
        // лишнее сообщение в группе лучше, чем ни одного (как logbot/switch.py)
        console.error("keeper fire failed:", e?.name);
        await updateState(env, now, (s) => {
          if (s.fired_for === life) delete s.fired_for;
        });
      }
    } else if (act === "warn7" || act === "warn2") {
      // Только владельцу, поэтому отметка после доставки: не дошло — повторим завтра.
      done.push(act);
      const life = st.life_ms;
      if (await sendOwner(env, warnText(now, life), hereMarkup())) {
        await updateState(env, now, (s) => {
          s.warn7_for = life;
          if (act === "warn2") s.warn2_for = life;
        });
      }
    } else if (act === "bridge_silent") {
      done.push(act);
      const ref = bridgeRef(st);
      if (await sendOwner(env, silentText(st.life_ms))) {
        await updateState(env, now, (s) => {
          s.silent_for = ref;
        });
      }
    }
  }
  return done;
}

/** Настоящее срабатывание. Единственное место, где хранитель пишет в группу наследников. */
export async function fire(env) {
  const heirsChat = env.HEIRS_CHAT_ID;
  if (!heirsChat) {
    await sendOwner(env, T.FIRED_NO_GROUP);
    return;
  }
  const raw = await env.KEEPER.get("heirs_text");
  for (const chunk of splitText(heirsText(raw, env.DRIVE_FOLDER_URL))) {
    await tg(env, "sendMessage", { chat_id: heirsChat, text: chunk });
  }
  console.warn("keeper fired");
  await sendOwner(env, T.FIRED_OWNER);
}

// --- вебхук -------------------------------------------------------------------------

/** Сравнение строк без раннего выхода: время не зависит от того, где они расходятся. */
export function safeEqual(a, b) {
  const x = new TextEncoder().encode(String(a));
  const y = new TextEncoder().encode(String(b));
  let diff = x.length ^ y.length;
  for (let i = 0; i < Math.max(x.length, y.length); i++) diff |= (x[i] ?? 0) ^ (y[i] ?? 0);
  return diff === 0;
}

function authorized(request, header, env, secret = env.TG_WEBHOOK_SECRET) {
  return Boolean(secret) && safeEqual(request.headers.get(header) ?? "", secret);
}

const SIGNAL_HEADER = "X-Keeper-Signal";

async function readBody(request) {
  try {
    const b = await request.json();
    return b && typeof b === "object" && !Array.isArray(b) ? b : null;
  } catch {
    return null;
  }
}

/**
 * Пакетный сигнал бота (docs/SPEC.md §6). Секрет → часы → записи людей (`put` только изменившихся, выпавшие из
 * сигнала удаляются) → `bot` → действия. Часы разошлись больше допуска — 409 и ни одной записи.
 */
export async function onSignal(request, env, now) {
  if (!authorized(request, SIGNAL_HEADER, env, env.KEEPER_SIGNAL_SECRET)) {
    return new Response("forbidden", { status: 403 });
  }
  const body = await readBody(request);
  if (!body || body.v !== PROTOCOL || !Array.isArray(body.people)) {
    return Response.json({ ok: false, error: "bad request" }, { status: 400 });
  }
  if (!checkClock(body.now_ms, now)) return Response.json({ ok: false, error: "clock" }, { status: 409 });

  const prevSignal = (await getJSON(env, "bot"))?.last_signal_ms;
  const botBack = typeof prevSignal === "number" && now - prevSignal >= BOT_GAP_MS;
  const oldIdx = await getJSON(env, "idx");
  const idx = [];
  const actions = [];
  for (const item of body.people) {
    const p = item?.p;
    if (typeof p !== "string" || !ALIAS.test(p) || idx.includes(p)) continue;
    idx.push(p);
    const key = `p:${p}`;
    const raw = await env.KEEPER.get(key);
    let rec = null;
    try {
      rec = raw ? JSON.parse(raw) : null;
    } catch {
      rec = null;
    }
    const next = mergePerson(rec, item, now, botBack);
    const text = JSON.stringify(next);
    if (text !== raw) await env.KEEPER.put(key, text);
    for (const act of planPerson(now, next, item.done)) actions.push({ p, act, for: personLife(next) });
  }
  for (const p of Array.isArray(oldIdx) ? oldIdx : []) {
    if (!idx.includes(p)) await env.KEEPER.delete(`p:${p}`);
  }
  idx.sort();
  if (JSON.stringify(idx) !== JSON.stringify(oldIdx)) await env.KEEPER.put("idx", JSON.stringify(idx));
  await env.KEEPER.put("bot", JSON.stringify({ last_signal_ms: now }));
  const cron = Number(await env.KEEPER.get("cron"));
  return Response.json({
    ok: true, v: PROTOCOL, now_ms: now, cron_ms: Number.isFinite(cron) && cron > 0 ? cron : null,
    legacy: await readLegacy(env), actions,
  });
}

/** Включить или выключить старую ветку владельца. Вызывает только `python -m logbot.migrate keeper on|off`. */
export async function onOwnerLegacy(request, env) {
  if (!authorized(request, SIGNAL_HEADER, env, env.KEEPER_SIGNAL_SECRET)) {
    return new Response("forbidden", { status: 403 });
  }
  const body = await readBody(request);
  if (!body || typeof body.legacy !== "boolean") {
    return Response.json({ ok: false, error: "bad request" }, { status: 400 });
  }
  if ((await readLegacy(env)) !== body.legacy) await env.KEEPER.put("legacy", JSON.stringify(body.legacy));
  return Response.json({ ok: true, legacy: await readLegacy(env) });
}

/** «Я здесь»: отметка у хранителя и в мосте (её видит и основной рубильник). */
async function onHere(env, now) {
  const st = await currentState(env, now);
  st.here_ms = now;
  st.life_ms = mergeLife(st, { here: now }, now);
  await saveState(env, st);
  try {
    await callBridge(env, "mark", { ts_ms: now });
    return T.HERE_THANKS;
  } catch (e) {
    console.warn("keeper mark:", e instanceof BridgeError ? e.message : e?.name);
    return T.HERE_THANKS_NO_BRIDGE;
  }
}

export async function handleUpdate(env, update, now) {
  const owner = String(env.OWNER_TELEGRAM_ID || "");
  if (!owner) return;
  // После `migrate keeper on` «Я здесь» здесь ничего не продлевает: срок ведёт vetka, мост старой папки не трогаем.
  const legacy = await readLegacy(env);
  const vetka = async () => vetkaStatusText((await getJSON(env, "bot"))?.last_signal_ms);
  const cq = update?.callback_query;
  if (cq) {
    if (String(cq.from?.id) !== owner || String(cq.message?.chat?.id) !== owner) return;
    const answer = cq.data !== "here" ? "" : legacy ? await onHere(env, now) : await vetka();
    try {
      await tg(env, "answerCallbackQuery", { callback_query_id: cq.id });
    } catch (e) {
      console.warn("keeper answerCallbackQuery:", e.name);
    }
    if (answer) await sendOwner(env, answer);
    return;
  }
  const m = update?.message;
  if (!m || String(m.from?.id) !== owner || m.chat?.type !== "private") return;
  if (!legacy) {
    await sendOwner(env, await vetka());
    return;
  }
  if (isHereText(m.text)) {
    await sendOwner(env, await onHere(env, now));
    return;
  }
  await sendOwner(env, statusText(now, await currentState(env, now)), hereMarkup());
}

async function onTg(request, env, now) {
  if (!authorized(request, "X-Telegram-Bot-Api-Secret-Token", env)) return new Response("forbidden", { status: 403 });
  let update;
  try {
    update = await request.json();
  } catch {
    return new Response("ok");
  }
  try {
    await handleUpdate(env, update, now);
  } catch (e) {
    // 200 всё равно: иначе Telegram будет повторять тот же апдейт
    console.error("keeper tg:", e?.name);
  }
  return new Response("ok");
}

/** Регистрация вебхука на себя. Секрет — заголовком X-Keeper-Secret, не в адресе. */
async function onSetup(request, env) {
  if (!authorized(request, "X-Keeper-Secret", env)) return new Response("forbidden", { status: 403 });
  const origin = new URL(request.url).origin;
  try {
    await tg(env, "setWebhook", {
      url: `${origin}/tg`,
      secret_token: env.TG_WEBHOOK_SECRET,
      allowed_updates: ["message", "callback_query"],
    });
    return Response.json({ ok: true });
  } catch (e) {
    return Response.json({ ok: false, error: e instanceof TelegramError ? e.message : e?.name }, { status: 502 });
  }
}

export default {
  async fetch(request, env) {
    useTexts(env.KEEPER_TEXTS);  // LOG-26 этап 11: закрытые тексты; без них — ошибка до любой отправки
    const { pathname } = new URL(request.url);
    if (request.method === "POST" && pathname === "/tg") return onTg(request, env, Date.now());
    if (request.method === "POST" && pathname === "/setup") return onSetup(request, env);
    if (request.method === "POST" && pathname === "/signal") return onSignal(request, env, Date.now());
    if (request.method === "POST" && pathname === "/owner-legacy") return onOwnerLegacy(request, env);
    return new Response("not found", { status: 404 });
  },

  async scheduled(controller, env, ctx) {
    useTexts(env.KEEPER_TEXTS);
    ctx.waitUntil(
      tick(env, Date.now()).catch((e) => {
        console.error("keeper tick:", e?.name);
      }),
    );
  },
};
