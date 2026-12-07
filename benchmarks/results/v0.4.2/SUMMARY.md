# 清平调 (QingPingDiao) v0.4.2 多厂商大模型兼容性实测报告

- **代码版本**：`v0.4.2`（统一代码版本 + 统一 4 案例工业级基准集 `benchmarks/cases.yaml`）
- **测试时间（UTC）**：`2026-12-07T04:59:44.559881+00:00`
- **已实测唯一厂商数**：**11 家**（含 **2 家官方直连**：DeepSeek、字节豆包；以及 OpenAI、Google、Kimi、智谱、MiniMax、小米、阶跃星辰、腾讯混元、通义千问）
- **全量 4/4 通过厂商数（同一厂商仅计一次）**：**10 / 11 (90.9%)**
- **全量案例总通过率**：**43 / 44 (97.7%)**

## 多厂商实测兼容矩阵（v0.4.2）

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

> 注：DeepSeek（`api.deepseek.com`）与 Volcengine 字节豆包（`ark.cn-beijing.volces.com/api/v3`）使用**官方直连**端点；其余 9 家经本地 OpenAI 兼容网关路由。豆包在 Case 3 已成功完成拓扑写回，仅在长上下文推理阶段触发单次 `ReadTimeout`。全部 44 份脱敏轨迹已归档于 [`traces/`](traces/)，机读矩阵见 [`matrix.json`](matrix.json)。

## 一键复现命令

```bash
uv run qpd bench --models benchmarks/models.yaml --cases benchmarks/cases.yaml --out runs/bench_repro
```
