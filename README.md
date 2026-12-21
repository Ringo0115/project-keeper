# keeper

[[https://github.com/Ringo0115/project-keeper/actions/workflows/ci.yml/badge.svg]](https://github.com/Ringo0115/project-keeper/actions/workflows/ci.yml)
[[https://img.shields.io/badge/license-GPL--3.0--or--later-blue.svg]](LICENSE)

English | [简体中文](README.zh-CN.md)

> **Persistent, Git-friendly Markdown memory and a local workbench for AI coding agents.**
> Keep project state, decisions, and lessons in your repo—so switching sessions, models, or agents (Claude Code, Codex, or built-in workers) never resets context.

**Projects are the primary unit, not chat sessions.** Generic coding agents start from zero every session, even though architectural decisions, current focus, and hard-won lessons belong to the codebase. **keeper** stores that context as readable, diffable, hand-editable Markdown inside your repository: injected before work starts, automatically tidied after runs with backups and ID-conservation rollback, and accessible either through a **local Web / Windows desktop workbench** (`127.0.0.1` only) or directly as an **MCP server** for your existing coding agent.

<p align="center"><img src="assets/screenshot-web.png" alt="keeper Web UI" width="900"></p>

## Why keeper?

If you already use Claude Code, Codex, or a hand-maintained `CLAUDE.md`, here is what keeper adds:

| Pain point | Manual `CLAUDE.md` / generic agent | With **keeper** |
|---|---|---|
| **Context resets every session** | Re-explain project status and constraints in every new chat | Automatically injects 4 structured Markdown files (`DECISIONS`, `LESSONS`, `INDEX`, `PROJECT_STATE`) under a token budget |
| **Memory rots or gets overwritten** | Editing rules by hand is tedious; letting an LLM rewrite them risks silent data loss | Auto-tidies after runs with pre-run backups, strict entry-ID conservation, `pinned` protection, and human-approved writes |
| **Locked into one agent** | Context is trapped inside a single tool's session history | Memory lives in the repo—hand off work between Claude Code, Codex, and the built-in worker without losing state |
| **Opaque runs & risky edits** | Hard to inspect tool calls, token breakdown, or undo a bad turn | Timeline trace view (calls, latency, TTFT, 4-bucket tokens) + content-addressed file history, message fork, and code rewind |
| **High switching cost** | Forces you to abandon your current CLI/IDE workflow | Mount `keeper mcp` into Claude Code or Codex first; open the Web/Desktop workbench when you want visual orchestration |

## Quick Start

### Option 1: Attach to Claude Code / Codex via MCP (Fastest)

Give your existing coding agent persistent project memory, a task queue, and verification hooks without changing how you work.

```bash
git clone https://github.com/Ringo0115/project-keeper.git
cd project-keeper
python -m pip install -e .

# stdio transport (standard for Claude Code / Codex)
python -m keeper mcp --root /path/to/project

# Streamable HTTP transport (localhost-only: 127.0.0.1:8765/mcp)
python -m keeper mcp --root /path/to/project --transport streamable-http --port 8765
```

Example MCP client config (e.g. Claude Code `.mcp.json` or Codex MCP config):

```json
{
  "mcpServers": {
    "keeper": {
      "command": "python",
      "args": ["-m", "keeper", "mcp", "--root", "/path/to/project"]
    }
  }
}
```

- **Resources exposed**: `keeper://memory/{decisions,lessons,project_state,index}`, `keeper://tasks/active`, `keeper://tasks/recent-failures`.
- **Safe write boundary**: External agents can read memory, query/update task status, trigger verification, and inspect worktrees. Mutating project memory, changing verification config, or rolling back a session worktree only creates a pending proposal for human review:
  ```bash
  python -m keeper proposal list --root /path/to/project
  python -m keeper proposal approve <proposal-id> --root /path/to/project
  ```
- **Verification gate**: `complete_task` runs the project's verification hook and refuses to mark a task done if verification fails (see `D-078` in [docs/DECISIONS.md](docs/DECISIONS.md)).
- **Auth (Streamable HTTP)**: Requires `Authorization: Bearer <token>` from `~/.keeper/mcp_server_token.json` (override with `KEEPER_MCP_TOKEN`).

### Option 2: Windows Desktop App (Portable)

1. Download `keeper-v<version>-win64.zip` from [Releases](https://github.com/Ringo0115/project-keeper/releases).
2. Extract anywhere and run `keeper.exe`.
3. The local server binds strictly to `127.0.0.1` (auto-selecting a free port starting at `8000`). Windows 11 includes WebView2; on Windows 10, install [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/) if missing.

> Releases are currently unsigned, so Windows SmartScreen may show an "Unknown publisher" warning on first launch.

An optional Windows installer (`keeper-Setup-<version>.exe`, installs to `C:\keeper`) is also published in Releases, or you can build locally:

```powershell
powershell -File scripts/build-desktop.ps1
# Portable: dist/keeper/keeper.exe
# Installer: installer/Output/keeper-Setup-<version>.exe (requires Inno Setup 6)
```

### Option 3: Run Web Workbench from Source (Windows / macOS / Linux)

Requires Python 3.11+ and Node 20+.

```bash
git clone https://github.com/Ringo0115/project-keeper.git
cd project-keeper
python -m pip install -e .

cd web
npm ci
npm run build
cd ..

python -m uvicorn keeper.web.app:create_app --factory --port 8123
```

Open <http://127.0.0.1:8123>.

> `web/dist` is not committed to the repo—run `npm run build` once before starting the server.

### First-Time Model Setup

1. Open **Settings → Models → LLM Settings** and add a credential card: choose a protocol (`OpenAI Chat Completions`, `OpenAI Responses`, `Anthropic Messages`, or `Gemini API`), then enter `base_url`, API key, and model name.
2. Keys are stored locally in `~/.keeper/credential_cards.json` (`0600` permissions) and never written into your project. Credential cards take precedence over `.env` (see [.env.example](.env.example)).
3. Create or import a project directory, chat with the project manager agent, approve or steer dispatched sub-agents inline, inspect the **Trace** view, and rewind files or messages anytime.

## Capabilities

| Capability | Details |
|---|---|
| **Project Memory** | 4 Markdown files injected across sessions with entry IDs, token budgets, and folding; auto-tidy with backups and ID conservation; `pinned` entries are restored if altered |
| **Manager & Sub-agents** | One manager agent per project; dispatches long tasks to replaceable workers (built-in loop / Claude Code / Codex); pin sub-agent threads, approve, steer, cancel, or stop mid-run |
| **Persistent Task Queue** | `.agent/tasks.json` survives process restarts; explicit done/blocked states; assign or retry tasks with a different worker |
| **Trace View** | Session timeline showing model calls, tool inputs/outputs, latency, TTFT, and 4-bucket token counts with search, collapse, and virtualization |
| **File History & Rewind** | Content-addressed snapshots of workspace edits; inspect diffs, restore versions, fork sessions, and rewind code to any message |
| **Skills** | Global (`~/.keeper/skills`) and project-level (`<root>/keeper/skills`, shadowing global); enabled skills inject into manager context |
| **MCP Connectors** | Client support for stdio, SSE, and Streamable HTTP with static headers and OAuth 2.1; per-project tool toggles with per-call approval on write tools |
| **MCP Server** | `keeper mcp` exposes memory, task queue, verification, and worktrees over stdio or localhost Streamable HTTP + Bearer token |
| **Direct Model Protocols** | Native clients for OpenAI Chat Completions, OpenAI Responses, Anthropic Messages, and Gemini API with per-card context window & caching options |
| **Mobile Access** | Access your desktop instance over Tailscale serve without public ports or cloud relays |

## How Project Memory Works

<p align="center"><img src="assets/architecture.svg" alt="keeper architecture" width="900"></p>

Human-readable memory lives under `<project-root>/keeper/`:

| File | Purpose |
|---|---|
| `PROJECT_STATE.md` | What is true right now: focus, in-progress work, blockers, next steps |
| `DECISIONS.md` | What was chosen and why |
| `LESSONS.md` | Reusable rules and hard-won gotchas |
| `INDEX.md` | Auto-generated navigation map (not hand-edited) |

Runtime state lives under `.agent/` (gitignored):

| Path | Purpose |
|---|---|
| `.agent/sessions/*.jsonl` | Append-only session transcripts and compaction records |
| `.agent/tasks.json` | Persistent task queue |
| `.agent/file-history/` | Content-addressed file snapshots |
| `.agent/sub_agents/<slug>/MEMORY.md` | Private per-worker notes persisted across dispatches |

Global user data lives in `~/.keeper/`: `projects.json` (project registry), `credential_cards.json` (API credentials), and `skills/` (global skills).

**Injection & governance**: Startup injection order is `DECISIONS → LESSONS → INDEX → PROJECT_STATE`. Over-budget content drops indented details first and folds by topic without modifying the files on disk. Auto-tidy runs only when soft budget is exceeded, content changed, and cooldown has elapsed—always backing up first and strictly verifying entry-ID conservation on `DECISIONS` and `LESSONS`. See [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md), [docs/DECISIONS.md](docs/DECISIONS.md), and [docs/PERMISSION_MODES.md](docs/PERMISSION_MODES.md) for full specifications.

## Configuration

Common environment variables (full list in [.env.example](.env.example)):

| Variable | Default | Description |
|---|---|---|
| `KEEPER_API_KEY` / `DEEPSEEK_API_KEY` | — | Model API key (not needed when using credential cards) |
| `KEEPER_PROVIDER` | `openai` | `openai` / `openai-responses` / `anthropic` / `gemini` |
| `KEEPER_BASE_URL` | `https://api.deepseek.com/v1` | Endpoint URL (`openai` includes version path; `anthropic` omits `/v1`) |
| `KEEPER_MODEL` | `deepseek-chat` | Model name |
| `KEEPER_CONTEXT_WINDOW` | `65536` | Context window size (overridden by credential card setting) |
| `KEEPER_PERMISSION_MODE` | `workspace-write` | `read-only` / `workspace-write` / `full-access` |
| `KEEPER_MEMORY_AUTO` | on | Auto-record & tidy memory after runs (`0` to disable) |
| `KEEPER_HOME` | `~/.keeper` | Global registry, credentials, and skills directory |

The `keeper` CLI entry point is also available for scripting and automation.

## Development

```bash
python -m pip install -e ".[test]"
pytest -q

cd web
npm ci
npm run build      # tsc -b + vite build
npm test           # vitest
npm run lint
```

CI runs backend tests and frontend build on Ubuntu (frontend unit tests and lint are currently non-blocking).

Live integration tests against real Claude Code / Codex processes are opt-in:

```bash
KEEPER_LIVE_DAEMON_TESTS=1 pytest -m live_daemon
```

## Known Limitations

- **Cross-terminal interruption false positives**: Running any `keeper task` command in another terminal may mark an active task in the current terminal as interrupted (no cross-process liveness check yet).
- **Non-idempotent resume after crash**: If a worker is interrupted before writing changes to disk, resuming re-runs the same batch and may apply duplicate edits.
- **Overlapping fanout delivery detection**: When parallel fanout sub-tasks have overlapping `allowed` write scopes, workspace-wide diff fingerprinting can misattribute sibling writes (advisory warning only; files are not reverted). Single-task dispatch is unaffected.
- **Advisory out-of-scope notice on queue tasks**: `keeper task run` / `keeper task retry` does not restrict write scopes, so valid external worker changes may trigger an advisory out-of-scope notice in the completion summary without affecting pass/fail status or reverting files.

## License

Released under the GNU General Public License v3.0 or later (`GPL-3.0-or-later`). See [LICENSE](LICENSE), [NOTICE](NOTICE), and [ATTRIBUTION.md](ATTRIBUTION.md).

**keeper** is an independent project and is not affiliated with or endorsed by Orbital or pi-agent.

## Acknowledgements

- **Orbital** (`GPL-3.0-or-later`, © 2026 Orbital Contributors): Web UI ported from Orbital's web frontend; selected backend tools, provider adapters, and transport adapted from Orbital. Per-file copyright headers are preserved; see [ATTRIBUTION.md](ATTRIBUTION.md).
- **pi-agent** (`MIT`, © 2025 Mario Zechner): Selected compaction, message queue, loop, and tool output implementations ported from pi-agent; full MIT license included in [ATTRIBUTION.md](ATTRIBUTION.md).
- **DeepSeek Harness** (`MIT`): Design reference for the 4-protocol provider configuration (no code copied).
- `web/src/vendor/project-page/` is a byte-identical vendored copy from the Orbital plugin repository (commit `5017abe`, `GPL-3.0-or-later`), verified by `MANIFEST.json`; do not hand-edit.
