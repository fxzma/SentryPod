# 26.6.2 工程改动与真机验收记录

本记录归档 `26.6.2`（2026-12-05）对应的工程级改动清单、单元测试与 F50 真机实测验收结果。

---

## 2026-12-05 · F50 5.4.254 集成 TCP BBR + FQ 内核模块与自适应网络调优

### 背景与动机
- MU300-Linux 厂商内核 `5.4.254-gb50db5b6224c` 在保持展锐 VPU 硬编解码与最稳 5G 基带冷启动的同时，默认未编入 `CONFIG_TCP_CONG_BBR` 与 `CONFIG_NET_SCH_FQ`（仅启用 `cubic` + `fq_codel`）。
- 在地库 4G/5G 弱信号、高延迟或偶发 1%–2% 无线丢包场景下，`cubic` 遇到丢包直接折半拥塞窗口，导致远程回看视频流、原画下载与飞书视频上传吞吐剧烈抖动；在满载无丢包链路上 `cubic` 亦易堆积缓冲区导致满载排队延迟升高。
- 在不切换 6.x/7.x 主线内核（从而完整保留 VPU 硬件加速与原厂稳定性）的前提下，针对 `5.4.254-gb50db5b6224c`（Clang 12.0.0 + ThinLTO + ShadowCallStack + CFI Cross-DSO + MODVERSIONS）编译并内置彻底剥离非运行符号/节区的 `tcp_bbr.ko` 与 `sch_fq.ko`，开机与 OTA 自动按内核版本安全加载。

### 关键工程改动
- **编译产物入仓（仅二进制，彻底剥离非运行符号与节区，严禁包含任何源码）**：
  - 全部 5 个 `.ko` 内核模块统一执行 `llvm-objcopy --strip-unneeded --remove-section=.comment --remove-section=.llvm_addrsig --remove-section=.note.gnu.build-id`（其中 `sch_fq.ko` / `tcp_bbr.ko` 编译时附加 `-fmacro-prefix-map` 剥离源码路径）：
    - `vpu-runtime/ko/sch_fq.ko`（`27,992 B`）、`vpu-runtime/ko/tcp_bbr.ko`（`18,400 B`）、`vpu-runtime/ko/vpu.ko`（`80,136 B`）、`vpu-runtime/ko/sprd-ion.ko`（`29,520 B`）、`vpu-runtime/ko/sprd-vpu-pw-domain.ko`（`19,496 B`）。
  - 全部 5 个用户态二进制统一执行 `llvm-objcopy --strip-all --remove-section=.comment --remove-section=.note.gnu.build-id`，无 `.symtab`/`.debug_*`/`.comment`/`.note.gnu.build-id` 残留，并在 F50 实机全部冷重载与 VPU 编解码 / BBR+FQ 回归通过。
- **启动与运行期安全加载**：
  - `scripts/vpu-load.sh`：新增非阻塞 Step 6，在通过 `EXPECTED_KVER` 严格校验后按需加载 `sch_fq.ko` 与 `tcp_bbr.ko`，并设置 `default_qdisc=fq`、`tcp_congestion_control=bbr`（支持 `VPU_ENABLE_BBR=0` 关闭，失败绝不影响 VPU 就绪状态；保持脚本路径解耦无 `TSF_`/`sentrypod` 依赖）。
  - `vpu_codec.py`：新增 `ensure_bbr_modules()`（严格校验 `platform.release() == EXPECTED_KERNEL`，绝不在 6.x/7.x 等非匹配内核上执行 `insmod`）；`ensure_vpu_ready(force=True)` 允许在匹配内核上幂等重跑 `vpu-load.sh`，确保 OTA 升级后无需重启即可生效。
  - `sentry-viewer.py`：
    - `OTA_VPU_FILES` 新增 `sch_fq.ko` 与 `tcp_bbr.ko`；
    - 新增 `NET_BBR_ENABLED`（`TSF_NET_BBR=0` 可显式关闭）；
    - `_apply_network_tuning()` 升级支持 BBR + FQ：在 5.4.254 上按需补载模块，在 6.x/7.x 主线内核上直接复用内置 `bbr`；仅在当前为 `cubic`/`reno` 时切换 `bbr`，仅在接口当前为 `pfifo_fast`/`fq_codel` 时升级至 `fq`（绝不覆盖用户自定义的 `cake`/`htb`/`hfsc` 等 SQM 规则或自定义拥塞算法）；
    - 修复老版本（如 `26.6.1`）在线 OTA 升级至 `26.6.2` 后的新内核模块补拉盲区：抽取 `_vpu_boot_init_once()` 并增加 `(0, 15, 60)` 秒网络就绪重试，只要 `_ota_vpu_files_missing()` 为真（即便旧设备 VPU 已就绪或用户选择了纯软解模式）即仅补拉缺失模块并激活 BBR+FQ（`only_missing=True` 跳过已就位 VPU 文件，软解模式不强制加载 VPU 硬件驱动）。
  - `ota_updater.py`：
    - `ota_sync_vpu_runtime()` 新增 `only_missing` 与 `load_vpu` 参数，补拉完成后顺带触发 `_apply_network_tuning()`；
    - `ota_stage_components()` 放开已签名 `version.json` 中 `files_sha256` 新增 `vpu-runtime/` 条目的动态暂存（校验 ELF 魔数与 SHA-256），确保后续版本新增 `.ko`/二进制可直接随在线 OTA 一次到位。
  - `scripts/build-run-installer.py`：`INCLUDE_FILES` 补入 `vpu-runtime/ko/sch_fq.ko` 与 `vpu-runtime/ko/tcp_bbr.ko`。

### 自动化测试验证
- `tests/test_video_codec.py`：强制校验全部 5 个 `.ko` 与全部 5 个用户态二进制均为有效 ELF，无 `.debug_*`/`.comment`/`.llvm_addrsig`/`.note.gnu.build-id` 及构建路径字符串残留（可执行文件无 `.symtab`），校验 `OTA_VPU_FILES` 完整覆盖 `vpu-runtime/` 全部 15 项产物与 OTA 同步幂等性。
- `tests/test_http_keepalive.py`：新增 `test_apply_network_tuning_enables_bbr_and_fq_and_respects_custom_qos_and_kernel_guard`，覆盖 `bbr+fq` 自动激活、保留自定义 `cake`/自定义 CC、`NET_BBR_ENABLED=False` 退让、幂等二次调用、以及非 `5.4.254` 内核严格禁止 `insmod`。
- 全量回归测试（Python + JS + `--ota-check`）全部通过。

### F50 真机部署与实测（`10.10.1.240`）
- **三跳虚拟网络命名空间隔离压测（`F50(fq) → 4G netem 模拟路由 → 接收端`，测完已清理）**：
  - 地库 4G 弱网（RTT ~80ms，2% 丢包，上限 20 Mbps）：`cubic` **`1.50 Mbps`**（0.18 MB/s） vs `BBR + fq` **`17.96 Mbps`**（2.14 MB/s），**提升约 12.0×**；
  - 跨网高延迟轻微丢包（RTT ~100ms，1% 丢包，上限 30 Mbps）：`cubic` **`2.51 Mbps`**（0.30 MB/s） vs `BBR + fq` **`26.17 Mbps`**（3.12 MB/s），**提升约 10.4×**；
  - 良好 5G 无丢包（RTT ~30ms，0% 丢包，上限 50 Mbps）：`cubic` `47.15 Mbps` vs `BBR + fq` `47.13 Mbps`（持平，零开销）；
  - `fq` 队列实测收发 126.7 MB / 83,824 包、0 丢包、`throttled 22,771` 次，内核日志全程零 CFI 告警或报错。
- **真实 5G + WireGuard（`sipa_eth0 → wg0`）4 路并发原片 `sendfile` 四组同链路 A/B 对照（每组 3.5s）**：
  - `bbr + fq`（`lowat=128KB`）：有效吞吐 **`48.08 Mbps` (6.01 MB/s)**，满载 RTT **`46.0 ms`**（基线 `18.5 ms`），乱序 **`1`**，重传 **`0`**（`0.00%`），F50 CPU **`10.7%`**，单流内核积压 `81~133 KB`；
  - `bbr + fq_codel`（`lowat=128KB`）：有效吞吐 `47.97 Mbps` (6.00 MB/s)，满载 RTT `60.5 ms`，乱序 `28`，重传 `0`，F50 CPU `11.6%`；
  - `cubic + fq_codel`（`lowat=128KB`，原版基线）：有效吞吐 `47.72 Mbps` (5.97 MB/s)，满载 RTT **`80.6 ms`**，乱序 **`62`**，重传 **`4`**（DSACK `3`），F50 CPU **`12.8%`**；
  - `bbr + fq_codel`（关闭 `lowat`）：有效吞吐 `47.58 Mbps`，满载 RTT `65.5 ms`，单流内核积压膨胀至 `824~1179 KB`（4 路 ~4 MB 废缓冲）。
  - 结论：当前 5G+WG 链路物理上限为 ~50 Mbps，四组均跑满；`bbr + fq` 在吞吐、满载排队延迟（`46ms` vs `80.6ms`）、零重传/低乱序与更低 CPU 占用上全面优于旧版 `cubic + fq_codel`。
- **真机冷重启验收**：
  - 全量部署 10 个剥离后二进制产物与配套脚本后执行整机冷重启（37.3s 恢复上线）；
  - 开机自动完成 5 个内核模块（`sprd-ion`、`sprd-vpu-pw-domain`、`vpu`、`sch_fq`、`tcp_bbr`）加载，`default_qdisc=fq`、`tcp_congestion_control=bbr`，`sipa_eth0` 与 `wlan0` 自动切换至 `fq` 队列，`lo`/`br-lan`/`wg0`/`sipa_dummy0` 保持原状，VPU `hw_available=True`，内核日志无报错。
