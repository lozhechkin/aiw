// Запись нового файла через Google Drive API (область drive.file, только создание): заметки — в папку «telegram»
// (00 Inbox), задачи (пересланное и /task) — в отдельную закрытую папку «telegram-tasks» (WP57, SPEC v8.12, AD-30).
// Access token получается из refresh token при каждой записи; токены, id папок и содержимое не логируются.

import { stepMs } from './budget.js';
import { TASKS_FOLDER_NAME } from './config.js';
import { safeReason } from './util.js';

const TOKEN_URL = 'https://oauth2.googleapis.com/token';
const UPLOAD_URL = 'https://www.googleapis.com/upload/drive/v3/files?uploadType=multipart&fields=id,name';
const FILES_URL = 'https://www.googleapis.com/drive/v3/files';
const FOLDER_MIME = 'application/vnd.google-apps.folder';
/** Ключ KV с id папки «telegram-tasks», найденной или созданной ботом (id не секрет, но и не логируется). */
export const TASKS_FOLDER_KEY = 'folder:tasks';

export class DriveError extends Error {
  /** @param {string} userMessage краткая причина для владельца, без секретов; @param {number} [status] HTTP-статус Drive */
  constructor(userMessage, status) {
    super(userMessage);
    this.name = 'DriveError';
    this.userMessage = userMessage;
    this.status = status;
  }
}

async function readJson(res) {
  try {
    return await res.json();
  } catch {
    return null;
  }
}

export async function getAccessToken(env, fetchFn, budget) {
  // Таймаут шага берётся ДО try: BudgetError («не успел») не должен превращаться в сетевую ошибку.
  const timeoutMs = stepMs(budget);
  let res;
  try {
    res = await fetchFn(TOKEN_URL, {
      method: 'POST',
      headers: { 'content-type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({
        client_id: env.GOOGLE_CLIENT_ID,
        client_secret: env.GOOGLE_CLIENT_SECRET,
        refresh_token: env.GOOGLE_REFRESH_TOKEN,
        grant_type: 'refresh_token',
      }).toString(),
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch {
    throw new DriveError('Google недоступен (сеть)');
  }
  const data = await readJson(res);
  if (!res.ok || typeof data?.access_token !== 'string' || data.access_token === '') {
    const code = safeReason(typeof data?.error === 'string' ? data.error : '');
    if (code === 'invalid_grant') {
      throw new DriveError('Google отклонил refresh token (invalid_grant): нужна повторная авторизация');
    }
    throw new DriveError(`Google не выдал токен доступа (${res.status}${code ? ` ${code}` : ''})`);
  }
  return data.access_token;
}

function boundaryFor(content) {
  for (;;) {
    const bytes = crypto.getRandomValues(new Uint8Array(12));
    const boundary = `tgi${Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')}`;
    if (!content.includes(boundary)) return boundary;
  }
}

function driveFailure(res, data, notFoundHint) {
  const reason = safeReason(data?.error?.errors?.[0]?.reason || data?.error?.status || '');
  let hint = '';
  if (res.status === 404) hint = notFoundHint;
  else if (res.status === 401) hint = '; доступ отклонён';
  return new DriveError(`Drive вернул ${res.status}${reason ? ` ${reason}` : ''}${hint}`, res.status);
}

/** Загрузка нового файла в папку folderId. Успех — только если Drive вернул id файла. */
async function uploadFile(fetchFn, { name, content }, budget, { folderId, accessToken, notFoundHint }) {
  const metadata = { name, parents: [folderId], mimeType: 'text/markdown' };
  const boundary = boundaryFor(content);
  const body = [
    `--${boundary}`,
    'Content-Type: application/json; charset=UTF-8',
    '',
    JSON.stringify(metadata),
    `--${boundary}`,
    'Content-Type: text/markdown; charset=UTF-8',
    '',
    content,
    `--${boundary}--`,
    '',
  ].join('\r\n');

  const timeoutMs = stepMs(budget); // до try, см. getAccessToken
  let res;
  try {
    res = await fetchFn(UPLOAD_URL, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${accessToken}`,
        'content-type': `multipart/related; boundary=${boundary}`,
      },
      body,
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch {
    throw new DriveError('Drive недоступен (сеть)');
  }
  const data = await readJson(res);
  if (!res.ok) throw driveFailure(res, data, notFoundHint);
  if (typeof data?.id !== 'string' || data.id === '') {
    throw new DriveError('Drive не вернул id файла');
  }
  return { id: data.id, name: typeof data.name === 'string' && data.name ? data.name : name };
}

/**
 * Создаёт новый файл в папке 00 Inbox/telegram (INBOX_FOLDER_ID). Успех — только если Drive вернул id файла.
 * @returns {Promise<{id: string, name: string}>}
 */
export async function createInboxFile(env, fetchFn, file, budget) {
  const accessToken = await getAccessToken(env, fetchFn, budget);
  return uploadFile(fetchFn, file, budget, {
    folderId: env.INBOX_FOLDER_ID,
    accessToken,
    notFoundHint: '; папка 00 Inbox не найдена или недоступна приложению (область drive.file)',
  });
}

async function driveJson(fetchFn, url, init, budget) {
  const timeoutMs = stepMs(budget);
  let res;
  try {
    res = await fetchFn(url, { ...init, signal: AbortSignal.timeout(timeoutMs) });
  } catch {
    throw new DriveError('Drive недоступен (сеть)');
  }
  return { res, data: await readJson(res) };
}

/**
 * Папка «telegram-tasks»: ищет среди созданных приложением (с областью drive.file список видит только их; самую раннюю,
 * если их несколько), иначе создаёт в корне «Мой диск» (без parents). Перенос папки владельцем доступ не отнимает.
 */
async function findOrCreateTasksFolder(fetchFn, accessToken, budget) {
  const headers = { authorization: `Bearer ${accessToken}` };
  const q = `name = '${TASKS_FOLDER_NAME}' and mimeType = '${FOLDER_MIME}' and trashed = false`;
  const listUrl = `${FILES_URL}?${new URLSearchParams({ q, fields: 'files(id)', orderBy: 'createdTime', pageSize: '10', spaces: 'drive' })}`;
  const found = await driveJson(fetchFn, listUrl, { method: 'GET', headers }, budget);
  if (!found.res.ok) throw driveFailure(found.res, found.data, '');
  const first = Array.isArray(found.data?.files) ? found.data.files[0] : null;
  if (typeof first?.id === 'string' && first.id !== '') return first.id;

  const created = await driveJson(
    fetchFn,
    `${FILES_URL}?fields=id`,
    {
      method: 'POST',
      headers: { ...headers, 'content-type': 'application/json' },
      body: JSON.stringify({ name: TASKS_FOLDER_NAME, mimeType: FOLDER_MIME }),
    },
    budget,
  );
  if (!created.res.ok) throw driveFailure(created.res, created.data, '');
  if (typeof created.data?.id !== 'string' || created.data.id === '') {
    throw new DriveError('Drive не создал папку для задач');
  }
  return created.data.id;
}

async function readKv(env, key) {
  try {
    const value = await env.STATE.get(key);
    return typeof value === 'string' && value !== '' ? value : null;
  } catch {
    return null; // KV недоступен: папка будет найдена поиском
  }
}

async function writeKv(env, key, value) {
  try {
    await env.STATE.put(key, value);
  } catch {
    // не критично: в следующий раз папка снова найдётся поиском
  }
}

/**
 * Проверка сохранённой папки перед загрузкой: files.get с fields=id,trashed (только метаданные).
 * Нет (404) или в корзине — false; другая ошибка Drive — исключение (папку «исчезнувшей» не считаем).
 */
async function folderUsable(fetchFn, accessToken, folderId, budget) {
  const url = `${FILES_URL}/${encodeURIComponent(folderId)}?${new URLSearchParams({ fields: 'id,trashed', supportsAllDrives: 'true' })}`;
  const { res, data } = await driveJson(fetchFn, url, { method: 'GET', headers: { authorization: `Bearer ${accessToken}` } }, budget);
  if (res.status === 404) return false;
  if (!res.ok) throw driveFailure(res, data, '');
  return data?.trashed !== true;
}

/**
 * Создаёт новый файл в закрытой папке «telegram-tasks» (WP57), не в 00 Inbox.
 * Папка: TASKS_FOLDER_ID, если задан; иначе id из KV; иначе поиск или создание ботом (id запоминается в KV).
 * Сохранённый id (KV или TASKS_FOLDER_ID) перед загрузкой проверяется files.get (id,trashed): 404 или корзина — папка
 * отсутствует. Для KV бот один раз ищет или создаёт папку заново; для явного TASKS_FOLDER_ID — ошибка, ничего не пишется.
 */
export async function createTaskFile(env, fetchFn, file, budget) {
  const accessToken = await getAccessToken(env, fetchFn, budget);
  const notFoundHint = '; папка telegram-tasks не найдена или недоступна приложению (область drive.file)';
  const override = typeof env.TASKS_FOLDER_ID === 'string' ? env.TASKS_FOLDER_ID.trim() : '';
  if (override) {
    if (!(await folderUsable(fetchFn, accessToken, override, budget))) {
      throw new DriveError('папка telegram-tasks (TASKS_FOLDER_ID) не найдена или в корзине; проверьте id в wrangler.toml');
    }
    return uploadFile(fetchFn, file, budget, { folderId: override, accessToken, notFoundHint });
  }
  const cached = await readKv(env, TASKS_FOLDER_KEY);
  if (cached) {
    if (await folderUsable(fetchFn, accessToken, cached, budget)) {
      return uploadFile(fetchFn, file, budget, { folderId: cached, accessToken, notFoundHint });
    }
    await writeKv(env, TASKS_FOLDER_KEY, ''); // сохранённая папка исчезла или в корзине: ищем или создаём заново
  }
  const folderId = await findOrCreateTasksFolder(fetchFn, accessToken, budget);
  await writeKv(env, TASKS_FOLDER_KEY, folderId);
  return uploadFile(fetchFn, file, budget, { folderId, accessToken, notFoundHint });
}
