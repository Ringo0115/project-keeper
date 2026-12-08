// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { ComponentProps } from 'react';
import { LocaleProvider } from '../i18n/LocaleContext';
import type { SessionStats } from '../types';
import ContextReminder from './ContextReminder';

function makeStats(used: number, window = 1_000): SessionStats {
  return {
    revision: 1,
    turns: 1,
    steps: 1,
    llmMs: 10,
    toolMs: 0,
    ttftMs: 5,
    ttftSteps: 1,
    decodeMs: 5,
    decodeTokens: 10,
    usage: {
      uncachedInputTokens: used,
      cacheReadTokens: 0,
      cacheWriteTokens: 0,
      outputTokens: 0,
    },
    context: { pressureTokens: used, projectedTokens: used, contextWindow: window },
    breakdown: { systemTokens: 0, toolsTokens: 0, messageTokens: 0 },
  };
}

function renderReminder(props: Partial<ComponentProps<typeof ContextReminder>> = {}) {
  return render(
    <LocaleProvider>
      <ContextReminder
        stats={props.stats === undefined ? makeStats(700) : props.stats}
        sessionId={props.sessionId ?? 's1'}
        onNewSession={props.onNewSession}
        onCompact={props.onCompact}
      />
    </LocaleProvider>,
  );
}

describe('ContextReminder', () => {
  it('appears at 70% of the model window and stays hidden below it', () => {
    const { rerender } = renderReminder();
    expect(screen.getByTestId('context-reminder')).toBeInTheDocument();

    rerender(
      <LocaleProvider>
        <ContextReminder stats={makeStats(690)} sessionId="s1" />
      </LocaleProvider>,
    );
    expect(screen.queryByTestId('context-reminder')).toBeNull();
  });

  it('ignore dismisses the reminder', () => {
    renderReminder();
    fireEvent.click(screen.getByTestId('context-reminder-ignore'));
    expect(screen.queryByTestId('context-reminder')).toBeNull();
  });

  it('new session runs the callback and dismisses', () => {
    const onNewSession = vi.fn();
    renderReminder({ onNewSession });
    fireEvent.click(screen.getByTestId('context-reminder-new'));
    expect(onNewSession).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId('context-reminder')).toBeNull();
  });

  it('compact shows progress, runs the callback, then dismisses', async () => {
    let resolve!: () => void;
    const onCompact = vi.fn(
      () => new Promise<void>((done) => { resolve = done; }),
    );
    renderReminder({ onCompact });

    fireEvent.click(screen.getByTestId('context-reminder-compact'));
    expect(screen.getByTestId('context-reminder-compact')).toBeDisabled();
    expect(screen.getByTestId('context-reminder-compact').textContent).toContain('Compacting');

    resolve();
    await waitFor(() => {
      expect(screen.queryByTestId('context-reminder')).toBeNull();
    });
    expect(onCompact).toHaveBeenCalledTimes(1);
  });
});
