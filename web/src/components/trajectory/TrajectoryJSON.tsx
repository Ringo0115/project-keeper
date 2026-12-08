// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// A compact JSON tree for the trajectory inspector: objects and arrays fold,
// primitives stay on one line. Mirrors dsh's JsonTree without pulling in an
// editor-grade viewer; long strings keep their newlines but wrap.

import { useState } from 'react';
import { ChevronRight } from 'lucide-react';

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isContainer(value: unknown): value is Record<string, unknown> | unknown[] {
  return Array.isArray(value) || isRecord(value);
}

/** One-line description of a collapsed node. */
function summaryOf(value: unknown): string {
  if (Array.isArray(value)) return `[${value.length}]`;
  if (isRecord(value)) return `{${Object.keys(value).length}}`;
  return value === null ? 'null' : JSON.stringify(value);
}

function Primitive({ value }: { value: unknown }) {
  if (value === null) return <span className="text-muted">null</span>;
  if (typeof value === 'string') {
    return <span className="break-words text-[color:var(--color-success)]">{JSON.stringify(value)}</span>;
  }
  if (typeof value === 'number') {
    return <span className="tabular-nums text-accent">{String(value)}</span>;
  }
  if (typeof value === 'boolean') {
    return <span className="text-[color:var(--color-warning)]">{String(value)}</span>;
  }
  return <span className="text-secondary">{String(value)}</span>;
}

interface NodeProps {
  name: string | null;
  value: unknown;
  depth: number;
}

function JSONNode({ name, value, depth }: NodeProps) {
  const [open, setOpen] = useState(depth < 2);

  if (!isContainer(value)) {
    return (
      <div className="flex items-start gap-1 py-px font-mono text-caption leading-5">
        <span className="w-3 shrink-0" aria-hidden />
        {name !== null && <span className="shrink-0 text-accent">{name}:</span>}
        <Primitive value={value} />
      </div>
    );
  }

  const entries = Array.isArray(value)
    ? value.map((item, index) => [String(index), item] as const)
    : Object.entries(value);

  return (
    <div className="font-mono text-caption leading-5">
      <button
        type="button"
        onClick={() => setOpen((current) => !current)}
        aria-expanded={open}
        className="flex w-full items-start gap-1 rounded-sm text-left transition-colors hover:bg-card-hover/60 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
      >
        <ChevronRight
          aria-hidden
          className={`mt-1 h-3 w-3 shrink-0 text-muted transition-transform ${open ? 'rotate-90' : ''}`}
        />
        {name !== null && <span className="shrink-0 text-accent">{name}:</span>}
        {open ? (
          <span className="text-muted">{Array.isArray(value) ? '[' : '{'}</span>
        ) : (
          <span className="truncate text-secondary">{summaryOf(value)}</span>
        )}
      </button>
      {open && entries.length > 0 && (
        <div className="ml-[5px] border-l border-border/60 pl-2">
          {entries.map(([key, item]) => (
            <JSONNode key={key} name={key} value={item} depth={depth + 1} />
          ))}
        </div>
      )}
      {open && entries.length > 0 && (
        <div className="flex">
          <span className="w-3 shrink-0" aria-hidden />
          <span className="text-muted">{Array.isArray(value) ? ']' : '}'}</span>
        </div>
      )}
    </div>
  );
}

/** Render any parsed JSON value as a foldable tree. */
export default function TrajectoryJSON({ value }: { value: unknown }) {
  return (
    <div data-testid="trajectory-json" className="rounded-md bg-code-surface p-2">
      <JSONNode name={null} value={value} depth={0} />
    </div>
  );
}
