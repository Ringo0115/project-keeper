// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

/**
 * SessionTreeDialog — the `/tree` view for a chat session.
 *
 * keeper's JSONL is append-only with id / parent_id links, so the whole
 * conversation is a tree. This dialog draws every branch, marks the active
 * path and the current leaf, and moves the leaf on request:
 *
 *   - a USER message reopens for editing: the leaf moves to its parent and the
 *     message text goes back to the composer (pi's behaviour);
 *   - any other node becomes the leaf itself.
 *
 * Old branches are never rewritten; selecting one simply switches back.
 */

import { useEffect, useId, useMemo, useState } from 'react';
import { GitBranch, X } from 'lucide-react';
import { api, ApiError } from '../../config';
import { useT } from '../../i18n/useT';
import type { StringKey } from '../../i18n/strings';

export interface SessionTreeNode {
  id: string;
  parent_id: string | null;
  type: 'message' | 'compaction' | 'branch_summary';
  role: string | null;
  text: string;
  timestamp: number | null;
  children: SessionTreeNode[];
}

export interface SessionTreePayload {
  leaf_id: string | null;
  active_path: string[];
  roots: SessionTreeNode[];
}

interface BranchResponse {
  session_id: string;
  leaf_id: string | null;
  active_path: string[];
  editor_text: string | null;
  summary: string | null;
  tree: SessionTreePayload;
}

interface SessionTreeDialogProps {
  projectId: string;
  sessionId: string;
  onClose: () => void;
  /** Called after the leaf moved. `editorText` pre-fills the composer. */
  onBranched: (editorText: string | null) => void;
}

function matches(node: SessionTreeNode, query: string): boolean {
  return `${node.role ?? ''} ${node.text}`.toLowerCase().includes(query);
}

function filterTree(
  nodes: SessionTreeNode[],
  query: string,
): SessionTreeNode[] {
  if (!query) return nodes;
  const out: SessionTreeNode[] = [];
  for (const node of nodes) {
    if (matches(node, query)) {
      out.push(node);
      continue;
    }
    const children = filterTree(node.children, query);
    if (children.length > 0) out.push({ ...node, children });
  }
  return out;
}

function timeLabel(ts: number | null): string {
  if (ts == null) return '';
  const date = new Date(ts * 1000);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

function roleKey(node: SessionTreeNode): StringKey {
  if (node.type === 'compaction') return 'sessionTree.role.compaction';
  if (node.type === 'branch_summary') return 'sessionTree.role.branchSummary';
  if (node.role === 'user') return 'sessionTree.role.user';
  if (node.role === 'assistant') return 'sessionTree.role.assistant';
  if (node.role === 'tool') return 'sessionTree.role.tool';
  return 'sessionTree.role.system';
}

interface RowProps {
  node: SessionTreeNode;
  depth: number;
  selectedId: string | null;
  leafId: string | null;
  activeIds: Set<string>;
  onSelect: (id: string) => void;
  t: (key: StringKey, vars?: Record<string, string | number>) => string;
}

function TreeRow({
  node, depth, selectedId, leafId, activeIds, onSelect, t,
}: RowProps) {
  const isSelected = selectedId === node.id;
  const isLeaf = leafId === node.id;
  const onActive = activeIds.has(node.id);
  return (
    <>
      <button
        type="button"
        onClick={() => onSelect(node.id)}
        data-testid={`session-tree-node-${node.id}`}
        aria-pressed={isSelected}
        className={`flex w-full items-start gap-2 rounded-lg py-1.5 pr-2 text-left transition-colors duration-150 ${
          isSelected
            ? 'bg-segment-on text-primary shadow-[0_1px_2px_rgb(0_0_0/0.06)]'
            : 'text-secondary hover:bg-nav hover:text-primary'
        }`}
        style={{ paddingLeft: 8 + depth * 16 }}
      >
        <span
          aria-hidden="true"
          className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full ${
            isLeaf
              ? 'bg-accent'
              : onActive
                ? 'bg-accent/50'
                : 'bg-border'
          }`}
        />
        <span className="min-w-0 flex-1">
          <span className="flex items-baseline gap-2">
            <span className="shrink-0 text-micro font-medium uppercase tracking-wide text-muted">
              {t(roleKey(node))}
            </span>
            {isLeaf && (
              <span className="shrink-0 rounded-full bg-accent/10 px-1.5 py-0.5 text-micro font-medium text-accent">
                {t('sessionTree.current')}
              </span>
            )}
            <span className="ml-auto shrink-0 text-micro text-muted">
              {timeLabel(node.timestamp)}
            </span>
          </span>
          <span className="mt-0.5 block truncate text-caption">
            {node.text || t('sessionTree.toolOnly')}
          </span>
        </span>
      </button>
      {node.children.map((child) => (
        <TreeRow
          key={child.id}
          node={child}
          depth={depth + 1}
          selectedId={selectedId}
          leafId={leafId}
          activeIds={activeIds}
          onSelect={onSelect}
          t={t}
        />
      ))}
    </>
  );
}

export default function SessionTreeDialog({
  projectId, sessionId, onClose, onBranched,
}: SessionTreeDialogProps) {
  const t = useT();
  const titleId = useId();
  const [tree, setTree] = useState<SessionTreePayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState('');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [summarize, setSummarize] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    api<SessionTreePayload>(
      `/api/v2/agents/${encodeURIComponent(projectId)}/sessions/${encodeURIComponent(sessionId)}/tree`,
      { signal: controller.signal },
    )
      .then((data) => {
        setTree(data);
        setSelectedId(data.leaf_id);
        setError(null);
      })
      .catch((err) => {
        if ((err as Error)?.name !== 'AbortError') {
          setError(t('sessionTree.error'));
        }
      })
      .finally(() => setLoading(false));
    return () => controller.abort();
    // t is stable per locale; re-fetching on locale change is harmless.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, sessionId]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !busy) onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose, busy]);

  const activeIds = useMemo(
    () => new Set(tree?.active_path ?? []),
    [tree],
  );
  const roots = useMemo(
    () => (tree ? filterTree(tree.roots, query.trim().toLowerCase()) : []),
    [tree, query],
  );

  const selectedNode = useMemo(() => {
    if (!tree || !selectedId) return null;
    const stack = [...tree.roots];
    while (stack.length > 0) {
      const node = stack.pop()!;
      if (node.id === selectedId) return node;
      stack.push(...node.children);
    }
    return null;
  }, [tree, selectedId]);

  const atLeaf = tree !== null && selectedId === tree.leaf_id;
  const selectedIsUser =
    selectedNode?.type === 'message' && selectedNode.role === 'user';

  async function branchHere() {
    if (!selectedId || busy || atLeaf) return;
    setBusy(true);
    setError(null);
    try {
      const result = await api<BranchResponse>(
        `/api/v2/agents/${encodeURIComponent(projectId)}/sessions/${encodeURIComponent(sessionId)}/branch`,
        {
          method: 'POST',
          body: JSON.stringify({ target_id: selectedId, summarize }),
        },
      );
      onBranched(result.editor_text ?? null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setError(
          err.detail.includes('branch_unsupported_for_worker_session')
            ? t('sessionTree.failed')
            : t('sessionTree.busy'),
        );
      } else if (err instanceof ApiError && err.status === 502) {
        setError(t('sessionTree.summarizeFailed'));
      } else {
        setError(t('sessionTree.failed'));
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !busy) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        data-testid="session-tree-dialog"
        className="flex max-h-[85vh] w-full max-w-2xl flex-col surface-float-pop"
      >
        <div className="flex items-start gap-3 border-b border-border pt-5 pb-3 pl-6 pr-4">
          <GitBranch
            className="mt-0.5 h-5 w-5 shrink-0 text-accent"
            aria-hidden="true"
          />
          <div className="min-w-0 flex-1">
            <h2 id={titleId} className="text-title font-semibold text-primary">
              {t('sessionTree.title')}
            </h2>
            <p className="mt-1 text-caption text-secondary">
              {t('sessionTree.intro')}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={busy}
            aria-label={t('sessionTree.close')}
            data-testid="session-tree-close"
            className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-secondary transition-colors duration-150 hover:bg-nav hover:text-primary disabled:opacity-50"
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        <div className="shrink-0 px-6 pt-3">
          <input
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t('sessionTree.search')}
            data-testid="session-tree-search"
            className="w-full rounded-lg border border-border bg-nav px-3 py-1.5 text-caption text-primary placeholder:text-muted focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/50"
          />
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto px-3 py-3">
          {loading && (
            <p className="px-3 py-6 text-center text-caption text-secondary">
              {t('sessionTree.loading')}
            </p>
          )}
          {!loading && roots.length === 0 && !error && (
            <p className="px-3 py-6 text-center text-caption text-secondary">
              {t('sessionTree.empty')}
            </p>
          )}
          {!loading && roots.map((node) => (
            <TreeRow
              key={node.id}
              node={node}
              depth={0}
              selectedId={selectedId}
              leafId={tree?.leaf_id ?? null}
              activeIds={activeIds}
              onSelect={setSelectedId}
              t={t}
            />
          ))}
        </div>

        <div className="flex items-center gap-3 border-t border-border px-6 py-3">
          <div className="min-w-0 flex-1">
            {error ? (
              <p className="text-caption text-error" data-testid="session-tree-error">
                {error}
              </p>
            ) : selectedIsUser ? (
              <p className="text-caption text-secondary">
                {t('sessionTree.editorHint')}
              </p>
            ) : selectedId === null ? (
              <p className="text-caption text-secondary">
                {t('sessionTree.root')}
              </p>
            ) : null}
            <label className="mt-1 flex items-center gap-2 text-caption text-secondary">
              <input
                type="checkbox"
                checked={summarize}
                onChange={(event) => setSummarize(event.target.checked)}
                disabled={busy}
                data-testid="session-tree-summarize"
                className="h-3.5 w-3.5 accent-[var(--color-accent)]"
              />
              {t('sessionTree.summarize')}
            </label>
            <p className="mt-0.5 text-micro text-muted">
              {t('sessionTree.summarizeHint')}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={busy}
            className="rounded-lg px-3 py-1.5 text-caption font-medium text-secondary transition-colors duration-150 hover:bg-nav hover:text-primary disabled:opacity-50"
          >
            {t('sessionTree.cancel')}
          </button>
          <button
            type="button"
            onClick={branchHere}
            disabled={busy || atLeaf || selectedId === null}
            data-testid="session-tree-branch"
            className="rounded-lg bg-accent px-3 py-1.5 text-caption font-medium text-white transition-opacity duration-150 disabled:opacity-40"
          >
            {busy ? t('sessionTree.summarizing') : t('sessionTree.branchHere')}
          </button>
        </div>
      </div>
    </div>
  );
}
