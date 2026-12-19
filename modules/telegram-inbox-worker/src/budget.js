// Бюджет времени обработки (WP54). Cloudflare: ctx.waitUntil продлевает работу до 30 с после ответа вебхука,
// поэтому вся обработка укладывается в общий дедлайн 25 с от начала запроса; на ответ владельцу остаётся запас.
// Таймаут каждого внешнего вызова — не больше остатка бюджета и не больше STEP_CAP_MS; перед каждым шагом
// проверяется прошедшее время. Ответ владельцу (уведомление) — со своим коротким таймаутом NOTICE_MS.

export const TOTAL_BUDGET_MS = 25000;
export const STEP_CAP_MS = 8000;
export const NOTICE_MS = 4000; // 25 + 4 = 29 с < 30 с
export const MIN_STEP_MS = 1000; // меньше остатка — шаг не начинаем
export const DEFAULT_STEP_MS = STEP_CAP_MS; // для вызовов вне бюджета (суточная сверка)
export const EXPIRED_REASON = 'не успел, отправьте ещё раз';

export class BudgetError extends Error {
  constructor() {
    super(EXPIRED_REASON);
    this.name = 'BudgetError';
    this.userMessage = EXPIRED_REASON;
  }
}

export class Budget {
  /** @param {() => number} clock монотонные миллисекунды; @param {number} totalMs общий дедлайн */
  constructor(clock = Date.now, totalMs = TOTAL_BUDGET_MS) {
    this.clock = clock;
    this.totalMs = totalMs;
    this.startedAt = clock();
  }

  elapsed() {
    return this.clock() - this.startedAt;
  }

  remaining() {
    return this.totalMs - this.elapsed();
  }

  /** Бюджет исчерпан (с допуском на разброс таймеров). */
  expired() {
    return this.remaining() <= 50;
  }

  /** Таймаут следующего вызова; бросает BudgetError, если времени на шаг не осталось. */
  step() {
    const left = this.remaining();
    if (left < MIN_STEP_MS) throw new BudgetError();
    return Math.min(STEP_CAP_MS, Math.floor(left));
  }
}

/** Таймаут шага: из бюджета, а без бюджета — фиксированный предел. */
export function stepMs(budget) {
  return budget ? budget.step() : DEFAULT_STEP_MS;
}
