// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import type { SessionStats } from '../types';

/** Reject a malformed or partial payload instead of throwing inside render. */
export function isSessionStats(value: unknown): value is SessionStats {
  if (typeof value !== 'object' || value === null) return false;
  const candidate = value as Partial<SessionStats>;
  const usage = candidate.usage as Partial<SessionStats['usage']> | undefined;
  const context = candidate.context as Partial<SessionStats['context']> | undefined;
  const breakdown = candidate.breakdown as Partial<SessionStats['breakdown']> | undefined;
  return (
    typeof candidate.revision === 'number'
    && typeof candidate.turns === 'number'
    && typeof candidate.steps === 'number'
    && typeof candidate.llmMs === 'number'
    && typeof candidate.toolMs === 'number'
    && typeof candidate.ttftMs === 'number'
    && typeof candidate.ttftSteps === 'number'
    && typeof candidate.decodeMs === 'number'
    && typeof candidate.decodeTokens === 'number'
    && typeof usage?.uncachedInputTokens === 'number'
    && typeof usage.cacheReadTokens === 'number'
    && typeof usage.cacheWriteTokens === 'number'
    && typeof usage.outputTokens === 'number'
    && typeof context === 'object' && context !== null
    && typeof breakdown?.systemTokens === 'number'
    && typeof breakdown.toolsTokens === 'number'
    && typeof breakdown.messageTokens === 'number'
  );
}
