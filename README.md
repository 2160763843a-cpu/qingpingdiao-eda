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
   - **离线通道**：纯 Python 精确解析与外科手术式回写 `.eprj3` / `.esch2` 工程，保留原理图坐标、属性与网络，无需 GUI 即可在 CI/跨平台环境 100% 复现。
   - **在线 CLI 通道**：自动探测并驱动 `lceda-pro` Headless CLI（`getSimulationNetlistFile('Ngspice')`、`SCH_Drc.check`、`format validate`），实现原理图双向热同步与 DRC 闭环复验。
2. **开箱即用的内置 `ngspice` 仿真插件与收敛自愈**：
   - 支持 `qpd setup-ngspice` 一键配置官方稳定版 `ngspice-47`，支持 `.op` / `.tran` / `.ac` / 极限温度扫描（`-40°C / 25°C / 85°C`）/ 蒙特卡洛容差分析 / 嵌入式混合信号激励。
   - 内置**三级 SPICE 模型补全**（Tier-1 标准库 → Tier-2 参数化行为级宏模型并标注置信度 → Tier-3 缺失安全告警）与多级不收敛自动自愈引擎（GMIN stepping / source stepping / UIC / gear 积分回退）。
3. **真实工程约束与四大拓展能力**：
   - **E12/E24/E96 标准件对齐 + SOA 降额校验**：自动吸附真实可采购阻容标称值，校验 0402/0603/0805 等封装功耗与安全工作区。
   - **拓扑级缺陷诊断与局部修补**：自动识别运放削波、缺去耦电容、过度振铃；对电源-地短路与关键引脚悬空等 `fatal` 故障严格执行**安全拒改（`safe_to_auto_fix=False`）**。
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

## 4 个可运行测试案例说明表

项目在 `benchmarks/` 目录下内置 4 套开箱即用的标准嘉立创 `.eprj3` 黄金标杆工程（清单见 [`benchmarks/cases.yaml`](benchmarks/cases.yaml)），覆盖电源、模拟运放、嵌入式混合信号与异常容错四大典型场景：

| 案例 ID | 场景与核心器件 | 验证重点 | 一键复现命令 | 调优/诊断前 (Baseline) | 调优/诊断后 (Expected) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`case1_power_regulator`** | **LDO 电源稳压与分压基准**<br>`AMS1117-3.3` + `R1(1.5k)`/`R2(1k)` + `C1/C2/C3` | OP 直流稳态、0603 SOA 降额校验、`-40/25/85°C` 温度扫描、E24 对齐与 ECO 回写 | `uv run qpd inspect benchmarks/case1_power_regulator/case1_power_regulator.eprj3`<br>`uv run pytest tests/test_benchmarks_e2e.py -k case1 -v` | `VOUT = 1.32 V` (**FAIL**, 目标 `2.0V ±3%`) | E24 调优 `R1: 1.5k → 680`；`VOUT = 1.964 V` (**PASS**, `-1.79%`)；0603 SOA PASS；三温扫描正常；ECO 回写复验 PASS |
| **`case2_opamp_filter`** | **LM358 有源低通滤波前端**<br>`LM358` + `R1(10k)`/`C1(100nF)` + 2x 反馈网络 | AC 扫频、Tornado 灵敏度根因排序、蒙特卡洛容差、缺去耦电容拓扑诊断、HTML 报告 | `uv run qpd tune benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3 --target-fc 1000 --tunable R1 --series E24 --report case2.html` | `fc = 159.7 Hz` (**FAIL**, 目标 `1000 Hz ±5%`)；检出 `MISSING_DECOUPLING` 告警；Tornado 锁定 `R1/C1` | E24 调优 `R1: 10k → 1.6k`；`fc = 994.6 Hz` (**PASS**, `-0.54%`)；输出含波形叠加与 Tornado 图的离线 HTML 报告 |
| **`case3_mcu_pwm_adc`** | **MCU 20kHz PWM→ADC 抗混叠前端**<br>`R_AA(100Ω)` + `C_AA(100nF)` + `R_PULL(100k)` | 20kHz/3.3V PWM 瞬态仿真、纹波压制、STM32/ESP32 ADC 采样周期与 C99 IIR 固件协同 | `uv run pytest tests/test_benchmarks_e2e.py -k case3 -v` | `ADC_PIN ripple_vpp = 2.798 V` (**FAIL**, 上限 `≤ 0.15 V`) | E24 调优 `R_AA: 100 → 3.9k`；`ripple_vpp = 0.1078 V` (**PASS**)；生成 `sample_cycles=15`、`iir_alpha=0.38587` 及 `QPD_ADC_FILTER_H` C99 代码 |
| **`case4_fault_tolerance`** | **异常容错压力板**<br>未知私有芯片 `U_UNKNOWN (MY_ASIC_9999)` + 电源地短路 + 悬空输出 | Tier-3 缺失模型识别、`fatal` 级 `POWER_GND_SHORT` & `FLOATING_PIN` 诊断与安全拒改 | `uv run qpd inspect benchmarks/case4_fault_tolerance/case4_fault_tolerance.eprj3`<br>`uv run pytest tests/test_benchmarks_e2e.py -k case4 -v` | 含未知芯片、VCC-GND 短路与 `U_UNKNOWN.OUT` 悬空 | `resolve_models()` 标记 `tier3_missing`；`diagnose_topology()` 报 `fatal` 且 `safe_to_auto_fix=False`；`apply_topology_patch_to_netlist()` 返回 `REFUSED (fatal)`，零误改 |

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

暴露的标准 MCP 工具集（8 个闭环工具）：
- `check_environment` · `inspect_eprj3` · `resolve_spice_models` · `run_circuit_simulation`
- `diagnose_root_cause` · `optimize_circuit` · `apply_eco_and_verify` · `generate_diagnostic_report`

### 配合 Agent Skill 使用

将仓库中的 [`skills/qingpingdiao/SKILL.md`](skills/qingpingdiao/SKILL.md) 注册到 Agent 技能目录，即可让任意 AI 编程助手遵循标准 8 步电路仿真与 ECO 闭环规范工作。

---

## 目标验收表（全阶段交付追踪）

| 阶段 | 核心交付 | 状态 |
| :--- | :--- | :--- |
| **Phase 1** | 项目骨架、`uv`/Python 3.11 环境、`qpd` CLI 基础框架、`SKILL.md` 与多模型配置模板 | 已完成 |
| **Phase 2** | 增强版 `lceda-pro` 探测器、Headless CLI 桥接器、离线 `.eprj3`/`.esch2` 解析与回写引擎 | 已完成 |
| **Phase 3** | 内置 `ngspice` 自动配置插件、多工况仿真运行器、三级模型补全、多级收敛自愈引擎 | 已完成 |
| **Phase 4** | 极限边界搜寻、Tornado 根因定位、E24/E96 + SOA 降额、拓扑修补、嵌入式协同、离线 HTML 报告 | 已完成 |
| **Phase 5** | `FastMCP` 服务端 (`qpd-mcp`)、OpenAI/Anthropic 编排器、多模型兼容批测运行器 (`qpd bench`) | 已完成 |
| **Phase 6** | 4 场景黄金标杆 `.eprj3` 工程（电源稳压 / 运放滤波 / MCU PWM+ADC / 异常容错压力板）、E2E 回归套件与竞赛级文档 | 已完成 |

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
