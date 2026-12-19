// Проверка конфигурации Worker. Личных значений по умолчанию нет (AD-19):
// и TZ, и OWNER_CHAT_ID, и INBOX_FOLDER_ID обязательны, а при их отсутствии владелец получает понятный ответ.

export const REQUIRED_FOR_NOTES = [
  'TELEGRAM_BOT_TOKEN',
  'OWNER_CHAT_ID',
  'INBOX_FOLDER_ID',
  'TZ',
  'GOOGLE_CLIENT_ID',
  'GOOGLE_CLIENT_SECRET',
  'GOOGLE_REFRESH_TOKEN',
];

// Закрытая папка бота для пересланных сообщений и режима «задача» (WP57, SPEC v8.12, AD-30): бот находит её среди
// созданных им или создаёт сам (область drive.file); TASKS_FOLDER_ID (необязательная переменная) задаёт id явно.
export const TASKS_FOLDER_NAME = 'telegram-tasks';

export const REQUIRED_FOR_WEBHOOK_CHECK = ['TELEGRAM_BOT_TOKEN', 'OWNER_CHAT_ID', 'EXPECTED_WEBHOOK_URL'];

// Модель фиксирована: допуск AD-11 выдан только ей (docs/wp54/ad11-workers-ai.md). Переопределения через окружение нет.
export const WHISPER_MODEL = '@cf/openai/whisper-large-v3-turbo';

function isBlank(value) {
  return typeof value !== 'string' || value.trim() === '';
}

export function missingNames(env, names) {
  return names.filter((name) => isBlank(env[name]));
}

export function validTimeZone(tz) {
  if (isBlank(tz)) return false;
  try {
    new Intl.DateTimeFormat('en-GB', { timeZone: tz });
    return true;
  } catch {
    return false;
  }
}

/**
 * Возвращает текст ошибки конфигурации для владельца (только имена переменных, без значений) или null.
 */
export function configProblem(env) {
  const missing = missingNames(env, REQUIRED_FOR_NOTES);
  if (!env.STATE || typeof env.STATE.get !== 'function') missing.push('STATE (привязка KV)');
  if (missing.length > 0) {
    return `ошибка конфигурации: не заданы ${missing.join(', ')}`;
  }
  if (!validTimeZone(env.TZ)) {
    return 'ошибка конфигурации: TZ не распознана (нужно имя зоны IANA)';
  }
  return null;
}

export function voiceEnabled(env) {
  return env.VOICE_ENABLED === 'true';
}
