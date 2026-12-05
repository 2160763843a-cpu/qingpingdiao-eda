# 清平调 · QingPingDiao

> **清**（清纹波、清噪声、清收敛异常）· **平**（平频响、平瞬态、平热与 SOA 应力）· **调**（参数与拓扑自动调优双向闭环）

`#嘉立创EDA AI生态热身赛`

面向 **嘉立创EDA专业版（JLCEDA Pro 4.1.118+）** 的 AI 驱动电路仿真、极限边界根因定位与参数/拓扑自动调优 Agent。

---

## 核心特性

1. **双通道深度接入嘉立创 EDA**：
   - **离线通道**：纯 Python 精确解析与外科手术式回写 `.eprj3` / `.esch2` 工程，无需 GUI 即可在 CI/跨平台环境 100% 复现。
   - **在线 CLI 通道**：无缝驱动 `lceda-pro` Headless CLI（`SCH_Source*`、`getSimulationNetlistFile('Ngspice')`、`LIB_SimulationModel`、`SCH_Drc.check`、`format validate`），实现原理图双向热同步与 DRC 闭环复验。
2. **开箱即用的内置 `ngspice` 仿真插件与收敛自愈**：
   - 自动检测/配置官方稳定版 `ngspice-47`，支持 `.op` / `.tran` / `.ac` / 极限温度扫描 / 蒙特卡洛容差分析 / 嵌入式混合信号激励。
   - 内置三级 SPICE 模型补全（标准库 → 参数化行为级宏模型并标注置信度 → 安全告警）与多级不收敛自动自愈引擎。
3. **真实工程约束与四大拓展能力**：
   - **E24/E96 标准件对齐 + SOA 降额与 BOM 校验**（检查封装功耗、耐压与电流安全工作区）。
   - **拓扑级缺陷诊断与局部电路修补**（识别削波、缺补偿/阻尼、致命反接/悬空并安全拒改）。
   - **嵌入式/混合信号激励协同**（支持 PWM / 阶跃负载 / ADC 采样激励，反推 MCU 采样周期与软件滤波参数）。
   - **单文件离线交互式 HTML 诊断报告**（前后波形叠加、灵敏度 Tornado 排序、SOA 降额表、ECO 变更记录）。
4. **“一核双端”多模型高兼容架构**：
   - 底层封装为标准 **MCP Server (`qpd-mcp`) + Agent Skill**，可接入 Antigravity / Claude Code / Trae / 嘉立创 Agent；
   - 自带独立 CLI (`qpd`) 与多模型批测运行器，支持对全球主流大模型厂商进行同一套 4 场景 `.eprj3` 标杆测试集的自动化兼容验证。

---

## 快速开始

```bash
# 1. 安装依赖（推荐 uv，Python 3.11+）
uv sync --extra dev

# 2. 检测本地 JLCEDA Pro CLI 与 ngspice 环境
uv run qpd doctor

# 3. 运行单元测试
uv run pytest
```

---

## 目标验收表（研发追踪）

| 阶段 | 核心交付 | 状态 |
| :--- | :--- | :--- |
| **Phase 1** | 项目骨架、`uv`/Python 3.11 环境、`qpd` CLI 基础框架、`SKILL.md` 与多模型配置模板 | 已完成 |
| **Phase 2** | 增强版 `lceda-pro` 探测器、Headless CLI 桥接器、离线 `.eprj3`/`.esch2` 解析与回写引擎 | 已完成 |
| **Phase 3** | 内置 `ngspice` 自动配置插件、多工况仿真运行器、三级模型补全、多级收敛自愈引擎 | 已完成 |
| **Phase 4** | 极限边界搜寻、Tornado 根因定位、E24/E96 + SOA 降额、拓扑修补、嵌入式协同、离线 HTML 报告 | 待开始 |
| **Phase 5** | `FastMCP` 服务端、OpenAI 兼容编排器、多模型兼容批测运行器（10+ 厂商实测归档） | 待开始 |
| **Phase 6** | 4 场景黄金标杆 `.eprj3` 工程（电源稳压 / 运放滤波 / MCU PWM+ADC / 异常容错压力板）与演示视频 | 待开始 |

---

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。
