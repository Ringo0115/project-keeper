// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// Context reminder: appears once the session reaches 70% of the model window.
// The three outcomes mirror the composer commands /new, /compact and ignore.
// It is a non-blocking card, not a modal, so typing never stops.

import { useEffect, useState } from 'react';
import { useLocale } from '../i18n/LocaleContext';
import { useT } from '../i18n/useT';
import { formatTokens } from '../budget/format';
import type { SessionStats } from '../types';

const REMIND_AT_PERCENT = 70;
const COMPACT_AT_PERCENT = 90;
// A compaction drops usage; once it is clearly below the reminder again, the
// next crossing should be able to remind once more.
const RESET_BELOW_PERCENT = 65;

function contextUsed(stats: SessionStats): number | undefined {
  return stats.context.projectedTokens ?? stats.context.pressureTokens;
}

export interface ContextReminderProps {
  stats: SessionStats | null;
  sessionId?: string;
  onNewSession?: () => void;
  onCompact?: () => Promise<unknown> | unknown;
}

export default function ContextReminder({
  stats,
  sessionId,
  onNewSession,
  onCompact,
}: ContextReminderProps) {
  const t = useT();
  const { locale } = useLocale();
  const [dismissed, setDismissed] = useState(false);
  const [working, setWorking] = useState(false);
  const [failed, setFailed] = useState(false);

  const used = stats ? contextUsed(stats) : undefined;
  const window = stats?.context.contextWindow ?? 0;
  const percent = used !== undefined && window > 0
    ? Math.round((used / window) * 100)
    : 0;

  useEffect(() => {
    setDismissed(false);
    setWorking(false);
    setFailed(false);
  }, [sessionId]);

  useEffect(() => {
    if (percent < RESET_BELOW_PERCENT) {
      setDismissed(false);
      setFailed(false);
    }
  }, [percent]);

  if (dismissed || (!working && percent < REMIND_AT_PERCENT)) return null;

  const takeNewSession = () => {
    setDismissed(true);
    onNewSession?.();
  };

  const takeCompact = async () => {
    if (!onCompact || working) return;
    setWorking(true);
    setFailed(false);
    try {
      await onCompact();
      setDismissed(true);
    } catch {
      setFailed(true);
    } finally {
      setWorking(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-live="polite"
      data-testid="context-reminder"
      className="fixed bottom-24 right-4 z-50 w-[min(340px,calc(100vw-2rem))] rounded-[var(--r-card)] border border-border bg-card p-3 text-left shadow-[var(--float-shadow)]"
    >
      <p className="m-0 text-body font-medium text-primary">
        {t('chat.context.reminder.title', { percent })}
      </p>
      <p className="mb-2 mt-1 text-caption text-secondary">
        {t('chat.context.reminder.body', {
          threshold: COMPACT_AT_PERCENT,
        })}
      </p>
      <p className="m-0 font-mono text-micro tabular-nums text-muted">
        {formatTokens(used ?? 0, locale)} / {formatTokens(window, locale)}
      </p>
      {failed && (
        <p className="mb-0 mt-1 text-caption text-error">
          {t('chat.context.reminder.failed')}
        </p>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <button
          type="button"
          data-testid="context-reminder-new"
          onClick={takeNewSession}
          className="rounded-[8px] bg-card-hover px-2.5 py-1 text-caption font-medium text-primary hover:bg-border"
        >
          {t('chat.context.reminder.new')}
        </button>
        <button
          type="button"
          data-testid="context-reminder-compact"
          disabled={!onCompact || working}
          onClick={() => void takeCompact()}
          className="rounded-[8px] bg-card-hover px-2.5 py-1 text-caption font-medium text-primary hover:bg-border disabled:opacity-45"
        >
          {working
            ? t('chat.context.reminder.working')
            : t('chat.context.reminder.compact')}
        </button>
        <button
          type="button"
          data-testid="context-reminder-ignore"
          onClick={() => setDismissed(true)}
          className="ml-auto px-1 text-caption text-secondary hover:text-primary"
        >
          {t('chat.context.reminder.ignore')}
        </button>
      </div>
    </div>
  );
}
