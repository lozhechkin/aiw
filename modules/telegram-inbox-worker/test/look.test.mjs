import { createPublicKey, generateKeyPairSync, verify } from 'node:crypto';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { handleRequest } from '../src/index.js';
import { forwardedUpdate, makeEnv, makeFetch, textUpdate, webhookRequest } from './helpers.mjs';

const REVISION = 'a'.repeat(40);
const keyPair = generateKeyPairSync('rsa', { modulusLength: 2048 });
const appKey = keyPair.privateKey.export({ type: 'pkcs8', format: 'pem' });
const MODEL = '@cf/openai/gpt-oss-20b';

function fixture(overrides = {}, { githubStatus = 200, tokenLifetimeMs = 3_600_000 } = {}) {
  const calls = [];
  const github = [];
  const grants = [];
  const telegram = makeFetch();
  const env = makeEnv({
    LOOK_ENABLED: 'true',
    LOOK_GITHUB_OWNER: 'example-owner',
    GITHUB_APP_ID: '123',
    GITHUB_APP_INSTALLATION_ID: '456',
    GITHUB_APP_PRIVATE_KEY: appKey,
    AI: {
      run(model, payload) {
        calls.push({ model, payload });
        return { choices: [{ message: { content: 'Попробуй PANT-001.' } }] };
      },
    },
    ...overrides,
  });
  const fetch = async (url, init) => {
    if (!url.startsWith('https://api.github.com/')) return telegram(url, init);
    if (url === 'https://api.github.com/app/installations/456/access_tokens') {
      grants.push(init);
      return Response.json({ token: 'synthetic-only', expires_at: new Date(Date.now() + tokenLifetimeMs).toISOString() });
    }
    github.push({ url: new URL(url), init });
    if (githubStatus !== 200) return new Response(null, { status: githubStatus });
    if (url.endsWith('/git/ref/heads/main')) return Response.json({ object: { sha: REVISION } });
    if (url.includes('/wardrobe.md')) return new Response('| PANT-001 | Пример брюк | Пример марки | Синие | Личная деталь |\nЛичная заметка');
    return new Response('Правила Look');
  };
  return {
    calls, github, grants, telegram,
    request: update => handleRequest(webhookRequest(update), env, { fetch }),
  };
}

test('/look reads pin-matched sources and replies without Drive writes', async () => {
  const f = fixture();
  const update = textUpdate('/look Что надеть без ремня?');
  assert.equal((await f.request(update)).status, 200);
  assert.equal(f.grants.length, 1);
  assert.deepEqual(JSON.parse(f.grants[0].body), { repositories: ['look-data'], permissions: { contents: 'read' } });
  assert.equal(f.grants[0].method, 'POST');
  const [header, claims, signature] = f.grants[0].headers.authorization.slice(7).split('.');
  assert.equal(JSON.parse(Buffer.from(header, 'base64url')).alg, 'RS256');
  const jwtClaims = JSON.parse(Buffer.from(claims, 'base64url'));
  assert.equal(jwtClaims.iss, '123');
  assert.equal(jwtClaims.exp - jwtClaims.iat, 540);
  assert.ok(verify('RSA-SHA256', Buffer.from(header + '.' + claims), createPublicKey(keyPair.privateKey), Buffer.from(signature, 'base64url')));
  assert.equal(f.github.length, 4);
  assert.ok(f.github.every(x => x.init.headers.authorization === 'Bearer synthetic-only'));
  assert.ok(f.github.every(x => x.url.pathname.startsWith('/repos/example-owner/look-data/')));
  assert.ok(f.github.slice(1).every(x => x.url.searchParams.get('ref') === REVISION));
  assert.deepEqual(f.github.slice(1).map(x => x.url.pathname.split('/contents/')[1]),
    ['docs/01-review-format.md', 'docs/02-etiquette-rules.md', 'wardrobe.md']);
  assert.equal(f.calls[0].model, MODEL);
  const messages = f.calls[0].payload.messages;
  assert.match(messages[0].content, /PANT-001/);
  assert.doesNotMatch(messages[0].content, /Личная заметка|Личная деталь/);
  assert.equal(messages[1].content, 'Что надеть без ремня?');
  assert.equal(f.telegram.uploads().length, 0);
  assert.match(f.telegram.sent()[0].text, /^Look · Попробуй/);
  assert.deepEqual(f.telegram.sent()[0].reply_parameters, { message_id: 7 });

  const followup = textUpdate('А обувь?', { updateId: 1002 });
  followup.message.reply_to_message = { from: { id: 123456, is_bot: true }, text: f.telegram.sent()[0].text };
  await f.request(followup);
  assert.deepEqual(f.calls[1].payload.messages.slice(1), [
    { role: 'user', content: 'Что надеть без ремня?' },
    { role: 'assistant', content: 'Попробуй PANT-001.' },
    { role: 'user', content: 'А обувь?' },
  ]);
  assert.equal(f.telegram.uploads().length, 0);
  await f.request(followup);
  assert.equal(f.calls.length, 2);
  assert.equal(f.grants.length, 1);
});

test('ordinary notes, /task and forwarded /look keep their Drive routes', async () => {
  const f = fixture();
  await f.request(textUpdate('Заметка'));
  await f.request(textUpdate('/task Задача', { updateId: 1002 }));
  await f.request(forwardedUpdate('/look Пересланное'));
  assert.equal(f.telegram.uploads().length, 3);
  assert.equal(f.calls.length, 0);
  assert.equal(f.github.length, 0);
});

test('disabled mode, other users and missing question cannot call GitHub or AI', async () => {
  const disabled = fixture({ LOOK_ENABLED: 'false' });
  await disabled.request(textUpdate('/look Вопрос'));
  assert.equal(disabled.github.length, 0);
  assert.equal(disabled.telegram.uploads().length, 0);
  const invalid = fixture({ LOOK_GITHUB_OWNER: '../elsewhere' });
  await invalid.request(textUpdate('/look Вопрос'));
  assert.equal(invalid.github.length, 0);
  const f = fixture();
  await f.request(textUpdate('/look Вопрос', { from: '12345' }));
  assert.equal(f.telegram.sent().length, 0);
  await f.request(textUpdate('/look', { updateId: 1002 }));
  assert.equal(f.github.length, 0);
  assert.equal(f.calls.length, 0);
  assert.match(f.telegram.sent()[0].text, /Напиши \/look/);
});

test('failed GitHub read prevents inference and never falls back to Drive', async () => {
  const f = fixture({}, { githubStatus: 403 });
  await f.request(textUpdate('/look Вопрос'));
  assert.equal(f.calls.length, 0);
  assert.equal(f.telegram.uploads().length, 0);
  assert.match(f.telegram.sent()[0].text, /не удалось/);
});

test('installation token near expiry is refreshed automatically', async () => {
  const f = fixture({}, { tokenLifetimeMs: 30_000 });
  await f.request(textUpdate('/look Первый вопрос'));
  await f.request(textUpdate('/look Второй вопрос', { updateId: 1002 }));
  assert.equal(f.grants.length, 2);
  assert.equal(f.calls.length, 2);
});
