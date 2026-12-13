// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { beforeEach, describe, expect, it } from 'vitest';
import {
  loadCloudTaskRefs,
  removeCloudTaskRef,
  saveCloudTaskRef,
  type CloudTaskRef,
} from './cloudTaskStore';

function ref(id: string): CloudTaskRef {
  return {
    id,
    title: `Task ${id}`,
    prompt: 'do it',
    acceptance_criteria: [],
    target_branch: `keeper/task-${id}`,
    base_branch: 'main',
    created_at: '2026-12-13T10:00:00Z',
  };
}

beforeEach(() => {
  localStorage.clear();
});

describe('cloudTaskStore', () => {
  it('saves, reloads and de-duplicates cards by project', () => {
    saveCloudTaskRef('p1', ref('a'));
    saveCloudTaskRef('p1', ref('b'));
    saveCloudTaskRef('p1', ref('a'));

    const loaded = loadCloudTaskRefs('p1');
    expect(loaded.map((item) => item.id)).toEqual(['a', 'b']);
    expect(loadCloudTaskRefs('p2')).toEqual([]);
  });

  it('removes a card', () => {
    saveCloudTaskRef('p1', ref('a'));
    saveCloudTaskRef('p1', ref('b'));
    expect(removeCloudTaskRef('p1', 'a').map((item) => item.id)).toEqual(['b']);
    expect(loadCloudTaskRefs('p1').map((item) => item.id)).toEqual(['b']);
  });

  it('ignores unreadable storage', () => {
    localStorage.setItem('keeper.cloud.tasks.p1', '{not json');
    expect(loadCloudTaskRefs('p1')).toEqual([]);
  });
});
