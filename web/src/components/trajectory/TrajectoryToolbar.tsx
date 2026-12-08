// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// Trajectory toolbar: timeline scale, whole-ledger folds and the live search
// query. Its controls mirror dsh's 时长 / 轮次 / 调用, minus 子调用 — keeper's
// tools do not nest. Folding is visual only; the host projection is unchanged.

import { Search } from 'lucide-react';
import { useT } from '../../i18n/useT';

interface TrajectoryToolbarProps {
  actualDuration: boolean;
  onToggleDuration: () => void;
  allTurnsCollapsed: boolean;
  onToggleAllTurns: () => void;
  foldCalls: boolean;
  onToggleCalls: () => void;
  query: string;
  onQueryChange: (query: string) => void;
}

function ToolbarButton({
  pressed,
  label,
  title,
  onClick,
  testId,
}: {
  pressed: boolean;
  label: string;
  title: string;
  onClick: () => void;
  testId: string;
}) {
  return (
    <button
      type="button"
      aria-pressed={pressed}
      aria-label={title}
      title={title}
      onClick={onClick}
      data-testid={testId}
      className={`inline-flex h-6 items-center gap-1 rounded-md px-2 text-micro font-medium transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/50 ${
        pressed
          ? 'bg-accent/10 text-accent'
          : 'text-secondary hover:bg-card-hover hover:text-primary'
      }`}
    >
      <span aria-hidden className="text-[10px] leading-none">{pressed ? '⊟' : '⊞'}</span>
      {label}
    </button>
  );
}

export default function TrajectoryToolbar({
  actualDuration,
  onToggleDuration,
  allTurnsCollapsed,
  onToggleAllTurns,
  foldCalls,
  onToggleCalls,
  query,
  onQueryChange,
}: TrajectoryToolbarProps) {
  const t = useT();

  return (
    <div
      role="toolbar"
      aria-label={t('trajectory.toolbar')}
      data-testid="trajectory-toolbar"
      className="flex shrink-0 flex-wrap items-center gap-1 border-b border-border bg-card px-3 py-1.5"
    >
      <button
        type="button"
        aria-pressed={actualDuration}
        aria-label={t('trajectory.duration')}
        title={actualDuration ? t('trajectory.actualDuration') : t('trajectory.equalWidth')}
        onClick={onToggleDuration}
        data-testid="trajectory-toggle-duration"
        className={`inline-flex h-6 items-center gap-1 rounded-md px-2 text-micro font-medium transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/50 ${
          actualDuration
            ? 'bg-accent/10 text-accent'
            : 'text-secondary hover:bg-card-hover hover:text-primary'
        }`}
      >
        <span aria-hidden className="text-[10px] leading-none">◷</span>
        {t('trajectory.duration')}
      </button>
      <ToolbarButton
        pressed={allTurnsCollapsed}
        label={t('trajectory.turns')}
        title={allTurnsCollapsed ? t('trajectory.expandTurns') : t('trajectory.collapseTurns')}
        onClick={onToggleAllTurns}
        testId="trajectory-toggle-turns"
      />
      <ToolbarButton
        pressed={foldCalls}
        label={t('trajectory.calls')}
        title={foldCalls ? t('trajectory.expandCalls') : t('trajectory.collapseCalls')}
        onClick={onToggleCalls}
        testId="trajectory-toggle-calls"
      />
      <div className="relative ml-auto flex items-center">
        <Search
          aria-hidden
          className="pointer-events-none absolute left-2 h-3 w-3 text-muted"
        />
        <input
          type="search"
          value={query}
          onChange={(event) => onQueryChange(event.currentTarget.value)}
          aria-label={t('trajectory.search')}
          placeholder={t('trajectory.searchPlaceholder')}
          data-testid="trajectory-search"
          className="h-6 w-44 rounded-md border border-border bg-card pl-7 pr-2 text-micro text-primary placeholder:text-muted focus:border-accent focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/30"
        />
      </div>
    </div>
  );
}
