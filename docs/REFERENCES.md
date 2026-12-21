# 参考项目

> 最后更新：2026-12-21
> 只记「在哪、什么许可证、借了什么」；具体实现在 keeper 自己的代码里。

## 实现顺序

1. **先看 pi-agent 有没有对应实现**；有就移植/改写成 Python（MIT，移植代码时保留版权声明）。
2. **pi 没有，再看 Orbital**；前端 `web/` 整体移植自 Orbital Web UI、部分后端文件（如 adapter / utils / transport 等）改编 — 逐文件清单与相似度见 `ATTRIBUTION.md`（GPL-3.0-or-later，保留版权声明）；其余未列清单部分只做设计参考（不复制代码或文案，GPL-3.0-or-later）。
3. **两者都没有，才自己设计**；在 DECISIONS 里写清楚为什么不能照搬，并标注「新设计」。
4. 评审时先问「参考实现怎么做的」，再看 keeper 的差异；不要默认自研。

## pi-agent

- 源码在 `pi/` 子目录（开发机本地 clone，不随仓库发布）。
- 许可证：MIT。
- 借：
  - `AGENTS.md` / `CLAUDE.md` 加载：`packages/coding-agent/src/core/resource-loader.ts`（`loadContextFileFromDir`）。
  - 压缩：`packages/coding-agent/src/core/compaction/compaction.ts`（`DEFAULT_COMPACTION_SETTINGS`、`findCutPoint`、split-turn 的 turn prefix summary、六段摘要、`estimateContextTokens`、`getSummarizationFailure`）。
  - 摘要输入：`packages/coding-agent/src/core/compaction/utils.ts`（`serializeConversation` 把工具结果头截断到 2000 字符；没有整体上限、不分块）。
  - 压缩触发：`packages/coding-agent/src/core/agent-session.ts` 的 `_checkCompaction`（threshold / overflow 两类）。
  - 传输重试：`packages/ai/src/utils/retry.ts` 的 `retryAssistantCall`（指数退避，默认 3 次 / 2s）。
  - 工具输出上限：`packages/coding-agent/src/core/tools/truncate.ts`（2000 行 / 50KB，取先到的）。
  - 持久任务原则：`packages/durable/src/harness/task-graph.ts`、`scheduler.ts`（只借「durable record + restart limit」原则，不搬实现）。
- 不借：TUI、扩展系统、durable 存储层、多 provider。

## DeepSeek Harness（dsh）

- 开发机本地 clone，不随仓库发布。
- 许可证：MIT。
- 借（协议与提供商设置的设计 / 语义，不搬 TS 实现）：
  - 四种协议表与自定义提供商的字段：`packages/llm/llm-pi-ai/src/provider.ts`（`openai-completions` / `openai-responses` / `anthropic-messages` / `google-generative-ai`）、`config.ts`。
  - 协议实现由外部 `@earendil-works/pi-ai` 承担；keeper 用 Python 官方 SDK 重写 `responses_adapter.py` / `gemini_adapter.py`。
  - 网关兼容开关的语义（`maxTokensField`、`supportsDeveloperRole`、`thinkingFormat` 等）：`provider.ts` 的 compat 表；keeper 目前只做了 Responses 的 temperature 回退与 Gemini 的自动函数调用关闭。
  - 提供商设置页的信息结构（Provider ID / 显示名称 / 协议 / 模型探测）：`packages/client/ui-settings-models/`。
- 不借：TS 运行时、pi-ai 的 catalog 数据、自动路由、事件 seam 的具体形状。

## Orbital

- 开发机本地 clone，不随仓库发布。
- 许可证：GPL-3.0-or-later。
- 来源与引人范围以仓库根 `ATTRIBUTION.md` 为逐文件权威清单：前端 `web/` 整体移植自 Orbital Web UI；部分后端文件（adapter / utils / transport 等）为改编。以下列表记录其余部分的设计参考来源（不复制代码或文案）：
  - 记忆四角色、entry 形状、`supersedes`、archive：`agent_os/agent/memory_entries.py`。
  - 记忆治理（M5）：`FILE_BUDGETS` 的 soft / hard、`consolidation_target`、`inject_view` 折叠、`new_entry_id` / `stamp` 的 id 规则、`postpass_conservation` 的守恒校验：`agent_os/agent/memory_entries.py`。
  - memory pass、备份、id 守恒、run record、`auto_run_due` 冷却、watermark、单飞：`agent_os/agent/memory_editor.py`。
  - 运行结束的记录提示：`agent_os/agent/loop.py`。
  - 任务队列状态机、item 指派 worker、`reclaim_on_startup`、显式完成契约与 text-only 纠正回合：`agent_os/queue/models.py`、`agent_os/queue/dispatcher.py`。
  - 压缩降级：`agent_os/agent/compaction.py` 的 `_usable_summary`（拒绝 tool call / JSON / 空文本）、`_summarize`（一次重试）、`_digest`（确定性兜底）和「前缀没有新内容就跳过」规则。
  - 管理 agent 与 worker 的职责分层、manager prompt 的派发规则（先查项目部署指令 / 偏好，再决定自己做什么、派给谁）：`agent_os/agent/prompt_builder.py`。
  - 派发工具（M6）：`agent_os/agent/tools/agent_message.py` 的 send / respond / stop / list / status、send 结束回合并在完成后唤醒、depth 与发送次数上限；`agent_os/agent/tools/fanout.py` 的 2–5 个独立子任务并行、brief / label / files_scope、全部完成后一次唤醒。
  - worker 继承提示（M6）：`agent_os/agent/sub_agent_prompt.py` 的记忆文件路径按需读、自己的 `MEMORY.md`、同项目 peer 的 `MEMORY.md`、禁止写 Layer-1。
  - worker 输入组装（M6）：`agent_os/daemon_v2/sub_agent_manager.py` + `recap.py` 的继承提示 + 对话 recap + 日志路径 + 任务 brief；recap 只补上次派发之后，按字节预算裁剪。
  - 完成记录与唤醒（M6）：`agent_os/daemon_v2/lifecycle_observer.py` 的 `[Sub-agent]` 完成记录，含完整回复与 transcript 路径。
  - 运行结束记忆记录回合（M6）：`agent_os/agent/loop.py` 的受限工具、只在记忆文件内、带备份 / 守恒 / run record。
  - worker 名册（M6）：`agent_os/agents/manifest.py` + `manifests/*.yaml` 的 slug / 能力 / `routing_hint` / 权限 / autonomy。
  - 任务来源管道（来源接入阶段，M6 之后）：`agent_os/sources/core.py` 的去重、baseline、同 subject 合并、hold、一次一条、gap / failure code；`sources/model.py` 的 `Item` / `Resolve`；`sources/ADAPTERS.md` 的 adapter 契约；`sources/adapters/feishu.py` 的出站长连接与「飞书不补发、记录缺口」。
  - 路由（来源接入阶段）：`agent_os/api/routes/workbench.py` 的 `pick_project`（模型从候选项目选，失败落 Quick Tasks / 让用户选）——keeper 只借「映射优先 + 模型兜底 + 待确认」的结构，不照搬纯模型路由。
  - 外部内容按「材料」注入（来源接入阶段）：`agent_os/sources/framing.py` 的思路，防 prompt injection。
- 不照搬（设计上不采用）：daemon 运行时、asyncio 调度实现、Skills、预算 / 用量账本、triggers、browser、多 transport 抽象（SDK / ACP / PTY / app-server）、archive contents table（会与 keeper 的 INDEX / `parse_entries` 计数冲突）、Orbital 的 pinned 实现（keeper 用自己的备份回滚）、Orbital 的飞书 adapter 实现（GPL，只读协议与结构）。注：Web 前端与部分后端文件已按许可证移植 / 改编，不在此「不借」范围内，逐文件见 `ATTRIBUTION.md`。

## 对应表

| 概念 | pi-agent | Orbital | keeper 计划 |
|---|---|---|---|
| 项目指令 | `resource-loader.ts` 加载 `AGENTS.md` / `CLAUDE.md` | — | `CLAUDE.md`（薄入口） |
| 会话记忆 | session 树 + compaction | session / history | `keeper/session.py`（已有）+ `keeper/compaction.py`（M4） |
| 项目记忆 | 无对应 | `memory_entries.py` / `memory_editor.py` | `keeper/memory.py`（M2） |
| 记忆治理 | 无对应 | `memory_entries.py` 预算 / id / 折叠；`memory_editor.py` 整理 pass / 备份 / 守恒 | `keeper/memory.py` + 整理模块（M5） |
| 任务 | `durable` task graph | `queue/models.py` / `dispatcher.py` | `keeper/tasks.py`（M3） |
| 管理 agent / 派发 | 无 | `prompt_builder.py` + `tools/agent_message.py` / `fanout.py` | M6 管理者 + 单发 / fanout |
| 交接 | session 树 + compaction | 共享 Layer-1 + `recap.py` + 完成记录 | M6 共享记忆 + recap + 完成记录 |
| worker 私有记忆 | 无 | `sub_agent_prompt.py` / `sub_agents/<slug>/MEMORY.md` | M6 每个 worker 一个 MEMORY.md |
| 运行结束写回 | 无 | `loop.py` 的记忆记录回合 | M6 自动记录回合（备份 + 守恒） |
| Worker 适配 | 多 provider / SDK | sub-agent transports | M6 Worker 名册 + 内置 / 外部 CLI 子进程 |
| 任务来源 | 无 | `sources/core.py` / `adapters/` | 来源接入阶段：`keeper/sources.py` + 选择器 adapter |
| 收件箱 / 路由 | 无 | `sources/core.py` + `workbench.py` | 来源接入阶段：收件箱 + 映射优先 / 模型兜底 |
| 压缩 | `compaction.ts` | `compaction.py` | `keeper/compaction.py`（M4 已实现） |
| 人审 | HITL / beforeToolCall | approvals | `keeper/approval.py`（已有） |

## 许可证边界

- **MIT（pi-agent）**：可以移植代码，保留版权声明；keeper 仍优先用 Python 重写，保持风格一致。已移植部分见 `ATTRIBUTION.md`。
- **GPL-3.0-or-later（Orbital）**：前端 `web/` 整体移植自 Orbital Web UI；部分后端文件（如 adapter / utils / transport 等，完整清单与相似度见 `ATTRIBUTION.md`）为改编；其余未列清单部分为设计参考（无代码复制）。逐文件保留 Orbital 版权与 SPDX 标识；`ATTRIBUTION.md` 是逐文件来源的权威清单。keeper 整体按 GPL-3.0-or-later 发布，不再声称「不复制代码」。审计过程记录不随仓库发布。
- **飞书协议（来源接入阶段，M6 之后）**：按飞书官方文档和 MIT 的 `lark-oapi` 实现（长连接、protobuf 帧、重连、事件订阅）；不复制 Orbital 的 GPL 实现。

## 更新规则

- 新增参考项目时更新本文。
- memory 只留路径、许可证、借了什么；细节不复制。
- 参考项目升级导致路径变化时，先改本文，再改 memory 指针。