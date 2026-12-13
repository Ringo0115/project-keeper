// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

/** Local persistence for the cloud task cards shown in a project's chat.
 *
 * The cloud control plane is the source of truth for status; this store keeps
 * only the ids and the spec the user confirmed, so a reload can rebuild the
 * cards and resume polling (AC-04).
 */

export interface CloudTaskRef {
  id: string;
  title: string;
  prompt: string;
  acceptance_criteria: string[];
  target_branch: string;
  base_branch: string;
  created_at: string;
}

const PREFIX = 'keeper.cloud.tasks.';
const LIMIT = 20;

function key(projectId: string): string {
  return `${PREFIX}${projectId}`;
}

function isRef(value: unknown): value is CloudTaskRef {
  if (!value || typeof value !== 'object') return false;
  const item = value as Partial<CloudTaskRef>;
  return (
    typeof item.id === 'string' &&
    typeof item.title === 'string' &&
    typeof item.prompt === 'string' &&
    Array.isArray(item.acceptance_criteria) &&
    typeof item.target_branch === 'string' &&
    typeof item.base_branch === 'string' &&
    typeof item.created_at === 'string'
  );
}

export function loadCloudTaskRefs(projectId: string): CloudTaskRef[] {
  try {
    const raw = localStorage.getItem(key(projectId));
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(isRef).slice(0, LIMIT);
  } catch {
    return [];
  }
}

export function saveCloudTaskRef(
  projectId: string,
  ref: CloudTaskRef,
): CloudTaskRef[] {
  const next = [ref, ...loadCloudTaskRefs(projectId).filter((item) => item.id !== ref.id)]
    .slice(0, LIMIT);
  try {
    localStorage.setItem(key(projectId), JSON.stringify(next));
  } catch {
    // Storage disabled or full: the card still lives for this session.
  }
  return next;
}

export function removeCloudTaskRef(
  projectId: string,
  taskId: string,
): CloudTaskRef[] {
  const next = loadCloudTaskRefs(projectId).filter((item) => item.id !== taskId);
  try {
    localStorage.setItem(key(projectId), JSON.stringify(next));
  } catch {
    // Ignore storage failures; the in-memory list is still updated by caller.
  }
  return next;
}
