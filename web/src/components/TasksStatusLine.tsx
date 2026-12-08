// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { ChevronRight, Clock, Play } from 'lucide-react';
import { useT } from '../i18n/useT';

interface TasksStatusLineProps {
  /** Queue items running now. */
  running: number;
  /** Queue items waiting their turn. */
  queued: number;
  /** Open the Tasks page. */
  onOpen: () => void;
  /**
   * Where it sits (spec 137, the folder shell):
   * - `row` (default): one rounded row in the project column, between the
   *   state row and the sessions. It fills like a chosen row while the Tasks
   *   page is open (`selected`).
   * - `band`: the phone, which has no column: a full-width line under the
   *   compact header.
   */
  variant?: 'row' | 'band';
  /** The Tasks page is open (row variant): the line shows as the chosen row. */
  selected?: boolean;
}

/**
 * The project's status line — spec 137: the ONLY way into the Tasks page now
 * that the tab bar is gone. It always renders:
 *
 * - something running or queued: `▶ N running · M queued · Tasks ›`.
 * - nothing at all: a quiet teaching line pointing at the queue, so the queue
 *   stays reachable and the tour has something to anchor on.
 *
 * Click → the Tasks page (its only pane is the queue).
 */
export default function TasksStatusLine({
  running,
  queued,
  onOpen,
  variant = 'row',
  selected = false,
}: TasksStatusLineProps) {
  const row = variant === 'row';
  const t = useT();
  const busy = running + queued > 0;
  const empty = !busy;
  const state = empty ? 'empty' : 'busy';

  const dot = (
    <span className="text-muted" aria-hidden="true">
      ·
    </span>
  );

  // The facts, in order, as translated text — rendered as spans below and
  // joined for the column row's `title` (the row truncates; the tooltip
  // carries everything).
  const facts: { key: string; text: string; icon?: 'play' }[] = [];
  if (running > 0) facts.push({ key: 'running', text: t('statusLine.running', { n: running }), icon: 'play' });
  if (queued > 0) facts.push({ key: 'queued', text: t('statusLine.queued', { n: queued }) });

  // Only the LAST fact may shrink, so a line that does not fit ends in an
  // ellipsis instead of being clipped mid-word.
  const factNodes = facts.flatMap((f, i) => {
    const last = i === facts.length - 1;
    const node = (
      <span key={f.key} className={`flex items-center gap-1.5 ${last ? 'min-w-0' : 'shrink-0'}`}>
        {f.icon === 'play' && <Play size={11} aria-hidden="true" className="shrink-0 text-success" fill="currentColor" />}
        <span className="min-w-0 truncate text-primary">{f.text}</span>
      </span>
    );
    return i === 0 ? [node] : [<span key={`dot-${i}`}>{dot}</span>, node];
  });

  if (row) {
    // The facts: ONE line, then the chevron; anything that does not fit ends
    // in an ellipsis and the facts are the tooltip. Nothing queued: a quiet
    // teaching line. A chip on the chrome (design pass D, index.css
    // .chrome-chip): a translucent white fill and a .5px ring, so the queue
    // reads as its own group on the tinted column without a line; while
    // Tasks is open an accent ring marks it chosen.
    const title = empty
      ? t('statusLine.teach.title')
      : facts.map((f) => f.text).join(' · ');
    return (
      <button
        type="button"
        onClick={() => onOpen()}
        aria-current={selected ? 'page' : undefined}
        title={title}
        data-testid="trigger-summary"
        data-tour="status-line"
        data-state={state}
        className={`mx-2 mt-1.5 mb-1 flex min-w-0 items-center gap-2 chrome-chip px-2 py-[7px] text-left text-caption text-secondary whitespace-nowrap focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/50 ${
          selected ? 'ring-1 ring-accent/45' : ''
        }`}
      >
        {empty ? (
          <>
            <Clock size={13} aria-hidden="true" className="shrink-0 text-muted" />
            <span className="min-w-0 flex-1 truncate text-secondary" data-testid="status-line-teach">
              {t('statusLine.teach.title')}
            </span>
            <ChevronRight size={13} aria-hidden="true" className="shrink-0 text-muted" />
          </>
        ) : (
          <>
            <span className="flex min-w-0 flex-1 items-center gap-2 overflow-hidden">{factNodes}</span>
            <ChevronRight size={13} aria-hidden="true" className="shrink-0 text-muted" />
          </>
        )}
      </button>
    );
  }

  const content = empty ? (
    <>
      <Clock size={13} aria-hidden="true" className="shrink-0 text-muted" />
      <span className="min-w-0 truncate text-secondary" data-testid="status-line-teach">
        {t('statusLine.teach.title')}
      </span>
    </>
  ) : (
    factNodes
  );

  return (
    <div className="border-y border-border">
      <button
        type="button"
        onClick={() => onOpen()}
        data-testid="trigger-summary"
        data-tour="status-line"
        data-state={state}
        className="flex w-full min-w-0 items-center gap-2 px-6 py-1.5 text-left text-caption text-secondary transition-colors duration-100 hover:bg-sidebar/50 max-md:min-h-[44px] max-md:px-4"
      >
        {content}
        <span className="ml-auto flex shrink-0 items-center gap-1 pl-2 text-secondary">
          {t('projectDetail.tab.queue')}
          <ChevronRight size={13} aria-hidden="true" className="shrink-0" />
        </span>
      </button>
    </div>
  );
}
