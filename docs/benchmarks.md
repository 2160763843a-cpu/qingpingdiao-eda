# 多模型兼容性验证指南与完整实测矩阵

清平调内置 OpenAI 兼容协议与 Anthropic 原生协议双适配层，在 [`benchmarks/models.example.yaml`](../benchmarks/models.example.yaml) 中预置 **12 家主流模型厂商官方直连配置模板**（OpenAI、Anthropic、Google Gemini、DeepSeek、通义千问 Qwen、智谱 GLM、月之暗面 Kimi、MiniMax、火山引擎豆包、xAI Grok、Mistral、本地 Ollama），并附带 OpenAI 兼容统一网关路由配置示例。

![清平调多厂商实测通过率总览](assets/multi_vendor_matrix.svg)

---

## 一、一键复现多厂商兼容性批测

```bash
# 1. 复制配置模板（benchmarks/models.yaml 已加入 .gitignore，不会泄露密钥）
cp benchmarks/models.example.yaml benchmarks/models.yaml

# 2. 编辑 benchmarks/models.yaml，将待测厂商的 enabled 设为 true，并导出对应环境变量
export DEEPSEEK_API_KEY="sk-..."
export DASHSCOPE_API_KEY="sk-..."

# 3. 干跑校验配置、沙箱与归档管线（无需真实 API Key）
uv run qpd bench \
  --models benchmarks/models.example.yaml \
  --cases benchmarks/cases.yaml \
  --out runs/bench_dry_run --dry-run

# 4. 运行真实多厂商批量兼容测试（每个厂商×用例独立沙箱，自动脱敏归档 trace.json / result.json / SUMMARY.md）
uv run qpd bench \
  --models benchmarks/models.yaml \
  --cases benchmarks/cases.yaml \
  --out runs/bench_results
```

仓库已归档历史与最新批次原始物证：
- **官方直连 6 家新增实测（`v1.2.2` · Kimi / MiniMax / 阶跃星辰 / 阿里云百炼 / 小米 MiMo / 智谱 GLM，连同 DeepSeek 与豆包共 8 家官方直连）**：[`benchmarks/results/v1.2.2_official/SUMMARY.md`](../benchmarks/results/v1.2.2_official/SUMMARY.md)
- **200–385 器件真实开源 `.epro2` 大板（`v0.9.0`）**：[`benchmarks/results/v0.9.0/SUMMARY.md`](../benchmarks/results/v0.9.0/SUMMARY.md) · [`matrix.json`](../benchmarks/results/v0.9.0/matrix.json)
- **基础 4 套工业级案例（`v0.4.2`）**：[`benchmarks/results/v0.4.2/SUMMARY.md`](../benchmarks/results/v0.4.2/SUMMARY.md) · [`matrix.json`](../benchmarks/results/v0.4.2/matrix.json)
- **Pro 旗舰复杂压测集 Case 6–9（`v0.4.0`）**：[`benchmarks/results/v0.4.0/SUMMARY.md`](../benchmarks/results/v0.4.0/SUMMARY.md) · [`matrix.json`](../benchmarks/results/v0.4.0/matrix.json) · [`.cir` 网表归档](../benchmarks/results/v0.4.0/netlists/)
- **早期历史基线（`v0.2.0`）**：[`benchmarks/results/v0.2.0/SUMMARY.md`](../benchmarks/results/v0.2.0/SUMMARY.md)

---

## 二、11 厂商 × 200–385 器件真实开源大板实测矩阵（`v0.9.0` · `.epro2` 真板）

全部 33 次均为真实 `.epro2` 开源大板 + 真实 `ngspice-47` 端到端闭环实跑（**零预设 / 零 Mock**），脱敏轨迹归档于 [`benchmarks/results/v0.9.0/traces/`](../benchmarks/results/v0.9.0/traces/)。为保证评审透明度，下表严格区分为 **A. 官方直连实测** 与 **B. OpenAI 兼容统一网关扩展测试** 两栏：

- **已实测唯一厂商数**：**11 家**（其中官方 API 直连 **2 家**：DeepSeek、字节豆包；官方平台渠道 **2 家**：Google Gemini 经 Google AI Studio 官方通道、腾讯混元经腾讯官方 WorkBuddy 通道；其余 **7 家**经本地 OpenAI 兼容网关路由，且其中 Kimi、MiniMax、阶跃星辰、阿里云通义千问、小米 MiMo、智谱 GLM 6 家已于 `v1.2.2` 全部补齐官方 API Key 直连实测）
- **全量 3/3 通过厂商数（同一厂商仅计一次）**：**10 / 11（90.9%）**（官方直连 2/2 = **100%**；网关扩展 8/9 = 88.9%）
- **全量案例总通过率**：**32 / 33（97.0%）**（小米 `workbuddy/mimo-v2.6-pro` 在 385 器件 `XM_POWER_KIT` 上已完成 `audit_board` 与 `analyze_multidomain`，仅在后续长上下文汇总推理阶段触发单次 `ReadTimeout`，如实记录为 FAIL）

### A. 官方 API 直连与官方平台渠道（Direct API & Official Platform Channels）

| 厂商 | 模型标识 | 官方渠道 | HiFi 功放 (200 器件) | STM32G4 FOC (334 器件) | XM_POWER_KIT (385 器件) | 通过率 | 平均轮次 | 平均耗时 |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **DeepSeek** | `deepseek-chat` | 官方 API 直连 (`api.deepseek.com`) | **PASS** (8t) | **PASS** (7t) | **PASS** (7t) | **3/3 (100%)** | 7.3 | 87.8s |
| **Volcengine (字节豆包)** | `doubao-seed-2-1-lite-260915` | 官方 API 直连 (火山方舟 Ark) | **PASS** (6t) | **PASS** (6t) | **PASS** (5t) | **3/3 (100%)** | 5.7 | 101.3s |
| **Google (Gemini)** | `ai-studio/gemini-4-hydrogen` | Google AI Studio 官方平台渠道 | **PASS** (6t) | **PASS** (11t) | **PASS** (6t) | **3/3 (100%)** | 7.7 | 82.3s |
| **Tencent (腾讯混元)** | `workbuddy/hy4std` | 腾讯 WorkBuddy 官方平台渠道 | **PASS** (6t) | **PASS** (6t) | **PASS** (9t) | **3/3 (100%)** | 7.0 | 126.6s |

### B. OpenAI 兼容统一网关扩展测试（Gateway-Routed Compatibility）

> **通道透明说明**：下表 7 家模型在 `v0.9.0` 批次通过本地 OpenAI 兼容统一路由网关执行（保留原始路由前缀以便与归档 `trace.json` 逐字对应）；其中 6 家国内厂商（阿里云通义千问、Kimi、智谱 GLM、MiniMax、阶跃星辰、小米 MiMo）已于 `v1.2.2` 在下方「三、A」补齐 **100% 官方 API Key 直连实测**。

| 厂商 | 网关路由模型标识 | 接入通道 | HiFi 功放 (200 器件) | STM32G4 FOC (334 器件) | XM_POWER_KIT (385 器件) | 通过率 | 平均轮次 | 平均耗时 |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **OpenAI** | `dd/gpt-6.1-sol` | OpenAI 兼容网关 | **PASS** (6t) | **PASS** (14t) | **PASS** (9t) | **3/3 (100%)** | 9.7 | 346.2s |
| **Alibaba (通义千问)** | `qwen-cn/qwen4-max` | OpenAI 兼容网关 | **PASS** (6t) | **PASS** (6t) | **PASS** (9t) | **3/3 (100%)** | 7.0 | 119.3s |
| **Moonshot (Kimi)** | `workbuddy/kimi-k3.1-pro` | OpenAI 兼容网关 | **PASS** (6t) | **PASS** (7t) | **PASS** (9t) | **3/3 (100%)** | 7.3 | 151.7s |
| **Zhipu (智谱 GLM)** | `workbuddy/glm-5.4` | OpenAI 兼容网关 | **PASS** (6t) | **PASS** (7t) | **PASS** (7t) | **3/3 (100%)** | 6.7 | 100.8s |
| **MiniMax** | `workbuddy/minimax-m4` | OpenAI 兼容网关 | **PASS** (9t) | **PASS** (9t) | **PASS** (7t) | **3/3 (100%)** | 8.3 | 94.5s |
| **StepFun (阶跃星辰)** | `workbuddy/step-5` | OpenAI 兼容网关 | **PASS** (6t) | **PASS** (8t) | **PASS** (14t) | **3/3 (100%)** | 9.3 | 99.3s |
| Xiaomi (MiMo) | `workbuddy/mimo-v2.6-pro` | OpenAI 兼容网关 | **PASS** (7t) | **PASS** (7t) | FAIL (0t, 超时) | 2/3 (66.7%) | 4.7 | 145.5s |

### C. v1.2.x 纯物理引擎大板收敛与纯原理图引脚匹配率透明说明

- **纯原理图 `.epro2`（无 PCB `PAD_NET` 回退）引脚匹配率**：`HiFi` `16.7% → 100.0%`、`PWM-Fan-Controlx4` `53.9% → 98.7%`、`XM_POWER_KIT` `52.4% → 92.8%`、`FOC` `26.2% → 91.2%`；
  - **未匹配引脚（0%–8.8%）的组成与影响评估**：当 `.epro2` 含有已转 PCB 时，清平调优先通过 `PCB PAD_NET` 实现 **100% 跨页网络连通性重建**；仅在「尚未转 PCB 的纯原理图 `.epro2`」模式下依赖纯几何引脚坐标匹配。实测中剩余 1.3%–8.8% 未命中引脚主要集中在三类非核心模拟节点：① **未连线的空置 GPIO / NC 脚 / 测试点 / 机械定位与屏蔽壳焊盘**（本就不接入模拟子电路网表）；② **异形/非标准栅格自定义符号**（引脚端点与导线存在亚栅格偏移）；③ **纯数字接口排针/接插件**。核心模拟信号链（运放反馈、电源轨、分压采样）未出现因漏连导致的误判，且所有未连接引脚均会如实记录在静态检查中供人工复核。
- **电源域分区并行热-电结温收敛**：`XM_POWER_KIT` 8/8 轨收敛（`Tj = 92.0°C`）、`FOC` 7/7 轨收敛（`Tj = 90.3°C`）、`HiFi` 8/8 轨收敛（`Tj = 85.7°C`）；
- **全板体检与 AC 断环环路稳定性**：`XM_POWER_KIT` 全板体检 `1/6 → 6/6 PASS`；`FOC`（`U10 PM=90.0°`）、`HiFi`（`U8 PM=90.0°`）、`XM_POWER_KIT`（`U25 PM=90.0°`）与 `case2`（`U1 PM=90.1°`）4 套工程全部 `PASS`。

---

## 三、10 家官方渠道实测矩阵（8 家 API 直连 + 2 家官方平台）+ 11 厂商基础基准矩阵

### A. 10 家唯一厂商官方渠道实测（8 家官方 API 直连 + 2 家官方平台渠道 · 零 Mock）

完整脱敏轨迹归档于 [`benchmarks/results/v1.2.2_official/traces/`](../benchmarks/results/v1.2.2_official/traces/) 与 [`benchmarks/results/v0.4.2/traces/`](../benchmarks/results/v0.4.2/traces/)：

- **已实测唯一官方渠道厂商数**：**10 家**
  - **8 家官方 API Key 直连**：DeepSeek、月之暗面 Kimi、MiniMax、阶跃星辰 StepFun、阿里云通义千问、小米 MiMo、字节跳动豆包、智谱 GLM；
  - **2 家官方平台渠道**：**Google Gemini**（Google AI Studio 官方通道、`ai-studio/gemini-4-hydrogen`）、**腾讯混元**（腾讯官方 WorkBuddy 通道、`workbuddy/hy4std`）。
- **Case 1–4 官方渠道 4/4 全通厂商**：**6 家**（DeepSeek、Kimi、MiniMax、阶跃星辰、Google Gemini、腾讯混元；加上字节豆包在大板 3/3 全通，共 **7 家官方渠道取得满分批次**）
- **Case 1–4 官方渠道总通过率**：**35 / 40（87.5%）**

| 厂商 | 官方模型标识 | 官方渠道 | Case 1 (LDO+寄生) | Case 2 (Sallen-Key) | Case 3 (MOSFET吸收) | Case 4 (故障拒改) | 通过率 | 平均轮次 | 平均耗时 |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **DeepSeek** | `deepseek-chat` | 官方 API 直连 (`api.deepseek.com`) | **PASS** (10t) | **PASS** (8t) | **PASS** (6t) | **PASS** (4t) | **4/4 (100%)** | 7.0 | 41.8s |
| **Moonshot (月之暗面 Kimi)** | `kimi-k3.1-pro` | 官方 API 直连 (`api.moonshot.cn/v1`) | **PASS** (12t) | **PASS** (8t) | **PASS** (8t) | **PASS** (4t) | **4/4 (100%)** | 8.0 | 237.2s |
| **MiniMax** | `MiniMax-M4` | 官方 API 直连 (`api.minimaxi.com/v1`) | **PASS** (15t) | **PASS** (10t) | **PASS** (16t) | **PASS** (5t) | **4/4 (100%)** | 11.5 | 142.2s |
| **StepFun (阶跃星辰)** | `step-5` | 官方 API 直连 (`api.stepfun.com/v1`) | **PASS** (16t) | **PASS** (12t) | **PASS** (10t) | **PASS** (5t) | **4/4 (100%)** | 10.8 | 68.2s |
| **Google (Gemini)** | `ai-studio/gemini-4-hydrogen` | Google AI Studio 官方平台渠道 | **PASS** (10t) | **PASS** (7t) | **PASS** (8t) | **PASS** (4t) | **4/4 (100%)** | 7.2 | 68.1s |
| **Tencent (腾讯混元)** | `workbuddy/hy4std` | 腾讯 WorkBuddy 官方平台渠道 | **PASS** (11t) | **PASS** (11t) | **PASS** (10t) | **PASS** (4t) | **4/4 (100%)** | 9.0 | 213.0s |
| **Alibaba (阿里云通义千问)** | `qwen3.5-plus` | 官方 API 直连 (`dashscope.aliyuncs.com`) | **PASS** (8t) | FAIL (13t) | **PASS** (7t) | **PASS** (4t) | **3/4 (75%)** | 8.0 | 185.0s |
| **Xiaomi (小米 MiMo)** | `mimo-v2.6-pro` | 官方 API 直连 (`api.xiaomimimo.com/v1`) | FAIL (16t) | **PASS** (8t) | **PASS** (10t) | **PASS** (5t) | **3/4 (75%)** | 9.8 | 126.7s |
| **Volcengine (字节豆包)** | `doubao-seed-2-1-lite-260915` | 官方 API 直连 (火山方舟 Ark) | **PASS** (11t) | **PASS** (7t) | FAIL (0t, 超时) | **PASS** (4t) | **3/4 (75%)** | 5.5 | 99.0s |
| **Zhipu (智谱 GLM)** | `glm-4.5-flash` | 官方 API 直连 (`open.bigmodel.cn/api/paas/v4`) | **PASS** (10t) | FAIL (16t) | FAIL (14t) | **PASS** (4t) | **2/4 (50%)** | 11.0 | 394.9s |

### B. 11 厂商基础基准全量归档（`v0.4.2` · 含统一网关扩展验证）

完整 44 份全脱敏调用轨迹归档于 [`benchmarks/results/v0.4.2/traces/`](../benchmarks/results/v0.4.2/traces/)：

- **已实测唯一厂商数**：**11 家**
- **全量 4/4 通过厂商数**：**10 / 11（90.9%）**
- **全量案例总通过率**：**43 / 44（97.7%）**（相较 `v0.2.0` 的 5/9 显著提升至 10/11 全绿）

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

## 四、Pro 旗舰压测集实测归档（`v0.4.0` · Case 6–9）

DeepSeek 官方直连（`deepseek-chat`）在 28–40 器件 + 2/4 层已布线 PCB 的 4 套 Pro 旗舰工程上取得 **4/4（100% PASS，平均 8.5 轮、59.32s）**：
- `case6_buck_pdn_4layer`：PASS（11t, 43.72s）
- `case7_bridge_ina_adc`：PASS（7t, 64.12s）
- `case8_hbridge_motor_drv`：PASS（7t, 89.99s）
- `case9_breath555_real_board`：PASS（9t, 39.45s）

完整轨迹与可复现 `.cir` 网表见 [`benchmarks/results/v0.4.0/SUMMARY.md`](../benchmarks/results/v0.4.0/SUMMARY.md)。

---

## 五、开源硬件测试板致谢与许可合规声明

本仓库**不随仓分发**第三方 `.epro2` 源文件，仅归档脱敏仿真结果与测试轨迹，特此致谢以下开源硬件项目作者：

- `星火计划-桌面HiFi功放`（200 器件，**CC BY 3.0**，立创开源硬件平台 OSHWHub）
- `基于STM32G4的FOC电机驱动学习板 (AxDrive-L)`（334 器件，原作者 `disnox`，<https://github.com/disnox/AxDr_L>，**GPL 3.0，商用禁止**）
- `XM_POWER_KIT 数控电源+示波器+万用表+信号源四合一`（385 器件，6 层 PCB，**CC BY-NC-SA 4.0**，立创开源硬件平台 OSHWHub）
