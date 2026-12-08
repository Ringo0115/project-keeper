// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { describe, expect, it } from 'vitest';
import {
  formatCacheHitPercent,
  formatDuration,
  formatExactTokens,
  formatTokens,
  formatTokensPerSecond,
} from './statsFormat';

describe('statsFormat', () => {
  it('formats compact token counts with K/M', () => {
    expect(formatTokens(517, 'en')).toBe('517');
    expect(formatTokens(12_200, 'en')).toBe('12.2K');
    expect(formatTokens(517_000, 'en')).toBe('517K');
    expect(formatTokens(1_500_000, 'en')).toBe('1.5M');
    expect(formatTokens(-10, 'en')).toBe('0');
  });

  it('formats exact counts with grouping', () => {
    expect(formatExactTokens(1_234_567, 'en')).toBe('1,234,567');
    expect(formatExactTokens(-5, 'en')).toBe('0');
  });

  it('formats tokens per second by magnitude', () => {
    expect(formatTokensPerSecond(85.4)).toBe('85');
    expect(formatTokensPerSecond(9.94)).toBe('9.9');
    expect(formatTokensPerSecond(-3)).toBe('0');
  });

  it('formats compact durations', () => {
    expect(formatDuration(45_200)).toBe('45.2s');
    expect(formatDuration(162_000)).toBe('2m42s');
    expect(formatDuration(-1)).toBe('0s');
  });

  it('never rounds a partial cache hit up to 100%', () => {
    expect(formatCacheHitPercent(900, 1_000)).toBe('90');
    expect(formatCacheHitPercent(999, 1_000)).toBe('99.9');
    expect(formatCacheHitPercent(9_999, 10_000)).toBe('99.99');
    expect(formatCacheHitPercent(1_000, 1_000)).toBe('100');
    expect(formatCacheHitPercent(0, 1_000)).toBe('0');
    expect(formatCacheHitPercent(0, 0)).toBeNull();
    expect(formatCacheHitPercent(5, 0)).toBeNull();
  });
});
