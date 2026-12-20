// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

/**
 * Right-click context menu: a portal-rendered WAI-ARIA menu pinned at the
 * pointer. One component for every surface that offers right-click actions
 * (project rows, file-tree rows), so dismissal, edge clamping and keyboard
 * traversal behave the same everywhere.
 *
 * The page scroll blurs the anchor, so the menu also closes on any scroll —
 * a fixed menu left at stale viewport coordinates would float over unrelated
 * content.
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { KeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import { Check } from 'lucide-react';

export interface ContextMenuItem {
  id: string;
  label: string;
  /**
   * Runs on click. Return `true`, or a promise resolving truthy, to report
   * success; with `successLabel` the item then shows a check and the menu
   * lingers briefly before closing. Anything else closes immediately.
   */
  onSelect: () => void | boolean | Promise<boolean | void>;
  /** Shown with a check for a moment after `onSelect` reports success. */
  successLabel?: string;
}

export interface ContextMenuProps {
  /** Viewport coordinates of the pointer event. */
  x: number;
  y: number;
  items: ContextMenuItem[];
  onClose: () => void;
  ariaLabel?: string;
  'data-testid'?: string;
}

const VIEWPORT_MARGIN = 8;
const SUCCESS_LINGER_MS = 900;

function menuItems(menu: HTMLElement | null): HTMLElement[] {
  return Array.from(menu?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? []);
}

export default function ContextMenu({
  x,
  y,
  items,
  onClose,
  ariaLabel,
  'data-testid': testId,
}: ContextMenuProps) {
  const menuRef = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState({ x, y });
  const [doneId, setDoneId] = useState<string | null>(null);
  const successTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Clamp inside the viewport once the menu has a size: a click near the
  // right or bottom edge flips the menu back in instead of clipping it.
  useLayoutEffect(() => {
    const el = menuRef.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    const maxX = Math.max(VIEWPORT_MARGIN, window.innerWidth - rect.width - VIEWPORT_MARGIN);
    const maxY = Math.max(VIEWPORT_MARGIN, window.innerHeight - rect.height - VIEWPORT_MARGIN);
    setPos({ x: Math.max(VIEWPORT_MARGIN, Math.min(x, maxX)), y: Math.max(VIEWPORT_MARGIN, Math.min(y, maxY)) });
  }, [x, y, items.length]);

  // Land keyboard focus on the first item as the menu opens.
  useEffect(() => {
    menuItems(menuRef.current)[0]?.focus({ preventScroll: true });
  }, []);

  // A second right-click moves the menu while this instance stays mounted;
  // drop any "Copied" linger from the previous position so the new menu is
  // live immediately.
  useEffect(() => {
    setDoneId(null);
    if (successTimer.current) clearTimeout(successTimer.current);
    successTimer.current = null;
  }, [x, y]);

  useEffect(() => {
    const handlePointerDown = (e: MouseEvent) => {
      if (!menuRef.current?.contains(e.target as Node)) onClose();
    };
    const handleKey = (e: globalThis.KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      }
    };
    const handleDismiss = () => onClose();
    document.addEventListener('mousedown', handlePointerDown, true);
    document.addEventListener('keydown', handleKey, true);
    window.addEventListener('resize', handleDismiss);
    window.addEventListener('blur', handleDismiss);
    window.addEventListener('scroll', handleDismiss, true);
    return () => {
      document.removeEventListener('mousedown', handlePointerDown, true);
      document.removeEventListener('keydown', handleKey, true);
      window.removeEventListener('resize', handleDismiss);
      window.removeEventListener('blur', handleDismiss);
      window.removeEventListener('scroll', handleDismiss, true);
      if (successTimer.current) clearTimeout(successTimer.current);
    };
  }, [onClose]);

  const handleItem = useCallback(
    async (item: ContextMenuItem) => {
      if (doneId) return;
      const result = item.onSelect();
      const ok = result === true || (result instanceof Promise ? await result : false);
      if (ok && item.successLabel) {
        setDoneId(item.id);
        successTimer.current = setTimeout(() => onClose(), SUCCESS_LINGER_MS);
        return;
      }
      onClose();
    },
    [doneId, onClose],
  );

  const handleMenuKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const all = menuItems(menuRef.current);
    if (all.length === 0) return;
    const current = all.indexOf(document.activeElement as HTMLElement);
    let next: number;
    switch (e.key) {
      case 'ArrowDown':
        next = (current + 1) % all.length;
        break;
      case 'ArrowUp':
        next = current <= 0 ? all.length - 1 : current - 1;
        break;
      case 'Home':
        next = 0;
        break;
      case 'End':
        next = all.length - 1;
        break;
      case 'Tab':
        onClose();
        return;
      default:
        return;
    }
    e.preventDefault();
    all[next]?.focus();
  };

  return createPortal(
    <div
      ref={menuRef}
      role="menu"
      aria-label={ariaLabel}
      data-testid={testId}
      onKeyDown={handleMenuKeyDown}
      onContextMenu={(e) => e.preventDefault()}
      className="fixed z-50 min-w-[10rem] surface-float-pop overflow-hidden py-1"
      style={{ left: pos.x, top: pos.y }}
    >
      {items.map((item) => {
        const done = doneId === item.id;
        return (
          <button
            key={item.id}
            type="button"
            role="menuitem"
            tabIndex={-1}
            data-testid={testId ? `${testId}-item-${item.id}` : undefined}
            onClick={() => void handleItem(item)}
            className="flex w-full items-center gap-1.5 whitespace-nowrap px-3 py-1.5 text-left text-caption text-primary hover:bg-card-hover focus:outline-none focus-visible:bg-card-hover"
          >
            <span className="w-3.5 shrink-0" aria-hidden="true">
              {done && <Check size={13} />}
            </span>
            {done && item.successLabel ? item.successLabel : item.label}
          </button>
        );
      })}
    </div>,
    document.body,
  );
}
