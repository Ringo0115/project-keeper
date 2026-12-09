// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

/**
 * Session worktree: which session's files the panel shows.
 *
 * A session that works in a git worktree sees that worktree's files, so the
 * files panel, previews and file links of that session carry its id to the
 * daemon (`?session_id=`). Every other session carries nothing and reads the
 * project folder exactly as before. The value is the session id ONLY for a
 * worktree session; `undefined` everywhere else.
 */
import { createContext, useContext } from 'react';
import type { SessionListEntry } from '../types';

export const FilesSessionContext = createContext<string | undefined>(undefined);

/** The worktree session whose files this subtree shows, if any. */
export function useFilesSession(): string | undefined {
  return useContext(FilesSessionContext);
}

/** `sessionId` when its list entry works in a worktree, else undefined. */
export function worktreeSessionId(
  sessions: readonly SessionListEntry[] | undefined,
  sessionId: string | undefined,
): string | undefined {
  if (!sessionId || !sessions) return undefined;
  const row = sessions.find(
    (s) => s.session_id === sessionId || s.session_uuid === sessionId,
  );
  return row?.worktree?.path ? sessionId : undefined;
}
