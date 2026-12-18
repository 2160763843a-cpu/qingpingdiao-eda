# 清平调 · QingPingDiao

[![CI](https://github.com/2160763843a-cpu/qingpingdiao-eda/actions/workflows/ci.yml/badge.svg)](https://github.com/2160763843a-cpu/qingpingdiao-eda/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/qingpingdiao?color=blue&label=PyPI)](https://pypi.org/project/qingpingdiao/)
[![JLCEDA Marketplace](https://img.shields.io/badge/嘉立创EDA扩展广场-已正式上架-0ea5e9)](https://jlc-ext.com/item/mxhyc/jlceda-qingpingdiao)
![Python](https://img.shields.io/badge/python-3.11%2B-3776ab)
![Tests](https://img.shields.io/badge/pytest-665%20passed%20%7C%2087%25%20cov-22c55e)
![License](https://img.shields.io/badge/license-MIT-green)

**参赛赛道：AI Agent 赛道** | `#嘉立创EDA AI生态热身赛` `#嘉立创EDA CLI API AI硬件开发工具生态热身赛`

> **清**（清纹波、清噪声、清收敛异常）· **平**（平频响、平瞬态、平热与 SOA 应力）· **调**（参数与拓扑自动调优双向闭环）

![清平调 ngspice-47 实测闭环波形对比](docs/assets/closed_loop_showcase.svg)

### 核心定位：清平调 = 嘉立创EDA 缺失的原生仿真引擎

面向 **嘉立创EDA专业版（JLCEDA Pro 4.1.118+，已实测 4.1.126.e878aa07）** 的 AI 驱动原生电路仿真、零配置全板主动审计、多物理域（电源域分区热-电结温/多轨 PDN/EMI）与 AC 断环环路稳定性分析、工程改版对比及 JLCEDA Pro `.eext` 插件 Agent（当前版本：`v1.2.0`）。清平调将嘉立创EDA专业版官方仿真接口（`eda.sch_SimulationEngine.pushData` 结果回推、`eda.sch_PrimitiveComponent.modify` 画布一键已验证 ECO 写回与 GUI 画布下 `eda.sch_ManufactureData.getSimulationNetlistFile('Ngspice')` 网表导出）、JLCEDA Pro `.eext` 菜单栏插件与内置 `ngspice-47` 仿真内核、确定性磁盘仿真缓存、Tier-0 持久化模型库、无 GUI 离线 `.epro2`/`.epru` 与 `.eprj3`/`.esch2`/`.epcb2` 解析、离线 BOM CSV 补全（`--bom`）及原子 ECO 回写深度打通，形成“全板审计/子电路提取 → 真实 SPICE 仿真 → 多物理域分区热/多轨 PDN/EMI + 环路稳定性波特图 → 交互式 SVG 根因定位 → E 系列/SOA 调优 → 原子 ECO / 画布一键写回 + 改版对比报告 + 固件校准补丁 + 立创基础库 BOM 导出”的完整闭环。**真实仿真红线与格式边界透明说明**：所有诊断、风险排序与波形均来自真实解析的嘉立创工程与真实 `ngspice` 仿真（**零预设/零 Mock 结论**）；`.epro2` / `.epru` 原生支持跨页解析、大板子电路提取、真实仿真、**原子参数 ECO 回写**（支持 `.epro2.bak` / `--out` 与往返校验）及 HTML+SVG 报告交付，新增器件/导线的拓扑修补回写面向 `.eprj3` / `.esch2` 工程。

---

## 演示视频与官方扩展广场入口

- **PyPI 一键安装（无需 `git clone`）**：`pip install qingpingdiao` 或 `uvx --from qingpingdiao qpd serve-ext`（https://pypi.org/project/qingpingdiao/ ）
- **嘉立创EDA 官方扩展广场（已过审正式上架，客户端内搜索「清平调」一键安装）**：
  - 官方扩展详情页：https://jlc-ext.com/item/mxhyc/jlceda-qingpingdiao
- **完整功能与端到端闭环实操演示视频（4 分 18 秒 · 中文配音 + 字幕）**：
  - **Bilibili（哔哩哔哩）**：https://bili2233.cn/c3elrwy
  - **抖音（Douyin）**：https://v.douyin.com/qCpf5ML0fcs/
  - **立创开源平台技术文章**：https://oshwhub.com/article/article_wyfqtcmk
  - 分镜脚本与评委一键复现命令见 [`docs/submission/demo_video_script.md`](docs/submission/demo_video_script.md)

## 真实中文报告与可视化效果一览（100% 离线零外链实跑截图）

| 334 器件 FOC `.epro2` 全板主动体检 + 交互式 SVG 拓扑图 | 334 器件 FOC 85°C 结温 + 6 轨 PDN 电源阻抗对比曲线 |
| :---: | :---: |
| ![334 器件 FOC 全板主动体检与 SVG 拓扑图](docs/assets/audit_svg_topology.png) | ![85°C 结温与 6 轨 PDN 电源阻抗对比曲线](docs/assets/multirail_pdn_emi.png) |
| **经典 `1GH/1TF` AC 断环波特图与相位裕度 (`PM = 90.1°`)** | **工程改版全维度对比报告 (`qpd diff` · 尖峰 `-94.3%`)** |
| ![AC 断环波特图与相位裕度报告](docs/assets/bode_phase_margin.png) | ![工程改版全维度对比与回归报告](docs/assets/epro2_eco_diff.png) |

| **嘉立创EDA官方扩展广场已上架详情页** | **嘉立创EDA专业版（V4.1.126）顶部「清平调」菜单真机实拍** |
| :---: | :---: |
| ![嘉立创EDA官方扩展广场清平调已上架](docs/assets/jlc_ext_marketplace.png) | ![嘉立创EDA专业版顶部清平调菜单真机截图](docs/assets/jlceda_eext_menu.png) |

> 注：以上截图均为清平调离线 HTML 报告与嘉立创EDA专业版真机实跑原图（`<html lang="zh-CN">`，零 CDN 外链，0 NaN）。

---

## 原生仿真引擎集成与实机验证（JLCEDA Pro 4.1.126 + ngspice-47）

### 1. 实机环境自检（`uv run qpd doctor`）

在本地安装 **嘉立创EDA专业版 4.1.126.e878aa07** 与内置 **ngspice-47** 的 Windows 环境中，`uv run qpd doctor` 实测输出如下（`lceda-pro doctor` 同步确认 `connected: true`、`bridgeVersion: "4.1.126.e878aa07"`、`versionMatch: true`）：

```text
                        清平调 (QingPingDiao) 环境自检
┌──────────────────┬───────┬──────────────────────────────────────────────────┐
│ 组件             │ 状态  │ 路径 / 版本                                      │
├──────────────────┼───────┼──────────────────────────────────────────────────┤
│ JLCEDA Pro CLI   │ READY │ <lceda-cli> (JLCEDA Pro 4.1.126.e878aa07)        │
│ ngspice 仿真内核 │ READY │ <ngspice-bin> (ngspice-47 : Circuit level        │
│                  │       │ simulation program)                              │
└──────────────────┴───────┴──────────────────────────────────────────────────┘
```

### 2. JLCEDA Pro 4.1.126 官方仿真 API 实测边界（零夸大声明）

- **`eda.sch_SimulationEngine.pushData(eventType, props)` — 实机验证 PASS**：
  - 经 `doc api SCH_SimulationEngine pushData` 与实机 Headless 会话验证，官方全部 4 种 `ESCH_SpiceSimulationEnginePushEventType` 事件（`SIMULATION_RESULT`、`VALIDATION_RESULT`、`LOG_RESULT`、`ERROR_RESULT`）均在 JLCEDA Pro `4.1.126.e878aa07` 上同步零报错执行（`isAsync: false`，返回 `void`），通过 `EdaCliClient.push_simulation_result(...)` 与 `build_simulation_result_payload(...)` 直接对接。
- **`eda.sch_ManufactureData.getSimulationNetlistFile(fileName?, netlistType?)` — 接口存在，带画布前置条件说明**：
  - 经 `doc api` 与实机探测确认该函数在 `4.1.126.e878aa07` 中存在且可调用（支持 `ESCH_SimulationNetlistType.NGSPICE = 'Ngspice'`，可见性 `beta`）。
  - **实测前置条件（如实说明）**：`getSimulationNetlistFile` 依赖已打开且激活的原理图画布页签；在无人值守纯 Headless CLI 模式下打开本地 `.eprj3` 目录且未登录激活画布时，`dmt_Project.getReadyState()` 保持 `"notLoaded"`，该 API 返回 `undefined`。因此清平调在 GUI 激活画布场景下通过 `export_simulation_netlist(..., open_first_schematic=True)` 直接调用官方网表导出，在纯 Headless/CI 无画布场景下自动无感回退至离线 `.esch2` 解析 + `ngspice-47` 引擎，确保 100% 可复现。
- **官方 API 与清平调封装方法区分**：`EdaCliClient.add_schematic_component_and_wires` 与 `update_component_attribute` 均为**清平调自定义封装方法**（底层编排官方 `eda.sch_SourcePrimitiveComponent.*`、`eda.sch_SourcePrimitiveWire.*`、`eda.sch_SourceDocument.waitForPersistReady` 与 `eda.sch_Document.waitForAllDocsConsistent` API），非嘉立创原生 API 名称。

### 3. 拓扑等价性交叉校验（剔除主动注入寄生项后）与可复现 `.cir` 物证

> **透明说明**：由于纯 Headless CLI 模式下 `getSimulationNetlistFile` 尚需 GUI 激活画布（见上节），下表为 Headless 环境下使用 [`src/qingpingdiao/eda/netlist_diff.py`](src/qingpingdiao/eda/netlist_diff.py) 对 **离线 `.esch2` 解析拓扑 vs `NgspiceRunner.build_netlist(include_parasitics=True)` 生成网表** 的实测交叉校验（而非 Headless 官方导出网表比对）。默认 `collapse_parasitics=True` 会自动折叠清平调主动注入的 4 个预期串联寄生元件（`R_DCR_L1`, `R_ESR_C1`, `R_ESR_C3`, `R_ESR_C_OUT`）并还原原理图拓扑节点（若传 `collapse_parasitics=False` 则严格列出这 4 个预期寄生差异）：

| Metric | Value |
| :--- | :--- |
| `case1_power_regulator` Ngspice Netlist Components (collapsed) | 8 |
| `case1_power_regulator` Offline `.esch2` Components | 8 |
| Injected Parasitics Collapsed (Expected) | **4** (`R_DCR_L1`, `R_ESR_C1`, `R_ESR_C3`, `R_ESR_C_OUT`) |
| Matched Designators / Exact Topological Matches | 8 / 8 |
| Value Mismatches / Connectivity Mismatches | 0 / 0 |
| Topological Equivalence (after collapsing expected parasitics) | **100.0% (CONSISTENT)** |

| Designator | Ngspice Value | Offline `.esch2` Value | Collapsed Nodes | Offline `.esch2` Nodes | Status |
| :--- | :--- | :--- | :--- | :--- | :---: |
| `C1` | `10u` | `10u` | `VIN, 0` | `VIN, 0` | **PASS** |
| `C3` | `100n` | `100n` | `VOUT, 0` | `VOUT, 0` | **PASS** |
| `C_OUT` | `100u` | `100u` | `VFILT, 0` | `VFILT, 0` | **PASS** |
| `L1` | `22u` | `22u` | `VREG_3V3, VFILT` | `VREG_3V3, VFILT` | **PASS** |
| `R1` | `1.5k` | `1.5k` | `VFILT, VOUT` | `VFILT, VOUT` | **PASS** |
| `R2` | `1k` | `1k` | `VOUT, 0` | `VOUT, 0` | **PASS** |
| `R_LOAD` | `100` | `100` | `VFILT, 0` | `VFILT, 0` | **PASS** |
| `U1` | `X_AMS1117_3V3` | `AMS1117-3.3` | `VIN, 0, VREG_3V3` | `VIN, 0, VREG_3V3` | **PASS** |

- **可复现 SPICE `.cir` 网表物证归档**：Case 5～9 实跑产出的完整 `.cir` 网表已入仓归档至 [`benchmarks/results/v0.4.0/netlists/`](benchmarks/results/v0.4.0/netlists/)，可直接用任意 `ngspice` 独立运行复现。

---

## 系统架构（一核双端）

```mermaid
flowchart TB
    subgraph Clients["多端接入层"]
        MCP["MCP Server (qpd-mcp · 17 工具)\nAntigravity / Claude Code / Trae / 嘉立创 Agent"]
        SKILL["Agent Skill\nskills/qingpingdiao/SKILL.md"]
        EEXT["JLCEDA Pro .eext 插件\nextensions/jlceda-qingpingdiao/ + qpd serve-ext"]
        CLI["独立 CLI (qpd)\naudit / multidomain / stability / diff / model-* / fw-cal / sim / tune"]
    end

    subgraph Core["清平调核心引擎 (src/qingpingdiao)"]
        ORCH["模型无关 Agent 编排器\nOpenAI & Anthropic 双协议 + 12 厂商配置模板"]
        EDA["双通道 JLCEDA 接入层\n离线 .epro2/.epru/.eprj3/.esch2/.epcb2 解析与 ECO 回写\n+ lceda-pro Headless CLI 桥接"]
        SPICE["内置 ngspice 仿真内核\nTier-0 持久化模型库 + 四级模型补全\n自适应收敛自愈 · OP/TRAN/AC/温漂/MC"]
        ANALYSIS["工程分析与优化引擎\n全板主动审计 · 热/多轨PDN/EMI · AC断环稳定性波特图\n交互式 SVG 根因图 · Tornado/EVA · E24/SOA\n固件校准补丁 · 立创基础库 BOM ECO · 离线 HTML 报告"]
    end

    MCP --> Core
    SKILL --> MCP
    EEXT --> Core
    CLI --> Core
    ORCH --> EDA
    ORCH --> SPICE
    ORCH --> ANALYSIS
    EDA <--> SPICE
    SPICE <--> ANALYSIS
    ANALYSIS -->|"ECO 双向闭环回写 & 复验"| EDA
```

---

## 核心特性

1. **双通道深度接入嘉立创 EDA（含 `.epro2` 原生原子参数回写）**：
   - **离线通道**：纯 Python 精确解析 JLCEDA Pro V3 原生 `.epro2` / `.epru` 归档（`src/qingpingdiao/eda/epro2_parser.py`，自动完成 `DEVICE` 与 `FOOTPRINT` 器件/封装解析、多单元符号合并及基于 `PCB PAD_NET` 的 100% 跨页网络连通性重建）并支持 **`.epro2` 原生原子参数回写**（`src/qingpingdiao/eda/epro2_writer.py`，逐字节保留 `project2.json`、PCB 与 UUID，通过 `.tmp` + `fsync` + `os.replace` 原子落盘，支持首次 `.epro2.bak` 备份、`--out` 另存与 `parse_epro2_archive` 往返校验）；同时完整支持 `.eprj3` / `.esch2` / `.epcb2` 工程解析与 ECO/拓扑回写（`src/qingpingdiao/eda/eprj3_parser.py`、`src/qingpingdiao/eda/eprj3_writer.py`、`src/qingpingdiao/eda/eprj3_topology_writer.py`、`src/qingpingdiao/eda/netlist_diff.py`、`src/qingpingdiao/eda/epcb2_parser.py`）。**边界说明**：`.epro2` 支持原生解析、子电路提取、真实仿真、原子参数回写与 HTML+SVG 报告交付；新增器件与导线的拓扑修补回写面向 `.eprj3` / `.esch2` 工程。
   - **在线 CLI 通道**：自动探测并驱动 `lceda-pro` Headless CLI（`EdaCliClient` 封装 `format validate` 格式校验、`SCH_Drc` 电气规则检查、以及清平调自定义封装方法 `EdaCliClient.add_schematic_component_and_wires`——底层调用嘉立创官方 `SCH_Source*` / `sch_*` 原理图源码 API 实现器件与导线写入——以及 `getSimulationNetlistFile('Ngspice')` 网表导出），CLI 离线或不可用时自动无感降级至离线 `.esch2` 通道。
2. **开箱即用的内置 `ngspice` 仿真内核、385 器件级大板收敛攻克与 Tier-0 持久化模型库**：
   - 支持 `qpd setup-ngspice` 一键配置官方稳定版 `ngspice-47`，支持 `.op` / `.tran` / `.ac` / 极限温度扫描（`-40°C / 25°C / 85°C`）/ 蒙特卡洛容差与良率（Cpk）分析 / 嵌入式混合信号激励。
   - **385 器件级复杂大板收敛率攻克（`src/qingpingdiao/spice/subcircuit.py`、`src/qingpingdiao/spice/builtin_models.py`、`src/qingpingdiao/spice/runner.py`）**：通过 `extract_analog_subcircuit`（CLI `--seed`/`--seed-net`/`--max-hops` 及 MCP `seed_designators`/`seed_nets`/`max_hops`）自动隔离 MCU/SoC/存储器及 `INA226`/`INA219`/`ADS1115`/`MCP4725` 等 I2C/SPI 数字边界芯片；内置标准 SOT-23-5 5 脚单运放模型（`OPAMP_5PIN`，适配 `OPA197`/`LMV321`/`OPA333`/`TLV9001`/`SGM8551` 等）；并在奇异矩阵/不收敛时自动触发 `ngspice` 自适应收敛重试（`gmin/abstol/reltol/gminsteps/srcsteps` + `1G` 节点对地泄放）。
   - **Tier-0 持久化 SPICE 模型库（`src/qingpingdiao/spice/model_registry.py`）**：支持项目级 `.qpd_models/` 持久化注册，提供厂商 `.lib`/`.sub` 一键导入（`qpd model-import` / MCP `import_spice_model`）与基于 Datasheet 指标确定性合成并通过真实 `ngspice` 冒烟校验的 `.subckt` 生成（`qpd model-synth` / MCP `synthesize_spice_model`，支持 `opamp`/`ldo`/`mosfet`/`diode`），在解析链路中优先于 Tier-1 内置库命中。
   - **真实无源寄生参数建模（`src/qingpingdiao/spice/parasitics.py`）**：按封装与容值自动注入电容 ESR（MLCC `~0.02Ω`、大容量电解电容 `~0.15Ω`）与功率电感 DCR（`~0.05Ω`），真实还原电源纹波与阻尼特性，支持 `include_parasitics` 一键开关对比。
   - 内置**四级 SPICE 模型补全**（Tier-0 持久化自定义库 → Tier-1 标准库含 `OPAMP_5PIN`/`NE5532`/`RS624`/`TLV2374`/`CJ78M05` 及 `NCE*` 等国产功率 MOSFET → Tier-2 参数化行为级宏模型并标注置信度 → Tier-3 缺失安全告警）、国巨（`RT0603...`）与厚声 UNI-ROYAL（`0805W8F...`）阻容 MPN 自动解码。**模型边界透明说明**：内置 `LM2596` 与 `TP4056` 为**稳态/平均化行为级宏模型**（面向 DC 反馈环路调优与 PDN 压降分析，不包含高频开关纹波或完整 CC/CV 充电曲线）。
3. **零配置全板主动审计、多物理域（热/多轨 PDN/EMI）、AC 断环稳定性、工程改版对比与离线 SVG 报告（v0.9.0）**：
   - **工程改版全维度对比报告（`qpd diff` + MCP `diff_projects_tool`，`src/qingpingdiao/analysis/project_diff.py`）**：对比改版前后 `.epro2`/`.eprj3`/`.esch2` 工程的**器件参数 Diff**（自动解码国巨/厚声 MPN）、**拓扑连线 Diff**、**PCB 走线/过孔变更**，并自动运行真实 `ngspice` 审计、多轨 PDN 与环路稳定性前后对比，生成含改参高亮交互式 SVG 的全中文零 CDN 离线 HTML 对比报告。
   - **嘉立创EDA专业版 `.eext` 顶部菜单插件与本地安全桥接守护（`extensions/jlceda-qingpingdiao/` + `qpd serve-ext`，`src/qingpingdiao/eda/ext_server.py`）**：仅绑定回环地址 `127.0.0.1:49630`（严格路径穿越/Host/Origin 校验与可选 `--token` 鉴权），在 JLCEDA Pro 顶部菜单栏注册**「清平调」**入口，一键触发全板体检、多域热/PDN/EMI 分析、环路稳定性波特图、工程改版对比、最新中文 HTML 报告预览及原理图画布 **「一键应用已验证改参」**（`eda.sch_PrimitiveComponent.modify` 无损写回已验证 ECO）；配套 `build_eext.py` 无需 Node 即可纯 Python 打包 `.eext` 扩展。
   - **经典 `1GH/1TF` AC 断环环路稳定性分析（`qpd stability` + MCP `analyze_loop_stability_tool`，`src/qingpingdiao/analysis/stability.py`）**：自动识别运放/LDO 反馈环路，在反馈回路注入经典 `1GH`（直流通/交流断）+ `1TF`（直流断/交流通）断环器，100% 保持真实 DC 工作点并执行真实 `ngspice` `.ac` 扫频，精确提取穿越频率 $f_c$、相位裕度（PM）、增益裕度（GM）与 DC 环路增益，生成全中文双面板 SVG 开环波特图（幅频 + 相频）及中文相位补偿建议（$C_f$ / $R_{iso}$）。
   - **多物理域电源域分区热-电结温 / 多轨 PDN 自动扫描 / 开关节点自动 EMI FFT（`qpd multidomain` + MCP `analyze_multidomain`，`src/qingpingdiao/analysis/multidomain/`）**：
     * **电源域分区并行热-电结温评估（$T_j = T_a + P_d \cdot R_{\theta JA}$）**：基于真实 `ngspice` 功耗与封装热阻（含 `.epro2` UUID 封装回退解析），大板全板 DC OP 未收敛时自动按正/负电源轨提取独立子电路并行求解并在报告中呈现「电源域分区热收敛明细」与降级提示，在默认 `85°C` 极限环温下输出 `PASS`/`WARN`/`FAIL`/`N/A` 真实评估与降额建议；
     * **多轨 PDN 电源阻抗自动扫描 $Z(f)$**：自动发现全板主要电源轨（`discover_power_rails`）并提取各轨真实去耦电容（含封装 ESL/ESR）与 PCB 走线寄生，按最坏反谐振峰排序并输出多轨叠加中文对数 SVG 曲线；
     * **开关节点瞬态 EMI FFT 自动串联**：自动识别 `SW`/`PWM`/`GATE`/`PHASE` 等开关节点并运行真实 `ngspice` `.tran` + 加窗 NumPy FFT 转换为 $\text{dB}\mu\text{V}$ 频谱，标出 `>1 MHz` 高频振铃峰并给出 RC Snubber 抑制建议，汇总为热+多轨 PDN+EMI 三合一全中文零 CDN 离线 HTML+SVG 报告。
   - **软硬联动固件校准补丁 `board_cal_patch.h`（`qpd fw-cal` + MCP `export_firmware_cal_and_bom`，`src/qingpingdiao/analysis/firmware_cal.py`）**：根据真实原理图拓扑自动识别分压比与运放增益级，硬件改参（如 `R65: 20k → 16k`）后自动计算改前/改后满量程与 `LSB_SCALE`，生成含中文 Doxygen 注释与 `static_assert` 保护的可编译 C/C++ 头文件。
   - **立创 SMT 基础库（Basic Parts）优先选型与可导入 BOM ECO CSV（`src/qingpingdiao/eda/lcsc_catalog.py`）**：离线目录标注 `SMT 基础库 Basic`（免换料费）与参考单价，支持 `prefer_basic=True` 优先匹配，并一键导出 `utf-8-sig` 编码的嘉立创 SMT 可导入 BOM ECO CSV。
   - **零配置全板主动审计（`qpd audit` + MCP `audit_board`，`src/qingpingdiao/analysis/board_audit.py`）**：对任意真实 `.epro2` / `.eprj3` 工程自动发现运放/滤波器、LDO/DC-DC 电源轨、分压采样与 RC 滤波等功能模块，按真实电源轨推断物理激励并运行真实 `ngspice` DC/AC + SOA + EVA 审计（零预设/零 Mock 结论，仿真失败如实标记 `SIM_SKIPPED`/`INFO`），输出按 `CRITICAL`/`HIGH`/`MEDIUM`/`WARN`/`PASS` 排序的风险榜、一键可执行 `qpd tune`/`qpd sim` 命令及独立离线 HTML 审计报告（默认严格只读 `auto_fix=False`）。
   - **纯内联离线交互式 SVG 根因拓扑图（`src/qingpingdiao/analysis/topology_svg.py`）**：基于真实解析的原理图器件与网络连通性生成零外部 CDN 依赖的分层信号流 SVG，支持根因敏感器件红框与敏感度徽章、目标/违例网络高亮、ECO 前后值标注（`old → new`）、SOA 风险徽章，以及悬停器件详情卡与点击网络联动高亮。
   - **两阶段混合多参数耦合优化器（LHS + Powell + E12/E24/E96 离散联合寻优）与灵敏度引导反向极值分析（EVA）**：Stage 1 在对数空间执行确定性拉丁超立方多起点搜索与 Powell 多目标优化；Stage 2 在 E12/E24/E96 邻域联合网格/坐标精修并校验 0402/0603/0805 SOA 降额，选出安全裕度最高的真实可采购器件组合；同时支持灵敏度引导的反向最坏极值分析（`EVA_Worst_Low` / `EVA_Worst_High`）定位最恶劣容差组合。
   - **真实原理图级拓扑回写（`src/qingpingdiao/eda/eprj3_topology_writer.py`）**：支持向 `.esch2` 自动寻位（无重叠 10-grid 槽位）插入真实器件、符号库、导线与网络标签（`decoupling_cap` 去耦电容、`rc_snubber` 吸收网络、`bias_divider` 偏置分压、`series_damping` 串联阻尼），并支持 `lceda-pro` 在线 CLI 写回；对电源-地短路与悬空引脚等 `fatal` 故障严格执行**安全拒改（`safe_to_auto_fix=False`）**。
   - **PCB 后仿真与立创基础库 BOM 选型**：解析 `.epcb2` 铜线/过孔/层叠 RLC 寄生并反标至关键网络，输出 Pre/Post-Layout 波形对比、蒙特卡洛良率直方图/Cpk 与立创基础库 C 编号 BOM Diff。**模型边界说明**：`.epcb2` 后仿真采用基于真实走线几何与过孔参数提取的关键网络集总 RLC 寄生反标模型（非全波 3D 电磁场求解）。
   - **嵌入式/混合信号激励协同**：支持 MCU PWM / 阶跃负载瞬态激励，根据调优后的前端阻抗自动反推 STM32/ESP32 ADC 采样周期、IIR/滑动平均系数，支持 12-bit SAR ADC 量化 + C99 滤波联合仿真并生成可直接粘贴的 C99 头文件。
   - **单文件离线交互式 HTML 诊断报告**：内嵌纯内联交互式 SVG 根因拓扑图、调优前后波形叠加、Tornado 灵敏度排序、SOA 降额表、ECO 变更记录、Pre/Post-Layout 与良率直方图以及固件代码片段，零外部 CDN 依赖。
4. **“一核多端”多模型高兼容架构、JLCEDA `.eext` 插件与标准 Agent Skill**：
   - 底层封装为标准 **MCP Server (`qpd-mcp`，17 个闭环工具，含 `audit_board`、`analyze_multidomain`、`export_firmware_cal_and_bom`、`analyze_loop_stability_tool`、`import_spice_model`、`synthesize_spice_model`、`diff_projects_tool`) + 标准 Agent Skill (`skills/qingpingdiao/SKILL.md`，适配 Claude Code / Cursor / Codex / OpenCode / Antigravity) + JLCEDA Pro `.eext` 插件 (`extensions/jlceda-qingpingdiao/`)**，同时自带独立 CLI (`qpd`) 与多模型批测运行器 (`qpd bench`)。

---

## 并发写安全与防损机制

清平调对 `.epro2` / `.eprj3` / `.esch2` 工程的所有离线参数 ECO 与拓扑回写操作均内建**原子落盘 + 原始快照防覆盖**保护机制：

1. **首次修改自动保留原始快照（`.epro2.bak` / `.esch2.bak`）**：
   - `apply_parameter_updates`（`src/qingpingdiao/eda/eprj3_writer.py`，对 `.epro2` 自动路由至 `src/qingpingdiao/eda/epro2_writer.py`）与 `apply_topology_patch_to_esch2`（`src/qingpingdiao/eda/eprj3_topology_writer.py`）均默认启用备份。
   - 在同目录原子创建 `<project>.epro2.bak` / `<sheet>.esch2.bak` 备份文件，且**仅当该备份尚不存在时创建**，确保多步连续调优或拓扑修补不会覆盖最初的未修改工程快照，并在返回结果中明确记录备份路径。
2. **原子临时文件替换（零半写损坏）**：
   - 所有 `.esch2` 落盘均经由 `_write_text_atomic` 执行：**同目录创建 `.tmp` 临时文件 → `flush` + `os.fsync` 落盘 → `os.replace` 原子替换目标文件**；若写入过程发生任何异常则自动清理残留 `.tmp` 文件，避免断电或中断导致原理图文件截断损坏。
3. **在线/离线协同与致命故障拒改**：
   - 在线 `lceda-pro` CLI 会话操作通过 `EdaCliClient` 上下文管理器确保会话退出时释放；当检测到电源-地短路（`POWER_GND_SHORT`）或悬空引脚（`FLOATING_PIN`）等 `fatal` 级故障时，拓扑修补强制返回 `safe_to_auto_fix=False` 拒绝自动写入。
   - 若正在 JLCEDA Pro GUI 中打开同一工程，建议先关闭或在离线 ECO 后重新打开工程，或使用 `benchmarks/` 沙箱副本执行自动化探索后再合入主工程。

---

## 快速开始

### 方式一：PyPI 一键安装（推荐，无需克隆仓库）

```bash
pip install qingpingdiao
qpd serve-ext
# 或免安装直接运行（需 uv）：
uvx --from qingpingdiao qpd serve-ext
```

### 方式二：源码安装（适合二次开发）

### 1. 安装依赖与环境初始化

```bash
# 安装项目与开发依赖（推荐 uv，Python 3.11+）
uv sync --extra dev

# 自动检测或下载配置内置 ngspice 仿真内核
uv run qpd setup-ngspice

# 自检本地 JLCEDA Pro CLI 与 ngspice 状态
uv run qpd doctor
```

### 2. 核心 CLI 工作流与便携式示例

```bash
# ① 零配置全板主动审计（自动发现功能子块 + 真实 ngspice 仿真 + 风险榜 + 离线 HTML/SVG 报告，默认只读）
uv run qpd audit benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3 --html audit_case2.html

# ② 多物理域热-电结温 (85°C) + 多轨 PDN 阻抗 Z(f) + 自动开关节点 EMI FFT 全中文离线报告
uv run qpd multidomain benchmarks/case1_power_regulator/case1_power_regulator.eprj3 --ambient-c 85 --html multidomain_case1.html

# ③ 经典 1GH/1TF AC 断环环路稳定性分析（开环波特图 + PM/GM + 中文补偿建议）
uv run qpd stability benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3 --html stability_case2.html

# ④ Tier-0 持久化 SPICE 模型库（厂商 .lib 导入或 Datasheet 指标合成 .subckt）
uv run qpd model-synth --kind opamp --part OPA197 --gbw 10Meg --sr 20 --aol-db 120 --project .

# ⑤ 工程改版全维度对比报告（器件参数 + 拓扑连线 + 真实 ngspice 仿真前后对比 + 高亮 SVG HTML）
uv run qpd diff before_board.epro2 after_board.epro2 --html diff_report.html

# ⑥ 启动 JLCEDA Pro .eext 插件本地安全桥接守护（仅绑定 127.0.0.1:49630）
uv run qpd serve-ext --host 127.0.0.1 --port 49630

# ⑦ 软硬联动固件校准补丁 (board_cal_patch.h) + 嘉立创 SMT 基础库 BOM ECO CSV 导出
uv run qpd fw-cal benchmarks/case1_power_regulator/case1_power_regulator.eprj3 --eco R1=680 --out board_cal_patch.h --bom-csv bom_eco.csv

# ⑧ 便携式端到端闭环脚本（在临时沙箱中执行 inspect -> sim -> E24 调优 -> ECO 回写 -> 落盘复验）
uv run python examples/rc_filter_closed_loop.py

# ② 离线解析 .eprj3 原理图（输出器件表、电气网络与静态规则检查）
uv run qpd inspect benchmarks/case1_power_regulator/case1_power_regulator.eprj3

# ③ 运行 SPICE 仿真（支持 op / tran / ac / temp_sweep / monte_carlo）
uv run qpd sim benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3 --type ac

# ④ 一键根因定位 + E24 标准件调优 + ECO 回写 + 离线 HTML 诊断报告
uv run qpd tune benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3 \
  --target-fc 1000 --tunable R1 --series E24 --report report_case2.html

# ⑤ 20 器件多级子系统 PCB 后仿真 + 蒙特卡洛良率 + 12-bit ADC 软硬件协同报告
uv run qpd post-layout benchmarks/case5_power_amp_adc/case5_power_amp_adc.eprj3 \
  --mc-runs 25 --out runs/v03_demo/case5_report.html

# ⑥ 使用任意大模型运行端到端 AI Agent 编排闭环
uv run qpd run benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3 \
  --goal "将 VOUT -3dB 截止频率调优至 1000Hz (±5%) 并生成诊断报告" \
  --provider deepseek --models benchmarks/models.yaml --report report_agent.html

# ⑦ 运行多厂商模型兼容性批测（加 --dry-run 可跳过真实 LLM 请求校验管线）
uv run qpd bench \
  --models benchmarks/models.example.yaml \
  --cases benchmarks/cases.yaml \
  --out benchmarks/results_dry_run --dry-run
```

### 3. 运行全量单元测试与 E2E 回归测试

```bash
uv run pytest -v --cov=qingpingdiao
uv run ruff check src tests examples extensions
```

> **测试说明**：全量 **665 条**自动化测试（语句覆盖率 **87%**）100% PASS，无跳过；含 `conftest.py` 隔离机制，运行测试不会修改用户主目录下的 `latest_eco.json`。

---

## 9 套工业级可运行测试案例说明表（v0.4.0：5 套基础基准 + 4 套 Pro 旗舰压测集）

项目在 `benchmarks/` 目录下内置 **9 套工业级案例（5 套基础基准 + 4 套 Pro 旗舰压测集）** 开箱即用的标准嘉立创 `.eprj3` 黄金标杆工程。下表为 5 套基础基准工程（Case 1–4 批测清单见 [`benchmarks/cases.yaml`](benchmarks/cases.yaml)，Case 5 多级子系统+PCB 后仿真配置见 [`benchmarks/case5_power_amp_adc/case.yaml`](benchmarks/case5_power_amp_adc/case.yaml)），所有器件均具备清晰 `POLY` 外框可在 JLCEDA Pro GUI 中直接打开渲染，全面覆盖电源寄生建模、二阶耦合有源滤波、MOSFET 感性开关吸收网络回写、异常容错以及 20 器件多级子系统 PCB 后仿真与良率分析五大典型场景：

| 案例 ID | 工业级场景与核心器件 | 验证重点 | 一键复现命令 | 调优/修补前 (Baseline) | 调优/修补后 (Expected) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`case1_power_regulator`** | **含真实 LC + ESR/DCR 寄生的稳压电源级**<br>`AMS1117-3.3` + `L1(22uH, DCR)` + `C_OUT(100uF, ESR)` + `R_LOAD(100Ω)` + `R1(1.5k)`/`R2(1k)` | 真实电容 ESR / 电感 DCR 寄生注入、OP 稳态、0603/0805 SOA 降额、`-40/25/85°C` 三温扫描、E24 调优与 ECO 回写 | `uv run pytest tests/test_benchmarks_e2e.py -k case1 -v` | `VOUT = 1.319 V` (**FAIL**, 目标 `2.0V ±3%`)；网表自动注入 `R_DCR_L1` 与 `R_ESR_C_OUT` | E24 调优 `R1: 1.5k → 680`；`VOUT ≈ 1.96 V` (**PASS**, 误差 `<2%`)；SOA 与三温扫描 PASS；ECO 落盘复验 PASS |
| **`case2_opamp_filter`** | **二阶 Sallen-Key 有源低通滤波器**<br>`LM358` + `R1(10k)`/`R2(10k)` + `C1(100nF)`/`C2(10nF)`（缺 `VCC` 去耦电容） | **两阶段耦合多参数优化（`R1`+`R2`）** 同时满足截止频率与通带峰化约束 + **真实 `.esch2` 去耦电容拓扑回写** + Tornado & 蒙特卡洛 | `uv run pytest tests/test_benchmarks_e2e.py -k case2 -v` | `fc ≈ 595 Hz` (**FAIL**, 目标 `1000Hz ±5%`)；`peaking_db ≈ 4.43 dB` (**FAIL**, 上限 `≤ 0.5 dB`)；检出 `MISSING_DECOUPLING` | LHS+Powell+E24 联合调优 `R1: 10k→20k`、`R2: 10k→1.5k`（`examples/rc_filter_closed_loop.py` 实测：`fc ≈ 1004.75 Hz`, `peaking_db ≈ 0.25 dB`，阻值比更均衡；不同搜索/权重下亦可命中 `R1=20k, R2=510` 得 `fc ≈ 998.9 Hz`, `peaking_db = 0.00 dB`，多组 E24 解均满足 `1000Hz ±5%` & `≤ 0.5 dB`）；真实写入 `100nF` 去耦电容至 `.esch2` 并复验 PASS |
| **`case3_mcu_pwm_adc`** | **MCU 20kHz PWM MOSFET 感性开关与 RC 吸收网络回写**<br>`2N7002` + `L1(10uH)` + `R_LOAD(50Ω)` + `C_PAR(1nF)` + `R_SENSE(10k)`/`C_ADC` | 20kHz PWM 感性关断尖峰振铃仿真、**真实 `.esch2` `rc_snubber`（`R_SNUB1`+`C_SNUB1`）拓扑回写**、重载复验过冲骤降 + STM32/ESP32 C99 固件协同 | `uv run pytest tests/test_benchmarks_e2e.py -k case3 -v` | `VDS` 关断振铃峰值 `≈ 26.2 V`（12V 母线过冲 `> 118%`，振铃 `≈ 1.53 MHz`） | 真实向 `.esch2` 写入 `47Ω + 10nF` RC 吸收网络并重载复验：`VDS` 峰值与过冲显著压降；自动生成 ADC 采样周期与 `QPD_ADC_FILTER_H` C99 代码 |
| **`case4_fault_tolerance`** | **复合异常容错压力板**<br>未知私有芯片 `U_UNKNOWN (MY_ASIC_9999)` + 电源地短路 + 悬空输出 | Tier-3 缺失模型识别、`fatal` 级 `POWER_GND_SHORT` & `FLOATING_PIN` 诊断与安全拒改 | `uv run pytest tests/test_benchmarks_e2e.py -k case4 -v` | 含未知芯片、VCC-GND 短路与 `U_UNKNOWN.OUT` 悬空 | `resolve_models()` 标记 `tier3_missing`；`diagnose_topology()` 报 `fatal` 且 `safe_to_auto_fix=False`；拓扑修补返回 `REFUSED (fatal)`，零误改 |
| **`case5_power_amp_adc`** | **20 器件多级工业子系统 + 已布线 `.epcb2`**<br>`AMS1117`+LC 12V→3.3V 电源级 + `LM358` 二阶 Sallen-Key LPF + MCU ADC 抗混叠前端 + `pcb/PCB1.epcb2` | `.epcb2` 铜线/过孔/层叠 RLC 寄生反标、Pre/Post-Layout 对比、蒙特卡洛量产良率与 Cpk、12-bit SAR ADC + C99 IIR 联合仿真、立创基础库 C 编号 BOM Diff | `uv run pytest tests/test_post_layout_yield_cosim.py -v` | 20 器件原理图 + 已布线 PCB（10 段铜线 + 11 过孔），默认 `R1/R2` 频响偏离目标且存在 252.7 mV ADC 纹波 | 反标 5 条关键网络寄生并输出 Pre/Post-Layout 对比与蒙特卡洛良率/Cpk；匹配立创基础库 `R1→C4184 (20k)`、`R2→C23191 (510)`；12-bit ADC + C99 IIR 将 252.7 mV 纹波抑制至 130.1 mV（**抑制 48.5%**） |

### v0.4 Pro 旗舰复杂压测集（Case 6～9：28～40 器件 + 2/4 层已布线 PCB + 真机立创工程）

在保留 Case 1～4 作为 9 厂商轻量化兼容基准的同时，项目新增 **4 套高复杂度旗舰压测工程**（清单见 [`benchmarks/cases_pro.yaml`](benchmarks/cases_pro.yaml)），覆盖工业开关电源、精密仪表放大、功率电机驱动与本机 JLCEDA Pro 真机建成的 28 器件立创工程：

| 案例 ID | 工程规模与真实硬件场景 | 配套 PCB 与核心验收能力 | 一键复现命令 | 调优/修补前 (Baseline) | 调优/修补后 (Expected & DeepSeek 实测) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`case6_buck_pdn_4layer`** | **38 器件 · 24V→5V 工业 Buck 开关电源 + EMI π 型滤波 + 环路补偿**<br>`LM2596` + `SS34` + EMI/输出 LC + 多支路负载 | **4 层 PDN `.epcb2`**（24 段铜线、16 过孔，含内层 `15/16`）<br>E24 反馈调优 + 4 层 PDN 后仿真 + 0603/1206 SOA 降额 + 立创 BOM Diff | `uv run pytest tests/test_pro_benchmarks.py -k case6 -v` | `VOUT_5V = 2.705 V`（**FAIL**，目标 `5.0V ±3%`） | E24 调优 `R_FB1: 1.2k → 3k`；`VOUT_5V ≈ 4.90 V`（**PASS**）；反标 4 层 PDN 寄生；DeepSeek 官方直连 **PASS (11t, 43.72s)** |
| **`case7_bridge_ina_adc`** | **35 器件 · 三运放惠斯通电桥精密采集前端 + ESD/TVS + 12-bit ADC**<br>`AMS1117-3.3` + `3×OP07` INA + `SMBJ5.0A` + `LM358` Sallen-Key | **2 层模拟/数字分地 `.epcb2`**（18 段铜线、12 过孔）<br>双参数耦合调优 + 蒙特卡洛良率/Cpk + 真实 `.tran` 12-bit SAR ADC/C99 协同 | `uv run pytest tests/test_pro_benchmarks.py -k case7 -v` | `fc = 592.9 Hz`、`peaking = 4.34 dB`（**FAIL**，目标 `500Hz ±5%` & `≤0.5dB`） | 联合调优 `R_F1(2.2k)`+`R_F2(43k)` 双指标 **PASS**（`fc=490.1 Hz`, `peaking=0.00 dB`）；蒙特卡洛良率与真实 `.tran` ADC/C99 纹波抑制通过；DeepSeek 官方直连 **PASS (7t, 64.12s)** |
| **`case8_hbridge_motor_drv`** | **40 器件 · 真桥式功率 MOSFET H 桥电机驱动 + 低侧电流采样放大 + 感性反冲**<br>`IRLZ44N` 低侧 + `AO3401` 高侧 PMOS（`R_MOT`+`L_MOT` 跨接 `SW_A ↔ SW_B`）+ `SS34` 续流 + `LM358` 采样运放 | **2 层大电流功率 `.epcb2`**（22 段宽铜线、14 过孔）<br>20kHz PWM 感性关断振铃 + B3 规范化 RC 吸收网络回写与边界约束 | `uv run pytest tests/test_pro_benchmarks.py -k case8 -v` | `SW_A` 关断尖峰 `24.90 V`（过冲 `108.4%` **FAIL**，目标 `≤50%`） | 写入 `R_SNUB1(47Ω)`+`C_SNUB1(10nF)`（无重复前缀），重载复验 `Vpeak=11.96 V`、过冲骤降至 `0.10%` **PASS**；DeepSeek 官方直连 **PASS (7t, 89.99s)** |
| **`case9_breath555_real_board`** | **28 真实立创器件 · 本机 JLCEDA Pro 真机建成 `BREATH-555` 改版闭环**<br>Type-C + `TP4056` + `NE555P` + `MMBT3904` + 4 路呼吸 LED | **真机 100% 实布 0-DRC `PCB1.epcb2`**（194 段铜线、2 过孔）<br>立创 EIA 料号解码 + `NE555` 瞬态振荡校验 + `.bak` 原子回写 | `uv run pytest tests/test_pro_benchmarks.py -k case9 -v` | `R4 = 15Ω` 致充电指示 LED 过流 `44.1 mA`（`V(CHG_LED_A) = 4.34 V` **FAIL**） | E24 调优 `R4: 15Ω → 330Ω`；`V(CHG_LED_A) = 2.301 V`（`8.2 mA` 安全 **PASS**）；DeepSeek 官方直连 **PASS (9t, 39.45s)** |

> **DeepSeek 官方直连旗舰压测归档（`v0.4.0`）**：完整 4/4（**100% PASS**，平均 8.5 轮、59.32s）脱敏轨迹与矩阵已归档至 [`benchmarks/results/v0.4.0/SUMMARY.md`](benchmarks/results/v0.4.0/SUMMARY.md) 与 [`benchmarks/results/v0.4.0/matrix.json`](benchmarks/results/v0.4.0/matrix.json)。

---

## 多模型兼容性验证指南

清平调内置 OpenAI 兼容协议与 Anthropic 原生协议双适配层，在 [`benchmarks/models.example.yaml`](benchmarks/models.example.yaml) 中预置 **12 家主流模型厂商官方直连配置模板**（OpenAI、Anthropic、Google Gemini、DeepSeek、通义千问 Qwen、智谱 GLM、月之暗面 Kimi、MiniMax、火山引擎豆包、xAI Grok、Mistral、本地 Ollama），并附带 OpenAI 兼容统一网关路由配置示例：

```bash
# 1. 复制配置模板（benchmarks/models.yaml 已加入 .gitignore，不会泄露密钥）
cp benchmarks/models.example.yaml benchmarks/models.yaml

# 2. 编辑 benchmarks/models.yaml，将待测厂商的 enabled 设为 true，并导出对应环境变量
export DEEPSEEK_API_KEY="sk-..."
export DASHSCOPE_API_KEY="sk-..."

# 3. 运行多厂商批量兼容测试（每个厂商×用例独立沙箱，自动脱敏归档 trace.json / result.json / SUMMARY.md）
uv run qpd bench \
  --models benchmarks/models.yaml \
  --cases benchmarks/cases.yaml \
  --out benchmarks/results
```

执行完成后，将在指定输出目录下自动生成 `SUMMARY.md`（包含 Pass Rate、平均轮次、平均耗时与可复现命令；仓库已归档版本见最新 200–385 器件真实大板 [`benchmarks/results/v0.9.0/SUMMARY.md`](benchmarks/results/v0.9.0/SUMMARY.md)、基础 4 案例 [`benchmarks/results/v0.4.2/SUMMARY.md`](benchmarks/results/v0.4.2/SUMMARY.md)、旗舰 Pro 集 [`benchmarks/results/v0.4.0/SUMMARY.md`](benchmarks/results/v0.4.0/SUMMARY.md) 与历史基线 [`benchmarks/results/v0.2.0/SUMMARY.md`](benchmarks/results/v0.2.0/SUMMARY.md)）。

![清平调多厂商实测通过率总览](docs/assets/multi_vendor_matrix.svg)

### 已归档的 11 厂商 × 200–385 器件真实开源大板实测矩阵（`v0.9.0` 最新压测批次 · `.epro2` 真实工程）

完整实测报告与 33 份全脱敏调用轨迹已归档至 [`benchmarks/results/v0.9.0/SUMMARY.md`](benchmarks/results/v0.9.0/SUMMARY.md) 与 [`benchmarks/results/v0.9.0/matrix.json`](benchmarks/results/v0.9.0/matrix.json)（**零预设/零 Mock**，全部 33 次均为真实 `.epro2` 大板 + 真实 `ngspice-47` 端到端闭环实跑）：
- **已实测唯一厂商数**：**11 家**（含 **2 家官方直连**：DeepSeek、字节豆包；以及 OpenAI、Google Gemini、通义千问 Qwen、月之暗面 Kimi、智谱 GLM、MiniMax、阶跃星辰 StepFun、腾讯混元、小米 MiMo）
- **全量 3/3 通过厂商数（同一厂商仅计一次）**：**10 / 11（90.9%）**
- **全量案例总通过率**：**32 / 33（97.0%）**（小米 `workbuddy/mimo-v2.6-pro` 在 385 器件 `XM_POWER_KIT` 上已成功完成 `audit_board` 与 `analyze_multidomain`，仅在后续长上下文汇总推理阶段触发单次 `ReadTimeout`，如实记录为 FAIL）

| 厂商 | 模型标识 | 接入通道 | HiFi 功放 (200 器件) | STM32G4 FOC (334 器件) | XM_POWER_KIT (385 器件) | 通过率 | 平均轮次 | 平均耗时 |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **DeepSeek** | `deepseek-chat` | 官方直连 (DeepSeek) | **PASS** (8t) | **PASS** (7t) | **PASS** (7t) | **3/3 (100%)** | 7.3 | 87.8s |
| **Volcengine (字节豆包)** | `doubao-seed-2-1-lite-260915` | 官方直连 (火山方舟) | **PASS** (6t) | **PASS** (6t) | **PASS** (5t) | **3/3 (100%)** | 5.7 | 101.3s |
| **OpenAI** | `dd/gpt-6.1-sol` | OpenAI 兼容网关 (本地统一路由) | **PASS** (6t) | **PASS** (14t) | **PASS** (9t) | **3/3 (100%)** | 9.7 | 346.2s |
| **Google (Gemini)** | `ai-studio/gemini-4-hydrogen` | OpenAI 兼容网关 (本地统一路由) | **PASS** (6t) | **PASS** (11t) | **PASS** (6t) | **3/3 (100%)** | 7.7 | 82.3s |
| **Alibaba (通义千问)** | `qwen-cn/qwen4-max` | OpenAI 兼容网关 (本地统一路由) | **PASS** (6t) | **PASS** (6t) | **PASS** (9t) | **3/3 (100%)** | 7.0 | 119.3s |
| **Moonshot (Kimi)** | `workbuddy/kimi-k3.1-pro` | OpenAI 兼容网关 (本地统一路由) | **PASS** (6t) | **PASS** (7t) | **PASS** (9t) | **3/3 (100%)** | 7.3 | 151.7s |
| **Zhipu (智谱 GLM)** | `workbuddy/glm-5.4` | OpenAI 兼容网关 (本地统一路由) | **PASS** (6t) | **PASS** (7t) | **PASS** (7t) | **3/3 (100%)** | 6.7 | 100.8s |
| **MiniMax** | `workbuddy/minimax-m4` | OpenAI 兼容网关 (本地统一路由) | **PASS** (9t) | **PASS** (9t) | **PASS** (7t) | **3/3 (100%)** | 8.3 | 94.5s |
| **StepFun (阶跃星辰)** | `workbuddy/step-5` | OpenAI 兼容网关 (本地统一路由) | **PASS** (6t) | **PASS** (8t) | **PASS** (14t) | **3/3 (100%)** | 9.3 | 99.3s |
| **Tencent (混元)** | `workbuddy/hy4std` | OpenAI 兼容网关 (本地统一路由) | **PASS** (6t) | **PASS** (6t) | **PASS** (9t) | **3/3 (100%)** | 7.0 | 126.6s |
| Xiaomi (MiMo) | `workbuddy/mimo-v2.6-pro` | OpenAI 兼容网关 (本地统一路由) | **PASS** (7t) | **PASS** (7t) | FAIL (0t, 超时) | 2/3 (66.7%) | 4.7 | 145.5s |

> **开源硬件测试板致谢与许可合规声明（仓库不随仓分发第三方 `.epro2` 源文件）**：
> - `星火计划-桌面HiFi功放`（200 器件，**CC BY 3.0**，立创开源硬件平台 OSHWHub）
> - `基于STM32G4的FOC电机驱动学习板 (AxDrive-L)`（334 器件，原作者 `disnox`，[`https://github.com/disnox/AxDr_L`](https://github.com/disnox/AxDr_L)，**GPL 3.0，商用禁止**）
> - `XM_POWER_KIT 数控电源+示波器+万用表+信号源四合一`（385 器件，6 层 PCB，**CC BY-NC-SA 4.0**，立创开源硬件平台 OSHWHub）

### 已归档的多厂商基础基准兼容矩阵（`v0.4.2` 批次 · Case 1–4 工业级案例）

完整实测报告与 44 份全脱敏调用轨迹已归档至 [`benchmarks/results/v0.4.2/SUMMARY.md`](benchmarks/results/v0.4.2/SUMMARY.md) 与 [`benchmarks/results/v0.4.2/matrix.json`](benchmarks/results/v0.4.2/matrix.json)（下表明确区分**官方直连**与**本地 OpenAI 兼容网关统一路由**通道，与 [`benchmarks/models.example.yaml`](benchmarks/models.example.yaml) 严格对应）：
- **最新版 `v0.4.2` 已实测唯一厂商数**：**11 家**（含 **2 家官方直连**：DeepSeek、字节豆包；以及 OpenAI、Google Gemini、月之暗面 Kimi、智谱 GLM、MiniMax、小米 MiMo、阶跃星辰 StepFun、腾讯混元、通义千问 Qwen）
- **全量 4/4 通过厂商数（同一厂商仅计一次）**：**10 / 11（90.9%）**
- **全量案例总通过率**：**43 / 44（97.7%）**（修复 B3 拓扑写回命名/边界及单边上界指标判定后，相较 `v0.2.0` 的 5/9 大幅提升至 **10/11 全绿**；历史基线记录仍完整保留于 [`benchmarks/results/v0.2.0/SUMMARY.md`](benchmarks/results/v0.2.0/SUMMARY.md)）

| 厂商 | 模型标识 | 接入通道 | Case 1 (LDO+寄生) | Case 2 (Sallen-Key) | Case 3 (MOSFET吸收) | Case 4 (故障拒改) | 通过率 | 平均轮次 | 平均耗时 |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **DeepSeek** | `deepseek-chat` | 官方直连 (DeepSeek) | **PASS** (10t) | **PASS** (8t) | **PASS** (6t) | **PASS** (4t) | **4/4 (100%)** | 7.0 | 41.8s |
| **OpenAI** | `dd/gpt-6.1-sol` | OpenAI 兼容网关 (本地统一路由) | **PASS** (13t) | **PASS** (9t) | **PASS** (7t) | **PASS** (5t) | **4/4 (100%)** | 8.5 | 171.3s |
| **Google (Gemini)** | `ai-studio/gemini-4-hydrogen` | OpenAI 兼容网关 (本地统一路由) | **PASS** (10t) | **PASS** (7t) | **PASS** (8t) | **PASS** (4t) | **4/4 (100%)** | 7.2 | 68.1s |
| **Moonshot (Kimi)** | `workbuddy/kimi-k3.1-pro` | OpenAI 兼容网关 (本地统一路由) | **PASS** (9t) | **PASS** (8t) | **PASS** (9t) | **PASS** (4t) | **4/4 (100%)** | 7.5 | 106.6s |
| **Zhipu (智谱 GLM)** | `workbuddy/glm-5.4` | OpenAI 兼容网关 (本地统一路由) | **PASS** (14t) | **PASS** (9t) | **PASS** (13t) | **PASS** (4t) | **4/4 (100%)** | 10.0 | 135.1s |
| **MiniMax** | `workbuddy/minimax-m4` | OpenAI 兼容网关 (本地统一路由) | **PASS** (12t) | **PASS** (9t) | **PASS** (8t) | **PASS** (4t) | **4/4 (100%)** | 8.2 | 67.6s |
| **Xiaomi (MiMo)** | `workbuddy/mimo-v2.6-pro` | OpenAI 兼容网关 (本地统一路由) | **PASS** (7t) | **PASS** (7t) | **PASS** (6t) | **PASS** (4t) | **4/4 (100%)** | 6.0 | 93.9s |
| **StepFun (阶跃星辰)** | `workbuddy/step-5` | OpenAI 兼容网关 (本地统一路由) | **PASS** (10t) | **PASS** (11t) | **PASS** (10t) | **PASS** (4t) | **4/4 (100%)** | 8.8 | 70.9s |
| **Tencent (混元)** | `workbuddy/hy4std` | OpenAI 兼容网关 (本地统一路由) | **PASS** (11t) | **PASS** (11t) | **PASS** (10t) | **PASS** (4t) | **4/4 (100%)** | 9.0 | 213.0s |
| **Alibaba (通义千问)** | `qwen-cn/qwen4-max` | OpenAI 兼容网关 (本地统一路由) | **PASS** (10t) | **PASS** (7t) | **PASS** (6t) | **PASS** (4t) | **4/4 (100%)** | 6.8 | 70.0s |
| Volcengine (字节豆包) | `doubao-seed-2-1-lite-260915` | 官方直连 (火山方舟) | **PASS** (11t) | **PASS** (7t) | FAIL (0t, 超时) | **PASS** (4t) | 3/4 (75%) | 5.5 | 99.0s |

---

## MCP Server (`qpd-mcp`) 与 Agent Skill 接入

### 接入任意支持 MCP 的客户端（Antigravity / Claude Code / Trae / Cursor）

在客户端的 MCP 配置文件中加入如下条目（以 `uv` 运行）：

```json
{
  "mcpServers": {
    "qingpingdiao": {
      "command": "uv",
      "args": ["--directory", "/path/to/qingpingdiao", "run", "qpd-mcp"]
    }
  }
}
```

暴露的标准 MCP 工具集（17 个闭环工具）：
- `check_environment` · `audit_board` · `inspect_eprj3` · `resolve_spice_models` · `run_circuit_simulation`
- `diagnose_root_cause` · `optimize_circuit` · `apply_eco_and_verify` · `apply_topology_patch_and_verify` · `analyze_post_layout_and_yield` · `generate_diagnostic_report`
- `analyze_multidomain` · `export_firmware_cal_and_bom` · `analyze_loop_stability_tool` · `import_spice_model` · `synthesize_spice_model` · `diff_projects_tool`

### 配合 Agent Skill 使用

将仓库中的标准 Agent Skill [`skills/qingpingdiao/SKILL.md`](skills/qingpingdiao/SKILL.md) 注册到 Claude Code / Cursor / Codex / OpenCode / Antigravity 技能目录，即可让任意 AI 编程助手遵循环境自检、全板主动审计、大板子电路提取、真实仿真与原子 ECO 闭环规范工作。

---

## 目标验收表（竞赛评审标准 1-to-1 映射）

| 评审维度 | 核心模块与实现路径 | 可复现验证命令 | 实测验收指标（v1.2.0） |
| :--- | :--- | :--- | :--- |
| **1. 嘉立创 EDA 双通道深度接入与双向 ECO 闭环** | 离线通道：`src/qingpingdiao/eda/epro2_parser.py`（`.epro2`/`.epru` `DEVICE` & `FOOTPRINT` 解析 + `PCB PAD_NET` 跨页连通性重建）、`src/qingpingdiao/eda/epro2_writer.py`（`.epro2` 原生原子参数回写 + `.epro2.bak` + 往返校验）、`src/qingpingdiao/eda/eprj3_parser.py`、`src/qingpingdiao/eda/eprj3_writer.py`、`src/qingpingdiao/eda/eprj3_topology_writer.py`、`src/qingpingdiao/eda/netlist_diff.py`（注：`.epro2` 支持原生解析/子电路/仿真/原子参数回写/HTML+SVG 报告，拓扑新增回写面向 `.eprj3`/`.esch2`）<br>在线通道：`src/qingpingdiao/eda/cli_client.py` + `src/qingpingdiao/eda/detector.py`（`lceda-pro` Headless CLI：`format validate`、`SCH_Drc`、官方 `sch_SimulationEngine.pushData` 与 `sch_ManufactureData.getSimulationNetlistFile('Ngspice')`、清平调 `EdaCliClient.add_schematic_component_and_wires` 封装官方 `SCH_Source*`/`sch_*` API），离线优雅降级 | `uv run qpd inspect benchmarks/case1_power_regulator/case1_power_regulator.eprj3`<br>`uv run pytest tests/test_eprj3.py tests/test_topo_writeback.py tests/test_eda_cli.py tests/test_b1_native_sim.py tests/test_b3_snubber_bounds.py -v` | 9 套工业级案例（5 套基础基准 + 4 套 Pro 旗舰压测集）`.eprj3` 工程与 `.epro2`/`.epru` V3 归档 100% 解析；`.epro2` 与 `.eprj3` 原子参数 ECO 与拓扑回写落盘后二次重载复验 **PASS**；`lceda-pro` 4.1.126 原生 `pushData` 4 类事件实机通过，网表比对 100% 一致，离线降级全覆盖 |
| **2. 内置 SPICE 仿真内核、大板收敛攻克与 Tier-0 持久化模型库** | `src/qingpingdiao/spice/provisioner.py`、`src/qingpingdiao/spice/runner.py`（自适应收敛重试 + `1G` 节点泄放 + 确定性磁盘缓存 `cache.py`）、`src/qingpingdiao/spice/subcircuit.py`（`extract_analog_subcircuit` BFS 385 器件大板隔离含 `INA226`/`ADS1115` 等数字芯片）、`src/qingpingdiao/spice/model_registry.py`（Tier-0 `.qpd_models/` 厂商 `.lib` 导入 + Datasheet `.subckt` 合成）、`src/qingpingdiao/spice/parasitics.py`、`src/qingpingdiao/spice/models.py`、`src/qingpingdiao/spice/convergence.py` | `uv run qpd setup-ngspice`<br>`uv run pytest tests/test_spice_runner.py tests/test_spice_models.py tests/test_parasitics_and_opt.py tests/test_sim_cache.py -v` | 内置 `ngspice-47`；支持 `.op` / `.dc` / `.ac` / `.tran` / 三温（`-40/25/85°C`）/ 蒙特卡洛与确定性磁盘缓存；385 器件复杂大板收敛攻克（SOT-23-5 `OPAMP_5PIN` + `INA226` 数字隔离 + 自适应收敛）；Tier-0 持久化 `.lib` 导入与 Datasheet 合成优先命中；国巨/厚声/风华 `FRH`/`FTC`/`mR` MPN 解码 + 离线 BOM CSV 增强（`bom_enrichment.py`） |
| **3. 根因定位、极限边界搜寻与参数/拓扑自动调优** | `src/qingpingdiao/analysis/root_cause.py`（Tornado 灵敏度 + 灵敏度引导反向极值分析 `EVA_Worst_Low` / `EVA_Worst_High` + 温度/容差/轻重载极限 Corner）、`src/qingpingdiao/analysis/optimizer.py`（LHS + Powell + E12/E24/E96 联合寻优 + `check_soa_derating` 0402/0603/0805 SOA 降额）、`src/qingpingdiao/analysis/topology.py`（`fatal` 安全拒改） | `uv run pytest tests/test_diagnosis_opt.py tests/test_topology_embedded.py tests/test_benchmarks_e2e.py -v` | Case 1 `VOUT: 1.319V → ~1.96V`（误差 `<2%`）；Case 2 耦合调优 `R1+R2` 同时命中 `fc=1000Hz±5%` & `peaking≤0.5dB` 并回写 `100nF` 去耦电容；Case 3 写入 `47Ω+10nF` RC 吸收网络使 `VDS` 过冲骤降 `>35%`；Case 4 检出 `tier3_missing` + `POWER_GND_SHORT`/`FLOATING_PIN` 并严格拒改；支持 `EVA_Worst_Low` / `EVA_Worst_High` 最坏容差极值评估 |
| **4. 嵌入式软硬件协同、多物理域/稳定性/改版对比与可复现交付物** | `src/qingpingdiao/analysis/project_diff.py`（`qpd diff` 改版前后器件/拓扑/PCB/仿真全维度对比 + 高亮 SVG 中文报告）、`src/qingpingdiao/analysis/stability.py`（经典 `1GH/1TF` AC 断环环路稳定性开环波特图 + PM/GM + 中文补偿建议）、`src/qingpingdiao/analysis/multidomain/`（电源域分区热-电结温 $T_j$ + 多轨 PDN 阻抗 $Z(f)$ 叠加 + 自动开关节点 EMI FFT 三合一中文报告）、`src/qingpingdiao/analysis/firmware_cal.py`（硬件改参自动生成 `board_cal_patch.h` 校准头文件）、`src/qingpingdiao/analysis/audit/`、`src/qingpingdiao/analysis/topology_svg.py`、`src/qingpingdiao/analysis/embedded.py`、`src/qingpingdiao/analysis/reporting/` | `uv run qpd stability benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3 --html stability_case2.html`<br>`uv run qpd multidomain benchmarks/case1_power_regulator/case1_power_regulator.eprj3 --ambient-c 85 --html multidomain_case1.html`<br>`uv run pytest tests/test_report.py tests/test_post_layout_yield_cosim.py tests/test_partitioned_thermal.py -v` | 零配置全板审计、多物理域分区热/多轨 PDN/EMI、`1GH/1TF` AC 断环稳定性与 `qpd diff` 改版对比 100% 基于真实 `ngspice`（零预设/零 Mock）；自动生成可编译 `board_cal_patch.h` 与 `QPD_ADC_FILTER_H`；实测 12-bit ADC + C99 IIR 联合仿真将 252.7 mV 纹波抑制至 130.1 mV（**抑制 48.5%**）；单文件离线中文 HTML+SVG 零 CDN 交付 |
| **5. PCB 后仿真、蒙特卡洛良率与立创基础库闭环（v0.9.0）** | `src/qingpingdiao/eda/epcb2_parser.py`（`.epcb2` 铜线/过孔/层叠 RLC 提取）、`src/qingpingdiao/analysis/post_layout.py`（PCB 寄生反标与改版建议）、`src/qingpingdiao/analysis/root_cause.py`（`run_monte_carlo_yield` 良率/Cpk）、`src/qingpingdiao/eda/lcsc_catalog.py`（立创 SMT 基础库 Basic Parts 优先选型 + `export_lcsc_bom_eco_csv` 嘉立创 BOM ECO CSV 导出）、`benchmarks/case5_power_amp_adc/`（20 器件多级子系统 + 已布线 `.epcb2`） | `uv run qpd post-layout benchmarks/case5_power_amp_adc/case5_power_amp_adc.eprj3 --mc-runs 25`<br>`uv run pytest tests/test_post_layout_yield_cosim.py -v` | 20 器件多级子系统实跑：提取 10 段铜线 + 11 过孔并反标 5 条关键网络；输出蒙特卡洛良率直方图与 Cpk；优先匹配立创 SMT 基础库（免换料费）并支持 `utf-8-sig` BOM ECO CSV 导出；MCP 扩展至 **17 个闭环工具** |
| **6. “一核多端”架构、JLCEDA `.eext` 插件与多模型高兼容批测** | `src/qingpingdiao/mcp_server.py`（`FastMCP` **17 个闭环工具** + 按工程路径隔离的会话缓存）、`skills/qingpingdiao/SKILL.md`（标准 Agent Skill）、`extensions/jlceda-qingpingdiao/` + `src/qingpingdiao/eda/ext_server.py`（JLCEDA Pro `.eext` 菜单栏插件含「一键应用已验证改参」+ `127.0.0.1:49630` 本地安全桥接守护 `qpd serve-ext --token`）、`src/qingpingdiao/cli/`（`qpd`）、`src/qingpingdiao/agent/orchestrator.py`、`src/qingpingdiao/agent/benchmark.py` | `uv run qpd bench --models benchmarks/models.yaml --cases benchmarks/cases.yaml --out runs/bench_repro`<br>`uv run pytest tests/test_agent_orchestrator.py tests/test_benchmark.py tests/test_smoke.py -v` | 实测 `v0.9.0` **11 家唯一厂商 × 200–385 器件真实大板**：**10/11 全绿（90.9%）**，总通过率 **32/33（97.0%）**（归档于 `benchmarks/results/v0.9.0/`）；同步保留 `v0.4.2` 基础 4 案例 **10/11 全绿、43/44（97.7%）**（归档于 `benchmarks/results/v0.4.2/`）；JLCEDA Pro `.eext` 扩展一键打包与本地桥接验证通过 |
| **7. 工程质量、旗舰复杂压测与一键复现保障** | 全量自动化测试（`tests/` 含 `tests/test_pro_benchmarks.py`、`tests/test_partitioned_thermal.py`、`tests/test_bom_enrichment.py`、`tests/test_sim_cache.py`、`tests/test_epro2_coords.py`、`tests/test_stability_large_boards.py`）+ 旗舰压测清单（`benchmarks/cases_pro.yaml`）+ 旗舰实测归档（`benchmarks/results/v0.4.0/SUMMARY.md`）+ 便携式闭环脚本（`examples/rc_filter_closed_loop.py`）+ 静态代码与类型检查（`ruff` + `mypy` + `pytest-cov`） | `uv run pytest -v --cov=qingpingdiao`<br>`uv run ruff check src tests examples extensions`<br>`uv run python examples/rc_filter_closed_loop.py` | 全量 **665 项**单测与 9 套案例 E2E 回归 **100% PASS（覆盖率 87%）**；DeepSeek 官方直连旗舰集 Case 6～9 **4/4 (100% PASS)**；`FOC`/`HiFi`/`XM_POWER_KIT` 三块 200–385 器件真实大板全板体检、分区热/多轨 PDN 与 AC 环路稳定性全部 PASS；`ruff` 与核心模块 `mypy` 零告警 |

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
