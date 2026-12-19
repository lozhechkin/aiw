// WP57 (T-153): пересланные сообщения и режим «задача» (/task) идут в закрытую папку «telegram-tasks», не в 00 Inbox.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { handleRequest, MESSAGES } from '../src/index.js';
import { detectTaskMode, isForwarded } from '../src/mode.js';
import { buildTaskNote } from '../src/note.js';
import { TASKS_FOLDER_KEY } from '../src/drive.js';
import {
  BASE_DATE, captureConsole, FOLDER, forwardedUpdate, makeEnv, makeFetch, NEW_TASKS_FOLDER, OWNER, parseUpload, SECRET,
  TASKS_FOLDER, textUpdate, voiceUpdate, webhookRequest,
} from './helpers.mjs';

async function post(update, { env = makeEnv(), fetchFn = makeFetch() } = {}) {
  const res = await handleRequest(webhookRequest(update), env, { fetch: fetchFn, now: () => BASE_DATE * 1000 });
  return { res, env, fetchFn };
}

function aiSpy() {
  const runs = [];
  return { runs, AI: { run: async (...args) => { runs.push(args); return { text: 'расшифровка' }; } } };
}

function noAudioCalls(fetchFn) {
  return fetchFn.calls.filter((c) => c.url.includes('/file/bot') || c.url.endsWith('/getFile')).length === 0;
}

test('пересланное сообщение → файл в telegram-tasks, не в telegram (00 Inbox); forwarded: true, class: confidential', async () => {
  const fetchFn = makeFetch();
  const { res } = await post(forwardedUpdate('Саша, пришли отчёт до пятницы'), { fetchFn });
  assert.equal(res.status, 200);
  const uploads = fetchFn.uploads();
  assert.equal(uploads.length, 1);
  const { metadata, content } = parseUpload(uploads[0]);
  assert.deepEqual(metadata.parents, [TASKS_FOLDER]);
  assert.notEqual(metadata.parents[0], FOLDER);
  assert.match(metadata.name, /^2026-11-15-1432-task-sasha-prishli-otchet-do-pyatnitsy-05\.md$/);
  assert.equal(
    content,
    ['---', 'type: task-source', 'class: confidential', 'channel: telegram', 'forwarded: true', 'created: 2026-11-15', '---',
      '# Саша, пришли отчёт до пятницы', '', '## Исходный текст', 'Саша, пришли отчёт до пятницы', ''].join('\n'),
  );
  assert.equal(fetchFn.sent()[0].text, `записано: ${metadata.name}`);
});

test('«записано» приходит только после id файла Drive; ошибка Drive → «не записано»', async () => {
  const fetchFn = makeFetch({ drive: 'noid' });
  await post(forwardedUpdate('что-то важное'), { fetchFn });
  assert.match(fetchFn.sent()[0].text, /^не записано: /);
  assert.ok(!fetchFn.sent().some((m) => m.text.startsWith('записано')));
});

test('пересланное старыми полями (forward_from, forward_date) — тоже в telegram-tasks', async () => {
  const fetchFn = makeFetch();
  await post(forwardedUpdate('старый формат пересылки', { legacy: true }), { fetchFn });
  const { metadata, content } = parseUpload(fetchFn.uploads()[0]);
  assert.deepEqual(metadata.parents, [TASKS_FOLDER]);
  assert.match(content, /forwarded: true\n/);
  for (const field of ['forward_from_chat', 'forward_sender_name', 'forward_date']) {
    assert.equal(isForwarded({ [field]: field === 'forward_date' ? 1 : 'x' }), true, field);
  }
  assert.equal(isForwarded({ text: 'x' }), false);
});

test('/task текст → telegram-tasks, forwarded: false, команда в файл не попадает', async () => {
  const fetchFn = makeFetch();
  await post(textUpdate('/task Позвонить Ивану насчёт договора'), { fetchFn });
  const { metadata, content } = parseUpload(fetchFn.uploads()[0]);
  assert.deepEqual(metadata.parents, [TASKS_FOLDER]);
  assert.match(content, /type: task-source\nclass: confidential\nchannel: telegram\nforwarded: false\ncreated: 2026-11-15\n---\n/);
  assert.match(content, /## Исходный текст\nПозвонить Ивану насчёт договора\n$/);
  assert.ok(!content.includes('/task'));
});

test('/task@имя_бота, регистр, перевод строки после команды; /taskfoo командой не считается', async () => {
  const mode = (text) => detectTaskMode({ text });
  assert.deepEqual(mode('/task@my_inbox_bot купить'), { kind: 'task', forwarded: false, content: 'купить', fromCaption: false });
  assert.deepEqual(mode('/TASK купить'), { kind: 'task', forwarded: false, content: 'купить', fromCaption: false });
  assert.deepEqual(mode('  /task\nстрока 1\nстрока 2'), { kind: 'task', forwarded: false, content: 'строка 1\nстрока 2', fromCaption: false });
  assert.equal(mode('/taskforce купить'), null);
  assert.equal(mode('сегодня /task не в начале'), null);
  const fetchFn = makeFetch();
  await post(textUpdate('/task@my_inbox_bot купить хлеб'), { fetchFn });
  assert.deepEqual(parseUpload(fetchFn.uploads()[0]).metadata.parents, [TASKS_FOLDER]);
});

test('/task и /task@бот без текста → подсказка, ничего не пишется и Drive не вызывается', async () => {
  for (const [i, text] of ['/task', '/task   ', '/task@my_inbox_bot', '/task\n\n'].entries()) {
    const fetchFn = makeFetch();
    await post(textUpdate(text, { updateId: 4000 + i }), { fetchFn });
    assert.equal(fetchFn.uploads().length, 0);
    assert.equal(fetchFn.folderCalls().length, 0);
    assert.equal(fetchFn.calls.filter((c) => c.url === 'https://oauth2.googleapis.com/token').length, 0);
    assert.deepEqual(fetchFn.sent().map((m) => m.text), [MESSAGES.taskHint]);
  }
});

test('пересланное голосовое: без расшифровки и без записи, ответ «только текст»', async () => {
  const { runs, AI } = aiSpy();
  const env = makeEnv({ VOICE_ENABLED: 'true', AI });
  const fetchFn = makeFetch();
  const update = voiceUpdate({ updateId: 4101 });
  Object.assign(update.message, forwardedUpdate('x').message, { text: undefined });
  delete update.message.text;
  await post(update, { env, fetchFn });
  assert.equal(runs.length, 0, 'Workers AI не вызывается');
  assert.ok(noAudioCalls(fetchFn), 'аудио не скачивается');
  assert.equal(fetchFn.uploads().length, 0);
  assert.equal(fetchFn.folderCalls().length, 0);
  assert.deepEqual(fetchFn.sent().map((m) => m.text), [MESSAGES.taskTextOnly]);
  assert.match(MESSAGES.taskTextOnly, /только текст/);
});

test('/task с голосом (подпись /task под голосовым и под аудио): без расшифровки и без записи', async () => {
  const { runs, AI } = aiSpy();
  for (const [i, kind] of ['voice', 'audio'].entries()) {
    const env = makeEnv({ VOICE_ENABLED: 'true', AI });
    const fetchFn = makeFetch();
    const update = voiceUpdate({ updateId: 4200 + i, kind });
    update.message.caption = '/task перезвонить';
    await post(update, { env, fetchFn });
    assert.ok(noAudioCalls(fetchFn));
    assert.equal(fetchFn.uploads().length, 0);
    assert.deepEqual(fetchFn.sent().map((m) => m.text), [MESSAGES.taskTextOnly]);
  }
  assert.equal(runs.length, 0);
});

test('режим «задача»: видео, кружок, документ и пересланный стикер без текста — «только текст», без записи', async () => {
  const base = (extra, id) => {
    const update = textUpdate('x', { updateId: id });
    delete update.message.text;
    Object.assign(update.message, extra);
    return update;
  };
  const cases = [
    base({ video: { file_id: 'V' }, caption: '/task посмотреть' }, 4301),
    base({ video_note: { file_id: 'N' }, caption: '/task посмотреть' }, 4302),
    base({ document: { file_id: 'D' }, caption: '/task посмотреть' }, 4303),
    forwardedUpdate('подпись', { updateId: 4304, extra: { document: { file_id: 'D' } } }),
    base({ forward_origin: { type: 'user' }, sticker: { file_id: 'S' } }, 4305),
    forwardedUpdate('   ', { updateId: 4306 }),
  ];
  for (const update of cases) {
    const fetchFn = makeFetch();
    await post(update, { fetchFn });
    assert.equal(fetchFn.uploads().length, 0);
    assert.deepEqual(fetchFn.sent().map((m) => m.text), [MESSAGES.taskTextOnly]);
  }
});

test('подпись к фото (пересланному или с /task) — текст: пишется в telegram-tasks', async () => {
  const fetchFn = makeFetch();
  const update = forwardedUpdate('x', { updateId: 4401, extra: { photo: [{}], caption: 'Подпись к фото' } });
  delete update.message.text;
  await post(update, { fetchFn });
  assert.match(parseUpload(fetchFn.uploads()[0]).content, /## Исходный текст\nПодпись к фото\n$/);
});

test('обычная заметка-текст по-прежнему в telegram (INBOX_FOLDER_ID), папка задач не трогается', async () => {
  const fetchFn = makeFetch();
  const { env } = await post(textUpdate('Идея для статьи: писать от руки'), { fetchFn });
  const { metadata, content } = parseUpload(fetchFn.uploads()[0]);
  assert.deepEqual(metadata.parents, [FOLDER]);
  assert.match(metadata.name, /-note-/);
  assert.match(content, /^---\ntype: note\n/);
  assert.equal(fetchFn.folderCalls().length, 0);
  assert.equal(env.STATE.map.has(TASKS_FOLDER_KEY), false);
});

test('обычная голосовая заметка по-прежнему в telegram и расшифровывается', async () => {
  const { runs, AI } = aiSpy();
  const env = makeEnv({ VOICE_ENABLED: 'true', AI });
  const fetchFn = makeFetch();
  await post(voiceUpdate({ updateId: 4501 }), { env, fetchFn });
  assert.equal(runs.length, 1);
  const { metadata, content } = parseUpload(fetchFn.uploads()[0]);
  assert.deepEqual(metadata.parents, [FOLDER]);
  assert.match(content, /^---\ntype: note\ntags: \[\]\nchannel: voice\n/);
  assert.equal(fetchFn.folderCalls().length, 0);
});

test('/start и /help остаются подсказкой и ничего не пишут; пересланная команда /start — это содержимое задачи', async () => {
  const fetchFn = makeFetch();
  await post(textUpdate('/start', { updateId: 4601 }), { fetchFn });
  assert.equal(fetchFn.uploads().length, 0);
  assert.equal(fetchFn.sent()[0].text, MESSAGES.help);
  assert.match(MESSAGES.help, /\/task/);
  const fwd = makeFetch();
  await post(forwardedUpdate('/start', { updateId: 4602 }), { fetchFn: fwd });
  assert.equal(fwd.uploads().length, 1);
});

test('чужой отправитель, чужой чат и не private: пересланное и /task игнорируются без обращений наружу', async () => {
  const cases = [
    forwardedUpdate('x', { updateId: 4701 }),
    textUpdate('/task x', { updateId: 4702 }),
  ];
  const variants = [{ from: '999' }, { chat: '999' }, { type: 'group' }, { type: 'supergroup' }, { type: 'channel' }];
  for (const make of cases) {
    for (const variant of variants) {
      const update = JSON.parse(JSON.stringify(make));
      if ('from' in variant) update.message.from.id = Number(variant.from);
      if ('chat' in variant) update.message.chat.id = Number(variant.chat);
      if ('type' in variant) update.message.chat.type = variant.type;
      const { res, fetchFn } = await post(update);
      assert.equal(res.status, 200);
      assert.equal(fetchFn.calls.length, 0);
    }
  }
});

test('проверки вебхука сохраняются: неверный секрет → 401; повтор update_id не создаёт второй файл', async () => {
  const bad = makeFetch();
  const res = await handleRequest(webhookRequest(forwardedUpdate('x'), { secret: 'bad' }), makeEnv(), { fetch: bad });
  assert.equal(res.status, 401);
  assert.equal(bad.calls.length, 0);

  const env = makeEnv();
  const fetchFn = makeFetch();
  const update = textUpdate('/task один раз', { updateId: 4801 });
  await post(update, { env, fetchFn });
  await post(update, { env, fetchFn });
  assert.equal(fetchFn.uploads().length, 1);
  assert.equal(fetchFn.sent().length, 1);
});

test('в журналы не попадают ни содержимое пересланного сообщения, ни имя отправителя, ни токены', async () => {
  const cap = captureConsole();
  try {
    const marker = 'СЕКРЕТНОЕ-ПЕРЕСЛАННОЕ-СООБЩЕНИЕ-24680';
    const sender = 'ИМЯ-ОТПРАВИТЕЛЯ-ПЕРЕСЛАННОГО';
    await post(forwardedUpdate(marker, { updateId: 4901 }), { fetchFn: makeFetch({ drive: 'error403' }) });
    await post(forwardedUpdate(marker, { updateId: 4902 }), { fetchFn: makeFetch({ drive: 'network' }) });
    await post(forwardedUpdate(marker, { updateId: 4903 }), { fetchFn: makeFetch({ tasksFolder: 'listError' }) });
    await post(textUpdate(`/task ${marker}`, { updateId: 4904 }), { fetchFn: makeFetch({ token: 'invalid_grant' }) });
    await post(forwardedUpdate(marker, { updateId: 4905 }), { fetchFn: makeFetch() });
    await post(forwardedUpdate(marker, { updateId: 4906 }), { env: makeEnv({ TZ: undefined }), fetchFn: makeFetch() });
    const logged = cap.lines.join('\n');
    assert.ok(!logged.includes(marker), 'содержимое в журнале');
    assert.ok(!logged.includes(sender), 'имя отправителя в журнале');
    for (const value of Object.values(SECRET)) assert.ok(!logged.includes(value), 'секрет в журнале');
    for (const line of cap.lines) assert.match(line, /^telegram-inbox: [a-z_]+$/);
  } finally {
    cap.restore();
  }
});

test('имя отправителя пересылки не попадает ни в файл, ни в ответ владельцу', async () => {
  const fetchFn = makeFetch();
  await post(forwardedUpdate('Просьба прислать смету'), { fetchFn });
  const { content, metadata } = parseUpload(fetchFn.uploads()[0]);
  assert.ok(!content.includes('ИМЯ-ОТПРАВИТЕЛЯ') && !metadata.name.includes('imya'));
  assert.ok(!JSON.stringify(fetchFn.sent()).includes('ИМЯ-ОТПРАВИТЕЛЯ'));
});

test('похоже на секрет: пересланное и /task не записываются', async () => {
  for (const [i, update] of [forwardedUpdate('ключ ghp_abcdefghijklmnopqrstuvwxyz0123456789', { updateId: 5001 }),
    textUpdate('/task sk-abcdefghijklmnopqrstuvwxyz0123', { updateId: 5002 })].entries()) {
    const fetchFn = makeFetch();
    await post(update, { fetchFn });
    assert.equal(fetchFn.uploads().length, 0, `случай ${i}`);
    assert.match(fetchFn.sent()[0].text, /^не записано: похоже на секрет/);
  }
});

test('папка задач: поиск пуст → бот создаёт «telegram-tasks» в корне (без parents), id запоминается в KV и повторно не создаётся', async () => {
  const env = makeEnv();
  const fetchFn = makeFetch({ tasksFolder: 'none' });
  await post(forwardedUpdate('первое', { updateId: 5101 }), { env, fetchFn });
  const folderCalls = fetchFn.folderCalls();
  assert.deepEqual(folderCalls.map((c) => c.method), ['GET', 'POST']);
  const query = new URL(folderCalls[0].url).searchParams.get('q');
  assert.match(query, /name = 'telegram-tasks'/);
  assert.match(query, /trashed = false/);
  const created = JSON.parse(folderCalls[1].body);
  assert.deepEqual(created, { name: 'telegram-tasks', mimeType: 'application/vnd.google-apps.folder' });
  assert.equal(folderCalls[1].headers.authorization, `Bearer ${SECRET.accessToken}`);
  assert.deepEqual(parseUpload(fetchFn.uploads()[0]).metadata.parents, [NEW_TASKS_FOLDER]);
  assert.equal(env.STATE.map.get(TASKS_FOLDER_KEY), NEW_TASKS_FOLDER);

  await post(textUpdate('/task второе', { updateId: 5102 }), { env, fetchFn });
  const second = fetchFn.folderCalls().slice(2);
  assert.equal(second.length, 1, 'вторая задача папку не ищет и не создаёт, только проверяет сохранённую');
  assert.equal(second[0].method, 'GET');
  assert.match(second[0].url, new RegExp(`/files/${NEW_TASKS_FOLDER}\\?`));
  assert.deepEqual(parseUpload(fetchFn.uploads()[1]).metadata.parents, [NEW_TASKS_FOLDER]);
});

test('папка задач: найдена среди созданных ботом → не создаётся второй раз', async () => {
  const env = makeEnv();
  const fetchFn = makeFetch({ tasksFolder: 'exists' });
  await post(forwardedUpdate('x', { updateId: 5201 }), { env, fetchFn });
  assert.deepEqual(fetchFn.folderCalls().map((c) => c.method), ['GET']);
  assert.equal(env.STATE.map.get(TASKS_FOLDER_KEY), TASKS_FOLDER);
});

test('TASKS_FOLDER_ID (необязательная переменная) задаёт папку явно: без поиска и без KV', async () => {
  const env = makeEnv({ TASKS_FOLDER_ID: 'EXPLICIT_TASKS_FOLDER_ID' });
  const fetchFn = makeFetch();
  await post(forwardedUpdate('x', { updateId: 5301 }), { env, fetchFn });
  assert.deepEqual(parseUpload(fetchFn.uploads()[0]).metadata.parents, ['EXPLICIT_TASKS_FOLDER_ID']);
  assert.equal(fetchFn.folderCalls().length, 1, 'только проверка files.get (id,trashed): ни поиска, ни создания');
  assert.match(fetchFn.folderCalls()[0].url, /\/files\/EXPLICIT_TASKS_FOLDER_ID\?.*fields=id%2Ctrashed/);
  assert.equal(env.STATE.map.has(TASKS_FOLDER_KEY), false);
});

test('сохранённая в KV папка исчезла (404) или в корзине → один раз ищем или создаём заново, старая не используется', async () => {
  for (const [i, options] of [{ gone: ['STALE_TASKS_FOLDER'] }, { trashed: ['STALE_TASKS_FOLDER'] }].entries()) {
    const env = makeEnv();
    await env.STATE.put(TASKS_FOLDER_KEY, 'STALE_TASKS_FOLDER');
    const fetchFn = makeFetch({ ...options, tasksFolder: 'none' });
    await post(forwardedUpdate('x', { updateId: 5401 + i }), { env, fetchFn });
    assert.equal(fetchFn.uploads().length, 1, 'в старую папку загрузки нет');
    assert.deepEqual(parseUpload(fetchFn.uploads()[0]).metadata.parents, [NEW_TASKS_FOLDER]);
    assert.deepEqual(fetchFn.folderCalls().map((c) => c.method), ['GET', 'GET', 'POST']); // проверка, поиск, создание
    assert.equal(env.STATE.map.get(TASKS_FOLDER_KEY), NEW_TASKS_FOLDER);
    assert.match(fetchFn.sent()[0].text, /^записано: /);
  }
});

test('явный TASKS_FOLDER_ID в корзине или не найден → ошибка, ничего не записывается и папка не создаётся', async () => {
  for (const [i, options] of [{ trashed: ['EXPLICIT_TASKS_FOLDER_ID'] }, { gone: ['EXPLICIT_TASKS_FOLDER_ID'] }].entries()) {
    const env = makeEnv({ TASKS_FOLDER_ID: 'EXPLICIT_TASKS_FOLDER_ID' });
    const fetchFn = makeFetch({ ...options, tasksFolder: 'none' });
    await post(forwardedUpdate('x', { updateId: 5411 + i }), { env, fetchFn });
    assert.equal(fetchFn.uploads().length, 0);
    assert.deepEqual(fetchFn.folderCalls().map((c) => c.method), ['GET']);
    assert.match(fetchFn.sent()[0].text, /^не записано: папка telegram-tasks \(TASKS_FOLDER_ID\) не найдена или в корзине/);
    assert.equal(env.STATE.map.has(TASKS_FOLDER_KEY), false);
  }
});

test('ошибка поиска папки → «не записано»; сбой files.get сохранённой папки не считается её исчезновением', async () => {
  const broken = makeFetch({ tasksFolder: 'listError' });
  await post(forwardedUpdate('y', { updateId: 5402 }), { fetchFn: broken });
  assert.match(broken.sent()[0].text, /^не записано: Drive вернул 500/);
  assert.equal(broken.uploads().length, 0);

  const env = makeEnv();
  await env.STATE.put(TASKS_FOLDER_KEY, 'SAVED_TASKS_FOLDER');
  const failing = makeFetch({ tasksFolder: 'listError' }); // files.get тоже получает 500
  await post(forwardedUpdate('z', { updateId: 5403 }), { env, fetchFn: failing });
  assert.match(failing.sent()[0].text, /^не записано: Drive вернул 500/);
  assert.equal(failing.uploads().length, 0);
  assert.equal(env.STATE.map.get(TASKS_FOLDER_KEY), 'SAVED_TASKS_FOLDER', 'id в KV не сброшен');
  assert.deepEqual(failing.folderCalls().map((c) => c.method), ['GET']);
});

test('/task без текста: подсказка однозначная, затем обычное сообщение — заметка в telegram, а не задача', async () => {
  const env = makeEnv();
  const fetchFn = makeFetch();
  await post(textUpdate('/task', { updateId: 5601 }), { env, fetchFn });
  assert.equal(fetchFn.sent()[0].text, '/task и текст задачи — в одном сообщении. Следующее сообщение без /task будет обычной заметкой');
  assert.equal(fetchFn.uploads().length, 0);

  await post(textUpdate('купить хлеб', { updateId: 5602 }), { env, fetchFn });
  const { metadata, content } = parseUpload(fetchFn.uploads()[0]);
  assert.deepEqual(metadata.parents, [FOLDER]);
  assert.match(metadata.name, /-note-/);
  assert.match(content, /^---\ntype: note\n/);
  assert.equal(fetchFn.sent()[1].text, `записано: ${metadata.name}`);
  assert.equal(fetchFn.folderCalls().length, 0, 'состояния «ждём текст задачи» нет: папка задач не трогалась');
  assert.equal(env.STATE.map.has(TASKS_FOLDER_KEY), false);
});

test('только подпись сохранена, вложение отброшено → «записано … (вложение не сохранено)»; обычный текст — без пометки', async () => {
  const fetchFn = makeFetch();
  const forwardedPhoto = forwardedUpdate('x', { updateId: 5701, extra: { photo: [{}], caption: 'Подпись к фото' } });
  delete forwardedPhoto.message.text;
  const taskPhoto = textUpdate('x', { updateId: 5702 });
  delete taskPhoto.message.text;
  Object.assign(taskPhoto.message, { photo: [{}], caption: '/task Подпись задачи' });
  await post(forwardedPhoto, { fetchFn });
  await post(taskPhoto, { fetchFn });
  const sent = fetchFn.sent().map((m) => m.text);
  const names = fetchFn.uploads().map((u) => parseUpload(u).metadata.name);
  assert.deepEqual(sent, names.map((name) => `записано: ${name} (вложение не сохранено)`));

  const plain = makeFetch();
  await post(forwardedUpdate('просто текст', { updateId: 5703 }), { fetchFn: plain });
  await post(textUpdate('/task просто текст', { updateId: 5704 }), { fetchFn: plain });
  for (const text of plain.sent().map((m) => m.text)) assert.ok(!text.includes('вложение'), text);
});

test('KV не отдаёт и не принимает id папки задач: задача всё равно записывается (папка находится поиском)', async () => {
  const base = makeEnv().STATE;
  const kv = {
    get: async (key) => { if (key === TASKS_FOLDER_KEY) throw new Error('kv'); return base.get(key); },
    put: async (key, ...rest) => { if (key === TASKS_FOLDER_KEY) throw new Error('kv'); return base.put(key, ...rest); },
  };
  const fetchFn = makeFetch();
  await post(textUpdate('/task x', { updateId: 5501 }), { env: makeEnv({ STATE: kv }), fetchFn });
  assert.match(fetchFn.sent().at(-1).text, /^записано: /);
});

test('buildTaskNote: имя по схеме заметок (task вместо note), без полей отправителя, перевод строки в конце', () => {
  const { name, content } = buildTaskNote({ text: 'Привет, мир! Это задача', forwarded: false, unixSeconds: BASE_DATE, timeZone: 'Etc/GMT-3' });
  assert.equal(name, '2026-11-15-1432-task-privet-mir-eto-zadacha-05.md');
  assert.ok(name.length <= 64);
  assert.match(content, /^---\ntype: task-source\nclass: confidential\nchannel: telegram\nforwarded: false\ncreated: 2026-11-15\n---\n/);
  assert.ok(!/^(from|sender|forward_)/m.test(content));
  assert.ok(content.endsWith('Это задача\n'));
});

test('владелец не определён → ничего не пишется (пересланное тоже)', async () => {
  const { fetchFn } = await post(forwardedUpdate('x'), { env: makeEnv({ OWNER_CHAT_ID: undefined }) });
  assert.equal(fetchFn.calls.length, 0);
  assert.equal(OWNER, '100000001');
});
