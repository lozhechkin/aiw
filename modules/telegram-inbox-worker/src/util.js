// Общие мелочи Worker: сравнение за постоянное время, base64, очистка причин ошибок.
// Ни одна функция не пишет в журнал и не принимает секреты в сообщения об ошибках.

const encoder = new TextEncoder();

/**
 * Сравнение строк за постоянное время: обе стороны сначала хешируются SHA-256,
 * затем сравниваются 32 байта без раннего выхода. Длина секрета не раскрывается.
 */
export async function constantTimeEqual(a, b) {
  if (typeof a !== 'string' || typeof b !== 'string') return false;
  const [ha, hb] = await Promise.all([
    crypto.subtle.digest('SHA-256', encoder.encode(a)),
    crypto.subtle.digest('SHA-256', encoder.encode(b)),
  ]);
  const x = new Uint8Array(ha);
  const y = new Uint8Array(hb);
  let diff = 0;
  for (let i = 0; i < x.length; i += 1) diff |= x[i] ^ y[i];
  return diff === 0;
}

/** Байты в base64; быстрый путь через встроенный toBase64, если он есть (меньше CPU на Workers Free). */
export function toBase64(bytes) {
  if (typeof bytes.toBase64 === 'function') return bytes.toBase64();
  let binary = '';
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

/** Причина из ответа внешнего сервиса: только безопасные символы и короткая длина. */
export function safeReason(value) {
  if (typeof value !== 'string') return '';
  return value.replace(/[^A-Za-z0-9_ .:-]/g, '').slice(0, 60);
}

/** Закрытый набор кодов для журнала: только код, никакого текста заметок и значений. */
export function logCode(code) {
  console.error(`telegram-inbox: ${code}`);
}
