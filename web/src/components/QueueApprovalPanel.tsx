// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

// Queue approvals used to be broadcast with `session_id: null`, which the
// chat pane filters out, and the Tasks page had no card at all. This panel is
// the queue's surface: it listens for the session-less approval events and
// reuses the same ApprovalCard + /approve /deny routes the chat does.

import { useEffect, useState } from 'react';
import { api } from '../config';
import { useWebSocket } from '../hooks/useWebSocket';
import type {
  ApprovalRequestEvent,
  ApprovalResolvedEvent,
  WebSocketEvent,
} from '../types';
import ApprovalCard from './ApprovalCard';

interface PendingApproval {
  what: string;
  tool_name: string;
  tool_call_id: string;
  tool_args: Record<string, unknown>;
  detail?: string;
  recent_activity: Array<{ role: string; content: string | null }>;
  reasoning?: string;
  kind?: string;
  command?: string;
  executable?: string;
  reason?: string;
}

function fromRequest(e: ApprovalRequestEvent): PendingApproval {
  return {
    what: e.what,
    tool_name: e.tool_name,
    tool_call_id: e.tool_call_id,
    tool_args: e.tool_args ?? {},
    detail: e.detail,
    recent_activity: (e.recent_activity ?? []) as PendingApproval['recent_activity'],
    reasoning: e.reasoning,
    kind: e.kind,
    command: e.command,
    executable: e.executable,
    reason: e.reason,
  };
}

export default function QueueApprovalPanel({ projectId }: { projectId: string }) {
  const ws = useWebSocket();
  const [approvals, setApprovals] = useState<Map<string, PendingApproval>>(
    () => new Map(),
  );

  useEffect(() => {
    const onRequest = (event: WebSocketEvent) => {
      if (event.type !== 'approval.request') return;
      const e = event as ApprovalRequestEvent;
      if (e.project_id !== projectId) return;
      // Queue approvals carry no session; chat approvals do.
      if (e.session_id) return;
      setApprovals((prev) => {
        const next = new Map(prev);
        next.set(e.tool_call_id, fromRequest(e));
        return next;
      });
    };
    const onResolved = (event: WebSocketEvent) => {
      if (event.type !== 'approval.resolved') return;
      const e = event as ApprovalResolvedEvent;
      if (e.project_id !== projectId) return;
      setApprovals((prev) => {
        if (!prev.has(e.tool_call_id)) return prev;
        const next = new Map(prev);
        next.delete(e.tool_call_id);
        return next;
      });
    };
    ws.on('approval.request', onRequest);
    ws.on('approval.resolved', onResolved);
    return () => {
      ws.off('approval.request', onRequest);
      ws.off('approval.resolved', onResolved);
    };
  }, [projectId, ws]);

  // A different project's queue is a different approval set.
  useEffect(() => {
    setApprovals(new Map());
  }, [projectId]);

  // Recover the one live approval after a tab switch or remount. The runner
  // holds at most one (the queue executes a single item at a time).
  useEffect(() => {
    let cancelled = false;
    api<({ pending: boolean } & Partial<ApprovalRequestEvent>)>(
      `/api/v2/agents/${projectId}/pending-approval`,
    )
      .then((data) => {
        if (cancelled || !data.pending || !data.tool_call_id) return;
        setApprovals((prev) => {
          const next = new Map(prev);
          next.set(data.tool_call_id!, {
            what: data.what ?? '',
            tool_name: data.tool_name ?? '',
            tool_call_id: data.tool_call_id!,
            tool_args: data.tool_args ?? {},
            detail: data.detail,
            recent_activity: (data.recent_activity ?? []) as PendingApproval['recent_activity'],
            reasoning: data.reasoning,
            kind: data.kind,
            command: data.command,
            executable: data.executable,
            reason: data.reason,
          });
          return next;
        });
      })
      .catch(() => {
        /* no live runner / no pending: nothing to recover */
      });
    return () => {
      cancelled = true;
    };
  }, [projectId]);

  if (approvals.size === 0) return null;

  return (
    <div className="space-y-2" data-testid="queue-approval-panel">
      {Array.from(approvals.values()).map((approval) => (
        <ApprovalCard
          key={approval.tool_call_id}
          approval={approval}
          projectId={projectId}
          onResolve={(toolCallId) => {
            setApprovals((prev) => {
              if (!prev.has(toolCallId)) return prev;
              const next = new Map(prev);
              next.delete(toolCallId);
              return next;
            });
          }}
        />
      ))}
    </div>
  );
}
