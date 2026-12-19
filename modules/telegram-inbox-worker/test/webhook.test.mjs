import assert from 'node:assert/strict';
import { test } from 'node:test';
import { handleRequest, MESSAGES } from '../src/index.js';
import {
  BASE_DATE, captureConsole, makeEnv, makeFetch, OWNER, parseUpload, SECRET, textUpdate, voiceUpdate, webhookRequest,
} from './helpers.mjs';

async function post(update, { env = makeEnv(), fetchFn = makeFetch(), request } = {}) {
  const res = await handleRequest(request || webhookRequest(update), env, { fetch: fetchFn, now: () => BASE_DATE * 1000 });
  return { res, env, fetchFn };
}

test('метод не POST и чужой путь — 404 без тела и без обращений наружу', async () => {
  const fetchFn = makeFetch();
  const bad = [
    webhookRequest(null, { method: 'GET' }),
    webhookRequest(textUpdate('x'), { path: '/hook/other' }),
    webhookRequest(textUpdate('x'), { path: '/' }),
  ];
  for (const req of bad) {
    const res = await handleRequest(req, makeEnv(), { fetch: fetchFn });
    assert.equal(res.status, 404);
    assert.equal(await res.text(), '');
  }
  assert.equal(fetchFn.calls.length, 0);
});

test('неверный или отсутствующий секрет вебхука — 401, ничего не записано', async () => {
  for (const secret of ['wrong-secret', '', null, SECRET.webhookSecret + 'x']) {
    const { res, fetchFn } = await post(textUpdate('привет'), { request: webhookRequest(textUpdate('привет'), { secret }) });
    assert.equal(res.status, 401);
    assert.equal(await res.text(), '');
    assert.equal(fetchFn.calls.length, 0);
  }
});

test('нет WEBHOOK_PATH или секрета в конфигурации — 500 без деталей', async () => {
  for (const name of ['WEBHOOK_PATH', 'WEBHOOK_SECRET_TOKEN']) {
    const env = makeEnv({ [name]: undefined });
    const res = await handleRequest(webhookRequest(textUpdate('x')), env, { fetch: makeFetch() });
    assert.equal(res.status, 500);
    assert.equal(await res.text(), '');
  }
});

test('чужой отправитель, чужой чат, группа — молча 200, без записи и без ответа', async () => {
  const cases = [
    textUpdate('привет', { from: '999', chat: OWNER }),
    textUpdate('привет', { from: OWNER, chat: '999' }),
    textUpdate('привет', { from: '999', chat: '999' }),
    textUpdate('привет', { type: 'group' }),
    { update_id: 5, edited_message: textUpdate('x').message },
    { update_id: 6 },
  ];
  for (const update of cases) {
    const { res, fetchFn } = await post(update);
    assert.equal(res.status, 200);
    assert.equal(fetchFn.calls.length, 0, 'ни Drive, ни Telegram не вызываются');
  }
});

test('нет OWNER_CHAT_ID — никто не владелец, молча 200', async () => {
  const { res, fetchFn } = await post(textUpdate('привет'), { env: makeEnv({ OWNER_CHAT_ID: undefined }) });
  assert.equal(res.status, 200);
  assert.equal(fetchFn.calls.length, 0);
});

test('некорректный JSON от Telegram — 400', async () => {
  const req = new Request(`https://bot.example.com${SECRET.webhookPath}`, {
    method: 'POST',
    headers: { 'x-telegram-bot-api-secret-token': SECRET.webhookSecret },
    body: '{не json',
  });
  const res = await handleRequest(req, makeEnv(), { fetch: makeFetch() });
  assert.equal(res.status, 400);
});

test('текст → новый файл в 00 Inbox, «записано» только после ответа Drive с id', async () => {
  const fetchFn = makeFetch();
  const { res, env } = await post(textUpdate('Идея для статьи: писать от руки'), { fetchFn });
  assert.equal(res.status, 200);

  const uploads = fetchFn.uploads();
  assert.equal(uploads.length, 1);
  const { metadata, content, mediaHeaders } = parseUpload(uploads[0]);
  assert.deepEqual(metadata.parents, ['EXAMPLE_FOLDER_ID']);
  assert.match(metadata.name, /^2026-11-15-1432-note-ideya-dlya-stati-pisat-ot-05\.md$/);
  assert.match(mediaHeaders, /text\/markdown/);
  assert.match(content, /^---\ntype: note\ntags: \[\]\nchannel: text\ncreated: 2026-11-15\ntime: 14:32\n---\n/);
  assert.ok(content.includes('Идея для статьи: писать от руки'));
  assert.equal(uploads[0].headers.authorization, `Bearer ${SECRET.accessToken}`);

  // порядок: Drive раньше сообщения «записано»
  const order = fetchFn.calls.map((c) => c.url.split('?')[0]);
  assert.ok(order.indexOf('https://www.googleapis.com/upload/drive/v3/files') < order.findIndex((u) => u.endsWith('/sendMessage')));
  const sent = fetchFn.sent();
  assert.equal(sent.length, 1);
  assert.equal(sent[0].chat_id, OWNER);
  assert.equal(sent[0].text, `записано: ${metadata.name}`);
  // две отметки: «в работе» (до обработки, короткий TTL) и «готово» (3 суток)
  assert.equal(env.STATE.puts.length, 2);
  assert.equal(env.STATE.puts[0].key, 'upd:1001');
  assert.ok(env.STATE.puts[0].options.expirationTtl <= 300);
  assert.equal(env.STATE.puts[1].key, 'upd:1001');
  assert.equal(env.STATE.puts[1].options.expirationTtl, 3 * 24 * 3600);
});

test('повтор update_id не создаёт второй файл и не шлёт второй ответ', async () => {
  const env = makeEnv();
  const fetchFn = makeFetch();
  const update = textUpdate('заметка один раз', { updateId: 4242 });
  await post(update, { env, fetchFn });
  const res = await post(update, { env, fetchFn });
  assert.equal(res.res.status, 200);
  assert.equal(fetchFn.uploads().length, 1);
  assert.equal(fetchFn.sent().length, 1);
});

test('другой update_id с тем же текстом — отдельная заметка', async () => {
  const env = makeEnv();
  const fetchFn = makeFetch();
  await post(textUpdate('одно и то же', { updateId: 1 }), { env, fetchFn });
  await post(textUpdate('одно и то же', { updateId: 2 }), { env, fetchFn });
  assert.equal(fetchFn.uploads().length, 2);
});

test('ошибка Drive → «не записано: причина», секретов нет, файл не помечен как обработанный дважды', async () => {
  for (const drive of ['error403', 'error404', 'noid', 'network']) {
    const fetchFn = makeFetch({ drive });
    const { res } = await post(textUpdate('важная заметка'), { fetchFn });
    assert.equal(res.status, 200);
    const sent = fetchFn.sent();
    assert.equal(sent.length, 1, drive);
    assert.match(sent[0].text, /^не записано: /, drive);
    assert.doesNotMatch(sent[0].text, /^записано/, drive);
    for (const value of Object.values(SECRET)) assert.ok(!sent[0].text.includes(value), `${drive}: секрет в ответе`);
  }
});

test('Drive 404 подсказывает про область drive.file и папку', async () => {
  const fetchFn = makeFetch({ drive: 'error404' });
  await post(textUpdate('заметка'), { fetchFn });
  assert.match(fetchFn.sent()[0].text, /drive\.file/);
});

test('refresh token отозван → «не записано» с понятной причиной', async () => {
  const fetchFn = makeFetch({ token: 'invalid_grant' });
  await post(textUpdate('заметка'), { fetchFn });
  const text = fetchFn.sent()[0].text;
  assert.match(text, /^не записано: .*invalid_grant/);
  assert.equal(fetchFn.uploads().length, 0);
});

test('голос выключен (по умолчанию) → ответ про текст, файл не пишется, аудио не скачивается', async () => {
  for (const env of [makeEnv(), makeEnv({ VOICE_ENABLED: undefined }), makeEnv({ VOICE_ENABLED: 'TRUE' })]) {
    const fetchFn = makeFetch();
    await post(voiceUpdate(), { env, fetchFn });
    assert.equal(fetchFn.uploads().length, 0);
    assert.equal(fetchFn.calls.filter((c) => c.url.includes('/file/bot') || c.url.endsWith('/getFile')).length, 0);
    assert.deepEqual(fetchFn.sent().map((m) => m.text), [MESSAGES.voiceOff]);
    assert.equal(MESSAGES.voiceOff, 'голос пока не включён, пришлите текстом');
  }
});

test('голос включён → Whisper → файл с channel: voice и расшифровкой', async () => {
  const runs = [];
  const env = makeEnv({
    VOICE_ENABLED: 'true',
    AI: { run: async (model, input) => { runs.push({ model, input }); return { text: ' купить хлеб и молоко ' }; } },
  });
  const fetchFn = makeFetch();
  await post(voiceUpdate(), { env, fetchFn });

  assert.equal(runs.length, 1);
  assert.equal(runs[0].model, '@cf/openai/whisper-large-v3-turbo');
  assert.equal(typeof runs[0].input.audio, 'string');
  assert.equal(Buffer.from(runs[0].input.audio, 'base64').toString('latin1'), 'OggS\u0001\u0002\u0003');

  const { metadata, content } = parseUpload(fetchFn.uploads()[0]);
  assert.match(metadata.name, /^2026-11-15-1432-note-kupit-khleb-i-moloko-05\.md$/);
  assert.match(content, /channel: voice\n/);
  assert.match(content, /## Исходный текст\nкупить хлеб и молоко\n$/);
  assert.equal(fetchFn.sent()[0].text, `записано: ${metadata.name}`);
});

test('модель Whisper фиксирована: переменная WHISPER_MODEL её не меняет (допуск AD-11 только к одной модели)', async () => {
  const runs = [];
  const env = makeEnv({
    VOICE_ENABLED: 'true',
    WHISPER_MODEL: '@cf/other/model',
    AI: { run: async (model) => { runs.push(model); return { text: 'текст' }; } },
  });
  await post(voiceUpdate({ updateId: 2101 }), { env, fetchFn: makeFetch() });
  assert.deepEqual(runs, ['@cf/openai/whisper-large-v3-turbo']);
});

test('журнал при голосе: ни расшифровки, ни аудио, только закрытые коды (условие AD-11)', async () => {
  const cap = captureConsole();
  try {
    const marker = 'СЕКРЕТНАЯ-РАСШИФРОВКА-55555';
    const cases = [
      { ai: async () => ({ text: marker }), fetchFn: makeFetch({ drive: 'error403' }) },
      { ai: async () => { throw new Error(`inference ${marker}`); }, fetchFn: makeFetch() },
    ];
    for (const [i, c] of cases.entries()) {
      const env = makeEnv({ VOICE_ENABLED: 'true', AI: { run: c.ai } });
      await post(voiceUpdate({ updateId: 2200 + i }), { env, fetchFn: c.fetchFn });
    }
    const logged = cap.lines.join('\n');
    assert.ok(!logged.includes(marker));
    for (const line of cap.lines) assert.match(line, /^telegram-inbox: [a-z_]+$/);
  } finally {
    cap.restore();
  }
});

test('голос: тип audio тоже принимается; пустая расшифровка и сбой Whisper → «не записано»', async () => {
  const cases = [
    { ai: async () => ({ text: '  ' }), expect: /^не записано: расшифровка пустая/ },
    { ai: async () => { throw new Error('inference failed'); }, expect: /^не записано: расшифровка не удалась/ },
  ];
  for (const c of cases) {
    const env = makeEnv({ VOICE_ENABLED: 'true', AI: { run: c.ai } });
    const fetchFn = makeFetch();
    await post(voiceUpdate({ kind: 'audio' }), { env, fetchFn });
    assert.match(fetchFn.sent()[0].text, c.expect);
    assert.equal(fetchFn.uploads().length, 0);
  }
});

test('голос больше 20 МБ не скачивается', async () => {
  const env = makeEnv({ VOICE_ENABLED: 'true', AI: { run: async () => ({ text: 'x' }) } });
  const fetchFn = makeFetch();
  await post(voiceUpdate({ fileSize: 21 * 1024 * 1024 }), { env, fetchFn });
  assert.match(fetchFn.sent()[0].text, /^не записано: голосовое больше 20 МБ/);
  assert.equal(fetchFn.calls.filter((c) => c.url.includes('/file/bot')).length, 0);
});

test('нет привязки AI при включённом голосе → «не записано»', async () => {
  const env = makeEnv({ VOICE_ENABLED: 'true' });
  const fetchFn = makeFetch();
  await post(voiceUpdate(), { env, fetchFn });
  assert.match(fetchFn.sent()[0].text, /^не записано: расшифровка недоступна/);
});

test('сообщение другого типа и команда /start не пишут файлов', async () => {
  const fetchFn = makeFetch();
  const photo = { update_id: 9, message: { message_id: 1, date: BASE_DATE, photo: [{}], from: { id: Number(OWNER) }, chat: { id: Number(OWNER), type: 'private' } } };
  await post(photo, { fetchFn });
  await post(textUpdate('/start', { updateId: 10 }), { fetchFn });
  await post(textUpdate('/help@some_bot', { updateId: 11 }), { fetchFn });
  assert.equal(fetchFn.uploads().length, 0);
  assert.equal(fetchFn.sent().length, 3);
});

test('конфигурация: нет TZ — понятный ответ владельцу, без записи', async () => {
  for (const tz of [undefined, '', 'Not/AZone']) {
    const fetchFn = makeFetch();
    await post(textUpdate('заметка'), { env: makeEnv({ TZ: tz }), fetchFn });
    assert.equal(fetchFn.uploads().length, 0);
    const text = fetchFn.sent()[0].text;
    assert.match(text, /^ошибка конфигурации: /);
    assert.match(text, /TZ/);
  }
});

test('конфигурация: нет id папки или KV — ответ с именами переменных, без значений', async () => {
  const fetchFn = makeFetch();
  await post(textUpdate('заметка'), { env: makeEnv({ INBOX_FOLDER_ID: undefined, GOOGLE_REFRESH_TOKEN: '', STATE: undefined }), fetchFn });
  const text = fetchFn.sent()[0].text;
  assert.match(text, /INBOX_FOLDER_ID/);
  assert.match(text, /GOOGLE_REFRESH_TOKEN/);
  assert.match(text, /STATE/);
  assert.equal(fetchFn.uploads().length, 0);
});

test('сбой отправки ответа не ломает обработку и отдаёт 200', async () => {
  const fetchFn = makeFetch({ sendFails: true });
  const { res } = await post(textUpdate('заметка'), { fetchFn });
  assert.equal(res.status, 200);
  assert.equal(fetchFn.uploads().length, 1);
});

test('в журнал не попадает ни текст заметок, ни секреты', async () => {
  const cap = captureConsole();
  try {
    const marker = 'СЕКРЕТНЫЙ-ТЕКСТ-ЗАМЕТКИ-98765';
    await post(textUpdate(marker, { updateId: 31 }), { fetchFn: makeFetch({ drive: 'error403' }) });
    await post(textUpdate(marker, { updateId: 32 }), { fetchFn: makeFetch({ drive: 'network' }) });
    await post(textUpdate(marker, { updateId: 33 }), { env: makeEnv({ TZ: undefined }), fetchFn: makeFetch() });
    await post(textUpdate(marker, { updateId: 34 }), { env: makeEnv({ STATE: { get: async () => { throw new Error(`kv ${marker} ${SECRET.botToken}`); }, put: async () => {} } }), fetchFn: makeFetch() });
    await handleRequest(webhookRequest(textUpdate(marker), { secret: 'bad' }), makeEnv(), { fetch: makeFetch() });
    const logged = cap.lines.join('\n');
    assert.ok(!logged.includes(marker), 'текст заметки в журнале');
    for (const value of Object.values(SECRET)) assert.ok(!logged.includes(value), 'секрет в журнале');
    assert.ok(logged.length > 0, 'ожидались коды ошибок');
    for (const line of cap.lines) assert.match(line, /^telegram-inbox: [a-z_]+$/);
  } finally {
    cap.restore();
  }
});

test('точка входа Worker: default export связывает fetch и scheduled с глобальным fetch', async () => {
  const { default: worker } = await import('../src/index.js');
  const fetchFn = makeFetch();
  const original = globalThis.fetch;
  globalThis.fetch = fetchFn;
  try {
    const res = await worker.fetch(webhookRequest(textUpdate('через точку входа', { updateId: 77 })), makeEnv());
    assert.equal(res.status, 200);
    assert.equal(fetchFn.uploads().length, 1);

    const pending = [];
    worker.scheduled({}, makeEnv(), { waitUntil: (p) => pending.push(p) });
    assert.equal(pending.length, 1);
    await Promise.all(pending);
  } finally {
    globalThis.fetch = original;
  }
});

test('отметка «в работе» ставится ДО обработки, ответ 200 приходит до её окончания', async () => {
  let release;
  const hold = new Promise((resolve) => { release = resolve; });
  const env = makeEnv();
  const fetchFn = makeFetch({ drive: 'hold', hold });
  const pending = [];
  const res = await handleRequest(webhookRequest(textUpdate('долгая запись', { updateId: 8001 })), env, {
    fetch: fetchFn, now: () => BASE_DATE * 1000, waitUntil: (p) => pending.push(p),
  });
  assert.equal(res.status, 200, '200 отдан, пока Drive ещё «висит»');
  assert.equal(pending.length, 1);
  assert.equal(await env.STATE.get('upd:8001'), 'processing');
  assert.equal(env.STATE.puts.length, 1);
  assert.ok(env.STATE.puts[0].options.expirationTtl <= 300);
  assert.equal(fetchFn.sent().length, 0, 'ответа владельцу ещё нет');

  release();
  await Promise.all(pending);
  assert.equal(await env.STATE.get('upd:8001'), 'done');
  assert.equal(fetchFn.uploads().length, 1);
  assert.match(fetchFn.sent()[0].text, /^записано: /);
});

test('повторная доставка во время зависшей первой не создаёт второй файл', async () => {
  let release;
  const hold = new Promise((resolve) => { release = resolve; });
  const env = makeEnv();
  const fetchFn = makeFetch({ drive: 'hold', hold });
  const pending = [];
  const update = textUpdate('зависшая запись', { updateId: 8002 });
  const deps = { fetch: fetchFn, now: () => BASE_DATE * 1000, waitUntil: (p) => pending.push(p) };
  await handleRequest(webhookRequest(update), env, deps);
  const second = await handleRequest(webhookRequest(update), env, deps);
  assert.equal(second.status, 200);
  assert.equal(pending.length, 1, 'вторая доставка не запускает обработку');
  release();
  await Promise.all(pending);
  assert.equal(fetchFn.uploads().length, 1);
  assert.equal(fetchFn.sent().length, 1);
  // и после завершения повтор тоже ничего не делает
  await handleRequest(webhookRequest(update), env, deps);
  assert.equal(pending.length, 1);
  assert.equal(fetchFn.uploads().length, 1);
});

test('ошибка при отложенной обработке всё равно сообщается владельцу: «не записано»', async () => {
  const env = makeEnv();
  const fetchFn = makeFetch({ drive: 'error403' });
  const pending = [];
  const res = await handleRequest(webhookRequest(textUpdate('заметка', { updateId: 8003 })), env, {
    fetch: fetchFn, now: () => BASE_DATE * 1000, waitUntil: (p) => pending.push(p),
  });
  assert.equal(res.status, 200);
  await Promise.all(pending);
  assert.match(fetchFn.sent()[0].text, /^не записано: /);
  assert.equal(await env.STATE.get('upd:8003'), 'done');
});

test('точка входа с ctx.waitUntil: ответ сразу, обработка в фоне', async () => {
  const { default: worker } = await import('../src/index.js');
  const fetchFn = makeFetch();
  const original = globalThis.fetch;
  globalThis.fetch = fetchFn;
  try {
    const pending = [];
    const res = await worker.fetch(webhookRequest(textUpdate('с контекстом', { updateId: 8004 })), makeEnv(), {
      waitUntil: (p) => pending.push(p),
    });
    assert.equal(res.status, 200);
    assert.equal(pending.length, 1);
    await Promise.all(pending);
    assert.equal(fetchFn.uploads().length, 1);
  } finally {
    globalThis.fetch = original;
  }
});

test('похоже на секрет: ничего не пишется, ответ «не записано: похоже на секрет …»', async () => {
  // образцы собираются из частей, чтобы в репозитории не было готовых секрето-подобных строк
  const samples = [
    ['gh', 'p_', 'a'.repeat(36)].join(''),
    ['github', '_pat_', 'A1'.repeat(15)].join(''),
    ['s', 'k-', 'abcDEF0123456789abcd'].join(''),
    ['AI', 'za', 'Sy', 'B'.repeat(33)].join(''),
    ['AK', 'IA', 'ABCDEFGHIJKLMNOP'].join(''),
    ['xo', 'xb-', '1234567890-abcdef'].join(''),
    ['-----', 'BEGIN RSA PRIVATE', ' KEY-----'].join(''),
    ['-----', 'BEGIN PRIVATE', ' KEY-----'].join(''),
    ['1234567', '890', ':', 'AAH', 'x'.repeat(32)].join(''), // токен бота Telegram
  ];
  let id = 9000;
  for (const sample of samples) {
    const fetchFn = makeFetch();
    const { res, env } = await post(textUpdate(`пометка для себя ${sample} ещё текст`, { updateId: (id += 1) }), { fetchFn });
    assert.equal(res.status, 200);
    assert.equal(fetchFn.uploads().length, 0, 'файл не создан');
    assert.equal(fetchFn.calls.filter((c) => c.url.includes('oauth2')).length, 0, 'Google даже не вызывался');
    const sent = fetchFn.sent();
    assert.equal(sent.length, 1);
    assert.equal(
      sent[0].text,
      'не записано: похоже на секрет — не отправляйте ключи и пароли боту; удалите это сообщение из чата',
    );
    assert.ok(!sent[0].text.includes(sample), 'значение не повторяется в ответе');
    assert.ok(env.STATE.puts.length >= 1);
  }
});

test('похоже на секрет в расшифровке голоса: не записывается', async () => {
  const sample = ['gh', 's_', 'z'.repeat(30)].join('');
  const env = makeEnv({ VOICE_ENABLED: 'true', AI: { run: async () => ({ text: `мой ключ ${sample}` }) } });
  const fetchFn = makeFetch();
  await post(voiceUpdate(), { env, fetchFn });
  assert.equal(fetchFn.uploads().length, 0);
  assert.match(fetchFn.sent()[0].text, /^не записано: похоже на секрет/);
});

test('обычный текст про ключи и пароли без образцов не блокируется', async () => {
  const fetchFn = makeFetch();
  await post(textUpdate('надо сменить пароль от почты и ключ от гаража; sk-8 это размер', { updateId: 9100 }), { fetchFn });
  assert.equal(fetchFn.uploads().length, 1);
});
