// Расшифровка голоса: Whisper на Workers AI. Аудио нигде не сохраняется, живёт только в памяти запроса.
// Включается переменной VOICE_ENABLED="true" (проверка AD-11 пройдена 2026-11-15, см. README).
// Модель фиксирована (WHISPER_MODEL в config.js): смена — только после новой проверки AD-11.

import { stepMs } from './budget.js';
import { WHISPER_MODEL } from './config.js';
import { toBase64 } from './util.js';

export class TranscribeError extends Error {
  constructor(userMessage) {
    super(userMessage);
    this.name = 'TranscribeError';
    this.userMessage = userMessage;
  }
}

export async function transcribe(env, audioBytes, budget) {
  if (!env.AI || typeof env.AI.run !== 'function') {
    throw new TranscribeError('расшифровка недоступна (нет привязки AI)');
  }
  const input = { audio: toBase64(audioBytes) };
  if (env.WHISPER_LANGUAGE) input.language = env.WHISPER_LANGUAGE;
  const timeoutMs = stepMs(budget);
  let timer;
  let output;
  try {
    // У env.AI.run нет сигнала отмены: ждём не дольше таймаута шага.
    output = await Promise.race([
      env.AI.run(WHISPER_MODEL, input),
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error('timeout')), timeoutMs);
      }),
    ]);
  } catch {
    throw new TranscribeError('расшифровка не удалась (Workers AI)');
  } finally {
    clearTimeout(timer);
  }
  const text = typeof output?.text === 'string' ? output.text.trim() : '';
  if (!text) throw new TranscribeError('расшифровка пустая');
  return text;
}
