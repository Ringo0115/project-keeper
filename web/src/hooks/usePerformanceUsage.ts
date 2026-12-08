// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// Live performance/usage detail preference. The durable value lives in
// `PUT /api/v2/settings` (`performance_usage`), defaulting to `detailed` like
// the reference; a module-level store lets the settings row and the composer
// status bar observe the same value without a provider tree.

import { useEffect, useState } from 'react';
import { api } from '../config';

export type PerformanceUsageMode = 'compact' | 'detailed';

export const DEFAULT_PERFORMANCE_USAGE: PerformanceUsageMode = 'detailed';

let current: PerformanceUsageMode = DEFAULT_PERFORMANCE_USAGE;
let fetched = false;
let userOverride = false;
const listeners = new Set<(mode: PerformanceUsageMode) => void>();

function publish(mode: PerformanceUsageMode): void {
  current = mode;
  for (const listener of listeners) listener(mode);
}

/** Publish a choice immediately; the settings row queues the Host write. */
export function setPerformanceUsage(mode: PerformanceUsageMode): void {
  userOverride = true;
  if (mode !== current) publish(mode);
}

export function usePerformanceUsage(): PerformanceUsageMode {
  const [mode, setMode] = useState(current);

  useEffect(() => {
    const listener = (next: PerformanceUsageMode) => setMode(next);
    listeners.add(listener);
    setMode(current);

    if (!fetched) {
      fetched = true;
      api<{ performance_usage?: string }>('/api/v2/settings')
        .then((data) => {
          if (userOverride) return;
          if (data.performance_usage === 'compact' || data.performance_usage === 'detailed') {
            publish(data.performance_usage);
          }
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
