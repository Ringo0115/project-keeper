# keeper

[![CI](https://github.com/Ringo0115/project-keeper/actions/workflows/ci.yml/badge.svg)](https://github.com/Ringo0115/project-keeper/actions/workflows/ci.yml)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-blue.svg)](LICENSE)

> 给本地项目配一个「长期在岗」的 AI 管家。项目记忆写成 Markdown 存在仓库里，换会话、换模型、换 agent 都不丢上下文。

keeper 是本地运行的 AI agent 工作台：Web 界面 + Windows 桌面壳，服务只监听 `127.0.0.1`。

通用 coding agent 每次会话都从零开始，但项目状态、决策和教训属于代码库，不属于某次对话。keeper 把这些内容写成可读、可 diff、可手改的 Markdown，放进项目里：任务开始前装进上下文，任务结束后自动整理。人工写入必须经过人审，自动整理靠备份和条目 id 守恒可以回滚。

项目是主对象，会话不是。记忆存在项目里，所以一个 agent 做不下去时，换另一个 agent 读同一份记忆就能接着做。

<p align="center"><img src="assets/screenshot-web.png" alt="keeper Web 界面" width="900"></p>

## 能力

| 能力 | 说明 |
|---|---|
| **项目记忆** | 四个 Markdown 文件跨会话注入；条目 id、预算与注入折叠；会话结束自动整理，备份 + id 守恒可回滚；`pinned` 保护的条目整理后会被还原 |
| **管理者与子 agent** | 每个项目一个管理 agent；长任务派给可替换的 worker（内置 loop / Claude Code / Codex）。子 agent 可在会话里直接 pin 住对话，执行中支持审批、插话、取消、停止 |
| **持久任务队列** | `.agent/tasks.json`；跨进程中断恢复；完成 / 阻塞必须显式标记；可指派 worker、换 worker 重试 |
| **轨迹视图** | 把会话投影成时间轴：每条消息的模型调用、工具参数与结果、耗时、首字、token 四桶；支持搜索、折叠、虚拟化 |
| **文件历史与回滚** | 工作区文件按内容寻址留存版本；可查看历史、恢复；聊天消息支持 fork 和 rewind 代码 |
| **技能** | 全局 `~/.keeper/skills` 与项目 `<root>/keeper/skills`；项目技能遮蔽同名全局技能；启用的技能注入管理者上下文 |
| **MCP 连接器** | stdio / SSE / Streamable HTTP；静态 headers；OAuth 2.1；工具按项目启用，写工具逐次审批 |
| **MCP Server** | `keeper mcp` 暴露项目记忆、任务队列、验收与 worktree（stdio / 仅本机 Streamable HTTP + Bearer token）；写操作先提议，审批后执行 |
| **模型设置** | 直连四种协议：OpenAI Chat Completions / OpenAI Responses / Anthropic Messages / Gemini API；凭据卡管理 key、上下文窗口、缓存选项 |
| **手机访问** | 通过 Tailscale serve 访问桌面版，不需要公网端口或云端中继 |

## 安装

### 方式一：Windows 免安装版（推荐）

1. 从 [Releases](https://github.com/Ringo0115/project-keeper/releases) 下载 `keeper-v<version>-win64.zip`。
2. 解压到任意目录，运行 `keeper.exe`。
3. 服务只监听 `127.0.0.1`，端口从 8000 起自动选择空闲端口。Windows 11 自带 WebView2；Windows 10 若缺少运行时，请先安装 [WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)。

> 本版本未做代码签名，首次运行时 Windows SmartScreen 可能提示「未知发布者」。

### 方式二：Windows 安装包（可选）

Releases 中若提供 `keeper-Setup-<version>.exe`，双击安装即可（默认目录 `C:\keeper`，需要管理员权限；缺少 WebView2 时安装器会自动引导安装）。

也可以自己构建：

```powershell
powershell -File scripts/build-desktop.ps1
# 产物：dist/keeper/keeper.exe
# 安装包：installer/Output/keeper-Setup-<version>.exe（需要 Inno Setup 6）
```

构建需要 Python 3.11+、Node 20+；安装包额外需要 [Inno Setup 6](https://jrsoftware.org/isinfo.php)。

### 方式三：源码运行（Windows / macOS / Linux）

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

### 首次配置

启动后打开「设置 → 模型 → 大模型设置」添加一张凭据卡：选择协议（OpenAI Chat Completions / OpenAI Responses / Anthropic / Gemini），填 base_url、API key、模型名。

key 只保存在 `~/.keeper/credential_cards.json`（权限 `0600`），不会写进项目。凭据卡优先于环境变量；不想用界面时也可以用 `.env`，见 [.env.example](.env.example)。

## 快速开始

1. 新建项目，或导入一个已有目录。
2. 在聊天框和项目管理者对话。它自己处理读文件和短改动，把编码、重构这类长任务派给子 agent。
3. 子 agent 执行时，审批、插话、取消都在界面里完成；结果回到同一个会话。
4. 打开「轨迹」查看每一步的模型调用、工具、耗时和 token。
5. 文件改错了，在文件预览里看历史并回滚；消息粒度也可以 rewind。

## 项目记忆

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

启动注入顺序是 `DECISIONS → LESSONS → INDEX → PROJECT_STATE`。超过预算后先丢缩进细节，再按主题折叠；文件本身不会因为超预算被改写。自动整理只在「超过 soft 预算 + 内容有变化 + 过了冷却」时运行，整理前备份，`DECISIONS` / `LESSONS` 严格校验 id 守恒。完整规则见 [REQUIREMENTS.md](docs/REQUIREMENTS.md) 与 [DECISIONS.md](docs/DECISIONS.md)；权限模型见 [PERMISSION_MODES.md](docs/PERMISSION_MODES.md)。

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
| `KEEPER_MEMORY_AUTO` | 开 | 会话 / 任务结束后自动记录并整理记忆；`0` 关闭 |
| `KEEPER_HOME` | `~/.keeper` | 全局项目注册表、凭据和技能目录 |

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

## 其他入口

`keeper` 命令行入口仍然保留，适合脚本和自动化；Web / 桌面是主要形态。

### 给外部 Coding Agent 挂载 keeper（MCP）

```bash
# stdio（Claude Code / Codex 的常规接法）
python -m keeper mcp --root /path/to/project

# Streamable HTTP：只监听 127.0.0.1:8765/mcp
python -m keeper mcp --root /path/to/project --transport streamable-http --port 8765
```

stdio 模式供外部 Agent 以子进程方式挂载；Streamable HTTP 每个请求必须带 `Authorization: Bearer <token>`，token 在 `~/.keeper/mcp_server_token.json`（可用 `KEEPER_MCP_TOKEN` 覆盖）。Resource URI 为 `keeper://memory/{decisions,lessons,project_state,index}`、`keeper://tasks/active`、`keeper://tasks/recent-failures`。外部 Agent 可以读取记忆、查询/标记任务状态、触发验收和查看 worktree；写项目记忆、改项目验收配置、回滚会话 worktree 只会创建待审批提议：

```bash
python -m keeper proposal list --root /path/to/project
python -m keeper proposal approve <proposal-id> --root /path/to/project
```

标记完成（`complete_task`）仍会经过项目验收钩子，验收不通过不会标记 done。详见 [DECISIONS.md](docs/DECISIONS.md) 的 D-078。

## License

keeper 以 GNU General Public License v3.0 或更高版本发布（`GPL-3.0-or-later`）。完整条款见 [LICENSE](LICENSE)，版权与第三方声明见 [NOTICE](NOTICE) 和 [ATTRIBUTION.md](ATTRIBUTION.md)。

keeper 是独立项目，与 Orbital、pi-agent 没有隶属或背书关系。

## 来源与致谢

- **Orbital**（GPL-3.0-or-later，© 2026 Orbital Contributors）：Web 前端移植自 Orbital 的 Web UI；部分后端工具、provider adapter 和 transport 改编自 Orbital。逐文件版权头保留在源码中，完整清单见 [ATTRIBUTION.md](ATTRIBUTION.md)。
- **pi-agent**（MIT，© 2025 Mario Zechner）：压缩、消息队列、循环与工具输出的部分实现移植自 pi-agent；MIT 许可全文见 [ATTRIBUTION.md](ATTRIBUTION.md)。
- **DeepSeek Harness**（MIT）：四种协议与提供商设置的设计参考，未复制代码。
- `web/src/vendor/project-page/` 是 Orbital plugin 仓库的字节级 vendored copy（commit `5017abe`，GPL-3.0-or-later），由 `MANIFEST.json` 校验，请勿手改。
