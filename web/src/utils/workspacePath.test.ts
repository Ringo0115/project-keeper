// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

import { describe, expect, it } from 'vitest';
import { absoluteWorkspacePath } from './workspacePath';

describe('absoluteWorkspacePath', () => {
  it('joins a Windows workspace with backslashes', () => {
    expect(absoluteWorkspacePath('E:\\study\\prac\\tests', 'docs/plan.md')).toBe(
      'E:\\study\\prac\\tests\\docs\\plan.md',
    );
  });

  it('keeps a POSIX workspace on forward slashes', () => {
    expect(absoluteWorkspacePath('/home/me/repo', 'src/app.ts')).toBe('/home/me/repo/src/app.ts');
  });

  it('returns the workspace root itself for the empty relative path', () => {
    expect(absoluteWorkspacePath('E:\\repo', '')).toBe('E:\\repo');
    expect(absoluteWorkspacePath('E:\\repo\\', '')).toBe('E:\\repo');
    expect(absoluteWorkspacePath('E:\\repo', 'docs')).toBe('E:\\repo\\docs');
  });

  it('normalizes a leading ./ or / and stray backslashes in the relative path', () => {
    expect(absoluteWorkspacePath('E:\\repo', './docs/a.md')).toBe('E:\\repo\\docs\\a.md');
    expect(absoluteWorkspacePath('E:\\repo', '/docs/a.md')).toBe('E:\\repo\\docs\\a.md');
    expect(absoluteWorkspacePath('E:\\repo', 'docs\\a.md')).toBe('E:\\repo\\docs\\a.md');
  });

  it('falls back to the relative path when no workspace is known', () => {
    expect(absoluteWorkspacePath(undefined, 'docs/plan.md')).toBe('docs/plan.md');
  });
});
