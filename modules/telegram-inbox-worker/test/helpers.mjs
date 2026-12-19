// Помощники тестов: поддельные KV, окружение и fetch (Telegram, Google, Workers AI). Сети нет.

export const SECRET = {
  botToken: '123456:TESTBOTTOKEN_abcDEF',
  webhookSecret: 'webhook-secret-for-tests',
  webhookPath: '/hook/pathsecret0123456789',
  clientId: 'test-client-id.apps.example',
  clientSecret: 'GOCSPX-test-client-secret',
  refreshToken: '1//test-refresh-token-value',
  accessToken: 'access-token-test-value-0001',
};
export const OWNER = '100000001';
export const FOLDER = 'EXAMPLE_FOLDER_ID';
export const TASKS_FOLDER = 'EXAMPLE_TASKS_FOLDER_ID'; // папка «telegram-tasks», найденная поиском
export const NEW_TASKS_FOLDER = 'EXAMPLE_NEW_TASKS_FOLDER_ID'; // папка «telegram-tasks», созданная ботом
export const EXPECTED_URL = `https://bot.example.com${SECRET.webhookPath}`;

export class FakeKV {
  constructor() {
    this.map = new Map();
    this.puts = [];
  }
  async get(key) {
    return this.map.has(key) ? this.map.get(key) : null;
  }
  async put(key, value, options) {
    this.puts.push({ key, options });
    this.map.set(key, value);
  }
}

export function makeEnv(overrides = {}) {
  return {
    TELEGRAM_BOT_TOKEN: SECRET.botToken,
    WEBHOOK_SECRET_TOKEN: SECRET.webhookSecret,
    WEBHOOK_PATH: SECRET.webhookPath,
    EXPECTED_WEBHOOK_URL: EXPECTED_URL,
    OWNER_CHAT_ID: OWNER,
    INBOX_FOLDER_ID: FOLDER,
    TZ: 'Etc/GMT-3',
    VOICE_ENABLED: 'false',
    GOOGLE_CLIENT_ID: SECRET.clientId,
    GOOGLE_CLIENT_SECRET: SECRET.clientSecret,
    GOOGLE_REFRESH_TOKEN: SECRET.refreshToken,
    STATE: new FakeKV(),
    ...overrides,
  };
}

function json(status, body) {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
}

/**
 * Поддельная сеть. Записывает все вызовы в calls; поведение настраивается опциями.
 * drive: 'ok' | 'error403' | 'error404' | 'noid' | 'network' | 'slow'; token: 'ok' | 'invalid_grant'.
 * tasksFolder (поиск папки «telegram-tasks»): 'exists' | 'none' (поиск пуст, бот создаёт) | 'listError';
 * gone — id папок, которых нет (files.get и загрузка отвечают 404); trashed — id папок в корзине (files.get: trashed=true).
 */
export function makeFetch(options = {}) {
  const {
    drive = 'ok',
    token = 'ok',
    webhookUrl = EXPECTED_URL,
    voiceBytes = new Uint8Array([79, 103, 103, 83, 1, 2, 3]),
    sendFails = false,
    hold = null, // для drive: 'hold' — промис, до разрешения которого Drive «висит»
    lastErrorDate = null,
    tasksFolder = 'exists',
    gone = [],
    trashed = [],
  } = options;
  const calls = [];
  const fetchFn = async (url, init = {}) => {
    const u = String(url);
    const entry = { url: u, method: init.method || 'GET', headers: init.headers || {}, body: init.body };
    calls.push(entry);
    if (u === 'https://oauth2.googleapis.com/token') {
      if (token === 'invalid_grant') return json(400, { error: 'invalid_grant', error_description: 'Token has been expired or revoked.' });
      return json(200, { access_token: SECRET.accessToken, expires_in: 3599, token_type: 'Bearer' });
    }
    if (u.startsWith('https://www.googleapis.com/drive/v3/files')) {
      if (tasksFolder === 'listError') return json(500, { error: { code: 500, errors: [{ reason: 'backendError' }] } });
      const byId = /^https:\/\/www\.googleapis\.com\/drive\/v3\/files\/([^?]+)\?/.exec(u);
      if (byId) {
        const id = decodeURIComponent(byId[1]);
        if (gone.includes(id)) return json(404, { error: { code: 404, errors: [{ reason: 'notFound' }] } });
        return json(200, { id, trashed: trashed.includes(id) });
      }
      if ((init.method || 'GET') === 'GET') {
        return json(200, { files: tasksFolder === 'exists' ? [{ id: TASKS_FOLDER }] : [] });
      }
      return json(200, { id: NEW_TASKS_FOLDER });
    }
    if (u.startsWith('https://www.googleapis.com/upload/drive/v3/files')) {
      if (gone.includes(JSON.parse(String(init.body).split('\r\n')[3]).parents[0])) {
        return json(404, { error: { code: 404, errors: [{ reason: 'notFound' }] } });
      }
      if (drive === 'network') throw new TypeError('fetch failed');
      if (drive === 'error403') return json(403, { error: { code: 403, status: 'PERMISSION_DENIED', errors: [{ reason: 'insufficientFilePermissions' }] } });
      if (drive === 'error404') return json(404, { error: { code: 404, errors: [{ reason: 'notFound' }] } });
      if (drive === 'noid') return json(200, { name: 'x' });
      if (drive === 'hold') await hold;
      if (drive === 'slow') {
        // «Медленный» Drive: ответа нет, пока не сработает таймаут вызова (init.signal).
        await new Promise((resolve, reject) => {
          // AbortSignal.timeout не держит цикл событий (unref): страховочный таймер держит его до отмены.
          const keepAlive = setTimeout(resolve, 30000);
          init.signal.addEventListener('abort', () => { clearTimeout(keepAlive); reject(init.signal.reason); }, { once: true });
        });
      }
      const name = JSON.parse(String(init.body).split('\r\n')[3]).name;
      return json(200, { id: 'DRIVE_FILE_ID_1', name });
    }
    if (u.endsWith('/sendMessage')) {
      if (sendFails) return json(500, { ok: false, error_code: 500, description: 'boom' });
      return json(200, { ok: true, result: { message_id: 1 } });
    }
    if (u.endsWith('/getWebhookInfo')) {
      const result = { url: webhookUrl, pending_update_count: 0 };
      if (lastErrorDate) {
        result.last_error_date = lastErrorDate;
        result.last_error_message = 'Failed to resolve host: secret-host.example.net';
      }
      return json(200, { ok: true, result });
    }
    if (u.endsWith('/getFile')) {
      return json(200, { ok: true, result: { file_id: 'F', file_path: 'voice/file_1.oga' } });
    }
    if (u.includes('/file/bot')) {
      return new Response(voiceBytes, { status: 200 });
    }
    throw new Error(`неожиданный запрос в тесте: ${u.replace(SECRET.botToken, '<token>')}`);
  };
  fetchFn.calls = calls;
  fetchFn.sent = () =>
    calls.filter((c) => c.url.endsWith('/sendMessage')).map((c) => JSON.parse(c.body));
  fetchFn.folderCalls = () => calls.filter((c) => c.url.startsWith('https://www.googleapis.com/drive/v3/files'));
  fetchFn.uploads = () => calls.filter((c) => c.url.startsWith('https://www.googleapis.com/upload/'));
  return fetchFn;
}

/** Содержимое загруженного файла из multipart-тела запроса к Drive. */
export function parseUpload(call) {
  const body = String(call.body);
  const boundary = /multipart\/related; boundary=(\S+)/.exec(call.headers['content-type'])[1];
  const parts = body.split(`--${boundary}`).filter((p) => p.trim() !== '' && p.trim() !== '--');
  const [metaPart, mediaPart] = parts;
  const metadata = JSON.parse(metaPart.split('\r\n\r\n')[1].trim());
  const mediaHeaders = mediaPart.split('\r\n\r\n')[0];
  const content = mediaPart.slice(mediaPart.indexOf('\r\n\r\n') + 4).replace(/\r\n$/, '');
  return { metadata, content, mediaHeaders };
}

/** 2026-11-15 11:32 UTC = 14:32 в Etc/GMT-3 (UTC+3, без перехода на летнее время). */
export const BASE_DATE = Date.UTC(2026, 10, 15, 11, 32, 5) / 1000;

export function textUpdate(text, { updateId = 1001, from = OWNER, chat = OWNER, date = BASE_DATE, type = 'private' } = {}) {
  return {
    update_id: updateId,
    message: { message_id: 7, date, text, from: { id: Number(from), is_bot: false }, chat: { id: Number(chat), type } },
  };
}

/** Пересылка: признак forward_origin (современный) или старые поля; имена отправителя нарочно приметные. */
export function forwardedUpdate(text, { updateId = 3001, legacy = false, extra = {} } = {}) {
  const origin = legacy
    ? { forward_from: { id: 555, first_name: 'ИМЯ-ОТПРАВИТЕЛЯ-ПЕРЕСЛАННОГО' }, forward_date: BASE_DATE - 60 }
    : { forward_origin: { type: 'user', date: BASE_DATE - 60, sender_user: { id: 555, first_name: 'ИМЯ-ОТПРАВИТЕЛЯ-ПЕРЕСЛАННОГО' } } };
  const update = textUpdate(text, { updateId });
  Object.assign(update.message, origin, extra);
  if (text === null) delete update.message.text;
  return update;
}

export function voiceUpdate({ updateId = 2001, fileSize = 5000, kind = 'voice', date = BASE_DATE } = {}) {
  return {
    update_id: updateId,
    message: {
      message_id: 8,
      date,
      [kind]: { file_id: 'FILE_ID_1', file_size: fileSize, duration: 3 },
      from: { id: Number(OWNER), is_bot: false },
      chat: { id: Number(OWNER), type: 'private' },
    },
  };
}

export function webhookRequest(update, { path = SECRET.webhookPath, secret = SECRET.webhookSecret, method = 'POST' } = {}) {
  const headers = { 'content-type': 'application/json' };
  if (secret !== null) headers['x-telegram-bot-api-secret-token'] = secret;
  return new Request(`https://bot.example.com${path}`, {
    method,
    headers,
    body: method === 'POST' ? JSON.stringify(update) : undefined,
  });
}

/** Перехват console.* на время теста: возвращает собранные строки и функцию восстановления. */
export function captureConsole() {
  const lines = [];
  const original = {};
  for (const level of ['log', 'info', 'warn', 'error', 'debug']) {
    original[level] = console[level];
    console[level] = (...args) => lines.push(args.map(String).join(' '));
  }
  return {
    lines,
    restore() {
      for (const level of Object.keys(original)) console[level] = original[level];
    },
  };
}
