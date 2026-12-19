// Режим сообщения (WP57, SPEC v8.12, AD-30): пересланное владельцем или команда /task — «задача»; остальное — заметка.
// Разбор не читает и не хранит данные отправителя пересылки: нужен только сам факт пересылки.

// Современный признак (Bot API 7.0+): forward_origin. Старые поля проверяются тоже; что они ещё приходят, взято из общих
// знаний, на живом боте и по документации Telegram не проверено (docs/wp57/README.md, README бота).
const LEGACY_FORWARD_FIELDS = ['forward_from', 'forward_from_chat', 'forward_sender_name', 'forward_date'];

// Вложения, которые в режиме «задача» не принимаются: голос, аудио, видео, кружок, документ, анимация.
const UNSUPPORTED_MEDIA = ['voice', 'audio', 'video', 'video_note', 'document', 'animation'];

// «/task», «/task@<имя_бота>», затем пробел, перевод строки или конец; «/taskfoo» командой не считается.
const TASK_COMMAND = /^\/task(?:@\w+)?(?=\s|$)/i;

export function isForwarded(message) {
  if (message?.forward_origin) return true;
  return LEGACY_FORWARD_FIELDS.some((field) => message?.[field] !== undefined && message[field] !== null);
}

/** Текст сообщения: text, иначе caption (подпись к фото и т. п.); пустая строка, если текста нет. */
export function messageText(message) {
  if (typeof message?.text === 'string') return message.text;
  if (typeof message?.caption === 'string') return message.caption;
  return '';
}

export function hasUnsupportedMedia(message) {
  return UNSUPPORTED_MEDIA.some((field) => message?.[field]);
}

/**
 * @returns {null | {kind: 'task', forwarded: boolean, content: string, fromCaption: boolean}}
 *   null — обычная заметка владельца (текст или голос). Для задачи content — текст без команды /task
 *   (у пересланного — весь текст как есть; пустая строка, если текста нет).
 */
export function detectTaskMode(message) {
  const text = messageText(message);
  // fromCaption: текста нет, есть подпись — значит, у сообщения было вложение (фото и т. п.), которое не сохраняется.
  const fromCaption = typeof message?.text !== 'string' && typeof message?.caption === 'string';
  if (isForwarded(message)) return { kind: 'task', forwarded: true, content: text, fromCaption };
  const trimmed = text.trimStart();
  const command = TASK_COMMAND.exec(trimmed);
  if (command) return { kind: 'task', forwarded: false, content: trimmed.slice(command[0].length).trim(), fromCaption };
  return null;
}
