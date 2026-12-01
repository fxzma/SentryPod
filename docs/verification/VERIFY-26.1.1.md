# 版本验收记录：v26.1.1

- **日期**：2026-12-01
- **变更主题**：设置页细节调整与静态资源精简
- **交付模式**：正式发版（`PATCH` 定版 `26.1.1`，推送 `fxzma/SentryPod` 并构建 `.run` 安装包）

## 1. 改动清单

- [sentry-viewer.py](../../sentry-viewer.py)：精简设置页底部多余区块、关联样式与静态内嵌资源（主程序体积减少约 203 KB），同步递增版本号至 `26.1.1`。
- [version.json](../../version.json)、[CHANGELOG.md](../../CHANGELOG.md)、[README.md](../../README.md)、[AGENTS.md](../../AGENTS.md)：同步封版至 `26.1.1`。

## 2. 本地测试与 F50 真机验收

- 本地校验：`py_compile`、嵌入式 JS 语法校验（4 块）、`node tests/test_header_stability.cjs`、`node tests/test_storage_ui.cjs`、`tests.test_video_codec`、`tests.test_storage_api`（25/25）全部通过。
- F50 真机独立桌面标签页浏览器验收（`http://10.10.1.240:8080/`，原生桌面视口，验收完毕已关闭临时标签页）：设置页各子页签排版完整、无横向溢出、0 应用 JS 报错。
