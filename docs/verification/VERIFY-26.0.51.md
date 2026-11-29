# v26.0.51 验收记录

- **日期**：2026-11-29
- **版本**：`26.0.51`
- **范围**：全项目品牌与 GitHub 仓库统一为 **SentryPod**（内置默认品牌名与高填充 `512×512` RGBA 透明圆角双胶囊图标、安装向导、OpenWrt LuCI 菜单、安装器脚本、文档与仓库远程地址切换）

---

## 1. 变更摘要

1. **Web 查看器与推送默认品牌（`sentry-viewer.py`）**：
   - `APP_VERSION` 升级至 `26.0.51`，`BRAND_NAME_DEFAULT` 与 HTML/JS 默认名由 `哨兵一剪梅` 统一为 `SentryPod`。
   - 内置 `BRAND_LOGO_B64` 替换为优化后高填充比例（宽 `89%` / 高 `73%`，小尺寸 `16px`–`48px` 清晰可辨，四角 `alpha=0`，内切圆 `min_alpha=255`）的 `512×512` 32-bit RGBA PNG（`24,147` 字节，`SHA256: ca94efc1bb4e05cc...`），同步归档至 `assets/sentrypod-logo.svg` 与 `assets/sentrypod-logo.png`。
   - `brand_logo_bytes()` 与 `_notify_icon_url()` 未自定义图标时的回落 MIME/扩展名统一更新为 `image/png` / `.png`；Bark 与 PushPlus 通知文案未自定义品牌名时默认展示 `SentryPod`；登录页品牌图圆角调整为 `8px` 匹配圆角矩形图标。
2. **安装向导、OpenWrt LuCI 与构建脚本**：
   - `scripts/setup-wizard.py` 更新 Web/终端向导文案为 `SentryPod`，内联 favicon 与顶栏品牌标志替换为高填充双胶囊 SVG。
   - `openwrt/luci/` 菜单与视图更新为 `服务 → SentryPod`；`scripts/build-openwrt-apk.py` 包元数据 URL 更新为 `https://github.com/fxzma/SentryPod`；`scripts/build-run-installer.py`、`scripts/install-f50.py`、`scripts/tsf-check.sh` 展示标题同步更新。
   - 保持设备运行时路径、服务名及包名（`/opt/tesla-sentry`、`/etc/tesla-sentry.conf`、`tesla-viewer`、`tesla-sentry-f50`）不变，确保无损原地升级。
3. **文档与 GitHub 仓库**：
   - GitHub 仓库由 `fxzma/f50-device-source` 重命名为 `fxzma/SentryPod`，同步更新仓库 About 简介与本地 `origin` 远程地址。
   - `README.md`、`docs/INSTALL-F50.md`、`CHANGELOG.md`、`LICENSE`、`AGENTS.md` 全面更新为 `SentryPod` 与新仓库地址。

---

## 2. 本地自动化验证

- **语法编译与旧品牌残留扫描**：
  - `python -B -m py_compile sentry-viewer.py scripts/setup-wizard.py scripts/build-openwrt-apk.py scripts/build-run-installer.py scripts/install-f50.py` → PASS
  - 全仓库（排除 `CHANGELOG.md` 与历史验收文档）扫描 `哨兵一剪梅` / `Tesla Sentry F50` → `0` 处残留
- **CI 对应单元测试（全量通过）**：
  - Node.js 前端回归（13 个 `tests/*.cjs`）→ **13/13 PASS**
  - Python CI 测试集（15 个测试模块共 180 条用例，含更新后的 `test_pushplus_notify.py` 16/16 与 `test_setup_wizard.py` 9/9）→ **180/180 PASS**

---

## 3. F50 真机部署与浏览器验收

- **部署校验（`root@10.10.1.240`）**：
  - 原子同步 `/opt/tesla-sentry/brand/logo.png`（`24,147` 字节，`SHA256: ca94efc1bb4e05cc...`）与 `/opt/tesla-sentry/sentry-viewer.py` 并通过 `py_compile`、重启 `tesla-viewer`。
  - 设备端实测：`GET /api/ver` → `{"v": "26.0.51"}`；`GET /api/brand/logo.png` → `200 image/png`，`24,147` 字节，与内置 `BRAND_LOGO_B64` 解码 SHA-256 一致。
- **真实桌面浏览器验收（`http://10.10.1.240:8080/`，原生桌面窗口尺寸，新开临时标签页验完关闭）**：
  - 强刷后页面标题与顶栏 `#bname` 均为 `SentryPod`，`#blogo` 加载 `GET /api/brand/logo?v=1795956875`（`200 image/png`，`512×512`），高填充双胶囊图标在小尺寸标题栏下清晰锐利。
  - `GET /api/settings` 返回 `brand_default: "SentryPod"`。
  - 「设置 → 品牌」提示显示 `名称留空即用默认「SentryPod」`，输入框占位符与预览名称均为 `SentryPod`，图标预览正常。
  - 「设置 → 更新」当前版本显示 `v26.0.51`。
  - 浏览器控制台应用 JS 报错：`0`。
- **GitHub 仓库验收**：
  - `https://github.com/fxzma/SentryPod` 页面与 About 简介持久化校验通过；`git ls-remote origin` 连通正常。
