# 工程改动与真机验收（未发布）

## 1. 静态 ARM64 FFmpeg 7.0.2 独立资产与多镜像 / Web UI 升级闭环

### 背景与目标
- 部分 MU300 / F50 旧版固件仅内置 OpenWrt 旧版 FFmpeg 4.x（不支持 `-hls_segment_options`），在 `v26.6.3` 兜底后会安全降级为「温度最低」纯硬解并锁定「均衡 / 性能最强」档位。
- 此前 `scripts/ffmpeg-system.py` 仅指向海外 `johnvansickle.com`，国内网络易超时失败，且 `scripts/ffmpeg-system.py` 未纳入 `OTA_SIDECARS`，老设备无网页端一键升级与离线包更新入口。

### 独立静态包资产（不触碰 `v*` 正式发版流水线）
- 从已验证 F50 真机打包 John Van Sickle 上游静态构建 `ffmpeg 7.0.2-static` + `ffprobe 7.0.2-static`（标准 LZMA2 64 MiB 字典跨文件去重，压缩后 `18,955,904 B` / `18.08 MiB`）。
- 本地归档：`D:/AI/F50/dist/ffmpeg-arm64-7.0.2-static.tar.xz` 及 `.sha256`。
- 固定 SHA-256：`8ffc73af841d181b69a9fdefb0589eb3fcb7620e392cff1c8437cba580e5cdf7`。
- 独立 GitHub Release：`https://github.com/fxzma/SentryPod/releases/tag/ffmpeg-arm64-7.0.2`（`make_latest=false`，`releases/latest` 仍指向 `v26.6.3`）。

### 代码改动
1. **`scripts/ffmpeg-system.py`**：
   - 固化独立 Release 资产名、Tag 与 SHA-256 校验值；新增多路国内 GitHub Release 加速镜像顺次故障转移（`ghfast.top` → `gh-proxy.org` → `gh-proxy.com` → `ghproxy.net` → `github.com` 直连 → `johnvansickle.com` 兜底），支持 `TSF_FFMPEG_MIRROR` / `TSF_FFMPEG_URL` / `TSF_FFMPEG_SHA256` 环境变量覆盖及 `file://` 本地路径。
   - 新增 `--upgrade-static`（强制多源下载校验安装）与 `--archive <path>`（本地 `.tar.xz/.txz/.tar.gz/.tgz` 离线包校验并原子安装）；拒绝镜像返回的 `text/html` 错误页；临时解压目录优先避开小容量 `/tmp` tmpfs；全流程输出结构化 `[ffmpeg:<stage>] <detail>` 进度行；安装前强制校验 ELF AArch64、`libx264` / `h264` / 必需滤镜、编码-探测-解码自检与 `has_hls_segment_options()`，失败时自动回滚原有 `/usr/bin/ffmpeg` 与 `/usr/bin/ffprobe`。
2. **`sentry-viewer.py`**：
   - 将 `("scripts/ffmpeg-system.py", "ffmpeg-system.py", b"def ensure", 2000)` 加入 `OTA_SIDECARS`，将 `"ffmpeg-system.py"` 加入 `OTA_SIDECAR_ALLOW_CREATE`，使已有设备经 Web OTA 自动获得新版升级脚本。
   - 新增后台升级状态机与鉴权接口：`GET /api/video-codec/ffmpeg-upgrade`、`POST /api/video-codec/ffmpeg-upgrade`、`POST /api/video-codec/ffmpeg-upload`（上限 `64 MiB`、白名单后缀校验、并发 `409` 防重入、600s 超时看门狗、临时文件 `finally` 清理）；并在 `video_codec_status()` 附带 `ffmpeg_upgrade` 快照。升级成功后调用 `vpu_codec.invalidate_ffmpeg_probe_cache()` 与 `_clear_hw_preview_failed()`，无需重启服务即时解锁混合加速。
3. **`web/index.html`、`web/js/70-notify-codec-adb.js`、`static/{index.html,app.js}`**：
   - 在「设置 → 视频」现有 `.updbtns` 行内新增默认 `hidden` 的 `#vc-ff-upg`（升级系统 FFmpeg）与 `#vc-ff-upload-btn`（上传 FFmpeg 离线包）及隐藏文件选择器 `#vc-ff-file`。
   - 仅当 `hybrid_supported === false || ffmpeg_present === false` 时显示两按钮，进度与结果全部渲染在定高 `#vc-msg`（`height: 22px`）内，保持 Zero Layout Shift；升级成功后自动刷新状态、隐藏升级按钮并解锁「均衡 / 性能最强」档位。

### 测试与真机验收
- **静态构建与语法检查**：`python -B -m py_compile sentry-viewer.py scripts/ffmpeg-system.py` 通过；`python -B scripts/build-web.py --check --check-js` 全部通过。
- **前端 JS 单测**：`14/14` 个 `tests/*.cjs` 全部通过（含 `test_overview_recovery.cjs` 第 21 组条件显隐、按钮禁用态及升级运行态恢复校验）。
- **后端 Python 单测**：`test_ffmpeg_system`（16/16）、`test_video_codec`（含新增在线升级/离线上传/并发 409/缓存失效/临时文件清理/`OTA_SIDECARS` 覆盖测试）、`test_deploy_layer1`、`test_ota_history`、`test_setup_wizard.PackagingBuildersTest`、`test_diag_logger`、`test_architecture_hardening` 共 `77/77` 项全部通过。
- **F50 真机（`10.10.1.240`）部署与验收（零视频拉流）**：
  - 原子部署 `sentry-viewer.py`、`ffmpeg-system.py`、`static/{index.html,app.css,app.js}`，5/5 文件 SHA-256 一致，`--ota-check` 返回 `ok 26.6.3`，`tesla-viewer` 重启正常。
  - `/api/ver` 返回 `{"v": "26.6.3"}`；未登录访问 `GET/POST /api/video-codec/ffmpeg-upgrade` 与 `POST /api/video-codec/ffmpeg-upload` 均返回 `401`；`ffmpeg-system.py --ensure --no-download` 返回 `来源：system`；`video_codec_status()` 正常返回 `hybrid_supported: true`、`ffmpeg_version: "7.0.2-static"`、`ffmpeg_upgrade.state: "idle"`。
  - F50 端轻量 `HEAD` 探测多源镜像：`ghfast.top`、`gh-proxy.org`、`gh-proxy.com` 均返回 `200 OK`、`Content-Length: 18955904`、`application/octet-stream`（直连 `github.com` 超时，验证国内镜像优先策略生效）。
  - F50 真机 ARM64 独立临时目录实测 `install_from_local_archive` 解压校验 `ffmpeg-arm64-7.0.2-static.tar.xz`（64 MiB LZMA2 字典）：总耗时 **5.14s**，完成 SHA-256、AArch64 ELF、`libx264` 编解码与 `-h muxer=hls` 全部校验，产出 `ffmpeg` 与 `ffprobe` 与 `/usr/bin` 现役版本逐字节一致，测试临时文件已清理。
