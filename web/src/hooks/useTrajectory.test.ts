// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { TrajectoryPayload, WebSocketEvent } from '../types';

const apiMock = vi.fn();
vi.mock('../config', () => ({
  api: (...args: unknown[]) => apiMock(...args),
}));

const wsState = vi.hoisted(() => {
  const handlers = new Map<string, Set<(event: unknown) => void>>();
  return {
    handlers,
    ws: {
      connectionState: 'connected' as const,
      subscribe: () => undefined,
      on: (type: string, handler: (event: unknown) => void) => {
        const set = handlers.get(type) ?? new Set();
        set.add(handler);
        handlers.set(type, set);
      },
      off: (type: string, handler: (event: unknown) => void) => {
        handlers.get(type)?.delete(handler);
      },
    },
  };
});

vi.mock('./useWebSocket', () => ({
  useWebSocket: () => wsState.ws,
}));

import { useTrajectory } from './useTrajectory';

function emit(event: WebSocketEvent) {
  for (const handler of wsState.handlers.get(event.type) ?? []) handler(event);
}

function makePayload(): TrajectoryPayload {
  return {
    session_id: 's1',
    revision: 1,
    open_turn: true,
    now: 20,
    total_sections: 1,
    has_more: false,
    domain: { start: 10, end: 20 },
    sections: [
      {
        kind: 'turn',
        turn: 1,
        started_at: 10,
        ended_at: null,
        open: true,
        rows: [
          {
            kind: 'user',
            id: 'u1',
            at: 10,
            text: 'hello',
            truncated: false,
            steering: false,
            attachments: [],
          },
        ],
      },
    ],
  };
}

describe('useTrajectory partial stream', () => {
  it('accumulates deltas and clears them at a step boundary', async () => {
    apiMock.mockResolvedValue(makePayload());
    const { result } = renderHook(() => useTrajectory('p1', 's1'));

    await waitFor(() => expect(result.current.payload).not.toBeNull());

    act(() => {
      emit({
        type: 'chat.stream_delta',
        project_id: 'p1',
        session_id: 's1',
        text: 'Hel',
        source: 'assistant',
        is_final: false,
      });
      emit({
        type: 'chat.stream_delta',
        project_id: 'p1',
        session_id: 's1',
        text: 'lo',
        reasoning_content: '想',
        source: 'assistant',
        is_final: false,
      });
    });

    expect(result.current.partial).toMatchObject({ text: 'Hello', reasoning: '想' });
    expect(result.current.partial?.firstDeltaAt).toBeGreaterThan(0);

    act(() => {
      emit({
        type: 'chat.stats',
        project_id: 'p1',
        session_id: 's1',
        revision: 2,
        stats: {} as never,
      });
    });

    expect(result.current.partial).toBeNull();
  });

  it('ignores worker deltas and other sessions', async () => {
    apiMock.mockResolvedValue(makePayload());
    const { result } = renderHook(() => useTrajectory('p1', 's1'));
    await waitFor(() => expect(result.current.payload).not.toBeNull());

    act(() => {
      emit({
        type: 'chat.stream_delta',
        project_id: 'p1',
        session_id: 's1',
        text: 'worker text',
        source: 'worker',
        is_final: false,
        worker: true,
      });
      emit({
        type: 'chat.stream_delta',
        project_id: 'p1',
        session_id: 'other',
        text: 'other session',
        source: 'assistant',
        is_final: false,
      });
    });

    expect(result.current.partial).toBeNull();
  });
});
