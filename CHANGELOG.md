# 更新日志（CHANGELOG）

## 1.2.10 (2027-01-02)

### 净室原创三项升级：示波器级离线波形交互、子电路 `.cir` 生态导出、EVA 三曲线包络与 `.eext` 静默预检
- **零 CDN 示波器级 Canvas2D 波形交互（`analysis/reporting/{scripts,charts,renderer,sections_extended}.py`、`analysis/schemas.py`）**：
  - 新增鼠标位置锚定滚轮 X 轴缩放（线性/对数坐标自适应）、左键拖拽平移、一键重置视图；
  - 新增双固定游标 `A / B` 点击锁点与差值读数条（自动输出 `A`、`B`、`ΔX`、时域 `1/|Δt|` 频率与各可见曲线 `Y_A / Y_B / ΔY`）；
  - 新增一键前端 `Blob` 导出 `.csv`（含优化前/后及 EVA 包络全部可见曲线）。
- **独立子电路 `.cir` 导出与 SPICE `.ac` 单位防呆（`spice/runner.py`、`cli/core_cmds.py`、`analysis/audit/{runner,html_report,schemas}.py`）**：
  - 新增 `normalize_ac_frequency_token` / `normalize_netlist_ac_units`，自动防范 `.ac` 中 `1M` / `10M` / `1MHz` 被 SPICE 误判为毫赫兹的经典陷阱，同时保留合法超低频起始值（如 `10m`）；
  - 新增 `export_subcircuit_cir` 与 CLI `qpd export-cir <project> [--seed ...] [--hops 2] [--analysis ac|tran|op|dc] [--out/--stdout]`，并在 `qpd audit` 模块卡片与诊断报告中内嵌一键复制/下载 `.cir` 卡片，可直接对接嘉立创官方「NGspice 仿真」插件实现上下游生态协同。
- **真实 `ngspice` EVA 三曲线包络叠加与 `.eext` 静默启动预检（`analysis/root_cause.py`、`pipelines.py`、`mcp_server.py`、`cli/workflow_cmds.py`、`extensions/jlceda-qingpingdiao/`）**：
  - 新增 `capture_eva_waveforms` 并端到端串接至 `qpd tune --report`、MCP `generate_diagnostic_report` 与插件本地调优报告，将真实 `ngspice` 实测的 `Nominal`、`EVA_Worst_Low`、`EVA_Worst_High` 三曲线及半透明包络带叠加展示在同一画布；
  - `.eext` 启用 `onStartupFinished: true` 与 `silentStartupPreflight()`：桥接在线时静默启动 Cross-Probe 轮询，桥接离线时零弹窗打扰。
- **工程质量与发布（917 项测试 · MIT 协议零抄袭）**：新增 `test_waveform_viewer_upgrades.py`、`test_eva_envelope_and_eext.py`、`test_cir_export_and_units.py` 共 45 项实测回归测试，全量 `ruff`、9 文件 CI `mypy` 与 `pytest` 全绿，同步发布 GitHub Release、PyPI `1.2.10` 与 `jlceda-qingpingdiao-1.2.10.eext`。

## 1.2.9 (2027-01-02)

### 插件内 AI/MCU 零终端闭环、报告↔画布交叉探针、官方 DRC 认证章与 19 工具 Agent 编排升级
- **嘉立创EDA `.eext` 插件内一键闭环（`analysis/ext_workflows.py`、`eda/ext_server.py`、`extensions/jlceda-qingpingdiao/`）**：
  - 新增 `/api/mcu-control` 与菜单 **「MCU数字控制整定(C99)」**：直接对当前打开工程执行 Buck PID + Bode 或 FOC 电流环自动整定，打开离线中文报告并一键复制 C99 `pid_cfg.h` / `foc_pi_cfg.h`；
  - 新增 `/api/ai-tune` 与菜单 **「AI目标自动调优」**：沙箱副本内执行 19 工具 AI Agent 自主调优（无 API Key 时自动回退本地确定性 `ngspice` E24 物理目标求解器，绝不伪造结果），寻优验证通过后直接写入 `latest_eco.json` 并一键衔接画布无损写回；
  - 新增 `/api/cross-probe` 与 `/api/cross-probe/pop` 队列及本地脚本注入：在 `qpd serve-ext` 打开的离线 HTML 报告中点击器件位号或 SVG 拓扑元素，嘉立创EDA 画布通过 `eda.sch_SelectControl` / `eda.pcb_SelectControl` 实时高亮选中对应器件与网络。
- **改版对比官方 DRC 复验盖章（`analysis/project_diff.py`、`cli/analysis_cmds.py`）**：
  - `applyVerifiedEco` 在画布写回并等待文档一致后实时调用 `eda.sch_Drc.check(true, false, true)`（精准区分 `fatalError`/`error` 与 `warn`），将原生画布 DRC 复验状态渲染为改版对比报告顶部徽章；
  - 新增 `qpd diff --official-drc` 命令行选项，在具备 `lceda-pro` CLI 环境时调用官方 DRC 校验，无客户端或离线环境诚实标注 `SKIPPED`（绝不伪造 `PASS`）。
- **19 工具全栈 AI Agent 编排升级（`agent/orchestrator.py`）**：更新 `DEFAULT_SYSTEM_PROMPT`、工具输出摘要与闭环通过判定，全面覆盖 `.epro2` 全板体检、多域热/PDN/EMI、环路稳定性与 4 层 MCU 闭环；DeepSeek 官方直连实测 172 器件 `OpenUPS` `.epro2` 自主隔离 `L2/C21` 并在 10 轮内完成数字 PID 整定（`PM=70.8°, GM=12.0 dB, 误差 0.002% PASS`）与 C99 头文件导出。
- **工程质量与发布（872 项测试 · 88% 覆盖率）**：新增 `tests/test_p0_p1_upgrade.py` 回归覆盖全部 P0/P1 新增能力，全量 `pytest` 达 **872 passed**（干净克隆覆盖率 **88%**），`ruff` 与核心模块 `mypy` 零告警，同步发布 GitHub Release、PyPI `1.2.9` 与 `jlceda-qingpingdiao-1.2.9.eext`。

## 1.2.8 (2026-12-29)

### 全仓代码审查加固、90% 语句覆盖率里程碑（868 项测试）与 4 块全新开源板卡盲测验证
- **4 项高风险边界缺陷修复**：
  - 修复 `eda/epro2_writer.py`（`_write_epro2_temp`）先建临时文件再打开归档导致的损坏 ZIP Windows 句柄泄漏与 `WinError 32` 清理崩溃；
  - 修复 `analysis/audit/mcu_minimal.py`（`_sim_rc_rise_time_ns`）与 `analysis/mcu_control.py` 3 处 `ngspice` 子进程超时未捕获问题，超时优雅降级或统一转为清晰 `RuntimeError`；
  - 补齐 `analysis/mcu_control.py` 信任边界参数校验（`l_uh`/`c_uf`/`r_load_ohm`/`t_stop_ms` 正数、`r_esr_ohm`/`r_dcr_ohm` 非负及 `0 <= v_ref_v < v_adc_max_v`）；
  - 修复 `analysis/optimizer.py`（`_snap_within_bounds`）在零下界时触发 `math.log10(0)` 域错误的崩溃隐患。
- **全仓测试与覆盖率跃升至 868 项 / 90%（所有非入口模块 ≥ 80%）**：新增 `tests/test_audit_review_regressions.py` 与 `tests/test_coverage_boost_review.py` 共 14 项高价值测试，覆盖 `ext_server` `Transfer-Encoding: chunked` 流式上传/路径穿越拦截/`/api/diff`、`SimulationCache` 损坏自愈与 LRU、`optimizer` ≥4 参贪心坐标离散寻优、`tool_registry` 3 级截断保护及 `provisioner` 跨平台错误路径（`optimizer.py` `75% → 91%`、`tool_registry.py` `79% → 95%`）。
- **4 块全新开源 `.epro2` 板卡盲测零崩溃通过**：实测 `ESP32-P4C5` 核心板（`2.2µH/44µF` 超低 ESR Buck 自动整定 `PM=62.76°, GM=10.34 dB PASS`，并抓出 `3V3_IN` 缺去耦）、`Loop0` 穿戴心电手环及 `sensorimotor-stickies` 双板（`nRF52832` 抓出 `10 kΩ` I2C 上拉 400 kHz 上升沿 `423.6 ns > 300 ns` 真实隐患），同步发布 GitHub Release、PyPI `1.2.8` 与 `jlceda-qingpingdiao-1.2.8.eext`。

## 1.2.7 (2026-12-29)

### 4 层 MCU 硬件/数字控制仿真与软硬协同闭环、19 项 MCP 工具与展厅 MCU 专题上线
- **26+ 国内外 MCU 识别与引脚级 IBIS-lite 电气仿真（`spice/mcu_pins.py`、`analysis/embedded.py`、`qpd mcu-pin`）**：扩展覆盖 `CW32`/`CH32`/`PY32`/`STC8`/`STC32`/`MM32`/`APM32`/`HC32`/`AIR001`/`AIR32`/`NRF52`/`ATMEGA` 等 26+ 主流及国产 MCU；新增 `qpd mcu-pin`（`adc`/`gpio`/`backpower`）与 `simulate_mcu_pin_interface` MCP 工具，基于真实 `ngspice-47` 量化 SAR ADC 高阻采样建立误差、ESD 钳位过压电流、GPIO 有限内阻驱动与掉电反灌（Back-Powering），并自动联动 `qpd audit`（精准限定 ADC/电流采样引脚，覆盖 FOC `IA/IB/IC/IBUS` 网络且不误报 5V 耐压数字引脚）。
- **MCU 最小系统自动体检（`analysis/audit/mcu_minimal.py`）**：接入 `qpd audit`，自动核查 `BOOT0` 下拉、`NRST` 复位网络、`I2C` 400 kHz `ngspice` 实测上升时间、`VDDA/VDD` 去耦及 `HSE` 晶振负载电容，集成贴片料号解码与带点电源轨/外设复位防误报过滤（`XM_POWER_KIT` 与 `STM32G4 FOC` 实板误报清零）。
- **数字控制闭环、Bode 自动整定、FOC 电流环与 C99 固件直出（`analysis/mcu_control.py`、`analysis/power_stage_extract.py`、`qpd mcu-control`）**：支持从 `.epro2`/`.eprj3` 自动提取 Buck LC 与 FOC 采样功率级，完整建模 `1.5×Ts` 数字计算+ZOH 延迟（瞬态 `T_DELAY` + `.ac` 二阶 Padé）、全分辨率 PWM 量化与条件抗饱和，内置瞬态+Bode 联合自动整定（`OpenUPS` 低 ESR 板 `PM: -204.7° → +70.8°, GM=11.99 dB PASS`、`case6` `PM=88.4° PASS`）、双向 FOC `--vref` 偏置支持，并一键导出可编译 C99 头文件（`pid_cfg.h` / `foc_pi_cfg.h`）；MCP 扩展至 **19 项工具**。
- **GitHub Pages 在线展厅新增第 7 份专题报告与全量测试跃升至 854 项**：新增 `OpenUPS` MCU 数字 PID 自动整定 + Bode + C99 导出实测交互报告，全量 `pytest` 增至 **854 项全绿**，同步发布 GitHub Release、PyPI `1.2.7` 与 `jlceda-qingpingdiao-1.2.7.eext`。

## 1.2.6 (2026-12-26)

### PDN 物理模型修正、11 款高频国产芯片内置模型库与 GitHub Pages 在线交互展厅上线
- **多轨 PDN 寄生电感物理模型修复（`analysis/multidomain/pdn.py`）**：修正此前将整网 PCB 走线寄生电感串联在局部去耦电容组之外导致大电源轨高频失真的问题，改为将 PCB 上游馈电阻抗归入 VRM 馈电支路、局部去耦电容按封装 ESL + 局部安装环路电感并联在负载端；新增 `tests/test_pdn_physics.py` 5 项物理回归测试，实测 385 器件 `XM_POWER_KIT` 多轨 PDN 恢复物理真实结果（`0 FAIL / 2 WARN / 4 PASS`，最坏 `LDO_5V 424.7 mΩ @ 144.81 kHz`，`VOUT` 恢复 `20.0 mΩ @ 9.88 MHz PASS`）。
- **新增 11 款高频国产芯片 Tier-1 平均化行为宏模型（`spice/builtin_models.py`）**：补齐立创开源高频国产 LDO（`RT9013-33`、`SGM2019-3.3`、`XC6206P33`、`HT7333`，扩充 `ME6211C33` 封装别名）、DC-DC（`SY8089`、`SY8113`、`MT3608`、`XL4015`）及轨到轨/零漂移运放（`GS8552`、`TP1542`、`SGM8552`，扩充 `SGM321`/`GS8551`/`TP1541`），明确标注行为级适用边界，同步接入全板发现/多域热/拓扑识别并新增 `tests/test_domestic_ic_models.py` 真实 `ngspice-47` `.op`/`.tran` 回归测试。
- **GitHub Pages 在线交互体验展厅上线（`docs/gallery/` + `.github/workflows/pages.yml`）**：无需安装即可在浏览器访问 [https://2160763843a-cpu.github.io/qingpingdiao-eda/](https://2160763843a-cpu.github.io/qingpingdiao-eda/)，包含 10 秒项目导览首页（电路粒子星群动效 + 4 步闭环 + 3 站体验路线）与 6 份脱敏离线交互报告（含中文对照的 DeepSeek 7 轮 / 8 步 `STM32G4 FOC` 闭环调优实录回放）。
- **工程质量与文档收口（784 项测试 · 89% 覆盖率）**：新增 `.gitattributes` 并规范跨平台行尾，同步更新全仓文档版本号、复现命令与测试覆盖率，发布 GitHub Release、PyPI `1.2.6` 与 `jlceda-qingpingdiao-1.2.6.eext`。

## 1.2.5 (2026-12-21)

### 最终参赛收口版：中文 Windows 内核解压容错、`qpd demo` 双报告联动、新版架构图与演示视频上线
- **中文 Windows `tar.EXE` 自动配置 `ngspice-47` 容错（`provisioner.py`）**：当中文 Windows 环境下内置 `bsdtar` 跳过个别非 ASCII 文档文件名返回 `exit=1` 时，自动校验核心二进制 `ngspice_con.exe` 已完整解压且可正常执行即判定配置成功，彻底消除首次 `uvx --from qingpingdiao qpd demo` 误报失败；同步修正 `qpd demo` 缺内核提示文案并补齐回归测试（全量测试 **695 项 / 88% 覆盖率**）。
- **`qpd demo` 浏览器自动双开报告（`demo_cmd.py`）**：演示闭环完成后自动在浏览器同时打开「`01_audit_report.html`（全板主动体检 + `.epro2` 拓扑整改指引卡）」与「`02_eco_diff_report.html`（改版前后全维度对比报告）」两份离线报告。
- **README 与 PyPI 展示全面升级 + 最新实操视频上线**：新增横向紧凑 `docs/assets/architecture.svg` 替换竖长 Mermaid（GitHub 与 PyPI 双端完美渲染），将 **10 块真实开源 `.epro2` 大板实测（最高 385 器件 / 1218 铜线）** 提升至测试案例区 C 位，更新最新 3 分 48 秒 B 站与抖音完整参赛演示视频链接，同步发布 GitHub Release、PyPI `1.2.5` 与 `jlceda-qingpingdiao-1.2.5.eext`。

## 1.2.4 (2026-12-21)

### 实机 QA 全面加固、7 块热门开源 PCB 压测与全仓 88% 覆盖率收口
- **单电源运放 AC 默认供电与中点偏置修复（`qpd sim` / `qpd tune`）**：新增 `_build_default_ac_stimuli()` 与 `--dc-bias` 可选参数；面对 `LM358` 等单电源有源电路时自动补齐 `VCC/VDD` 供电轨并为 `VIN` 注入 `1.5 V` 中点 DC 偏置，消除小信号线性化时输出顶死 `0 V` 轨导致的 `-46 dB` 假衰减与 `178.5 Hz` 误判（`case2_opamp_filter` 恢复真实 `595 Hz → 1000 Hz PASS`）。
- **7 块热门开源 `.epro2` PCB 全链路实测与 PDN 地网变体过滤**：实测 `MindPaw` 四足机器狗、`NERVA_Ring v2`（纯原理图 + PCB）、`OpenUPS`（172 器件 / 1218 铜线）、`TinyBot32`、`PIANO_H7` 与 `HA_PWM_Fan_x4` 共 7 块真实开源 `.epro2` 工程（7/7 零崩溃、引脚匹配全 100.0%、23/24 子模块真实仿真成功，归档于 `benchmarks/results/v1.2.3_popular_pcbs/SUMMARY.md`）；新增 `scripts/fetch_popular_pcbs.py` 一键拉取脚本，并修复 `GND_Pattern` / `GND_SHIELD` 等敷铜地网误入 PDN 电源轨扫描的问题。
- **CLI / MCP 协议与跨 Shell 安全细节加固**：
  - `qpd audit` 生成的建议修复命令对含 `$`（如 `$1N11589`）或空格的节点名自动加**单引号**（`--node '$1N11589'`），彻底防止 PowerShell / bash 变量展开失效；并在风险表下方完整输出可直接复制的修复命令；
  - `qpd-mcp` 握手 `serverInfo.version` 正确返回当前包版本；移除 `qpd post-layout` 终端与报告中残留的 `v0.3` 旧标识；优化 80 列 Windows 终端下 `qpd bench` 表格列宽；
  - 对齐 `README.md` 纯文本参赛话题、`case1` 确定性调优实测口径（`R1: 1.5k → 620 / VOUT ≈ 2.035 V`）与全仓文档版本。
- **全仓测试与覆盖率跃升（694 项 · 88% 覆盖率）**：补齐 `eda/detector.py`（`53% → 94%`）、`cli/workflow_cmds.py`（`50% → 91%`）与 `cli/multidomain_cmds.py`（`58% → 93%`）跨平台单测与 CLI 集成测试，全量测试增至 **694 项**、总语句覆盖率提升至 **88%**；同步发布 GitHub Release、PyPI `1.2.4` 与 `jlceda-qingpingdiao-1.2.4.eext`。

## 1.2.3 (2026-12-20)

### 10 家官方渠道实测归档、多厂商协议自愈加固与矩阵图刷新
- **新增 6 家官方 API Key 直连实测归档（合计 10 家官方渠道）**：补齐月之暗面 Kimi（`kimi-k3.1-pro` · **4/4**）、MiniMax（`MiniMax-M4` · **4/4**）、阶跃星辰（`step-5` · **4/4**）、阿里云通义千问（`qwen3.5-plus` · **3/4**）、小米 MiMo（`mimo-v2.6-pro` · **3/4**）、智谱 GLM（`glm-4.5-flash` 免费档 · **2/4**）官方直连脱敏轨迹（归档于 `benchmarks/results/v1.2.2_official/`），连同 DeepSeek、字节豆包、Google AI Studio（Gemini）与腾讯 WorkBuddy（混元），共覆盖 **10 家唯一官方渠道厂商**（Case 1–4 合计 35/40 = 87.5%，6 家满分）。
- **OpenAI 兼容编排器稳定性加固（`orchestrator.py`）**：新增历史 `assistant.tool_calls[].function.arguments` JSON 规范化（彻底消除阿里云百炼严格校验 `HTTP 400`）与 `HTTP 429` 限流退避重试（支持 `Retry-After`，免费档 3 RPM 场景稳定跑满闭环），全量测试增至 **672 项**。
- **刷新 `docs/assets/multi_vendor_matrix.svg` 与三端同步**：更新 README 多厂商实测总览 SVG 至 `v1.2.3`，同步推送 GitHub、GitHub Release 与 PyPI。

## 1.2.2 (2026-12-20)

### 评委 1 行极速复现包（`qpd demo`）、`.epro2` 拓扑整改指引卡与评审透明度加固
- **新增 `qpd demo` 零克隆 3 分钟端到端体验命令**：随 PyPI wheel 内置典型故障 `.epro2` 样本（`sallen_key_demo.epro2`，含频响超标与 `VCC` 缺去耦电容），支持 `uvx --from qingpingdiao qpd demo` 一行命令自动完成「内核检测/配置 → 全板主动体检 + `.epro2` 拓扑整改指引卡 + 交互式 SVG 报告 → 两阶段 E24 耦合调优 → `.epro2` 原子 ECO 写回 → 改版对比报告」完整闭环。
- **新增「`.epro2` 拓扑整改指引卡」半闭环协同（`TopologyGuidanceItem`）**：当对 `.epro2`/`.epru` 工程检出需新增器件或人工改线的拓扑缺陷（`MISSING_DECOUPLING` / `SWITCH_RINGING` / 致命故障拒改）时，在体检报告 JSON/MCP/HTML 中自动生成结构化整改指引卡（含推荐位号、参数、立创 SMT 基础库料号如 `C1525`/`C14663`、连接网络与原理图画布 `Ctrl+F` 定位步骤）。
- **评审透明度与文档结构加固**：主 `README.md` 前置 `qpd demo` 一行体验、3 核心案例速览、能力边界对照表与立创生态闭环 Roadmap；`docs/benchmarks.md` 将多厂商实测明确拆分为「官方直连实测」与「OpenAI 兼容统一网关扩展测试」两栏，并补充纯原理图 91%–100% 引脚匹配率中剩余未匹配引脚的分类与影响评估。

## 1.2.1 (2026-12-19)

### 零门槛首次启动体验、PyPI 持久化内核与文档全面升级
- **`qpd serve-ext` 启动自动检测并配置 `ngspice-47`**：首次通过 PyPI（`pip install qingpingdiao && qpd serve-ext`）或 `uvx` 启动本地桥接服务时，若本机尚未安装 `ngspice`，Windows 端自动下载并配置内置 `ngspice-47`（支持 `--no-auto-setup-ngspice` 关闭；离线或 Linux/macOS 下优雅降级并给出清晰安装引导），并在启动面板实时显示仿真内核就绪状态与路径。
- **PyPI / `uvx` 用户级持久化内核目录（`~/.qingpingdiao/tools/ngspice`）**：在非源码仓库环境下（`pip` / `uvx` 安装），`provision_ngspice()` 与 `resolve_ngspice_path()` 改用用户级持久化路径 `~/.qingpingdiao/tools/ngspice`，避免写入只读 `site-packages` 并在执行 `pip install -U qingpingdiao` 升级或切换虚拟环境时保留内核免重复下载（源码开发目录仍优先兼容 `.tools/ngspice`）。
- **文档体系重构与 PyPI 展示修复**：重构主 `README.md`（前置 30 秒三路径快速上手、统一使用兼容 GitHub 与 PyPI 的绝对链接、刷新插件与扩展广场真机截图、完整保留参赛话题/9 案例复现表/目标验收表），拆分底层验证与全量多厂商矩阵至 `docs/verification.md` 与 `docs/benchmarks.md`，并同步更新 `skills/qingpingdiao/SKILL.md` 与 `.eext` 插件文档及缺内核引导提示。

## 1.2.0 (2026-12-18)

### 大板仿真收敛、坐标系精准解析、双电源与多通道运放加固、画布一键改参闭环
- **电源域分区并行热-电结温仿真（`run_partitioned_thermal_audit`）与长表折叠**：大板全板 DC OP 未收敛时自动按电源轨提取独立模拟/功率子电路并 4 线程并行求解，支持正/负电源轨电压自动推断（`8V`、`15V`、`48V`、`5V+`/`5V-`、`-12V`、`VEE_15V`、`AVEE` 等），单轨含非线性器件未收敛时降级为无源/线性模型真实重算并绝不伪造结温；超过 25 颗器件时自动保留全部 `FAIL`/`WARN` 与 Top 20 高温器件并将低功耗 `PASS` 长尾行收起至 `<details>` 折叠块（`XM_POWER_KIT` 385 器件 8/8 轨收敛 `Tj = 92.0°C`、`FOC` 326 器件 7/7 轨收敛 `Tj = 90.3°C`、`HiFi` 200 器件 8/8 轨收敛 `Tj = 85.7°C`）。
- **纯原理图 `.epro2` Y-DOWN 坐标系与旋转镜像修复**：精确追踪图页与符号各自的 `yAxisDirection`，忽略无坐标 `WIRE` 包装对象残留的旧方向标记，修正 Y-DOWN 顺时针旋转与世界 X 镜像；真实开源大板纯原理图引脚匹配率大幅跃升（`HiFi` `16.7% → 100.0%`、`PWM-Fan-Controlx4` `53.9% → 98.7%`、`XM_POWER_KIT` `52.4% → 92.8%`、`FOC` `26.2% → 91.2%`），并准确回填 `.epro2` 图页数量。
- **双电源激励源防冲突 + 多通道运放稳定性全面通过**：正负电源激励源名按 `+ → _P` / `- → _N` 清洗并强去重，彻底消除 `5V+`/`5V-` 重名导致的 ngspice 报错（`XM_POWER_KIT` 全板体检 `1/6 → 6/6 PASS`）；新增 8 脚双运放（`NE5532`/`LM358`）与 14 脚四运放（`RS624`/`TLV2374`）通道宏模型与闭环目标择优，`FOC`（`U10 PM=90.0°`）、`HiFi`（`U8 PM=90.0°`）、`XM_POWER_KIT`（`U25 PM=90.0°`）与 `case2`（`U1 PM=90.1°`）4 套工程 AC 断环稳定性全部 `PASS`。
- **拓扑语义电源轨过滤、分层 PDN 工程建议与 Buck `FB` 防误报**：结合拓扑语义排除运放信号链 `VIN`/`VOUT` 与 `PWRKEY`/`PWR_EN`/`*_DET`/`*_PG` 控制信号误判电源轨；区分 DC-DC Buck `FB` 反馈分压与 MCU ADC 采样节点消除误报；PDN 电容优化建议按容值分层输出合理封装方案（杜绝 `>47µF`/`mF` 配 `0402/0603 MLCC`）。
- **MPN 料号解码补全 + 离线 BOM CSV 增强（`--bom` / `bom_csv_path`）**：新增风华 `FRH`、合金毫欧 `mR`、功率电感 `FTC`/`CMI`、铝电解电容（`TZV`/`YXJ`/`PX`/`KM`/`RC`）解码、0 欧跳线安全处理（`1mΩ`）与接插件/LED 非无源过滤（`FOC` 跳过器件 `9 → 0`）；新增 `enrich_schematic_from_bom_csv` 支持 UTF-16/UTF-8/GB18030 CSV/TSV 离线补全。
- **确定性磁盘 SPICE 仿真缓存（`SimulationCache`）**：基于 `ngspice` 版本、完整网表、外部 `.include`/`.lib` 哈希与仿真参数计算 SHA-256 缓存键，支持原子写入与 LRU 清理（`QPD_SIM_CACHE=0` 可关闭），实测重复分析提速 `4×–5×`。
- **免输路径自动读取当前工程 + 精简菜单 + 「一键应用改参并对比」闭环**：
  - 自动通过 `eda.sys_FileManager.getProjectFile()` 流式上传当前打开工程快照（支持 `Transfer-Encoding: chunked`），并在报告中将 `_snapshots/` 友好展示为「嘉立创EDA当前打开工程（实时快照）」；
  - 精简顶部菜单：移除冗余项，将改版对比直接融入原理图专属 **「一键应用改参并对比」**（`applyVerifiedEco`）——按当前工程名精准匹配已验证 ECO（`?project_name=`），先采改前快照 → 智能双轨 `name`/`Value` + 多图页无损写回画布（支持 `Ctrl+Z` 撤销） → 采改后快照并仅打开 **1 份** 改版前后真实仿真对比报告；
  - 全面打磨 PDN 左右纵轴/图例间距、波特图子图标题与 `0 dB`/`-180°` 标签防遮挡、体检 KPI 卡片与命令折行及中文错误提示。
- **本地桥接可选令牌鉴权（`qpd serve-ext --token`）与架构质量升级**：支持 `--token auto|<secret>` 常量时间鉴权；5 个超大模块拆分为清晰子包；CI 接入 `pytest-cov`（**665 项全绿、覆盖率 87%**）与渐进式 `mypy` 静态类型检查，并完成 19 个测试文件语义化重命名与 `pytest` 隔离。

## 1.1.1 (2026-12-18)

### 安全加固、可观测性与自动化发布
- **本地桥接安全加固（`qpd serve-ext`）**：新增 `Host` 头回环白名单（防范 DNS 重绑定）、`Origin` 来源校验（拦截未授权第三方 `http(s)://` 网页跨域调用，保留嘉立创官方域名与桌面端无 `Origin` / `null` 沙箱请求，取消 `Access-Control-Allow-Origin: *` 泛放行），以及 `project_path` 文件后缀/工程目录白名单（仅允许 `.epro2` / `.epru` / `.eprj3` / `.esch2` 或合法工程目录）。
- **静默降级日志补齐**：为全板体检 SVG 渲染、伴随 PCB 解析与改版对比 SVG 渲染中的异常降级分支补充 `logging.warning`，便于排查问题。
- **自动化发布流水线**：新增 `.github/workflows/release.yml`，推送 `v*` 标签后自动构建 Python 包、打包 `.eext`、创建 GitHub Release，并通过 PyPI Trusted Publisher 发布的任务同步上线。

## 1.1.0 (2026-12-17)

### 正确性红线与后端版本同步
- **杜绝“未收敛却判 PASS”**：热分析在直流工作点未收敛或无有效发热器件时改为返回灰色 `N/A（未收敛 / 无数据）` 状态与 `max_junction_temp_c=None`，不再默认显示 `PASS` 与环境温度。
- **零静默猜值仿真**：移除 `ngspice` 网表生成器与灵敏度分析中对未解析无源阻容感的 `10k / 100n / 10u` 静默兜底，改为显式跳过并记录至 `SimulationResult.skipped_unparsed`。
- **优先读取官方明文参数 + 扩展 MPN 解码**：解析器优先从 `DEVICE` 的 `Value` / `LCSC Part Name` / `Resistance` / `Capacitance` / `Inductance` / `Description` 提取官方明文阻容值，再辅以贴片料号解码（新增华新/天二/风华 `FN`/`CAI`/`TCC`/`HGC` 与铝电解 `HV`/`MA` 等系列）。
- **PyPI 一键安装上线**：后端已正式发布至 PyPI（`pip install qingpingdiao` 或 `uvx --from qingpingdiao qpd serve-ext`），无需再手动 `git clone`。
- **插件前端自动检测后端版本**：调用 `/health` 后自动比对后端版本，若低于 `v1.1.0` 将弹出升级提示；断连提示补充 GitHub 安装指引链接。
- **Windows CI 与架构去重**：CI 新增 `windows-latest` 双平台矩阵与 `extensions` lint；抽取公共 `pipelines.py` 消除 CLI/MCP/桥接重复函数，并在 `rank_sensitivity` 中支持复用基准仿真 `base_sim`。

## 1.0.2 (2026-12-17)

### 真板兼容与性能大幅加固（需同步更新本地后端 `git pull && uv sync`）
- **支持无 PCB 纯原理图 `.epro2` 工程**：画完原理图尚未转 PCB 时，自动回退解析 `.epru` 内 `SCH_PAGE` 页面与符号库，直接支持全板体检与真实仿真。
- **主流贴片阻容感 MPN 料号全量解码**：新增三星 MLCC（`CL`）、风华（`FCC`/`FH`/`CGA`/`FRC`）、国巨（`CC`/`RC`/`RT` 含连字符）、村田（`GRM`）、TDK（`C`）、厚声（`WAF`/`WGF`/`W8F`）及功率电感（`4R7`/`100`）自动解码，并支持 `Value` 留空时自动回退至 `Manufacturer Part` 与 `Device` 标题。
- **嘉立创EDA 动态属性展开**：自动展开 `={Manufacturer Part}` 等动态模板语法，消除报告与拓扑图中的原始占位符。
- **百器件大板 EVA 体检提速 78%**：在 `rank_sensitivity` 与 `board_audit` 中引入目标节点优先排序、最大扰动数上限与单次超时保护（172 器件 BMS 大板开启 EVA 体检从 >123 秒降至 27 秒）。
- **超大板多域热分析回退**：整板直流工作点不收敛时自动隔离数字 IC 回退至模拟/电源子电路重算结温。

## 1.0.1 (2026-12-17)

### 修复与提示
- **支持嘉立创EDA原理图 NC 非连接标识识别（需同步更新本地后端）**：响应社区反馈，配套后端（GitHub `main` `cc0c043`）已新增对 `.esch2` / `.eprj3` 中引脚级 `NO_CONNECT`（`X`）非连接标识 `ATTR`、以及 `NC` / `N.C.` / `DNC` 引脚名与电气类型的识别，彻底消除合法空置引脚被误报为 `FLOATING_PIN` 的问题；同时免除 `NC` / `DNP` / `DNI` 等空贴阻容的 `MISSING_VALUE` 误报，并继续严格拦截未标注的真实致命悬空引脚。
- **插件文档更新**：在 `README.md` 补充官方扩展广场直达链接与已安装用户的一键后端升级命令。

> **升级提示**：本次 NC 识别修复位于本地 Python 解析后端，已安装用户在更新插件后请同步在仓库目录执行 `git pull && uv sync` 并重启 `qpd serve-ext` 即可生效。

## 1.0.0 (2026-12-13)

### 新增与优化
- **正式发布 v1.0.0**：面向嘉立创EDA专业版（V2.2.0+，已真机实测 V4.1.126）的「清平调」AI 电路仿真与全板体检插件正式上线。
- **全场景顶部菜单联动**：在开始页（`home`）、原理图（`sch`）与 PCB（`pcb`）顶部菜单栏统一提供「清平调」专属菜单，一键触发：
  - 一键全板体检（自动识别模拟/电源子模块，执行真实 `ngspice-47` DC/AC/SOA/EVA 仿真与交互式 SVG 拓扑报告）；
  - 多域热/PDN/EMI 分析（85°C 结温评估、多轨 PDN 阻抗对比曲线、开关节点 EMI FFT 频谱）；
  - 环路稳定性波特图（经典 `1GH/1TF` AC 断环注入实测穿越频率 `fc`、相位裕度 `PM` 与增益裕度 `GM`）；
  - 工程改版对比（`qpd diff` 对比改版前后器件、网络、PCB 走线过孔与仿真指标回归）；
  - 打开最新中文报告。
- **真机兼容性强化**：采用标准 `edaEsbuildExportName` IIFE 入口格式，支持 `eda.sys_ClientUrl.request` 与本地安全回环桥接（`127.0.0.1:49630`）双通道参数透传，生成报告后自动在浏览器打开 100% 离线中文报告。
- **元数据与文档完善**：新增 1:1 专属插件 Logo、真机操作功能演示 GIF、5 张实机功能演示截图、完整开源仓库与反馈链接及 MIT 许可证声明。

## 0.9.0 (2026-12-12)

### 初始版本
- 完成嘉立创EDA专业版 `.eext` 插件基础架构、`qpd serve-ext` 本地回环安全桥接服务与纯 Python 无 Node 依赖打包脚本。
