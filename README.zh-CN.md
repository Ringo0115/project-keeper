# keeper

[![CI](https://github.com/Ringo0115/project-keeper/actions/workflows/ci.yml/badge.svg)](https://github.com/Ringo0115/project-keeper/actions/workflows/ci.yml)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-blue.svg)](LICENSE)

[English](README.md) | 简体中文

> **给本地项目配一个「长期在岗」的 AI 管家。**
> 项目记忆写成 Markdown 存在仓库里，换会话、换模型、换 agent（Claude Code / Codex / 内置 worker）都不丢上下文。

**项目是主对象，会话不是。** 通用 coding agent 每次会话都从零开始，但项目状态、架构决策和踩过的坑属于代码库，不属于某次对话。**keeper** 把这些内容写成可读、可 diff、可手改的 Markdown 放进仓库：任务开始前按预算装进上下文，在 CLI 会话/任务边界自动记录并整理（带备份与条目 id 守恒，整理受预算与冷却闸门约束）。你可以把它作为 **MCP Server** 直接挂到现有的 Claude Code / Codex 里，也可以打开 **本地 Web / Windows 桌面工作台**（仅监听 `127.0.0.1`）可视化编排任务和查看轨迹。Web 工作台只在 pinned 会话结束或改 pin 时自动运行记忆记录回合（record round），**不会自动 tidy**；需要整理时请在项目里手动运行 `keeper memory tidy`。

<p align="center"><img src="assets/screenshot-web.png" alt="keeper Web 界面" width="900"></p>

## 为什么用 keeper？

如果你已经在用 Claude Code / Codex，或者手写 `CLAUDE.md`，下面是 keeper 补上的核心能力：

| 常见痛点 | 手写 `CLAUDE.md` / 通用 Agent | 使用 **keeper** |
|---|---|---|
| **每次新会话都失忆** | 开新窗口就得重新交代进度和约束 | 自动按预算注入 4 份结构化 Markdown（`DECISIONS`、`LESSONS`、`INDEX`、`PROJECT_STATE`） |
| **记忆越写越乱或被误删** | 手动维护费劲；让模型自由改写容易悄悄丢规则 | CLI 在会话/任务边界自动整理：整理前备份、`DECISIONS`/`LESSONS` 严格校验 id 守恒、`pinned` 条目代码级还原；Web 只在 pinned 会话自动记录、不自动整理，需手动 `keeper memory tidy` |
| **上下文锁死在单一工具** | 换个 agent 就得从头来过 | 记忆在仓库里，Claude Code、Codex、内置 worker 读同一份记忆无缝交接 |
| **执行过程黑盒、改坏难回退** | 看不清每步耗时/token，改乱了不好撤回 | 时间轴轨迹视图（工具调用、耗时、首字、token 四桶）+ 内容寻址文件历史、会话 fork 与代码 rewind |
| **不想推翻现有工作流** | 换一整套工具迁移成本太高 | 先用 `keeper mcp` 挂进 Claude Code / Codex 零成本试用，需要可视化多任务时再开工作台 |

## 快速开始

### 方式一：通过 MCP 挂到 Claude Code / Codex（最快上手）

不改变你现在的编码工具，直接给外部 Coding Agent 加上持久化项目记忆、任务队列和验收钩子。

```bash
git clone https://github.com/Ringo0115/project-keeper.git
cd project-keeper
python -m pip install -e .

# stdio 模式（Claude Code / Codex 的常规接法）
keeper mcp --root /path/to/project

# Streamable HTTP 模式（仅监听本机 127.0.0.1:8765/mcp）
keeper mcp --root /path/to/project --transport streamable-http --port 8765
```

执行 `python -m pip install -e .` 后，`keeper` 命令行入口会在 PATH 中（若没有，可用 `python -m keeper` 兜底）。MCP 客户端配置请使用 `keeper` 命令而非裸 `python`，避免项目内 `keeper/` 记忆目录遮蔽包，也避免多解释器问题。

Claude Code（`.mcp.json`）：

```json
{
  "mcpServers": {
    "keeper": {
      "command": "keeper",
      "args": ["mcp", "--root", "/path/to/project"]
    }
  }
}
```

Codex（`$CODEX_HOME/config.toml`）：

```toml
[mcp_servers.keeper]
command = "keeper"
args = ["mcp", "--root", "/path/to/project"]
```

`codex mcp add keeper -- keeper mcp --root /path/to/project` 会写入同样的 TOML 条目。

- **暴露的资源**：`keeper://memory/{decisions,lessons,project_state,index}`、`keeper://tasks/active`、`keeper://tasks/recent-failures`。
- **安全的写边界**：外部 Agent 可以读取记忆、查询/标记任务状态、触发验收和查看 worktree；写项目记忆、改验收配置、回滚会话 worktree 只会创建待审批提议，经你批准后才执行：
  ```bash
  keeper proposal list --root /path/to/project
  keeper proposal approve <proposal-id> --root /path/to/project
  ```
- **验收门禁**：标记完成（`complete_task`）会经过项目配置的验收命令，验收不通过不会标记 done（详见 [docs/DECISIONS.md](docs/DECISIONS.md) 的 `D-078`）。先注册项目并配置验收命令：
  ```bash
  keeper project register /path/to/project    # 可选 --id / --name
  keeper project set <id> --verify-commands '[["pytest","-q"]]'
  # 或重复 --verify-command '["python","-m","pytest","-q"]'；--clear-verify-commands 清空
  ```
  未注册的项目或未配置 `verify_commands` 时，`run_verification` 返回 `configured: false`，这**不等于**验收通过；MCP `complete_task` 对未注册项目也会直接拒绝（不会标记 done）。MCP 进程必须与 `keeper project register` 使用相同的 `KEEPER_HOME`，否则找不到项目注册信息。
- **鉴权（Streamable HTTP）**：每个请求必须带 `Authorization: Bearer <token>`，token 在 `~/.keeper/mcp_server_token.json`（可用 `KEEPER_MCP_TOKEN` 覆盖）。

### 方式二：Windows 免安装桌面版（推荐体验完整工作台）

1. 从 [Releases](https://github.com/Ringo0115/project-keeper/releases) 下载 `keeper-v<version>-win64.zip`。Release 二进制可能滞后于 `main`；想用最新合并功能，可先用源码构建/运行，直到对应版本的 Release 资产发布。
2. 解压到任意目录，运行 `keeper.exe`。
3. 服务只监听 `127.0.0.1`，优先使用端口 `8123`，冲突时自动选择空闲端口。Windows 11 自带 WebView2；Windows 10 若缺少运行时，请先安装 [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)。

> 本版本未做代码签名，首次运行时 Windows SmartScreen 可能提示「未知发布者」。

Releases 中也提供可选的 Windows 安装包 `keeper-Setup-<version>.exe`（默认安装到 `C:\keeper`，需要管理员权限），也可以自行构建：

```powershell
python -m pip install -e ".[desktop-build]"
cd web
npm ci
cd ..
powershell -File scripts/build-desktop.ps1
# 产物：dist/keeper/keeper.exe
# 安装包：installer/Output/keeper-Setup-<version>.exe（需要 Inno Setup 6）
```

构建需要 Python 3.11+、Node 20+；安装包额外需要 [Inno Setup 6](https://jrsoftware.org/isinfo.php)。

### 方式三：源码运行 Web 工作台（Windows / macOS / Linux）

前置：Python 3.11+、Node 20+。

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

打开 <http://127.0.0.1:8123>。

> `web/dist` 不随仓库提交，源码运行前必须执行一次 `npm run build`。

### 首次配置与使用

1. 启动后打开「设置 → 模型 → 模型服务」，点「添加模型服务」：从预设服务商磁贴中选择一个，填写 API Key（可选模型并填写上下文窗口）。需要自定义接口或协议时选「更多 → 自定义 / 本地模型」，填写服务商 ID、名称、接口地址（Base URL）、协议（OpenAI Chat Completions / OpenAI Responses / Anthropic Messages / Gemini API）、API Key、模型和上下文窗口。保存时会自动测试连接。
2. key 只保存在 `~/.keeper/credential_cards.json`（权限 `0600`），不会写进项目。凭据卡优先于 `.env`；不想用界面时也可以用 `.env`（放在项目根目录，见 [.env.example](.env.example)）。
3. 新建或导入项目目录，在聊天框与项目管理者对话；编码、重构等长任务会派给子 agent，审批、插话、取消都在界面内完成；打开「轨迹」查看每步调用与 token，改错了可在文件预览或消息处随时 rewind。

## 核心能力

| 能力 | 说明 |
|---|---|
| **项目记忆** | 四个 Markdown 文件跨会话注入；条目 id、预算与注入折叠；CLI 在会话/任务边界自动整理，备份 + id 守恒可回滚；Web 只在 pinned 会话自动记录、不自动整理；`pinned` 保护的条目整理后会被还原 |
| **管理者与子 agent** | 每个项目一个管理 agent；长任务派给可替换的 worker（内置 loop / Claude Code / Codex）。子 agent 可在会话里直接 pin 住对话，执行中支持审批、插话、取消、停止 |
| **持久任务队列** | `.agent/tasks.json`；跨进程中断恢复；完成 / 阻塞必须显式标记；可指派 worker、换 worker 重试 |
| **轨迹视图** | 把会话投影成时间轴：每条消息的模型调用、工具参数与结果、耗时、首字、token 四桶；支持搜索、折叠、虚拟化 |
| **文件历史与回滚** | 工作区文件按内容寻址留存版本；可查看历史、恢复；聊天消息支持 fork 和 rewind 代码 |
| **技能** | 全局 `~/.keeper/skills` 与项目 `<root>/keeper/skills`；项目技能遮蔽同名全局技能；启用的技能注入管理者上下文 |
| **MCP 连接器** | stdio / SSE / Streamable HTTP；静态 headers；OAuth 2.1；工具按项目启用，写工具逐次审批 |
| **MCP Server** | `keeper mcp` 暴露项目记忆、任务队列、验收与 worktree（stdio / 仅本机 Streamable HTTP + Bearer token）；写操作先提议，审批后执行 |
| **模型直连** | 直连四种协议：OpenAI Chat Completions / OpenAI Responses / Anthropic Messages / Gemini API；凭据卡管理 key、上下文窗口、缓存选项 |
| **手机访问** | 通过 Tailscale serve 访问桌面版，不需要公网端口或云端中继 |

## 项目记忆机制

<p align="center"><img src="assets/architecture.svg" alt="keeper 架构图" width="900"></p>

记忆正文在项目根的 `keeper/`：

| 文件 | 内容 |
|---|---|
| `PROJECT_STATE.md` | 现在为真：焦点、进行中、阻塞、下一步 |
| `DECISIONS.md` | 选了什么 + 为什么 |
| `LESSONS.md` | 可复用规则、踩过的坑 |
| `INDEX.md` | 导航，自动生成，不手改 |

`.agent/` 只放运行时状态：

| 路径 | 内容 |
|---|---|
| `.agent/sessions/*.jsonl` | 会话记录，只追加，压缩记录也在这里 |
| `.agent/tasks.json` | 持久任务队列 |
| `.agent/file-history/` | 内容寻址的文件版本 |
| `.agent/sub_agents/<slug>/MEMORY.md` | 子 agent 私有笔记，跨派发保留 |

全局数据在 `~/.keeper/`：`projects.json`（项目注册表）、`credential_cards.json`（模型凭据）、`skills/`（全局技能）。

启动注入顺序是 `DECISIONS → LESSONS → INDEX → PROJECT_STATE`。超过预算后先丢缩进细节，再按主题折叠；文件本身不会因为超预算被改写。CLI 自动整理只在 CLI 会话/任务边界、且「超过 soft 预算 + 内容有变化 + 过了冷却」时运行，整理前备份，`DECISIONS` / `LESSONS` 严格校验 id 守恒。Web 工作台只在 pinned 会话结束或改 pin 时自动运行记忆记录回合（record round），不会自动 tidy；MCP 和桌面壳也不会触发 tidy。需要手动整理时运行 `keeper memory tidy`（只读查看用 `keeper memory tidy --check`）。完整规则见 [REQUIREMENTS.md](docs/REQUIREMENTS.md) 与 [DECISIONS.md](docs/DECISIONS.md)；权限模型见 [PERMISSION_MODES.md](docs/PERMISSION_MODES.md)。

## 配置

常用环境变量；完整列表见 [.env.example](.env.example)。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `KEEPER_API_KEY` / `DEEPSEEK_API_KEY` | 无 | 模型 key；用凭据卡时不需要 |
| `KEEPER_PROVIDER` | `openai` | `openai` / `openai-responses` / `anthropic` / `gemini` |
| `KEEPER_BASE_URL` | `https://api.deepseek.com/v1` | 服务地址；`openai` 带版本号，`anthropic` 不要带 `/v1` |
| `KEEPER_MODEL` | `deepseek-chat` | 模型名 |
| `KEEPER_CONTEXT_WINDOW` | `65536` | 模型上下文窗口；凭据卡上填了窗口时以卡片为准 |
| `KEEPER_PERMISSION_MODE` | `workspace-write` | `read-only` / `workspace-write` / `full-access` |
| `KEEPER_MEMORY_AUTO` | 开 | CLI 会话/任务边界自动记录并整理记忆（Web pinned 会话的记录回合也受它控制）；`0` 关闭 |
| `KEEPER_HOME` | `~/.keeper` | 全局项目注册表、凭据和技能目录 |

`.env` 放在**项目根目录**——即 `keeper --root` 指定的目录（未指定 `--root` 时为当前工作目录）；CLI 会从项目根读取。Shell 中已导出的环境变量优先于 `.env`，保存过的凭据卡优先于两者。

`keeper` 命令行入口同样保留，适合脚本和自动化。

## 开发

```bash
python -m pip install -e ".[test]"
pytest -q

cd web
npm ci
npm run build      # tsc -b + vite build
npm test           # vitest
npm run lint
```

CI 在 Ubuntu 上运行后端测试与前端构建；前端单测和 lint 目前是非阻塞步骤。

真实 Claude Code / Codex 进程的集成测试是 opt-in 的：

```bash
KEEPER_LIVE_DAEMON_TESTS=1 pytest -m live_daemon
```

## 已知限制

- **跨终端误判中断**：在另一个终端执行任意 `keeper task` 命令，可能把本终端正在跑的任务误标为中断——没有跨进程的存活检测。
- **中断重跑不幂等**：worker 在改动落盘前被中断，恢复后会重新执行同一批改动，可能重复修改文件。
- **fanout 并发交付误判**：并行子任务的 `allowed` 写范围重叠时，交付判定依据的是全工作区前后指纹差，兄弟任务的写入可能把零改动任务误判成 done + verified；keeper 自己的批次记录与兄弟任务日志也可能被误报为越界改动（仅提示级，不会还原）。管理者验收时须自行核对产物归属；单发派发不受此影响。
- **队列任务的越界提示误报**：`keeper task run` / `keeper task retry` 不限定可写范围，外部 worker 自己的合法交付会在完成摘要里被提示为「检测到 allowed 范围外改动」。仅提示文字，不影响成功 / 失败判定，也不会还原文件。
- **自动整理目前仅限 CLI**：目前自动 tidy（`run_tidy`）只在 CLI 会话/任务边界运行（先记录回合，再按预算与冷却闸门整理）。Web 工作台只在 pinned 会话结束/改 pin 时自动运行记录回合，不会自动 tidy；MCP 与桌面壳不会触发 tidy。需要整理请手动运行 `keeper memory tidy`（只读查看用 `keeper memory tidy --check`）。

## License

keeper 以 GNU General Public License v3.0 或更高版本发布（`GPL-3.0-or-later`）。完整条款见 [LICENSE](LICENSE)，版权与第三方声明见 [NOTICE](NOTICE) 和 [ATTRIBUTION.md](ATTRIBUTION.md)。

keeper 是独立项目，与 Orbital、pi-agent 没有隶属或背书关系。

## 来源与致谢

- **Orbital**（GPL-3.0-or-later，© 2026 Orbital Contributors）：Web 前端移植自 Orbital 的 Web UI；部分后端工具、provider adapter 和 transport 改编自 Orbital。逐文件版权头保留在源码中，完整清单见 [ATTRIBUTION.md](ATTRIBUTION.md)。
- **pi-agent**（MIT，© 2025 Mario Zechner）：压缩、消息队列、循环与工具输出的部分实现移植自 pi-agent；MIT 许可全文见 [ATTRIBUTION.md](ATTRIBUTION.md)。
- **DeepSeek Harness**（MIT）：四种协议与提供商设置的设计参考，未复制代码。
- `web/src/vendor/project-page/` 从 Orbital plugin 仓库 vendored（commit `5017abe`，GPL-3.0-or-later），并经 keeper 本地修改（品牌等）；`MANIFEST.json` 记录当前文件哈希，请勿手改。
