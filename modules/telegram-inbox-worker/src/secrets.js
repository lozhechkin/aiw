// Простая проверка текста заметки на похожее на секрет (AD-9: секреты в бот не диктуются).
// Это защита от случайной вставки, а не гарантия: проверяются только самые узнаваемые образцы.

export class RejectedError extends Error {
  /** @param {string} userMessage краткая причина для владельца */
  constructor(userMessage) {
    super(userMessage);
    this.name = 'RejectedError';
    this.userMessage = userMessage;
  }
}

export const SECRET_REASON =
  'похоже на секрет — не отправляйте ключи и пароли боту; удалите это сообщение из чата';

const PATTERNS = [
  /\bgh[pousr]_[A-Za-z0-9]{20,}/, // токены GitHub
  /\bgithub_pat_[A-Za-z0-9_]{20,}/,
  /\bsk-[A-Za-z0-9_-]{20,}/, // ключи API вида sk-…
  /\bAIza[0-9A-Za-z_-]{30,}/, // ключи Google
  /\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/, // ключи доступа AWS
  /\bxox[bp]-[A-Za-z0-9-]{10,}/, // токены Slack
  /\b\d{8,10}:[A-Za-z0-9_-]{35}\b/, // токены ботов Telegram
  /-----BEGIN [A-Z ]*PRIVATE KEY-----/, // закрытые ключи
];

export function looksLikeSecret(text) {
  const value = String(text);
  return PATTERNS.some((pattern) => pattern.test(value));
}

/** Бросает RejectedError, если текст похож на секрет. */
export function assertNoSecret(text) {
  if (looksLikeSecret(text)) throw new RejectedError(SECRET_REASON);
}
