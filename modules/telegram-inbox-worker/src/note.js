// Формат заметки v1 (templates/prompts/note.md): имя YYYY-MM-DD-HHMM-note-<slug>-СС.md (СС — секунды отправки),
// фронтматтер type, tags, channel, created, time; тело — исходный текст как есть.
// Файл задачи (WP57; пересланное сообщение или /task): имя YYYY-MM-DD-HHMM-task-<slug>-СС.md (та же схема, «task» вместо
// «note»), фронтматтер type: task-source, class: confidential, channel: telegram, forwarded, created; отправитель не пишется.

const TRANSLIT = {
  а: 'a', б: 'b', в: 'v', г: 'g', д: 'd', е: 'e', ё: 'e', ж: 'zh', з: 'z', и: 'i', й: 'y',
  к: 'k', л: 'l', м: 'm', н: 'n', о: 'o', п: 'p', р: 'r', с: 's', т: 't', у: 'u', ф: 'f',
  х: 'kh', ц: 'ts', ч: 'ch', ш: 'sh', щ: 'shch', ъ: '', ы: 'y', ь: '', э: 'e', ю: 'yu', я: 'ya',
};

// Имя файла не длиннее 64 знаков (AD-8): 21 (дата-время-note-) + slug + 3 (-СС) + 3 (.md) => slug до 37.
const MAX_SLUG = 37;
const MAX_WORDS = 5;
const MAX_TITLE = 60;
export const FALLBACK_SLUG = 'telegram';
export const FALLBACK_TITLE = 'Заметка из Telegram';

/** Транслит первых слов текста в kebab-case; пусто — «telegram»; одно слово — с добавкой «-telegram». */
export function slugify(text) {
  const latin = Array.from(String(text).toLowerCase())
    .map((ch) => (ch in TRANSLIT ? TRANSLIT[ch] : ch))
    .join('');
  const words = latin.split(/[^a-z0-9]+/).filter(Boolean).slice(0, MAX_WORDS);
  if (words.length === 1) return `${words[0].slice(0, MAX_SLUG - FALLBACK_SLUG.length - 1)}-${FALLBACK_SLUG}`;
  let slug = '';
  for (const word of words) {
    const next = slug ? `${slug}-${word}` : word;
    if (next.length > MAX_SLUG) break;
    slug = next;
  }
  if (!slug && words.length > 0) slug = words[0].slice(0, MAX_SLUG);
  return slug || FALLBACK_SLUG;
}

/** Дата и время по часовому поясу владельца (TZ); без умолчания — зону задаёт вызывающий. */
export function localParts(unixSeconds, timeZone) {
  const fmt = new Intl.DateTimeFormat('en-GB', {
    timeZone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  });
  const parts = Object.fromEntries(fmt.formatToParts(new Date(unixSeconds * 1000)).map((p) => [p.type, p.value]));
  return { date: `${parts.year}-${parts.month}-${parts.day}`, hh: parts.hour, mm: parts.minute };
}

/** Короткий заголовок из первой строки текста; разметка в начале срезается. */
export function makeTitle(text) {
  const first = String(text).split(/\r?\n/).find((line) => line.trim() !== '') || '';
  let title = first.replace(/^[\s#>*+\-`_~|]+/, '').replace(/\s+/g, ' ').trim();
  if (title.length > MAX_TITLE) {
    const cut = title.slice(0, MAX_TITLE);
    const space = cut.lastIndexOf(' ');
    title = `${(space > 20 ? cut.slice(0, space) : cut).trim()}…`;
  }
  return title || FALLBACK_TITLE;
}

/**
 * @param {{text: string, channel: 'text'|'voice', unixSeconds: number, timeZone: string}} input
 * @returns {{name: string, content: string}}
 */
export function buildNote({ text, channel, unixSeconds, timeZone }) {
  const { date, hh, mm } = localParts(unixSeconds, timeZone);
  // Секунды отправки сообщения — суффикс: два сообщения в одну минуту с одинаковыми первыми словами не совпадут по имени.
  const seconds = String(((Math.floor(unixSeconds) % 60) + 60) % 60).padStart(2, '0');
  const name = `${date}-${hh}${mm}-note-${slugify(text)}-${seconds}.md`;
  const body = String(text);
  const content = [
    '---',
    'type: note',
    'tags: []',
    `channel: ${channel}`,
    `created: ${date}`,
    `time: ${hh}:${mm}`,
    '---',
    `# ${makeTitle(body)}`,
    '',
    '## Исходный текст',
    body.endsWith('\n') ? body : `${body}\n`,
  ].join('\n');
  return { name, content };
}

/**
 * Файл для закрытой папки «telegram-tasks» (WP57, SPEC v8.12, AD-30). Класс confidential: в тексте могут быть данные
 * третьих лиц. Имя отправителя и другие поля пересылки в файл не попадают — только текст.
 * @param {{text: string, forwarded: boolean, unixSeconds: number, timeZone: string}} input
 * @returns {{name: string, content: string}}
 */
export function buildTaskNote({ text, forwarded, unixSeconds, timeZone }) {
  const { date, hh, mm } = localParts(unixSeconds, timeZone);
  const seconds = String(((Math.floor(unixSeconds) % 60) + 60) % 60).padStart(2, '0');
  const name = `${date}-${hh}${mm}-task-${slugify(text)}-${seconds}.md`;
  const body = String(text);
  const content = [
    '---',
    'type: task-source',
    'class: confidential',
    'channel: telegram',
    `forwarded: ${forwarded ? 'true' : 'false'}`,
    `created: ${date}`,
    '---',
    `# ${makeTitle(body)}`,
    '',
    '## Исходный текст',
    body.endsWith('\n') ? body : `${body}\n`,
  ].join('\n');
  return { name, content };
}
