// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

// @vitest-environment jsdom

/**
 * Global settings saves as you go, like project settings. It used to end in a
 * single Save button below thirteen sections — every one of which, except the
 * five fields this page owns, had been saving itself all along.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';

const api = vi.hoisted(() => vi.fn());
vi.mock('../config', async (orig) => ({ ...(await orig<typeof import('../config')>()), api }));
vi.mock('../hooks/useCredentialCards', () => ({
  useCredentialCards: () => ({ cards: [], defaultCardId: null }),
}));
// The self-saving sections are not under test; stub them out.
vi.mock('./CredentialCards', () => ({ default: () => null }));
vi.mock('./PairPhone', () => ({ default: () => null }));
vi.mock('./SubAgentSettings', () => ({ default: () => null }));
vi.mock('./ConnectorSettings', () => ({ default: () => null }));
// The rail is stubbed; its section-scroll helper stays real (the deep link uses it).
vi.mock('./SettingsRail', async (orig) => ({
  ...(await orig<typeof import('./SettingsRail')>()),
  default: () => null,
}));

import GlobalSettings, { requestedSettingsSection } from './GlobalSettings';

const SETTINGS = {
  user_preferences_content: 'I like short answers',
  scratch_workspace: '/tmp/scratch',
  llm: {},
};

async function renderLoaded() {
  render(<GlobalSettings onBack={vi.fn()} />);
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
}

function puts() {
  return api.mock.calls
    .filter(([, opts]) => opts?.method === 'PUT')
    .map(([path, opts]) => [path, JSON.parse(opts.body)]);
}

beforeEach(() => {
  vi.useFakeTimers();
  api.mockReset();
  api.mockResolvedValue({});
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({
    json: async () => (String(url).endsWith('/settings') ? SETTINGS : {}),
  })));
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('GlobalSettings — autosave', () => {
  it('has no Save button', async () => {
    await renderLoaded();
    expect(screen.queryByTestId('global-settings-save')).not.toBeInTheDocument();
    expect(screen.getByTestId('global-settings-autosave-hint')).toBeInTheDocument();
  });

  it('saves a typed field after a pause, as a patch of that field only', async () => {
    await renderLoaded();
    const aboutYou = screen.getByDisplayValue('I like short answers');
    fireEvent.change(aboutYou, { target: { value: 'I like long answers' } });
    expect(puts()).toEqual([]);
    await act(async () => { await vi.advanceTimersByTimeAsync(900); });
    expect(puts()).toEqual([
      ['/api/v2/settings', { user_preferences_content: 'I like long answers' }],
    ]);
  });

  it('saves on leaving the field without waiting out the pause', async () => {
    await renderLoaded();
    const aboutYou = screen.getByDisplayValue('I like short answers');
    fireEvent.change(aboutYou, { target: { value: 'x' } });
    fireEvent.blur(aboutYou);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(puts()).toEqual([['/api/v2/settings', { user_preferences_content: 'x' }]]);
  });

  it('never sends an emptied Quick Tasks workspace', async () => {
    await renderLoaded();
    fireEvent.change(screen.getByDisplayValue('/tmp/scratch'), { target: { value: '' } });
    await act(async () => { await vi.advanceTimersByTimeAsync(900); });
    expect(puts()).toEqual([]);
  });
});

// Keyless onboarding (contract §4): the composer's "API key required" row
// opens Global Settings at the LLM cards block via detail.section → App →
// this prop.
describe('GlobalSettings — section deep link', () => {
  it('scrolls the named data-settings-section into view once loaded', async () => {
    const scrolled: string[] = [];
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolled.push(this.getAttribute('data-settings-section') ?? '');
    } as typeof Element.prototype.scrollIntoView;
    try {
      render(<GlobalSettings onBack={vi.fn()} scrollToSection="llm" />);
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      expect(scrolled).toContain('llm');
      expect(scrolled.every((id) => id === 'llm')).toBe(true);
    } finally {
      Element.prototype.scrollIntoView = original;
    }
  });

  it('scrolls nowhere without a section', async () => {
    const spy = vi.fn();
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = spy;
    try {
      await renderLoaded();
      expect(spy).not.toHaveBeenCalled();
    } finally {
      Element.prototype.scrollIntoView = original;
    }
  });
});

describe('requestedSettingsSection — the open-global-settings event', () => {
  it('reads detail.section', () => {
    const e = new CustomEvent('open-global-settings', { detail: { section: 'llm' } });
    expect(requestedSettingsSection(e)).toBe('llm');
  });

  it('a bare event (AgentErrorNotice) asks for no section', () => {
    expect(requestedSettingsSection(new CustomEvent('open-global-settings'))).toBeUndefined();
    expect(requestedSettingsSection(new Event('open-global-settings'))).toBeUndefined();
  });

  it('ignores a malformed section', () => {
    for (const detail of [{ section: '' }, { section: 3 }, 'llm', null]) {
      expect(requestedSettingsSection(new CustomEvent('x', { detail }))).toBeUndefined();
    }
  });
});
