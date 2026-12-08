// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { LocaleProvider } from '../i18n/LocaleContext';
import type { SessionStats } from '../types';
import { StatsBarView, type StatsBarViewProps } from './SessionStatsBar';

function makeStats(overrides: Partial<SessionStats> = {}): SessionStats {
  return {
    revision: 7,
    turns: 12,
    steps: 27,
    llmMs: 1_200,
    toolMs: 300,
    ttftMs: 400,
    ttftSteps: 4,
    decodeMs: 800,
    decodeTokens: 68,
    usage: {
      uncachedInputTokens: 100,
      cacheReadTokens: 1_200,
      cacheWriteTokens: 0,
      outputTokens: 200,
    },
    context: {
      pressureTokens: 14_000,
      projectedTokens: 14_000,
      contextWindow: 200_000,
    },
    breakdown: { systemTokens: 300, toolsTokens: 200, messageTokens: 500 },
    ...overrides,
  };
}

function renderBar(props: Partial<StatsBarViewProps> = {}) {
  return render(
    <LocaleProvider>
      <StatsBarView
        stats={props.stats === undefined ? makeStats() : props.stats}
        mode={props.mode ?? 'detailed'}
        onNewSession={props.onNewSession}
      />
    </LocaleProvider>,
  );
}

describe('SessionStatsBar', () => {
  it('detailed mode shows counts, speed, total, cache hit and context', () => {
    renderBar();
    const bar = screen.getByTestId('session-stats-bar');
    expect(bar.textContent).toContain('12 turns 27 steps');
    expect(bar.textContent).toContain('85 tok/s');
    expect(bar.textContent).toContain('1.5K tok');
    expect(bar.textContent).toContain('cache hit 92%');
    expect(bar.textContent).toContain('7%');
  });

  it('compact mode keeps only speed and cache hit', () => {
    renderBar({ mode: 'compact' });
    const bar = screen.getByTestId('session-stats-bar');
    expect(bar.textContent).toContain('85 tok/s');
    expect(bar.textContent).toContain('cache hit 92%');
    expect(bar.textContent).not.toContain('turns');
    expect(bar.textContent).not.toContain('1.5K tok');
    expect(bar.textContent).not.toContain('7%');
  });

  it('keeps the row visible with zeros when there is nothing to show', () => {
    renderBar({
      stats: makeStats({
        steps: 0,
        turns: 0,
        decodeMs: 0,
        decodeTokens: 0,
        usage: {
          uncachedInputTokens: 0,
          cacheReadTokens: 0,
          cacheWriteTokens: 0,
          outputTokens: 0,
        },
        context: {},
      }),
    });
    const bar = screen.getByTestId('session-stats-bar');
    expect(bar.textContent).toContain('0 turns 0 steps');
    expect(bar.textContent).toContain('0 tok/s');
    expect(bar.textContent).toContain('0 tok');
    expect(bar.textContent).toContain('0%');
  });

  it('renders zeros instead of trusting a malformed payload', () => {
    renderBar({ stats: { revision: 1 } as unknown as SessionStats });
    const bar = screen.getByTestId('session-stats-bar');
    expect(bar.textContent).toContain('0 turns 0 steps');
    expect(bar.textContent).toContain('0 tok/s');
  });

  it('renders zeros when the host has not sent anything yet', () => {
    renderBar({ stats: null });
    const bar = screen.getByTestId('session-stats-bar');
    expect(bar.textContent).toContain('0 turns 0 steps');
  });

  it('opens the activity dialog, exposes aria-expanded, closes on Escape', () => {
    renderBar();
    const button = screen.getByRole('button', { name: /12 turns 27 steps/ });
    expect(button.getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(button);
    expect(button.getAttribute('aria-expanded')).toBe('true');
    const dialog = screen.getByRole('dialog', { name: 'Turn timing' });
    expect(dialog.textContent).toContain('Model time');
    expect(dialog.textContent).toContain('Tool time');
    expect(dialog.textContent).toContain('Avg first token');
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('opens the usage dialog with all four buckets', () => {
    renderBar();
    const button = screen.getByRole('button', { name: /1\.5K tok/ });
    fireEvent.click(button);
    const dialog = screen.getByRole('dialog', { name: 'Token usage' });
    expect(dialog.textContent).toContain('Input (uncached)');
    expect(dialog.textContent).toContain('Cache read');
    expect(dialog.textContent).toContain('Output');
  });

  it('offers a new session from the context dialog', () => {
    const onNewSession = vi.fn();
    renderBar({ onNewSession });
    const button = screen.getByRole('button', { name: /Context: 7% used/ });
    fireEvent.click(button);
    fireEvent.click(screen.getByRole('button', { name: 'New session' }));
    expect(onNewSession).toHaveBeenCalledTimes(1);
  });
});
