// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

/**
 * Spec 078 §5.1/§5.2 — per-session panel state + lifecycle (expand at runtime,
 * collapse at rest). CONTRACT FILE: the shape below is final; the lifecycle
 * helpers (`expandForEvent` / `onRunStart` / `onRunEnd`) are additive.
 *
 * State lives in a module-level Map keyed by `<projectId>:<sessionId>` and is
 * read through `useSyncExternalStore` (the same pattern `useAnnotations` uses),
 * so switching sessions swaps state without a remount dance and a tab
 * round-trip does not reset the panel. `view` — and only `view` — is mirrored
 * to `localStorage['keeper:panel:<projectId>:<sessionId>']`; expansion is
 * runtime state and deliberately does NOT survive a reload (D8: at rest the
 * panel is collapsed). Spec 137's `maximized` and `overlayOpen` are runtime
 * state too: reopening a project lands in chat with the panel docked
 * (decision 7), its width kept by `keeper:workspacePanelWidth` as before.
 */
import { useCallback, useSyncExternalStore } from 'react';
import type { PanelView } from '../utils/panelSelectors';

export interface PanelState {
  expanded: boolean;
  userCollapsedThisRun: boolean;
  view: PanelView;
  file: string | null;
  /**
   * Spec 137 — the panel fills the right area (docked: the chat hides and the
   * project column stays; overlay: the full width right of the column).
   * Maximized Files is the old Files tab: tree on the left, the file on the
   * right. Opening anything from the project column restores it
   * (`restoreMaximized`).
   */
  maximized: boolean;
  /** Spec 137 — below the dock threshold the panel opens as an overlay / bottom sheet. */
  overlayOpen: boolean;
}
export interface PanelStateApi extends PanelState {
  expand: () => void;
  collapse: () => void; // user intent: stays collapsed for this run; also restores a maximized panel
  /** Grow the panel to the main area (docked) or the full overlay width. */
  maximize: () => void;
  /** Back to the previous width (docked) or the side overlay. */
  restore: () => void;
  /** Narrow windows and phones: open the panel overlay (header button). */
  openOverlay: () => void;
  /** Close the overlay; a maximized overlay closes to its normal width next time. */
  closeOverlay: () => void;
  setView: (v: PanelView) => void;
  setFile: (path: string | null) => void;
  /** A run touched the browser / a file: expand and switch, unless the user collapsed this run. */
  expandForEvent: (v: PanelView) => void;
  /** A turn started: the user's "stay collapsed" veto only lasts one run. */
  onRunStart: () => void;
  /** A turn ended: the panel STAYS as it is (user, 2026-09-03: "after the agent is done, please dont auto collapse"); only the run-scoped veto clears. */
  onRunEnd: () => void;
}

/** Below this content width the panel falls back to the overlay drawer (§5.1, §7). */
export const PANEL_DOCK_MIN_WIDTH = 1200;
/** Mirrors App.tsx's `matchMedia('(max-width: 767px)')` mobile split. */
export const PANEL_MOBILE_MAX_WIDTH = 767;

const DEFAULT_STATE: PanelState = {
  expanded: false,
  userCollapsedThisRun: false,
  view: 'files',
  file: null,
  maximized: false,
  overlayOpen: false,
};

const store = new Map<string, PanelState>();
const listeners = new Set<() => void>();

function storageKey(projectId: string, sessionId: string | undefined) {
  return `keeper:panel:${projectId}:${sessionId ?? '__none__'}`;
}

function readSavedView(projectId: string, sessionId: string | undefined): PanelView {
  try {
    const saved = localStorage.getItem(storageKey(projectId, sessionId));
    return saved === 'files' ? saved : DEFAULT_STATE.view;
  } catch {
    // localStorage may be unavailable in private / locked-down webviews.
    return DEFAULT_STATE.view;
  }
}

function persistView(projectId: string, sessionId: string | undefined, view: PanelView) {
  try {
    localStorage.setItem(storageKey(projectId, sessionId), view);
  } catch {
    // Same: a throwing localStorage must never break the panel.
  }
}

/**
 * Read the entry for a key, seeding it from localStorage on first touch. The
 * seeded entry is cached in the map so `getSnapshot` keeps returning the same
 * object reference (a fresh object every call would re-render forever).
 */
function get(key: string, projectId: string, sessionId: string | undefined): PanelState {
  const existing = store.get(key);
  if (existing !== undefined) return existing;
  const seeded: PanelState = { ...DEFAULT_STATE, view: readSavedView(projectId, sessionId) };
  store.set(key, seeded);
  return seeded;
}

function set(key: string, next: PanelState) {
  store.set(key, next);
  listeners.forEach((l) => l());
}

function subscribe(l: () => void) {
  listeners.add(l);
  return () => {
    listeners.delete(l);
  };
}

export function usePanelState(
  projectId: string,
  sessionId: string | undefined,
): PanelStateApi {
  const key = `${projectId}:${sessionId ?? '__none__'}`;
  const read = useCallback(() => get(key, projectId, sessionId), [key, projectId, sessionId]);
  const state = useSyncExternalStore(subscribe, read, read);

  const update = useCallback(
    (patch: Partial<PanelState>) => set(key, { ...get(key, projectId, sessionId), ...patch }),
    [key, projectId, sessionId],
  );

  const expand = useCallback(() => {
    update({ expanded: true, userCollapsedThisRun: false });
  }, [update]);

  const collapse = useCallback(() => {
    update({ expanded: false, userCollapsedThisRun: true, maximized: false });
  }, [update]);

  const maximize = useCallback(() => {
    update({ maximized: true });
  }, [update]);

  const restore = useCallback(() => {
    update({ maximized: false });
  }, [update]);

  const openOverlay = useCallback(() => {
    update({ overlayOpen: true });
  }, [update]);

  const closeOverlay = useCallback(() => {
    update({ overlayOpen: false, maximized: false });
  }, [update]);

  const setView = useCallback(
    (v: PanelView) => {
      persistView(projectId, sessionId, v);
      update({ view: v });
    },
    [projectId, sessionId, update],
  );

  const setFile = useCallback((path: string | null) => update({ file: path }), [update]);

  const expandForEvent = useCallback(
    (v: PanelView) => {
      const current = get(key, projectId, sessionId);
      // D8: collapsing during a run keeps it collapsed for THAT run. The view
      // is left alone too — reopening should land on what the user chose.
      if (current.userCollapsedThisRun) return;
      persistView(projectId, sessionId, v);
      update({ expanded: true, view: v });
    },
    [key, projectId, sessionId, update],
  );

  const onRunStart = useCallback(() => {
    update({ userCollapsedThisRun: false });
  }, [update]);

  const onRunEnd = useCallback(() => {
    // D8 amended 2026-09-03: nothing moves when the turn ends. What the user
    // was looking at stays put; only the run-scoped "keep collapsed" veto ends.
    update({ userCollapsedThisRun: false });
  }, [update]);

  return {
    ...state,
    expand,
    collapse,
    maximize,
    restore,
    openOverlay,
    closeOverlay,
    setView,
    setFile,
    expandForEvent,
    onRunStart,
    onRunEnd,
  };
}

function readMobile(): boolean {
  return typeof window !== 'undefined' && window.innerWidth <= PANEL_MOBILE_MAX_WIDTH;
}

/**
 * Phone width (the App's mobile split): the panel opens as the drawer's
 * bottom sheet there, and has no maximize.
 */
export function usePanelMobile(): boolean {
  return useSyncExternalStore(subscribeToWindowWidth, readMobile, readNotDockable);
}

function readDockable(): boolean {
  if (typeof window === 'undefined') return false;
  return (
    window.innerWidth > PANEL_MOBILE_MAX_WIDTH &&
    window.innerWidth >= PANEL_DOCK_MIN_WIDTH
  );
}

/**
 * Whether the docked panel fits (§5.1: push above ~1200 px, overlay below,
 * never on mobile). Shared by ChatTab (renders the third column) and
 * ProjectDetail (suppresses its overlay drawer) so the two cannot disagree
 * and show both surfaces — or neither — for one `previewPath`.
 */
export function usePanelDockable(): boolean {
  return useSyncExternalStore(subscribeToWindowWidth, readDockable, readNotDockable);
}

/** Server render: no window, so never docked. */
function readNotDockable(): boolean {
  return false;
}



function subscribeToWindowWidth(onChange: () => void) {
  if (typeof window === 'undefined') return () => {};
  window.addEventListener('resize', onChange);
  return () => window.removeEventListener('resize', onChange);
}

/**
 * Spec 137 item 12 — opening anything from the project column (a session, the
 * status line, the gear) needs the right area, so every maximized panel of the
 * project returns to its docked width. Project-wide rather than per session:
 * a session row opens ANOTHER session, whose panel may have been left
 * maximized too, and maximize is never persisted anyway (item 7).
 */
export function restoreMaximized(projectId: string): void {
  const prefix = `${projectId}:`;
  let changed = false;
  for (const [key, state] of store) {
    if (key.startsWith(prefix) && state.maximized) {
      store.set(key, { ...state, maximized: false });
      changed = true;
    }
  }
  if (changed) listeners.forEach((l) => l());
}

/** Test helper: wipe every session's panel state. */
export function __resetPanelState() {
  store.clear();
  listeners.forEach((l) => l());
}
