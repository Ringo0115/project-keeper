// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// The fixed timing overview above the ledger: three lanes (input / model /
// tool) projected left-to-right. Two scales mirror dsh's 时长 toggle:
//   - actual: the session's wall-clock domain (or the zoomed window), so idle
//     gaps are visible and dragging can select a time interval;
//   - equal: every turn gets the same width, useful when few turns span a
//     long session.
// Interaction (actual scale only): drag selects an interval, wheel zooms
// around the cursor, right-drag pans the zoomed window, and a plain
// right-click, double-click or Escape clears the selection. Each turn
// contributes consecutive segments; the host aggregates a turn's steps, so
// this is a readable summary rather than an exact Gantt.

import { useEffect, useRef, useState } from 'react';
import type { PointerEvent as ReactPointerEvent } from 'react';
import type { TrajectoryPayload, TrajectorySection } from '../../types';
import { useT } from '../../i18n/useT';
import { formatDuration } from '../../lib/statsFormat';

export interface TimeWindow {
  start: number;
  end: number;
}

interface Segment {
  lane: 'input' | 'model' | 'tool';
  left: number;
  width: number;
  title: string;
  className: string;
  /** Turn this segment belongs to, for live-search marking. */
  turn?: number;
}

const LANE_CLASS: Record<Segment['lane'], string> = {
  input: 'bg-[color:var(--color-muted)]/70',
  model: 'bg-accent/75',
  tool: 'bg-[color:var(--color-warning)]/80',
};

/** 36px label column + 8px grid gap, so pointer math can subtract it. */
const LABEL_COLUMN = 44;

function clamp(value: number, min: number, max: number): number {
  return Math.min(Math.max(value, min), max);
}

function pushSegment(
  segments: Segment[],
  lane: Segment['lane'],
  left: number,
  width: number,
  title: string,
  turn?: number,
): void {
  const boundedLeft = clamp(left, 0, 100);
  segments.push({
    lane,
    left: boundedLeft,
    width: Math.max(0, Math.min(width, 100 - boundedLeft)),
    title,
    className: LANE_CLASS[lane],
    turn,
  });
}

function buildSegments(
  payload: TrajectoryPayload,
  label: (turn: TrajectorySection) => string,
  actualDuration: boolean,
  window: TimeWindow | null,
): Segment[] {
  const turns = payload.sections.filter((section) => section.kind === 'turn');
  const segments: Segment[] = [];

  if (!actualDuration) {
    const count = turns.length;
    if (count === 0) return [];
    turns.forEach((turn, index) => {
      const total = (turn.input_ms ?? 0) + (turn.model_ms ?? 0) + (turn.tool_ms ?? 0);
      if (total <= 0) return;
      const blockLeft = (index / count) * 100;
      const blockWidth = 100 / count;
      let offset = 0;
      const lanes: Array<[Segment['lane'], number]> = [
        ['input', turn.input_ms ?? 0],
        ['model', turn.model_ms ?? 0],
        ['tool', turn.tool_ms ?? 0],
      ];
      for (const [lane, value] of lanes) {
        if (value <= 0) continue;
        pushSegment(
          segments,
          lane,
          blockLeft + (offset / total) * blockWidth,
          (value / total) * blockWidth,
          label(turn),
          turn.turn,
        );
        offset += value;
      }
    });
    return segments;
  }

  const start = window?.start ?? payload.domain.start;
  const end = window?.end ?? payload.domain.end;
  if (start === null || end === null || end <= start) return [];
  const span = end - start;

  for (const section of payload.sections) {
    if (section.kind !== 'turn' || section.started_at === null) continue;
    const input = section.input_ms ?? 0;
    const model = section.model_ms ?? 0;
    const tool = section.tool_ms ?? 0;
    const base = ((section.started_at - start) / span) * 100;
    const lanes: Array<[Segment['lane'], number, number]> = [
      ['input', 0, input],
      ['model', input, model],
      ['tool', input + model, tool],
    ];
    for (const [lane, offsetMs, durationMs] of lanes) {
      if (durationMs <= 0) continue;
      pushSegment(
        segments,
        lane,
        base + ((offsetMs / 1000) / span) * 100,
        ((durationMs / 1000) / span) * 100,
        label(section),
        section.turn,
      );
    }
  }
  return segments;
}

interface LaneProps {
  label: string;
  segments: Segment[];
  selection: TimeWindow | null;
  window: TimeWindow;
  matchedTurns: ReadonlySet<number> | null;
}

function Lane({ label, segments, selection, window, matchedTurns }: LaneProps) {
  const span = window.end - window.start;
  return (
    <div className="grid grid-cols-[36px_minmax(0,1fr)] items-center gap-2">
      <span className="text-micro text-secondary">{label}</span>
      <div className="relative h-1.5 overflow-hidden rounded-full bg-card-hover">
        {segments.map((segment, index) => {
          const matched = matchedTurns !== null
            && segment.turn !== undefined
            && matchedTurns.has(segment.turn);
          return (
            <span
              key={index}
              title={segment.title}
              data-search-match={matchedTurns === null ? undefined : matched ? 'true' : 'false'}
              className={`absolute inset-y-0 rounded-full ${segment.className} ${
                matched ? 'ring-1 ring-accent/70' : ''
              }`}
              style={{
                left: `${segment.left}%`,
                width: `${segment.width}%`,
                minWidth: 2,
                transition: 'left 150ms ease-out, width 150ms ease-out',
              }}
            />
          );
        })}
        {selection && span > 0 && (
          <span
            aria-hidden
            className="pointer-events-none absolute inset-y-0 border-x border-accent/50 bg-accent/15"
            style={{
              left: `${clamp(((selection.start - window.start) / span) * 100, 0, 100)}%`,
              width: `${clamp(((selection.end - selection.start) / span) * 100, 0, 100)}%`,
            }}
          />
        )}
      </div>
    </div>
  );
}

interface TrajectoryOverviewProps {
  payload: TrajectoryPayload;
  actualDuration: boolean;
  window: TimeWindow | null;
  selection: TimeWindow | null;
  /** Turns with a row matching the live search, or null without a query. */
  matchedTurns: ReadonlySet<number> | null;
  onWindowChange: (window: TimeWindow | null) => void;
  onSelectionChange: (selection: TimeWindow | null) => void;
}

export default function TrajectoryOverview({
  payload,
  actualDuration,
  window: viewWindow,
  selection,
  matchedTurns,
  onWindowChange,
  onSelectionChange,
}: TrajectoryOverviewProps) {
  const t = useT();
  const trackRef = useRef<HTMLDivElement>(null);
  const dragStartRef = useRef<number | null>(null);
  const panRef = useRef<{
    pointerId: number;
    anchorX: number;
    anchorStart: number;
    moved: boolean;
  } | null>(null);
  const [hoverFraction, setHoverFraction] = useState<number | null>(null);

  const domainStart = payload.domain.start;
  const domainEnd = payload.domain.end;

  const active: TimeWindow = viewWindow ?? {
    start: domainStart ?? 0,
    end: domainEnd ?? 0,
  };
  const span = active.end - active.start;

  const label = (turn: TrajectorySection) =>
    [
      t('trajectory.turn', { n: turn.turn ?? 0 }),
      `${t('trajectory.lane.model')} ${formatDuration(turn.model_ms ?? 0)}`,
      `${t('trajectory.lane.tool')} ${formatDuration(turn.tool_ms ?? 0)}`,
    ].join(' · ');

  const segments = buildSegments(payload, label, actualDuration, viewWindow);

  const timeAt = (clientX: number): number => {
    const element = trackRef.current;
    if (!element) return active.start;
    const rect = element.getBoundingClientRect();
    const width = Math.max(1, rect.width - LABEL_COLUMN);
    const ratio = clamp((clientX - rect.left - LABEL_COLUMN) / width, 0, 1);
    return active.start + ratio * span;
  };

  // Wheel must be non-passive to prevent the page/ledger from scrolling.
  useEffect(() => {
    const element = trackRef.current;
    if (!element || !actualDuration) return;
    if (domainStart === null || domainEnd === null || domainEnd <= domainStart) return;
    const onWheel = (event: WheelEvent) => {
      if (span <= 0) return;
      event.preventDefault();
      const domainSpan = domainEnd - domainStart;
      const rect = element.getBoundingClientRect();
      const width = Math.max(1, rect.width - LABEL_COLUMN);
      const ratio = clamp((event.clientX - rect.left - LABEL_COLUMN) / width, 0, 1);
      const center = active.start + ratio * span;
      const factor = event.deltaY > 0 ? 1.25 : 0.8;
      const nextSpan = clamp(span * factor, Math.min(1, domainSpan), domainSpan);
      if (nextSpan >= domainSpan - 1e-6) {
        onWindowChange(null);
        return;
      }
      const nextStart = clamp(center - ratio * nextSpan, domainStart, domainEnd - nextSpan);
      onWindowChange({ start: nextStart, end: nextStart + nextSpan });
    };
    element.addEventListener('wheel', onWheel, { passive: false });
    return () => element.removeEventListener('wheel', onWheel);
  }, [
    actualDuration,
    active.start,
    active.end,
    span,
    domainStart,
    domainEnd,
    onWindowChange,
  ]);

  if (domainStart === null || domainEnd === null || domainEnd <= domainStart) return null;

  const fractionAt = (clientX: number): number => {
    const element = trackRef.current;
    if (!element) return 0;
    const rect = element.getBoundingClientRect();
    const width = Math.max(1, rect.width - LABEL_COLUMN);
    return clamp((clientX - rect.left - LABEL_COLUMN) / width, 0, 1);
  };

  const onPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (!actualDuration) return;
    // Right button: pan a zoomed window (dsh) instead of resetting. A plain
    // right-click without movement clears the selection on release.
    if (event.button === 2) {
      event.currentTarget.setPointerCapture?.(event.pointerId);
      panRef.current = {
        pointerId: event.pointerId,
        anchorX: event.clientX,
        anchorStart: active.start,
        moved: false,
      };
      return;
    }
    if (event.button !== 0) return;
    event.currentTarget.setPointerCapture?.(event.pointerId);
    const at = timeAt(event.clientX);
    dragStartRef.current = at;
    onSelectionChange({ start: at, end: at });
  };

  const onPointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    const pan = panRef.current;
    if (pan !== null && pan.pointerId === event.pointerId) {
      if (Math.abs(event.clientX - pan.anchorX) >= 3) pan.moved = true;
      const element = trackRef.current;
      if (viewWindow === null || span <= 0 || domainStart === null || domainEnd === null || !element) {
        return;
      }
      const rect = element.getBoundingClientRect();
      const width = Math.max(1, rect.width - LABEL_COLUMN);
      const delta = ((event.clientX - pan.anchorX) / width) * span;
      const nextStart = clamp(pan.anchorStart - delta, domainStart, domainEnd - span);
      onWindowChange({ start: nextStart, end: nextStart + span });
      return;
    }
    setHoverFraction(fractionAt(event.clientX));
    const start = dragStartRef.current;
    if (start === null) return;
    const at = timeAt(event.clientX);
    onSelectionChange({ start: Math.min(start, at), end: Math.max(start, at) });
  };

  const onPointerUp = (event: ReactPointerEvent<HTMLDivElement>) => {
    const pan = panRef.current;
    if (pan !== null && pan.pointerId === event.pointerId) {
      panRef.current = null;
      if (!pan.moved) onSelectionChange(null);
      return;
    }
    const start = dragStartRef.current;
    dragStartRef.current = null;
    if (start === null) return;
    const at = timeAt(event.clientX);
    const next = { start: Math.min(start, at), end: Math.max(start, at) };
    // A click (not a drag) clears the selection instead of selecting a sliver.
    if (next.end - next.start < Math.max(0.2, span * 0.005)) onSelectionChange(null);
    else onSelectionChange(next);
  };

  const selectionDuration = selection
    ? formatDuration((selection.end - selection.start) * 1000)
    : null;

  return (
    <div
      data-testid="trajectory-overview"
      className="shrink-0 space-y-1 border-b border-border bg-card px-4 py-2"
    >
      <div className="flex items-center justify-between gap-2 text-micro text-secondary">
        <span>{t('trajectory.overview')}</span>
        <span className="flex items-center gap-2">
          {selection && (
            <button
              type="button"
              onClick={() => onSelectionChange(null)}
              data-testid="trajectory-clear-selection"
              className="rounded px-1.5 py-0.5 text-micro text-accent transition-colors hover:bg-accent/10"
              title={t('trajectory.clearSelection')}
            >
              {t('trajectory.selected', { time: selectionDuration ?? '' })} ×
            </button>
          )}
          <span className="tabular-nums">{formatDuration(span * 1000)}</span>
        </span>
      </div>
      <div
        ref={trackRef}
        data-testid="trajectory-timeline"
        title={actualDuration ? t('trajectory.zoomHint') : undefined}
        tabIndex={actualDuration ? 0 : -1}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerLeave={() => {
          if (dragStartRef.current === null && panRef.current === null) setHoverFraction(null);
        }}
        onKeyDown={(event) => {
          if (event.key === 'Escape') onSelectionChange(null);
        }}
        onPointerCancel={() => {
          dragStartRef.current = null;
          panRef.current = null;
        }}
        onContextMenu={(event) => { event.preventDefault(); }}
        onDoubleClick={() => { onSelectionChange(null); }}
        className={`relative select-none touch-none focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/40 ${actualDuration ? 'cursor-crosshair' : ''}`}
      >
        {actualDuration && hoverFraction !== null && (
          <span
            aria-hidden
            data-testid="trajectory-hover-line"
            className="pointer-events-none absolute inset-y-0 z-10 w-px bg-accent/40"
            style={{
              left: `calc(${LABEL_COLUMN}px + (100% - ${LABEL_COLUMN}px) * ${hoverFraction})`,
            }}
          />
        )}
        <div className="space-y-1">
          <Lane
            label={t('trajectory.lane.input')}
            segments={segments.filter((segment) => segment.lane === 'input')}
            selection={actualDuration ? selection : null}
            window={active}
            matchedTurns={matchedTurns}
          />
          <Lane
            label={t('trajectory.lane.model')}
            segments={segments.filter((segment) => segment.lane === 'model')}
            selection={actualDuration ? selection : null}
            window={active}
            matchedTurns={matchedTurns}
          />
          <Lane
            label={t('trajectory.lane.tool')}
            segments={segments.filter((segment) => segment.lane === 'tool')}
            selection={actualDuration ? selection : null}
            window={active}
            matchedTurns={matchedTurns}
          />
          {actualDuration && (
            <div className="grid grid-cols-[36px_minmax(0,1fr)] gap-2">
              <span />
              <div className="relative mt-0.5 h-3.5 border-t border-border/60 text-[9px] leading-none text-muted">
                {[0, 0.25, 0.5, 0.75, 1].map((fraction) => (
                  <span
                    key={fraction}
                    className="absolute top-0.5 tabular-nums"
                    style={{
                      left: `${fraction * 100}%`,
                      transform: fraction === 0
                        ? 'none'
                        : fraction === 1 ? 'translateX(-100%)' : 'translateX(-50%)',
                    }}
                  >
                    {formatDuration(span * fraction * 1000)}
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
