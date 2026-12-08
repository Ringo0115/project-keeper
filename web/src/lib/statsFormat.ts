// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// Status-bar number formatting, ported from the reference's token-format.ts.
// The cache-hit helper is deliberately integer-math: a partial hit must never
// round up to 100%, or the reading lies about whether the cache worked.

const BCP47: Record<'en' | 'zh', string> = { en: 'en-US', zh: 'zh-CN' };

function numberFormat(locale: 'en' | 'zh'): Intl.NumberFormat {
  return new Intl.NumberFormat(BCP47[locale] ?? 'en-US');
}

/** Compact token count: 517 / 12.2K / 517K / 1.2M. */
export function formatTokens(value: number, locale: 'en' | 'zh'): string {
  const safe = Math.max(0, value);
  const scaled = (candidate: number): string =>
    candidate >= 100 ? String(Math.round(candidate)) : String(Math.round(candidate * 10) / 10);
  if (safe < 1_000) return numberFormat(locale).format(Math.round(safe));
  if (safe < 1_000_000) return `${scaled(safe / 1_000)}K`;
  return `${scaled(safe / 1_000_000)}M`;
}

/** Exact integer token count with locale-owned digit grouping. */
export function formatExactTokens(value: number, locale: 'en' | 'zh'): string {
  return numberFormat(locale).format(Math.max(0, Math.round(value)));
}

/** ≥10 → integer; <10 → one decimal; negatives clamp to 0. */
export function formatTokensPerSecond(tps: number): string {
  const clamped = Math.max(0, tps);
  return clamped >= 10 ? String(Math.round(clamped)) : String(Math.round(clamped * 10) / 10);
}

/** Compact duration: 45.2s under a minute, 2m42s from there on. */
export function formatDuration(ms: number): string {
  const seconds = Math.max(0, ms) / 1_000;
  if (seconds < 60) return `${Math.round(seconds * 10) / 10}s`;
  const whole = Math.round(seconds);
  return `${Math.floor(whole / 60)}m${whole % 60}s`;
}

/**
 * Round a cache-read ratio to exact percentage units, with positive ties
 * rounded up. Kept identical to the reference implementation.
 */
function roundedPercentUnits(
  cacheReadTokens: number,
  denominator: number,
  decimalPlaces: 0 | 1,
): number {
  const unitsPerPercent = decimalPlaces === 0 ? 1 : 10;
  const scale = unitsPerPercent * 100;
  const doubledScale = scale * 2;
  const denominatorQuotient = Math.floor(denominator / doubledScale);
  const denominatorRemainder = denominator % doubledScale;
  let lower = 0;
  let upper = scale;
  while (lower < upper) {
    const candidate = Math.floor((lower + upper + 1) / 2);
    const factor = candidate * 2 - 1;
    const threshold = factor * denominatorQuotient
      + Math.ceil(factor * denominatorRemainder / doubledScale);
    if (cacheReadTokens >= threshold) lower = candidate;
    else upper = candidate - 1;
  }
  return lower;
}

function displayPercentUnits(units: number, decimalPlaces: 0 | 1): string {
  if (decimalPlaces === 0) return String(units);
  const whole = Math.floor(units / 10);
  const tenths = units % 10;
  return tenths === 0 ? String(whole) : `${whole}.${tenths}`;
}

/**
 * Display-ready cache-hit share without rounding a partial hit to 100%.
 * @returns percentage text, or null when there was no prompt input.
 */
export function formatCacheHitPercent(
  cacheReadTokens: number,
  promptTokens: number,
  decimalPlaces: 0 | 1 = 0,
): string | null {
  if (promptTokens <= 0) return null;
  const missedInputTokens = Math.max(0, promptTokens - cacheReadTokens);
  if (missedInputTokens === 0) return '100';

  const roundedUnits = roundedPercentUnits(cacheReadTokens, promptTokens, decimalPlaces);
  const fullHitUnits = decimalPlaces === 0 ? 100 : 1_000;
  if (roundedUnits < fullHitUnits) return displayPercentUnits(roundedUnits, decimalPlaces);

  let distinguishingPlaces = 1;
  let scaledDoubleGap = missedInputTokens * 200;
  const denominatorTens = Math.floor(promptTokens / 10);
  while (scaledDoubleGap <= denominatorTens) {
    scaledDoubleGap *= 10;
    distinguishingPlaces += 1;
  }
  const denominatorOnes = promptTokens % 10;
  let roundedLoss = 5;
  for (let loss = 1; loss < 5; loss += 1) {
    const factor = loss * 2 + 1;
    const threshold = factor * denominatorTens + Math.floor(factor * denominatorOnes / 10);
    if (scaledDoubleGap <= threshold) {
      roundedLoss = loss;
      break;
    }
  }
  return `99.${'9'.repeat(distinguishingPlaces - 1)}${10 - roundedLoss}`;
}
