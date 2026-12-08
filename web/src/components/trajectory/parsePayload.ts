// keeper — persistent project memory for AI agents
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later
//
// Shared JSON-container parsing for the trajectory inspector: a payload is
// only worth a JSON tree when it parses to an object or array.

function isContainer(value: unknown): value is Record<string, unknown> | unknown[] {
  return typeof value === 'object' && value !== null;
}

/** Parse a JSON payload, returning undefined when it is not a container. */
export function parseJSONPayload(text: string): unknown | undefined {
  const trimmed = text.trim();
  if (!trimmed || (trimmed[0] !== '{' && trimmed[0] !== '[')) return undefined;
  try {
    const parsed: unknown = JSON.parse(trimmed);
    return isContainer(parsed) ? parsed : undefined;
  } catch {
    return undefined;
  }
}
