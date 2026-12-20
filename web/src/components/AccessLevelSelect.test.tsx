// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

// @vitest-environment jsdom

/**
 * The composer's Agent permission selector: the same global
 * `permission_mode` field Global Settings edits, offered where the user is
 * about to ask for work.
 */

import { render, screen, cleanup, fireEvent, act } from '@testing-library/react';
import { describe, it, expect, vi, afterEach } from 'vitest';

import AccessLevelSelect from './AccessLevelSelect';
import { LocaleProvider } from '../i18n/LocaleContext';

afterEach(() => {
  cleanup();
  localStorage.removeItem('keeper.locale');
});

const trigger = () => screen.getByTestId('composer-access');

describe('AccessLevelSelect', () => {
  it('names the current mode; the explanation is a hover title, not text', () => {
    const { unmount } = render(<AccessLevelSelect value="workspace-write" onChange={vi.fn()} />);
    expect(trigger().textContent).toContain('Project write');
    expect(trigger().getAttribute('data-level')).toBe('workspace-write');
    expect(trigger().getAttribute('title')).toContain('How much the agent may do');
    unmount();
    render(<AccessLevelSelect value="full-access" onChange={vi.fn()} />);
    expect(trigger().textContent).toContain('Full access');
    expect(trigger().getAttribute('data-level')).toBe('full-access');
  });

  it('the label collapses to the icon on a narrow composer', () => {
    render(<AccessLevelSelect value="workspace-write" onChange={vi.fn()} />);
    const label = screen.getByTestId('composer-access-label');
    expect(label.className).toContain('@max-[440px]/composer:hidden');
  });

  it('is a popup trigger, so Esc-to-stop yields to it while open', () => {
    render(<AccessLevelSelect value="workspace-write" onChange={vi.fn()} />);
    expect(trigger().getAttribute('aria-haspopup')).toBe('menu');
    fireEvent.click(trigger());
    expect(trigger().getAttribute('aria-expanded')).toBe('true');
  });

  it('lists all four modes, checks the current one, and reports the pick', async () => {
    const onChange = vi.fn().mockResolvedValue(true);
    render(<AccessLevelSelect value="workspace-write" onChange={onChange} />);
    fireEvent.click(trigger());
    const items = screen.getAllByRole('menuitemradio');
    expect(items.map((i) => i.textContent)).toEqual([
      'Read-only',
      'Project write',
      'Project write (worktree)',
      'Full access',
    ]);
    expect(items.map((i) => i.getAttribute('aria-checked'))).toEqual(['false', 'true', 'false', 'false']);
    await act(async () => { fireEvent.click(items[3]); });
    expect(onChange).toHaveBeenCalledWith('full-access');
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('offers the worktree variant only when the project can create one', async () => {
    const onChange = vi.fn().mockResolvedValue(true);
    render(<AccessLevelSelect value="workspace-write-worktree" onChange={onChange} />);
    expect(trigger().getAttribute('data-level')).toBe('workspace-write-worktree');
    expect(trigger().textContent).toContain('Project write (worktree)');
    fireEvent.click(trigger());
    expect(screen.getAllByRole('menuitemradio').map((i) => i.textContent)).toEqual([
      'Read-only',
      'Project write',
      'Project write (worktree)',
      'Full access',
    ]);
    cleanup();
    render(<AccessLevelSelect value="workspace-write" onChange={onChange} showWorktree={false} />);
    fireEvent.click(trigger());
    expect(screen.getAllByRole('menuitemradio').map((i) => i.textContent)).toEqual([
      'Read-only',
      'Project write',
      'Full access',
    ]);
  });

  it('picking the current mode changes nothing', async () => {
    const onChange = vi.fn().mockResolvedValue(true);
    render(<AccessLevelSelect value="full-access" onChange={onChange} />);
    fireEvent.click(trigger());
    const items = screen.getAllByRole('menuitemradio');
    await act(async () => { fireEvent.click(items[items.length - 1]); });
    expect(onChange).not.toHaveBeenCalled();
  });

  it('Esc and a press outside close the menu', () => {
    render(<AccessLevelSelect value="workspace-write" onChange={vi.fn()} />);
    fireEvent.click(trigger());
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('menu')).toBeNull();
    fireEvent.click(trigger());
    fireEvent.mouseDown(document.body);
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('zh copy', () => {
    localStorage.setItem('keeper.locale', 'zh');
    render(
      <LocaleProvider>
        <AccessLevelSelect value="full-access" onChange={vi.fn()} />
      </LocaleProvider>,
    );
    expect(trigger().textContent).toContain('完全访问');
    fireEvent.click(trigger());
    expect(screen.getAllByRole('menuitemradio').map((i) => i.textContent)).toEqual([
      '只读',
      '项目内写',
      '项目内写（启用 worktree）',
      '完全访问',
    ]);
  });
});

describe('AccessLevelSelect — keyboard (2026-12-02)', () => {
  const items = () => screen.getAllByRole('menuitemradio');
  const key = (k: string) => fireEvent.keyDown(document.activeElement!, { key: k });

  it('ArrowDown on the trigger opens on the checked item; Up/Down wrap, Home/End jump', () => {
    render(<AccessLevelSelect value="workspace-write" onChange={vi.fn()} />);
    trigger().focus();
    key('ArrowDown');
    expect(document.activeElement).toBe(items()[1]); // Project write is checked
    key('ArrowDown');
    expect(document.activeElement).toBe(items()[2]);
    key('ArrowDown');
    expect(document.activeElement).toBe(items()[3]);
    key('ArrowDown');
    expect(document.activeElement).toBe(items()[0]);
    key('ArrowUp');
    expect(document.activeElement).toBe(items()[3]);
    key('Home');
    expect(document.activeElement).toBe(items()[0]);
    key('End');
    expect(document.activeElement).toBe(items()[3]);
  });

  it('a pick returns the focus to the trigger and saves', () => {
    const onChange = vi.fn();
    render(<AccessLevelSelect value="workspace-write" onChange={onChange} />);
    trigger().focus();
    key('ArrowDown');
    key('Home');
    fireEvent.click(document.activeElement!);
    expect(onChange).toHaveBeenCalledWith('read-only');
    expect(screen.queryByRole('menu')).toBeNull();
    expect(document.activeElement).toBe(trigger());
  });

  it('Esc closes and returns the focus to the trigger', () => {
    render(<AccessLevelSelect value="workspace-write" onChange={vi.fn()} />);
    trigger().focus();
    key('ArrowUp');
    expect(document.activeElement).toBe(items()[3]);
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('menu')).toBeNull();
    expect(document.activeElement).toBe(trigger());
  });
});
