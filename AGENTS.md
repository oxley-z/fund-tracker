# Project Guidelines: `fund-tracker`

本文件为 `fund-tracker` 项目的跨工具通用协作规范（适用于 Antigravity、WorkBuddy、Cursor、Codex 等所有 AI 开发工具）。

## 开发目录与 Git 协作规范

- **统一开发目录**：所有开发工具统一直接在主仓库目录 `D:\asus\tmp\git\fund-tracker`（远端 `origin`，主分支 `main`）下进行修改，不再复制独立副本目录。
- **超过 12 小时修改前必先拉取**：本项目有多个开发工具轮流修改，且 GitHub Actions 每日/每周会自动向 `main` 分支提交数据更新。每次修改代码前，若距离上一次修改或拉取间隔超过 12 小时，**必须先执行 `git pull --ff-only origin main`**（如本地已有未推送提交则用 `git pull --rebase origin main`），基于最新代码开展工作。
- **避免并发冲突**：不要在同一时刻让多个工具同时修改本项目文件或并发运行写入脚本；每次阶段性修改完成后保持工作区干净并按需及时提交推送。
- **不误提交私有配置**：各工具自动生成的本地目录（如 `.workbuddy/`、`.workbuddy-ai/` 等）及本地临时预览产物不得提交到仓库。
