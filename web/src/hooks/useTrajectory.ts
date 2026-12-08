// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// Trajectory tab data: the host projects the session JSONL into turn
// sections; this hook reads it over HTTP and refreshes it while the session
// runs. Live updates ride the existing `chat.stats` push (one per step) and
// are debounced, because the projection re-reads the whole session file.

import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../config';
import type { TrajectoryPayload, WebSocketEvent } from '../types';
import { useWebSocket } from './useWebSocket';

const REFRESH_DEBOUNCE_MS = 350;

export interface TrajectoryPartial {
  text: string;
  reasoning: string;
  /** Client clock (seconds) when this stream's first delta arrived. */
  firstDeltaAt: number;
}

export interface TrajectoryState {
  payload: TrajectoryPayload | null;
  loading: boolean;
  error: string | null;
  /** In-flight assistant text accumulated from chat.stream_delta. */
  partial: TrajectoryPartial | null;
}

export function useTrajectory(
  projectId: string | null,
  sessionId: string | undefined,
  limit = 0,
): TrajectoryState {
  const [payload, setPayload] = useState<TrajectoryPayload | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [partial, setPartial] = useState<TrajectoryPartial | null>(null);
  const ws = useWebSocket();

  // Clear synchronously when the session changes so the previous session's
  // ledger never paints against the new one.
  const queryKey = `${projectId ?? ''}|${sessionId ?? ''}`;
  const [lastQueryKey, setLastQueryKey] = useState(queryKey);
  if (lastQueryKey !== queryKey) {
    setLastQueryKey(queryKey);
    setPayload(null);
    setError(null);
    setPartial(null);
  }

  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const generationRef = useRef(0);

  const refresh = useCallback(async () => {
    if (!projectId || !sessionId) {
      setPayload(null);
      setLoading(false);
      return;
    }
    const generation = ++generationRef.current;
    setLoading(true);
    try {
      const query = limit > 0 ? `?limit=${limit}` : '';
      const data = await api<TrajectoryPayload>(
        `/api/v2/agents/${encodeURIComponent(projectId)}/sessions/${encodeURIComponent(sessionId)}/trajectory${query}`,
      );
      if (generation !== generationRef.current) return;
      setPayload(data);
      setError(null);
    } catch (exc) {
      if (generation !== generationRef.current) return;
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      if (generation === generationRef.current) setLoading(false);
    }
  }, [projectId, sessionId, limit]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) clearTimeout(timerRef.current);
      generationRef.current += 1;
    };
  }, []);

  useEffect(() => {
    if (!projectId) return;
    const schedule = () => {
      if (timerRef.current !== null) clearTimeout(timerRef.current);
      timerRef.current = setTimeout(() => {
        timerRef.current = null;
        void refresh();
      }, REFRESH_DEBOUNCE_MS);
    };
    const handler = (event: WebSocketEvent) => {
      if (event.type === 'chat.stats') {
        if (event.project_id !== projectId) return;
        if (sessionId && event.session_id && event.session_id !== sessionId) return;
        // The step boundary that produces a stats push also flushes whatever
        // was streaming into a real message row, so the partial is stale.
        setPartial(null);
        schedule();
        return;
      }
      if (event.type === 'agent.status') {
        if (event.project_id !== projectId) return;
        if (sessionId && event.session_id && event.session_id !== sessionId) return;
        // Turn end / cancel: the stat push that closes the turn can land
        // before the final message rows are flushed. Re-read once idle.
        if (event.status === 'idle' || event.status === 'error') {
          setPartial(null);
          schedule();
        }
      }
    };
    const onDelta = (event: WebSocketEvent) => {
      if (event.type !== 'chat.stream_delta') return;
      if (event.project_id !== projectId) return;
      if (sessionId && event.session_id && event.session_id !== sessionId) return;
      // Worker reasoning is not part of the manager's ledger.
      if (event.worker) return;
      const text = event.text ?? '';
      const reasoning = event.reasoning_content ?? '';
      if (!text && !reasoning) return;
      setPartial((current) => ({
        text: (current?.text ?? '') + text,
        reasoning: (current?.reasoning ?? '') + reasoning,
        firstDeltaAt: current?.firstDeltaAt ?? Date.now() / 1000,
      }));
    };
    ws.on('chat.stats', handler);
    ws.on('agent.status', handler);
    ws.on('chat.stream_delta', onDelta);
    return () => {
      ws.off('chat.stats', handler);
      ws.off('agent.status', handler);
      ws.off('chat.stream_delta', onDelta);
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, [projectId, sessionId, ws, refresh]);

  // Reconnect → re-read: pushes that landed while the socket was down never
  // reached us.
  const prevConnRef = useRef(ws.connectionState);
  useEffect(() => {
    const previous = prevConnRef.current;
    prevConnRef.current = ws.connectionState;
    if (ws.connectionState === 'connected' && previous !== 'connected') {
      void refresh();
    }
  }, [ws.connectionState, refresh]);

  return { payload, loading, error, partial };
}
