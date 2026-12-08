// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// One ledger row of the trajectory: user / assistant / tool / compaction /
// note / system / context. Clicking a row opens the inspector beside the
// ledger; the row itself stays a compact 38px line (type, summary, time,
// tokens), like dsh.

import { ChevronRight } from 'lucide-react';
import type { TrajectoryRow } from '../../types';
import { useLocale } from '../../i18n/LocaleContext';
import { useT } from '../../i18n/useT';
import type { StringKey } from '../../i18n/strings';
import { formatDuration, formatTokens } from '../../lib/statsFormat';

const KIND_LABEL: Record<TrajectoryRow['kind'], StringKey> = {
  user: 'trajectory.kind.user',
  assistant: 'trajectory.kind.assistant',
  tool: 'trajectory.kind.tool',
  compaction: 'trajectory.kind.compaction',
  note: 'trajectory.kind.note',
  system: 'trajectory.kind.system',
  context: 'trajectory.kind.context',
};

const KIND_COLOR: Record<TrajectoryRow['kind'], string> = {
  user: 'text-secondary',
  assistant: 'text-accent',
  tool: 'text-[color:var(--color-warning)]',
  compaction: 'text-muted',
  note: 'text-muted',
  system: 'text-muted',
  context: 'text-muted',
};

function argsSummary(raw: string): string {
  const text = raw.replace(/\s+/g, ' ').trim();
  return text.length > 120 ? `${text.slice(0, 120)}…` : text;
}

/** dsh's elapsed label: milliseconds under a second, then compact seconds. */
function formatElapsed(ms: number): string {
  if (ms <= 0) return '0s';
  if (ms < 1_000) return `${Math.round(ms)}ms`;
  return formatDuration(ms);
}

function statusText(row: TrajectoryRow, t: ReturnType<typeof useT>): string | null {
  if (row.kind === 'tool') {
    if (row.status === 'running') return t('trajectory.status.running');
    if (row.ok === false) return t('trajectory.status.failed');
  }
  if (row.kind === 'assistant' && row.status === 'running') return t('trajectory.status.running');
  if (row.kind === 'assistant' && row.status !== 'ok') return t('trajectory.status.failed');
  if (row.kind === 'compaction' && row.degraded) return t('trajectory.status.degraded');
  return null;
}

interface TrajectoryRowViewProps {
  row: TrajectoryRow;
  /** Session-global record number (dsh's #index). */
  index: number | null;
  /** dsh's Time column: wall-clock delta from the previous surface row. */
  elapsedMs: number | null;
  selected: boolean;
  /** Empty assistant that emitted tool calls in this step. */
  toolCallOnly?: boolean;
  onSelect: (row: TrajectoryRow) => void;
}

export default function TrajectoryRowView({
  row,
  index,
  elapsedMs,
  selected,
  toolCallOnly = false,
  onSelect,
}: TrajectoryRowViewProps) {
  const t = useT();
  const { locale } = useLocale();

  let summary = '';
  if (row.kind === 'user') summary = row.text;
  else if (row.kind === 'assistant') {
    summary = toolCallOnly
      ? t('trajectory.toolCallOnly')
      : row.text || (row.status === 'running'
        ? row.reasoning || t('trajectory.status.running')
        : '');
  } else if (row.kind === 'tool') {
    summary = row.name ? `${row.name} ${argsSummary(row.args_raw)}`.trim() : row.call_id;
  } else if (row.kind === 'compaction') {
    summary = row.summary || t('trajectory.kind.compaction');
  } else if (row.kind === 'system') {
    summary = t('trajectory.systemPrompt');
  } else if (row.kind === 'context') {
    summary = row.update ? t('trajectory.contextUpdate') : t('trajectory.contextInitial');
  } else summary = row.text;

  // dsh's Time column is the row's own delta: User +0s, Message = its time
  // minus the previous surface time, Tool = result − call. Missing = —.
  let timeText = '';
  if (row.kind === 'user' || row.kind === 'assistant' || row.kind === 'tool') {
    timeText = elapsedMs === null ? '—' : `+${formatElapsed(elapsedMs)}`;
  }

  let tokenText = '';
  if (row.kind === 'assistant' && row.tokens !== null) {
    tokenText = `${formatTokens(row.tokens.input, locale)} / ${formatTokens(row.tokens.output, locale)}`;
  }

  const status = statusText(row, t);

  return (
    <button
      type="button"
      onClick={() => onSelect(row)}
      aria-label={t('trajectory.openRow', { kind: t(KIND_LABEL[row.kind]) })}
      aria-current={selected ? 'true' : undefined}
      data-testid={`trajectory-row-${row.kind}`}
      data-selected={selected ? 'true' : undefined}
      className={`grid h-[38px] w-full grid-cols-[26px_14px_54px_minmax(0,1fr)_56px_104px] items-center gap-2 px-4 text-left transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent/50 ${
        selected
          ? 'bg-accent/10 ring-2 ring-inset ring-accent/40'
          : 'hover:bg-card-hover/60'
      }`}
    >
      <span className="text-right text-micro tabular-nums text-muted">
        {index === null ? '' : `#${index}`}
      </span>
      <ChevronRight aria-hidden className="h-3 w-3 text-muted" />
      <span className={`text-micro font-medium ${KIND_COLOR[row.kind]}`}>
        {t(KIND_LABEL[row.kind])}
      </span>
      <span className="min-w-0 truncate text-caption text-primary">
        {row.kind === 'user' && row.attachments.length > 0 && (
          <span className="mr-1.5 rounded bg-card-hover px-1 py-0.5 text-micro text-secondary">
            {t('trajectory.attachments', { count: row.attachments.length })}
          </span>
        )}
        {row.kind === 'user' && row.steering && (
          <span className="mr-1.5 rounded bg-card-hover px-1 py-0.5 text-micro text-secondary">
            {t('trajectory.steering')}
          </span>
        )}
        {summary}
        {row.kind === 'system' && row.diff && (
          <span className="ml-1.5 rounded bg-card-hover px-1 py-0.5 text-micro text-secondary">
            {t('trajectory.changed')}
          </span>
        )}
        {status && (
          <span className="ml-2 text-micro text-[color:var(--color-error)]">{status}</span>
        )}
      </span>
      <span className="text-right text-micro tabular-nums text-secondary">{timeText}</span>
      <span
        className="truncate text-right text-micro tabular-nums text-secondary"
        title={row.kind === 'assistant' && row.tokens ? t('trajectory.tokensExact', {
          input: row.tokens.input,
          output: row.tokens.output,
          cached: row.tokens.cache_read,
        }) : undefined}
      >
        {tokenText}
      </span>
    </button>
  );
}
