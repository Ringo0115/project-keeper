// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { AlertTriangle, Cloud, Loader2, Settings2 } from 'lucide-react';
import { useT } from '../../i18n/useT';
import type { CloudErrorInfo, CloudPreflight } from './cloudApi';

interface CloudDispatchCardProps {
  text: string;
  title: string;
  acceptance: string;
  preflight: CloudPreflight | null;
  loading: boolean;
  busy: boolean;
  error: CloudErrorInfo | null;
  hasAttachments?: boolean;
  onTitleChange: (value: string) => void;
  onAcceptanceChange: (value: string) => void;
  onCancel: () => void;
  onConfirm: () => void;
}

const FIELD =
  'w-full text-body bg-sidebar border border-border rounded-lg px-3 py-2 text-primary placeholder:text-muted focus:outline-none focus:border-accent transition-all duration-150';

function openCloudSettings() {
  window.dispatchEvent(
    new CustomEvent('open-global-settings', { detail: { section: 'cloud' } }),
  );
}

/** The confirmation card shown before a cloud task is submitted (M6 T6.2). */
export default function CloudDispatchCard({
  text,
  title,
  acceptance,
  preflight,
  loading,
  busy,
  error,
  hasAttachments = false,
  onTitleChange,
  onAcceptanceChange,
  onCancel,
  onConfirm,
}: CloudDispatchCardProps) {
  const t = useT();
  const blocked = Boolean(preflight?.blocked);
  const notConfigured = error?.code === 'CLOUD_NOT_CONFIGURED';

  return (
    <article
      data-testid="cloud-dispatch-card"
      className="surface-float-static rounded-[14px] border border-accent/25 bg-card px-4 py-3"
    >
      <header className="flex items-center gap-2.5">
        <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-accent/10 text-accent">
          <Cloud size={15} aria-hidden="true" />
        </span>
        <div className="min-w-0">
          <div className="type-label text-accent-text">{t('cloud.dispatch.kicker')}</div>
          <div className="text-caption text-secondary">
            {new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
          </div>
        </div>
        <span className="ml-auto inline-flex items-center gap-1.5 rounded-full border border-border px-2.5 py-0.5 text-caption text-secondary">
          {loading ? (
            <Loader2 size={12} className="animate-spin" aria-hidden="true" />
          ) : (
            <span className="h-1.5 w-1.5 rounded-full bg-warning" aria-hidden="true" />
          )}
          {t('cloud.dispatch.kicker')}
        </span>
      </header>

      <label className="mt-3 block text-caption font-medium text-secondary" htmlFor="cloud-dispatch-title">
        {t('cloud.dispatch.title')}
      </label>
      <input
        id="cloud-dispatch-title"
        value={title}
        onChange={(event) => onTitleChange(event.target.value)}
        className={`${FIELD} mt-1 font-medium`}
        data-testid="cloud-dispatch-title"
      />

      <div className="mt-3 space-y-2 rounded-lg bg-sidebar/60 px-3 py-2.5">
        <div>
          <div className="text-caption font-medium text-secondary">{t('cloud.dispatch.goal')}</div>
          <p className="mt-0.5 whitespace-pre-wrap text-body text-primary" data-testid="cloud-dispatch-goal">
            {text}
          </p>
        </div>
        <div>
          <label
            className="text-caption font-medium text-secondary"
            htmlFor="cloud-dispatch-acceptance"
          >
            {t('cloud.dispatch.acceptance')}
          </label>
          <textarea
            id="cloud-dispatch-acceptance"
            rows={2}
            value={acceptance}
            onChange={(event) => onAcceptanceChange(event.target.value)}
            placeholder={t('cloud.dispatch.acceptancePlaceholder')}
            className={`${FIELD} mt-1 resize-y`}
            data-testid="cloud-dispatch-acceptance"
          />
        </div>
        <div>
          <div className="text-caption font-medium text-secondary">{t('cloud.dispatch.repo')}</div>
          <p className="mt-0.5 font-mono text-caption text-primary" data-testid="cloud-dispatch-repo">
            {preflight?.remote_url
              ? `${preflight.remote_url} · ${preflight.base_branch ?? '—'}`
              : '—'}
          </p>
        </div>
      </div>

      {hasAttachments && (
        <p className="mt-2 flex items-start gap-1.5 text-caption text-warning-text">
          <AlertTriangle size={13} className="mt-0.5 shrink-0" aria-hidden="true" />
          {t('cloud.dispatch.attachmentsSkipped')}
        </p>
      )}
      {preflight?.warnings.map((warning) => (
        <p
          key={warning.code}
          data-testid="cloud-dispatch-warning"
          className="mt-2 flex items-start gap-1.5 text-caption text-warning-text"
        >
          <AlertTriangle size={13} className="mt-0.5 shrink-0" aria-hidden="true" />
          {warning.message}
        </p>
      ))}
      {blocked && (
        <div
          data-testid="cloud-dispatch-blocked"
          className="mt-2 rounded-lg border border-error/30 bg-error/5 px-3 py-2 text-caption text-error"
        >
          <p className="font-medium">{t('cloud.dispatch.blocked')}</p>
          {preflight?.blockers.map((blocker) => (
            <p key={blocker.code}>{blocker.message}</p>
          ))}
        </div>
      )}
      {error && (
        <p
          data-testid="cloud-dispatch-error"
          className="mt-2 flex items-center gap-1.5 text-caption text-error"
          role="alert"
        >
          {t('cloud.dispatch.failed', { message: error.message })}
          {notConfigured && (
            <button
              type="button"
              onClick={openCloudSettings}
              className="inline-flex items-center gap-1 underline hover:no-underline"
            >
              <Settings2 size={12} aria-hidden="true" />
              {t('cloud.settings.openSettings')}
            </button>
          )}
        </p>
      )}

      <div className="mt-3 flex items-center gap-2">
        <button
          type="button"
          onClick={onCancel}
          className="rounded-lg border border-border px-3 py-1.5 text-body text-secondary transition-colors hover:bg-sidebar hover:text-primary"
          data-testid="cloud-dispatch-cancel"
        >
          {t('cloud.dispatch.cancel')}
        </button>
        <span className="flex-1" aria-hidden="true" />
        <button
          type="button"
          onClick={onConfirm}
          disabled={loading || busy || blocked || !preflight}
          className="rounded-lg bg-accent px-3.5 py-1.5 text-body font-medium text-white transition-opacity hover:opacity-90 disabled:opacity-50"
          data-testid="cloud-dispatch-confirm"
        >
          {busy ? t('cloud.dispatch.confirming') : t('cloud.dispatch.confirm')}
        </button>
      </div>
    </article>
  );
}
