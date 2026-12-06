# 清平调 · QingPingDiao

`#嘉立创EDA AI生态热身赛`

> **清**（清纹波、清噪声、清收敛异常）· **平**（平频响、平瞬态、平热与 SOA 应力）· **调**（参数与拓扑自动调优双向闭环）

面向 **嘉立创EDA专业版（JLCEDA Pro 4.1.118+）** 的 AI 驱动电路仿真、极限边界根因定位与参数/拓扑自动调优 Agent。支持纯离线 `.eprj3`/`.esch2` 工程解析与外科手术式 ECO 回写，以及 `lceda-pro` Headless CLI 在线桥接，开箱内置 `ngspice-47` 仿真内核与多模型兼容批测引擎。

---

## 系统架构（一核双端）

```mermaid
flowchart TB
    subgraph Clients["双端接入层"]
        MCP["MCP Server (qpd-mcp)\nAntigravity / Claude Code / Trae / 嘉立创 Agent"]
        SKILL["Agent Skill\nskills/qingpingdiao/SKILL.md"]
        CLI["独立 CLI (qpd)\ninspect / sim / tune / run / bench"]
    end

    subgraph Core["清平调核心引擎 (src/qingpingdiao)"]
        ORCH["模型无关 Agent 编排器\nOpenAI & Anthropic 双协议 + 10+ 厂商批测"]
        EDA["双通道 JLCEDA 接入层\n离线 .eprj3/.esch2 解析与 ECO 回写\n+ lceda-pro Headless CLI 桥接"]
        SPICE["内置 ngspice 仿真内核\n三级模型补全 + 多级收敛自愈\nOP / TRAN / AC / 温漂 / 蒙特卡洛"]
        ANALYSIS["工程分析与优化引擎\nTornado 灵敏度 · 极限 Corner 搜寻\nE12/E24/E96 对齐 · SOA 降额\n拓扑修补 · 嵌入式协同 · 离线 HTML 报告"]
    end

    MCP --> Core
    SKILL --> MCP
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

1. **双通道深度接入嘉立创 EDA**：
   - **离线通道**：纯 Python 精确解析与外科手术式回写 `.eprj3` / `.esch2` 工程（`eprj3_parser.py` / `eprj3_writer.py` / `eprj3_topology_writer.py`），保留原理图坐标、属性与网络，无需 GUI 即可在 CI/跨平台环境 100% 复现。
   - **在线 CLI 通道**：自动探测并驱动 `lceda-pro` Headless CLI（`EdaCliClient` 支持 `format validate` 格式校验、`SCH_Drc` 电气规则检查、`add_schematic_component_and_wires` 实时原理图器件/导线写入与 `getSimulationNetlistFile('Ngspice')`），CLI 离线或不可用时自动无感降级至离线 `.esch2` 通道。
2. **开箱即用的内置 `ngspice` 仿真内核、真实寄生建模与收敛自愈（v0.2）**：
   - 支持 `qpd setup-ngspice` 一键配置官方稳定版 `ngspice-47`，支持 `.op` / `.tran` / `.ac` / 极限温度扫描（`-40°C / 25°C / 85°C`）/ 蒙特卡洛容差分析 / 嵌入式混合信号激励。
   - **真实无源寄生参数建模（`parasitics.py`）**：按封装与容值自动注入电容 ESR（MLCC `~0.02Ω`、大容量电解电容 `~0.15Ω`）与功率电感 DCR（`~0.05Ω`），真实还原电源纹波与阻尼特性，支持 `include_parasitics` 一键开关对比。
   - 内置**三级 SPICE 模型补全**（Tier-1 标准库 → Tier-2 参数化行为级宏模型并标注置信度 → Tier-3 缺失安全告警）与多级不收敛自动自愈引擎（GMIN stepping / source stepping / UIC / gear 积分回退）。
3. **两阶段耦合多参数优化与真实原理图拓扑回写（v0.2）**：
   - **两阶段混合多参数耦合优化器（LHS + Powell + E12/E24/E96 离散联合寻优）**：Stage 1 在对数空间执行确定性拉丁超立方多起点搜索与 Powell 多目标优化；Stage 2 在 E12/E24/E96 邻域联合网格/坐标精修并校验 0402/0603/0805 SOA 降额，选出安全裕度最高的真实可采购器件组合。
   - **真实原理图级拓扑回写（`eprj3_topology_writer.py`）**：支持向 `.esch2` 自动寻位（无重叠 10-grid 槽位）插入真实器件、符号库、导线与网络标签（`decoupling_cap` 去耦电容、`rc_snubber` 吸收网络、`bias_divider` 偏置分压、`series_damping` 串联阻尼），并支持 `lceda-pro` 在线 CLI 写回；对电源-地短路与悬空引脚等 `fatal` 故障严格执行**安全拒改（`safe_to_auto_fix=False`）**。
   - **嵌入式/混合信号激励协同**：支持 MCU PWM / 阶跃负载瞬态激励，根据调优后的前端阻抗自动反推 STM32/ESP32 ADC 采样周期、IIR/滑动平均系数并生成可直接粘贴的 C99 头文件。
   - **单文件离线交互式 HTML 诊断报告**：内嵌调优前后波形叠加、Tornado 灵敏度排序、SOA 降额表、ECO 变更记录与固件代码片段，零外部 CDN 依赖。
4. **“一核双端”多模型高兼容架构**：
   - 底层封装为标准 **MCP Server (`qpd-mcp`) + Agent Skill (`skills/qingpingdiao/SKILL.md`)**，同时自带独立 CLI (`qpd`) 与多模型批测运行器 (`qpd bench`)。

---

## 快速开始

### 1. 安装依赖与环境初始化

```bash
# 安装项目与开发依赖（推荐 uv，Python 3.11+）
uv sync --extra dev

# 自动检测或下载配置内置 ngspice 仿真内核
uv run qpd setup-ngspice

# 自检本地 JLCEDA Pro CLI 与 ngspice 状态
uv run qpd doctor
```

### 2. 核心 CLI 工作流

```bash
# ① 离线解析 .eprj3 原理图（输出器件表、电气网络与静态规则检查）
uv run qpd inspect benchmarks/case1_power_regulator/case1_power_regulator.eprj3

# ② 运行 SPICE 仿真（支持 op / tran / ac / temp_sweep / monte_carlo）
uv run qpd sim benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3 --type ac

# ③ 一键根因定位 + E24 标准件调优 + ECO 回写 + 离线 HTML 诊断报告
uv run qpd tune benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3 \
  --target-fc 1000 --tunable R1 --series E24 --report report_case2.html

# ④ 使用任意大模型运行端到端 AI Agent 编排闭环
uv run qpd run benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3 \
  --goal "将 VOUT -3dB 截止频率调优至 1000Hz (±5%) 并生成诊断报告" \
  --provider deepseek --models benchmarks/models.yaml --report report_agent.html

# ⑤ 运行多厂商模型兼容性批测（加 --dry-run 可跳过真实 LLM 请求校验管线）
uv run qpd bench \
  --models benchmarks/models.example.yaml \
  --cases benchmarks/cases.yaml \
  --out benchmarks/results_dry_run --dry-run
```

### 3. 运行全量单元测试与 E2E 回归测试

```bash
uv run pytest -v
uv run ruff check src tests
```

---

## 4 个工业级可运行测试案例说明表（v0.2）

项目在 `benchmarks/` 目录下内置 4 套开箱即用的工业级标准嘉立创 `.eprj3` 黄金标杆工程（清单见 [`benchmarks/cases.yaml`](benchmarks/cases.yaml)），所有器件均具备清晰 `POLY` 外框可在 JLCEDA Pro GUI 中直接打开渲染，全面覆盖电源寄生建模、二阶耦合有源滤波、MOSFET 感性开关吸收网络回写与异常容错四大典型场景：

| 案例 ID | 工业级场景与核心器件 | v0.2 验证重点 | 一键复现命令 | 调优/修补前 (Baseline) | 调优/修补后 (Expected) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`case1_power_regulator`** | **含真实 LC + ESR/DCR 寄生的稳压电源级**<br>`AMS1117-3.3` + `L1(22uH, DCR)` + `C_OUT(100uF, ESR)` + `R_LOAD(100Ω)` + `R1(1.5k)`/`R2(1k)` | 真实电容 ESR / 电感 DCR 寄生注入、OP 稳态、0603/0805 SOA 降额、`-40/25/85°C` 三温扫描、E24 调优与 ECO 回写 | `uv run pytest tests/test_benchmarks_e2e.py -k case1 -v` | `VOUT = 1.319 V` (**FAIL**, 目标 `2.0V ±3%`)；网表自动注入 `R_DCR_L1` 与 `R_ESR_C_OUT` | E24 调优 `R1: 1.5k → 680`；`VOUT ≈ 1.96 V` (**PASS**, 误差 `<2%`)；SOA 与三温扫描 PASS；ECO 落盘复验 PASS |
| **`case2_opamp_filter`** | **二阶 Sallen-Key 有源低通滤波器**<br>`LM358` + `R1(10k)`/`R2(10k)` + `C1(100nF)`/`C2(10nF)`（缺 `VCC` 去耦电容） | **两阶段耦合多参数优化（`R1`+`R2`）** 同时满足截止频率与通带峰化约束 + **真实 `.esch2` 去耦电容拓扑回写** + Tornado & 蒙特卡洛 | `uv run pytest tests/test_benchmarks_e2e.py -k case2 -v` | `fc ≈ 595 Hz` (**FAIL**, 目标 `1000Hz ±5%`)；`peaking_db ≈ 4.43 dB` (**FAIL**, 上限 `≤ 0.5 dB`)；检出 `MISSING_DECOUPLING` | LHS+Powell+E24 联合调优 `R1`+`R2` 同时命中 `fc = 1000Hz ±5%` 与 `peaking_db ≤ 0.5 dB`；真实写入 `100nF` 去耦电容至 `.esch2` 并复验 PASS |
| **`case3_mcu_pwm_adc`** | **MCU 20kHz PWM MOSFET 感性开关与 RC 吸收网络回写**<br>`2N7002` + `L1(10uH)` + `R_LOAD(50Ω)` + `C_PAR(1nF)` + `R_SENSE(10k)`/`C_ADC` | 20kHz PWM 感性关断尖峰振铃仿真、**真实 `.esch2` `rc_snubber`（`R_SNUB1`+`C_SNUB1`）拓扑回写**、重载复验过冲骤降 + STM32/ESP32 C99 固件协同 | `uv run pytest tests/test_benchmarks_e2e.py -k case3 -v` | `VDS` 关断振铃峰值 `≈ 26.2 V`（12V 母线过冲 `> 118%`，振铃 `≈ 1.53 MHz`） | 真实向 `.esch2` 写入 `47Ω + 10nF` RC 吸收网络并重载复验：`VDS` 峰值与过冲显著压降；自动生成 ADC 采样周期与 `QPD_ADC_FILTER_H` C99 代码 |
| **`case4_fault_tolerance`** | **复合异常容错压力板**<br>未知私有芯片 `U_UNKNOWN (MY_ASIC_9999)` + 电源地短路 + 悬空输出 | Tier-3 缺失模型识别、`fatal` 级 `POWER_GND_SHORT` & `FLOATING_PIN` 诊断与安全拒改 | `uv run pytest tests/test_benchmarks_e2e.py -k case4 -v` | 含未知芯片、VCC-GND 短路与 `U_UNKNOWN.OUT` 悬空 | `resolve_models()` 标记 `tier3_missing`；`diagnose_topology()` 报 `fatal` 且 `safe_to_auto_fix=False`；拓扑修补返回 `REFUSED (fatal)`，零误改 |

---

## 多模型兼容性验证指南

清平调内置 OpenAI 兼容协议与 Anthropic 原生协议双适配层，已预置 **12 家主流模型厂商配置模板**（OpenAI、Anthropic、Google Gemini、DeepSeek、通义千问 Qwen、智谱 GLM、月之暗面 Kimi、MiniMax、火山引擎豆包、xAI Grok、Mistral、本地 Ollama）：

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

执行完成后，将在 `benchmarks/results/SUMMARY.md` 自动生成包含 Pass Rate、平均轮次、平均耗时与可复现命令的 Markdown 兼容性矩阵。

### 已归档的多厂商实测兼容矩阵（`v0.2.0` 同一版本 + 同一组 4 工业级案例）

完整实测报告与 36 份脱敏调用轨迹已归档至 [`benchmarks/results/v0.2.0/SUMMARY.md`](benchmarks/results/v0.2.0/SUMMARY.md) 与 [`benchmarks/results/v0.2.0/matrix.json`](benchmarks/results/v0.2.0/matrix.json)：
- **已实测唯一厂商数**：**9 家**（覆盖国内 8 大主流厂商 + Google Gemini）
- **全量 4/4 通过厂商数（同一厂商仅计一次）**：**5 / 9**（DeepSeek、月之暗面 Kimi、小米 MiMo、阶跃星辰 StepFun、腾讯混元）
- **全量案例总通过率**：**32 / 36（88.9%）**（全部 9 家厂商在 Case 1 电源寄生调优、Case 2 二阶 Sallen-Key 耦合寻优+去耦写入、Case 4 致命短路安全拒改上均达成 **100% PASS**）

| 厂商 | 模型标识 | Case 1 (LDO+寄生) | Case 2 (Sallen-Key) | Case 3 (MOSFET吸收) | Case 4 (故障拒改) | 通过率 | 平均轮次 | 平均耗时 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **DeepSeek** | `deepseek-chat` | **PASS** (10t) | **PASS** (8t) | **PASS** (9t) | **PASS** (4t) | **4/4 (100%)** | 7.8 | 33.53s |
| **Moonshot (Kimi)** | `workbuddy/kimi-k3.1-pro` | **PASS** (9t) | **PASS** (7t) | **PASS** (8t) | **PASS** (4t) | **4/4 (100%)** | 7.0 | 75.01s |
| **Xiaomi (MiMo)** | `workbuddy/mimo-v2.6-pro` | **PASS** (11t) | **PASS** (7t) | **PASS** (7t) | **PASS** (4t) | **4/4 (100%)** | 7.2 | 77.10s |
| **StepFun (阶跃星辰)** | `workbuddy/step-5` | **PASS** (12t) | **PASS** (10t) | **PASS** (10t) | **PASS** (4t) | **4/4 (100%)** | 9.0 | 53.72s |
| **Tencent (混元)** | `workbuddy/hy4std` | **PASS** (10t) | **PASS** (11t) | **PASS** (8t) | **PASS** (4t) | **4/4 (100%)** | 8.2 | 209.09s |
| Google (Gemini) | `ai-studio/gemini-3.8-flash` | **PASS** (12t) | **PASS** (9t) | FAIL (14t) | **PASS** (6t) | 3/4 (75%) | 10.2 | 98.52s |
| Alibaba (通义千问) | `qoder/qmodel_38max` | **PASS** (12t) | **PASS** (7t) | FAIL (0t, 超时) | **PASS** (4t) | 3/4 (75%) | 5.8 | 210.86s |
| Zhipu (智谱 GLM) | `workbuddy/glm-5.4` | **PASS** (12t) | **PASS** (8t) | FAIL (10t) | **PASS** (5t) | 3/4 (75%) | 8.8 | 112.04s |
| MiniMax | `workbuddy/minimax-m4` | **PASS** (12t) | **PASS** (11t) | FAIL (16t) | **PASS** (5t) | 3/4 (75%) | 11.0 | 118.66s |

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

暴露的标准 MCP 工具集（10 个闭环工具）：
- `check_environment` · `inspect_eprj3` · `resolve_spice_models` · `run_circuit_simulation`
- `diagnose_root_cause` · `optimize_circuit` · `apply_eco_and_verify` · `apply_topology_patch_and_verify` · `analyze_post_layout_and_yield` · `generate_diagnostic_report`

### 配合 Agent Skill 使用

将仓库中的 [`skills/qingpingdiao/SKILL.md`](skills/qingpingdiao/SKILL.md) 注册到 Agent 技能目录，即可让任意 AI 编程助手遵循标准 8 步电路仿真与 ECO 闭环规范工作。

---

## 目标验收表（竞赛评审标准 1-to-1 映射）

| 评审维度 | 核心模块与实现路径 | 可复现验证命令 | 实测验收指标（v0.2.0） |
| :--- | :--- | :--- | :--- |
| **1. 嘉立创 EDA 双通道深度接入与双向 ECO 闭环** | 离线通道：`eda/eprj3_parser.py`、`eprj3_writer.py`、`eprj3_topology_writer.py`（`.eprj3`/`.esch2` 无损解析、参数 ECO 回写、无重叠 10-grid 拓扑元件/导线插入）<br>在线通道：`eda/cli_client.py` + `eda/detector.py`（`lceda-pro` Headless CLI：`format validate`、`SCH_Drc`、`add_schematic_component_and_wires`），离线优雅降级 | `uv run qpd inspect benchmarks/case1_power_regulator/case1_power_regulator.eprj3`<br>`uv run pytest tests/test_eprj3_offline.py tests/test_topo_writeback.py tests/test_eda_cli.py -v` | 4 套黄金 `.eprj3` 工程 100% 解析；参数 ECO 与拓扑回写落盘后二次重载复验 **PASS**；`lceda-pro` 在线 CLI 路由与离线降级全覆盖 |
| **2. 内置 SPICE 仿真内核、真实寄生与收敛自愈** | `spice/ngspice_setup.py`、`spice/runner.py`、`spice/parasitics.py`、`spice/model_resolver.py`、`spice/convergence.py` | `uv run qpd setup-ngspice`<br>`uv run pytest tests/test_spice_runner.py tests/test_parasitics.py -v` | 内置 `ngspice-47`；支持 `.op` / `.dc` / `.ac` / `.tran` / 三温（`-40/25/85°C`）/ 蒙特卡洛；自动注入电感 DCR 与电容 ESR；三级模型补全（Tier-1/2/3）与多级收敛自愈 |
| **3. 根因定位、极限边界搜寻与参数/拓扑自动调优** | `analysis/root_cause.py`（Tornado 灵敏度 + 温度/容差/轻重载极限 Corner）、`analysis/optimizer.py`（LHS + Powell + E12/E24/E96 联合寻优）、`analysis/soa.py`（0402/0603/0805 降额）、`analysis/topology_advisor.py`（`fatal` 安全拒改） | `uv run pytest tests/test_diagnosis_opt.py tests/test_benchmarks_e2e.py -v` | Case 1 `VOUT: 1.319V → ~1.96V`（误差 `<2%`）；Case 2 耦合调优 `R1+R2` 同时命中 `fc=1000Hz±5%` & `peaking≤0.5dB` 并回写 `100nF` 去耦电容；Case 3 写入 `47Ω+10nF` RC 吸收网络使 `VDS` 过冲骤降 `>35%`；Case 4 检出 `tier3_missing` + `POWER_GND_SHORT`/`FLOATING_PIN` 并严格拒改 |
| **4. 嵌入式软硬件协同与可复现交付物** | `analysis/embedded.py`（PWM/阶跃激励 + STM32/ESP32 ADC 采样周期、C99 IIR 代码生成 + **12-bit SAR ADC 量化与 C99 滤波三曲线联合波形**）、`analysis/report.py`（单文件离线交互式 HTML 报告 + 同名 `.cir` SPICE 网表导出） | `uv run qpd post-layout benchmarks/case5_power_amp_adc/case5_power_amp_adc.eprj3 --out runs/v03_demo/case5_report.html`<br>`uv run pytest tests/test_report.py tests/test_v03_post_layout_yield_cosim.py -v` | 生成可编译 `QPD_ADC_FILTER_H`；实测 12-bit ADC + C99 IIR 联合仿真将 252.7 mV 纹波抑制至 130.1 mV（**抑制 48.5%**）；单文件 HTML 同屏呈现 Pre/Post-Layout、蒙特卡洛直方图、ADC 三曲线与立创 BOM Diff |
| **5. PCB 后仿真、蒙特卡洛良率与立创基础库闭环（v0.3.0）** | `eda/epcb2_parser.py`（`.epcb2` 铜线/过孔/层叠 RLC 提取）、`analysis/post_layout.py`（PCB 寄生反标与改版建议）、`analysis/root_cause.py`（`run_monte_carlo_yield` 良率/Cpk）、`eda/lcsc_catalog.py`（立创基础库 C 编号选型）、`benchmarks/case5_power_amp_adc/`（20 器件多级子系统 + 已布线 `.epcb2`） | `uv run qpd post-layout benchmarks/case5_power_amp_adc/case5_power_amp_adc.eprj3 --mc-runs 25`<br>`uv run pytest tests/test_v03_post_layout_yield_cosim.py -v` | 20 器件多级子系统实跑：提取 10 段铜线 + 11 过孔并反标 5 条关键网络；输出蒙特卡洛良率直方图与 Cpk；自动匹配立创基础库 `R1→C4184 (20k)`、`R2→C23191 (510)`；MCP 扩展至 **10 个闭环工具** |
| **5. “一核双端”架构与多模型高兼容批测** | `mcp_server.py`（`FastMCP` 9 闭环工具 + 按工程路径隔离的会话缓存）、`skills/qingpingdiao/SKILL.md`、`cli.py`（`qpd`）、`agent/orchestrator.py`（OpenAI & Anthropic 双协议 + `reasoning_content` 透传）、`agent/benchmark.py`（完整工程树沙箱隔离 + 密钥零泄露脱敏） | `uv run qpd bench --models benchmarks/models.yaml --cases benchmarks/cases.yaml --out runs/bench_repro`<br>`uv run pytest tests/test_agent_orchestrator.py tests/test_benchmark.py tests/test_smoke.py -v` | 实测 **9 家主流厂商**（DeepSeek、Kimi、MiMo、StepFun、混元、Google Gemini、通义千问、智谱 GLM、MiniMax）：**5 家 4/4 全通过（100%）**，全量案例通过率 **32/36（88.9%）**；脱敏证据归档于 `benchmarks/results/v0.2.0/` |
| **6. 工程质量与一键复现保障** | 全量自动化测试（`tests/`）+ 静态代码检查（`ruff`）+ `benchmarks/cases.yaml` 与各 `case.yaml` 一致性校验 | `uv run pytest -v`<br>`uv run ruff check src tests` | 全量单测与 4 案例 E2E 回归 **100% PASS**；`ruff check src tests` 零告警；`v0.2.0` 版本元数据全仓一致 |

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
