import assert from 'node:assert/strict';
import { test } from 'node:test';
import { buildNote, localParts, makeTitle, slugify } from '../src/note.js';
import { BASE_DATE } from './helpers.mjs';

test('имя файла: ГГГГ-ММ-ДД-ЧЧММ-note-<slug>.md, время по TZ', () => {
  const { name } = buildNote({ text: 'Привет, мир! Это заметка', channel: 'text', unixSeconds: BASE_DATE, timeZone: 'Etc/GMT-3' });
  assert.equal(name, '2026-11-15-1432-note-privet-mir-eto-zametka-05.md');
  const utc = buildNote({ text: 'x', channel: 'text', unixSeconds: BASE_DATE, timeZone: 'Etc/UTC' });
  assert.equal(utc.name, '2026-11-15-1132-note-x-telegram-05.md');
});

test('граница суток и полночь: 00:05 без «24», дата следующего дня по TZ', () => {
  const t = Date.UTC(2026, 10, 15, 21, 5, 0) / 1000; // 00:05 16 ноября в UTC+3
  assert.deepEqual(localParts(t, 'Etc/GMT-3'), { date: '2026-11-16', hh: '00', mm: '05' });
});

test('фронтматтер и тело по формату заметки v1', () => {
  const text = 'Идея для статьи\nвторая строка\n';
  const { content } = buildNote({ text, channel: 'voice', unixSeconds: BASE_DATE, timeZone: 'Etc/GMT-3' });
  assert.equal(
    content,
    ['---', 'type: note', 'tags: []', 'channel: voice', 'created: 2026-11-15', 'time: 14:32', '---',
      '# Идея для статьи', '', '## Исходный текст', 'Идея для статьи', 'вторая строка', ''].join('\n'),
  );
});

test('исходный текст сохраняется как есть, включая разметку и тире-строки', () => {
  const text = '# заголовок\n---\n* пункт\n\n  с отступом  ';
  const { content } = buildNote({ text, channel: 'text', unixSeconds: BASE_DATE, timeZone: 'Etc/UTC' });
  assert.ok(content.endsWith(`## Исходный текст\n${text}\n`));
  assert.match(content, /\n# заголовок\n\n## Исходный текст/);
});

test('slug: транслит, до 5 слов, не длиннее 40, запасной «telegram»', () => {
  assert.equal(slugify('Щётка Жёлтая Чудо'), 'shchetka-zheltaya-chudo');
  assert.equal(slugify('раз два три четыре пять шесть семь'), 'raz-dva-tri-chetyre-pyat');
  assert.ok(slugify('очень-длинное-слово '.repeat(10)).length <= 37);
  assert.equal(slugify('!!! ??? 🙂'), 'telegram');
  assert.equal(slugify(''), 'telegram');
  assert.equal(slugify('Hello, World 42'), 'hello-world-42');
  const long = slugify('a'.repeat(100));
  assert.equal(long, `${'a'.repeat(28)}-telegram`);
  assert.ok(long.length <= 37);
});

test('длина имени не больше 64 символов', () => {
  const { name } = buildNote({ text: 'очень длинные слова подряд и подряд снова', channel: 'text', unixSeconds: BASE_DATE, timeZone: 'Etc/UTC' });
  assert.ok(name.length <= 64, name);
  assert.match(name, /^[0-9a-z.-]+$/);
});

test('заголовок: без разметки в начале, обрезка по слову, запасной вариант', () => {
  assert.equal(makeTitle('## **важное** дело'), 'важное** дело');
  assert.equal(makeTitle('   \n\nвторая строка'), 'вторая строка');
  assert.equal(makeTitle('###'), 'Заметка из Telegram');
  const long = makeTitle('слово '.repeat(30));
  assert.ok(long.length <= 61 && long.endsWith('…'));
});

test('одно слово — к slug добавляется «telegram»', () => {
  assert.equal(slugify('Привет'), 'privet-telegram');
  assert.equal(slugify('привет!!!'), 'privet-telegram');
  assert.equal(slugify('привет мир'), 'privet-mir');
});

test('два сообщения в одну минуту с одинаковыми словами получают разные имена (секунды отправки)', () => {
  const a = buildNote({ text: 'привет', channel: 'text', unixSeconds: BASE_DATE, timeZone: 'Etc/UTC' });
  const b = buildNote({ text: 'привет', channel: 'text', unixSeconds: BASE_DATE + 7, timeZone: 'Etc/UTC' });
  assert.equal(a.name, '2026-11-15-1132-note-privet-telegram-05.md');
  assert.equal(b.name, '2026-11-15-1132-note-privet-telegram-12.md');
  assert.notEqual(a.name, b.name);
});

test('секунды: переход через минуту и ноль в начале', () => {
  const t = Date.UTC(2026, 10, 15, 11, 32, 0) / 1000;
  assert.match(buildNote({ text: 'a b', channel: 'text', unixSeconds: t, timeZone: 'Etc/UTC' }).name, /-a-b-00\.md$/);
  assert.match(buildNote({ text: 'a b', channel: 'text', unixSeconds: t + 59, timeZone: 'Etc/UTC' }).name, /-a-b-59\.md$/);
});
