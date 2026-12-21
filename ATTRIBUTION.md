# Attribution

keeper is free software distributed under the GNU General Public License,
version 3 or later. Copyright (C) 2026 keeper contributors. See `LICENSE`
and `NOTICE`.

keeper is an independent project. It is not affiliated with, endorsed by,
or sponsored by the Orbital or pi-agent projects.

This file records the works keeper is derived from and the scope of each.
Per-file copyright headers in the source tree take precedence over this
summary; they are the notices that travel with the code.

## Orbital

- Upstream: https://github.com/zqiren/Orbital
- License: GPL-3.0-or-later
- Copyright: 2026 Orbital Contributors
- Audited against commit: `6b972dfe` (local checkout used for the
  similarity audit; the frontend was ported from Orbital's web UI).

The web frontend under `web/` is a port of Orbital's web UI. The files
derived from it retain Orbital's copyright line in their headers.

Frontend files were later ported from Orbital v0.27.0 (`1f828d83`), all
with Orbital's copyright line in their headers:
`web/src/utils/chatHistoryWindow.ts` and
`web/src/hooks/useLoadOnTopReach.ts` (chat history pagination, 2026-12-09),
and `web/src/components/WorkingFolderSelect.tsx`,
`web/src/hooks/useWorktreeOptions.ts` and
`web/src/hooks/filesSession.ts` (session worktrees, 2026-12-09).
515 files under `web/` are derived from Orbital's frontend
(503 at >= 0.80 content similarity, 12 close
adaptations); the remaining frontend files are keeper-specific additions.
The web build configuration
(`vite*.config.ts`, `vitest.config.ts`, `playwright.config.ts`,
`eslint.config.js`, `test-setup.ts`, `public/sw.js`, `web/scripts/*.mjs`)
and `web/package.json` are likewise derived from Orbital.

Backend files derived from Orbital:

| file | similarity | Orbital source |
|---|---:|---|
| `keeper/agent_connectors.py` | 0.84 | `agent_os/daemon_v2/agent_connectors.py` |
| `keeper/anthropic_adapter.py` | 0.96 | `agent_os/agent/providers/anthropic_adapter.py` |
| `keeper/atomic_write.py` | 0.98 | `agent_os/utils/atomic_write.py` |
| `keeper/claude_sdk.py` | 0.53 | `agent_os/agent/transports/sdk_transport.py` |
| `keeper/desktop/main.py` | 0.52 | `agent_os/desktop/main.py` |
| `keeper/desktop/tray.py` | 0.99 | `agent_os/desktop/tray.py` |
| `keeper/desktop/win_titlebar.py` | 1.00 | `agent_os/desktop/win_titlebar.py` |
| `keeper/file_lock.py` | 0.41 | `agent_os/utils/file_lock.py` |
| `keeper/history/store.py` | 0.52 | `agent_os/history/store.py` |
| `keeper/locate_answer.py` | 1.00 | `agent_os/agents/locate_answer.py` |
| `keeper/model_probes.py` | 0.53 | `agent_os/agent/transports/codex_models.py` |
| `keeper/pid_file.py` | 0.98 | `agent_os/utils/pid_file.py` |
| `keeper/provider_compat.py` | 0.00 | `agent_os/agent/providers/openai_compat.py` |
| `keeper/provider_context.py` | 0.38 | `agent_os/agent/context.py` |
| `keeper/provider_types.py` | 0.35 | `agent_os/agent/providers/types.py` |
| `keeper/skill_catalog.py` | 0.85 | `agent_os/agent/skill_catalog.py` |
| `keeper/skill_prefix.py` | 0.83 | `agent_os/api/routes/_skill_formatter.py` |
| `keeper/skills.py` | 0.73 | `agent_os/agent/skills.py` |
| `keeper/sub_agent_config.py` | 0.98 | `agent_os/daemon_v2/sub_agent_config_store.py` |
| `keeper/text_io.py` | 1.00 | `agent_os/utils/text_io.py` |
| `keeper/tools/base.py` | 0.58 | `agent_os/agent/tools/base.py` |
| `keeper/transports/base.py` | 0.43 | `agent_os/agent/transports/base.py` |
| `keeper/transports/claude_sdk_transport.py` | 0.43 | `agent_os/agent/transports/sdk_transport.py` |
| `keeper/transports/codex_app_server.py` | 0.42 | `agent_os/agent/transports/codex_transport.py` |
| `keeper/web/agent_quota.py` | 0.44 | `agent_os/daemon_v2/quota_store.py` |
| `keeper/web/files.py` | 0.56 | `agent_os/api/routes/files_v2.py` |
| `keeper/web/pinned_memory.py` | 0.43 | `agent_os/daemon_v2/pinned_consolidation.py` |
| `keeper/web/platform.py` | 0.62 | `agent_os/api/routes/platform.py` |
| `keeper/web/project_skills_routes.py` | 0.53 | `agent_os/api/routes/skills_global.py` |
| `keeper/web/skills_routes.py` | 0.69 | `agent_os/api/routes/skills_global.py` |
| `keeper/web/stats.py` | 0.49 | `agent_os/telemetry/spool.py` |
| `keeper/web/ws.py` | 1.00 | `agent_os/api/ws.py` |
| `tests/conftest.py` | 0.35 | `tests/conftest.py` |
| `tests/integration/test_codex_config_model_live.py` | 0.84 | `tests/integration/test_codex_config_model_live_172.py` |
| `tests/integration/test_codex_live.py` | 0.61 | `tests/integration/test_codex_live.py` |
| `tests/test_gemini_adapter.py` | 0.46 | `reviewed; Orbital attribution retained` |
| `tests/test_model_probes.py` | 0.56 | `tests/unit/test_codex_model_list.py` |
| `tests/test_responses_adapter.py` | 0.45 | `reviewed; Orbital attribution retained` |

The empty-shape web stubs, the session-tree/queue wiring and the file
history service were written for keeper but follow Orbital's structures;
those files carry keeper's copyright and are credited here as design
references rather than code copies. `keeper/tools/sessions.py` (cross-session
listing and search, 2026-12-09) likewise follows the design of Orbital
v0.27.0's `agent_os/agent/tools/sessions_tool.py`, rewritten for keeper's
JSONL record shape. `keeper/worktrees.py` (session-level git worktrees,
2026-12-09) follows the design of Orbital's
`agent_os/daemon_v2/worktrees.py`, rewritten for keeper's project registry,
`keeper/` memory layout and `keeper/` branch prefix.

## pi-agent

- Upstream: https://github.com/earendil-works/pi
- License: MIT
- Copyright: (c) 2025 Mario Zechner

Ported files:

- `keeper/compaction.py`
- `keeper/loop.py`
- `keeper/message_queue.py`
- `keeper/tools/fs.py`

`keeper/loop.py` and `keeper/message_queue.py` also follow Orbital's
design (see Design references); their headers carry both notices.

The MIT permission notice is reproduced in full below.

```text
MIT License

Copyright (c) 2025 Mario Zechner

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Orbital plugin — vendored project page

`web/src/vendor/project-page/` is vendored from the project-page
component of the Orbital plugin repository, with local modifications for
keeper branding.

- License: GPL-3.0-or-later
- Copyright: 2026 Orbital Contributors
- Source: the Orbital plugin repository, commit `5017abe`.
- That repository has no public URL. The copy was obtained through
  Orbital's vendor directory.

The copy is guarded by `MANIFEST.json` (SHA-256 and byte size per file,
reflecting the current keeper-modified tree); its files carry the SPDX GPL
identifier. Do not edit the copy by hand; whenever a vendored file changes,
recompute its entry in `MANIFEST.json`.

## Design references (no copied code)

- Orbital (GPL-3.0-or-later): memory governance, task queue state machine,
  manager/worker dispatch, transport event shapes and provider routing.
  The files that name Orbital in their body but do not match its code at
  the audit threshold are listed here as design references:

  - `keeper/dispatch.py`
  - `keeper/fanout.py`
  - `keeper/history/rules.py`
  - `keeper/mcp_connectors.py`
  - `keeper/projects.py`
  - `keeper/prompts.py`
  - `keeper/session.py`
  - `keeper/task_runner.py`
  - `keeper/tasks.py`
  - `keeper/web/app.py`
  - `keeper/web/bridge.py`
  - `keeper/web/history.py`
  - `keeper/web/history_routes.py`
  - `keeper/web/queue.py`
  - `keeper/web/queue_runner.py`
  - `keeper/web/runtime.py`
  - `keeper/web/session_admin.py`
  - `keeper/web/spa.py`
  - `keeper/web/sub_agent_setup.py`
  - `keeper/web/worker_runtime.py`
  - `tests/test_web_batch5.py`
  - `tests/test_web_queue.py`
- DeepSeek Harness, https://github.com/deepseek-ai/deepseek-harness
  (MIT): protocol names and provider-settings semantics. No code copied.
- pi-agent (MIT): context-file loading, retry and truncation ideas where
  they were reimplemented rather than ported.

## Audit notes

- Scope: 729 source files under `keeper/`, `tests/`, `web/src`, `web/e2e`,
  `web/dev` and `web/scripts`, plus the build/config files listed above.
- Method: same-language content similarity (line-hash prefilter, then
  `fuzz.ratio`), plus explicit in-code declarations such as
  "Copied verbatim from upstream" and "移植自 pi-agent".
- The audit is a triage. Files near the threshold were reviewed by hand;
  when in doubt the Orbital copyright was retained.
- The per-file mapping used to produce this file is kept in the working
  audit under `docs/license-audit/` and is not part of the published tree.
