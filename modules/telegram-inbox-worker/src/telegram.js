// Тонкий клиент Telegram Bot API. Адреса содержат токен бота: они никогда не попадают
// в сообщения об ошибках и журнал, наружу выходит только числовой код.

import { DEFAULT_STEP_MS, stepMs } from './budget.js';
import { safeReason } from './util.js';

const API = 'https://api.telegram.org';
export const MAX_FILE_BYTES = 20 * 1024 * 1024; // предел скачивания для ботов (Bot API)

export class TelegramError extends Error {
  constructor(code) {
    super(`telegram:${code}`);
    this.name = 'TelegramError';
    this.code = code;
  }
}

async function call(env, fetchFn, method, payload, timeoutMs = DEFAULT_STEP_MS) {
  let res;
  try {
    res = await fetchFn(`${API}/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(payload ?? {}),
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch {
    throw new TelegramError('network');
  }
  let data = null;
  try {
    data = await res.json();
  } catch {
    // тело не JSON — ниже ошибка по статусу
  }
  if (!res.ok || !data || data.ok !== true) {
    throw new TelegramError(Number.isInteger(data?.error_code) ? data.error_code : res.status || 'unknown');
  }
  return data.result;
}

/** Отправка владельцу со своим коротким таймаутом. Ошибка отправки не должна ломать обработку: возвращает true/false. */
export async function sendMessage(env, fetchFn, text, timeoutMs = DEFAULT_STEP_MS, replyTo) {
  try {
    await call(env, fetchFn, 'sendMessage', {
      chat_id: env.OWNER_CHAT_ID,
      text,
      disable_web_page_preview: true,
      ...(Number.isInteger(replyTo) ? { reply_parameters: { message_id: replyTo } } : {}),
    }, timeoutMs);
    return true;
  } catch {
    return false;
  }
}

export async function getWebhookInfo(env, fetchFn) {
  return call(env, fetchFn, 'getWebhookInfo', {});
}

/** Скачивание файла сообщения: getFile → байты; каждый из двух вызовов берёт таймаут из бюджета. Путь файла проверяется строго. */
export async function downloadFile(env, fetchFn, fileId, budget) {
  const info = await call(env, fetchFn, 'getFile', { file_id: fileId }, stepMs(budget));
  const path = info?.file_path;
  if (typeof path !== 'string' || !/^[A-Za-z0-9_./-]+$/.test(path) || path.includes('..')) {
    throw new TelegramError('bad_file_path');
  }
  const timeoutMs = stepMs(budget); // до try: BudgetError не должен стать сетевой ошибкой
  let res;
  try {
    res = await fetchFn(`${API}/file/bot${env.TELEGRAM_BOT_TOKEN}/${path}`, {
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch {
    throw new TelegramError('network');
  }
  if (!res.ok) throw new TelegramError(res.status);
  const bytes = new Uint8Array(await res.arrayBuffer());
  if (bytes.length > MAX_FILE_BYTES) throw new TelegramError('too_large');
  return bytes;
}

export function describeTelegramError(error) {
  const code = error instanceof TelegramError ? safeReason(String(error.code)) : 'unknown';
  return `Telegram (${code})`;
}
