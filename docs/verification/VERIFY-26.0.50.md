# v26.0.50 真机验收记录

- **验收日期**：2026-11-29
- **部署设备**：F50（`root@10.10.1.240`，`http://10.10.1.240:8080`）
- **版本校验**：`/api/ver` 返回 `{"v": "26.0.50"}`
  - `sentry-viewer.py` SHA256：`f7ac2cd32b9b41ec0e74a39850ce4d4b638202797a328d8935288ccac740be4d`

## 1. 本地回归测试

- `python -B -m py_compile sentry-viewer.py`：通过
- `tests/test_pushplus_notify.py`：**16/16 PASS**（新增 `test_bark_icon_follows_brand_logo_and_serves_without_auth`，覆盖默认 `.jpg?v=d`、自定义品牌 `logo.png?v=<mtime>`、正文跟随品牌名、`AUTH_ON=True` 下免 Cookie `GET`/`HEAD` 放行，以及未配置 `public_url` 时自动省略 `icon`）
- `tests/test_storage_*.py`：**27/27 PASS**（新增 `test_storage_bar_uses_segmented_container_water_level_style`，验证分段容器 `gap:4px`、全高 `height:100%` 水位填充、零容量段自动隐藏与 `flexGrow` 分配及图例文案）

## 2. F50 实机部署与真机验收

- **部署核对**：原子部署 `sentry-viewer.py` 至 `/opt/tesla-sentry/` 并重启 `tesla-viewer`（不中断 USB 导出），`sha256sum` 一致，`/api/ver` 返回 `{"v": "26.0.50"}`。
- **Bark 自定义图标接口与实机推送实测**：
  - 实机载荷正确携带 `"icon": "http://10.10.1.240:8080/api/brand/logo.png?v=1795909295"` 与高清 `trigger.jpg`，正文自动使用自定义品牌名 `SentryPod`；
  - 免登录访问 `/api/brand/logo.png?v=1795909295`：`GET` 返回 `HTTP 200` / `image/png` / `8521 B`，`HEAD` 返回 `HTTP 200` / `Content-Length: 8521` / 空响应体；
  - 实发 Bark 测试推送成功送达（耗时 **`1.55 s`**，返回 `已推送到 Bark (iOS)`）。
- **实机浏览器页面验收（`http://10.10.1.240:8080/`，独立临时标签页按原生窗口尺寸与系统缩放比验收，未调用视口模拟）**：
  - 「设置 → 存储分配」（**浅色模式与深色模式**均实拍核验）：`#storage-bar` 渲染为干净分隔的圆角容器分段（`gap: 4px`），车机 U 盘（`20.3 / 64.0 GB`）、行车记录（`18.8 / 22.0 GB`）、哨兵/手动（`7.5 / 17.0 GB`）均以浅色底槽+全高同色水位清晰展示，安全预留与 `0.4 GB` 未分配虚线槽无重叠、无底部锯齿、`cache=0` 隐藏无多余缝隙；深色模式对比度清晰，验完已恢复原主题；
  - 「设置 → 推送」：Bark 卡片、敏感字段脱敏遮罩与新版图标提示文案显示正常；
  - 「设置 → 更新」：确认显示 `当前版本 v26.0.50`；全部 155 个页面请求均无 HTTP 失败，**0 应用 JS 错误**；验完已关闭临时验证标签页。
