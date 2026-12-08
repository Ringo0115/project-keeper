// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { LocaleProvider } from '../../i18n/LocaleContext';
import type { TrajectoryPayload } from '../../types';
import TrajectoryView from './TrajectoryView';

const apiMock = vi.fn();
vi.mock('../../config', () => ({
  api: (...args: unknown[]) => apiMock(...args),
}));

const noop = vi.fn();
vi.mock('../../hooks/useWebSocket', () => ({
  useWebSocket: () => ({
    connectionState: 'connected',
    subscribe: noop,
    on: noop,
    off: noop,
  }),
}));

function makePayload(): TrajectoryPayload {
  return {
    session_id: 's1',
    revision: 6,
    open_turn: false,
    now: 20,
    total_sections: 2,
    has_more: false,
    domain: { start: 10, end: 16 },
    sections: [
      {
        kind: 'loose',
        started_at: 9,
        ended_at: 9.5,
        rows: [
          {
            kind: 'system',
            id: 's1',
            at: 9,
            text: 'You are keeper.',
            truncated: false,
            tools: ['read_file', 'list_dir'],
            diff: null,
          },
          {
            kind: 'context',
            id: 'c1',
            at: 9.5,
            text: '[keeper-context]\nproject: p1',
            truncated: false,
            update: false,
          },
        ],
      },
      {
        kind: 'turn',
        turn: 1,
        started_at: 10,
        ended_at: 16,
        open: false,
        model_ms: 2100,
        tool_ms: 1000,
        input_ms: 900,
        wall_ms: 6000,
        step_count: 2,
        rows: [
          {
            kind: 'user',
            id: 'u1',
            at: 10,
            text: '看看文件',
            truncated: false,
            steering: false,
            attachments: [],
          },
          {
            kind: 'assistant',
            id: 'a1',
            at: 11,
            step: 1,
            text: '我来看看',
            truncated: false,
            reasoning: '',
            tokens: {
              input: 1000,
              output: 50,
              cache_read: 900,
              cache_write: 0,
              uncached: 100,
            },
            duration_ms: 2100,
            ttft_ms: 300,
            status: 'ok',
          },
          {
            kind: 'tool',
            id: 't1',
            at: 12,
            step: 1,
            call_id: 'call-1',
            name: 'read_file',
            args: { path: 'a.txt' },
            args_raw: '{"path": "a.txt"}',
            ok: true,
            result: 'hello',
            truncated: false,
            duration_ms: 1000,
            status: 'done',
          },
        ],
      },
    ],
  };
}

function renderView() {
  return render(
    <LocaleProvider>
      <TrajectoryView projectId="p1" sessionId="s1" agentStatus="idle" />
    </LocaleProvider>,
  );
}

describe('TrajectoryView', () => {
  it('renders the turn header, rows, timing and tokens', async () => {
    apiMock.mockResolvedValue(makePayload());
    renderView();

    expect(await screen.findByText('Turn 1')).toBeInTheDocument();
    expect(screen.getByText('看看文件')).toBeInTheDocument();
    expect(screen.getByText('read_file {"path": "a.txt"}')).toBeInTheDocument();
    expect(screen.getByText(/2 steps · 6s/)).toBeInTheDocument();
    expect(screen.getByText('1K / 50')).toBeInTheDocument();
    expect(screen.getByTestId('trajectory-overview')).toBeInTheDocument();
    // The prompt and initial context sit above the first turn.
    expect(screen.getByText('Initial system prompt')).toBeInTheDocument();
    expect(screen.getByText('Initial context')).toBeInTheDocument();
  });

  it('folds all turns to their headers', async () => {
    apiMock.mockResolvedValue(makePayload());
    renderView();

    await screen.findByText('Turn 1');
    fireEvent.click(screen.getByTestId('trajectory-toggle-turns'));

    expect(screen.queryByText('看看文件')).toBeNull();
    expect(screen.getByText('Turn 1')).toBeInTheDocument();
    expect(screen.getByTestId('trajectory-collapsed-summary')).toHaveTextContent('2 steps');
    expect(screen.getByTestId('trajectory-toggle-turns')).toHaveAttribute('aria-pressed', 'true');

    fireEvent.click(screen.getByTestId('trajectory-toggle-turns'));
    expect(screen.getByText('看看文件')).toBeInTheDocument();
    expect(screen.queryByTestId('trajectory-collapsed-summary')).toBeNull();
  });

  it('folds tool calls into a summary that expands in place', async () => {
    apiMock.mockResolvedValue(makePayload());
    renderView();

    await screen.findByText('read_file {"path": "a.txt"}');
    fireEvent.click(screen.getByTestId('trajectory-toggle-calls'));

    const group = screen.getByTestId('trajectory-tool-group');
    expect(group.textContent).toContain('1 tool calls');
    expect(screen.queryByText('read_file {"path": "a.txt"}')).toBeNull();

    fireEvent.click(group);
    expect(screen.getByText('read_file {"path": "a.txt"}')).toBeInTheDocument();
  });

  it('shows prompt and tool changes in the inspector', async () => {
    const payload = makePayload();
    const system = payload.sections[0].rows[0];
    if (system.kind === 'system') {
      system.tools = ['x', 'z'];
      system.diff = {
        added: ['C'],
        removed: ['B'],
        added_tools: ['z'],
        removed_tools: ['y'],
      };
    }
    apiMock.mockResolvedValue(payload);
    renderView();

    fireEvent.click(await screen.findByText('Initial system prompt'));

    expect(screen.getByText('Changes')).toBeInTheDocument();
    expect(screen.getByText('- B')).toBeInTheDocument();
    expect(screen.getByText('+ C')).toBeInTheDocument();
    expect(screen.getByText('- Removed tools: y')).toBeInTheDocument();
    expect(screen.getByText('+ Added tools: z')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('trajectory-inspector-tab-tools'));
    expect(screen.getByText('Tool catalog (2)')).toBeInTheDocument();
  });

  it('shows an image attachment thumbnail in the inspector', async () => {
    const payload = makePayload();
    const user = payload.sections[1].rows[0];
    if (user.kind === 'user') {
      user.attachments = [{ path: 'uploads/a.png', mime: 'image/png', size_label: '12.3 KB' }];
    }
    apiMock.mockImplementation((url: string) => {
      if (url.includes('/files/content')) {
        return Promise.resolve({
          path: 'uploads/a.png',
          content: 'aGVsbG8=',
          type: 'image',
          mime: 'image/png',
          size: 5,
        });
      }
      return Promise.resolve(payload);
    });
    renderView();

    fireEvent.click(await screen.findByText('看看文件'));

    expect(screen.getByTestId('trajectory-attachment')).toBeInTheDocument();
    expect(await screen.findByAltText('a.png')).toBeInTheDocument();
    expect(screen.getByText('image/png · 12.3 KB')).toBeInTheDocument();
  });

  it('filters rows by the search query', async () => {
    apiMock.mockResolvedValue(makePayload());
    renderView();

    await screen.findByText('看看文件');
    const search = screen.getByTestId('trajectory-search');
    fireEvent.change(search, { target: { value: 'hello' } });

    // Only the tool row contains "hello" (its result).
    expect(screen.queryByText('看看文件')).toBeNull();
    expect(screen.getByText('read_file {"path": "a.txt"}')).toBeInTheDocument();

    fireEvent.change(search, { target: { value: 'zzz' } });
    expect(screen.getByText('No matching records')).toBeInTheDocument();
  });

  it('opens a tool row in the inspector and switches to arguments and result', async () => {
    apiMock.mockResolvedValue(makePayload());
    renderView();

    const row = await screen.findByText('read_file {"path": "a.txt"}');
    fireEvent.click(row);

    expect(screen.getByTestId('trajectory-inspector')).toBeInTheDocument();
    expect(screen.getByTestId('trajectory-inspector-tab-summary')).toHaveAttribute('aria-selected', 'true');

    fireEvent.click(screen.getByTestId('trajectory-inspector-tab-args'));
    expect(screen.getByTestId('trajectory-json')).toHaveTextContent('path');

    fireEvent.click(screen.getByTestId('trajectory-inspector-tab-result'));
    expect(screen.getByText('hello')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('trajectory-inspector-close'));
    expect(screen.queryByTestId('trajectory-inspector')).toBeNull();
  });

  it('shows assistant tokens in summary and thinking in preview', async () => {
    const payload = makePayload();
    const assistant = payload.sections[1].rows[1];
    if (assistant.kind === 'assistant') assistant.reasoning = '先读文件。';
    apiMock.mockResolvedValue(payload);
    renderView();

    fireEvent.click(await screen.findByText('我来看看'));

    expect(screen.getByTestId('trajectory-inspector')).toBeInTheDocument();
    expect(screen.getByText('Token usage')).toBeInTheDocument();
    expect(screen.getByText('1K')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('trajectory-inspector-tab-preview'));
    expect(screen.getByText('Thinking')).toBeInTheDocument();
    expect(screen.getByText('先读文件。')).toBeInTheDocument();
  });

  it('separates steps inside a turn', async () => {
    apiMock.mockResolvedValue(makePayload());
    renderView();

    expect(await screen.findByTestId('trajectory-step-1')).toBeInTheDocument();
    expect(screen.getByText('Step 1')).toBeInTheDocument();
  });

  it('opens an attachment in the lightbox', async () => {
    const payload = makePayload();
    const user = payload.sections[1].rows[0];
    if (user.kind === 'user') {
      user.attachments = [{ path: 'uploads/a.png', mime: 'image/png', size_label: '12.3 KB' }];
    }
    apiMock.mockImplementation((url: string) => {
      if (url.includes('/files/content')) {
        return Promise.resolve({
          path: 'uploads/a.png',
          content: 'aGVsbG8=',
          type: 'image',
          mime: 'image/png',
          size: 5,
        });
      }
      return Promise.resolve(payload);
    });
    renderView();

    fireEvent.click(await screen.findByText('看看文件'));
    fireEvent.click(await screen.findByAltText('a.png'));

    expect(screen.getByTestId('trajectory-lightbox')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('trajectory-lightbox'));
    expect(screen.queryByTestId('trajectory-lightbox')).toBeNull();
  });

  it('loads an older page from the tail control', async () => {
    const payload = makePayload();
    payload.has_more = true;
    payload.total_sections = 120;
    apiMock.mockResolvedValue(payload);
    renderView();

    const button = await screen.findByTestId('trajectory-load-earlier');
    expect(button.textContent).toContain('2/120');

    apiMock.mockClear();
    fireEvent.click(button);

    await vi.waitFor(() => {
      expect(apiMock).toHaveBeenCalledWith(expect.stringContaining('limit=100'));
    });
  });

  it('selects a time range on the overview and filters the ledger', async () => {
    apiMock.mockResolvedValue(makePayload());
    renderView();

    await screen.findByText('看看文件');
    const timeline = screen.getByTestId('trajectory-timeline');
    const rectSpy = vi.spyOn(timeline, 'getBoundingClientRect').mockReturnValue({
      left: 0,
      top: 0,
      width: 1000,
      height: 40,
      right: 1000,
      bottom: 40,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);

    // A range at the end of the turn contains no records.
    fireEvent.pointerDown(timeline, { clientX: 900, button: 0, pointerId: 1 });
    fireEvent.pointerMove(timeline, { clientX: 990, pointerId: 1 });
    fireEvent.pointerUp(timeline, { clientX: 990, pointerId: 1 });

    expect(screen.getByText('No matching records')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('trajectory-clear-selection'));
    expect(screen.getByText('看看文件')).toBeInTheDocument();

    rectSpy.mockRestore();
  });

  it('numbers records globally like dsh', async () => {
    apiMock.mockResolvedValue(makePayload());
    renderView();

    expect(await screen.findByText('#1')).toBeInTheDocument();
    expect(screen.getByText('#5')).toBeInTheDocument();
  });

  it('marks turns matched by the search on the timeline', async () => {
    apiMock.mockResolvedValue(makePayload());
    renderView();

    await screen.findByText('看看文件');
    fireEvent.change(screen.getByTestId('trajectory-search'), { target: { value: 'hello' } });

    expect(document.querySelector('[data-search-match="true"]')).not.toBeNull();
  });

  it('shows a hover line over the timeline', async () => {
    apiMock.mockResolvedValue(makePayload());
    renderView();

    await screen.findByText('看看文件');
    fireEvent.pointerMove(screen.getByTestId('trajectory-timeline'), {
      clientX: 400,
      pointerId: 1,
    });

    expect(screen.getByTestId('trajectory-hover-line')).toBeInTheDocument();
  });

  it('shows the empty state for a session with nothing recorded', async () => {
    apiMock.mockResolvedValue({
      session_id: 's1',
      revision: 0,
      open_turn: false,
      now: 1,
      total_sections: 0,
      has_more: false,
      domain: { start: null, end: null },
      sections: [],
    });
    renderView();

    expect(await screen.findByText('Nothing to show yet')).toBeInTheDocument();
  });
});
