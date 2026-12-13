// Тесты Worker на фейковых KV и fetch: сеть не нужна, Cloudflare тоже.
import { test, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";

import worker, { tick, handleUpdate, safeEqual, onSignal, onOwnerLegacy } from "./worker.js";
import { readFileSync } from "node:fs";

import { DAY_MS, HOUR_MS, T, useTexts } from "./logic.js";

// LOG-26 этап 11: тексты хранителя закрыты; заглушки с теми же ключами (формулировки — tests/test_keeper_texts.py бота)
const STUB_TEXTS = readFileSync(new URL("../tests/fixtures/behavior/keeper.json", import.meta.url), "utf8");
useTexts(STUB_TEXTS);

const OWNER = "111";
const HEIRS = "-100222";
const BRIDGE = "https://script.google.com/macros/s/TEST/exec";
const WEBHOOK_SECRET = "webhook-secret-value";
const SIGNAL_SECRET = "signal-secret-value";
const T0 = Date.UTC(2027, 0, 10, 9, 0, 0);
const day = (n) => T0 + n * DAY_MS;

class FakeKV {
  constructor() {
    this.data = new Map();
    this.puts = [];
    this.deletes = [];
  }
  async get(k) {
    return this.data.has(k) ? this.data.get(k) : null;
  }
  async put(k, v) {
    this.puts.push(k);
    this.data.set(k, String(v));
  }
  async delete(k) {
    this.deletes.push(k);
    this.data.delete(k);
  }
}

function makeEnv(over = {}) {
  return {
    KEEPER: new FakeKV(),
    KEEPER_BOT_TOKEN: "123:TOKEN",
    KEEPER_TEXTS: STUB_TEXTS,
    OWNER_TELEGRAM_ID: OWNER,
    HEIRS_CHAT_ID: HEIRS,
    BRIDGE_URL: BRIDGE,
    BRIDGE_SECRET: "bridge-secret",
    TG_WEBHOOK_SECRET: WEBHOOK_SECRET,
    DRIVE_FOLDER_URL: "https://drive.example/folder",
    KEEPER_SIGNAL_SECRET: SIGNAL_SECRET,
    ...over,
  };
}

/** Фейковый fetch: мост и Telegram. Все вызовы пишутся в `calls`. */
let calls;
let bridge; // { mode: "ok" | "down", reply }
let tgFail; // (method, body) => true — Telegram отвечает ошибкой
const realFetch = globalThis.fetch;

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), { status, headers: { "Content-Type": "application/json" } });
}

beforeEach(() => {
  calls = [];
  bridge = { mode: "ok", reply: { last_modified_ms: 0, last_here_ms: 0 } };
  tgFail = () => false;
  globalThis.fetch = async (url, init = {}) => {
    const body = init.body ? JSON.parse(init.body) : null;
    const u = new URL(url);
    calls.push({ host: u.host, url: String(url), init, body });
    if (String(url) === BRIDGE) {
      if (bridge.mode === "down") throw new TypeError("network down");
      if (bridge.gate && body.op === "last_entry") await bridge.gate;
      return json({ ok: true, last_day: null, ...bridge.reply, ...(body.op === "mark" ? { last_here_ms: body.ts_ms } : {}) });
    }
    if (u.host === "api.telegram.org") {
      const method = u.pathname.split("/").pop();
      if (tgFail(method, body)) return json({ ok: false, error_code: 400, description: "Bad Request: chat not found" }, 400);
      return json({ ok: true, result: method === "sendMessage" ? { message_id: 1 } : true });
    }
    throw new Error(`unexpected host ${u.host}`);
  };
});

afterEach(() => {
  globalThis.fetch = realFetch;
});

const sends = () => calls.filter((c) => c.url.endsWith("/sendMessage")).map((c) => c.body);
const toHeirs = () => sends().filter((b) => String(b.chat_id) === HEIRS);
const toOwner = () => sends().filter((b) => String(b.chat_id) === OWNER);
const bridgeCalls = () => calls.filter((c) => c.url === BRIDGE);
const state = async (env) => JSON.parse(await env.KEEPER.get("state"));

function tgRequest(update, secret = WEBHOOK_SECRET, path = "/tg") {
  const headers = { "Content-Type": "application/json" };
  if (secret !== null) headers["X-Telegram-Bot-Api-Secret-Token"] = secret;
  return new Request(`https://log-keeper.example.workers.dev${path}`, {
    method: "POST", headers, body: JSON.stringify(update),
  });
}

const hereMessage = (from = OWNER) => ({
  update_id: 1, message: { message_id: 5, from: { id: Number(from) }, chat: { id: Number(from), type: "private" }, text: T.HERE_BUTTON },
});

// --- вебхук ---------------------------------------------------------------------

test("/tg без заголовка секрета → 403, апдейт не обработан", async () => {
  const env = makeEnv();
  const r = await worker.fetch(tgRequest(hereMessage(), null), env);
  assert.equal(r.status, 403);
  assert.equal(calls.length, 0);
  assert.equal(await env.KEEPER.get("state"), null);
});

test("/tg с неверным секретом → 403", async () => {
  const env = makeEnv();
  for (const bad of ["", "webhook-secret-valuE", "webhook-secret-value-longer", "x"]) {
    const r = await worker.fetch(tgRequest(hereMessage(), bad), env);
    assert.equal(r.status, 403, bad);
  }
  assert.equal(calls.length, 0);
});

test("/tg при незаданном TG_WEBHOOK_SECRET → 403 даже с пустым заголовком", async () => {
  const env = makeEnv({ TG_WEBHOOK_SECRET: "" });
  const r = await worker.fetch(tgRequest(hereMessage(), ""), env);
  assert.equal(r.status, 403);
});

test("«Я здесь» от владельца: отметка в KV и mark в мост с redirect follow", async () => {
  const env = makeEnv();
  const now = Date.now();
  const r = await worker.fetch(tgRequest(hereMessage()), env);
  assert.equal(r.status, 200);
  const st = await state(env);
  assert.ok(st.here_ms >= now);
  assert.equal(st.life_ms, st.here_ms);
  const [mark] = bridgeCalls();
  assert.equal(mark.body.op, "mark");
  assert.equal(mark.body.ts_ms, st.here_ms);
  assert.equal(mark.body.secret, "bridge-secret");
  assert.equal(mark.init.redirect, "follow");
  assert.equal(mark.init.method, "POST");
  assert.equal(toOwner().length, 1);
  assert.equal(toOwner()[0].text, T.HERE_THANKS);
});

test("кнопка «Я здесь» от владельца: отметка, answerCallbackQuery, ответ", async () => {
  const env = makeEnv();
  const update = {
    update_id: 2,
    callback_query: { id: "cq1", data: "here", from: { id: Number(OWNER) }, message: { message_id: 9, chat: { id: Number(OWNER), type: "private" } } },
  };
  await worker.fetch(tgRequest(update), env);
  assert.ok((await state(env)).here_ms > 0);
  assert.ok(calls.some((c) => c.url.endsWith("/answerCallbackQuery") && c.body.callback_query_id === "cq1"));
  assert.equal(bridgeCalls()[0].body.op, "mark");
});

test("«Я здесь» при упавшем мосте: отметка у хранителя есть, владелец предупреждён", async () => {
  const env = makeEnv();
  bridge.mode = "down";
  await worker.fetch(tgRequest(hereMessage()), env);
  assert.ok((await state(env)).here_ms > 0);
  assert.equal(toOwner()[0].text, T.HERE_THANKS_NO_BRIDGE);
});

test("«Я здесь» от чужого id или не из личного чата — состояние не меняется, ответа нет", async () => {
  const env = makeEnv();
  await worker.fetch(tgRequest(hereMessage("999")), env);
  const group = hereMessage();
  group.message.chat = { id: Number(HEIRS), type: "supergroup" };
  await worker.fetch(tgRequest(group), env);
  const cq = { update_id: 3, callback_query: { id: "x", data: "here", from: { id: 999 }, message: { chat: { id: 999 } } } };
  await worker.fetch(tgRequest(cq), env);
  assert.equal(await env.KEEPER.get("state"), null);
  assert.equal(calls.length, 0);
});

test("другое сообщение владельца — статус с кнопкой, признак жизни не меняется", async () => {
  const env = makeEnv();
  const now = day(5);
  await env.KEEPER.put("state", JSON.stringify({ started_ms: T0, life_ms: T0 }));
  await handleUpdate(env, { message: { from: { id: Number(OWNER) }, chat: { id: Number(OWNER), type: "private" }, text: "/status" } }, now);
  assert.equal((await state(env)).life_ms, T0);
  assert.equal(toOwner().length, 1);
  assert.ok(toOwner()[0].text.startsWith(T.STATUS.split(" ")[0]) && toOwner()[0].text.endsWith(" 129"));
  assert.equal(toOwner()[0].reply_markup.inline_keyboard[0][0].callback_data, "here");
  assert.equal(bridgeCalls().length, 0);
});

test("/setup без секрета или с неверным → 403, setWebhook не вызван", async () => {
  const env = makeEnv();
  for (const headers of [{}, { "X-Keeper-Secret": "nope" }, { "X-Telegram-Bot-Api-Secret-Token": WEBHOOK_SECRET }]) {
    const r = await worker.fetch(new Request("https://k.example.workers.dev/setup", { method: "POST", headers }), env);
    assert.equal(r.status, 403);
  }
  assert.equal(calls.length, 0);
});

test("/setup с секретом регистрирует вебхук на /tg с secret_token", async () => {
  const env = makeEnv();
  const r = await worker.fetch(
    new Request("https://k.example.workers.dev/setup", { method: "POST", headers: { "X-Keeper-Secret": WEBHOOK_SECRET } }), env,
  );
  assert.equal(r.status, 200);
  assert.deepEqual(await r.json(), { ok: true });
  const [c] = calls;
  assert.ok(c.url.endsWith("/setWebhook"));
  assert.equal(c.body.url, "https://k.example.workers.dev/tg");
  assert.equal(c.body.secret_token, WEBHOOK_SECRET);
  assert.deepEqual(c.body.allowed_updates, ["message", "callback_query"]);
});

test("прочие пути → 404", async () => {
  const env = makeEnv();
  assert.equal((await worker.fetch(new Request("https://k.example/tg"), env)).status, 404);
  assert.equal((await worker.fetch(new Request("https://k.example/", { method: "POST" }), env)).status, 404);
});

test("safeEqual", () => {
  assert.ok(safeEqual("abc", "abc"));
  assert.ok(!safeEqual("abc", "abd"));
  assert.ok(!safeEqual("abc", "ab"));
  assert.ok(!safeEqual("", "a"));
});

// --- суточный прогон ---------------------------------------------------------------

test("cron через scheduled: прогон идёт через ctx.waitUntil", async () => {
  const env = makeEnv();
  const pending = [];
  await worker.scheduled({ cron: "0 9 * * *" }, env, { waitUntil: (p) => pending.push(p) });
  await Promise.all(pending);
  assert.equal(bridgeCalls()[0].body.op, "last_entry");
  assert.equal(bridgeCalls()[0].init.redirect, "follow");
  assert.ok((await state(env)).bridge_ok_ms > 0);
});

test("148 суточных прогонов без признака жизни: −7, −2 по разу и ровно одно сообщение в группу", async () => {
  const env = makeEnv();
  const log = [];
  for (let n = 0; n <= 148; n++) {
    const before = toHeirs().length;
    const acts = await tick(env, day(n));
    log.push(...acts.map((a) => `${n}:${a}`));
    if (!acts.includes("fire")) assert.equal(toHeirs().length, before, `день ${n}: в группу без срабатывания`);
  }
  assert.deepEqual(log, ["127:warn7", "132:warn2", "134:fire"]);
  assert.equal(toHeirs().length, 1);
  assert.ok(toHeirs()[0].text.startsWith(T.FALLBACK_HEIRS.split(" ")[0]));
  assert.ok(toHeirs()[0].text.includes("https://drive.example/folder"));
  const warnHead = T.WARN.split(" ")[0];
  assert.equal(toOwner().filter((b) => b.text.startsWith(warnHead) || b.text === T.FIRED_OWNER).length, 3); // −7, −2, «отправлено»
  // хосты — только мост и Telegram, сервер дневника не опрашивается
  assert.deepEqual([...new Set(calls.map((c) => c.host))].sort(), ["api.telegram.org", "script.google.com"]);
});

test("запись на Диске продлевает срок; дни до срока считаются от неё", async () => {
  const env = makeEnv();
  await tick(env, day(0));
  bridge.reply = { last_modified_ms: day(40), last_here_ms: 0 };
  await tick(env, day(40));
  bridge.reply = { last_modified_ms: 0, last_here_ms: 0 }; // январь: пустая папка нового года
  const log = [];
  for (let n = 41; n <= 180; n++) log.push(...(await tick(env, day(n))).map((a) => `${n}:${a}`));
  assert.deepEqual(log, ["167:warn7", "172:warn2", "174:fire"]);
});

test("текст наследникам из KV heirs_text, {link} подставлен, длинный — частями", async () => {
  const env = makeEnv();
  const para = "абв ".repeat(500).trim();
  await env.KEEPER.put("heirs_text", `Папка: {link}\n\n${Array(5).fill(para).join("\n\n")}`);
  await env.KEEPER.put("state", JSON.stringify({ started_ms: T0, life_ms: T0, bridge_ok_ms: day(134) }));
  await tick(env, day(134));
  const parts = toHeirs();
  assert.ok(parts.length > 1);
  assert.ok(parts.every((p) => p.text.length <= 4096));
  assert.ok(parts[0].text.startsWith("Папка: https://drive.example/folder"));
});

test("Telegram не принял сообщение в группу: отметка снята, повтор на следующем прогоне", async () => {
  const env = makeEnv();
  await env.KEEPER.put("state", JSON.stringify({ started_ms: T0, life_ms: T0, bridge_ok_ms: day(134) }));
  tgFail = (method, body) => method === "sendMessage" && String(body.chat_id) === HEIRS;
  assert.deepEqual(await tick(env, day(134)), ["fire"]);
  assert.equal((await state(env)).fired_for, undefined);
  tgFail = () => false;
  assert.deepEqual(await tick(env, day(135)), ["fire"]);
  assert.equal((await state(env)).fired_for, T0);
  assert.deepEqual(await tick(env, day(136)), []);
  // одно неудачное и одно удачное сообщение в группу
  assert.equal(toHeirs().length, 2);
});

test("«Я здесь», пока прогон ждёт мост на 134-й день: отметка сохраняется, передачи нет", async () => {
  const env = makeEnv();
  await env.KEEPER.put("state", JSON.stringify({ started_ms: T0, life_ms: T0, bridge_ok_ms: day(133) }));
  let release;
  bridge.gate = new Promise((r) => (release = r));
  const run = tick(env, day(134));
  await new Promise((r) => setImmediate(r)); // прогон дошёл до вызова last_entry и ждёт
  assert.equal(bridgeCalls().length, 1);
  const hereAt = day(134) + 30_000;
  await handleUpdate(env, hereMessage(), hereAt);
  release();
  const acts = await run;
  assert.ok(!acts.includes("fire"));
  assert.equal(toHeirs().length, 0);
  const st = await state(env);
  assert.equal(st.here_ms, hereAt);
  // «Я здесь» позже начала прогона, поэтому validMs обрезает его до `now` прогона: разница не больше таймаута моста
  assert.equal(st.life_ms, day(134));
  assert.equal(st.fired_for, undefined);
  // следующий прогон тоже не срабатывает: срок считается от «Я здесь»
  bridge.gate = null;
  assert.ok(!(await tick(env, day(135))).includes("fire"));
  assert.equal(toHeirs().length, 0);
});

test("отметка о срабатывании ставится до отправки", async () => {
  const env = makeEnv();
  await env.KEEPER.put("state", JSON.stringify({ started_ms: T0, life_ms: T0, bridge_ok_ms: day(134) }));
  let seen;
  tgFail = (method, body) => {
    if (String(body?.chat_id) === HEIRS) seen = JSON.parse(env.KEEPER.data.get("state")).fired_for;
    return false;
  };
  await tick(env, day(134));
  assert.equal(seen, T0);
});

test("без HEIRS_CHAT_ID: срок вышел — пишет только владельцу", async () => {
  const env = makeEnv({ HEIRS_CHAT_ID: "" });
  await env.KEEPER.put("state", JSON.stringify({ started_ms: T0, life_ms: T0, bridge_ok_ms: day(134) }));
  assert.deepEqual(await tick(env, day(134)), ["fire"]);
  assert.equal(sends().length, 1);
  assert.equal(String(sends()[0].chat_id), OWNER);
  assert.equal(sends()[0].text, T.FIRED_NO_GROUP);
});

test("мост падает 3 прогона подряд: одно предупреждение владельцу, в группу ничего, признак не тронут", async () => {
  const env = makeEnv();
  await tick(env, day(0)); // мост ответил
  bridge.mode = "down";
  const log = [];
  for (let n = 1; n <= 6; n++) log.push(...(await tick(env, day(n))).map((a) => `${n}:${a}`));
  assert.deepEqual(log, ["3:bridge_silent"]);
  const silent = toOwner().filter((b) => b.text.startsWith(T.BRIDGE_SILENT.split(" ")[0]));
  assert.equal(silent.length, 1);
  assert.equal(toHeirs().length, 0);
  assert.equal((await state(env)).life_ms, T0);
  assert.equal((await state(env)).bridge_ok_ms, day(0));
});

test("мост ответил ошибкой (ok: false или HTTP 500) — тоже молчание, признак не тронут", async () => {
  const env = makeEnv();
  await env.KEEPER.put("state", JSON.stringify({ started_ms: T0, life_ms: day(1), bridge_ok_ms: day(1) }));
  globalThis.fetch = (orig => async (url, init) => {
    if (String(url) === BRIDGE) {
      calls.push({ host: "script.google.com", url: BRIDGE, init, body: JSON.parse(init.body) });
      return json({ ok: false, error: "boom" });
    }
    return orig(url, init);
  })(globalThis.fetch);
  await tick(env, day(2));
  const st = await state(env);
  assert.equal(st.life_ms, day(1));
  assert.equal(st.bridge_ok_ms, day(1));
});

test("предупреждение не доставлено — отметки нет, повтор на следующем прогоне", async () => {
  const env = makeEnv();
  await env.KEEPER.put("state", JSON.stringify({ started_ms: T0, life_ms: T0, bridge_ok_ms: day(127) }));
  tgFail = () => true;
  assert.deepEqual(await tick(env, day(127)), ["warn7"]);
  assert.equal((await state(env)).warn7_for, undefined);
  tgFail = () => false;
  assert.deepEqual(await tick(env, day(128)), ["warn7"]);
  assert.equal((await state(env)).warn7_for, T0);
  assert.equal(toHeirs().length, 0);
});

test("первая выкладка при давней последней записи не запускает передачу", async () => {
  const env = makeEnv();
  bridge.reply = { last_modified_ms: day(-100), last_here_ms: 0 };
  assert.deepEqual(await tick(env, day(0)), []);
  assert.equal((await state(env)).life_ms, day(0));
});

test("мост не настроен — запросов к нему нет, признак не тронут", async () => {
  const env = makeEnv({ BRIDGE_URL: "" });
  await tick(env, day(0));
  assert.equal(bridgeCalls().length, 0);
  assert.equal((await state(env)).bridge_ok_ms, undefined);
});

// --- общая передача близким (этап 7) -----------------------------------------------

const A = "a".repeat(32);
const B = "b".repeat(32);

function signalRequest(body, secret = SIGNAL_SECRET, path = "/signal") {
  const headers = { "Content-Type": "application/json" };
  if (secret !== null) headers["X-Keeper-Signal"] = secret;
  return new Request(`https://log-keeper.example.workers.dev${path}`, {
    method: "POST", headers, body: JSON.stringify(body),
  });
}

const person = (p, last_ms, done = {}, frozen = false) =>
  frozen ? { p, frozen: true, done } : { p, last_ms, frozen: false, done };

async function signal(env, now, people, botNow = now) {
  const r = await onSignal(signalRequest({ v: 2, now_ms: botNow, people }), env, now);
  return { status: r.status, body: await r.json() };
}

async function ownerLegacy(env, legacy, secret = SIGNAL_SECRET) {
  return onOwnerLegacy(signalRequest({ legacy }, secret, "/owner-legacy"), env);
}

test("/signal без секрета, с неверным или при незаданном KEEPER_SIGNAL_SECRET → 403, KV не тронут", async () => {
  for (const [secret, over] of [[null, {}], ["wrong", {}], ["", { KEEPER_SIGNAL_SECRET: "" }]]) {
    const env = makeEnv(over);
    const r = await worker.fetch(signalRequest({ v: 2, now_ms: Date.now(), people: [] }, secret), env);
    assert.equal(r.status, 403);
    assert.deepEqual(env.KEEPER.puts, []);
  }
});

test("/owner-legacy без секрета → 403, legacy не меняется", async () => {
  const env = makeEnv();
  const r = await worker.fetch(signalRequest({ legacy: false }, null, "/owner-legacy"), env);
  assert.equal(r.status, 403);
  assert.equal(await env.KEEPER.get("legacy"), null);
  assert.equal((await ownerLegacy(env, false, "wrong")).status, 403);
});

test("расхождение часов → 409 без единой записи", async () => {
  const env = makeEnv();
  const { status, body } = await signal(env, T0, [person(A, T0)], T0 + 11 * 60_000);
  assert.equal(status, 409);
  assert.equal(body.error, "clock");
  assert.deepEqual(env.KEEPER.puts, []);
});

test("сигнал: запись человека, idx и bot; ответ v2 с legacy и cron_ms; повтор пишет только bot", async () => {
  const env = makeEnv();
  await tick(env, T0 - HOUR_MS);
  const { status, body } = await signal(env, T0, [person(A, T0 - DAY_MS)]);
  assert.equal(status, 200);
  assert.deepEqual(body, { ok: true, v: 2, now_ms: T0, cron_ms: T0 - HOUR_MS, legacy: true, actions: [] });
  assert.deepEqual(JSON.parse(await env.KEEPER.get(`p:${A}`)), { life_ms: T0 - DAY_MS, floor_ms: T0, frozen: false });
  assert.deepEqual(JSON.parse(await env.KEEPER.get("idx")), [A]);
  env.KEEPER.puts = [];
  await signal(env, T0 + 3 * HOUR_MS, [person(A, T0 - DAY_MS)]);
  assert.deepEqual(env.KEEPER.puts, ["bot"]);
  // сигнал ничего не шлёт сам и не знает ни chat_id, ни ссылок
  assert.equal(calls.filter((c) => c.host === "api.telegram.org").length, 0);
});

test("человек, выпавший из сигнала, удаляется из KV", async () => {
  const env = makeEnv();
  await signal(env, T0, [person(A, T0), person(B, T0)]);
  await signal(env, T0 + HOUR_MS, [person(B, T0)]);
  assert.equal(await env.KEEPER.get(`p:${A}`), null);
  assert.deepEqual(env.KEEPER.deletes, [`p:${A}`]);
  assert.deepEqual(JSON.parse(await env.KEEPER.get("idx")), [B]);
});

test("мусорные псевдонимы пропускаются, кривое тело → 400 без записи", async () => {
  const env = makeEnv();
  const { body } = await signal(env, T0, [person("x", T0), person("A".repeat(32), T0), null]);
  assert.deepEqual(JSON.parse(await env.KEEPER.get("idx")), []);
  assert.deepEqual(body.actions, []);
  const env2 = makeEnv();
  const r = await onSignal(signalRequest({ v: 1, now_ms: T0, people: [] }), env2, T0);
  assert.equal(r.status, 400);
  assert.deepEqual(env2.KEEPER.puts, []);
});

test("120 дней тишины: warn30, warn14, warn3, fire через сутки после warn3; без warn3 — нет fire", async () => {
  const env = makeEnv();
  const done = {};
  const log = [];
  for (let h = 0; h <= 128 * 24; h += 3) {
    const now = T0 + h * HOUR_MS;
    const { body } = await signal(env, now, [person(A, T0, { ...done })]);
    for (const a of body.actions) {
      assert.equal(a.p, A);
      assert.equal(a.for, T0);
      log.push(`${h / 24}:${a.act}`);
      if (a.act === "warn30") done.warn30 = a.for;
      if (a.act === "warn14") done.warn14 = a.for;
      if (a.act === "warn3") Object.assign(done, { warn14: a.for, warn3: a.for, warn3_at: now });
      if (a.act === "fire") done.fired = a.for;
    }
  }
  assert.deepEqual(log, ["90:warn30", "106:warn14", "117:warn3", "120:fire"]);
  // бот так и не доставил warn3 → после срока он повторяется, fire нет
  const env2 = makeEnv();
  let last;
  for (let h = 0; h <= 123 * 24; h += 3) last = await signal(env2, T0 + h * HOUR_MS, [person(A, T0, { warn14: T0 })]);
  assert.deepEqual(last.body.actions.map((a) => a.act), ["warn3"]);
});

test("старый бот без отметки warn30: warn30 повторяется до срока warn14, дальше — как прежде", async () => {
  const env = makeEnv();
  const done = {};
  const log = [];
  for (let h = 0; h <= 128 * 24; h += 3) {
    const now = T0 + h * HOUR_MS;
    const { body } = await signal(env, now, [person(A, T0, { ...done })]);
    for (const a of body.actions) {
      if (a.act !== "warn30") log.push(`${h / 24}:${a.act}`); // warn30 старый бот пропускает (skip)
      if (a.act === "warn14") done.warn14 = a.for;
      if (a.act === "warn3") Object.assign(done, { warn14: a.for, warn3: a.for, warn3_at: now });
      if (a.act === "fire") done.fired = a.for;
    }
  }
  assert.deepEqual(log, ["106:warn14", "117:warn3", "120:fire"]);
});

test("заморозка: действий нет; разморозка — пол «сейчас», срок отсчитывается заново", async () => {
  const env = makeEnv();
  await signal(env, T0, [person(A, T0)]);
  assert.deepEqual((await signal(env, day(128), [person(A, null, {}, true)])).body.actions, []);
  const rec = JSON.parse(await env.KEEPER.get(`p:${A}`));
  assert.equal(rec.frozen, true);
  assert.deepEqual((await signal(env, day(129), [person(A, T0)])).body.actions, []);
  assert.equal(JSON.parse(await env.KEEPER.get(`p:${A}`)).floor_ms, day(129));
});

test("пол после перерыва бота: возврат через сутки не даёт срабатывания по старому сроку", async () => {
  const env = makeEnv();
  await signal(env, T0, [person(A, T0)]);
  await signal(env, day(10), [person(A, T0)]); // перерыв 10 дней
  assert.equal(JSON.parse(await env.KEEPER.get(`p:${A}`)).floor_ms, day(10));
  assert.deepEqual((await signal(env, day(123), [person(A, T0)])).body.actions, []);
});

test("признак из будущего отброшен", async () => {
  const env = makeEnv();
  await signal(env, T0, [person(A, T0 + 30 * DAY_MS)]);
  assert.equal(JSON.parse(await env.KEEPER.get(`p:${A}`)).life_ms, null);
});

test("сигнал не меняет legacy; /owner-legacy пишет ключ только при изменении", async () => {
  const env = makeEnv();
  await signal(env, T0, [person(A, T0)]);
  assert.equal(await env.KEEPER.get("legacy"), null);
  let r = await ownerLegacy(env, false);
  assert.deepEqual(await r.json(), { ok: true, legacy: false });
  r = await ownerLegacy(env, false);
  assert.deepEqual(await r.json(), { ok: true, legacy: false });
  assert.equal(env.KEEPER.puts.filter((k) => k === "legacy").length, 1);
  assert.equal((await signal(env, T0 + HOUR_MS, [])).body.legacy, false);
  assert.equal(await env.KEEPER.get("legacy"), "false");
  assert.equal((await onOwnerLegacy(signalRequest({ legacy: "no" }, SIGNAL_SECRET, "/owner-legacy"), env)).status, 400);
  r = await worker.fetch(signalRequest({ legacy: true }, SIGNAL_SECRET, "/owner-legacy"), env);
  assert.deepEqual(await r.json(), { ok: true, legacy: true });
});

test("legacy tick без сигналов — как раньше; legacy=false → мост не вызывается и в группу ничего", async () => {
  const env = makeEnv();
  assert.deepEqual(await tick(env, day(0)), []);
  assert.equal(bridgeCalls().length, 1);
  await ownerLegacy(env, false);
  calls = [];
  for (let n = 1; n <= 148; n++) assert.deepEqual(await tick(env, day(n)), []);
  assert.equal(bridgeCalls().length, 0);
  assert.equal(toHeirs().length, 0);
  assert.equal(sends().length, 0); // бот ни разу не присылал сигнал — сообщать не о чем
});

test("owner-legacy off survives bot silence: без сигналов cron не будит старую ветку, владельцу только BOT_SILENT", async () => {
  const env = makeEnv();
  await signal(env, T0, [person(A, T0)]);
  await ownerLegacy(env, false);
  const acts = [];
  for (let n = 1; n <= 148; n++) acts.push(...(await tick(env, day(n))));
  assert.deepEqual(acts, ["bot_silent"]);
  assert.equal(bridgeCalls().length, 0);
  assert.equal(toHeirs().length, 0);
  assert.deepEqual(toOwner().map((b) => b.text), [T.BOT_SILENT]);
  assert.equal(await env.KEEPER.get("legacy"), "false");
});

test("bot silent → owner once, no fire: одно сообщение на перерыв, без данных людей; новый перерыв — новое", async () => {
  const env = makeEnv({ BRIDGE_URL: "" });
  const silent = () => toOwner().filter((b) => b.text === T.BOT_SILENT);
  await signal(env, T0, [person(A, T0 - 119 * DAY_MS)]);
  await tick(env, T0 + 19 * HOUR_MS);
  assert.equal(silent().length, 0);
  for (let n = 1; n <= 5; n++) await tick(env, day(n));
  assert.equal(silent().length, 1);
  assert.ok(!JSON.stringify(calls).includes(A));
  await signal(env, day(6), [person(A, T0)]);
  for (let n = 7; n <= 9; n++) await tick(env, day(n));
  assert.equal(silent().length, 2);
  assert.equal(toHeirs().length, 0);
});

test("BOT_SILENT не доставлен — повтор на следующем прогоне", async () => {
  const env = makeEnv({ BRIDGE_URL: "" });
  await signal(env, T0, []);
  tgFail = () => true;
  assert.deepEqual(await tick(env, day(2)), []);
  tgFail = () => false;
  assert.deepEqual(await tick(env, day(3)), ["bot_silent"]);
});

test("после legacy=false «Я здесь» у хранителя не трогает мост и отвечает, что срок ведёт vetka", async () => {
  const env = makeEnv();
  await ownerLegacy(env, false);
  await handleUpdate(env, hereMessage(), T0);
  await handleUpdate(env, {
    update_id: 2, callback_query: { id: "q", data: "here", from: { id: Number(OWNER) }, message: { chat: { id: Number(OWNER) } } },
  }, T0);
  assert.equal(bridgeCalls().length, 0);
  assert.equal(await env.KEEPER.get("state"), null);
  const texts = toOwner().map((b) => b.text);
  assert.equal(texts.length, 2);
  for (const t of texts) assert.equal(t, T.STATUS_VETKA.replace("{bot}", T.SIGNAL_NEVER));
});

test("маршруты /signal и /owner-legacy только POST", async () => {
  const env = makeEnv();
  for (const path of ["/signal", "/owner-legacy"]) {
    const r = await worker.fetch(new Request(`https://log-keeper.example.workers.dev${path}`), env);
    assert.equal(r.status, 404);
  }
});
