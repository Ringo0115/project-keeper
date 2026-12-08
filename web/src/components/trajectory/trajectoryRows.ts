// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// Ledger row packing shared by the view (height math for virtualization) and
// the turn renderer. Every ledger row is exactly 38px, every step boundary
// 26px, and every turn header exactly 32px (single-line, border-box), so a
// section's height is known without measuring. 调用 folding packs a
// contiguous tool run into one row.
//
// Step boundaries mirror dsh's request/step separation: inside a turn, a thin
// labelled divider opens each new step, so a multi-step turn (LLM → tools →
// LLM) reads as distinct requests rather than one continuous list.

import type { TrajectoryRow, TrajectorySection, TrajectoryToolRow } from '../../types';

export const TURN_HEADER_HEIGHT = 32;
export const LEDGER_ROW_HEIGHT = 38;
export const STEP_BOUNDARY_HEIGHT = 26;
export const LOAD_EARLIER_HEIGHT = 40;

export type LedgerRowItem =
  | { kind: 'row'; key: string; row: TrajectoryRow }
  | { kind: 'group'; key: string; rows: TrajectoryToolRow[] }
  | { kind: 'step'; key: string; step: number };

/** The step a ledger item belongs to, when it has one. */
function itemStep(item: LedgerRowItem): number | null {
  if (item.kind === 'row') {
    return item.row.kind === 'assistant' || item.row.kind === 'tool' ? item.row.step : null;
  }
  if (item.kind === 'group') return item.rows[0]?.step ?? null;
  return item.step;
}

export function buildLedgerRows(
  section: TrajectorySection,
  foldCalls: boolean,
  expandedGroups: Set<string>,
): LedgerRowItem[] {
  const rows = section.rows;
  const out: LedgerRowItem[] = [];
  let index = 0;
  while (index < rows.length) {
    const row: TrajectoryRow = rows[index];
    if (row.kind === 'tool' && foldCalls) {
      const group: TrajectoryToolRow[] = [];
      while (index < rows.length && rows[index].kind === 'tool') {
        group.push(rows[index] as TrajectoryToolRow);
        index += 1;
      }
      const key = group[0].id;
      if (expandedGroups.has(key)) {
        group.forEach((toolRow) => out.push({ kind: 'row', key: toolRow.id, row: toolRow }));
      } else {
        out.push({ kind: 'group', key, rows: group });
      }
      continue;
    }
    out.push({ kind: 'row', key: row.id, row });
    index += 1;
  }

  // Only real turns separate their steps; rows outside a turn stay flush.
  if (section.kind !== 'turn') return out;
  const separated: LedgerRowItem[] = [];
  let lastStep: number | null = null;
  for (const item of out) {
    const step = itemStep(item);
    if (step !== null && step !== lastStep) {
      separated.push({ kind: 'step', key: `step-${step}-${item.key}`, step });
      lastStep = step;
    }
    separated.push(item);
  }
  return separated;
}

function itemHeight(item: LedgerRowItem): number {
  return item.kind === 'step' ? STEP_BOUNDARY_HEIGHT : LEDGER_ROW_HEIGHT;
}

export function sectionHeight(
  section: TrajectorySection,
  folded: boolean,
  foldCalls: boolean,
  expandedGroups: Set<string>,
): number {
  // dsh has no "between turns" bar: rows outside a turn sit flush above the
  // first turn. Only real turns carry a header.
  if (section.kind === 'loose') {
    return buildLedgerRows(section, foldCalls, expandedGroups).reduce(
      (height, item) => height + itemHeight(item),
      0,
    );
  }
  if (folded) return TURN_HEADER_HEIGHT + LEDGER_ROW_HEIGHT;
  return TURN_HEADER_HEIGHT + buildLedgerRows(section, foldCalls, expandedGroups).reduce(
    (height, item) => height + itemHeight(item),
    0,
  );
}
