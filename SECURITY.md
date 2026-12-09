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

- Web 服务只监听 `127.0.0.1`；通过 Tailscale serve 暴露时，访问控制由 Tailscale 负责。
- API key 保存在 `~/.keeper/credential_cards.json`（权限 `0600`），不写入项目文件，也不进日志。
- 不可逆操作与外部工具调用默认需要审批；关闭审批会扩大风险面。
- 项目记忆、会话记录与文件历史是本地明文存储，不做加密。
- 未启用 OS 级沙箱；agent 能访问的范围以运行 keeper 的用户权限为界。

## 响应

维护者会尽力尽快确认。这是一个个人维护的项目，不提供漏洞赏金。
