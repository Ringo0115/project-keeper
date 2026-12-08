// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// Turn chrome for the trajectory ledger: a sticky "第 N 轮" bar with the
// turn's steps/wall-clock/aggregate model and tool time, then its rows.
// "loose" sections are rows the file recorded outside any turn (the system
// prompt, the initial context, a manual compaction, a stop note) and get a
// plain header instead of a number.
//
// Folds mirror dsh: the header collapses the whole turn; 调用 folds each
// contiguous run of tool rows into one summary row, which expands in place.
// Row packing lives in trajectoryRows.ts so the view can size the list
// without rendering it.

import type { ReactNode } from 'react';
import { ChevronRight } from 'lucide-react';
import type { TrajectoryRow, TrajectorySection, TrajectoryToolRow } from '../../types';
import { useT } from '../../i18n/useT';
import { formatDuration } from '../../lib/statsFormat';
import { buildLedgerRows } from './trajectoryRows';
import TrajectoryRowView from './TrajectoryRowView';

interface ToolGroupRowProps {
  rows: TrajectoryToolRow[];
  index: number | null;
  onExpand: () => void;
}

function ToolGroupRow({ rows, index, onExpand }: ToolGroupRowProps) {
  const t = useT();
  const total = rows.reduce((sum, row) => sum + (row.duration_ms ?? 0), 0);
  const names = [...new Set(rows.map((row) => row.name).filter(Boolean))].join(', ');
  return (
    <button
      type="button"
      onClick={onExpand}
      data-testid="trajectory-tool-group"
      className="grid h-[38px] w-full grid-cols-[26px_14px_54px_minmax(0,1fr)_56px_104px] items-center gap-2 border-b border-border/60 px-4 text-left transition-colors hover:bg-card-hover/60 focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent/50"
    >
      <span className="text-right text-micro tabular-nums text-muted">
        {index === null ? '' : `#${index}`}
      </span>
      <ChevronRight aria-hidden className="h-3 w-3 text-muted" />
      <span className="text-micro font-medium text-[color:var(--color-warning)]">
        {t('trajectory.kind.tool')}
      </span>
      <span className="min-w-0 truncate text-caption text-primary">
        {t('trajectory.toolGroup', { count: rows.length })}
        {names && <span className="ml-2 text-secondary">{names}</span>}
      </span>
      <span className="text-right text-micro tabular-nums text-secondary">
        {total > 0 ? formatDuration(total) : ''}
      </span>
      <span />
    </button>
  );
}

interface TrajectoryTurnProps {
  section: TrajectorySection;
  folded: boolean;
  onToggleFold: () => void;
  foldCalls: boolean;
  expandedGroups: Set<string>;
  onExpandGroup: (key: string) => void;
  selectedId: string | null;
  onSelect: (row: TrajectoryRow) => void;
  elapsedById: Map<string, number | null>;
  indexById: Map<string, number>;
}

export default function TrajectoryTurn({
  section,
  folded,
  onToggleFold,
  foldCalls,
  expandedGroups,
  onExpandGroup,
  selectedId,
  onSelect,
  elapsedById,
  indexById,
}: TrajectoryTurnProps) {
  const t = useT();
  const isTurn = section.kind === 'turn';
  const wall = section.wall_ms ?? null;
  const model = section.model_ms ?? 0;
  const tool = section.tool_ms ?? 0;
  const toolCounts = new Map<string, number>();
  for (const row of section.rows) {
    if (row.kind === 'tool' && row.name) {
      toolCounts.set(row.name, (toolCounts.get(row.name) ?? 0) + 1);
    }
  }
  const histogram = [...toolCounts]
    .map(([name, count]) => `${name}×${count}`)
    .join(' ');

  // An assistant turn with no text whose step made tool calls reads as
  // "tool call only", like dsh's ledger.
  const toolSteps = new Set(
    section.rows
      .filter((row) => row.kind === 'tool')
      .map((row) => row.step),
  );
  const toolCallOnlyIds = new Set(
    section.rows
      .filter((row) => row.kind === 'assistant'
        && row.text.trim() === ''
        && row.reasoning.trim() === ''
        && row.step !== null
        && toolSteps.has(row.step))
      .map((row) => row.id),
  );

  const renderRows = (): ReactNode[] => {
    if (folded) return [];
    return buildLedgerRows(section, foldCalls, expandedGroups).map((item) => {
      if (item.kind === 'step') {
        return (
          <div
            key={item.key}
            data-testid={`trajectory-step-${item.step}`}
            data-step={item.step}
            className="flex h-[26px] items-center gap-2 px-4"
          >
            <span aria-hidden className="h-px flex-1 bg-border/70" />
            <span className="shrink-0 text-micro tabular-nums text-muted">
              {t('trajectory.stepLabel', { n: item.step })}
            </span>
            <span aria-hidden className="h-px flex-1 bg-border/70" />
          </div>
        );
      }
      if (item.kind === 'group') {
        return (
          <ToolGroupRow
            key={item.key}
            rows={item.rows}
            index={indexById.get(item.key) ?? null}
            onExpand={() => onExpandGroup(item.key)}
          />
        );
      }
      return (
        <TrajectoryRowView
          key={item.key}
          row={item.row}
          index={indexById.get(item.key) ?? null}
          elapsedMs={elapsedById.get(item.key) ?? null}
          selected={selectedId === item.key}
          toolCallOnly={toolCallOnlyIds.has(item.key)}
          onSelect={onSelect}
        />
      );
    });
  };

  return (
    <section data-testid={isTurn ? `trajectory-turn-${section.turn}` : 'trajectory-loose'}>
      {isTurn && (
        <button
          type="button"
          onClick={onToggleFold}
          aria-expanded={!folded}
          data-testid={`trajectory-turn-toggle-${section.turn}`}
          className="sticky top-0 z-10 flex h-8 w-full items-center gap-2 border-b border-border/60 bg-nav/85 px-4 text-left backdrop-blur transition-colors hover:bg-nav supports-[backdrop-filter]:bg-nav/70 focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent/50"
        >
          <ChevronRight
            aria-hidden
            className={`h-3 w-3 shrink-0 text-secondary transition-transform ${folded ? '' : 'rotate-90'}`}
          />
          <span className="shrink-0 text-micro font-semibold text-primary">
            {t('trajectory.turn', { n: section.turn ?? 0 })}
          </span>
          <span className="min-w-0 truncate text-micro text-secondary">
            {t('trajectory.summary', {
              steps: section.step_count ?? 0,
              wall: wall === null ? '—' : formatDuration(wall),
            })}
            {' · '}
            {t('trajectory.lane.model')} {formatDuration(model)}
            {' · '}
            {t('trajectory.lane.tool')} {formatDuration(tool)}
            {histogram && ` · ${histogram}`}
          </span>
          {section.open && (
            <span className="ml-auto inline-flex shrink-0 items-center gap-1 text-micro text-accent">
              <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-accent" aria-hidden />
              {t('trajectory.running')}
            </span>
          )}
        </button>
      )}
      {!folded && <div>{renderRows()}</div>}
      {folded && (
        <div
          data-testid="trajectory-collapsed-summary"
          className="flex h-[38px] items-center gap-2 border-b border-border/60 px-4 text-caption text-secondary"
        >
          <span className="w-[26px] shrink-0" aria-hidden />
          <span className="w-3 shrink-0" aria-hidden />
          <span className="min-w-0 truncate">
            {t('trajectory.collapsedTurn', {
              steps: section.step_count ?? 0,
              tools: section.rows.filter((row) => row.kind === 'tool').length,
            })}
          </span>
        </div>
      )}
    </section>
  );
}
