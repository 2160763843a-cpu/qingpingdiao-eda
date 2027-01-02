# 原生仿真引擎实机验证、边界透明说明与写安全机制

本文档汇总清平调（QingPingDiao `v1.2.10`）在 **嘉立创EDA专业版（JLCEDA Pro 4.1.126.e878aa07）+ 内置 `ngspice-47`** 上的实机验证证据、官方 API 边界实测记录、网表拓扑等价性交叉校验，以及离线/在线并发写安全与防损机制。

---

## 一、实机环境自检（`uv run qpd doctor`）

在本地安装 **嘉立创EDA专业版 `4.1.126.e878aa07`** 与内置 **`ngspice-47`** 的 Windows 环境中，`uv run qpd doctor` 实测输出如下（`lceda-pro doctor` 同步确认 `connected: true`、`bridgeVersion: "4.1.126.e878aa07"`、`versionMatch: true`）：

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

---

## 二、JLCEDA Pro 4.1.126 官方仿真 API 实测边界（零夸大声明）

- **`eda.sch_SimulationEngine.pushData(eventType, props)` — 实机验证 PASS**：
  - 经 `doc api SCH_SimulationEngine pushData` 与实机 Headless 会话验证，官方全部 4 种 `ESCH_SpiceSimulationEnginePushEventType` 事件（`SIMULATION_RESULT`、`VALIDATION_RESULT`、`LOG_RESULT`、`ERROR_RESULT`）均在 JLCEDA Pro `4.1.126.e878aa07` 上同步零报错执行（`isAsync: false`，返回 `void`），通过 `EdaCliClient.push_simulation_result(...)` 与 `build_simulation_result_payload(...)` 直接对接。
- **`eda.sch_ManufactureData.getSimulationNetlistFile(fileName?, netlistType?)` — 接口存在，带画布前置条件说明**：
  - 经 `doc api` 与实机探测确认该函数在 `4.1.126.e878aa07` 中存在且可调用（支持 `ESCH_SimulationNetlistType.NGSPICE = 'Ngspice'`，可见性 `beta`）。
  - **实测前置条件**：`getSimulationNetlistFile` 依赖已打开且激活的原理图画布页签；在无人值守纯 Headless CLI 模式下打开本地 `.eprj3` 目录且未登录激活画布时，`dmt_Project.getReadyState()` 保持 `"notLoaded"`，该 API 返回 `undefined`。因此清平调在 GUI 激活画布场景下通过 `export_simulation_netlist(..., open_first_schematic=True)` 调用官方网表导出，在纯 Headless/CI 无画布场景下自动无感回退至离线 `.esch2` 解析 + `ngspice-47` 引擎，确保 100% 可复现。
- **`eda.sys_FileManager.getProjectFile()` & `eda.sch_PrimitiveComponent.modify()` — `.eext` 真机验证 PASS**：
  - `.eext` 插件通过 `eda.sys_FileManager.getProjectFile()` 免输路径自动抓取当前打开工程快照，流式上传（支持 `Transfer-Encoding: chunked`）至本地回环桥接 `127.0.0.1:49630`；
  - 原理图画布 **「一键应用改参并对比」** 通过 `eda.sch_PrimitiveComponent.modify` 实现多图页双轨 `name`/`Value` 无损写回（支持原生 `Ctrl+Z` 撤销），并在写回前后自动采集快照运行真实 `ngspice` 对比报告。
- **官方 API 与清平调封装方法区分**：
  - `EdaCliClient.add_schematic_component_and_wires` 与 `update_component_attribute` 均为**清平调自定义封装方法**（底层编排官方 `eda.sch_SourcePrimitiveComponent.*`、`eda.sch_SourcePrimitiveWire.*`、`eda.sch_SourceDocument.waitForPersistReady` 与 `eda.sch_Document.waitForAllDocsConsistent` API），非嘉立创原生 API 名称。

---

## 三、拓扑等价性交叉校验与可复现 `.cir` 物证

> **透明说明**：由于纯 Headless CLI 模式下 `getSimulationNetlistFile` 需 GUI 激活画布（见上节），下表为 Headless 环境下使用 [`src/qingpingdiao/eda/netlist_diff.py`](../src/qingpingdiao/eda/netlist_diff.py) 对 **离线 `.esch2` 解析拓扑 vs `NgspiceRunner.build_netlist(include_parasitics=True)` 生成网表** 的实测交叉校验。默认 `collapse_parasitics=True` 会自动折叠清平调主动注入的 4 个预期串联寄生元件（`R_DCR_L1`, `R_ESR_C1`, `R_ESR_C3`, `R_ESR_C_OUT`）并还原原理图拓扑节点（若传 `collapse_parasitics=False` 则严格列出这 4 个预期寄生差异）：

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

- **可复现 SPICE `.cir` 网表物证归档**：Case 5～9 实跑产出的完整 `.cir` 网表已入仓归档至 [`benchmarks/results/v0.4.0/netlists/`](../benchmarks/results/v0.4.0/netlists/)，可直接用任意 `ngspice` 独立运行复现。

---

## 四、并发写安全、本地桥接加固与防损机制

清平调对 `.epro2` / `.eprj3` / `.esch2` 工程的所有离线参数 ECO 与拓扑回写操作，以及本地 `.eext` 桥接守护服务均内建多层防损与安全防护：

1. **默认严格只读 + 首次修改保留原始快照（`.epro2.bak` / `.esch2.bak`）**：
   - `qpd audit` / MCP `audit_board` 默认 `auto_fix=False`，绝不改动原始工程文件。
   - `apply_parameter_updates`（[`src/qingpingdiao/eda/eprj3_writer.py`](../src/qingpingdiao/eda/eprj3_writer.py)，对 `.epro2` 自动路由至 [`src/qingpingdiao/eda/epro2_writer.py`](../src/qingpingdiao/eda/epro2_writer.py)）与 `apply_topology_patch_to_esch2`（[`src/qingpingdiao/eda/eprj3_topology_writer.py`](../src/qingpingdiao/eda/eprj3_topology_writer.py)）默认启用备份。
   - 仅当同目录 `<project>.epro2.bak` / `<sheet>.esch2.bak` 尚不存在时创建，确保多步连续调优不会覆盖最初的未修改工程快照，并在返回结果中明确记录备份路径。
2. **原子临时文件替换（零半写损坏）**：
   - 所有 `.epro2` / `.esch2` 落盘均经由原子写入：**同目录创建 `.tmp` 临时文件 → `flush` + `os.fsync` 落盘 → `os.replace` 原子替换目标文件**；写入异常时自动清理 `.tmp`，避免断电或中断导致原理图截断损坏。
   - `.epro2` 写回逐字节保留未改动的 `project2.json`、PCB 与 UUID，并在落盘后执行 `parse_epro2_archive` 往返校验。
3. **致命故障严格拒改与在线协同**：
   - 当检测到电源-地短路（`POWER_GND_SHORT`）或未标注 `NC` 的悬空引脚（`FLOATING_PIN`）等 `fatal` 级故障时，拓扑修补强制返回 `safe_to_auto_fix=False` 拒绝自动写入。
   - 若正在 JLCEDA Pro GUI 中打开同一工程，建议通过插件「一键应用改参并对比」在画布内无损写回（支持 `Ctrl+Z`），或在离线 ECO 后重新打开工程。
4. **本地 `.eext` 桥接安全加固（`qpd serve-ext`）**：
   - 仅允许绑定本机回环地址（`127.0.0.1` / `localhost`），拒绝对外网暴露；
   - 强制校验 `Host` 头回环白名单（防 DNS 重绑定）、`Origin` 来源校验（拦截第三方网页跨域调用）与 `project_path` 合法工程后缀白名单；
   - 支持 `--token auto|<secret>` 可选常量时间令牌鉴权，且未通过真实 `ngspice` 验证的改参提案会被服务端拒绝写回。

---

## 五、格式与物理模型边界透明说明

| 维度 | 当前能力与工程边界说明 |
| :--- | :--- |
| **零预设 / 零 Mock 红线** | 所有诊断、风险排序、结温与波形均来自真实解析工程与真实 `ngspice` 仿真；热分析未收敛或无发热数据时如实标记 `N/A（未收敛 / 无数据）`；无法解析阻容感的无源器件显式跳过并记录于 `skipped_unparsed`（绝不静默猜值）。 |
| **`.epro2` / `.epru` vs `.eprj3` / `.esch2`** | `.epro2`/`.epru`（含无 PCB 纯原理图工程）原生支持跨页解析、子电路提取、真实仿真、**原子参数 ECO 回写**、HTML+SVG 报告交付，以及新增器件/改线的**「`.epro2` 拓扑整改指引卡」**（输出推荐位号、立创基础库料号、目标网络与画布高亮定位步骤）；直接写入新器件与导线的**自动拓扑修补回写**（`rc_snubber`/`decoupling_cap` 等）面向 `.eprj3` / `.esch2` 工程。 |
| **行为级电源宏模型** | 内置 `LM2596` 与 `TP4056` 为**稳态/平均化行为级宏模型**（面向 DC 反馈环路调优与 PDN 压降分析，不包含高频开关纹波或完整 CC/CV 充电曲线）；需要器件级高频瞬态时可通过 `qpd model-import` 导入厂商 `.lib`/`.sub` 至 Tier-0 持久化模型库。 |
| **`.epcb2` 后仿真模型** | 采用基于真实铜线几何与过孔参数提取的关键网络**集总 RLC 寄生反标模型**（非 3D 全波电磁场求解）。 |
| **SOA 未知封装处理** | 无法映射到已知标准 SMD/插件热阻表的封装在 SOA / 热核查中如实报告 `WARN` 并采用保守热阻提示核查，绝不静默判 `PASS`。 |
