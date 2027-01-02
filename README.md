# 清平调 · QingPingDiao

[![CI](https://github.com/2160763843a-cpu/qingpingdiao-eda/actions/workflows/ci.yml/badge.svg)](https://github.com/2160763843a-cpu/qingpingdiao-eda/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/qingpingdiao?color=blue&label=PyPI)](https://pypi.org/project/qingpingdiao/)
[![JLCEDA Marketplace](https://img.shields.io/badge/嘉立创EDA扩展广场-已正式上架-0ea5e9)](https://jlc-ext.com/item/mxhyc/jlceda-qingpingdiao)
![Python](https://img.shields.io/badge/python-3.11%2B-3776ab)
![Tests](https://img.shields.io/badge/pytest-917%20passed%20%7C%2088%25%20cov-22c55e)
![License](https://img.shields.io/badge/license-MIT-green)

**参赛赛道：AI Agent 赛道** | #嘉立创EDA AI生态热身赛 #嘉立创EDA CLI API AI硬件开发工具生态热身赛

> 快速导航：[在线交互报告展厅](https://2160763843a-cpu.github.io/qingpingdiao-eda/) · [30 秒快速开始](#30-秒快速开始) · [核心能力与边界](#核心能力与工程边界) · [系统架构](#系统架构一核多端) · [真实大板实测（最高 385 器件）](#真实开源大板实测与内置基准案例) · [多模型矩阵](#实机验证与多模型实测成绩摘要) · [目标验收表](#目标验收表竞赛评审标准-1-to-1-映射)

> **清**（清纹波、清噪声、清收敛异常）· **平**（平频响、平瞬态、平热与 SOA 应力）· **调**（参数与拓扑自动调优双向闭环）

**清平调（`v1.2.10`）是面向嘉立创EDA专业版（JLCEDA Pro）的开源 AI 电路仿真、全板主动体检与自动调优引擎。**
它通过 **嘉立创EDA 官方插件（`.eext`） + MCP Server（`qpd-mcp`，19 工具） + 独立 CLI（`qpd`）**，将原生工程解析（`.epro2`/`.epru`/`.eprj3`/`.esch2`/`.epcb2`，含无 PCB 纯原理图工程）与内置 **`ngspice-47`** 深度打通，形成「**一键体检 → 真实物理仿真 → 多域热/PDN/EMI + 环路稳定性波特图 + MCU 电气接口/数字控制闭环 → 根因定位与 E 系列/SOA 调优 → 画布一键无损改参并自动对比 + C99 固件头文件直出**」的本地离线闭环。

> **评委 3 分钟零克隆极速体验（1 行命令）**：内置典型故障 `.epro2` 工程，自动跑通全板主动体检 + `.epro2` 拓扑整改指引卡 + E24 耦合调优 + 原子写回 + 改版对比报告（Windows 首次缺失 `ngspice` 自动配置）：
> ```bash
> uvx --from qingpingdiao qpd demo
> # 或 pip install qingpingdiao && qpd demo
> ```

> **真实仿真红线**：所有诊断结论、结温、阻抗曲线与波特图均来自真实解析工程与真实 `ngspice` 物理仿真——**零预设、零 Mock、零静默猜值**。

![清平调 ngspice-47 实测闭环波形对比](https://raw.githubusercontent.com/2160763843a-cpu/qingpingdiao-eda/main/docs/assets/closed_loop_showcase.svg)

---

## 入口与演示视频

- **在线交互报告展厅（无需安装，浏览器直接体验 7 份真实交互报告，含 AI Agent 7 轮自主调优实录与 OpenUPS MCU 数字 PID 自动整定）**：<https://2160763843a-cpu.github.io/qingpingdiao-eda/>
- **嘉立创EDA 官方扩展广场（已正式上架，客户端内搜索「清平调」一键安装）**：<https://jlc-ext.com/item/mxhyc/jlceda-qingpingdiao>
- **PyPI 一键安装（无需 `git clone`）**：<https://pypi.org/project/qingpingdiao/>
- **完整端到端实操演示视频（3 分 48 秒 · 中文配音 + 字幕 · v1.2.5 最新实录）**：
  - **Bilibili（哔哩哔哩）**：<https://b23.tv/tFArPND>
  - **抖音（Douyin）**：<https://v.douyin.com/NoD0SKisdw4/>
  - **立创开源平台技术文章**：<https://oshwhub.com/article/article_wyfqtcmk>
  - 演示分镜脚本与一键复现命令见 [`docs/submission/demo_video_script.md`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/docs/submission/demo_video_script.md)

### 离线中文报告与插件效果一览（单文件零 CDN 外链）

> **在线交互体验展厅（含 10 秒项目导览 + 7 份真实离线交互报告）**：[清平调在线交互体验展厅](https://2160763843a-cpu.github.io/qingpingdiao-eda/)（支持单步回放 AI Agent 7 轮 / 8 步工具调用轨迹、查看 OpenUPS MCU 数字 PID 自动整定 + Bode + C99 导出、悬停器件查看参数、点击网络高亮整条连线，离线由真 `ngspice-47` 生成）。

| 334 器件 FOC `.epro2` 全板主动体检 + 交互式 SVG 拓扑图 | 85°C 结温 + 多轨 PDN 电源阻抗对比曲线 |
| :---: | :---: |
| ![334 器件 FOC 全板主动体检与 SVG 拓扑图](https://raw.githubusercontent.com/2160763843a-cpu/qingpingdiao-eda/main/docs/assets/audit_svg_topology.png) | ![85°C 结温与多轨 PDN 电源阻抗对比曲线](https://raw.githubusercontent.com/2160763843a-cpu/qingpingdiao-eda/main/docs/assets/multirail_pdn_emi.png) |
| **经典 `1GH/1TF` AC 断环波特图与相位裕度 (`PM = 90.1°`)** | **工程改版全维度对比报告 (`qpd diff` · 尖峰 `-94.3%`)** |
| ![AC 断环波特图与相位裕度报告](https://raw.githubusercontent.com/2160763843a-cpu/qingpingdiao-eda/main/docs/assets/bode_phase_margin.png) | ![工程改版全维度对比与回归报告](https://raw.githubusercontent.com/2160763843a-cpu/qingpingdiao-eda/main/docs/assets/epro2_eco_diff.png) |
| **嘉立创EDA 官方扩展广场上架详情页** | **嘉立创EDA专业版顶部「清平调」原生菜单** |
| ![嘉立创EDA官方扩展广场清平调已上架](https://raw.githubusercontent.com/2160763843a-cpu/qingpingdiao-eda/main/docs/assets/jlc_ext_marketplace.png) | ![嘉立创EDA专业版顶部清平调菜单真机截图](https://raw.githubusercontent.com/2160763843a-cpu/qingpingdiao-eda/main/docs/assets/jlceda_eext_menu.png) |

---

## 30 秒快速开始

### 方式一：嘉立创EDA专业版插件用户（推荐 · 无需克隆仓库）

1. **安装扩展**：在嘉立创EDA专业版（`V2.2.0+`，已实测 `V4.1.126`）的 **扩展广场** 搜索 **「清平调」** 安装并启用，勾选 **「允许外部交互」** 与 **「显示在顶部菜单」**。
2. **启动本地仿真桥接（Python 3.11+）**：

```bash
# PyPI 一键安装（老用户升级请运行 pip install -U qingpingdiao）
pip install qingpingdiao

# 启动本地回环安全桥接（仅绑定 127.0.0.1:49630）
# Windows 首次启动若未检测到 ngspice 会自动下载配置内置 ngspice-47（持久化至 ~/.qingpingdiao/tools/ngspice）
# 可选 --token auto 启用令牌鉴权，或 --no-auto-setup-ngspice 跳过自动配置
qpd serve-ext
```

> 使用 `uv` 也可免安装直接启动：`uvx --from qingpingdiao qpd serve-ext`（Linux/macOS 请先通过 `sudo apt install ngspice` 或 `brew install ngspice` 安装系统 `ngspice`；亦可随时运行 `qpd setup-ngspice` 手动配置）。

3. **在顶部「清平调」菜单一键使用**（v1.2.0 自动读取当前打开工程，**无需手动输入路径**）：

| 菜单项 | 适用页面 | 说明 |
| :--- | :---: | :--- |
| **一键全板体检** | 开始页 / 原理图 / PCB | 自动抓取当前工程快照，扫描模拟/电源/MCU 最小系统执行真实 DC/AC/SOA/EVA 仿真并弹出离线中文 SVG 报告（点击报告位号/网络直接联动高亮嘉立创画布） |
| **多域热/PDN/EMI分析** | 开始页 / 原理图 / PCB | 按电源域分区并行计算 85°C 结温 `Tj`、全轨 PDN 阻抗曲线 `Z(f)` 与开关节点 EMI FFT 频谱 |
| **环路稳定性波特图** | 开始页 / 原理图 / PCB | 经典 `1GH/1TF` AC 断环注入，输出开环波特图、穿越频率 `fc`、相位裕度（`PM`）与增益裕度（`GM`） |
| **MCU数字控制整定(C99)** | 开始页 / 原理图 / PCB | 自动提取当前工程 Buck / FOC 采样功率级，执行 `1.5·Ts` 数字延迟 + Bode 联合自动整定并一键导出可编译 C99 固件头文件（`pid_cfg.h` / `foc_pi_cfg.h`） |
| **AI目标自动调优** | 开始页 / 原理图 / PCB | 弹窗输入中文目标（无需切回终端），自动调用 19 工具 AI Agent 或本地物理寻优引擎完成 E24 标准件寻优，并无缝衔接画布一键写回 |
| **一键应用改参并对比** | 原理图专属 | 读取当前工程经 `ngspice` 验证 PASS 的改参提案，先采改前快照 → 画布无损写回（支持 `Ctrl+Z`）→ 触发嘉立创原生画布 `eda.sch_Drc.check` 复验 → 自动打开改版前后仿真对比报告 |

插件详细说明见 [`extensions/jlceda-qingpingdiao/README.md`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/extensions/jlceda-qingpingdiao/README.md)。

---

### 方式二：AI 编程助手接入（MCP Server + Agent Skill）

在 **Antigravity / Claude Code / Cursor / Trae / Codex** 等支持 MCP 的客户端中加入配置：

```json
{
  "mcpServers": {
    "qingpingdiao": {
      "command": "uvx",
      "args": ["--from", "qingpingdiao", "qpd-mcp"]
    }
  }
}
```

<details>
<summary>从本地源码运行 MCP Server 的配置（开发者）</summary>

```json
{
  "mcpServers": {
    "qingpingdiao": {
      "command": "uv",
      "args": ["--directory", "/path/to/qingpingdiao-eda", "run", "qpd-mcp"]
    }
  }
}
```

</details>

- **暴露 19 个闭环 MCP 工具**：
  - 环境与解析：`check_environment` · `inspect_eprj3` · `resolve_spice_models`
  - 仿真与诊断：`audit_board` · `run_circuit_simulation` · `diagnose_root_cause` · `analyze_multidomain` · `analyze_loop_stability_tool` · `analyze_post_layout_and_yield` · `simulate_mcu_pin_interface` · `simulate_mcu_closed_loop`
  - 优化与回写：`optimize_circuit` · `apply_eco_and_verify` · `apply_topology_patch_and_verify`
  - 模型与交付：`import_spice_model` · `synthesize_spice_model` · `diff_projects_tool` · `export_firmware_cal_and_bom` · `generate_diagnostic_report`
- **配合标准 Agent Skill**：将 [`skills/qingpingdiao/SKILL.md`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/skills/qingpingdiao/SKILL.md) 注册到你的 AI 助手技能目录，即可按标准工程流程自动编排审计、大板子电路提取、仿真与安全 ECO 回写。

---

### 方式三：独立 CLI 与源码开发

#### 1. 安装依赖与环境自检

```bash
git clone https://github.com/2160763843a-cpu/qingpingdiao-eda.git
cd qingpingdiao-eda

uv sync --extra dev          # 安装运行与开发依赖（Python 3.11+）
uv run qpd setup-ngspice     # 自动检测或下载配置内置 ngspice-47
uv run qpd doctor            # 自检 JLCEDA Pro CLI 与 ngspice 就绪状态
```

#### 2. 常用 CLI 命令速查

```bash
# 1) 零配置全板主动体检（默认严格只读；支持 --bom 补全离线 BOM 参数）
uv run qpd audit benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3 --html audit_case2.html

# 2) 多物理域热-电结温 (85°C 分区并行) + 多轨 PDN 阻抗 Z(f) + 开关节点 EMI FFT
uv run qpd multidomain benchmarks/case1_power_regulator/case1_power_regulator.eprj3 --ambient-c 85 --html multidomain_case1.html

# 3) 经典 1GH/1TF AC 断环环路稳定性分析（开环波特图 + PM/GM + 中文补偿建议）
uv run qpd stability benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3 --html stability_case2.html

# 4) 工程改版全维度对比报告（器件参数 + 拓扑连线 + PCB + 真实仿真前后对比）
uv run qpd diff before_board.epro2 after_board.epro2 --html diff_report.html

# 5) 一键根因定位 + E24 标准件调优 + ECO 回写 + 离线 HTML 报告
uv run qpd tune benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3 \
  --target-fc 1000 --tunable R1 --series E24 --report report_case2.html

# 6) 导出纯净独立 SPICE .cir 子电路网表（自动归一化 1Meg 频标，可直接导入嘉立创官方 NGspice 仿真）
uv run qpd export-cir benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3 --analysis ac -o case2_subcircuit.cir

# 7) MCU 引脚级电气仿真 (ADC/GPIO/反灌) 与数字闭环控制自动整定 + Bode + C99 导出
uv run qpd mcu-pin --mode adc --mcu STM32 --v-src 5.0 --r-src 100
uv run qpd mcu-control --project benchmarks/case6_buck_pdn_4layer --auto-tune --bode --export-header pid_cfg.h
```

<details>
<summary>展开更多进阶 CLI 命令（单项仿真 / PCB 后仿真 / Tier-0 模型合成 / 固件校准 / 多模型批测）</summary>

```bash
# 6) 离线解析 / 单项 SPICE 仿真（支持 op/tran/ac/temp_sweep/monte_carlo，大板可用 --seed 隔离）
uv run qpd inspect benchmarks/case1_power_regulator/case1_power_regulator.eprj3
uv run qpd sim benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3 --type ac

# 7) PCB 后仿真 + 蒙特卡洛良率 Cpk + 12-bit ADC/C99 软硬件协同
uv run qpd post-layout benchmarks/case5_power_amp_adc/case5_power_amp_adc.eprj3 \
  --mc-runs 25 --out runs/case5_report.html

# 8) Tier-0 持久化 SPICE 模型库（厂商 .lib 导入或 Datasheet 指标合成 .subckt）
uv run qpd model-synth --kind opamp --part OPA197 --gbw 10Meg --sr 20 --aol-db 120 --project .

# 9) 硬件改参联动生成 C/C++ 固件校准头文件 + 嘉立创 SMT 基础库 BOM ECO CSV
uv run qpd fw-cal benchmarks/case1_power_regulator/case1_power_regulator.eprj3 \
  --eco R1=680 --out board_cal_patch.h --bom-csv bom_eco.csv

# 10) 便携式端到端沙箱闭环示例（inspect -> sim -> E24 调优 -> ECO 回写 -> 复验）
uv run python examples/rc_filter_closed_loop.py

# 11) 多厂商 LLM Agent 闭环执行与批测（加 --dry-run 可跳过真实 LLM 请求校验管线）
uv run qpd run benchmarks/case2_opamp_filter/case2_opamp_filter.eprj3 \
  --goal "将 VOUT -3dB 截止频率调优至 1000Hz (±5%) 并生成诊断报告" \
  --provider deepseek --models benchmarks/models.yaml --report report_agent.html
uv run qpd bench --models benchmarks/models.example.yaml --cases benchmarks/cases.yaml --out runs/dry_run --dry-run
```

</details>

> **性能缓存提示**：v1.2.0 内置确定性磁盘 SPICE 缓存（按 `ngspice` 版本、网表与外部模型哈希索引，重复分析实测提速 `4×–5×`）；如需强制重跑仿真，设置环境变量 `QPD_SIM_CACHE=0` 即可。

#### 3. 运行全量测试与静态检查

```bash
uv run pytest -v --cov=qingpingdiao
uv run ruff check src tests examples extensions
uv run mypy src/qingpingdiao/pipelines.py src/qingpingdiao/eda/bom_enrichment.py src/qingpingdiao/eda/ext_server.py src/qingpingdiao/spice/cache.py
```

> 全量 **917 条**自动化测试（干净克隆语句覆盖率 **88%**）全部通过；含 `conftest.py` 隔离机制，运行测试不会污染用户主目录下的 `latest_eco.json`。

---

## 核心能力与工程边界

### 六大核心模块

1. **双通道嘉立创EDA接入与无 PCB 纯原理图精准解析**：
   - 离线解析 `.epro2` / `.epru`（含无 PCB 纯原理图 Y-DOWN 坐标系与旋转镜像精准解析，真实开源大板引脚匹配率达 **91%–100%**）与 `.eprj3` / `.esch2` / `.epcb2`，支持 NC 非连接标识识别与动态属性展开；
   - 支持 **离线 BOM CSV/TSV 补全（`--bom`）** 与主流阻容感 MPN 料号解码（三星/风华/国巨/村田/TDK/厚声/合金毫欧/铝电解）；
   - 在线对接 `lceda-pro` Headless CLI（`format validate`、`SCH_Drc`、`sch_SimulationEngine.pushData` 与画布网表导出），离线自动无感降级。
2. **内置 `ngspice-47`、大板收敛攻克、磁盘缓存与 Tier-0 模型库**：
   - `extract_analog_subcircuit`（`--seed`/`--seed-net`/`--max-hops`）自动隔离 MCU/SoC/数字芯片，结合 SOT-23-5 单运放、8 脚双运放（`NE5532`/`LM358`）、14 脚四运放（`RS624`/`TLV2374`）通道宏模型与自适应收敛自愈，攻克 200–385 器件大板仿真；
   - 四级模型补全链路（Tier-0 项目级 `.qpd_models/` 厂商 `.lib` 导入 & Datasheet `.subckt` 合成 → Tier-1 内置库，覆盖 `ME6211`/`RT9013`/`SGM2019`/`XC6206`/`HT7333` 等高频国产 LDO、`SY8089`/`SY8113`/`MT3608`/`XL4015` DC-DC 及 `GS8552`/`TP1542`/`SGM8552` 国产运放 → Tier-2 标注置信度行为宏模型 → Tier-3 显式缺失告警），自动注入真实电容 ESR / 电感 DCR 寄生；
   - 内置确定性磁盘仿真缓存（`SimulationCache`），重复分析提速 `4×–5×`。
3. **零配置全板主动审计与纯内联交互式 SVG 根因图**：
   - 自动发现运放/滤波器、LDO/DC-DC 电源轨、分压采样与 RC 滤波模块，执行真实 DC/AC + SOA + EVA 极值扫描，输出按 `CRITICAL`/`HIGH`/`MEDIUM`/`WARN`/`PASS` 排序的风险榜与一键修复命令；
   - 报告为单文件离线中文 HTML+SVG（零 CDN 外链），支持悬停器件详情卡、点击网络高亮连线、ECO 前后值对比、**Canvas2D 波形滚轮缩放/拖拽平移/A-B 双游标测差值与 CSV 导出**、**EVA 三曲线极值包络叠加**（`Nominal` / `EVA_Worst_Low` / `EVA_Worst_High`）及**一键复制/下载标准 `.cir` 子电路网表**（`qpd export-cir`，自动规避 `1M` vs `1Meg` 频标陷阱，可直接导入嘉立创官方 NGspice 仿真）。
4. **多物理域（分区热 / 多轨 PDN / EMI）与 `1GH/1TF` AC 断环稳定性**：
   - **电源域分区并行热-电结温（`Tj = Ta + Pd × RθJA`）**：大板全板 DC OP 未收敛时自动按电源轨并行拆分求解并折叠低功耗长尾行（`XM_POWER_KIT` 8/8 轨、`FOC` 7/7 轨、`HiFi` 8/8 轨全收敛），未收敛绝不伪造 PASS；
   - **多轨 PDN 阻抗 `Z(f)` 与开关节点 EMI FFT**：拓扑语义过滤排除 `VIN`/`PWRKEY` 等非电源信号误判，按容值分层给出合理去耦封装建议，自动提取开关节点瞬态频谱（`dBµV`）；
   - **AC 断环波特图**：经典 `1GH/1TF` 断环器保持真实 DC 工作点，输出 `fc` / `PM` / `GM` 与中文相位补偿建议。
5. **耦合参数优化、工程改版对比、固件校准补丁与立创基础库 BOM ECO**：
   - 两阶段混合优化（LHS + Powell + E12/E24/E96 离散联合寻优 + SOA 降额）与灵敏度引导反向极值分析（`EVA_Worst_Low` / `EVA_Worst_High`）；
   - `qpd diff` 全维度改版对比、`qpd fw-cal` 生成可编译 C/C++ `board_cal_patch.h` 与嘉立创 SMT 基础库（免换料费）`utf-8-sig` BOM ECO CSV；
   - 20 器件级 `.epcb2` 集总 RLC 后仿真、蒙特卡洛良率 Cpk 与 12-bit SAR ADC + C99 IIR 联合仿真。
6. **并发写安全、本地桥接加固与防损保护**：
   - 体检默认严格只读（`auto_fix=False`）；离线 ECO 与拓扑回写自动保留首次 `.epro2.bak` / `.esch2.bak` 快照，经 `.tmp` + `fsync` + `os.replace` 原子落盘并往返校验；
   - 检测到 `POWER_GND_SHORT` 或未标注 `NC` 的 `FLOATING_PIN` 等 `fatal` 故障严格拒改（`safe_to_auto_fix=False`）；
   - `qpd serve-ext` 仅绑定回环地址，内置 `Host`/`Origin`/文件后缀白名单与可选 `--token` 鉴权；`.eext` 插件内置 `onStartupFinished` 静默启动预检（无弹窗打扰，菜单点击时按需友好引导）。

### 能力边界对照表（透明说明）

| 能力维度 | 支持范围与当前实现 | 工程边界与推荐替代工作流 |
| :--- | :--- | :--- |
| **`.epro2` / `.epru` 工程闭环** | 原生跨页解析（含无 PCB 纯原理图，引脚匹配 91%–100%）、子电路提取、真实 `ngspice` 仿真、**原子参数 ECO 回写**（`.bak` + 往返校验）与 HTML+SVG 报告 | 新增器件/改线的自动拓扑写回面向 `.eprj3`/`.esch2`；在 `.epro2`/`.epru` 下自动生成**「`.epro2` 拓扑整改指引卡」**（含推荐位号、立创 SMT 基础库料号、目标网络与画布 `Ctrl+F` 定位步骤），形成安全可控的半闭环 |
| **国产电源与模拟 IC 宏模型** | 内置高频国产 Tier-1 库：LDO（`AMS1117`/`ME6211`/`RT9013`/`SGM2019`/`XC6206`/`HT7333`）、DC-DC（`LM2596`/`SY8089`/`SY8113`/`MT3608`/`XL4015`）、充电（`TP4056`）、多通道及零漂移运放（`NE5532`/`LM358`/`RS624`/`GS8552`/`TP1542`/`SGM8552`）与功率 MOSFET | DC-DC（`LM2596`/`SY8089`/`SY8113`/`MT3608`/`XL4015`）与 `TP4056` 为稳态/平均化宏模型（用于 DC 环路、启动收敛与 PDN 压降，不含高频开关纹波与完整 CC/CV 曲线）；需器件级瞬态时通过 `qpd model-import` 导入厂商 `.lib`/`.sub` 至 Tier-0 持久化模型库 |
| **`1GH/1TF` AC 断环稳定性** | 自动识别标准单环运放/LDO 反馈回路，保持真实 DC 工作点输出开环波特图、PM/GM 与补偿建议 | 多环路耦合或非典型反馈拓扑可通过 `--ic` / `--break-node` 手动指定断环点 |
| **`.epcb2` 后仿真与网表导出** | 提取真实走线几何与过孔参数反标关键网络集总 RLC 寄生；GUI 激活画布下支持调用 `getSimulationNetlistFile('Ngspice')` | 非 3D 全波电磁场求解；纯 Headless/CI 无画布环境自动无感回退至离线解析 + `ngspice-47`。详见 [`docs/verification.md`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/docs/verification.md) |

### 立创生态业务闭环与演进路线（Roadmap）

- **已落地闭环**：嘉立创EDA专业版官方扩展广场原生 `.eext` 插件（免输路径快照 + 画布一键应用改参并自动对比，`Ctrl+Z` 可撤销）→ 真实 `ngspice-47` 物理仿真验证 → **立创 SMT 基础库（Basic Parts，免换料费）优先选型与 `utf-8-sig` BOM ECO CSV 一键导出** → `board_cal_patch.h` 固件校准联动。
- **下一阶段 Roadmap**：① 对接立创商城实时库存与价格接口，实现缺料/高价器件自动匹配立创基础库替代料并触发 `ngspice` 重仿真闭环验证；② 扩展 `.epro2` 交互式画布加件向导与更多电源/模拟器件 Tier-0 厂商模型包。

---

## 系统架构（一核多端）

![清平调一核多端系统架构](https://raw.githubusercontent.com/2160763843a-cpu/qingpingdiao-eda/main/docs/assets/architecture.svg)

---

## 真实开源大板实测与内置基准案例

### 一、10 块真实开源 `.epro2` 大板全链路实测（最高 385 器件 · 1218 铜线）

区别于仅在 10 器件玩具电路上验证的方案，清平调已在 **10 块来自立创开源平台（OSHWHub）与 GitHub 社区的真实量产级 `.epro2` 开源大板**上完成解析、子电路隔离、`ngspice-47` 多物理域收敛与闭环调优实测：

#### 1. 立创开源平台 3 块百器件旗舰大板（200–385 器件 · 11 厂商真机压测 **32/33 = 97.0% PASS**）

| 真实开源工程（`.epro2`） | 器件规模与电路特征 | 纯原理图引脚匹配 | 85°C 分区热收敛 & 环路稳定性 | 真实 AI Agent 闭环与核心实测成果 |
| :--- | :--- | :---: | :--- | :--- |
| **`XM_POWER_KIT` 数控电源四合一**<br>（OSHWHub · CC BY-NC-SA 4.0） | **385 器件** · 数控电源 + 示波器 + 万用表 + 信号源（正负双轨 `5V+`/`5V-`、多级运放） | **92.8%** | **8/8 轨热收敛** (`Tj = 92.0°C`)<br>AC 断环 `U25 PM = 90.0°` **PASS** | 全板主动体检 **6/6 模块仿真 PASS**；自动化解正负双电源激励冲突；11 厂商 Agent 闭环压测通过 |
| **`AxDrive-L` STM32G4 FOC 驱动板**<br>（OSHWHub `disnox` · GPL 3.0） | **334 器件** · STM32G4 + 三相逆变桥 + 运放相电流采样 + 多电源轨 | **91.2%** | **7/7 轨热收敛** (`Tj = 90.3°C`)<br>AC 断环 `U10 PM = 90.0°` **PASS** | 自动隔离 STM32 数字边界；40A 满载定位 `IA` 逼近 3.3V 饱和；解码国巨料号 `RT0603BRD0720KL=20k` → E24 调优 `R65=16k` **原子写回 `.epro2` + 导出固件校准头与立创基础库 `C22814`** |
| **星火计划 · 桌面 HiFi 功放**<br>（OSHWHub · CC BY 3.0） | **200 器件** · 多通道音频运放（`NE5532`）+ 精密供电树 + 功率输出级 | **100.0%** | **8/8 轨热收敛** (`Tj = 85.7°C`)<br>AC 断环 `U8 PM = 90.0°` **PASS** | 8 脚双运放通道宏模型精准收敛；11 厂商 Agent 实测 **11/11 (100%) 全绿** |

#### 2. GitHub 7 块热门开源 `.epro2` PCB 全链路压测（7/7 零崩溃 · 引脚匹配 **100.0%** · 23/24 模块真实仿真）

| 开源项目 | 工程规模（器件 / 网络 / PCB 铜线 & 过孔） | 引脚匹配 | `qpd audit` 全板体检 | `qpd multidomain` 85°C 热 + PDN |
| :--- | :--- | :---: | :--- | :--- |
| [**`OpenUPS`**](https://github.com/sayhellotojungle/openups)（ESP32-S3 智能锂电 UPS/BMS） | **172 器件 · 122 网络 · 1218 铜线 / 387 过孔** | **100.0%** | 5/6 模块真实仿真 PASS | 85°C 热 WARN (`R22 85.1°C`) · 4 轨 PDN（66.3 KB 报告） |
| [**`PIANO_H7`**](https://github.com/ScherbakovAl/PIANO_H7)（STM32H7 音频合成器主板） | **70 器件 · 46 网络 · 657 铜线 / 220 过孔** | **100.0%** | 2/2 模块真实仿真 · 2 张指引卡 | 85°C 热 WARN (`R11 87.5°C`) · 4 轨 PDN（43.0 KB 报告） |
| [**`HA_PWM_Fan_x4`**](https://github.com/YUAXI/HomeAssistant-PWM-Fan-Controlx4)（4 路 PWM 风扇控制器） | **64 器件 · 43 网络 · 443 铜线 / 205 过孔** | **100.0%** | 3/3 模块真实仿真 PASS | 85°C 热 WARN (`R1 85.4°C`) · 4 轨 PDN（37.0 KB 报告） |
| [**`NERVA_Ring v2`**](https://github.com/NRG24/NERVA_Ring)（智能指环 · 纯原理图 & 含 PCB 两版） | **57 器件（无 PCB）** / **56 器件（631 铜线 / 71 过孔）** | **100.0%** | 6/6 & 3/3 模块仿真 · 8 张指引卡 | 85°C 热 WARN · 自动过滤 `GND_Pattern` 地网 · 4 轨 PDN |
| [**`TinyBot32`**](https://github.com/ZhaoXingPeng/TinyBot32)（ESP32-S3 语音视觉机器人） | **52 器件 · 121 网络 · 无 PCB 纯原理图** | **100.0%** | 1/1 模块仿真 · 66 张指引卡 | 85°C 热 WARN (`R_CC1 86.7°C`) · 6 轨 PDN（41.2 KB 报告） |
| [**`MindPaw`**](https://github.com/ace-trump-tech/MindPaw)（ESP8266 桌面四足机器狗） | **34 器件 · 19 网络 · 217 铜线 / 26 过孔** | **100.0%** | 3/3 模块真实仿真 PASS | 85°C 热 PASS · 3 轨 PDN（23.1 KB 报告） |

> **1 行复现 7 块真实开源大板测试**（第三方 `.epro2` 因版权不随仓分发，内置脚本可从原作者公开仓库自动拉取至 `runs/`；详细实测报告见 [`v1.2.3_popular_pcbs/SUMMARY.md`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/benchmarks/results/v1.2.3_popular_pcbs/SUMMARY.md)）：
> ```bash
> uv run python scripts/fetch_popular_pcbs.py && uv run pytest tests/test_popular_opensource_pcbs.py -v
> ```

---

### 二、仓库内置 9 套零下载自包含基准（Case 1–9 · 免下载直接 `pytest` 一键复现）

为保障评委与双平台 CI **无需下载任何第三方版权文件**即可离线一键复验，`benchmarks/` 目录内置 **9 套标准嘉立创 `.eprj3` + `.epcb2` 自包含基准工程**（4 套 Pro 复杂压测 + 5 套基础基准），所有器件均具备清晰 `POLY` 外框可在 JLCEDA Pro GUI 直接打开：

### 基础基准案例（Case 1–5 · 清单见 [`benchmarks/cases.yaml`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/benchmarks/cases.yaml) 与 [`case5/case.yaml`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/benchmarks/case5_power_amp_adc/case.yaml)）

| 案例 ID | 场景与核心器件 | 验证重点 | 一键复现命令 | 调优/修补前 (Baseline) | 调优/修补后 (Expected) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`case1_power_regulator`** | **含真实 LC + ESR/DCR 寄生的稳压电源级**<br>`AMS1117-3.3` + `L1(22uH)` + `C_OUT(100uF)` + `R1(1.5k)`/`R2(1k)` | ESR/DCR 寄生注入、OP 稳态、SOA 降额、三温扫描、E24 调优与 ECO 回写 | `uv run pytest tests/test_benchmarks_e2e.py -k case1 -v` | `VOUT = 1.319 V`（**FAIL**，目标 `2.0V ±3%`）；自动注入 `R_DCR_L1`/`R_ESR_C_OUT` | E24 调优 `R1: 1.5k → 620`；`VOUT ≈ 2.035 V`（**PASS**，确定性 `seed=42`，误差 `<2%`；`680` / `1.96 V` 亦在容差内）；SOA 与三温 PASS |
| **`case2_opamp_filter`** | **二阶 Sallen-Key 有源低通滤波器**<br>`LM358` + `R1(10k)`/`R2(10k)` + `C1(100nF)`/`C2(10nF)`（缺去耦） | 两阶段耦合多参数优化（`R1`+`R2`）+ 真实 `.esch2` 去耦电容拓扑回写 + Tornado & MC | `uv run pytest tests/test_benchmarks_e2e.py -k case2 -v` | `fc ≈ 595 Hz`、`peaking_db ≈ 4.43 dB`（**FAIL**，目标 `1000Hz ±5%` & `≤0.5dB`）；检出 `MISSING_DECOUPLING` | 联合调优 `R1=20k, R2=1.5k`（`fc ≈ 1004.75 Hz`, `peaking ≈ 0.25 dB`）或 `R1=20k, R2=510`（`998.9 Hz`, `0.00 dB`）均 **PASS**；写入 `100nF` 去耦电容复验 PASS |
| **`case3_mcu_pwm_adc`** | **MCU 20kHz PWM MOSFET 感性开关与 RC 吸收**<br>`2N7002` + `L1(10uH)` + `R_LOAD(50Ω)` + `R_SENSE`/`C_ADC` | 感性关断尖峰振铃、真实 `.esch2` `rc_snubber` 回写、重载复验 + C99 固件协同 | `uv run pytest tests/test_benchmarks_e2e.py -k case3 -v` | `VDS` 关断振铃峰值 `≈ 26.2 V`（12V 母线过冲 `>118%`，振铃 `≈ 1.53 MHz`） | 写入 `47Ω + 10nF` RC 吸收网络后 `VDS` 过冲显著压降；自动生成 ADC 采样周期与 `QPD_ADC_FILTER_H` C99 代码 |
| **`case4_fault_tolerance`** | **复合异常容错压力板**<br>未知芯片 `U_UNKNOWN` + 电源地短路 + 悬空输出 | Tier-3 缺失模型识别、`fatal` 级 `POWER_GND_SHORT` & `FLOATING_PIN` 安全拒改 | `uv run pytest tests/test_benchmarks_e2e.py -k case4 -v` | 含未知芯片、VCC-GND 短路与 `U_UNKNOWN.OUT` 悬空 | 标记 `tier3_missing`；`diagnose_topology()` 报 `fatal` 且 `safe_to_auto_fix=False`；修补返回 `REFUSED (fatal)`，零误改 |
| **`case5_power_amp_adc`** | **20 器件多级子系统 + 已布线 `.epcb2`**<br>`AMS1117` + `LM358` LPF + ADC 前端 + `PCB1.epcb2` | `.epcb2` 铜线/过孔 RLC 反标、Pre/Post-Layout 对比、MC 良率/Cpk、12-bit ADC+C99 联仿、立创 BOM Diff | `uv run pytest tests/test_post_layout_yield_cosim.py -v` | 20 器件 + 10 段铜线/11 过孔；默认频响偏离且存在 `252.7 mV` ADC 纹波 | 反标 5 条关键网络寄生；匹配立创基础库 `R1→C4184`、`R2→C23191`；12-bit ADC+C99 IIR 将纹波抑制至 `130.1 mV`（**-48.5%**） |

### Pro 旗舰复杂压测集（Case 6–9 · 28–40 器件 + 2/4 层 PCB · 清单见 [`benchmarks/cases_pro.yaml`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/benchmarks/cases_pro.yaml)）

| 案例 ID | 工程规模与真实硬件场景 | 配套 PCB 与验收重点 | 一键复现命令 | 调优/修补前 (Baseline) | 调优/修补后 (Expected & DeepSeek 实测) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`case6_buck_pdn_4layer`** | **38 器件 · 24V→5V 工业 Buck + EMI π 滤波**<br>`LM2596` + `SS34` + EMI/输出 LC + 多支路负载 | **4 层 PDN `.epcb2`**（24 铜线、16 过孔）<br>E24 反馈调优 + 4 层 PDN 后仿真 + SOA + BOM Diff | `uv run pytest tests/test_pro_benchmarks.py -k case6 -v` | `VOUT_5V = 2.705 V`（**FAIL**，目标 `5.0V ±3%`） | E24 调优 `R_FB1: 1.2k → 3k`；`VOUT_5V ≈ 4.90 V`（**PASS**）；DeepSeek 官方直连 **PASS (11t, 43.72s)** |
| **`case7_bridge_ina_adc`** | **35 器件 · 三运放惠斯通电桥精密采集前端**<br>`AMS1117-3.3` + `3×OP07` + `SMBJ5.0A` + `LM358` | **2 层模数分地 `.epcb2`**（18 铜线、12 过孔）<br>双参数耦合调优 + MC 良率/Cpk + 真实 `.tran` ADC/C99 | `uv run pytest tests/test_pro_benchmarks.py -k case7 -v` | `fc = 592.9 Hz`、`peaking = 4.34 dB`（**FAIL**，目标 `500Hz ±5%` & `≤0.5dB`） | 联合调优 `R_F1(2.2k)`+`R_F2(43k)` 得 `fc=490.1 Hz`, `peaking=0.00 dB` **PASS**；DeepSeek 官方直连 **PASS (7t, 64.12s)** |
| **`case8_hbridge_motor_drv`** | **40 器件 · 真桥式 MOSFET H 桥电机驱动**<br>`IRLZ44N` + `AO3401` + `SS34` + `LM358` 低侧采样 | **2 层大电流功率 `.epcb2`**（22 宽铜线、14 过孔）<br>20kHz PWM 感性关断振铃 + RC 吸收网络回写 | `uv run pytest tests/test_pro_benchmarks.py -k case8 -v` | `SW_A` 关断尖峰 `24.90 V`（过冲 `108.4%` **FAIL**，目标 `≤50%`） | 写入 `R_SNUB1(47Ω)`+`C_SNUB1(10nF)`，重载复验 `Vpeak=11.96 V`、过冲骤降至 `0.10%` **PASS**；DeepSeek **PASS (7t, 89.99s)** |
| **`case9_breath555_real_board`** | **28 真实立创器件 · 本机 JLCEDA Pro 实建板**<br>Type-C + `TP4056` + `NE555P` + `MMBT3904` + 4 LED | **真机 0-DRC `PCB1.epcb2`**（194 铜线、2 过孔）<br>立创 EIA 料号解码 + `NE555` 瞬态校验 + `.bak` 原子回写 | `uv run pytest tests/test_pro_benchmarks.py -k case9 -v` | `R4 = 15Ω` 致充电指示 LED 过流 `44.1 mA`（`V(CHG_LED_A) = 4.34 V` **FAIL**） | E24 调优 `R4: 15Ω → 330Ω`；`V(CHG_LED_A) = 2.301 V`（`8.2 mA` 安全 **PASS**）；DeepSeek 官方直连 **PASS (9t, 39.45s)** |

---

## 实机验证与多模型实测成绩摘要

- **JLCEDA Pro `4.1.126.e878aa07` + `ngspice-47` 实机验证**：
  - 官方 `eda.sch_SimulationEngine.pushData` 全部 4 类事件实机零报错 PASS；
  - `case1_power_regulator` 离线 `.esch2` 拓扑 vs `NgspiceRunner` 生成网表交叉校验 **8/8（100.0%）一致**（折叠 4 个主动注入 ESR/DCR 寄生元件）；Case 5–9 可独立复现的 `.cir` 网表已归档于 [`benchmarks/results/v0.4.0/netlists/`](https://github.com/2160763843a-cpu/qingpingdiao-eda/tree/main/benchmarks/results/v0.4.0/netlists)；
  - 完整 `qpd doctor` 输出、官方 API 边界详情、8 器件网表对照表与并发写安全机制见 **[`docs/verification.md`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/docs/verification.md)**。
- **200–385 器件真实开源大板 + 11 厂商多模型兼容实测**：

![清平调多厂商实测通过率总览](https://raw.githubusercontent.com/2160763843a-cpu/qingpingdiao-eda/main/docs/assets/multi_vendor_matrix.svg)

| 压测批次 | 测试对象与规模 | 实测厂商与样本 | 全通率 / 总通过率 | 原始归档 |
| :--- | :--- | :--- | :---: | :--- |
| **官方渠道多厂商实测（`v1.2.2` + `v0.4.2`）** | Case 1–4 基础基准（8 家官方 API 直连 + 2 家官方平台渠道） | **10 家唯一官方渠道厂商**（API 直连：DeepSeek、Kimi、MiniMax、阶跃星辰、阿里云通义千问、小米 MiMo、字节豆包、智谱 GLM；官方平台：Google AI Studio Gemini、腾讯 WorkBuddy 混元） | **6 家 4/4 (100%) 全绿**（DeepSeek / Kimi / MiniMax / 阶跃星辰 / Gemini / 腾讯混元）· 总计 **35/40 (87.5%)** | [`v1.2.2_official/SUMMARY.md`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/benchmarks/results/v1.2.2_official/SUMMARY.md) |
| **大板真机压测（`v0.9.0`）** | HiFi 功放 (200p) · STM32G4 FOC (334p) · XM_POWER_KIT (385p) 真实 `.epro2` | **11 家唯一厂商**（官方渠道 4 家：DeepSeek、豆包、Google AI Studio Gemini、腾讯 WorkBuddy 混元；统一网关 7 家）× 3 板 = 33 次 | **10/11 全绿 (90.9%) · 官方渠道 4/4 (100%) · 总计 32/33 (97.0%)** | [`v0.9.0/SUMMARY.md`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/benchmarks/results/v0.9.0/SUMMARY.md) |
| **基础基准全量兼容（`v0.4.2`）** | Case 1–4 基础基准（电源寄生 / 有源滤波 / MOSFET 吸收 / 故障拒改） | **11 家唯一厂商**（官方直连 + 统一网关扩展）× 4 例 = 44 次 | **10/11 全绿 (90.9%) · 43/44 (97.7%)** | [`v0.4.2/SUMMARY.md`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/benchmarks/results/v0.4.2/SUMMARY.md) |
| **Pro 旗舰压测（`v0.4.0`）** | Case 6–9（28–40 器件 + 2/4 层 PCB + 真机立创工程） | DeepSeek 官方直连 × 4 例 | **4/4 (100%，平均 8.5 轮 / 59.32s)** | [`v0.4.0/SUMMARY.md`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/benchmarks/results/v0.4.0/SUMMARY.md) |
| **引擎物理收敛（`v1.2.0`）** | 纯原理图 `.epro2` 解析 + 电源域分区热-电仿真 + 多通道运放稳定性 | 确定性纯物理引擎（零 LLM） | 纯原理图引脚匹配 **91%–100%** · 三大板热收敛 **23/23 轨** · 稳定性 **4/4 PASS** | [`CHANGELOG.md`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/CHANGELOG.md) |

完整 11 厂商逐案例成绩表与 `qpd bench` 复现步骤见 **[`docs/benchmarks.md`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/docs/benchmarks.md)**。

> **开源硬件测试板致谢（仓库不随仓分发第三方 `.epro2` 源文件）**：`星火计划-桌面HiFi功放`（CC BY 3.0，OSHWHub）、`AxDrive-L STM32G4 FOC`（原作者 `disnox`，GPL 3.0，商用禁止）、`XM_POWER_KIT`（CC BY-NC-SA 4.0，OSHWHub）。

---

## 目标验收表（竞赛评审标准 1-to-1 映射）

| 评审维度 | 核心模块与实现路径 | 一键复现命令 | 实测验收指标（`v1.2.10`） |
| :--- | :--- | :--- | :--- |
| **1. 嘉立创EDA双通道深度接入与双向 ECO 闭环** | 离线：[`epro2_parser.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/eda/epro2_parser.py)、[`epro2_writer.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/eda/epro2_writer.py)、[`eprj3_parser.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/eda/eprj3_parser.py)、[`eprj3_writer.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/eda/eprj3_writer.py)、[`eprj3_topology_writer.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/eda/eprj3_topology_writer.py)、[`bom_enrichment.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/eda/bom_enrichment.py)<br>在线：[`cli_client.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/eda/cli_client.py)、[`ext_server.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/eda/ext_server.py) + `.eext` 插件 | `uv run qpd inspect benchmarks/case1_power_regulator/case1_power_regulator.eprj3`<br>`uv run pytest tests/test_eprj3.py tests/test_epro2_coords.py tests/test_epro2_writer.py tests/test_topo_writeback.py tests/test_b1_native_sim.py -v` | 9 套基准工程与 `.epro2`/`.epru`（含无 PCB 纯原理图，引脚匹配 91%–100%）稳定解析；原子 ECO 与拓扑回写二次重载复验 **PASS**；`lceda-pro` 4.1.126 `pushData` 4 事件实机通过；`.eext` 支持免输路径快照与画布一键改参对比 |
| **2. 内置 SPICE 仿真内核、大板收敛与 Tier-0 模型库** | [`provisioner.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/spice/provisioner.py)、[`runner.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/spice/runner.py)、[`cache.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/spice/cache.py)、[`subcircuit.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/spice/subcircuit.py)、[`model_registry.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/spice/model_registry.py)、[`parasitics.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/spice/parasitics.py) | `uv run qpd setup-ngspice`<br>`uv run pytest tests/test_spice_runner.py tests/test_spice_models.py tests/test_sim_cache.py tests/test_large_board_spice.py -v` | 内置 `ngspice-47`；OP/DC/AC/TRAN/三温/MC 全支持；确定性磁盘缓存提速 `4×–5×`；四级模型补全 + Tier-0 `.lib`/Datasheet 合成；主流贴片 MPN 解码 + `--bom` CSV 补全；零静默猜值 |
| **3. 根因定位、极限边界搜寻与参数/拓扑自动调优** | [`root_cause.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/analysis/root_cause.py)、[`optimizer.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/analysis/optimizer.py)、[`topology.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/analysis/topology.py) | `uv run pytest tests/test_diagnosis_opt.py tests/test_topology_embedded.py tests/test_benchmarks_e2e.py -v` | Case 1 误差 `<2%`；Case 2 耦合调优双指标 PASS + 去耦回写；Case 3 写入 RC 吸收过冲骤降；Case 4 致命故障严格拒改；支持 Tornado + `EVA_Worst_Low`/`High` + 0402/0603/0805 SOA 降额 |
| **4. 全板主动体检、多物理域/稳定性、改版对比与固件联动** | [`analysis/audit/`](https://github.com/2160763843a-cpu/qingpingdiao-eda/tree/main/src/qingpingdiao/analysis/audit)、[`analysis/multidomain/`](https://github.com/2160763843a-cpu/qingpingdiao-eda/tree/main/src/qingpingdiao/analysis/multidomain)、[`stability.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/analysis/stability.py)、[`project_diff.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/analysis/project_diff.py)、[`firmware_cal.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/analysis/firmware_cal.py)、[`topology_svg.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/analysis/topology_svg.py) | `uv run pytest tests/test_board_audit.py tests/test_partitioned_thermal.py tests/test_stability_large_boards.py tests/test_project_diff.py -v` | 单文件离线中文 HTML+SVG 报告（零 CDN）；3 块 200–385 器件真板分区热分析 23/23 轨全收敛、AC 环路稳定性 4/4 PASS；自动输出可编译 `board_cal_patch.h` 与 12-bit ADC/C99 联仿（纹波抑制 48.5%） |
| **5. PCB 后仿真、蒙特卡洛良率与立创基础库闭环** | [`epcb2_parser.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/eda/epcb2_parser.py)、[`post_layout.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/analysis/post_layout.py)、[`lcsc_catalog.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/eda/lcsc_catalog.py) | `uv run qpd post-layout benchmarks/case5_power_amp_adc/case5_power_amp_adc.eprj3 --mc-runs 25`<br>`uv run pytest tests/test_post_layout_yield_cosim.py tests/test_firmware_bom.py -v` | 20 器件多级子系统实测提取 10 铜线 + 11 过孔反标 5 关键网络；输出蒙特卡洛良率直方图/Cpk；优先匹配立创 SMT 基础库并导出 `utf-8-sig` BOM ECO CSV |
| **6. “一核多端”架构、官方扩展广场上架与多模型兼容** | [`mcp_server.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/mcp_server.py)（19 工具）、[`SKILL.md`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/skills/qingpingdiao/SKILL.md)、[`extensions/jlceda-qingpingdiao/`](https://github.com/2160763843a-cpu/qingpingdiao-eda/tree/main/extensions/jlceda-qingpingdiao)、[`cli/`](https://github.com/2160763843a-cpu/qingpingdiao-eda/tree/main/src/qingpingdiao/cli)、[`agent/`](https://github.com/2160763843a-cpu/qingpingdiao-eda/tree/main/src/qingpingdiao/agent) | `uv run pytest tests/test_ext_server_and_eext.py tests/test_agent_orchestrator.py tests/test_benchmark.py -v` | PyPI 与嘉立创EDA官方扩展广场正式发布；**10 家唯一厂商官方渠道实测**（8 家官方 API 直连 + Google AI Studio Gemini + 腾讯 WorkBuddy 混元，6 家 Case 1–4 满分、7 家取得满分批次）+ 11 厂商真板 32/33（97.0%）PASS；本地桥接回环白名单 + `--token` 鉴权通过 |
| **7. 工程质量、CI 双平台自动化与一键复现保障** | 全量测试集 [`tests/`](https://github.com/2160763843a-cpu/qingpingdiao-eda/tree/main/tests)、[`qpd demo`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/src/qingpingdiao/cli/demo_cmd.py)、[`examples/rc_filter_closed_loop.py`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/examples/rc_filter_closed_loop.py)、Linux/Windows 双平台 CI 与自动发布流水线 | `uvx --from qingpingdiao qpd demo`<br>`uv run pytest -v --cov=qingpingdiao`<br>`uv run ruff check src tests examples extensions` | **917 项**自动化测试全部通过（干净克隆覆盖率 **88%**，含 4 层 MCU 硬件/数字控制仿真、示波器级波形交互与 `.cir` 导出）；`qpd demo` 零克隆 1 行命令跑通 `.epro2` 闭环；DeepSeek 旗舰集 4/4 PASS；`ruff` 与核心模块 `mypy` 零告警 |

---

## 更新日志与开源协议

- 完整版本变更历史见 [`CHANGELOG.md`](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/CHANGELOG.md)
- 本项目基于 [MIT License](https://github.com/2160763843a-cpu/qingpingdiao-eda/blob/main/LICENSE) 开源
