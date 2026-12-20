// keeper — persistent project memory for AI agents
// Copyright (C) 2026 Orbital Contributors
// Copyright (C) 2026 keeper contributors
// SPDX-License-Identifier: GPL-3.0-or-later

/**
 * Copy plain text to the clipboard, resolving `true` on success.
 *
 * `navigator.clipboard.writeText` must be the FIRST await of the user
 * gesture (WebKit drops the gesture otherwise), so the async clipboard call
 * happens before anything else. Where the async API is missing or refused
 * (an insecure LAN page), fall back to the hidden-textarea + execCommand
 * path so the right-click menu still works there.
 */
export async function copyPlainText(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== 'undefined' && typeof navigator.clipboard?.writeText === 'function') {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Permission policy or an insecure context — try the legacy path.
  }
  try {
    const el = document.createElement('textarea');
    el.value = text;
    el.setAttribute('readonly', '');
    el.style.position = 'fixed';
    el.style.top = '0';
    el.style.left = '0';
    el.style.opacity = '0';
    document.body.appendChild(el);
    el.select();
    const ok = typeof document.execCommand === 'function' && document.execCommand('copy');
    el.remove();
    return ok;
  } catch {
    return false;
  }
}
