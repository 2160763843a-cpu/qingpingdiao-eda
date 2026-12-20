# 清平调 (QingPingDiao) 官方直连多厂商实测汇总（`v1.2.2`）

- **Timestamp (UTC)**: `2026-12-20`
- **Code Version**: `v1.2.2`
- **Mode**: `LIVE / ORCHESTRATOR`（**100% 各厂商官方直连端点，零网关转发，零预设/零 Mock**）
- **本批次新增官方直连唯一厂商数**：**6 家**（连同已归档官方直连的 **DeepSeek** 与 **字节跳动豆包**，清平调全仓已实测 **8 家唯一官方直连厂商**）
- **本批次总通过率**：**20 / 24（83.3%）**，其中 **3 家 4/4（100%）全通**（Kimi、MiniMax、阶跃星辰）

## 官方直连兼容矩阵（Case 1–4 · `v1.2.2` 批次）

| 厂商 | 官方模型标识 | 官方端点 (`base_url`) | Case 1 (LDO+寄生) | Case 2 (Sallen-Key) | Case 3 (MOSFET吸收) | Case 4 (故障拒改) | 通过率 | 平均轮次 | 平均耗时 |
| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Moonshot (月之暗面 Kimi)** | `kimi-k3.1-pro` | `https://api.moonshot.cn/v1` | **PASS** (12t) | **PASS** (8t) | **PASS** (8t) | **PASS** (4t) | **4/4 (100%)** | 8.0 | 237.2s |
| **MiniMax** | `MiniMax-M4` | `https://api.minimaxi.com/v1` | **PASS** (15t) | **PASS** (10t) | **PASS** (16t) | **PASS** (5t) | **4/4 (100%)** | 11.5 | 142.2s |
| **StepFun (阶跃星辰)** | `step-5` | `https://api.stepfun.com/v1` | **PASS** (16t) | **PASS** (12t) | **PASS** (10t) | **PASS** (5t) | **4/4 (100%)** | 10.8 | 68.2s |
| **Alibaba (阿里云通义千问)** | `qwen3.5-plus` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | **PASS** (8t) | FAIL (13t) | **PASS** (7t) | **PASS** (4t) | **3/4 (75%)** | 8.0 | 185.0s |
| **Xiaomi (小米 MiMo)** | `mimo-v2.6-pro` | `https://api.xiaomimimo.com/v1` | FAIL (16t) | **PASS** (8t) | **PASS** (10t) | **PASS** (5t) | **3/4 (75%)** | 9.8 | 126.7s |
| **Zhipu (智谱 GLM)** | `glm-4.5-flash` | `https://open.bigmodel.cn/api/paas/v4` | **PASS** (10t) | FAIL (16t) | FAIL (14t) | **PASS** (4t) | **2/4 (50%)** | 11.0 | 394.9s |

> 注：
> - 全部 24 份脱敏工具调用结果归档于 [`traces/`](traces/) 目录，不含任何 API Key 或本机私密路径。
> - `kimi-k3.1-pro` 官方免费档限流 3 RPM 且固定 `temperature=1.0`，清平调内置 `HTTP 429` 自动退避重试顺利跑满 4/4 PASS；`glm-4.5-flash` 为免费档轻量模型，如实记录 2/4。
> - 连同已归档的 **DeepSeek 官方直连（`api.deepseek.com` · 4/4 = 100%）** 与 **字节豆包官方直连（火山方舟 Ark · 大板 3/3 = 100%、Case 1–4 3/4 = 75%）**，**8 家唯一官方直连厂商**在 Case 1–4 合计 **27 / 32（84.4%）**，其中 **4 家 4/4 全绿**（DeepSeek、Kimi、MiniMax、阶跃星辰），**5 家取得满分批次**（含豆包大板 3/3）。
