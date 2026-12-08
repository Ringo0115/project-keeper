// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// Right-side inspector for one trajectory row. Mirrors dsh's detail pane:
// a tab strip per record kind —
//   text rows   Summary · Preview · Raw
//   tool rows   Summary · Arguments · Result
//   system rows Summary · Prompt · Tools
// — with markdown rendering, a foldable JSON tree for parsed payloads and a
// lightbox for image attachments. Time, duration, step, TTFT and the four
// token buckets stay in Summary.

import { useEffect, useState } from 'react';
import { ChevronRight, X } from 'lucide-react';
import type { FileContent, TrajectoryAttachment, TrajectoryRow } from '../../types';
import { api } from '../../config';
import { useLocale } from '../../i18n/LocaleContext';
import { useT } from '../../i18n/useT';
import type { StringKey } from '../../i18n/strings';
import { formatDuration, formatExactTokens, formatTokens } from '../../lib/statsFormat';
import MarkdownContent from '../MarkdownContent';
import CopyButton from '../CopyButton';
import TrajectoryJSON from './TrajectoryJSON';
import { parseJSONPayload } from './parsePayload';

const KIND_LABEL: Record<TrajectoryRow['kind'], StringKey> = {
  user: 'trajectory.kind.user',
  assistant: 'trajectory.kind.assistant',
  tool: 'trajectory.kind.tool',
  compaction: 'trajectory.kind.compaction',
  note: 'trajectory.kind.note',
  system: 'trajectory.kind.system',
  context: 'trajectory.kind.context',
};

type TabId = 'summary' | 'preview' | 'raw' | 'args' | 'result' | 'prompt' | 'tools';

const TAB_LABEL: Record<TabId, StringKey> = {
  summary: 'trajectory.tab.summary',
  preview: 'trajectory.tab.preview',
  raw: 'trajectory.tab.raw',
  args: 'trajectory.tab.args',
  result: 'trajectory.tab.result',
  prompt: 'trajectory.tab.prompt',
  tools: 'trajectory.tab.tools',
};

function tabsFor(row: TrajectoryRow): TabId[] {
  if (row.kind === 'tool') return ['summary', 'args', 'result'];
  if (row.kind === 'system') return ['summary', 'prompt', 'tools'];
  return ['summary', 'preview', 'raw'];
}

/** The row's primary human-readable text (markdown for most kinds). */
function mainText(row: TrajectoryRow): string {
  switch (row.kind) {
    case 'compaction':
      return row.summary;
    case 'tool':
      return '';
    default:
      return row.text;
  }
}

/** Raw view: assistants keep thinking before the answer, like the model read it. */
function rawText(row: TrajectoryRow): string {
  if (row.kind === 'assistant' && row.reasoning && row.text) {
    return `${row.reasoning}\n\n---\n\n${row.text}`;
  }
  if (row.kind === 'assistant' && row.reasoning) return row.reasoning;
  return mainText(row);
}

function fileLabel(path: string): string {
  const parts = path.split(/[\\/]/);
  return parts[parts.length - 1] || path;
}

function AttachmentRow({
  projectId,
  attachment,
  onPreview,
}: {
  projectId: string;
  attachment: TrajectoryAttachment;
  onPreview: (src: string) => void;
}) {
  const t = useT();
  const [src, setSrc] = useState<string | null>(null);
  const isImage = attachment.mime.startsWith('image/');
  // Local desktop attachments live outside the workspace; the files route
  // refuses them, so show the name without a thumbnail.
  const previewable = isImage && !attachment.local;

  useEffect(() => {
    if (!previewable) return;
    let cancelled = false;
    api<FileContent>(
      `/api/v2/projects/${encodeURIComponent(projectId)}/files/content?path=${encodeURIComponent(attachment.path)}`,
    )
      .then((data) => {
        if (cancelled || data.type !== 'image' || typeof data.content !== 'string') return;
        setSrc(`data:${data.mime || attachment.mime};base64,${data.content}`);
      })
      .catch(() => {
        // A missing/denied file simply keeps the name-only card.
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, attachment.path, attachment.mime, previewable]);

  const name = fileLabel(attachment.path);
  const ext = (name.split('.').pop() || '').toUpperCase().slice(0, 4);

  return (
    <li className="flex items-center gap-2" data-testid="trajectory-attachment">
      {previewable && src ? (
        <button
          type="button"
          onClick={() => onPreview(src)}
          title={t('trajectory.lightbox')}
          aria-label={t('trajectory.lightbox')}
          className="shrink-0 rounded border border-border transition-opacity hover:opacity-80 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/50"
        >
          <img src={src} alt={name} className="h-14 w-14 rounded object-cover" />
        </button>
      ) : (
        <div className="grid h-14 w-14 shrink-0 place-items-center rounded border border-border text-micro font-medium text-muted">
          {previewable ? '…' : ext || 'FILE'}
        </div>
      )}
      <div className="min-w-0">
        <p className="truncate text-micro text-primary" title={attachment.path}>{name}</p>
        <p className="truncate text-micro text-muted">
          {attachment.mime} · {attachment.size_label}
          {attachment.local ? ` · ${t('trajectory.localFile')}` : ''}
        </p>
      </div>
    </li>
  );
}

function Section({ title, text }: { title: string; text: string }) {
  const t = useT();
  return (
    <section className="space-y-1">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-micro font-medium text-muted">{title}</h3>
        <CopyButton text={text} ariaLabel={t('trajectory.copySection', { title })} />
      </div>
      <pre className="max-h-[420px] overflow-auto whitespace-pre-wrap break-words rounded-md bg-code-surface p-2 text-caption text-primary">
        {text || t('trajectory.emptyText')}
      </pre>
    </section>
  );
}

/** A payload section: JSON tree when the text parses, raw text otherwise. */
function Payload({ title, text }: { title: string; text: string }) {
  const t = useT();
  const parsed = parseJSONPayload(text);
  return (
    <section className="space-y-1">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-micro font-medium text-muted">{title}</h3>
        <CopyButton text={text} ariaLabel={t('trajectory.copySection', { title })} />
      </div>
      {parsed !== undefined ? (
        <div className="max-h-[420px] overflow-auto">
          <TrajectoryJSON value={parsed} />
        </div>
      ) : (
        <pre className="max-h-[420px] overflow-auto whitespace-pre-wrap break-words rounded-md bg-code-surface p-2 text-caption text-primary">
          {text || t('trajectory.emptyText')}
        </pre>
      )}
    </section>
  );
}

function MarkdownTab({ text, reasoning }: { text: string; reasoning?: string }) {
  const t = useT();
  return (
    <div className="space-y-2">
      {reasoning && (
        <details className="rounded-md border border-border/60 bg-card-hover/40 px-2 py-1">
          <summary className="flex cursor-pointer items-center gap-1 text-micro font-medium text-secondary">
            <ChevronRight aria-hidden className="h-3 w-3" />
            {t('trajectory.thinking')}
          </summary>
          <div className="mt-1 text-caption text-secondary">
            <MarkdownContent content={reasoning} />
          </div>
        </details>
      )}
      {text ? (
        <div className="text-caption text-primary">
          <MarkdownContent content={text} />
        </div>
      ) : (
        <p className="text-caption text-muted">{t('trajectory.emptyText')}</p>
      )}
    </div>
  );
}

function statusLabel(row: TrajectoryRow, t: ReturnType<typeof useT>): string | null {
  if (row.kind === 'assistant') {
    if (row.status === 'running') return t('trajectory.status.running');
    if (row.status !== 'ok') return t('trajectory.status.failed');
    return t('trajectory.status.ok');
  }
  if (row.kind === 'tool') {
    if (row.status === 'running') return t('trajectory.status.running');
    if (row.ok === false) return t('trajectory.status.failed');
    if (row.ok === true) return t('trajectory.status.ok');
  }
  if (row.kind === 'compaction' && row.degraded) return t('trajectory.status.degraded');
  return null;
}

interface TrajectoryInspectorProps {
  row: TrajectoryRow;
  projectId: string;
  onClose: () => void;
}

export default function TrajectoryInspector({ row, projectId, onClose }: TrajectoryInspectorProps) {
  const t = useT();
  const { locale } = useLocale();
  const [tab, setTab] = useState<TabId>('summary');
  const [lightbox, setLightbox] = useState<string | null>(null);
  const tabs = tabsFor(row);

  const clock = row.at === null
    ? ''
    : new Date(row.at * 1000).toLocaleString(locale === 'zh' ? 'zh-CN' : 'en-US');
  const status = statusLabel(row, t);
  const duration = row.kind === 'assistant' || row.kind === 'tool' ? row.duration_ms : null;
  const step = row.kind === 'assistant' || row.kind === 'tool' ? row.step : null;
  const ttft = row.kind === 'assistant' ? row.ttft_ms : null;
  const tokens = row.kind === 'assistant' ? row.tokens : null;

  const title = row.kind === 'tool'
    ? (row.name || row.call_id || t('trajectory.kind.tool'))
    : t(KIND_LABEL[row.kind]);

  useEffect(() => {
    if (!lightbox) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setLightbox(null);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [lightbox]);

  const summary = (
    <div className="space-y-3">
      <dl className="grid grid-cols-[58px_minmax(0,1fr)] gap-x-2 gap-y-1 text-micro">
        {clock && (
          <>
            <dt className="text-muted">{t('trajectory.time')}</dt>
            <dd className="text-primary">{clock}</dd>
          </>
        )}
        {duration !== null && (
          <>
            <dt className="text-muted">{t('trajectory.elapsed')}</dt>
            <dd className="tabular-nums text-primary">{formatDuration(duration)}</dd>
          </>
        )}
        {step !== null && (
          <>
            <dt className="text-muted">{t('trajectory.step')}</dt>
            <dd className="tabular-nums text-primary">{step}</dd>
          </>
        )}
        {ttft !== null && (
          <>
            <dt className="text-muted">{t('trajectory.ttft')}</dt>
            <dd className="tabular-nums text-primary">{formatDuration(ttft)}</dd>
          </>
        )}
        {status && (
          <>
            <dt className="text-muted">{t('trajectory.statusLabel')}</dt>
            <dd className={row.kind === 'tool' && row.ok === false
              ? 'text-[color:var(--color-error)]'
              : 'text-primary'}
            >
              {status}
            </dd>
          </>
        )}
      </dl>

      {tokens && (
        <section className="space-y-1">
          <h3 className="text-micro font-medium text-muted">{t('trajectory.usage')}</h3>
          <dl className="grid grid-cols-[58px_minmax(0,1fr)] gap-x-2 gap-y-1 text-micro">
            {([
              ['trajectory.tokens.input', tokens.input],
              ['trajectory.tokens.output', tokens.output],
              ['trajectory.tokens.cacheRead', tokens.cache_read],
              ['trajectory.tokens.cacheWrite', tokens.cache_write],
            ] as const).map(([key, value]) => (
              <div key={key} className="contents">
                <dt className="text-muted">{t(key)}</dt>
                <dd
                  className="tabular-nums text-primary"
                  title={formatExactTokens(value, locale)}
                >
                  {formatTokens(value, locale)}
                </dd>
              </div>
            ))}
          </dl>
        </section>
      )}

      {row.kind === 'user' && row.attachments.length > 0 && (
        <section className="space-y-1">
          <h3 className="text-micro font-medium text-muted">{t('trajectory.attachmentsTitle')}</h3>
          <ul className="space-y-2">
            {row.attachments.map((attachment) => (
              <AttachmentRow
                key={`${attachment.path}-${attachment.mime}`}
                projectId={projectId}
                attachment={attachment}
                onPreview={setLightbox}
              />
            ))}
          </ul>
        </section>
      )}

      {row.kind === 'system' && row.diff && (
        <section className="space-y-1">
          <h3 className="text-micro font-medium text-muted">{t('trajectory.changes')}</h3>
          {row.diff.removed_tools.length > 0 && (
            <p className="break-words text-micro text-[color:var(--color-error)]">
              - {t('trajectory.removedTools')}: {row.diff.removed_tools.join(', ')}
            </p>
          )}
          {row.diff.added_tools.length > 0 && (
            <p className="break-words text-micro text-[color:var(--color-success)]">
              + {t('trajectory.addedTools')}: {row.diff.added_tools.join(', ')}
            </p>
          )}
          {(row.diff.removed.length > 0 || row.diff.added.length > 0) && (
            <div className="max-h-[360px] overflow-auto rounded-md bg-code-surface p-2 text-caption">
              {row.diff.removed.map((line, index) => (
                <div
                  key={`removed-${index}`}
                  className="whitespace-pre-wrap break-words text-[color:var(--color-error)]"
                >
                  - {line}
                </div>
              ))}
              {row.diff.added.map((line, index) => (
                <div
                  key={`added-${index}`}
                  className="whitespace-pre-wrap break-words text-[color:var(--color-success)]"
                >
                  + {line}
                </div>
              ))}
            </div>
          )}
        </section>
      )}
    </div>
  );

  let content;
  switch (tab) {
    case 'preview':
      content = (
        <MarkdownTab
          text={mainText(row)}
          reasoning={row.kind === 'assistant' ? row.reasoning : undefined}
        />
      );
      break;
    case 'raw':
      content = <Section title={t('trajectory.text')} text={rawText(row)} />;
      break;
    case 'args':
      content = row.kind === 'tool'
        ? <Payload title={t('trajectory.args')} text={row.args_raw || JSON.stringify(row.args, null, 2)} />
        : summary;
      break;
    case 'result':
      content = row.kind === 'tool'
        ? <Payload title={t('trajectory.result')} text={row.result} />
        : summary;
      break;
    case 'prompt':
      content = row.kind === 'system'
        ? <Section title={t('trajectory.kind.system')} text={row.text} />
        : summary;
      break;
    case 'tools':
      content = row.kind === 'system'
        ? (
          <section className="space-y-1">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-micro font-medium text-muted">
                {t('trajectory.tools')} ({row.tools.length})
              </h3>
              <CopyButton
                text={row.tools.join('\n')}
                ariaLabel={t('trajectory.copySection', { title: t('trajectory.tools') })}
              />
            </div>
            <p className="break-words text-caption text-secondary">
              {row.tools.length > 0 ? row.tools.join(', ') : t('trajectory.noTools')}
            </p>
          </section>
        )
        : summary;
      break;
    default:
      content = summary;
  }

  return (
    <aside
      data-testid="trajectory-inspector"
      className="absolute inset-y-0 right-0 z-20 flex w-[min(380px,100%)] flex-col border-l border-border bg-card shadow-xl md:static md:z-auto md:w-[340px] md:shrink-0 md:shadow-none"
    >
      <header className="flex shrink-0 items-start gap-2 border-b border-border px-3 py-2">
        <div className="min-w-0 flex-1">
          <p className="text-micro text-secondary">{t(KIND_LABEL[row.kind])}</p>
          <h2 className="truncate text-caption font-semibold text-primary" title={title}>{title}</h2>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label={t('trajectory.close')}
          title={t('trajectory.close')}
          data-testid="trajectory-inspector-close"
          className="grid h-6 w-6 shrink-0 place-items-center rounded-md text-secondary transition-colors hover:bg-card-hover hover:text-primary focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/50"
        >
          <X size={14} aria-hidden />
        </button>
      </header>

      <div
        role="tablist"
        aria-label={t('trajectory.tablist')}
        data-testid="trajectory-inspector-tabs"
        className="flex shrink-0 gap-0.5 border-b border-border px-2 py-1"
      >
        {tabs.map((id) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={tab === id}
            data-testid={`trajectory-inspector-tab-${id}`}
            onClick={() => setTab(id)}
            className={`h-6 rounded-md px-2 text-micro font-medium transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/50 ${
              tab === id
                ? 'bg-accent/10 text-accent'
                : 'text-secondary hover:bg-card-hover hover:text-primary'
            }`}
          >
            {t(TAB_LABEL[id])}
          </button>
        ))}
      </div>

      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto px-3 py-3">
        {content}
      </div>

      {lightbox && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={t('trajectory.lightbox')}
          data-testid="trajectory-lightbox"
          onClick={() => setLightbox(null)}
          className="fixed inset-0 z-50 grid cursor-zoom-out place-items-center bg-black/75 p-6"
        >
          <img
            src={lightbox}
            alt={t('trajectory.lightbox')}
            className="max-h-full max-w-full rounded-lg shadow-2xl"
          />
        </div>
      )}
    </aside>
  );
}
