// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// Per-session status-bar projection. The host is the only place that folds
// steps/usage/context; this hook reads the finished value over HTTP and
// applies live `chat.stats` pushes. It never derives numbers from the
// rendered transcript, so paging or compaction cannot make it drift.

import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../config';
import type { SessionStats, WebSocketEvent } from '../types';
import { isSessionStats } from '../lib/sessionStats';
import { useWebSocket } from './useWebSocket';

export function useSessionStats(
  projectId: string | null,
  sessionId: string | undefined,
): SessionStats | null {
  const [stats, setStats] = useState<SessionStats | null>(null);
  const ws = useWebSocket();

  // Clear synchronously when the session changes so the previous session's
  // reading never paints against the new one.
  const queryKey = `${projectId ?? ''}|${sessionId ?? ''}`;
  const [lastQueryKey, setLastQueryKey] = useState(queryKey);
  if (lastQueryKey !== queryKey) {
    setLastQueryKey(queryKey);
    setStats(null);
  }

  const refresh = useCallback(async () => {
    if (!projectId || !sessionId) {
      setStats(null);
      return;
    }
    try {
      const data = await api<unknown>(
        `/api/v2/agents/${encodeURIComponent(projectId)}/sessions/${encodeURIComponent(sessionId)}/stats`,
      );
      setStats(isSessionStats(data) ? data : null);
    } catch {
      // Ambient chrome: keep the last reading rather than throwing an error
      // state into the composer.
    }
  }, [projectId, sessionId]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (!projectId) return;
    const handler = (event: WebSocketEvent) => {
      if (event.type !== 'chat.stats') return;
      if (event.project_id !== projectId) return;
      if (sessionId && event.session_id && event.session_id !== sessionId) return;
      if (!isSessionStats(event.stats)) return;
      // Higher revision wins; a replayed or stale frame cannot regress a value.
      setStats((previous) => (
        previous !== null && event.stats.revision <= previous.revision
          ? previous
          : event.stats
      ));
    };
    ws.on('chat.stats', handler);
    return () => {
      ws.off('chat.stats', handler);
    };
  }, [projectId, sessionId, ws]);

  // Reconnect → re-read: pushes that landed while the socket was down never
  // reached us, and the host value is the truth.
  const prevConnRef = useRef(ws.connectionState);
  useEffect(() => {
    const previous = prevConnRef.current;
    prevConnRef.current = ws.connectionState;
    if (ws.connectionState === 'connected' && previous !== 'connected') {
      void refresh();
    }
  }, [ws.connectionState, refresh]);

  return stats;
}
