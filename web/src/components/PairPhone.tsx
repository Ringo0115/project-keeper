// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { useState, useEffect, useCallback } from 'react';
import { QRCodeSVG } from 'qrcode.react';
import { api, ApiError } from '../config';
import { useT } from '../i18n/useT';
import {
  Smartphone,
  RefreshCw,
  Wifi,
  ExternalLink,
  ShieldCheck,
  LinkIcon,
} from 'lucide-react';

interface RemoteAccessStatus {
  installed: boolean;
  running: boolean;
  needs_login: boolean;
  dns_name: string | null;
  url: string | null;
  serve_enabled: boolean;
  port: number;
  error: string | null;
}

const DOWNLOAD_URL = 'https://tailscale.com/download';

export default function PairPhone() {
  const t = useT();
  const [status, setStatus] = useState<RemoteAccessStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const result = await api<RemoteAccessStatus>('/api/v2/network/remote-access');
      setStatus(result);
    } catch (err) {
      setStatus(null);
      // The generic message is translated at render time: `useT()` returns a
      // new function every render, so depending on it here would make this
      // callback (and the effect below) fire in a loop.
      setError(err instanceof ApiError ? err.detail : null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  async function enable() {
    setBusy(true);
    setError(null);
    try {
      const result = await api<RemoteAccessStatus>(
        '/api/v2/network/remote-access/serve',
        { method: 'POST' },
      );
      setStatus(result);
    } catch (err) {
      setError(
        err instanceof ApiError ? err.detail : t('pairPhone.remote.enableFailed'),
      );
    } finally {
      setBusy(false);
    }
  }

  const ready = Boolean(
    status?.installed && status.running && status.serve_enabled && status.url,
  );

  function retryButton() {
    return (
      <button
        onClick={() => void refresh()}
        disabled={loading}
        className="inline-flex items-center gap-2 bg-accent text-white text-caption font-medium rounded-lg px-4 py-2 hover:bg-accent/90 disabled:opacity-50 transition-all duration-150 max-md:w-full max-md:min-h-[44px] max-md:justify-center"
      >
        {loading ? (
          <RefreshCw className="w-3.5 h-3.5 animate-spin" />
        ) : (
          <RefreshCw className="w-3.5 h-3.5" />
        )}
        {t('pairPhone.remote.refresh')}
      </button>
    );
  }

  function steps(items: string[]) {
    return (
      <ol className="space-y-3">
        {items.map((step, i) => (
          <li key={i} className="flex items-start gap-3">
            <span className="flex-shrink-0 w-5 h-5 rounded-full bg-accent/15 text-accent text-caption font-semibold flex items-center justify-center mt-0.5">
              {i + 1}
            </span>
            <span className="text-body text-secondary">{step}</span>
          </li>
        ))}
      </ol>
    );
  }

  return (
    <div>
      {/* ---- Section header ---- */}
      <div className="flex items-center gap-2.5 mb-5">
        <div className="w-8 h-8 rounded-lg bg-accent/10 flex items-center justify-center">
          <Wifi className="w-4 h-4 text-accent" />
        </div>
        <div>
          <h3 className="text-body font-semibold text-primary">
            {t('pairPhone.remote.header')}
          </h3>
          <p className="text-caption text-secondary">
            {t('pairPhone.remote.subhead')}
          </p>
        </div>
      </div>

      <div className="surface-float-static overflow-hidden">
        {loading && !status ? (
          <div className="p-6 flex items-center justify-center gap-3">
            <RefreshCw className="w-4 h-4 text-secondary animate-spin" />
            <span className="text-body text-secondary">
              {t('pairPhone.remote.detecting')}
            </span>
          </div>
        ) : ready && status?.url ? (
          <div className="flex max-md:flex-col">
            {/* Left: instructions */}
            <div className="flex-1 p-6 flex flex-col justify-center">
              <h4 className="text-title font-semibold text-primary mb-4">
                {t('pairPhone.remote.readyTitle')}
              </h4>
              {steps([
                t('pairPhone.remote.step1'),
                t('pairPhone.remote.step2'),
                t('pairPhone.remote.step3'),
              ])}

              <div className="flex items-start gap-2 mt-5 pt-4 border-t border-border">
                <ShieldCheck className="w-3.5 h-3.5 text-secondary mt-0.5 flex-shrink-0" />
                <p className="text-caption text-secondary">
                  {t('pairPhone.remote.securityNote')}
                </p>
              </div>

              <div className="flex items-center gap-3 mt-3">
                <button
                  onClick={() => void refresh()}
                  disabled={loading}
                  className="flex items-center gap-1.5 text-caption text-accent hover:text-accent/80 transition-colors"
                >
                  <RefreshCw className="w-3 h-3" />
                  {t('pairPhone.remote.refresh')}
                </button>
              </div>
            </div>

            {/* Right: QR code */}
            <div className="flex-shrink-0 p-6 flex flex-col items-center justify-center border-l border-border bg-[var(--bg-primary,#111)] max-md:border-l-0 max-md:border-t">
              <div className="bg-qr-surface p-3 rounded-[var(--r-card)] shadow-lg shadow-black/20 max-md:max-w-full">
                <QRCodeSVG
                  value={status.url}
                  size={176}
                  level="M"
                  bgColor="#ffffff"
                  fgColor="#000000"
                  className="max-md:w-full max-md:h-auto"
                />
              </div>
              <p className="text-caption text-secondary mt-3 font-mono select-all text-center">
                {status.url}
              </p>
            </div>
          </div>
        ) : (
          <div className="p-6 flex max-md:flex-col items-start gap-5">
            <div className="flex-shrink-0 w-24 h-24 rounded-[var(--r-card)] bg-accent/5 border border-accent/10 flex flex-col items-center justify-center gap-1.5">
              {status?.installed ? (
                <Smartphone className="w-8 h-8 text-accent/40" />
              ) : (
                <Wifi className="w-8 h-8 text-accent/40" />
              )}
              <span className="type-label text-secondary">Tailscale</span>
            </div>

            <div className="flex-1 min-w-0">
              {status && !status.installed ? (
                <>
                  <h4 className="text-body font-semibold text-primary mb-1">
                    {t('pairPhone.remote.notInstalledTitle')}
                  </h4>
                  <p className="text-caption text-secondary mb-3">
                    {t('pairPhone.remote.notInstalledBody')}
                  </p>
                  {steps([
                    t('pairPhone.remote.installComputer'),
                    t('pairPhone.remote.installPhone'),
                  ])}
                  <div className="flex flex-wrap items-center gap-3 mt-4">
                    <a
                      href={DOWNLOAD_URL}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-2 bg-accent text-white text-caption font-medium rounded-lg px-4 py-2 hover:bg-accent/90 transition-all duration-150"
                    >
                      <ExternalLink className="w-3.5 h-3.5" />
                      {t('pairPhone.remote.download')}
                    </a>
                    {retryButton()}
                  </div>
                </>
              ) : status && !status.running ? (
                <>
                  <h4 className="text-body font-semibold text-primary mb-1">
                    {status.needs_login
                      ? t('pairPhone.remote.needsLoginTitle')
                      : t('pairPhone.remote.notRunningTitle')}
                  </h4>
                  <p className="text-caption text-secondary mb-3">
                    {status.needs_login
                      ? t('pairPhone.remote.needsLoginBody')
                      : t('pairPhone.remote.notRunningBody')}
                  </p>
                  {status.error && (
                    <div className="text-caption text-error bg-error/5 border border-error/15 rounded-lg px-3 py-2 mb-3">
                      {status.error}
                    </div>
                  )}
                  <div className="mt-4">
                    {retryButton()}
                  </div>
                </>
              ) : status && !status.serve_enabled ? (
                <>
                  <h4 className="text-body font-semibold text-primary mb-1">
                    {t('pairPhone.remote.notEnabledTitle')}
                  </h4>
                  <p className="text-caption text-secondary mb-3">
                    {t('pairPhone.remote.notEnabledBody', {
                      host: status.dns_name ?? '',
                    })}
                  </p>
                  {steps([
                    t('pairPhone.remote.installPhone'),
                    t('pairPhone.remote.enableStep'),
                  ])}
                  <div className="flex flex-wrap items-center gap-3 mt-4">
                    <button
                      onClick={() => void enable()}
                      disabled={busy}
                      className="inline-flex items-center gap-2 bg-accent text-white text-caption font-medium rounded-lg px-4 py-2 hover:bg-accent/90 disabled:opacity-50 transition-all duration-150 max-md:w-full max-md:min-h-[44px] max-md:justify-center"
                    >
                      {busy ? (
                        <RefreshCw className="w-3.5 h-3.5 animate-spin" />
                      ) : (
                        <LinkIcon className="w-3.5 h-3.5" />
                      )}
                      {busy
                        ? t('pairPhone.remote.enabling')
                        : t('pairPhone.remote.enable')}
                    </button>
                    {retryButton()}
                  </div>
                  <p className="text-caption text-secondary mt-3">
                    {t('pairPhone.remote.httpsHint')}
                  </p>
                </>
              ) : (
                <>
                  <h4 className="text-body font-semibold text-primary mb-1">
                    {t('pairPhone.remote.detectFailed')}
                  </h4>
                  <p className="text-caption text-secondary mb-3">
                    {error ?? status?.error ?? t('pairPhone.remote.detectFailed')}
                  </p>
                  <div className="mt-4">
                    {retryButton()}
                  </div>
                </>
              )}

              {error && status?.installed && status.running && (
                <div className="text-caption text-error bg-error/5 border border-error/15 rounded-lg px-3 py-2 mt-3">
                  {error}
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      {ready && (
        <p className="mt-2 text-caption text-secondary">
          {t('pairPhone.remote.disableHint')}
        </p>
      )}
    </div>
  );
}
