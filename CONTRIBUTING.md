# 参与 keeper

感谢有兴趣。keeper 是本地优先的项目记忆与 agent 工作台，以 GPL-3.0-or-later 发布，服务只监听 `127.0.0.1`。

## 先读

- [README.md](README.md) — 能力、安装与快速开始
- [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md) — 范围与非目标
- [docs/DECISIONS.md](docs/DECISIONS.md) — 已拍板的决策及理由；改动前先确认没有相反结论
- [docs/MAINTENANCE.md](docs/MAINTENANCE.md) — 流程与「单一事实源」约定

## 开发环境

- Python 3.11+
- Node.js 20+（CI 使用 22）
- Windows / macOS / Linux 均可跑后端与 Web；桌面壳目前只支持 Windows

### 后端

```bash
python -m pip install -e ".[test]"
python -m pytest -q
```

会启动真实 `claude` / `codex` 进程的 live 用例默认跳过，需要时显式开启：

```bash
KEEPER_LIVE_DAEMON_TESTS=1 python -m pytest -q -m live_daemon
```

### 前端与 Web 界面

```bash
cd web
npm ci
npm run build      # tsc -b && vite build
npm test           # vitest；存量用例仍有个别不稳定
npm run lint
```

源码运行时 `web/dist` 不随仓库提交，必须先构建：

```bash
python -m uvicorn keeper.web.app:create_app --factory --port 8123
```

打开 <http://127.0.0.1:8123>。

### 桌面安装包

```powershell
python -m pip install -e ".[desktop-build]"
cd web
npm ci
cd ..
powershell -File scripts/build-desktop.ps1
# 需要 Python 3.11+、Node 20+；安装包额外需要 Inno Setup 6
```

## 提交前

- 行为改动配测试，`pytest -q` 全绿。
- 改前端跑 `npm run build`（类型检查 + 构建）。
- 一次 PR 只做一件事，说明「改了什么、为什么、怎么验证」。
- 新增源文件按现有格式加版权头：

  ```python
  # keeper — persistent project memory for AI agents
  # Copyright (C) 2026 keeper contributors
  # SPDX-License-Identifier: GPL-3.0-or-later
  ```

- 不要提交 `.env`、`dist/`、`dist-next/`、`CLAUDE.md`、`HANDOFF*.local.md`、`docs/local/` 等本地文件。

## CI

每次 push / PR 会跑：

- 后端：`python -m pytest -q`
- 前端：`npm ci && npm run build`
- 前端单元测试与 lint：目前是**非阻塞**作业，正在清理存量问题；新代码仍应尽量让它们通过。

PR 需要 CI 为绿。

## 文档约定

- `docs/` 是仓库文档的唯一事实源；README 负责「是什么、怎么用」，细节放 docs。
- 决策写进 `docs/DECISIONS.md`：新增条目，不改旧条目；被取代时标 `superseded`。
- 不要在 docs 里复制代码实现细节，代码与测试才是行为事实。

## 许可证

keeper 以 GPL-3.0-or-later 发布。提交 PR 即表示你同意按同一许可证授权你的贡献，并确认你有权这样做。引入第三方代码时请说明来源与许可证，并更新 [ATTRIBUTION.md](ATTRIBUTION.md) 与 [NOTICE](NOTICE)。

## 安全问题

不要开公开 issue，见 [SECURITY.md](SECURITY.md)。
