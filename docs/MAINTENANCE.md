# keeper 维护手册

> 最后更新：2026-11-22
> 读者：未来的你、新会话的 Claude。
> 本文是流程的唯一事实源；需求见 [REQUIREMENTS.md](REQUIREMENTS.md)，决策理由见 [DECISIONS.md](DECISIONS.md)。

## 1. 单一事实源

同一事实只写一处，其他地方只链接。

| 内容 | 唯一位置 | 不放在 |
|---|---|---|
| 代码行为、接口、测试 | `keeper/` + `tests/` | docs 里复制实现细节 |
| 需求、范围、验收 | `docs/REQUIREMENTS.md` | README、memory |
| 决策、理由、替代方案 | `docs/DECISIONS.md` | REQUIREMENTS 正文、memory |
| 维护流程、冷启动、清单 | `docs/MAINTENANCE.md` | CLAUDE.md 正文 |
| 外部参考、许可证 | `docs/REFERENCES.md` | DECISIONS 正文、memory |
| 当前状态、教训、跨会话上下文 | 产品运行时项目根 `keeper/`；开发期用 Claude memory 指针 | docs 里写日常状态 |
| 给新会话的入口 | 本地 `CLAUDE.md`（不随仓库发布） | README |

三种「记忆」不要混：

- **仓库文档**：`docs/`，给开发 keeper 的人 / 会话看。
- **Claude memory**：开发机上的 Claude Code 本地 memory 目录（不在仓库内），给新会话补跨会话上下文，只放指针。
- **产品运行时 memory**：目标项目的 `keeper/`，是 keeper 这个产品管项目时写的数据，不是 keeper 自己的开发文档。`.agent/memory/` 只放锁、run record、checkpoint 标记等内部状态。

## 2. 冷启动

### 2.1 开发 keeper（新 Claude 会话）

1. `CLAUDE.md`（约 1 分钟）。
2. `docs/REQUIREMENTS.md`（约 2 分钟）。
3. `docs/DECISIONS.md` 的 open / 最近条目（约 2 分钟）。
4. `docs/MAINTENANCE.md`（约 1 分钟）。
5. `git log -5` + `pytest -q`（约 2 分钟）。

目标：**8 分钟内**知道「做到哪、下一步、硬约束」。

### 2.2 运行 keeper 管目标项目

1. `keeper/PROJECT_STATE.md`。
2. `keeper/DECISIONS.md`。
3. `keeper/LESSONS.md`。
4. `keeper/INDEX.md`。
5. 当前 task / 最近 session。

目标：**2 分钟内**知道「项目状态、关键决策、坑、下一步」。

## 3. 每里程碑检查清单

每完成一个 M（M0–M7，含 M5.0 / M5.1a / M5.1b；M6 内部按 R1–R11 分组）做一次：

- [ ] `pytest -q` 全绿。
- [ ] 本地进度笔记（不随仓库发布）与 `README.md` 的进度和 docs 链接更新。
- [ ] `docs/REQUIREMENTS.md` 里程碑状态、验收标准更新。
- [ ] `docs/DECISIONS.md` 新增决策；旧决策标 `superseded`。
- [ ] `docs/MAINTENANCE.md` 只在流程变化时改。
- [ ] Claude memory 的 `keeper-project` 更新当前里程碑 + 指针，不抄正文。
- [ ] 提交；需要时打 tag。
- [ ] 做一次 review（见 §7）。

## 4. 决策怎么记、怎么废弃

- ID：`D-001`、`D-002`……只增不减。
- 每条写：日期、背景、选项、结论、理由、影响、取代关系、链接。
- 只追加，不改旧条目。
- 决策变化时：新增一条，旧条目状态改 `superseded by D-xxx`；旧条目正文保留。
- 每里程碑 review 一次；过期但没有替代的，标 `deprecated` 并写原因。
- 决策正文进 `docs/DECISIONS.md`；memory 只留「最近决策 / 指针」。

## 5. Memory 规则

### 5.1 Claude memory（开发 keeper 用）

文件控制在 5 个：

| 文件 | 放什么 |
|---|---|
| `user-profile.md` | 用户背景、知识储备 |
| `collaboration-style.md` | 讲解 / 协作方式 |
| `memory-hygiene.md` | 什么时候写 memory、docs 与 memory 的分工 |
| `keeper-project.md` | 仓库位置、当前里程碑、docs 指针、硬约束 |
| `keeper-references.md` | pi-agent / Orbital 的路径、许可证、借了什么 |

规则：

- 只放指针和跨会话上下文，不复制 `docs/` 正文。
- 谁写：assistant 提议，用户确认；用户可手改。
- 何时读：新会话开始。
- 何时写：拍板决策、完成里程碑、新增参考。
- 冲突 / 过期：以 docs 为准；指针失效就改或删，不保留旧结论。

### 5.2 产品运行时 `keeper/`（keeper 管目标项目用）

文件：

- `PROJECT_STATE.md`：现在为真。
- `DECISIONS.md`：选了什么 + 为什么。
- `LESSONS.md`：可复用规则 / 坑。
- `INDEX.md`：导航，自动生成。
- `*_ARCHIVE.md`：被取代 / 已完成的条目。

规则：

- 谁写：agent 提议，人批准 diff；拒绝后文件不变。
- 何时读：每个 run 开始时重新渲染；变化作为上下文尾部补丁插入，不重建静态 system 头。
- 何时写：task 结束、里程碑结束、用户要求复盘。
- 冲突：代码 / 测试 > 文档 > memory；先报告，不擅自改结论。
- 过期：`supersedes` + archive；不删除；每里程碑 review。
- 不写：日常流水账、代码结构复述、已经写在 `docs/` 的仓库文档。

### 5.3 两种 memory 不要混

- Claude memory 是「开发 keeper 的会话上下文」。
- `keeper/` 是「keeper 管的目标项目的运行时记忆」。
- `docs/` 是「keeper 仓库的开发文档」。

## 6. 冲突裁决

顺序：

1. **代码 / 测试**：行为事实。
2. **需求**：意图、范围、验收。
3. **决策**：理由、替代方案。
4. **memory**：笔记、指针。

规则：

- 发现冲突先报告，不擅自改代码或改结论。
- 代码与需求冲突：要么修 bug，要么改需求并记决策；不能静默二选一。
- 决策与代码冲突：代码是现状，决策可能已过期；新增决策标 `superseded`。
- memory 与 docs 冲突：以 docs 为准，修 memory。

## 7. Review 节奏

只按里程碑：**每完成一个 M 做一次**，不设月度 review。

review 是什么：

- 不是逐行代码审查，也不是开会。
- 用 30–60 分钟，对照 code / tests / docs / memory，确认：
  - README 进度对。
  - REQUIREMENTS 验收对。
  - DECISIONS 有新增 / 废弃。
  - MAINTENANCE 流程对。
  - memory 指针有效、没有重复。
  - 没有过期或矛盾。
- 输出：更新 docs + memory + 提交；不写长篇会议纪要。
- 谁拍板：用户；agent 提议并记录。

## 8. 防腐烂清单

- 同一事实只写一处。
- `CLAUDE.md` 不超过一屏。
- README 只留 quick start、工具表、当前里程碑、docs 链接。
- 删除失效指针；不保留旧结论。
- `DECISIONS.md` 只追加；旧条目 `superseded`。
- memory 不放仓库文档正文。
- 每次 review 检查 docs 链接可点。
- 发现文档和代码不一致，先报告，再决定改哪边。

## 9. 禁止事项

- 未经明确允许，不改 `keeper/` 和 `tests/`。
- 不提交 `CLAUDE.md`、`.env`、`.agent/` 或 memory 文件。
- 不无声改 memory；必须 diff / 审批。
- 不复制 GPL 代码或文案；只借结构。
- 不把「文本回答」当任务完成；必须显式标记。
- 不在 docs 里写日常状态；状态进 memory。
- 不把 memory 当第二份需求文档。

## 10. 文件地图

```text
keeper/
├── README.md              # 人类入口：定位、安装、quick start
├── docs/
│   ├── REQUIREMENTS.md    # 意图、场景、范围、验收
│   ├── DECISIONS.md       # 决策记录
│   ├── MAINTENANCE.md     # 本文件
│   ├── REFERENCES.md      # 参考项目与许可证边界
│   ├── PERMISSION_MODES.md
│   ├── M6_IMPLEMENTATION.md
│   ├── BACKGROUND_TIDY_FEASIBILITY.md
│   └── local/             # 开发期记录（gitignored，不随仓库发布）
├── keeper/                # 运行时代码
├── tests/                 # 测试
└── web/                   # Web 前端

目标项目里的运行时数据（不属于本仓库）：
  keeper/                   # 产品记忆正文（四文件 + archive + backups）
  .agent/sessions/          # 会话 JSONL
  .agent/tasks.json         # 任务队列
  .agent/file-history/      # 文件版本历史
```