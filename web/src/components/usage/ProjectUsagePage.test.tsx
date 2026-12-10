// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

// @vitest-environment jsdom

import { describe, it, expect, vi, afterEach } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ProjectUsage } from '../../types';

const apiMock = vi.fn();
vi.mock('../../config', () => ({
  api: (...args: unknown[]) => apiMock(...args),
  ApiError: class ApiError extends Error {},
}));

import ProjectUsagePage from './ProjectUsagePage';

afterEach(() => {
  cleanup();
  apiMock.mockReset();
});

function buckets(uncached: number, read: number, write: number, output: number) {
  return {
    uncached_input: uncached,
    cache_read: read,
    cache_write: write,
    output,
  };
}

function rollup(b = buckets(800, 200, 0, 234)) {
  return {
    buckets: b,
    total: b.uncached_input + b.cache_read + b.cache_write + b.output,
    costs: [{ currency: 'USD', amount: 1.23, estimated: false }],
    uncosted_tokens: 0,
  };
}

function payload(overrides: Partial<ProjectUsage> = {}): ProjectUsage {
  const day = {
    day: '2026-12-10',
    ...rollup(),
  };
  return {
    project_id: 'demo',
    now: '2026-12-10T12:00:00',
    pricing_available: true,
    today: rollup(),
    last_7_days: rollup(),
    last_30_days: rollup(),
    total: rollup(),
    cache_hit_rate: 0.2,
    days: [day],
    by_model: [
      {
        provider: 'deepseek',
        model: 'deepseek-chat',
        ...rollup(),
      },
    ],
    by_agent: [{ agent: 'keeper', ...rollup() }],
    sessions: [
      {
        session_id: 'session-1',
        name: '整理 README',
        agent: 'keeper',
        model: 'deepseek-chat',
        origin: 'queue',
        last_activity_at: '2026-12-10T11:00:00',
        ...rollup(),
      },
    ],
    memory: {
      exists: true,
      loads: 1200,
      files: [
        {
          key: 'decisions',
          path: 'keeper/DECISIONS.md',
          exists: true,
          tokens: 900,
          loads: 900,
          budget_tokens: 4500,
          over_soft: false,
        },
      ],
    },
    ...overrides,
  };
}

async function mount(data: ProjectUsage = payload(), onOpenSession = vi.fn()) {
  apiMock.mockResolvedValue(data);
  render(
    <ProjectUsagePage
      projectId="demo"
      projectName="Demo"
      refreshKey={0}
      onOpenSession={onOpenSession}
    />,
  );
  await waitFor(() => expect(screen.getByTestId('project-usage-page')).toBeInTheDocument());
  return onOpenSession;
}

describe('ProjectUsagePage', () => {
  it('shows token KPIs and the daily chart', async () => {
    await mount();

    expect(screen.getByTestId('usage-kpi-today').textContent).toContain('1.2K tok');
    expect(screen.getByTestId('usage-kpi-cache').textContent).toContain('20%');
    expect(screen.getByTestId('usage-kpi-cost').textContent).toContain('$1.23');
    expect(screen.getByTestId('usage-chart')).toBeInTheDocument();
    expect(screen.getByTestId('usage-bar-2026-12-10')).toBeInTheDocument();
  });

  it('switches the chart range between 30 and 7 days', async () => {
    const days = Array.from({ length: 30 }, (_, index) => ({
      day: `2026-12-${String(index + 1).padStart(2, '0')}`,
      ...rollup(),
    }));
    await mount(payload({ days }));

    const bars = () =>
      screen.queryAllByTestId(/^usage-bar-/);
    expect(bars()).toHaveLength(30);
    await userEvent.click(screen.getByTestId('usage-range-7'));
    expect(bars()).toHaveLength(7);
  });

  it('lists models and sessions, and opens a session', async () => {
    const onOpen = await mount();

    expect(screen.getByTestId('usage-models').textContent).toContain('deepseek-chat');
    expect(screen.getByTestId('usage-sessions').textContent).toContain('整理 README');
    await userEvent.click(screen.getByRole('button', { name: 'Open' }));
    expect(onOpen).toHaveBeenCalledWith('session-1');
  });

  it('shows tokens without pricing but hides costs', async () => {
    await mount(
      payload({
        pricing_available: false,
        today: {
          ...rollup(),
          costs: [],
          uncosted_tokens: 1234,
        },
        last_30_days: {
          ...rollup(),
          costs: [],
          uncosted_tokens: 1234,
        },
      }),
    );

    expect(screen.getByTestId('usage-kpi-today').textContent).toContain('1.2K tok');
    expect(screen.getByTestId('usage-kpi-cost').textContent).toContain('—');
    expect(screen.getAllByText(/No pricing table/).length).toBeGreaterThan(0);
  });

  it('shows the empty state before any call is recorded', async () => {
    await mount(
      payload({
        today: { ...rollup(), total: 0 },
        last_7_days: { ...rollup(), total: 0 },
        last_30_days: { ...rollup(), total: 0 },
        total: { ...rollup(), total: 0 },
        days: [],
        by_model: [],
        sessions: [],
      }),
    );

    expect(screen.getByText(/No recorded usage yet/)).toBeInTheDocument();
  });
});
