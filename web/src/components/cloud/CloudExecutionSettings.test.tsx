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
});
