// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import CloudExecutionSettings from './CloudExecutionSettings';

function json(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => JSON.stringify(body),
    json: async () => body,
  } as Response;
}

const MODEL_CONFIG = {
  provider: 'anthropic',
  base_url: 'https://opencode.ai/inference/go/anthropic',
  model: 'deepseek-v4.1-flash',
  max_tokens: 8192,
  max_steps: 30,
  context_window: 65536,
  reasoning_effort: 'off',
  api_key_set: true,
  api_key_hint: '••••a1b2',
  configured: true,
  source: 'saved',
  updated_at: '2026-12-16T05:00:00Z',
};

function mockFetch(handler: (url: string, init?: RequestInit) => Response) {
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input.toString();
    return handler(url, init);
  });
  vi.stubGlobal('fetch', fn);
  return fn;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('CloudExecutionSettings', () => {
  it('loads, saves the url and token, and tests the connection', async () => {
    const fetchMock = mockFetch((url, init) => {
      if (url.includes('/api/v2/cloud/settings')) {
        if (init?.method === 'PUT') {
          const patch = JSON.parse(String(init.body));
          return json({
            base_url: patch.base_url,
            token_set: true,
            configured: Boolean(patch.base_url),
          });
        }
        return json({
          base_url: 'https://cloud.example.com',
          token_set: false,
          configured: true,
        });
      }
      if (url.includes('/api/v2/cloud/test')) {
        return json({ ok: true, stage: 'auth', code: null, message: 'ok' });
      }
      if (url.includes('/api/v2/cloud/model-config')) {
        return json({ config: MODEL_CONFIG });
      }
      return json({}, 404);
    });

    render(<CloudExecutionSettings />);
    const url = await screen.findByDisplayValue('https://cloud.example.com');
    expect(url).toBeInTheDocument();

    fireEvent.change(screen.getByTestId('cloud-token'), {
      target: { value: 'secret-token' },
    });
    fireEvent.click(screen.getByTestId('cloud-save'));

    await waitFor(() => {
      const put = fetchMock.mock.calls.find(
        ([, init]) => (init as RequestInit | undefined)?.method === 'PUT',
      );
      expect(put).toBeTruthy();
      expect(JSON.parse(String((put![1] as RequestInit).body))).toEqual({
        base_url: 'https://cloud.example.com',
        token: 'secret-token',
      });
    });
    expect(await screen.findByText('Saved')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('cloud-test'));
    expect(await screen.findByText(/Connected/)).toBeInTheDocument();
  });

  it('shows a clear failure when the connection test fails', async () => {
    mockFetch((url) => {
      if (url.includes('/api/v2/cloud/settings')) {
        return json({ base_url: 'https://cloud.example.com', token_set: true, configured: true });
      }
      if (url.includes('/api/v2/cloud/model-config')) {
        return json({ config: MODEL_CONFIG });
      }
      return json({
        ok: false,
        stage: 'auth',
        code: 'UNAUTHORIZED',
        message: 'invalid bearer token',
      });
    });

    render(<CloudExecutionSettings />);
    await screen.findByDisplayValue('https://cloud.example.com');
    fireEvent.click(screen.getByTestId('cloud-test'));
    expect(
      await screen.findByText(/invalid bearer token/),
    ).toBeInTheDocument();
  });

  it('loads, saves and tests the cloud model configuration', async () => {
    const fetchMock = mockFetch((url, init) => {
      if (url.includes('/api/v2/cloud/settings')) {
        return json({
          base_url: 'https://cloud.example.com',
          token_set: true,
          configured: true,
        });
      }
      if (url.endsWith('/api/v2/cloud/model-config/test')) {
        return json({
          ok: true,
          code: null,
          message: 'model call succeeded',
          provider: 'anthropic',
          model: 'claude-sonnet-4-5',
          latency_ms: 840,
        });
      }
      if (url.includes('/api/v2/cloud/model-config')) {
        if (init?.method === 'PUT') {
          const patch = JSON.parse(String(init.body));
          return json({
            config: {
              ...MODEL_CONFIG,
              ...patch,
              api_key_set: Boolean(patch.api_key) || MODEL_CONFIG.api_key_set,
              api_key_hint: '••••new4',
              source: 'saved',
            },
          });
        }
        return json({ config: MODEL_CONFIG });
      }
      return json({}, 404);
    });

    render(<CloudExecutionSettings />);
    const provider = await screen.findByTestId('cloud-model-provider');
    expect(provider).toHaveValue('anthropic');
    expect(screen.getByTestId('cloud-model-name')).toHaveValue(
      'deepseek-v4.1-flash',
    );
    expect(screen.getByTestId('cloud-model-api-key')).toHaveAttribute(
      'placeholder',
      expect.stringContaining('••••a1b2'),
    );

    fireEvent.change(screen.getByTestId('cloud-model-name'), {
      target: { value: 'claude-sonnet-4-5' },
    });
    fireEvent.change(screen.getByTestId('cloud-reasoning-effort'), {
      target: { value: 'high' },
    });
    fireEvent.change(screen.getByTestId('cloud-model-api-key'), {
      target: { value: 'sk-new-key' },
    });
    fireEvent.click(screen.getByTestId('cloud-model-save'));

    await waitFor(() => {
      const put = fetchMock.mock.calls.find(
        ([url, init]) =>
          String(url).includes('/api/v2/cloud/model-config') &&
          (init as RequestInit | undefined)?.method === 'PUT',
      );
      expect(put).toBeTruthy();
      expect(JSON.parse(String((put![1] as RequestInit).body))).toMatchObject({
        provider: 'anthropic',
        model: 'claude-sonnet-4-5',
        reasoning_effort: 'high',
        api_key: 'sk-new-key',
      });
    });
    expect(await screen.findByText('Model configuration saved')).toBeInTheDocument();
    expect(screen.getByTestId('cloud-model-api-key')).toHaveValue('');

    fireEvent.click(screen.getByTestId('cloud-model-test'));
    expect(
      await screen.findByText(/Model call succeeded: claude-sonnet-4-5 \(840 ms\)/),
    ).toBeInTheDocument();
  });

  it('deploys to a cloud server and reloads the saved settings', async () => {
    let settingsCalls = 0;
    let jobPolls = 0;
    const fetchMock = mockFetch((url, init) => {
      if (url.includes('/api/v2/cloud/settings')) {
        settingsCalls += 1;
        if (settingsCalls === 1) {
          return json({ base_url: '', token_set: false, configured: false });
        }
        return json({
          base_url: 'http://203.0.113.10',
          token_set: true,
          configured: true,
        });
      }
      if (url.endsWith('/api/v2/cloud/deploy') && init?.method === 'POST') {
        return json({
          job: {
            id: 'job-1',
            state: 'running',
            logs: ['connecting...'],
            error: '',
            error_code: '',
            base_url: '',
          },
        });
      }
      if (url.includes('/api/v2/cloud/deploy/job-1')) {
        jobPolls += 1;
        return json({
          job: {
            id: 'job-1',
            state: 'succeeded',
            logs: [
              'connecting...',
              '[deploy] cloud services started',
              'cloud is ready at http://203.0.113.10',
            ],
            error: '',
            error_code: '',
            base_url: 'http://203.0.113.10',
          },
        });
      }
      if (url.includes('/api/v2/cloud/model-config')) {
        return json({ config: { ...MODEL_CONFIG, source: 'env' } });
      }
      return json({}, 404);
    });

    render(<CloudExecutionSettings />);
    await screen.findByTestId('cloud-deploy-start');
    fireEvent.change(screen.getByTestId('cloud-deploy-host'), {
      target: { value: '203.0.113.10' },
    });
    fireEvent.change(screen.getByTestId('cloud-deploy-user'), {
      target: { value: 'ubuntu' },
    });
    fireEvent.click(screen.getByTestId('cloud-deploy-start'));

    expect(
      await screen.findByTestId('cloud-deploy-success', {}, { timeout: 4000 }),
    ).toBeInTheDocument();
    const post = fetchMock.mock.calls.find(
      ([url, init]) =>
        String(url).endsWith('/api/v2/cloud/deploy') &&
        (init as RequestInit | undefined)?.method === 'POST',
    );
    expect(post).toBeTruthy();
    expect(JSON.parse(String((post![1] as RequestInit).body))).toMatchObject({
      host: '203.0.113.10',
      user: 'ubuntu',
      port: 22,
      api_port: 80,
    });
    await waitFor(() => {
      expect(screen.getByTestId('cloud-base-url')).toHaveValue(
        'http://203.0.113.10',
      );
    });
    expect(screen.getByTestId('cloud-deploy-logs').textContent).toContain(
      'cloud services started',
    );
    expect(jobPolls).toBeGreaterThanOrEqual(1);
  });
});
