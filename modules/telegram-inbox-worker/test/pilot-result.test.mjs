import assert from 'node:assert/strict';
import { test } from 'node:test';
import { deliverPilotResult, PILOT_RESULT_KEY } from '../src/pilot-result.js';
import { makeEnv, makeFetch, OWNER } from './helpers.mjs';

const PR = 'https://github.com/example-owner/example-repo/pull/580';
const result = { task_id: 'wp58-pilot-580', pr: PR, state: 'merged', sha: 'a'.repeat(40) };

function fixture(payload = result) {
  const state = new Map([[PILOT_RESULT_KEY, JSON.stringify(payload)]]);
  return makeEnv({
    WP58_TELEGRAM_PILOT: 'true', WP58_PILOT_PR: PR,
    STATE: { get: async (key) => state.get(key) ?? null, put: async (key, value) => state.set(key, value) },
  });
}

test('pilot sends only the configured result to the owner and skips a sequential repeat', async () => {
  const env = fixture({ ...result, chat_id: 42, text: 'untrusted body' });
  const fetchFn = makeFetch();
  assert.equal(await deliverPilotResult(env, fetchFn), 'sent');
  assert.equal(await deliverPilotResult(env, fetchFn), 'already_attempted');
  assert.equal(fetchFn.sent().length, 1);
  assert.equal(fetchFn.sent()[0].chat_id, OWNER);
  assert.match(fetchFn.sent()[0].text, /Статус: merged/);
  assert.doesNotMatch(fetchFn.sent()[0].text, /untrusted body/);
});

test('disabled pilot and mismatched target never send', async () => {
  const fetchFn = makeFetch();
  assert.equal(await deliverPilotResult(makeEnv(), fetchFn), 'disabled');
  assert.equal(await deliverPilotResult(fixture({ ...result, pr: PR + '1' }), fetchFn), 'invalid_result');
  assert.equal(fetchFn.sent().length, 0);
});

test('an ambiguous Telegram response stops automatic retries', async () => {
  const env = fixture();
  let calls = 0;
  const failed = async () => { calls++; throw new Error('simulated network failure'); };
  assert.equal(await deliverPilotResult(env, failed), 'send_unconfirmed');
  assert.equal(await deliverPilotResult(env, failed), 'already_attempted');
  assert.equal(calls, 1);
});
