# 版本验收记录：未发布

- **日期**：2026-12-01
- **变更主题**：A 类 6 处对外命名与打包产物统一为 `sentrypod` / `SentryPod`
- **交付模式**：日常内部迭代（部署至 F50 真机并完成浏览器验收，仅本地 `git commit`，未占正式版本号、未推送 GitHub、未构建 `dist/*.run`）

## 1. 改动清单

1. **`.run` 一键安装包**：
   - [scripts/build-run-installer.py](../../scripts/build-run-installer.py)：默认输出文件名由 `dist/tesla-sentry-f50-{version}.run` 统一为 `dist/sentrypod-{version}.run`，同步更新脚本头部用法注释。
2. **OpenWrt `.apk` 软件包**：
   - [scripts/build-openwrt-apk.py](../../scripts/build-openwrt-apk.py)：包名统一为 `name:sentrypod`，增加 `replaces:tesla-sentry-f50` 以兼容旧包平滑升级；安装脚本日志前缀 `[tesla-sentry-f50]` 改为 `[sentrypod]`；默认输出文件名改为 `dist/sentrypod-{version}-r{release}.apk`。
3. **离线安装包顶层目录**：
   - [scripts/build-offline-package.py](../../scripts/build-offline-package.py)：tar 归档顶层目录由 `f50-device-source/` 统一为 `sentrypod/`。
4. **GitHub Actions 自动打包**：
   - [.github/workflows/release-packages.yml](../../.github/workflows/release-packages.yml)：Release 附带文件匹配改为 `dist/sentrypod-*.run`，Artifacts 名称改为 `sentrypod-run-installer` 与 `sentrypod-openwrt-apk`。
5. **文档与规则**：
   - [README.md](../../README.md)、[docs/INSTALL-F50.md](../../docs/INSTALL-F50.md)、[AGENTS.md](../../AGENTS.md)（及本机外层 `D:/AI/F50/AGENTS.md`）：安装包、离线包解压目录及卸载示例统一为 `sentrypod`（保留 `README.md` 底部 MIT 上游致谢）。
6. **登录页副标题与安装向导文案**：
   - [sentry-viewer.py](../../sentry-viewer.py)：登录页副标题由 `Tesla Sentry Drive` 改为 `SentryPod · Tesla Dashcam Hub`。
   - [scripts/setup-wizard.py](../../scripts/setup-wizard.py)：HTTP `User-Agent` 改为 `sentrypod-wizard/1.0`，既有安装提示改为 `检测到已有 SentryPod 数据`。
7. **测试与兼容边界**：
   - [tests/test_ffmpeg_system.py](../../tests/test_ffmpeg_system.py)、[tests/test_setup_wizard.py](../../tests/test_setup_wizard.py)：同步更新 `sentrypod/`、`sentrypod-test.run`、`name == 'sentrypod'` 及 `replaces` 含 `tesla-sentry-f50` 断言。
   - **保留不变（B 类内部兼容项）**：设备运行路径 `/opt/tesla-sentry`、`/etc/tesla-sentry.conf`、`/mnt/mmc/tesla-sentry`，init.d 服务名与 `TSF_*` 环境变量及内部脚本文件名均保持不变，确保已安装设备无损升级。

## 2. 本地测试与 F50 真机验收

- **本地单测与语法检查**：
  - `python -B -m unittest tests.test_setup_wizard tests.test_ffmpeg_system tests.test_video_codec tests.test_deploy_layer1`：**43/43 通过**。
  - 全仓复扫确认 A 类旧命名已清零（仅保留上游致谢、APK `replaces` 兼容声明与 B 类内部路径）。
- **F50 真机部署与浏览器验收（`10.10.1.240`）**：
  - 已将新版 [sentry-viewer.py](../../sentry-viewer.py) 部署至 F50 `/opt/tesla-sentry/sentry-viewer.py` 并重启 `tesla-viewer`。
  - 独立桌面标签页访问 `http://10.10.1.240:8080/login`（原生桌面视口，未改缩放与视口，验收完毕已关闭临时标签页）：
    - 页面主标题为 `SentryPod`（`<title>` 为 `登录 · SentryPod`），副标题准确渲染为 `SentryPod · Tesla Dashcam Hub`（无 `Tesla Sentry Drive`）。
    - 品牌图标 `/api/brand/logo`（`200 OK`）及登录表单渲染完整、无溢出，控制台 **0** 报错，网络请求 **0** 失败。
