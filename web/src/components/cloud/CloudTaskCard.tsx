// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronRight,
  Cloud,
  GitBranch,
  Loader2,
  RotateCw,
  Square,
  X,
} from 'lucide-react';
import { useT } from '../../i18n/useT';
import type { CloudTaskRef } from './cloudTaskStore';
import {
  cancelCloudTask,
  checkoutCloudTask,
  cloudErrorInfo,
  getCloudDiff,
  getCloudLogs,
  getCloudTask,
  mergeCloudTask,
  retryCloudTask,
  type CloudDiff,
  type CloudLogEntry,
  type CloudTask,
} from './cloudApi';

type Phase = 'running' | 'completed' | 'failed' | 'cancelled';

const STATUS_KEYS = {
  queued: 'cloud.task.status.queued',
  preparing: 'cloud.task.status.preparing',
  running: 'cloud.task.status.running',
  pushing: 'cloud.task.status.pushing',
  succeeded: 'cloud.task.status.succeeded',
  failed: 'cloud.task.status.failed',
  cancelled: 'cloud.task.status.cancelled',
} as const;

const ACTIVE = new Set(['queued', 'preparing', 'running', 'pushing']);

function phaseOf(status: string | undefined): Phase {
  if (status === 'succeeded') return 'completed';
  if (status === 'failed') return 'failed';
  if (status === 'cancelled') return 'cancelled';
  return 'running';
}

function statusLabelKey(status: string): keyof typeof STATUS_KEYS {
  return (status in STATUS_KEYS ? status : 'queued') as keyof typeof STATUS_KEYS;
}

const PILL: Record<Phase, string> = {
  running: 'border-accent/30 bg-accent/10 text-accent-text',
  completed: 'border-success/40 bg-success/10 text-success-text',
  failed: 'border-error/30 bg-error/5 text-error',
  cancelled: 'border-border bg-sidebar text-secondary',
};

function mergeLogs(prev: CloudLogEntry[], next: CloudLogEntry[]): CloudLogEntry[] {
  if (next.length === 0) return prev;
  const seen = new Set(prev.map((entry) => entry.id));
  return [...prev, ...next.filter((entry) => !seen.has(entry.id))];
}

interface CloudTaskCardProps {
  taskRef: CloudTaskRef;
  projectId: string;
  onRemove?: (taskId: string) => void;
}

/** Chat-embedded cloud task card: status, spec, logs, diff and acceptance. */
export default function CloudTaskCard({
  taskRef,
  projectId,
  onRemove,
}: CloudTaskCardProps) {
  const t = useT();
  const [task, setTask] = useState<CloudTask | null>(null);
  const [logs, setLogs] = useState<CloudLogEntry[]>([]);
  const [panel, setPanel] = useState<'log' | 'diff' | null>(null);
  const [specOpen, setSpecOpen] = useState(true);
  const [diff, setDiff] = useState<CloudDiff | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [connectionLost, setConnectionLost] = useState(false);
  const [instructionOpen, setInstructionOpen] = useState(false);
  const [instruction, setInstruction] = useState('');
  const [confirmMerge, setConfirmMerge] = useState(false);
  const cursorRef = useRef(0);

  const taskStatus = task?.status;
  const phase = phaseOf(taskStatus);

  // Status polling. A reload starts here too, so reopening keeper resumes
  // syncing without the original page state (AC-04). Terminal states stop the
  // loop; a retry moves back to queued and restarts it.
  useEffect(() => {
    if (taskStatus && !ACTIVE.has(taskStatus)) return;
    let stopped = false;
    let timer: number | undefined;
    const schedule = (delay: number) => {
      if (!stopped) timer = window.setTimeout(() => void tick(), delay);
    };
    async function tick() {
      try {
        const next = await getCloudTask(taskRef.id);
        if (stopped) return;
        setTask(next);
        setConnectionLost(false);
        if (ACTIVE.has(next.status)) schedule(2000);
      } catch {
        if (stopped) return;
        setConnectionLost(true);
        schedule(5000);
      }
    }
    void tick();
    const onOnline = () => {
      if (timer) window.clearTimeout(timer);
      void tick();
    };
    window.addEventListener('online', onOnline);
    return () => {
      stopped = true;
      if (timer) window.clearTimeout(timer);
      window.removeEventListener('online', onOnline);
    };
  }, [taskRef.id, taskStatus]);

  // Incremental logs: poll while the task runs or the log panel is open; a
  // terminal status still gets one final pull so the last lines are archived.
  useEffect(() => {
    let stopped = false;
    let timer: number | undefined;
    const active = !taskStatus || ACTIVE.has(taskStatus);
    const keepPolling = active || panel === 'log';
    async function pull() {
      try {
        const page = await getCloudLogs(taskRef.id, cursorRef.current, 200);
        if (stopped) return;
        cursorRef.current = page.next_after_id;
        setLogs((prev) => mergeLogs(prev, page.logs));
        if (page.has_more) {
          void pull();
          return;
        }
      } catch {
        // The status poll already surfaces the connection state.
      }
      if (!stopped && keepPolling) {
        timer = window.setTimeout(() => void pull(), active ? 2000 : 5000);
      }
    }
    void pull();
    return () => {
      stopped = true;
      if (timer) window.clearTimeout(timer);
    };
  }, [taskRef.id, taskStatus, panel]);

  async function act(name: string, action: () => Promise<void>) {
    setBusy(name);
    setError('');
    setNotice('');
    try {
      await action();
    } catch (err: unknown) {
      setError(cloudErrorInfo(err).message);
    } finally {
      setBusy(null);
    }
  }

  const onCancel = () =>
    act('cancel', async () => {
      setTask(await cancelCloudTask(taskRef.id));
      setNotice(t('cloud.task.status.cancelled'));
    });

  const onRetry = () =>
    act('retry', async () => {
      setTask(
        await retryCloudTask(taskRef.id, instruction.trim() || undefined),
      );
      setInstruction('');
      setInstructionOpen(false);
      setNotice('');
    });

  const onCheckout = () =>
    act('checkout', async () => {
      const result = await checkoutCloudTask(taskRef.id, projectId);
      setNotice(t('cloud.task.checkedOut', { branch: result.branch }));
    });

  const onMerge = () => {
    if (!confirmMerge) {
      setConfirmMerge(true);
      return;
    }
    setConfirmMerge(false);
    void act('merge', async () => {
      const result = await mergeCloudTask(
        taskRef.id,
        projectId,
        task?.base_branch ?? taskRef.base_branch,
      );
      setNotice(t('cloud.task.merged', { merged_into: result.merged_into }));
    });
  };

  async function toggleDiff() {
    if (panel === 'diff') {
      setPanel(null);
      return;
    }
    setPanel('diff');
    if (diff) return;
    setBusy('diff');
    setError('');
    try {
      setDiff(await getCloudDiff(taskRef.id, projectId, task?.base_branch));
    } catch (err: unknown) {
      setError(cloudErrorInfo(err).message);
    } finally {
      setBusy(null);
    }
  }

  const status = task?.status ?? 'queued';
  const running = phase === 'running';
  const completed = phase === 'completed';
  const finished = !running;
  const summary = task?.diff_summary;
  const branch = task?.target_branch ?? taskRef.target_branch;
  const baseBranch = task?.base_branch ?? taskRef.base_branch;
  const createdAt = new Date(taskRef.created_at).toLocaleTimeString([], {
    hour: '2-digit',
    minute: '2-digit',
  });

  return (
    <article
      data-testid={`cloud-task-card-${taskRef.id}`}
      data-state={phase}
      className="surface-float-static rounded-[14px] border border-border bg-card px-4 py-3"
    >
      <header className="flex items-center gap-2.5">
        <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-accent/10 text-accent">
          <Cloud size={15} aria-hidden="true" />
        </span>
        <div className="min-w-0">
          <div className="type-label text-accent-text">{t('cloud.task.kicker')}</div>
          <div className="text-caption text-secondary">{createdAt}</div>
        </div>
        <span
          data-testid="cloud-task-status"
          className={`ml-auto inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-caption ${PILL[phase]}`}
        >
          {running ? (
            <Loader2 size={12} className="animate-spin" aria-hidden="true" />
          ) : (
            <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden="true" />
          )}
          {t(STATUS_KEYS[statusLabelKey(status)])}
        </span>
        {finished && onRemove && (
          <button
            type="button"
            onClick={() => onRemove(taskRef.id)}
            aria-label={t('cloud.task.remove')}
            title={t('cloud.task.remove')}
            className="text-secondary transition-colors hover:text-primary"
          >
            <X size={14} aria-hidden="true" />
          </button>
        )}
      </header>

      <h3 className="mt-2 text-body font-semibold text-primary">
        {task?.title || taskRef.title}
      </h3>
      <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-caption text-secondary">
        {completed && summary && (
          <span data-testid="cloud-task-summary">
            <span className="text-success-text">+{summary.insertions}</span>{' '}
            <span className="text-error">-{summary.deletions}</span>
            {' · '}
            {t('cloud.task.files', { n: summary.files_changed })}
          </span>
        )}
        {phase === 'failed' && (
          <span className="text-error" data-testid="cloud-task-error">
            {task?.error_code
              ? t('cloud.task.errorPrefix', {
                  code: task.error_code,
                  message: task.error_message ?? '',
                })
              : task?.error_message}
          </span>
        )}
        {phase === 'cancelled' && <span>{t('cloud.task.status.cancelled')}</span>}
        <span className="inline-flex items-center gap-1 font-mono">
          <GitBranch size={11} aria-hidden="true" />
          {branch}
        </span>
      </div>

      {connectionLost && (
        <p
          data-testid="cloud-task-offline"
          className="mt-2 flex items-center gap-1.5 text-caption text-warning-text"
        >
          <AlertTriangle size={13} aria-hidden="true" />
          {t('cloud.task.connectionLost')}
        </p>
      )}

      <div className="mt-3 flex flex-wrap items-center gap-1.5">
        <button
          type="button"
          onClick={() => setSpecOpen((open) => !open)}
          className="inline-flex items-center gap-1 rounded-lg border border-border px-2.5 py-1 text-caption text-secondary transition-colors hover:bg-sidebar hover:text-primary"
        >
          {specOpen ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
          {specOpen ? t('cloud.task.hideSpec') : t('cloud.task.spec')}
        </button>
        <button
          type="button"
          onClick={() => setPanel(panel === 'log' ? null : 'log')}
          aria-pressed={panel === 'log'}
          className="rounded-lg border border-border px-2.5 py-1 text-caption text-secondary transition-colors hover:bg-sidebar hover:text-primary"
          data-testid="cloud-task-logs-toggle"
        >
          {panel === 'log'
            ? t('cloud.task.hideLogs')
            : phase === 'failed'
              ? t('cloud.task.reason')
              : t('cloud.task.logs')}
        </button>
        {completed && (
          <>
            <button
              type="button"
              onClick={() => void toggleDiff()}
              aria-pressed={panel === 'diff'}
              className="rounded-lg border border-border px-2.5 py-1 text-caption text-secondary transition-colors hover:bg-sidebar hover:text-primary"
              data-testid="cloud-task-diff-toggle"
            >
              {busy === 'diff'
                ? t('cloud.task.loading')
                : panel === 'diff'
                  ? t('cloud.task.hideDiff')
                  : t('cloud.task.diff')}
            </button>
            <button
              type="button"
              onClick={() => void onCheckout()}
              disabled={busy === 'checkout'}
              className="rounded-lg border border-border px-2.5 py-1 text-caption text-primary transition-colors hover:bg-sidebar disabled:opacity-50"
              data-testid="cloud-task-checkout"
            >
              {busy === 'checkout'
                ? t('cloud.task.checkingOut')
                : t('cloud.task.checkout')}
            </button>
            <button
              type="button"
              onClick={onMerge}
              disabled={busy === 'merge'}
              className={`rounded-lg border px-2.5 py-1 text-caption transition-colors disabled:opacity-50 ${
                confirmMerge
                  ? 'border-error/40 bg-error/5 text-error'
                  : 'border-border text-primary hover:bg-sidebar'
              }`}
              data-testid="cloud-task-merge"
            >
              {busy === 'merge'
                ? t('cloud.task.merging')
                : confirmMerge
                  ? t('cloud.task.confirmMerge', { base: baseBranch })
                  : t('cloud.task.merge')}
            </button>
          </>
        )}
        <span className="flex-1" aria-hidden="true" />
        {running && (
          <button
            type="button"
            onClick={() => void onCancel()}
            disabled={busy === 'cancel'}
            className="inline-flex items-center gap-1 rounded-lg border border-border px-2.5 py-1 text-caption text-error transition-colors hover:bg-error/5 disabled:opacity-50"
            data-testid="cloud-task-cancel"
          >
            <Square size={11} aria-hidden="true" />
            {busy === 'cancel' ? t('cloud.task.cancelling') : t('cloud.task.cancel')}
          </button>
        )}
        {finished && (
          <button
            type="button"
            onClick={() => setInstructionOpen((open) => !open)}
            className="inline-flex items-center gap-1 rounded-lg bg-accent px-2.5 py-1 text-caption font-medium text-white transition-opacity hover:opacity-90"
            data-testid="cloud-task-retry"
          >
            <RotateCw size={11} aria-hidden="true" />
            {busy === 'retry' ? t('cloud.task.retrying') : t('cloud.task.retry')}
          </button>
        )}
      </div>

      {instructionOpen && finished && (
        <div className="mt-2 flex flex-col gap-1.5 rounded-lg bg-sidebar/60 p-2">
          <label
            className="text-caption font-medium text-secondary"
            htmlFor={`cloud-retry-${taskRef.id}`}
          >
            {t('cloud.task.instruction')}
          </label>
          <textarea
            id={`cloud-retry-${taskRef.id}`}
            rows={2}
            value={instruction}
            onChange={(event) => setInstruction(event.target.value)}
            placeholder={t('cloud.task.instructionPlaceholder')}
            className="w-full resize-y rounded-lg border border-border bg-card px-2.5 py-1.5 text-caption text-primary placeholder:text-muted focus:border-accent focus:outline-none"
          />
          <div className="flex justify-end">
            <button
              type="button"
              onClick={() => void onRetry()}
              disabled={busy === 'retry'}
              className="rounded-lg bg-accent px-2.5 py-1 text-caption font-medium text-white transition-opacity hover:opacity-90 disabled:opacity-50"
              data-testid="cloud-task-retry-confirm"
            >
              {busy === 'retry' ? t('cloud.task.retrying') : t('cloud.task.retry')}
            </button>
          </div>
        </div>
      )}

      {specOpen && (
        <div className="mt-3 space-y-2 rounded-lg bg-sidebar/60 px-3 py-2.5">
          <div>
            <div className="text-caption font-medium text-secondary">{t('cloud.dispatch.goal')}</div>
            <p className="mt-0.5 whitespace-pre-wrap text-body text-primary">
              {task?.prompt ?? taskRef.prompt}
            </p>
          </div>
          {(task?.acceptance_criteria ?? taskRef.acceptance_criteria).length > 0 && (
            <div>
              <div className="text-caption font-medium text-secondary">
                {t('cloud.dispatch.acceptance')}
              </div>
              <ul className="mt-0.5 list-inside list-disc text-caption text-primary">
                {(task?.acceptance_criteria ?? taskRef.acceptance_criteria).map(
                  (item, index) => (
                    <li key={index}>{item}</li>
                  ),
                )}
              </ul>
            </div>
          )}
          <div>
            <div className="text-caption font-medium text-secondary">{t('cloud.dispatch.repo')}</div>
            <p className="mt-0.5 font-mono text-caption text-primary">
              {branch} · {baseBranch}
            </p>
          </div>
        </div>
      )}

      {panel === 'log' && (
        <div
          data-testid="cloud-task-logs"
          className="mt-3 max-h-64 overflow-y-auto rounded-lg bg-[#0F1720] px-3 py-2 font-mono text-micro leading-relaxed text-[#D6E2EA]"
        >
          {logs.length === 0 ? (
            <p className="text-secondary">{t('cloud.task.noLogs')}</p>
          ) : (
            logs.map((entry) => (
              <div
                key={entry.id}
                className={entry.stream === 'stderr' ? 'text-error' : entry.stream === 'system' ? 'text-accent-text' : ''}
              >
                <span className="mr-2 opacity-50">#{entry.id}</span>
                {entry.content}
              </div>
            ))
          )}
        </div>
      )}

      {panel === 'diff' && (
        <div data-testid="cloud-task-diff" className="mt-3">
          {busy === 'diff' && !diff ? (
            <p className="text-caption text-secondary">
              <Loader2 size={13} className="mr-1 inline animate-spin" aria-hidden="true" />
              {t('cloud.task.loading')}
            </p>
          ) : diff ? (
            <>
              <pre className="max-h-32 overflow-auto rounded-lg bg-sidebar px-3 py-2 font-mono text-micro text-primary">
                {diff.stat || t('cloud.task.noDiff')}
              </pre>
              <pre className="mt-2 max-h-64 overflow-auto rounded-lg bg-[#0F1720] px-3 py-2 font-mono text-micro leading-relaxed text-[#D6E2EA]">
                {diff.diff || t('cloud.task.noDiff')}
              </pre>
            </>
          ) : (
            <p className="text-caption text-secondary">{t('cloud.task.noDiff')}</p>
          )}
        </div>
      )}

      {(error || notice) && (
        <p
          role="status"
          data-testid="cloud-task-message"
          className={`mt-2 flex items-center gap-1.5 text-caption ${error ? 'text-error' : 'text-success-text'}`}
        >
          {!error && <Check size={13} aria-hidden="true" />}
          {error || notice}
        </p>
      )}
    </article>
  );
}
