// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { describe, expect, it } from 'vitest';
import { visibleTreeRows, type SessionTreeNode } from './SessionTreeDialog';

const node = (
  id: string,
  role: string,
  text: string,
  extra: Partial<SessionTreeNode> = {},
): SessionTreeNode => ({
  id,
  parent_id: null,
  type: 'message',
  role,
  text,
  timestamp: 1,
  children: [],
  ...extra,
});

function chain(ids: string[], nodes: Record<string, SessionTreeNode>): SessionTreeNode[] {
  for (let i = 0; i < ids.length - 1; i += 1) {
    nodes[ids[i]].children.push(nodes[ids[i + 1]]);
  }
  return [nodes[ids[0]]];
}

describe('visibleTreeRows', () => {
  it('hides tool noise and keeps a linear conversation flat', () => {
    const nodes: Record<string, SessionTreeNode> = {
      u1: node('u1', 'user', '查一下'),
      a1: node('a1', 'assistant', '工具调用：read_file', { tool_only: true }),
      t1: node('t1', 'tool', '文件内容', { tool_only: true }),
      a2: node('a2', 'assistant', '看完了'),
    };
    const roots = chain(['u1', 'a1', 't1', 'a2'], nodes);
    const rows = visibleTreeRows(roots, { leafId: 'a2' });
    expect(rows.map((r) => [r.node.id, r.depth])).toEqual([['u1', 0], ['a2', 0]]);
  });

  it('keeps the current leaf visible even when it is a tool result', () => {
    const nodes: Record<string, SessionTreeNode> = {
      u1: node('u1', 'user', '查一下'),
      t1: node('t1', 'tool', '文件内容', { tool_only: true }),
    };
    const rows = visibleTreeRows(chain(['u1', 't1'], nodes), { leafId: 't1' });
    expect(rows.map((r) => r.node.id)).toEqual(['u1', 't1']);
  });

  it('indents only at a real fork, not along the branch chains', () => {
    const nodes: Record<string, SessionTreeNode> = {
      u1: node('u1', 'user', 'u1'),
      a1: node('a1', 'assistant', 'a1'),
      u2: node('u2', 'user', 'u2'),
      a2: node('a2', 'assistant', 'a2'),
      u2b: node('u2b', 'user', 'u2-edited'),
      a2b: node('a2b', 'assistant', 'a2-edited'),
    };
    nodes.u1.children.push(nodes.a1);
    nodes.a1.children.push(nodes.u2, nodes.u2b);
    nodes.u2.children.push(nodes.a2);
    nodes.u2b.children.push(nodes.a2b);
    const rows = visibleTreeRows([nodes.u1], { leafId: 'a2b', activePath: ['u1', 'a1', 'u2b', 'a2b'] });
    expect(rows.map((r) => [r.node.id, r.depth])).toEqual([
      ['u1', 0], ['a1', 0], ['u2b', 1], ['a2b', 1], ['u2', 1], ['a2', 1],
    ]);
  });

  it('shows tool calls when asked', () => {
    const nodes: Record<string, SessionTreeNode> = {
      u1: node('u1', 'user', 'u1'),
      t1: node('t1', 'tool', '结果', { tool_only: true }),
      a2: node('a2', 'assistant', 'a2'),
    };
    const rows = visibleTreeRows(chain(['u1', 't1', 'a2'], nodes), { leafId: 'a2', showTools: true });
    expect(rows.map((r) => r.node.id)).toEqual(['u1', 't1', 'a2']);
  });
});
