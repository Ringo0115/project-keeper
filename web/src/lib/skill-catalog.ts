// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

/**
 * The composer's `/` skill picker data (spec 132): the per-project catalog
 * from `GET /api/v2/projects/{pid}/skill-catalog`, cached per project, and
 * the name matcher.
 */

import { api } from '../config';

export interface SkillCatalogEntry {
  key: string;
  name: string;
  description: string;
  /** Where it was found (project, workspace, agents, claude, codex). Not shown. */
  source: string;
  /** Absolute SKILL.md path; the inject route accepts only catalog paths. */
  path: string;
  dir_name: string;
  /**
   * Spec 166: a command the pinned worker itself reported. A pick puts
   * exactly this in the composer (`/review ` or Codex's `$name `), with no
   * chip and no payload: the worker reads its own invocation.
   */
  invoke?: string;
  /**
   * A keeper host command. The composer runs it; it never reaches the model
   * and never produces a chip. Offered only when the message goes to the
   * manager (a pinned worker has its own command namespace).
   */
  action?: HostCommandAction;
  /** The worker's argument hint (`<pr>`), shown muted after the name. */
  hint?: string;
}

export type HostCommandAction = 'compact' | 'new';

export interface HostCommandStrings {
  compactDescription: string;
  newDescription: string;
}

/** Keeper's own composer commands, listed before installed skills. */
export function hostCommandEntries(strings: HostCommandStrings): SkillCatalogEntry[] {
  return [
    {
      key: 'keeper:compact',
      name: 'compact',
      description: strings.compactDescription,
      source: 'keeper',
      path: '',
      dir_name: 'compact',
      action: 'compact',
    },
    {
      key: 'keeper:new',
      name: 'new',
      description: strings.newDescription,
      source: 'keeper',
      path: '',
      dir_name: 'new',
      action: 'new',
    },
  ];
}

/** Host commands first; an installed skill with the same name is shadowed. */
export function withHostCommands(
  entries: SkillCatalogEntry[],
  commands: SkillCatalogEntry[],
): SkillCatalogEntry[] {
  const names = new Set(commands.map((c) => c.name));
  return [...commands, ...entries.filter((e) => !names.has(e.name))];
}

/**
 * How a picked catalog skill travels (spec 132): the payload the backend
 * re-resolves, plus the pointer block it prepends to the message. Both the
 * optimistic bubble and the WS echo carry the same block.
 */
export function skillSendParts(
  skill: SkillCatalogEntry | null | undefined,
  buildPointerBlock: (s: { name: string; path: string }) => string,
): { payload?: { key: string; path: string }; pointerBlock: string } {
  if (!skill) return { pointerBlock: '' };
  return {
    payload: { key: skill.key, path: skill.path },
    pointerBlock: buildPointerBlock({ name: skill.name, path: skill.path }),
  };
}

/** A cached catalog older than this is refreshed in the background on open. */
export const SKILL_CATALOG_REFRESH_MS = 30_000;

interface CacheEntry {
  entries: SkillCatalogEntry[] | null;
  fetchedAt: number;
  inflight: Promise<SkillCatalogEntry[]> | null;
}

const cache = new Map<string, CacheEntry>();

export function __clearSkillCatalogCacheForTests(): void {
  cache.clear();
}

/** Spec 166: one slot per project and pin (`null` = keeper, no worker). */
function cacheKey(projectId: string, worker: string | null | undefined): string {
  return worker ? `${projectId}\u0000${worker}` : projectId;
}

/** The cached list for `projectId` under this pin, or null before the first fetch lands. */
export function cachedSkillCatalog(
  projectId: string,
  worker?: string | null,
): SkillCatalogEntry[] | null {
  return cache.get(cacheKey(projectId, worker))?.entries ?? null;
}

/**
 * Fetch the catalog unless a fresh copy is cached. Resolves with the list
 * (the cached one when no fetch was needed). A failed fetch keeps whatever
 * was cached and resolves with it, or with `[]`. With a worker pin the
 * daemon folds that worker's own commands in (spec 166).
 */
export function loadSkillCatalog(
  projectId: string,
  worker?: string | null,
  now = Date.now(),
): Promise<SkillCatalogEntry[]> {
  const key = cacheKey(projectId, worker);
  const hit = cache.get(key);
  if (hit?.inflight) return hit.inflight;
  if (hit?.entries && now - hit.fetchedAt < SKILL_CATALOG_REFRESH_MS) {
    return Promise.resolve(hit.entries);
  }
  const slot: CacheEntry = hit ?? { entries: null, fetchedAt: 0, inflight: null };
  const query = worker ? `?worker=${encodeURIComponent(worker)}` : '';
  slot.inflight = api<SkillCatalogEntry[]>(
    `/api/v2/projects/${encodeURIComponent(projectId)}/skill-catalog${query}`,
  )
    .then((data) => {
      slot.entries = Array.isArray(data) ? data : [];
      slot.fetchedAt = Date.now();
      return slot.entries;
    })
    .catch(() => slot.entries ?? [])
    .finally(() => {
      slot.inflight = null;
    });
  cache.set(key, slot);
  return slot.inflight;
}

const SEGMENT_SPLIT = /[-_\s]+/;

function rank(entry: SkillCatalogEntry, q: string): number | null {
  const names = [entry.name.toLowerCase(), entry.dir_name.toLowerCase()];
  if (names.some((n) => n.startsWith(q))) return 0;
  if (names.some((n) => n.split(SEGMENT_SPLIT).some((seg) => seg.startsWith(q)))) return 1;
  return null;
}

/**
 * Case-insensitive prefix match on the skill name (or its directory name),
 * then prefix match on each `-`/`_`/space-separated segment: "msg" finds
 * `wecomcli-msg`, "wec" every `wecomcli-*`. Full-name matches sort first,
 * then segment matches, then alphabetical. Descriptions are never matched.
 */
export function matchSkills(entries: SkillCatalogEntry[], query: string): SkillCatalogEntry[] {
  const q = query.toLowerCase();
  const ranked: Array<{ e: SkillCatalogEntry; r: number }> = [];
  for (const e of entries) {
    const r = q === '' ? 0 : rank(e, q);
    // Keeper's own commands lead every list (a bare `/` and any match).
    if (r !== null) ranked.push({ e, r: e.action ? r - 1 : r });
  }
  ranked.sort((a, b) => {
    if (a.r !== b.r) return a.r - b.r;
    const an = a.e.name.toLowerCase();
    const bn = b.e.name.toLowerCase();
    return an < bn ? -1 : an > bn ? 1 : 0;
  });
  return ranked.map((x) => x.e);
}

/**
 * The `/` query when the composer is in picker position, else null: `/` is
 * the first character and the rest has no whitespace or second `/` (so
 * `/Users/…`, `/tmp/x` and `/ 这个` are never picker input).
 */
export function slashQuery(text: string): string | null {
  if (!text.startsWith('/')) return null;
  const rest = text.slice(1);
  return /^[^\s/]*$/.test(rest) ? rest : null;
}
