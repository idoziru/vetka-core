import { test } from "node:test";
import assert from "node:assert/strict";

import { readFileSync } from "node:fs";

import {
  DAY_MS, HOUR_MS, T, TEXT_KEYS, useTexts, validMs, mergeLife, daysLeft, plan, heirsText, splitText,
  warnText, isHereText, statusText,
} from "./logic.js";

// LOG-26 этап 11: тексты хранителя закрыты (behavior/keeper.json); здесь — заглушки с теми же ключами и подстановками.
// Формулировки проверяет закрытый тест бота tests/test_keeper_texts.py.
const STUB_TEXTS = readFileSync(new URL("../tests/fixtures/behavior/keeper.json", import.meta.url), "utf8");
useTexts(STUB_TEXTS);

const T0 = Date.UTC(2027, 0, 10, 9, 0, 0); // прогон cron 09:00 UTC
const day = (n) => T0 + n * DAY_MS;

/** Прогон за прогоном, как делает worker: отметки ставятся по действиям. */
function simulate(st, days) {
  const log = [];
  for (const n of days) {
    for (const act of plan(day(n), st)) {
      log.push([n, act]);
      if (act === "fire") st.fired_for = st.life_ms;
      if (act === "warn7") st.warn7_for = st.life_ms;
      if (act === "warn2") st.warn2_for = st.warn7_for = st.life_ms;
      if (act === "bridge_silent") st.silent_for = st.bridge_ok_ms ?? st.started_ms;
    }
  }
  return log;
}

const range = (a, b) => Array.from({ length: b - a + 1 }, (_, i) => a + i);

test("срок 134 дня: день 133 — нет срабатывания, день 134 — есть", () => {
  const st = { started_ms: T0, life_ms: T0, bridge_ok_ms: day(134) };
  assert.ok(!plan(day(133), st).includes("fire"));
  assert.ok(plan(day(134), st).includes("fire"));
  assert.equal(daysLeft(day(134), T0), 0);
});

test("−7 и −2 по одному разу, срабатывание один раз", () => {
  const st = { started_ms: T0, life_ms: T0 };
  // мост отвечает каждый день, признак не меняется
  const log = [];
  for (const n of range(0, 148)) {
    st.bridge_ok_ms = day(n);
    log.push(...simulate(st, [n]));
  }
  assert.deepEqual(log, [[127, "warn7"], [132, "warn2"], [134, "fire"]]);
});

test("новое значение признака жизни сбрасывает предупреждения и срабатывание", () => {
  const st = { started_ms: T0, life_ms: T0, bridge_ok_ms: day(1000) };
  assert.deepEqual(simulate(st, range(0, 140)), [[127, "warn7"], [132, "warn2"], [134, "fire"]]);
  st.life_ms = mergeLife(st, { here: day(140) }, day(140));
  assert.equal(st.life_ms, day(140));
  assert.deepEqual(simulate(st, range(140, 290)), [[267, "warn7"], [272, "warn2"], [274, "fire"]]);
});

test("предупреждение −7 повторяется, пока не доставлено (отметка не поставлена)", () => {
  const st = { started_ms: T0, life_ms: T0, bridge_ok_ms: day(200) };
  assert.deepEqual(plan(day(127), st), ["warn7"]);
  assert.deepEqual(plan(day(128), st), ["warn7"]);
});

test("признак жизни: только растёт; null, 0, мусор и сбои его не трогают", () => {
  const st = { started_ms: T0, life_ms: day(10) };
  const now = day(20);
  assert.equal(mergeLife(st, {}, now), day(10));
  assert.equal(mergeLife(st, { lastModified: null, lastHere: 0 }, now), day(10));
  assert.equal(mergeLife(st, { lastModified: "abc", lastHere: NaN }, now), day(10));
  assert.equal(mergeLife(st, { lastModified: -5 }, now), day(10));
  assert.equal(mergeLife(st, { lastModified: day(5) }, now), day(10), "старое значение моста не уменьшает");
  assert.equal(mergeLife(st, { lastModified: day(12), lastHere: day(15) }, now), day(15));
  assert.equal(mergeLife(st, { lastHere: String(day(18)) }, now), day(18), "число строкой тоже годится");
});

test("значение из будущего обрезается по now", () => {
  assert.equal(validMs(day(30), day(20)), day(20));
  assert.equal(mergeLife({ started_ms: T0 }, { lastModified: day(99) }, day(20)), day(20));
});

test("первый запуск — пол срока: давняя запись не запускает передачу сразу", () => {
  const started = day(100);
  const st = { started_ms: started };
  st.life_ms = mergeLife(st, { lastModified: T0 }, started);
  assert.equal(st.life_ms, started);
  st.bridge_ok_ms = started;
  assert.deepEqual(plan(started, st), []);
});

test("январь: пустая папка нового года (last_modified_ms = 0) не обнуляет признак", () => {
  const st = { started_ms: T0, life_ms: day(30) };
  st.life_ms = mergeLife(st, { lastModified: 0, lastHere: 0 }, day(31));
  assert.equal(st.life_ms, day(30));
});

test("мост молчит: предупреждение на третьи сутки, один раз за перерыв, заново после восстановления", () => {
  const st = { started_ms: T0, life_ms: T0, bridge_ok_ms: day(0) };
  // день 0 мост ответил, дни 1–2 молчит: рано
  assert.deepEqual(simulate(st, [1, 2]), []);
  // третьи сутки — предупреждение, дальше молчим
  assert.deepEqual(simulate(st, [3, 4, 5, 6]), [[3, "bridge_silent"]]);
  // мост ответил на день 7 и снова замолчал
  st.bridge_ok_ms = day(7);
  assert.deepEqual(simulate(st, range(8, 12)), [[10, "bridge_silent"]]);
});

test("мост молчит: дрожание cron в пределах часа не откладывает предупреждение на сутки", () => {
  const st = { started_ms: T0, life_ms: T0, bridge_ok_ms: T0 + 30 * 60_000 };
  assert.deepEqual(plan(day(3), st), ["bridge_silent"]);
  assert.deepEqual(plan(day(3) - 2 * HOUR_MS, st), []);
});

test("мост ни разу не ответил — молчание считается от первого запуска", () => {
  const st = { started_ms: T0, life_ms: T0 };
  assert.deepEqual(simulate(st, [0, 1, 2, 3, 4]), [[3, "bridge_silent"]]);
});

test("мост молчит до конца срока — передача по последнему известному признаку", () => {
  const st = { started_ms: T0, life_ms: T0, bridge_ok_ms: T0 };
  const acts = simulate(st, range(0, 140)).map(([n, a]) => `${n}:${a}`);
  assert.deepEqual(acts, ["3:bridge_silent", "127:warn7", "132:warn2", "134:fire"]);
});

test("запасной текст наследникам: ссылка подставлена", () => {
  const t = heirsText(null, "https://drive.example/folder");
  assert.ok(t.includes("https://drive.example/folder"));
  assert.ok(!t.includes("{link}"));
  assert.equal(heirsText("   \n", "L"), T.FALLBACK_HEIRS.replaceAll("{link}", "L"));
});

test("текст из KV: используется он, {link} подставляется везде", () => {
  assert.equal(heirsText("Папка: {link}\nЕщё раз: {link}", "L"), "Папка: L\nЕщё раз: L");
});

test("разбиение по 4096: куски не длиннее предела, текст не теряется", () => {
  assert.deepEqual(splitText("коротко"), ["коротко"]);
  assert.deepEqual(splitText("  "), []);
  const paras = Array.from({ length: 30 }, (_, i) => `${i} `.repeat(100).trim());
  const text = paras.join("\n\n");
  const parts = splitText(text);
  assert.ok(parts.length > 1);
  assert.ok(parts.every((p) => p.length <= 4096));
  assert.equal(parts.join("\n\n"), text);
  const long = "я".repeat(10_000);
  const hard = splitText(long);
  assert.ok(hard.every((p) => p.length <= 4096));
  assert.equal(hard.join(""), long);
});

test("тексты владельцу: дни молчания и дни до срока", () => {
  assert.equal(warnText(day(127), T0), T.WARN.replace("{silent}", "127").replace("{left}", "7"));
  const s = statusText(day(10), { life_ms: T0, bridge_ok_ms: null });
  assert.ok(s.endsWith(" 124") && s.includes(T.BRIDGE_NEVER));
});

test("«Я здесь» текстом: без регистра и точки", () => {
  const here = T.HERE_BUTTON;
  assert.ok(isHereText(here));
  assert.ok(isHereText(` ${here.toUpperCase()}. `));
  assert.ok(isHereText(`${here}!`));
  assert.ok(!isHereText(`${here} был`));
  assert.ok(!isHereText(undefined));
});

test("тексты хранителя: без KEEPER_TEXTS, с неполным или лишним набором — ошибка", () => {
  const full = JSON.parse(STUB_TEXTS);
  assert.throws(() => useTexts(undefined), /KEEPER_TEXTS/);
  assert.throws(() => useTexts("не json"), /KEEPER_TEXTS/);
  const { WARN: _, ...noWarn } = full;
  assert.throws(() => useTexts(JSON.stringify(noWarn)), /WARN/);
  assert.throws(() => useTexts(JSON.stringify({ ...full, EXTRA: "x" })), /EXTRA/);
  assert.deepEqual(Object.keys(full).sort(), [...TEXT_KEYS].sort());
  useTexts(STUB_TEXTS);
  assert.equal(T.WARN, full.WARN);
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
