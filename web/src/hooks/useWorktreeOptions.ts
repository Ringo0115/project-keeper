// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

/**
 * Session worktree: the composer's working-folder choices for a session
 * that has not started (`GET /projects/{pid}/worktrees`). Fetched each time
 * the composer of an unstarted session appears, since the user can add a
 * worktree by hand at any time. `null` until the answer, and for any failure
 * (404 from an older daemon, no git): the control stays hidden.
 */
import { useEffect, useState } from 'react';
import { api } from '../config';
import type { WorktreeOptions } from '../types';

export function useWorktreeOptions(
  projectId: string,
  enabled: boolean,
): WorktreeOptions | null {
  const [state, setState] = useState<{
    projectId: string;
    options: WorktreeOptions;
  } | null>(null);
  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    api<WorktreeOptions>(
      `/api/v2/projects/${encodeURIComponent(projectId)}/worktrees`,
    ).then(
      (options) => {
        if (alive && options && typeof options === 'object') {
          setState({ projectId, options });
        }
      },
      () => {},
    );
    return () => {
      alive = false;
    };
  }, [projectId, enabled]);
  return state && state.projectId === projectId ? state.options : null;
}
