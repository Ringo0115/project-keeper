# 安全策略

## 支持范围

keeper 处于 0.x 阶段，只为最新 `main` 和最近一次发布提供安全修复。

## 报告漏洞

请**不要**开公开 issue。使用 GitHub 的私密漏洞报告：

<https://github.com/Ringo0115/project-keeper/security/advisories/new>

报告里请包含：

- keeper 版本与安装方式（桌面安装包 / 源码运行）
- 操作系统
- 复现步骤与影响
- 相关日志（先删除敏感信息）

**不要**附带真实的 API key、`~/.keeper/credential_cards.json` 或项目私有内容；用占位值复现即可。

## 已知的安全边界

- Web 服务默认只监听 `127.0.0.1`，并校验 Host 白名单、写请求的 Origin 与 Content-Type、WebSocket 握手 Origin；通过 Tailscale serve 暴露时，访问控制由 Tailscale 负责（本机回环请求被视为本地）。
- API key 保存在 `~/.keeper/credential_cards.json`（权限 `0600`），不写入项目文件，也不进日志。
- 不可逆操作与外部工具调用默认需要审批；关闭审批会扩大风险面。
- 项目记忆、会话记录与文件历史是本地明文存储，不做加密。
- **OS 级沙箱只覆盖部分平台与写入边界（不是完整沙箱）**：
  - Windows：shell 使用受限令牌 + Job Object；`workspace-write` 只能写工作区与 `.keeper-tmp`，`read-only` 完全不能写；该机制只限制写，读与进程可见性不受限；进程 / 作业内存、进程数与 CPU 时间上限可配置。
  - Linux：优先 `bwrap`，回退纯 Python Landlock；`workspace-write` 限工作区与 `/tmp`（`bwrap` 下为私有 tmpfs），`read-only` 除 `/dev/null` 外不能写；探测失败 fail-closed 报错，不回退到裸运行。
  - macOS：目前没有 OS 级沙箱边界，沿用应用层权限限制；如需强隔离，请使用外部容器或云端执行。
- 可选云端执行（`[cloud]` extra / Docker）是独立子系统，与本地默认模式分离；其隔离与网络边界见 `docs/CLOUD_EXECUTION.md`。
- 权限模式与边界的详细规则见 `docs/PERMISSION_MODES.md`。

## 响应

维护者会尽力尽快确认。这是一个个人维护的项目，不提供漏洞赏金。
