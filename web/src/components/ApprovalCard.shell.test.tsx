// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import ApprovalCard from './ApprovalCard';

vi.mock('../hooks/useAgent', () => ({
  useAgent: () => ({
    approveToolCall: vi.fn(),
    denyToolCall: vi.fn(),
  }),
}));

const base = {
  what: 'shell: echo hi',
  tool_name: 'shell',
  tool_call_id: 'call-1',
  recent_activity: [],
};

describe('ApprovalCard — shell command detail and argv fallback (P0-4)', () => {
  it('prefers backend detail over tool_args when rendering a shell command', () => {
    render(
      <ApprovalCard
        approval={{
          ...base,
          tool_args: { argv: ['echo', 'hi'] },
          detail: '$ echo hi\ncwd: /repo',
        }}
        projectId="p1"
        sessionId="s1"
      />,
    );
    const code = screen.getByText(/\$ echo hi/);
    expect(code.tagName).toBe('CODE');
    expect(code.textContent).toBe('$ echo hi\ncwd: /repo');
  });

  it('falls back to argv when detail is empty', () => {
    render(
      <ApprovalCard
        approval={{
          ...base,
          tool_args: { argv: ['echo', 'hi'] },
          detail: '',
        }}
        projectId="p1"
        sessionId="s1"
      />,
    );
    const code = screen.getByText('echo hi');
    expect(code.tagName).toBe('CODE');
  });

  it('keeps the legacy tool_args.command fallback', () => {
    render(
      <ApprovalCard
        approval={{ ...base, tool_args: { command: 'ls' } }}
        projectId="p1"
        sessionId="s1"
      />,
    );
    const code = screen.getByText('ls');
    expect(code.tagName).toBe('CODE');
  });
});
