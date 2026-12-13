// Бот-хранитель: независимый от сервера сторож передачи дневника близким (docs/SPEC.md §6, docs/architecture.md).
// Бот vetka раз в 3 часа шлёт POST /signal с псевдонимами людей и признаками жизни, хранитель ведёт сроки в KV
// (`p:<псевдоним>`) и отвечает, кому пора warn30 / warn14 / warn3 / fire; исполняет бот. Владелец идёт той же
// общей передачей, что и все (LOG-40). Пропал бот — владельцу одно сообщение на перерыв, срабатываний нет.
// LOG-40: старой ветки владельца (мост, 134 дня, группа log_diary, /owner-legacy) нет. Её ключи KV `state`,
// `heirs_text` и `legacy` не стираются, но и не читаются.
// В журнал не пишутся тела запросов, токены и псевдонимы: только тип ошибки.

import { T, useTexts, ALIAS, BOT_GAP_MS, PROTOCOL, checkClock, mergePerson, planPerson, personLife, vetkaStatusText } from "./logic.js";

const TG_API = "https://api.telegram.org";
const TG_TIMEOUT_MS = 30_000;

export class TelegramError extends Error {
  name = "TelegramError";
}

// --- KV и Telegram -----------------------------------------------------------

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
async function sendOwner(env, text) {
  try {
    await tg(env, "sendMessage", { chat_id: env.OWNER_TELEGRAM_ID, text });
    return true;
  } catch (e) {
    console.warn("keeper owner message:", e.name);
    return false;
  }
}

// --- суточный прогон -------------------------------------------------------------

/** Один прогон cron: отметка `cron` (её видит бот в ответе на сигнал) и проверка, не пропал ли бот. → решения (для тестов). */
export async function tick(env, now) {
  await env.KEEPER.put("cron", String(now));
  const done = [];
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
    ok: true, v: PROTOCOL, now_ms: now, cron_ms: Number.isFinite(cron) && cron > 0 ? cron : null, actions,
  });
}

/**
 * Любое сообщение владельца и кнопка «Я здесь» из старых сообщений хранителя — статус: срок ведёт vetka, когда был
 * последний сигнал. Ничего не продлевает и не пишет в KV. Чужие id и не личный чат — без ответа.
 */
export async function handleUpdate(env, update, now) {
  const owner = String(env.OWNER_TELEGRAM_ID || "");
  if (!owner) return;
  const vetka = async () => vetkaStatusText((await getJSON(env, "bot"))?.last_signal_ms);
  const cq = update?.callback_query;
  if (cq) {
    if (String(cq.from?.id) !== owner || String(cq.message?.chat?.id) !== owner) return;
    try {
      await tg(env, "answerCallbackQuery", { callback_query_id: cq.id });
    } catch (e) {
      console.warn("keeper answerCallbackQuery:", e.name);
    }
    if (cq.data === "here") await sendOwner(env, await vetka());
    return;
  }
  const m = update?.message;
  if (!m || String(m.from?.id) !== owner || m.chat?.type !== "private") return;
  await sendOwner(env, await vetka());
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
