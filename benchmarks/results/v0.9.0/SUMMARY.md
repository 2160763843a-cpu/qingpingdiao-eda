# 清平调 (QingPingDiao) v0.9.0 11 厂商 × 200–385 器件真实大板兼容性实测报告

- **代码版本**：`v0.9.0`（17 个闭环 MCP 工具 + 原生 `.epro2` 跨页解析与原子参数回写 + 100+ 器件 BFS 子电路提取 + 只读全板审计评级）
- **测试时间（UTC）**：`2026-12-12T03:19:56.390035+00:00`
- **已实测唯一厂商数**：**11 家**（含 **2 家官方直连**：DeepSeek、字节豆包；以及 OpenAI、Google Gemini、通义千问 Qwen、月之暗面 Kimi、智谱 GLM、MiniMax、阶跃星辰 StepFun、腾讯混元、小米 MiMo）
- **全量 3/3 通过厂商数（同一厂商仅计一次）**：**10 / 11 (90.9%)**
- **全量案例总通过率**：**32 / 33 (97.0%)**

## 多厂商真实大板实测兼容矩阵（v0.9.0 · 200–385 器件 `.epro2` 开源工程）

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

> **诚实说明**：DeepSeek（`api.deepseek.com`）与 Volcengine 字节豆包（`ark.cn-beijing.volces.com/api/v3`）使用**官方直连**端点；其余 9 家经本地 OpenAI 兼容网关统一路由。小米 `workbuddy/mimo-v2.6-pro` 在 385 器件 `XM_POWER_KIT` 上已成功完成 `audit_board` 与 `analyze_multidomain` 调用，仅在后续长上下文汇总推理阶段触发单次 `ReadTimeout`，本表如实记录为 FAIL。全部 33 份全脱敏调用轨迹已归档于 [`traces/`](traces/)，机读矩阵见 [`matrix.json`](matrix.json)。

## 开源硬件测试板致谢与许可声明（合规声明：仓库不随仓分发第三方 `.epro2` 原工程）

本批次实测严格遵守开源硬件许可协议，**本仓库仅归档脱敏后的仿真/审计轨迹与统计矩阵，不包含任何第三方 `.epro2` 源文件**：

- **`oshwhub_hifi_200p`**：`星火计划-桌面HiFi功放`（200 器件，**CC BY 3.0**，来源：立创开源硬件平台 OSHWHub）
- **`oshwhub_foc_334p`**：`基于STM32G4的FOC电机驱动学习板 (AxDrive-L)`（334 器件，原作者 `disnox`，仓库 [`https://github.com/disnox/AxDr_L`](https://github.com/disnox/AxDr_L)，**GPL 3.0，商用禁止**）
- **`oshwhub_xmpower_385p`**：`XM_POWER_KIT 数控电源+示波器+万用表+信号源四合一`（385 器件，6 层 PCB，**CC BY-NC-SA 4.0**，来源：立创开源硬件平台 OSHWHub）
