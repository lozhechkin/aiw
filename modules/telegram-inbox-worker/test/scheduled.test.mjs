import assert from 'node:assert/strict';
import { test } from 'node:test';
import { handleScheduled } from '../src/index.js';
import { captureConsole, EXPECTED_URL, makeEnv, makeFetch, OWNER, SECRET } from './helpers.mjs';

test('сверка: адрес совпал — тихо, предупреждения нет', async () => {
  const fetchFn = makeFetch({ webhookUrl: EXPECTED_URL });
  const result = await handleScheduled(makeEnv(), { fetch: fetchFn });
  assert.deepEqual(result, { checked: true, ok: true });
  assert.equal(fetchFn.sent().length, 0);
  assert.equal(fetchFn.calls.length, 1);
  assert.ok(fetchFn.calls[0].url.endsWith('/getWebhookInfo'));
});

test('сверка: адрес другой — предупреждение владельцу, чужой адрес в тексте не повторяется', async () => {
  const evil = 'https://evil.example.net/steal?x=1';
  const fetchFn = makeFetch({ webhookUrl: evil });
  const result = await handleScheduled(makeEnv(), { fetch: fetchFn });
  assert.deepEqual(result, { checked: true, ok: false });
  const sent = fetchFn.sent();
  assert.equal(sent.length, 1);
  assert.equal(sent[0].chat_id, OWNER);
  assert.match(sent[0].text, /^ВНИМАНИЕ: адрес вебхука не совпадает с ожидаемым/);
  assert.ok(!sent[0].text.includes('evil'));
  for (const value of Object.values(SECRET)) assert.ok(!sent[0].text.includes(value));
});

test('сверка: адрес пуст (вебхук снят) — предупреждение', async () => {
  const fetchFn = makeFetch({ webhookUrl: '' });
  await handleScheduled(makeEnv(), { fetch: fetchFn });
  assert.match(fetchFn.sent()[0].text, /^ВНИМАНИЕ: адрес вебхука пуст/);
});

test('сверка: нет ожидаемого адреса в конфигурации — не гадает, пишет только код в журнал', async () => {
  const cap = captureConsole();
  try {
    const fetchFn = makeFetch();
    const result = await handleScheduled(makeEnv({ EXPECTED_WEBHOOK_URL: undefined }), { fetch: fetchFn });
    assert.deepEqual(result, { checked: false });
    assert.equal(fetchFn.calls.length, 0);
    assert.deepEqual(cap.lines, ['telegram-inbox: config_cron']);
  } finally {
    cap.restore();
  }
});

test('сверка: сбой getWebhookInfo не роняет Worker и не раскрывает токен', async () => {
  const cap = captureConsole();
  try {
    const failing = async () => { throw new Error(`boom ${SECRET.botToken}`); };
    const result = await handleScheduled(makeEnv(), { fetch: failing });
    assert.deepEqual(result, { checked: false });
    assert.ok(!cap.lines.join('\n').includes(SECRET.botToken));
  } finally {
    cap.restore();
  }
});

test('сверка: в предупреждение входит дата последней ошибки доставки, но не её текст', async () => {
  const lastErrorDate = Date.UTC(2026, 10, 13, 8, 0, 0) / 1000;
  const fetchFn = makeFetch({ webhookUrl: '', lastErrorDate });
  await handleScheduled(makeEnv(), { fetch: fetchFn });
  const text = fetchFn.sent()[0].text;
  assert.match(text, /Последняя ошибка доставки у Telegram: 2026-11-13 \(UTC\)\./);
  assert.ok(!text.includes('secret-host'), 'last_error_message в предупреждение не попадает');
});

test('сверка: без last_error_date строки об ошибке доставки нет', async () => {
  const fetchFn = makeFetch({ webhookUrl: '' });
  await handleScheduled(makeEnv(), { fetch: fetchFn });
  assert.ok(!fetchFn.sent()[0].text.includes('Последняя ошибка'));
});
