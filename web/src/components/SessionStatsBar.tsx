// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// Composer status bar. The host folds the session's append-only event log and
// sends finished values; this file only formats them and renders. Nothing here
// counts rendered messages, so paging/compaction cannot make the numbers drift.
//
// Mode follows the reference: a durable `performance_usage` preference
// (default `detailed`). Compact keeps speed + cache hit; detailed adds turns,
// steps, the token total, context occupancy, and click-open dialogs.

import { Fragment, useEffect, useRef, useState, type ReactNode } from 'react';
import { useLocale } from '../i18n/LocaleContext';
import { useT } from '../i18n/useT';
import type { SessionStats } from '../types';
import { useSessionStats } from '../hooks/useSessionStats';
import { usePerformanceUsage, type PerformanceUsageMode } from '../hooks/usePerformanceUsage';
import {
  formatCacheHitPercent,
  formatDuration,
  formatExactTokens,
  formatTokens,
  formatTokensPerSecond,
} from '../lib/statsFormat';
import { isSessionStats } from '../lib/sessionStats';
import ContextReminder from './ContextReminder';

export interface SessionStatsBarProps {
  projectId: string | null;
  sessionId: string | undefined;
  onNewSession?: () => void;
  onCompact?: () => Promise<unknown> | unknown;
}

export interface StatsBarViewProps {
  stats: SessionStats | null;
  mode: PerformanceUsageMode;
  onNewSession?: () => void;
}

function billedInput(stats: SessionStats): number {
  const { uncachedInputTokens, cacheReadTokens, cacheWriteTokens } = stats.usage;
  return uncachedInputTokens + cacheReadTokens + cacheWriteTokens;
}

function totalTokens(stats: SessionStats): number {
  return billedInput(stats) + stats.usage.outputTokens;
}

function contextUsed(stats: SessionStats): number | undefined {
  return stats.context.projectedTokens ?? stats.context.pressureTokens;
}

function GaugeIcon() {
  return (
    <svg viewBox="0 0 14 14" width="12" height="12" aria-hidden className="shrink-0">
      <path d="M2 10.5a5.5 5.5 0 1 1 10 0" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
      <path d="M7 10.5 9.5 6.5" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
    </svg>
  );
}

function DatabaseIcon() {
  return (
    <svg viewBox="0 0 14 14" width="12" height="12" aria-hidden className="shrink-0">
      <ellipse cx="7" cy="3.2" rx="4.2" ry="1.6" fill="none" stroke="currentColor" strokeWidth="1.3" />
      <path d="M2.8 3.2v7.6c0 .9 1.9 1.6 4.2 1.6s4.2-.7 4.2-1.6V3.2" fill="none" stroke="currentColor" strokeWidth="1.3" />
      <path d="M2.8 7c0 .9 1.9 1.6 4.2 1.6s4.2-.7 4.2-1.6" fill="none" stroke="currentColor" strokeWidth="1.3" />
    </svg>
  );
}

function ContextRing({ percent }: { percent: number }) {
  const radius = 5.5;
  const circumference = 2 * Math.PI * radius;
  return (
    <svg viewBox="0 0 14 14" width="12" height="12" aria-hidden className="shrink-0">
      <circle cx="7" cy="7" r={radius} fill="none" strokeWidth="2" className="text-border" stroke="currentColor" />
      <circle
        cx="7"
        cy="7"
        r={radius}
        fill="none"
        strokeWidth="2"
        className="text-accent"
        stroke="currentColor"
        strokeDasharray={`${(circumference * percent) / 100} ${circumference}`}
        transform="rotate(-90 7 7)"
      />
    </svg>
  );
}

/** Show the native tooltip only while an ellipsis actually cuts the label. */
function ClippedText({ text, children }: { text: string; children: ReactNode }) {
  const ref = useRef<HTMLSpanElement>(null);
  const [clipped, setClipped] = useState(false);

  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    const measure = () => setClipped(element.scrollWidth > element.clientWidth + 1);
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [text]);

  return (
    <span ref={ref} title={clipped ? text : undefined} className="truncate">
      {children}
    </span>
  );
}

function Sep() {
  return <span className="px-0.5 text-border" aria-hidden>·</span>;
}

interface PillProps {
  stat: string;
  icon: ReactNode;
  label: ReactNode;
  /** Complete reading: accessible name and clipped-label tooltip. */
  text: string;
  title?: string;
  dialog?: ReactNode;
}

function Pill({ stat, icon, label, text, title, dialog }: PillProps) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLSpanElement>(null);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    const onDown = (event: MouseEvent) => {
      if (rootRef.current && !event.composedPath().includes(rootRef.current)) setOpen(false);
    };
    document.addEventListener('keydown', onKey);
    document.addEventListener('mousedown', onDown);
    return () => {
      document.removeEventListener('keydown', onKey);
      document.removeEventListener('mousedown', onDown);
    };
  }, [open]);

  if (!dialog) {
    return (
      <span data-composer-stat={stat} className="inline-flex min-w-0 items-center gap-1">
        {icon}
        <ClippedText text={text}>{label}</ClippedText>
      </span>
    );
  }

  return (
    <span ref={rootRef} data-composer-stat={stat} className="relative inline-flex min-w-0">
      <button
        type="button"
        className="inline-flex min-w-0 items-center gap-1 rounded px-0.5 hover:text-primary focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={text}
        onClick={() => setOpen(!open)}
      >
        {icon}
        <ClippedText text={text}>{label}</ClippedText>
      </button>
      {open && (
        <div
          role="dialog"
          aria-label={title ?? text}
          className="surface-float-pop absolute bottom-full right-0 z-50 mb-2 flex w-[min(260px,calc(100vw-2rem))] flex-col gap-1.5 px-3 py-2.5 text-left"
        >
          <div className="font-mono text-micro tabular-nums text-primary">{text}</div>
          {dialog}
        </div>
      )}
    </span>
  );
}

function Details({ rows }: { rows: { label: string; value: string }[] }) {
  return (
    <dl className="m-0 grid grid-cols-[1fr_auto] gap-x-3 gap-y-1 text-caption">
      {rows.map((row) => (
        <Fragment key={row.label}>
          <dt className="text-secondary">{row.label}</dt>
          <dd className="m-0 text-right font-mono tabular-nums text-primary">{row.value}</dd>
        </Fragment>
      ))}
    </dl>
  );
}

/**
 * Zero reading used before the host's first value arrives (and while a new
 * session has no id yet). The bar stays on screen with zeros — the reference
 * keeps its status line visible rather than letting the row pop in and out.
 */
const EMPTY_STATS: SessionStats = {
  revision: 0,
  turns: 0,
  steps: 0,
  llmMs: 0,
  toolMs: 0,
  ttftMs: 0,
  ttftSteps: 0,
  decodeMs: 0,
  decodeTokens: 0,
  usage: {
    uncachedInputTokens: 0,
    cacheReadTokens: 0,
    cacheWriteTokens: 0,
    outputTokens: 0,
  },
  context: {},
  breakdown: { systemTokens: 0, toolsTokens: 0, messageTokens: 0 },
};

export function StatsBarView({ stats, mode, onNewSession }: StatsBarViewProps) {
  const t = useT();
  const { locale } = useLocale();
  // Always render: a missing or malformed payload is shown as zeros instead
  // of removing the row, so the reading never disappears mid-session.
  const s = isSessionStats(stats) ? stats : EMPTY_STATS;

  const speedValue = s.decodeMs > 0 ? s.decodeTokens / (s.decodeMs / 1_000) : 0;
  const speed = t('chat.stats.speed', {
    tps: formatTokensPerSecond(speedValue),
  });
  const counts = t('chat.stats.counts', { turns: s.turns, steps: s.steps });
  const input = billedInput(s);
  const cacheHit = formatCacheHitPercent(s.usage.cacheReadTokens, input) ?? '0';
  const cacheText = t('chat.stats.cacheHit', { percent: cacheHit });
  const total = formatTokens(totalTokens(s), locale);
  const totalText = t('chat.stats.tokens', { total });

  const timingRows: { label: string; value: string }[] = [];
  if (s.llmMs > 0) {
    timingRows.push({ label: t('chat.stats.dialog.llmTime'), value: formatDuration(s.llmMs) });
  }
  if (s.toolMs > 0) {
    timingRows.push({ label: t('chat.stats.dialog.toolTime'), value: formatDuration(s.toolMs) });
  }
  if (s.ttftSteps > 0) {
    timingRows.push({
      label: t('chat.stats.dialog.ttft'),
      value: formatDuration(s.ttftMs / s.ttftSteps),
    });
  }
  timingRows.push({ label: t('chat.stats.dialog.speed'), value: speed });

  let activity: ReactNode;
  if (mode === 'compact') {
    activity = <Pill stat="activity" icon={<GaugeIcon />} label={speed} text={speed} />;
  } else {
    const reading = `${counts} · ${speed}`;
    activity = (
      <Pill
        stat="activity"
        icon={<GaugeIcon />}
        label={(
          <>
            {counts}
            <Sep />
            {speed}
          </>
        )}
        text={reading}
        title={t('chat.stats.dialog.activity')}
        dialog={<Details rows={timingRows} />}
      />
    );
  }

  let usage: ReactNode;
  if (mode === 'compact') {
    usage = <Pill stat="usage" icon={<DatabaseIcon />} label={cacheText} text={cacheText} />;
  } else {
    const reading = `${totalText} · ${cacheText}`;
    const rows: { label: string; value: string }[] = [
      { label: t('chat.stats.dialog.cacheHit'), value: `${cacheHit}%` },
      { label: t('chat.stats.dialog.input'), value: formatExactTokens(s.usage.uncachedInputTokens, locale) },
      { label: t('chat.stats.dialog.cacheRead'), value: formatExactTokens(s.usage.cacheReadTokens, locale) },
    ];
    if (s.usage.cacheWriteTokens !== 0) {
      rows.push({ label: t('chat.stats.dialog.cacheWrite'), value: formatExactTokens(s.usage.cacheWriteTokens, locale) });
    }
    rows.push({ label: t('chat.stats.dialog.output'), value: formatExactTokens(s.usage.outputTokens, locale) });
    usage = (
      <Pill
        stat="usage"
        icon={<DatabaseIcon />}
        label={(
          <>
            {totalText}
            <Sep />
            {cacheText}
          </>
        )}
        text={reading}
        title={t('chat.stats.dialog.usage')}
        dialog={<Details rows={rows} />}
      />
    );
  }

  let context: ReactNode = null;
  if (mode !== 'compact') {
    const used = contextUsed(s) ?? 0;
    const window = s.context.contextWindow ?? 0;
    const percent = window > 0 ? Math.min(100, Math.round((used / window) * 100)) : 0;
    const reading = `${percent}%`;
    const breakdown = s.breakdown;
    const breakdownTotal = breakdown.systemTokens + breakdown.toolsTokens + breakdown.messageTokens;
    const rows: { label: string; value: string }[] = [];
    if (breakdownTotal > 0) {
      rows.push(
        { label: t('chat.stats.context.system'), value: `~${formatTokens(breakdown.systemTokens, locale)}` },
        { label: t('chat.stats.context.tools'), value: `~${formatTokens(breakdown.toolsTokens, locale)}` },
        { label: t('chat.stats.context.messages'), value: `~${formatTokens(breakdown.messageTokens, locale)}` },
      );
    }
    context = (
      <Pill
        stat="context"
        icon={<ContextRing percent={percent} />}
        label={reading}
        text={t('chat.stats.context.aria', { percent })}
        title={t('chat.stats.context.title')}
        dialog={(
          <>
            {window > 0 && (
              <div className="font-mono text-caption tabular-nums text-secondary">
                {t('chat.stats.context.figures', {
                  used: `~${formatTokens(used, locale)}`,
                  window: formatTokens(window, locale),
                })}
              </div>
            )}
            {breakdownTotal > 0 && (
              <>
                <div className="flex h-1.5 overflow-hidden rounded-full bg-border" aria-hidden>
                  <div className="bg-accent" style={{ width: `${(breakdown.systemTokens / breakdownTotal) * 100}%` }} />
                  <div className="bg-warning" style={{ width: `${(breakdown.toolsTokens / breakdownTotal) * 100}%` }} />
                  <div className="bg-secondary" style={{ width: `${(breakdown.messageTokens / breakdownTotal) * 100}%` }} />
                </div>
                <Details rows={rows} />
                <p className="m-0 text-micro text-secondary">{t('chat.stats.context.breakdown')}</p>
              </>
            )}
            {onNewSession && (
              <button
                type="button"
                onClick={onNewSession}
                className="self-start text-caption text-accent hover:underline"
              >
                {t('chat.context.newSession')}
              </button>
            )}
          </>
        )}
      />
    );
  }

  const items = [
    { key: 'activity', node: activity },
    { key: 'usage', node: usage },
    { key: 'context', node: context },
  ].filter((item) => item.node !== null);

  return (
    <div
      className="mt-1.5 flex min-w-0 items-center gap-2 px-1 text-caption text-secondary"
      data-testid="session-stats-bar"
    >
      <div className="flex min-w-0 items-center gap-1" data-testid="session-stats-actions" />
      <span className="min-w-1 flex-1" aria-hidden />
      <div className="flex shrink-0 items-center gap-1.5">
        {items.map((item, index) => (
          <Fragment key={item.key}>
            {index > 0 && <span className="text-border" aria-hidden>|</span>}
            {item.node}
          </Fragment>
        ))}
      </div>
    </div>
  );
}

export default function SessionStatsBar({ projectId, sessionId, onNewSession, onCompact }: SessionStatsBarProps) {
  const stats = useSessionStats(projectId, sessionId);
  const mode = usePerformanceUsage();
  return (
    <>
      <ContextReminder
        stats={stats}
        sessionId={sessionId}
        onNewSession={onNewSession}
        onCompact={onCompact}
      />
      <StatsBarView stats={stats} mode={mode} onNewSession={onNewSession} />
    </>
  );
}
