# Changelog

格式参考 [Keep a Changelog](https://keepachangelog.com/)，版本号遵循 [Semantic Versioning](https://semver.org/)。

## [Unreleased]

## [0.4.0] - 2026-12-09

### Added

- GitHub Actions CI：后端 `pytest -q`、前端 `npm ci && npm run build`；前端单元测试与 lint 暂为非阻塞作业。
- 公开文档入库：`REQUIREMENTS.md`、`DECISIONS.md`、`MAINTENANCE.md`、`REFERENCES.md`、`PERMISSION_MODES.md`、`M6_IMPLEMENTATION.md`、`BACKGROUND_TIDY_FEASIBILITY.md`。
- Web / 桌面优先的 README，包含源码运行与桌面构建步骤。
- keeper 应用图标与主题色。
- 社区文件：`CONTRIBUTING.md`、`SECURITY.md`、`CODE_OF_CONDUCT.md`、issue / PR 模板、`.editorconfig`。

### Changed

- 项目采用 GPL-3.0-or-later，补充 `NOTICE` 与 `ATTRIBUTION.md` 记录 Orbital 与 pi-agent 的来源。

### Notes

- 首个公开 Release 为 `v0.4.0`。仓库内此前的 `0.3.0` 只是开发版本号，未单独发布。
