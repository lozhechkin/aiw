import { deliverPilotResult } from './pilot-result.js';
// Telegram-бот WP54: заметки, задачи и текстовая консультация Look.
// fetch — вебхук Telegram; scheduled — суточная сверка адреса вебхука.
// Журнал: только закрытые коды ошибок; текст заметок, токены и адреса в журнал не попадают.
// УСЛОВИЕ AD-11 (docs/wp54/ad11-workers-ai.md): журналы Worker — только закрытые коды, без текста заметок, аудио
// и расшифровки; «console.*» с содержимым и включение observability запрещены. Нарушение снимает допуск Workers AI.

import { Budget, BudgetError, EXPIRED_REASON, MIN_STEP_MS, NOTICE_MS } from './budget.js';
import { configProblem, missingNames, REQUIRED_FOR_WEBHOOK_CHECK, voiceEnabled } from './config.js';
import { createInboxFile, createTaskFile, DriveError } from './drive.js';
import { handleLook, lookRequest } from './look.js';
import { detectTaskMode, hasUnsupportedMedia } from './mode.js';
import { buildNote, buildTaskNote } from './note.js';
import { assertNoSecret, RejectedError } from './secrets.js';
import { describeTelegramError, downloadFile, getWebhookInfo, MAX_FILE_BYTES, sendMessage } from './telegram.js';
import { constantTimeEqual, logCode } from './util.js';
import { transcribe, TranscribeError } from './whisper.js';

const IDEMPOTENCY_TTL_SECONDS = 3 * 24 * 60 * 60; // отметка «готово»
const PROCESSING_TTL_SECONDS = 120; // отметка «в работе»: короткая, чтобы сбой не блокировал повтор надолго (минимум KV — 60 с)
const MARK_PROCESSING = 'processing';
const MARK_DONE = 'done';
const MAX_BODY_CHARS = 1_000_000;

export const MESSAGES = {
  help: 'Пришлите текст или голосовое сообщение: запишу новой заметкой в 00 Inbox. Конфиденциальное (здоровье, финансы, документы) сюда не диктуйте. Пересланное сообщение или текст после /task (только текст) запишу в закрытую папку для разбора задач, не в 00 Inbox.',
  taskHint: '/task и текст задачи — в одном сообщении. Следующее сообщение без /task будет обычной заметкой',
  attachmentNotSaved: 'вложение не сохранено',
  taskTextOnly: 'в этом режиме (пересланное сообщение или /task) принимается только текст; ничего не записано',
  voiceOff: 'голос пока не включён, пришлите текстом',
  unsupported: 'принимаю только текст и голос',
};

function reply(status) {
  return new Response(null, { status });
}

function isOwner(message, env) {
  const owner = typeof env.OWNER_CHAT_ID === 'string' ? env.OWNER_CHAT_ID.trim() : '';
  if (!owner) return false;
  return (
    message?.chat?.type === 'private' &&
    String(message?.chat?.id) === owner &&
    String(message?.from?.id) === owner
  );
}

/** Короткое сообщение владельцу: свой таймаут NOTICE_MS, не зависит от остатка бюджета. */
function notify(env, fetchFn, text) {
  return sendMessage(env, fetchFn, text, NOTICE_MS);
}

async function saveNote(env, fetchFn, budget, { text, channel, unixSeconds }) {
  assertNoSecret(text);
  const note = buildNote({ text, channel, unixSeconds, timeZone: env.TZ });
  const file = await createInboxFile(env, fetchFn, note, budget);
  return file.name;
}

async function saveTask(env, fetchFn, budget, { text, forwarded, unixSeconds }) {
  assertNoSecret(text);
  const note = buildTaskNote({ text, forwarded, unixSeconds, timeZone: env.TZ });
  const file = await createTaskFile(env, fetchFn, note, budget);
  return file.name;
}

async function transcribeVoice(env, fetchFn, budget, media) {
  if (typeof media.file_size === 'number' && media.file_size > MAX_FILE_BYTES) {
    throw new TranscribeError('голосовое больше 20 МБ');
  }
  let bytes;
  try {
    bytes = await downloadFile(env, fetchFn, media.file_id, budget);
  } catch (error) {
    if (error instanceof BudgetError) throw error; // «не успел», а не причина скачивания
    throw new TranscribeError(`не удалось получить файл: ${describeTelegramError(error)}`);
  }
  return transcribe(env, bytes, budget);
}

async function handleMessage(message, env, fetchFn, now, budget) {
  const unixSeconds = Number.isInteger(message.date) ? message.date : Math.floor(now() / 1000);
  const media = message.voice || message.audio;

  // Пересланное или /task — режим «задача» (WP57): только текст, закрытая папка telegram-tasks, не 00 Inbox и не Workers AI.
  const task = detectTaskMode(message);
  if (task) {
    if (hasUnsupportedMedia(message) || (task.forwarded && task.content.trim() === '')) {
      await notify(env, fetchFn, MESSAGES.taskTextOnly);
      return { done: true };
    }
    if (task.content.trim() === '') {
      await notify(env, fetchFn, MESSAGES.taskHint);
      return { done: true };
    }
    // Сохранена только подпись, а вложение отброшено: «записано» с честной пометкой.
    return write(
      env,
      fetchFn,
      budget,
      () => saveTask(env, fetchFn, budget, { text: task.content, forwarded: task.forwarded, unixSeconds }),
      task.fromCaption ? ` (${MESSAGES.attachmentNotSaved})` : '',
    );
  }

  const look = lookRequest(message, env.TELEGRAM_BOT_TOKEN);
  if (look) {
    await handleLook(look, message.message_id, env, fetchFn, budget);
    return { done: true };
  }

  if (typeof message.text === 'string' && message.text.trim() !== '') {
    if (/^\/(start|help)(@\w+)?\s*$/i.test(message.text.trim())) {
      const lookHelp = env.LOOK_ENABLED === 'true' ? ' Для стилиста напиши /look и вопрос.' : '';
      await notify(env, fetchFn, MESSAGES.help + lookHelp);
      return { done: true };
    }
    return write(env, fetchFn, budget, () =>
      saveNote(env, fetchFn, budget, { text: message.text, channel: 'text', unixSeconds }),
    );
  }

  if (media && typeof media.file_id === 'string') {
    if (!voiceEnabled(env)) {
      await notify(env, fetchFn, MESSAGES.voiceOff);
      return { done: true };
    }
    return write(env, fetchFn, budget, async () => {
      const text = await transcribeVoice(env, fetchFn, budget, media);
      return saveNote(env, fetchFn, budget, { text, channel: 'voice', unixSeconds });
    });
  }

  await notify(env, fetchFn, MESSAGES.unsupported);
  return { done: true };
}

/** Выполняет запись и сообщает владельцу итог; «записано» уходит только после успешного ответа Drive. */
async function write(env, fetchFn, budget, action, suffix = '') {
  try {
    const name = await action();
    await notify(env, fetchFn, `записано: ${name}${suffix}`);
    return { done: true, marked: true };
  } catch (error) {
    let reason;
    if (error instanceof BudgetError || (budget.remaining() < MIN_STEP_MS && !(error instanceof RejectedError))) {
      // Бюджет исчерпан: оборванный таймаутом вызов — это «не успел», а не сетевая ошибка.
      logCode('budget');
      reason = EXPIRED_REASON;
    } else if (error instanceof DriveError || error instanceof TranscribeError || error instanceof RejectedError) {
      reason = error.userMessage;
    } else {
      reason = 'внутренняя ошибка';
      logCode('unexpected');
    }
    await notify(env, fetchFn, `не записано: ${reason}`);
    return { done: true, marked: true };
  }
}

async function putMark(env, key, value, ttl) {
  try {
    await env.STATE.put(key, value, { expirationTtl: ttl });
  } catch {
    logCode('kv_put');
  }
}

/** Обработка сообщения; ошибки не выходят наружу (иначе waitUntil потерял бы «не записано»). По итогу — отметка «готово». */
async function processMessage(message, key, env, fetchFn, now, budget) {
  try {
    await handleMessage(message, env, fetchFn, now, budget);
  } catch {
    logCode('unhandled');
    await notify(env, fetchFn, 'не записано: внутренняя ошибка');
  }
  if (key) await putMark(env, key, MARK_DONE, IDEMPOTENCY_TTL_SECONDS);
}

export async function handleRequest(request, env, deps = {}) {
  const fetchFn = deps.fetch || globalThis.fetch;
  const now = deps.now || Date.now; // время сообщения (запасной вариант); бюджет считается по deps.clock
  const budget = new Budget(deps.clock || Date.now, deps.budgetMs);

  if (!env.WEBHOOK_PATH || !env.WEBHOOK_SECRET_TOKEN) {
    logCode('config_webhook');
    return reply(500);
  }
  const url = new URL(request.url);
  if (request.method !== 'POST' || !(await constantTimeEqual(url.pathname, env.WEBHOOK_PATH))) {
    return reply(404);
  }
  const header = request.headers.get('x-telegram-bot-api-secret-token');
  if (!(await constantTimeEqual(header ?? '', env.WEBHOOK_SECRET_TOKEN))) {
    return reply(401);
  }

  let update;
  try {
    const raw = await request.text();
    if (raw.length > MAX_BODY_CHARS) return reply(200);
    update = JSON.parse(raw);
  } catch {
    return reply(400);
  }

  const message = update?.message;
  if (!message || !isOwner(message, env)) return reply(200);

  try {
    const problem = configProblem(env);
    if (problem) {
      logCode('config');
      if (!missingNames(env, ['TELEGRAM_BOT_TOKEN', 'OWNER_CHAT_ID']).length) {
        await notify(env, fetchFn, problem);
      }
      return reply(200);
    }

    const key = Number.isInteger(update.update_id) ? `upd:${update.update_id}` : null;
    if (key && (await env.STATE.get(key)) !== null) return reply(200);
    // Отметка «в работе» — ДО обработки: повторная доставка во время зависшей первой ничего не создаст.
    if (key) await putMark(env, key, MARK_PROCESSING, PROCESSING_TTL_SECONDS);

    // Обработка — после немедленного ответа 200 Telegram (ctx.waitUntil), чтобы Telegram не слал повтор по таймауту.
    // Работа в waitUntil ограничена 30 с (документация Cloudflare), поэтому всё укладывается в бюджет 25 с (budget.js).
    // Голос обрабатывается тем же путём и тем же бюджетом: ожидание до ответа Telegram опирается на недокументированный
    // таймаут вебхука и на отмену обработчика при обрыве соединения, а лимит waitUntil документирован (см. README).
    const job = processMessage(message, key, env, fetchFn, now, budget);
    if (typeof deps.waitUntil === 'function') deps.waitUntil(job);
    else await job;
  } catch {
    logCode('unhandled');
    await notify(env, fetchFn, 'не записано: внутренняя ошибка');
  }
  return reply(200);
}

/** Суточная сверка: адрес вебхука должен совпадать с ожидаемым. Расхождение — предупреждение владельцу. */
export async function handleScheduled(env, deps = {}) {
  const fetchFn = deps.fetch || globalThis.fetch;
  if (missingNames(env, REQUIRED_FOR_WEBHOOK_CHECK).length > 0) {
    logCode('config_cron');
    return { checked: false };
  }
  let info;
  try {
    info = await getWebhookInfo(env, fetchFn);
  } catch {
    logCode('webhook_info');
    return { checked: false };
  }
  const actual = typeof info?.url === 'string' ? info.url : '';
  if (actual !== '' && actual === env.EXPECTED_WEBHOOK_URL) return { checked: true, ok: true };

  const what = actual === '' ? 'адрес вебхука пуст' : 'адрес вебхука не совпадает с ожидаемым';
  // Только дата последней ошибки доставки: last_error_message не используется (в нём бывает адрес вебхука).
  const errorDate =
    Number.isInteger(info?.last_error_date) && info.last_error_date > 0
      ? ` Последняя ошибка доставки у Telegram: ${new Date(info.last_error_date * 1000).toISOString().slice(0, 10)} (UTC).`
      : '';
  await sendMessage(
    env,
    fetchFn,
    `ВНИМАНИЕ: ${what}.${errorDate} Возможна компрометация токена бота. Проверьте бота, при подозрении отзовите токен у @BotFather (/revoke) и перевыложите бота.`,
  );
  return { checked: true, ok: false };
}

export default {
  fetch: (request, env, ctx) =>
    handleRequest(request, env, {
      waitUntil: ctx && typeof ctx.waitUntil === 'function' ? (promise) => ctx.waitUntil(promise) : undefined,
    }),
  scheduled: (_event, env, ctx) => {
    ctx.waitUntil(handleScheduled(env).then(async (check) => {
      if (check.ok === true) {
        const status = await deliverPilotResult(env, globalThis.fetch);
        if (status !== 'disabled' && status !== 'no_result' && status !== 'already_attempted') {
          logCode('pilot_' + status);
        }
      }
    }));
  },
};
