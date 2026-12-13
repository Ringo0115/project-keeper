// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import CloudDispatchCard from './CloudDispatchCard';
import type { CloudPreflight } from './cloudApi';

const preflight: CloudPreflight = {
  project_id: 'p1',
  project_root: '/repo',
  is_git: true,
  repo_root: '/repo',
  remote: 'origin',
  remote_url: 'https://***@example.com/acme/app.git',
  branch: 'main',
  base_branch: 'main',
  has_commits: true,
  uncommitted: true,
  dirty_count: 1,
  dirty_files: ['src/a.ts'],
  blocked: false,
  blockers: [],
  warnings: [
    {
      code: 'UNCOMMITTED_CHANGES',
      message: '本地未提交改动不会同步到云端。',
      count: 1,
      files: ['src/a.ts'],
    },
  ],
};

function renderCard(overrides: Partial<React.ComponentProps<typeof CloudDispatchCard>> = {}) {
  const props = {
    text: '修复登录',
    title: 'Fix login',
    acceptance: '测试全绿',
    preflight,
    loading: false,
    busy: false,
    error: null,
    hasAttachments: false,
    onTitleChange: vi.fn(),
    onAcceptanceChange: vi.fn(),
    onCancel: vi.fn(),
    onConfirm: vi.fn(),
    ...overrides,
  };
  render(<CloudDispatchCard {...props} />);
  return props;
}

describe('CloudDispatchCard', () => {
  it('shows the spec, warnings and confirms', () => {
    const props = renderCard();
    expect(screen.getByTestId('cloud-dispatch-goal')).toHaveTextContent('修复登录');
    expect(screen.getByTestId('cloud-dispatch-repo')).toHaveTextContent('main');
    expect(screen.getByTestId('cloud-dispatch-warning')).toHaveTextContent(
      '本地未提交改动不会同步到云端',
    );
    fireEvent.click(screen.getByTestId('cloud-dispatch-confirm'));
    expect(props.onConfirm).toHaveBeenCalledTimes(1);
  });

  it('blocks dispatch when the project cannot be dispatched', () => {
    renderCard({
      preflight: {
        ...preflight,
        blocked: true,
        blockers: [{ code: 'NOT_A_GIT_REPO', message: '不是 Git 仓库' }],
      },
    });
    expect(screen.getByTestId('cloud-dispatch-blocked')).toHaveTextContent('不是 Git 仓库');
    expect(screen.getByTestId('cloud-dispatch-confirm')).toBeDisabled();
  });

  it('links a missing configuration to the cloud settings section', () => {
    const listener = vi.fn();
    window.addEventListener('open-global-settings', listener);
    renderCard({
      error: { code: 'CLOUD_NOT_CONFIGURED', message: 'not configured' },
    });
    fireEvent.click(screen.getByText('Open cloud settings'));
    expect(listener).toHaveBeenCalledTimes(1);
    expect((listener.mock.calls[0][0] as CustomEvent).detail).toEqual({
      section: 'cloud',
    });
    window.removeEventListener('open-global-settings', listener);
  });

  it('cancels without dispatching', () => {
    const props = renderCard();
    fireEvent.click(screen.getByTestId('cloud-dispatch-cancel'));
    expect(props.onCancel).toHaveBeenCalledTimes(1);
    expect(props.onConfirm).not.toHaveBeenCalled();
  });
});
