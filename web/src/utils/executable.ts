// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// SPDX-License-Identifier: GPL-3.0-or-later

/** The executable a command runs: its first token (spec 117 D5). */
export function commandExecutable(command: string): string {
  return command.trim().split(/\s+/)[0] ?? '';
}

/**
 * The program "Always allow" would allowlist. The daemon names it
 * (`executable`) — not always the first word (`cmd /c curl.exe x` →
 * `curl.exe`), and `""` when the command cannot be allowlisted at all
 * (chained, piped, interpreter-wrapped): the caller then offers no "Always
 * allow". Only an older daemon that omits the field falls back to the first
 * word.
 */
export function allowlistExecutable(command: string, executable?: string | null): string {
  return typeof executable === 'string' ? executable : commandExecutable(command);
}
