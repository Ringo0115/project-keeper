// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

// @vitest-environment jsdom

import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import ContextMenu, { type ContextMenuItem } from './ContextMenu';

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

function renderMenu(items: ContextMenuItem[], onClose = vi.fn()) {
  render(
    <ContextMenu
      x={40}
      y={60}
      items={items}
      onClose={onClose}
      ariaLabel="Actions"
      data-testid="ctx-menu"
    />,
  );
  return onClose;
}

describe('ContextMenu', () => {
  it('renders its items, runs the chosen one and closes', () => {
    const onSelect = vi.fn();
    const onClose = renderMenu([{ id: 'copy', label: 'Copy path', onSelect }]);
    fireEvent.click(screen.getByRole('menuitem', { name: 'Copy path' }));
    expect(onSelect).toHaveBeenCalledTimes(1);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('shows the success label briefly when onSelect reports success', async () => {
    vi.useFakeTimers();
    const onSelect = vi.fn(() => Promise.resolve(true));
    const onClose = renderMenu([
      { id: 'copy', label: 'Copy path', successLabel: 'Copied', onSelect },
    ]);
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitem', { name: 'Copy path' }));
      await Promise.resolve();
    });
    expect(screen.getByRole('menuitem', { name: 'Copied' })).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
    await act(async () => {
      vi.advanceTimersByTime(900);
    });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('closes on Escape and on a press outside the menu', () => {
    const onClose = renderMenu([{ id: 'copy', label: 'Copy path', onSelect: vi.fn() }]);
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);
    fireEvent.mouseDown(document.body);
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it('moves focus between items with the arrow keys', async () => {
    renderMenu([
      { id: 'a', label: 'First', onSelect: vi.fn() },
      { id: 'b', label: 'Second', onSelect: vi.fn() },
    ]);
    const first = screen.getByRole('menuitem', { name: 'First' });
    const second = screen.getByRole('menuitem', { name: 'Second' });
    await waitFor(() => expect(first).toHaveFocus());
    fireEvent.keyDown(first, { key: 'ArrowDown' });
    expect(second).toHaveFocus();
    fireEvent.keyDown(second, { key: 'ArrowUp' });
    expect(first).toHaveFocus();
  });
});
