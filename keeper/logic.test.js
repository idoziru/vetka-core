import { test } from "node:test";
import assert from "node:assert/strict";

import { readFileSync } from "node:fs";

import { DAY_MS, HOUR_MS, T, TEXT_KEYS, useTexts, vetkaStatusText } from "./logic.js";

// LOG-26 этап 11: тексты хранителя закрыты (behavior/keeper.json); здесь — заглушки с теми же ключами и подстановками.
// Формулировки проверяет закрытый тест бота tests/test_keeper_texts.py.
const STUB_TEXTS = readFileSync(new URL("../tests/fixtures/behavior/keeper.json", import.meta.url), "utf8");
useTexts(STUB_TEXTS);

const T0 = Date.UTC(2027, 0, 10, 9, 0, 0); // прогон cron 09:00 UTC
const day = (n) => T0 + n * DAY_MS;
const range = (a, b) => Array.from({ length: b - a + 1 }, (_, i) => a + i);

test("статус vetka: время последнего сигнала или «ещё не было»", () => {
  assert.equal(vetkaStatusText(undefined), T.STATUS_VETKA.replace("{bot}", T.SIGNAL_NEVER));
  assert.ok(!vetkaStatusText(day(1)).includes(T.SIGNAL_NEVER));
});

test("тексты хранителя: без KEEPER_TEXTS, с неполным или лишним набором — ошибка", () => {
  const full = JSON.parse(STUB_TEXTS);
  assert.throws(() => useTexts(undefined), /KEEPER_TEXTS/);
  assert.throws(() => useTexts("не json"), /KEEPER_TEXTS/);
  const { BOT_SILENT: _, ...noSilent } = full;
  assert.throws(() => useTexts(JSON.stringify(noSilent)), /BOT_SILENT/);
  assert.throws(() => useTexts(JSON.stringify({ ...full, EXTRA: "x" })), /EXTRA/);
  assert.deepEqual(Object.keys(full).sort(), [...TEXT_KEYS].sort());
  useTexts(STUB_TEXTS);
  assert.equal(T.BOT_SILENT, full.BOT_SILENT);
});

// --- общая передача близким (этап 7) -----------------------------------------------

import {
  BOT_GAP_MS, CLOCK_SKEW_MS, checkClock, mergePerson, planPerson, personLife, signalMs,
} from "./logic.js";

/** Сигнал за сигналом раз в сутки: бот отмечает доставленные шаги, как Executor. */
function simulatePerson(rec, days, done = {}) {
  const log = [];
  for (const n of days) {
    for (const act of planPerson(day(n), rec, done)) {
      const L = personLife(rec);
      log.push([n, act]);
      if (act === "warn30") done.warn30 = L;
      if (act === "warn14") done.warn14 = L;
      if (act === "warn3") Object.assign(done, { warn14: L, warn3: L, warn3_at: day(n) });
      if (act === "fire") done.fired = L;
    }
  }
  return log;
}

test("срок 120 дней: предупреждения за 30, 14 и 3 дня по разу, передача через сутки после warn3, один раз", () => {
  const rec = { life_ms: T0, floor_ms: T0, frozen: false };
  assert.deepEqual(simulatePerson(rec, range(1, 140)),
    [[90, "warn30"], [106, "warn14"], [117, "warn3"], [120, "fire"]]);
});

test("старый бот не знает warn30 и не отмечает его: warn14, warn3 и fire — в прежние дни", () => {
  const rec = { life_ms: T0, floor_ms: T0, frozen: false };
  const done = {};
  const log = [];
  for (const n of range(1, 140)) {
    for (const act of planPerson(day(n), rec, done)) {
      log.push([n, act]);
      if (act === "warn14") done.warn14 = T0; // warn30 — skip, без отметки
      if (act === "warn3") Object.assign(done, { warn14: T0, warn3: T0, warn3_at: day(n) });
      if (act === "fire") done.fired = T0;
    }
  }
  assert.deepEqual(log.filter(([, a]) => a !== "warn30"), [[106, "warn14"], [117, "warn3"], [120, "fire"]]);
  assert.deepEqual(log.filter(([, a]) => a === "warn30").map(([n]) => n), range(90, 105));
});

test("warn14 и warn3 не ждут warn30; warn30 не открывает fire", () => {
  const rec = { life_ms: T0, floor_ms: T0, frozen: false };
  assert.deepEqual(planPerson(day(89), rec, {}), []);
  assert.deepEqual(planPerson(day(90), rec, {}), ["warn30"]);
  assert.deepEqual(planPerson(day(95), rec, { warn30: T0 }), []);
  assert.deepEqual(planPerson(day(95), rec, { warn30: day(-1) }), ["warn30"]); // отметка прежнего срока
  assert.deepEqual(planPerson(day(106), rec, {}), ["warn14"]);
  assert.deepEqual(planPerson(day(117), rec, { warn30: T0 }), ["warn3"]);
  assert.deepEqual(planPerson(day(125), rec, { warn30: T0, warn14: T0 }), ["warn3"]);
});

test("без доставленного warn3 передачи нет: срок вышел — сначала warn3, fire не раньше чем через сутки", () => {
  const rec = { life_ms: T0, floor_ms: T0, frozen: false };
  assert.deepEqual(planPerson(day(128), rec, {}), ["warn3"]);
  assert.deepEqual(planPerson(day(128), rec, { warn3: T0 }), []); // warn3_at неизвестен
  const done = { warn14: T0, warn3: T0, warn3_at: day(128) };
  assert.deepEqual(planPerson(day(128) + 23 * HOUR_MS, rec, done), []);
  assert.deepEqual(planPerson(day(129), rec, done), ["fire"]);
  assert.deepEqual(planPerson(day(130), rec, { ...done, fired: T0 }), []);
});

test("warn3 для прежнего срока не открывает fire для нового", () => {
  const rec = { life_ms: day(1), floor_ms: T0, frozen: false };
  assert.deepEqual(planPerson(day(122), rec, { warn3: T0, warn3_at: day(118) }), ["warn3"]);
});

test("заморозка: действий нет, признак жизни не читается; разморозка ставит пол «сейчас»", () => {
  let rec = mergePerson(null, { last_ms: T0 }, T0, false);
  rec = mergePerson(rec, { frozen: true, last_ms: day(5) }, day(10), false);
  assert.equal(rec.life_ms, T0);
  assert.deepEqual(planPerson(day(123), rec, {}), []);
  rec = mergePerson(rec, { last_ms: T0 }, day(123), false);
  assert.equal(rec.floor_ms, day(123));
  assert.deepEqual(planPerson(day(124), rec, {}), []);
  assert.deepEqual(planPerson(day(123 + 106), rec, {}), ["warn14"]);
});

test("первое появление — пол «сейчас»: давняя запись не запускает передачу сразу", () => {
  const rec = mergePerson(null, { last_ms: day(-100) }, T0, false);
  assert.deepEqual(rec, { life_ms: day(-100), floor_ms: T0, frozen: false });
  assert.deepEqual(planPerson(day(1), rec, {}), []);
});

test("возврат бота после перерыва — пол «сейчас»; короткий перерыв пол не трогает", () => {
  const rec = mergePerson(null, { last_ms: T0 }, T0, false);
  assert.equal(mergePerson(rec, { last_ms: T0 }, day(1), false).floor_ms, T0);
  assert.equal(mergePerson(rec, { last_ms: T0 }, day(30), true).floor_ms, day(30));
  assert.equal(BOT_GAP_MS, 20 * HOUR_MS);
});

test("признак жизни только растёт; будущее дальше допуска отброшено, в допуске — обрезано", () => {
  let rec = mergePerson(null, { last_ms: day(2) }, day(2), false);
  rec = mergePerson(rec, { last_ms: day(1) }, day(3), false);
  assert.equal(rec.life_ms, day(2));
  rec = mergePerson(rec, { last_ms: day(30) }, day(3), false);
  assert.equal(rec.life_ms, day(2));
  rec = mergePerson(rec, { last_ms: day(3) + CLOCK_SKEW_MS }, day(3), false);
  assert.equal(rec.life_ms, day(3));
  for (const bad of [null, 0, -1, "1", NaN, Infinity]) assert.equal(signalMs(bad, T0), null);
  assert.deepEqual(mergePerson(null, { last_ms: null }, T0, false), { life_ms: null, floor_ms: T0, frozen: false });
});

test("часы бота и хранителя: расхождение больше 10 минут отвергается", () => {
  assert.equal(checkClock(T0 + CLOCK_SKEW_MS, T0), true);
  assert.equal(checkClock(T0 - CLOCK_SKEW_MS - 1, T0), false);
  for (const bad of [null, "1", NaN, undefined]) assert.equal(checkClock(bad, T0), false);
});
