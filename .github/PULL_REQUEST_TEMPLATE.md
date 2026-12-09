## 改了什么

<!-- 一两句话说清改动范围 -->

## 为什么

<!-- 关联 issue 或说明动机 -->

## 怎么验证

- [ ] `python -m pytest -q`
- [ ] `cd web && npm run build`（改前端时）
- [ ] 手动验证（写明步骤；不适用就说明原因）

## 检查

- [ ] 一次 PR 只做一件事
- [ ] 行为改动配了测试
- [ ] 未提交 `.env`、`dist/`、`dist-next/`、`CLAUDE.md`、`HANDOFF*.local.md`、`docs/local/` 等本地文件
- [ ] 新增源文件带 SPDX 版权头
- [ ] 涉及决策时已更新 `docs/DECISIONS.md`
- [ ] 没有在公开内容里泄露 API key 或项目私有数据
