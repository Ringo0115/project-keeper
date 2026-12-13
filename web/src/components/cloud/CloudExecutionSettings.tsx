// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { useEffect, useState } from 'react';
import { CheckCircle2, CloudOff } from 'lucide-react';
import { useT } from '../../i18n/useT';
import {
  cloudErrorInfo,
  getCloudSettings,
  saveCloudSettings,
  testCloudConnection,
  type CloudSettings,
  type CloudTestResult,
} from './cloudApi';

const FIELD =
  'w-full text-body bg-sidebar border border-border rounded-lg px-3 py-2 text-primary placeholder:text-muted focus:outline-none focus:border-accent transition-all duration-150 disabled:opacity-50';

/** Settings → Capabilities → Cloud Execution (M6 T6.1). */
export default function CloudExecutionSettings() {
  const t = useT();
  const [settings, setSettings] = useState<CloudSettings | null>(null);
  const [baseUrl, setBaseUrl] = useState('');
  const [token, setToken] = useState('');
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<CloudTestResult | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    let cancelled = false;
    getCloudSettings()
      .then((value) => {
        if (cancelled) return;
        setSettings(value);
        setBaseUrl(value.base_url);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(cloudErrorInfo(err).message);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  async function save() {
    setSaving(true);
    setError('');
    setSaved(false);
    try {
      const patch: { base_url: string; token?: string } = {
        base_url: baseUrl.trim(),
      };
      if (token.trim()) patch.token = token.trim();
      const value = await saveCloudSettings(patch);
      setSettings(value);
      setBaseUrl(value.base_url);
      setToken('');
      setSaved(true);
      setTestResult(null);
    } catch (err: unknown) {
      setError(cloudErrorInfo(err).message);
    } finally {
      setSaving(false);
    }
  }

  async function test() {
    setTesting(true);
    setTestResult(null);
    try {
      setTestResult(await testCloudConnection());
    } catch (err: unknown) {
      const info = cloudErrorInfo(err);
      setTestResult({ ok: false, code: info.code, message: info.message });
    } finally {
      setTesting(false);
    }
  }

  return (
    <div className="space-y-4" data-testid="cloud-settings">
      <div>
        <label
          htmlFor="cloud-base-url"
          className="mb-1.5 block text-body font-medium text-primary"
        >
          {t('cloud.settings.baseUrl')}
        </label>
        <input
          id="cloud-base-url"
          type="url"
          value={baseUrl}
          onChange={(event) => {
            setBaseUrl(event.target.value);
            setSaved(false);
          }}
          placeholder={t('cloud.settings.baseUrlPlaceholder')}
          className={`${FIELD} font-mono`}
          data-testid="cloud-base-url"
        />
      </div>

      <div>
        <label
          htmlFor="cloud-token"
          className="mb-1.5 block text-body font-medium text-primary"
        >
          {t('cloud.settings.token')}
        </label>
        <input
          id="cloud-token"
          type="password"
          autoComplete="off"
          value={token}
          onChange={(event) => {
            setToken(event.target.value);
            setSaved(false);
          }}
          placeholder={
            settings?.token_set
              ? t('cloud.settings.tokenSaved')
              : t('cloud.settings.tokenPlaceholder')
          }
          className={FIELD}
          data-testid="cloud-token"
        />
        <p className="mt-1.5 text-caption text-secondary">
          {t('cloud.settings.tokenHint')}
        </p>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => void save()}
          disabled={saving}
          className="rounded-lg bg-accent px-3 py-1.5 text-body font-medium text-white transition-opacity hover:opacity-90 disabled:opacity-50"
          data-testid="cloud-save"
        >
          {saving ? t('cloud.settings.saving') : t('cloud.settings.save')}
        </button>
        <button
          type="button"
          onClick={() => void test()}
          disabled={testing || !settings?.configured}
          className="rounded-lg border border-border px-3 py-1.5 text-body text-primary transition-colors hover:bg-sidebar disabled:opacity-50"
          data-testid="cloud-test"
        >
          {testing ? t('cloud.settings.testing') : t('cloud.settings.test')}
        </button>
        {saved && (
          <span className="text-caption text-success-text" role="status">
            {t('cloud.settings.saved')}
          </span>
        )}
        {!settings?.configured && !saved && (
          <span className="text-caption text-secondary">
            {t('cloud.settings.notConfigured')}
          </span>
        )}
      </div>

      {testResult && (
        <p
          role="status"
          data-testid="cloud-test-result"
          className={`flex items-start gap-1.5 text-caption ${
            testResult.ok ? 'text-success-text' : 'text-error'
          }`}
        >
          {testResult.ok ? (
            <CheckCircle2 size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
          ) : (
            <CloudOff size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
          )}
          <span>
            {testResult.ok
              ? t('cloud.settings.testOk')
              : t('cloud.settings.testFail', { message: testResult.message })}
          </span>
        </p>
      )}

      {error && (
        <p className="text-caption text-error" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
