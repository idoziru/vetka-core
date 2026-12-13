// Тесты Worker на фейковых KV и fetch: сеть не нужна, Cloudflare тоже.
import { test, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";

import worker, { tick, handleUpdate, safeEqual, onSignal } from "./worker.js";
import { readFileSync } from "node:fs";

import { DAY_MS, HOUR_MS, T, useTexts } from "./logic.js";

// LOG-26 этап 11: тексты хранителя закрыты; заглушки с теми же ключами (формулировки — tests/test_keeper_texts.py бота)
const STUB_TEXTS = readFileSync(new URL("../tests/fixtures/behavior/keeper.json", import.meta.url), "utf8");
useTexts(STUB_TEXTS);

const OWNER = "111";
const GROUP = "-100222";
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
    TG_WEBHOOK_SECRET: WEBHOOK_SECRET,
    KEEPER_SIGNAL_SECRET: SIGNAL_SECRET,
    ...over,
  };
}

/** Фейковый fetch: только Telegram. Все вызовы пишутся в `calls`. */
let calls;
let tgFail; // (method, body) => true — Telegram отвечает ошибкой
const realFetch = globalThis.fetch;

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), { status, headers: { "Content-Type": "application/json" } });
}

beforeEach(() => {
  calls = [];
  tgFail = () => false;
  globalThis.fetch = async (url, init = {}) => {
    const body = init.body ? JSON.parse(init.body) : null;
    const u = new URL(url);
    calls.push({ host: u.host, url: String(url), init, body });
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
const toOwner = () => sends().filter((b) => String(b.chat_id) === OWNER);
const vetkaNever = () => T.STATUS_VETKA.replace("{bot}", T.SIGNAL_NEVER);

function tgRequest(update, secret = WEBHOOK_SECRET, path = "/tg") {
  const headers = { "Content-Type": "application/json" };
  if (secret !== null) headers["X-Telegram-Bot-Api-Secret-Token"] = secret;
  return new Request(`https://log-keeper.example.workers.dev${path}`, {
    method: "POST", headers, body: JSON.stringify(update),
  });
}

const hereMessage = (from = OWNER) => ({
  update_id: 1, message: { message_id: 5, from: { id: Number(from) }, chat: { id: Number(from), type: "private" }, text: "Я здесь" },
});

// --- вебхук ---------------------------------------------------------------------

test("/tg без заголовка секрета → 403, апдейт не обработан", async () => {
  const env = makeEnv();
  const r = await worker.fetch(tgRequest(hereMessage(), null), env);
  assert.equal(r.status, 403);
  assert.equal(calls.length, 0);
  assert.deepEqual(env.KEEPER.puts, []);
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

test("любое сообщение владельца и старая кнопка «Я здесь» — статус vetka, KV не меняется", async () => {
  const env = makeEnv();
  // старые ключи прежней ветки лежат в KV: хранитель их не читает и не трогает
  for (const [k, v] of [["state", JSON.stringify({ started_ms: 1, life_ms: 1 })], ["heirs_text", "текст"], ["legacy", "true"]]) {
    await env.KEEPER.put(k, v);
  }
  env.KEEPER.puts = [];
  const r = await worker.fetch(tgRequest(hereMessage()), env);
  assert.equal(r.status, 200);
  await handleUpdate(env, { message: { from: { id: Number(OWNER) }, chat: { id: Number(OWNER), type: "private" }, text: "/status" } }, T0);
  await worker.fetch(tgRequest({
    update_id: 2,
    callback_query: { id: "cq1", data: "here", from: { id: Number(OWNER) }, message: { message_id: 9, chat: { id: Number(OWNER), type: "private" } } },
  }), env);
  assert.ok(calls.some((c) => c.url.endsWith("/answerCallbackQuery") && c.body.callback_query_id === "cq1"));
  assert.deepEqual(toOwner().map((b) => b.text), [vetkaNever(), vetkaNever(), vetkaNever()]);
  assert.ok(toOwner().every((b) => b.reply_markup === undefined));
  assert.deepEqual(env.KEEPER.puts, []);
  assert.deepEqual(env.KEEPER.deletes, []);
});

test("статус показывает время последнего сигнала vetka", async () => {
  const env = makeEnv();
  await env.KEEPER.put("bot", JSON.stringify({ last_signal_ms: T0 }));
  await handleUpdate(env, hereMessage(), T0 + HOUR_MS);
  const [text] = toOwner().map((b) => b.text);
  assert.notEqual(text, vetkaNever());
  assert.ok(text.startsWith(T.STATUS_VETKA.split(" ")[0]));
});

test("сообщение от чужого id или не из личного чата — ответа нет", async () => {
  const env = makeEnv();
  await worker.fetch(tgRequest(hereMessage("999")), env);
  const group = hereMessage();
  group.message.chat = { id: Number(GROUP), type: "supergroup" };
  await worker.fetch(tgRequest(group), env);
  const cq = { update_id: 3, callback_query: { id: "x", data: "here", from: { id: 999 }, message: { chat: { id: 999 } } } };
  await worker.fetch(tgRequest(cq), env);
  assert.deepEqual(env.KEEPER.puts, []);
  assert.equal(calls.length, 0);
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

test("прочие пути → 404; /owner-legacy (LOG-40) — тоже, даже с секретом сигнала, ключ legacy не пишется", async () => {
  const env = makeEnv();
  assert.equal((await worker.fetch(new Request("https://k.example/tg"), env)).status, 404);
  assert.equal((await worker.fetch(new Request("https://k.example/", { method: "POST" }), env)).status, 404);
  const r = await worker.fetch(signalRequest({ legacy: false }, SIGNAL_SECRET, "/owner-legacy"), env);
  assert.equal(r.status, 404);
  assert.deepEqual(env.KEEPER.puts, []);
  assert.equal(calls.length, 0);
});

test("safeEqual", () => {
  assert.ok(safeEqual("abc", "abc"));
  assert.ok(!safeEqual("abc", "abd"));
  assert.ok(!safeEqual("abc", "ab"));
  assert.ok(!safeEqual("", "a"));
});

// --- суточный прогон ---------------------------------------------------------------

test("cron через scheduled: прогон идёт через ctx.waitUntil, отметка cron в KV, сети нет", async () => {
  const env = makeEnv();
  const pending = [];
  await worker.scheduled({ cron: "0 9 * * *" }, env, { waitUntil: (p) => pending.push(p) });
  await Promise.all(pending);
  assert.ok(Number(await env.KEEPER.get("cron")) > 0);
  assert.equal(calls.length, 0);
});

test("старое состояние владельца в KV (срок давно вышел) — 200 прогонов: ни одного сообщения, KV state не тронут", async () => {
  const env = makeEnv();
  const old = JSON.stringify({ started_ms: T0 - 400 * DAY_MS, life_ms: T0 - 400 * DAY_MS });
  await env.KEEPER.put("state", old);
  await env.KEEPER.put("heirs_text", "текст наследникам");
  for (let n = 0; n <= 200; n++) assert.deepEqual(await tick(env, day(n)), []);
  assert.equal(calls.length, 0);
  assert.equal(await env.KEEPER.get("state"), old);
  assert.equal(await env.KEEPER.get("heirs_text"), "текст наследникам");
  assert.deepEqual([...new Set(env.KEEPER.puts)], ["state", "heirs_text", "cron"]);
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

test("/signal без секрета, с неверным или при незаданном KEEPER_SIGNAL_SECRET → 403, KV не тронут", async () => {
  for (const [secret, over] of [[null, {}], ["wrong", {}], ["", { KEEPER_SIGNAL_SECRET: "" }]]) {
    const env = makeEnv(over);
    const r = await worker.fetch(signalRequest({ v: 2, now_ms: Date.now(), people: [] }, secret), env);
    assert.equal(r.status, 403);
    assert.deepEqual(env.KEEPER.puts, []);
  }
});

test("расхождение часов → 409 без единой записи", async () => {
  const env = makeEnv();
  const { status, body } = await signal(env, T0, [person(A, T0)], T0 + 11 * 60_000);
  assert.equal(status, 409);
  assert.equal(body.error, "clock");
  assert.deepEqual(env.KEEPER.puts, []);
});

test("сигнал: запись человека, idx и bot; ответ v2 с cron_ms без legacy; повтор пишет только bot", async () => {
  const env = makeEnv();
  await tick(env, T0 - HOUR_MS);
  const { status, body } = await signal(env, T0, [person(A, T0 - DAY_MS)]);
  assert.equal(status, 200);
  assert.deepEqual(body, { ok: true, v: 2, now_ms: T0, cron_ms: T0 - HOUR_MS, actions: [] });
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

test("bot silent → owner once, no fire: одно сообщение на перерыв, без данных людей; новый перерыв — новое", async () => {
  const env = makeEnv();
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
  assert.equal(sends().length, 2); // кроме BOT_SILENT владельцу — ничего
});

test("BOT_SILENT не доставлен — повтор на следующем прогоне", async () => {
  const env = makeEnv();
  await signal(env, T0, []);
  tgFail = () => true;
  assert.deepEqual(await tick(env, day(2)), []);
  tgFail = () => false;
  assert.deepEqual(await tick(env, day(3)), ["bot_silent"]);
});

test("маршрут /signal только POST", async () => {
  const env = makeEnv();
  for (const path of ["/signal"]) {
    const r = await worker.fetch(new Request(`https://log-keeper.example.workers.dev${path}`), env);
    assert.equal(r.status, 404);
  }
});
