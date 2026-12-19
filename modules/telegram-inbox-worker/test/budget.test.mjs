import assert from 'node:assert/strict';
import { test } from 'node:test';
import { Budget, BudgetError, MIN_STEP_MS, NOTICE_MS, STEP_CAP_MS, TOTAL_BUDGET_MS } from '../src/budget.js';
import { handleRequest } from '../src/index.js';
import { BASE_DATE, makeEnv, makeFetch, textUpdate, voiceUpdate, webhookRequest } from './helpers.mjs';

/** Запоминает все таймауты вызовов (AbortSignal.timeout) на время теста. */
function recordTimeouts() {
  const original = AbortSignal.timeout;
  const values = [];
  AbortSignal.timeout = (ms) => {
    values.push(ms);
    return original.call(AbortSignal, ms);
  };
  return { values, restore: () => { AbortSignal.timeout = original; } };
}

test('бюджет: общий дедлайн 25 с, шаг не больше 8 с и не больше остатка, на ответ запас до 30 с', () => {
  assert.equal(TOTAL_BUDGET_MS, 25000);
  assert.equal(STEP_CAP_MS, 8000);
  assert.ok(TOTAL_BUDGET_MS + NOTICE_MS < 30000, 'бюджет и ответ укладываются в 30 с waitUntil');

  let t = 1_000_000;
  const budget = new Budget(() => t);
  assert.equal(budget.step(), 8000);
  t += 20000;
  assert.equal(budget.step(), 5000, 'остаток меньше предела — таймаут равен остатку');
  t += 4500;
  assert.equal(budget.remaining(), 500);
  assert.ok(500 < MIN_STEP_MS);
  assert.throws(() => budget.step(), BudgetError, 'перед шагом проверка прошедшего времени');
  t += 600;
  assert.ok(budget.expired());
});

test('путь текста: сумма таймаутов (токен Google + загрузка + ответ) меньше 30 с, каждый вызов не больше 8 с', async () => {
  const rec = recordTimeouts();
  try {
    const fetchFn = makeFetch();
    const res = await handleRequest(webhookRequest(textUpdate('обычная заметка', { updateId: 7001 })), makeEnv(), {
      fetch: fetchFn, now: () => BASE_DATE * 1000,
    });
    assert.equal(res.status, 200);
    assert.match(fetchFn.sent()[0].text, /^записано: /);
  } finally {
    rec.restore();
  }
  assert.equal(rec.values.length, 3, 'токен Google, загрузка в Drive, ответ владельцу');
  assert.ok(rec.values.every((ms) => ms <= STEP_CAP_MS), `каждый таймаут не больше 8 с: ${rec.values}`);
  const sum = rec.values.reduce((a, b) => a + b, 0);
  assert.ok(sum < 30000, `сумма ${sum} мс < 30 с`);
});

test('путь голоса: каждый вызов не больше 8 с, общий потолок бюджета + ответ < 30 с', async () => {
  const rec = recordTimeouts();
  try {
    const env = makeEnv({ VOICE_ENABLED: 'true', AI: { run: async () => ({ text: 'расшифровка голоса' }) } });
    const fetchFn = makeFetch();
    await handleRequest(webhookRequest(voiceUpdate({ updateId: 7002 })), env, {
      fetch: fetchFn, now: () => BASE_DATE * 1000,
    });
    assert.match(fetchFn.sent()[0].text, /^записано: /);
  } finally {
    rec.restore();
  }
  assert.ok(rec.values.length >= 5, 'getFile, скачивание, токен, загрузка, ответ');
  assert.ok(rec.values.every((ms) => ms <= STEP_CAP_MS));
});

test('медленный Drive → «не записано: не успел, отправьте ещё раз», ответ уходит в пределах бюджета', async () => {
  const fetchFn = makeFetch({ drive: 'slow' });
  const env = makeEnv();
  const started = Date.now();
  const res = await handleRequest(webhookRequest(textUpdate('медленная запись', { updateId: 7003 })), env, {
    fetch: fetchFn, now: () => BASE_DATE * 1000, budgetMs: 1500,
  });
  assert.equal(res.status, 200);
  assert.ok(Date.now() - started < 4000, 'дедлайн соблюдён: не ждали 8 с шага');
  assert.equal(fetchFn.sent().length, 1);
  assert.equal(fetchFn.sent()[0].text, 'не записано: не успел, отправьте ещё раз');
  assert.equal(await env.STATE.get('upd:7003'), 'done');
});

test('бюджет исчерпан до шага: Google и Drive не вызываются, владелец получает «не успел»', async () => {
  let t = 5_000_000;
  const fetchFn = makeFetch();
  const env = makeEnv();
  // Первое обращение к часам — старт бюджета; дальше время «прыгает» за дедлайн.
  const clock = () => { const v = t; t += 30000; return v; };
  await handleRequest(webhookRequest(textUpdate('опоздали', { updateId: 7004 })), env, {
    fetch: fetchFn, now: () => BASE_DATE * 1000, clock,
  });
  assert.equal(fetchFn.uploads().length, 0);
  assert.equal(fetchFn.calls.filter((c) => c.url.includes('oauth2')).length, 0);
  assert.equal(fetchFn.sent()[0].text, 'не записано: не успел, отправьте ещё раз');
});

/** Часы: первый вызов — старт бюджета; дальше остаток бюджета ровно 500 мс (меньше MIN_STEP_MS). Сдвиг можно включить позже. */
function lowRemainingClock({ jumpNow = true } = {}) {
  const start = 7_000_000;
  const state = { jumped: false, calls: 0 };
  const clock = () => {
    state.calls += 1;
    if (state.calls === 1) return start;
    return state.jumped ? start + TOTAL_BUDGET_MS - 500 : start + 100;
  };
  if (jumpNow) state.jumped = true;
  return { clock, state };
}

const NOT_IN_TIME = 'не записано: не успел, отправьте ещё раз';

test('остаток бюджета 500 мс: текст → «не успел», а не «Google недоступен (сеть)»', async () => {
  const { clock } = lowRemainingClock();
  const fetchFn = makeFetch();
  const env = makeEnv();
  await handleRequest(webhookRequest(textUpdate('мало времени', { updateId: 7101 })), env, {
    fetch: fetchFn, now: () => BASE_DATE * 1000, clock,
  });
  assert.equal(fetchFn.sent().length, 1);
  assert.equal(fetchFn.sent()[0].text, NOT_IN_TIME);
  assert.equal(fetchFn.uploads().length, 0);
});

test('остаток бюджета 500 мс: голос → «не успел», а не «не удалось получить файл»', async () => {
  const { clock } = lowRemainingClock();
  const fetchFn = makeFetch();
  const env = makeEnv({ VOICE_ENABLED: 'true', AI: { run: async () => ({ text: 'x' }) } });
  await handleRequest(webhookRequest(voiceUpdate({ updateId: 7102 })), env, {
    fetch: fetchFn, now: () => BASE_DATE * 1000, clock,
  });
  assert.equal(fetchFn.sent()[0].text, NOT_IN_TIME);
  assert.equal(fetchFn.uploads().length, 0);
});

test('остаток 500 мс возникает посреди пути: загрузка в Drive (текст) и скачивание файла (голос) → «не успел»', async () => {
  // Текст: после получения токена Google время «прыгает», на загрузку остаётся 500 мс.
  {
    const { clock, state } = lowRemainingClock({ jumpNow: false });
    const inner = makeFetch();
    const fetchFn = async (url, init) => {
      const res = await inner(url, init);
      if (String(url) === 'https://oauth2.googleapis.com/token') state.jumped = true;
      return res;
    };
    fetchFn.sent = inner.sent;
    fetchFn.uploads = inner.uploads;
    await handleRequest(webhookRequest(textUpdate('посреди пути', { updateId: 7103 })), makeEnv(), {
      fetch: fetchFn, now: () => BASE_DATE * 1000, clock,
    });
    assert.equal(inner.uploads().length, 0);
    assert.equal(inner.sent()[0].text, NOT_IN_TIME);
  }
  // Голос: после getFile на скачивание остаётся 500 мс.
  {
    const { clock, state } = lowRemainingClock({ jumpNow: false });
    const inner = makeFetch();
    const fetchFn = async (url, init) => {
      const res = await inner(url, init);
      if (String(url).endsWith('/getFile')) state.jumped = true;
      return res;
    };
    fetchFn.sent = inner.sent;
    fetchFn.uploads = inner.uploads;
    const env = makeEnv({ VOICE_ENABLED: 'true', AI: { run: async () => ({ text: 'x' }) } });
    await handleRequest(webhookRequest(voiceUpdate({ updateId: 7104 })), env, {
      fetch: fetchFn, now: () => BASE_DATE * 1000, clock,
    });
    assert.equal(inner.uploads().length, 0);
    assert.equal(inner.sent()[0].text, NOT_IN_TIME);
  }
});
