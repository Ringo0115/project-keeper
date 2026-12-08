// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// The 轨迹 surface: a toolbar (scale, folds, search), the interactive timing
// overview, the turn-aware ledger, and a right-side inspector for the
// selected row. The host owns the projection; this component fetches it and
// renders.
//
// The ledger is virtualized like dsh's: every header (32px) and row (38px)
// has a fixed height, so sections are absolutely positioned in one spacer and
// only those intersecting the viewport (plus overscan) are mounted. Sections
// keep their own sticky header, and fold/selection/search changes recompute
// their heights. It opens at the tail and follows new rows while the reader
// is pinned to the bottom — scrolling up suspends following.

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useT } from '../../i18n/useT';
import { useTrajectory } from '../../hooks/useTrajectory';
import type {
  AgentRunStatus,
  TrajectoryAssistantRow,
  TrajectoryRow,
  TrajectorySection,
} from '../../types';
import TrajectoryInspector from './TrajectoryInspector';
import TrajectoryOverview, { type TimeWindow } from './TrajectoryOverview';
import TrajectoryToolbar from './TrajectoryToolbar';
import TrajectoryTurn from './TrajectoryTurn';
import { LOAD_EARLIER_HEIGHT, sectionHeight } from './trajectoryRows';

interface TrajectoryViewProps {
  projectId: string;
  sessionId: string | undefined;
  agentStatus: AgentRunStatus;
}

const OVERSCAN_PX = 800;

type LayoutEntry =
  | { kind: 'load'; key: string; top: number; height: number }
  | {
    kind: 'section';
    key: string;
    top: number;
    height: number;
    section: TrajectorySection;
    folded: boolean;
  };

function sectionKey(section: TrajectorySection, index: number): string {
  return section.kind === 'turn'
    ? `turn-${section.turn}`
    : `loose-${section.started_at ?? index}`;
}

/** Everything a row contributes to the live search, in one lowercased string. */
function searchText(row: TrajectoryRow): string {
  switch (row.kind) {
    case 'user':
      return `${row.text}\n${row.attachments.map((attachment) => `${attachment.path} ${attachment.mime}`).join('\n')}`;
    case 'note':
    case 'context':
      return row.text;
    case 'system':
      return `${row.text}\n${row.tools.join(' ')}`;
    case 'assistant':
      return `${row.text}\n${row.reasoning}`;
    case 'tool':
      return `${row.name}\n${row.args_raw}\n${row.result}`;
    case 'compaction':
      return row.summary;
  }
}

/** A row's wall-clock interval: assistant rows end at their message time. */
function rowBounds(row: TrajectoryRow): TimeWindow | null {
  if (row.at === null) return null;
  if (row.kind === 'assistant' && row.duration_ms !== null) {
    return { start: row.at - row.duration_ms / 1000, end: row.at };
  }
  if (row.kind === 'tool' && row.duration_ms !== null) {
    return { start: row.at, end: row.at + row.duration_ms / 1000 };
  }
  return { start: row.at, end: row.at };
}

function overlaps(row: TimeWindow | null, selection: TimeWindow): boolean {
  if (row === null) return false;
  return row.start <= selection.end && row.end >= selection.start;
}

export default function TrajectoryView({ projectId, sessionId, agentStatus }: TrajectoryViewProps) {
  const t = useT();
  const [sectionLimit, setSectionLimit] = useState(50);
  const { payload, loading, error, partial } = useTrajectory(projectId, sessionId, sectionLimit);
  const scrollRef = useRef<HTMLDivElement>(null);
  const pinnedRef = useRef(true);
  const restoreRef = useRef<{ height: number; top: number; count: number } | null>(null);
  const frameRef = useRef<number | null>(null);
  const [actualDuration, setActualDuration] = useState(true);
  const [foldedTurns, setFoldedTurns] = useState<Set<string>>(new Set());
  const [foldCalls, setFoldCalls] = useState(false);
  const [expandedGroups, setExpandedGroups] = useState<Set<string>>(new Set());
  const [query, setQuery] = useState('');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [viewWindow, setViewWindow] = useState<TimeWindow | null>(null);
  const [selection, setSelection] = useState<TimeWindow | null>(null);
  const [viewport, setViewport] = useState({ top: 0, height: 0 });

  // A global calls-fold change starts every tool group collapsed again.
  const [lastFoldCalls, setLastFoldCalls] = useState(foldCalls);
  if (lastFoldCalls !== foldCalls) {
    setLastFoldCalls(foldCalls);
    setExpandedGroups(new Set());
  }

  const updateViewport = useCallback(() => {
    const element = scrollRef.current;
    if (!element) return;
    setViewport({ top: element.scrollTop, height: element.clientHeight });
  }, []);

  const onScroll = () => {
    const element = scrollRef.current;
    if (!element) return;
    const distance = element.scrollHeight - element.scrollTop - element.clientHeight;
    pinnedRef.current = distance < 48;
    if (frameRef.current !== null) return;
    frameRef.current = requestAnimationFrame(() => {
      frameRef.current = null;
      updateViewport();
    });
  };

  // Measure immediately and on container resize; jsdom reports 0 and the
  // ledger falls back to rendering every section, which keeps tests honest.
  useLayoutEffect(() => {
    updateViewport();
    const element = scrollRef.current;
    if (!element) return;
    const observer = typeof ResizeObserver === 'undefined'
      ? null
      : new ResizeObserver(() => updateViewport());
    observer?.observe(element);
    window.addEventListener('resize', updateViewport);
    return () => {
      observer?.disconnect();
      window.removeEventListener('resize', updateViewport);
      if (frameRef.current !== null) {
        cancelAnimationFrame(frameRef.current);
        frameRef.current = null;
      }
    };
  }, [updateViewport]);

  // Follow the tail while pinned. Row expansion changes height without a
  // revision bump, so this runs on both revision and run-status changes.
  useEffect(() => {
    const element = scrollRef.current;
    if (!element) return;
    if (!pinnedRef.current) return;
    element.scrollTop = element.scrollHeight;
    updateViewport();
  }, [payload?.revision, agentStatus, updateViewport]);

  // The parent remounts this view per session (keyed), so folds, query,
  // selection, zoom and scroll position start fresh; no reset effect needed.

  const sections = useMemo(() => {
    const base = payload?.sections ?? [];
    // An in-flight assistant answer either fills the backend's running row
    // (one row per request) or, before that row reaches us, becomes a
    // transient row at the tail of the open turn.
    if (!partial || (!partial.text && !partial.reasoning)) return base;
    if (!payload?.open_turn || base.length === 0) return base;
    const lastIndex = base.length - 1;
    const last = base[lastIndex];
    if (last.kind !== 'turn') return base;
    const rows = last.rows.slice();
    let runningIndex = -1;
    for (let index = rows.length - 1; index >= 0; index -= 1) {
      const row = rows[index];
      if (row.kind === 'assistant' && row.status === 'running') {
        runningIndex = index;
        break;
      }
    }
    if (runningIndex >= 0) {
      const running = rows[runningIndex] as TrajectoryAssistantRow;
      rows[runningIndex] = {
        ...running,
        text: partial.text,
        reasoning: partial.reasoning,
        ttft_ms: running.at === null
          ? null
          : Math.max(0, Math.round((partial.firstDeltaAt - running.at) * 1000)),
      };
    } else {
      const live: TrajectoryAssistantRow = {
        kind: 'assistant',
        id: 'live-assistant',
        at: null,
        step: null,
        text: partial.text,
        truncated: false,
        reasoning: partial.reasoning,
        tokens: null,
        duration_ms: null,
        ttft_ms: null,
        status: 'running',
      };
      rows.push(live);
    }
    const next = base.slice();
    next[lastIndex] = { ...last, open: true, rows };
    return next;
  }, [payload, partial]);

  // dsh numbers every record globally, across turns and loose rows.
  const indexById = useMemo(() => {
    const map = new Map<string, number>();
    let index = 0;
    for (const section of sections) {
      for (const row of section.rows) {
        index += 1;
        map.set(row.id, index);
      }
    }
    return map;
  }, [sections]);

  // Prepending an older page must keep the rows the reader was looking at in
  // place: measure before the fetch, then add the height delta after it.
  useLayoutEffect(() => {
    const restore = restoreRef.current;
    const element = scrollRef.current;
    if (!restore || !element) return;
    if (sections.length <= restore.count) return;
    element.scrollTop = restore.top + (element.scrollHeight - restore.height);
    restoreRef.current = null;
    updateViewport();
  }, [payload, sections.length, updateViewport]);

  const loadEarlier = () => {
    const element = scrollRef.current;
    if (!element || loading) return;
    restoreRef.current = {
      height: element.scrollHeight,
      top: element.scrollTop,
      count: sections.length,
    };
    setSectionLimit((value) => value + 50);
  };

  const selectedRow = useMemo(() => {
    if (!selectedId) return null;
    for (const section of sections) {
      const found = section.rows.find((row) => row.id === selectedId);
      if (found) return found;
    }
    return null;
  }, [sections, selectedId]);

  // The Time column shows each row's own wall-clock delta (dsh): User +0s,
  // Message = its time minus the previous surface time, Tool = result − call.
  // Context/system/compaction rows advance the cursor without a value.
  const elapsedById = useMemo(() => {
    const map = new Map<string, number | null>();
    let last: number | null = null;
    for (const section of sections) {
      for (const row of section.rows) {
        if (row.at === null) {
          map.set(row.id, null);
          continue;
        }
        if (row.kind === 'user') {
          map.set(row.id, 0);
          last = row.at;
        } else if (row.kind === 'assistant') {
          map.set(
            row.id,
            last === null ? null : Math.max(0, Math.round((row.at - last) * 1000)),
          );
          last = row.at;
        } else if (row.kind === 'tool') {
          map.set(row.id, row.duration_ms);
          last = row.duration_ms !== null ? row.at + row.duration_ms / 1000 : row.at;
        } else {
          map.set(row.id, null);
          last = row.at;
        }
      }
    }
    return map;
  }, [sections]);

  const turnKeys = useMemo(
    () => sections
      .map((section, index) => ({ section, key: sectionKey(section, index) }))
      .filter(({ section }) => section.kind === 'turn')
      .map(({ key }) => key),
    [sections],
  );
  const allTurnsCollapsed = turnKeys.length > 0 && turnKeys.every((key) => foldedTurns.has(key));

  const normalizedQuery = query.trim().toLowerCase();
  // dsh marks the timeline where the live search matched. Turn-granular here,
  // because the overview aggregates each turn's steps into segments.
  const matchedTurns = useMemo(() => {
    if (!normalizedQuery) return null;
    const turns = new Set<number>();
    for (const section of sections) {
      if (section.kind !== 'turn' || section.turn === undefined) continue;
      if (section.rows.some((row) => searchText(row).toLowerCase().includes(normalizedQuery))) {
        turns.add(section.turn);
      }
    }
    return turns;
  }, [sections, normalizedQuery]);
  const visibleSections = useMemo(() => {
    let result = sections;
    if (selection) {
      result = result
        .map((section) => ({
          ...section,
          rows: section.rows.filter((row) => overlaps(rowBounds(row), selection)),
        }))
        .filter((section) => section.rows.length > 0);
    }
    if (normalizedQuery) {
      result = result
        .map((section) => ({
          ...section,
          rows: section.rows.filter((row) =>
            searchText(row).toLowerCase().includes(normalizedQuery),
          ),
        }))
        .filter((section) => section.rows.length > 0);
    }
    return result;
  }, [sections, normalizedQuery, selection]);

  // Search and a time selection temporarily override both folds.
  const forcedOpen = normalizedQuery.length > 0 || selection !== null;
  const effectiveFoldCalls = forcedOpen ? false : foldCalls;

  const layout = useMemo(() => {
    const entries: LayoutEntry[] = [];
    let top = 0;
    if (payload?.has_more) {
      entries.push({ kind: 'load', key: 'load-earlier', top, height: LOAD_EARLIER_HEIGHT });
      top += LOAD_EARLIER_HEIGHT;
    }
    visibleSections.forEach((section, index) => {
      const key = sectionKey(section, index);
      const folded = forcedOpen ? false : foldedTurns.has(key);
      const height = sectionHeight(section, folded, effectiveFoldCalls, expandedGroups);
      entries.push({ kind: 'section', key, top, height, section, folded });
      top += height;
    });
    return { entries, total: top };
    // expandedGroups is a Set whose identity changes on every expand.
  }, [
    visibleSections,
    payload?.has_more,
    forcedOpen,
    foldedTurns,
    effectiveFoldCalls,
    expandedGroups,
  ]);

  // jsdom has no viewport height; render everything there.
  const virtualize = viewport.height > 0;
  const mounted = virtualize
    ? layout.entries.filter((entry) =>
      entry.top < viewport.top + viewport.height + OVERSCAN_PX
      && entry.top + entry.height > viewport.top - OVERSCAN_PX)
    : layout.entries;

  const toggleAllTurns = () => {
    setFoldedTurns(allTurnsCollapsed ? new Set() : new Set(turnKeys));
  };

  const toggleDuration = () => {
    // Equal-width blocks do not map linearly to time, so a time selection or
    // zoom would lie. Start clean when switching scales.
    setViewWindow(null);
    setSelection(null);
    setActualDuration((value) => !value);
  };

  const expandGroup = (key: string) => {
    setExpandedGroups((previous) => new Set(previous).add(key));
  };

  const running = payload?.open_turn ?? false;

  let body;
  if (!sessionId) {
    body = null;
  } else if (error && !payload) {
    body = (
      <div className="grid h-full place-items-center px-6 text-center text-caption text-secondary">
        {t('trajectory.error')}
      </div>
    );
  } else if (!payload && loading) {
    body = (
      <div className="grid h-full place-items-center text-caption text-secondary">
        {t('trajectory.loading')}
      </div>
    );
  } else if (sections.length === 0) {
    body = (
      <div className="grid h-full place-items-center px-6 text-center text-caption text-secondary">
        {t('trajectory.empty')}
      </div>
    );
  } else if (visibleSections.length === 0) {
    body = (
      <div className="grid h-full place-items-center px-6 text-center text-caption text-secondary">
        {t('trajectory.noMatches')}
      </div>
    );
  } else {
    body = (
      <div
        className="relative"
        style={{ height: layout.total }}
        data-testid="trajectory-ledger"
      >
        {mounted.map((entry) => (
          <div
            key={entry.key}
            style={{ position: 'absolute', top: entry.top, left: 0, right: 0 }}
          >
            {entry.kind === 'load' ? (
              <div
                className="flex items-center justify-center border-b border-border/60"
                style={{ height: entry.height }}
              >
                <button
                  type="button"
                  onClick={loadEarlier}
                  disabled={loading}
                  data-testid="trajectory-load-earlier"
                  className="rounded-md border border-border px-3 py-1 text-micro text-secondary transition-colors hover:bg-card-hover hover:text-primary disabled:cursor-not-allowed disabled:opacity-50 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/50"
                >
                  {loading
                    ? t('trajectory.loadingEarlier')
                    : t('trajectory.loadEarlier', {
                      loaded: sections.length,
                      total: payload?.total_sections ?? sections.length,
                    })}
                </button>
              </div>
            ) : (
              <TrajectoryTurn
                section={entry.section}
                folded={entry.folded}
                foldCalls={effectiveFoldCalls}
                expandedGroups={expandedGroups}
                onExpandGroup={expandGroup}
                selectedId={selectedId}
                elapsedById={elapsedById}
                indexById={indexById}
                onSelect={(row) => setSelectedId(row.id)}
                onToggleFold={() => {
                  setFoldedTurns((previous) => {
                    const next = new Set(previous);
                    if (next.has(entry.key)) next.delete(entry.key);
                    else next.add(entry.key);
                    return next;
                  });
                }}
              />
            )}
          </div>
        ))}
      </div>
    );
  }

  return (
    <div
      data-testid="trajectory-view"
      data-running={running ? 'true' : undefined}
      className="flex h-full min-h-0 flex-col bg-card"
    >
      {payload && (
        <TrajectoryToolbar
          actualDuration={actualDuration}
          onToggleDuration={toggleDuration}
          allTurnsCollapsed={allTurnsCollapsed}
          onToggleAllTurns={toggleAllTurns}
          foldCalls={foldCalls}
          onToggleCalls={() => setFoldCalls((value) => !value)}
          query={query}
          onQueryChange={setQuery}
        />
      )}
      {payload && (
        <TrajectoryOverview
          payload={payload}
          actualDuration={actualDuration}
          window={viewWindow}
          selection={selection}
          matchedTurns={matchedTurns}
          onWindowChange={setViewWindow}
          onSelectionChange={setSelection}
        />
      )}
      <div className="relative flex min-h-0 flex-1">
        <div
          ref={scrollRef}
          onScroll={onScroll}
          data-testid="trajectory-scroll"
          className="min-w-0 flex-1 overflow-y-auto"
        >
          {body}
        </div>
        {selectedRow && (
          <TrajectoryInspector
            key={selectedRow.id}
            row={selectedRow}
            projectId={projectId}
            onClose={() => setSelectedId(null)}
          />
        )}
      </div>
    </div>
  );
}
