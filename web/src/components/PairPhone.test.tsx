// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// SPDX-License-Identifier: GPL-3.0-or-later

// @vitest-environment jsdom

import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';

const api = vi.hoisted(() => vi.fn());
vi.mock('../config', () => ({
  api,
  ApiError: class ApiError extends Error {
    status = 0;
    detail = '';
  },
}));

import { LocaleProvider } from '../i18n/LocaleContext';
import PairPhone from './PairPhone';

interface Status {
  installed: boolean;
  running: boolean;
  needs_login: boolean;
  dns_name: string | null;
  url: string | null;
  serve_enabled: boolean;
  port: number;
  error: string | null;
}

function status(overrides: Partial<Status> = {}): Status {
  return {
    installed: true,
    running: true,
    needs_login: false,
    dns_name: 'keeper-pc.tailnet-abc.ts.net',
    url: 'https://keeper-pc.tailnet-abc.ts.net',
    serve_enabled: false,
    port: 8123,
    error: null,
    ...overrides,
  };
}

function renderCard() {
  render(
    <LocaleProvider>
      <PairPhone />
    </LocaleProvider>,
  );
}

afterEach(() => {
  cleanup();
  api.mockReset();
});

describe('PairPhone (Tailscale remote access)', () => {
  it('shows install guidance when Tailscale is missing', async () => {
    api.mockResolvedValue(status({ installed: false, running: false, url: null }));

    renderCard();

    expect(
      await screen.findByText('Tailscale is not installed'),
    ).toBeInTheDocument();
    expect(screen.getByText('Download Tailscale')).toBeInTheDocument();
  });

  it('enables remote access and shows the tailnet address', async () => {
    api
      .mockResolvedValueOnce(status())
      .mockResolvedValueOnce(status({ serve_enabled: true }));

    renderCard();

    expect(
      await screen.findByText('Remote access is not enabled yet'),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByText('Enable remote access'));

    expect(
      await screen.findByText('https://keeper-pc.tailnet-abc.ts.net'),
    ).toBeInTheDocument();
    expect(api).toHaveBeenLastCalledWith(
      '/api/v2/network/remote-access/serve',
      { method: 'POST' },
    );
  });

  it('asks the user to sign in when Tailscale needs a login', async () => {
    api.mockResolvedValue(
      status({ running: false, needs_login: true, url: null }),
    );

    renderCard();

    expect(
      await screen.findByText('Tailscale is installed but not signed in'),
    ).toBeInTheDocument();
  });
});
