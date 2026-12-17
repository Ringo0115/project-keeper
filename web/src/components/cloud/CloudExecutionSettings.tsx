// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { useEffect, useState, type ChangeEvent } from 'react';
import { CheckCircle2, CloudOff } from 'lucide-react';
import { useT } from '../../i18n/useT';
import {
  cloudErrorInfo,
  getCloudDeployJob,
  getCloudModelConfig,
  getCloudSettings,
  saveCloudModelConfig,
  saveCloudSettings,
  startCloudDeploy,
  testCloudConnection,
  testCloudModelConfig,
  type CloudDeployJob,
  type CloudDeployPayload,
  type CloudModelConfig,
  type CloudModelConfigPatch,
  type CloudModelConfigTestResult,
  type CloudSettings,
  type CloudTestResult,
} from './cloudApi';

const FIELD =
  'w-full text-body bg-sidebar border border-border rounded-lg px-3 py-2 text-primary placeholder:text-muted focus:outline-none focus:border-accent transition-all duration-150 disabled:opacity-50';

const PROVIDERS = [
  { value: 'openai', label: 'OpenAI Chat Completions (openai)' },
  { value: 'openai-responses', label: 'OpenAI Responses (openai-responses)' },
  { value: 'anthropic', label: 'Anthropic Messages (anthropic)' },
  { value: 'gemini', label: 'Gemini API (gemini)' },
] as const;

const EFFORTS = [
  { value: 'off', labelKey: 'cloud.settings.modelEffortOff' },
  { value: 'low', labelKey: 'cloud.settings.modelEffortLow' },
  { value: 'medium', labelKey: 'cloud.settings.modelEffortMedium' },
  { value: 'high', labelKey: 'cloud.settings.modelEffortHigh' },
] as const;

/** Settings → Capabilities → Cloud Execution (M6 T6.1 + cloud model config). */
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

  const [modelConfig, setModelConfig] = useState<CloudModelConfig | null>(null);
  const [provider, setProvider] = useState('openai');
  const [modelBaseUrl, setModelBaseUrl] = useState('');
  const [modelName, setModelName] = useState('');
  const [modelApiKey, setModelApiKey] = useState('');
  const [reasoningEffort, setReasoningEffort] = useState('off');
  const [maxTokens, setMaxTokens] = useState('8192');
  const [maxSteps, setMaxSteps] = useState('30');
  const [contextWindow, setContextWindow] = useState('65536');
  const [modelSaving, setModelSaving] = useState(false);
  const [modelSaved, setModelSaved] = useState(false);
  const [modelTesting, setModelTesting] = useState(false);
  const [modelTestResult, setModelTestResult] =
    useState<CloudModelConfigTestResult | null>(null);
  const [modelError, setModelError] = useState('');

  const [deployHost, setDeployHost] = useState('');
  const [deployPort, setDeployPort] = useState('22');
  const [deployUser, setDeployUser] = useState('ubuntu');
  const [deployApiPort, setDeployApiPort] = useState('80');
  const [deployRepoUrl, setDeployRepoUrl] = useState('');
  const [deployBranch, setDeployBranch] = useState('');
  const [deployPypiIndex, setDeployPypiIndex] = useState('');
  const [deployKeyName, setDeployKeyName] = useState('');
  const [deployKeyText, setDeployKeyText] = useState('');
  const [deployStarting, setDeployStarting] = useState(false);
  const [deployJob, setDeployJob] = useState<CloudDeployJob | null>(null);
  const [deployError, setDeployError] = useState('');

  function applyModelConfig(value: CloudModelConfig) {
    setModelConfig(value);
    setProvider(value.provider || 'openai');
    setModelBaseUrl(value.base_url || '');
    setModelName(value.model || '');
    setReasoningEffort(value.reasoning_effort || 'off');
    setMaxTokens(String(value.max_tokens ?? 8192));
    setMaxSteps(String(value.max_steps ?? 30));
    setContextWindow(String(value.context_window ?? 65536));
  }

  async function loadModelConfig() {
    setModelError('');
    try {
      const body = await getCloudModelConfig();
      applyModelConfig(body.config);
    } catch (err: unknown) {
      setModelError(cloudErrorInfo(err).message);
    }
  }

  useEffect(() => {
    let cancelled = false;
    getCloudSettings()
      .then((value) => {
        if (cancelled) return;
        setSettings(value);
        setBaseUrl(value.base_url);
        if (value.configured) {
          getCloudModelConfig()
            .then((body) => {
              if (!cancelled) applyModelConfig(body.config);
            })
            .catch((err: unknown) => {
              if (!cancelled) setModelError(cloudErrorInfo(err).message);
            });
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(cloudErrorInfo(err).message);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!deployJob || deployJob.state !== 'running') return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      getCloudDeployJob(deployJob.id)
        .then((body) => {
          if (!cancelled) setDeployJob(body.job);
        })
        .catch((err: unknown) => {
          if (!cancelled) setDeployError(cloudErrorInfo(err).message);
        });
    }, 1500);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [deployJob]);

  useEffect(() => {
    if (deployJob?.state !== 'succeeded') return;
    let cancelled = false;
    setDeployKeyText('');
    setDeployKeyName('');
    getCloudSettings()
      .then((value) => {
        if (cancelled) return;
        setSettings(value);
        setBaseUrl(value.base_url);
        setToken('');
        if (value.configured) {
          void loadModelConfig();
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [deployJob?.state]);

  async function onPickDeployKey(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (!file) {
      setDeployKeyName('');
      setDeployKeyText('');
      return;
    }
    try {
      const text = await file.text();
      setDeployKeyText(text);
      setDeployKeyName(file.name);
      setDeployError('');
    } catch (err: unknown) {
      setDeployKeyText('');
      setDeployKeyName('');
      setDeployError(cloudErrorInfo(err).message);
    }
  }

  async function startDeploy() {
    setDeployStarting(true);
    setDeployError('');
    setDeployJob(null);
    try {
      const payload: CloudDeployPayload = {
        host: deployHost.trim(),
        port: Number(deployPort || '22'),
        user: deployUser.trim() || 'ubuntu',
        api_port: Number(deployApiPort || '80'),
      };
      if (deployKeyText.trim()) payload.private_key = deployKeyText;
      if (deployRepoUrl.trim()) payload.repo_url = deployRepoUrl.trim();
      if (deployBranch.trim()) payload.branch = deployBranch.trim();
      if (deployPypiIndex.trim()) payload.pypi_index = deployPypiIndex.trim();
      const body = await startCloudDeploy(payload);
      setDeployJob(body.job);
    } catch (err: unknown) {
      setDeployError(cloudErrorInfo(err).message);
    } finally {
      setDeployStarting(false);
    }
  }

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
      if (value.configured) {
        setModelTestResult(null);
        setModelSaved(false);
        await loadModelConfig();
      }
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

  async function saveModel() {
    setModelSaving(true);
    setModelError('');
    setModelSaved(false);
    setModelTestResult(null);
    try {
      const patch: CloudModelConfigPatch = {
        provider,
        base_url: modelBaseUrl.trim(),
        model: modelName.trim(),
        reasoning_effort: reasoningEffort,
        max_tokens: Number(maxTokens),
        max_steps: Number(maxSteps),
        context_window: Number(contextWindow),
      };
      if (modelApiKey.trim()) patch.api_key = modelApiKey.trim();
      const body = await saveCloudModelConfig(patch);
      applyModelConfig(body.config);
      setModelApiKey('');
      setModelSaved(true);
    } catch (err: unknown) {
      setModelError(cloudErrorInfo(err).message);
    } finally {
      setModelSaving(false);
    }
  }

  async function testModel() {
    setModelTesting(true);
    setModelTestResult(null);
    try {
      setModelTestResult(await testCloudModelConfig());
    } catch (err: unknown) {
      const info = cloudErrorInfo(err);
      setModelTestResult({ ok: false, code: info.code, message: info.message });
    } finally {
      setModelTesting(false);
    }
  }

  const cloudReady = Boolean(settings?.configured);
  const modelDisabled = !cloudReady || modelSaving;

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

      <section
        className="space-y-3 rounded-lg border border-border p-4"
        data-testid="cloud-model-settings"
      >
        <div>
          <h4 className="text-body font-medium text-primary">
            {t('cloud.settings.modelSection')}
          </h4>
          <p className="mt-1 text-caption text-secondary">
            {t('cloud.settings.modelHint')}
          </p>
          {!cloudReady && (
            <p className="mt-1 text-caption text-secondary">
              {t('cloud.settings.modelNotReady')}
            </p>
          )}
          {cloudReady && modelConfig?.source === 'env' && (
            <p className="mt-1 text-caption text-secondary">
              {t('cloud.settings.modelSourceEnv')}
            </p>
          )}
        </div>

        <div>
          <label
            htmlFor="cloud-model-provider"
            className="mb-1.5 block text-body font-medium text-primary"
          >
            {t('cloud.settings.modelProvider')}
          </label>
          <select
            id="cloud-model-provider"
            value={provider}
            onChange={(event) => {
              setProvider(event.target.value);
              setModelSaved(false);
            }}
            disabled={modelDisabled}
            className={FIELD}
            data-testid="cloud-model-provider"
          >
            {PROVIDERS.map((item) => (
              <option key={item.value} value={item.value}>
                {item.label}
              </option>
            ))}
            {!PROVIDERS.some((item) => item.value === provider) && (
              <option value={provider}>{provider}</option>
            )}
          </select>
        </div>

        <div>
          <label
            htmlFor="cloud-model-base-url"
            className="mb-1.5 block text-body font-medium text-primary"
          >
            {t('cloud.settings.modelBaseUrl')}
          </label>
          <input
            id="cloud-model-base-url"
            type="url"
            value={modelBaseUrl}
            onChange={(event) => {
              setModelBaseUrl(event.target.value);
              setModelSaved(false);
            }}
            placeholder={t('cloud.settings.modelBaseUrlPlaceholder')}
            disabled={modelDisabled}
            className={`${FIELD} font-mono`}
            data-testid="cloud-model-base-url"
          />
        </div>

        <div>
          <label
            htmlFor="cloud-model-api-key"
            className="mb-1.5 block text-body font-medium text-primary"
          >
            {t('cloud.settings.modelApiKey')}
          </label>
          <input
            id="cloud-model-api-key"
            type="password"
            autoComplete="off"
            value={modelApiKey}
            onChange={(event) => {
              setModelApiKey(event.target.value);
              setModelSaved(false);
            }}
            placeholder={
              modelConfig?.api_key_set
                ? t('cloud.settings.modelApiKeySaved', {
                    hint: modelConfig.api_key_hint || '••••',
                  })
                : t('cloud.settings.modelApiKeyPlaceholder')
            }
            disabled={modelDisabled}
            className={FIELD}
            data-testid="cloud-model-api-key"
          />
        </div>

        <div>
          <label
            htmlFor="cloud-model-name"
            className="mb-1.5 block text-body font-medium text-primary"
          >
            {t('cloud.settings.modelName')}
          </label>
          <input
            id="cloud-model-name"
            type="text"
            value={modelName}
            onChange={(event) => {
              setModelName(event.target.value);
              setModelSaved(false);
            }}
            placeholder={t('cloud.settings.modelNamePlaceholder')}
            disabled={modelDisabled}
            className={`${FIELD} font-mono`}
            data-testid="cloud-model-name"
          />
        </div>

        <div>
          <label
            htmlFor="cloud-reasoning-effort"
            className="mb-1.5 block text-body font-medium text-primary"
          >
            {t('cloud.settings.modelReasoningEffort')}
          </label>
          <select
            id="cloud-reasoning-effort"
            value={reasoningEffort}
            onChange={(event) => {
              setReasoningEffort(event.target.value);
              setModelSaved(false);
            }}
            disabled={modelDisabled}
            className={FIELD}
            data-testid="cloud-reasoning-effort"
          >
            {EFFORTS.map((effort) => (
              <option key={effort.value} value={effort.value}>
                {t(effort.labelKey)}
              </option>
            ))}
          </select>
        </div>

        <details className="text-caption text-secondary">
          <summary className="cursor-pointer select-none text-body text-primary">
            {t('cloud.settings.modelAdvanced')}
          </summary>
          <div className="mt-3 grid gap-3 sm:grid-cols-3">
            <label className="block">
              <span className="mb-1 block text-caption text-secondary">
                {t('cloud.settings.modelMaxTokens')}
              </span>
              <input
                type="number"
                min={1}
                value={maxTokens}
                onChange={(event) => {
                  setMaxTokens(event.target.value);
                  setModelSaved(false);
                }}
                disabled={modelDisabled}
                className={FIELD}
                data-testid="cloud-model-max-tokens"
              />
            </label>
            <label className="block">
              <span className="mb-1 block text-caption text-secondary">
                {t('cloud.settings.modelMaxSteps')}
              </span>
              <input
                type="number"
                min={1}
                value={maxSteps}
                onChange={(event) => {
                  setMaxSteps(event.target.value);
                  setModelSaved(false);
                }}
                disabled={modelDisabled}
                className={FIELD}
                data-testid="cloud-model-max-steps"
              />
            </label>
            <label className="block">
              <span className="mb-1 block text-caption text-secondary">
                {t('cloud.settings.modelContextWindow')}
              </span>
              <input
                type="number"
                min={1024}
                value={contextWindow}
                onChange={(event) => {
                  setContextWindow(event.target.value);
                  setModelSaved(false);
                }}
                disabled={modelDisabled}
                className={FIELD}
                data-testid="cloud-model-context-window"
              />
            </label>
          </div>
        </details>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => void saveModel()}
            disabled={modelDisabled}
            className="rounded-lg bg-accent px-3 py-1.5 text-body font-medium text-white transition-opacity hover:opacity-90 disabled:opacity-50"
            data-testid="cloud-model-save"
          >
            {modelSaving
              ? t('cloud.settings.modelSaving')
              : t('cloud.settings.modelSave')}
          </button>
          <button
            type="button"
            onClick={() => void testModel()}
            disabled={modelDisabled || modelTesting || !modelConfig?.configured}
            className="rounded-lg border border-border px-3 py-1.5 text-body text-primary transition-colors hover:bg-sidebar disabled:opacity-50"
            data-testid="cloud-model-test"
          >
            {modelTesting
              ? t('cloud.settings.modelTesting')
              : t('cloud.settings.modelTest')}
          </button>
          {modelSaved && (
            <span className="text-caption text-success-text" role="status">
              {t('cloud.settings.modelSaved')}
            </span>
          )}
        </div>

        {modelTestResult && (
          <p
            role="status"
            data-testid="cloud-model-test-result"
            className={`flex items-start gap-1.5 text-caption ${
              modelTestResult.ok ? 'text-success-text' : 'text-error'
            }`}
          >
            {modelTestResult.ok ? (
              <CheckCircle2 size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
            ) : (
              <CloudOff size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
            )}
            <span>
              {modelTestResult.ok
                ? t('cloud.settings.modelTestOk', {
                    model: modelTestResult.model || modelName,
                    ms: String(modelTestResult.latency_ms ?? 0),
                  })
                : t('cloud.settings.modelTestFail', {
                    message: modelTestResult.message,
                  })}
            </span>
          </p>
        )}

        {modelError && (
          <p className="text-caption text-error" role="alert">
            {modelError}
          </p>
        )}
      </section>

      <section
        className="rounded-lg border border-border"
        data-testid="cloud-deploy-section"
      >
        <details open={!cloudReady} className="p-4">
          <summary className="cursor-pointer select-none text-body font-medium text-primary">
            {t('cloud.deploy.title')}
          </summary>
          <p className="mt-1 text-caption text-secondary">
            {t('cloud.deploy.hint')}
          </p>

          <div className="mt-3 space-y-3">
            <div>
              <label
                htmlFor="cloud-deploy-host"
                className="mb-1.5 block text-body font-medium text-primary"
              >
                {t('cloud.deploy.host')}
              </label>
              <input
                id="cloud-deploy-host"
                type="text"
                value={deployHost}
                onChange={(event) => {
                  setDeployHost(event.target.value);
                  setDeployError('');
                }}
                placeholder={t('cloud.deploy.hostPlaceholder')}
                className={`${FIELD} font-mono`}
                data-testid="cloud-deploy-host"
              />
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <label
                  htmlFor="cloud-deploy-port"
                  className="mb-1.5 block text-body font-medium text-primary"
                >
                  {t('cloud.deploy.port')}
                </label>
                <input
                  id="cloud-deploy-port"
                  type="number"
                  min={1}
                  max={65535}
                  value={deployPort}
                  onChange={(event) => setDeployPort(event.target.value)}
                  className={FIELD}
                  data-testid="cloud-deploy-port"
                />
              </div>
              <div>
                <label
                  htmlFor="cloud-deploy-user"
                  className="mb-1.5 block text-body font-medium text-primary"
                >
                  {t('cloud.deploy.user')}
                </label>
                <input
                  id="cloud-deploy-user"
                  type="text"
                  value={deployUser}
                  onChange={(event) => setDeployUser(event.target.value)}
                  className={`${FIELD} font-mono`}
                  data-testid="cloud-deploy-user"
                />
              </div>
            </div>

            <div>
              <label
                htmlFor="cloud-deploy-key"
                className="mb-1.5 block text-body font-medium text-primary"
              >
                {t('cloud.deploy.key')}
              </label>
              <input
                id="cloud-deploy-key"
                type="file"
                accept=".pem,.key,.ppk,text/plain"
                onChange={(event) => void onPickDeployKey(event)}
                className="block w-full text-caption text-secondary file:mr-3 file:rounded-lg file:border file:border-border file:bg-sidebar file:px-3 file:py-1.5 file:text-body file:text-primary"
                data-testid="cloud-deploy-key"
              />
              <p className="mt-1.5 text-caption text-secondary">
                {deployKeyName || t('cloud.deploy.keyNone')}
              </p>
              <p className="mt-1 text-caption text-secondary">
                {t('cloud.deploy.keyHint')}
              </p>
            </div>

            <details className="text-caption text-secondary">
              <summary className="cursor-pointer select-none text-body text-primary">
                {t('cloud.deploy.advanced')}
              </summary>
              <div className="mt-3 space-y-3">
                <label className="block">
                  <span className="mb-1 block text-caption text-secondary">
                    {t('cloud.deploy.apiPort')}
                  </span>
                  <input
                    type="number"
                    min={1}
                    max={65535}
                    value={deployApiPort}
                    onChange={(event) => setDeployApiPort(event.target.value)}
                    className={FIELD}
                    data-testid="cloud-deploy-api-port"
                  />
                </label>
                <label className="block">
                  <span className="mb-1 block text-caption text-secondary">
                    {t('cloud.deploy.repoUrl')}
                  </span>
                  <input
                    type="text"
                    value={deployRepoUrl}
                    onChange={(event) => setDeployRepoUrl(event.target.value)}
                    className={`${FIELD} font-mono`}
                    data-testid="cloud-deploy-repo-url"
                  />
                </label>
                <label className="block">
                  <span className="mb-1 block text-caption text-secondary">
                    {t('cloud.deploy.branch')}
                  </span>
                  <input
                    type="text"
                    value={deployBranch}
                    onChange={(event) => setDeployBranch(event.target.value)}
                    className={`${FIELD} font-mono`}
                    data-testid="cloud-deploy-branch"
                  />
                </label>
                <label className="block">
                  <span className="mb-1 block text-caption text-secondary">
                    {t('cloud.deploy.pypiIndex')}
                  </span>
                  <input
                    type="text"
                    value={deployPypiIndex}
                    onChange={(event) => setDeployPypiIndex(event.target.value)}
                    className={`${FIELD} font-mono`}
                    data-testid="cloud-deploy-pypi-index"
                  />
                </label>
              </div>
            </details>

            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={() => void startDeploy()}
                disabled={deployStarting || deployJob?.state === 'running'}
                className="rounded-lg bg-accent px-3 py-1.5 text-body font-medium text-white transition-opacity hover:opacity-90 disabled:opacity-50"
                data-testid="cloud-deploy-start"
              >
                {deployStarting
                  ? t('cloud.deploy.starting')
                  : t('cloud.deploy.start')}
              </button>
              {deployJob?.state === 'running' && (
                <span className="text-caption text-secondary" role="status">
                  {t('cloud.deploy.running')}
                </span>
              )}
            </div>

            {deployJob?.state === 'succeeded' && (
              <p
                role="status"
                data-testid="cloud-deploy-success"
                className="flex items-start gap-1.5 text-caption text-success-text"
              >
                <CheckCircle2 size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
                <span>{t('cloud.deploy.succeeded')}</span>
              </p>
            )}

            {(deployError || deployJob?.state === 'failed') && (
              <p className="text-caption text-error" role="alert">
                {deployError ||
                  t('cloud.deploy.failed', { message: deployJob?.error || '' })}
              </p>
            )}

            {deployJob && deployJob.logs.length > 0 && (
              <div>
                <p className="mb-1 text-caption text-secondary">
                  {t('cloud.deploy.logs')}
                </p>
                <pre
                  data-testid="cloud-deploy-logs"
                  className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border bg-sidebar p-2 font-mono text-caption text-secondary"
                >
                  {deployJob.logs.join('\n')}
                </pre>
              </div>
            )}
          </div>
        </details>
      </section>
    </div>
  );
}
