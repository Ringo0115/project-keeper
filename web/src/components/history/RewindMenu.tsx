// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

/**
 * The per-message "rewind…" menu (Claude Code's three choices):
 *
 *   - fork session from here
 *   - rewind code to here
 *   - fork session and rewind code
 *
 * Portalled to <body>: the transcript is an overflow box and an in-flow
 * dropdown would be clipped at its edge (same reason StopWorkerConfirm
 * portals). Closing restores focus to the trigger.
 */
import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { GitBranch, History, Undo2 } from 'lucide-react';
import { useT } from '../../i18n/useT';
import type { StringKey } from '../../i18n/strings';

export type RewindAction = 'fork' | 'code' | 'both';

interface Props {
  canFork: boolean;
  canCode: boolean;
  busy?: boolean;
  onSelect: (action: RewindAction) => void;
}

const ITEM =
  'flex w-full items-start gap-2 rounded-md px-2 py-1.5 text-left text-caption text-primary ' +
  'hover:bg-accent/10 focus:outline-none focus-visible:bg-accent/15 disabled:cursor-default ' +
  'disabled:text-muted';

export default function RewindMenu({ canFork, canCode, busy = false, onSelect }: Props) {
  const t = useT();
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  const close = () => {
    setOpen(false);
    triggerRef.current?.focus({ preventScroll: true });
  };

  const openMenu = () => {
    const rect = triggerRef.current?.getBoundingClientRect();
    if (!rect) return;
    const width = 252;
    const left = Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8));
    const below = rect.bottom + 4;
    const top = below + 132 > window.innerHeight
      ? Math.max(8, rect.top - 136)
      : below;
    setPos({ top, left });
    setOpen(true);
  };

  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      if (
        !menuRef.current?.contains(event.target as Node) &&
        !triggerRef.current?.contains(event.target as Node)
      ) {
        setOpen(false);
      }
    };
    const onScroll = () => setOpen(false);
    document.addEventListener('mousedown', onDown);
    window.addEventListener('scroll', onScroll, true);
    return () => {
      document.removeEventListener('mousedown', onDown);
      window.removeEventListener('scroll', onScroll, true);
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const items = Array.from(
      menuRef.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [],
    ).filter((el) => !el.hasAttribute('disabled'));
    items[0]?.focus({ preventScroll: true });
  }, [open]);

  const choose = (action: RewindAction) => {
    setOpen(false);
    onSelect(action);
  };

  const onKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      close();
      return;
    }
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    event.preventDefault();
    const items = Array.from(
      menuRef.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [],
    ).filter((el) => !el.hasAttribute('disabled'));
    if (items.length === 0) return;
    const at = items.indexOf(document.activeElement as HTMLElement);
    const next = event.key === 'ArrowDown'
      ? (at + 1) % items.length
      : (at - 1 + items.length) % items.length;
    items[next]?.focus({ preventScroll: true });
  };

  const forkReason: StringKey | null = canFork ? null : 'rewind.forkWorker';
  const codeReason: StringKey | null = canCode ? null : 'rewind.codeUnavailable';
  const bothDisabled = busy || !canFork || !canCode;
  const bothReason: StringKey | null = busy
    ? 'rewind.busy'
    : !canFork
      ? 'rewind.forkWorker'
      : !canCode
        ? 'rewind.codeUnavailable'
        : null;

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        data-testid="message-rewind"
        aria-label={t('rewind.open')}
        title={t('rewind.open')}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={(event) => {
          event.stopPropagation();
          if (open) close();
          else openMenu();
        }}
        className="inline-flex h-[22px] w-[22px] shrink-0 items-center justify-center rounded-[5px] text-muted transition-colors hover:text-primary focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/50 max-md:h-[30px] max-md:w-[30px]"
      >
        <History size={13} aria-hidden="true" />
      </button>
      {open && pos && createPortal(
        <div
          ref={menuRef}
          role="menu"
          data-testid="rewind-menu"
          aria-label={t('rewind.open')}
          onKeyDown={onKeyDown}
          style={{ top: pos.top, left: pos.left, width: 252 }}
          className="fixed z-[70] surface-float-pop p-1"
        >
          <button
            type="button"
            role="menuitem"
            data-testid="rewind-fork"
            disabled={busy || !canFork}
            title={forkReason ? t(forkReason) : undefined}
            onClick={() => choose('fork')}
            className={ITEM}
          >
            <GitBranch size={14} className="mt-px shrink-0" aria-hidden="true" />
            <span className="min-w-0">
              <span className="block">{t('rewind.fork')}</span>
              {forkReason && (
                <span className="block text-micro text-muted">{t(forkReason)}</span>
              )}
            </span>
          </button>
          <button
            type="button"
            role="menuitem"
            data-testid="rewind-code"
            disabled={busy || !canCode}
            title={codeReason ? t(codeReason) : undefined}
            onClick={() => choose('code')}
            className={ITEM}
          >
            <Undo2 size={14} className="mt-px shrink-0" aria-hidden="true" />
            <span className="min-w-0">
              <span className="block">{t('rewind.code')}</span>
              {codeReason && (
                <span className="block text-micro text-muted">{t(codeReason)}</span>
              )}
            </span>
          </button>
          <button
            type="button"
            role="menuitem"
            data-testid="rewind-both"
            disabled={bothDisabled}
            title={bothReason ? t(bothReason) : undefined}
            onClick={() => choose('both')}
            className={ITEM}
          >
            <Undo2 size={14} className="mt-px shrink-0" aria-hidden="true" />
            <span className="min-w-0">
              <span className="block">{t('rewind.both')}</span>
              {bothReason && (
                <span className="block text-micro text-muted">{t(bothReason)}</span>
              )}
            </span>
          </button>
        </div>,
        document.body,
      )}
    </>
  );
}
