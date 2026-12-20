// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// Live Agent permission mode. The durable value lives in
// `PUT /api/v2/settings` (`permission_mode`), defaulting to workspace-write.
// A module-level store lets the settings page and the composer selector
// observe the same value without a provider tree, exactly like
// usePerformanceUsage.

import { useEffect, useState } from 'react';
import { api } from '../config';

export type PermissionMode = 'read-only' | 'workspace-write' | 'full-access';

export const DEFAULT_PERMISSION_MODE: PermissionMode = 'workspace-write';

let current: PermissionMode = DEFAULT_PERMISSION_MODE;
let fetched = false;
let userOverride = false;
const listeners = new Set<(mode: PermissionMode) => void>();

export function isPermissionMode(value: unknown): value is PermissionMode {
  return value === 'read-only' || value === 'workspace-write' || value === 'full-access';
}

/** Test hook: restore the module store to its cold-start state. */
export function __resetPermissionModeForTests(): void {
  current = DEFAULT_PERMISSION_MODE;
  fetched = false;
  userOverride = false;
  listeners.clear();
}

function publish(mode: PermissionMode): void {
  current = mode;
  for (const listener of listeners) listener(mode);
}

/** Publish a choice immediately; the caller queues the Host write. */
export function setPermissionMode(mode: PermissionMode): void {
  userOverride = true;
  if (mode !== current) publish(mode);
}

export function usePermissionMode(): PermissionMode {
  const [mode, setMode] = useState(current);

  useEffect(() => {
    const listener = (next: PermissionMode) => setMode(next);
    listeners.add(listener);
    setMode(current);

    if (!fetched) {
      fetched = true;
      api<{ permission_mode?: string }>('/api/v2/settings')
        .then((data) => {
          if (userOverride) return;
          if (isPermissionMode(data.permission_mode)) publish(data.permission_mode);
        })
        .catch(() => {
          // Ambient preference: an offline read keeps the default.
        });
    }

    return () => {
      listeners.delete(listener);
    };
  }, []);

  return mode;
}
