# 全新 F50 安装

- [x] 环境检查、容量检查与已有安装保护。
- [x] 安装程序、设备配置、镜像和首次登录凭据。
- [x] 按存储 UUID 启动，保留系统原有开机任务与定时任务。
- [ ] 隔离安装回归、既有测试与安装说明。
- [ ] 发布当前已验证播放器及安装支持到 GitHub。

验收范围为兼容的 F50 / OpenWrt 环境；现役设备不执行安装或服务操作。空白 F50 的冷启动与车机枚举须由新设备实测。

## 公共模块登记

| 模块 | 用途 |
| --- | --- |
| `scripts/mkexfat.py` | 创建带 TeslaCam 目录的 exFAT 镜像 |
| `scripts/tesla-gadget.sh` | 在已有 USB Gadget 中导出镜像 |
| `openwrt/init.d/*` | OpenWrt 服务启动入口 |
| `scripts/tsf-storage.sh` | 启动和定时任务共用的 UUID、ext4、读写挂载检查 |
| `scripts/install-f50.py` | 全新设备检查、配置生成和安装事务 |
