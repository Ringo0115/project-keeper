// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

/**
 * Absolute on-disk path for a workspace-relative path, as the daemon's
 * workspace tree reports it (`a/b/c`, '' = the workspace root).
 *
 * The string is meant to be pasted into File Explorer / a terminal, so it
 * uses the workspace's own separator: Windows workspaces are backslash paths
 * (`E:\repo`), POSIX workspaces keep `/`. Without a workspace the relative
 * path is the best answer available.
 */
export function absoluteWorkspacePath(workspace: string | undefined, relPath: string): string {
  const rel = relPath
    .replace(/\\/g, '/')
    .replace(/^(?:\.\/|\/)+/, '');
  if (!workspace) return rel;
  const sep = workspace.includes('\\') || /^[A-Za-z]:(?:[\\/]|$)/.test(workspace) ? '\\' : '/';
  const base = workspace.replace(/[\\/]+$/, '');
  const tail = rel
    .split('/')
    .filter((part) => part !== '')
    .join(sep);
  return tail ? `${base}${sep}${tail}` : base;
}
