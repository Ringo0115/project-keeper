// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

/**
 * The project page's usage / cost panel.
 *
 * Replaces the vendored Orbital project page on the 概览 route: that page's
 * backend fields were placeholders (tokens/sessions/artifacts all empty), so
 * it drew a tree with no numbers. This page reads the one thing keeper does
 * record — per-call usage events in the session JSONL — and shows tokens,
 * cache behaviour, per-model attribution, and (when a pricing table exists)
 * estimated cost. Read-only; costs are always marked as estimates.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { api } from '../../config';
import { useLocale } from '../../i18n/LocaleContext';
import { useT } from '../../i18n/useT';
import type {
  ProjectUsage,
  UsageBuckets,
  UsageDay,
  UsageMoney,
  UsageRollup,
} from '../../types';
import { formatMoney } from '../../budget/format';
import {
  formatCacheHitPercent,
  formatExactTokens,
  formatTokens,
} from '../../lib/statsFormat';

export interface ProjectUsagePageProps {
  projectId: string;
  projectName: string;
  refreshKey: number;
  onOpenSession?: (sessionId: string) => void;
  /** Open a memory file in the full-size viewer (same route as before). */
  onOpenFile?: (rel: string) => void;
}

const EMPTY_BUCKETS: UsageBuckets = {
  uncached_input: 0,
  cache_read: 0,
  cache_write: 0,
  output: 0,
};

const CHART_BUCKETS: Array<{
  key: keyof UsageBuckets;
  labelKey:
    | 'usage.chart.legend.uncached'
    | 'usage.chart.legend.cacheRead'
    | 'usage.chart.legend.cacheWrite'
    | 'usage.chart.legend.output';
  className: string;
}> = [
  { key: 'uncached_input', labelKey: 'usage.chart.legend.uncached', className: 'bg-accent' },
  { key: 'cache_read', labelKey: 'usage.chart.legend.cacheRead', className: 'bg-accent/40' },
  { key: 'cache_write', labelKey: 'usage.chart.legend.cacheWrite', className: 'bg-success/60' },
  { key: 'output', labelKey: 'usage.chart.legend.output', className: 'bg-warning' },
];

function promptTokens(buckets: UsageBuckets): number {
  return buckets.uncached_input + buckets.cache_read + buckets.cache_write;
}

/** "≈$0.12 + ¥0.40"; null when nothing was priced. */
function costText(costs: UsageMoney[], locale: 'en' | 'zh'): string | null {
  if (costs.length === 0) return null;
  return costs
    .map((cost) => `${cost.estimated ? '≈' : ''}${formatMoney(cost.amount, cost.currency, locale)}`)
    .join(' + ');
}

function CostCell({ rollup, locale }: { rollup: UsageRollup; locale: 'en' | 'zh' }) {
  const t = useT();
  const text = costText(rollup.costs, locale);
  if (text) {
    return (
      <span title={rollup.costs.some((cost) => cost.estimated) ? t('usage.estimatedHint') : undefined}>
        {text}
      </span>
    );
  }
  if (rollup.uncosted_tokens > 0) {
    return (
      <span
        className="text-muted"
        title={t('usage.uncosted', { tokens: formatExactTokens(rollup.uncosted_tokens, locale) })}
      >
        —
      </span>
    );
  }
  return <span className="text-muted">—</span>;
}

function Kpi({
  testId,
  label,
  value,
  hint,
}: {
  testId: string;
  label: string;
  value: string;
  hint?: string;
}) {
  return (
    <div className="surface-float-static rounded-lg px-4 py-3" data-testid={`usage-kpi-${testId}`}>
      <p className="type-label text-secondary">{label}</p>
      <p className="mt-1 text-title font-semibold tabular-nums text-primary">{value}</p>
      {hint && <p className="mt-0.5 text-micro text-secondary">{hint}</p>}
    </div>
  );
}

function BarChart({ days, locale }: { days: UsageDay[]; locale: 'en' | 'zh' }) {
  const t = useT();
  const max = Math.max(1, ...days.map((day) => day.total));
  const labelEvery = days.length > 14 ? 5 : 1;
  return (
    <div data-testid="usage-chart">
      <div className="flex items-end gap-[2px] h-36">
        {days.map((day, index) => {
          const total = day.total;
          const height = total > 0 ? Math.max(2, (total / max) * 100) : 0;
          const cost = costText(day.costs, locale);
          const tip = `${day.day} · ${formatExactTokens(total, locale)} tok${cost ? ` · ${cost}` : ''}`;
          return (
            <div
              key={day.day}
              className="relative flex-1 min-w-0 h-full"
              title={tip}
              data-testid={`usage-bar-${day.day}`}
            >
              <div
                className="absolute inset-x-0 bottom-0 flex flex-col-reverse overflow-hidden rounded-[2px]"
                style={{ height: `${height}%` }}
              >
                {CHART_BUCKETS.map((bucket) => {
                  const value = day.buckets[bucket.key];
                  if (value <= 0) return null;
                  return (
                    <div
                      key={bucket.key}
                      className={bucket.className}
                      style={{ height: `${(value / total) * 100}%`, minHeight: value > 0 ? 1 : 0 }}
                    />
                  );
                })}
              </div>
              {index % labelEvery === 0 && (
                <span className="absolute -bottom-5 left-0 right-0 truncate text-center text-[10px] text-muted">
                  {day.day.slice(5)}
                </span>
              )}
            </div>
          );
        })}
      </div>
      <div className="mt-7 flex flex-wrap items-center gap-x-3 gap-y-1 text-micro text-secondary">
        {CHART_BUCKETS.map((bucket) => (
          <span key={bucket.key} className="inline-flex items-center gap-1.5">
            <span className={`h-2 w-2 rounded-[2px] ${bucket.className}`} aria-hidden />
            {t(bucket.labelKey)}
          </span>
        ))}
      </div>
    </div>
  );
}

function UsageTable({
  rows,
  locale,
  onOpenSession,
}: {
  rows: ProjectUsage['sessions'];
  locale: 'en' | 'zh';
  onOpenSession?: (sessionId: string) => void;
}) {
  const t = useT();
  if (rows.length === 0) {
    return <p className="text-body text-secondary italic">{t('usage.sessions.empty')}</p>;
  }
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-caption" data-testid="usage-sessions">
        <thead>
          <tr className="text-left text-secondary">
            <th className="font-normal py-1 pr-2">{t('usage.sessions.session')}</th>
            <th className="font-normal py-1 px-2 max-md:hidden">{t('usage.sessions.agent')}</th>
            <th className="font-normal py-1 px-2 text-right">{t('usage.models.tokens')}</th>
            <th className="font-normal py-1 px-2 text-right">{t('usage.models.cost')}</th>
            <th className="font-normal py-1 pl-2 text-right max-md:hidden">{t('usage.sessions.last')}</th>
            {onOpenSession && <th className="font-normal py-1 pl-2" />}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.session_id} className="border-t border-border/60">
              <td className="py-1.5 pr-2 max-w-[260px]">
                <div className="truncate text-primary" title={row.name}>{row.name}</div>
                <div className="truncate text-[11px] text-muted">{row.model || row.session_id}</div>
              </td>
              <td className="py-1.5 px-2 text-secondary max-md:hidden">{row.agent}</td>
              <td className="py-1.5 px-2 text-right tabular-nums">{formatTokens(row.total, locale)}</td>
              <td className="py-1.5 px-2 text-right tabular-nums">
                <CostCell rollup={row} locale={locale} />
              </td>
              <td className="py-1.5 pl-2 text-right text-secondary max-md:hidden">
                {new Date(row.last_activity_at).toLocaleString(locale === 'zh' ? 'zh-CN' : 'en-US', {
                  month: 'short',
                  day: 'numeric',
                  hour: '2-digit',
                  minute: '2-digit',
                })}
              </td>
              {onOpenSession && (
                <td className="py-1.5 pl-2 text-right">
                  <button
                    type="button"
                    onClick={() => onOpenSession(row.session_id)}
                    className="text-accent hover:underline"
                  >
                    {t('usage.sessions.open')}
                  </button>
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function ProjectUsagePage({
  projectId,
  projectName,
  refreshKey,
  onOpenSession,
  onOpenFile,
}: ProjectUsagePageProps) {
  const t = useT();
  const { locale } = useLocale();
  const [data, setData] = useState<ProjectUsage | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [range, setRange] = useState<7 | 30>(30);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const payload = await api<ProjectUsage>(
        `/api/v2/projects/${encodeURIComponent(projectId)}/usage`,
      );
      setData(payload);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  useEffect(() => {
    void load();
  }, [load, refreshKey]);

  const days = useMemo(
    () => (data ? data.days.slice(-range) : []),
    [data, range],
  );
  const today: UsageRollup | null = data?.today ?? null;
  const last30 = data?.last_30_days ?? null;
  const prompt = last30 ? promptTokens(last30.buckets) : 0;
  const cacheHit = last30
    ? formatCacheHitPercent(last30.buckets.cache_read, prompt, 1)
    : null;
  const cost30 = last30 ? costText(last30.costs, locale) : null;
  const buckets = last30?.buckets ?? EMPTY_BUCKETS;
  const memoryFiles = data?.memory?.files?.filter((file) => file.exists) ?? [];

  return (
    <div className="h-full overflow-y-auto" data-testid="project-usage-page">
      {/* The composer is a fixed overlay at the bottom of the main area; the
          landing scrolls under it, so the last card needs room to clear it. */}
      <div className="mx-auto w-full max-w-5xl px-6 py-6 pb-40 max-md:px-4">
        <header className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <p className="type-label text-secondary">{t('usage.eyebrow')}</p>
            <h1 className="mt-1 truncate text-title font-semibold text-primary">{projectName}</h1>
            <p className="mt-1 max-w-2xl text-caption text-secondary">{t('usage.subtitle')}</p>
          </div>
          <div className="flex items-center gap-2">
            {data && (
              <span className="text-micro text-muted">
                {t('usage.updated', {
                  time: new Date(data.now).toLocaleTimeString(
                    locale === 'zh' ? 'zh-CN' : 'en-US',
                    { hour: '2-digit', minute: '2-digit' },
                  ),
                })}
              </span>
            )}
            <button
              type="button"
              onClick={() => void load()}
              disabled={loading}
              className="inline-flex items-center gap-1.5 rounded-lg border border-border px-2.5 py-1 text-caption text-secondary transition-colors hover:text-primary disabled:opacity-50"
              data-testid="usage-refresh"
            >
              <RefreshCw className={`h-3 w-3 ${loading ? 'animate-spin' : ''}`} aria-hidden />
              {t('usage.refresh')}
            </button>
          </div>
        </header>

        {error && (
          <div className="mt-4 rounded-lg border border-error/40 bg-error/5 px-3 py-2 text-body text-error">
            {t('usage.error')}
            <button type="button" onClick={() => void load()} className="ml-2 underline">
              {t('usage.retry')}
            </button>
          </div>
        )}

        {!data && loading && (
          <p className="mt-8 text-body text-secondary">{t('usage.loading')}</p>
        )}

        {data && data.total.total === 0 && (
          <p className="mt-8 text-body text-secondary italic">{t('usage.empty')}</p>
        )}

        {data && data.total.total > 0 && (
          <>
            <section className="mt-6 grid grid-cols-2 gap-3 lg:grid-cols-4 max-md:grid-cols-2">
              <Kpi
                testId="today"
                label={t('usage.today')}
                value={`${formatTokens(today?.total ?? 0, locale)} tok`}
                hint={`${formatExactTokens(today?.total ?? 0, locale)} tok`}
              />
              <Kpi
                testId="last30"
                label={t('usage.last30')}
                value={`${formatTokens(last30?.total ?? 0, locale)} tok`}
                hint={`${t('usage.chart.legend.uncached')} ${formatTokens(buckets.uncached_input, locale)} · ${t('usage.chart.legend.output')} ${formatTokens(buckets.output, locale)}`}
              />
              <Kpi
                testId="cache"
                label={t('usage.cacheHit')}
                value={cacheHit != null ? `${cacheHit}%` : '—'}
                hint={`${t('usage.chart.legend.cacheRead')} ${formatTokens(buckets.cache_read, locale)}`}
              />
              <Kpi
                testId="cost"
                label={t('usage.estimatedCost')}
                value={cost30 ?? '—'}
                hint={data.pricing_available ? t('usage.last30') : t('usage.noPricingShort')}
              />
            </section>

            <section className="mt-6 surface-float-static rounded-lg px-4 py-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="type-label text-secondary">{t('usage.chart.title')}</h2>
                <div className="inline-flex overflow-hidden rounded-md border border-border text-micro">
                  {([7, 30] as const).map((value) => (
                    <button
                      key={value}
                      type="button"
                      onClick={() => setRange(value)}
                      className={`px-2 py-0.5 transition-colors ${
                        range === value
                          ? 'bg-accent/10 text-accent'
                          : 'text-secondary hover:text-primary'
                      }`}
                      data-testid={`usage-range-${value}`}
                    >
                      {value === 7 ? t('usage.range.7') : t('usage.range.30')}
                    </button>
                  ))}
                </div>
              </div>
              <div className="mt-3">
                <BarChart days={days} locale={locale} />
              </div>
            </section>

            <section className="mt-6">
              <h2 className="type-label text-secondary">{t('usage.models.title')}</h2>
              {data.by_model.length === 0 ? (
                <p className="mt-2 text-body text-secondary italic">{t('usage.models.empty')}</p>
              ) : (
                <div className="mt-2 overflow-x-auto">
                  <table className="w-full text-caption" data-testid="usage-models">
                    <thead>
                      <tr className="text-left text-secondary">
                        <th className="font-normal py-1 pr-2">{t('usage.models.model')}</th>
                        <th className="font-normal py-1 px-2 text-right">{t('usage.models.input')}</th>
                        <th className="font-normal py-1 px-2 text-right">{t('usage.models.cacheRead')}</th>
                        <th className="font-normal py-1 px-2 text-right max-md:hidden">{t('usage.models.cacheWrite')}</th>
                        <th className="font-normal py-1 px-2 text-right">{t('usage.models.output')}</th>
                        <th className="font-normal py-1 px-2 text-right">{t('usage.models.tokens')}</th>
                        <th className="font-normal py-1 pl-2 text-right">{t('usage.models.cost')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.by_model.slice(0, 8).map((row) => (
                        <tr key={`${row.provider}/${row.model}`} className="border-t border-border/60">
                          <td className="py-1.5 pr-2 max-w-[260px]">
                            <div className="truncate text-primary" title={`${row.provider} · ${row.model}`}>
                              {row.model}
                            </div>
                            <div className="truncate text-[11px] text-muted">{row.provider}</div>
                          </td>
                          <td className="py-1.5 px-2 text-right tabular-nums">{formatTokens(row.buckets.uncached_input, locale)}</td>
                          <td className="py-1.5 px-2 text-right tabular-nums">{formatTokens(row.buckets.cache_read, locale)}</td>
                          <td className="py-1.5 px-2 text-right tabular-nums max-md:hidden">{formatTokens(row.buckets.cache_write, locale)}</td>
                          <td className="py-1.5 px-2 text-right tabular-nums">{formatTokens(row.buckets.output, locale)}</td>
                          <td className="py-1.5 px-2 text-right tabular-nums font-medium">{formatTokens(row.total, locale)}</td>
                          <td className="py-1.5 pl-2 text-right tabular-nums">
                            <CostCell rollup={row} locale={locale} />
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            <section className="mt-6">
              <h2 className="type-label text-secondary">{t('usage.sessions.title')}</h2>
              <div className="mt-2">
                <UsageTable rows={data.sessions.slice(0, 12)} locale={locale} onOpenSession={onOpenSession} />
              </div>
            </section>

          </>
        )}

        {/* Memory is useful even before the first model call, so it sits
            outside the "has usage" block. */}
        {data && data.memory && (
          <section className="mt-6 surface-float-static rounded-lg px-4 py-3" data-testid="usage-memory">
            <h2 className="type-label text-secondary">{t('usage.memory.title')}</h2>
            {memoryFiles.length === 0 ? (
              <p className="mt-2 text-body text-secondary italic">{t('usage.memory.none')}</p>
            ) : (
              <>
                <p className="mt-1 text-caption text-secondary">
                  {t('usage.memory.loads', { tokens: formatTokens(data.memory.loads, locale) })}
                </p>
                <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-micro text-secondary">
                  {memoryFiles.map((file) => {
                    const label = (
                      <>
                        {t('usage.memory.file', {
                          key: file.key,
                          tokens: formatTokens(file.tokens, locale),
                        })}
                        {file.over_soft && <span className="ml-1 text-warning">!</span>}
                      </>
                    );
                    return onOpenFile ? (
                      <button
                        key={file.key}
                        type="button"
                        title={file.path}
                        onClick={() => onOpenFile(file.path)}
                        className="hover:text-primary hover:underline"
                      >
                        {label}
                      </button>
                    ) : (
                      <span key={file.key} title={file.path}>{label}</span>
                    );
                  })}
                </div>
              </>
            )}
          </section>
        )}
      </div>
    </div>
  );
}
