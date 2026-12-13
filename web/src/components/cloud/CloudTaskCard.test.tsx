// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import CloudTaskCard from './CloudTaskCard';
import type { CloudTask } from './cloudApi';
import type { CloudTaskRef } from './cloudTaskStore';

const ref: CloudTaskRef = {
  id: 'task-1',
  title: 'Fix login',
  prompt: '修复登录',
  acceptance_criteria: ['测试全绿'],
  target_branch: 'keeper/fix-login-123456',
  base_branch: 'main',
  created_at: '2026-12-13T10:00:00Z',
};

function makeTask(status: string, overrides: Partial<CloudTask> = {}): CloudTask {
  return {
    id: 'task-1',
    client_request_id: 'r1',
    owner_user: '',
    repo_url: 'https://***@example.com/acme/app.git',
    base_branch: 'main',
    target_branch: 'keeper/fix-login-123456',
    title: 'Fix login',
    prompt: '修复登录',
    acceptance_criteria: ['测试全绿'],
    worker_type: 'docker',
    status,
    current_attempt: 1,
    commit_sha: status === 'succeeded' ? 'abc123' : null,
    diff_summary:
      status === 'succeeded'
        ? { files_changed: 2, insertions: 12, deletions: 3, files: ['a.ts', 'b.ts'] }
        : null,
    result_summary: null,
    error_code: status === 'failed' ? 'AGENT_EXECUTION_FAILED' : null,
    error_message: status === 'failed' ? 'agent exited with code 1' : null,
    created_at: '2026-12-13T10:00:00Z',
    updated_at: '2026-12-13T10:05:00Z',
    attempts: [],
    ...overrides,
  };
}

function json(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => JSON.stringify(body),
    json: async () => body,
  } as Response;
}

function installFetch(
  task: () => CloudTask,
  overrides: {
    onCancel?: () => CloudTask;
    onRetry?: () => CloudTask;
    failTask?: () => boolean;
  } = {},
) {
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    void init;
    const url = typeof input === 'string' ? input : input.toString();
    if (url.includes('/logs')) {
      return json({
        logs: [
          { id: 1, attempt_no: 1, stream: 'system', content: 'agent started', created_at: '' },
          { id: 2, attempt_no: 1, stream: 'stdout', content: 'agent done', created_at: '' },
        ],
        next_after_id: 2,
        has_more: false,
      });
    }
    if (url.includes('/diff')) {
      return json({
        project_id: 'p1',
        branch: 'keeper/fix-login-123456',
        base_branch: 'main',
        commit_sha: 'abc123',
        stat: ' a.ts | 2 +-\n',
        diff: 'diff --git a/a.ts b/a.ts\n+hello',
        truncated: false,
      });
    }
    if (url.includes('/checkout')) {
      return json({ branch: 'keeper/fix-login-123456', commit_sha: 'abc123' });
    }
    if (url.includes('/merge')) {
      return json({
        branch: 'keeper/fix-login-123456',
        merged_into: 'main',
        commit_sha: 'abc123',
      });
    }
    if (url.includes('/cancel')) {
      return json({ task: overrides.onCancel?.() ?? makeTask('cancelled') });
    }
    if (url.includes('/retry')) {
      return json({ task: overrides.onRetry?.() ?? makeTask('queued') });
    }
    if (overrides.failTask?.()) {
      throw new TypeError('network down');
    }
    return json({ task: task() });
  });
  vi.stubGlobal('fetch', fn);
  return fn;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('CloudTaskCard', () => {
  it('renders a completed task and exposes logs, diff and checkout', async () => {
    installFetch(() => makeTask('succeeded'));
    render(<CloudTaskCard taskRef={ref} projectId="p1" />);

    await waitFor(() =>
      expect(screen.getByTestId('cloud-task-status')).toHaveTextContent('Completed'),
    );
    expect(screen.getByTestId('cloud-task-summary')).toHaveTextContent('2 files');

    fireEvent.click(screen.getByTestId('cloud-task-logs-toggle'));
    expect(await screen.findByText('agent done')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('cloud-task-diff-toggle'));
    expect(await screen.findByText(/diff --git/)).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('cloud-task-checkout'));
    expect(
      await screen.findByText('Checked out keeper/fix-login-123456'),
    ).toBeInTheDocument();
  });

  it('cancels a running task', async () => {
    installFetch(() => makeTask('running'));
    render(<CloudTaskCard taskRef={ref} projectId="p1" />);

    await waitFor(() =>
      expect(screen.getByTestId('cloud-task-status')).toHaveTextContent('Running'),
    );
    fireEvent.click(screen.getByTestId('cloud-task-cancel'));
    await waitFor(() =>
      expect(screen.getByTestId('cloud-task-status')).toHaveTextContent('Cancelled'),
    );
  });

  it('retries with an optional instruction', async () => {
    const fetchMock = installFetch(() => makeTask('failed'));
    render(<CloudTaskCard taskRef={ref} projectId="p1" />);

    await waitFor(() =>
      expect(screen.getByTestId('cloud-task-status')).toHaveTextContent('Failed'),
    );
    fireEvent.click(screen.getByTestId('cloud-task-retry'));
    fireEvent.change(screen.getByRole('textbox'), {
      target: { value: 'also run lint' },
    });
    fireEvent.click(screen.getByTestId('cloud-task-retry-confirm'));

    await waitFor(() =>
      expect(screen.getByTestId('cloud-task-status')).toHaveTextContent('Queued'),
    );
    const retry = fetchMock.mock.calls.find(([url]) =>
      String(url).includes('/retry'),
    );
    expect(retry).toBeTruthy();
    expect(JSON.parse(String((retry![1] as RequestInit).body))).toEqual({
      extra_instruction: 'also run lint',
    });
  });

  it('shows the offline state and resumes on the online event', async () => {
    let fail = true;
    installFetch(() => makeTask('running'), { failTask: () => fail });
    render(<CloudTaskCard taskRef={ref} projectId="p1" />);

    expect(await screen.findByTestId('cloud-task-offline')).toBeInTheDocument();
    fail = false;
    await act(async () => {
      window.dispatchEvent(new Event('online'));
    });
    await waitFor(() =>
      expect(screen.getByTestId('cloud-task-status')).toHaveTextContent('Running'),
    );
    expect(screen.queryByTestId('cloud-task-offline')).toBeNull();
  });
});
