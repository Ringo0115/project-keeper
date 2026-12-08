// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

// @vitest-environment jsdom

/**
 * Spec 078 §5 / D7, reshaped by spec 088 — the panel bar is its own component
 * so it can sit in the drawer's header row; the body shows the Files view and
 * paints no bar of its own. The live Browser view was removed with the
 * browser feature.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import WorkspacePanel, { WorkspacePanelBar } from './WorkspacePanel';

afterEach(() => cleanup());

function renderBar(overrides: Partial<React.ComponentProps<typeof WorkspacePanelBar>> = {}) {
  const props = {
    view: 'files' as const,
    onViewChange: vi.fn(),
    ...overrides,
  };
  const utils = render(<WorkspacePanelBar {...props} />);
  return { ...utils, props };
}

describe('WorkspacePanelBar — the view switch', () => {
  it('renders a single Files tab', () => {
    renderBar();
    expect(screen.getAllByRole('tablist')).toHaveLength(1);
    expect(screen.getAllByRole('tab')).toHaveLength(1);
    expect(screen.getByRole('tab', { name: 'Files' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.queryByRole('tab', { name: 'Browser' })).toBeNull();
  });
});

// Spec 137 gaps 1 + 2: maximize (the Files tab's replacement) and upload
// live in the panel bar.
describe('WorkspacePanelBar — maximize and upload', () => {
  it('offers Full width when docked and Restore when maximized', () => {
    const onToggleMaximize = vi.fn();
    const { rerender, props } = renderBar({ onToggleMaximize, maximized: false });
    fireEvent.click(screen.getByTestId('panel-maximize'));
    expect(onToggleMaximize).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('panel-maximize')).toHaveAttribute('aria-label', 'Full width');
    expect(screen.getByTestId('panel-maximize')).toHaveAttribute('data-tour', 'panel-maximize');

    rerender(<WorkspacePanelBar {...props} onToggleMaximize={onToggleMaximize} maximized />);
    expect(screen.queryByTestId('panel-maximize')).toBeNull();
    fireEvent.click(screen.getByTestId('panel-restore'));
    expect(onToggleMaximize).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId('panel-restore')).toHaveAttribute('aria-label', 'Restore panel width');
  });

  it('has no maximize control without a handler (the phone sheet has none)', () => {
    renderBar();
    expect(screen.queryByTestId('panel-maximize')).toBeNull();
    expect(screen.queryByTestId('panel-restore')).toBeNull();
  });

  it('shows Upload and reports a click', () => {
    const onUpload = vi.fn();
    renderBar({ onUpload });
    fireEvent.click(screen.getByTestId('panel-upload'));
    expect(onUpload).toHaveBeenCalledTimes(1);
  });

  it('disables Upload while an upload is in flight', () => {
    renderBar({ onUpload: vi.fn(), uploading: true });
    expect(screen.getByTestId('panel-upload')).toBeDisabled();
    expect(screen.getByTestId('panel-upload')).toHaveAttribute('aria-label', 'Uploading…');
  });
});

describe('WorkspacePanel — the body', () => {
  it('shows the Files body', () => {
    render(<WorkspacePanel view="files" files={<div data-testid="files-body" />} />);
    expect(screen.getByTestId('files-body')).toBeInTheDocument();
  });

  it('paints no bar of its own — the switch lives in the drawer header (spec 088)', () => {
    render(<WorkspacePanel view="files" files={<div />} />);
    expect(screen.queryByRole('tablist')).toBeNull();
    expect(screen.queryByRole('button')).toBeNull();
  });
});
