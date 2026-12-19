/** Read an operator-approved PR pilot result from the existing Worker KV. */
import { sendMessage } from './telegram.js';

export const PILOT_RESULT_KEY = 'wp58:telegram:result';
const PILOT_ATTEMPT_KEY = 'wp58:telegram:attempt';
const PR_URL = /^https:\/\/github\.com\/[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+\/pull\/[1-9][0-9]*$/;

export async function deliverPilotResult(env, fetchFn) {
  if (env.WP58_TELEGRAM_PILOT !== 'true' || !PR_URL.test(env.WP58_PILOT_PR ?? '')) return 'disabled';
  if (!env.STATE || !env.TELEGRAM_BOT_TOKEN || !/^[0-9]{1,20}$/.test(env.OWNER_CHAT_ID ?? '')) return 'disabled';

  try {
    if ((await env.STATE.get(PILOT_ATTEMPT_KEY)) !== null) return 'already_attempted';
    const raw = await env.STATE.get(PILOT_RESULT_KEY);
    if (!raw) return 'no_result';
    if (raw.length > 1024) return 'invalid_result';
    const result = JSON.parse(raw);
    if (!result || result.task_id !== 'wp58-pilot-580' || result.pr !== env.WP58_PILOT_PR
        || !['open', 'closed', 'merged'].includes(result.state)
        || typeof result.sha !== 'string' || !/^[0-9a-f]{40}$/.test(result.sha)) return 'invalid_result';

    // Reserve before sending. An ambiguous send requires inspection, never a blind repeat.
    // KV is eventually consistent, so this single scheduled consumer is a pilot, not a distributed lock.
    await env.STATE.put(PILOT_ATTEMPT_KEY, 'attempted');
    const text = `WP58 · ${result.task_id}\nPR: ${result.pr}\nСтатус: ${result.state}\nSHA: ${result.sha}`;
    return await sendMessage(env, fetchFn, text) ? 'sent' : 'send_unconfirmed';
  } catch {
    return 'unavailable';
  }
}
