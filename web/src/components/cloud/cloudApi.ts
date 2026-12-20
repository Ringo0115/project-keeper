// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

/** Cloud execution API shapes and calls, proxied by the local keeper daemon. */

import { api, ApiError } from '../../config';

export interface CloudSettings {
  base_url: string;
  token_set: boolean;
  configured: boolean;
}

export interface CloudTestResult {
  ok: boolean;
  stage?: string;
  code?: string | null;
  message: string;
}

export type CloudProvider =
  | 'openai'
  | 'openai-responses'
  | 'anthropic'
  | 'gemini';

export type CloudReasoningEffort = 'off' | 'low' | 'medium' | 'high';

export interface CloudModelConfig {
  provider: CloudProvider | string;
  base_url: string;
  model: string;
  max_tokens: number;
  max_steps: number;
  context_window: number;
  reasoning_effort: CloudReasoningEffort | string;
  api_key_set: boolean;
  api_key_hint: string;
  configured: boolean;
  source: 'saved' | 'env' | string;
  updated_at: string | null;
}

export interface CloudModelConfigPatch {
  provider?: string;
  base_url?: string;
  model?: string;
  api_key?: string;
  max_tokens?: number;
  max_steps?: number;
  context_window?: number;
  reasoning_effort?: string;
}

export interface CloudModelConfigTestResult {
  ok: boolean;
  code?: string | null;
  message: string;
  provider?: string;
  model?: string;
  latency_ms?: number | null;
}

export interface CloudBlocker {
  code: string;
  message: string;
}

export interface CloudWarning {
  code: string;
  message: string;
  count?: number;
  files?: string[];
}

export interface CloudPreflight {
  project_id: string;
  project_root: string;
  is_git: boolean;
  repo_root: string | null;
  remote: string | null;
  remote_url: string | null;
  branch: string | null;
  base_branch: string | null;
  has_commits: boolean;
  uncommitted: boolean;
  dirty_count: number;
  dirty_files: string[];
  blocked: boolean;
  blockers: CloudBlocker[];
  warnings: CloudWarning[];
}

export interface CloudAttempt {
  attempt_no: number;
  status: string;
  worker_host: string | null;
  extra_instruction: string | null;
  started_at: string | null;
  ended_at: string | null;
  heartbeat_at: string | null;
  exit_code: number | null;
  error_code: string | null;
  error_message: string | null;
}

export interface CloudDiffSummary {
  files_changed: number;
  insertions: number;
  deletions: number;
  files: string[];
}

export interface CloudTask {
  id: string;
  client_request_id: string;
  owner_user: string;
  repo_url: string;
  base_branch: string;
  target_branch: string;
  title: string;
  prompt: string;
  acceptance_criteria: string[];
  worker_type: string;
  status: string;
  current_attempt: number;
  commit_sha: string | null;
  diff_summary: CloudDiffSummary | null;
  result_summary: string | null;
  error_code: string | null;
  error_message: string | null;
  created_at: string;
  updated_at: string;
  attempts: CloudAttempt[];
}

export interface CloudLogEntry {
  id: number;
  attempt_no: number;
  stream: 'stdout' | 'stderr' | 'system' | string;
  content: string;
  created_at: string;
}

export interface CloudLogsPage {
  logs: CloudLogEntry[];
  next_after_id: number;
  has_more: boolean;
}

export interface CloudDiff {
  project_id: string;
  branch: string;
  base_branch: string;
  commit_sha: string | null;
  stat: string;
  diff: string;
  truncated: boolean;
}

export interface DispatchPayload {
  project_id: string;
  client_request_id: string;
  title: string;
  prompt: string;
  acceptance_criteria: string[];
  worker_type?: 'docker';
  base_branch?: string;
}

export interface CloudErrorInfo {
  code: string;
  message: string;
}

/** Idempotency key for POST /tasks; one per user confirmation. */
export function newClientRequestId(): string {
  try {
    const uuid = globalThis.crypto?.randomUUID?.();
    if (uuid) return uuid;
  } catch {
    // Older WebViews: fall through to a timestamp + random suffix.
  }
  return `req-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

/** `api` throws ApiError whose detail is the JSON body of the daemon error. */
export function cloudErrorInfo(error: unknown): CloudErrorInfo {
  if (error instanceof ApiError) {
    try {
      const parsed = JSON.parse(error.detail) as {
        code?: unknown;
        message?: unknown;
        detail?: { code?: unknown; message?: unknown };
      };
      const source = parsed.detail && typeof parsed.detail === 'object'
        ? parsed.detail
        : parsed;
      if (typeof source.code === 'string' || typeof source.message === 'string') {
        return {
          code: typeof source.code === 'string' ? source.code : `HTTP_${error.status}`,
          message: typeof source.message === 'string' ? source.message : error.detail,
        };
      }
    } catch {
      // Plain-text detail.
    }
    return { code: `HTTP_${error.status}`, message: error.detail };
  }
  return {
    code: 'CLOUD_UNREACHABLE',
    message: error instanceof Error ? error.message : String(error),
  };
}

function projectQuery(projectId: string): string {
  return encodeURIComponent(projectId);
}

export function getCloudSettings(): Promise<CloudSettings> {
  return api<CloudSettings>('/api/v2/cloud/settings');
}

export function saveCloudSettings(patch: {
  base_url?: string;
  token?: string;
}): Promise<CloudSettings> {
  return api<CloudSettings>('/api/v2/cloud/settings', {
    method: 'PUT',
    body: JSON.stringify(patch),
  });
}

export function testCloudConnection(): Promise<CloudTestResult> {
  return api<CloudTestResult>('/api/v2/cloud/test', { method: 'POST' });
}

export function getCloudModelConfig(): Promise<{ config: CloudModelConfig }> {
  return api<{ config: CloudModelConfig }>('/api/v2/cloud/model-config');
}

export function saveCloudModelConfig(
  patch: CloudModelConfigPatch,
): Promise<{ config: CloudModelConfig }> {
  return api<{ config: CloudModelConfig }>('/api/v2/cloud/model-config', {
    method: 'PUT',
    body: JSON.stringify(patch),
  });
}

export function testCloudModelConfig(): Promise<CloudModelConfigTestResult> {
  return api<CloudModelConfigTestResult>('/api/v2/cloud/model-config/test', {
    method: 'POST',
  });
}

export interface CloudDeployPayload {
  host: string;
  port?: number;
  user?: string;
  api_port?: number;
  private_key?: string;
  repo_url?: string;
  branch?: string;
  pypi_index?: string;
}

export interface CloudDeployJob {
  id: string;
  state: 'running' | 'succeeded' | 'failed' | string;
  logs: string[];
  error: string;
  error_code: string;
  base_url: string;
}

export function startCloudDeploy(
  payload: CloudDeployPayload,
): Promise<{ job: CloudDeployJob }> {
  return api<{ job: CloudDeployJob }>('/api/v2/cloud/deploy', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function getCloudDeployJob(
  jobId: string,
): Promise<{ job: CloudDeployJob }> {
  return api<{ job: CloudDeployJob }>(
    `/api/v2/cloud/deploy/${encodeURIComponent(jobId)}`,
  );
}

export function getCloudPreflight(
  projectId: string,
  baseBranch?: string,
): Promise<CloudPreflight> {
  const query = baseBranch
    ? `&base_branch=${encodeURIComponent(baseBranch)}`
    : '';
  return api<CloudPreflight>(
    `/api/v2/cloud/preflight?project_id=${projectQuery(projectId)}${query}`,
  );
}

export async function dispatchCloudTask(
  payload: DispatchPayload,
): Promise<{ task: CloudTask; created: boolean }> {
  return api<{ task: CloudTask; created: boolean }>('/api/v2/cloud/tasks', {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export async function getCloudTask(taskId: string): Promise<CloudTask> {
  const body = await api<{ task: CloudTask }>(
    `/api/v2/cloud/tasks/${encodeURIComponent(taskId)}`,
  );
  return body.task;
}

export function getCloudLogs(
  taskId: string,
  afterId = 0,
  limit = 200,
): Promise<CloudLogsPage> {
  return api<CloudLogsPage>(
    `/api/v2/cloud/tasks/${encodeURIComponent(taskId)}/logs?after_id=${afterId}&limit=${limit}`,
  );
}

export async function retryCloudTask(
  taskId: string,
  extraInstruction?: string,
): Promise<CloudTask> {
  const body = await api<{ task: CloudTask }>(
    `/api/v2/cloud/tasks/${encodeURIComponent(taskId)}/retry`,
    {
      method: 'POST',
      body: JSON.stringify(
        extraInstruction ? { extra_instruction: extraInstruction } : {},
      ),
    },
  );
  return body.task;
}

export async function cancelCloudTask(taskId: string): Promise<CloudTask> {
  const body = await api<{ task: CloudTask }>(
    `/api/v2/cloud/tasks/${encodeURIComponent(taskId)}/cancel`,
    { method: 'POST' },
  );
  return body.task;
}

export function getCloudDiff(
  taskId: string,
  projectId: string,
  baseBranch?: string,
): Promise<CloudDiff> {
  const query = baseBranch
    ? `&base_branch=${encodeURIComponent(baseBranch)}`
    : '';
  return api<CloudDiff>(
    `/api/v2/cloud/tasks/${encodeURIComponent(taskId)}/diff?project_id=${projectQuery(projectId)}${query}`,
  );
}

export function checkoutCloudTask(
  taskId: string,
  projectId: string,
): Promise<{ branch: string; commit_sha: string | null }> {
  return api(
    `/api/v2/cloud/tasks/${encodeURIComponent(taskId)}/checkout`,
    { method: 'POST', body: JSON.stringify({ project_id: projectId }) },
  );
}

export function mergeCloudTask(
  taskId: string,
  projectId: string,
  baseBranch?: string,
): Promise<{ branch: string; merged_into: string; commit_sha: string | null }> {
  return api(
    `/api/v2/cloud/tasks/${encodeURIComponent(taskId)}/merge`,
    {
      method: 'POST',
      body: JSON.stringify({
        project_id: projectId,
        ...(baseBranch ? { base_branch: baseBranch } : {}),
      }),
    },
  );
}
